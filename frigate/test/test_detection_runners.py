"""Tests for ONNX Runtime session option selection."""

import unittest
from unittest.mock import MagicMock, patch

import numpy as np
import onnxruntime as ort

from frigate.detectors.detection_runners import (
    CudaGraphRunner,
    get_optimized_runner,
    get_ort_session_options,
)
from frigate.detectors.detector_config import ModelTypeEnum
from frigate.embeddings.onnx.jina_v1_embedding import (
    JinaV1ImageEmbedding,
    JinaV1TextEmbedding,
)
from frigate.embeddings.types import EnrichmentModelTypeEnum


class TestGetOrtSessionOptions(unittest.TestCase):
    def test_jina_v2_uses_extended(self):
        """jina-clip-v2 returns an identical vector for every image on the CUDA
        execution provider at anything below EXTENDED."""
        options = get_ort_session_options(EnrichmentModelTypeEnum.jina_v2.value)

        self.assertIsNotNone(options)
        self.assertEqual(
            options.graph_optimization_level,
            ort.GraphOptimizationLevel.ORT_ENABLE_EXTENDED,
        )

    def test_jina_v1_uses_basic(self):
        options = get_ort_session_options(EnrichmentModelTypeEnum.jina_v1.value)

        self.assertIsNotNone(options)
        self.assertEqual(
            options.graph_optimization_level,
            ort.GraphOptimizationLevel.ORT_ENABLE_BASIC,
        )

    def test_other_models_use_defaults(self):
        for model_type in [
            None,
            EnrichmentModelTypeEnum.paddleocr.value,
            EnrichmentModelTypeEnum.arcface.value,
            ModelTypeEnum.rfdetr.value,
        ]:
            with self.subTest(model_type=model_type):
                self.assertIsNone(get_ort_session_options(model_type))

    def test_execution_order_is_unchanged_by_default(self):
        for model_type in [
            EnrichmentModelTypeEnum.jina_v1.value,
            EnrichmentModelTypeEnum.jina_v2.value,
        ]:
            with self.subTest(model_type=model_type):
                self.assertEqual(
                    get_ort_session_options(model_type).execution_order,
                    ort.ExecutionOrder.DEFAULT,
                )

    def test_low_memory_only_changes_the_execution_order(self):
        options = get_ort_session_options(
            EnrichmentModelTypeEnum.jina_v1.value, low_memory=True
        )

        self.assertEqual(options.execution_order, ort.ExecutionOrder.PRIORITY_BASED)
        self.assertEqual(
            options.graph_optimization_level,
            ort.GraphOptimizationLevel.ORT_ENABLE_BASIC,
        )

    def test_low_memory_keeps_the_default_optimization_level(self):
        options = get_ort_session_options(None, low_memory=True)

        self.assertEqual(options.execution_order, ort.ExecutionOrder.PRIORITY_BASED)
        self.assertEqual(
            options.graph_optimization_level,
            ort.SessionOptions().graph_optimization_level,
        )


class TestJinaV1ExecutionOrder(unittest.TestCase):
    """The fp16 text model is cast to fp32 while it runs. In the default order
    all weights are cast before the first one is used, which more than doubles
    the memory of a search and once got Frigate killed at its memory limit."""

    def _loaded_with(self, embedding_class: type, loads: int = 1) -> ort.SessionOptions:
        """Load a model with a mocked session and return its last session options.

        With more than one load, the runner is dropped in between, as the idle
        unloader does.
        """
        model = embedding_class.__new__(embedding_class)
        model.downloader = None
        model.tokenizer = MagicMock()
        model.model_name = "jinaai/jina-clip-v1"
        model.model_file = "model.onnx"
        model.download_path = "/nonexistent"
        model.device = "CPU"

        with (
            patch.object(ort, "InferenceSession") as session,
            # the image model reads its preprocessor config from the model cache
            patch("frigate.embeddings.onnx.jina_v1_embedding.AutoFeatureExtractor"),
        ):
            for _ in range(loads):
                model.runner = None
                model._load_model_and_utils()

        self.assertEqual(session.call_count, loads)
        return session.call_args.kwargs["sess_options"]

    def test_text_model_saves_memory(self):
        options = self._loaded_with(JinaV1TextEmbedding)

        self.assertEqual(options.execution_order, ort.ExecutionOrder.PRIORITY_BASED)

    def test_text_model_saves_memory_after_an_idle_unload(self):
        options = self._loaded_with(JinaV1TextEmbedding, loads=2)

        self.assertEqual(options.execution_order, ort.ExecutionOrder.PRIORITY_BASED)

    def test_image_model_keeps_the_default_order(self):
        options = self._loaded_with(JinaV1ImageEmbedding)

        self.assertEqual(options.execution_order, ort.ExecutionOrder.DEFAULT)

    def test_low_memory_is_not_passed_to_the_providers(self):
        with (
            patch.object(ort, "InferenceSession"),
            patch(
                "frigate.detectors.detection_runners.get_ort_providers",
                return_value=(["CPUExecutionProvider"], [{}]),
            ) as providers,
        ):
            get_optimized_runner(
                "model.onnx",
                "CPU",
                EnrichmentModelTypeEnum.jina_v1.value,
                low_memory=True,
            )

        providers.assert_called_once_with(True, "CPU")


class TestCudaGraphRunner(unittest.TestCase):
    """CUDA graph capture fails if the arena has to allocate during capture, so
    the session is warmed up with capture disabled before the first real run."""

    def setUp(self):
        self.session = MagicMock()
        self.session.get_outputs.return_value = [MagicMock(name="output")]
        self.io_binding = self.session.io_binding.return_value
        self.input = {"images": np.zeros((1, 3, 320, 320), np.float32)}

    def _annotations(self) -> list[str | None]:
        """Graph annotation id passed with each run, None when unset."""
        annotations = []

        for call in self.session.run_with_iobinding.call_args_list:
            try:
                annotations.append(call.args[1].get_run_config_entry("gpu_graph_id"))
            except RuntimeError:
                annotations.append(None)

        return annotations

    def test_first_run_warms_up_with_capture_disabled(self):
        with patch.object(ort.OrtValue, "ortvalue_from_numpy"):
            CudaGraphRunner(self.session, 0).run(self.input)

        self.assertEqual(
            self._annotations(),
            ["-1"] * CudaGraphRunner.GRAPH_FREE_WARMUP_RUNS + [None],
        )

    def test_later_runs_allow_capture(self):
        with patch.object(ort.OrtValue, "ortvalue_from_numpy"):
            runner = CudaGraphRunner(self.session, 0)
            runner.run(self.input)
            self.session.run_with_iobinding.reset_mock()
            runner.run(self.input)

        self.assertEqual(self._annotations(), [None])
        runner._input_ortvalue.update_inplace.assert_called_once()
