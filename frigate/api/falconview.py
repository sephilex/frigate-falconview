"""FalconView system endpoints: restart state, telemetry and model control.

Every route is a plain sync function, so FastAPI runs it on a worker thread
and the database, file and embeddings IPC calls never block the event loop.
"""

import logging
import os
import shutil
import sqlite3
import time
from enum import Enum
from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from peewee import DatabaseError, InterfaceError, fn
from playhouse.pool import PooledDatabase

from frigate.api.auth import require_role
from frigate.api.defs.tags import Tags
from frigate.config import FrigateConfig
from frigate.config.classification import SemanticSearchModelEnum
from frigate.config.database import DatabaseEngineEnum
from frigate.const import CONFIG_DIR, RECORD_DIR, REPLAY_CAMERA_PREFIX
from frigate.db.maintenance import read_last_vacuum_at
from frigate.embeddings import EmbeddingsContext
from frigate.embeddings.embeddings import (
    TEXT_MODEL_IDLE_UNLOAD_DISABLED,
    TEXT_MODEL_NOT_SUPPORTED,
    TEXT_MODEL_SEMANTIC_SEARCH_DISABLED,
)
from frigate.models import Recordings
from frigate.util.restart_state import RestartStateTracker, default_restart_state

logger = logging.getLogger(__name__)

router = APIRouter(tags=[Tags.falconview])

DAY_SECONDS = 86400
# Recordings.segment_size is stored in MiB
MIB = 1 << 20

AUTO_VACUUM_MODES = {0: "none", 1: "full", 2: "incremental"}

UNLOAD_MESSAGES = {
    TEXT_MODEL_SEMANTIC_SEARCH_DISABLED: "Semantic search is not enabled",
    TEXT_MODEL_IDLE_UNLOAD_DISABLED: (
        "Text model unloading needs semantic_search.text_model_idle_unload "
        "to be greater than 0"
    ),
    TEXT_MODEL_NOT_SUPPORTED: (
        "The configured semantic search model does not support unloading the text model"
    ),
}


def _restart_state_snapshot(request: Request) -> dict[str, Any]:
    tracker: RestartStateTracker | None = getattr(request.app, "restart_state", None)

    if tracker is None:
        return default_restart_state()

    return tracker.snapshot()


def _sqlite_telemetry(config: FrigateConfig, database: Any) -> dict[str, Any]:
    """Collect SQLite health without writing or taking a write lock."""
    db_path = config.database.path
    freelist_ratio: float | None = None
    auto_vacuum_mode: str | None = None

    try:
        db_size_bytes: int | None = os.path.getsize(db_path)
    except OSError:
        db_size_bytes = None

    if database is not None:
        # the table-valued pragma functions keep this a SELECT, which a queue
        # database runs on the calling thread instead of its writer queue
        try:
            row = database.execute_sql(
                "SELECT (SELECT freelist_count FROM pragma_freelist_count()), "
                "(SELECT page_count FROM pragma_page_count()), "
                "(SELECT auto_vacuum FROM pragma_auto_vacuum())"
            ).fetchone()
        except (DatabaseError, InterfaceError, sqlite3.Error):
            # a locked or busy database must not fail the whole telemetry
            logger.debug("Unable to read SQLite page statistics")
            row = None

        if row is not None:
            freelist_count, page_count, auto_vacuum = row

            if page_count:
                freelist_ratio = float(freelist_count) / float(page_count)
            elif page_count == 0:
                freelist_ratio = 0.0

            if auto_vacuum is not None:
                auto_vacuum_mode = AUTO_VACUUM_MODES.get(int(auto_vacuum))

    return {
        "cache_size_mb": config.database.sqlite.cache_size_mb,
        "last_vacuum_at": read_last_vacuum_at(CONFIG_DIR),
        "freelist_ratio": freelist_ratio,
        "auto_vacuum_mode": auto_vacuum_mode,
        "db_size_bytes": db_size_bytes,
    }


def _postgresql_telemetry(config: FrigateConfig, database: Any) -> dict[str, Any]:
    """Read the API connection pool counters, this never queries PostgreSQL."""
    pool = config.database.pool
    max_connections: int | None = None
    in_use_connections: int | None = None

    if isinstance(database, PooledDatabase):
        max_connections = getattr(database, "_max_connections", None)
        in_use = getattr(database, "_in_use", None)

        if in_use is not None:
            in_use_connections = len(in_use)

    return {
        "max_connections": max_connections,
        "in_use_connections": in_use_connections,
        "hnsw_ef_search": pool.hnsw_ef_search,
        "statement_timeout_ms": pool.statement_timeout_ms,
        "maintenance_statement_timeout_ms": pool.maintenance_statement_timeout_ms,
    }


def _database_telemetry(config: FrigateConfig, database: Any) -> dict[str, Any]:
    engine = config.database.engine
    is_postgres = engine == DatabaseEngineEnum.postgresql

    return {
        "engine": engine.value,
        "sqlite": None if is_postgres else _sqlite_telemetry(config, database),
        "postgresql": _postgresql_telemetry(config, database) if is_postgres else None,
    }


def _recorded_cameras(config: FrigateConfig) -> list[str]:
    return [
        camera
        for camera in config.cameras.keys()
        if not camera.startswith(REPLAY_CAMERA_PREFIX)
    ]


def _recordings_bytes() -> int | None:
    """Return the size of every recording segment in the database."""
    # the query only touches segment_size, so it is answered from the
    # (camera, segment_size) index without reading the table rows, the same
    # sum /recordings/storage computes per camera
    try:
        total_mib = (
            Recordings.select(fn.SUM(Recordings.segment_size))
            .where(Recordings.segment_size > 0)
            .scalar()
        )
    except (DatabaseError, InterfaceError, sqlite3.Error):
        logger.warning("Unable to sum the recordings size")
        return None

    return int(round(float(total_mib or 0) * MIB))


def daily_bytes_query(cameras: list[str], now: float) -> Any:
    """Build the query summing the MiB each camera recorded in the last day.

    The camera and start_time bounds let both engines seek the
    (camera, start_time) recordings indexes instead of scanning the table.

    Args:
        cameras: Cameras to sum, must not be empty
        now: Current UTC timestamp

    Returns:
        A peewee query yielding (camera, MiB) tuples
    """
    return (
        Recordings.select(
            Recordings.camera, fn.SUM(Recordings.segment_size).alias("mib")
        )
        .where(
            Recordings.camera.in_(cameras),
            Recordings.start_time >= now - DAY_SECONDS,
        )
        .group_by(Recordings.camera)
        .tuples()
    )


def _daily_bytes_by_camera(cameras: list[str], now: float) -> dict[str, int] | None:
    """Return the bytes each camera recorded over the last 24 hours."""
    if not cameras:
        return {}

    try:
        rows = list(daily_bytes_query(cameras, now))
    except (DatabaseError, InterfaceError, sqlite3.Error):
        logger.warning("Unable to sum the recordings of the last day")
        return None

    daily = dict.fromkeys(cameras, 0)

    for camera, mib in rows:
        daily[camera] = int(round(float(mib or 0) * MIB))

    return daily


def _storage_telemetry(config: FrigateConfig) -> dict[str, Any]:
    total_bytes: int | None = None
    free_bytes: int | None = None

    try:
        usage = shutil.disk_usage(RECORD_DIR)
    except OSError:
        usage = None

    if usage is not None:
        total_bytes = usage.total
        free_bytes = usage.free

    daily = _daily_bytes_by_camera(_recorded_cameras(config), time.time())
    daily_total = sum(daily.values()) if daily else 0
    estimated_days_remaining: float | None = None

    if daily is not None and daily_total > 0 and free_bytes is not None:
        estimated_days_remaining = round(free_bytes / daily_total, 2)

    return {
        "recordings_bytes": _recordings_bytes(),
        "total_bytes": total_bytes,
        "free_bytes": free_bytes,
        "per_camera_daily_bytes": daily if daily is not None else {},
        "estimated_days_remaining": estimated_days_remaining,
    }


def _optional_bool(value: Any) -> bool | None:
    return value if isinstance(value, bool) else None


def _optional_float(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None

    return float(value)


def _semantic_text_model(
    config: FrigateConfig, embeddings: EmbeddingsContext | None
) -> dict[str, Any]:
    semantic_search = config.semantic_search
    model = semantic_search.model
    result: dict[str, Any] = {
        "enabled": semantic_search.enabled,
        # a GenAI provider name when semantic search embeds through GenAI
        "model": model.value if isinstance(model, SemanticSearchModelEnum) else model,
        "model_size": semantic_search.model_size.value,
        "idle_unload_seconds": semantic_search.text_model_idle_unload,
        "supported": None,
        "loaded": None,
        "idle_seconds": None,
    }

    if not semantic_search.enabled:
        result["supported"] = False
        return result

    if embeddings is None:
        return result

    # None when the embeddings process is busy, the fields then stay null
    status = embeddings.get_text_model_status()

    if status is not None:
        result["supported"] = _optional_bool(status.get("supported"))
        result["loaded"] = _optional_bool(status.get("loaded"))
        result["idle_seconds"] = _optional_float(status.get("idle_seconds"))

    return result


def _optional_str(value: Any) -> str | None:
    if value is None:
        return None

    if isinstance(value, Enum):
        return str(value.value)

    return str(value)


def _detectors_telemetry(config: FrigateConfig) -> dict[str, dict[str, Any]]:
    """Summarize each detector without model paths or connection settings."""
    configured: dict[str, dict[str, Any]] = {}

    for name, detector in config.detectors.items():
        model = getattr(detector, "model", None) or config.model
        configured[name] = {
            "type": _optional_str(getattr(detector, "type", None)),
            "device": _optional_str(getattr(detector, "device", None)),
            "model_type": _optional_str(getattr(model, "model_type", None)),
        }

    return configured


@router.get(
    "/falconview/system/restart-state",
    dependencies=[Depends(require_role(["admin"]))],
    summary="Pending restart state",
    description="Config changes saved since startup that wait for a restart, "
    "and whether the config file was edited outside the API.",
)
def get_restart_state(request: Request) -> JSONResponse:
    """Return the restart state tracked since this Frigate process started."""
    return JSONResponse(content=_restart_state_snapshot(request))


@router.get(
    "/falconview/system/telemetry",
    dependencies=[Depends(require_role(["admin"]))],
    summary="System telemetry",
    description="Restart state, database, storage, memory and detector "
    "telemetry. The structure is the same for SQLite and PostgreSQL, values "
    "that are unavailable are null.",
)
def get_system_telemetry(request: Request) -> JSONResponse:
    """Return the FalconView system telemetry."""
    config: FrigateConfig = request.app.frigate_config
    database = getattr(request.app, "frigate_database", None)

    return JSONResponse(
        content={
            "restart_state": _restart_state_snapshot(request),
            "database": _database_telemetry(config, database),
            "storage": _storage_telemetry(config),
            "memory": {
                "malloc_arena_max": os.environ.get("MALLOC_ARENA_MAX"),
                "semantic_text_model": _semantic_text_model(
                    config, getattr(request.app, "embeddings", None)
                ),
            },
            "detectors": {
                "cpu_affinity_env": os.environ.get("FRIGATE_DETECTOR_CPU_AFFINITY"),
                "configured": _detectors_telemetry(config),
            },
        }
    )


def _unload_response(
    success: bool, unloaded: bool, loaded: bool | None, message: str
) -> JSONResponse:
    return JSONResponse(
        content={
            "success": success,
            "unloaded": unloaded,
            "loaded": loaded,
            "message": message,
        }
    )


@router.post(
    "/falconview/embeddings/text-model/unload",
    dependencies=[Depends(require_role(["admin"]))],
    summary="Unload the semantic search text model",
    description="Release the semantic search text model now. It loads again "
    "on the next text search. Always answers 200, success is false when the "
    "model can't be unloaded.",
)
def unload_text_model(request: Request) -> JSONResponse:
    """Unload the semantic search text model on demand."""
    config: FrigateConfig = request.app.frigate_config

    if not config.semantic_search.enabled:
        return _unload_response(
            False, False, None, UNLOAD_MESSAGES[TEXT_MODEL_SEMANTIC_SEARCH_DISABLED]
        )

    embeddings: EmbeddingsContext | None = getattr(request.app, "embeddings", None)

    if embeddings is None:
        return _unload_response(
            False, False, None, "The embeddings process is not available"
        )

    result = embeddings.unload_text_model()

    if result is None:
        return _unload_response(
            False, False, None, "The embeddings process is busy, try again"
        )

    reason = result.get("reason")

    if reason is not None:
        return _unload_response(
            False,
            False,
            _optional_bool(result.get("loaded")),
            UNLOAD_MESSAGES.get(str(reason), "The text model can't be unloaded"),
        )

    unloaded = result.get("unloaded") is True

    if unloaded:
        logger.info("Unloaded the semantic search text model on request")

    return _unload_response(
        True,
        unloaded,
        _optional_bool(result.get("loaded")),
        "Text model unloaded" if unloaded else "Text model is not loaded",
    )
