"""Tests of the viewing transcode config, commands, cache and concurrency."""

import os
import re
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from pydantic import ValidationError

from frigate.api.media_auth import deny_response_for_media_uri
from frigate.config import FrigateConfig
from frigate.config.view_transcode import ViewTranscodeConfig
from frigate.const import CLIPS_DIR, TRANSCODE_CACHE_DIR
from frigate.ffmpeg_presets import parse_preset_view_transcode
from frigate.util import media as media_util
from frigate.view_transcode import recording
from frigate.view_transcode.cache import SegmentCache
from frigate.view_transcode.recording import (
    FfmpegOptions,
    RecordingTranscoder,
    SegmentSpec,
    SourceInfo,
    SourceMissing,
    TranscodeBusy,
    TranscodeFailed,
    TranscodeTimeout,
    encode_command,
    remux_command,
)
from frigate.view_transcode.sizes import output_size

_CHECKOUT_NGINX_CONF = os.path.join(
    os.path.dirname(__file__),
    "../../docker/main/rootfs/usr/local/nginx/conf/nginx.conf",
)
# the image has no checkout, only the installed config
NGINX_CONF = (
    _CHECKOUT_NGINX_CONF
    if os.path.isfile(_CHECKOUT_NGINX_CONF)
    else "/usr/local/nginx/conf/nginx.conf"
)

CONFIG = {
    "mqtt": {"host": "mqtt"},
    "cameras": {
        "front_door": {
            "ffmpeg": {
                "inputs": [{"path": "rtsp://10.0.0.1:554/video", "roles": ["detect"]}]
            },
            "detect": {"height": 1080, "width": 1920, "fps": 5},
        }
    },
}

MIB = 1024 * 1024


def options(hwaccel_args: str | list[str] = "") -> FfmpegOptions:
    return FfmpegOptions("ffmpeg", "ffprobe", hwaccel_args, 0)


class TestViewTranscodeConfig(unittest.TestCase):
    def test_disabled_by_default(self):
        config = FrigateConfig(**CONFIG).view_transcode

        self.assertFalse(config.enabled)
        self.assertEqual(
            [(q.id, q.height, q.bitrate) for q in config.qualities],
            [("720p", 720, 800), ("480p", 480, 400), ("360p", 360, 200)],
        )
        self.assertEqual(config.max_recording_jobs, 2)
        self.assertEqual(config.cache_size_mb, 2048)
        self.assertIsNone(config.max_live_streams)

    def test_live_limit_can_be_set(self):
        for limit in (None, 1, 3, 16):
            with self.subTest(limit=limit):
                config = ViewTranscodeConfig(max_live_streams=limit)
                self.assertEqual(config.max_live_streams, limit)

    def test_rejects_values_out_of_range(self):
        for invalid in [
            {"qualities": [{"height": 142, "bitrate": 100}]},
            {"qualities": [{"height": 2162, "bitrate": 100}]},
            {"qualities": [{"height": 480, "bitrate": 63}]},
            {
                "qualities": [
                    {"height": 480, "bitrate": 100},
                    {"height": 480, "bitrate": 200},
                ]
            },
            {"max_recording_jobs": 0},
            {"max_recording_jobs": 9},
            {"max_live_streams": 0},
            {"max_live_streams": 17},
            {"cache_size_mb": 255},
            {"unknown": True},
        ]:
            with self.subTest(invalid=invalid), self.assertRaises(ValidationError):
                ViewTranscodeConfig(**invalid)


class TestOutputSize(unittest.TestCase):
    def test_width_is_the_nearest_even_number(self):
        self.assertEqual(output_size(2560, 1440, 480), (854, 480))
        self.assertEqual(output_size(1920, 1080, 480), (854, 480))
        self.assertEqual(output_size(2560, 1440, 720), (1280, 720))
        self.assertEqual(output_size(640, 480, 360), (480, 360))

    def test_never_scales_up(self):
        self.assertEqual(output_size(640, 360, 720), (640, 360))
        self.assertEqual(output_size(1280, 720, 720), (1280, 720))


class TestCommands(unittest.TestCase):
    spec = SegmentSpec("id", "/rec/a.mp4", 4004, 10000, 480, 400)
    info = SourceInfo(2560, 1440, "aac")

    def test_rkmpp_command(self):
        for preset in [
            "preset-rkmpp",
            "preset-rk-h264",
            "preset-rk-h265",
            "preset-rkmpp-no-dump_extra",
        ]:
            with self.subTest(preset=preset):
                cmd = encode_command(self.spec, options(preset), self.info, "/c/x")

                self.assertEqual(
                    " ".join(cmd),
                    "nice -n 19 ffmpeg -hide_banner -loglevel error -nostdin -y "
                    "-hwaccel rkmpp -hwaccel_output_format drm_prime "
                    "-ss 4.004 -i /rec/a.mp4 -t 5.996 -map 0:v:0 -map 0:a:0? "
                    "-vf scale_rkrga=w=854:h=480:format=nv12:force_original_aspect_ratio=0 "
                    "-c:v h264_rkmpp -profile:v high -bf 0 -g 50 "
                    "-b:v 400k -maxrate 400k -bufsize 800k "
                    "-c:a copy -copypriorss:a 0 "
                    "-muxdelay 0 -muxpreload 0 -avoid_negative_ts disabled "
                    "-output_ts_offset 10 -f mpegts /c/x",
                )

    def test_cpu_command(self):
        cmd = " ".join(
            encode_command(self.spec, options(), self.info, "/c/x"),
        )

        self.assertNotIn("-hwaccel", cmd)
        self.assertIn("-vf scale=w=854:h=480,format=yuv420p ", cmd)
        self.assertIn("-c:v libx264 ", cmd)
        self.assertIn("-bf 0 ", cmd)
        self.assertIn("-force_key_frames expr:gte(t,n_forced*2) ", cmd)

    def test_unsupported_and_custom_hwaccel_use_the_cpu(self):
        for args in ["preset-intel-qsv-h264", "preset-jetson-h265", ["-hwaccel", "x"]]:
            with self.subTest(args=args):
                input_args, output_args = parse_preset_view_transcode(
                    args, 0, 854, 480, 400
                )

                self.assertEqual(input_args, [])
                self.assertIn("libx264", output_args)

    def test_vaapi_and_nvidia_stay_on_the_gpu(self):
        with patch("frigate.ffmpeg_presets._gpu_selector.get_gpu_arg") as gpu:
            gpu.return_value = "/dev/dri/renderD128"
            vaapi = parse_preset_view_transcode("preset-vaapi", 0, 854, 480, 400)
            gpu.return_value = "0"
            nvidia = parse_preset_view_transcode("preset-nvidia", 0, 854, 480, 400)

        self.assertIn("/dev/dri/renderD128", vaapi[0])
        self.assertIn("scale_vaapi=w=854:h=480:format=nv12", vaapi[1])
        self.assertIn("h264_vaapi", vaapi[1])
        self.assertIn("cuda", nvidia[0])
        self.assertIn("scale_cuda=w=854:h=480:format=nv12", nvidia[1])
        self.assertIn("h264_nvenc", nvidia[1])

    def test_rkmpp_software_decode_keeps_the_hardware_encoder(self):
        cmd = " ".join(
            encode_command(self.spec, options("preset-rkmpp"), self.info, "/c/x", True)
        )

        self.assertNotIn("-hwaccel", cmd)
        self.assertIn("-vf scale=w=854:h=480,format=nv12 ", cmd)
        self.assertIn("-c:v h264_rkmpp ", cmd)
        self.assertIn("-b:v 400k ", cmd)

    def test_audio_other_than_aac_is_encoded(self):
        cmd = encode_command(
            self.spec, options(), SourceInfo(640, 360, "pcm_alaw"), "/c/x"
        )

        self.assertEqual(cmd[cmd.index("-c:a") + 1], "aac")

    def test_no_seek_at_the_start(self):
        spec = SegmentSpec("id", "/rec/a.mp4", 0, 10000, 480, 400)
        cmd = encode_command(spec, options(), self.info, "/c/x")

        self.assertNotIn("-ss", cmd)

    def test_remux_copies_to_the_offset(self):
        cmd = " ".join(remux_command("ffmpeg", "/c/x.ts", 20500))

        self.assertIn("-copyts -i /c/x.ts -map 0 -c copy ", cmd)
        self.assertIn("-output_ts_offset 20.500 -f mpegts pipe:1", cmd)


class TestSegmentCache(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.directory = os.path.join(temp.name, "transcode_cache")
        self.cache = SegmentCache(self.directory)

    def add(self, name: str, age: int) -> str:
        os.makedirs(self.directory, exist_ok=True)
        path = os.path.join(self.directory, name)

        with open(path, "wb") as file:
            file.write(b"x" * 100)

        used = time.time() - age
        os.utime(path, (used, used))
        return path

    def test_key_covers_every_parameter(self):
        specs = [
            SegmentSpec("id", "/a", 0, 1000, 480, 400),
            SegmentSpec("other", "/a", 0, 1000, 480, 400),
            SegmentSpec("id", "/a", 1, 1000, 480, 400),
            SegmentSpec("id", "/a", 0, 999, 480, 400),
            SegmentSpec("id", "/a", 0, 1000, 360, 400),
            SegmentSpec("id", "/a", 0, 1000, 480, 200),
        ]
        paths = {self.cache.path_for(spec.cache_key) for spec in specs}

        self.assertEqual(len(paths), len(specs))
        self.assertEqual(specs[0].cache_key[0], recording.CACHE_VERSION)
        self.assertEqual({os.path.dirname(p) for p in paths}, {self.directory})

    def test_evicts_the_least_recently_used(self):
        old = self.add("old.ts", 300)
        recent = self.add("recent.ts", 10)
        middle = self.add("middle.ts", 100)

        self.cache.evict(200)

        self.assertFalse(os.path.exists(old))
        self.assertTrue(os.path.exists(recent))
        self.assertTrue(os.path.exists(middle))

    def test_touch_counts_as_use(self):
        old = self.add("old.ts", 300)
        middle = self.add("middle.ts", 100)

        self.assertTrue(self.cache.touch(old))
        self.cache.evict(100)

        self.assertTrue(os.path.exists(old))
        self.assertFalse(os.path.exists(middle))

    def test_pinned_files_are_kept(self):
        old = self.add("old.ts", 300)
        recent = self.add("recent.ts", 10)

        with self.cache.pinned(old), self.cache.pinned(old):
            self.cache.evict(100)
            self.assertTrue(os.path.exists(old))
            self.assertFalse(os.path.exists(recent))

        self.cache.evict(0)
        self.assertFalse(os.path.exists(old))

    def test_removes_temp_files(self):
        kept = self.add("kept.ts", 0)
        left = self.add("half.ts.abc.tmp", 0)

        self.cache.remove_temp_files()

        self.assertTrue(os.path.exists(kept))
        self.assertFalse(os.path.exists(left))

    def test_missing_directory_is_not_an_error(self):
        self.cache.remove_temp_files()
        self.cache.evict(0)
        self.assertFalse(os.path.exists(self.directory))


class TestRecordingTranscoder(unittest.TestCase):
    """Concurrency, with ffmpeg replaced by a controllable fake."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = temp.name
        self.source = os.path.join(self.root, "source.mp4")
        open(self.source, "wb").close()
        self.transcoder = RecordingTranscoder(
            SegmentCache(os.path.join(self.root, "cache")), queue_timeout=0.3
        )
        self.release = threading.Event()
        self.release.set()
        self.lock = threading.Lock()
        self.encodes = 0
        self.running = 0
        self.peak = 0
        self.fail = False
        self.decode_error: Exception | None = None
        self.commands: list[list[str]] = []
        self.hwaccel_args = ""

        probe = patch.object(
            recording, "probe_source", return_value=SourceInfo(1280, 720, "aac")
        )
        run = patch.object(recording, "_run", self.fake_run)
        probe.start()
        run.start()
        self.addCleanup(patch.stopall)

    def fake_run(self, cmd: list[str], timeout: float) -> bytes:
        if cmd[-1] == "pipe:1":
            return b"remuxed"

        with self.lock:
            self.encodes += 1
            self.commands.append(cmd)
            self.running += 1
            self.peak = max(self.peak, self.running)

        try:
            self.release.wait(5)

            if self.fail:
                raise TranscodeFailed

            if self.decode_error is not None and "-hwaccel" in cmd:
                raise self.decode_error

            with open(cmd[-1], "wb") as file:
                file.write(b"segment")

            return b""
        finally:
            with self.lock:
                self.running -= 1

    def segment(self, name: str = "a", max_jobs: int = 2) -> bytes:
        spec = SegmentSpec(name, self.source, 0, 1000, 480, 400)
        return self.transcoder.segment(
            spec, options(self.hwaccel_args), 0, max_jobs, MIB
        )

    def start(
        self, name: str = "a", max_jobs: int = 2
    ) -> tuple[threading.Thread, list[object]]:
        result: list[object] = []

        def target() -> None:
            try:
                result.append(self.segment(name, max_jobs))
            except Exception as err:
                result.append(err)

        thread = threading.Thread(target=target)
        thread.start()
        return thread, result

    def wait_for(self, predicate) -> None:
        deadline = time.monotonic() + 5

        while not predicate():
            self.assertLess(time.monotonic(), deadline)
            time.sleep(0.005)

    def assert_idle(self) -> None:
        self.assertEqual(self.transcoder._active, 0)
        self.assertEqual(self.transcoder._pending, 0)
        self.assertEqual(self.transcoder._jobs, {})

    def test_concurrent_requests_for_a_segment_encode_once(self):
        self.transcoder.queue_timeout = 5
        self.release.clear()
        threads = [self.start() for _ in range(5)]
        self.wait_for(lambda: self.transcoder._pending == 5 and self.encodes == 1)
        self.release.set()

        for thread, result in threads:
            thread.join()
            self.assertEqual(result, [b"remuxed"])

        self.assertEqual(self.encodes, 1)
        self.assert_idle()

    def test_cached_segments_are_not_encoded_again(self):
        self.segment()
        self.segment()

        self.assertEqual(self.encodes, 1)

    def test_limits_concurrent_encodes(self):
        self.transcoder.queue_timeout = 5
        self.release.clear()
        threads = [self.start(name) for name in "abcde"]
        self.wait_for(lambda: self.transcoder._pending == 5 and self.running == 2)
        time.sleep(0.05)
        self.release.set()

        for thread, result in threads:
            thread.join()
            self.assertEqual(result, [b"remuxed"])

        self.assertEqual(self.peak, 2)
        self.assertEqual(self.encodes, 5)
        self.assert_idle()

    def test_gives_up_when_no_slot_frees_up_in_time(self):
        self.release.clear()
        first, _ = self.start("a", 1)
        self.wait_for(lambda: self.running == 1)
        # one waits for a slot, the other for the same segment as that one
        waiting = [self.start("b", 1), self.start("b", 1)]

        for thread, result in waiting:
            thread.join()
            self.assertIsInstance(result[0], TranscodeBusy)

        self.release.set()
        first.join()
        self.assert_idle()

    def test_limits_waiting_requests(self):
        with patch.object(recording, "MAX_PENDING_REQUESTS", 1):
            self.release.clear()
            first, _ = self.start("a")
            self.wait_for(lambda: self.running == 1)

            with self.assertRaises(TranscodeBusy):
                self.segment("b")

            self.release.set()
            first.join()

        self.assert_idle()

    def test_failure_leaves_nothing_behind(self):
        self.fail = True

        with self.assertRaises(TranscodeFailed):
            self.segment()

        self.assertEqual(os.listdir(self.transcoder.cache.directory), [])
        self.assert_idle()

        self.fail = False
        self.assertEqual(self.segment(), b"remuxed")

    def test_undecodable_recording_is_decoded_on_the_cpu(self):
        self.hwaccel_args = "preset-rkmpp"
        self.decode_error = TranscodeFailed()

        self.assertEqual(self.segment(), b"remuxed")
        self.assertEqual(self.encodes, 2)
        self.assertIn("h264_rkmpp", self.commands[1])
        self.assert_idle()

    def test_broken_encoder_is_tried_only_twice(self):
        self.hwaccel_args = "preset-rkmpp"
        self.fail = True

        with self.assertRaises(TranscodeFailed):
            self.segment()

        self.assertEqual(self.encodes, 2)
        self.assertEqual(os.listdir(self.transcoder.cache.directory), [])
        self.assert_idle()

    def test_cpu_decoding_is_not_tried_after_a_timeout_or_elsewhere(self):
        for args, error in [
            ("preset-rkmpp", TranscodeTimeout()),
            ("preset-nvidia", TranscodeFailed()),
        ]:
            with self.subTest(args=args):
                self.hwaccel_args = args
                self.decode_error = error
                self.encodes = 0

                with self.assertRaises(TranscodeFailed):
                    self.segment()

                self.assertEqual(self.encodes, 1)

    def test_missing_source(self):
        self.segment()
        os.remove(self.source)

        with self.assertRaises(SourceMissing):
            self.segment()

    def test_source_removed_while_encoding(self):
        self.fail = True
        self.release.clear()
        thread, result = self.start()
        self.wait_for(lambda: self.running == 1)
        os.remove(self.source)
        self.release.set()
        thread.join()

        self.assertIsInstance(result[0], SourceMissing)
        self.assert_idle()

    def test_unwritable_cache(self):
        # a file where the parent directory should be
        self.transcoder.cache = SegmentCache(os.path.join(self.source, "cache"))

        with self.assertRaises(TranscodeFailed):
            self.segment()

        self.assert_idle()


class TestProcessHandling(unittest.TestCase):
    def test_reaps_a_process_that_runs_too_long(self):
        with tempfile.TemporaryDirectory() as root:
            pid_file = os.path.join(root, "pid")
            script = (
                "import os, time\n"
                f"open({pid_file!r}, 'w').write(str(os.getpid()))\n"
                "time.sleep(30)\n"
            )

            with self.assertRaises(TranscodeFailed):
                recording._run(
                    recording._low_priority([sys.executable, "-c", script]), 2
                )

            with open(pid_file) as file:
                pid = int(file.read())

            # it is no longer a child of this process, so it has been reaped
            with self.assertRaises(ChildProcessError):
                os.waitpid(pid, os.WNOHANG)

    def test_runs_at_low_priority(self):
        script = "import os; print(os.getpriority(os.PRIO_PROCESS, 0))"
        output = recording._run(
            recording._low_priority([sys.executable, "-c", script]), 10
        )

        own = os.getpriority(os.PRIO_PROCESS, 0)
        # the largest niceness is 19 on Linux and 20 on macOS
        self.assertGreaterEqual(int(output), min(19, own + 19))


class TestCacheIsNotServed(unittest.TestCase):
    def test_media_auth_denies_every_role(self):
        config = FrigateConfig(**CONFIG, auth={"roles": {"limited": ["front_door"]}})

        for url in [
            "/clips/transcode_cache",
            "/clips/transcode_cache/",
            "/clips/transcode_cache/abc.ts",
            "/clips//transcode_cache/abc.ts",
        ]:
            for role in ["admin", "viewer", "limited", None]:
                with self.subTest(url=url, role=role):
                    self.assertEqual(
                        deny_response_for_media_uri(url, role, config), 403
                    )

    def test_media_auth_does_not_change_other_clips(self):
        config = FrigateConfig(**CONFIG)

        self.assertIsNone(
            deny_response_for_media_uri(
                "/clips/previews/front_door/a.mp4", "admin", config
            )
        )

    def test_media_sync_does_not_report_cached_segments(self):
        """A dry run, which only reports what a sync would treat as orphaned."""
        with tempfile.TemporaryDirectory() as clips:
            os.makedirs(os.path.join(clips, "transcode_cache"))
            open(os.path.join(clips, "transcode_cache", "a.ts"), "wb").close()

            with (
                patch.object(media_util, "CLIPS_DIR", clips),
                patch.object(media_util, "EXPORT_DIR", os.path.join(clips, "exports")),
                patch.object(media_util, "Event"),
                patch.object(media_util, "Export"),
                patch.object(media_util, "Previews"),
                patch.object(media_util, "ReviewSegment"),
            ):
                for sync in [
                    media_util.sync_event_snapshots,
                    media_util.sync_review_thumbnails,
                    media_util.sync_previews,
                    media_util.sync_exports,
                ]:
                    with self.subTest(sync=sync.__name__):
                        result = sync(dry_run=True)

                        self.assertIsNone(result.error)
                        self.assertEqual(result.orphans_found, 0)

    def test_nginx_denies_the_cache_before_serving_clips(self):
        with open(NGINX_CONF) as file:
            conf = file.read()

        relative = os.path.relpath(TRANSCODE_CACHE_DIR, os.path.dirname(CLIPS_DIR))

        for location in [f"= /{relative}", f"^~ /{relative}/"]:
            self.assertRegex(
                conf, rf"location {re.escape(location)} {{\s+return 403;\s+}}"
            )

    def test_nginx_does_not_cache_segments(self):
        with open(NGINX_CONF) as file:
            conf = file.read()

        # with a trailing slash nginx redirects the discovery request
        block = conf.split("location /api/falconview/transcode {")[1].split("}")[0]
        self.assertIn("include auth_request.conf;", block)
        self.assertIn("proxy_cache off;", block)


if __name__ == "__main__":
    unittest.main()
