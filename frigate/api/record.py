"""Recording APIs."""

import datetime as dt
import logging
import math
from collections.abc import Iterable
from datetime import datetime, timedelta
from functools import reduce
from itertools import pairwise
from pathlib import Path
from typing import NamedTuple
from urllib.parse import unquote

from fastapi import APIRouter, Depends, Request
from fastapi import Path as PathParam
from fastapi.responses import JSONResponse
from peewee import Database, PostgresqlDatabase, fn, operator

from frigate.api.auth import (
    allow_any_authenticated,
    get_allowed_cameras_for_filter,
    require_camera_access,
    require_role,
)
from frigate.api.defs.query.recordings_query_parameters import (
    MediaRecordingsAvailabilityQueryParams,
    MediaRecordingsSummaryQueryParams,
    RecordingsDeleteQueryParams,
)
from frigate.api.defs.response.generic_response import GenericResponse
from frigate.api.defs.tags import Tags
from frigate.const import MAX_SEGMENT_DURATION, RECORD_DIR
from frigate.models import Event, Recordings
from frigate.util.time import get_dst_transitions

logger = logging.getLogger(__name__)

router = APIRouter(tags=[Tags.recordings])

SECONDS_PER_DAY = 86400
SECONDS_PER_HOUR = 3600

# Every row fetched from SQLite waits for the GIL again, which takes longer than
# summing up an hour while the process is busy. Joining subqueries that return
# one row each gives a single row for many hours. SQLite joins at most 64.
HOURS_PER_QUERY = 24
_HOURLY_RECORDINGS_SQL = "SELECT * FROM " + ", ".join(
    f"(SELECT MIN(start_time) AS min_start_{i}, SUM(duration) AS duration_{i}, "
    f"SUM(motion) AS motion_{i}, SUM(objects) AS objects_{i} "
    "FROM recordings WHERE camera = ? AND start_time >= ? "
    "AND start_time < ? AND start_time <= ? AND end_time >= ?)"
    for i in range(HOURS_PER_QUERY)
)

# SQLite stores datetimes as milliseconds since the Julian day epoch
_SQLITE_JD_EPOCH_MS = 210866760000000.0
_UNIX_EPOCH = dt.datetime(1970, 1, 1, tzinfo=dt.UTC)


def _format_local_hour(timestamp: float, hours_offset: int, minutes_offset: int) -> str:
    """Format an epoch timestamp as 'YYYY-MM-DD HH' like SQLite datetime().

    Matches strftime('%Y-%m-%d %H', datetime(ts, 'unixepoch', 'H hour',
    'M minute')) on SQLite byte for byte. SQLite first rounds the timestamp
    to the nearest millisecond, in double precision, and only then truncates
    to seconds, so 1700006399.9996 is 2023-11-15 00:00:00 there instead of
    23:59:59 the day before.

    Args:
        timestamp: Epoch seconds
        hours_offset: Whole hours of the UTC offset, truncated toward zero
        minutes_offset: Remaining minutes of the UTC offset

    Returns:
        The local day and hour separated by a space
    """
    # same double arithmetic as the unixepoch modifier in SQLite's date.c,
    # the sum is positive for any representable date so int() floors it
    julian_ms = int(timestamp * 1000.0 + _SQLITE_JD_EPOCH_MS + 0.5)
    epoch_ms = julian_ms - int(_SQLITE_JD_EPOCH_MS)
    local = _UNIX_EPOCH + timedelta(
        milliseconds=epoch_ms, hours=hours_offset, minutes=minutes_offset
    )
    return local.strftime("%Y-%m-%d %H")


def _as_select(sql: str) -> str:
    """Wrap a WITH query in a SELECT.

    SqliteQueueDatabase sends every statement that does not start with
    SELECT to its single writer thread, so a bare WITH query would wait
    behind queued writes instead of reading on the calling thread.
    """
    return f"SELECT * FROM ({sql}) AS q"


def _get_present_recording_cameras(database: Database) -> set[str]:
    """Return every camera with at least one row in recordings.

    A recursive loose index scan jumps from one camera to the next through
    the camera index, so it reads one index entry per camera instead of
    every recording.
    """
    cursor = database.execute_sql(
        _as_select(
            "WITH RECURSIVE cams(c) AS ("
            "SELECT MIN(camera) FROM recordings "
            "UNION ALL "
            "SELECT (SELECT MIN(camera) FROM recordings WHERE camera > c) "
            "FROM cams WHERE c IS NOT NULL"
            ") SELECT c FROM cams WHERE c IS NOT NULL"
        )
    )
    return {row[0] for row in cursor.fetchall()}


def _get_recordings_time_range(
    database: Database,
    camera_list: list[str],
    *,
    all_cameras: bool = False,
) -> tuple[float | None, float | None]:
    """Return (min_start_time, max_start_time) using index endpoint seeks.

    SQLite only optimizes a single MIN or MAX aggregate without IN (...), so
    SELECT MIN(start_time), MAX(start_time) WHERE camera IN (...) scans the
    whole index. Separate LIMIT 1 seeks use O(log N) covering index lookups
    on both SQLite and PostgreSQL.
    """
    if all_cameras:
        min_row = database.execute_sql(
            "SELECT start_time FROM recordings "
            "WHERE start_time IS NOT NULL "
            "ORDER BY start_time ASC LIMIT 1"
        ).fetchone()
        if not min_row or min_row[0] is None:
            return None, None
        max_row = database.execute_sql(
            "SELECT start_time FROM recordings "
            "WHERE start_time IS NOT NULL "
            "ORDER BY start_time DESC LIMIT 1"
        ).fetchone()
        if not max_row or max_row[0] is None:
            return None, None
        return float(min_row[0]), float(max_row[0])

    if not camera_list:
        return None, None

    param = database.param
    min_time: float | None = None
    max_time: float | None = None
    for camera in dict.fromkeys(camera_list):
        min_row = database.execute_sql(
            f"SELECT start_time FROM recordings "
            f"WHERE camera = {param} AND start_time IS NOT NULL "
            f"ORDER BY start_time ASC LIMIT 1",
            (camera,),
        ).fetchone()
        if not min_row or min_row[0] is None:
            continue
        cam_min = float(min_row[0])
        max_row = database.execute_sql(
            f"SELECT start_time FROM recordings "
            f"WHERE camera = {param} AND start_time IS NOT NULL "
            f"ORDER BY start_time DESC LIMIT 1",
            (camera,),
        ).fetchone()
        cam_max = float(max_row[0]) if max_row and max_row[0] is not None else cam_min
        min_time = cam_min if min_time is None else min(min_time, cam_min)
        max_time = cam_max if max_time is None else max(max_time, cam_max)

    return min_time, max_time


def _recording_days_query(
    database: Database,
    camera_list: list[str],
    period_start: float,
    period_end: float,
    period_offset: float,
    *,
    all_cameras: bool = False,
) -> tuple[str, list[str | float]]:
    """Build the day jump query for one DST period.

    Matches SELECT DISTINCT CAST((start_time + offset) / 86400 AS INTEGER)
    over the period, restricted to recordings starting at most
    MAX_SEGMENT_DURATION before it, but jumps from one day to the next
    with one indexed LIMIT 1 seek per day instead of reading every
    recording. The day expression truncates toward zero on both engines,
    PostgreSQL rounds on an integer cast so it truncates explicitly.

    Args:
        database: Database the Recordings model is bound to
        camera_list: Cameras to include, must not be empty unless
            all_cameras is set
        period_start: Start of the period as epoch seconds
        period_end: End of the period as epoch seconds
        period_offset: UTC offset of the period in seconds
        all_cameras: Seek across every camera without a camera predicate,
            only correct when camera_list holds every camera in recordings

    Returns:
        The SQL, selecting distinct day_idx values counted from 1970-01-01
        in local time, and its parameters

    Raises:
        ValueError: When camera_list is empty and all_cameras is not set
    """
    is_postgres = isinstance(database, PostgresqlDatabase)
    param = database.param

    def day_expr() -> str:
        value = f"(r.start_time + {param}) / {SECONDS_PER_DAY}.0"
        if is_postgres:
            return f"CAST(TRUNC({value}) AS bigint)"
        return f"CAST({value} AS INTEGER)"

    def camera_filter(alias: str) -> str:
        return "" if all_cameras else f"r.camera = {alias}.camera AND "

    # lowest start_time that can fall on a later day. CAST truncates toward
    # zero, so day 0 spans two days around the epoch and a negative day ends
    # at day_idx * 86400 instead of starting there. The 1s of slack absorbs
    # floating point error, and day_expr > d.day_idx keeps the result exact
    next_day_start = (
        "(CASE WHEN d.day_idx >= 0 THEN (d.day_idx + 1) ELSE d.day_idx END"
        f" * {SECONDS_PER_DAY}.0 - {param} - 1.0)"
    )
    if is_postgres:
        next_day_start = f"CAST({next_day_start} AS double precision)"

    bounds = f"r.start_time <= {param} AND r.end_time >= {param}"
    first_seek = (
        f"SELECT {day_expr()} FROM recordings r "
        f"WHERE {camera_filter('c')}r.start_time >= {param} AND {bounds} "
        "ORDER BY r.start_time ASC LIMIT 1"
    )
    first_params: list[str | float] = [
        period_offset,
        period_start - MAX_SEGMENT_DURATION,
        period_end,
        period_start,
    ]
    next_seek = (
        f"SELECT {day_expr()} FROM recordings r "
        f"WHERE {camera_filter('d')}r.start_time >= {next_day_start} "
        f"AND {bounds} AND {day_expr()} > d.day_idx "
        "ORDER BY r.start_time ASC LIMIT 1"
    )
    next_params: list[str | float] = [
        period_offset,
        period_offset,
        period_end,
        period_start,
        period_offset,
    ]

    if all_cameras:
        sql = (
            "WITH RECURSIVE days(day_idx) AS ("
            f"SELECT ({first_seek}) "
            "UNION ALL "
            f"SELECT ({next_seek}) FROM days d WHERE d.day_idx IS NOT NULL"
            ") SELECT DISTINCT day_idx FROM days WHERE day_idx IS NOT NULL"
        )
        return _as_select(sql), [*first_params, *next_params]

    # VALUES needs at least one row
    if not camera_list:
        raise ValueError("camera_list must not be empty")

    values = ", ".join(f"({param})" for _ in camera_list)
    sql = (
        f"WITH RECURSIVE cams(camera) AS (VALUES {values}), "
        "days(camera, day_idx) AS ("
        f"SELECT c.camera, ({first_seek}) FROM cams c "
        "UNION ALL "
        f"SELECT d.camera, ({next_seek}) "
        "FROM days d WHERE d.day_idx IS NOT NULL"
        ") SELECT DISTINCT day_idx FROM days WHERE day_idx IS NOT NULL"
    )
    return _as_select(sql), [*camera_list, *first_params, *next_params]


def _recording_day_indexes(
    database: Database,
    camera_list: list[str],
    period_start: float,
    period_end: float,
    period_offset: float,
    *,
    all_cameras: bool = False,
) -> list[int]:
    """Return the local day indexes with recordings in one DST period.

    See _recording_days_query for the arguments.
    """
    if not camera_list and not all_cameras:
        return []

    sql, params = _recording_days_query(
        database,
        camera_list,
        period_start,
        period_end,
        period_offset,
        all_cameras=all_cameras,
    )
    cursor = database.execute_sql(sql, params)
    return [int(row[0]) for row in cursor.fetchall()]


@router.get("/recordings/storage", dependencies=[Depends(require_role(["admin"]))])
def get_recordings_storage_usage(request: Request):
    recording_stats = request.app.stats_emitter.get_latest_stats()["service"][
        "storage"
    ][RECORD_DIR]

    if not recording_stats:
        return JSONResponse({})

    total_mb = recording_stats["total"]

    camera_usages: dict[str, dict] = (
        request.app.storage_maintainer.calculate_camera_usages()
    )

    for camera_name in camera_usages.keys():
        if camera_usages.get(camera_name, {}).get("usage"):
            camera_usages[camera_name]["usage_percent"] = (
                camera_usages.get(camera_name, {}).get("usage", 0) / total_mb
            ) * 100

    return JSONResponse(content=camera_usages)


@router.get("/recordings/summary", dependencies=[Depends(allow_any_authenticated())])
def all_recordings_summary(
    request: Request,
    params: MediaRecordingsSummaryQueryParams = Depends(),
    allowed_cameras: list[str] = Depends(get_allowed_cameras_for_filter),
):
    """Returns true/false by day indicating if recordings exist"""

    cameras = params.cameras
    if cameras != "all":
        requested = set(unquote(cameras).split(","))
        filtered = requested.intersection(allowed_cameras)
        if not filtered:
            return JSONResponse(content={})
        camera_list = list(filtered)
    else:
        camera_list = allowed_cameras

    camera_list = list(dict.fromkeys(camera_list))
    if not camera_list:
        return JSONResponse(content={})

    database = Recordings._meta.database
    present_cameras = _get_present_recording_cameras(database)
    if not present_cameras:
        return JSONResponse(content={})

    active_cameras = [cam for cam in camera_list if cam in present_cameras]
    if not active_cameras:
        return JSONResponse(content={})

    # without a camera predicate a single seek per day covers every camera,
    # which is only correct when no other camera has recordings
    all_cameras = set(active_cameras) >= present_cameras

    min_time, max_time = _get_recordings_time_range(
        database, active_cameras, all_cameras=all_cameras
    )

    if min_time is None or max_time is None:
        return JSONResponse(content={})

    dst_periods = get_dst_transitions(params.timezone, min_time, max_time)

    days: dict[str, bool] = {}

    for period_start, period_end, period_offset in dst_periods:
        for day_idx in _recording_day_indexes(
            database,
            active_cameras,
            period_start,
            period_end,
            period_offset,
            all_cameras=all_cameras,
        ):
            day_str = (dt.date(1970, 1, 1) + dt.timedelta(days=day_idx)).isoformat()
            days[day_str] = True

    return JSONResponse(content=dict(sorted(days.items())))


class HourlyRecordings(NamedTuple):
    """Totals of the recordings that start within one local hour."""

    min_start: float
    duration: float
    motion: int | None
    objects: int | None


def _grouped_hourly_recordings(
    camera: str, period_start: float, period_end: float, offset: float
) -> Iterable[HourlyRecordings]:
    """Return the hourly totals of a period, newest first, in one query."""
    # the hour labels are formatted in Python instead of with the
    # strftime and datetime shims, which keeps the query free of
    # PARALLEL UNSAFE functions on PostgreSQL
    return (
        Recordings.select(
            fn.MIN(Recordings.start_time).alias("min_start"),
            fn.SUM(Recordings.duration).alias("duration"),
            fn.SUM(Recordings.motion).alias("motion"),
            fn.SUM(Recordings.objects).alias("objects"),
        )
        .where(
            (Recordings.camera == camera)
            & (Recordings.start_time >= period_start - MAX_SEGMENT_DURATION)
            & (Recordings.end_time >= period_start)
            & (Recordings.start_time <= period_end)
        )
        .group_by((Recordings.start_time + offset).cast("int") / SECONDS_PER_HOUR)
        .order_by(fn.MAX(Recordings.start_time).desc())
        .namedtuples()
    )


def _hour_start(hour: int, offset: float) -> float:
    """Return the earliest start time that belongs to a local hour.

    Adding the offset can round a start time right before the hour up to it, so
    the exact start of the hour is not always the smallest number that the
    grouped query assigns to it.
    """
    local_start = float(hour * SECONDS_PER_HOUR)
    start = local_start - offset
    if math.nextafter(start, -math.inf) + offset < local_start:
        return start

    before = start - 1
    while before < (middle := (before + start) / 2) < start:
        if middle + offset < local_start:
            before = middle
        else:
            start = middle
    return start


def _scan_hourly_recordings(
    database: Database,
    camera: str,
    period_start: float,
    period_end: float,
    offset: float,
) -> list[HourlyRecordings]:
    """Return the hourly totals of a period, newest first, hour by hour.

    SQLite evaluates the group expression and sorts for every single recording,
    which takes longer than reading them. The covering index is already ordered
    by start time, so summing up one range per hour needs neither. It is read
    in ascending order, which lets the disk read ahead.
    """
    lowest = period_start - MAX_SEGMENT_DURATION
    totals: list[HourlyRecordings] = []

    def oldest_hour(limit: float) -> int | None:
        """Return the local hour of the oldest recording from a time on."""
        oldest = database.execute_sql(
            "SELECT MIN(start_time) FROM recordings "
            "WHERE camera = ? AND start_time >= ? AND start_time <= ?",
            (camera, limit, period_end),
        ).fetchone()[0]
        return None if oldest is None else int(oldest + offset) // SECONDS_PER_HOUR

    hour = oldest_hour(lowest)
    while hour is not None:
        # the start of each hour in this query, then of the one after them
        starts = [_hour_start(hour + i, offset) for i in range(HOURS_PER_QUERY + 1)]
        params: list[str | float] = []
        for start, end in pairwise(starts):
            params += (camera, max(start, lowest), end, period_end, period_start)
        row = database.execute_sql(_HOURLY_RECORDINGS_SQL, params).fetchone()

        found = [HourlyRecordings(*row[i : i + 4]) for i in range(0, len(row), 4)]
        found = [hourly for hourly in found if hourly.min_start is not None]
        totals += found
        if starts[-1] > period_end:
            break
        if found:
            hour += HOURS_PER_QUERY
        else:
            # skip gaps, which can span decades after a wrong system clock
            hour = oldest_hour(starts[-1])

    totals.reverse()
    return totals


def _hourly_recordings(
    camera: str, period_start: float, period_end: float, offset: float
) -> Iterable[HourlyRecordings]:
    """Return the hourly recording totals of a period, newest first."""
    database = Recordings._meta.database
    # integer division rounds negative local times differently in SQL
    before_epoch = period_start - MAX_SEGMENT_DURATION + offset < 0
    if isinstance(database, PostgresqlDatabase) or before_epoch:
        return _grouped_hourly_recordings(camera, period_start, period_end, offset)
    return _scan_hourly_recordings(database, camera, period_start, period_end, offset)


@router.get(
    "/{camera_name}/recordings/summary", dependencies=[Depends(require_camera_access)]
)
def recordings_summary(camera_name: str, timezone: str = "utc"):
    """Returns hourly summary for recordings of given camera"""

    min_time, max_time = _get_recordings_time_range(
        Recordings._meta.database, [camera_name], all_cameras=False
    )

    days: dict[str, dict] = {}

    if min_time is None or max_time is None:
        return JSONResponse(content=list(days.values()))

    dst_periods = get_dst_transitions(timezone, min_time, max_time)

    for period_start, period_end, period_offset in dst_periods:
        hours_offset = int(period_offset / 60 / 60)
        minutes_offset = int(period_offset / 60 - hours_offset * 60)

        recording_groups = _hourly_recordings(
            camera_name, period_start, period_end, period_offset
        )

        event_groups = (
            Event.select(
                fn.MIN(Event.start_time).alias("min_start"),
                fn.COUNT(Event.id).alias("count"),
            )
            .where(Event.camera == camera_name, Event.has_clip)
            .where(
                (Event.start_time >= period_start) & (Event.start_time <= period_end)
            )
            .group_by((Event.start_time + period_offset).cast("int") / 3600)
            .namedtuples()
        )

        event_map = {
            _format_local_hour(g.min_start, hours_offset, minutes_offset): g.count
            for g in event_groups
        }

        for recording_group in recording_groups:
            hour_str = _format_local_hour(
                recording_group.min_start, hours_offset, minutes_offset
            )
            day, hour = hour_str.split()
            events_count = event_map.get(hour_str, 0)
            hour_data = {
                "hour": hour,
                "events": events_count,
                "motion": recording_group.motion,
                "objects": recording_group.objects,
                "duration": round(recording_group.duration),
            }
            if day in days:
                # merge counts if already present (edge-case at DST boundary)
                days[day]["events"] += events_count or 0
                days[day]["hours"].append(hour_data)
            else:
                days[day] = {
                    "events": events_count or 0,
                    "hours": [hour_data],
                    "day": day,
                }

    return JSONResponse(content=list(days.values()))


@router.get("/{camera_name}/recordings", dependencies=[Depends(require_camera_access)])
def recordings(
    camera_name: str,
    after: float = (datetime.now() - timedelta(hours=1)).timestamp(),
    before: float = datetime.now().timestamp(),
):
    """Return specific camera recordings between the given 'after'/'end' times. If not provided the last hour will be used"""
    recordings = (
        Recordings.select(
            Recordings.id,
            Recordings.start_time,
            Recordings.end_time,
            Recordings.segment_size,
            Recordings.motion,
            Recordings.objects,
            Recordings.motion_heatmap,
            Recordings.duration,
        )
        .where(
            Recordings.camera == camera_name,
            Recordings.start_time >= after - MAX_SEGMENT_DURATION,
            Recordings.end_time >= after,
            Recordings.start_time <= before,
        )
        .order_by(Recordings.start_time)
        .dicts()
        .iterator()
    )

    return JSONResponse(content=list(recordings))


@router.get(
    "/recordings/unavailable",
    response_model=list[dict],
    dependencies=[Depends(allow_any_authenticated())],
)
async def no_recordings(
    request: Request,
    params: MediaRecordingsAvailabilityQueryParams = Depends(),
    allowed_cameras: list[str] = Depends(get_allowed_cameras_for_filter),
):
    """Get time ranges with no recordings."""
    cameras = params.cameras
    if cameras != "all":
        requested = set(unquote(cameras).split(","))
        camera_list = list(requested.intersection(allowed_cameras))
    else:
        camera_list = list(allowed_cameras)

    if not camera_list:
        return JSONResponse(content=[])

    before = params.before or datetime.datetime.now().timestamp()
    after = (
        params.after
        or (datetime.datetime.now() - datetime.timedelta(hours=1)).timestamp()
    )
    scale = params.scale

    clauses = [
        (Recordings.start_time >= after - MAX_SEGMENT_DURATION),
        (Recordings.end_time >= after) & (Recordings.start_time <= before),
        (Recordings.camera << camera_list),
    ]

    # Get recording start times
    data: list[Recordings] = (
        Recordings.select(Recordings.start_time, Recordings.end_time)
        .where(reduce(operator.and_, clauses))
        .order_by(Recordings.start_time.asc())
        .dicts()
        .iterator()
    )

    # Convert recordings to list of (start, end) tuples, ordered by start_time
    recordings = [(r["start_time"], r["end_time"]) for r in data]

    # Merge overlapping/adjacent recordings into covered intervals. The query
    # orders by start_time, so a single pass merges them
    covered: list[tuple[float, float]] = []
    for rec_start, rec_end in recordings:
        if covered and rec_start <= covered[-1][1]:
            covered[-1] = (covered[-1][0], max(covered[-1][1], rec_end))
        else:
            covered.append((rec_start, rec_end))

    # Iterate through time segments and check if each has any recording
    no_recording_segments = []
    current = after
    current_gap_start = None
    idx = 0
    covered_count = len(covered)

    while current < before:
        segment_end = min(current + scale, before)

        # Advance past covered intervals that end before this segment begins;
        # they cannot overlap this or any later segment.
        while idx < covered_count and covered[idx][1] <= current:
            idx += 1

        # A covered interval overlaps the segment when it starts before the
        # segment ends (its end is already known to be > current).
        has_recording = idx < covered_count and covered[idx][0] < segment_end

        if not has_recording:
            # This segment has no recordings
            if current_gap_start is None:
                current_gap_start = current  # Start a new gap
        else:
            # This segment has recordings
            if current_gap_start is not None:
                # End the current gap and append it
                no_recording_segments.append(
                    {"start_time": int(current_gap_start), "end_time": int(current)}
                )
                current_gap_start = None

        current = segment_end

    # Append the last gap if it exists
    if current_gap_start is not None:
        no_recording_segments.append(
            {"start_time": int(current_gap_start), "end_time": int(before)}
        )

    return JSONResponse(content=no_recording_segments)


@router.delete(
    "/recordings/start/{start}/end/{end}",
    response_model=GenericResponse,
    dependencies=[Depends(require_role(["admin"]))],
    summary="Delete recordings",
    description="""Deletes recordings within the specified time range.
    Recordings can be filtered by cameras and kept based on motion, objects, or audio attributes.
    """,
)
async def delete_recordings(
    start: float = PathParam(..., description="Start timestamp (unix)"),
    end: float = PathParam(..., description="End timestamp (unix)"),
    params: RecordingsDeleteQueryParams = Depends(),
    allowed_cameras: list[str] = Depends(get_allowed_cameras_for_filter),
):
    """Delete recordings in the specified time range."""
    if start >= end:
        return JSONResponse(
            content={
                "success": False,
                "message": "Start time must be less than end time.",
            },
            status_code=400,
        )

    cameras = params.cameras

    if cameras != "all":
        requested = set(cameras.split(","))
        filtered = requested.intersection(allowed_cameras)

        if not filtered:
            return JSONResponse(
                content={
                    "success": False,
                    "message": "No valid cameras found in the request.",
                },
                status_code=400,
            )

        camera_list = list(filtered)
    else:
        camera_list = allowed_cameras

    # Parse keep parameter
    keep_set = set()

    if params.keep:
        keep_set = set(params.keep.split(","))

    # Build query to find overlapping recordings
    clauses = [
        (
            Recordings.start_time.between(start, end)
            | Recordings.end_time.between(start, end)
            | ((start > Recordings.start_time) & (end < Recordings.end_time))
        ),
        (Recordings.camera << camera_list),
    ]

    keep_clauses = []

    if "motion" in keep_set:
        keep_clauses.append(Recordings.motion.is_null(False) & (Recordings.motion > 0))

    if "object" in keep_set:
        keep_clauses.append(
            Recordings.objects.is_null(False) & (Recordings.objects > 0)
        )

    if "audio" in keep_set:
        keep_clauses.append(Recordings.dBFS.is_null(False))

    if keep_clauses:
        keep_condition = reduce(operator.or_, keep_clauses)
        clauses.append(~keep_condition)

    recordings_to_delete = (
        Recordings.select(Recordings.id, Recordings.path)
        .where(reduce(operator.and_, clauses))
        .dicts()
        .iterator()
    )

    recording_ids = []
    deleted_count = 0
    error_count = 0

    for recording in recordings_to_delete:
        recording_ids.append(recording["id"])

        try:
            Path(recording["path"]).unlink(missing_ok=True)
            deleted_count += 1
        except Exception as e:
            logger.error(f"Failed to delete recording file {recording['path']}: {e}")
            error_count += 1

    if recording_ids:
        max_deletes = 100000
        recording_ids_list = list(recording_ids)

        for i in range(0, len(recording_ids_list), max_deletes):
            Recordings.delete().where(
                Recordings.id << recording_ids_list[i : i + max_deletes]
            ).execute()

    message = f"Successfully deleted {deleted_count} recording(s)."

    if error_count > 0:
        message += f" {error_count} file deletion error(s) occurred."

    return JSONResponse(
        content={"success": True, "message": message},
        status_code=200,
    )
