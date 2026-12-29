"""Keeps the frame settings in the config equal to the ones cameras run with."""

import logging
import threading
from collections.abc import Collection, Mapping
from typing import Any

from frigate.config import CameraConfig, DetectConfig, FrigateConfig
from frigate.const import REPLAY_CAMERA_PREFIX
from frigate.util.config import apply_section_update

logger = logging.getLogger(__name__)

# settings that size the frames in shared memory, or that the processes of a
# camera only read when they start
FRAME_SETTINGS: dict[str, tuple[str, ...]] = {
    "detect": ("width", "height", "fps"),
    "motion": ("frame_height",),
}

# detect settings that have a default which depends on the frame rate
_FPS_DEFAULTS = ("min_initialized", "max_disappeared", "stationary")

# values by section and field
SectionValues = dict[str, dict[str, Any]]


def _read_frame_settings(camera: CameraConfig) -> SectionValues:
    return {
        section: {field: getattr(values, field) for field in fields}
        for section, fields in FRAME_SETTINGS.items()
        if (values := getattr(camera, section)) is not None
    }


def _defaults_for_running_fps(detect: DetectConfig, fps: int) -> dict[str, Any]:
    """Return the detect values that were derived from another frame rate.

    They count frames, so they have to match the frame rate in use.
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


def _without(values: dict[str, Any], replaced: Mapping[str, Any]) -> dict[str, Any]:
    """Return the values that are not replaced, also inside of nested settings."""
    remaining: dict[str, Any] = {}

    for field, value in values.items():
        if field in replaced:
            if not isinstance(value, dict) or not isinstance(replaced[field], Mapping):
                continue

            value = _without(value, replaced[field])

            if not value:
                continue

        remaining[field] = value

    return remaining


class RunningFrameSettings:
    """Tracks the frame settings that the processes of each camera started with.

    Every process reads the frames with the size in its config. A size that the
    capture process does not use yet would make all frames unreadable, whether
    it is sent by a save, a toggle or a profile. So the config keeps the running
    settings until the camera restarts, and the others wait in `waiting`.
    """

    def __init__(self, config: FrigateConfig) -> None:
        """Remember the settings that all cameras are about to start with."""
        self._lock = threading.Lock()
        self._running = {
            name: _read_frame_settings(camera)
            for name, camera in config.cameras.items()
        }
        # by camera, replaced as a whole so it can be read without the lock
        self.waiting: dict[str, SectionValues] = {}

    def hold(
        self, config: FrigateConfig, recycled_cameras: Collection[str] = ()
    ) -> None:
        """Put the running settings back into a changed config.

        Args:
            config: Config with the wanted settings, a profile already applied
            recycled_cameras: Cameras that restart with the wanted settings
        """
        with self._lock:
            running: dict[str, SectionValues] = {}
            waiting: dict[str, SectionValues] = {}

            for name, camera in config.cameras.items():
                if (
                    name not in self._running
                    or name in recycled_cameras
                    # added and removed at any time, and only changed in memory
                    or name.startswith(REPLAY_CAMERA_PREFIX)
                ):
                    running[name] = _read_frame_settings(camera)
                    continue

                running[name] = self._running[name]
                held = self._hold_camera(name, camera)

                if held:
                    waiting[name] = held

            self._running = running
            self.waiting = waiting

    def _hold_camera(self, name: str, camera: CameraConfig) -> SectionValues:
        held: SectionValues = {}

        for section, wanted in _read_frame_settings(camera).items():
            running = self._running[name].get(section)

            if running is None or wanted == running:
                continue

            update = dict(running)

            if section == "detect" and wanted["fps"] != running["fps"]:
                derived = _defaults_for_running_fps(camera.detect, running["fps"])
                update |= derived
                # they come back together with the frame rate
                saved = camera.detect.model_dump()
                wanted |= {
                    field: {key: saved[field][key] for key in value}
                    if isinstance(value, dict)
                    else saved[field]
                    for field, value in derived.items()
                }

            # also rebuilds the masks and zones, which depend on the size
            error = apply_section_update(camera, section, update)

            if error is not None:
                logger.error("Unable to keep the running %s of %s", section, name)
                continue

            held[section] = {
                field: value
                for field, value in wanted.items()
                if value != update[field]
            }

        if held:
            camera.recreate_ffmpeg_cmds()

        return held

    def camera_recycled(
        self, name: str, camera: CameraConfig, replaced: Mapping[str, Any]
    ) -> None:
        """Take over the detect settings of a camera changed only in memory.

        Args:
            name: Name of the camera
            camera: Config the camera restarts with
            replaced: Detect update, its fields no longer wait for their saved value
        """
        if "fps" in replaced:
            replaced = {**replaced, **dict.fromkeys(_FPS_DEFAULTS)}

        with self._lock:
            self._running = {**self._running, name: _read_frame_settings(camera)}
            sections = {
                section: remaining
                for section, values in self.waiting.get(name, {}).items()
                if (
                    remaining := _without(
                        values, replaced if section == "detect" else {}
                    )
                )
            }
            waiting = {k: v for k, v in self.waiting.items() if k != name}

            if sections:
                waiting[name] = sections

            self.waiting = waiting
