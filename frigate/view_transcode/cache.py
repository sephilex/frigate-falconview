"""Disk cache of transcoded recording segments.

Everything here touches the clips disk, so it must only be called from worker
threads. A failing disk raises OSError to the transcode request and nothing
else: the cache is not part of startup, recording or detection.
"""

import hashlib
import logging
import os
import threading
import uuid
from collections.abc import Iterator
from contextlib import contextmanager

logger = logging.getLogger(__name__)

SEGMENT_SUFFIX = ".ts"
TEMP_SUFFIX = ".tmp"


class SegmentCache:
    """Cached segments with least recently used eviction.

    The modification time of a file is its last use. Pinned files are being
    served and are never evicted.
    """

    def __init__(self, directory: str) -> None:
        self.directory = directory
        self._lock = threading.Lock()
        self._pins: dict[str, int] = {}

    def path_for(self, key: tuple[object, ...]) -> str:
        """Return the file of a cache key.

        The name is a digest, so no part of a request ends up in a path.
        """
        digest = hashlib.sha256(repr(key).encode()).hexdigest()
        return os.path.join(self.directory, f"{digest}{SEGMENT_SUFFIX}")

    def temp_path(self, path: str) -> str:
        """Create the cache directory and return a new file to write into."""
        os.makedirs(self.directory, exist_ok=True)
        return f"{path}.{uuid.uuid4().hex}{TEMP_SUFFIX}"

    @contextmanager
    def pinned(self, path: str) -> Iterator[None]:
        """Keep a file from being evicted while it is in use."""
        with self._lock:
            self._pins[path] = self._pins.get(path, 0) + 1

        try:
            yield
        finally:
            with self._lock:
                self._pins[path] -= 1

                if not self._pins[path]:
                    del self._pins[path]

    def touch(self, path: str) -> bool:
        """Mark a file as just used. Returns False if it is not cached."""
        try:
            os.utime(path)
        except FileNotFoundError:
            return False
        except OSError:
            # a read only disk still serves what it holds
            return os.path.isfile(path)

        return True

    def evict(self, max_bytes: int) -> None:
        """Delete the least recently used files until the cache fits."""
        with self._lock:
            entries: list[tuple[float, int, str]] = []
            total = 0

            try:
                with os.scandir(self.directory) as scan:
                    for entry in scan:
                        if not entry.name.endswith(SEGMENT_SUFFIX):
                            continue

                        stat = entry.stat()
                        entries.append((stat.st_mtime, stat.st_size, entry.path))
                        total += stat.st_size
            except FileNotFoundError:
                return

            for _, size, path in sorted(entries):
                if total <= max_bytes:
                    break

                if path in self._pins:
                    continue

                try:
                    os.remove(path)
                except FileNotFoundError:
                    pass

                total -= size

    def remove_temp_files(self) -> None:
        """Delete files left behind by a process that stopped mid transcode."""
        try:
            with os.scandir(self.directory) as scan:
                for entry in scan:
                    if entry.name.endswith(TEMP_SUFFIX):
                        os.remove(entry.path)
        except FileNotFoundError:
            pass
        except OSError as err:
            logger.warning("Unable to clean up the transcode cache: %s", err)
