"""Tests for heap trimming and idle unloading of embedding models."""

import threading
import time
import unittest
from typing import Any
from unittest.mock import MagicMock, patch

import numpy as np
from pydantic import ValidationError

from frigate.config.classification import SemanticSearchConfig
from frigate.embeddings.lazy import IdleUnloadingModel
from frigate.embeddings.onnx.base_embedding import BaseEmbedding
from frigate.embeddings.onnx.jina_v1_embedding import JinaV1TextEmbedding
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

    def test_real_platform_does_not_raise(self) -> None:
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
        self.assertIsNone(model.tokenizer)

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


if __name__ == "__main__":
    unittest.main()
