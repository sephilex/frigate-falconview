"""Names of the go2rtc streams that transcode live view."""

from frigate.config import FrigateConfig

STREAM_PREFIX = "fv_transcode_"


def stream_name(camera_name: str, quality_id: str) -> str:
    return f"{STREAM_PREFIX}{quality_id}_{camera_name}"


def user_streams(config: FrigateConfig) -> dict[str, object]:
    """Return the go2rtc streams defined in the config."""
    return getattr(config.go2rtc, "streams", None) or {}


def transcode_stream_camera(config: FrigateConfig, name: str) -> str | None:
    """Return the camera whose picture a transcoding stream shows.

    Only the exact names of configured cameras and qualities match, so no part
    of a name is guessed at. A stream that the config defines under such a name
    is the user's own and belongs to no camera by its name.
    """
    if not name.startswith(STREAM_PREFIX) or name in user_streams(config):
        return None

    for camera_name in config.cameras:
        for quality in config.view_transcode.qualities:
            if name == stream_name(camera_name, quality.id):
                return camera_name

    return None
