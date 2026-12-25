"""Helpers for returning freed heap memory to the operating system."""

import ctypes
import logging
import sys
import threading
from functools import lru_cache
from multiprocessing.synchronize import Event as MpEvent
from pathlib import Path
from typing import Any

import psutil

logger = logging.getLogger(__name__)

TRIM_INTERVAL_SECONDS = 300
CGROUP_PATH = Path("/sys/fs/cgroup")


@lru_cache(maxsize=1)
def _load_malloc_trim() -> Any | None:
    """Resolve glibc malloc_trim once, or None when it is unavailable."""
    # malloc_trim is a glibc extension, so other platforms never have it
    if sys.platform != "linux":
        return None

    # load libc by its soname instead of ctypes.util.find_library("c"), which
    # spawns ldconfig or gcc subprocesses to search for it
    try:
        libc = ctypes.CDLL("libc.so.6")
    except OSError:
        try:
            # musl and other libcs: search the symbols already in the process
            libc = ctypes.CDLL(None)
        except (OSError, TypeError):
            return None

    # musl and macOS libc do not export malloc_trim, so the lookup fails there.
    malloc_trim = getattr(libc, "malloc_trim", None)

    if malloc_trim is None:
        return None

    malloc_trim.argtypes = [ctypes.c_size_t]
    malloc_trim.restype = ctypes.c_int
    return malloc_trim


def trim_heap() -> bool:
    """Ask glibc to release free heap pages back to the operating system.

    This is a best-effort operation. On platforms without glibc (macOS, musl,
    Windows) it does nothing.

    Returns:
        True if malloc_trim released memory, False otherwise or when the
        function is unavailable.
    """
    malloc_trim = _load_malloc_trim()

    if malloc_trim is None:
        return False

    try:
        released = malloc_trim(0)
    except OSError:
        logger.debug("malloc_trim call failed", exc_info=True)
        return False

    return bool(released)


def _container_available_memory() -> int | None:
    """Return the bytes left below the memory limit of the container.

    File cache counts as available, the kernel drops it before the limit is hit.
    Returns None without a limit or without cgroup v2.
    """
    try:
        limit = (CGROUP_PATH / "memory.max").read_text().strip()

        if limit == "max":
            return None

        used = int((CGROUP_PATH / "memory.current").read_text())
        stat = dict(
            line.split()
            for line in (CGROUP_PATH / "memory.stat").read_text().splitlines()
        )
        cache = int(stat["active_file"]) + int(stat["inactive_file"])
        return max(int(limit) - used + cache, 0)
    except (OSError, ValueError, KeyError):
        return None


def available_memory() -> int:
    """Return the bytes that can be used before the host or container runs out."""
    host = int(psutil.virtual_memory().available)
    container = _container_available_memory()
    return host if container is None else min(host, container)


class HeapTrimmer(threading.Thread):
    """Regularly return the freed heap of this process to the operating system.

    Database connections and API responses free a lot of small blocks, which
    glibc keeps for the process long after the requests are done.
    """

    def __init__(
        self,
        stop_event: MpEvent | threading.Event,
        interval: float = TRIM_INTERVAL_SECONDS,
    ) -> None:
        super().__init__(name="heap_trimmer", daemon=True)
        self.stop_event = stop_event
        self.interval = interval

    def run(self) -> None:
        while not self.stop_event.wait(self.interval):
            trim_heap()
