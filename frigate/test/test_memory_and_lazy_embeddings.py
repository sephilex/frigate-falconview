"""Tests for heap trimming and idle unloading of embedding models."""

import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

import numpy as np
from PIL import Image
from pydantic import ValidationError

from frigate.config.classification import SemanticSearchConfig, SemanticSearchModelEnum
from frigate.embeddings import embeddings as embeddings_module
from frigate.embeddings.embeddings import Embeddings
from frigate.embeddings.lazy import IdleUnloadingModel
from frigate.embeddings.onnx import jina_v1_embedding, jina_v2_embedding
from frigate.embeddings.onnx.base_embedding import BaseEmbedding
from frigate.embeddings.onnx.jina_v1_embedding import (
    JinaV1TextEmbedding,
    load_cached_tokenizer,
)
from frigate.embeddings.onnx.jina_v2_embedding import JinaV2Embedding
from frigate.util import memory


class _FakeRunner:
    """Deterministic runner that sums token ids into a fixed-size vector."""

    def __init__(self, delay: float = 0.0) -> None:
        self.delay = delay
        self.started = threading.Event()

    def get_input_names(self) -> list[str]:
        return ["input_ids"]

    def run(self, inputs: dict[str, Any]) -> list[np.ndarray]:
        self.started.set()

        if self.delay:
            time.sleep(self.delay)

        ids = inputs["input_ids"].astype(np.float32)
        return [np.stack([ids.sum(axis=1), ids.max(axis=1)], axis=1)]


class _FakeEmbedding(BaseEmbedding):
    """Minimal BaseEmbedding that counts model loads."""

    def __init__(self, delay: float = 0.0) -> None:
        super().__init__(
            model_name="fake/model", model_file="fake.onnx", download_urls={}
        )
        self.delay = delay
        self.runner: _FakeRunner | None = None
        self.tokenizer: dict[str, int] | None = None
        self.load_count = 0

    def _load_model_and_utils(self) -> None:
        if self.runner is None:
            self.load_count += 1
            self.tokenizer = {}
            self.runner = _FakeRunner(self.delay)

    def _preprocess_inputs(self, raw_inputs: Any) -> Any:
        return [
            {"input_ids": np.array([[ord(c) for c in text]], dtype=np.int64)}
            for text in raw_inputs
        ]


def _wait_for(predicate: Any, timeout: float = 2.0) -> bool:
    deadline = time.monotonic() + timeout

    while time.monotonic() < deadline:
        if predicate():
            return True

        time.sleep(0.01)

    return predicate()


class TestTrimHeap(unittest.TestCase):
    def setUp(self) -> None:
        memory._load_malloc_trim.cache_clear()
        # the libc lookup only runs on Linux, pretend to be there
        platform = patch.object(memory.sys, "platform", "linux")
        platform.start()
        self.addCleanup(platform.stop)

    def tearDown(self) -> None:
        memory._load_malloc_trim.cache_clear()

    def test_returns_true_when_malloc_trim_releases_memory(self) -> None:
        libc = MagicMock()
        libc.malloc_trim.return_value = 1

        with patch.object(memory.ctypes, "CDLL", return_value=libc):
            self.assertTrue(memory.trim_heap())

        libc.malloc_trim.assert_called_once_with(0)

    def test_returns_false_when_nothing_released(self) -> None:
        libc = MagicMock()
        libc.malloc_trim.return_value = 0

        with patch.object(memory.ctypes, "CDLL", return_value=libc):
            self.assertFalse(memory.trim_heap())

    def test_returns_false_without_malloc_trim_symbol(self) -> None:
        # spec=[] makes attribute lookup fail like a missing C symbol.
        libc = MagicMock(spec=[])

        with patch.object(memory.ctypes, "CDLL", return_value=libc):
            self.assertFalse(memory.trim_heap())

    def test_returns_false_when_libc_cannot_load(self) -> None:
        with patch.object(memory.ctypes, "CDLL", side_effect=OSError("missing")):
            self.assertFalse(memory.trim_heap())

    def test_loads_libc_by_soname(self) -> None:
        libc = MagicMock()
        libc.malloc_trim.return_value = 1

        with patch.object(memory.ctypes, "CDLL", return_value=libc) as cdll:
            self.assertTrue(memory.trim_heap())

        cdll.assert_called_once_with("libc.so.6")

    def test_falls_back_to_process_symbols(self) -> None:
        libc = MagicMock()
        libc.malloc_trim.return_value = 1

        with patch.object(
            memory.ctypes, "CDLL", side_effect=[OSError("no soname"), libc]
        ) as cdll:
            self.assertTrue(memory.trim_heap())

        self.assertEqual(cdll.call_args_list[1].args, (None,))

    def test_returns_false_when_fallback_raises_type_error(self) -> None:
        with patch.object(
            memory.ctypes, "CDLL", side_effect=[OSError("no soname"), TypeError()]
        ):
            self.assertFalse(memory.trim_heap())

    def test_returns_false_when_malloc_trim_call_fails(self) -> None:
        libc = MagicMock()
        libc.malloc_trim.side_effect = OSError("boom")

        with patch.object(memory.ctypes, "CDLL", return_value=libc):
            self.assertFalse(memory.trim_heap())

    def test_skips_libc_lookup_off_linux(self) -> None:
        for platform in ("darwin", "win32"):
            memory._load_malloc_trim.cache_clear()

            with (
                self.subTest(platform=platform),
                patch.object(memory.sys, "platform", platform),
                patch.object(memory.ctypes, "CDLL") as cdll,
            ):
                self.assertFalse(memory.trim_heap())
                cdll.assert_not_called()

    def test_real_platform_does_not_raise(self) -> None:
        memory._load_malloc_trim.cache_clear()

        with patch.object(memory.sys, "platform", sys.platform):
            self.assertIsInstance(memory.trim_heap(), bool)


@patch("frigate.embeddings.lazy.trim_heap", return_value=False)
class TestIdleUnloadingModel(unittest.TestCase):
    def _make(
        self, model: _FakeEmbedding, idle_timeout: float = 0.1
    ) -> IdleUnloadingModel:
        wrapper = IdleUnloadingModel(
            model, idle_timeout=idle_timeout, check_interval=0.05
        )
        self.addCleanup(wrapper.stop, 2.0)
        return wrapper

    def test_lazy_load_on_first_call(self, _trim: MagicMock) -> None:
        model = _FakeEmbedding()
        wrapper = self._make(model, idle_timeout=60)

        self.assertFalse(wrapper.is_loaded)
        self.assertEqual(model.load_count, 0)

        wrapper(["hello"])

        self.assertTrue(wrapper.is_loaded)
        self.assertEqual(model.load_count, 1)

    def test_unloads_after_idle_timeout(self, trim: MagicMock) -> None:
        model = _FakeEmbedding()
        wrapper = self._make(model)
        wrapper(["hello"])

        self.assertTrue(_wait_for(lambda: not wrapper.is_loaded))
        self.assertIsNone(model.runner)
        # trim_heap runs right after the attributes are cleared.
        self.assertTrue(_wait_for(lambda: trim.called))
        # the tokenizer stays loaded so reloads never wait on the Hub
        self.assertEqual(model.tokenizer, {})

    def test_does_not_unload_during_inference(self, _trim: MagicMock) -> None:
        model = _FakeEmbedding(delay=0.5)
        wrapper = self._make(model, idle_timeout=0.05)
        # last_used is now older than idle_timeout for the whole inference.
        time.sleep(0.1)

        result: list[Any] = []
        worker = threading.Thread(target=lambda: result.extend(wrapper(["busy"])))
        worker.start()
        self.assertTrue(
            _wait_for(
                lambda: model.runner is not None and model.runner.started.is_set()
            )
        )
        runner = model.runner

        # Several watcher rounds pass while inference holds the lock.
        time.sleep(0.25)
        self.assertIs(model.runner, runner)

        worker.join(2.0)
        self.assertEqual(len(result), 1)

    def test_reloads_after_unload_with_same_result(self, _trim: MagicMock) -> None:
        model = _FakeEmbedding()
        wrapper = self._make(model, idle_timeout=60)
        first = wrapper(["same input"])

        self.assertTrue(wrapper.unload_now())
        self.assertFalse(wrapper.is_loaded)
        self.assertFalse(wrapper.unload_now())

        second = wrapper(["same input"])

        self.assertEqual(model.load_count, 2)
        np.testing.assert_array_equal(first[0], second[0])

    def test_proxies_attributes(self, _trim: MagicMock) -> None:
        model = _FakeEmbedding()
        wrapper = self._make(model, idle_timeout=60)

        self.assertEqual(wrapper.model_name, "fake/model")
        self.assertEqual(wrapper.model_file, "fake.onnx")
        self.assertIs(wrapper.wrapped, model)

        with self.assertRaises(AttributeError):
            _ = wrapper.does_not_exist

    def test_stop_exits_watcher_thread(self, _trim: MagicMock) -> None:
        wrapper = IdleUnloadingModel(
            _FakeEmbedding(), idle_timeout=60, check_interval=0.05
        )
        wrapper.stop(2.0)

        self.assertFalse(wrapper._thread.is_alive())

    def test_rejects_invalid_timeouts(self, _trim: MagicMock) -> None:
        with self.assertRaises(ValueError):
            IdleUnloadingModel(_FakeEmbedding(), idle_timeout=0)

        with self.assertRaises(ValueError):
            IdleUnloadingModel(_FakeEmbedding(), idle_timeout=1, check_interval=0)

        with self.assertRaises(ValueError):
            IdleUnloadingModel(_FakeEmbedding(), idle_timeout=1, unload_attrs=())

    def test_check_interval_capped_by_idle_timeout(self, _trim: MagicMock) -> None:
        wrapper = IdleUnloadingModel(
            _FakeEmbedding(), idle_timeout=0.5, check_interval=30
        )
        self.addCleanup(wrapper.stop, 2.0)

        self.assertEqual(wrapper._check_interval, 0.5)

    def test_watcher_sleeps_while_unloaded(self, _trim: MagicMock) -> None:
        model = _FakeEmbedding()

        with patch.object(
            IdleUnloadingModel, "_maybe_unload", return_value=False
        ) as maybe_unload:
            wrapper = self._make(model, idle_timeout=0.02)
            time.sleep(0.2)
            # never loaded, so the watcher has not polled once
            maybe_unload.assert_not_called()

            wrapper(["wake"])
            self.assertTrue(_wait_for(lambda: maybe_unload.called))

    def test_stop_exits_watcher_after_unload(self, _trim: MagicMock) -> None:
        model = _FakeEmbedding()
        wrapper = IdleUnloadingModel(model, idle_timeout=0.05, check_interval=0.01)
        wrapper(["hello"])
        self.assertTrue(_wait_for(lambda: not wrapper.is_loaded))

        # the watcher now waits for a call, stop must still wake it
        wrapper.stop(2.0)
        self.assertFalse(wrapper._thread.is_alive())

    def test_custom_unload_attrs_and_kwargs(self, _trim: MagicMock) -> None:
        model = MagicMock()
        model.text_runner = object()
        model.runner = object()
        model.return_value = ["vector"]
        wrapper = IdleUnloadingModel(
            model, idle_timeout=60, check_interval=0.05, unload_attrs=("text_runner",)
        )
        self.addCleanup(wrapper.stop, 2.0)

        self.assertEqual(wrapper(["q"], embedding_type="text"), ["vector"])
        model.assert_called_once_with(["q"], embedding_type="text")

        runner = model.runner
        self.assertTrue(wrapper.unload_now())
        self.assertIsNone(model.text_runner)
        # attributes outside unload_attrs are left alone
        self.assertIs(model.runner, runner)


class TestSemanticSearchIdleUnloadConfig(unittest.TestCase):
    def test_default_is_disabled(self) -> None:
        self.assertEqual(SemanticSearchConfig().text_model_idle_unload, 0)

    def test_accepts_positive_value(self) -> None:
        config = SemanticSearchConfig(text_model_idle_unload=600)
        self.assertEqual(config.text_model_idle_unload, 600)

    def test_rejects_negative_value(self) -> None:
        with self.assertRaises(ValidationError):
            SemanticSearchConfig(text_model_idle_unload=-1)


@patch("frigate.embeddings.onnx.jina_v1_embedding.ModelDownloader")
@patch("frigate.embeddings.onnx.jina_v1_embedding.os.path.exists", return_value=True)
class TestJinaV1TextEmbeddingEager(unittest.TestCase):
    def test_lazy_init_skips_model_load(
        self, _exists: MagicMock, downloader: MagicMock
    ) -> None:
        with patch.object(JinaV1TextEmbedding, "_load_model_and_utils") as load:
            model = JinaV1TextEmbedding("small", MagicMock(), eager=False)

        load.assert_not_called()
        self.assertIsNone(model.runner)
        # Model files are still reported as downloaded.
        downloader.mark_files_state.assert_called_once()

    def test_default_init_loads_model(
        self, _exists: MagicMock, _downloader: MagicMock
    ) -> None:
        with patch.object(JinaV1TextEmbedding, "_load_model_and_utils") as load:
            JinaV1TextEmbedding("small", MagicMock())

        load.assert_called_once()


class TestLoadCachedTokenizer(unittest.TestCase):
    def test_prefers_local_files(self) -> None:
        with patch.object(jina_v1_embedding, "AutoTokenizer") as auto:
            auto.from_pretrained.return_value = "tok"

            self.assertEqual(load_cached_tokenizer("org/model", "/cache"), "tok")

        auto.from_pretrained.assert_called_once()
        self.assertTrue(auto.from_pretrained.call_args.kwargs["local_files_only"])

    def test_falls_back_to_hub_when_not_cached(self) -> None:
        with patch.object(jina_v1_embedding, "AutoTokenizer") as auto:
            auto.from_pretrained.side_effect = [OSError("not cached"), "tok"]

            self.assertEqual(load_cached_tokenizer("org/model", "/cache"), "tok")

        second = auto.from_pretrained.call_args_list[1]
        self.assertNotIn("local_files_only", second.kwargs)

    def test_reload_keeps_tokenizer(self) -> None:
        with (
            patch.object(jina_v1_embedding, "ModelDownloader"),
            patch.object(jina_v1_embedding.os.path, "exists", return_value=True),
            patch.object(
                jina_v1_embedding, "load_cached_tokenizer", return_value="tok"
            ) as load_tokenizer,
            patch.object(jina_v1_embedding, "get_optimized_runner"),
        ):
            model = JinaV1TextEmbedding("small", MagicMock(), eager=False)
            model._load_model_and_utils()
            model.runner = None
            model._load_model_and_utils()

        load_tokenizer.assert_called_once()
        self.assertEqual(model.tokenizer, "tok")


class _SplitRunner:
    """Fake split model runner returning named outputs."""

    def __init__(self, output_name: str, outputs: list[np.ndarray]) -> None:
        self.output_name = output_name
        self.outputs = outputs
        self.inputs: list[dict[str, np.ndarray]] = []

    def get_output_names(self) -> list[str]:
        return ["last_hidden_state", self.output_name]

    def run(self, inputs: dict[str, np.ndarray]) -> list[np.ndarray]:
        self.inputs.append(inputs)
        return self.outputs


def _cosine(a: np.ndarray, b: np.ndarray) -> float:
    return float(np.dot(a, b) / (np.linalg.norm(a) * np.linalg.norm(b)))


class TestSplitJinaV2(unittest.TestCase):
    """Split text_fp16.onnx and vision_fp16.onnx handling of jina-clip-v2."""

    def _make(
        self,
        files: set[str],
        runners: dict[str, Any] | None = None,
        load_errors: set[str] | None = None,
        model_size: str = "large",
    ) -> tuple[JinaV2Embedding, MagicMock]:
        runners = runners or {}
        load_errors = load_errors or set()

        def exists(path: str) -> bool:
            return os.path.basename(path) in files

        def load_runner(path: str, *_args: Any, **_kwargs: Any) -> Any:
            name = os.path.basename(path)

            if name in load_errors:
                raise RuntimeError(f"cannot load {name}")

            return runners.get(name, MagicMock(name=name))

        patches = [
            patch.object(jina_v2_embedding.os.path, "exists", side_effect=exists),
            patch.object(jina_v2_embedding, "ModelDownloader"),
            patch.object(
                jina_v2_embedding,
                "get_optimized_runner",
                side_effect=load_runner,
            ),
            patch.object(
                jina_v2_embedding,
                "load_cached_tokenizer",
                return_value=lambda texts, return_tensors: {
                    "input_ids": np.array([[1, 2, 3]], dtype=np.int64)
                },
            ),
        ]
        mocks = [p.start() for p in patches]

        for p in patches:
            self.addCleanup(p.stop)

        model = JinaV2Embedding(model_size, MagicMock(), device="CPU")
        return model, mocks[2]

    def test_skips_monolithic_download_with_both_split_files(self) -> None:
        files = {"text_fp16.onnx", "vision_fp16.onnx", "preprocessor_config.json"}
        model, load_runner = self._make(files | {"tokenizer"})

        self.assertNotIn("model_fp16.onnx", model.download_urls)
        self.assertIsNone(model.downloader)
        self.assertTrue(model.uses_split_models)
        loaded = {os.path.basename(c.args[0]) for c in load_runner.call_args_list}
        self.assertEqual(loaded, {"text_fp16.onnx", "vision_fp16.onnx"})
        self.assertIs(model.runner, model.vision_runner)

    def test_half_split_warns_and_uses_monolithic(self) -> None:
        files = {"text_fp16.onnx", "model_fp16.onnx", "preprocessor_config.json"}

        with self.assertLogs(jina_v2_embedding.logger, "WARNING") as logs:
            model, _ = self._make(files | {"tokenizer"})

        self.assertIn("Only one of", logs.output[0])
        self.assertIn("model_fp16.onnx", model.download_urls)
        self.assertFalse(model.uses_split_models)
        self.assertIsNone(model.text_runner)

    def test_small_model_ignores_split_files(self) -> None:
        files = {
            "text_fp16.onnx",
            "vision_fp16.onnx",
            "model_quantized.onnx",
            "preprocessor_config.json",
            "tokenizer",
        }
        model, _ = self._make(files, model_size="small")

        self.assertIn("model_quantized.onnx", model.download_urls)
        self.assertFalse(model.uses_split_models)

    def test_split_load_failure_falls_back_to_monolithic(self) -> None:
        files = {
            "text_fp16.onnx",
            "vision_fp16.onnx",
            "model_fp16.onnx",
            "preprocessor_config.json",
            "tokenizer",
        }

        with self.assertLogs(jina_v2_embedding.logger, "WARNING") as logs:
            model, load_runner = self._make(files, load_errors={"vision_fp16.onnx"})

        self.assertTrue(any("falling back" in line for line in logs.output))
        self.assertFalse(model.uses_split_models)
        self.assertEqual(
            os.path.basename(load_runner.call_args.args[0]), "model_fp16.onnx"
        )
        self.assertIsNotNone(model.runner)

    def test_split_load_failure_without_monolithic_raises(self) -> None:
        files = {
            "text_fp16.onnx",
            "vision_fp16.onnx",
            "preprocessor_config.json",
            "tokenizer",
        }

        with (
            self.assertRaises(RuntimeError),
            self.assertLogs(jina_v2_embedding.logger, "ERROR"),
        ):
            self._make(files, load_errors={"text_fp16.onnx"})

    def test_split_outputs_selected_by_name_as_float32(self) -> None:
        rng = np.random.default_rng(0)
        text = rng.normal(size=(1, 1024))
        image = rng.normal(size=(1, 1024))
        text_runner = _SplitRunner(
            "text_embeds", [np.zeros((1, 3, 1024), dtype=np.float32), text]
        )
        vision_runner = _SplitRunner(
            "image_embeds", [np.zeros((1, 5, 1024), dtype=np.float32), image]
        )
        files = {
            "text_fp16.onnx",
            "vision_fp16.onnx",
            "preprocessor_config.json",
            "tokenizer",
        }
        model, _ = self._make(
            files,
            runners={
                "text_fp16.onnx": text_runner,
                "vision_fp16.onnx": vision_runner,
            },
        )

        text_out = model(["a person"], embedding_type="text")
        image_out = model([Image.new("RGB", (32, 32))], embedding_type="vision")

        self.assertEqual(text_out[0].shape, (768,))
        self.assertEqual(text_out[0].dtype, np.float32)
        self.assertEqual(image_out[0].dtype, np.float32)
        self.assertEqual(set(text_runner.inputs[0]), {"input_ids"})
        self.assertEqual(set(vision_runner.inputs[0]), {"pixel_values"})
        # the split output matches the truncated monolithic text embedding
        self.assertAlmostEqual(
            _cosine(text_out[0], text[0, :768].astype(np.float32)), 1.0, places=6
        )
        self.assertAlmostEqual(
            _cosine(image_out[0], image[0, :768].astype(np.float32)), 1.0, places=6
        )

    def test_split_output_must_be_2d(self) -> None:
        runner = _SplitRunner("text_embeds", [np.zeros((1, 2, 3, 4))] * 2)

        with self.assertRaises(ValueError):
            JinaV2Embedding._select_split_output(runner, runner.outputs, "text_embeds")

    def test_split_output_without_names_uses_first(self) -> None:
        runner = SimpleNamespace()
        out = JinaV2Embedding._select_split_output(
            runner, [np.ones((2, 4), dtype=np.float64)], "text_embeds"
        )

        self.assertEqual(out.dtype, np.float32)
        self.assertEqual(out.shape, (2, 4))

    @patch("frigate.embeddings.lazy.trim_heap", return_value=False)
    def test_idle_unload_releases_only_text_runner(self, _trim: MagicMock) -> None:
        files = {
            "text_fp16.onnx",
            "vision_fp16.onnx",
            "preprocessor_config.json",
            "tokenizer",
        }
        model, load_runner = self._make(files)
        wrapper = IdleUnloadingModel(
            model, idle_timeout=60, check_interval=0.05, unload_attrs=("text_runner",)
        )
        self.addCleanup(wrapper.stop, 2.0)
        vision_runner = model.vision_runner

        self.assertTrue(wrapper.unload_now())
        self.assertIsNone(model.text_runner)
        self.assertIs(model.vision_runner, vision_runner)

        # a vision call must not reload the text half
        model.vision_runner.run.return_value = [np.ones((1, 1024))]
        model([Image.new("RGB", (8, 8))], embedding_type="vision")
        self.assertIsNone(model.text_runner)

        load_runner.reset_mock()
        model.runner = vision_runner
        with patch.object(
            model, "_load_runner", wraps=model._load_runner
        ) as load_split:
            text_runner = MagicMock()
            text_runner.run.return_value = [np.ones((1, 1024))]
            load_split.side_effect = lambda name: text_runner
            wrapper(["query"], embedding_type="text")

        load_split.assert_called_once_with("text_fp16.onnx")
        self.assertIs(model.text_runner, text_runner)


class TestEmbeddingsJinaV2Definitions(unittest.TestCase):
    def _embeddings(self, model_size: str) -> Embeddings:
        emb = Embeddings.__new__(Embeddings)
        emb.config = MagicMock()
        emb.config.semantic_search.model = SemanticSearchModelEnum.jinav2
        emb.config.semantic_search.model_size = model_size
        return emb

    def test_lists_split_files_when_present(self) -> None:
        with patch.object(
            embeddings_module, "uses_split_models", return_value=True
        ) as split:
            models = self._embeddings("large").get_model_definitions()

        split.assert_called_once()
        self.assertIn("jinaai/jina-clip-v2-text_fp16.onnx", models)
        self.assertIn("jinaai/jina-clip-v2-vision_fp16.onnx", models)
        self.assertNotIn("jinaai/jina-clip-v2-model_fp16.onnx", models)

    def test_lists_monolithic_file_otherwise(self) -> None:
        with patch.object(embeddings_module, "uses_split_models", return_value=False):
            models = self._embeddings("large").get_model_definitions()

        self.assertIn("jinaai/jina-clip-v2-model_fp16.onnx", models)
        self.assertNotIn("jinaai/jina-clip-v2-text_fp16.onnx", models)

    def test_stop_stops_idle_watchers(self) -> None:
        emb = self._embeddings("large")
        idle = MagicMock()
        emb._idle_models = [idle]

        emb.stop()

        idle.stop.assert_called_once()


class TestManagerFork(unittest.TestCase):
    def test_entry_point_is_light_before_the_manager_is_forked(self) -> None:
        # the manager is a fork of the process that has only run the imports at
        # the top of __main__, whatever they load is kept twice
        code = (
            "import sys, importlib.util;"
            "spec = importlib.util.find_spec('frigate.__main__');"
            "module = importlib.util.module_from_spec(spec);"
            "spec.loader.exec_module(module);"
            "print([m for m in ('numpy', 'cv2', 'pydantic', 'frigate.app')"
            " if m in sys.modules])"
        )
        result = subprocess.run(
            [sys.executable, "-c", code], capture_output=True, text=True, check=True
        )
        self.assertEqual(result.stdout.strip(), "[]")


class TestAvailableMemory(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)

        for target in (
            patch.object(memory, "CGROUP_PATH", self.root),
            patch.object(
                memory.psutil,
                "virtual_memory",
                return_value=SimpleNamespace(available=5000),
            ),
        ):
            target.start()
            self.addCleanup(target.stop)

    def _cgroup(self, limit: str, current: int = 0, cache: int = 0) -> None:
        (self.root / "memory.max").write_text(f"{limit}\n")
        (self.root / "memory.current").write_text(f"{current}\n")
        (self.root / "memory.stat").write_text(
            f"anon 1\ninactive_file {cache}\nactive_file 10\n"
        )

    def test_container_with_less_than_the_host(self) -> None:
        self._cgroup("4000", current=3000, cache=490)
        self.assertEqual(memory.available_memory(), 1500)

    def test_host_with_less_than_the_container(self) -> None:
        self._cgroup("9000", current=1000)
        self.assertEqual(memory.available_memory(), 5000)

    def test_container_over_its_limit(self) -> None:
        self._cgroup("1000", current=3000)
        self.assertEqual(memory.available_memory(), 0)

    def test_no_container_limit(self) -> None:
        self._cgroup("max", current=3000)
        self.assertEqual(memory.available_memory(), 5000)

    def test_cgroup_v1(self) -> None:
        (self.root / "memory").mkdir()
        for name, text in (
            ("limit_in_bytes", "4000"),
            ("usage_in_bytes", "3000"),
            ("stat", "cache 9\ninactive_file 100\nactive_file 20"),
        ):
            (self.root / "memory" / f"memory.{name}").write_text(f"{text}\n")

        self.assertEqual(memory.available_memory(), 1120)

    def test_unreadable_statistics(self) -> None:
        self._cgroup("4000", current=3000)

        for text in ("anon 1\n", "inactive_file 1 2\n", "inactive_file x\n"):
            with self.subTest(text=text):
                (self.root / "memory.stat").write_text(text)
                self.assertEqual(memory.available_memory(), 5000)

    def test_no_cgroup(self) -> None:
        self.assertEqual(memory.available_memory(), 5000)


class TestHeapTrimmer(unittest.TestCase):
    def test_trims_until_stopped(self) -> None:
        stop_event = threading.Event()
        calls: list[int] = []

        def trim() -> bool:
            calls.append(1)
            if len(calls) == 3:
                stop_event.set()
            return True

        with patch.object(memory, "trim_heap", side_effect=trim):
            trimmer = memory.HeapTrimmer(stop_event, interval=0.001)
            trimmer.start()
            trimmer.join(timeout=5)

        self.assertFalse(trimmer.is_alive())
        self.assertEqual(len(calls), 3)

    def test_does_not_trim_after_stop(self) -> None:
        stop_event = threading.Event()
        stop_event.set()

        with patch.object(memory, "trim_heap") as trim:
            memory.HeapTrimmer(stop_event, interval=60).run()

        trim.assert_not_called()


if __name__ == "__main__":
    unittest.main()
