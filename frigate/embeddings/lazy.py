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
# BaseEmbedding._load_model_and_utils() on the next call. The first one is the
# runner that tells whether the model is loaded. The tokenizer is small and
# stays loaded, since reloading it can stall on HuggingFace Hub network checks.
_UNLOADABLE_ATTRS = ("runner", "feature_extractor")


class IdleUnloadingModel:
    """Wrap an embedding model and release it after a period of inactivity.

    The wrapped model is loaded lazily on the first call (via the model's own
    ``_load_model_and_utils``) and unloaded by a background thread once it has
    been idle for ``idle_timeout`` seconds. Attribute access is proxied to the
    wrapped model so the wrapper is a drop-in replacement. The watcher sleeps
    without waking up while the model is unloaded.
    """

    def __init__(
        self,
        model: BaseEmbedding,
        idle_timeout: float,
        check_interval: float = 30.0,
        unload_attrs: tuple[str, ...] = _UNLOADABLE_ATTRS,
    ) -> None:
        """Create the wrapper and start the idle watcher thread.

        Args:
            model: The embedding model to wrap
            idle_timeout: Seconds of inactivity after which the model is unloaded
            check_interval: Seconds between idle checks, capped at idle_timeout
            unload_attrs: Model attributes released on unload, the first one is
                the runner that tells whether the model is loaded
        """
        if idle_timeout <= 0:
            raise ValueError("idle_timeout must be greater than 0")

        if check_interval <= 0:
            raise ValueError("check_interval must be greater than 0")

        if not unload_attrs:
            raise ValueError("unload_attrs must not be empty")

        self._model = model
        self._idle_timeout = float(idle_timeout)
        # checking less often than the timeout would keep the model loaded
        # for up to twice as long as configured
        self._check_interval = min(float(check_interval), self._idle_timeout)
        self._unload_attrs = tuple(unload_attrs)
        self._lock = threading.Lock()
        self._last_used = time.monotonic()
        self._stop_event = threading.Event()
        # set after every call and on stop, wakes the watcher while unloaded
        self._wake_event = threading.Event()
        self._thread = threading.Thread(
            target=self._watch_idle,
            name=f"idle_unload:{getattr(model, 'model_name', 'model')}",
            daemon=True,
        )
        self._thread.start()

    def __call__(self, inputs: Any, **kwargs: Any) -> list[Any]:
        """Run inference on the wrapped model, loading it first if needed."""
        with self._lock:
            try:
                return self._model(inputs, **kwargs)  # type: ignore[call-arg]
            finally:
                self._last_used = time.monotonic()
                self._wake_event.set()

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
        return getattr(self._model, self._unload_attrs[0], None) is not None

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
        self._wake_event.set()

        if self._thread.is_alive() and self._thread is not threading.current_thread():
            self._thread.join(timeout)

    def _watch_idle(self) -> None:
        while not self._stop_event.is_set():
            if not self.is_loaded:
                # nothing to unload, sleep until the next call or stop
                self._wake_event.wait()
                self._wake_event.clear()
                continue

            if self._stop_event.wait(self._check_interval):
                break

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

        for attr in self._unload_attrs:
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
