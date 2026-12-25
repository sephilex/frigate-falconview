"""FalconView viewing transcodes: recordings and live view at a lower bitrate.

The routes that read the database, run ffmpeg or ask go2rtc are plain sync
functions, so FastAPI runs them on worker threads and the event loop is never
blocked.
"""

import logging
import math
import os
import re
from urllib.parse import quote

from fastapi import APIRouter, Depends, Query, Request, Response
from fastapi.responses import JSONResponse
from playhouse.pool import PooledDatabase
from pydantic import BaseModel

from frigate.api.auth import allow_any_authenticated, require_camera_access
from frigate.api.defs.tags import Tags
from frigate.api.media import get_vod_clips
from frigate.config import FrigateConfig
from frigate.config.view_transcode import ViewTranscodeQualityConfig
from frigate.const import MAX_SEGMENT_DURATION
from frigate.models import Recordings
from frigate.view_transcode.live import (
    Go2rtcUnavailable,
    LiveBusy,
    LiveNameConflict,
    NoLiveSource,
    live_transcoder,
)
from frigate.view_transcode.recording import (
    FfmpegOptions,
    SegmentSpec,
    SourceMissing,
    TranscodeBusy,
    TranscodeFailed,
    recording_transcoder,
)

logger = logging.getLogger(__name__)

router = APIRouter(tags=[Tags.falconview])

# a day and an hour, so that the longest playlist does not wrap the 33 bit
# MPEG-TS clock
MAX_PLAYLIST_RANGE_SECONDS = 90000
MAX_OFFSET_MS = (MAX_PLAYLIST_RANGE_SECONDS + MAX_SEGMENT_DURATION) * 1000
# shortest clip that get_vod_clips returns
MIN_CLIP_MS = 100
RETRY_AFTER_SECONDS = 5
_MILLISECONDS = re.compile(r"[0-9]{1,12}")


def _error(
    status_code: int, message: str, headers: dict[str, str] | None = None
) -> JSONResponse:
    return JSONResponse(
        content={"success": False, "message": message},
        status_code=status_code,
        headers=headers,
    )


class LiveTranscodeBody(BaseModel):
    quality: str


def _find_quality(
    config: FrigateConfig, camera_name: str, quality: str
) -> ViewTranscodeQualityConfig | JSONResponse:
    if not config.view_transcode.enabled:
        return _error(404, "View transcoding is not enabled.")

    if camera_name not in config.cameras:
        return _error(404, "Camera not found.")

    found = config.view_transcode.get_quality(quality)

    if found is None:
        return _error(404, "Quality not found.")

    return found


def _milliseconds(value: str | None) -> int | None:
    if value is None or not _MILLISECONDS.fullmatch(value):
        return None

    return int(value)


@router.get(
    "/falconview/transcode",
    dependencies=[Depends(allow_any_authenticated())],
    description="Returns whether recordings and live view can be transcoded while they are watched, the qualities that are offered, and how many live streams can be transcoded in total and in addition to the current ones. The counts are hints and null when unknown.",
)
def view_transcode_info(request: Request):
    frigate_config = request.app.frigate_config
    config = frigate_config.view_transcode
    max_live_streams, live_available = (
        live_transcoder.limits(frigate_config) if config.enabled else (0, 0)
    )

    return {
        "enabled": config.enabled,
        "live": config.enabled,
        "qualities": [
            {"id": q.id, "height": q.height, "bitrate": q.bitrate}
            for q in config.qualities
        ]
        if config.enabled
        else [],
        "max_live_streams": max_live_streams,
        "live_available": live_available,
    }


@router.get(
    "/falconview/transcode/{camera_name}/{quality}/start/{start_ts}/end/{end_ts}/index.m3u8",
    dependencies=[Depends(require_camera_access)],
    description="Returns an HLS playlist of a camera's recordings between two times, transcoded to a quality. The timeline is the same as that of /vod/.",
)
def view_transcode_playlist(
    request: Request,
    camera_name: str,
    quality: str,
    start_ts: float,
    end_ts: float,
):
    found = _find_quality(request.app.frigate_config, camera_name, quality)

    if isinstance(found, JSONResponse):
        return found

    if not math.isfinite(start_ts) or not math.isfinite(end_ts):
        return _error(400, "Invalid time range.")

    if end_ts - start_ts > MAX_PLAYLIST_RANGE_SECONDS:
        return _error(400, "Time range is too long.")

    clips = get_vod_clips(camera_name, start_ts, end_ts)

    if not clips:
        return _error(404, "No recordings found.")

    lines = [
        "#EXTM3U",
        "#EXT-X-VERSION:3",
        f"#EXT-X-TARGETDURATION:{math.ceil(max(c.duration_ms for c in clips) / 1000)}",
        "#EXT-X-MEDIA-SEQUENCE:0",
        "#EXT-X-PLAYLIST-TYPE:VOD",
        "#EXT-X-INDEPENDENT-SEGMENTS",
    ]
    offset = 0

    for clip in clips:
        start = clip.clip_from_ms or 0
        lines.append(f"#EXTINF:{clip.duration_ms / 1000:.3f},")
        # relative to .../{quality}/start/{start_ts}/end/{end_ts}/, so it also
        # works behind a proxy that serves the API under a prefix
        lines.append(
            f"../../../../segment/{quote(clip.recording_id, safe='')}.ts"
            f"?from={start}&to={start + clip.duration_ms}&offset={offset}"
        )
        offset += clip.duration_ms

    lines.append("#EXT-X-ENDLIST")

    return Response(
        content="\n".join(lines) + "\n",
        media_type="application/vnd.apple.mpegurl",
        headers={"Cache-Control": "no-store"},
    )


@router.get(
    "/falconview/transcode/{camera_name}/{quality}/segment/{recording_id}.ts",
    dependencies=[Depends(require_camera_access)],
    description="Returns one recording transcoded to a quality as MPEG-TS. Use the URLs of the playlist. from, to and offset are in milliseconds.",
)
def view_transcode_segment(
    request: Request,
    camera_name: str,
    quality: str,
    recording_id: str,
    from_ms: str | None = Query(None, alias="from"),
    to: str | None = None,
    offset: str | None = None,
):
    config: FrigateConfig = request.app.frigate_config
    found = _find_quality(config, camera_name, quality)

    if isinstance(found, JSONResponse):
        return found

    start = _milliseconds(from_ms)
    end = _milliseconds(to)
    offset_ms = _milliseconds(offset)

    if (
        start is None
        or end is None
        or offset_ms is None
        or not MIN_CLIP_MS <= end - start < MAX_SEGMENT_DURATION * 1000
        or offset_ms > MAX_OFFSET_MS
    ):
        return _error(400, "Invalid segment parameters.")

    # always asked before the cache, so deleted recordings cannot be watched
    recording = (
        Recordings.select(Recordings.path, Recordings.duration)
        .where((Recordings.id == recording_id) & (Recordings.camera == camera_name))
        .get_or_none()
    )

    if recording is None or not os.path.isfile(recording.path):
        return _error(404, "Recording not found.")

    if end > int(recording.duration * 1000):
        return _error(400, "Invalid segment parameters.")

    # a transcode can take a while, do not hold a pooled connection meanwhile
    database = Recordings._meta.database

    if isinstance(database, PooledDatabase) and not database.is_closed():
        database.close()

    camera = config.cameras[camera_name]

    try:
        data = recording_transcoder.segment(
            SegmentSpec(
                recording_id=recording_id,
                source=recording.path,
                from_ms=start,
                to_ms=end,
                height=found.height,
                bitrate=found.bitrate,
            ),
            FfmpegOptions(
                ffmpeg_path=camera.ffmpeg.ffmpeg_path,
                ffprobe_path=camera.ffmpeg.ffprobe_path,
                hwaccel_args=camera.ffmpeg.hwaccel_args,
                gpu=camera.ffmpeg.gpu,
            ),
            offset_ms,
            config.view_transcode.max_recording_jobs,
            config.view_transcode.cache_size_mb * 1024 * 1024,
        )
    except TranscodeBusy:
        return _error(
            503,
            "Too many transcodes, try again later.",
            {"Retry-After": str(RETRY_AFTER_SECONDS)},
        )
    except SourceMissing:
        return _error(404, "Recording not found.")
    except TranscodeFailed:
        return _error(500, "Unable to transcode the recording.")

    return Response(
        content=data,
        media_type="video/mp2t",
        headers={"Cache-Control": "no-store"},
    )


@router.post(
    "/falconview/transcode/{camera_name}/live",
    dependencies=[Depends(require_camera_access)],
    description="Returns the go2rtc stream that shows a camera live at a quality. Call it before every connection, then play the stream like any other.",
)
def view_transcode_live(request: Request, camera_name: str, body: LiveTranscodeBody):
    config: FrigateConfig = request.app.frigate_config
    found = _find_quality(config, camera_name, body.quality)

    if isinstance(found, JSONResponse):
        return found

    try:
        stream = live_transcoder.register(config, camera_name, found)
    except NoLiveSource:
        return _error(404, "The camera has no stream that can be transcoded.")
    except LiveNameConflict:
        return _error(409, "A configured stream already uses the name.")
    except LiveBusy:
        return _error(
            503,
            "Too many live transcodes, try again later.",
            {"Retry-After": str(RETRY_AFTER_SECONDS)},
        )
    except Go2rtcUnavailable:
        return _error(502, "The restream service is not available.")

    return {"stream": stream}
