"""Helpers for returning freed heap memory to the operating system."""

import ctypes
import ctypes.util
import logging
from functools import lru_cache
from typing import Any

logger = logging.getLogger(__name__)


@lru_cache(maxsize=1)
def _load_malloc_trim() -> Any | None:
    """Resolve glibc malloc_trim once, or None when it is unavailable."""
    libc_name = ctypes.util.find_library("c")

    try:
        libc = ctypes.CDLL(libc_name)
    except OSError:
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
