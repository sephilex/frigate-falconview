"""Idle unloading wrapper for ONNX embedding models."""

import gc
import logging
import threading
import time
from typing import Any

from frigate.embeddings.onnx.base_embedding import BaseEmbedding
from frigate.util.memory import trim_heap

logger = logging.getLogger(__name__)

# Attributes that hold large model resources and are rebuilt by
# BaseEmbedding._load_model_and_utils() on the next call.
_UNLOADABLE_ATTRS = ("runner", "tokenizer", "feature_extractor")


class IdleUnloadingModel:
    """Wrap an embedding model and release it after a period of inactivity.

    The wrapped model is loaded lazily on the first call (via the model's own
    ``_load_model_and_utils``) and unloaded by a background thread once it has
    been idle for ``idle_timeout`` seconds. Attribute access is proxied to the
    wrapped model so the wrapper is a drop-in replacement.
    """

    def __init__(
        self,
        model: BaseEmbedding,
        idle_timeout: float,
        check_interval: float = 30.0,
    ) -> None:
        """Create the wrapper and start the idle watcher thread.

        Args:
            model: The embedding model to wrap
            idle_timeout: Seconds of inactivity after which the model is unloaded
            check_interval: Seconds between idle checks
        """
        if idle_timeout <= 0:
            raise ValueError("idle_timeout must be greater than 0")

        if check_interval <= 0:
            raise ValueError("check_interval must be greater than 0")

        self._model = model
        self._idle_timeout = float(idle_timeout)
        self._check_interval = float(check_interval)
        self._lock = threading.Lock()
        self._last_used = time.monotonic()
        self._stop_event = threading.Event()
        self._thread = threading.Thread(
            target=self._watch_idle,
            name=f"idle_unload:{getattr(model, 'model_name', 'model')}",
            daemon=True,
        )
        self._thread.start()

    def __call__(self, inputs: Any) -> list[Any]:
        """Run inference on the wrapped model, loading it first if needed."""
        with self._lock:
            try:
                return self._model(inputs)
            finally:
                self._last_used = time.monotonic()

    def __getattr__(self, name: str) -> Any:
        # Only reached when normal lookup fails. Guard against recursion while
        # the instance is still being constructed.
        if name == "_model":
            raise AttributeError(name)

        return getattr(self._model, name)

    @property
    def wrapped(self) -> BaseEmbedding:
        """Return the wrapped embedding model."""
        return self._model

    @property
    def is_loaded(self) -> bool:
        """Return True if the wrapped model currently holds an ONNX runner."""
        return getattr(self._model, "runner", None) is not None

    @property
    def last_used(self) -> float:
        """Return the monotonic timestamp of the last inference call."""
        return self._last_used

    def unload_now(self) -> bool:
        """Unload the wrapped model immediately, waiting for running inference.

        Returns:
            True if a loaded model was released, False if it was not loaded.
        """
        with self._lock:
            return self._unload_locked()

    def stop(self, timeout: float | None = None) -> None:
        """Stop the idle watcher thread.

        Args:
            timeout: Maximum seconds to wait for the thread to exit
        """
        self._stop_event.set()

        if self._thread.is_alive() and self._thread is not threading.current_thread():
            self._thread.join(timeout)

    def _watch_idle(self) -> None:
        while not self._stop_event.wait(self._check_interval):
            try:
                self._maybe_unload()
            except Exception:
                # Keep the watcher alive; an unload failure must not stop it.
                logger.exception("Failed to unload idle embedding model")

    def _maybe_unload(self) -> bool:
        if not self._is_idle():
            return False

        # Never block inference: skip this round if a call holds the lock.
        if not self._lock.acquire(blocking=False):
            return False

        try:
            # Re-check under the lock in case a call finished in between.
            if not self._is_idle():
                return False

            return self._unload_locked()
        finally:
            self._lock.release()

    def _is_idle(self) -> bool:
        return (
            self.is_loaded and time.monotonic() - self._last_used >= self._idle_timeout
        )

    def _unload_locked(self) -> bool:
        if not self.is_loaded:
            return False

        idle_seconds = time.monotonic() - self._last_used

        for attr in _UNLOADABLE_ATTRS:
            if getattr(self._model, attr, None) is not None:
                setattr(self._model, attr, None)

        gc.collect()
        trimmed = trim_heap()
        logger.info(
            "Unloaded %s (%s) after %.0f seconds idle, heap trimmed: %s",
            getattr(self._model, "model_name", "model"),
            getattr(self._model, "model_file", "unknown"),
            idle_seconds,
            trimmed,
        )
        return True
