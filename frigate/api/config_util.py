"""Shared helpers for applying a freshly parsed config to the running app."""

from collections.abc import Collection

from fastapi import FastAPI

from frigate.config import FrigateConfig
from frigate.config.camera.updater import (
    CameraConfigUpdateEnum,
    CameraConfigUpdateTopic,
)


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


def apply_active_profile(app: FastAPI, config: FrigateConfig) -> None:
    """Apply the active profile to a newly parsed config, if there is one."""
    if app.profile_manager is not None:
        app.profile_manager.update_config(config)


def swap_runtime_config(
    app: FastAPI,
    config: FrigateConfig,
    recycled_cameras: Collection[str] = (),
    profile_applied: bool = False,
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
        profile_applied: Whether apply_active_profile was called for this config
    """
    if not profile_applied:
        apply_active_profile(app, config)

    frame_settings = getattr(app, "frame_settings", None)

    if frame_settings is not None:
        frame_settings.hold(config, recycled_cameras)

    app.frigate_config = config

    if app.config_holder is not None:
        app.config_holder.set(config)

    app.genai_manager.update_config(config)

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
