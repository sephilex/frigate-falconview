"""Transcoding of live view through go2rtc streams.

A viewer asks for a stream of a camera at a quality and plays it like any other
go2rtc stream. go2rtc runs one ffmpeg per stream while somebody watches it.
This module registers the streams, limits how many are watched at once and
removes the ones that nobody watches.

go2rtc replaces a stream that is registered again and leaves the ffmpeg of the
old one without an owner, so every change happens under one lock and only
after asking go2rtc what it has. A restart of go2rtc forgets all of them, which
is why nothing about them is assumed.

Everything here blocks, so it must only run on worker threads.
"""

import logging
import re
import threading
import time
from collections.abc import Callable
from typing import Any

import requests

from frigate.config import FrigateConfig
from frigate.config.view_transcode import (
    MAX_LIVE_STREAMS,
    ViewTranscodeQualityConfig,
)
from frigate.ffmpeg_presets import parse_preset_view_transcode_go2rtc
from frigate.util.memory import available_memory

from .sizes import scaled_size
from .streams import STREAM_PREFIX, stream_name, user_streams

logger = logging.getLogger(__name__)

GO2RTC_STREAMS_URL = "http://127.0.0.1:1984/api/streams"
REQUEST_TIMEOUT = 3.0
LOCK_TIMEOUT = 10.0
# a slot is held this long for a viewer that asked but has not connected yet
RESERVATION_SECONDS = 30.0
# a viewer connects before ffmpeg has allocated its buffers
START_SECONDS = 10.0
IDLE_SECONDS = 60.0
SWEEP_SECONDS = 10.0
MAX_RETRY_SECONDS = 300.0
# the recording qualities of a player wait for this too
LIMITS_TIMEOUT = 1.0
# Memory of one stream with its hardware buffers. Measured about 80 MiB on a
# RK3588 with a 1440p source.
STREAM_MEMORY = 100 * 1024 * 1024
# left for everything else, such as a search that loads its model
MEMORY_RESERVE = 512 * 1024 * 1024
# characters that would change the meaning of a go2rtc source string or of the
# RTSP URL that go2rtc builds from the name of the source stream
_UNSAFE_NAME = re.compile(r"[\s\x00-\x1f\x7f#$'\"`?&/\\:%{}]")

# Some cameras announce no usable frame rate. The encoder then spreads the
# bitrate over far too many frames and exceeds it many times over.
# go2rtc refuses a source with spaces but joins raw parameters with them.
_OUTPUT_ARGS = ["-fpsmax", "30", "-b:a", "32k"]

Streams = dict[str, dict[str, Any]]


class NoLiveSource(Exception):
    """The camera has no go2rtc stream that can be transcoded."""


class LiveNameConflict(Exception):
    """The config defines a stream with the name of the transcoding stream."""


class LiveBusy(Exception):
    """As many streams as allowed are being watched."""


class Go2rtcUnavailable(Exception):
    """go2rtc could not be asked or did not accept a change."""


def build_source(
    source: str,
    hwaccel_args: str | list[str],
    width: int,
    height: int,
    bitrate: int,
) -> str:
    """Return the go2rtc source that transcodes another stream."""
    hardware = parse_preset_view_transcode_go2rtc(hwaccel_args)
    params = ["video=h264"]

    if hardware:
        params.append(f"hardware={hardware}")

    params += [
        f"width={width}",
        f"height={height}",
        f"bitrate={bitrate}k",
        *(f"raw={arg}" for arg in _OUTPUT_ARGS),
        # MSE plays the first, WebRTC the second. Copied audio could take more
        # than the picture, go2rtc turns PCM into FLAC for MSE.
        "audio=aac/16000",
        "audio=opus",
    ]
    return "#".join([f"ffmpeg:{source}", *params])


def _watched(stream: dict[str, Any] | None) -> bool:
    return bool(stream and stream.get("consumers"))


def _replaceable(stream: dict[str, Any], source: str) -> bool:
    """Return True if a stream is idle and was registered with another source.

    An idle producer is listed with its source only. While its ffmpeg runs the
    connection is listed instead, which happens before the first viewer appears.
    """
    producers = stream.get("producers") or []

    if _watched(stream) or any(p.keys() - {"url"} for p in producers):
        return False

    return [p.get("url") for p in producers] != [source]


class LiveTranscoder:
    """The transcoding streams of this process."""

    def __init__(
        self,
        url: str = GO2RTC_STREAMS_URL,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.url = url
        self._clock = clock
        self._lock = threading.Lock()
        # when the slot held for a viewer expires, per stream
        self._reservations: dict[str, float] = {}
        # until when a new stream may still have to allocate its memory
        self._starting: dict[str, float] = {}
        # since when nobody watches, per stream
        self._idle_since: dict[str, float] = {}
        self._get_config: Callable[[], FrigateConfig] | None = None
        self._thread: threading.Thread | None = None
        self._wake = threading.Event()
        # streams left by an earlier run are removed without waiting
        self._leftovers = True

    def register(
        self,
        config: FrigateConfig,
        camera_name: str,
        quality: ViewTranscodeQualityConfig,
    ) -> str:
        """Return the go2rtc stream that shows a camera at a quality.

        Safe to call before every connection of a player.

        Raises NoLiveSource, LiveNameConflict, LiveBusy or Go2rtcUnavailable.
        """
        name = stream_name(camera_name, quality.id)

        if name in user_streams(config):
            raise LiveNameConflict

        # held this long only while go2rtc does not answer, which is worth
        # another try, unlike a full server
        if not self._lock.acquire(timeout=LOCK_TIMEOUT):
            raise Go2rtcUnavailable

        try:
            self._register(config, camera_name, quality, name)
            self._start_watching()
        finally:
            self._lock.release()

        return name

    def _register(
        self,
        config: FrigateConfig,
        camera_name: str,
        quality: ViewTranscodeQualityConfig,
        name: str,
    ) -> None:
        streams = self._list()
        camera = config.cameras[camera_name]
        source = next(
            (
                s
                for s in camera.live.streams.values()
                if s in streams and not s.startswith(STREAM_PREFIX)
            ),
            None,
        )

        if source is None or _UNSAFE_NAME.search(source + camera_name):
            raise NoLiveSource

        width, height = scaled_size(
            camera.detect.width or 16, camera.detect.height or 9, quality.height
        )
        wanted = build_source(
            source, camera.ffmpeg.hwaccel_args, width, height, quality.bitrate
        )
        active, self._reservations = self._active(streams)
        now = self._clock()
        self._starting = {
            n: until for n, until in self._starting.items() if until > now
        }

        if (
            name not in active
            and self._free_slots(config, active, self._reservations) < 1
        ):
            raise LiveBusy

        stream = streams.get(name)

        # a watched stream keeps its old parameters until its viewers leave
        if stream is None or _replaceable(stream, wanted):
            self._request("put", {"name": name, "src": wanted})

        now = self._clock()

        if not _watched(stream):
            self._starting[name] = now + START_SECONDS

        self._reservations[name] = now + RESERVATION_SECONDS
        self._idle_since.pop(name, None)

    def limits(self, config: FrigateConfig) -> tuple[int | None, int | None]:
        """Return how many streams can be watched, in total and in addition.

        Only a hint, another viewer can take a slot at any time. What cannot be
        told because go2rtc does not answer is None. Changes nothing and takes no
        lock: the list may be older than the reservations.
        """
        try:
            streams = self._list(timeout=LIMITS_TIMEOUT)
        except Go2rtcUnavailable:
            return config.view_transcode.max_live_streams, None

        active, reserved = self._active(streams)
        free = self._free_slots(config, active, reserved)
        return config.view_transcode.max_live_streams or len(active) + free, free

    def _free_slots(
        self, config: FrigateConfig, active: set[str], reserved: dict[str, float]
    ) -> int:
        """Return how many more streams may be watched."""
        limit = config.view_transcode.max_live_streams

        if limit is not None:
            return max(limit - len(active), 0)

        # streams that do not use their memory yet
        now = self._clock()
        starting = {n for n, until in self._starting.copy().items() if until > now}
        pending = len(starting | reserved.keys())
        memory = available_memory() - MEMORY_RESERVE - pending * STREAM_MEMORY
        free = max(memory // STREAM_MEMORY, 0)

        # a server that is always short of memory can still show one
        if not active:
            free = max(free, 1)

        return max(min(free, MAX_LIVE_STREAMS - len(active)), 0)

    def _active(self, streams: Streams) -> tuple[set[str], dict[str, float]]:
        """Return the streams that take a slot, and the reservations among them."""
        now = self._clock()
        watched = {
            name
            for name, stream in streams.items()
            if name.startswith(STREAM_PREFIX) and _watched(stream)
        }
        # a viewer that has connected is counted as such from now on
        reserved = {
            name: expires
            for name, expires in self._reservations.copy().items()
            if expires > now and name not in watched
        }
        return watched | reserved.keys(), reserved

    def start(self, get_config: Callable[[], FrigateConfig]) -> None:
        """Remove leftover streams and keep watching the ones that are used."""
        with self._lock:
            self._get_config = get_config
            self._leftovers = True
            self._start_watching()

    def _start_watching(self) -> None:
        """Start the cleanup thread unless it runs, the lock must be held."""
        if self._get_config is None:
            return

        self._wake.set()

        if self._thread is None:
            self._thread = threading.Thread(
                target=self._watch, name="view_transcode_cleanup", daemon=True
            )
            self._thread.start()

    def _watch(self) -> None:
        delay = SWEEP_SECONDS

        while True:
            self._wake.clear()

            try:
                with self._lock:
                    assert self._get_config is not None

                    # ends once there is nothing left to remove
                    if not self._sweep(self._get_config()):
                        self._thread = None
                        return

                delay = SWEEP_SECONDS
            except Go2rtcUnavailable:
                delay = min(delay * 2, MAX_RETRY_SECONDS)
            except Exception:
                logger.exception("Unable to clean up transcoding streams")
                delay = MAX_RETRY_SECONDS

            if self._wake.wait(delay):
                # a viewer asked for a stream, so go2rtc answers again
                time.sleep(SWEEP_SECONDS)

    def sweep(self, config: FrigateConfig) -> bool:
        """Remove unwatched streams. Returns False once none are left.

        Raises Go2rtcUnavailable.
        """
        with self._lock:
            return self._sweep(config)

    def _sweep(self, config: FrigateConfig) -> bool:
        streams = self._list()
        now = self._clock()
        active, self._reservations = self._active(streams)
        idle_limit = 0.0 if self._leftovers else IDLE_SECONDS
        protected = user_streams(config)
        remaining = set(self._reservations)

        for name in streams:
            if not name.startswith(STREAM_PREFIX) or name in protected:
                continue

            if name in active:
                self._idle_since.pop(name, None)
            elif now - self._idle_since.setdefault(name, now) >= idle_limit:
                try:
                    self._request("delete", {"src": name})
                except Go2rtcUnavailable:
                    # tried again by the next sweep
                    remaining.add(name)
                    continue

                del self._idle_since[name]
                continue

            remaining.add(name)

        self._leftovers = False
        self._idle_since = {
            name: since for name, since in self._idle_since.items() if name in streams
        }
        return bool(remaining)

    def _request(
        self, method: str, params: dict[str, str], timeout: float = REQUEST_TIMEOUT
    ) -> requests.Response:
        try:
            response = requests.request(
                method, self.url, params=params, timeout=timeout
            )
        except requests.RequestException as err:
            logger.warning("Unable to reach go2rtc: %s", err)
            raise Go2rtcUnavailable from err

        if not response.ok:
            logger.warning(
                "go2rtc answered %s to a %s of a stream", response.status_code, method
            )
            raise Go2rtcUnavailable

        return response

    def _list(self, timeout: float = REQUEST_TIMEOUT) -> Streams:
        response = self._request("get", {}, timeout)

        try:
            streams = response.json()
        except ValueError as err:
            logger.warning("go2rtc returned an unreadable stream list")
            raise Go2rtcUnavailable from err

        if not isinstance(streams, dict):
            raise Go2rtcUnavailable

        return {name: stream or {} for name, stream in streams.items()}


live_transcoder = LiveTranscoder()
