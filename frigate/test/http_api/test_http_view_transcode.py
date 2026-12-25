"""API tests of viewing transcodes, and of /vod/ that the recording ones mirror."""

import inspect
import json
import os
import shutil
import subprocess as sp
import tempfile
import unittest
from types import SimpleNamespace
from typing import Any
from unittest.mock import PropertyMock, patch
from urllib.parse import parse_qs, urljoin, urlsplit

from fastapi import HTTPException

from frigate.api import falconview_transcode
from frigate.api.auth import require_admin_by_default
from frigate.config.camera.ffmpeg import FfmpegConfig
from frigate.models import Recordings
from frigate.test.http_api.base_http_test import AuthTestClient, BaseTestHttp
from frigate.test.test_view_transcode_live import FakeGo2rtc
from frigate.view_transcode import recording as recording_module
from frigate.view_transcode.cache import SegmentCache
from frigate.view_transcode.live import LiveTranscoder
from frigate.view_transcode.recording import (
    RecordingTranscoder,
    SourceMissing,
    TranscodeBusy,
    TranscodeFailed,
)

T0 = 1700000000.0
BASE = "/falconview/transcode"


def playlist_url(
    start: float, end: float, camera: str = "front_door", quality: str = "144p"
) -> str:
    return f"{BASE}/{camera}/{quality}/start/{start}/end/{end}/index.m3u8"


def segment_url(
    recording_id: str,
    query: str = "from=0&to=10000&offset=0",
    camera: str = "front_door",
    quality: str = "144p",
) -> str:
    return f"{BASE}/{camera}/{quality}/segment/{recording_id}.ts?{query}"


def parse_playlist(text: str) -> list[tuple[float, str]]:
    """Return the duration and URL of every segment."""
    lines = text.splitlines()
    return [
        (float(line.removeprefix("#EXTINF:").rstrip(",")), lines[i + 1])
        for i, line in enumerate(lines)
        if line.startswith("#EXTINF:")
    ]


class ViewTranscodeHttpTest(BaseTestHttp):
    def setUp(self):
        super().setUp([Recordings])
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = temp.name

        camera = self.minimal_config["cameras"]["front_door"]
        self.minimal_config["cameras"]["back_door"] = json.loads(json.dumps(camera))
        self.minimal_config["ffmpeg"] = {"hwaccel_args": ""}
        self.minimal_config["auth"] = {"roles": {"limited": ["front_door"]}}
        self.minimal_config["view_transcode"] = {
            "enabled": True,
            "qualities": [
                {"height": 720, "bitrate": 800},
                {"height": 144, "bitrate": 100},
            ],
        }

        self.transcoder = RecordingTranscoder(
            SegmentCache(os.path.join(self.root, "transcode_cache"))
        )
        patcher = patch.object(
            falconview_transcode, "recording_transcoder", self.transcoder
        )
        patcher.start()
        self.addCleanup(patcher.stop)

        self.live = LiveTranscoder()

        for target in [
            "frigate.api.falconview_transcode.live_transcoder",
            "frigate.api.fastapi_app.live_transcoder",
        ]:
            patcher = patch(target, self.live)
            patcher.start()
            self.addCleanup(patcher.stop)

        # no cleanup thread, and no real go2rtc
        patcher = patch.object(self.live, "start")
        self.live_start = patcher.start()
        self.addCleanup(patcher.stop)

        self.app = self.create_app(enforce_default_admin=True)

    def add(
        self,
        recording_id: str,
        start: float,
        duration: float = 10.0,
        camera: str = "front_door",
        path: str | None = None,
    ) -> str:
        if path is None:
            path = os.path.join(self.root, f"{recording_id}.mp4")
            open(path, "wb").close()

        Recordings.insert(
            id=recording_id,
            camera=camera,
            path=path,
            start_time=start,
            end_time=start + duration,
            duration=duration,
            motion=0,
            segment_size=1,
        ).execute()
        return path


class TestVodResponseIsUnchanged(ViewTranscodeHttpTest):
    """/vod/ and the transcode playlists are built from the same clips."""

    def setUp(self):
        super().setUp()
        self.add("a", T0, path="/r/a.mp4")
        self.add("b", T0 + 10, path="/r/b.mp4")
        self.add("c", T0 + 100, path="/r/c.mp4")

    def test_vod_response_bytes(self):
        with (
            patch("frigate.api.media.get_keyframe_before", return_value=4000),
            AuthTestClient(self.app) as client,
        ):
            response = client.get(f"/vod/front_door/start/{T0 + 5}/end/{T0 + 103}")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.content,
            b'{"cache":true,"discontinuity":false,"consistentSequenceMediaInfo":true,'
            b'"durations":[6000,10000,3000],"segment_duration":10000,'
            b'"sequences":[{"clips":['
            b'{"type":"source","path":"/r/a.mp4","clipFrom":4000,"keyFrameDurations":[6000]},'
            b'{"type":"source","path":"/r/b.mp4","keyFrameDurations":[10000]},'
            b'{"type":"source","path":"/r/c.mp4","keyFrameDurations":[3000]}]}]}',
        )

    def test_vod_without_recordings(self):
        with AuthTestClient(self.app) as client:
            response = client.get(f"/vod/front_door/start/{T0 + 500}/end/{T0 + 600}")

        self.assertEqual(response.status_code, 404)
        self.assertEqual(
            response.json(), {"success": False, "message": "No recordings found."}
        )


class TestPlaylist(ViewTranscodeHttpTest):
    def setUp(self):
        super().setUp()
        self.add("a", T0, path="/media/a.mp4")
        self.add("b", T0 + 10, path="/media/b.mp4")
        # after a gap
        self.add("c", T0 + 100, path="/media/c.mp4")

    def test_timeline_matches_vod(self):
        # keyframes found, not found, and a clip that ends up too short
        for keyframe, start, end in [
            (4000, T0 + 5, T0 + 103),
            (None, T0 + 5, T0 + 103),
            (0, T0, T0 + 200),
            (9950, T0 + 9.96, T0 + 100.05),
            (None, T0 + 2.5, T0 + 7.5),
        ]:
            with (
                self.subTest(keyframe=keyframe, start=start, end=end),
                patch("frigate.api.media.get_keyframe_before", return_value=keyframe),
                AuthTestClient(self.app) as client,
            ):
                vod = client.get(f"/vod/front_door/start/{start}/end/{end}").json()
                text = client.get(playlist_url(start, end)).text
                clips = vod["sequences"][0]["clips"]
                segments = parse_playlist(text)

                self.assertEqual(
                    [round(d * 1000) for d, _ in segments], vod["durations"]
                )
                offset = 0

                for clip, (duration, url) in zip(clips, segments, strict=True):
                    query = parse_qs(urlsplit(url).query)
                    start_ms = clip.get("clipFrom", 0)

                    self.assertIn(f"/{clip['path'][7]}.ts?", url)
                    self.assertEqual(int(query["from"][0]), start_ms)
                    self.assertEqual(
                        int(query["to"][0]), start_ms + round(duration * 1000)
                    )
                    self.assertEqual(int(query["offset"][0]), offset)
                    offset += round(duration * 1000)

    def test_format(self):
        with AuthTestClient(self.app) as client:
            response = client.get(playlist_url(T0, T0 + 20))

        self.assertEqual(
            response.headers["content-type"], "application/vnd.apple.mpegurl"
        )
        self.assertEqual(
            response.text,
            "#EXTM3U\n"
            "#EXT-X-VERSION:3\n"
            "#EXT-X-TARGETDURATION:10\n"
            "#EXT-X-MEDIA-SEQUENCE:0\n"
            "#EXT-X-PLAYLIST-TYPE:VOD\n"
            "#EXT-X-INDEPENDENT-SEGMENTS\n"
            "#EXTINF:10.000,\n"
            "../../../../segment/a.ts?from=0&to=10000&offset=0\n"
            "#EXTINF:10.000,\n"
            "../../../../segment/b.ts?from=0&to=10000&offset=10000\n"
            "#EXT-X-ENDLIST\n",
        )
        # behind a proxy that serves the API under a prefix
        url = urljoin(
            f"http://host/api{playlist_url(T0, T0 + 20)}",
            parse_playlist(response.text)[0][1],
        )
        self.assertEqual(
            urlsplit(url).path, "/api/falconview/transcode/front_door/144p/segment/a.ts"
        )

    def test_not_found_and_invalid(self):
        with AuthTestClient(self.app) as client:
            for url, status in [
                (playlist_url(T0 + 500, T0 + 600), 404),
                (playlist_url(T0 + 20, T0), 404),
                (playlist_url(T0, T0 + 20, camera="nope"), 404),
                (playlist_url(T0, T0 + 20, quality="480p"), 404),
                (playlist_url("nan", T0), 400),
                (playlist_url(T0, "inf"), 400),
                (playlist_url(0, T0), 400),
                (playlist_url(T0, T0 + 90001), 400),
            ]:
                with self.subTest(url=url):
                    self.assertEqual(client.get(url).status_code, status)


class TestAccess(ViewTranscodeHttpTest):
    def setUp(self):
        super().setUp()
        self.add("a", T0)
        self.add("z", T0, camera="back_door")

    def get(self, url: str, role: str) -> int:
        with AuthTestClient(self.app) as client:
            return client.get(
                url, headers={"remote-user": role, "remote-role": role}
            ).status_code

    @patch.object(LiveTranscoder, "limits", return_value=(12, None))
    def test_discovery(self, _limits):
        with AuthTestClient(self.app) as client:
            response = client.get(
                BASE, headers={"remote-user": "bob", "remote-role": "viewer"}
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json(),
            {
                "enabled": True,
                "live": True,
                "qualities": [
                    {"id": "720p", "height": 720, "bitrate": 800},
                    {"id": "144p", "height": 144, "bitrate": 100},
                ],
                "max_live_streams": 12,
                "live_available": None,
            },
        )

    def test_discovery_requires_a_user(self):
        with AuthTestClient(self.app) as client:
            response = client.get(
                BASE, headers={"remote-user": "anonymous", "remote-role": "viewer"}
            )

        self.assertIn(response.status_code, (401, 403))

    def test_camera_access(self):
        with patch.object(self.transcoder, "segment", return_value=b"ts"):
            for camera, role, status in [
                ("front_door", "admin", 200),
                ("front_door", "viewer", 200),
                ("front_door", "limited", 200),
                ("back_door", "viewer", 200),
                ("back_door", "limited", 403),
            ]:
                recording_id = "a" if camera == "front_door" else "z"

                for url in [
                    playlist_url(T0, T0 + 10, camera=camera),
                    segment_url(recording_id, camera=camera),
                ]:
                    with self.subTest(url=url, role=role):
                        self.assertEqual(self.get(url, role), status)

    def test_recording_must_belong_to_the_camera(self):
        with patch.object(self.transcoder, "segment", return_value=b"ts") as segment:
            self.assertEqual(self.get(segment_url("z"), "limited"), 404)
            self.assertEqual(self.get(segment_url("missing"), "admin"), 404)

        segment.assert_not_called()

    def test_only_this_prefix_skips_the_admin_requirement(self):
        checker = require_admin_by_default()

        class Request:
            headers = {"remote-role": "viewer"}
            scope: dict[str, Any] = {}

            def __init__(self, path: str):
                self.url = type("Url", (), {"path": path})

        for path in [BASE, f"{BASE}/front_door/144p/segment/a.ts"]:
            self.assertIsNone(self.run_checker(checker, Request(path)))

        for path in ["/falconview/transcoder", "/falconview/other", "/falconview"]:
            with self.subTest(path=path), self.assertRaises(HTTPException):
                self.run_checker(checker, Request(path))

    def run_checker(self, checker, request) -> None:
        coroutine = checker(request)

        try:
            coroutine.send(None)
        except StopIteration as stop:
            return stop.value

        self.fail("The checker did not finish")

    def test_disabled(self):
        self.app.frigate_config.view_transcode.enabled = False

        with AuthTestClient(self.app) as client:
            self.assertEqual(
                client.get(BASE).json(),
                {
                    "enabled": False,
                    "live": False,
                    "qualities": [],
                    "max_live_streams": 0,
                    "live_available": 0,
                },
            )
            self.assertEqual(client.get(playlist_url(T0, T0 + 10)).status_code, 404)
            self.assertEqual(client.get(segment_url("a")).status_code, 404)


class TestSegment(ViewTranscodeHttpTest):
    def setUp(self):
        super().setUp()
        self.path = self.add("a", T0)

    def test_rejects_invalid_parameters(self):
        with (
            patch.object(self.transcoder, "segment") as segment,
            AuthTestClient(self.app) as client,
        ):
            for query in [
                "",
                "from=0&to=10000",
                "from=-1&to=10000&offset=0",
                "from=0.5&to=10000&offset=0",
                "from=0&to=10000&offset=1e3",
                "from=5000&to=5000&offset=0",
                "from=5000&to=4000&offset=0",
                "from=0&to=99&offset=0",
                "from=0&to=10001&offset=0",
                "from=0&to=600000&offset=0",
                "from=0&to=10000&offset=90600001",
                "from=0&to=10000&offset=999999999999999",
                "from=0;ls&to=10000&offset=0",
                "from=%200&to=10000&offset=0",
            ]:
                with self.subTest(query=query):
                    response = client.get(segment_url("a", query))

                    self.assertEqual(response.status_code, 400)

        segment.assert_not_called()

    def test_errors_do_not_leak_details(self):
        with AuthTestClient(self.app) as client:
            for error, status in [
                (TranscodeBusy, 503),
                (TranscodeFailed, 500),
                (SourceMissing, 404),
            ]:
                with (
                    self.subTest(error=error),
                    patch.object(self.transcoder, "segment", side_effect=error),
                ):
                    response = client.get(segment_url("a"))

                    self.assertEqual(response.status_code, status)
                    self.assertNotIn(self.root, response.text)
                    self.assertEqual(response.json()["success"], False)
                    self.assertEqual(
                        response.headers.get("retry-after"),
                        "5" if status == 503 else None,
                    )

    def test_passes_the_limits_of_the_config(self):
        with (
            patch.object(self.transcoder, "segment", return_value=b"ts") as segment,
            AuthTestClient(self.app) as client,
        ):
            response = client.get(segment_url("a", "from=4000&to=10000&offset=20000"))

        self.assertEqual(response.headers["content-type"], "video/mp2t")
        self.assertEqual(response.headers["cache-control"], "no-store")
        spec, _, offset, max_jobs, cache_bytes = segment.call_args.args
        self.assertEqual(
            (spec.from_ms, spec.to_ms, spec.height, spec.bitrate, offset),
            (4000, 10000, 144, 100, 20000),
        )
        self.assertEqual((max_jobs, cache_bytes), (2, 2048 * 1024 * 1024))

    def test_blocking_routes_run_on_worker_threads(self):
        for route in [
            falconview_transcode.view_transcode_playlist,
            falconview_transcode.view_transcode_segment,
        ]:
            self.assertFalse(inspect.iscoroutinefunction(route))

    def test_startup_removes_temp_files(self):
        with (
            patch("frigate.api.fastapi_app.recording_transcoder", self.transcoder),
            patch.object(self.transcoder.cache, "remove_temp_files") as remove,
            AuthTestClient(self.app) as client,
        ):
            client.get(BASE)

        remove.assert_called_once_with()


def live_url(camera: str = "front_door") -> str:
    return f"{BASE}/{camera}/live"


class TestLive(ViewTranscodeHttpTest):
    def setUp(self):
        super().setUp()
        self.go2rtc = FakeGo2rtc("front_door", "back_door")

        for target, fake in [
            ("frigate.view_transcode.live.requests.request", self.go2rtc.request),
            ("frigate.api.camera.requests.get", self.get_streams),
            ("frigate.api.auth.requests.get", self.get_streams),
        ]:
            patcher = patch(target, side_effect=fake)
            patcher.start()
            self.addCleanup(patcher.stop)

    def get_streams(self, url: str, params: Any = None, timeout: float = 0) -> Any:
        streams = self.go2rtc.streams
        data = streams[params["src"]] if params else streams
        return SimpleNamespace(ok=True, json=lambda: json.loads(json.dumps(data)))

    def post(self, client, camera: str = "front_door", role: str = "admin", **body):
        return client.post(
            live_url(camera),
            json=body or {"quality": "144p"},
            headers={"remote-user": role, "remote-role": role},
        )

    def test_returns_the_stream(self):
        with AuthTestClient(self.app) as client:
            response = self.post(client)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"stream": "fv_transcode_144p_front_door"})
        self.assertIn("fv_transcode_144p_front_door", self.go2rtc.streams)
        self.live_start.assert_called_once()

    def test_camera_access(self):
        with AuthTestClient(self.app) as client:
            for camera, role, status in [
                ("front_door", "viewer", 200),
                ("front_door", "limited", 200),
                ("back_door", "viewer", 200),
                ("back_door", "limited", 403),
            ]:
                with self.subTest(camera=camera, role=role):
                    response = self.post(client, camera, role)
                    self.assertEqual(response.status_code, status)

    def test_stream_list_and_details_follow_camera_access(self):
        limited = {"remote-user": "limited", "remote-role": "limited"}

        with AuthTestClient(self.app) as client:
            self.post(client, "front_door")
            self.post(client, "back_door")
            listed = client.get("/go2rtc/streams", headers=limited).json()

            self.assertEqual(
                sorted(listed), ["front_door", "fv_transcode_144p_front_door"]
            )

            for name, status in [
                ("fv_transcode_144p_front_door", 200),
                ("fv_transcode_144p_back_door", 403),
            ]:
                response = client.get(f"/go2rtc/streams/{name}", headers=limited)
                self.assertEqual(response.status_code, status)

    def test_not_found(self):
        with AuthTestClient(self.app) as client:
            self.assertEqual(self.post(client, "nope").status_code, 404)
            self.assertEqual(self.post(client, quality="480p").status_code, 404)
            del self.go2rtc.streams["front_door"]
            self.assertEqual(self.post(client).status_code, 404)
            self.app.frigate_config.view_transcode.enabled = False
            self.assertEqual(self.post(client, "back_door").status_code, 404)

    def test_invalid_body(self):
        with AuthTestClient(self.app) as client:
            self.assertEqual(client.post(live_url(), json={}).status_code, 422)

    def test_busy(self):
        self.app.frigate_config.view_transcode.max_live_streams = 1

        with AuthTestClient(self.app) as client:
            self.post(client, "front_door")
            response = self.post(client, "back_door")

        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.headers["retry-after"], "5")

    def test_go2rtc_unavailable(self):
        self.go2rtc.error = "connection"

        with AuthTestClient(self.app) as client:
            response = self.post(client)

        self.assertEqual(response.status_code, 502)
        self.assertNotIn("1984", response.text)

    def test_does_not_run_on_the_event_loop(self):
        self.assertFalse(
            inspect.iscoroutinefunction(falconview_transcode.view_transcode_live)
        )


def _find_binary(name: str) -> str | None:
    bundled = getattr(FfmpegConfig(), f"{name}_path")
    return bundled if os.path.isfile(bundled) else shutil.which(name)


FFMPEG = _find_binary("ffmpeg")
FFPROBE = _find_binary("ffprobe")


def _encoders() -> str:
    if not FFMPEG:
        return ""

    return sp.run(
        [FFMPEG, "-hide_banner", "-encoders"], capture_output=True
    ).stdout.decode()


ENCODERS = _encoders()


@unittest.skipUnless(FFPROBE and "libx264" in ENCODERS, "ffmpeg is not available")
class TestEndToEnd(ViewTranscodeHttpTest):
    """Real recordings, transcoded on the CPU."""

    FPS = 10
    # first timestamp of a playlist, see TIMESTAMP_BASE
    BASE_PTS = 10.0

    def setUp(self):
        super().setUp()

        for patcher in [
            patch.object(
                FfmpegConfig,
                "ffmpeg_path",
                new_callable=PropertyMock,
                return_value=FFMPEG,
            ),
            patch.object(
                FfmpegConfig,
                "ffprobe_path",
                new_callable=PropertyMock,
                return_value=FFPROBE,
            ),
            patch("frigate.util.media.FFPROBE_PATH", FFPROBE),
        ]:
            patcher.start()
            self.addCleanup(patcher.stop)

        self.encodes: list[list[str]] = []
        real_run = recording_module._run

        def spy(cmd: list[str], timeout: float) -> bytes:
            if "-force_key_frames" in cmd or "h264_rkmpp" in cmd:
                self.encodes.append(cmd)

            return real_run(cmd, timeout)

        patcher = patch.object(recording_module, "_run", spy)
        patcher.start()
        self.addCleanup(patcher.stop)

    def make_source(self, name: str, audio: str | None = "aac") -> str:
        """A 10 second recording with a keyframe every 4 seconds."""
        path = os.path.join(self.root, f"{name}.mp4")
        codec = (
            ["libx265", "-x265-params", "keyint=40:min-keyint=40:log-level=error"]
            if "libx265" in ENCODERS
            else ["libx264", "-g", "40", "-keyint_min", "40", "-sc_threshold", "0"]
        )
        cmd = [FFMPEG, "-v", "error", "-y"]
        cmd += ["-f", "lavfi", "-i", f"testsrc=size=640x360:rate={self.FPS}"]

        if audio:
            cmd += ["-f", "lavfi", "-i", "sine=frequency=500:sample_rate=16000"]
            cmd += ["-c:a", audio]

        cmd += ["-t", "10", "-c:v", *codec, "-pix_fmt", "yuv420p", path]
        sp.run(cmd, check=True, capture_output=True, timeout=60)
        return path

    def probe(self, data: bytes) -> dict[str, Any]:
        path = os.path.join(self.root, "probe.ts")

        with open(path, "wb") as file:
            file.write(data)

        output = sp.run(
            [
                FFPROBE,
                "-v",
                "error",
                "-show_streams",
                "-show_packets",
                "-of",
                "json",
                path,
            ],
            check=True,
            capture_output=True,
        ).stdout
        result = json.loads(output)
        streams = {s["codec_type"]: s for s in result["streams"]}
        packets = {
            kind: [p for p in result["packets"] if p["stream_index"] == stream["index"]]
            for kind, stream in streams.items()
        }
        return {"streams": streams, "packets": packets}

    def play(
        self, client, start: float, end: float, **kwargs: str
    ) -> list[tuple[float, bytes]]:
        url = playlist_url(start, end, **kwargs)
        playlist = client.get(url)
        self.assertEqual(playlist.status_code, 200, playlist.text)
        segments = []

        for duration, segment in parse_playlist(playlist.text):
            response = client.get(urljoin(url, segment))
            self.assertEqual(response.status_code, 200, response.text)
            segments.append((duration, response.content))

        return segments

    def check(
        self,
        segments: list[tuple[float, bytes]],
        size: tuple[int, int],
        audio: bool = True,
    ) -> None:
        """Check every segment and that they join into one continuous stream."""
        frame = 1 / self.FPS
        position = self.BASE_PTS

        for duration, data in segments:
            info = self.probe(data)
            video = info["streams"]["video"]
            packets = info["packets"]["video"]
            pts = [float(p["pts_time"]) for p in packets]

            self.assertEqual(video["codec_name"], "h264")
            self.assertEqual((video["width"], video["height"]), size)
            self.assertEqual(video["has_b_frames"], 0)
            self.assertIn("K", packets[0]["flags"])
            self.assertAlmostEqual(pts[0], position, delta=0.002)
            self.assertAlmostEqual(pts[-1] + frame, position + duration, delta=0.002)

            keyframes = [float(p["pts_time"]) for p in packets if "K" in p["flags"]] + [
                position + duration
            ]

            for first, second in zip(keyframes, keyframes[1:]):
                self.assertLessEqual(second - first, 2.0 + 0.002)

            if audio:
                self.assertEqual(info["streams"]["audio"]["codec_name"], "aac")
                sound = info["packets"]["audio"]
                first = float(sound[0]["pts_time"])
                last = float(sound[-1]["pts_time"]) + float(sound[-1]["duration_time"])
                self.assertAlmostEqual(first, position, delta=0.08)
                self.assertAlmostEqual(last, position + duration, delta=0.14)
            else:
                self.assertNotIn("audio", info["streams"])

            position += duration

        joined = self.probe(b"".join(data for _, data in segments))
        times = [float(p["dts_time"]) for p in joined["packets"]["video"]]
        self.assertEqual(len(times), round((position - self.BASE_PTS) * self.FPS))

        for first, second in zip(times, times[1:]):
            self.assertAlmostEqual(second - first, frame, delta=0.002)

    def add_three(self) -> None:
        source = self.make_source("source")

        for i, name in enumerate("abc"):
            path = os.path.join(self.root, f"{name}.mp4")
            shutil.copy(source, path)
            self.add(name, T0 + i * 10, path=path)

    def test_whole_recordings(self):
        self.add_three()

        with AuthTestClient(self.app) as client:
            segments = self.play(client, T0, T0 + 30)

        self.assertEqual([d for d, _ in segments], [10.0, 10.0, 10.0])
        self.check(segments, (256, 144))

    def test_range_inside_recordings_and_shared_cache(self):
        self.add_three()

        with AuthTestClient(self.app) as client:
            segments = self.play(client, T0 + 5, T0 + 23)

            # the start moves back to the keyframe at 4 seconds
            self.assertEqual([d for d, _ in segments], [6.0, 10.0, 3.0])
            self.check(segments, (256, 144))
            self.assertEqual(len(self.encodes), 3)

            # only the first clip differs, and the others move on the timeline
            other = self.play(client, T0, T0 + 23)

        self.assertEqual([d for d, _ in other], [10.0, 10.0, 3.0])
        self.check(other, (256, 144))
        self.assertEqual(len(self.encodes), 4)

    def test_source_is_not_scaled_up(self):
        self.add("a", T0, path=self.make_source("a"))

        with AuthTestClient(self.app) as client:
            segments = self.play(client, T0, T0 + 10, quality="720p")

        self.check(segments, (640, 360))

    def test_recordings_without_audio_and_with_a_gap(self):
        source = self.make_source("a", audio=None)
        self.add("a", T0, path=source)
        later = os.path.join(self.root, "b.mp4")
        shutil.copy(source, later)
        self.add("b", T0 + 500, path=later)

        with AuthTestClient(self.app) as client:
            segments = self.play(client, T0, T0 + 510)

        self.assertEqual(len(segments), 2)
        self.check(segments, (256, 144), audio=False)

    def test_other_audio_is_encoded_to_aac(self):
        self.add("a", T0, path=self.make_source("a", audio="ac3"))

        with AuthTestClient(self.app) as client:
            segments = self.play(client, T0, T0 + 10)

        self.assertEqual(
            self.probe(segments[0][1])["streams"]["audio"]["codec_name"], "aac"
        )

    def test_deleted_recordings_cannot_be_watched(self):
        path = self.make_source("a")
        self.add("a", T0, path=path)

        with AuthTestClient(self.app) as client:
            self.assertEqual(client.get(segment_url("a")).status_code, 200)
            os.rename(path, f"{path}.gone")
            self.assertEqual(client.get(segment_url("a")).status_code, 404)
            os.rename(f"{path}.gone", path)
            Recordings.delete().where(Recordings.id == "a").execute()
            self.assertEqual(client.get(segment_url("a")).status_code, 404)

    def test_failing_hardware_does_not_encode_on_the_cpu(self):
        self.add("a", T0, path=self.make_source("a"))
        camera = self.app.frigate_config.cameras["front_door"]
        camera.ffmpeg.hwaccel_args = "preset-rkmpp"

        if "h264_rkmpp" in ENCODERS and os.path.exists("/dev/mpp_service"):
            self.skipTest("rkmpp is available")

        with AuthTestClient(self.app) as client:
            response = client.get(segment_url("a"))

        self.assertEqual(response.status_code, 500)
        # the second try decodes on the CPU, neither encodes there
        self.assertEqual(len(self.encodes), 2)
        self.assertTrue(all("h264_rkmpp" in cmd for cmd in self.encodes))
        self.assertEqual(os.listdir(self.transcoder.cache.directory), [])


if __name__ == "__main__":
    unittest.main()
