"""FalconView cross-camera trajectory search endpoint.

Every route is a plain sync function, so FastAPI runs it on a worker thread
and database and embeddings IPC calls never block the event loop.
"""

import base64
import binascii
import io
import logging
import math
import operator
import re
import time
from collections.abc import Callable, Coroutine
from functools import reduce
from typing import Any, Literal, cast

from fastapi import APIRouter, Depends, Request, Response
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from peewee import Expression, fn
from PIL import Image, UnidentifiedImageError
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictInt,
    field_validator,
    model_validator,
)

from frigate.api.auth import allow_any_authenticated, get_allowed_cameras_for_filter
from frigate.api.defs.tags import Tags
from frigate.config import FrigateConfig
from frigate.db.sqlite import FrigateSqliteDatabase
from frigate.db.vector import VectorKind
from frigate.embeddings import EmbeddingsContext
from frigate.models import Event
from frigate.util.file import get_event_thumbnail_bytes

logger = logging.getLogger(__name__)

MAX_TRAJECTORY_CANDIDATES = 5000
MAX_QUERY_IMAGE_BYTES = 5 * 1024 * 1024
MAX_QUERY_IMAGE_B64_CHARS = ((MAX_QUERY_IMAGE_BYTES + 2) // 3) * 4 + 4
DEFAULT_EVENT_WINDOW_HALF_SECONDS = 7200.0
DEFAULT_LOOKBACK_SECONDS = 86400.0
DEFAULT_MIN_SIMILARITY = 0.35
DEFAULT_TEXT_MIN_SIMILARITY = 0.20
MAX_FILTER_LIST_ITEMS = 500
_SQL_CHUNK_SIZE = 500
_MIN_SEARCH_K = 100
_MAX_SEARCH_K = 500

ALLOWED_IMAGE_FORMATS = frozenset({"JPEG", "PNG", "WEBP"})
TRAJECTORY_DISCLAIMER = "inferred_by_appearance"

_DATA_URI_RE = re.compile(
    r"^data:image/(?:jpeg|jpg|png|webp);base64,(.*)$", re.IGNORECASE | re.DOTALL
)

TrajectoryMode = Literal["event_id", "image_base64", "text", "face", "plate"]


class _InvalidImageError(ValueError):
    """Raised when an uploaded query image fails format, size, or decode checks."""


def _sanitize_validation_errors(errors: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Redact image_base64 payloads from FastAPI 422 validation error responses."""
    encoded = jsonable_encoder(errors)
    sanitized: list[dict[str, Any]] = []

    for item in encoded:
        if not isinstance(item, dict):
            continue

        entry = dict(item)
        loc = entry.get("loc")
        inp = entry.get("input")

        if isinstance(inp, dict) and "image_base64" in inp:
            redacted_dict = dict(inp)
            redacted_dict["image_base64"] = "[redacted]"
            entry["input"] = redacted_dict
        elif isinstance(loc, list) and loc and loc[-1] == "image_base64":
            entry["input"] = "[redacted]"
        elif isinstance(inp, str) and len(inp) > 512:
            entry["input"] = "[redacted]"

        sanitized.append(entry)

    return sanitized


class _TrajectoryRoute(APIRoute):
    """Route wrapper that keeps image_base64 out of 422 validation echoes."""

    def get_route_handler(
        self,
    ) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        original_handler = super().get_route_handler()

        async def handler(request: Request) -> Response:
            try:
                return await original_handler(request)
            except RequestValidationError as exc:
                return JSONResponse(
                    status_code=422,
                    content={"detail": _sanitize_validation_errors(list(exc.errors()))},
                )

        return handler


router = APIRouter(tags=[Tags.falconview], route_class=_TrajectoryRoute)


class TrajectorySearchBody(BaseModel):
    """Request payload for POST /falconview/search/trajectory."""

    model_config = ConfigDict(extra="forbid")

    event_id: str | None = None
    image_base64: str | None = None
    text: str | None = None
    face: str | None = None
    plate: str | None = None
    after: float | None = None
    before: float | None = None
    cameras: list[str] | None = Field(default=None, max_length=MAX_FILTER_LIST_ITEMS)
    labels: list[str] | None = Field(default=None, max_length=MAX_FILTER_LIST_ITEMS)
    min_similarity: float | None = Field(
        default=None,
        ge=0.0,
        le=1.0,
        description="Minimum similarity [0, 1]; defaults to 0.20 for text mode and 0.35 otherwise.",
    )
    limit: StrictInt = Field(default=50, ge=1, le=200)

    @field_validator("after", "before", "min_similarity", mode="before")
    @classmethod
    def _reject_bool_numbers(cls, value: Any) -> Any:
        if isinstance(value, bool):
            raise ValueError("must be a number, not a boolean")
        return value

    @field_validator("after", "before", "min_similarity", mode="after")
    @classmethod
    def _require_finite(cls, value: float | None) -> float | None:
        if value is not None and not math.isfinite(value):
            raise ValueError("must be a finite number")
        return value

    @model_validator(mode="after")
    def _validate_selectors_and_window(self) -> "TrajectorySearchBody":
        selector_names = ("event_id", "image_base64", "text", "face", "plate")
        active: list[str] = []

        for name in selector_names:
            raw = getattr(self, name)
            if raw is None:
                continue
            stripped = raw.strip()
            if stripped:
                setattr(self, name, stripped)
                active.append(name)
            else:
                setattr(self, name, None)

        if len(active) != 1:
            raise ValueError(
                "Provide exactly one non-empty selector among event_id, "
                "image_base64, text, face, plate"
            )

        if (
            self.after is not None
            and self.before is not None
            and self.after > self.before
        ):
            raise ValueError("after must be less than or equal to before")

        return self

    @property
    def effective_min_similarity(self) -> float:
        """Return explicit threshold or mode-specific default."""
        if self.min_similarity is not None:
            return self.min_similarity
        return (
            DEFAULT_TEXT_MIN_SIMILARITY
            if self.mode == "text"
            else DEFAULT_MIN_SIMILARITY
        )

    @property
    def mode(self) -> TrajectoryMode:
        """Return the single active search mode."""
        if self.event_id is not None:
            return "event_id"
        if self.image_base64 is not None:
            return "image_base64"
        if self.text is not None:
            return "text"
        if self.face is not None:
            return "face"
        return "plate"


def _error_response(status_code: int, message: str) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content={"success": False, "message": message},
    )


def _decode_and_validate_image(encoded: str) -> bytes:
    """Strip optional data URI prefix, enforce 5 MiB limit, and verify PIL image."""
    if encoded.lower().startswith("data:"):
        match = _DATA_URI_RE.match(encoded)
        if match is None:
            raise _InvalidImageError("Unsupported image data URI")
        payload = match.group(1)
    else:
        payload = encoded

    compact = re.sub(r"\s+", "", payload)
    if not compact:
        raise _InvalidImageError("Query image payload is empty")

    if len(compact) > MAX_QUERY_IMAGE_B64_CHARS:
        raise _InvalidImageError("Query image exceeds 5 MiB limit")

    try:
        raw_bytes = base64.b64decode(compact, validate=True)
    except (ValueError, binascii.Error) as err:
        raise _InvalidImageError("Invalid base64 image payload") from err

    if not raw_bytes or len(raw_bytes) > MAX_QUERY_IMAGE_BYTES:
        raise _InvalidImageError("Query image exceeds 5 MiB limit")

    try:
        with Image.open(io.BytesIO(raw_bytes)) as img:
            img_format = img.format
            img.verify()
    except (
        UnidentifiedImageError,
        Image.DecompressionBombError,
        OSError,
        ValueError,
        SyntaxError,
        EOFError,
    ) as err:
        raise _InvalidImageError("Invalid or corrupt query image") from err

    if img_format not in ALLOWED_IMAGE_FORMATS:
        raise _InvalidImageError("Query image must be JPEG, PNG, or WEBP")

    return raw_bytes


def _glob_escape(text: str) -> str:
    """Escape SQLite GLOB / frigate_glob metacharacters for literal matching."""
    out: list[str] = []
    for ch in text:
        if ch in ("*", "?", "["):
            out.append(f"[{ch}]")
        elif ch == "]":
            out.append("[]]")
        else:
            out.append(ch)
    return "".join(out)


def _build_face_clause(face_name: str) -> Expression:
    """Match Event.sub_label case-insensitively as exact or comma-list member."""
    lowered = face_name.strip().lower()
    escaped = _glob_escape(lowered)
    sub_label_lower = fn.LOWER(Event.sub_label.cast("text"))

    clauses = [
        sub_label_lower == lowered,
        sub_label_lower % f"{escaped},*",
        sub_label_lower % f"*,{escaped}",
        sub_label_lower % f"*, {escaped}",
        sub_label_lower % f"*,{escaped},*",
        sub_label_lower % f"*, {escaped},*",
    ]
    return reduce(operator.or_, clauses)


def _build_plate_clause(plate: str) -> Expression:
    """Match Event.data['recognized_license_plate'] case-insensitively."""
    normalized = plate.strip().lower()
    plate_text = fn.LOWER(fn.TRIM(Event.data["recognized_license_plate"].cast("text")))
    return plate_text == normalized


def _extract_score(data: Any, key: str) -> float:
    """Read a normalized [0.0, 1.0] score from Event.data, defaulting to 1.0."""
    raw = data.get(key) if isinstance(data, dict) else None
    if raw is None or isinstance(raw, bool):
        return 1.0

    try:
        score = float(raw)
    except (TypeError, ValueError):
        return 1.0

    if not math.isfinite(score):
        return 1.0

    return round(max(0.0, min(1.0, score)), 4)


def _distance_to_similarity(distance: float) -> float | None:
    if isinstance(distance, bool):
        return None
    try:
        dist = float(distance)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(dist):
        return None
    return round(max(0.0, min(1.0, 1.0 - dist)), 4)


def _filter_sqlite_existing_vector_ids(
    db: FrigateSqliteDatabase, kind: VectorKind, candidate_ids: list[str]
) -> list[str]:
    """Return candidate_ids present in the SQLite vec0 table.

    sqlite-vec returns no rows if any id in a MATCH ... AND id IN (...) clause
    does not exist in the vec0 table, so candidates without stored vectors must
    be pruned beforehand in bounded chunks.
    """
    source = db._vector_source(kind)
    if source is None:
        return []

    table, _ = source
    existing: set[str] = set()

    for start in range(0, len(candidate_ids), _SQL_CHUNK_SIZE):
        chunk = candidate_ids[start : start + _SQL_CHUNK_SIZE]
        placeholders = ",".join("?" * len(chunk))
        rows = db.execute_sql(
            f"SELECT id FROM {table} WHERE id IN ({placeholders})", chunk
        ).fetchall()
        for row in rows:
            existing.add(str(row[0]))

    return [eid for eid in candidate_ids if eid in existing]


def _empty_response(
    *,
    mode: TrajectoryMode,
    engine: str,
    started_at: float,
    after: float,
    before: float,
    seed_event_id: str | None,
) -> JSONResponse:
    return JSONResponse(
        content={
            "mode": mode,
            "engine": engine,
            "elapsed_ms": round((time.monotonic() - started_at) * 1000.0, 2),
            "window": {"after": float(after), "before": float(before)},
            "total_candidates": 0,
            "truncated": False,
            "disclaimer": TRAJECTORY_DISCLAIMER,
            "seed_event_id": seed_event_id,
            "items": [],
        }
    )


def _resolve_vector_db(request: Request, embeddings: Any) -> Any:
    emb_db = getattr(embeddings, "db", None)
    if emb_db is not None and callable(getattr(emb_db, "search_embeddings", None)):
        return emb_db
    return getattr(request.app, "frigate_database", None)


def _search_kind(
    *,
    kind: VectorKind,
    query_embedding: bytes,
    k: int,
    candidate_ids: list[str],
    embeddings: EmbeddingsContext,
    vec_db: Any,
) -> list[tuple[str, float]]:
    search_ids = candidate_ids
    if (
        isinstance(vec_db, FrigateSqliteDatabase)
        and vec_db._vector_source(kind) is not None
    ):
        search_ids = _filter_sqlite_existing_vector_ids(vec_db, kind, candidate_ids)
        if not search_ids:
            return []

    if kind == "thumbnail":
        rows = embeddings.search_thumbnail_vector(
            query_embedding, k=k, event_ids=search_ids
        )
    else:
        if vec_db is None or not callable(getattr(vec_db, "search_embeddings", None)):
            return []
        rows = vec_db.search_embeddings(
            kind, query_embedding, k=k, event_ids=search_ids
        )

    return rows if isinstance(rows, list) else []


def _merge_distance_rows(
    distances_by_id: dict[str, float], rows: list[tuple[str, float]]
) -> None:
    """Keep the minimum finite distance seen for each event id."""
    for row in rows:
        if not isinstance(row, (tuple, list)) or len(row) < 2:
            continue
        eid, raw_dist = str(row[0]), row[1]
        if isinstance(raw_dist, bool):
            continue
        try:
            dist = float(raw_dist)
        except (TypeError, ValueError):
            continue
        if math.isfinite(dist):
            prev = distances_by_id.get(eid)
            if prev is None or dist < prev:
                distances_by_id[eid] = dist


def _collect_vector_similarities(
    *,
    mode: TrajectoryMode,
    body: TrajectorySearchBody,
    seed: Event | None,
    query_image_bytes: bytes | None,
    candidate_ids: list[str],
    embeddings: EmbeddingsContext,
    vec_db: Any,
) -> dict[str, float]:
    query_embedding: bytes | None = None

    if mode == "event_id":
        assert seed is not None
        if vec_db is not None and callable(getattr(vec_db, "get_embedding", None)):
            stored = vec_db.get_embedding("thumbnail", str(seed.id))
            if isinstance(stored, (bytes, bytearray)) and stored:
                query_embedding = bytes(stored)

        if query_embedding is None:
            raw_thumb = get_event_thumbnail_bytes(seed)
            if raw_thumb:
                query_embedding = embeddings.embed_query_image(raw_thumb)
    elif mode == "image_base64":
        assert query_image_bytes is not None
        query_embedding = embeddings.embed_query_image(query_image_bytes)
    else:
        assert body.text is not None
        query_embedding = embeddings.embed_query_text(body.text)

    if query_embedding is None:
        return {}

    k = min(len(candidate_ids), max(body.limit * 2, _MIN_SEARCH_K), _MAX_SEARCH_K)
    distances_by_id: dict[str, float] = {}
    if mode == "text":
        kinds: tuple[VectorKind, ...] = ("thumbnail", "description")
    else:
        kinds = ("thumbnail",)
    for kind in kinds:
        rows = _search_kind(
            kind=kind,
            query_embedding=query_embedding,
            k=k,
            candidate_ids=candidate_ids,
            embeddings=embeddings,
            vec_db=vec_db,
        )
        _merge_distance_rows(distances_by_id, rows)

    similarities: dict[str, float] = {}
    threshold = body.effective_min_similarity
    for eid, dist in distances_by_id.items():
        sim = _distance_to_similarity(dist)
        if sim is not None and sim >= threshold:
            similarities[eid] = sim

    return similarities


def _collect_sql_similarities(
    *,
    mode: Literal["face", "plate"],
    candidate_ids: list[str],
    min_similarity: float,
) -> dict[str, float]:
    score_key = (
        "sub_label_score" if mode == "face" else "recognized_license_plate_score"
    )
    similarities: dict[str, float] = {}

    for start in range(0, len(candidate_ids), _SQL_CHUNK_SIZE):
        chunk = candidate_ids[start : start + _SQL_CHUNK_SIZE]
        rows = Event.select(Event.id, Event.data).where(Event.id << chunk).tuples()
        for eid, data in rows:
            sim = _extract_score(data, score_key)
            if sim >= min_similarity:
                similarities[str(eid)] = sim

    return similarities


def _hydrate_items(
    *,
    selected_ids: list[str],
    similarities: dict[str, float],
    seed_event_id: str | None,
) -> list[dict[str, Any]]:
    if not selected_ids:
        return []

    rows = list(
        Event.select(
            Event.id,
            Event.camera,
            Event.label,
            Event.sub_label,
            Event.zones,
            Event.start_time,
            Event.end_time,
            Event.has_clip,
            Event.has_snapshot,
            Event.top_score,
            Event.data,
        )
        .where(Event.id << selected_ids)
        .dicts()
    )
    rows.sort(key=lambda row: (float(row["start_time"]), str(row["id"])))

    items: list[dict[str, Any]] = []
    prev_start: float | None = None
    prev_camera: str | None = None

    for idx, row in enumerate(rows):
        eid = str(row["id"])
        camera = str(row["camera"])
        start_time = float(row["start_time"])
        end_time = float(row["end_time"]) if row["end_time"] is not None else None
        data = row["data"] if isinstance(row["data"], dict) else {}
        raw_top_score = (
            row["top_score"] if row["top_score"] is not None else data.get("top_score")
        )
        top_score = float(raw_top_score) if raw_top_score is not None else None
        zones = row["zones"] if isinstance(row["zones"], list) else []

        if idx == 0 or prev_start is None:
            gap_seconds: float | None = None
            camera_changed = False
        else:
            gap_seconds = max(0.0, round(start_time - prev_start, 2))
            camera_changed = camera != prev_camera

        prev_start = start_time
        prev_camera = camera

        items.append(
            {
                "id": eid,
                "camera": camera,
                "label": row["label"],
                "sub_label": row["sub_label"],
                "zones": zones,
                "start_time": start_time,
                "end_time": end_time,
                "has_clip": bool(row["has_clip"]),
                "has_snapshot": bool(row["has_snapshot"]),
                "top_score": top_score,
                "recognized_license_plate": data.get("recognized_license_plate"),
                "description": data.get("description"),
                "similarity": similarities[eid],
                "is_seed": seed_event_id is not None and eid == seed_event_id,
                "gap_seconds": gap_seconds,
                "camera_changed": camera_changed,
                "thumbnail_path": f"events/{eid}/thumbnail.webp",
            }
        )

    return items


@router.post(
    "/falconview/search/trajectory",
    dependencies=[Depends(allow_any_authenticated())],
    summary="Cross-camera trajectory search",
    description=(
        "Search chronologically across cameras for matching events by seed event, "
        "uploaded image, semantic text, face sub-label, or license plate."
    ),
)
def search_trajectory(
    request: Request,
    body: TrajectorySearchBody,
    allowed_cameras: list[str] = Depends(get_allowed_cameras_for_filter),
) -> JSONResponse:
    """Find cross-camera matching events ordered into a chronological trajectory."""
    started_at = time.monotonic()
    config: FrigateConfig = request.app.frigate_config
    engine = config.database.engine.value
    mode = body.mode

    seed: Event | None = None
    seed_event_id: str | None = None
    query_image_bytes: bytes | None = None

    if mode == "event_id":
        assert body.event_id is not None
        seed = Event.get_or_none(Event.id == body.event_id)
        if seed is None or seed.camera not in allowed_cameras:
            return _error_response(404, "Event not found")
        seed_event_id = str(seed.id)
    elif mode == "image_base64":
        assert body.image_base64 is not None
        try:
            query_image_bytes = _decode_and_validate_image(body.image_base64)
        except _InvalidImageError as err:
            return _error_response(422, str(err))

    embeddings: EmbeddingsContext | None = getattr(request.app, "embeddings", None)
    if mode in ("event_id", "image_base64", "text"):
        if not config.semantic_search.enabled or embeddings is None:
            return _error_response(400, "Semantic search is not enabled")

    if mode == "event_id":
        assert seed is not None
        seed_start = float(cast(Any, seed.start_time))
        default_after = seed_start - DEFAULT_EVENT_WINDOW_HALF_SECONDS
        default_before = seed_start + DEFAULT_EVENT_WINDOW_HALF_SECONDS
    else:
        now = time.time()
        default_after = now - DEFAULT_LOOKBACK_SECONDS
        default_before = now

    after = body.after if body.after is not None else default_after
    before = body.before if body.before is not None else default_before

    if after > before:
        return _error_response(422, "after must be less than or equal to before")

    allowed_set = set(allowed_cameras)
    if body.cameras is not None:
        requested = [cam.strip() for cam in body.cameras if cam and cam.strip()]
        effective_cameras = list(
            dict.fromkeys(cam for cam in requested if cam in allowed_set)
        )
    else:
        effective_cameras = list(dict.fromkeys(allowed_cameras))

    if not effective_cameras:
        return _empty_response(
            mode=mode,
            engine=engine,
            started_at=started_at,
            after=after,
            before=before,
            seed_event_id=seed_event_id,
        )

    normalized_labels: list[str] | None = None
    if body.labels is not None:
        normalized_labels = list(
            dict.fromkeys(
                label.strip() for label in body.labels if label and label.strip()
            )
        )
        if not normalized_labels:
            return _empty_response(
                mode=mode,
                engine=engine,
                started_at=started_at,
                after=after,
                before=before,
                seed_event_id=seed_event_id,
            )

    clauses: list[Any] = [
        Event.camera << effective_cameras,
        Event.start_time >= after,
        Event.start_time <= before,
    ]
    if normalized_labels is not None:
        clauses.append(Event.label << normalized_labels)
    if mode == "face":
        assert body.face is not None
        clauses.append(_build_face_clause(body.face))
    elif mode == "plate":
        assert body.plate is not None
        clauses.append(_build_plate_clause(body.plate))

    candidate_ids = [
        str(row[0])
        for row in Event.select(Event.id)
        .where(reduce(operator.and_, clauses))
        .order_by(Event.start_time.desc(), Event.id.desc())
        .limit(MAX_TRAJECTORY_CANDIDATES + 1)
        .tuples()
    ]
    truncated = len(candidate_ids) > MAX_TRAJECTORY_CANDIDATES
    if truncated:
        candidate_ids = candidate_ids[:MAX_TRAJECTORY_CANDIDATES]

    if not candidate_ids:
        return _empty_response(
            mode=mode,
            engine=engine,
            started_at=started_at,
            after=after,
            before=before,
            seed_event_id=seed_event_id,
        )

    candidate_order = {eid: idx for idx, eid in enumerate(candidate_ids)}

    if mode == "face" or mode == "plate":
        similarities = _collect_sql_similarities(
            mode=mode,
            candidate_ids=candidate_ids,
            min_similarity=body.effective_min_similarity,
        )
    else:
        assert embeddings is not None
        vec_db = _resolve_vector_db(request, embeddings)
        similarities = _collect_vector_similarities(
            mode=mode,
            body=body,
            seed=seed,
            query_image_bytes=query_image_bytes,
            candidate_ids=candidate_ids,
            embeddings=embeddings,
            vec_db=vec_db,
        )

    if seed_event_id is not None and seed_event_id in candidate_order:
        similarities[seed_event_id] = 1.0

    ranked_ids = sorted(
        similarities,
        key=lambda eid: (
            -similarities[eid],
            -(1 if eid == seed_event_id else 0),
            candidate_order.get(eid, MAX_TRAJECTORY_CANDIDATES),
        ),
    )[: body.limit]

    items = _hydrate_items(
        selected_ids=ranked_ids,
        similarities=similarities,
        seed_event_id=seed_event_id,
    )

    return JSONResponse(
        content={
            "mode": mode,
            "engine": engine,
            "elapsed_ms": round((time.monotonic() - started_at) * 1000.0, 2),
            "window": {"after": float(after), "before": float(before)},
            "total_candidates": len(candidate_ids),
            "truncated": truncated,
            "disclaimer": TRAJECTORY_DISCLAIMER,
            "seed_event_id": seed_event_id,
            "items": items,
        }
    )
