"""Unit tests for B3b-3 tiered AI hot reload and SHM refresh cleanup."""

import gc
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from frigate.config.camera.updater import CameraConfigUpdateEnum
from frigate.config.classification import (
    BirdClassificationConfig,
    CameraFaceRecognitionConfig,
    CameraLicensePlateRecognitionConfig,
    ClassificationConfig,
    FaceRecognitionConfig,
    LicensePlateRecognitionConfig,
    ModelSizeEnum,
    SemanticSearchConfig,
    SemanticSearchModelEnum,
)

# Import EmbeddingMaintainer before data_processing to avoid circular import
# when running this test module standalone.
# isort: off
from frigate.embeddings.maintainer import EmbeddingMaintainer
from frigate.data_processing.post.license_plate import LicensePlatePostProcessor
from frigate.data_processing.real_time.bird import BirdRealTimeProcessor
from frigate.data_processing.real_time.face import FaceRealTimeProcessor
from frigate.data_processing.real_time.license_plate import (
    LicensePlateRealTimeProcessor,
)
# isort: on


def _make_camera(
    *,
    face_min_area: int = 750,
    lpr_min_area: int = 1000,
    lpr_enhancement: int = 0,
) -> SimpleNamespace:
    return SimpleNamespace(
        face_recognition=CameraFaceRecognitionConfig(
            enabled=True, min_area=face_min_area
        ),
        lpr=CameraLicensePlateRecognitionConfig(
            enabled=True, min_area=lpr_min_area, enhancement=lpr_enhancement
        ),
    )


def _make_maintainer(
    *,
    face_config: FaceRecognitionConfig | None = None,
    lpr_config: LicensePlateRecognitionConfig | None = None,
    classification_config: ClassificationConfig | None = None,
    semantic_search_config: SemanticSearchConfig | None = None,
    cameras: dict[str, SimpleNamespace] | None = None,
) -> EmbeddingMaintainer:
    maintainer = EmbeddingMaintainer.__new__(EmbeddingMaintainer)
    maintainer.config = SimpleNamespace(
        face_recognition=face_config or FaceRecognitionConfig(enabled=False),
        lpr=lpr_config or LicensePlateRecognitionConfig(enabled=False),
        classification=classification_config or ClassificationConfig(),
        semantic_search=semantic_search_config or SemanticSearchConfig(enabled=False),
        cameras=cameras
        if cameras is not None
        else {
            "front": _make_camera(),
            "override": _make_camera(
                face_min_area=1500, lpr_min_area=2000, lpr_enhancement=5
            ),
        },
    )
    maintainer.config_updater = MagicMock()
    maintainer.enrichment_config_subscriber = MagicMock()
    maintainer.frame_manager = MagicMock()
    maintainer.requestor = MagicMock()
    maintainer.event_metadata_publisher = MagicMock()
    maintainer.metrics = MagicMock()
    maintainer.embeddings = None
    maintainer.lpr_model_runner = None
    maintainer.detected_license_plates = {}
    maintainer.realtime_processors = []
    maintainer.post_processors = []
    maintainer.genai_manager = MagicMock()
    maintainer.db = MagicMock()
    return maintainer


def _make_face_processor(config: SimpleNamespace) -> FaceRealTimeProcessor:
    proc = FaceRealTimeProcessor.__new__(FaceRealTimeProcessor)
    proc.config = config
    proc.face_config = config.face_recognition
    proc.face_detector = MagicMock()
    recognizer = MagicMock()
    recognizer.face_embedder = MagicMock()
    recognizer.landmark_detector = MagicMock()
    proc.recognizer = recognizer
    proc.person_face_history = {"evt1": [("alice", 0.9, 100)]}
    proc.camera_current_people = {"front": ["evt1"]}
    proc.label_map = {0: "alice"}
    return proc


def _make_lpr_rt_processor(
    config: SimpleNamespace, runner: MagicMock
) -> LicensePlateRealTimeProcessor:
    proc = LicensePlateRealTimeProcessor.__new__(LicensePlateRealTimeProcessor)
    proc.config = config
    proc.lpr_config = config.lpr
    proc.model_runner = runner
    proc.camera_current_cars = {"front": ["car1"]}
    return proc


def _make_lpr_post_processor(
    config: SimpleNamespace, runner: MagicMock
) -> LicensePlatePostProcessor:
    proc = LicensePlatePostProcessor.__new__(LicensePlatePostProcessor)
    proc.config = config
    proc.lpr_config = config.lpr
    proc.model_runner = runner
    return proc


def _make_bird_processor(config: SimpleNamespace) -> BirdRealTimeProcessor:
    proc = BirdRealTimeProcessor.__new__(BirdRealTimeProcessor)
    proc.config = config
    proc.interpreter = MagicMock()
    proc.tensor_input_details = [{"index": 0}]
    proc.tensor_output_details = [{"index": 0}]
    proc.detected_birds = {"evt1": 0.95}
    proc.labelmap = {0: "robin"}
    return proc


class TestShmRefreshCleanup(unittest.TestCase):
    """Verify CameraConfigUpdateEnum.refresh closes stale SHM frame slots."""

    def test_refresh_prefers_close_camera_slots_for_each_camera(self) -> None:
        maintainer = _make_maintainer()
        maintainer.config_updater.check_for_updates.return_value = {
            CameraConfigUpdateEnum.refresh.name: ["front", "driveway"]
        }

        maintainer._check_camera_config_updates()

        self.assertEqual(
            maintainer.frame_manager.close_camera_slots.call_args_list,
            [
                unittest.mock.call("front"),
                unittest.mock.call("driveway"),
            ],
        )
        maintainer.frame_manager.close_prefix.assert_not_called()

    def test_refresh_falls_back_to_close_prefix_when_no_close_camera_slots(
        self,
    ) -> None:
        maintainer = _make_maintainer()
        close_prefix = MagicMock()
        maintainer.frame_manager = SimpleNamespace(close_prefix=close_prefix)
        maintainer.config_updater.check_for_updates.return_value = {
            CameraConfigUpdateEnum.refresh.name: ["front", "driveway"]
        }

        maintainer._check_camera_config_updates()

        self.assertEqual(
            close_prefix.call_args_list,
            [
                unittest.mock.call("front_frame"),
                unittest.mock.call("driveway_frame"),
            ],
        )

    def test_refresh_safely_ignores_frame_manager_without_close_prefix(self) -> None:
        maintainer = _make_maintainer()
        maintainer.frame_manager = object()
        maintainer.config_updater.check_for_updates.return_value = {
            CameraConfigUpdateEnum.refresh.name: ["front"]
        }

        maintainer._check_camera_config_updates()


class TestFaceRecognitionHotReload(unittest.TestCase):
    """Verify live updates, teardown, lazy startup, and model_size guard for face."""

    def test_live_threshold_and_min_area_update(self) -> None:
        initial = FaceRecognitionConfig(
            enabled=True,
            recognition_threshold=0.9,
            detection_threshold=0.7,
            unknown_score=0.8,
            min_area=750,
        )
        maintainer = _make_maintainer(face_config=initial)
        proc = _make_face_processor(maintainer.config)
        maintainer.realtime_processors.append(proc)

        updated = FaceRecognitionConfig(
            enabled=True,
            recognition_threshold=0.82,
            detection_threshold=0.65,
            unknown_score=0.72,
            min_area=900,
        )
        maintainer.enrichment_config_subscriber.check_for_update.side_effect = [
            ("config/face_recognition", updated),
            (None, None),
        ]

        maintainer._check_enrichment_config_updates()

        self.assertEqual(proc.face_config.recognition_threshold, 0.82)
        self.assertEqual(proc.face_config.detection_threshold, 0.65)
        self.assertEqual(proc.face_config.unknown_score, 0.72)
        self.assertEqual(
            maintainer.config.cameras["front"].face_recognition.min_area, 900
        )
        self.assertEqual(
            maintainer.config.cameras["override"].face_recognition.min_area, 1500
        )

    def test_true_to_false_teardown_releases_refs_and_trims_heap(self) -> None:
        maintainer = _make_maintainer(face_config=FaceRecognitionConfig(enabled=True))
        proc = _make_face_processor(maintainer.config)
        orig_recognizer = proc.recognizer
        maintainer.realtime_processors.append(proc)

        maintainer.enrichment_config_subscriber.check_for_update.side_effect = [
            ("config/face_recognition", FaceRecognitionConfig(enabled=False)),
            (None, None),
        ]

        with (
            patch("frigate.embeddings.maintainer.gc.collect") as mock_gc,
            patch("frigate.embeddings.maintainer.trim_heap") as mock_trim,
        ):
            maintainer._check_enrichment_config_updates()

        self.assertEqual(maintainer.realtime_processors, [])
        self.assertIsNone(proc.face_detector)
        self.assertIsNone(proc.recognizer)
        orig_recognizer.clear.assert_called_once()
        self.assertIsNone(orig_recognizer.face_embedder)
        self.assertIsNone(orig_recognizer.landmark_detector)
        self.assertEqual(proc.person_face_history, {})
        self.assertEqual(proc.camera_current_people, {})
        self.assertEqual(proc.label_map, {})
        mock_gc.assert_called_once()
        mock_trim.assert_called_once()

    def test_false_to_true_lazy_startup_creates_processor(self) -> None:
        maintainer = _make_maintainer(face_config=FaceRecognitionConfig(enabled=False))
        fake_proc = _make_face_processor(maintainer.config)
        updated = FaceRecognitionConfig(enabled=True, recognition_threshold=0.85)
        maintainer.enrichment_config_subscriber.check_for_update.side_effect = [
            ("config/face_recognition", updated),
            (None, None),
        ]

        with (
            patch("frigate.embeddings.maintainer.os.makedirs") as mock_makedirs,
            patch(
                "frigate.embeddings.maintainer.FaceRealTimeProcessor",
                return_value=fake_proc,
            ) as mock_cls,
        ):
            maintainer._check_enrichment_config_updates()

        mock_makedirs.assert_called_once()
        mock_cls.assert_called_once_with(
            maintainer.config,
            maintainer.requestor,
            maintainer.event_metadata_publisher,
            maintainer.metrics,
        )
        self.assertEqual(maintainer.realtime_processors, [fake_proc])

    def test_model_size_change_while_enabled_is_blocked_with_warning(self) -> None:
        initial = FaceRecognitionConfig(
            enabled=True, model_size=ModelSizeEnum.small, recognition_threshold=0.9
        )
        maintainer = _make_maintainer(face_config=initial)
        proc = _make_face_processor(maintainer.config)
        orig_recognizer = proc.recognizer
        maintainer.realtime_processors.append(proc)

        updated = FaceRecognitionConfig(
            enabled=True, model_size=ModelSizeEnum.large, recognition_threshold=0.84
        )
        maintainer.enrichment_config_subscriber.check_for_update.side_effect = [
            ("config/face_recognition", updated),
            (None, None),
        ]

        with (
            patch.object(
                FaceRealTimeProcessor, "__init__", return_value=None
            ) as mock_init,
            self.assertLogs("frigate.embeddings.maintainer", level="WARNING") as cm,
        ):
            maintainer._check_enrichment_config_updates()

        mock_init.assert_not_called()
        self.assertIs(proc.recognizer, orig_recognizer)
        self.assertEqual(
            maintainer.config.face_recognition.model_size, ModelSizeEnum.small
        )
        self.assertEqual(proc.face_config.recognition_threshold, 0.84)
        self.assertTrue(
            any("model_size" in msg and "restart" in msg for msg in cm.output)
        )

    def test_device_change_while_enabled_is_blocked_with_warning(self) -> None:
        initial = FaceRecognitionConfig(
            enabled=True, device="CPU", recognition_threshold=0.9
        )
        maintainer = _make_maintainer(face_config=initial)
        proc = _make_face_processor(maintainer.config)
        orig_recognizer = proc.recognizer
        maintainer.realtime_processors.append(proc)

        updated = FaceRecognitionConfig(
            enabled=True, device="GPU", recognition_threshold=0.81
        )
        maintainer.enrichment_config_subscriber.check_for_update.side_effect = [
            ("config/face_recognition", updated),
            (None, None),
        ]

        with (
            patch.object(
                FaceRealTimeProcessor, "__init__", return_value=None
            ) as mock_init,
            self.assertLogs("frigate.embeddings.maintainer", level="WARNING") as cm,
        ):
            maintainer._check_enrichment_config_updates()

        mock_init.assert_not_called()
        self.assertIs(proc.recognizer, orig_recognizer)
        self.assertEqual(maintainer.config.face_recognition.device, "CPU")
        self.assertEqual(proc.face_config.recognition_threshold, 0.81)
        self.assertTrue(any("device" in msg and "restart" in msg for msg in cm.output))

    def test_build_detector_after_shutdown_is_noop(self) -> None:
        maintainer = _make_maintainer(face_config=FaceRecognitionConfig(enabled=True))
        proc = _make_face_processor(maintainer.config)
        proc._shutdown = False
        proc.shutdown()

        with patch(
            "frigate.data_processing.real_time.face.cv2.FaceDetectorYN.create"
        ) as mock_create:
            proc._FaceRealTimeProcessor__build_detector()

        mock_create.assert_not_called()
        self.assertIsNone(proc.face_detector)

    def test_lazy_startup_exception_logs_and_keeps_maintainer_alive(self) -> None:
        maintainer = _make_maintainer(face_config=FaceRecognitionConfig(enabled=False))
        maintainer.enrichment_config_subscriber.check_for_update.side_effect = [
            ("config/face_recognition", FaceRecognitionConfig(enabled=True)),
            (None, None),
        ]

        with (
            patch("frigate.embeddings.maintainer.os.makedirs"),
            patch(
                "frigate.embeddings.maintainer.FaceRealTimeProcessor",
                side_effect=RuntimeError("boom"),
            ),
            self.assertLogs("frigate.embeddings.maintainer", level="ERROR") as cm,
        ):
            maintainer._check_enrichment_config_updates()

        self.assertEqual(maintainer.realtime_processors, [])
        self.assertTrue(any("FaceRealTimeProcessor" in msg for msg in cm.output))


class TestLprHotReload(unittest.TestCase):
    """Verify live updates, teardown, lazy startup, rollback, and guards for LPR."""

    def test_live_threshold_enhancement_and_min_area_update(self) -> None:
        initial = LicensePlateRecognitionConfig(
            enabled=True,
            detection_threshold=0.7,
            recognition_threshold=0.9,
            min_area=1000,
            enhancement=0,
        )
        maintainer = _make_maintainer(lpr_config=initial)
        runner = MagicMock()
        maintainer.lpr_model_runner = runner
        rt_proc = _make_lpr_rt_processor(maintainer.config, runner)
        post_proc = _make_lpr_post_processor(maintainer.config, runner)
        maintainer.realtime_processors.append(rt_proc)
        maintainer.post_processors.append(post_proc)

        updated = LicensePlateRecognitionConfig(
            enabled=True,
            detection_threshold=0.6,
            recognition_threshold=0.8,
            min_area=1200,
            enhancement=4,
        )
        maintainer.enrichment_config_subscriber.check_for_update.side_effect = [
            ("config/lpr", updated),
            (None, None),
        ]

        maintainer._check_enrichment_config_updates()

        self.assertEqual(rt_proc.lpr_config.detection_threshold, 0.6)
        self.assertEqual(rt_proc.lpr_config.recognition_threshold, 0.8)
        self.assertEqual(post_proc.lpr_config.recognition_threshold, 0.8)
        self.assertEqual(maintainer.config.cameras["front"].lpr.min_area, 1200)
        self.assertEqual(maintainer.config.cameras["front"].lpr.enhancement, 4)
        self.assertEqual(maintainer.config.cameras["override"].lpr.min_area, 2000)
        self.assertEqual(maintainer.config.cameras["override"].lpr.enhancement, 5)

    def test_true_to_false_teardown_removes_both_processors_and_runner(self) -> None:
        maintainer = _make_maintainer(
            lpr_config=LicensePlateRecognitionConfig(enabled=True)
        )
        runner = MagicMock()
        maintainer.lpr_model_runner = runner
        rt_proc = _make_lpr_rt_processor(maintainer.config, runner)
        post_proc = _make_lpr_post_processor(maintainer.config, runner)
        maintainer.realtime_processors.append(rt_proc)
        maintainer.post_processors.append(post_proc)
        maintainer.detected_license_plates["evt1"] = {"camera": "front"}

        maintainer.enrichment_config_subscriber.check_for_update.side_effect = [
            ("config/lpr", LicensePlateRecognitionConfig(enabled=False)),
            (None, None),
        ]

        with (
            patch("frigate.embeddings.maintainer.gc.collect") as mock_gc,
            patch("frigate.embeddings.maintainer.trim_heap") as mock_trim,
        ):
            maintainer._check_enrichment_config_updates()

        self.assertEqual(maintainer.realtime_processors, [])
        self.assertEqual(maintainer.post_processors, [])
        self.assertIsNone(maintainer.lpr_model_runner)
        self.assertEqual(maintainer.detected_license_plates, {})
        self.assertIsNone(rt_proc.model_runner)
        self.assertIsNone(post_proc.model_runner)
        self.assertEqual(rt_proc.camera_current_cars, {})
        mock_gc.assert_called_once()
        mock_trim.assert_called_once()

    def test_false_to_true_lazy_startup_creates_runner_and_both_processors(
        self,
    ) -> None:
        maintainer = _make_maintainer(
            lpr_config=LicensePlateRecognitionConfig(enabled=False)
        )
        fake_runner = MagicMock()
        fake_rt = _make_lpr_rt_processor(maintainer.config, fake_runner)
        fake_post = _make_lpr_post_processor(maintainer.config, fake_runner)
        updated = LicensePlateRecognitionConfig(
            enabled=True, model_size=ModelSizeEnum.small, device="CPU"
        )
        maintainer.enrichment_config_subscriber.check_for_update.side_effect = [
            ("config/lpr", updated),
            (None, None),
        ]

        with (
            patch(
                "frigate.embeddings.maintainer.LicensePlateModelRunner",
                return_value=fake_runner,
            ) as mock_runner_cls,
            patch(
                "frigate.embeddings.maintainer.LicensePlateRealTimeProcessor",
                return_value=fake_rt,
            ) as mock_rt_cls,
            patch(
                "frigate.embeddings.maintainer.LicensePlatePostProcessor",
                return_value=fake_post,
            ) as mock_post_cls,
        ):
            maintainer._check_enrichment_config_updates()

        mock_runner_cls.assert_called_once_with(
            maintainer.requestor, device="CPU", model_size=ModelSizeEnum.small
        )
        mock_rt_cls.assert_called_once()
        mock_post_cls.assert_called_once()
        self.assertIs(maintainer.lpr_model_runner, fake_runner)
        self.assertEqual(maintainer.realtime_processors, [fake_rt])
        self.assertEqual(maintainer.post_processors, [fake_post])

    def test_device_or_model_size_change_while_enabled_is_blocked(self) -> None:
        initial = LicensePlateRecognitionConfig(
            enabled=True,
            model_size=ModelSizeEnum.small,
            device="CPU",
            detection_threshold=0.7,
        )
        maintainer = _make_maintainer(lpr_config=initial)
        runner = MagicMock()
        maintainer.lpr_model_runner = runner
        rt_proc = _make_lpr_rt_processor(maintainer.config, runner)
        post_proc = _make_lpr_post_processor(maintainer.config, runner)
        maintainer.realtime_processors.append(rt_proc)
        maintainer.post_processors.append(post_proc)

        updated = LicensePlateRecognitionConfig(
            enabled=True,
            model_size=ModelSizeEnum.large,
            device="GPU",
            detection_threshold=0.62,
        )
        maintainer.enrichment_config_subscriber.check_for_update.side_effect = [
            ("config/lpr", updated),
            (None, None),
        ]

        with (
            patch(
                "frigate.embeddings.maintainer.LicensePlateModelRunner"
            ) as mock_runner,
            self.assertLogs("frigate.embeddings.maintainer", level="WARNING") as cm,
        ):
            maintainer._check_enrichment_config_updates()

        mock_runner.assert_not_called()
        self.assertIs(maintainer.lpr_model_runner, runner)
        self.assertEqual(maintainer.config.lpr.model_size, ModelSizeEnum.small)
        self.assertEqual(maintainer.config.lpr.device, "CPU")
        self.assertEqual(rt_proc.lpr_config.detection_threshold, 0.62)
        self.assertTrue(any("restart" in msg for msg in cm.output))

    def test_lazy_startup_rollback_when_post_processor_fails(self) -> None:
        maintainer = _make_maintainer(
            lpr_config=LicensePlateRecognitionConfig(enabled=False)
        )
        fake_runner = MagicMock()
        fake_rt = _make_lpr_rt_processor(maintainer.config, fake_runner)
        maintainer.enrichment_config_subscriber.check_for_update.side_effect = [
            ("config/lpr", LicensePlateRecognitionConfig(enabled=True)),
            (None, None),
        ]

        with (
            patch(
                "frigate.embeddings.maintainer.LicensePlateModelRunner",
                return_value=fake_runner,
            ),
            patch(
                "frigate.embeddings.maintainer.LicensePlateRealTimeProcessor",
                return_value=fake_rt,
            ),
            patch(
                "frigate.embeddings.maintainer.LicensePlatePostProcessor",
                side_effect=RuntimeError("post init failed"),
            ),
            patch("frigate.embeddings.maintainer.gc.collect") as mock_gc,
            patch("frigate.embeddings.maintainer.trim_heap") as mock_trim,
            self.assertLogs("frigate.embeddings.maintainer", level="ERROR"),
        ):
            maintainer._check_enrichment_config_updates()

        self.assertIsNone(maintainer.lpr_model_runner)
        self.assertEqual(maintainer.realtime_processors, [])
        self.assertEqual(maintainer.post_processors, [])
        self.assertIsNone(fake_rt.model_runner)
        mock_gc.assert_called_once()
        mock_trim.assert_called_once()


class TestBirdClassificationHotReload(unittest.TestCase):
    """Verify live threshold updates, teardown, and lazy startup for bird."""

    def test_live_threshold_update(self) -> None:
        initial = ClassificationConfig(
            bird=BirdClassificationConfig(enabled=True, threshold=0.9)
        )
        maintainer = _make_maintainer(classification_config=initial)
        proc = _make_bird_processor(maintainer.config)
        maintainer.realtime_processors.append(proc)

        updated = ClassificationConfig(
            bird=BirdClassificationConfig(enabled=True, threshold=0.75)
        )
        maintainer.enrichment_config_subscriber.check_for_update.side_effect = [
            ("config/classification", updated),
            (None, None),
        ]

        maintainer._check_enrichment_config_updates()

        self.assertEqual(maintainer.config.classification.bird.threshold, 0.75)
        self.assertEqual(proc.config.classification.bird.threshold, 0.75)

    def test_true_to_false_teardown_releases_interpreter_and_trims_heap(self) -> None:
        initial = ClassificationConfig(
            bird=BirdClassificationConfig(enabled=True, threshold=0.9)
        )
        maintainer = _make_maintainer(classification_config=initial)
        proc = _make_bird_processor(maintainer.config)
        maintainer.realtime_processors.append(proc)

        updated = ClassificationConfig(
            bird=BirdClassificationConfig(enabled=False, threshold=0.9)
        )
        maintainer.enrichment_config_subscriber.check_for_update.side_effect = [
            ("config/classification", updated),
            (None, None),
        ]

        with (
            patch("frigate.embeddings.maintainer.gc.collect") as mock_gc,
            patch("frigate.embeddings.maintainer.trim_heap") as mock_trim,
        ):
            maintainer._check_enrichment_config_updates()

        self.assertEqual(maintainer.realtime_processors, [])
        self.assertIsNone(proc.interpreter)
        self.assertIsNone(proc.tensor_input_details)
        self.assertIsNone(proc.tensor_output_details)
        self.assertEqual(proc.detected_birds, {})
        self.assertEqual(proc.labelmap, {})
        mock_gc.assert_called_once()
        mock_trim.assert_called_once()

    def test_false_to_true_lazy_startup_creates_processor(self) -> None:
        initial = ClassificationConfig(bird=BirdClassificationConfig(enabled=False))
        maintainer = _make_maintainer(classification_config=initial)
        fake_proc = _make_bird_processor(maintainer.config)

        updated = ClassificationConfig(
            bird=BirdClassificationConfig(enabled=True, threshold=0.8)
        )
        maintainer.enrichment_config_subscriber.check_for_update.side_effect = [
            ("config/classification", updated),
            (None, None),
        ]

        with patch(
            "frigate.embeddings.maintainer.BirdRealTimeProcessor",
            return_value=fake_proc,
        ) as mock_cls:
            maintainer._check_enrichment_config_updates()

        mock_cls.assert_called_once_with(
            maintainer.config,
            maintainer.event_metadata_publisher,
            maintainer.metrics,
        )
        self.assertEqual(maintainer.realtime_processors, [fake_proc])

    def test_bird_lazy_startup_exception_logs_and_keeps_maintainer_alive(self) -> None:
        initial = ClassificationConfig(bird=BirdClassificationConfig(enabled=False))
        maintainer = _make_maintainer(classification_config=initial)
        updated = ClassificationConfig(bird=BirdClassificationConfig(enabled=True))
        maintainer.enrichment_config_subscriber.check_for_update.side_effect = [
            ("config/classification", updated),
            (None, None),
        ]

        with (
            patch(
                "frigate.embeddings.maintainer.BirdRealTimeProcessor",
                side_effect=RuntimeError("tflite error"),
            ),
            self.assertLogs("frigate.embeddings.maintainer", level="ERROR"),
        ):
            maintainer._check_enrichment_config_updates()

        self.assertEqual(maintainer.realtime_processors, [])

    def test_build_detector_after_shutdown_is_noop(self) -> None:
        initial = ClassificationConfig(bird=BirdClassificationConfig(enabled=True))
        maintainer = _make_maintainer(classification_config=initial)
        proc = _make_bird_processor(maintainer.config)
        proc._shutdown = False
        proc.shutdown()

        with patch("frigate.data_processing.real_time.bird.Interpreter") as mock_interp:
            proc._BirdRealTimeProcessor__build_detector()

        mock_interp.assert_not_called()
        self.assertIsNone(proc.interpreter)


class TestSemanticSearchReloadGuard(unittest.TestCase):
    """Verify semantic search never cold-starts or hot-swaps model/size/device."""

    def test_cold_start_enabled_false_to_true_is_blocked(self) -> None:
        maintainer = _make_maintainer(
            semantic_search_config=SemanticSearchConfig(enabled=False)
        )
        maintainer.enrichment_config_subscriber.check_for_update.side_effect = [
            ("config/semantic_search", SemanticSearchConfig(enabled=True)),
            (None, None),
        ]

        with self.assertLogs("frigate.embeddings.maintainer", level="WARNING") as cm:
            maintainer._check_enrichment_config_updates()

        self.assertIsNone(maintainer.embeddings)
        self.assertFalse(maintainer.config.semantic_search.enabled)
        self.assertTrue(any("restart" in msg for msg in cm.output))

    def test_model_change_while_active_keeps_existing_model_settings(self) -> None:
        maintainer = _make_maintainer(
            semantic_search_config=SemanticSearchConfig(
                enabled=True,
                model=SemanticSearchModelEnum.jinav1,
                model_size=ModelSizeEnum.small,
                device="CPU",
            )
        )
        maintainer.embeddings = MagicMock()
        updated = SemanticSearchConfig(
            enabled=True,
            model=SemanticSearchModelEnum.jinav2,
            model_size=ModelSizeEnum.large,
            device="GPU",
            text_model_idle_unload=300,
        )
        maintainer.enrichment_config_subscriber.check_for_update.side_effect = [
            ("config/semantic_search", updated),
            (None, None),
        ]

        with self.assertLogs("frigate.embeddings.maintainer", level="WARNING") as cm:
            maintainer._check_enrichment_config_updates()

        self.assertEqual(
            maintainer.config.semantic_search.model, SemanticSearchModelEnum.jinav1
        )
        self.assertEqual(
            maintainer.config.semantic_search.model_size, ModelSizeEnum.small
        )
        self.assertEqual(maintainer.config.semantic_search.device, "CPU")
        maintainer.embeddings.update_idle_unload.assert_called_once_with(300)
        self.assertTrue(any("restart" in msg for msg in cm.output))


if __name__ == "__main__":
    gc.collect()
    unittest.main()
