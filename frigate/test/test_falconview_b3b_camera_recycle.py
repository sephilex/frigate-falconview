"""Unit tests for FalconView B3b-1 regular camera hot recycle."""

import os
import threading
import unittest
from collections import namedtuple
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from frigate.camera import CameraMetrics, PTZMetrics
from frigate.camera.maintainer import CameraMaintainer
from frigate.const import REPLAY_CAMERA_PREFIX, SHM_FRAMES_VAR
from frigate.output.output import OutputProcess
from frigate.track.object_processing import TrackedObjectProcessor
from frigate.util.image import SharedMemoryFrameManager
from frigate.util.services import calculate_camera_recycle_shm_plan

DiskUsage = namedtuple("DiskUsage", ["total", "used", "free"])


def _mb(value: float) -> int:
    return int(value * 1024 * 1024)


def _make_camera_config(
    name: str,
    width: int = 1280,
    height: int = 720,
    fps: int = 5,
    enabled_in_config: bool = True,
    birdseye_enabled: bool = True,
    autotracking_enabled: bool = False,
) -> SimpleNamespace:
    return SimpleNamespace(
        name=name,
        enabled=enabled_in_config,
        enabled_in_config=enabled_in_config,
        detect=SimpleNamespace(width=width, height=height, fps=fps),
        frame_shape=(height, width),
        frame_shape_yuv=(height * 3 // 2, width),
        birdseye=SimpleNamespace(enabled=birdseye_enabled),
        onvif=SimpleNamespace(
            autotracking=SimpleNamespace(enabled=autotracking_enabled)
        ),
        recreate_ffmpeg_cmds=MagicMock(),
    )


def _make_frigate_config(
    cameras: dict[str, SimpleNamespace],
    birdseye_restream: bool = False,
    birdseye_enabled: bool = True,
    model_width: int = 320,
    model_height: int = 320,
) -> SimpleNamespace:
    return SimpleNamespace(
        cameras=cameras,
        birdseye=SimpleNamespace(restream=birdseye_restream, enabled=birdseye_enabled),
        model=SimpleNamespace(
            width=model_width,
            height=model_height,
            merged_labelmap={0: "person"},
        ),
        logger=SimpleNamespace(),
    )


class _FakeMetricsManager:
    def __init__(self) -> None:
        self.created_queues: list[MagicMock] = []

    def Value(self, _typecode: str, value: float | int) -> SimpleNamespace:
        return SimpleNamespace(value=value)

    def Queue(self, maxsize: int = 0) -> MagicMock:
        q = MagicMock(name=f"queue_{len(self.created_queues)}")
        q.maxsize = maxsize
        self.created_queues.append(q)
        return q


class TestCalculateCameraRecycleShmPlan(unittest.TestCase):
    def test_plenty_of_space_clamps_to_max_slots(self) -> None:
        config = _make_frigate_config(
            {
                "front": _make_camera_config("front", 1280, 720),
                "back": _make_camera_config("back", 1280, 720),
            }
        )
        with patch.dict(os.environ, {SHM_FRAMES_VAR: "50"}):
            plan = calculate_camera_recycle_shm_plan(
                config,
                "front",
                disk_usage_fn=lambda _path: DiskUsage(_mb(1024), _mb(100), _mb(924)),
            )

        self.assertTrue(plan["feasible"])
        self.assertIsNone(plan["reason"])
        self.assertEqual(plan["shm_frame_count"], 50)
        self.assertEqual(plan["reserved_mb"], 50.0)
        self.assertGreater(plan["camera_frame_mb"], 0.0)
        self.assertGreater(plan["other_cameras_frame_mb"], 0.0)

    def test_tight_budget_clamps_between_min_and_max(self) -> None:
        config = _make_frigate_config(
            {
                "front": _make_camera_config("front", 1280, 720),
                "back": _make_camera_config("back", 1280, 720),
            }
        )
        # Each 1280x720 camera frame is ~1.6MB -> 3.2MB total per slot.
        # Reserve 50MB + 8MB (birdseye restream) = 58MB.
        # With 110MB total -> 52MB available -> floor(52 / 3.2) = 16 slots.
        config.birdseye.restream = True
        plan = calculate_camera_recycle_shm_plan(
            config,
            "front",
            min_slots=10,
            max_slots=50,
            disk_usage_fn=lambda _path: DiskUsage(_mb(110), _mb(30), _mb(80)),
        )

        self.assertTrue(plan["feasible"])
        self.assertIsNone(plan["reason"])
        self.assertEqual(plan["reserved_mb"], 58.0)
        self.assertGreaterEqual(plan["shm_frame_count"], 10)
        self.assertLess(plan["shm_frame_count"], 50)

    def test_infeasible_when_below_min_slots(self) -> None:
        config = _make_frigate_config(
            {
                "front": _make_camera_config("front", 2560, 1440),
                "back": _make_camera_config("back", 1920, 1080),
            }
        )
        plan = calculate_camera_recycle_shm_plan(
            config,
            "front",
            min_slots=10,
            max_slots=50,
            disk_usage_fn=lambda _path: DiskUsage(_mb(80), _mb(40), _mb(40)),
        )

        self.assertFalse(plan["feasible"])
        self.assertEqual(plan["shm_frame_count"], 0)
        self.assertIsNotNone(plan["reason"])
        self.assertIn("Insufficient /dev/shm", plan["reason"] or "")

    def test_missing_dev_shm_returns_infeasible(self) -> None:
        config = _make_frigate_config(
            {"front": _make_camera_config("front", 1280, 720)}
        )

        def _missing(_path: str) -> DiskUsage:
            raise FileNotFoundError("/dev/shm")

        plan = calculate_camera_recycle_shm_plan(
            config, "front", disk_usage_fn=_missing
        )

        self.assertFalse(plan["feasible"])
        self.assertEqual(plan["shm_frame_count"], 0)
        self.assertEqual(plan["reason"], "/dev/shm is unavailable")


class TestSharedMemoryFrameManagerClosePrefix(unittest.TestCase):
    def test_close_prefix_closes_only_matching_entries_without_unlinking(self) -> None:
        manager = SharedMemoryFrameManager()
        front_0 = MagicMock()
        front_1 = MagicMock()
        back_0 = MagicMock()
        manager.shm_store = {
            "front_frame0": front_0,
            "front_frame1": front_1,
            "back_frame0": back_0,
        }

        closed = manager.close_prefix("front_frame")

        self.assertEqual(closed, 2)
        front_0.close.assert_called_once()
        front_1.close.assert_called_once()
        front_0.unlink.assert_not_called()
        front_1.unlink.assert_not_called()
        back_0.close.assert_not_called()
        back_0.unlink.assert_not_called()
        self.assertEqual(list(manager.shm_store.keys()), ["back_frame0"])


class TestCameraMaintainerRecycle(unittest.TestCase):
    def _build_maintainer(
        self, cameras: dict[str, SimpleNamespace]
    ) -> tuple[CameraMaintainer, _FakeMetricsManager, MagicMock]:
        config = _make_frigate_config(cameras)
        manager = _FakeMetricsManager()
        subscriber_mock = MagicMock()
        subscriber_mock.camera_configs = dict(cameras)

        with (
            patch(
                "frigate.camera.maintainer.CameraConfigUpdateSubscriber",
                return_value=subscriber_mock,
            ) as sub_cls,
            patch(
                "frigate.camera.maintainer.SharedMemoryFrameManager"
            ) as frame_mgr_cls,
            patch(
                "frigate.camera.maintainer.calculate_shm_requirements",
                return_value={
                    "available": 500.0,
                    "camera_frame_size": 3.2,
                    "shm_frame_count": 20,
                    "total": 550.0,
                    "min_shm": 120,
                },
            ),
        ):
            maintainer = CameraMaintainer(
                config=config,
                detection_queue=MagicMock(),
                detected_frames_queue=MagicMock(),
                camera_metrics={},  # type: ignore[arg-type]
                ptz_metrics={},
                stop_event=MagicMock(),
                metrics_manager=manager,  # type: ignore[arg-type]
            )
            # Verify boot-time regular cameras were seeded into subscriber.
            self.assertEqual(set(sub_cls.call_args.args[1].keys()), set(cameras.keys()))
            frame_mgr = frame_mgr_cls.return_value
            frame_mgr.shm_store = {}

        return maintainer, manager, subscriber_mock

    def test_regular_camera_refresh_recycles_and_preserves_metrics_identity(
        self,
    ) -> None:
        front_cfg = _make_camera_config("front", 1280, 720, fps=5)
        back_cfg = _make_camera_config("back", 1280, 720, fps=5)
        maintainer, manager, subscriber_mock = self._build_maintainer(
            {"front": front_cfg, "back": back_cfg}
        )

        # Seed existing camera state and sibling camera state.
        front_metrics = CameraMetrics(manager)  # type: ignore[arg-type]
        old_frame_queue = front_metrics.frame_queue
        front_metrics.camera_fps.value = 5.0
        front_metrics.process_fps.value = 5.0
        front_metrics.detection_fps.value = 2.0
        front_metrics.skipped_fps.value = 1.0
        front_metrics.ffmpeg_pid.value = 101
        front_metrics.process_pid.value = 102
        front_metrics.capture_process_pid.value = 103
        maintainer.camera_metrics["front"] = front_metrics

        front_ptz = MagicMock(spec=PTZMetrics)
        front_ptz.autotracker_enabled = SimpleNamespace(value=False)
        maintainer.ptz_metrics["front"] = front_ptz

        old_front_proc = MagicMock()
        old_front_proc.is_alive.return_value = False
        old_front_capture = MagicMock()
        old_front_capture.is_alive.return_value = False
        sibling_proc = MagicMock()
        sibling_capture = MagicMock()
        maintainer.camera_processes = {"front": old_front_proc, "back": sibling_proc}
        maintainer.capture_processes = {
            "front": old_front_capture,
            "back": sibling_capture,
        }
        maintainer.frame_manager.shm_store = {
            "front_frame0": MagicMock(),
            "front_frame1": MagicMock(),
            "back_frame0": MagicMock(),
        }

        updated_front = _make_camera_config(
            "front", 1920, 1080, fps=10, autotracking_enabled=True
        )
        maintainer.config.cameras["front"] = updated_front
        subscriber_mock.camera_configs["front"] = updated_front

        new_tracker = MagicMock(pid=202)
        new_capture = MagicMock(pid=203)
        shm_plan = {
            "feasible": True,
            "shm_frame_count": 14,
            "reason": None,
            "total_mb": 200.0,
            "used_mb": 50.0,
            "free_mb": 150.0,
            "available_mb": 150.0,
            "reserved_mb": 50.0,
            "camera_frame_mb": 3.2,
            "other_cameras_frame_mb": 1.6,
            "max_slots": 50,
            "min_slots": 10,
        }

        with (
            patch(
                "frigate.camera.maintainer.calculate_camera_recycle_shm_plan",
                return_value=shm_plan,
            ),
            patch(
                "frigate.camera.maintainer.empty_and_close_queue"
            ) as close_queue_mock,
            patch(
                "frigate.camera.maintainer.get_camera_regions_grid",
                return_value=[[{"x": 1}]],
            ) as region_grid_mock,
            patch(
                "frigate.camera.maintainer.CameraTracker", return_value=new_tracker
            ) as tracker_cls,
            patch(
                "frigate.camera.maintainer.CameraCapture", return_value=new_capture
            ) as capture_cls,
        ):
            maintainer._CameraMaintainer__recycle_camera("front")  # type: ignore[attr-defined]

        # Old processes stopped and old front slots unlinked.
        old_front_capture.join.assert_called_once_with(timeout=10)
        old_front_proc.join.assert_called_once_with(timeout=10)
        close_queue_mock.assert_called_once_with(old_frame_queue)
        deleted_slots = [
            call.args[0] for call in maintainer.frame_manager.delete.call_args_list
        ]
        self.assertEqual(sorted(deleted_slots), ["front_frame0", "front_frame1"])

        # Sibling camera was not touched.
        sibling_proc.join.assert_not_called()
        sibling_capture.join.assert_not_called()
        self.assertIs(maintainer.camera_processes["back"], sibling_proc)
        self.assertIs(maintainer.capture_processes["back"], sibling_capture)

        # CameraMetrics identity preserved, frame_queue refreshed, counters reset.
        self.assertIs(maintainer.camera_metrics["front"], front_metrics)
        self.assertIsNot(front_metrics.frame_queue, old_frame_queue)
        self.assertEqual(front_metrics.camera_fps.value, 0)
        self.assertEqual(front_metrics.process_fps.value, 0)
        self.assertEqual(front_metrics.detection_fps.value, 0)
        self.assertEqual(front_metrics.skipped_fps.value, 0)
        self.assertEqual(front_metrics.ffmpeg_pid.value, 0)
        self.assertEqual(front_metrics.process_pid.value, 202)
        self.assertEqual(front_metrics.capture_process_pid.value, 203)

        # PTZMetrics preserved and autotracker_enabled updated.
        self.assertIs(maintainer.ptz_metrics["front"], front_ptz)
        self.assertTrue(front_ptz.autotracker_enabled.value)

        # Region grid updated and ffmpeg cmds recreated.
        region_grid_mock.assert_called_once()
        self.assertEqual(maintainer.region_grids["front"], [[{"x": 1}]])
        updated_front.recreate_ffmpeg_cmds.assert_called_once()

        # New SHM slots sized for 1920x1080 YUV with target count 14.
        expected_size = (
            updated_front.frame_shape_yuv[0] * updated_front.frame_shape_yuv[1]
        )
        self.assertEqual(maintainer.frame_manager.create.call_count, 14)
        maintainer.frame_manager.create.assert_any_call("front_frame0", expected_size)
        maintainer.frame_manager.create.assert_any_call("front_frame13", expected_size)

        # Tracker and capture restarted with updated config.
        tracker_cls.assert_called_once()
        capture_cls.assert_called_once()
        new_tracker.start.assert_called_once()
        new_capture.start.assert_called_once()

    def test_aborts_recycle_when_shm_plan_infeasible(self) -> None:
        front_cfg = _make_camera_config("front", 1280, 720)
        maintainer, _manager, subscriber_mock = self._build_maintainer(
            {"front": front_cfg}
        )
        old_proc = MagicMock()
        old_capture = MagicMock()
        maintainer.camera_processes = {"front": old_proc}
        maintainer.capture_processes = {"front": old_capture}
        subscriber_mock.camera_configs["front"] = _make_camera_config(
            "front", 3840, 2160
        )

        with patch(
            "frigate.camera.maintainer.calculate_camera_recycle_shm_plan",
            return_value={
                "feasible": False,
                "shm_frame_count": 0,
                "reason": "not enough shm",
            },
        ):
            maintainer._CameraMaintainer__recycle_camera("front")  # type: ignore[attr-defined]

        old_proc.join.assert_not_called()
        old_capture.join.assert_not_called()
        maintainer.frame_manager.delete.assert_not_called()
        maintainer.frame_manager.create.assert_not_called()

    def test_disabled_camera_stops_and_unlinks_without_restarting(self) -> None:
        front_cfg = _make_camera_config("front", 1280, 720)
        maintainer, manager, subscriber_mock = self._build_maintainer(
            {"front": front_cfg}
        )
        maintainer.camera_metrics["front"] = CameraMetrics(manager)  # type: ignore[arg-type]
        old_proc = MagicMock()
        old_proc.is_alive.return_value = False
        old_capture = MagicMock()
        old_capture.is_alive.return_value = False
        maintainer.camera_processes = {"front": old_proc}
        maintainer.capture_processes = {"front": old_capture}
        maintainer.frame_manager.shm_store = {"front_frame0": MagicMock()}

        disabled_cfg = _make_camera_config("front", 1280, 720, enabled_in_config=False)
        subscriber_mock.camera_configs["front"] = disabled_cfg

        with patch("frigate.camera.maintainer.empty_and_close_queue"):
            maintainer._CameraMaintainer__recycle_camera("front")  # type: ignore[attr-defined]

        old_capture.join.assert_called_once()
        old_proc.join.assert_called_once()
        maintainer.frame_manager.delete.assert_called_once_with("front_frame0")
        maintainer.frame_manager.create.assert_not_called()
        self.assertNotIn("front", maintainer.camera_processes)
        self.assertNotIn("front", maintainer.capture_processes)


class TestDownstreamConsumers(unittest.TestCase):
    def test_output_process_recycle_camera_rebuilds_workers_and_closes_prefix(
        self,
    ) -> None:
        cam_cfg = _make_camera_config("front", 1920, 1080)
        config = _make_frigate_config({"front": cam_cfg})
        output = OutputProcess(config, threading.Event())  # type: ignore[arg-type]

        frame_manager = MagicMock()
        old_jsmpeg = MagicMock()
        old_preview = MagicMock()
        old_stop = threading.Event()
        birdseye = MagicMock()
        jsmpeg_cameras = {"front": old_jsmpeg}
        preview_recorders = {"front": old_preview}
        preview_write_times = {"front": 123.0}
        failed_frame_requests = {"front": 9}
        camera_stop_events = {"front": old_stop}

        new_jsmpeg = MagicMock()
        new_preview = MagicMock()
        with (
            patch("frigate.output.output.JsmpegCamera", return_value=new_jsmpeg),
            patch("frigate.output.output.PreviewRecorder", return_value=new_preview),
        ):
            output.recycle_camera(
                "front",
                frame_manager,
                MagicMock(),
                jsmpeg_cameras,
                preview_recorders,
                preview_write_times,
                failed_frame_requests,
                birdseye,
                camera_stop_events=camera_stop_events,
            )

        frame_manager.close_prefix.assert_called_once_with("front_frame")
        self.assertTrue(old_stop.is_set())
        old_jsmpeg.stop.assert_called_once()
        old_preview.stop.assert_called_once()
        birdseye.remove_camera.assert_called_once_with("front")
        birdseye.add_camera.assert_called_once_with("front")
        self.assertIs(jsmpeg_cameras["front"], new_jsmpeg)
        self.assertIs(preview_recorders["front"], new_preview)
        self.assertEqual(failed_frame_requests["front"], 0)
        self.assertIsNot(camera_stop_events["front"], old_stop)
        self.assertFalse(camera_stop_events["front"].is_set())

    def test_output_process_recycle_skips_replay_camera(self) -> None:
        replay_name = f"{REPLAY_CAMERA_PREFIX}test"
        config = _make_frigate_config({replay_name: _make_camera_config(replay_name)})
        output = OutputProcess(config, threading.Event())  # type: ignore[arg-type]
        frame_manager = MagicMock()

        output.recycle_camera(
            replay_name,
            frame_manager,
            MagicMock(),
            {replay_name: MagicMock()},
            {replay_name: MagicMock()},
            {},
            {},
            None,
        )

        frame_manager.close_prefix.assert_not_called()

    def test_output_process_remove_camera_cleans_up(self) -> None:
        config = _make_frigate_config({"front": _make_camera_config("front")})
        output = OutputProcess(config, threading.Event())  # type: ignore[arg-type]
        frame_manager = MagicMock()
        old_jsmpeg = MagicMock()
        old_preview = MagicMock()
        old_stop = threading.Event()
        birdseye = MagicMock()
        jsmpeg_cameras = {"front": old_jsmpeg}
        preview_recorders = {"front": old_preview}
        preview_write_times = {"front": 10.0}
        failed_frame_requests = {"front": 3}
        camera_stop_events = {"front": old_stop}

        output.remove_camera(
            "front",
            frame_manager,
            jsmpeg_cameras,
            preview_recorders,
            preview_write_times,
            failed_frame_requests,
            birdseye,
            camera_stop_events=camera_stop_events,
        )

        frame_manager.close_prefix.assert_called_once_with("front_frame")
        self.assertTrue(old_stop.is_set())
        old_jsmpeg.stop.assert_called_once()
        old_preview.stop.assert_called_once()
        birdseye.remove_camera.assert_called_once_with("front")
        self.assertEqual(jsmpeg_cameras, {})
        self.assertEqual(preview_recorders, {})
        self.assertEqual(preview_write_times, {})
        self.assertEqual(failed_frame_requests, {})
        self.assertEqual(camera_stop_events, {})

    def test_tracked_object_processor_refresh_updates_config_and_closes_prefix(
        self,
    ) -> None:
        new_cfg = _make_camera_config("front", 1920, 1080)
        processor = TrackedObjectProcessor.__new__(TrackedObjectProcessor)
        processor.config = _make_frigate_config({"front": new_cfg})  # type: ignore[assignment]
        processor.camera_config_subscriber = SimpleNamespace(
            camera_configs={"front": new_cfg}
        )  # type: ignore[assignment]
        camera_state = SimpleNamespace(
            camera_config=_make_camera_config("front", 640, 360)
        )
        processor.camera_states = {"front": camera_state}  # type: ignore[assignment]
        processor.frame_manager = MagicMock()

        processor.handle_camera_refresh("front")

        self.assertIs(camera_state.camera_config, new_cfg)
        processor.frame_manager.close_prefix.assert_called_once_with("front_frame")
