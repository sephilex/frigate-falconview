"""Handle storage retention and usage."""

import logging
import shutil
import threading
from collections.abc import Iterator
from multiprocessing.synchronize import Event as MpEvent
from pathlib import Path
from typing import Any

from peewee import SQL, fn

from frigate.config import FrigateConfig
from frigate.const import RECORD_DIR, REPLAY_CAMERA_PREFIX
from frigate.db.factory import maintenance_timeout
from frigate.models import Event, Recordings
from frigate.util.file import clear_media_file

logger = logging.getLogger(__name__)
# NULLIF turns zero length segments into NULL, which AVG ignores, instead of
# raising DivisionByZero on PostgreSQL
bandwidth_equation = Recordings.segment_size / fn.NULLIF(
    Recordings.end_time - Recordings.start_time, 0
)

MAX_CALCULATED_BANDWIDTH = 10000  # 10Gb/hr

# below this many hours of space, retained recordings are deleted even if others
# only remain because of a storage error. Cleanup runs every 5 minutes
CRITICAL_STORAGE_HOURS = 0.25

# recordings are scanned in keyset pages so PostgreSQL client cursors never
# buffer the whole table in memory
RECORDINGS_PAGE_SIZE = 5000

# keep each IN (...) statement small enough for PostgreSQL to plan and execute
# well within the maintenance statement timeout
MAX_DELETES = 5000


class StorageMaintainer(threading.Thread):
    """Maintain frigates recording storage."""

    def __init__(self, config: FrigateConfig, stop_event: MpEvent) -> None:
        super().__init__(name="storage_maintainer")
        self.config = config
        self.stop_event = stop_event
        self.camera_storage_stats: dict[str, dict] = {}

    def calculate_camera_bandwidth(self) -> None:
        """Calculate an average MB/hr for each camera."""
        for camera in self.config.cameras.keys():
            # Skip replay cameras
            if camera.startswith(REPLAY_CAMERA_PREFIX):
                continue

            # cameras with < 50 segments should be refreshed to keep size accurate
            # when few segments are available
            if self.camera_storage_stats.get(camera, {}).get("needs_refresh", True):
                sample_count = (
                    Recordings.select(fn.COUNT(SQL("*")))
                    .from_(
                        Recordings.select(SQL("1"))
                        .where(
                            Recordings.camera == camera,
                            Recordings.segment_size > 0,
                        )
                        .limit(50)
                        .alias("segment_sample")
                    )
                    .scalar()
                ) or 0
                self.camera_storage_stats[camera] = {"needs_refresh": sample_count < 50}

                # without any segments there is nothing to average
                if sample_count == 0:
                    bandwidth = 0.0
                else:
                    bandwidth = self._average_bandwidth(camera)

                self.camera_storage_stats[camera]["bandwidth"] = bandwidth
                logger.debug(f"{camera} has a bandwidth of {bandwidth} MiB/hr.")

    def _average_bandwidth(self, camera: str) -> float:
        """Return the MB/hr of the last 100 segments of a camera."""
        # Subquery to get last 100 segments, then average their bandwidth.
        # Use (segment_size + 0) > 0 so SQLite keeps the (camera, start_time DESC)
        # index instead of scanning recordings_camera_segment_size + temp B-tree.
        last_100 = (
            Recordings.select(bandwidth_equation.alias("bw"))
            .where(
                Recordings.camera == camera,
                (Recordings.segment_size + 0) > 0,
            )
            .order_by(Recordings.start_time.desc())
            .limit(100)
            .alias("recent")
        )
        average = Recordings.select(fn.AVG(SQL("bw"))).from_(last_100).scalar()

        # every sampled segment had zero length
        if average is None:
            return 0.0

        bandwidth = round(float(average) * 3600, 2)

        if bandwidth > MAX_CALCULATED_BANDWIDTH:
            logger.warning(
                f"{camera} has a bandwidth of {bandwidth} MB/hr which exceeds the expected maximum. This typically indicates an issue with the cameras recordings."
            )
            bandwidth = MAX_CALCULATED_BANDWIDTH

        return bandwidth

    def calculate_camera_usages(self) -> dict[str, dict]:
        """Calculate the storage usage of each camera."""
        usages: dict[str, dict] = {}

        for camera in self.config.cameras.keys():
            # Skip replay cameras
            if camera.startswith(REPLAY_CAMERA_PREFIX):
                continue

            camera_storage = (
                Recordings.select(fn.SUM(Recordings.segment_size))
                .where(Recordings.camera == camera, Recordings.segment_size != 0)
                .scalar()
            )

            camera_key = (
                getattr(self.config.cameras[camera], "friendly_name", None) or camera
            )
            usages[camera_key] = {
                "usage": camera_storage,
                "bandwidth": self.camera_storage_stats.get(camera, {}).get(
                    "bandwidth", 0
                ),
            }

        return usages

    def check_storage_needs_cleanup(self) -> bool:
        """Return if storage needs cleanup."""
        # currently runs cleanup if less than 1 hour of space is left
        # disk_usage should not spin up disks
        hourly_bandwidth = sum(
            [b["bandwidth"] for b in self.camera_storage_stats.values()]
        )
        remaining_storage = self._remaining_storage()
        logger.debug(
            f"Storage cleanup check: {hourly_bandwidth} hourly with remaining storage: {remaining_storage}."
        )
        return remaining_storage < float(hourly_bandwidth)

    def _remaining_storage(self) -> float:
        """Return the free space for recordings in MB."""
        return round(shutil.disk_usage(RECORD_DIR).free / pow(2, 20), 1)

    def _iter_recordings_by_start_time(
        self, page_size: int | None = None
    ) -> Iterator[Any]:
        """Yield every recording ordered by (start_time, id) in keyset pages.

        Each page is a separate bounded query, so callers that stop early
        never load the rest of the table.

        Args:
            page_size: Rows per query, defaults to RECORDINGS_PAGE_SIZE
        """
        if page_size is None:
            page_size = RECORDINGS_PAGE_SIZE

        last_key: tuple[float, str] | None = None

        while True:
            query = Recordings.select(
                Recordings.id,
                Recordings.camera,
                Recordings.start_time,
                Recordings.end_time,
                Recordings.segment_size,
                Recordings.path,
            )

            if last_key is not None:
                last_start, last_id = last_key
                query = query.where(
                    (Recordings.start_time > last_start)
                    | (
                        (Recordings.start_time == last_start)
                        & (Recordings.id > last_id)
                    )
                )

            page = list(
                query.order_by(Recordings.start_time.asc(), Recordings.id.asc())
                .limit(page_size)
                .namedtuples()
            )

            yield from page

            if len(page) < page_size:
                return

            last_key = (page[-1].start_time, page[-1].id)

    def reduce_storage_consumption(self) -> None:
        """Remove oldest hour of recordings."""
        logger.debug("Starting storage cleanup.")
        deleted_recordings: list[Any] = []

        try:
            self._delete_oldest_recordings(deleted_recordings)
        finally:
            # the files are gone even if a later query failed
            self._expire_deleted_recordings(deleted_recordings)

    def _delete_oldest_recordings(self, deleted_recordings: list[Any]) -> None:
        """Delete the files of the oldest hour of recordings.

        Args:
            deleted_recordings: Receives every recording whose file was deleted
        """
        deleted_segments_size = 0
        failed_segments_size = 0
        hourly_bandwidth = sum(
            [b["bandwidth"] for b in self.camera_storage_stats.values()]
        )

        recordings = self._iter_recordings_by_start_time()

        retained_events = (
            Event.select(
                Event.start_time,
                Event.end_time,
            )
            .where(
                Event.retain_indefinitely == True,
                Event.has_clip,
            )
            .order_by(Event.start_time.asc())
            .namedtuples()
        )

        event_start = 0
        for recording in recordings:
            # check if 1 hour of storage has been reclaimed
            if deleted_segments_size > hourly_bandwidth:
                break

            keep = False

            # Now look for a reason to keep this recording segment
            for idx in range(event_start, len(retained_events)):
                event = retained_events[idx]

                # if the event starts in the future, stop checking events
                # and let this recording segment expire
                if event.start_time > recording.end_time:
                    keep = False
                    break

                # if the event is in progress or ends after the recording starts, keep it
                # and stop looking at events
                if event.end_time is None or event.end_time >= recording.start_time:
                    keep = True
                    break

                # if the event ends before this recording segment starts, skip
                # this event and check the next event for an overlap.
                # since the events and recordings are sorted, we can skip events
                # that end before the previous recording segment started on future segments
                if event.end_time < recording.start_time:
                    event_start = idx

            # Delete recordings not retained indefinitely
            if not keep:
                try:
                    deleted = clear_media_file(Path(recording.path))
                except FileNotFoundError:
                    # this file was not found so we must assume no space was cleaned up
                    continue

                if deleted:
                    deleted_recordings.append(recording)
                    deleted_segments_size += recording.segment_size
                else:
                    failed_segments_size += recording.segment_size

        # check if need to delete retained segments
        if (
            deleted_segments_size
            < hourly_bandwidth
            <= deleted_segments_size + failed_segments_size
            and self._remaining_storage() > hourly_bandwidth * CRITICAL_STORAGE_HOURS
        ):
            # a short storage error must not cost recordings the user wants to
            # keep, but recording must not stop for lack of space either
            logger.error(
                f"Could not clear {hourly_bandwidth} MB, {failed_segments_size:.2f} MB of recordings cannot be deleted. Check the recordings storage."
            )
        elif deleted_segments_size < hourly_bandwidth:
            logger.error(
                f"Could not clear {hourly_bandwidth} MB, currently {deleted_segments_size:.2f} MB have been cleared. Retained recordings must be deleted."
            )
            recordings = self._iter_recordings_by_start_time()

            for recording in recordings:
                if deleted_segments_size > hourly_bandwidth:
                    break

                try:
                    deleted = clear_media_file(Path(recording.path))
                except FileNotFoundError:
                    # this file was not found so we must assume no space was cleaned up
                    continue

                if deleted:
                    deleted_segments_size += recording.segment_size
                    deleted_recordings.append(recording)
        else:
            logger.info(f"Cleaned up {deleted_segments_size:.2f} MB of recordings")

    def _expire_deleted_recordings(self, deleted_recordings: list[Any]) -> None:
        """Remove deleted recordings from the database.

        Args:
            deleted_recordings: Recordings whose file was deleted
        """
        logger.debug(f"Expiring {len(deleted_recordings)} recordings")

        # Update has_clip for events that overlap with deleted recordings
        if deleted_recordings:
            # Group deleted recordings by camera
            camera_recordings = {}
            for recording in deleted_recordings:
                if recording.camera not in camera_recordings:
                    camera_recordings[recording.camera] = {
                        "min_start": recording.start_time,
                        "max_end": recording.end_time,
                    }
                else:
                    camera_recordings[recording.camera]["min_start"] = min(
                        camera_recordings[recording.camera]["min_start"],
                        recording.start_time,
                    )
                    camera_recordings[recording.camera]["max_end"] = max(
                        camera_recordings[recording.camera]["max_end"],
                        recording.end_time,
                    )

            # Find all events that overlap with deleted recordings time range per camera
            events_to_update = []
            for camera, time_range in camera_recordings.items():
                overlapping_events = Event.select(Event.id).where(
                    Event.camera == camera,
                    Event.has_clip == True,
                    Event.start_time < time_range["max_end"],
                    Event.end_time > time_range["min_start"],
                )

                for event in overlapping_events:
                    events_to_update.append(event.id)

            # Update has_clip to False for overlapping events
            if events_to_update:
                for i in range(0, len(events_to_update), MAX_DELETES):
                    batch = events_to_update[i : i + MAX_DELETES]
                    Event.update(has_clip=False).where(Event.id << batch).execute()
                logger.debug(
                    f"Updated has_clip to False for {len(events_to_update)} events"
                )

        deleted_recordings_list = [r.id for r in deleted_recordings]
        for i in range(0, len(deleted_recordings_list), MAX_DELETES):
            Recordings.delete().where(
                Recordings.id << deleted_recordings_list[i : i + MAX_DELETES]
            ).execute()

    def _run_maintenance_pass(self, initial: bool = False) -> None:
        """Refresh bandwidths and free space if needed, never raising.

        Args:
            initial: Only calculate the camera bandwidths, as done at startup
        """
        try:
            with maintenance_timeout(Recordings._meta.database):  # type: ignore[attr-defined]
                if (
                    initial
                    or not self.camera_storage_stats
                    or True
                    in [r["needs_refresh"] for r in self.camera_storage_stats.values()]
                ):
                    self.calculate_camera_bandwidth()
                    logger.debug(
                        f"Default camera bandwidths: {self.camera_storage_stats}."
                    )

                if not initial and self.check_storage_needs_cleanup():
                    logger.info(
                        "Less than 1 hour of recording space left, running storage maintenance..."
                    )
                    self.reduce_storage_consumption()
        except Exception:
            # keep the maintainer alive so storage is checked again next pass
            logger.exception("Storage maintenance pass failed")

    def run(self) -> None:
        """Check every 5 minutes if storage needs to be cleaned up."""
        if self.config.safe_mode:
            logger.info("Safe mode enabled, skipping storage maintenance")
            return

        self._run_maintenance_pass(initial=True)
        while not self.stop_event.wait(300):
            self._run_maintenance_pass()

        logger.info("Exiting storage maintainer...")
