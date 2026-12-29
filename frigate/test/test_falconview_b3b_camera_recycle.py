"""Unit tests for FalconView B3b-1 regular camera hot recycle."""

import multiprocessing as mp
import os
import threading
import unittest
from collections import namedtuple
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from frigate.camera import CameraMetrics, PTZMetrics
from frigate.camera.maintainer import CameraMaintainer
from frigate.camera.state import CameraState
from frigate.config.camera.updater import (
    CameraConfigUpdateEnum,
    CameraConfigUpdateSubscriber,
)
from frigate.const import REPLAY_CAMERA_PREFIX, SHM_FRAMES_VAR
from frigate.output.birdseye import BirdsEyeFrameManager
from frigate.output.camera import FFMpegConverter, JsmpegCamera
from frigate.output.output import OutputProcess
from frigate.review.maintainer import PendingReviewSegment, ReviewSegmentMaintainer
from frigate.review.types import SeverityEnum
from frigate.track.object_processing import TrackedObjectProcessor
from frigate.util.image import SharedMemoryFrameManager, is_camera_frame_slot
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

    def test_four_720p_to_4k_on_1gb_prevents_over_allocation(self) -> None:
        base_cameras = {
            f"cam{i}": _make_camera_config(f"cam{i}", 1280, 720) for i in range(1, 5)
        }
        counts = {f"cam{i}": 50 for i in range(1, 5)}
        # 4 * 50 * 1.6MB = 320MB used, 704MB free on 1024MB /dev/shm.
        used_mb = 4 * 50 * 1.6

        # cam1: 720p -> 4K (12.1MB/frame)
        old_cfg_1 = _make_frigate_config(
            {
                k: _make_camera_config(k, v.detect.width, v.detect.height)
                for k, v in base_cameras.items()
            }
        )
        base_cameras["cam1"] = _make_camera_config("cam1", 3840, 2160)
        cfg_1 = _make_frigate_config(base_cameras)
        plan_1 = calculate_camera_recycle_shm_plan(
            cfg_1,
            "cam1",
            old_config=old_cfg_1,
            current_camera_counts=counts,
            default_slot_count=50,
            disk_usage_fn=lambda _path: DiskUsage(
                _mb(1024), _mb(used_mb), _mb(1024 - used_mb)
            ),
        )
        self.assertTrue(plan_1["feasible"])
        self.assertLessEqual(plan_1["shm_frame_count"], 50)
        self.assertGreaterEqual(plan_1["shm_frame_count"], 10)
        used_mb = used_mb - 50 * 1.6 + plan_1["shm_frame_count"] * 12.1
        counts["cam1"] = plan_1["shm_frame_count"]

        # cam2: 720p -> 4K (should clamp around ~13 slots)
        old_cfg_2 = _make_frigate_config(
            {
                k: _make_camera_config(k, v.detect.width, v.detect.height)
                for k, v in base_cameras.items()
            }
        )
        base_cameras["cam2"] = _make_camera_config("cam2", 3840, 2160)
        cfg_2 = _make_frigate_config(base_cameras)
        plan_2 = calculate_camera_recycle_shm_plan(
            cfg_2,
            "cam2",
            old_config=old_cfg_2,
            current_camera_counts=counts,
            default_slot_count=50,
            disk_usage_fn=lambda _path: DiskUsage(
                _mb(1024), _mb(used_mb), _mb(1024 - used_mb)
            ),
        )
        self.assertTrue(plan_2["feasible"])
        self.assertGreaterEqual(plan_2["shm_frame_count"], 10)
        self.assertLessEqual(plan_2["shm_frame_count"], 20)
        used_mb = used_mb - 50 * 1.6 + plan_2["shm_frame_count"] * 12.1
        counts["cam2"] = plan_2["shm_frame_count"]

        # cam3: 720p -> 4K (must be infeasible to avoid SIGBUS)
        old_cfg_3 = _make_frigate_config(
            {
                k: _make_camera_config(k, v.detect.width, v.detect.height)
                for k, v in base_cameras.items()
            }
        )
        base_cameras["cam3"] = _make_camera_config("cam3", 3840, 2160)
        cfg_3 = _make_frigate_config(base_cameras)
        plan_3 = calculate_camera_recycle_shm_plan(
            cfg_3,
            "cam3",
            old_config=old_cfg_3,
            current_camera_counts=counts,
            default_slot_count=50,
            disk_usage_fn=lambda _path: DiskUsage(
                _mb(1024), _mb(used_mb), _mb(1024 - used_mb)
            ),
        )
        self.assertFalse(plan_3["feasible"])
        self.assertEqual(plan_3["shm_frame_count"], 0)

    def test_small_64mb_shm_fps_change_is_feasible(self) -> None:
        old_cfg = _make_frigate_config(
            {"front": _make_camera_config("front", 1920, 1080, fps=5)}
        )
        new_cfg = _make_frigate_config(
            {"front": _make_camera_config("front", 1920, 1080, fps=10)}
        )
        plan = calculate_camera_recycle_shm_plan(
            new_cfg,
            "front",
            old_config=old_cfg,
            current_camera_counts={"front": 4},
            default_slot_count=4,
            min_slots=10,
            max_slots=50,
            disk_usage_fn=lambda _path: DiskUsage(_mb(64), _mb(12.8), _mb(51.2)),
        )
        self.assertTrue(plan["feasible"])
        self.assertEqual(plan["shm_frame_count"], 4)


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

    def test_close_camera_slots_strict_match(self) -> None:
        manager = SharedMemoryFrameManager()
        cam_0 = MagicMock()
        cam_12 = MagicMock()
        sibling_0 = MagicMock()
        manager.shm_store = {
            "cam_frame0": cam_0,
            "cam_frame12": cam_12,
            "cam_frame_2_frame0": sibling_0,
        }

        self.assertTrue(is_camera_frame_slot("cam_frame0", "cam"))
        self.assertTrue(is_camera_frame_slot("cam_frame12", "cam"))
        self.assertFalse(is_camera_frame_slot("cam_frame_2_frame0", "cam"))

        closed = manager.close_camera_slots("cam")

        self.assertEqual(closed, 2)
        cam_0.close.assert_called_once()
        cam_12.close.assert_called_once()
        sibling_0.close.assert_not_called()
        sibling_0.unlink.assert_not_called()
        self.assertEqual(list(manager.shm_store.keys()), ["cam_frame_2_frame0"])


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

    def test_camera_stopped_by_a_refresh_starts_again_once_enabled(self) -> None:
        camera = _make_camera_config("front", 1280, 720)
        maintainer, manager, _ = self._build_maintainer({"front": camera})
        maintainer.camera_metrics["front"] = CameraMetrics(manager)  # type: ignore[arg-type]
        maintainer.ptz_metrics["front"] = MagicMock()
        plan = {"feasible": True, "shm_frame_count": 14, "reason": None}

        with (
            patch(
                "frigate.camera.maintainer.calculate_camera_recycle_shm_plan",
                return_value=plan,
            ) as shm_plan,
            patch("frigate.camera.maintainer.get_camera_regions_grid"),
            patch("frigate.camera.maintainer.CameraTracker") as tracker_cls,
            patch("frigate.camera.maintainer.CameraCapture") as capture_cls,
        ):
            tracker_cls.return_value.pid = 202
            capture_cls.return_value.pid = 203

            # the camera was never started, other processes do not know it
            maintainer._CameraMaintainer__recycle_camera("front")  # type: ignore[attr-defined]
            capture_cls.assert_not_called()

            # a refresh stopped it before
            maintainer.camera_stop_events["front"] = MagicMock()
            maintainer._CameraMaintainer__recycle_camera("front")  # type: ignore[attr-defined]

        tracker_cls.return_value.start.assert_called_once_with()
        capture_cls.return_value.start.assert_called_once_with()
        # nothing is allocated that the restart would free
        self.assertNotIn("front", shm_plan.call_args.kwargs["old_config"].cameras)

    def test_reset_camera_metrics_persists_frame_queue_on_real_dict_proxy(
        self,
    ) -> None:
        front_cfg = _make_camera_config("front", 1280, 720, fps=5)
        maintainer, _fake_mgr, _sub = self._build_maintainer({"front": front_cfg})
        with mp.Manager() as real_mgr:
            metrics_dict = real_mgr.dict()
            metrics = CameraMetrics(real_mgr)
            old_queue = metrics.frame_queue
            old_audio_rms = metrics.audio_rms
            metrics_dict["front"] = metrics

            maintainer.camera_metrics = metrics_dict
            maintainer.metrics_manager = real_mgr
            maintainer._CameraMaintainer__reset_camera_metrics_for_recycle(  # type: ignore[attr-defined]
                "front", front_cfg
            )

            persisted = metrics_dict["front"]
            self.assertIsNot(persisted.frame_queue, old_queue)
            self.assertEqual(persisted.audio_rms._token.id, old_audio_rms._token.id)
            old_audio_rms.value = 42.5
            self.assertEqual(persisted.audio_rms.value, 42.5)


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

        frame_manager.close_camera_slots.assert_called_once_with("front")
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

    def test_output_process_add_camera_registers_birdseye_even_when_camera_disabled(
        self,
    ) -> None:
        cam_cfg = _make_camera_config("front", 1280, 720, birdseye_enabled=False)
        config = _make_frigate_config({"front": cam_cfg}, birdseye_enabled=True)
        output = OutputProcess(config, threading.Event())  # type: ignore[arg-type]
        birdseye = MagicMock()

        with (
            patch("frigate.output.output.JsmpegCamera", return_value=MagicMock()),
            patch("frigate.output.output.PreviewRecorder", return_value=MagicMock()),
        ):
            output.add_camera("front", MagicMock(), {}, {}, {}, birdseye)

        birdseye.add_camera.assert_called_once_with("front")

    def test_birdseye_update_guards_missing_camera_state(self) -> None:
        cam_cfg = _make_camera_config("front", 1280, 720)
        config = _make_frigate_config({"front": cam_cfg})
        manager = BirdsEyeFrameManager.__new__(BirdsEyeFrameManager)
        manager.config = config  # type: ignore[assignment]
        manager.cameras = {}

        frame_changed, layout_changed = manager.update(
            "front", 1, 1, 100.0, MagicMock()
        )
        self.assertFalse(frame_changed)
        self.assertFalse(layout_changed)

    def test_jsmpeg_camera_stop_terminates_and_kills_stuck_converter(self) -> None:
        cam = JsmpegCamera.__new__(JsmpegCamera)
        converter = MagicMock()
        converter.is_alive.return_value = True
        converter.process.poll.return_value = None
        broadcaster = MagicMock()
        cam.converter = converter
        cam.broadcaster = broadcaster
        cam._run_stop_event = threading.Event()

        cam.stop()

        self.assertTrue(cam._run_stop_event.is_set())
        converter.terminate.assert_called_once()
        self.assertEqual(converter.join.call_count, 2)
        broadcaster.join.assert_called_once_with(timeout=5)
        converter.process.kill.assert_called_once()

    def test_ffmpeg_converter_terminate_closes_stdin(self) -> None:
        converter = FFMpegConverter.__new__(FFMpegConverter)
        stdin_mock = MagicMock()
        stdin_mock.closed = False
        process_mock = MagicMock(stdin=stdin_mock)
        converter.process = process_mock

        converter.terminate()

        process_mock.terminate.assert_called_once()
        stdin_mock.close.assert_called_once()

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

        frame_manager.close_camera_slots.assert_not_called()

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

        frame_manager.close_camera_slots.assert_called_once_with("front")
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
        processor.frame_manager.close_camera_slots.assert_called_once_with("front")

    def test_camera_state_resolution_change_ends_active_events(self) -> None:
        state = CameraState.__new__(CameraState)
        state.name = "front"
        state.camera_config = _make_camera_config("front", 1920, 1080)  # type: ignore[assignment]
        state._last_frame_shape = (1080, 1280)
        state.previous_frame_id = "frame-42"
        state.current_frame_lock = threading.Lock()
        obj = SimpleNamespace(obj_data={"id": "obj1"})
        state.tracked_objects = {"obj1": obj}  # type: ignore[dict-item]
        state.motion_boxes = [(0, 0, 10, 10)]
        state.regions = [(0, 0, 100, 100)]
        end_cb = MagicMock()
        state.callbacks = {"end": [end_cb]}

        state._discard_stale_resolution_state({})

        self.assertIn("end_time", obj.obj_data)
        end_cb.assert_called_once_with("front", obj, "frame-42")
        self.assertEqual(state.tracked_objects, {})
        self.assertEqual(state._last_frame_shape, state.camera_config.frame_shape_yuv)

    def test_refresh_mutates_existing_config_in_place_for_shared_subscribers(
        self,
    ) -> None:
        class _DummyCameraConfig:
            def __init__(self, width: int, zones: dict[str, str]) -> None:
                self.width = width
                self.zones = zones

        shared_cam = _DummyCameraConfig(1280, {})
        shared_config = SimpleNamespace(cameras={"front": shared_cam})

        sub1 = CameraConfigUpdateSubscriber.__new__(CameraConfigUpdateSubscriber)
        sub1.config = shared_config  # type: ignore[assignment]
        sub1.camera_configs = shared_config.cameras
        sub1.topics = [CameraConfigUpdateEnum.refresh, CameraConfigUpdateEnum.zones]

        sub2 = CameraConfigUpdateSubscriber.__new__(CameraConfigUpdateSubscriber)
        sub2.config = shared_config  # type: ignore[assignment]
        sub2.camera_configs = shared_config.cameras
        sub2.topics = [CameraConfigUpdateEnum.refresh, CameraConfigUpdateEnum.zones]

        updated = _DummyCameraConfig(1920, {})
        sub1._CameraConfigUpdateSubscriber__update_config(  # type: ignore[attr-defined]
            "front", CameraConfigUpdateEnum.refresh, updated
        )
        sub2._CameraConfigUpdateSubscriber__update_config(  # type: ignore[attr-defined]
            "front", CameraConfigUpdateEnum.refresh, updated
        )
        self.assertIs(sub1.camera_configs["front"], shared_cam)
        self.assertIs(sub2.camera_configs["front"], shared_cam)
        self.assertEqual(shared_cam.width, 1920)

        new_zones = {"driveway": "zone-a"}
        sub1._CameraConfigUpdateSubscriber__update_config(  # type: ignore[attr-defined]
            "front", CameraConfigUpdateEnum.zones, new_zones
        )
        self.assertEqual(sub1.camera_configs["front"].zones, new_zones)
        self.assertEqual(sub2.camera_configs["front"].zones, new_zones)

    def test_review_maintainer_forcibly_ends_segment_without_frame(self) -> None:
        maintainer = ReviewSegmentMaintainer.__new__(ReviewSegmentMaintainer)
        maintainer.active_review_segments = {}
        maintainer.indefinite_events = {}
        maintainer.requestor = MagicMock()
        maintainer.review_publisher = MagicMock()
        segment = PendingReviewSegment(
            "front", 100.0, SeverityEnum.alert, {"e1": "person"}, {}, [], set()
        )
        self.assertFalse(segment.has_frame)
        maintainer.active_review_segments["front"] = segment

        maintainer.forcibly_end_segment("front")

        self.assertIsNone(maintainer.active_review_segments["front"])
        maintainer.review_publisher.publish.assert_called_once()
