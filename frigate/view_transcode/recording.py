"""On demand transcoding of recording segments.

A segment is encoded once per quality with timestamps that start at zero (plus
a fixed base) and is cached. Every time it is served it is copied into a new
MPEG-TS stream whose timestamps start where the segment sits in the playlist,
so different time ranges share the cache.

All of this blocks, so it must run on a worker thread. Every ffmpeg and ffprobe
is run with a timeout and is killed and reaped when it expires, and it keeps
running for the other waiters when a client disconnects.
"""

import json
import logging
import os
import subprocess as sp
import threading
import time
from collections.abc import Iterator
from concurrent.futures import Future
from concurrent.futures import TimeoutError as FutureTimeoutError
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any

from frigate.const import PROCESS_PRIORITY_LOW, TRANSCODE_CACHE_DIR
from frigate.ffmpeg_presets import (
    has_view_transcode_software_decode,
    parse_preset_view_transcode,
)

from .cache import SegmentCache
from .sizes import output_size

logger = logging.getLogger(__name__)

# bump when the encoded output changes, so old cache files are not served
CACHE_VERSION = 1
# start of every timestamp in seconds, keeps audio priming from going negative
TIMESTAMP_BASE = 10

QUEUE_TIMEOUT = 15.0
PROBE_TIMEOUT = 15.0
ENCODE_TIMEOUT = 45.0
REMUX_TIMEOUT = 20.0
# requests that may wait or work at once, each one occupies a worker thread
MAX_PENDING_REQUESTS = 16
MAX_REMUX_JOBS = 4


class TranscodeBusy(Exception):
    """No slot became free in time."""


class TranscodeFailed(Exception):
    """The segment could not be transcoded."""


class TranscodeTimeout(TranscodeFailed):
    """A command took too long."""


class SourceMissing(Exception):
    """The recording file no longer exists."""


@dataclass(frozen=True)
class SegmentSpec:
    """One segment of a recording at one quality."""

    recording_id: str
    source: str
    from_ms: int
    to_ms: int
    height: int
    bitrate: int

    @property
    def cache_key(self) -> tuple[object, ...]:
        return (
            CACHE_VERSION,
            self.recording_id,
            self.from_ms,
            self.to_ms,
            self.height,
            self.bitrate,
        )


@dataclass(frozen=True)
class FfmpegOptions:
    """The camera settings that decide how to run ffmpeg."""

    ffmpeg_path: str
    ffprobe_path: str
    hwaccel_args: str | list[str]
    gpu: int


@dataclass(frozen=True)
class SourceInfo:
    width: int
    height: int
    audio_codec: str | None


def _low_priority(cmd: list[str]) -> list[str]:
    # preexec_fn is not safe in a multi threaded process, so use nice
    return ["nice", "-n", str(PROCESS_PRIORITY_LOW), *cmd]


def probe_command(ffprobe_path: str, source: str) -> list[str]:
    return _low_priority(
        [
            ffprobe_path,
            "-v",
            "error",
            "-show_entries",
            "stream=codec_type,codec_name,width,height",
            "-of",
            "json",
            source,
        ]
    )


def encode_command(
    spec: SegmentSpec,
    options: FfmpegOptions,
    info: SourceInfo,
    output: str,
    software_decode: bool = False,
) -> list[str]:
    width, height = output_size(info.width, info.height, spec.height)
    input_args, video_args = parse_preset_view_transcode(
        options.hwaccel_args,
        options.gpu,
        width,
        height,
        spec.bitrate,
        software_decode,
    )

    if info.audio_codec == "aac":
        # copypriorss drops the audio that a seek reads before the start
        audio_args = ["-c:a", "copy", "-copypriorss:a", "0"]
    else:
        audio_args = ["-c:a", "aac"]

    seek_args = ["-ss", f"{spec.from_ms / 1000:.3f}"] if spec.from_ms else []

    return _low_priority(
        [
            options.ffmpeg_path,
            "-hide_banner",
            "-loglevel",
            "error",
            "-nostdin",
            "-y",
            *input_args,
            *seek_args,
            "-i",
            spec.source,
            "-t",
            f"{(spec.to_ms - spec.from_ms) / 1000:.3f}",
            "-map",
            "0:v:0",
            "-map",
            "0:a:0?",
            *video_args,
            *audio_args,
            "-muxdelay",
            "0",
            "-muxpreload",
            "0",
            "-avoid_negative_ts",
            "disabled",
            "-output_ts_offset",
            str(TIMESTAMP_BASE),
            "-f",
            "mpegts",
            output,
        ]
    )


def remux_command(ffmpeg_path: str, source: str, offset_ms: int) -> list[str]:
    """Copy a cached segment, moving its timestamps to the playlist position."""
    return _low_priority(
        [
            ffmpeg_path,
            "-hide_banner",
            "-loglevel",
            "error",
            "-nostdin",
            "-copyts",
            "-i",
            source,
            "-map",
            "0",
            "-c",
            "copy",
            "-muxdelay",
            "0",
            "-muxpreload",
            "0",
            "-avoid_negative_ts",
            "disabled",
            "-output_ts_offset",
            f"{offset_ms / 1000:.3f}",
            "-f",
            "mpegts",
            "pipe:1",
        ]
    )


def _run(cmd: list[str], timeout: float) -> bytes:
    """Run a command and return its output, raising TranscodeFailed."""
    try:
        # run() kills and reaps the process when the timeout expires
        result = sp.run(cmd, capture_output=True, stdin=sp.DEVNULL, timeout=timeout)
    except sp.TimeoutExpired as err:
        logger.error("Transcode command timed out after %.0f seconds", timeout)
        raise TranscodeTimeout from err
    except OSError as err:
        logger.error("Unable to run a transcode command: %s", err)
        raise TranscodeFailed from err

    if result.returncode != 0:
        logger.error(
            "Transcode command failed with code %s: %s",
            result.returncode,
            result.stderr.decode(errors="replace")[-2000:],
        )
        raise TranscodeFailed

    return result.stdout


def probe_source(ffprobe_path: str, source: str) -> SourceInfo:
    output = _run(probe_command(ffprobe_path, source), PROBE_TIMEOUT)

    try:
        streams: list[dict[str, Any]] = json.loads(output)["streams"]
        video = next(s for s in streams if s["codec_type"] == "video")
        audio = next((s for s in streams if s["codec_type"] == "audio"), None)
        return SourceInfo(
            width=int(video["width"]),
            height=int(video["height"]),
            audio_codec=audio.get("codec_name") if audio else None,
        )
    except (ValueError, KeyError, StopIteration) as err:
        logger.error("Unable to read the streams of a recording")
        raise TranscodeFailed from err


class RecordingTranscoder:
    """Transcodes segments with a process wide limit on concurrent work."""

    def __init__(
        self, cache: SegmentCache, queue_timeout: float = QUEUE_TIMEOUT
    ) -> None:
        self.cache = cache
        self.queue_timeout = queue_timeout
        self._lock = threading.Lock()
        self._slot_freed = threading.Condition(self._lock)
        self._active = 0
        self._pending = 0
        self._jobs: dict[str, Future[None]] = {}
        self._remux_slots = threading.BoundedSemaphore(MAX_REMUX_JOBS)

    def segment(
        self,
        spec: SegmentSpec,
        options: FfmpegOptions,
        offset_ms: int,
        max_jobs: int,
        max_cache_bytes: int,
    ) -> bytes:
        """Return a segment as MPEG-TS that starts at offset_ms.

        Raises TranscodeBusy, TranscodeFailed or SourceMissing.
        """
        if not os.path.isfile(spec.source):
            raise SourceMissing

        path = self.cache.path_for(spec.cache_key)

        with self._request(), self.cache.pinned(path):
            if not self.cache.touch(path):
                self._encode_once(path, spec, options, max_jobs)

                try:
                    self.cache.evict(max_cache_bytes)
                except OSError as err:
                    logger.warning("Unable to trim the transcode cache: %s", err)

            return self._remux(options.ffmpeg_path, path, offset_ms)

    @contextmanager
    def _request(self) -> Iterator[None]:
        with self._lock:
            if self._pending >= MAX_PENDING_REQUESTS:
                raise TranscodeBusy

            self._pending += 1

        try:
            yield
        finally:
            with self._lock:
                self._pending -= 1

    def _encode_once(
        self, path: str, spec: SegmentSpec, options: FfmpegOptions, max_jobs: int
    ) -> None:
        """Encode a segment, sharing the work with concurrent requests for it."""
        with self._lock:
            job = self._jobs.get(path)
            leader = job is None

            if job is None:
                # it may have been finished since the caller looked
                if self.cache.touch(path):
                    return

                job = self._jobs[path] = Future()

        if not leader:
            try:
                job.result(
                    timeout=self.queue_timeout + PROBE_TIMEOUT + ENCODE_TIMEOUT + 1
                )
            except FutureTimeoutError as err:
                raise TranscodeBusy from err

            return

        error: BaseException | None = None

        try:
            with self._slot(max_jobs):
                self._encode(path, spec, options)
        except BaseException as err:
            error = err
            raise
        finally:
            with self._lock:
                del self._jobs[path]

            if error is None:
                job.set_result(None)
            else:
                job.set_exception(error)

    @contextmanager
    def _slot(self, max_jobs: int) -> Iterator[None]:
        with self._slot_freed:
            if not self._slot_freed.wait_for(
                lambda: self._active < max_jobs, timeout=self.queue_timeout
            ):
                raise TranscodeBusy

            self._active += 1

        try:
            yield
        finally:
            with self._slot_freed:
                self._active -= 1
                self._slot_freed.notify_all()

    def _encode(self, path: str, spec: SegmentSpec, options: FfmpegOptions) -> None:
        temp: str | None = None

        try:
            info = probe_source(options.ffprobe_path, spec.source)
            temp = self.cache.temp_path(path)
            deadline = time.monotonic() + ENCODE_TIMEOUT

            try:
                self._encode_to(temp, spec, options, info, ENCODE_TIMEOUT)
            except TranscodeTimeout:
                raise
            except TranscodeFailed:
                # A recording that lost packets can leave a hardware decoder
                # without a single frame, while the CPU decodes the rest of it.
                # A broken encoder fails again, encoding never moves to the CPU.
                if not has_view_transcode_software_decode(
                    options.hwaccel_args
                ) or not os.path.isfile(spec.source):
                    raise

                logger.warning("Decoding a recording on the CPU to transcode it")
                self._encode_to(
                    temp,
                    spec,
                    options,
                    info,
                    max(deadline - time.monotonic(), 1.0),
                    software_decode=True,
                )

            os.replace(temp, path)
        except TranscodeFailed:
            # retention may have removed the recording while it was being read
            if not os.path.isfile(spec.source):
                raise SourceMissing from None

            raise
        except OSError as err:
            logger.error("Unable to write to the transcode cache: %s", err)
            raise TranscodeFailed from err
        finally:
            if temp is not None:
                try:
                    os.remove(temp)
                except OSError:
                    pass

    def _encode_to(
        self,
        output: str,
        spec: SegmentSpec,
        options: FfmpegOptions,
        info: SourceInfo,
        timeout: float,
        software_decode: bool = False,
    ) -> None:
        _run(encode_command(spec, options, info, output, software_decode), timeout)

        if os.path.getsize(output) == 0:
            logger.error("Transcoding a recording produced no output")
            raise TranscodeFailed

    def _remux(self, ffmpeg_path: str, path: str, offset_ms: int) -> bytes:
        if not self._remux_slots.acquire(timeout=self.queue_timeout):
            raise TranscodeBusy

        try:
            return _run(remux_command(ffmpeg_path, path, offset_ms), REMUX_TIMEOUT)
        finally:
            self._remux_slots.release()


recording_transcoder = RecordingTranscoder(SegmentCache(TRANSCODE_CACHE_DIR))
