"""Unit tests for recordings/media API endpoints."""

import math
import random
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, timedelta
from unittest.mock import Mock, patch

import pytz
from fastapi import Request
from fastapi.responses import JSONResponse
from peewee import fn

from frigate.api import record as record_api
from frigate.api.auth import get_allowed_cameras_for_filter, get_current_user
from frigate.const import MAX_SEGMENT_DURATION
from frigate.models import Event, Recordings
from frigate.test.http_api.base_http_test import AuthTestClient, BaseTestHttp
from frigate.util.time import get_dst_transitions


class TestHttpMedia(BaseTestHttp):
    """Test media API endpoints, particularly recordings with DST handling."""

    def setUp(self):
        """Set up test fixtures."""
        super().setUp([Recordings])
        self.app = super().create_app()

        # Mock get_current_user for all tests
        async def mock_get_current_user(request: Request):
            username = request.headers.get("remote-user")
            role = request.headers.get("remote-role")
            if not username or not role:
                from fastapi.responses import JSONResponse

                return JSONResponse(
                    content={"message": "No authorization headers."}, status_code=401
                )
            return {"username": username, "role": role}

        self.app.dependency_overrides[get_current_user] = mock_get_current_user

        async def mock_get_allowed_cameras_for_filter(request: Request):
            return ["front_door"]

        self.app.dependency_overrides[get_allowed_cameras_for_filter] = (
            mock_get_allowed_cameras_for_filter
        )

    def tearDown(self):
        """Clean up after tests."""
        self.app.dependency_overrides.clear()
        super().tearDown()

    def test_recordings_summary_across_dst_spring_forward(self):
        """
        Test recordings summary across spring DST transition (spring forward).

        In 2024, DST in America/New_York transitions on March 10, 2024 at 2:00 AM
        Clocks spring forward from 2:00 AM to 3:00 AM (EST to EDT)
        """
        tz = pytz.timezone("America/New_York")

        # March 9, 2024 at 12:00 PM EST (before DST)
        march_9_noon = tz.localize(datetime(2024, 3, 9, 12, 0, 0)).timestamp()

        # March 10, 2024 at 12:00 PM EDT (after DST transition)
        march_10_noon = tz.localize(datetime(2024, 3, 10, 12, 0, 0)).timestamp()

        # March 11, 2024 at 12:00 PM EDT (after DST)
        march_11_noon = tz.localize(datetime(2024, 3, 11, 12, 0, 0)).timestamp()

        with AuthTestClient(self.app) as client:
            # Insert recordings for each day
            Recordings.insert(
                id="recording_march_9",
                path="/media/recordings/march_9.mp4",
                camera="front_door",
                start_time=march_9_noon,
                end_time=march_9_noon + 3600,  # 1 hour recording
                duration=3600,
                motion=100,
                objects=5,
            ).execute()

            Recordings.insert(
                id="recording_march_10",
                path="/media/recordings/march_10.mp4",
                camera="front_door",
                start_time=march_10_noon,
                end_time=march_10_noon + 3600,
                duration=3600,
                motion=150,
                objects=8,
            ).execute()

            Recordings.insert(
                id="recording_march_11",
                path="/media/recordings/march_11.mp4",
                camera="front_door",
                start_time=march_11_noon,
                end_time=march_11_noon + 3600,
                duration=3600,
                motion=200,
                objects=10,
            ).execute()

            # Test recordings summary with America/New_York timezone
            response = client.get(
                "/recordings/summary",
                params={"timezone": "America/New_York", "cameras": "all"},
            )

            assert response.status_code == 200
            summary = response.json()

            # Verify we get exactly 3 days
            assert len(summary) == 3, f"Expected 3 days, got {len(summary)}"

            # Verify the correct dates are returned (API returns dict with True values)
            assert "2024-03-09" in summary, f"Expected 2024-03-09 in {summary}"
            assert "2024-03-10" in summary, f"Expected 2024-03-10 in {summary}"
            assert "2024-03-11" in summary, f"Expected 2024-03-11 in {summary}"
            assert summary["2024-03-09"] is True
            assert summary["2024-03-10"] is True
            assert summary["2024-03-11"] is True

    def test_recordings_summary_across_dst_fall_back(self):
        """
        Test recordings summary across fall DST transition (fall back).

        In 2024, DST in America/New_York transitions on November 3, 2024 at 2:00 AM
        Clocks fall back from 2:00 AM to 1:00 AM (EDT to EST)
        """
        tz = pytz.timezone("America/New_York")

        # November 2, 2024 at 12:00 PM EDT (before DST transition)
        nov_2_noon = tz.localize(datetime(2024, 11, 2, 12, 0, 0)).timestamp()

        # November 3, 2024 at 12:00 PM EST (after DST transition)
        # Need to specify is_dst=False to get the time after fall back
        nov_3_noon = tz.localize(
            datetime(2024, 11, 3, 12, 0, 0), is_dst=False
        ).timestamp()

        # November 4, 2024 at 12:00 PM EST (after DST)
        nov_4_noon = tz.localize(datetime(2024, 11, 4, 12, 0, 0)).timestamp()

        with AuthTestClient(self.app) as client:
            # Insert recordings for each day
            Recordings.insert(
                id="recording_nov_2",
                path="/media/recordings/nov_2.mp4",
                camera="front_door",
                start_time=nov_2_noon,
                end_time=nov_2_noon + 3600,
                duration=3600,
                motion=100,
                objects=5,
            ).execute()

            Recordings.insert(
                id="recording_nov_3",
                path="/media/recordings/nov_3.mp4",
                camera="front_door",
                start_time=nov_3_noon,
                end_time=nov_3_noon + 3600,
                duration=3600,
                motion=150,
                objects=8,
            ).execute()

            Recordings.insert(
                id="recording_nov_4",
                path="/media/recordings/nov_4.mp4",
                camera="front_door",
                start_time=nov_4_noon,
                end_time=nov_4_noon + 3600,
                duration=3600,
                motion=200,
                objects=10,
            ).execute()

            # Test recordings summary with America/New_York timezone
            response = client.get(
                "/recordings/summary",
                params={"timezone": "America/New_York", "cameras": "all"},
            )

            assert response.status_code == 200
            summary = response.json()

            # Verify we get exactly 3 days
            assert len(summary) == 3, f"Expected 3 days, got {len(summary)}"

            # Verify the correct dates are returned (API returns dict with True values)
            assert "2024-11-02" in summary, f"Expected 2024-11-02 in {summary}"
            assert "2024-11-03" in summary, f"Expected 2024-11-03 in {summary}"
            assert "2024-11-04" in summary, f"Expected 2024-11-04 in {summary}"
            assert summary["2024-11-02"] is True
            assert summary["2024-11-03"] is True
            assert summary["2024-11-04"] is True

    def test_recordings_summary_multiple_cameras_across_dst(self):
        """
        Test recordings summary with multiple cameras across DST boundary.
        """
        tz = pytz.timezone("America/New_York")

        # March 9, 2024 at 10:00 AM EST (before DST)
        march_9_morning = tz.localize(datetime(2024, 3, 9, 10, 0, 0)).timestamp()

        # March 10, 2024 at 3:00 PM EDT (after DST transition)
        march_10_afternoon = tz.localize(datetime(2024, 3, 10, 15, 0, 0)).timestamp()

        with AuthTestClient(self.app) as client:
            # Override allowed cameras for this test to include both
            async def mock_get_allowed_cameras_for_filter(_request: Request):
                return ["front_door", "back_door"]

            self.app.dependency_overrides[get_allowed_cameras_for_filter] = (
                mock_get_allowed_cameras_for_filter
            )

            # Insert recordings for front_door on March 9
            Recordings.insert(
                id="front_march_9",
                path="/media/recordings/front_march_9.mp4",
                camera="front_door",
                start_time=march_9_morning,
                end_time=march_9_morning + 3600,
                duration=3600,
                motion=100,
                objects=5,
            ).execute()

            # Insert recordings for back_door on March 10
            Recordings.insert(
                id="back_march_10",
                path="/media/recordings/back_march_10.mp4",
                camera="back_door",
                start_time=march_10_afternoon,
                end_time=march_10_afternoon + 3600,
                duration=3600,
                motion=150,
                objects=8,
            ).execute()

            # Test with all cameras
            response = client.get(
                "/recordings/summary",
                params={"timezone": "America/New_York", "cameras": "all"},
            )

            assert response.status_code == 200
            summary = response.json()

            # Verify we get both days
            assert len(summary) == 2, f"Expected 2 days, got {len(summary)}"
            assert "2024-03-09" in summary
            assert "2024-03-10" in summary
            assert summary["2024-03-09"] is True
            assert summary["2024-03-10"] is True

            # Reset dependency override back to default single camera for other tests
            async def reset_allowed_cameras(_request: Request):
                return ["front_door"]

            self.app.dependency_overrides[get_allowed_cameras_for_filter] = (
                reset_allowed_cameras
            )

    def test_recordings_summary_at_dst_transition_time(self):
        """
        Test recordings that span the exact DST transition time.
        """
        tz = pytz.timezone("America/New_York")

        # March 10, 2024 at 1:00 AM EST (1 hour before DST transition)
        # At 2:00 AM, clocks jump to 3:00 AM
        before_transition = tz.localize(datetime(2024, 3, 10, 1, 0, 0)).timestamp()

        # Recording that spans the transition (1:00 AM to 3:30 AM EDT)
        # This is 1.5 hours of actual time but spans the "missing" hour
        after_transition = tz.localize(datetime(2024, 3, 10, 3, 30, 0)).timestamp()

        with AuthTestClient(self.app) as client:
            Recordings.insert(
                id="recording_during_transition",
                path="/media/recordings/transition.mp4",
                camera="front_door",
                start_time=before_transition,
                end_time=after_transition,
                duration=after_transition - before_transition,
                motion=100,
                objects=5,
            ).execute()

            response = client.get(
                "/recordings/summary",
                params={"timezone": "America/New_York", "cameras": "all"},
            )

            assert response.status_code == 200
            summary = response.json()

            # The recording should appear on March 10
            assert len(summary) == 1
            assert "2024-03-10" in summary
            assert summary["2024-03-10"] is True

    def test_recordings_summary_utc_timezone(self):
        """
        Test recordings summary with UTC timezone (no DST).
        """
        # Use UTC timestamps directly
        march_9_utc = datetime(2024, 3, 9, 17, 0, 0, tzinfo=UTC).timestamp()
        march_10_utc = datetime(2024, 3, 10, 17, 0, 0, tzinfo=UTC).timestamp()

        with AuthTestClient(self.app) as client:
            Recordings.insert(
                id="recording_march_9_utc",
                path="/media/recordings/march_9_utc.mp4",
                camera="front_door",
                start_time=march_9_utc,
                end_time=march_9_utc + 3600,
                duration=3600,
                motion=100,
                objects=5,
            ).execute()

            Recordings.insert(
                id="recording_march_10_utc",
                path="/media/recordings/march_10_utc.mp4",
                camera="front_door",
                start_time=march_10_utc,
                end_time=march_10_utc + 3600,
                duration=3600,
                motion=150,
                objects=8,
            ).execute()

            # Test with UTC timezone
            response = client.get(
                "/recordings/summary", params={"timezone": "utc", "cameras": "all"}
            )

            assert response.status_code == 200
            summary = response.json()

            # Verify we get both days
            assert len(summary) == 2
            assert "2024-03-09" in summary
            assert "2024-03-10" in summary
            assert summary["2024-03-09"] is True
            assert summary["2024-03-10"] is True

    def test_recordings_summary_no_recordings(self):
        """
        Test recordings summary when no recordings exist.
        """
        with AuthTestClient(self.app) as client:
            response = client.get(
                "/recordings/summary",
                params={"timezone": "America/New_York", "cameras": "all"},
            )

            assert response.status_code == 200
            summary = response.json()
            assert len(summary) == 0

    def test_recordings_summary_single_camera_filter(self):
        """
        Test recordings summary filtered to a single camera.
        """
        tz = pytz.timezone("America/New_York")
        march_10_noon = tz.localize(datetime(2024, 3, 10, 12, 0, 0)).timestamp()

        with AuthTestClient(self.app) as client:
            # Insert recordings for both cameras
            Recordings.insert(
                id="front_recording",
                path="/media/recordings/front.mp4",
                camera="front_door",
                start_time=march_10_noon,
                end_time=march_10_noon + 3600,
                duration=3600,
                motion=100,
                objects=5,
            ).execute()

            Recordings.insert(
                id="back_recording",
                path="/media/recordings/back.mp4",
                camera="back_door",
                start_time=march_10_noon,
                end_time=march_10_noon + 3600,
                duration=3600,
                motion=150,
                objects=8,
            ).execute()

            # Test with only front_door camera
            response = client.get(
                "/recordings/summary",
                params={"timezone": "America/New_York", "cameras": "front_door"},
            )

            assert response.status_code == 200
            summary = response.json()
            assert len(summary) == 1
            assert "2024-03-10" in summary
            assert summary["2024-03-10"] is True

    def test_recordings_unavailable_reports_gap_between_recordings(self):
        """A gap between two recordings is reported as an unavailable segment."""
        with AuthTestClient(self.app) as client:
            # Two recordings with a 20s gap (1010-1030) between them.
            Recordings.insert(
                id="rec_a",
                path="/media/recordings/a.mp4",
                camera="front_door",
                start_time=1000,
                end_time=1010,
                duration=10,
                motion=0,
            ).execute()
            Recordings.insert(
                id="rec_b",
                path="/media/recordings/b.mp4",
                camera="front_door",
                start_time=1030,
                end_time=1040,
                duration=10,
                motion=0,
            ).execute()

            response = client.get(
                "/recordings/unavailable",
                params={
                    "after": 1000,
                    "before": 1040,
                    "scale": 5,
                    "cameras": "front_door",
                },
            )

            assert response.status_code == 200
            assert response.json() == [{"start_time": 1010, "end_time": 1030}]

    def test_recordings_unavailable_merges_overlapping_recordings(self):
        """Overlapping recordings are merged so no false gap is reported."""
        with AuthTestClient(self.app) as client:
            # Overlapping recordings spanning the whole requested range.
            Recordings.insert(
                id="rec_a",
                path="/media/recordings/a.mp4",
                camera="front_door",
                start_time=1000,
                end_time=1020,
                duration=20,
                motion=0,
            ).execute()
            Recordings.insert(
                id="rec_b",
                path="/media/recordings/b.mp4",
                camera="front_door",
                start_time=1010,
                end_time=1030,
                duration=20,
                motion=0,
            ).execute()

            response = client.get(
                "/recordings/unavailable",
                params={
                    "after": 1000,
                    "before": 1030,
                    "scale": 5,
                    "cameras": "front_door",
                },
            )

            assert response.status_code == 200
            assert response.json() == []

    def test_recordings_unavailable_cameras_all_scopes_to_allowed_cameras(self):
        """cameras=all must not error and must only consider allowed cameras.

        allowed_cameras is mocked to ["front_door"]. A back_door recording that
        would otherwise fill the gap must be ignored, and the request must not
        500 the way it did when cameras was reassigned to a list.
        """
        with AuthTestClient(self.app) as client:
            # front_door has a 20s gap (1010-1030).
            Recordings.insert(
                id="front_a",
                path="/media/recordings/front_a.mp4",
                camera="front_door",
                start_time=1000,
                end_time=1010,
                duration=10,
                motion=0,
            ).execute()
            Recordings.insert(
                id="front_b",
                path="/media/recordings/front_b.mp4",
                camera="front_door",
                start_time=1030,
                end_time=1040,
                duration=10,
                motion=0,
            ).execute()
            # back_door is not in allowed_cameras; its full-window coverage must
            # not mask the front_door gap.
            Recordings.insert(
                id="back_a",
                path="/media/recordings/back_a.mp4",
                camera="back_door",
                start_time=1000,
                end_time=1040,
                duration=40,
                motion=0,
            ).execute()

            response = client.get(
                "/recordings/unavailable",
                params={
                    "after": 1000,
                    "before": 1040,
                    "scale": 5,
                    "cameras": "all",
                },
            )

            assert response.status_code == 200
            assert response.json() == [{"start_time": 1010, "end_time": 1030}]

    def _insert_recording(self, id: str, start_time: float, end_time: float) -> None:
        Recordings.insert(
            id=id,
            path=f"/media/recordings/{id}.mp4",
            camera="front_door",
            start_time=start_time,
            end_time=end_time,
            duration=end_time - start_time,
            motion=0,
        ).execute()

    def test_recording_snapshot_does_not_block_event_loop(self):
        self._insert_recording("snapshot", 1000, 1010)
        started = threading.Event()
        release = threading.Event()
        finished = threading.Event()

        def slow_image(*args):
            started.set()
            release.wait(timeout=5)
            finished.set()
            return b"jpeg"

        with (
            AuthTestClient(self.app) as client,
            patch("frigate.api.media.get_image_from_recording", slow_image),
            ThreadPoolExecutor(max_workers=1) as executor,
        ):
            snapshot = executor.submit(
                client.get, "/front_door/recordings/1005/snapshot.jpg"
            )
            self.assertTrue(started.wait(timeout=2))
            version = client.get("/version")
            blocked = finished.is_set()
            release.set()

            self.assertEqual(version.status_code, 200)
            self.assertFalse(blocked)
            self.assertEqual(snapshot.result().status_code, 200)

    def test_recording_snapshot_hit_returns_image(self):
        self._insert_recording("snapshot", 1000, 1010)

        with (
            AuthTestClient(self.app) as client,
            patch("frigate.api.media.get_image_from_recording", return_value=b"jpeg"),
        ):
            response = client.get("/front_door/recordings/1005/snapshot.jpg")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["Content-Type"], "image/jpeg")
        self.assertEqual(response.content, b"jpeg")

    def test_recording_snapshot_misses_return_404(self):
        self._insert_recording("snapshot", 1000, 1010)

        with AuthTestClient(self.app) as client:
            absent = client.get("/front_door/recordings/2000/snapshot.jpg")
            rounded_miss = client.get("/front_door/recordings/1010.5/snapshot.jpg")

        self.assertEqual(absent.status_code, 404)
        self.assertEqual(rounded_miss.status_code, 404)

    def test_plus_snapshot_miss_returns_404_without_image_lookup(self):
        with (
            AuthTestClient(self.app) as client,
            patch("frigate.api.media.get_image_from_recording") as image,
        ):
            response = client.post("/front_door/plus/1005")

        self.assertEqual(response.status_code, 404)
        image.assert_not_called()

    def test_plus_snapshot_hit_uploads_image(self):
        self._insert_recording("snapshot", 1000, 1010)

        with (
            AuthTestClient(self.app) as client,
            patch("frigate.api.media.get_image_from_recording", return_value=b"png"),
            patch("frigate.api.media.cv2.imdecode", return_value="frame"),
            patch.object(self.app.frigate_config.plus_api, "upload_image") as upload,
        ):
            response = client.post("/front_door/plus/1005")

        self.assertEqual(response.status_code, 200)
        upload.assert_called_once_with("frame", "front_door")


# Recordings summary parity fixtures, shared with the PostgreSQL integration
# tests so both engines are checked against the same rows.

SUMMARY_TIMEZONES = (
    "America/New_York",
    "America/St_Johns",
    "Asia/Kolkata",
    "Asia/Kathmandu",
    "utc",
    "Not/A_Zone",
)
SUMMARY_ALLOWED_CAMERAS = ["front_door", "back_door", "side", "empty_cam"]
DELETED_CAMERA = "deleted_cam"
# the day only deleted_cam has recordings on, in every tested timezone
DELETED_CAMERA_DAY = "2024-05-05"
# the day of the only front_door row that ends before the first DST period
INVERTED_ROW_DAY = "2024-01-01"


def _local_ts(tz_name: str, *args: int, is_dst: bool | None = None) -> float:
    tz = pytz.timezone(tz_name)
    return tz.localize(datetime(*args), is_dst=is_dst).timestamp()


def summary_fixture() -> tuple[list[dict], list[dict]]:
    """Return recordings and events covering the summary edge cases.

    front_door's first row starts 2024-01-01 12:00 UTC, so in New York its
    DST periods change at 12:00 UTC on 2024-03-10 and 2024-11-03.
    """
    recordings: list[dict] = []
    events: list[dict] = []

    def rec(camera: str, start: float, duration: float, end: float | None = None):
        idx = len(recordings)
        recordings.append(
            {
                "id": f"rec-{idx}",
                "path": f"/media/frigate/recordings/{camera}/{idx}.mp4",
                "camera": camera,
                "start_time": start,
                "end_time": start + duration if end is None else end,
                "duration": duration,
                "motion": idx % 7,
                "objects": idx % 3,
            }
        )

    def event(camera: str, start: float):
        idx = len(events)
        events.append(
            {
                "id": f"evt-{idx}",
                "label": "person",
                "camera": camera,
                "start_time": start,
                "end_time": start + 5,
                "top_score": 0.9,
                "score": 0.9,
                "false_positive": False,
                "zones": [],
                "thumbnail": "",
                "has_clip": True,
                "has_snapshot": True,
                "region": [],
                "box": [],
                "area": 0,
                "plus_id": "",
                "model_hash": "",
                "detector_type": "cpu",
                "model_type": "ssd",
                "data": {},
            }
        )

    utc_midnight = datetime(2024, 1, 1, tzinfo=UTC).timestamp()
    # end_time < start_time on the earliest row, so it ends before the first
    # period starts and is excluded, its day must not be reported
    rec("front_door", utc_midnight + 12 * 3600, 10, end=utc_midnight + 12 * 3600 - 30)

    # New York: crossing local midnight, fractional starts 1s and 0.5s
    # before local midnight, around the spring forward and fall back hours
    ny = "America/New_York"
    rec("front_door", _local_ts(ny, 2024, 3, 9, 23, 55), 600)
    rec("front_door", _local_ts(ny, 2024, 3, 10) - 1.0, 10)
    rec("front_door", _local_ts(ny, 2024, 3, 10) - 0.5, 10)
    rec("back_door", _local_ts(ny, 2024, 3, 10, 1, 58), 600)
    rec("back_door", _local_ts(ny, 2024, 3, 10, 3, 30), 600)
    rec("front_door", _local_ts(ny, 2024, 11, 2, 23, 59, 59) + 0.5, 10)
    rec("front_door", _local_ts(ny, 2024, 11, 3, 1, 30, is_dst=True), 600)
    rec("front_door", _local_ts(ny, 2024, 11, 3, 1, 30, is_dst=False), 600)
    rec("back_door", _local_ts(ny, 2024, 11, 3, 23, 58), 600)

    # a 3600s row starting 1200s before front_door's spring DST period in
    # New York, so it straddles the period start by more than
    # MAX_SEGMENT_DURATION
    spring_period_start = datetime(2024, 3, 10, 12, tzinfo=UTC).timestamp()
    rec("front_door", spring_period_start - 1200, 3600)

    # half hour and quarter hour offsets around their local midnight
    for tz_name, day in (("Asia/Kolkata", 15), ("Asia/Kathmandu", 20)):
        midnight = _local_ts(tz_name, 2024, 6, day)
        rec("side", midnight - 1.0, 10)
        rec("side", midnight - 0.5, 10)
        rec("side", midnight + 0.5, 600)
        rec("side", midnight - 300, 600)

    # UTC midnight and 3600s rows away from any period boundary
    utc_july = datetime(2024, 7, 1, tzinfo=UTC).timestamp()
    rec("front_door", utc_july - 0.5, 10)
    rec("front_door", utc_july - 1.0, 10)
    for hour in (10, 11, 23):
        rec("front_door", utc_july + 30 * 86400 + hour * 3600, 3600)

    # end_time < start_time in the middle of the period still ends after
    # period_start, so it counts on both engines just like upstream
    rec("back_door", utc_july + 60 * 86400 + 43200, 10, end=utc_july + 60 * 86400)

    # a camera that was removed from the config, not allowed for anyone
    rec(DELETED_CAMERA, datetime(2024, 5, 5, 12, tzinfo=UTC).timestamp(), 600)

    for row in recordings[1:6]:
        event(row["camera"], row["start_time"] + 1)
    event("front_door", utc_july + 30 * 86400 + 10 * 3600 + 60)

    return recordings, events


SUB_MILLISECOND_CAMERA = "edge_cam"


def sub_millisecond_rows() -> list[dict]:
    """Recordings starting a fraction of a millisecond before a boundary.

    SQLite's datetime() rounds to the nearest millisecond before truncating
    to seconds, so rows less than 0.5 ms before an hour are labeled with
    the next hour. St. John's (-3:30) puts UTC half hours on local hours.
    """
    # each row is alone in its hour bucket, so it is the MIN(start_time)
    # that labels the bucket
    utc_hour = 1700006400.0  # 2023-11-15 00:00:00 UTC
    starts = [
        1700003599.999999,
        utc_hour - 0.0004,
        utc_hour + 2 * 3600 - 0.0005,
        utc_hour + 4 * 3600 - 0.0006,
        utc_hour + 6 * 3600 - 0.000001,
        # UTC half hours, local hours in St. John's (-3:30)
        utc_hour + 8 * 3600 + 1800 - 0.0004,
        utc_hour + 10 * 3600 + 1800 - 0.000001,
        utc_hour + 12 * 3600 + 1800 - 0.0006,
    ]
    return [
        {
            "id": f"edge-{i}",
            "path": f"/media/frigate/recordings/edge/{i}.mp4",
            "camera": SUB_MILLISECOND_CAMERA,
            "start_time": start,
            "end_time": start + 10,
            "duration": 10,
            "motion": i,
            "objects": i % 2,
        }
        for i, start in enumerate(starts)
    ]


def oracle_all_recordings_summary(
    camera_list: list[str], timezone: str, *, bounded: bool = True
) -> dict[str, bool]:
    """The upstream SELECT DISTINCT day query, optionally with the start bound."""
    if not camera_list:
        return {}

    time_range = (
        Recordings.select(
            fn.MIN(Recordings.start_time).alias("min_time"),
            fn.MAX(Recordings.start_time).alias("max_time"),
        )
        .where(Recordings.camera << camera_list)
        .dicts()
        .get()
    )
    if time_range["min_time"] is None or time_range["max_time"] is None:
        return {}

    days: dict[str, bool] = {}
    for period_start, period_end, period_offset in get_dst_transitions(
        timezone, time_range["min_time"], time_range["max_time"]
    ):
        condition = (
            (Recordings.camera << camera_list)
            & (Recordings.end_time >= period_start)
            & (Recordings.start_time <= period_end)
        )
        if bounded:
            condition &= Recordings.start_time >= period_start - MAX_SEGMENT_DURATION

        day_expr = ((Recordings.start_time + period_offset) / 86400).cast("int")
        for g in (
            Recordings.select(day_expr.alias("day_idx"))
            .where(condition)
            .distinct()
            .namedtuples()
        ):
            day = (date(1970, 1, 1) + timedelta(days=g.day_idx)).isoformat()
            days[day] = True

    return dict(sorted(days.items()))


def oracle_recordings_summary(
    camera_name: str, timezone: str, *, bounded: bool = True
) -> list[dict]:
    """The upstream per camera hourly summary, optionally with the start bound."""
    time_range = (
        Recordings.select(
            fn.MIN(Recordings.start_time).alias("min_time"),
            fn.MAX(Recordings.start_time).alias("max_time"),
        )
        .where(Recordings.camera == camera_name)
        .dicts()
        .get()
    )
    days: dict[str, dict] = {}
    if time_range["min_time"] is None or time_range["max_time"] is None:
        return []

    for period_start, period_end, period_offset in get_dst_transitions(
        timezone, time_range["min_time"], time_range["max_time"]
    ):
        hours_offset = int(period_offset / 60 / 60)
        minutes_offset = int(period_offset / 60 - hours_offset * 60)
        hour_modifier = f"{hours_offset} hour"
        minute_modifier = f"{minutes_offset} minute"

        condition = (
            (Recordings.camera == camera_name)
            & (Recordings.end_time >= period_start)
            & (Recordings.start_time <= period_end)
        )
        if bounded:
            condition &= Recordings.start_time >= period_start - MAX_SEGMENT_DURATION

        recording_groups = (
            Recordings.select(
                fn.strftime(
                    "%Y-%m-%d %H",
                    fn.datetime(
                        fn.MIN(Recordings.start_time),
                        "unixepoch",
                        hour_modifier,
                        minute_modifier,
                    ),
                ).alias("hour"),
                fn.SUM(Recordings.duration).alias("duration"),
                fn.SUM(Recordings.motion).alias("motion"),
                fn.SUM(Recordings.objects).alias("objects"),
            )
            .where(condition)
            .group_by((Recordings.start_time + period_offset).cast("int") / 3600)
            .order_by(fn.MAX(Recordings.start_time).desc())
            .namedtuples()
        )
        event_map = {
            g.hour: g.count
            for g in Event.select(
                fn.strftime(
                    "%Y-%m-%d %H",
                    fn.datetime(
                        fn.MIN(Event.start_time),
                        "unixepoch",
                        hour_modifier,
                        minute_modifier,
                    ),
                ).alias("hour"),
                fn.COUNT(Event.id).alias("count"),
            )
            .where(Event.camera == camera_name, Event.has_clip)
            .where(
                (Event.start_time >= period_start) & (Event.start_time <= period_end)
            )
            .group_by((Event.start_time + period_offset).cast("int") / 3600)
            .namedtuples()
        }

        for group in recording_groups:
            day, hour = group.hour.split()
            events_count = event_map.get(group.hour, 0)
            hour_data = {
                "hour": hour,
                "events": events_count,
                "motion": group.motion,
                "objects": group.objects,
                "duration": round(group.duration),
            }
            if day in days:
                days[day]["events"] += events_count or 0
                days[day]["hours"].append(hour_data)
            else:
                days[day] = {
                    "events": events_count or 0,
                    "hours": [hour_data],
                    "day": day,
                }

    return list(days.values())


def summary_camera_lists() -> list[tuple[str, list[str]]]:
    """Return cameras query values and the allowed cameras they resolve to."""
    return [
        ("all", SUMMARY_ALLOWED_CAMERAS),
        ("front_door", ["front_door"]),
        ("side", ["side"]),
        ("front_door,back_door", ["front_door", "back_door"]),
        ("back_door,side,front_door", ["front_door", "back_door", "side"]),
        ("empty_cam", ["empty_cam"]),
    ]


class TestRecordingsSummaryParity(BaseTestHttp):
    """The day jump and bounded summary queries match a reference query."""

    def setUp(self):
        super().setUp([Event, Recordings])
        self.app = super().create_app()
        self.allowed_cameras = list(SUMMARY_ALLOWED_CAMERAS)

        async def mock_get_current_user(request: Request):
            return {"username": "admin", "role": "admin"}

        async def mock_get_allowed_cameras_for_filter(request: Request):
            return self.allowed_cameras

        self.app.dependency_overrides[get_current_user] = mock_get_current_user
        self.app.dependency_overrides[get_allowed_cameras_for_filter] = (
            mock_get_allowed_cameras_for_filter
        )

        recordings, events = summary_fixture()
        Recordings.insert_many(recordings).execute()
        Event.insert_many(events).execute()

    def tearDown(self):
        self.app.dependency_overrides.clear()
        super().tearDown()

    def _all_summary(self, client, cameras: str, timezone: str) -> dict:
        response = client.get(
            "/recordings/summary", params={"cameras": cameras, "timezone": timezone}
        )
        self.assertEqual(response.status_code, 200)
        return response.json()

    def test_all_recordings_summary_matches_reference(self):
        with AuthTestClient(self.app) as client:
            for timezone in SUMMARY_TIMEZONES:
                for cameras, camera_list in summary_camera_lists():
                    with self.subTest(timezone=timezone, cameras=cameras):
                        summary = self._all_summary(client, cameras, timezone)
                        self.assertEqual(
                            summary,
                            oracle_all_recordings_summary(camera_list, timezone),
                        )
                        # every fixture row that straddles a period start is
                        # on the same local day in both periods, so the days
                        # match upstream without the start bound as well
                        self.assertEqual(
                            summary,
                            oracle_all_recordings_summary(
                                camera_list, timezone, bounded=False
                            ),
                        )
                        self.assertEqual(list(summary), sorted(summary))

    def test_all_recordings_summary_hides_cameras_that_are_not_allowed(self):
        with (
            AuthTestClient(self.app) as client,
            patch(
                "frigate.api.record._recording_day_indexes",
                wraps=record_api._recording_day_indexes,
            ) as day_indexes,
        ):
            summary = self._all_summary(client, "all", "America/New_York")

        self.assertNotIn(DELETED_CAMERA_DAY, summary)
        self.assertEqual(
            summary,
            oracle_all_recordings_summary(SUMMARY_ALLOWED_CAMERAS, "America/New_York"),
        )
        # deleted_cam has rows but is not allowed, so the per camera seek runs
        self.assertTrue(day_indexes.called)
        for call in day_indexes.call_args_list:
            self.assertFalse(call.kwargs["all_cameras"])

        # it would be reported if it were allowed
        self.allowed_cameras.append(DELETED_CAMERA)
        with AuthTestClient(self.app) as client:
            self.assertIn(DELETED_CAMERA_DAY, self._all_summary(client, "all", "utc"))

    def test_all_recordings_summary_global_seek_when_every_camera_is_allowed(self):
        self.allowed_cameras.append(DELETED_CAMERA)
        camera_list = self.allowed_cameras + [DELETED_CAMERA]

        for timezone in SUMMARY_TIMEZONES:
            with (
                self.subTest(timezone=timezone),
                AuthTestClient(self.app) as client,
                patch(
                    "frigate.api.record._recording_day_indexes",
                    wraps=record_api._recording_day_indexes,
                ) as day_indexes,
            ):
                summary = self._all_summary(client, "all", timezone)
                self.assertEqual(
                    summary, oracle_all_recordings_summary(camera_list, timezone)
                )
                for call in day_indexes.call_args_list:
                    self.assertTrue(call.kwargs["all_cameras"])

    def test_all_recordings_summary_empty_inputs(self):
        with AuthTestClient(self.app) as client:
            self.assertEqual(self._all_summary(client, "empty_cam", "utc"), {})
            self.assertEqual(self._all_summary(client, "unknown_cam", "utc"), {})
            self.assertEqual(self._all_summary(client, DELETED_CAMERA, "utc"), {})

            self.allowed_cameras = []
            self.assertEqual(self._all_summary(client, "all", "utc"), {})

            self.allowed_cameras = ["front_door", "front_door"]
            self.assertEqual(
                self._all_summary(client, "all", "utc"),
                oracle_all_recordings_summary(["front_door"], "utc"),
            )

    def test_all_recordings_summary_skips_row_ending_before_the_period(self):
        with AuthTestClient(self.app) as client:
            summary = self._all_summary(client, "front_door", "utc")

        self.assertNotIn(INVERTED_ROW_DAY, summary)
        # both fractional rows before UTC midnight stay on the previous day
        self.assertIn("2024-06-30", summary)
        self.assertNotIn("2024-07-01", summary)
        self.assertIn("2024-07-31", summary)

    def test_recordings_summary_matches_reference(self):
        with AuthTestClient(self.app) as client:
            for timezone in SUMMARY_TIMEZONES:
                for camera in SUMMARY_ALLOWED_CAMERAS:
                    with self.subTest(timezone=timezone, camera=camera):
                        response = client.get(
                            f"/{camera}/recordings/summary",
                            params={"timezone": timezone},
                        )
                        self.assertEqual(response.status_code, 200)
                        self.assertEqual(
                            response.json(),
                            oracle_recordings_summary(camera, timezone),
                        )

    def test_recordings_summary_hour_scan_matches_one_grouped_query(self):
        """The hour by hour scan for SQLite returns what the single query does."""
        rng = random.Random(1)
        rows = []

        def add(start: float, count: int) -> None:
            for _ in range(count):
                duration = rng.choice([10.0, 10.005, 9.95, 0.5, 60.1])
                rows.append(
                    {
                        "id": f"scan-{len(rows)}",
                        "path": f"/scan/{len(rows)}.mp4",
                        "camera": "scan",
                        "start_time": start,
                        # some rows end before they start
                        "end_time": start + rng.choice([duration] * 9 + [-7200]),
                        "duration": duration,
                        "motion": rng.choice([None, 0, 5]),
                        "objects": rng.choice([None, 0, 2]),
                    }
                )
                start += rng.choice([duration, 900.25, 3599.9999, 3600.0])

        # a wrong clock, both DST changes of 2024, and long gaps in between
        for start in (100.0, 1710032400.0, 1712400000.0, 1728100000.0, 1730500000.0):
            add(start, 120)
        for chunk in range(0, len(rows), 100):
            Recordings.insert_many(rows[chunk : chunk + 100]).execute()

        database = Recordings._meta.database
        for timezone in (
            "utc",
            "Asia/Shanghai",
            "Asia/Kolkata",
            "Asia/Kathmandu",
            "Australia/Lord_Howe",
            "America/New_York",
            "America/St_Johns",
        ):
            periods = get_dst_transitions(
                timezone, rows[0]["start_time"], rows[-1]["start_time"]
            )
            for start, end, offset in periods:
                with self.subTest(timezone=timezone, start=start):
                    # periods with negative local times always use one query
                    start = max(start, MAX_SEGMENT_DURATION - offset)
                    expected = list(
                        record_api._grouped_hourly_recordings(
                            "scan", start, end, offset
                        )
                    )
                    self.assertEqual(
                        [
                            tuple(row)
                            for row in record_api._scan_hourly_recordings(
                                database, "scan", start, end, offset
                            )
                        ],
                        [tuple(row) for row in expected],
                    )

            with AuthTestClient(self.app) as client:
                self.allowed_cameras = ["scan"]
                response = client.get(
                    "/scan/recordings/summary", params={"timezone": timezone}
                )
            self.assertEqual(
                response.content,
                JSONResponse(content=oracle_recordings_summary("scan", timezone)).body,
            )

    def test_recordings_summary_rounding_at_the_hour(self):
        """Adding the UTC offset can round a start time up to the next hour."""
        # just before a full hour, where the sum needs a larger exponent
        starts = {
            "wrong_clock": math.nextafter(3600.0, 0),
            "wrong_clock_zero": 5e-324,
            "year_2004": math.nextafter(1073714400.0, 0),
            "year_2038": 2147482800.0 - 2**-22,
        }
        for name, start in starts.items():
            Recordings.insert_many(
                {
                    "id": f"{name}-{i}",
                    "path": f"/{name}/{i}.mp4",
                    "camera": name,
                    "start_time": start_time,
                    "end_time": start_time + 10,
                    "duration": 10,
                    "motion": 1,
                    "objects": i,
                }
                for i, start_time in enumerate((start, start + 7200))
            ).execute()

        database = Recordings._meta.database
        for name, start in starts.items():
            for offset in (0.0, 19800.0, 20700.0, 28800.0, 45900.0):
                with self.subTest(name=name, offset=offset):
                    args = (name, 700.0, start + 7200, offset)
                    if name == "wrong_clock_zero":
                        args = (name, 0.0, start + 7200, offset)
                    expected = [
                        tuple(row)
                        for row in record_api._grouped_hourly_recordings(*args)
                    ]
                    # an hour that is found again and again would never end
                    limited = Mock(execute_sql=self._limited(database.execute_sql, 20))
                    self.assertEqual(
                        [
                            tuple(row)
                            for row in record_api._scan_hourly_recordings(
                                limited, *args
                            )
                        ],
                        expected,
                    )

    def _limited(self, function, calls: int):
        """Fail after a number of calls instead of running forever."""
        remaining = iter(range(calls))

        def call(*args):
            self.assertIsNotNone(next(remaining, None), "too many queries")
            return function(*args)

        return call

    def test_recordings_summary_long_row_straddling_a_period_start(self):
        """A row longer than MAX_SEGMENT_DURATION counts only in its own period.

        Recording segments never exceed MAX_SEGMENT_DURATION, so the start
        bound changes nothing for real data. The 3600s fixture row starting
        1200s before front_door's spring DST period was also summed into that
        later period, under its offset, by the unbounded upstream query.
        """
        with AuthTestClient(self.app) as client:
            response = client.get(
                "/front_door/recordings/summary",
                params={"timezone": "America/New_York"},
            )

        summary = response.json()
        self.assertEqual(
            summary, oracle_recordings_summary("front_door", "America/New_York")
        )
        unbounded = oracle_recordings_summary(
            "front_door", "America/New_York", bounded=False
        )
        self.assertNotEqual(summary, unbounded)

        def hours(data: list[dict], day: str) -> list[str]:
            return [h["hour"] for d in data if d["day"] == day for h in d["hours"]]

        # 11:40 UTC is 06:40 EST, the unbounded query adds 07 under EDT too
        self.assertEqual(hours(summary, "2024-03-10").count("06"), 1)
        self.assertNotIn("07", hours(summary, "2024-03-10"))
        self.assertIn("07", hours(unbounded, "2024-03-10"))

        # with UTC there is a single period and no difference
        with AuthTestClient(self.app) as client:
            response = client.get("/front_door/recordings/summary")
        self.assertEqual(
            response.json(),
            oracle_recordings_summary("front_door", "utc", bounded=False),
        )

    def test_format_local_hour_matches_sqlite_datetime(self):
        database = Recordings._meta.database
        offsets = [0, -12600, -9000, -18000, 19800, 20700, 45900]
        timestamps = [
            1700003599.999999,
            1700006399.9994,
            1700006399.9995,
            1700006399.9996,
            1700006399.999999,
            1700006400.0,
            1700008199.9996,
            -0.0004,
            -0.0006,
            -86400.5,
            0.0,
        ]
        for offset in offsets:
            hours_offset = int(offset / 60 / 60)
            minutes_offset = int(offset / 60 - hours_offset * 60)
            for timestamp in timestamps:
                with self.subTest(timestamp=timestamp, offset=offset):
                    expected = database.execute_sql(
                        "SELECT strftime('%Y-%m-%d %H', "
                        "datetime(?, 'unixepoch', ?, ?))",
                        (
                            timestamp,
                            f"{hours_offset} hour",
                            f"{minutes_offset} minute",
                        ),
                    ).fetchone()[0]
                    self.assertEqual(
                        record_api._format_local_hour(
                            timestamp, hours_offset, minutes_offset
                        ),
                        expected,
                    )

        # rounding to the millisecond, not flooring, moves these to the next
        # hour, St. John's is -3:30 so the UTC half hour is a local hour
        self.assertEqual(
            record_api._format_local_hour(1700006399.9996, 0, 0), "2023-11-15 00"
        )
        self.assertEqual(
            record_api._format_local_hour(1700006399.9994, 0, 0), "2023-11-14 23"
        )
        self.assertEqual(
            record_api._format_local_hour(1700008199.9996, -3, -30),
            "2023-11-14 21",
        )

    def test_recordings_summary_sub_millisecond_and_half_hour_offsets(self):
        Recordings.insert_many(sub_millisecond_rows()).execute()
        with AuthTestClient(self.app) as client:
            for timezone in ("America/St_Johns", "utc", "Asia/Kathmandu"):
                with self.subTest(timezone=timezone):
                    response = client.get(
                        f"/{SUB_MILLISECOND_CAMERA}/recordings/summary",
                        params={"timezone": timezone},
                    )
                    self.assertEqual(response.status_code, 200)
                    # compare the raw bytes too, not only the decoded JSON
                    expected = oracle_recordings_summary(
                        SUB_MILLISECOND_CAMERA, timezone
                    )
                    self.assertEqual(response.json(), expected)
                    self.assertEqual(
                        response.content,
                        JSONResponse(content=expected).body,
                    )

    def test_day_indexes_before_the_epoch(self):
        Recordings.delete().execute()
        starts = [
            -3 * 86400 + 0.5,
            -2 * 86400 - 0.5,
            -86400 - 1.0,
            -86400 + 0.5,
            -0.5,
            0.5,
            86399.5,
            86400.5,
            2 * 86400 + 100,
        ]
        Recordings.insert_many(
            [
                {
                    "id": f"old-{i}",
                    "path": f"/old/{i}.mp4",
                    "camera": "front_door" if i % 2 else "back_door",
                    "start_time": start,
                    "end_time": start + 10,
                    "duration": 10,
                }
                for i, start in enumerate(starts)
            ]
        ).execute()
        database = Recordings._meta.database

        for offset in (0, -18000, 19800, 20700, 86400 - 1):
            period_start, period_end = min(starts), max(starts)
            # int() truncates toward zero like CAST AS INTEGER on SQLite
            expected = sorted({int((s + offset) / 86400) for s in starts})
            for cameras, all_cameras in (
                (["front_door", "back_door"], False),
                (["front_door", "back_door"], True),
            ):
                with self.subTest(offset=offset, all_cameras=all_cameras):
                    self.assertEqual(
                        sorted(
                            record_api._recording_day_indexes(
                                database,
                                cameras,
                                period_start,
                                period_end,
                                offset,
                                all_cameras=all_cameras,
                            )
                        ),
                        expected,
                    )

        self.assertEqual(record_api._recording_day_indexes(database, [], 0, 1, 0), [])
        with self.assertRaises(ValueError):
            record_api._recording_days_query(database, [], 0, 1, 0)

    def test_present_cameras_loose_index_scan(self):
        self.assertEqual(
            record_api._get_present_recording_cameras(Recordings._meta.database),
            {"front_door", "back_door", "side", DELETED_CAMERA},
        )
        Recordings.delete().execute()
        self.assertEqual(
            record_api._get_present_recording_cameras(Recordings._meta.database),
            set(),
        )

    def test_day_jump_query_plan_uses_covering_index(self):
        database = Recordings._meta.database
        sql, params = record_api._recording_days_query(
            database, ["front_door", "back_door"], 1.7e9, 1.8e9, -18000
        )
        plan = [
            row[-1]
            for row in database.execute_sql(
                f"EXPLAIN QUERY PLAN {sql}", params
            ).fetchall()
        ]
        seeks = [detail for detail in plan if "recordings" in detail]
        self.assertTrue(seeks, plan)
        self.assertTrue(any("COVERING INDEX" in detail for detail in seeks), plan)
        self.assertFalse(any(detail.startswith("SCAN r") for detail in seeks), plan)
