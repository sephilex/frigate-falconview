"""Cleanup recordings that are expired based on retention config."""

import datetime
import itertools
import logging
import os
import threading
from multiprocessing.synchronize import Event as MpEvent
from pathlib import Path
from typing import Any

from frigate.config import CameraConfig, FrigateConfig, RetainModeEnum
from frigate.const import CACHE_DIR, CLIPS_DIR, MAX_WAL_SIZE, RECORD_DIR
from frigate.db.factory import maintenance_timeout
from frigate.db.maintenance import checkpoint_wal_if_needed
from frigate.models import Previews, Recordings, ReviewSegment, UserReviewStatus
from frigate.util.builtin import clear_and_unlink
from frigate.util.file import delete_media_file
from frigate.util.media import remove_empty_directories
from frigate.util.memory import trim_heap

logger = logging.getLogger(__name__)

# keep each DELETE ... IN (...) statement small enough for PostgreSQL to plan
# and execute well within the maintenance statement timeout
MAX_DELETES = 5000


class RecordingCleanup(threading.Thread):
    """Cleanup existing recordings based on retention config."""

    def __init__(self, config: FrigateConfig, stop_event: MpEvent) -> None:
        super().__init__(name="recording_cleanup")
        self.config = config
        self.stop_event = stop_event

    def clean_tmp_previews(self) -> None:
        """delete any previews in the cache that are more than 1 hour old."""
        for p in Path(CACHE_DIR).rglob("preview_*.mp4"):
            logger.debug(f"Checking preview {p}.")
            if p.stat().st_mtime < (datetime.datetime.now().timestamp() - 60 * 60):
                logger.debug("Deleting preview.")
                clear_and_unlink(p)

    def clean_tmp_clips(self) -> None:
        """delete any clips in the cache that are more than 1 hour old."""
        for p in Path(os.path.join(CLIPS_DIR, "cache")).rglob("clip_*.mp4"):
            logger.debug(f"Checking tmp clip {p}.")
            if p.stat().st_mtime < (datetime.datetime.now().timestamp() - 60 * 60):
                logger.debug("Deleting tmp clip.")
                clear_and_unlink(p)

    def truncate_wal(self) -> None:
        """check if the WAL needs to be manually truncated."""

        # by default the WAL should be check-pointed automatically
        # however, high levels of activity can prevent an opportunity
        # for the checkpoint to be finished which means the WAL will grow
        # without bound

        # with auto checkpoint most users should never hit this

        checkpoint_wal_if_needed(self.config.database, MAX_WAL_SIZE)

    @staticmethod
    def review_expire_dates(
        config: CameraConfig, now: datetime.datetime
    ) -> tuple[float, float]:
        """Return when alerts and detections have to end to be expired."""
        return (
            (
                now - datetime.timedelta(days=config.record.alerts.retain.days)
            ).timestamp(),
            (
                now - datetime.timedelta(days=config.record.detections.retain.days)
            ).timestamp(),
        )

    def expire_review_segments(
        self, config: CameraConfig, now: datetime.datetime
    ) -> set[Path]:
        """Delete review segments that are expired"""
        alert_expire_date, detection_expire_date = self.review_expire_dates(config, now)
        expired_reviews = (
            ReviewSegment.select(ReviewSegment.id, ReviewSegment.thumb_path)
            .where(ReviewSegment.camera == config.name)
            .where(
                (
                    (ReviewSegment.severity == "alert")
                    & (ReviewSegment.end_time < alert_expire_date)
                )
                | (
                    (ReviewSegment.severity == "detection")
                    & (ReviewSegment.end_time < detection_expire_date)
                )
            )
            .namedtuples()
        )

        maybe_empty_dirs = set()
        deleted_reviews_list = []
        for review_id, thumb_path in expired_reviews:
            thumb_path = Path(thumb_path)
            if delete_media_file(thumb_path):
                deleted_reviews_list.append(review_id)
                maybe_empty_dirs.add(thumb_path.parent)

        for i in range(0, len(deleted_reviews_list), MAX_DELETES):
            ReviewSegment.delete().where(
                ReviewSegment.id << deleted_reviews_list[i : i + MAX_DELETES]
            ).execute()
            UserReviewStatus.delete().where(
                UserReviewStatus.review_segment
                << deleted_reviews_list[i : i + MAX_DELETES]
            ).execute()

        return maybe_empty_dirs

    def expire_existing_camera_recordings(
        self,
        continuous_expire_date: float,
        motion_expire_date: float,
        config: CameraConfig,
        reviews: list[Any],
    ) -> set[Path]:
        """Delete recordings for existing camera based on retention config."""
        # Get the timestamp for cutoff of retained days

        # Get recordings to check for expiration.
        # Every segment satisfies start_time <= end_time, so bounding start_time
        # lets the database seek directly on (camera, start_time) instead of
        # scanning the entire history of the camera.
        max_expire_date = max(continuous_expire_date, motion_expire_date)
        recordings = (
            Recordings.select(
                Recordings.id,
                Recordings.start_time,
                Recordings.end_time,
                Recordings.path,
                Recordings.objects,
                Recordings.motion,
                Recordings.dBFS,
            )
            .where(
                (Recordings.camera == config.name)
                & (Recordings.start_time < max_expire_date)
                & (
                    (
                        (Recordings.end_time < continuous_expire_date)
                        & (Recordings.motion == 0)
                        & (Recordings.dBFS == 0)
                    )
                    | (Recordings.end_time < motion_expire_date)
                )
            )
            .order_by(Recordings.start_time)
            .namedtuples()
            .iterator()
        )

        maybe_empty_dirs = set()

        # loop over recordings and see if they overlap with any non-expired reviews
        # TODO: expire segments based on segment stats according to config
        review_start = 0
        deleted_recordings = set()
        kept_recordings: list[tuple[float, float]] = []
        for recording in recordings:
            keep = False
            mode = None
            # Now look for a reason to keep this recording segment
            for idx in range(review_start, len(reviews)):
                review = reviews[idx]
                severity = review.severity
                pre_capture = config.record.get_review_pre_capture(severity)
                post_capture = config.record.get_review_post_capture(severity)

                # if the review starts in the future, stop checking reviews
                # and let this recording segment expire
                if review.start_time - pre_capture > recording.end_time:
                    keep = False
                    break

                # if the review is in progress or ends after the recording starts, keep it
                # and stop looking at reviews
                if (
                    review.end_time is None
                    or review.end_time + post_capture >= recording.start_time
                ):
                    keep = True
                    mode = (
                        config.record.alerts.retain.mode
                        if review.severity == "alert"
                        else config.record.detections.retain.mode
                    )
                    break

                # if the review ends before this recording segment starts, skip
                # this review and check the next review for an overlap.
                # since the review and recordings are sorted, we can skip review
                # that end before the previous recording segment started on future segments
                if review.end_time + post_capture < recording.start_time:
                    review_start = idx

            # Delete recordings outside of the retention window or based on the retention mode
            if (
                not keep
                or (
                    mode == RetainModeEnum.motion
                    and recording.motion == 0
                    and recording.objects == 0
                    and recording.dBFS == 0
                )
                or (mode == RetainModeEnum.active_objects and recording.objects == 0)
            ):
                recording_path = Path(recording.path)
                if delete_media_file(recording_path):
                    deleted_recordings.add(recording.id)
                    maybe_empty_dirs.add(recording_path.parent)
            else:
                kept_recordings.append((recording.start_time, recording.end_time))

        # expire recordings
        logger.debug(f"Expiring {len(deleted_recordings)} recordings")
        deleted_recordings_list = list(deleted_recordings)
        for i in range(0, len(deleted_recordings_list), MAX_DELETES):
            Recordings.delete().where(
                Recordings.id << deleted_recordings_list[i : i + MAX_DELETES]
            ).execute()

        previews = (
            Previews.select(
                Previews.id,
                Previews.start_time,
                Previews.end_time,
                Previews.path,
            )
            .where(
                (Previews.camera == config.name)
                & (Previews.end_time < continuous_expire_date)
                & (Previews.end_time < motion_expire_date)
            )
            .order_by(Previews.start_time)
            .namedtuples()
            .iterator()
        )

        # expire previews
        recording_start = 0
        deleted_previews = set()
        for preview in previews:
            keep = False
            # look for a reason to keep this preview
            for idx in range(recording_start, len(kept_recordings)):
                start_time, end_time = kept_recordings[idx]

                # if the recording starts in the future, stop checking recordings
                # and let this preview expire
                if start_time > preview.end_time:
                    keep = False
                    break

                # if the recording ends after the preview starts, keep it
                # and stop looking at recordings
                if end_time >= preview.start_time:
                    keep = True
                    break

                # if the recording ends before this preview starts, skip
                # this recording and check the next recording for an overlap.
                # since the kept recordings and previews are sorted, we can skip recordings
                # that end before the current preview started
                if end_time < preview.start_time:
                    recording_start = idx

            # Delete previews without any relevant recordings
            if not keep:
                preview_path = Path(preview.path)
                if delete_media_file(preview_path):
                    deleted_previews.add(preview.id)
                    maybe_empty_dirs.add(preview_path.parent)

        # expire previews
        logger.debug(f"Expiring {len(deleted_previews)} previews")
        deleted_previews_list = list(deleted_previews)
        for i in range(0, len(deleted_previews_list), MAX_DELETES):
            Previews.delete().where(
                Previews.id << deleted_previews_list[i : i + MAX_DELETES]
            ).execute()

        return maybe_empty_dirs

    def expire_recordings(self) -> set[Path]:
        """Delete recordings based on retention config."""
        logger.debug("Start expire recordings.")
        logger.debug("Start deleted cameras.")

        # Handle deleted cameras
        expire_days = max(
            self.config.record.continuous.days, self.config.record.motion.days
        )
        expire_before = (
            datetime.datetime.now() - datetime.timedelta(days=expire_days)
        ).timestamp()
        active_cameras = set(self.config.cameras.keys())
        database = Recordings._meta.database  # type: ignore[attr-defined]
        cursor = database.execute_sql(
            "WITH RECURSIVE cams(c) AS ("
            " SELECT MIN(camera) FROM recordings"
            " UNION ALL"
            " SELECT (SELECT MIN(camera) FROM recordings WHERE camera > c)"
            " FROM cams WHERE c IS NOT NULL"
            ") SELECT c FROM cams WHERE c IS NOT NULL"
        )
        deleted_cameras = [
            row[0] for row in cursor.fetchall() if row[0] not in active_cameras
        ]
        if deleted_cameras:
            no_camera_recordings = (
                Recordings.select(
                    Recordings.id,
                    Recordings.path,
                )
                .where(
                    Recordings.camera << deleted_cameras,
                    Recordings.start_time < expire_before,
                    Recordings.end_time < expire_before,
                )
                .namedtuples()
                .iterator()
            )
        else:
            no_camera_recordings = iter(())

        maybe_empty_dirs = set()

        deleted_recordings = set()
        for recording in no_camera_recordings:
            recording_path = Path(recording.path)
            if delete_media_file(recording_path):
                deleted_recordings.add(recording.id)
                maybe_empty_dirs.add(recording_path.parent)

        logger.debug(f"Expiring {len(deleted_recordings)} recordings")
        deleted_recordings_list = list(deleted_recordings)
        for i in range(0, len(deleted_recordings_list), MAX_DELETES):
            Recordings.delete().where(
                Recordings.id << deleted_recordings_list[i : i + MAX_DELETES]
            ).execute()
        logger.debug("End deleted cameras.")

        logger.debug("Start all cameras.")
        for camera, config in self.config.cameras.items():
            logger.debug(f"Start camera: {camera}.")
            now = datetime.datetime.now()

            maybe_empty_dirs |= self.expire_review_segments(config, now)
            alert_expire_date, detection_expire_date = self.review_expire_dates(
                config, now
            )
            continuous_expire_date = (
                now - datetime.timedelta(days=config.record.continuous.days)
            ).timestamp()
            motion_expire_date = (
                now
                - datetime.timedelta(
                    days=max(
                        config.record.motion.days, config.record.continuous.days
                    )  # can't keep motion for less than continuous
                )
            ).timestamp()

            # Get all the reviews to check against
            reviews = (
                ReviewSegment.select(
                    ReviewSegment.start_time,
                    ReviewSegment.end_time,
                    ReviewSegment.severity,
                )
                .where(
                    ReviewSegment.camera == camera,
                    # candidate recordings can extend up to continuous_expire_date
                    # (the no-motion no-audio branch of the recordings query),
                    # so reviews must cover that full range to avoid deleting
                    # segments that overlap recent alerts/detections. Reviews
                    # starting up to pre_capture seconds after that date still
                    # cover earlier segments through their pre capture.
                    ReviewSegment.start_time
                    < continuous_expire_date
                    + max(
                        config.record.alerts.pre_capture,
                        config.record.detections.pre_capture,
                    ),
                    # expired reviews remain while their thumbnail cannot be
                    # deleted, but no longer keep any recordings
                    ReviewSegment.end_time.is_null()
                    | (
                        (ReviewSegment.severity == "alert")
                        & (ReviewSegment.end_time >= alert_expire_date)
                    )
                    | (
                        (ReviewSegment.severity == "detection")
                        & (ReviewSegment.end_time >= detection_expire_date)
                    ),
                )
                .order_by(ReviewSegment.start_time)
                .namedtuples()
            )

            maybe_empty_dirs |= self.expire_existing_camera_recordings(
                continuous_expire_date, motion_expire_date, config, reviews
            )
            logger.debug(f"End camera: {camera}.")

        logger.debug("End all cameras.")
        logger.debug("End expire recordings.")

        return maybe_empty_dirs

    def run(self) -> None:
        """Expire tmp files every minute and recordings every expire interval."""
        if self.config.safe_mode:
            logger.info("Safe mode enabled, skipping recording cleanup")
            return

        # Expire tmp clips every minute, recordings and clean directories every hour.
        for counter in itertools.cycle(range(self.config.record.expire_interval)):
            if self.stop_event.wait(60):
                logger.info("Exiting recording cleanup...")
                break

            try:
                self.run_cleanup_pass(counter == 0)
            except Exception:
                # keep the thread alive so the next pass can retry
                logger.exception("Recording cleanup pass failed")

    def run_cleanup_pass(self, expire: bool) -> None:
        """Clean cache files, and expire recordings when requested.

        Args:
            expire: Also expire recordings and clean empty directories
        """
        self.clean_tmp_previews()

        if not expire:
            return

        try:
            self.clean_tmp_clips()
        except OSError:
            # the clips can be on another disk than the recordings, which still
            # have to be expired before theirs is full
            logger.exception("Failed to clean temporary clips")

        with maintenance_timeout(Recordings._meta.database):  # type: ignore[attr-defined]
            maybe_empty_dirs = self.expire_recordings()

        remove_empty_directories(Path(RECORD_DIR), maybe_empty_dirs)
        self.truncate_wal()
        # Expiring recordings loads large query results; release the
        # freed heap back to the OS after each full cleanup pass.
        trim_heap()
