"""Shared helpers for applying a freshly parsed config to the running app."""

import logging
from collections.abc import Collection
from typing import Any

from fastapi import FastAPI

from frigate.config import DetectConfig, FrigateConfig
from frigate.config.camera.updater import (
    CameraConfigUpdateEnum,
    CameraConfigUpdateTopic,
)
from frigate.util.config import apply_section_update

logger = logging.getLogger(__name__)

# settings that size the frames in shared memory, or that the processes of a
# camera only read when they start
FRAME_SETTINGS: dict[str, tuple[str, ...]] = {
    "detect": ("width", "height", "fps"),
    "motion": ("frame_height",),
}


def publish_camera_section_updates(
    app: FastAPI, config: FrigateConfig, update_type: CameraConfigUpdateEnum
) -> None:
    """Broadcast every camera's re-resolved value for a global section.

    Global sections are folded into each camera at parse time and the camera
    copies are what workers read, so send them rather than leave a worker to
    guess which cameras were inheriting.
    """
    for camera_name, camera_config in config.cameras.items():
        settings = getattr(camera_config, update_type.name, None)

        if settings is None:
            continue

        app.config_publisher.publish_update(
            CameraConfigUpdateTopic(update_type, camera_name), settings
        )


def _running_frame_settings(
    app: FastAPI, camera_name: str, section: str
) -> dict[str, Any] | None:
    """Return the frame settings a camera runs with, None without the section.

    An active profile only changes the config object, and is applied again after
    the swap, so its values must not be taken for the ones of the camera.
    """
    running_config = app.frigate_config
    fields = FRAME_SETTINGS[section]

    if running_config.active_profile is not None and app.profile_manager is not None:
        base = app.profile_manager.get_base_section(camera_name, section)

        if base is not None:
            return {field: base[field] for field in fields}

    running_section = getattr(running_config.cameras[camera_name], section)

    if running_section is None:
        return None

    return {field: getattr(running_section, field) for field in fields}


def _defaults_for_running_fps(detect: DetectConfig, fps: int) -> dict[str, Any]:
    """Return the detect values that were derived from the saved frame rate.

    They count frames, so they have to match the frame rate still in use.
    """
    defaults: dict[str, Any] = {}

    if detect.min_initialized == max(int(detect.fps / 2), 2):
        defaults["min_initialized"] = max(int(fps / 2), 2)

    if detect.max_disappeared == detect.fps * 5:
        defaults["max_disappeared"] = fps * 5

    stationary = {
        field: fps * 10
        for field in ("threshold", "interval")
        if getattr(detect.stationary, field) == detect.fps * 10
    }

    if stationary:
        defaults["stationary"] = stationary

    return defaults


def _keep_running_frame_settings(
    app: FastAPI, config: FrigateConfig, recycled_cameras: Collection[str]
) -> dict[str, dict[str, dict[str, Any]]]:
    """Keep the frame settings of cameras whose processes are not recycled.

    Every process reads the frames with the size in its config. A size that the
    capture process does not use yet would make all frames unreadable, whether
    it is sent by this save, a later one or a toggle.

    Args:
        app: App that still holds the config the processes use now
        config: Newly parsed config, changed to the settings still in use
        recycled_cameras: Cameras that restart with their new settings

    Returns:
        The saved settings that wait for a restart, by camera and section
    """
    waiting: dict[str, dict[str, dict[str, Any]]] = {}

    for name, camera in config.cameras.items():
        if name not in app.frigate_config.cameras or name in recycled_cameras:
            continue

        for section, fields in FRAME_SETTINGS.items():
            running = _running_frame_settings(app, name, section)
            saved_section = getattr(camera, section)

            if running is None or saved_section is None:
                continue

            saved = {field: getattr(saved_section, field) for field in fields}

            if saved == running:
                continue

            if section == "detect":
                running |= _defaults_for_running_fps(saved_section, running["fps"])

            # also rebuilds the masks and zones, which depend on the size
            error = apply_section_update(camera, section, running)

            if error is not None:
                logger.error("Unable to keep the running %s of %s", section, name)
                continue

            waiting.setdefault(name, {})[section] = saved

        if name in waiting:
            camera.recreate_ffmpeg_cmds()

    return waiting


def swap_runtime_config(
    app: FastAPI, config: FrigateConfig, recycled_cameras: Collection[str] = ()
) -> None:
    """Point every long-lived collaborator at a newly parsed config object.

    Both /api/config/set and camera deletion re-parse yaml into a fresh
    FrigateConfig and must rebind the same set of references, or the API and
    the dispatcher drift onto different objects (the API reports one camera
    state while the dispatcher acts on another). Runtime toggle overrides are
    re-layered last: the swap rebuilt every camera from yaml, so without this a
    camera the user turned off would silently come back on.

    Args:
        app: App whose collaborators get the config
        config: Newly parsed config
        recycled_cameras: Cameras that restart with changed frame settings, all
            others keep the settings they run with
    """
    app.saved_frame_settings = _keep_running_frame_settings(
        app, config, recycled_cameras
    )
    app.frigate_config = config

    if app.config_holder is not None:
        app.config_holder.set(config)

    app.genai_manager.update_config(config)

    if app.profile_manager is not None:
        app.profile_manager.update_config(config)

    if app.stats_emitter is not None:
        app.stats_emitter.config = config
        sync_version_fn = getattr(type(app.stats_emitter), "sync_version_check", None)
        if callable(sync_version_fn):
            sync_version_fn(app.stats_emitter, background=True)

    if app.dispatcher is not None:
        app.dispatcher.config = config

        for comm in app.dispatcher.comms:
            comm.config = config

        # workers still hold the live toggle values, so correct only the
        # config object here rather than re-broadcasting every override
        app.dispatcher.reapply_runtime_state_to_config()
