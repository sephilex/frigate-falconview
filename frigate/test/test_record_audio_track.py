"""Tests for recordings that lose their audio track while they are written."""

import datetime
import struct
import tempfile
import unittest
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

from frigate.comms.recordings_updater import RecordingsDataTypeEnum
from frigate.config import FrigateConfig
from frigate.record.audio_track import (
    MISSING_SEGMENTS,
    RESTART_INTERVAL,
    AudioTrackMonitor,
    copies_audio,
    has_audio_track,
)
from frigate.record.maintainer import RecordingMaintainer
from frigate.video.ffmpeg import CameraWatchdog

NOW = 1_000_000.0


def box(kind: bytes, content: bytes, large: bool = False) -> bytes:
    if large:
        return struct.pack(">I4sQ", 1, kind, len(content) + 16) + content

    return struct.pack(">I4s", len(content) + 8, kind) + content


def track(handler: bytes) -> bytes:
    hdlr = box(b"hdlr", bytes(8) + handler + bytes(13))
    return box(b"trak", box(b"mdia", hdlr))


VIDEO = track(b"vide")
AUDIO = track(b"soun")


class TestHasAudioTrack(unittest.TestCase):
    def probe(self, content: bytes) -> bool | None:
        with tempfile.NamedTemporaryFile(suffix=".mp4") as file:
            file.write(content)
            file.flush()
            return has_audio_track(file.name)

    def test_index_at_either_end(self) -> None:
        ftyp, mdat = box(b"ftyp", b"isom"), box(b"mdat", bytes(5000))

        for tracks, expected in ((VIDEO + AUDIO, True), (VIDEO, False)):
            moov = box(b"moov", tracks)
            self.assertIs(self.probe(ftyp + mdat + moov), expected)
            self.assertIs(self.probe(ftyp + moov + mdat), expected)

    def test_media_data_is_not_mistaken_for_a_track(self) -> None:
        mdat = box(b"mdat", AUDIO)
        self.assertIs(self.probe(mdat + box(b"moov", VIDEO)), False)

    def test_large_box(self) -> None:
        mdat = box(b"mdat", bytes(100), large=True)
        self.assertIs(self.probe(mdat + box(b"moov", VIDEO + AUDIO)), True)

    def test_unreadable_files_are_unknown(self) -> None:
        self.assertIsNone(self.probe(b""))
        self.assertIsNone(self.probe(box(b"mdat", bytes(10))))
        self.assertIsNone(self.probe(struct.pack(">I4s", 0, b"mdat") + bytes(10)))
        self.assertIsNone(self.probe(struct.pack(">I4s", 1, b"mdat")))
        self.assertIsNone(has_audio_track("/nonexistent/segment.mp4"))

    def test_truncated_index_is_unknown(self) -> None:
        moov = box(b"moov", VIDEO + AUDIO)
        self.assertIsNone(self.probe(moov[: len(moov) - len(AUDIO)]))

    def test_impossible_sizes_are_unknown(self) -> None:
        for size in (2**31, 2**63 - 1, 2**63, 2**64 - 1):
            for kind in (b"mdat", b"moov"):
                with self.subTest(size=size, kind=kind):
                    header = struct.pack(">I4sQ", 1, kind, size)
                    self.assertIsNone(self.probe(header + bytes(100)))

    def test_huge_index_is_not_read(self) -> None:
        moov = box(b"moov", VIDEO + AUDIO)

        with patch("frigate.record.audio_track.MAX_INDEX_SIZE", len(moov) - 1):
            self.assertIsNone(self.probe(moov))


class TestCopiesAudio(unittest.TestCase):
    def test_codec_options(self) -> None:
        for args, expected in (
            ("-c copy", True),
            ("-c:v copy -c:a copy", True),
            ("-codec:a copy", True),
            ("-acodec copy", True),
            ("-c copy -c:a aac", False),
            ("-c:v copy -c:a aac", False),
            ("-c:1 copy", True),
            ("-c:a:0 copy", True),
            ("-c copy -c:0 libx264", True),
            ("-c:a copy -c:0 libx264", True),
            ("-c copy -c:v libx264", True),
            ("-c:1 copy -c:a aac", False),
            ("-c:0 libx264 -c:a aac", False),
            ("-c copy -an", False),
            ("-c:v copy", False),
            ("-c:v:0 copy", False),
            ("-f segment", False),
        ):
            with self.subTest(args):
                self.assertIs(copies_audio(args.split()), expected)


class TestAudioTrackMonitor(unittest.TestCase):
    def setUp(self) -> None:
        self.monitor = AudioTrackMonitor()

    def feed(self, *segments: bool, start: float = NOW) -> None:
        for index, has_audio in enumerate(segments):
            self.monitor.update(start + index * 10, has_audio)

    def test_lost_after_several_segments(self) -> None:
        self.feed(True, *[False] * (MISSING_SEGMENTS - 1))
        self.assertFalse(self.monitor.lost)
        self.feed(False, start=NOW + 100)
        self.assertTrue(self.monitor.lost)

    def test_audio_in_between_starts_over(self) -> None:
        self.feed(True, False, False, True, False, False)
        self.assertFalse(self.monitor.lost)

    def test_camera_without_audio(self) -> None:
        self.feed(*[False] * 20)
        self.assertFalse(self.monitor.lost)

    def test_reported_once_until_audio_returns(self) -> None:
        self.feed(True, False, False, False)
        self.monitor.reset(NOW + 100)
        self.feed(*[False] * 20, start=NOW + 100)
        self.assertFalse(self.monitor.lost)
        self.feed(True, False, False, False, start=NOW + 500)
        self.assertTrue(self.monitor.lost)

    def test_segments_of_the_replaced_ffmpeg_are_ignored(self) -> None:
        self.monitor.reset(NOW + 100)
        self.feed(True, start=NOW + 95)
        self.feed(False, False, False, start=NOW + 100)
        self.assertFalse(self.monitor.lost)

    def test_segments_out_of_order(self) -> None:
        self.monitor.update(NOW + 30, True)
        self.feed(False, False, False)
        self.assertFalse(self.monitor.lost)

        self.monitor.update(NOW + 40, False)
        self.monitor.update(NOW + 60, False)
        self.monitor.update(NOW + 50, True)
        self.assertFalse(self.monitor.lost)
        self.monitor.update(NOW + 70, False)
        self.assertTrue(self.monitor.lost)


class TestMaintainerPublishesAudio(unittest.IsolatedAsyncioTestCase):
    async def published(self, has_audio: bool | None) -> list[Any]:
        camera = MagicMock()
        camera.record.enabled = True
        config = MagicMock(spec=FrigateConfig)
        config.cameras = {"cam": camera}
        config.ffmpeg = MagicMock()
        maintainer = RecordingMaintainer.__new__(RecordingMaintainer)
        maintainer.config = config
        maintainer.end_time_cache = {}
        maintainer.object_recordings_info = {"cam": []}
        maintainer.audio_recordings_info = {"cam": []}
        maintainer.recordings_publisher = MagicMock()
        start = datetime.datetime.fromtimestamp(NOW, datetime.UTC)

        with (
            patch(
                "frigate.record.maintainer.get_video_properties",
                AsyncMock(return_value={"has_valid_video": True, "duration": 10}),
            ),
            patch("frigate.record.maintainer.has_audio_track", return_value=has_audio),
        ):
            for _ in range(2):
                await maintainer.validate_and_move_segment(
                    "cam", [], {"start_time": start, "cache_path": "/tmp/cache/a.mp4"}
                )

        return [
            call.args[0]
            for call in maintainer.recordings_publisher.publish.call_args_list
            if call.args[1] == RecordingsDataTypeEnum.audio.value
        ]

    async def test_published_once_per_segment(self) -> None:
        self.assertEqual(await self.published(True), [("cam", NOW, True)])
        self.assertEqual(await self.published(False), [("cam", NOW, False)])

    async def test_unknown_is_not_published(self) -> None:
        self.assertEqual(await self.published(None), [])


class TestWatchdogRestartsForAudio(unittest.TestCase):
    def setUp(self) -> None:
        patcher = patch("frigate.video.ffmpeg.start_or_restart_ffmpeg")
        self.restart = patcher.start()
        self.addCleanup(patcher.stop)
        self.segment_time = 9e9

    def watchdog(
        self, preset: str, shared: bool = False, detect_args: str | None = None
    ) -> CameraWatchdog:
        inputs = (
            [{"path": "rtsp://camera/a", "roles": ["detect", "record"]}]
            if shared
            else [
                {"path": "rtsp://camera/a", "roles": ["record"]},
                {"path": "rtsp://camera/b", "roles": ["detect"]},
            ]
        )
        output_args = {"record": preset}

        if detect_args:
            output_args["detect"] = detect_args

        config = FrigateConfig(
            mqtt={"enabled": False},
            cameras={
                "cam": {
                    "ffmpeg": {"inputs": inputs, "output_args": output_args},
                    "detect": {"width": 320, "height": 240, "fps": 5},
                    "record": {"enabled": True},
                }
            },
        ).cameras["cam"]
        watchdog = CameraWatchdog.__new__(CameraWatchdog)
        watchdog.config = config
        watchdog.logger = MagicMock()
        watchdog.sleeptime = 10
        watchdog.record_grace_until = None
        watchdog.last_audio_restart = 0
        watchdog.reset_capture_thread = MagicMock()
        watchdog.audio_monitor = AudioTrackMonitor()
        watchdog.ffmpeg_other_processes = [
            {
                "cmd": c["cmd"],
                "roles": c["roles"],
                "logpipe": MagicMock(),
                "process": "old",
            }
            for c in config.ffmpeg_cmds
            if "detect" not in c["roles"]
        ]
        self.lose_audio(watchdog)
        return watchdog

    def lose_audio(self, watchdog: CameraWatchdog) -> None:
        for has_audio in (True, *[False] * MISSING_SEGMENTS):
            # later than any reset of the watchdog
            self.segment_time += 10
            watchdog.audio_monitor.update(self.segment_time, has_audio)

    def test_restarts_only_the_recorder(self) -> None:
        watchdog = self.watchdog("preset-record-generic-audio-aac")
        recorder = watchdog.ffmpeg_other_processes[0]

        self.assertTrue(watchdog._handle_lost_audio(NOW, 0))
        self.restart.assert_called_once()
        self.assertEqual(self.restart.call_args.kwargs["ffmpeg_process"], "old")
        self.assertIs(recorder["process"], self.restart.return_value)
        self.assertIsNotNone(watchdog.record_grace_until)
        watchdog.reset_capture_thread.assert_not_called()

        self.assertFalse(watchdog._handle_lost_audio(NOW + 60, NOW))
        self.restart.assert_called_once()

    def test_restarts_an_ffmpeg_that_also_detects(self) -> None:
        watchdog = self.watchdog("preset-record-generic-audio-aac", shared=True)

        self.assertTrue(watchdog._handle_lost_audio(NOW, 0))
        watchdog.reset_capture_thread.assert_called_once_with()
        self.restart.assert_not_called()

    def test_copied_audio_only_warns_once(self) -> None:
        for shared in (False, True):
            with self.subTest(shared=shared):
                watchdog = self.watchdog("preset-record-generic-audio-copy", shared)

                self.assertFalse(watchdog._handle_lost_audio(NOW, 0))
                self.assertFalse(watchdog._handle_lost_audio(NOW + 1, 0))
                watchdog.logger.warning.assert_called_once()
                watchdog.reset_capture_thread.assert_not_called()
                self.restart.assert_not_called()

    def test_detect_args_do_not_hide_copied_audio(self) -> None:
        watchdog = self.watchdog(
            "preset-record-generic-audio-copy",
            shared=True,
            detect_args="-c rawvideo -f rawvideo -pix_fmt yuv420p",
        )

        self.assertFalse(watchdog._handle_lost_audio(NOW, 0))
        watchdog.reset_capture_thread.assert_not_called()

    def test_waits_after_another_restart(self) -> None:
        watchdog = self.watchdog("preset-record-generic-audio-aac")

        self.assertFalse(watchdog._handle_lost_audio(NOW, NOW - 5))
        self.assertTrue(watchdog._handle_lost_audio(NOW + 5, NOW - 5))

    def test_unreliable_audio_does_not_restart_all_the_time(self) -> None:
        watchdog = self.watchdog("preset-record-generic-audio-aac")
        self.assertTrue(watchdog._handle_lost_audio(NOW, 0))
        restarted = watchdog.last_audio_restart
        self.lose_audio(watchdog)

        self.assertFalse(
            watchdog._handle_lost_audio(restarted + RESTART_INTERVAL - 1, restarted)
        )
        self.assertTrue(
            watchdog._handle_lost_audio(restarted + RESTART_INTERVAL, restarted)
        )

    def test_recording_turned_off(self) -> None:
        watchdog = self.watchdog("preset-record-generic-audio-aac")
        watchdog.config.record.enabled = False
        self.assertFalse(watchdog._handle_lost_audio(NOW, 0))

        # nothing is left over when it is turned on again
        watchdog.config.record.enabled = True
        self.assertFalse(watchdog._handle_lost_audio(NOW + 1, 0))
        self.restart.assert_not_called()

    def test_any_restart_of_the_recorder_starts_over(self) -> None:
        watchdog = self.watchdog("preset-record-generic-audio-aac")
        watchdog._restart_process(watchdog.ffmpeg_other_processes[0])
        self.assertFalse(watchdog.audio_monitor.lost)

    def test_restart_of_detect_only_matters_if_it_records(self) -> None:
        for shared in (True, False):
            with (
                self.subTest(shared=shared),
                patch("frigate.video.ffmpeg.CameraCaptureRunner"),
            ):
                watchdog = self.watchdog("preset-record-generic-audio-aac", shared)

                for name in (
                    "logpipe",
                    "ffmpeg_pid",
                    "shm_frame_count",
                    "frame_index",
                    "frame_shape",
                    "frame_size",
                    "frame_queue",
                    "camera_fps",
                    "skipped_fps",
                    "stop_event",
                ):
                    setattr(watchdog, name, MagicMock())

                watchdog.start_ffmpeg_detect()
                self.assertIs(watchdog.audio_monitor.lost, not shared)


if __name__ == "__main__":
    unittest.main()
