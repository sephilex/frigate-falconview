"""Tests of the live view transcoding streams and who may watch them."""

import threading
import time
import types
import unittest
from typing import Any
from unittest.mock import patch
from urllib.parse import quote

import requests

from frigate.api.auth import deny_response_for_go2rtc_stream
from frigate.config import FrigateConfig
from frigate.view_transcode import live
from frigate.view_transcode.live import (
    Go2rtcUnavailable,
    LiveBusy,
    LiveNameConflict,
    LiveTranscoder,
    NoLiveSource,
    build_source,
)
from frigate.view_transcode.streams import stream_name, transcode_stream_camera


def camera(**kwargs: Any) -> dict[str, Any]:
    return {
        "ffmpeg": {
            "inputs": [{"path": "rtsp://10.0.0.1:554/video", "roles": ["detect"]}]
        },
        "detect": {"height": 1080, "width": 1920, "fps": 5},
        **kwargs,
    }


def make_config(**kwargs: Any) -> FrigateConfig:
    config: dict[str, Any] = {
        "mqtt": {"host": "mqtt"},
        "ffmpeg": {"hwaccel_args": "preset-rkmpp"},
        "auth": {"roles": {"limited": ["front_door"]}},
        "view_transcode": {"enabled": True},
        "cameras": {
            "front_door": camera(live={"streams": {"Main": "front_main"}}),
            "back_door": camera(),
        },
    }
    config.update(kwargs)
    return FrigateConfig(**config)


class FakeGo2rtc:
    """The stream API of go2rtc 1.9.14, as far as it is used."""

    def __init__(self, *names: str) -> None:
        self.streams: dict[str, dict[str, Any]] = {}
        self.calls: list[tuple[str, dict[str, str]]] = []
        self.error: str | None = None
        self.lock = threading.Lock()

        for name in names:
            self.add(name, f"rtsp://10.0.0.9/{name}")

    def add(self, name: str, source: str) -> None:
        self.streams[name] = {"producers": [{"url": source}], "consumers": None}

    def watch(self, name: str, viewers: int = 1) -> None:
        self.streams[name]["consumers"] = [{"id": i} for i in range(viewers)]

    def changes(self, method: str) -> list[dict[str, str]]:
        return [params for called, params in self.calls if called == method]

    def request(
        self, method: str, url: str, params: dict[str, str], timeout: float
    ) -> Any:
        assert timeout

        with self.lock:
            if self.error == "connection":
                raise requests.ConnectionError("refused")

            self.calls.append((method, params))

            if self.error == "status" or self.error == method:
                return types.SimpleNamespace(ok=False, status_code=500)

            if method == "put" and " " in params["src"]:
                return types.SimpleNamespace(ok=False, status_code=400)

            if method == "put":
                self.add(params["name"], params["src"])
            elif method == "delete":
                self.streams.pop(params["src"], None)

            # go2rtc starts one consumer on the source of every watched ffmpeg
            listing = {name: dict(stream) for name, stream in self.streams.items()}

        def read() -> Any:
            if self.error == "json":
                raise ValueError

            return listing

        return types.SimpleNamespace(ok=True, status_code=200, json=read)


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


class LiveTest(unittest.TestCase):
    def setUp(self):
        self.go2rtc = FakeGo2rtc("front_main", "back_door")
        patcher = patch.object(live.requests, "request", self.go2rtc.request)
        patcher.start()
        self.addCleanup(patcher.stop)
        # room for any number of streams
        memory = patch.object(live, "available_memory", return_value=1 << 40)
        self.available_memory = memory.start()
        self.addCleanup(memory.stop)
        self.clock = Clock()
        self.transcoder = LiveTranscoder(clock=self.clock)
        self.config = make_config()

    def register(self, camera_name: str = "front_door", quality: str = "480p") -> str:
        found = self.config.view_transcode.get_quality(quality)
        assert found
        return self.transcoder.register(self.config, camera_name, found)


class TestRegistration(LiveTest):
    def test_registers_the_transcoding_stream(self):
        name = self.register()

        self.assertEqual(name, "fv_transcode_480p_front_door")
        self.assertEqual(
            self.go2rtc.changes("put"),
            [
                {
                    "name": name,
                    "src": "ffmpeg:front_main#video=h264#hardware=rkmpp"
                    "#width=854#height=480#bitrate=400k"
                    "#raw=-fpsmax#raw=30#raw=-b:a#raw=32k#audio=aac/16000#audio=opus",
                }
            ],
        )

    def test_source_string_follows_the_hardware(self):
        for args, hardware in [
            ("preset-rkmpp", "#hardware=rkmpp"),
            ("preset-rk-h265", "#hardware=rkmpp"),
            ("preset-vaapi", "#hardware=vaapi"),
            ("preset-nvidia", "#hardware=cuda"),
            ("preset-nvidia-h264", "#hardware=cuda"),
            ("preset-intel-qsv-h264", ""),
            ("", ""),
            (["-hwaccel", "vaapi"], ""),
        ]:
            with self.subTest(args=args):
                self.assertEqual(
                    build_source("cam", args, 640, 360, 200),
                    f"ffmpeg:cam#video=h264{hardware}"
                    "#width=640#height=360#bitrate=200k"
                    "#raw=-fpsmax#raw=30#raw=-b:a#raw=32k#audio=aac/16000#audio=opus",
                )

    def test_size_follows_the_aspect_of_detect(self):
        self.config.cameras["front_door"].detect.width = 640
        self.config.cameras["front_door"].detect.height = 480

        self.register(quality="360p")

        self.assertIn("#width=480#height=360#", self.go2rtc.changes("put")[0]["src"])

    def test_is_registered_once(self):
        for _ in range(3):
            self.register()

        self.go2rtc.watch("fv_transcode_480p_front_door")
        self.register()

        self.assertEqual(len(self.go2rtc.changes("put")), 1)

    def test_does_not_replace_a_stream_that_is_starting(self):
        name = self.register()
        # ffmpeg is connected, the viewer is not listed yet
        self.go2rtc.streams[name]["producers"] = [
            {"id": 7, "format_name": "rtsp", "url": "rtsp://127.0.0.1:8554/x"}
        ]

        self.register()

        self.assertEqual(len(self.go2rtc.changes("put")), 1)

    def test_changed_parameters_wait_for_the_viewers_to_leave(self):
        name = self.register()
        self.go2rtc.watch(name)
        self.config.view_transcode.get_quality("480p").bitrate = 500

        self.register()
        self.assertEqual(len(self.go2rtc.changes("put")), 1)

        self.go2rtc.streams[name]["consumers"] = []
        self.register()
        self.assertIn("#bitrate=500k#", self.go2rtc.changes("put")[1]["src"])

    def test_registers_again_after_go2rtc_restarted(self):
        name = self.register()
        del self.go2rtc.streams[name]

        self.register()

        self.assertEqual(len(self.go2rtc.changes("put")), 2)
        self.assertIn(name, self.go2rtc.streams)

    def test_uses_the_first_live_stream_that_go2rtc_has(self):
        self.config.cameras["front_door"].live.streams = {
            "Transcode": "fv_transcode_720p_front_door",
            "Missing": "not_there",
            "Sub": "back_door",
            "Main": "front_main",
        }
        self.go2rtc.add("fv_transcode_720p_front_door", "x")

        self.register()

        self.assertTrue(
            self.go2rtc.changes("put")[0]["src"].startswith("ffmpeg:back_door#")
        )

    def test_camera_without_a_stream(self):
        del self.go2rtc.streams["front_main"]

        with self.assertRaises(NoLiveSource):
            self.register()

        self.assertEqual(self.go2rtc.changes("put"), [])

    def test_refuses_names_that_break_the_source(self):
        for bad in ["a b", "a#b", "a$b", 'a"b', "a'b", "a?b", "rtsp://x", "{input}"]:
            with self.subTest(name=bad):
                self.config.cameras["front_door"].live.streams = {"Main": bad}
                self.go2rtc.add(bad, "rtsp://10.0.0.9/x")

                with self.assertRaises(NoLiveSource):
                    self.register()

        self.assertEqual(self.go2rtc.changes("put"), [])

    def test_does_not_replace_a_stream_of_the_config(self):
        name = "fv_transcode_480p_front_door"
        self.config = make_config(go2rtc={"streams": {name: "rtsp://10.0.0.5/a"}})

        with self.assertRaises(LiveNameConflict):
            self.register()

        self.assertEqual(self.go2rtc.calls, [])

    def test_go2rtc_unavailable(self):
        for error in ["connection", "status", "json", "put"]:
            with self.subTest(error=error):
                self.go2rtc.error = error

                with self.assertRaises(Go2rtcUnavailable):
                    self.register()

        # nothing is held for a viewer that got no stream
        self.assertEqual(self.transcoder._reservations, {})

    def test_does_not_wait_forever_for_the_lock(self):
        with (
            patch.object(live, "LOCK_TIMEOUT", 0.05),
            self.transcoder._lock,
            self.assertRaises(Go2rtcUnavailable),
        ):
            self.register()


class TestLimit(LiveTest):
    def setUp(self):
        super().setUp()
        self.config.view_transcode.max_live_streams = 2

    def test_reservations_count_until_they_expire(self):
        self.register(quality="720p")
        self.register(quality="480p")

        with self.assertRaises(LiveBusy):
            self.register(quality="360p")

        self.clock.now += 29
        with self.assertRaises(LiveBusy):
            self.register(quality="360p")

        self.clock.now += 2
        self.register(quality="360p")

    def test_watched_streams_count_and_can_be_joined(self):
        first = self.register(quality="720p")
        second = self.register("back_door")
        self.go2rtc.watch(first, 3)
        self.go2rtc.watch(second)
        self.clock.now += 100

        with self.assertRaises(LiveBusy):
            self.register(quality="360p")

        self.register(quality="720p")

    def test_source_viewers_do_not_count(self):
        self.go2rtc.watch("front_main", 5)
        self.go2rtc.watch("back_door", 5)

        self.register(quality="720p")
        self.register(quality="480p")

    def test_a_viewer_that_left_frees_its_slot(self):
        first = self.register(quality="720p")
        self.go2rtc.watch(first)
        # seeing the viewer connected ends the reservation
        self.register(quality="480p")
        self.go2rtc.streams[first]["consumers"] = []

        self.register(quality="360p")

    def test_concurrent_requests_cannot_pass_the_limit(self):
        results: list[object] = []
        barrier = threading.Barrier(8)

        def ask(camera_name: str, quality: str) -> None:
            barrier.wait()

            try:
                results.append(self.register(camera_name, quality))
            except LiveBusy:
                results.append(None)

        threads = [
            threading.Thread(target=ask, args=(c, q))
            for c in ["front_door", "back_door"]
            for q in ["720p", "480p", "360p"]
        ] + [
            threading.Thread(target=ask, args=("front_door", "720p")) for _ in range(2)
        ]

        for thread in threads:
            thread.start()

        for thread in threads:
            thread.join()

        self.assertEqual(len({r for r in results if r}), 2)
        self.assertEqual(len(self.go2rtc.changes("put")), 2)


class TestAutomaticLimit(LiveTest):
    """Without max_live_streams the free memory decides."""

    def setUp(self):
        super().setUp()
        self.assertIsNone(self.config.view_transcode.max_live_streams)

    def _memory_for(self, streams: float) -> None:
        self.available_memory.return_value = int(
            live.MEMORY_RESERVE + streams * live.STREAM_MEMORY
        )

    def test_memory_limits_new_streams(self):
        self._memory_for(2.5)
        self.assertEqual(self.transcoder.limits(self.config), (2, 2))
        self.register(quality="720p")
        self.assertEqual(self.transcoder.limits(self.config), (2, 1))
        self.register(quality="480p")
        self.assertEqual(self.transcoder.limits(self.config), (2, 0))

        with self.assertRaises(LiveBusy):
            self.register(quality="360p")

    def test_connected_viewers_are_part_of_the_used_memory(self):
        self._memory_for(2)
        name = self.register(quality="720p")
        self.go2rtc.watch(name)
        # ffmpeg has only just started
        self.assertEqual(self.transcoder.limits(self.config), (2, 1))

        self.clock.now += live.START_SECONDS
        self._memory_for(1)
        self.assertEqual(self.transcoder.limits(self.config), (2, 1))

    def test_a_burst_of_viewers_cannot_outrun_the_memory(self):
        self._memory_for(2)

        for quality in ("720p", "480p"):
            self.go2rtc.watch(self.register(quality=quality))

        with self.assertRaises(LiveBusy):
            self.register(quality="360p")

    def test_concurrent_requests_cannot_outrun_the_memory(self):
        self._memory_for(2)
        results: list[object] = []
        barrier = threading.Barrier(6)

        def ask(camera_name: str, quality: str) -> None:
            barrier.wait()

            try:
                results.append(self.register(camera_name, quality))
            except LiveBusy:
                results.append(None)

        threads = [
            threading.Thread(target=ask, args=(c, q))
            for c in ["front_door", "back_door"]
            for q in ["720p", "480p", "360p"]
        ]

        for thread in threads:
            thread.start()

        for thread in threads:
            thread.join()

        self.assertEqual(len([r for r in results if r]), 2)
        self.assertEqual(results.count(None), 4)

    def test_after_a_restart_of_go2rtc(self):
        self._memory_for(3)
        name = self.register()
        self.go2rtc.watch(name)
        self.clock.now += 100
        del self.go2rtc.streams[name]

        self.assertEqual(self.transcoder.limits(self.config), (3, 3))
        self.register()
        self.assertEqual(self.transcoder.limits(self.config), (3, 2))

    def test_running_streams_can_be_joined_when_memory_is_short(self):
        name = self.register()
        self.go2rtc.watch(name)
        self.available_memory.return_value = 0

        self.assertEqual(self.register(), name)
        self.assertEqual(self.transcoder.limits(self.config), (1, 0))

        with self.assertRaises(LiveBusy):
            self.register(quality="360p")

    def test_one_stream_is_always_allowed(self):
        self.available_memory.return_value = 0
        self.assertEqual(self.transcoder.limits(self.config), (1, 1))
        self.register()

        with self.assertRaises(LiveBusy):
            self.register(quality="360p")

    def test_never_more_than_the_maximum(self):
        self.assertEqual(self.transcoder.limits(self.config), (16, 16))
        self.register()
        self.assertEqual(self.transcoder.limits(self.config), (16, 15))

    def test_a_configured_limit_ignores_the_memory(self):
        self.config.view_transcode.max_live_streams = 2
        self.available_memory.return_value = 0
        self.register(quality="720p")

        self.assertEqual(self.transcoder.limits(self.config), (2, 1))
        self.register(quality="480p")
        self.assertEqual(self.transcoder.limits(self.config), (2, 0))

    def test_unknown_while_go2rtc_does_not_answer(self):
        self.go2rtc.error = "connection"
        self.assertEqual(self.transcoder.limits(self.config), (None, None))
        self.config.view_transcode.max_live_streams = 2
        self.assertEqual(self.transcoder.limits(self.config), (2, None))

    def test_limits_change_nothing(self):
        name = self.register()
        # a list from before the viewer that the reservation replaces has left
        self.go2rtc.watch(name)
        reservations = dict(self.transcoder._reservations)
        self.go2rtc.calls.clear()

        self.transcoder.limits(self.config)

        self.assertEqual({method for method, _ in self.go2rtc.calls}, {"get"})
        self.assertEqual(self.transcoder._reservations, reservations)

    def test_limits_do_not_wait_for_a_registration(self):
        with self.transcoder._lock:
            self.assertEqual(self.transcoder.limits(self.config), (16, 16))

    def test_more_viewers_than_the_maximum(self):
        for i in range(live.MAX_LIVE_STREAMS + 1):
            self.go2rtc.add(f"fv_transcode_480p_other_{i}", "rtsp://10.0.0.9/x")
            self.go2rtc.watch(f"fv_transcode_480p_other_{i}")

        self.assertEqual(self.transcoder.limits(self.config), (17, 0))


class TestCleanup(LiveTest):
    def setUp(self):
        super().setUp()
        # past the startup sweep
        self.assertFalse(self.transcoder.sweep(self.config))

    def test_removes_a_stream_that_is_unwatched_for_a_minute(self):
        name = self.register()
        self.clock.now += 31

        self.assertTrue(self.transcoder.sweep(self.config))
        self.clock.now += 59
        self.assertTrue(self.transcoder.sweep(self.config))
        self.assertIn(name, self.go2rtc.streams)

        self.clock.now += 1
        self.assertFalse(self.transcoder.sweep(self.config))
        self.assertEqual(self.go2rtc.changes("delete"), [{"src": name}])
        self.assertEqual(sorted(self.go2rtc.streams), ["back_door", "front_main"])

    def test_viewers_restart_the_minute(self):
        name = self.register()
        self.clock.now += 31
        self.transcoder.sweep(self.config)
        self.go2rtc.watch(name)
        self.clock.now += 500
        self.transcoder.sweep(self.config)
        self.go2rtc.streams[name]["consumers"] = None
        self.transcoder.sweep(self.config)
        self.clock.now += 59

        self.transcoder.sweep(self.config)

        self.assertIn(name, self.go2rtc.streams)

    def test_keeps_reserved_streams(self):
        name = self.register()

        for _ in range(5):
            self.clock.now += 25
            self.register()
            self.transcoder.sweep(self.config)

        self.assertIn(name, self.go2rtc.streams)

    def test_keeps_streams_of_the_config(self):
        name = "fv_transcode_480p_front_door"
        self.config = make_config(go2rtc={"streams": {name: "rtsp://10.0.0.5/a"}})
        self.go2rtc.add(name, "rtsp://10.0.0.5/a")
        self.transcoder.sweep(self.config)
        self.clock.now += 500

        self.assertFalse(self.transcoder.sweep(self.config))
        self.assertIn(name, self.go2rtc.streams)

    def test_tries_a_failed_removal_again(self):
        name = self.register()
        self.clock.now += 31
        self.transcoder.sweep(self.config)
        self.clock.now += 60
        self.go2rtc.error = "delete"

        self.assertTrue(self.transcoder.sweep(self.config))

        self.go2rtc.error = None
        self.assertFalse(self.transcoder.sweep(self.config))
        self.assertNotIn(name, self.go2rtc.streams)

    def test_removes_unwatched_leftovers_at_once(self):
        self.go2rtc.add("fv_transcode_480p_front_door", "x")
        self.go2rtc.add("fv_transcode_999p_gone", "x")
        self.go2rtc.add("fv_transcode_360p_back_door", "x")
        self.go2rtc.watch("fv_transcode_360p_back_door")

        self.assertTrue(LiveTranscoder(clock=self.clock).sweep(self.config))

        self.assertEqual(
            sorted(self.go2rtc.streams),
            ["back_door", "front_main", "fv_transcode_360p_back_door"],
        )


class TestCleanupThread(LiveTest):
    def setUp(self):
        super().setUp()
        patcher = patch.object(live, "SWEEP_SECONDS", 0.01)
        patcher.start()
        self.addCleanup(patcher.stop)

    def wait_for(self, predicate) -> None:
        deadline = time.monotonic() + 5

        while not predicate():
            self.assertLess(time.monotonic(), deadline)
            time.sleep(0.005)

    def test_ends_when_there_is_nothing_to_remove(self):
        self.transcoder.start(lambda: self.config)

        self.wait_for(lambda: self.transcoder._thread is None)
        calls = len(self.go2rtc.calls)
        time.sleep(0.05)
        self.assertEqual(len(self.go2rtc.calls), calls)

    def test_retries_until_go2rtc_answers(self):
        self.go2rtc.add("fv_transcode_480p_front_door", "x")
        self.go2rtc.error = "status"

        self.transcoder.start(lambda: self.config)
        self.wait_for(lambda: len(self.go2rtc.calls) >= 2)
        self.go2rtc.error = None

        self.wait_for(lambda: self.transcoder._thread is None)
        self.assertNotIn("fv_transcode_480p_front_door", self.go2rtc.streams)

    def test_runs_while_a_stream_is_used(self):
        self.transcoder.start(lambda: self.config)
        self.wait_for(lambda: self.transcoder._thread is None)

        name = self.register()
        self.go2rtc.watch(name)
        time.sleep(0.05)
        self.assertIsNotNone(self.transcoder._thread)

        del self.go2rtc.streams[name]
        self.clock.now += 100
        self.wait_for(lambda: self.transcoder._thread is None)


class TestStreamAccess(unittest.TestCase):
    PATHS = ["/live/mse/api/ws", "/live/webrtc/api/ws", "/api/go2rtc/webrtc"]
    FRONT = "fv_transcode_480p_front_door"
    BACK = "fv_transcode_480p_back_door"

    def setUp(self):
        self.config = make_config()
        self.request = types.SimpleNamespace(
            app=types.SimpleNamespace(frigate_config=self.config), headers={}
        )
        self.known = [self.FRONT, self.BACK, "back_door"]

        def get(url: str, timeout: float) -> Any:
            assert timeout
            return types.SimpleNamespace(
                ok=True, json=lambda: {name: {} for name in self.known}
            )

        patcher = patch("frigate.api.auth.requests.get", side_effect=get)
        patcher.start()
        self.addCleanup(patcher.stop)

    def denied(self, path: str, src: str, role: str) -> bool:
        url = f"{path}?src={quote(src)}"
        return deny_response_for_go2rtc_stream(url, role, self.request) == 403

    def test_each_role_on_each_path(self):
        for path in self.PATHS:
            for role, src, denied in [
                ("admin", self.FRONT, False),
                ("admin", self.BACK, False),
                ("viewer", self.BACK, False),
                ("limited", self.FRONT, False),
                ("limited", self.BACK, True),
            ]:
                with self.subTest(path=path, role=role, src=src):
                    self.assertEqual(self.denied(path, src, role), denied)

    def test_a_matching_name_that_go2rtc_does_not_have_is_denied(self):
        self.known = ["back_door"]

        for path in self.PATHS:
            for role in ["admin", "viewer", "limited"]:
                with self.subTest(path=path, role=role):
                    self.assertTrue(self.denied(path, self.FRONT, role))

    def test_one_allowed_source_does_not_allow_another(self):
        url = f"/live/mse/api/ws?src={self.FRONT}&src={self.BACK}"

        self.assertEqual(
            deny_response_for_go2rtc_stream(url, "limited", self.request), 403
        )

    def test_only_exact_names_belong_to_a_camera(self):
        self.assertEqual(transcode_stream_camera(self.config, self.FRONT), "front_door")

        for name in [
            "fv_transcode_1080p_front_door",
            "fv_transcode_480p_front_door_2",
            "fv_transcode_480p_front",
            "fv_transcode_480p_side_front_door",
            "xfv_transcode_480p_front_door",
        ]:
            with self.subTest(name=name):
                self.assertIsNone(transcode_stream_camera(self.config, name))
                self.known = [name]
                self.assertTrue(self.denied(self.PATHS[0], name, "limited"))

    def test_a_config_stream_gets_no_camera_from_its_name(self):
        self.config = make_config(go2rtc={"streams": {self.FRONT: "rtsp://10.0.0.5"}})
        self.request.app.frigate_config = self.config
        self.known = [self.FRONT]

        self.assertTrue(self.denied(self.PATHS[0], self.FRONT, "limited"))

    def test_names(self):
        self.assertEqual(stream_name("front_door", "480p"), self.FRONT)


if __name__ == "__main__":
    unittest.main()
