"""Notify when cameras that should record continuously stop storing recordings."""

import json
import logging
import math
import os
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from multiprocessing.synchronize import Event as MpEvent
from typing import Any

from peewee import fn

from frigate.comms.dispatcher import Dispatcher
from frigate.config import CameraConfig
from frigate.config.holder import ConfigHolder
from frigate.const import REPLAY_CAMERA_PREFIX
from frigate.db.connection import release_pooled_connection
from frigate.models import Recordings
from frigate.util.config import find_config_file

logger = logging.getLogger(__name__)

RECORDING_OUTAGE_TOPIC = "recording_outage"
STATE_FILE_NAME = ".recording_outage_state.json"

CHECK_INTERVAL_SECONDS = 60
# recordings must keep arriving for this long before an outage is over
RECOVERY_SECONDS = 180
# longest gap between two checks with new recordings that still counts as
# recording. Segments can be up to 60 seconds long, so one check may miss them
MAX_PROGRESS_GAP_SECONDS = 150
# cameras due for a reminder this soon join one that is being sent anyway
REMINDER_MERGE_SECONDS = 900
# segments are stored after they end, so look back this far for new ones
CLOCK_FALLBACK_LOOKBACK_SECONDS = 300
MAX_RETRY_SECONDS = 900


@dataclass
class _CameraState:
    """Progress of one watched camera, times are monotonic unless noted."""

    watched_since: float
    last_progress: float
    # wall clock start time of the newest recording at the last check
    checked: bool = False
    latest: float | None = None
    # recordings that start after count_from, only used while the newest
    # recording lies in the future
    count_from: float | None = None
    count: int = 0
    # set while an outage that was reported is ongoing
    outage_since: float | None = None
    outage_start_time: float = 0.0  # wall clock, as it was reported
    last_notified: float = 0.0
    recovering_since: float | None = None


def _is_watched(camera: CameraConfig) -> bool:
    """Return whether a camera should be storing recordings all the time."""
    return (
        camera.enabled
        and camera.record.enabled
        and camera.record.continuous.days > 0
        and camera.record.outage_alert.enabled
    )


class RecordingOutageMonitor(threading.Thread):
    """Watch the recordings table and report cameras without new recordings.

    This must keep working when the recording process or any other part of the
    pipeline is stuck, so it only relies on the database and publishes through
    the dispatcher of the main process without using inter process messages.
    """

    def __init__(
        self,
        config_holder: ConfigHolder,
        dispatcher: Dispatcher,
        stop_event: MpEvent,
        *,
        state_path: str | None = None,
        monotonic: Callable[[], float] = time.monotonic,
        wall_clock: Callable[[], float] = time.time,
    ) -> None:
        super().__init__(name="recording_outage_monitor")
        self.config_holder = config_holder
        self.dispatcher = dispatcher
        self.stop_event = stop_event
        self._state_path = state_path or os.path.join(
            os.path.dirname(find_config_file()), STATE_FILE_NAME
        )
        self._monotonic = monotonic
        self._wall_clock = wall_clock
        self._cameras: dict[str, _CameraState] = {}
        self._loaded = False
        self._save_pending = False
        self._save_failed = False
        # message types that wait one check for more cameras to join
        self._gathering: set[str] = set()
        self._retry_at = -math.inf
        self._retry_delay = CHECK_INTERVAL_SECONDS

    def run(self) -> None:
        """Check until Frigate stops, no error may end this thread."""
        while True:
            try:
                self.check()
            except Exception:
                logger.exception("Failed to check for recording outages")

            if self.stop_event.wait(CHECK_INTERVAL_SECONDS):
                break

        logger.info("Exiting recording outage monitor...")

    def check(self) -> None:
        """Look for new recordings once and send the messages that are due."""
        self._update_watched_cameras()

        if self._cameras:
            self._update_progress()
            self._send_due_messages()

        if self._save_pending:
            self._save_state()

    def _update_watched_cameras(self) -> None:
        # read through the holder every time, saving the config replaces it
        config = self.config_holder.config
        watched = [
            name
            for name, camera in list(config.cameras.items())
            if not name.startswith(REPLAY_CAMERA_PREFIX) and _is_watched(camera)
        ]
        now = self._monotonic()

        for name in set(self._cameras).difference(watched):
            if self._cameras.pop(name).outage_since is not None:
                self._save_pending = True

        for name in watched:
            if name not in self._cameras:
                self._cameras[name] = _CameraState(watched_since=now, last_progress=now)

        if not self._loaded:
            self._loaded = True
            self._restore_state(now)

    def _update_progress(self) -> None:
        progressed: set[str] = set()
        failed: list[str] = []
        error: Exception | None = None

        try:
            for name, state in self._cameras.items():
                if self.stop_event.is_set():
                    return

                try:
                    if self._has_new_recording(name, state):
                        progressed.add(name)
                except Exception as err:
                    # recordings cannot be stored either without the database
                    failed.append(name)
                    error = err
        finally:
            release_pooled_connection(Recordings._meta.database)

        if failed:
            logger.warning(
                "Unable to look for new recordings of %s: %s", ", ".join(failed), error
            )

        now = self._monotonic()

        for name, state in self._cameras.items():
            if now - state.last_progress > MAX_PROGRESS_GAP_SECONDS:
                state.recovering_since = None

            if name in progressed:
                state.last_progress = now

                if state.outage_since is not None and state.recovering_since is None:
                    state.recovering_since = now

    def _has_new_recording(self, name: str, state: _CameraState) -> bool:
        """Return whether a camera stored a recording since the last check."""
        latest = (
            Recordings.select(fn.MAX(Recordings.start_time))
            .where(Recordings.camera == name)
            .scalar()
        )
        wall = self._wall_clock()
        count_from = None
        count = 0
        has_more = False

        if latest is not None and latest > wall:
            # The clock was moved back, so new recordings start before the
            # newest one until the clock catches up. Count them instead.
            if state.count_from is not None:
                has_more = self._count_since(name, state.count_from) > state.count

            count_from = wall - CLOCK_FALLBACK_LOOKBACK_SECONDS
            count = self._count_since(name, count_from)

        # the first result is only what later ones are compared to
        is_newer = (
            state.checked
            and latest is not None
            and (state.latest is None or latest > state.latest)
        )
        state.checked = True
        state.latest = latest
        state.count_from = count_from
        state.count = count
        return is_newer or has_more

    @staticmethod
    def _count_since(name: str, start_time: float) -> int:
        return int(
            Recordings.select(fn.COUNT(Recordings.start_time))
            .where(Recordings.camera == name, Recordings.start_time >= start_time)
            .scalar()
        )

    def _send_due_messages(self) -> None:
        # iterating the config order keeps the camera list stable
        config = self.config_holder.config
        now = self._monotonic()
        recovered: list[str] = []
        stopped: list[str] = []
        overdue: list[str] = []
        reminders: list[str] = []

        for name, state in self._cameras.items():
            camera = config.cameras.get(name)

            if camera is None:
                continue

            alert = camera.record.outage_alert
            threshold = alert.threshold * 60

            if state.outage_since is None:
                if now - state.last_progress >= threshold:
                    stopped.append(name)
            elif state.recovering_since is not None:
                if state.last_progress - state.recovering_since >= RECOVERY_SECONDS:
                    recovered.append(name)
            elif alert.reminder_interval > 0 and now - state.watched_since >= threshold:
                due_in = state.last_notified + alert.reminder_interval * 3600 - now

                if due_in <= 0:
                    overdue.append(name)

                if due_in <= REMINDER_MERGE_SECONDS:
                    reminders.append(name)

        recovered = self._gather("recovery", recovered)
        stopped = self._gather("outage", stopped)

        if now < self._retry_at:
            return

        if recovered and self._send("recovery", recovered, now):
            for name in recovered:
                state = self._cameras[name]
                state.outage_since = None
                state.recovering_since = None

        if stopped:
            for name in stopped:
                state = self._cameras[name]
                state.outage_start_time = self._wall_clock() - (
                    now - state.last_progress
                )

            if self._send("outage", stopped, now):
                for name in stopped:
                    state = self._cameras[name]
                    state.outage_since = state.last_progress
                    state.last_notified = now

        if overdue and self._send("reminder", reminders, now):
            for name in reminders:
                self._cameras[name].last_notified = now

    def _gather(self, message_type: str, names: list[str]) -> list[str]:
        """Hold back a new message for one check so that more cameras can join.

        Cameras that stopped together are noticed up to a check apart.
        """
        if not names:
            self._gathering.discard(message_type)
            return []

        if message_type not in self._gathering:
            self._gathering.add(message_type)
            return []

        return names

    def _send(self, message_type: str, names: list[str], now: float) -> bool:
        """Publish one message, returning whether that worked."""
        if self.stop_event.is_set() or now < self._retry_at:
            return False

        cameras: list[dict[str, Any]] = []

        for name in names:
            state = self._cameras[name]
            since = (
                state.last_progress
                if state.outage_since is None
                else state.outage_since
            )
            end = now

            if message_type == "recovery" and state.recovering_since is not None:
                end = state.recovering_since

            cameras.append(
                {
                    "camera": name,
                    "start_time": state.outage_start_time,
                    "duration": round(end - since),
                }
            )

        try:
            self.dispatcher.publish(
                RECORDING_OUTAGE_TOPIC,
                json.dumps({"type": message_type, "cameras": cameras}),
            )
        except Exception:
            # Some communicators may already have delivered the message, so do
            # not repeat it every minute if another one keeps failing
            logger.exception(
                "Failed to send recording %s message, trying again in %d seconds",
                message_type,
                self._retry_delay,
            )
            self._retry_at = now + self._retry_delay
            self._retry_delay = min(self._retry_delay * 2, MAX_RETRY_SECONDS)
            return False

        self._retry_delay = CHECK_INTERVAL_SECONDS
        self._gathering.discard(message_type)
        self._save_pending = True
        logger.log(
            logging.INFO if message_type == "recovery" else logging.WARNING,
            "Sent recording %s message for %s",
            message_type,
            ", ".join(names),
        )
        return True

    def _restore_state(self, now: float) -> None:
        """Continue the outages that were reported before a restart."""
        try:
            with open(self._state_path, encoding="utf-8") as f:
                data = json.load(f)
        except FileNotFoundError:
            return
        except (OSError, ValueError) as err:
            logger.warning("Ignoring unreadable recording outage state: %s", err)
            return

        saved = data.get("cameras") if isinstance(data, dict) else None

        if not isinstance(saved, dict):
            logger.warning("Ignoring invalid recording outage state")
            return

        wall = self._wall_clock()

        for name, entry in saved.items():
            state = self._cameras.get(name)

            if state is None:
                # no longer watched, drop it from the file
                self._save_pending = True
                continue

            try:
                start_time = float(entry["start_time"])
                last_notified = float(entry["last_notified"])
            except (KeyError, TypeError, ValueError):
                start_time = last_notified = math.nan

            if not (math.isfinite(start_time) and math.isfinite(last_notified)):
                logger.warning("Ignoring invalid recording outage state of %s", name)
                self._save_pending = True
                continue

            # only the wall clock covers the time Frigate was not running
            state.outage_since = now - max(0.0, wall - start_time)
            state.outage_start_time = start_time
            state.last_notified = now - max(0.0, wall - last_notified)

    def _save_state(self) -> None:
        """Write the ongoing outages, or remove the file if there are none."""
        elapsed = self._wall_clock() - self._monotonic()
        cameras = {
            name: {
                "start_time": state.outage_start_time,
                "last_notified": state.last_notified + elapsed,
            }
            for name, state in self._cameras.items()
            if state.outage_since is not None
        }

        try:
            if cameras:
                tmp_path = f"{self._state_path}.tmp"

                with open(tmp_path, "w", encoding="utf-8") as f:
                    json.dump({"cameras": cameras}, f, indent=2, sort_keys=True)

                os.replace(tmp_path, self._state_path)
            elif os.path.lexists(self._state_path):
                os.remove(self._state_path)
        except OSError as err:
            # stays pending, so the next check tries again
            if not self._save_failed:
                logger.error("Failed to save recording outage state: %s", err)

            self._save_failed = True
            return

        self._save_pending = False
        self._save_failed = False
