"""Helpers for returning freed heap memory to the operating system."""

import ctypes
import logging
import sys
from functools import lru_cache
from typing import Any

logger = logging.getLogger(__name__)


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
