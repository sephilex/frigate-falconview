"""Main api runner."""

import asyncio
import copy
import json
import logging
import os
import platform
import shutil
import traceback
import urllib
from datetime import datetime, timedelta
from functools import reduce
from io import StringIO
from pathlib import Path as FilePath
from types import SimpleNamespace
from typing import Any

import aiofiles
import ruamel.yaml
import zmq
from fastapi import APIRouter, Body, Path, Request, Response
from fastapi.encoders import jsonable_encoder
from fastapi.params import Depends
from fastapi.responses import JSONResponse, PlainTextResponse, StreamingResponse
from filelock import FileLock, Timeout
from markupsafe import escape
from peewee import SQL, fn, operator
from pydantic import ValidationError

from frigate.api.auth import (
    allow_any_authenticated,
    allow_public,
    get_allowed_cameras_for_filter,
    require_role,
)
from frigate.api.config_util import (
    apply_active_profile,
    publish_camera_section_updates,
    swap_runtime_config,
)
from frigate.api.defs.query.app_query_parameters import AppTimelineHourlyQueryParameters
from frigate.api.defs.request.app_body import (
    AppConfigSetBody,
    GenAIProbeBody,
    MediaSyncBody,
)
from frigate.api.defs.tags import Tags
from frigate.config import (
    CameraConfig,
    FrigateConfig,
    GenAIConfig,
    GenAIProviderEnum,
)
from frigate.config.camera.updater import (
    CameraConfigUpdateEnum,
    CameraConfigUpdateTopic,
)
from frigate.config.env import substitute_frigate_vars
from frigate.const import REDACTED_CREDENTIAL_SENTINEL, REPLAY_CAMERA_PREFIX
from frigate.db.url import (
    has_redacted_password,
    redact_database_url,
    redact_secrets_in_text,
    restore_redacted_password,
)
from frigate.ffmpeg_presets import FFMPEG_HWACCEL_VAAPI, _gpu_selector
from frigate.genai import PROVIDERS, load_providers
from frigate.jobs.media_sync import (
    get_current_media_sync_job,
    get_media_sync_job_by_id,
    start_media_sync_job,
)
from frigate.log import apply_log_levels
from frigate.models import Event, Timeline
from frigate.stats.filter import filter_stats_for_cameras
from frigate.stats.prometheus import get_metrics, update_metrics
from frigate.types import JobStatusTypesEnum
from frigate.util.builtin import (
    clean_camera_user_pass,
    deep_merge,
    flatten_config_data,
    load_labels,
    process_config_query_string,
    update_yaml_file_bulk,
)
from frigate.util.config import (
    apply_section_update,
    find_config_file,
    redact_credential,
)
from frigate.util.restart_state import RestartStateTracker
from frigate.util.schema import get_config_schema
from frigate.util.services import (
    Go2rtcStreamIssue,
    calculate_camera_recycle_shm_plan,
    find_restricted_go2rtc_exec_changes,
    find_restricted_go2rtc_stream_changes,
    get_nvidia_driver_info,
    process_logs,
    restart_frigate,
    vainfo_hwaccel,
)
from frigate.util.time import get_tz_modifiers
from frigate.version import VERSION

logger = logging.getLogger(__name__)


router = APIRouter(tags=[Tags.app])

# Short timeout for the /genai/probe path. The probe is interactive — fail
# fast on hung providers rather than holding an API worker thread.
_PROBE_TIMEOUT_SECONDS = 10
# Outer cap that returns control to the caller even if the underlying sync
# HTTP call ignores its timeout. The sync work continues in the background
# thread; only the response is bounded.
_PROBE_OUTER_TIMEOUT_SECONDS = 15


@router.get(
    "/", response_class=PlainTextResponse, dependencies=[Depends(allow_public())]
)
def is_healthy():
    return "Frigate is running. Alive and healthy!"


@router.get("/config/schema.json", dependencies=[Depends(allow_public())])
def config_schema(request: Request):
    return JSONResponse(content=get_config_schema(FrigateConfig))


@router.get(
    "/version", response_class=PlainTextResponse, dependencies=[Depends(allow_public())]
)
def version():
    return VERSION


@router.get("/stats", dependencies=[Depends(allow_any_authenticated())])
def stats(
    request: Request,
    allowed_cameras: list[str] = Depends(get_allowed_cameras_for_filter),
):
    stats_data = request.app.stats_emitter.get_latest_stats()

    # Admins see the full snapshot
    if request.headers.get("remote-role") == "admin":
        return JSONResponse(content=stats_data)

    return JSONResponse(
        content=filter_stats_for_cameras(stats_data, set(allowed_cameras))
    )


@router.get("/stats/history", dependencies=[Depends(require_role(["admin"]))])
def stats_history(request: Request, keys: str = None):
    if keys:
        keys = keys.split(",")

    return JSONResponse(content=request.app.stats_emitter.get_stats_history(keys))


@router.get("/metrics", dependencies=[Depends(allow_any_authenticated())])
def metrics(request: Request):
    """Expose Prometheus metrics endpoint and update metrics with latest stats"""
    # Retrieve the latest statistics and update the Prometheus metrics
    stats = request.app.stats_emitter.get_latest_stats()
    # query DB for count of events by camera, label
    event_counts: list[dict[str, Any]] = (
        Event.select(Event.camera, Event.label, fn.COUNT(Event.id).alias("Count"))
        .group_by(Event.camera, Event.label)
        .dicts()
    )

    update_metrics(stats=stats, event_counts=event_counts)
    content, content_type = get_metrics()
    return Response(content=content, media_type=content_type)


@router.get(
    "/genai/models",
    dependencies=[Depends(allow_any_authenticated())],
    summary="List available GenAI models",
    description="Returns available models for each configured GenAI provider.",
)
def genai_models(request: Request):
    return JSONResponse(content=request.app.genai_manager.list_models())


@router.post(
    "/genai/probe",
    dependencies=[Depends(require_role(["admin"]))],
    summary="Probe a GenAI provider without saving config",
    description=(
        "Builds a transient client from the request body and returns its "
        "available models. Used to validate provider credentials in the UI "
        "before saving the configuration."
    ),
)
async def genai_probe(request: Request, body: GenAIProbeBody):
    load_providers()

    provider_cls = PROVIDERS.get(body.provider)
    if not provider_cls:
        return JSONResponse(
            status_code=400,
            content={"success": False, "message": "Unknown provider"},
        )

    api_key = body.api_key
    if api_key == REDACTED_CREDENTIAL_SENTINEL:
        saved_cfg = (
            request.app.frigate_config.genai.get(body.name) if body.name else None
        )
        api_key = saved_cfg.api_key if saved_cfg else None

    # The OpenAI-compatible SDKs accept "timeout" as a constructor kwarg via
    # provider_options; other plugins use GenAIClient.timeout passed below.
    # Don't inject timeout for Gemini — its HttpOptions interprets the value
    # in milliseconds and would clash with the plugin's own default.
    probe_provider_options: dict[str, Any] = dict(body.provider_options or {})
    if body.provider in (GenAIProviderEnum.openai, GenAIProviderEnum.azure_openai):
        probe_provider_options.setdefault("timeout", _PROBE_TIMEOUT_SECONDS)

    try:
        transient_cfg = GenAIConfig(
            provider=body.provider,
            api_key=api_key,
            base_url=body.base_url,
            provider_options=probe_provider_options,
            # model is required by the schema but irrelevant for listing.
            model="probe",
            roles=[],
        )
    except ValidationError:
        logger.exception("GenAI probe: invalid configuration")
        return JSONResponse(
            status_code=400,
            content={"success": False, "message": "Invalid provider configuration"},
        )

    try:
        client = provider_cls(
            transient_cfg,
            timeout=_PROBE_TIMEOUT_SECONDS,
            validate_model=False,
        )
    except Exception:
        logger.exception("GenAI probe: failed to construct client")
        return JSONResponse(
            content={
                "success": False,
                "message": "Failed to connect to provider",
            },
        )

    try:
        models = await asyncio.wait_for(
            asyncio.to_thread(client.list_models),
            timeout=_PROBE_OUTER_TIMEOUT_SECONDS,
        )
    except TimeoutError:
        return JSONResponse(
            content={"success": False, "message": "Probe timed out"},
        )
    except Exception:
        logger.exception("GenAI probe: list_models failed")
        return JSONResponse(
            content={"success": False, "message": "Provider returned no models"},
        )

    if not models:
        return JSONResponse(
            content={
                "success": False,
                "message": (
                    "No models returned. Check the API key, base URL, and "
                    "that the provider is reachable."
                ),
            },
        )

    return JSONResponse(content={"success": True, "models": models})


@router.get("/config", dependencies=[Depends(allow_any_authenticated())])
def config(request: Request):
    config_obj: FrigateConfig = request.app.frigate_config
    config: dict[str, dict[str, Any]] = config_obj.model_dump(
        mode="json", warnings="none", exclude_none=True
    )
    config["detectors"] = {
        name: detector.model_dump(mode="json", warnings="none", exclude_none=True)
        for name, detector in config_obj.detectors.items()
    }

    # remove environment_vars for non-admin users
    if request.headers.get("remote-role") != "admin":
        config.pop("environment_vars", None)

    # redact mqtt credentials
    redact_credential(config["mqtt"], "password")

    # redact proxy secret
    redact_credential(config["proxy"], "auth_secret")

    # redact the database password, keeping the rest of the URL visible
    database_dict = config.get("database", {})
    if database_dict.get("url"):
        database_dict["url"] = redact_database_url(database_dict["url"])

    # redact genai api keys
    for _genai_name, genai_cfg in config.get("genai", {}).items():
        if isinstance(genai_cfg, dict):
            redact_credential(genai_cfg, "api_key")

    for camera_name, camera in request.app.frigate_config.cameras.items():
        camera_dict = config["cameras"][camera_name]

        # redact onvif credentials
        onvif_dict = camera_dict.get("onvif", {})
        if onvif_dict:
            redact_credential(onvif_dict, "password")

        # clean paths
        for input in camera_dict.get("ffmpeg", {}).get("inputs", []):
            input["path"] = clean_camera_user_pass(input["path"])

        # add clean ffmpeg_cmds
        camera_dict["ffmpeg_cmds"] = copy.deepcopy(camera.ffmpeg_cmds)
        for cmd in camera_dict["ffmpeg_cmds"]:
            cmd["cmd"] = clean_camera_user_pass(" ".join(cmd["cmd"]))

        # ensure that zones are relative
        for zone_name, zone in config_obj.cameras[camera_name].zones.items():
            camera_dict["zones"][zone_name]["color"] = zone.color

        # Re-dump profile overrides with exclude_unset so that only
        # explicitly-set fields are returned (not Pydantic defaults).
        # Without this, the frontend merges defaults (e.g. threshold=30)
        # over the camera's actual base values (e.g. threshold=20).
        if camera.profiles:
            for profile_name, profile_config in camera.profiles.items():
                camera_dict.setdefault("profiles", {})[profile_name] = (
                    profile_config.model_dump(
                        mode="json", warnings="none", exclude_unset=True
                    )
                )

        # When a profile is active, the top-level camera sections contain
        # profile-merged (effective) values.  Include the original base
        # configs so the frontend settings can display them separately.
        if (
            config_obj.active_profile is not None
            and request.app.profile_manager is not None
        ):
            base_sections = request.app.profile_manager.get_base_configs_for_api(
                camera_name
            )
            if base_sections:
                camera_dict["base_config"] = base_sections

    # show what was saved, even if a camera still runs with its earlier settings
    for camera_name, sections in _waiting_frame_settings(request).items():
        for section, saved in sections.items():
            config["cameras"][camera_name][section] = deep_merge(
                config["cameras"][camera_name][section], saved, override=True
            )

    # remove go2rtc stream passwords
    go2rtc: dict[str, Any] = config_obj.go2rtc.model_dump(
        mode="json", warnings="none", exclude_none=True
    )
    for stream_name, stream in go2rtc.get("streams", {}).items():
        if stream is None:
            continue
        if isinstance(stream, str):
            cleaned = clean_camera_user_pass(stream)
        else:
            cleaned = []

            for item in stream:
                cleaned.append(clean_camera_user_pass(item))

        config["go2rtc"]["streams"][stream_name] = cleaned

    config["plus"] = {"enabled": request.app.frigate_config.plus_api.is_active()}
    config["model"]["colormap"] = config_obj.model.colormap
    config["model"]["all_attributes"] = config_obj.model.all_attributes
    config["model"]["non_logo_attributes"] = config_obj.model.non_logo_attributes

    # Add model plus data if plus is enabled
    if config["plus"]["enabled"]:
        model_path = config.get("model", {}).get("path")
        if model_path:
            model_json_path = FilePath(model_path).with_suffix(".json")
            try:
                with open(model_json_path) as f:
                    model_plus_data = json.load(f)
                config["model"]["plus"] = model_plus_data
            except FileNotFoundError:
                config["model"]["plus"] = None
            except json.JSONDecodeError:
                config["model"]["plus"] = None
        else:
            config["model"]["plus"] = None

    # use merged labelamp
    for detector_config in config["detectors"].values():
        detector_config["model"]["labelmap"] = (
            request.app.frigate_config.model.merged_labelmap
        )

    return JSONResponse(content=config)


@router.get("/profiles", dependencies=[Depends(allow_any_authenticated())])
def get_profiles(request: Request):
    """List all available profiles and the currently active profile."""
    profile_manager = request.app.profile_manager
    return JSONResponse(content=profile_manager.get_profile_info())


@router.get("/profile/active", dependencies=[Depends(allow_any_authenticated())])
def get_active_profile(request: Request):
    """Get the currently active profile."""
    config_obj: FrigateConfig = request.app.frigate_config
    return JSONResponse(content={"active_profile": config_obj.active_profile})


@router.get("/ffmpeg/presets", dependencies=[Depends(allow_any_authenticated())])
def ffmpeg_presets():
    """Return available ffmpeg preset keys for config UI usage."""
    machine = platform.machine().lower()
    is_arm64 = machine in ("aarch64", "arm64", "armv8", "armv7l")

    if is_arm64:
        hwaccel_presets = [
            "preset-rpi-64-h264",
            "preset-rpi-64-h265",
            "preset-jetson-h264",
            "preset-jetson-h265",
            "preset-rkmpp",
            "preset-vaapi",
        ]
    else:
        hwaccel_presets = [
            "preset-vaapi",
            "preset-intel-qsv-h264",
            "preset-intel-qsv-h265",
            "preset-nvidia",
        ]

    input_presets = [
        "preset-http-jpeg-generic",
        "preset-http-mjpeg-generic",
        "preset-http-reolink",
        "preset-rtmp-generic",
        "preset-rtsp-generic",
        "preset-rtsp-restream",
        "preset-rtsp-restream-low-latency",
        "preset-rtsp-udp",
        "preset-rtsp-blue-iris",
    ]
    record_output_presets = [
        "preset-record-generic",
        "preset-record-generic-audio-copy",
        "preset-record-generic-audio-aac",
        "preset-record-mjpeg",
        "preset-record-jpeg",
        "preset-record-ubiquiti",
    ]

    return JSONResponse(
        content={
            "hwaccel_args": hwaccel_presets,
            "input_args": input_presets,
            "output_args": {
                "record": record_output_presets,
                "detect": [],
            },
        }
    )


@router.get("/config/raw_paths", dependencies=[Depends(require_role(["admin"]))])
def config_raw_paths(request: Request):
    """Admin-only endpoint that returns camera paths and go2rtc streams without credential masking."""
    config_obj: FrigateConfig = request.app.frigate_config

    raw_paths = {"cameras": {}, "go2rtc": {"streams": {}}}

    # Extract raw camera ffmpeg input paths
    for camera_name, camera in config_obj.cameras.items():
        raw_paths["cameras"][camera_name] = {
            "ffmpeg": {
                "inputs": [
                    {"path": input.path, "roles": input.roles}
                    for input in camera.ffmpeg.inputs
                ]
            }
        }

    # Extract raw go2rtc stream URLs
    go2rtc_config = config_obj.go2rtc.model_dump(
        mode="json", warnings="none", exclude_none=True
    )
    for stream_name, stream in go2rtc_config.get("streams", {}).items():
        if stream is None:
            continue
        raw_paths["go2rtc"]["streams"][stream_name] = stream

    return JSONResponse(content=raw_paths)


@router.get("/config/raw", dependencies=[Depends(require_role(["admin"]))])
def config_raw():
    config_file = find_config_file()

    if not os.path.isfile(config_file):
        return JSONResponse(
            content=({"success": False, "message": "Could not find file"}),
            status_code=404,
        )

    with open(config_file) as f:
        raw_config = f.read()
        f.close()

        return JSONResponse(
            content=raw_config, media_type="text/plain", status_code=200
        )


def _go2rtc_config(raw_config: str) -> dict[str, Any]:
    """Load the go2rtc section with the same loader Frigate and go2rtc startup use.

    Raises ruamel.yaml.YAMLError when the config cannot be parsed.
    """
    loaded = ruamel.yaml.YAML().load(raw_config)
    go2rtc = loaded.get("go2rtc") if isinstance(loaded, dict) else None
    return go2rtc if isinstance(go2rtc, dict) else {}


def _restricted_go2rtc_response(
    old_raw_config: str, new_raw_config: str
) -> JSONResponse | None:
    """Reject config changes that add restricted go2rtc sources or options.

    The same sources are rejected by PUT /go2rtc/streams, and go2rtc would
    otherwise load them from the saved config on the next restart.
    """
    try:
        new_go2rtc = _go2rtc_config(new_raw_config)
    except ruamel.yaml.YAMLError:
        logger.warning("Rejected config change that could not be parsed")
        return JSONResponse(
            content={"success": False, "message": "Unable to parse config"},
            status_code=400,
        )

    try:
        old_go2rtc = _go2rtc_config(old_raw_config)
    except ruamel.yaml.YAMLError:
        # with no readable saved config, every source is treated as new
        old_go2rtc = {}

    issues = find_restricted_go2rtc_stream_changes(
        old_go2rtc.get("streams"), new_go2rtc.get("streams")
    )
    exec_keys = find_restricted_go2rtc_exec_changes(old_go2rtc, new_go2rtc)
    if not issues and not exec_keys:
        return None

    messages = []
    if exec_keys:
        messages.append(f"Restricted go2rtc option: {', '.join(exec_keys)}")
    for issue, label in (
        (Go2rtcStreamIssue.restricted, "Restricted go2rtc stream source in"),
        (Go2rtcStreamIssue.unknown_variable, "Unknown variable in go2rtc stream"),
        (
            Go2rtcStreamIssue.invalid_placeholder,
            "Invalid variable placeholder in go2rtc stream",
        ),
    ):
        names = [name for name, found in issues.items() if found == issue]
        if names:
            messages.append(f"{label}: {', '.join(names)}")

    logger.warning("Rejected config change: %s", "; ".join(messages))
    return JSONResponse(
        content={"success": False, "message": "; ".join(messages)},
        status_code=400,
    )


@router.post("/config/save", dependencies=[Depends(require_role(["admin"]))])
def config_save(
    request: Request,
    save_option: str,
    body: Any = Body(media_type="text/plain"),
):
    new_config = body.decode()
    if not new_config:
        return JSONResponse(
            content=(
                {"success": False, "message": "Config with body param is required"}
            ),
            status_code=400,
        )

    # Validate the config schema
    try:
        # Use ruamel to parse and preserve line numbers
        yaml_config = ruamel.yaml.YAML()
        yaml_config.preserve_quotes = True
        full_config = yaml_config.load(StringIO(new_config))

        FrigateConfig.parse_yaml(new_config)

    except ValidationError as e:
        error_message = []

        for error in e.errors():
            error_path = error["loc"]
            current = full_config
            line_number = "Unknown"
            last_line_number = "Unknown"

            try:
                for i, part in enumerate(error_path):
                    key = int(part) if part.isdigit() else part

                    if isinstance(current, ruamel.yaml.comments.CommentedMap):
                        current = current[key]
                    elif isinstance(current, list):
                        current = current[key]

                    if hasattr(current, "lc"):
                        last_line_number = current.lc.line

                    if i == len(error_path) - 1:
                        if hasattr(current, "lc"):
                            line_number = current.lc.line
                        else:
                            line_number = last_line_number

            except Exception:
                line_number = "Unable to determine"

            error_message.append(
                f"Line {line_number}: {' -> '.join(map(str, error_path))} - {error.get('msg', error.get('type', 'Unknown'))}"
            )

        return JSONResponse(
            content=(
                {
                    "success": False,
                    "message": "Your configuration is invalid.\nSee the official documentation at docs.frigate.video.\n\n"
                    + "\n".join(error_message),
                }
            ),
            status_code=400,
        )

    except Exception:
        return JSONResponse(
            content=(
                {
                    "success": False,
                    "message": f"\nYour configuration is invalid.\nSee the official documentation at docs.frigate.video.\n\n{escape(redact_secrets_in_text(traceback.format_exc()))}",
                }
            ),
            status_code=400,
        )

    restart_state = _restart_state(request)
    config_file = find_config_file()

    try:
        with FileLock(f"{config_file}.lock", timeout=5):
            error_response = _write_raw_config(config_file, new_config, restart_state)
    except Timeout:
        return JSONResponse(
            content=(
                {
                    "success": False,
                    "message": "Another process is currently updating the config. Please try again in a few seconds.",
                }
            ),
            status_code=400,
        )
    except OSError:
        # the lock file is next to the config file, which is then not writable
        error_response = _config_not_writable_response()

    if error_response is not None:
        return error_response

    if save_option == "restart":
        try:
            restart_frigate()
        except Exception as e:
            logging.error(f"Error restarting Frigate: {e}")
            # the saved config is still waiting for a restart
            _record_raw_config_pending(request, restart_state)
            return JSONResponse(
                content=(
                    {
                        "success": True,
                        "message": "Config successfully saved, unable to restart Frigate",
                    }
                ),
                status_code=200,
            )

        return JSONResponse(
            content=(
                {
                    "success": True,
                    "message": "Config successfully saved, restarting (this can take up to one minute)...",
                }
            ),
            status_code=200,
        )
    else:
        _record_raw_config_pending(request, restart_state)
        return JSONResponse(
            content=({"success": True, "message": "Config successfully saved."}),
            status_code=200,
        )


def _config_not_writable_response() -> JSONResponse:
    return JSONResponse(
        content=(
            {
                "success": False,
                "message": "Could not write config file, be sure that Frigate has write permission on the config file.",
            }
        ),
        status_code=400,
    )


def _write_raw_config(
    config_file: str, new_config: str, restart_state: RestartStateTracker | None
) -> JSONResponse | None:
    """Replace the config file, the caller has to hold its lock.

    Args:
        config_file: Path of the config file
        new_config: Validated content to write
        restart_state: Tracker that must not report this write as an outside edit

    Returns:
        A response if the config was not written, otherwise None
    """
    try:
        with open(config_file) as f:
            old_raw_config = f.read()
    except OSError:
        old_raw_config = ""

    restricted_response = _restricted_go2rtc_response(old_raw_config, new_config)
    if restricted_response is not None:
        return restricted_response

    # Save the config to file
    try:
        with open(config_file, "w") as f:
            f.write(new_config)
            f.close()
    except Exception:
        return _config_not_writable_response()

    if restart_state is not None:
        restart_state.update_known_config_fingerprint(old_raw_config)

    return None


def _restart_state(request: Request) -> RestartStateTracker | None:
    """Return the app's restart state tracker, None when it isn't set up."""
    return getattr(request.app, "restart_state", None)


def _record_raw_config_pending(
    request: Request, restart_state: RestartStateTracker | None
) -> None:
    """Record a raw config save from the config editor as waiting for a restart."""
    if restart_state is None:
        return

    restart_state.record_pending(
        ["raw_config"],
        updated_by=request.headers.get("remote-user"),
        source="config_save",
    )


DATABASE_URL_KEY = "database.url"


class MaskedDatabaseUrlError(ValueError):
    """A database URL holds the redacted password and it cannot be restored."""


class MaskedCameraPathError(ValueError):
    """A camera ffmpeg input holds masked credentials that cannot be restored."""


def _raw_database_url(raw_config: str) -> str | None:
    """Return database.url as written in the config file, before substitution.

    Returns:
        The raw value, an empty string when it is not set, or None when the
        file cannot be read
    """
    try:
        data = ruamel.yaml.YAML(typ="safe", pure=True).load(raw_config)
    except ruamel.yaml.YAMLError:
        return None

    if not isinstance(data, dict):
        return ""

    database = data.get("database")

    if not isinstance(database, dict):
        return ""

    url = database.get("url")
    return url if isinstance(url, str) else ""


def _drop_masked_database_url(
    updates: dict, config: FrigateConfig, raw_url: str | None = ""
) -> dict:
    """Keep the real database password when the redacted URL is sent back.

    /config replaces the password in database.url with a placeholder, so the
    settings UI sends that placeholder back when other database fields are
    edited. A URL that is unchanged is dropped, which keeps the saved YAML
    value, including any environment variable placeholder. When only other
    parts of the URL changed, the real password is put back. When that would
    copy a password taken from an environment variable into the file, or
    there is no password to restore, the update is rejected instead.

    Args:
        updates: Flattened config updates
        config: The running config, holding the real URL
        raw_url: database.url as written in the config file, None if unknown

    Returns:
        The updates to apply

    Raises:
        MaskedDatabaseUrlError: When the placeholder cannot be replaced
    """
    if DATABASE_URL_KEY not in updates:
        return updates

    current_url = config.database.url
    incoming_url = updates[DATABASE_URL_KEY]

    if current_url and incoming_url in (current_url, redact_database_url(current_url)):
        return {k: v for k, v in updates.items() if k != DATABASE_URL_KEY}

    if not isinstance(incoming_url, str) or not has_redacted_password(incoming_url):
        return updates

    if not current_url:
        raise MaskedDatabaseUrlError("database.url holds a redacted password")

    if raw_url is None or "{FRIGATE_" in raw_url:
        raise MaskedDatabaseUrlError(
            "database.url password comes from an environment variable"
        )

    restored_url = restore_redacted_password(incoming_url, current_url)

    if restored_url is None:
        raise MaskedDatabaseUrlError("database.url has no password to restore")

    return {**updates, DATABASE_URL_KEY: restored_url}


def _has_masked_camera_credentials(path: str) -> bool:
    """Return True when a camera stream URL still holds masked credentials."""
    return "://*:*@" in path or "user=*&password=*" in path


def _raw_camera_input_paths(raw_config: str) -> dict[str, list[str | None]] | None:
    """Return each camera's raw ffmpeg input paths from YAML before substitution.

    Returns None when raw_config cannot be parsed as YAML.
    """
    try:
        data = ruamel.yaml.YAML(typ="safe", pure=True).load(raw_config)
    except ruamel.yaml.YAMLError:
        return None

    if not isinstance(data, dict):
        return {}

    cameras = data.get("cameras")
    if not isinstance(cameras, dict):
        return {}

    result: dict[str, list[str | None]] = {}
    for camera_name, camera_cfg in cameras.items():
        if not isinstance(camera_name, str) or not isinstance(camera_cfg, dict):
            continue
        ffmpeg_cfg = camera_cfg.get("ffmpeg")
        if not isinstance(ffmpeg_cfg, dict):
            continue
        inputs = ffmpeg_cfg.get("inputs")
        if not isinstance(inputs, list):
            continue
        result[camera_name] = [
            inp.get("path")
            if isinstance(inp, dict) and isinstance(inp.get("path"), str)
            else None
            for inp in inputs
        ]
    return result


def _resolve_camera_path_for_yaml(
    raw_paths: list[str | None] | None,
    matched_index: int,
    expanded_path: str,
) -> str:
    """Preserve `{FRIGATE_*}` templates when restoring a camera input path to YAML."""
    if not raw_paths:
        return expanded_path

    candidates: list[str | None] = []
    if 0 <= matched_index < len(raw_paths):
        candidates.append(raw_paths[matched_index])
    candidates.extend(
        path for idx, path in enumerate(raw_paths) if idx != matched_index
    )
    for candidate in candidates:
        if not isinstance(candidate, str) or "{FRIGATE_" not in candidate:
            continue
        try:
            if substitute_frigate_vars(candidate) == expanded_path:
                return candidate
        except (KeyError, ValueError):
            continue

    return expanded_path


def _restore_masked_camera_paths(
    config_data: dict,
    config: FrigateConfig,
    raw_camera_paths: dict[str, list[str | None]] | None = None,
    *,
    require_raw_yaml: bool = False,
) -> None:
    """Substitute incoming `*:*` masked credentials with the saved ones.

    The /config response masks ffmpeg input credentials, so the settings UI
    sends the masked path back when sibling fields (e.g. hwaccel_args) are
    edited. Unique masked paths match by masked content (preferring the
    current index on ties). Duplicate masked paths match by `(masked_path,
    roles)` and require unchanged positions when roles are also identical.
    When `raw_camera_paths` is provided (file-backed config_set), any
    `{FRIGATE_*}` placeholder template in YAML that expands to the matched
    in-memory path is preserved rather than writing resolved secrets to disk.
    When `require_raw_yaml` is True, raises MaskedCameraPathError if the raw
    YAML paths for that camera cannot be read from disk so expanded secrets are
    never silently written back. Mutates `config_data` in place.
    """
    cameras = config_data.get("cameras")
    if not isinstance(cameras, dict):
        return

    for camera_name, camera_data in cameras.items():
        if not isinstance(camera_data, dict):
            continue
        ffmpeg_data = camera_data.get("ffmpeg")
        if not isinstance(ffmpeg_data, dict):
            continue
        inputs = ffmpeg_data.get("inputs")
        if not isinstance(inputs, list):
            continue
        existing = config.cameras.get(camera_name)
        existing_inputs = existing.ffmpeg.inputs if existing is not None else []
        existing_paths = [inp.path for inp in existing_inputs]
        existing_masked = [clean_camera_user_pass(p) for p in existing_paths]
        existing_roles = [
            frozenset(str(getattr(r, "value", r)) for r in inp.roles)
            for inp in existing_inputs
        ]
        existing_dup_indices: dict[str, list[int]] = {}
        for orig_idx, masked_candidate in enumerate(existing_masked):
            existing_dup_indices.setdefault(masked_candidate, []).append(orig_idx)

        incoming_dup_indices: dict[str, list[int]] = {}
        for idx, inp in enumerate(inputs):
            if not isinstance(inp, dict):
                continue
            cand_path = inp.get("path")
            if isinstance(cand_path, str) and _has_masked_camera_credentials(cand_path):
                incoming_dup_indices.setdefault(cand_path, []).append(idx)

        used_indices: set[int] = set()
        for index, input_obj in enumerate(inputs):
            if not isinstance(input_obj, dict):
                continue
            path = input_obj.get("path")
            if not isinstance(path, str):
                continue
            if not _has_masked_camera_credentials(path):
                continue

            matched_index: int | None = None
            dup_orig_indices = existing_dup_indices.get(path, [])
            if len(dup_orig_indices) > 1:
                if len(incoming_dup_indices.get(path, [])) != len(dup_orig_indices):
                    raise MaskedCameraPathError(
                        "Enter the stream credentials again when removing or adding duplicate masked camera paths"
                    )
                raw_roles = input_obj.get("roles")
                incoming_roles = (
                    frozenset(str(r) for r in raw_roles)
                    if isinstance(raw_roles, list)
                    else None
                )
                role_matches = [
                    i
                    for i in dup_orig_indices
                    if incoming_roles is not None
                    and existing_roles[i] == incoming_roles
                ]
                if len(role_matches) == 1 and role_matches[0] not in used_indices:
                    matched_index = role_matches[0]
                elif (
                    len(role_matches) > 1
                    and incoming_dup_indices.get(path) == dup_orig_indices
                    and index in role_matches
                    and index not in used_indices
                ):
                    matched_index = index
                else:
                    raise MaskedCameraPathError(
                        "Enter the stream credentials again when changing roles or reordering duplicate masked camera paths"
                    )
            elif (
                index < len(existing_masked)
                and index not in used_indices
                and existing_masked[index] == path
            ):
                matched_index = index
            else:
                for orig_idx, masked_candidate in enumerate(existing_masked):
                    if orig_idx not in used_indices and masked_candidate == path:
                        matched_index = orig_idx
                        break

            if matched_index is None:
                raise MaskedCameraPathError(
                    "Enter the stream credentials again when changing or cloning a masked camera path"
                )

            if require_raw_yaml and (
                raw_camera_paths is None or camera_name not in raw_camera_paths
            ):
                raise MaskedCameraPathError(
                    "Enter the stream credentials again because the saved camera config could not be read from disk"
                )

            input_obj["path"] = (
                _resolve_camera_path_for_yaml(
                    raw_camera_paths.get(camera_name),
                    matched_index,
                    existing_paths[matched_index],
                )
                if raw_camera_paths is not None
                else existing_paths[matched_index]
            )
            used_indices.add(matched_index)


def _waiting_frame_settings(request: Request) -> dict[str, dict[str, dict[str, Any]]]:
    """Return the settings that wait for a camera restart, by camera and section."""
    frame_settings = getattr(request.app, "frame_settings", None)
    return {} if frame_settings is None else frame_settings.waiting


def _waits_for_camera_restart(request: Request, key: str) -> bool:
    """Return whether a camera still runs with the earlier value of a key."""
    parts = key.split(".")

    if len(parts) < 4 or parts[0] != "cameras":
        return False

    camera, path = parts[1], parts[2:]

    # settings of the active profile wait like those of the camera
    if path[0] == "profiles":
        if path[1] != request.app.frigate_config.active_profile:
            return False
        path = path[2:]

    waiting: Any = _waiting_frame_settings(request).get(camera, {})

    for part in path:
        if not isinstance(waiting, dict) or part not in waiting:
            return False
        waiting = waiting[part]

    return bool(path)


def _allocated_shm_slots(request: Request) -> dict[str, Any]:
    """Return the frame slots that cameras use, as arguments for the SHM plan.

    The camera maintainer plans with the same numbers. An estimate could allow a
    recycle that it then refuses, after the other processes already changed.
    """
    maintainer = getattr(request.app, "camera_maintainer", None)

    if maintainer is None:
        return {}

    return {
        "current_camera_counts": dict(maintainer.camera_shm_counts),
        "default_slot_count": maintainer.shm_count or None,
    }


def _plan_camera_recycles(
    request: Request,
    old_config: FrigateConfig,
    config: FrigateConfig,
    recycled_cameras: list[str],
) -> dict[str, dict[str, Any]]:
    """Plan the shared memory of cameras that are recycled one after another.

    Follows what the camera maintainer does later. If it refused a camera that
    was allowed here, the other processes would already read the new size.

    Args:
        request: Request of the config change
        old_config: Config the cameras run with
        config: Config with the wanted settings
        recycled_cameras: Cameras to recycle, in the order they are published

    Returns:
        The plan of every recycled camera
    """
    slots = _allocated_shm_slots(request)
    default_slots = slots.get("default_slot_count")
    counts: dict[str, int] = dict(slots.get("current_camera_counts", {}))
    # all others keep their frames, even if a new size waits or the camera is
    # no longer in the config
    cameras = {
        **config.cameras,
        **old_config.cameras,
        **{name: config.cameras[name] for name in recycled_cameras},
    }
    plans: dict[str, dict[str, Any]] = {}
    added_bytes = 0

    def disk_usage(path: str) -> SimpleNamespace:
        usage = shutil.disk_usage(path)
        return SimpleNamespace(
            total=usage.total,
            used=usage.used + added_bytes,
            free=max(0, usage.free - added_bytes),
        )

    def frame_bytes(camera: CameraConfig) -> int:
        return int(camera.detect.width * camera.detect.height * 1.5)

    for name in recycled_cameras:
        plan = dict(
            calculate_camera_recycle_shm_plan(
                SimpleNamespace(cameras=cameras, birdseye=config.birdseye),
                name,
                old_config=old_config,
                current_camera_counts=counts,
                default_slot_count=default_slots,
                disk_usage_fn=disk_usage,
            )
        )
        plans[name] = plan
        old_camera = old_config.cameras.get(name)

        if not plan.get("feasible"):
            # it keeps its frames, so the next cameras can use the space
            if old_camera is not None:
                cameras[name] = old_camera
            continue

        new_slots = int(plan.get("shm_frame_count", 0))
        added = new_slots * frame_bytes(config.cameras[name])

        if old_camera is not None:
            old_slots = counts.get(name, default_slots or 0)
            added -= old_slots * frame_bytes(old_camera)

        added_bytes += max(0, added)
        counts[name] = new_slots

    return plans


def _config_set_in_memory(request: Request, body: AppConfigSetBody) -> JSONResponse:
    """Apply config changes in-memory only, without writing to YAML.

    Used for temporary config changes like debug replay camera tuning.
    Updates the in-memory Pydantic config and publishes ZMQ updates,
    bypassing YAML parsing entirely.
    """
    try:
        updates = {}
        if body.config_data:
            try:
                _restore_masked_camera_paths(
                    body.config_data, request.app.frigate_config
                )
            except MaskedCameraPathError:
                logger.warning(
                    "Rejected an in-memory camera update holding masked credentials"
                )
                return JSONResponse(
                    content={
                        "success": False,
                        "message": "Enter the stream credentials again when changing or cloning a masked camera path",
                    },
                    status_code=400,
                )
            updates = flatten_config_data(body.config_data)
            updates = {k: ("" if v is None else v) for k, v in updates.items()}
            # Drop any field whose value is still the redaction sentinel
            updates = {
                k: v for k, v in updates.items() if v != REDACTED_CREDENTIAL_SENTINEL
            }
            updates = _drop_masked_database_url(updates, request.app.frigate_config)

        if not updates:
            return JSONResponse(
                content={"success": False, "message": "No configuration data provided"},
                status_code=400,
            )

        config: FrigateConfig = request.app.frigate_config

        # Group flat key paths into nested per-camera, per-section dicts
        grouped: dict[str, dict[str, dict]] = {}
        for key_path, value in updates.items():
            parts = key_path.split(".")
            if len(parts) < 3 or parts[0] != "cameras":
                continue

            cam, section = parts[1], parts[2]
            grouped.setdefault(cam, {}).setdefault(section, {})

            # Build nested dict from remaining path (e.g. "filters.person.threshold")
            target = grouped[cam][section]
            for part in parts[3:-1]:
                target = target.setdefault(part, {})
            if len(parts) > 3:
                target[parts[-1]] = value
            elif isinstance(value, dict):
                grouped[cam][section] = deep_merge(
                    grouped[cam][section], value, override=True
                )
            else:
                grouped[cam][section] = value

        # Try a detect resize of a regular camera on a copy, so nothing changes
        # if it does not fit into SHM. Replay cameras keep their existing
        # in-memory tuning path unchanged.
        if body.update_topic and body.update_topic.startswith("config/cameras/"):
            topic_parts = body.update_topic.split("/")
            if (
                len(topic_parts) == 4
                and topic_parts[3] == "detect"
                and not topic_parts[2].startswith(REPLAY_CAMERA_PREFIX)
            ):
                camera = topic_parts[2]
                target_cam = config.cameras.get(camera)
                detect_update = grouped.get(camera, {}).get("detect")
                if target_cam is not None and detect_update:
                    resized_cam = target_cam.model_copy(deep=True)
                    err = apply_section_update(resized_cam, "detect", detect_update)
                    if err is not None:
                        return JSONResponse(
                            content={"success": False, "message": err},
                            status_code=400,
                        )

                    shm_plan = calculate_camera_recycle_shm_plan(
                        SimpleNamespace(
                            cameras={**config.cameras, camera: resized_cam},
                            birdseye=config.birdseye,
                        ),
                        camera,
                        old_config=config,
                        **_allocated_shm_slots(request),
                    )
                    if not shm_plan.get("feasible"):
                        return JSONResponse(
                            content={
                                "success": True,
                                "message": "Config not applied in-memory, save it and restart to apply",
                                "requires_restart": True,
                                "restart_reason": str(
                                    shm_plan.get("reason")
                                    or "Insufficient /dev/shm for recycle"
                                ),
                            },
                            status_code=200,
                        )

        # Apply each section update
        for cam_name, sections in grouped.items():
            camera_config = config.cameras.get(cam_name)
            if not camera_config:
                return JSONResponse(
                    content={
                        "success": False,
                        "message": f"Camera '{cam_name}' not found",
                    },
                    status_code=400,
                )

            for section_name, update in sections.items():
                err = apply_section_update(camera_config, section_name, update)
                if err is not None:
                    return JSONResponse(
                        content={"success": False, "message": err},
                        status_code=400,
                    )

        # Publish ZMQ updates so processing threads pick up changes
        if body.update_topic and body.update_topic.startswith("config/cameras/"):
            _, _, camera, field = body.update_topic.split("/")
            settings = getattr(config.cameras.get(camera, None), field, None)

            if settings is not None:
                request.app.config_publisher.publish_update(
                    CameraConfigUpdateTopic(CameraConfigUpdateEnum[field], camera),
                    settings,
                )

                # detect resize also republishes motion + objects so other
                # processes pick up the rebuilt masks, and fires refresh so
                # the camera maintainer recycles the camera process to pick
                # up the new ffmpeg cmd / SHM sizing
                if field == "detect":
                    cam_cfg = config.cameras.get(camera)
                    if cam_cfg is not None:
                        request.app.frame_settings.camera_recycled(
                            camera, cam_cfg, grouped.get(camera, {}).get("detect", {})
                        )
                        if cam_cfg.motion is not None:
                            request.app.config_publisher.publish_update(
                                CameraConfigUpdateTopic(
                                    CameraConfigUpdateEnum.motion, camera
                                ),
                                cam_cfg.motion,
                            )
                        request.app.config_publisher.publish_update(
                            CameraConfigUpdateTopic(
                                CameraConfigUpdateEnum.objects, camera
                            ),
                            cam_cfg.objects,
                        )
                        if cam_cfg.zones:
                            request.app.config_publisher.publish_update(
                                CameraConfigUpdateTopic(
                                    CameraConfigUpdateEnum.zones, camera
                                ),
                                cam_cfg.zones,
                            )
                        request.app.config_publisher.publish_update(
                            CameraConfigUpdateTopic(
                                CameraConfigUpdateEnum.refresh, camera
                            ),
                            cam_cfg,
                        )

        return JSONResponse(
            content={"success": True, "message": "Config applied in-memory"},
            status_code=200,
        )
    except Exception as e:
        logger.error(f"Error applying config in-memory: {e}")
        return JSONResponse(
            content={"success": False, "message": "Error applying config"},
            status_code=500,
        )


# Global config paths that require a full Frigate restart and must never be
# hot-reloaded even if a client passes requires_restart=0.
_TIER3_RESTART_PATHS: tuple[tuple[str, ...], ...] = (
    ("semantic_search", "enabled"),
    ("semantic_search", "model"),
    ("semantic_search", "model_size"),
    ("semantic_search", "device"),
    ("semantic_search", "reindex"),
    ("face_recognition", "model_size"),
    ("face_recognition", "device"),
    ("lpr", "model_size"),
    ("lpr", "device"),
    ("detect", "width"),
    ("detect", "height"),
    ("detect", "fps"),
    ("motion", "frame_height"),
    # database.pool.hnsw_ef_search is left out because it is applied live
    ("database", "engine"),
    ("database", "url"),
    ("database", "path"),
    ("database", "sqlite_import"),
    ("database", "sqlite", "cache_size_mb"),
    ("database", "sqlite", "vector_index_idle_unload"),
    ("database", "sqlite", "vacuum"),
    ("database", "pool", "max_connections"),
    ("database", "pool", "stale_timeout"),
    ("database", "pool", "statement_timeout_ms"),
    ("database", "pool", "maintenance_statement_timeout_ms"),
)

# sections whose changes are checked field by field for a needed restart
_TIER3_SECTIONS = frozenset(
    {path[0] for path in _TIER3_RESTART_PATHS} | {"audio_transcription"}
)

_CAMERA_DETECT_RECYCLE_FIELDS: tuple[str, ...] = ("width", "height", "fps")
_CAMERA_MOTION_RECYCLE_FIELDS: tuple[str, ...] = ("frame_height",)


def _get_nested_attr(obj: Any, path: tuple[str, ...]) -> tuple[bool, Any]:
    """Read a nested attribute chain safely, returning (found, value)."""
    current = obj
    for part in path:
        if current is None or not hasattr(current, part):
            return False, None
        current = getattr(current, part)
    return True, current


def _find_tier3_restart_keys(
    old_config: FrigateConfig | None,
    new_config: FrigateConfig,
    update_keys: Any,
) -> list[str]:
    """Return dotted Tier-3 paths that were updated and actually changed."""
    keys_list = list(update_keys)
    flagged: list[str] = []

    def _add_once(dotted: str) -> None:
        if dotted not in flagged:
            flagged.append(dotted)

    for path in _TIER3_RESTART_PATHS:
        dotted = ".".join(path)
        # resetting a parent, such as a whole section, touches the path too
        touched = any(
            key == dotted
            or key.startswith(f"{dotted}.")
            or dotted.startswith(f"{key}.")
            for key in keys_list
        )
        if not touched:
            continue

        if old_config is None:
            _add_once(dotted)
            continue

        old_found, old_val = _get_nested_attr(old_config, path)
        new_found, new_val = _get_nested_attr(new_config, path)
        if not old_found or not new_found or old_val != new_val:
            _add_once(dotted)

    # Global audio_transcription model/device/config changes require restart.
    audio_keys = [
        key
        for key in keys_list
        if key == "audio_transcription" or key.startswith("audio_transcription.")
    ]
    for key in audio_keys:
        parts = tuple(key.split("."))
        if old_config is None:
            _add_once(key)
            continue
        old_found, old_val = _get_nested_attr(old_config, parts)
        new_found, new_val = _get_nested_attr(new_config, parts)
        if not old_found or not new_found or old_val != new_val:
            _add_once(key)

    return flagged


def _tier3_blocks_topic(tier3_keys: list[str], topic: str | None) -> bool:
    """Return True if any Tier-3 guarded change blocks publishing topic."""
    if not topic:
        return False
    prefix_map = {
        "config/semantic_search": "semantic_search.",
        "config/face_recognition": "face_recognition.",
        "config/lpr": "lpr.",
        "config/audio_transcription": "audio_transcription",
        "config/detect": "detect.",
        "config/motion": "motion.",
        "config/cameras/*/detect": "detect.",
        "config/cameras/*/motion": "motion.",
    }
    guard_prefix = prefix_map.get(topic)
    if guard_prefix is None:
        return False
    return any(
        key == guard_prefix or key.startswith(guard_prefix) for key in tier3_keys
    )


def _find_camera_recycle_targets(
    old_config: FrigateConfig | None,
    new_config: FrigateConfig,
    update_keys: Any,
    update_topic: str | None,
    requires_restart: int,
) -> dict[str, set[str]]:
    """Return {camera: {touched sections}} for B3b-1 camera recycle updates."""
    targets: dict[str, set[str]] = {}
    if requires_restart != 0:
        return targets

    def _record(cam: str, section: str) -> None:
        if cam in new_config.cameras:
            targets.setdefault(cam, set()).add(section)

    for key in update_keys:
        parts = key.split(".")
        if len(parts) < 3 or parts[0] != "cameras":
            continue
        cam, section = parts[1], parts[2]
        if cam not in new_config.cameras:
            continue

        old_cam = old_config.cameras.get(cam) if old_config else None
        new_cam = new_config.cameras[cam]

        if section == "detect":
            if len(parts) >= 4 and parts[3] in _CAMERA_DETECT_RECYCLE_FIELDS:
                field = parts[3]
                if old_cam is None or getattr(old_cam.detect, field, None) != getattr(
                    new_cam.detect, field, None
                ):
                    _record(cam, "detect")
            elif len(parts) == 3:
                if old_cam is None or any(
                    getattr(old_cam.detect, f, None) != getattr(new_cam.detect, f, None)
                    for f in _CAMERA_DETECT_RECYCLE_FIELDS
                ):
                    _record(cam, "detect")
        elif section == "motion":
            if len(parts) >= 4 and parts[3] in _CAMERA_MOTION_RECYCLE_FIELDS:
                field = parts[3]
                if (
                    old_cam is None
                    or old_cam.motion is None
                    or new_cam.motion is None
                    or getattr(old_cam.motion, field, None)
                    != getattr(new_cam.motion, field, None)
                ):
                    _record(cam, "motion")
            elif len(parts) == 3:
                if (
                    old_cam is None
                    or old_cam.motion is None
                    or new_cam.motion is None
                    or any(
                        getattr(old_cam.motion, f, None)
                        != getattr(new_cam.motion, f, None)
                        for f in _CAMERA_MOTION_RECYCLE_FIELDS
                    )
                ):
                    _record(cam, "motion")

    return targets


def _find_camera_mqtt_targets(
    new_config: FrigateConfig,
    update_keys: Any,
    update_topic: str | None,
    requires_restart: int,
) -> set[str]:
    """Return camera names whose camera-level mqtt config should be republished."""
    targets: set[str] = set()
    if update_topic and update_topic.startswith("config/cameras/"):
        parts = update_topic.split("/")
        if len(parts) == 4 and parts[3] == "mqtt":
            if parts[2] == "*":
                targets.update(new_config.cameras.keys())
            elif parts[2] in new_config.cameras:
                targets.add(parts[2])

    if requires_restart == 0:
        for key in update_keys:
            parts = key.split(".")
            if len(parts) >= 3 and parts[0] == "cameras" and parts[2] == "mqtt":
                if parts[1] in new_config.cameras:
                    targets.add(parts[1])

    return targets


def _apply_zero_restart_hot_reload(
    request: Request,
    config: FrigateConfig,
    update_keys: Any,
    update_topic: str | None,
    requires_restart: int,
    published_topics: set[str],
    old_config: FrigateConfig | None = None,
    tier3_keys: list[str] | None = None,
    recycle_targets: dict[str, set[str]] | None = None,
    shm_plans: dict[str, dict[str, Any]] | None = None,
    defer_mqtt_reload: bool = False,
) -> tuple[list[str], str | None]:
    """Apply and broadcast Tier-2/B3b zero-restart settings after config swap.

    Returns:
        (pending_keys, restart_reason) where pending_keys lists exact config
        keys that still require a restart after SHM fallback or Tier-3 guards.
    """
    keys_list = list(update_keys)
    config_publisher = getattr(request.app, "config_publisher", None)
    publisher = getattr(config_publisher, "publisher", None)
    effective_tier3 = (
        _find_tier3_restart_keys(old_config, config, keys_list)
        if tier3_keys is None
        else tier3_keys
    )
    restart_reasons: list[str] = []
    pending_keys: list[str] = []

    def _add_pending_key(key: str) -> None:
        if key not in pending_keys:
            pending_keys.append(key)

    def _touches_prefix(prefix: str) -> bool:
        return any(key == prefix or key.startswith(f"{prefix}.") for key in keys_list)

    def _publish_once(topic: str, settings: Any) -> bool:
        if topic in published_topics:
            return False
        if publisher is not None:
            publisher.publish(topic, settings)
        published_topics.add(topic)
        return True

    def _publish_camera_once(
        update_type: CameraConfigUpdateEnum, camera: str, settings: Any
    ) -> None:
        topic = CameraConfigUpdateTopic(update_type, camera)
        if topic.topic in published_topics:
            return
        if config_publisher is not None:
            config_publisher.publish_update(topic, settings)
        published_topics.add(topic.topic)

    if update_topic == "config/logger" or (
        requires_restart == 0 and _touches_prefix("logger")
    ):
        apply_log_levels(
            config.logger.default.value,
            {name: level.value for name, level in config.logger.logs.items()},
        )
        _publish_once("config/logger", config.logger)

    if update_topic in ("config/database", "config/database/pool") or (
        requires_restart == 0 and _touches_prefix("database.pool.hnsw_ef_search")
    ):
        database = getattr(request.app, "frigate_database", None)
        set_ef_search = getattr(database, "set_hnsw_ef_search", None)
        if callable(set_ef_search):
            set_ef_search(config.database.pool.hnsw_ef_search)
        _publish_once("config/database/pool", config.database.pool)

    # B3b-3: Tier-3 guarded semantic_search / face_recognition / lpr / bird.
    if effective_tier3:
        restart_reasons.append(f"Restart required for: {', '.join(effective_tier3)}")
        for key in effective_tier3:
            _add_pending_key(key)
        for section in (
            "semantic_search",
            "face_recognition",
            "lpr",
            "audio_transcription",
            "detect",
            "motion",
        ):
            if _tier3_blocks_topic(effective_tier3, f"config/{section}"):
                for key in keys_list:
                    if key == section or key.startswith(f"{section}."):
                        _add_pending_key(key)

    if not _tier3_blocks_topic(effective_tier3, "config/semantic_search"):
        if update_topic == "config/semantic_search" or (
            requires_restart == 0
            and _touches_prefix("semantic_search.text_model_idle_unload")
        ):
            _publish_once("config/semantic_search", config.semantic_search)

    if not _tier3_blocks_topic(effective_tier3, "config/face_recognition"):
        if update_topic == "config/face_recognition" or (
            requires_restart == 0 and _touches_prefix("face_recognition")
        ):
            if (
                _publish_once("config/face_recognition", config.face_recognition)
                and config_publisher is not None
            ):
                publish_camera_section_updates(
                    request.app, config, CameraConfigUpdateEnum.face_recognition
                )

    if not _tier3_blocks_topic(effective_tier3, "config/lpr"):
        if update_topic == "config/lpr" or (
            requires_restart == 0 and _touches_prefix("lpr")
        ):
            if _publish_once("config/lpr", config.lpr) and config_publisher is not None:
                publish_camera_section_updates(
                    request.app, config, CameraConfigUpdateEnum.lpr
                )

    if update_topic == "config/classification" or (
        requires_restart == 0 and _touches_prefix("classification")
    ):
        _publish_once("config/classification", config.classification)

    if update_topic == "config/telemetry" or (
        requires_restart == 0 and _touches_prefix("telemetry")
    ):
        _publish_once("config/telemetry", config.telemetry)

    if update_topic == "config/ui" or (requires_restart == 0 and _touches_prefix("ui")):
        _publish_once("config/ui", config.ui)

    # B3b-2: Global MQTT reload and camera-level MQTT updates.
    if update_topic == "config/mqtt" or (
        requires_restart == 0 and _touches_prefix("mqtt")
    ):
        if not defer_mqtt_reload:
            dispatcher = getattr(request.app, "dispatcher", None)
            reload_mqtt_fn = getattr(dispatcher, "reload_mqtt", None)
            if callable(reload_mqtt_fn):
                reload_mqtt_fn(config)
        _publish_once("config/mqtt", config.mqtt)

    for cam in sorted(
        _find_camera_mqtt_targets(config, keys_list, update_topic, requires_restart)
    ):
        cam_cfg = config.cameras.get(cam)
        if cam_cfg is not None and cam_cfg.mqtt is not None:
            _publish_camera_once(CameraConfigUpdateEnum.mqtt, cam, cam_cfg.mqtt)

    # B3b-1: Single regular camera detect.{width,height,fps} & motion.frame_height.
    effective_recycle_targets = (
        _find_camera_recycle_targets(
            old_config, config, keys_list, update_topic, requires_restart
        )
        if recycle_targets is None
        else recycle_targets
    )
    for cam, sections in sorted(effective_recycle_targets.items()):
        cam_cfg = config.cameras.get(cam)
        if cam_cfg is None:
            continue
        if shm_plans is not None and cam in shm_plans:
            shm_plan = shm_plans[cam]
        else:
            shm_plan = dict(
                calculate_camera_recycle_shm_plan(config, cam, old_config=old_config)
            )
        if shm_plan.get("feasible"):
            if "detect" in sections:
                _publish_camera_once(CameraConfigUpdateEnum.detect, cam, cam_cfg.detect)
            if cam_cfg.motion is not None:
                _publish_camera_once(CameraConfigUpdateEnum.motion, cam, cam_cfg.motion)
            _publish_camera_once(CameraConfigUpdateEnum.objects, cam, cam_cfg.objects)
            if cam_cfg.zones:
                _publish_camera_once(CameraConfigUpdateEnum.zones, cam, cam_cfg.zones)
            _publish_camera_once(CameraConfigUpdateEnum.refresh, cam, cam_cfg)
        else:
            reason = str(shm_plan.get("reason") or "Insufficient /dev/shm for recycle")
            restart_reasons.append(reason)
            cam_prefixes = (
                f"cameras.{cam}.detect",
                f"cameras.{cam}.motion",
            )
            for key in keys_list:
                if any(
                    key == prefix or key.startswith(f"{prefix}.")
                    for prefix in cam_prefixes
                ):
                    _add_pending_key(key)

    if restart_reasons:
        return pending_keys, "; ".join(restart_reasons)
    return [], None


@router.put("/config/set", dependencies=[Depends(require_role(["admin"]))])
def config_set(request: Request, body: AppConfigSetBody):
    config_file = find_config_file()

    if body.skip_save:
        return _config_set_in_memory(request, body)

    lock = FileLock(f"{config_file}.lock", timeout=5)

    try:
        with lock:
            with open(config_file) as f:
                old_raw_config = f.read()

            try:
                updates = {}

                # process query string parameters (takes precedence over body.config_data)
                parsed_url = urllib.parse.urlparse(str(request.url))
                query_string = urllib.parse.parse_qs(
                    parsed_url.query, keep_blank_values=True
                )

                # Filter out empty keys but keep blank values for non-empty keys
                query_string = {k: v for k, v in query_string.items() if k}

                if query_string:
                    updates = process_config_query_string(query_string)
                elif body.config_data:
                    try:
                        _restore_masked_camera_paths(
                            body.config_data,
                            request.app.frigate_config,
                            raw_camera_paths=_raw_camera_input_paths(old_raw_config),
                            require_raw_yaml=True,
                        )
                    except MaskedCameraPathError:
                        logger.warning(
                            "Rejected a camera update holding unresolved masked credentials"
                        )
                        return JSONResponse(
                            content=(
                                {
                                    "success": False,
                                    "message": "Enter the stream credentials again when changing or cloning a masked camera path",
                                }
                            ),
                            status_code=400,
                        )
                    updates = flatten_config_data(body.config_data)
                    # Convert None values to empty strings for deletion (e.g., when deleting masks)
                    updates = {k: ("" if v is None else v) for k, v in updates.items()}
                    # Drop sentinel-valued fields so untouched credential
                    # placeholders don't clobber the saved YAML value.
                    updates = {
                        k: v
                        for k, v in updates.items()
                        if v != REDACTED_CREDENTIAL_SENTINEL
                    }

                try:
                    updates = _drop_masked_database_url(
                        updates,
                        request.app.frigate_config,
                        _raw_database_url(old_raw_config),
                    )
                except MaskedDatabaseUrlError:
                    logger.warning(
                        "Rejected a database.url update that still holds the "
                        "redacted password"
                    )
                    return JSONResponse(
                        content=(
                            {
                                "success": False,
                                "message": "Enter the database password again "
                                "when changing the database URL",
                            }
                        ),
                        status_code=400,
                    )

                if not updates:
                    return JSONResponse(
                        content=(
                            {
                                "success": False,
                                "message": "No configuration data provided",
                            }
                        ),
                        status_code=400,
                    )

                # apply all updates in a single operation
                update_yaml_file_bulk(config_file, updates)

                # validate the updated config
                with open(config_file) as f:
                    new_raw_config = f.read()

                try:
                    config = FrigateConfig.parse(new_raw_config)
                except ValidationError as e:
                    with open(config_file, "w") as f:
                        f.write(old_raw_config)
                        f.close()
                    # the traceback would repeat the invalid input, which can
                    # hold the database password, so only locations and
                    # messages are logged
                    logger.error(
                        "Config Validation Error:\n\n%s",
                        redact_secrets_in_text(
                            "\n".join(
                                f"{'.'.join(map(str, err.get('loc', ())))}: "
                                f"{err.get('msg', '')}"
                                for err in e.errors()
                            )
                        ),
                    )
                    error_messages = []
                    for err in e.errors():
                        msg = err.get("msg", "")
                        # Strip pydantic "Value error, " prefix for cleaner display
                        if msg.startswith("Value error, "):
                            msg = msg[len("Value error, ") :]
                        error_messages.append(msg)
                    message = (
                        "; ".join(error_messages)
                        if error_messages
                        else "Check logs for error message."
                    )
                    return JSONResponse(
                        content=(
                            {
                                "success": False,
                                "message": f"Error saving config: {message}",
                            }
                        ),
                        status_code=400,
                    )
                except Exception:
                    with open(config_file, "w") as f:
                        f.write(old_raw_config)
                        f.close()
                    logger.error(
                        "\nConfig Error:\n\n%s",
                        redact_secrets_in_text(traceback.format_exc()),
                    )
                    return JSONResponse(
                        content=(
                            {
                                "success": False,
                                "message": "Error parsing config. Check logs for error message.",
                            }
                        ),
                        status_code=400,
                    )
                restricted_response = _restricted_go2rtc_response(
                    old_raw_config, new_raw_config
                )
                if restricted_response is not None:
                    with open(config_file, "w") as f:
                        f.write(old_raw_config)
                    return restricted_response
            except Exception as e:
                logging.error(f"Error updating config: {e}")
                return JSONResponse(
                    content=({"success": False, "message": "Error updating config"}),
                    status_code=500,
                )

            restart_state = _restart_state(request)

            if restart_state is not None:
                restart_state.update_known_config_fingerprint(old_raw_config)

                if body.requires_restart != 0 and not body.update_topic:
                    restart_state.record_pending(
                        updates.keys(),
                        updated_by=request.headers.get("remote-user"),
                        source="config_set",
                    )

            # drop runtime overrides for any fields the user just rewrote in
            # yaml so a stale override doesn't silently win after restart
            if request.app.dispatcher is not None:
                request.app.dispatcher.clear_runtime_state_for_yaml_keys(updates.keys())

            restart_required_response = False
            restart_reason: str | None = None
            should_reload_mqtt = False
            post_lock_config: FrigateConfig | None = None
            mqtt_pending_keys: list[str] = []

            if body.requires_restart == 0 or body.update_topic:
                old_config: FrigateConfig = request.app.frigate_config
                keys_list = list(updates.keys())
                # the config in use has the profile applied, so compare like with like
                apply_active_profile(request.app, config)
                tier3_keys = _find_tier3_restart_keys(old_config, config, keys_list)
                recycle_targets = _find_camera_recycle_targets(
                    old_config,
                    config,
                    keys_list,
                    body.update_topic,
                    body.requires_restart,
                )
                shm_plans = _plan_camera_recycles(
                    request, old_config, config, sorted(recycle_targets)
                )
                infeasible_shm_cameras = {
                    cam for cam, plan in shm_plans.items() if not plan.get("feasible")
                }

                swap_runtime_config(
                    request.app,
                    config,
                    recycled_cameras=recycle_targets.keys() - infeasible_shm_cameras,
                    profile_applied=True,
                )
                config_publisher = getattr(request.app, "config_publisher", None)
                publisher = getattr(config_publisher, "publisher", None)
                published_topics: set[str] = set()

                if body.update_topic:
                    if body.update_topic.startswith("config/cameras/"):
                        _, _, camera, field = body.update_topic.split("/")

                        if _tier3_blocks_topic(tier3_keys, body.update_topic):
                            pass
                        elif camera == "*":
                            # Wildcard: fan out update to all cameras
                            enum_value = CameraConfigUpdateEnum[field]
                            for camera_name in config.cameras:
                                if (
                                    field in ("detect", "motion")
                                    and camera_name in infeasible_shm_cameras
                                ):
                                    continue
                                settings = config.get_nested_object(
                                    f"config/cameras/{camera_name}/{field}"
                                )
                                topic_obj = CameraConfigUpdateTopic(
                                    enum_value, camera_name
                                )
                                if config_publisher is not None:
                                    config_publisher.publish_update(topic_obj, settings)
                                published_topics.add(topic_obj.topic)
                        elif not (
                            field in ("detect", "motion")
                            and camera in infeasible_shm_cameras
                        ):
                            if field == "add":
                                settings = config.cameras[camera]
                            elif field == "remove":
                                settings = old_config.cameras[camera]
                            else:
                                settings = config.get_nested_object(body.update_topic)

                            topic_obj = CameraConfigUpdateTopic(
                                CameraConfigUpdateEnum[field], camera
                            )
                            if config_publisher is not None:
                                config_publisher.publish_update(topic_obj, settings)
                            published_topics.add(topic_obj.topic)
                    elif not _tier3_blocks_topic(tier3_keys, body.update_topic):
                        # Generic handling for global config updates
                        settings = config.get_nested_object(body.update_topic)

                        # Publish None for removal, actual config for add/update
                        if publisher is not None:
                            publisher.publish(body.update_topic, settings)
                        published_topics.add(body.update_topic)

                        # a config/cameras/* topic publishes camera copies, a
                        # global topic the global object. FrigateConfig.parse
                        # folds some global sections down into every camera,
                        # and workers read both objects, so any such section
                        # needs its camera copies sent alongside the global
                        # publish above.
                        if (
                            body.update_topic == "config/birdseye"
                            and config_publisher is not None
                        ):
                            publish_camera_section_updates(
                                request.app, config, CameraConfigUpdateEnum.birdseye
                            )
                        elif (
                            body.update_topic == "config/face_recognition"
                            and config_publisher is not None
                        ):
                            publish_camera_section_updates(
                                request.app,
                                config,
                                CameraConfigUpdateEnum.face_recognition,
                            )
                        elif (
                            body.update_topic == "config/lpr"
                            and config_publisher is not None
                        ):
                            publish_camera_section_updates(
                                request.app, config, CameraConfigUpdateEnum.lpr
                            )

                should_reload_mqtt = body.update_topic == "config/mqtt" or (
                    body.requires_restart == 0
                    and any(k == "mqtt" or k.startswith("mqtt.") for k in keys_list)
                )
                if should_reload_mqtt:
                    post_lock_config = config
                    mqtt_pending_keys = [
                        k for k in keys_list if k == "mqtt" or k.startswith("mqtt.")
                    ] or ["mqtt"]

                try:
                    pending_keys, restart_reason = _apply_zero_restart_hot_reload(
                        request,
                        config,
                        keys_list,
                        body.update_topic,
                        body.requires_restart,
                        published_topics,
                        old_config=old_config,
                        tier3_keys=tier3_keys,
                        recycle_targets=recycle_targets,
                        shm_plans=shm_plans,
                        defer_mqtt_reload=True,
                    )
                except (zmq.ZMQError, ValueError, RuntimeError, OSError):
                    logger.exception("Failed to apply zero-restart hot reload updates")
                    pending_keys = keys_list
                    restart_reason = "Failed to apply hot reload updates"

                restart_required_response = bool(pending_keys)
                # 1 is also the default, which says nothing about the changes
                needs_restart = (
                    body.requires_restart != 0
                    and "requires_restart" in body.model_fields_set
                )
                unapplied_keys = pending_keys + [
                    key
                    for key in keys_list
                    if key not in pending_keys
                    and (
                        _waits_for_camera_restart(request, key)
                        # Tier-3 sections are compared above, which leaves out
                        # fields that did not change
                        or (needs_restart and key.split(".")[0] not in _TIER3_SECTIONS)
                    )
                ]
                if body.requires_restart == 0 and unapplied_keys:
                    restart_required_response = True

                if unapplied_keys and restart_state is not None:
                    restart_state.record_pending(
                        unapplied_keys,
                        updated_by=request.headers.get("remote-user"),
                        source="config_set",
                    )

        # Reload MQTT outside the config file lock so a slow or unreachable
        # broker never blocks concurrent config saves.
        if should_reload_mqtt and post_lock_config is not None:
            dispatcher = getattr(request.app, "dispatcher", None)
            reload_mqtt_fn = getattr(dispatcher, "reload_mqtt", None)
            if callable(reload_mqtt_fn):
                try:
                    reload_mqtt_fn(post_lock_config)
                except (zmq.ZMQError, ValueError, RuntimeError, OSError):
                    logger.exception("Failed to reload MQTT configuration")
                    restart_required_response = True
                    failure_msg = "Failed to reload MQTT configuration"
                    restart_reason = (
                        f"{restart_reason}; {failure_msg}"
                        if restart_reason
                        else failure_msg
                    )
                    if restart_state is not None:
                        restart_state.record_pending(
                            mqtt_pending_keys,
                            updated_by=request.headers.get("remote-user"),
                            source="config_set",
                        )

        response_content: dict[str, Any] = {
            "success": True,
            "message": (
                "Config successfully updated"
                if body.requires_restart == 0 and not restart_required_response
                else "Config successfully updated, restart to apply"
            ),
        }
        if restart_required_response:
            response_content["requires_restart"] = True
            if restart_reason:
                response_content["restart_reason"] = restart_reason

        return JSONResponse(
            content=response_content,
            status_code=200,
        )
    except Timeout:
        return JSONResponse(
            content=(
                {
                    "success": False,
                    "message": "Another process is currently updating the config. Please try again in a few seconds.",
                }
            ),
            status_code=503,
        )


@router.get("/vainfo", dependencies=[Depends(allow_any_authenticated())])
def vainfo():
    # Use LibvaGpuSelector to pick an appropriate libva device (if available)
    selected_gpu = ""
    try:
        selected_gpu = _gpu_selector.get_gpu_arg(FFMPEG_HWACCEL_VAAPI, 0) or ""
    except Exception:
        selected_gpu = ""

    # If selected_gpu is empty, pass None to vainfo_hwaccel to run plain `vainfo`.
    vainfo = vainfo_hwaccel(device_name=selected_gpu or None)
    return JSONResponse(
        content={
            "return_code": vainfo.returncode,
            "stderr": (
                vainfo.stderr.decode("unicode_escape").strip()
                if vainfo.returncode != 0
                else ""
            ),
            "stdout": (
                vainfo.stdout.decode("unicode_escape").strip()
                if vainfo.returncode == 0
                else ""
            ),
        }
    )


@router.get("/nvinfo", dependencies=[Depends(allow_any_authenticated())])
def nvinfo():
    return JSONResponse(content=get_nvidia_driver_info())


@router.get(
    "/logs/{service}",
    tags=[Tags.logs],
    dependencies=[Depends(require_role(["admin"]))],
)
async def logs(
    service: str = Path(enum=["frigate", "nginx", "go2rtc"]),
    download: str | None = None,
    stream: bool | None = False,
    start: int | None = 0,
    end: int | None = None,
):
    """Get logs for the requested service (frigate/nginx/go2rtc)"""

    def download_logs(service_location: str):
        try:
            file = open(service_location)
            contents = file.read()
            file.close()
            return JSONResponse(jsonable_encoder(contents))
        except FileNotFoundError as e:
            logger.error(e)
            return JSONResponse(
                content={"success": False, "message": "Could not find log file"},
                status_code=500,
            )

    async def stream_logs(file_path: str):
        """Asynchronously stream log lines."""
        buffer = ""
        try:
            async with aiofiles.open(file_path) as file:
                await file.seek(0, 2)
                while True:
                    line = await file.readline()
                    if line:
                        buffer += line
                        # Process logs only when there are enough lines in the buffer
                        if "\n" in buffer:
                            _, processed_lines = process_logs(buffer, service)
                            buffer = ""
                            for processed_line in processed_lines:
                                yield f"{processed_line}\n"
                    else:
                        await asyncio.sleep(0.1)
        except FileNotFoundError:
            yield "Log file not found.\n"

    log_locations = {
        "frigate": "/dev/shm/logs/frigate/current",
        "go2rtc": "/dev/shm/logs/go2rtc/current",
        "nginx": "/dev/shm/logs/nginx/current",
    }
    service_location = log_locations.get(service)

    if not service_location:
        return JSONResponse(
            content={"success": False, "message": "Not a valid service"},
            status_code=404,
        )

    if download:
        return download_logs(service_location)

    if stream:
        return StreamingResponse(stream_logs(service_location), media_type="text/plain")

    # For full logs initially
    try:
        async with aiofiles.open(service_location) as file:
            contents = await file.read()

        total_lines, log_lines = process_logs(contents, service, start, end)
        return JSONResponse(
            content={"totalLines": total_lines, "lines": log_lines},
            status_code=200,
        )
    except FileNotFoundError as e:
        logger.error(e)
        return JSONResponse(
            content={"success": False, "message": "Could not find log file"},
            status_code=500,
        )


@router.post("/restart", dependencies=[Depends(require_role(["admin"]))])
def restart():
    try:
        restart_frigate()
    except Exception as e:
        logging.error(f"Error restarting Frigate: {e}")
        return JSONResponse(
            content=(
                {
                    "success": False,
                    "message": "Unable to restart Frigate.",
                }
            ),
            status_code=500,
        )

    return JSONResponse(
        content=(
            {
                "success": True,
                "message": "Restarting (this can take up to one minute)...",
            }
        ),
        status_code=200,
    )


@router.post(
    "/media/sync",
    dependencies=[Depends(require_role(["admin"]))],
    summary="Start media sync job",
    description="""Start an asynchronous media sync job to find and (optionally) remove orphaned media files.
    Returns 202 with job details when queued, or 409 if a job is already running.""",
)
def sync_media(body: MediaSyncBody = Body(...)):
    """Start async media sync job - remove orphaned files.

    Syncs specified media types: event snapshots, event thumbnails, review thumbnails,
    previews, exports, and/or recordings. Job runs in background; use /media/sync/current
    or /media/sync/status/{job_id} to check status.

    Args:
        body: MediaSyncBody with dry_run flag and media_types list.
              media_types can include: 'all', 'event_snapshots', 'event_thumbnails',
              'review_thumbnails', 'previews', 'exports', 'recordings'

    Returns:
        202 Accepted with job_id, or 409 Conflict if job already running.
    """
    job_id = start_media_sync_job(
        dry_run=body.dry_run,
        media_types=body.media_types,
        force=body.force,
        verbose=body.verbose,
    )

    if job_id is None:
        # A job is already running
        current = get_current_media_sync_job()
        return JSONResponse(
            content={
                "error": "A media sync job is already running",
                "current_job_id": current.id if current else None,
            },
            status_code=409,
        )

    return JSONResponse(
        content={
            "job": {
                "job_type": "media_sync",
                "status": JobStatusTypesEnum.queued,
                "id": job_id,
            }
        },
        status_code=202,
    )


@router.get(
    "/media/sync/current",
    dependencies=[Depends(require_role(["admin"]))],
    summary="Get current media sync job",
    description="""Retrieve the current running media sync job, if any. Returns the job details
    or null when no job is active.""",
)
def get_media_sync_current():
    """Get the current running media sync job, if any."""
    job = get_current_media_sync_job()

    if job is None:
        return JSONResponse(content={"job": None}, status_code=200)

    return JSONResponse(
        content={"job": job.to_dict()},
        status_code=200,
    )


@router.get(
    "/media/sync/status/{job_id}",
    dependencies=[Depends(require_role(["admin"]))],
    summary="Get media sync job status",
    description="""Get status and results for the specified media sync job id. Returns 200 with
    job details including results, or 404 if the job is not found.""",
)
def get_media_sync_status(job_id: str):
    """Get the status of a specific media sync job."""
    job = get_media_sync_job_by_id(job_id)

    if job is None:
        return JSONResponse(
            content={"error": "Job not found"},
            status_code=404,
        )

    return JSONResponse(
        content={"job": job.to_dict()},
        status_code=200,
    )


@router.get("/labels", dependencies=[Depends(allow_any_authenticated())])
def get_labels(
    camera: str = "",
    allowed_cameras: list[str] = Depends(get_allowed_cameras_for_filter),
):
    try:
        if camera:
            if camera not in allowed_cameras:
                return JSONResponse(
                    content={
                        "success": False,
                        "message": f"Access denied to camera '{camera}'",
                    },
                    status_code=403,
                )
            events = Event.select(Event.label).where(Event.camera == camera).distinct()
        else:
            events = (
                Event.select(Event.label)
                .where(Event.camera << allowed_cameras)
                .distinct()
            )
    except Exception as e:
        logger.error(e)
        return JSONResponse(
            content=({"success": False, "message": "Failed to get labels"}),
            status_code=404,
        )

    labels = sorted([e.label for e in events])
    return JSONResponse(content=labels)


@router.get("/sub_labels", dependencies=[Depends(allow_any_authenticated())])
def get_sub_labels(
    split_joined: int | None = None,
    allowed_cameras: list[str] = Depends(get_allowed_cameras_for_filter),
):
    try:
        events = (
            Event.select(Event.sub_label)
            .where(Event.camera << allowed_cameras)
            .distinct()
        )
    except Exception:
        return JSONResponse(
            content=({"success": False, "message": "Failed to get sub_labels"}),
            status_code=404,
        )

    sub_labels = [e.sub_label for e in events]

    if None in sub_labels:
        sub_labels.remove(None)

    if split_joined:
        original_labels = sub_labels.copy()

        for label in original_labels:
            if "," in label:
                sub_labels.remove(label)
                parts = label.split(",")

                for part in parts:
                    if part.strip() not in sub_labels:
                        sub_labels.append(part.strip())

    sub_labels.sort()
    return JSONResponse(content=sub_labels)


@router.get("/audio_labels", dependencies=[Depends(allow_any_authenticated())])
def get_audio_labels():
    labels = load_labels("/audio-labelmap.txt", prefill=521)
    return JSONResponse(content=labels)


@router.get("/plus/models", dependencies=[Depends(allow_any_authenticated())])
def plusModels(request: Request, filterByCurrentModelDetector: bool = False):
    if not request.app.frigate_config.plus_api.is_active():
        return JSONResponse(
            content=({"success": False, "message": "Frigate+ is not enabled"}),
            status_code=400,
        )

    models: dict[Any, Any] = request.app.frigate_config.plus_api.get_models()

    if not models["list"]:
        return JSONResponse(
            content=({"success": False, "message": "No models found"}),
            status_code=400,
        )

    modelList = models["list"]

    # current model type
    modelType = request.app.frigate_config.model.model_type

    # current detectorType for comparing to supportedDetectors
    detectorType = list(request.app.frigate_config.detectors.values())[0].type

    validModels = []

    for model in sorted(
        filter(
            lambda m: (
                not filterByCurrentModelDetector
                or (detectorType in m["supportedDetectors"] and modelType in m["type"])
            ),
            modelList,
        ),
        key=(lambda m: m["trainDate"]),
        reverse=True,
    ):
        validModels.append(model)

    return JSONResponse(content=validModels)


@router.get(
    "/recognized_license_plates", dependencies=[Depends(allow_any_authenticated())]
)
def get_recognized_license_plates(
    split_joined: int | None = None,
    allowed_cameras: list[str] = Depends(get_allowed_cameras_for_filter),
):
    try:
        query = (
            Event.select(
                SQL("json_extract(data, '$.recognized_license_plate') AS plate")
            )
            .where(
                (SQL("json_extract(data, '$.recognized_license_plate') IS NOT NULL"))
                & (Event.camera << allowed_cameras)
            )
            .distinct()
        )
        recognized_license_plates = [row[0] for row in query.tuples()]
    except Exception:
        return JSONResponse(
            content=(
                {"success": False, "message": "Failed to get recognized license plates"}
            ),
            status_code=404,
        )

    if split_joined:
        original_recognized_license_plates = recognized_license_plates.copy()
        for recognized_license_plate in original_recognized_license_plates:
            if recognized_license_plate and "," in recognized_license_plate:
                recognized_license_plates.remove(recognized_license_plate)
                parts = recognized_license_plate.split(",")
                for part in parts:
                    if part.strip() not in recognized_license_plates:
                        recognized_license_plates.append(part.strip())

    recognized_license_plates = list(set(recognized_license_plates))
    recognized_license_plates.sort()
    return JSONResponse(content=recognized_license_plates)


@router.get("/timeline", dependencies=[Depends(allow_any_authenticated())])
def timeline(
    camera: str = "all",
    limit: int = 100,
    source_id: str | None = None,
    allowed_cameras: list[str] = Depends(get_allowed_cameras_for_filter),
):
    clauses = []

    selected_columns = [
        Timeline.timestamp,
        Timeline.camera,
        Timeline.source,
        Timeline.source_id,
        Timeline.class_type,
        Timeline.data,
    ]

    if camera != "all":
        clauses.append(Timeline.camera == camera)

    if source_id:
        source_ids = [sid.strip() for sid in source_id.split(",")]
        if len(source_ids) == 1:
            clauses.append(Timeline.source_id == source_ids[0])
        else:
            clauses.append(Timeline.source_id.in_(source_ids))

    # Enforce per-camera access control
    clauses.append(Timeline.camera << allowed_cameras)

    if len(clauses) == 0:
        clauses.append(True)

    timeline = (
        Timeline.select(*selected_columns)
        .where(reduce(operator.and_, clauses))
        .order_by(Timeline.timestamp.asc())
        .limit(limit)
        .dicts()
    )

    return JSONResponse(content=[t for t in timeline])


@router.get("/timeline/hourly", dependencies=[Depends(allow_any_authenticated())])
def hourly_timeline(
    params: AppTimelineHourlyQueryParameters = Depends(),
    allowed_cameras: list[str] = Depends(get_allowed_cameras_for_filter),
):
    """Get hourly summary for timeline."""
    cameras = params.cameras
    labels = params.labels
    before = params.before
    after = params.after
    limit = params.limit
    tz_name = params.timezone

    _, minute_modifier, _ = get_tz_modifiers(tz_name)
    minute_offset = int(minute_modifier.split(" ")[0])

    clauses = []

    if cameras != "all":
        camera_list = cameras.split(",")
        clauses.append(Timeline.camera << camera_list)

    # Enforce per-camera access control
    clauses.append(Timeline.camera << allowed_cameras)

    if labels != "all":
        label_list = labels.split(",")
        clauses.append(Timeline.data["label"] << label_list)

    if before:
        clauses.append(Timeline.timestamp < before)

    if after:
        clauses.append(Timeline.timestamp > after)

    if len(clauses) == 0:
        clauses.append(True)

    timeline = (
        Timeline.select(
            Timeline.camera,
            Timeline.timestamp,
            Timeline.data,
            Timeline.class_type,
            Timeline.source_id,
            Timeline.source,
        )
        .where(reduce(operator.and_, clauses))
        .order_by(Timeline.timestamp.desc())
        .limit(limit)
        .dicts()
        .iterator()
    )

    count = 0
    start = 0
    end = 0
    hours: dict[str, list[dict[str, Any]]] = {}

    for t in timeline:
        if count == 0:
            start = t["timestamp"]
        else:
            end = t["timestamp"]

        count += 1

        hour = (
            datetime.fromtimestamp(t["timestamp"]).replace(
                minute=0, second=0, microsecond=0
            )
            + timedelta(
                minutes=minute_offset,
            )
        ).timestamp()
        if hour not in hours:
            hours[hour] = [t]
        else:
            hours[hour].insert(0, t)

    return JSONResponse(
        content={
            "start": start,
            "end": end,
            "count": count,
            "hours": hours,
        }
    )
