"""Tests for Milestone B4: cross-camera trajectory search API and query image IPC."""

import base64
import io
import os
import struct
import tempfile
import time
import unittest
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient
from PIL import Image
from playhouse.sqlite_ext import SqliteExtDatabase

from frigate.api.fastapi_app import create_fastapi_app
from frigate.comms.embeddings_updater import EmbeddingsRequestEnum
from frigate.config import FrigateConfig
from frigate.config.classification import SemanticSearchConfig
from frigate.db.sqlite import FrigateSqliteDatabase
from frigate.debug_replay import DebugReplayManager
from frigate.embeddings import EmbeddingsContext
from frigate.embeddings.embeddings import Embeddings
from frigate.embeddings.maintainer import EmbeddingMaintainer
from frigate.models import Event, Recordings, ReviewSegment, Trigger
from frigate.test.http_api.base_http_test import AuthTestClient
from frigate.test.test_vector_store_sqlite import VEC_EXTENSION_PATH

TRAJECTORY_URL = "/falconview/search/trajectory"
TRAJECTORY_MODELS = [Event, Recordings, ReviewSegment, Trigger]

EXPECTED_TOP_KEYS = {
    "mode",
    "engine",
    "elapsed_ms",
    "window",
    "total_candidates",
    "truncated",
    "disclaimer",
    "seed_event_id",
    "items",
}
EXPECTED_ITEM_KEYS = {
    "id",
    "camera",
    "label",
    "sub_label",
    "zones",
    "start_time",
    "end_time",
    "has_clip",
    "has_snapshot",
    "top_score",
    "recognized_license_plate",
    "description",
    "similarity",
    "is_seed",
    "gap_seconds",
    "camera_changed",
    "thumbnail_path",
}


def _vector(*values: float) -> bytes:
    padded = list(values) + [0.0] * (768 - len(values))
    return struct.pack("768f", *padded)


def _float_list(*values: float) -> list[float]:
    return list(values) + [0.0] * (768 - len(values))


def _make_image_bytes(fmt: str = "PNG", size: tuple[int, int] = (8, 8)) -> bytes:
    buf = io.BytesIO()
    img = Image.new("RGB", size, color=(120, 40, 200))
    img.save(buf, format=fmt)
    return buf.getvalue()


def _b64_image(fmt: str = "PNG", *, data_uri: bool = False) -> str:
    encoded = base64.b64encode(_make_image_bytes(fmt=fmt)).decode("ASCII")
    if data_uri:
        return f"data:image/{fmt.lower()};base64,{encoded}"
    return encoded


def _camera_cfg() -> dict[str, Any]:
    return {
        "ffmpeg": {
            "inputs": [{"path": "rtsp://10.0.0.1:554/video", "roles": ["detect"]}]
        },
        "detect": {"height": 1080, "width": 1920, "fps": 5},
    }


def _base_config(
    *,
    semantic_enabled: bool = True,
    db_path: str = ":memory:",
    pg_url: str | None = None,
) -> dict[str, Any]:
    cfg: dict[str, Any] = {
        "mqtt": {"host": "mqtt"},
        "cameras": {
            "front_door": _camera_cfg(),
            "driveway": _camera_cfg(),
            "side_yard": _camera_cfg(),
        },
        "auth": {
            "roles": {
                "restricted": ["front_door", "driveway"],
            }
        },
        "semantic_search": {"enabled": semantic_enabled},
    }
    if pg_url is not None:
        cfg["database"] = {"engine": "postgresql", "url": pg_url}
    else:
        cfg["database"] = {"engine": "sqlite", "path": db_path}
    return cfg


def _insert_event(
    event_id: str,
    *,
    camera: str = "front_door",
    label: str = "person",
    sub_label: str | None = None,
    start_time: float = 1700000000.0,
    end_time: float | None = None,
    zones: list[str] | None = None,
    top_score: float | None = 0.91,
    has_clip: bool = True,
    has_snapshot: bool = True,
    thumbnail: str = "",
    data: dict[str, Any] | None = None,
) -> None:
    Event.insert(
        id=event_id,
        label=label,
        sub_label=sub_label,
        camera=camera,
        start_time=start_time,
        end_time=start_time + 15.0 if end_time is None else end_time,
        top_score=top_score if top_score is not None else 0.0,
        score=top_score if top_score is not None else 0.0,
        false_positive=False,
        zones=zones if zones is not None else [],
        thumbnail=thumbnail,
        has_clip=has_clip,
        has_snapshot=has_snapshot,
        region=[0, 0, 1, 1],
        box=[0, 0, 1, 1],
        area=100,
        retain_indefinitely=False,
        ratio=1.0,
        plus_id="",
        model_hash="",
        detector_type="cpu",
        model_type="ssd",
        data=data if data is not None else {},
    ).execute()


def _create_sqlite_app_db(db_path: str) -> FrigateSqliteDatabase:
    from peewee_migrate import Router

    mig_db = SqliteExtDatabase(db_path)
    mig_db.connect(reuse_if_open=True)
    router = Router(mig_db)
    router.run()
    mig_db.close()

    db = FrigateSqliteDatabase(
        db_path,
        load_vec_extension=bool(VEC_EXTENSION_PATH),
        autostart=False,
    )
    if VEC_EXTENSION_PATH:
        db.sqlite_vec_path = str(VEC_EXTENSION_PATH)
    db.start()
    db.bind(TRAJECTORY_MODELS)
    if VEC_EXTENSION_PATH:
        db.connect(reuse_if_open=True)
        db.create_embeddings_tables()
    return db


class TestEmbeddingsQueryIpc(unittest.TestCase):
    """Verify non-mutating embed_query_image IPC across maintainer and context."""

    def _build_maintainer(
        self, *, semantic_enabled: bool = True, embeddings: Any = None
    ) -> tuple[EmbeddingMaintainer, Any]:
        maintainer = EmbeddingMaintainer.__new__(EmbeddingMaintainer)
        maintainer.config = SimpleNamespace(
            semantic_search=SemanticSearchConfig(enabled=semantic_enabled)
        )
        maintainer.embeddings = embeddings
        maintainer.realtime_processors = []
        maintainer.post_processors = []
        maintainer.embeddings_responder = MagicMock()
        maintainer._process_requests()
        handler = maintainer.embeddings_responder.check_for_request.call_args[0][0]
        return maintainer, handler

    def test_enum_contains_embed_query_image(self) -> None:
        self.assertEqual(
            EmbeddingsRequestEnum.embed_query_image.value, "embed_query_image"
        )

    def test_maintainer_embed_query_image_uses_upsert_false_and_handles_errors(
        self,
    ) -> None:
        emb = MagicMock()
        emb.embed_thumbnail.return_value = _float_list(0.5, 0.5)
        _, handler = self._build_maintainer(semantic_enabled=True, embeddings=emb)

        raw_img = _make_image_bytes("PNG")
        b64_img = base64.b64encode(raw_img).decode("ASCII")
        result = handler(
            EmbeddingsRequestEnum.embed_query_image.value, {"image": b64_img}
        )

        emb.embed_thumbnail.assert_called_once_with("", raw_img, upsert=False)
        self.assertEqual(result[:2], [0.5, 0.5])

        # Invalid base64, missing key, or corrupt image returns None cleanly
        self.assertIsNone(
            handler(EmbeddingsRequestEnum.embed_query_image.value, {"image": "bad!@@"})
        )
        self.assertIsNone(handler(EmbeddingsRequestEnum.embed_query_image.value, {}))
        self.assertIsNone(
            handler(EmbeddingsRequestEnum.embed_query_image.value, {"image": 123})
        )

        emb.embed_thumbnail.side_effect = ValueError("corrupt image")
        self.assertIsNone(
            handler(EmbeddingsRequestEnum.embed_query_image.value, {"image": b64_img})
        )

    def test_maintainer_embed_query_image_disabled_returns_none(self) -> None:
        emb = MagicMock()
        _, handler = self._build_maintainer(semantic_enabled=False, embeddings=emb)
        b64_img = base64.b64encode(_make_image_bytes("PNG")).decode("ASCII")

        self.assertIsNone(
            handler(EmbeddingsRequestEnum.embed_query_image.value, {"image": b64_img})
        )
        emb.embed_thumbnail.assert_not_called()

    @unittest.skipUnless(VEC_EXTENSION_PATH, "sqlite-vec extension is not installed")
    def test_maintainer_with_real_embeddings_does_not_mutate_vec_thumbnails(
        self,
    ) -> None:
        tmp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(tmp_dir.cleanup)
        db = _create_sqlite_app_db(os.path.join(tmp_dir.name, "emb.db"))
        self.addCleanup(db.close)
        self.addCleanup(db.stop)

        db.upsert_embeddings(
            "vec_thumbnails", "thumbnail_embedding", {"existing-evt": _vector(1.0)}
        )

        real_emb = Embeddings.__new__(Embeddings)
        real_emb.config = SimpleNamespace(
            semantic_search=SemanticSearchConfig(enabled=True)
        )
        real_emb.db = db
        real_emb.image_inference_speed = MagicMock()
        real_emb.image_eps = MagicMock()
        real_emb.vision_embedding = MagicMock(return_value=[_float_list(0.25, 0.75)])

        _, handler = self._build_maintainer(semantic_enabled=True, embeddings=real_emb)

        raw_img = _make_image_bytes("JPEG")
        res = handler(
            EmbeddingsRequestEnum.embed_query_image.value,
            {"image": base64.b64encode(raw_img).decode("ASCII")},
        )
        self.assertEqual(res[:2], [0.25, 0.75])
        # Corrupt bytes through real PIL check if vision_embedding raises OSError/ValueError
        real_emb.vision_embedding.side_effect = OSError("cannot identify image")
        self.assertIsNone(
            handler(
                EmbeddingsRequestEnum.embed_query_image.value,
                {"image": base64.b64encode(b"not-an-image").decode("ASCII")},
            )
        )

        rows = db.execute_sql("SELECT id FROM vec_thumbnails").fetchall()
        self.assertEqual(rows, [("existing-evt",)])

    def test_context_helpers_round_trip_and_handle_empty_replies(self) -> None:
        context = EmbeddingsContext.__new__(EmbeddingsContext)
        context.db = MagicMock()
        context.requestor = MagicMock()

        raw_img = _make_image_bytes("PNG")
        context.requestor.send_data.return_value = _float_list(1.0, 0.25)

        emb_bytes = context.embed_query_image(raw_img)
        self.assertEqual(emb_bytes, _vector(1.0, 0.25))
        context.requestor.send_data.assert_called_with(
            "embed_query_image",
            {"image": base64.b64encode(raw_img).decode("ASCII")},
        )

        text_bytes = context.embed_query_text("red jacket")
        self.assertEqual(text_bytes, _vector(1.0, 0.25))
        context.requestor.send_data.assert_called_with("generate_search", "red jacket")

        context.db.search_embeddings.return_value = [("evt-1", 0.1)]
        self.assertEqual(
            context.search_thumbnail_vector(emb_bytes, k=50, event_ids=["evt-1"]),
            [("evt-1", 0.1)],
        )
        context.db.search_embeddings.assert_called_once_with(
            "thumbnail", emb_bytes, k=50, event_ids=["evt-1"]
        )

        for empty_reply in ("", [], None):
            context.requestor.send_data.return_value = empty_reply
            self.assertIsNone(context.embed_query_image(raw_img))
            self.assertIsNone(context.embed_query_text("red jacket"))

        self.assertIsNone(context.embed_query_image(b""))
        self.assertIsNone(context.embed_query_text(""))


class TrajectorySqliteBase(unittest.TestCase):
    """Base test case using real FrigateSqliteDatabase and real auth dependencies."""

    def setUp(self) -> None:
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp_dir.cleanup)
        self.db_path = os.path.join(self.tmp_dir.name, "test.db")
        self.db = _create_sqlite_app_db(self.db_path)
        self.addCleanup(self.db.close)
        self.addCleanup(self.db.stop)

    def _make_app(
        self,
        *,
        semantic_enabled: bool = True,
        with_embeddings: bool = True,
    ) -> Any:
        cfg = FrigateConfig(
            **_base_config(semantic_enabled=semantic_enabled, db_path=self.db_path)
        )
        embeddings: EmbeddingsContext | None = None
        if with_embeddings:
            embeddings = EmbeddingsContext.__new__(EmbeddingsContext)
            embeddings.db = self.db
            embeddings.requestor = MagicMock()

        return create_fastapi_app(
            cfg,
            self.db,
            embeddings,
            None,
            None,
            None,
            None,
            None,
            MagicMock(),
            DebugReplayManager(),
            enforce_default_admin=True,
        )


class TestTrajectoryValidationAndAuth(TrajectorySqliteBase):
    """Validate 401/403/404/400/422 contracts without mocking auth away."""

    def test_unauthenticated_returns_401_and_viewer_is_allowed(self) -> None:
        app = self._make_app(semantic_enabled=False, with_embeddings=False)
        _insert_event(
            "e-plate",
            camera="front_door",
            start_time=time.time() - 60.0,
            data={"recognized_license_plate": "XYZ999"},
        )

        with TestClient(app) as raw_client:
            unauth = raw_client.post(TRAJECTORY_URL, json={"plate": "XYZ999"})
            self.assertEqual(unauth.status_code, 401)

        with AuthTestClient(app) as client:
            anon = client.post(
                TRAJECTORY_URL,
                json={"plate": "XYZ999"},
                headers={"remote-user": "anonymous", "remote-role": "viewer"},
            )
            self.assertEqual(anon.status_code, 401)

            viewer = client.post(
                TRAJECTORY_URL,
                json={"plate": "XYZ999"},
                headers={"remote-user": "alice", "remote-role": "viewer"},
            )
            self.assertEqual(viewer.status_code, 200)
            self.assertEqual(len(viewer.json()["items"]), 1)

    def test_selector_and_window_validation_422_and_no_image_echo(self) -> None:
        app = self._make_app()
        secret_payload = "UNIQUE_BASE64_TOKEN_SHOULD_NOT_ECHO"

        with AuthTestClient(app) as client:
            for bad_body in (
                {},
                {"event_id": ""},
                {"text": "   "},
                {"event_id": "e1", "text": "person"},
                {"event_id": "e1", "image_base64": secret_payload},
                {"face": "Alice", "plate": "ABC123"},
                {"text": "car", "extra_field": True},
                {"text": "car", "after": 200.0, "before": 100.0},
                {"text": "car", "min_similarity": -0.1},
                {"text": "car", "min_similarity": 1.1},
                {"text": "car", "limit": 0},
                {"text": "car", "limit": 201},
                {"text": "car", "limit": True},
            ):
                resp = client.post(TRAJECTORY_URL, json=bad_body)
                self.assertEqual(resp.status_code, 422, bad_body)
                self.assertNotIn(secret_payload, resp.text)

            # Single-bound inverted against default window
            future_after = time.time() + 7200.0
            resp_future = client.post(
                TRAJECTORY_URL, json={"text": "car", "after": future_after}
            )
            self.assertEqual(resp_future.status_code, 422)

    def test_invalid_oversized_and_unsupported_images_rejected_without_echo(
        self,
    ) -> None:
        app = self._make_app()

        gif_buf = io.BytesIO()
        Image.new("RGB", (4, 4), color=(10, 20, 30)).save(gif_buf, format="GIF")
        gif_b64 = base64.b64encode(gif_buf.getvalue()).decode("ASCII")

        bad_b64 = "NOT_VALID_BASE64_!!!"
        corrupt_b64 = base64.b64encode(b"\xff\xd8\xff\xe0corrupt-jpeg").decode("ASCII")
        oversized_b64 = base64.b64encode(b"A" * (5 * 1024 * 1024 + 10)).decode("ASCII")

        with AuthTestClient(app) as client:
            for payload in (
                bad_b64,
                f"data:image/svg+xml;base64,{_b64_image('PNG')}",
                f"data:image/jpeg;base64,{gif_b64}",
                gif_b64,
                corrupt_b64,
                oversized_b64,
            ):
                resp = client.post(TRAJECTORY_URL, json={"image_base64": payload})
                self.assertEqual(resp.status_code, 422, payload[:40])
                self.assertNotIn(payload[:32], resp.text)

    def test_semantic_search_disabled_blocks_vector_modes_only(self) -> None:
        app = self._make_app(semantic_enabled=False, with_embeddings=False)
        _insert_event(
            "e-seed",
            camera="front_door",
            sub_label="Bob",
            start_time=time.time() - 60.0,
            data={"recognized_license_plate": "KLM456"},
        )

        with AuthTestClient(app) as client:
            for body in (
                {"event_id": "e-seed"},
                {"image_base64": _b64_image("PNG")},
                {"text": "person in red coat"},
            ):
                resp = client.post(TRAJECTORY_URL, json=body)
                self.assertEqual(resp.status_code, 400, body)
                self.assertEqual(
                    resp.json(),
                    {"success": False, "message": "Semantic search is not enabled"},
                )

            face_resp = client.post(TRAJECTORY_URL, json={"face": "bob"})
            self.assertEqual(face_resp.status_code, 200)
            self.assertEqual([i["id"] for i in face_resp.json()["items"]], ["e-seed"])

            plate_resp = client.post(TRAJECTORY_URL, json={"plate": "klm456"})
            self.assertEqual(plate_resp.status_code, 200)
            self.assertEqual([i["id"] for i in plate_resp.json()["items"]], ["e-seed"])

        # Enabled in config but embeddings context missing -> still 400
        app_missing_emb = self._make_app(semantic_enabled=True, with_embeddings=False)
        with AuthTestClient(app_missing_emb) as client:
            resp = client.post(TRAJECTORY_URL, json={"text": "car"})
            self.assertEqual(resp.status_code, 400)

    def test_text_mode_uses_lower_default_min_similarity(self) -> None:
        app = self._make_app(semantic_enabled=True, with_embeddings=True)
        _insert_event(
            "e-crossmodal", camera="front_door", start_time=time.time() - 30.0
        )
        app.embeddings.requestor.send_data.return_value = _float_list(1.0, 0.0)
        app.embeddings.search_thumbnail_vector = MagicMock(
            return_value=[("e-crossmodal", 0.75)]  # cosine sim = 0.25
        )
        self.db.search_embeddings = MagicMock(return_value=[])

        with (
            patch.object(self.db, "_vector_source", return_value=None),
            AuthTestClient(app) as client,
        ):
            # Omitting min_similarity in text mode uses 0.20 default -> accepts 0.25
            r_text = client.post(TRAJECTORY_URL, json={"text": "person in red"})
            self.assertEqual(r_text.status_code, 200, r_text.text)
            self.assertEqual(
                [i["id"] for i in r_text.json()["items"]], ["e-crossmodal"]
            )
            self.assertEqual(r_text.json()["items"][0]["similarity"], 0.25)

            # Omitting min_similarity in image mode uses 0.35 default -> rejects 0.25
            r_img = client.post(
                TRAJECTORY_URL, json={"image_base64": _b64_image("PNG")}
            )
            self.assertEqual(r_img.status_code, 200, r_img.text)
            self.assertEqual(r_img.json()["items"], [])

            # Explicit min_similarity overrides text default
            r_strict = client.post(
                TRAJECTORY_URL,
                json={"text": "person in red", "min_similarity": 0.30},
            )
            self.assertEqual(r_strict.status_code, 200)
            self.assertEqual(r_strict.json()["items"], [])


def _run_shared_mode_assertions(
    test: unittest.TestCase,
    app: Any,
    vec_db: Any,
    expected_engine: str,
    now: float,
) -> None:
    """Shared end-to-end suite executed identically against SQLite and PG16."""
    # Seed events across three cameras (front_door, driveway, side_yard)
    _insert_event(
        "evt-seed",
        camera="front_door",
        label="person",
        sub_label="Alice",
        start_time=now - 1000.0,
        zones=["porch"],
        data={"sub_label_score": 0.92, "description": "Person in blue jacket"},
    )
    _insert_event(
        "evt-hop-1",
        camera="driveway",
        label="person",
        sub_label="Bob, Alice",
        start_time=now - 900.0,
        zones=["driveway_zone"],
        data={
            "sub_label_score": 0.88,
            "recognized_license_plate": "ABC123",
            "recognized_license_plate_score": 0.95,
            "description": "Walking past driveway",
        },
    )
    _insert_event(
        "evt-hop-2",
        camera="driveway",
        label="person",
        sub_label="Alice, Charlie",
        start_time=now - 840.0,
        data={
            "sub_label_score": 0.55,
            "recognized_license_plate": "abc123",
            "description": "Near garage",
        },
    )
    _insert_event(
        "evt-unembedded",
        camera="front_door",
        label="person",
        sub_label="Bob, Alice, Charlie",
        start_time=now - 810.0,
        data={"description": "Has no thumbnail embedding"},
    )
    _insert_event(
        "evt-false-face",
        camera="front_door",
        label="person",
        sub_label="Alice Cooper",
        start_time=now - 800.0,
        data={"recognized_license_plate": "ABC1234"},
    )
    _insert_event(
        "evt-side-yard",
        camera="side_yard",
        label="person",
        sub_label="Alice",
        start_time=now - 700.0,
        data={"recognized_license_plate": "  AbC123  "},
    )
    _insert_event(
        "evt-car",
        camera="driveway",
        label="car",
        start_time=now - 600.0,
        data={"recognized_license_plate": "XYZ777"},
    )

    vec_db.upsert_embeddings(
        "vec_thumbnails",
        "thumbnail_embedding",
        {
            "evt-seed": _vector(1.0, 0.0, 0.0),
            "evt-hop-1": _vector(0.96, 0.28, 0.0),  # cos = 0.96
            "evt-hop-2": _vector(0.80, 0.60, 0.0),  # cos = 0.80
            "evt-false-face": _vector(0.0, 1.0, 0.0),  # cos = 0.0 (dissimilar)
            "evt-side-yard": _vector(0.85, 0.5268, 0.0),  # cos ~ 0.85
            "evt-car": _vector(0.90, 0.4359, 0.0),  # cos ~ 0.90 (filtered by label)
        },
    )
    vec_db.upsert_embeddings(
        "vec_descriptions",
        "description_embedding",
        {
            # evt-unembedded matches strongly via description only
            "evt-unembedded": _vector(1.0, 0.0, 0.0),
            "evt-hop-1": _vector(0.0, 1.0, 0.0),
        },
    )

    with AuthTestClient(app) as client:
        # 1. event_id mode as admin (sees all 3 cameras; evt-unembedded skipped cleanly by sqlite-vec)
        resp = client.post(
            TRAJECTORY_URL,
            json={"event_id": "evt-seed", "min_similarity": 0.7, "labels": ["person"]},
        )
        test.assertEqual(resp.status_code, 200, resp.text)
        body = resp.json()
        test.assertEqual(set(body), EXPECTED_TOP_KEYS)
        test.assertEqual(body["mode"], "event_id")
        test.assertEqual(body["engine"], expected_engine)
        test.assertEqual(body["disclaimer"], "inferred_by_appearance")
        test.assertEqual(body["seed_event_id"], "evt-seed")
        test.assertFalse(body["truncated"])
        test.assertEqual(body["total_candidates"], 6)
        test.assertEqual(
            body["window"],
            {"after": (now - 1000.0) - 7200.0, "before": (now - 1000.0) + 7200.0},
        )

        items = body["items"]
        test.assertEqual(
            [i["id"] for i in items],
            ["evt-seed", "evt-hop-1", "evt-hop-2", "evt-side-yard"],
        )
        for item in items:
            test.assertEqual(set(item), EXPECTED_ITEM_KEYS)
            test.assertEqual(
                item["thumbnail_path"], f"events/{item['id']}/thumbnail.webp"
            )

        test.assertTrue(items[0]["is_seed"])
        test.assertEqual(items[0]["similarity"], 1.0)
        test.assertIsNone(items[0]["gap_seconds"])
        test.assertFalse(items[0]["camera_changed"])

        test.assertFalse(items[1]["is_seed"])
        test.assertEqual(items[1]["gap_seconds"], 100.0)
        test.assertTrue(items[1]["camera_changed"])

        test.assertEqual(items[2]["gap_seconds"], 60.0)
        test.assertFalse(items[2]["camera_changed"])

        test.assertEqual(items[3]["gap_seconds"], 140.0)
        test.assertTrue(items[3]["camera_changed"])

        # 2. RBAC: restricted user cannot query side_yard seed (404) or see side_yard items
        restricted_headers = {"remote-user": "guard", "remote-role": "restricted"}
        r_seed = client.post(
            TRAJECTORY_URL,
            json={"event_id": "evt-side-yard"},
            headers=restricted_headers,
        )
        test.assertEqual(r_seed.status_code, 404)
        test.assertEqual(
            r_seed.json(), {"success": False, "message": "Event not found"}
        )

        r_ok = client.post(
            TRAJECTORY_URL,
            json={"event_id": "evt-seed", "min_similarity": 0.7},
            headers=restricted_headers,
        )
        test.assertEqual(r_ok.status_code, 200)
        test.assertNotIn("side_yard", [item["camera"] for item in r_ok.json()["items"]])

        # Empty camera intersection does not touch embeddings
        app.embeddings.requestor.send_data.reset_mock()
        r_empty_cam = client.post(
            TRAJECTORY_URL,
            json={"text": "blue jacket", "cameras": ["side_yard"]},
            headers=restricted_headers,
        )
        test.assertEqual(r_empty_cam.status_code, 200)
        test.assertEqual(r_empty_cam.json()["items"], [])
        test.assertEqual(r_empty_cam.json()["total_candidates"], 0)
        app.embeddings.requestor.send_data.assert_not_called()

        # 3. image_base64 mode (non-mutating IPC)
        app.embeddings.requestor.send_data.return_value = _float_list(1.0, 0.0, 0.0)
        r_img = client.post(
            TRAJECTORY_URL,
            json={
                "image_base64": _b64_image("JPEG", data_uri=True),
                "min_similarity": 0.9,
                "labels": ["person"],
            },
        )
        test.assertEqual(r_img.status_code, 200, r_img.text)
        test.assertEqual(r_img.json()["mode"], "image_base64")
        test.assertIsNone(r_img.json()["seed_event_id"])
        test.assertIn("evt-seed", [i["id"] for i in r_img.json()["items"]])
        app.embeddings.requestor.send_data.assert_called_once()
        self_call_topic = app.embeddings.requestor.send_data.call_args[0][0]
        test.assertEqual(self_call_topic, "embed_query_image")

        # 4. text mode fuses thumbnail + description using lower distance
        app.embeddings.requestor.send_data.return_value = _float_list(1.0, 0.0, 0.0)
        r_text = client.post(
            TRAJECTORY_URL,
            json={
                "text": "blue jacket",
                "min_similarity": 0.95,
                "labels": ["person"],
            },
        )
        test.assertEqual(r_text.status_code, 200, r_text.text)
        text_ids = [i["id"] for i in r_text.json()["items"]]
        # evt-unembedded matched via description_embedding (dist=0.0 -> sim=1.0)
        test.assertEqual(text_ids, ["evt-seed", "evt-hop-1", "evt-unembedded"])

        # 5. face mode (exact + comma-separated list members, case-insensitive, score filter)
        r_face = client.post(
            TRAJECTORY_URL,
            json={"face": "alice", "min_similarity": 0.8},
        )
        test.assertEqual(r_face.status_code, 200, r_face.text)
        face_items = r_face.json()["items"]
        test.assertEqual(
            [i["id"] for i in face_items],
            ["evt-seed", "evt-hop-1", "evt-unembedded", "evt-side-yard"],
        )
        # evt-hop-2 has sub_label_score=0.55 < 0.8; evt-false-face is "Alice Cooper"
        test.assertEqual(face_items[0]["similarity"], 0.92)
        test.assertEqual(face_items[2]["similarity"], 1.0)

        # 6. plate mode (case-insensitive JSONB/json_extract, exact trimmed match, score)
        r_plate = client.post(
            TRAJECTORY_URL,
            json={"plate": "abc123", "min_similarity": 0.5},
        )
        test.assertEqual(r_plate.status_code, 200, r_plate.text)
        plate_items = r_plate.json()["items"]
        test.assertEqual(
            [i["id"] for i in plate_items],
            ["evt-hop-1", "evt-hop-2", "evt-side-yard"],
        )
        test.assertEqual(plate_items[0]["similarity"], 0.95)
        test.assertEqual(plate_items[1]["similarity"], 1.0)
        test.assertEqual(plate_items[0]["recognized_license_plate"], "ABC123")


class TestTrajectoryModesAndSqliteEndToEnd(TrajectorySqliteBase):
    """End-to-end tests on SQLite + sqlite-vec covering all modes and edge cases."""

    @unittest.skipUnless(VEC_EXTENSION_PATH, "sqlite-vec extension is not installed")
    def test_all_modes_and_rbac_sqlite_end_to_end(self) -> None:
        app = self._make_app()
        _run_shared_mode_assertions(self, app, self.db, "sqlite", time.time())

    @unittest.skipUnless(VEC_EXTENSION_PATH, "sqlite-vec extension is not installed")
    def test_event_id_fallback_embeds_thumbnail_without_upserting(self) -> None:
        now = time.time()
        app = self._make_app()
        thumb_b64 = _b64_image("JPEG")
        _insert_event(
            "evt-no-vec-seed",
            camera="front_door",
            start_time=now - 100.0,
            thumbnail=thumb_b64,
        )
        _insert_event("evt-match", camera="driveway", start_time=now - 50.0)
        self.db.upsert_embeddings(
            "vec_thumbnails",
            "thumbnail_embedding",
            {"evt-match": _vector(1.0, 0.0)},
        )

        app.embeddings.requestor.send_data.return_value = _float_list(1.0, 0.0)

        with AuthTestClient(app) as client:
            resp = client.post(TRAJECTORY_URL, json={"event_id": "evt-no-vec-seed"})

        self.assertEqual(resp.status_code, 200, resp.text)
        self.assertEqual(
            [i["id"] for i in resp.json()["items"]], ["evt-no-vec-seed", "evt-match"]
        )
        app.embeddings.requestor.send_data.assert_called_once_with(
            "embed_query_image", {"image": thumb_b64}
        )
        # Seed was NOT inserted into vec_thumbnails
        self.assertIsNone(self.db.get_embedding("thumbnail", "evt-no-vec-seed"))

    @unittest.skipUnless(VEC_EXTENSION_PATH, "sqlite-vec extension is not installed")
    def test_event_id_missing_thumbnail_and_outside_window(self) -> None:
        now = time.time()
        app = self._make_app()
        _insert_event("evt-bare", camera="front_door", start_time=now - 100.0)

        with AuthTestClient(app) as client:
            # Inside window -> seed still retained
            resp_in = client.post(TRAJECTORY_URL, json={"event_id": "evt-bare"})
            self.assertEqual(resp_in.status_code, 200)
            self.assertEqual([i["id"] for i in resp_in.json()["items"]], ["evt-bare"])

            # Filtered to driveway -> seed not in candidates -> empty items
            resp_out = client.post(
                TRAJECTORY_URL,
                json={"event_id": "evt-bare", "cameras": ["driveway"]},
            )
            self.assertEqual(resp_out.status_code, 200)
            self.assertEqual(resp_out.json()["items"], [])

    @unittest.skipUnless(VEC_EXTENSION_PATH, "sqlite-vec extension is not installed")
    def test_large_candidate_set_truncation_and_top_k_chronological_sort(self) -> None:
        now = time.time()
        app = self._make_app()
        rows = [
            {
                "id": f"bulk-{i:04d}",
                "label": "person",
                "sub_label": None,
                "camera": "front_door" if i % 2 == 0 else "driveway",
                "start_time": now - 10000.0 + i,
                "end_time": now - 9990.0 + i,
                "top_score": 0.9,
                "score": 0.9,
                "false_positive": False,
                "zones": [],
                "thumbnail": "",
                "has_clip": True,
                "has_snapshot": True,
                "region": [0, 0, 1, 1],
                "box": [0, 0, 1, 1],
                "area": 100,
                "retain_indefinitely": False,
                "ratio": 1.0,
                "plus_id": "",
                "model_hash": "",
                "detector_type": "cpu",
                "model_type": "ssd",
                "data": {},
            }
            for i in range(5005)
        ]
        for start in range(0, len(rows), 500):
            Event.insert_many(rows[start : start + 500]).execute()

        # Insert 1200 vectors (some in candidate set, some outside 5000 newest)
        vecs = {f"bulk-{i:04d}": _vector(0.0, 1.0) for i in range(3800, 5000)}
        vecs["bulk-0002"] = _vector(1.0, 0.0)  # outside 5000 newest (0005..5004)
        vecs["bulk-4990"] = _vector(1.0, 0.0)
        vecs["bulk-4200"] = _vector(0.98, 0.05)
        vecs["bulk-4800"] = _vector(0.95, 0.1)
        self.db.upsert_embeddings("vec_thumbnails", "thumbnail_embedding", vecs)

        app.embeddings.requestor.send_data.return_value = _float_list(1.0, 0.0)

        with AuthTestClient(app) as client:
            resp = client.post(
                TRAJECTORY_URL,
                json={
                    "text": "person",
                    "after": now - 11000.0,
                    "before": now,
                    "min_similarity": 0.9,
                    "limit": 2,
                },
            )

        self.assertEqual(resp.status_code, 200, resp.text)
        body = resp.json()
        self.assertTrue(body["truncated"])
        self.assertEqual(body["total_candidates"], 5000)
        # Top 2 by similarity are bulk-4990 (1.0) and bulk-4200 (~0.9987),
        # returned sorted chronologically ascending: bulk-4200 then bulk-4990.
        self.assertEqual([i["id"] for i in body["items"]], ["bulk-4200", "bulk-4990"])

    def test_face_glob_metacharacters_are_escaped_on_sqlite(self) -> None:
        now = time.time()
        app = self._make_app(semantic_enabled=False, with_embeddings=False)
        _insert_event(
            "e-lit", camera="front_door", sub_label="a*b, Bob", start_time=now - 10
        )
        _insert_event(
            "e-other", camera="front_door", sub_label="axb, Bob", start_time=now - 5
        )

        with AuthTestClient(app) as client:
            resp = client.post(TRAJECTORY_URL, json={"face": "a*b"})

        self.assertEqual(resp.status_code, 200)
        self.assertEqual([i["id"] for i in resp.json()["items"]], ["e-lit"])


PG_TEST_URL = os.environ.get("FRIGATE_TEST_DB_URL")

if PG_TEST_URL:
    from frigate.test.test_postgres_integration import PostgresTestCase

    class TestTrajectoryPostgresParity(PostgresTestCase):
        """Run trajectory search end-to-end against live PostgreSQL 16 + pgvector."""

        def _make_pg_app(self) -> Any:
            cfg = FrigateConfig(
                **_base_config(semantic_enabled=True, pg_url=PG_TEST_URL)
            )
            embeddings = EmbeddingsContext.__new__(EmbeddingsContext)
            embeddings.db = self.db
            embeddings.requestor = MagicMock()
            return create_fastapi_app(
                cfg,
                self.db,
                embeddings,
                None,
                None,
                None,
                None,
                None,
                MagicMock(),
                DebugReplayManager(),
                enforce_default_admin=True,
            )

        def setUp(self) -> None:
            super().setUp()
            self.db.drop_embeddings_tables()
            self.db.create_embeddings_tables()

        def test_all_modes_and_rbac_postgres_end_to_end(self) -> None:
            app = self._make_pg_app()
            _run_shared_mode_assertions(self, app, self.db, "postgresql", time.time())

        def test_face_glob_metacharacters_and_json_nulls_postgres(self) -> None:
            now = time.time()
            app = self._make_pg_app()
            _insert_event(
                "e-lit",
                camera="front_door",
                sub_label="a*b, Bob",
                start_time=now - 20,
                data={"recognized_license_plate": None},
            )
            _insert_event(
                "e-other",
                camera="front_door",
                sub_label="axb, Bob",
                start_time=now - 10,
                data={},
            )

            with AuthTestClient(app) as client:
                face_resp = client.post(TRAJECTORY_URL, json={"face": "a*b"})
                self.assertEqual(face_resp.status_code, 200)
                self.assertEqual(
                    [i["id"] for i in face_resp.json()["items"]], ["e-lit"]
                )

                plate_resp = client.post(TRAJECTORY_URL, json={"plate": "none"})
                self.assertEqual(plate_resp.status_code, 200)
                self.assertEqual(plate_resp.json()["items"], [])

        def test_truncation_5000_candidates_postgres(self) -> None:
            now = time.time()
            app = self._make_pg_app()
            rows = [
                {
                    "id": f"pg-{i:04d}",
                    "label": "person",
                    "sub_label": None,
                    "camera": "front_door" if i % 2 == 0 else "driveway",
                    "start_time": now - 10000.0 + i,
                    "end_time": now - 9990.0 + i,
                    "top_score": 0.9,
                    "score": 0.9,
                    "false_positive": False,
                    "zones": [],
                    "thumbnail": "",
                    "has_clip": True,
                    "has_snapshot": True,
                    "region": [0, 0, 1, 1],
                    "box": [0, 0, 1, 1],
                    "area": 100,
                    "retain_indefinitely": False,
                    "ratio": 1.0,
                    "plus_id": "",
                    "model_hash": "",
                    "detector_type": "cpu",
                    "model_type": "ssd",
                    "data": {},
                }
                for i in range(5005)
            ]
            for start in range(0, len(rows), 500):
                Event.insert_many(rows[start : start + 500]).execute()

            self.db.upsert_embeddings(
                "vec_thumbnails",
                "thumbnail_embedding",
                {
                    "pg-0002": _vector(1.0, 0.0),  # outside 5000 newest (0005..5004)
                    "pg-4990": _vector(1.0, 0.0),
                    "pg-4200": _vector(0.98, 0.05),
                },
            )
            app.embeddings.requestor.send_data.return_value = _float_list(1.0, 0.0)

            with AuthTestClient(app) as client:
                resp = client.post(
                    TRAJECTORY_URL,
                    json={
                        "text": "person",
                        "after": now - 11000.0,
                        "before": now,
                        "min_similarity": 0.9,
                        "limit": 5,
                    },
                )

            self.assertEqual(resp.status_code, 200, resp.text)
            body = resp.json()
            self.assertTrue(body["truncated"])
            self.assertEqual(body["total_candidates"], 5000)
            self.assertEqual([i["id"] for i in body["items"]], ["pg-4200", "pg-4990"])


if __name__ == "__main__":
    unittest.main()
