"""In-memory tracking of config changes that wait for a Frigate restart."""

import hashlib
import logging
import os
import threading
import time
import uuid
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any

from frigate.util.config import find_config_file

logger = logging.getLogger(__name__)

# a pathological request could carry thousands of keys, the list only feeds a
# banner so the oldest entries are dropped past this size
MAX_PENDING_CHANGES = 512
# config paths are short, anything longer is cut so a key can't bloat memory
MAX_KEY_LENGTH = 256


@dataclass(frozen=True)
class _FileStat:
    mtime_ns: int
    size: int


def _stat_file(path: str) -> _FileStat | None:
    try:
        stat = os.stat(path)
    except OSError:
        return None

    return _FileStat(mtime_ns=stat.st_mtime_ns, size=stat.st_size)


def _normalize(data: bytes) -> bytes:
    # the API reads and writes the config in text mode, which folds line
    # endings, so they are folded here too before hashing
    return data.replace(b"\r\n", b"\n").replace(b"\r", b"\n")


def _hash_bytes(data: bytes) -> str:
    return hashlib.sha256(_normalize(data)).hexdigest()


def _hash_file(path: str) -> str | None:
    try:
        with open(path, "rb") as f:
            data = f.read()
    except OSError:
        return None

    return _hash_bytes(data)


def _hash_text(text: str) -> str:
    return _hash_bytes(text.encode("utf-8", errors="surrogateescape"))


def default_restart_state() -> dict[str, Any]:
    """Return the restart state reported when no tracker is running.

    Returns:
        A snapshot shaped like RestartStateTracker.snapshot with empty values
    """
    return {
        "boot_id": None,
        "started_at": None,
        "restart_required": False,
        "pending_changes": [],
        "external_config_modified": False,
    }


class RestartStateTracker:
    """Track config changes saved since startup that only apply after a restart.

    The state lives in the main process memory only, so a restart clears it
    by building a new tracker with a new boot id. Only config key paths are
    stored, never config values, so credentials can't leak through it.

    The config file fingerprint taken at startup is compared on every
    snapshot to detect edits made outside the API, such as a text editor.
    """

    def __init__(
        self,
        config_file: str | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        """Record the boot identity and the startup config file fingerprint.

        Args:
            config_file: Config file to watch, defaults to find_config_file()
            clock: Wall clock returning a UTC timestamp, replaceable in tests
        """
        self._clock = clock
        self._lock = threading.Lock()
        self.boot_id = str(uuid.uuid4())
        self.started_at = float(clock())
        self.config_file = config_file or find_config_file()
        self._pending: dict[str, dict[str, Any]] = {}
        # set when a UI write finds the file already changed outside the API,
        # the write then folds that edit into the new baseline, but the
        # running config still doesn't hold it
        self._external_before_write = False
        self._known_stat = _stat_file(self.config_file)
        self._known_hash = (
            _hash_file(self.config_file) if self._known_stat is not None else None
        )
        # cache of the last stat and hash seen, so an unchanged file is
        # never hashed again
        self._seen_stat = self._known_stat
        self._seen_hash = self._known_hash

    def record_pending(
        self, keys: Iterable[str], updated_by: str | None, source: str
    ) -> None:
        """Remember config keys that were saved but wait for a restart.

        A key saved again replaces its earlier entry.

        Args:
            keys: Dotted config key paths, never their values
            updated_by: Name of the user who saved the change, if known
            source: API action that saved the change
        """
        now = float(self._clock())

        with self._lock:
            for raw_key in keys:
                key = str(raw_key)[:MAX_KEY_LENGTH]

                if not key:
                    continue

                # re-inserting moves the key to the end, keeping the dict
                # ordered from the oldest to the newest change
                self._pending.pop(key, None)
                self._pending[key] = {
                    "key": key,
                    "source": source,
                    "updated_at": now,
                    "updated_by": updated_by,
                }

            while len(self._pending) > MAX_PENDING_CHANGES:
                self._pending.pop(next(iter(self._pending)))

    def update_known_config_fingerprint(
        self, previous_raw_config: str | None = None
    ) -> None:
        """Take the config file as written by the API as the new baseline.

        Args:
            previous_raw_config: File content the API read right before its
                write. When it differs from the baseline the file had been
                edited outside the API, which still needs a restart.
        """
        with self._lock:
            if (
                previous_raw_config is not None
                and self._known_hash is not None
                and _hash_text(previous_raw_config) != self._known_hash
            ):
                logger.info("Config file was changed outside the API before a UI save")
                self._external_before_write = True

            self._known_stat = _stat_file(self.config_file)
            self._known_hash = (
                _hash_file(self.config_file) if self._known_stat is not None else None
            )
            self._seen_stat = self._known_stat
            self._seen_hash = self._known_hash

    def _current_hash_locked(self) -> str | None:
        stat = _stat_file(self.config_file)

        if stat is None:
            self._seen_stat = None
            self._seen_hash = None
            return None

        if stat != self._seen_stat or self._seen_hash is None:
            self._seen_stat = stat
            self._seen_hash = _hash_file(self.config_file)

        return self._seen_hash

    def _external_modified_locked(self) -> bool:
        if self._external_before_write:
            return True

        current_hash = self._current_hash_locked()

        if self._known_stat is None:
            # no file at startup, any file showing up later is an edit
            return current_hash is not None

        return current_hash != self._known_hash

    def snapshot(self) -> dict[str, Any]:
        """Return the restart state for the API.

        Returns:
            boot_id, started_at, restart_required, pending_changes and
            external_config_modified
        """
        with self._lock:
            pending = [dict(entry) for entry in self._pending.values()]
            external = self._external_modified_locked()

        return {
            "boot_id": self.boot_id,
            "started_at": self.started_at,
            "restart_required": bool(pending) or external,
            "pending_changes": pending,
            "external_config_modified": external,
        }
