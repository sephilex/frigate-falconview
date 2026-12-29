"""Tests for the restart state tracker, FalconView system API and text model IPC."""

import json
import os
import shutil
import sqlite3
import tempfile
import threading
import time
import unittest
from collections import namedtuple
from contextlib import contextmanager
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

import psycopg2.errors
import ruamel.yaml
from fastapi.testclient import TestClient
from peewee import OperationalError
from playhouse.pool import PooledPostgresqlDatabase

from frigate.api import falconview
from frigate.api.fastapi_app import create_fastapi_app
from frigate.config import FrigateConfig
from frigate.config.classification import SemanticSearchConfig, SemanticSearchModelEnum
from frigate.debug_replay import DebugReplayManager
from frigate.embeddings import EmbeddingsContext
from frigate.embeddings import embeddings as embeddings_module
from frigate.embeddings.embeddings import (
    TEXT_MODEL_IDLE_UNLOAD_DISABLED,
    TEXT_MODEL_NOT_SUPPORTED,
    TEXT_MODEL_SEMANTIC_SEARCH_DISABLED,
    Embeddings,
)
from frigate.embeddings.maintainer import EmbeddingMaintainer
from frigate.models import Event, Recordings, ReviewSegment
from frigate.test.const import TEST_DB
from frigate.test.http_api.base_http_test import AuthTestClient, BaseTestHttp
from frigate.test.test_memory_and_lazy_embeddings import _FakeEmbedding
from frigate.util.restart_state import (
    MAX_PENDING_CHANGES,
    RestartStateTracker,
    default_restart_state,
)

SECRET = "Sup3rSecretValue!"
DiskUsage = namedtuple("DiskUsage", ["total", "used", "free"])

SNAPSHOT_KEYS = {
    "boot_id",
    "started_at",
    "restart_required",
    "pending_changes",
    "external_config_modified",
}
SQLITE_KEYS = {
    "cache_size_mb",
    "last_vacuum_at",
    "freelist_ratio",
    "auto_vacuum_mode",
    "db_size_bytes",
}
POSTGRESQL_KEYS = {
    "max_connections",
    "in_use_connections",
    "hnsw_ef_search",
    "statement_timeout_ms",
    "maintenance_statement_timeout_ms",
}
STORAGE_KEYS = {
    "recordings_bytes",
    "total_bytes",
    "free_bytes",
    "per_camera_daily_bytes",
    "estimated_days_remaining",
}
TEXT_MODEL_KEYS = {
    "enabled",
    "model",
    "model_size",
    "idle_unload_seconds",
    "supported",
    "loaded",
    "idle_seconds",
}


def _write(path: str, text: str) -> None:
    with open(path, "w") as f:
        f.write(text)


def _bump_mtime(path: str) -> None:
    # make sure a rewrite is seen even on file systems with coarse mtimes
    stat = os.stat(path)
    os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000_000))


def assert_telemetry_shape(test: unittest.TestCase, body: dict[str, Any]) -> None:
    """Check every telemetry field name and type, shared by both engines."""
    test.assertEqual(
        set(body), {"restart_state", "database", "storage", "memory", "detectors"}
    )
    test.assertEqual(set(body["restart_state"]), SNAPSHOT_KEYS)

    database = body["database"]
    test.assertEqual(set(database), {"engine", "sqlite", "postgresql"})
    test.assertIn(database["engine"], ("sqlite", "postgresql"))

    if database["engine"] == "sqlite":
        test.assertIsNone(database["postgresql"])
        sqlite_stats = database["sqlite"]
        test.assertEqual(set(sqlite_stats), SQLITE_KEYS)
        test.assertIsInstance(sqlite_stats["cache_size_mb"], int)
        for key, kind in (
            ("last_vacuum_at", float),
            ("freelist_ratio", float),
            ("auto_vacuum_mode", str),
            ("db_size_bytes", int),
        ):
            if sqlite_stats[key] is not None:
                test.assertIsInstance(sqlite_stats[key], kind, key)
    else:
        test.assertIsNone(database["sqlite"])
        pg_stats = database["postgresql"]
        test.assertEqual(set(pg_stats), POSTGRESQL_KEYS)
        for key in POSTGRESQL_KEYS:
            if pg_stats[key] is not None:
                test.assertIsInstance(pg_stats[key], int, key)

    storage = body["storage"]
    test.assertEqual(set(storage), STORAGE_KEYS)
    for key in ("recordings_bytes", "total_bytes", "free_bytes"):
        if storage[key] is not None:
            test.assertIsInstance(storage[key], int, key)
    test.assertIsInstance(storage["per_camera_daily_bytes"], dict)
    for value in storage["per_camera_daily_bytes"].values():
        test.assertIsInstance(value, int)
    if storage["estimated_days_remaining"] is not None:
        test.assertIsInstance(storage["estimated_days_remaining"], float)

    memory = body["memory"]
    test.assertEqual(set(memory), {"malloc_arena_max", "semantic_text_model"})
    test.assertEqual(set(memory["semantic_text_model"]), TEXT_MODEL_KEYS)

    detectors = body["detectors"]
    test.assertEqual(set(detectors), {"cpu_affinity_env", "configured"})
    for summary in detectors["configured"].values():
        test.assertEqual(set(summary), {"type", "device", "model_type"})


class TestRestartStateTracker(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.path = os.path.join(self.tmp, "config.yml")
        _write(self.path, "mqtt:\n  host: mqtt\n")

    def test_initial_snapshot_is_clean(self) -> None:
        tracker = RestartStateTracker(config_file=self.path, clock=lambda: 1000.0)
        snapshot = tracker.snapshot()

        self.assertEqual(set(snapshot), SNAPSHOT_KEYS)
        self.assertEqual(snapshot["started_at"], 1000.0)
        self.assertFalse(snapshot["restart_required"])
        self.assertFalse(snapshot["external_config_modified"])
        self.assertEqual(snapshot["pending_changes"], [])
        self.assertIsInstance(snapshot["boot_id"], str)

    def test_record_pending_deduplicates_keys(self) -> None:
        now = [10.0]
        tracker = RestartStateTracker(config_file=self.path, clock=lambda: now[0])
        tracker.record_pending(["a.b", "c"], updated_by="alice", source="config_set")
        now[0] = 20.0
        tracker.record_pending(["a.b"], updated_by="bob", source="config_save")

        pending = tracker.snapshot()["pending_changes"]

        self.assertEqual([entry["key"] for entry in pending], ["c", "a.b"])
        self.assertEqual(
            pending[1],
            {
                "key": "a.b",
                "source": "config_save",
                "updated_at": 20.0,
                "updated_by": "bob",
            },
        )
        self.assertTrue(tracker.snapshot()["restart_required"])

    def test_pending_list_is_bounded(self) -> None:
        tracker = RestartStateTracker(config_file=self.path)
        tracker.record_pending(
            (f"key{i}" for i in range(MAX_PENDING_CHANGES + 10)), None, "config_set"
        )

        pending = tracker.snapshot()["pending_changes"]

        self.assertEqual(len(pending), MAX_PENDING_CHANGES)
        self.assertEqual(pending[-1]["key"], f"key{MAX_PENDING_CHANGES + 9}")

    def test_external_edit_is_detected(self) -> None:
        tracker = RestartStateTracker(config_file=self.path)
        _write(self.path, "mqtt:\n  host: other\n")
        _bump_mtime(self.path)

        snapshot = tracker.snapshot()

        self.assertTrue(snapshot["external_config_modified"])
        self.assertTrue(snapshot["restart_required"])
        self.assertEqual(snapshot["pending_changes"], [])

    def test_touch_without_content_change_is_not_an_edit(self) -> None:
        tracker = RestartStateTracker(config_file=self.path)
        _write(self.path, "mqtt:\n  host: mqtt\n")
        _bump_mtime(self.path)

        self.assertFalse(tracker.snapshot()["external_config_modified"])

    def test_reverted_external_edit_clears(self) -> None:
        tracker = RestartStateTracker(config_file=self.path)
        _write(self.path, "mqtt:\n  host: other\n")
        _bump_mtime(self.path)
        self.assertTrue(tracker.snapshot()["external_config_modified"])

        _write(self.path, "mqtt:\n  host: mqtt\n")
        _bump_mtime(self.path)
        self.assertFalse(tracker.snapshot()["external_config_modified"])

    def test_ui_write_moves_baseline(self) -> None:
        tracker = RestartStateTracker(config_file=self.path)
        previous = "mqtt:\n  host: mqtt\n"
        _write(self.path, "mqtt:\n  host: ui\n")
        _bump_mtime(self.path)

        tracker.update_known_config_fingerprint(previous)

        self.assertFalse(tracker.snapshot()["external_config_modified"])
        self.assertFalse(tracker.snapshot()["restart_required"])

    def test_external_edit_before_ui_write_stays_reported(self) -> None:
        tracker = RestartStateTracker(config_file=self.path)
        # edited by hand, then the UI reads that content and writes on top
        external = "mqtt:\n  host: by_hand\n"
        _write(self.path, external)
        _write(self.path, "mqtt:\n  host: by_hand\nui:\n  timezone: UTC\n")
        _bump_mtime(self.path)

        tracker.update_known_config_fingerprint(external)

        self.assertTrue(tracker.snapshot()["external_config_modified"])

    def test_crlf_file_matches_text_mode_content(self) -> None:
        with open(self.path, "wb") as f:
            f.write(b"mqtt:\r\n  host: mqtt\r\n")

        tracker = RestartStateTracker(config_file=self.path)
        with open(self.path) as f:
            previous = f.read()

        tracker.update_known_config_fingerprint(previous)

        self.assertFalse(tracker.snapshot()["external_config_modified"])

    def test_missing_file_is_safe(self) -> None:
        missing = os.path.join(self.tmp, "missing.yml")
        tracker = RestartStateTracker(config_file=missing)

        self.assertFalse(tracker.snapshot()["external_config_modified"])

        _write(missing, "mqtt:\n  host: mqtt\n")
        self.assertTrue(tracker.snapshot()["external_config_modified"])

    def test_unchanged_file_is_not_rehashed(self) -> None:
        tracker = RestartStateTracker(config_file=self.path)

        with patch("frigate.util.restart_state._hash_file") as hash_file:
            tracker.snapshot()
            tracker.snapshot()

        hash_file.assert_not_called()

    def test_new_tracker_starts_clean(self) -> None:
        tracker = RestartStateTracker(config_file=self.path)
        tracker.record_pending(["a"], None, "config_set")

        restarted = RestartStateTracker(config_file=self.path)

        self.assertNotEqual(restarted.boot_id, tracker.boot_id)
        self.assertEqual(restarted.snapshot()["pending_changes"], [])
        self.assertFalse(restarted.snapshot()["restart_required"])

    def test_default_state_shape(self) -> None:
        self.assertEqual(set(default_restart_state()), SNAPSHOT_KEYS)
        self.assertFalse(default_restart_state()["restart_required"])


class FalconViewHttpTestCase(BaseTestHttp):
    def setUp(self) -> None:
        super().setUp([Event, Recordings, ReviewSegment])
        self.minimal_config["auth"] = {"roles": {"limited": ["front_door"]}}
        self.minimal_config["database"] = {"path": TEST_DB}
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.config_path = os.path.join(self.tmp, "config.yml")
        yaml = ruamel.yaml.YAML()

        with open(self.config_path, "w") as f:
            yaml.dump(self.minimal_config, f)

        find_patch = patch(
            "frigate.api.app.find_config_file", return_value=self.config_path
        )
        find_patch.start()
        self.addCleanup(find_patch.stop)

    def make_app(self, tracker: bool = True) -> Any:
        app = self.create_app()
        app.config_publisher = MagicMock()
        app.restart_state = (
            RestartStateTracker(config_file=self.config_path) if tracker else None
        )
        return app


class TestConfigEndpointsRecordRestartState(FalconViewHttpTestCase):
    def _put(self, client: TestClient, body: dict[str, Any]) -> Any:
        return client.put("/config/set", json=body)

    def test_hot_update_records_nothing(self) -> None:
        app = self.make_app()

        with (
            patch(
                "frigate.api.app.calculate_camera_recycle_shm_plan",
                return_value={"feasible": True, "shm_frame_count": 20, "reason": ""},
            ),
            AuthTestClient(app) as client,
        ):
            resp = self._put(
                client,
                {
                    "config_data": {"cameras": {"front_door": {"detect": {"fps": 7}}}},
                    "requires_restart": 0,
                },
            )

        self.assertEqual(resp.status_code, 200)
        self.assertEqual(
            resp.json(), {"success": True, "message": "Config successfully updated"}
        )
        snapshot = app.restart_state.snapshot()
        self.assertEqual(snapshot["pending_changes"], [])
        self.assertFalse(snapshot["external_config_modified"])
        self.assertFalse(snapshot["restart_required"])

    def test_update_topic_records_nothing(self) -> None:
        app = self.make_app()

        with AuthTestClient(app) as client:
            resp = self._put(
                client,
                {
                    "config_data": {
                        "cameras": {"front_door": {"detect": {"annotation_offset": 6}}}
                    },
                    "update_topic": "config/cameras/front_door/detect",
                },
            )

        self.assertEqual(resp.status_code, 200)
        self.assertEqual(app.restart_state.snapshot()["pending_changes"], [])

    def test_update_topic_records_what_did_not_apply(self) -> None:
        app = self.make_app()

        with AuthTestClient(app) as client:
            for config_data, options in (
                # the camera is not recycled, so it keeps its frame rate
                ({"cameras": {"front_door": {"detect": {"fps": 6}}}}, {}),
                # the settings page sends a topic with every change
                (
                    {"cameras": {"front_door": {"best_image_timeout": 30}}},
                    {"requires_restart": 1},
                ),
            ):
                resp = self._put(
                    client,
                    {
                        "config_data": config_data,
                        "update_topic": "config/cameras/front_door/detect",
                        **options,
                    },
                )
                self.assertEqual(resp.status_code, 200)

        self.assertEqual(
            [e["key"] for e in app.restart_state.snapshot()["pending_changes"]],
            [
                "cameras.front_door.detect.fps",
                "cameras.front_door.best_image_timeout",
            ],
        )

    def test_database_update_with_topic_records_restart_fields(self) -> None:
        app = self.make_app()

        def save(database: Any) -> dict[str, Any]:
            # the settings page always sends the topic along with the changes
            resp = self._put(
                client,
                {
                    "config_data": {"database": database},
                    "requires_restart": 1,
                    "update_topic": "config/database",
                },
            )
            self.assertEqual(resp.status_code, 200)
            return resp.json()

        def pending() -> list[str]:
            changes = app.restart_state.snapshot()["pending_changes"]
            return sorted(entry["key"] for entry in changes)

        with AuthTestClient(app) as client:
            # applied live, so nothing waits for a restart
            self.assertNotIn(
                "requires_restart", save({"pool": {"hnsw_ef_search": 200}})
            )
            self.assertEqual(pending(), [])

            body = save({"pool": {"hnsw_ef_search": 210, "stale_timeout": 301}})
            self.assertTrue(body["requires_restart"])
            self.assertEqual(pending(), ["database.pool.stale_timeout"])

            save({"sqlite": {"cache_size_mb": 256, "vacuum": {"enabled": False}}})
            self.assertEqual(
                pending(),
                [
                    "database.pool.stale_timeout",
                    "database.sqlite.cache_size_mb",
                    "database.sqlite.vacuum",
                ],
            )

            # the settings page reads the saved values back
            saved = client.get("/config").json()["database"]
            self.assertEqual(saved["sqlite"]["cache_size_mb"], 256)
            self.assertEqual(saved["pool"]["stale_timeout"], 301)

    def test_resetting_database_pool_records_only_changed_fields(self) -> None:
        self.minimal_config["database"]["pool"] = {
            "stale_timeout": 301,
            "hnsw_ef_search": 200,
        }
        with open(self.config_path, "w") as f:
            ruamel.yaml.YAML().dump(self.minimal_config, f)
        app = self.make_app()

        with AuthTestClient(app) as client:
            resp = self._put(
                client,
                {
                    "config_data": {"database": {"pool": ""}},
                    "requires_restart": 1,
                    "update_topic": "config/database",
                },
            )

        self.assertEqual(resp.status_code, 200)
        changes = app.restart_state.snapshot()["pending_changes"]
        self.assertEqual(
            [entry["key"] for entry in changes], ["database.pool.stale_timeout"]
        )

    def test_restart_required_update_is_recorded_without_values(self) -> None:
        app = self.make_app()

        with AuthTestClient(app) as client:
            resp = client.put(
                "/config/set",
                json={
                    "config_data": {"mqtt": {"password": SECRET, "user": "frigate"}},
                },
                headers={"remote-user": "alice", "remote-role": "admin"},
            )

        self.assertEqual(resp.status_code, 200)
        self.assertEqual(
            resp.json(),
            {
                "success": True,
                "message": "Config successfully updated, restart to apply",
            },
        )
        snapshot = app.restart_state.snapshot()
        self.assertTrue(snapshot["restart_required"])
        self.assertFalse(snapshot["external_config_modified"])
        self.assertEqual(
            sorted(entry["key"] for entry in snapshot["pending_changes"]),
            ["mqtt.password", "mqtt.user"],
        )
        for entry in snapshot["pending_changes"]:
            self.assertEqual(entry["source"], "config_set")
            self.assertEqual(entry["updated_by"], "alice")
            self.assertEqual(set(entry), {"key", "source", "updated_at", "updated_by"})

        with AuthTestClient(app) as client:
            state = client.get("/falconview/system/restart-state")

        self.assertEqual(state.status_code, 200)
        self.assertNotIn(SECRET, state.text)
        self.assertNotIn('frigate"', json.dumps(snapshot["pending_changes"]))

    def test_rejected_update_records_nothing(self) -> None:
        app = self.make_app()

        with AuthTestClient(app) as client:
            resp = self._put(
                client,
                {"config_data": {"cameras": {"front_door": {"detect": {"fps": "x"}}}}},
            )

        self.assertEqual(resp.status_code, 400)
        snapshot = app.restart_state.snapshot()
        self.assertEqual(snapshot["pending_changes"], [])
        self.assertFalse(snapshot["external_config_modified"])

    def test_config_save_only_records_raw_config(self) -> None:
        app = self.make_app()
        new_config = "mqtt:\n  host: other\ncameras: {}\n"

        with AuthTestClient(app) as client:
            resp = client.post(
                "/config/save?save_option=saveonly",
                content=new_config,
                headers={
                    "remote-user": "bob",
                    "remote-role": "admin",
                    "content-type": "text/plain",
                },
            )

        self.assertEqual(resp.status_code, 200)
        self.assertEqual(
            resp.json(), {"success": True, "message": "Config successfully saved."}
        )
        snapshot = app.restart_state.snapshot()
        self.assertFalse(snapshot["external_config_modified"])
        self.assertEqual(
            [
                (e["key"], e["source"], e["updated_by"])
                for e in snapshot["pending_changes"]
            ],
            [("raw_config", "config_save", "bob")],
        )

    @patch("frigate.api.app.restart_frigate")
    def test_config_save_restart_records_nothing(self, restart: MagicMock) -> None:
        app = self.make_app()

        with AuthTestClient(app) as client:
            resp = client.post(
                "/config/save?save_option=restart",
                content="mqtt:\n  host: other\ncameras: {}\n",
                headers={"content-type": "text/plain"},
            )

        restart.assert_called_once()
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(
            resp.json(),
            {
                "success": True,
                "message": "Config successfully saved, restarting (this can take up to one minute)...",
            },
        )
        snapshot = app.restart_state.snapshot()
        self.assertEqual(snapshot["pending_changes"], [])
        self.assertFalse(snapshot["restart_required"])

    @patch("frigate.api.app.restart_frigate", side_effect=RuntimeError("boom"))
    def test_config_save_failed_restart_stays_pending(self, _: MagicMock) -> None:
        app = self.make_app()

        with AuthTestClient(app) as client:
            resp = client.post(
                "/config/save?save_option=restart",
                content="mqtt:\n  host: other\ncameras: {}\n",
                headers={"content-type": "text/plain"},
            )

        self.assertEqual(
            resp.json(),
            {
                "success": True,
                "message": "Config successfully saved, unable to restart Frigate",
            },
        )
        self.assertEqual(
            [e["key"] for e in app.restart_state.snapshot()["pending_changes"]],
            ["raw_config"],
        )

    def test_responses_match_without_tracker(self) -> None:
        """The upstream config endpoints answer the same with or without B1."""
        cases = [
            (
                "put",
                "/config/set",
                {"json": {"config_data": {"ui": {"timezone": "UTC"}}}},
            ),
            (
                "put",
                "/config/set",
                {
                    "json": {
                        "config_data": {"ui": {"timezone": "UTC"}},
                        "requires_restart": 0,
                    }
                },
            ),
            ("put", "/config/set", {"json": {}}),
            (
                "post",
                "/config/save?save_option=saveonly",
                {
                    "content": "mqtt:\n  host: x\ncameras: {}\n",
                    "headers": {"content-type": "text/plain"},
                },
            ),
            (
                "post",
                "/config/save?save_option=saveonly",
                {"content": "mqtt: [", "headers": {"content-type": "text/plain"}},
            ),
        ]
        original = open(self.config_path).read()
        results: dict[bool, list[tuple[int, Any]]] = {}

        for tracker in (True, False):
            app = self.make_app(tracker=tracker)
            results[tracker] = []

            with AuthTestClient(app) as client:
                for method, url, kwargs in cases:
                    _write(self.config_path, original)
                    resp = getattr(client, method)(url, **kwargs)
                    results[tracker].append((resp.status_code, resp.json()))

        self.assertEqual(results[True], results[False])
        self.assertEqual(results[True][0][0], 200)
        self.assertEqual(results[True][2][0], 400)

    def test_external_edit_reported_by_endpoint(self) -> None:
        app = self.make_app()
        with open(self.config_path, "a") as f:
            f.write("# edited by hand\n")
        _bump_mtime(self.config_path)

        with AuthTestClient(app) as client:
            resp = client.get("/falconview/system/restart-state")

        self.assertEqual(resp.status_code, 200)
        self.assertTrue(resp.json()["external_config_modified"])
        self.assertTrue(resp.json()["restart_required"])

    def test_restart_state_default_without_tracker(self) -> None:
        app = self.make_app(tracker=False)

        with AuthTestClient(app) as client:
            resp = client.get("/falconview/system/restart-state")

        self.assertEqual(resp.json(), default_restart_state())

    def test_app_creates_a_new_tracker_per_boot(self) -> None:
        first = self.create_app()
        second = self.create_app()

        self.assertIsInstance(first.restart_state, RestartStateTracker)
        self.assertNotEqual(first.restart_state.boot_id, second.restart_state.boot_id)


class TestCameraDeleteMovesBaseline(FalconViewHttpTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.minimal_config["cameras"]["back_yard"] = {
            "ffmpeg": {
                "inputs": [{"path": "rtsp://10.0.0.2:554/video", "roles": ["detect"]}]
            },
            "detect": {"height": 720, "width": 1280, "fps": 5},
        }
        yaml = ruamel.yaml.YAML()

        with open(self.config_path, "w") as f:
            yaml.dump(self.minimal_config, f)

    @patch("frigate.api.camera.requests.delete")
    @patch("frigate.api.camera.cleanup_camera_files")
    @patch("frigate.api.camera.cleanup_camera_db", return_value=({}, []))
    @patch("frigate.api.camera.find_config_file")
    def test_delete_is_not_an_external_edit(
        self, find_config: MagicMock, *_: MagicMock
    ) -> None:
        find_config.return_value = self.config_path
        app = self.make_app()

        with AuthTestClient(app) as client:
            resp = client.delete("/cameras/front_door")

        self.assertEqual(resp.status_code, 200)
        snapshot = app.restart_state.snapshot()
        self.assertFalse(snapshot["external_config_modified"])
        self.assertFalse(snapshot["restart_required"])


class TestFalconViewRbac(FalconViewHttpTestCase):
    ENDPOINTS = [
        ("get", "/falconview/system/restart-state"),
        ("get", "/falconview/system/telemetry"),
        ("post", "/falconview/embeddings/text-model/unload"),
    ]

    def test_admin_allowed(self) -> None:
        app = self.make_app()

        with AuthTestClient(app) as client:
            for method, url in self.ENDPOINTS:
                resp = getattr(client, method)(url)
                self.assertEqual(resp.status_code, 200, url)

    def test_viewer_and_custom_role_forbidden(self) -> None:
        app = self.make_app()

        with AuthTestClient(app) as client:
            for role in ("viewer", "limited", "viewer,limited"):
                for method, url in self.ENDPOINTS:
                    resp = getattr(client, method)(
                        url, headers={"remote-user": "u", "remote-role": role}
                    )
                    self.assertEqual(resp.status_code, 403, (role, url))

    def test_unauthenticated_rejected(self) -> None:
        for enforce in (False, True):
            app = self.create_app(enforce_default_admin=enforce)

            with TestClient(app) as client:
                for method, url in self.ENDPOINTS:
                    resp = getattr(client, method)(url)
                    self.assertIn(resp.status_code, (401, 403), (enforce, url))

    def test_routes_declare_admin_dependency(self) -> None:
        paths = {url for _, url in self.ENDPOINTS}
        routes = [r for r in falconview.router.routes if r.path in paths]

        self.assertEqual(len(routes), len(paths))
        for route in routes:
            calls = [dep.call for dep in route.dependant.dependencies]
            self.assertTrue(
                any(
                    getattr(c, "__qualname__", "").startswith("require_role")
                    for c in calls
                ),
                route.path,
            )


class TestTelemetrySqlite(FalconViewHttpTestCase):
    def _insert(self, rec_id: str, camera: str, start: float, size: float) -> None:
        Recordings.insert(
            id=rec_id,
            path=f"/media/{rec_id}.mp4",
            camera=camera,
            start_time=start,
            end_time=start + 10,
            duration=10,
            motion=0,
            segment_size=size,
        ).execute()

    def test_structure_and_values(self) -> None:
        now = time.time()
        self._insert("r1", "front_door", now - 100, 2.0)
        self._insert("r2", "front_door", now - 200, 1.0)
        self._insert("r3", "front_door", now - 3 * 86400, 5.0)
        self._insert("r4", "gone_camera", now - 100, 4.0)
        app = self.make_app()
        app.embeddings = None

        with (
            patch(
                "frigate.api.falconview.shutil.disk_usage",
                return_value=DiskUsage(100 << 30, 0, 30 << 20),
            ),
            patch.dict(
                os.environ,
                {"MALLOC_ARENA_MAX": "2", "FRIGATE_DETECTOR_CPU_AFFINITY": "0-1"},
            ),
            AuthTestClient(app) as client,
        ):
            resp = client.get("/falconview/system/telemetry")

        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        assert_telemetry_shape(self, body)

        database = body["database"]
        self.assertEqual(database["engine"], "sqlite")
        self.assertEqual(
            database["sqlite"]["cache_size_mb"],
            app.frigate_config.database.sqlite.cache_size_mb,
        )
        self.assertIsInstance(database["sqlite"]["db_size_bytes"], int)
        self.assertIsInstance(database["sqlite"]["freelist_ratio"], float)
        self.assertIn(
            database["sqlite"]["auto_vacuum_mode"], ("none", "full", "incremental")
        )

        storage = body["storage"]
        self.assertEqual(storage["recordings_bytes"], 12 << 20)
        self.assertEqual(storage["total_bytes"], 100 << 30)
        self.assertEqual(storage["free_bytes"], 30 << 20)
        # only configured cameras and only the last 24 hours
        self.assertEqual(storage["per_camera_daily_bytes"], {"front_door": 3 << 20})
        self.assertEqual(storage["estimated_days_remaining"], 10.0)

        self.assertEqual(body["memory"]["malloc_arena_max"], "2")
        self.assertEqual(body["detectors"]["cpu_affinity_env"], "0-1")
        self.assertEqual(
            body["detectors"]["configured"],
            {"cpu": {"type": "cpu", "device": None, "model_type": "ssd"}},
        )
        self.assertEqual(
            body["memory"]["semantic_text_model"],
            {
                "enabled": False,
                "model": "jinav1",
                "model_size": "small",
                "idle_unload_seconds": 0,
                "supported": False,
                "loaded": None,
                "idle_seconds": None,
            },
        )

    def test_unavailable_values_are_null(self) -> None:
        app = self.make_app()

        with (
            patch("frigate.api.falconview.shutil.disk_usage", side_effect=OSError),
            patch(
                "frigate.api.falconview.daily_bytes_query",
                side_effect=sqlite3.OperationalError("database is locked"),
            ),
            patch.object(
                app.frigate_database,
                "execute_sql",
                side_effect=sqlite3.OperationalError("locked"),
            ),
            patch.dict(os.environ, {}, clear=False),
            AuthTestClient(app) as client,
        ):
            os.environ.pop("MALLOC_ARENA_MAX", None)
            resp = client.get("/falconview/system/telemetry")

        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        assert_telemetry_shape(self, body)
        self.assertIsNone(body["storage"]["total_bytes"])
        self.assertIsNone(body["storage"]["free_bytes"])
        self.assertEqual(body["storage"]["per_camera_daily_bytes"], {})
        self.assertIsNone(body["storage"]["estimated_days_remaining"])
        self.assertIsNone(body["database"]["sqlite"]["freelist_ratio"])
        self.assertIsNone(body["database"]["sqlite"]["auto_vacuum_mode"])

    def test_zero_consumption_has_no_estimate(self) -> None:
        app = self.make_app()

        with (
            patch(
                "frigate.api.falconview.shutil.disk_usage",
                return_value=DiskUsage(10, 0, 10),
            ),
            AuthTestClient(app) as client,
        ):
            body = client.get("/falconview/system/telemetry").json()

        self.assertEqual(body["storage"]["per_camera_daily_bytes"], {"front_door": 0})
        self.assertIsNone(body["storage"]["estimated_days_remaining"])

    def test_last_vacuum_is_read_from_state_file(self) -> None:
        _write(os.path.join(self.tmp, ".vacuum"), "1700000000.5")
        app = self.make_app()

        with (
            patch("frigate.api.falconview.CONFIG_DIR", self.tmp),
            AuthTestClient(app) as client,
        ):
            body = client.get("/falconview/system/telemetry").json()

        self.assertEqual(body["database"]["sqlite"]["last_vacuum_at"], 1700000000.0)

    def test_query_canceled_returns_200_with_null_recordings_bytes(self) -> None:
        app = self.make_app()
        canceled = OperationalError(
            psycopg2.errors.QueryCanceled(
                "canceling statement due to statement timeout"
            )
        )

        with (
            patch(
                "frigate.api.falconview._query_recordings_bytes",
                side_effect=canceled,
            ),
            AuthTestClient(app) as client,
        ):
            resp = client.get("/falconview/system/telemetry")

        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        assert_telemetry_shape(self, body)
        self.assertIsNone(body["storage"]["recordings_bytes"])

    def test_daily_query_uses_an_index(self) -> None:
        sql, params = falconview.daily_bytes_query(
            ["front_door", "back"], time.time()
        ).sql()
        rows = self.db.execute_sql(f"EXPLAIN QUERY PLAN {sql}", params).fetchall()
        plan = [row[3] for row in rows]

        self.assertTrue(any("INDEX" in detail for detail in plan), plan)
        self.assertFalse(
            any(d.startswith("SCAN recordings") and "INDEX" not in d for d in plan),
            plan,
        )

    def test_semantic_model_status_from_ipc(self) -> None:
        self.minimal_config["semantic_search"] = {
            "enabled": True,
            "text_model_idle_unload": 300,
        }
        app = self.make_app()
        app.embeddings = MagicMock()
        app.embeddings.get_text_model_status.return_value = {
            "supported": True,
            "loaded": True,
            "idle_seconds": 12.5,
            "reason": None,
        }

        with AuthTestClient(app) as client:
            model = client.get("/falconview/system/telemetry").json()["memory"][
                "semantic_text_model"
            ]

        self.assertEqual(
            model,
            {
                "enabled": True,
                "model": "jinav1",
                "model_size": "small",
                "idle_unload_seconds": 300,
                "supported": True,
                "loaded": True,
                "idle_seconds": 12.5,
            },
        )

    def test_semantic_model_busy_is_null(self) -> None:
        self.minimal_config["semantic_search"] = {"enabled": True}
        for embeddings in (None, MagicMock()):
            app = self.make_app()

            if embeddings is not None:
                embeddings.get_text_model_status.return_value = None

            app.embeddings = embeddings

            with AuthTestClient(app) as client:
                resp = client.get("/falconview/system/telemetry")

            self.assertEqual(resp.status_code, 200)
            model = resp.json()["memory"]["semantic_text_model"]
            self.assertIsNone(model["supported"])
            self.assertIsNone(model["loaded"])
            self.assertIsNone(model["idle_seconds"])


class _FakePostgresDb:
    """Minimal PostgreSQL-like database stub supporting maintenance_timeout."""

    def __init__(
        self,
        *,
        maintenance_statement_timeout_ms: int = 600_000,
        in_transaction_value: bool = False,
    ) -> None:
        self.maintenance_statement_timeout_ms = maintenance_statement_timeout_ms
        self.in_transaction_value = in_transaction_value
        self.timeouts: list[int | None] = []
        self.closed_calls = 0

    @contextmanager
    def maintenance_timeout(self, timeout_ms: int | None = None):
        self.timeouts.append(timeout_ms)
        yield

    def execute_sql(self, sql: str, params: Any = None) -> Any:
        raise AssertionError(f"Unexpected SQL call: {sql}")

    def is_closed(self) -> bool:
        return False

    def in_transaction(self) -> bool:
        return self.in_transaction_value

    def close(self) -> None:
        self.closed_calls += 1


class TestRecordingsBytesCache(unittest.TestCase):
    def test_sqlite_inline_ttl_and_backoff(self) -> None:
        now = [100.0]
        cache = falconview._RecordingsBytesCache(
            ttl_seconds=300.0,
            retry_backoff_seconds=60.0,
            clock=lambda: now[0],
        )
        sqlite_db = object()

        with (
            patch.object(Recordings._meta, "database", sqlite_db),
            patch(
                "frigate.api.falconview._query_recordings_bytes",
                side_effect=[
                    12 << 20,
                    15 << 20,
                    sqlite3.OperationalError("database is locked"),
                    18 << 20,
                ],
            ) as query,
        ):
            self.assertEqual(cache.get(), 12 << 20)
            self.assertEqual(cache.get(), 12 << 20)
            self.assertEqual(query.call_count, 1)

            now[0] += 301.0
            self.assertEqual(cache.get(), 15 << 20)
            self.assertEqual(query.call_count, 2)

            # query error keeps the last value and applies retry backoff
            now[0] += 301.0
            self.assertEqual(cache.get(), 15 << 20)
            self.assertEqual(query.call_count, 3)

            now[0] += 30.0
            self.assertEqual(cache.get(), 15 << 20)
            self.assertEqual(query.call_count, 3)

            now[0] += 31.0
            self.assertEqual(cache.get(), 18 << 20)
            self.assertEqual(query.call_count, 4)

    def test_mock_database_uses_inline_path_without_background_thread(self) -> None:
        cache = falconview._RecordingsBytesCache()
        mock_db = MagicMock()

        with (
            patch.object(Recordings._meta, "database", mock_db),
            patch(
                "frigate.api.falconview._query_recordings_bytes", return_value=5 << 20
            ),
            patch("frigate.api.falconview.threading.Thread") as thread_cls,
        ):
            self.assertEqual(cache.get(), 5 << 20)

        thread_cls.assert_not_called()

    def test_postgres_cold_inline_success_skips_background_thread(self) -> None:
        now = [100.0]
        cache = falconview._RecordingsBytesCache(
            pg_ttl_seconds=1800.0,
            inline_timeout_ms=1500,
            clock=lambda: now[0],
        )
        pg_db = _FakePostgresDb()

        with (
            patch.object(Recordings._meta, "database", pg_db),
            patch(
                "frigate.api.falconview.is_postgres_database",
                side_effect=lambda db: db is pg_db,
            ),
            patch(
                "frigate.api.falconview._query_recordings_bytes", return_value=8 << 20
            ) as query,
            patch("frigate.api.falconview.threading.Thread") as thread_cls,
        ):
            self.assertEqual(cache.get(), 8 << 20)
            # still cached well past the 300s SQLite TTL
            now[0] += 600.0
            self.assertEqual(cache.get(), 8 << 20)

        query.assert_called_once_with(pg_db)
        thread_cls.assert_not_called()
        self.assertEqual(pg_db.timeouts, [1500])

    def test_postgres_cold_timeout_hands_off_and_deduplicates_background(self) -> None:
        now = [100.0]
        cache = falconview._RecordingsBytesCache(
            pg_ttl_seconds=1800.0,
            inline_timeout_ms=1500,
            background_timeout_ms=120_000,
            clock=lambda: now[0],
        )
        pg_db = _FakePostgresDb(maintenance_statement_timeout_ms=600_000)
        bg_started = threading.Event()
        bg_release = threading.Event()
        spawned: list[threading.Thread] = []
        orig_thread = threading.Thread

        def capture_thread(*args: Any, **kwargs: Any) -> threading.Thread:
            thread = orig_thread(*args, **kwargs)
            spawned.append(thread)
            return thread

        def fake_query(_db: Any = None) -> int:
            if len(pg_db.timeouts) == 1:
                raise OperationalError(
                    psycopg2.errors.QueryCanceled(
                        "canceling statement due to statement timeout"
                    )
                )
            bg_started.set()
            bg_release.wait(timeout=5)
            return 42 << 20

        with (
            patch.object(Recordings._meta, "database", pg_db),
            patch(
                "frigate.api.falconview.is_postgres_database",
                side_effect=lambda db: db is pg_db,
            ),
            patch(
                "frigate.api.falconview._query_recordings_bytes", side_effect=fake_query
            ),
            patch(
                "frigate.api.falconview.threading.Thread", side_effect=capture_thread
            ),
        ):
            self.assertIsNone(cache.get())
            self.assertTrue(bg_started.wait(timeout=5))
            # concurrent or repeated calls while refreshing never start a second thread
            self.assertIsNone(cache.get())
            self.assertEqual(len(spawned), 1)
            bg_release.set()
            spawned[0].join(timeout=5)
            self.assertFalse(spawned[0].is_alive())
            self.assertEqual(cache.get(), 42 << 20)

        self.assertEqual(pg_db.timeouts, [1500, 120_000])
        self.assertEqual(pg_db.closed_calls, 1)

    def test_postgres_stale_cache_returns_stale_while_refreshing(self) -> None:
        now = [100.0]
        cache = falconview._RecordingsBytesCache(
            pg_ttl_seconds=1800.0,
            background_timeout_ms=120_000,
            clock=lambda: now[0],
        )
        pg_db = _FakePostgresDb(maintenance_statement_timeout_ms=45_000)
        bg_started = threading.Event()
        bg_release = threading.Event()
        spawned: list[threading.Thread] = []
        orig_thread = threading.Thread

        def capture_thread(*args: Any, **kwargs: Any) -> threading.Thread:
            thread = orig_thread(*args, **kwargs)
            spawned.append(thread)
            return thread

        def fake_query(_db: Any = None) -> int:
            if len(pg_db.timeouts) == 1:
                return 10 << 20
            bg_started.set()
            bg_release.wait(timeout=5)
            return 20 << 20

        with (
            patch.object(Recordings._meta, "database", pg_db),
            patch(
                "frigate.api.falconview.is_postgres_database",
                side_effect=lambda db: db is pg_db,
            ),
            patch(
                "frigate.api.falconview._query_recordings_bytes", side_effect=fake_query
            ),
            patch(
                "frigate.api.falconview.threading.Thread", side_effect=capture_thread
            ),
        ):
            self.assertEqual(cache.get(), 10 << 20)
            now[0] += 1801.0
            self.assertEqual(cache.get(), 10 << 20)
            self.assertTrue(bg_started.wait(timeout=5))
            self.assertEqual(len(spawned), 1)
            bg_release.set()
            spawned[0].join(timeout=5)
            self.assertFalse(spawned[0].is_alive())
            self.assertEqual(cache.get(), 20 << 20)

        self.assertEqual(pg_db.timeouts, [1500, 45_000])
        self.assertEqual(pg_db.closed_calls, 1)

    def test_postgres_non_timeout_cold_error_applies_backoff_without_thread(
        self,
    ) -> None:
        now = [100.0]
        cache = falconview._RecordingsBytesCache(
            retry_backoff_seconds=60.0,
            clock=lambda: now[0],
        )
        pg_db = _FakePostgresDb()

        with (
            patch.object(Recordings._meta, "database", pg_db),
            patch(
                "frigate.api.falconview.is_postgres_database",
                side_effect=lambda db: db is pg_db,
            ),
            patch(
                "frigate.api.falconview._query_recordings_bytes",
                side_effect=[OperationalError("connection refused"), 16 << 20],
            ) as query,
            patch("frigate.api.falconview.threading.Thread") as thread_cls,
        ):
            self.assertIsNone(cache.get())
            thread_cls.assert_not_called()

            now[0] += 30.0
            self.assertIsNone(cache.get())
            self.assertEqual(query.call_count, 1)

            now[0] += 31.0
            self.assertEqual(cache.get(), 16 << 20)
            self.assertEqual(query.call_count, 2)

    def test_postgres_background_failure_keeps_prefer_background_and_caps_zero_timeout(
        self,
    ) -> None:
        now = [100.0]
        cache = falconview._RecordingsBytesCache(
            pg_ttl_seconds=1800.0,
            retry_backoff_seconds=60.0,
            background_timeout_ms=120_000,
            clock=lambda: now[0],
        )
        # maintenance_statement_timeout_ms=0 must still get a non-zero background cap
        pg_db = _FakePostgresDb(maintenance_statement_timeout_ms=0)
        spawned: list[threading.Thread] = []
        orig_thread = threading.Thread

        def capture_thread(*args: Any, **kwargs: Any) -> threading.Thread:
            thread = orig_thread(*args, **kwargs)
            spawned.append(thread)
            return thread

        with (
            patch.object(Recordings._meta, "database", pg_db),
            patch(
                "frigate.api.falconview.is_postgres_database",
                side_effect=lambda db: db is pg_db,
            ),
            patch(
                "frigate.api.falconview._query_recordings_bytes",
                side_effect=[
                    OperationalError(psycopg2.errors.QueryCanceled("inline timeout")),
                    OperationalError(
                        psycopg2.errors.QueryCanceled("background timeout")
                    ),
                    99 << 20,
                ],
            ) as query,
            patch(
                "frigate.api.falconview.threading.Thread", side_effect=capture_thread
            ),
        ):
            self.assertIsNone(cache.get())
            self.assertEqual(len(spawned), 1)
            spawned[0].join(timeout=5)
            self.assertFalse(spawned[0].is_alive())

            # inside retry backoff window: does not hit DB again
            now[0] += 30.0
            self.assertIsNone(cache.get())
            self.assertEqual(query.call_count, 2)

            # after retry backoff: sticky _prefer_background skips the 1.5s inline wait
            now[0] += 31.0
            self.assertIsNone(cache.get())
            self.assertEqual(len(spawned), 2)
            spawned[1].join(timeout=5)
            self.assertFalse(spawned[1].is_alive())
            self.assertEqual(cache.get(), 99 << 20)

        self.assertEqual(pg_db.timeouts, [1500, 120_000, 120_000])
        self.assertEqual(pg_db.closed_calls, 2)

    def test_postgres_background_timeouts_back_off_exponentially_and_reset(
        self,
    ) -> None:
        now = [100.0]
        cache = falconview._RecordingsBytesCache(
            pg_ttl_seconds=1800.0,
            retry_backoff_seconds=60.0,
            max_retry_backoff_seconds=240.0,
            clock=lambda: now[0],
        )
        pg_db = _FakePostgresDb()
        spawned: list[threading.Thread] = []
        orig_thread = threading.Thread

        def capture_thread(*args: Any, **kwargs: Any) -> threading.Thread:
            thread = orig_thread(*args, **kwargs)
            spawned.append(thread)
            return thread

        def canceled(message: str) -> OperationalError:
            return OperationalError(psycopg2.errors.QueryCanceled(message))

        def refresh_in_background() -> int | None:
            started = len(spawned)
            result = cache.get()
            self.assertEqual(len(spawned), started + 1)
            spawned[-1].join(timeout=5)
            self.assertFalse(spawned[-1].is_alive())
            return result

        def assert_waits_until(retry_at: float) -> None:
            calls = query.call_count
            now[0] = retry_at - 1.0
            self.assertEqual(cache.get(), cache._value)
            self.assertEqual(query.call_count, calls)
            now[0] = retry_at

        with (
            patch.object(Recordings._meta, "database", pg_db),
            patch(
                "frigate.api.falconview.is_postgres_database",
                side_effect=lambda db: db is pg_db,
            ),
            patch(
                "frigate.api.falconview._query_recordings_bytes",
                side_effect=[
                    canceled("inline"),
                    canceled("background 1"),
                    canceled("background 2"),
                    canceled("background 3"),
                    canceled("background 4"),
                    OperationalError("connection refused"),
                    5 << 20,
                    canceled("background after success"),
                    6 << 20,
                ],
            ) as query,
            patch(
                "frigate.api.falconview.threading.Thread", side_effect=capture_thread
            ),
        ):
            # inline timeout hands off, first background timeout waits 60 s
            self.assertIsNone(refresh_in_background())
            assert_waits_until(160.0)

            # consecutive timeouts double the wait: 120 s, then 240 s
            self.assertIsNone(refresh_in_background())
            assert_waits_until(280.0)
            self.assertIsNone(refresh_in_background())
            assert_waits_until(520.0)

            # the wait is capped at max_retry_backoff_seconds
            self.assertIsNone(refresh_in_background())
            assert_waits_until(760.0)

            # a non-timeout failure uses the base backoff
            self.assertIsNone(refresh_in_background())
            assert_waits_until(820.0)

            # success resets the timeout streak
            self.assertIsNone(refresh_in_background())
            self.assertEqual(cache.get(), 5 << 20)

            # stale-while-revalidate: the next timeout starts again at 60 s
            now[0] += 1800.0
            self.assertEqual(refresh_in_background(), 5 << 20)
            assert_waits_until(now[0] + 60.0)
            self.assertEqual(refresh_in_background(), 5 << 20)
            self.assertEqual(cache.get(), 6 << 20)

        self.assertEqual(query.call_count, 9)

    def test_start_background_refresh_handles_thread_errors_and_transaction_close(
        self,
    ) -> None:
        now = [100.0]
        cache = falconview._RecordingsBytesCache(
            retry_backoff_seconds=60.0,
            clock=lambda: now[0],
        )
        pg_db = _FakePostgresDb(in_transaction_value=True)

        with (
            patch.object(Recordings._meta, "database", pg_db),
            patch(
                "frigate.api.falconview.is_postgres_database",
                side_effect=lambda db: db is pg_db,
            ),
            patch(
                "frigate.api.falconview._query_recordings_bytes",
                side_effect=[
                    OperationalError(psycopg2.errors.QueryCanceled("timeout")),
                    OperationalError(psycopg2.errors.QueryCanceled("timeout")),
                    77 << 20,
                ],
            ),
            patch.object(
                threading.Thread, "start", side_effect=RuntimeError("cannot start")
            ),
        ):
            self.assertIsNone(cache.get())
            self.assertFalse(cache._refreshing)

            # after backoff, an unexpected BaseException also resets _refreshing
            now[0] += 61.0
            with patch.object(
                threading.Thread, "start", side_effect=MemoryError("oom")
            ):
                with self.assertRaises(MemoryError):
                    cache.get()
            self.assertFalse(cache._refreshing)

        # verify _background_refresh does not close when in_transaction() is True
        with patch(
            "frigate.api.falconview._query_recordings_bytes", return_value=77 << 20
        ):
            cache._background_refresh(pg_db)
        self.assertEqual(pg_db.closed_calls, 0)
        self.assertEqual(cache._value, 77 << 20)


class TestTelemetryEngineParity(FalconViewHttpTestCase):
    """The PostgreSQL telemetry has the same fields and types as SQLite."""

    def _telemetry(self, app: Any) -> dict[str, Any]:
        with AuthTestClient(app) as client:
            resp = client.get("/falconview/system/telemetry")

        self.assertEqual(resp.status_code, 200)
        return resp.json()

    def test_pool_counters_and_shape(self) -> None:
        sqlite_body = self._telemetry(self.make_app())

        pg_config = dict(self.minimal_config)
        pg_config["database"] = {
            "engine": "postgresql",
            "url": f"postgresql://frigate:{SECRET}@db:5432/frigate",
            "pool": {"hnsw_ef_search": 80},
        }
        app = self.make_app()
        app.frigate_config = FrigateConfig(**pg_config)
        pool = MagicMock(spec=PooledPostgresqlDatabase)
        pool._max_connections = 8
        pool._in_use = {1: object(), 2: object()}
        app.frigate_database = pool

        pg_body = self._telemetry(app)
        pool_config = app.frigate_config.database.pool

        assert_telemetry_shape(self, sqlite_body)
        assert_telemetry_shape(self, pg_body)
        self.assertEqual(pg_body["database"]["engine"], "postgresql")
        self.assertEqual(
            pg_body["database"]["postgresql"],
            {
                "max_connections": 8,
                "in_use_connections": 2,
                "hnsw_ef_search": 80,
                "statement_timeout_ms": pool_config.statement_timeout_ms,
                "maintenance_statement_timeout_ms": (
                    pool_config.maintenance_statement_timeout_ms
                ),
            },
        )
        pool.execute_sql.assert_not_called()
        self.assertNotIn(SECRET, json.dumps(pg_body))
        # everything but the engine specific block is identical
        for key in ("storage", "memory", "detectors"):
            self.assertEqual(pg_body[key], sqlite_body[key], key)

    def test_non_pooled_database_reports_null_counters(self) -> None:
        stats = falconview._postgresql_telemetry(
            FrigateConfig(
                **{
                    **self.minimal_config,
                    "database": {"engine": "postgresql", "url": "postgresql://h/db"},
                }
            ),
            None,
        )

        self.assertIsNone(stats["max_connections"])
        self.assertIsNone(stats["in_use_connections"])


class TestUnloadEndpoint(FalconViewHttpTestCase):
    def _unload(self, app: Any) -> dict[str, Any]:
        with AuthTestClient(app) as client:
            resp = client.post("/falconview/embeddings/text-model/unload")

        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertEqual(set(body), {"success", "unloaded", "loaded", "message"})
        return body

    def test_disabled_semantic_search(self) -> None:
        app = self.make_app()
        app.embeddings = MagicMock()

        body = self._unload(app)

        self.assertFalse(body["success"])
        self.assertFalse(body["unloaded"])
        self.assertIsNone(body["loaded"])
        app.embeddings.unload_text_model.assert_not_called()

    def _enabled_app(self, result: dict[str, Any] | None) -> Any:
        self.minimal_config["semantic_search"] = {"enabled": True}
        app = self.make_app()
        app.embeddings = MagicMock()
        app.embeddings.unload_text_model.return_value = result
        return app

    def test_unloaded(self) -> None:
        body = self._unload(
            self._enabled_app(
                {"success": True, "unloaded": True, "loaded": False, "reason": None}
            )
        )

        self.assertEqual(
            body,
            {
                "success": True,
                "unloaded": True,
                "loaded": False,
                "message": "Text model unloaded",
            },
        )

    def test_already_unloaded(self) -> None:
        body = self._unload(
            self._enabled_app(
                {"success": True, "unloaded": False, "loaded": False, "reason": None}
            )
        )

        self.assertTrue(body["success"])
        self.assertFalse(body["unloaded"])
        self.assertEqual(body["message"], "Text model is not loaded")

    def test_unsupported_reasons(self) -> None:
        for reason in (TEXT_MODEL_IDLE_UNLOAD_DISABLED, TEXT_MODEL_NOT_SUPPORTED):
            body = self._unload(
                self._enabled_app(
                    {
                        "success": False,
                        "unloaded": False,
                        "loaded": None,
                        "reason": reason,
                    }
                )
            )

            self.assertFalse(body["success"])
            self.assertEqual(body["message"], falconview.UNLOAD_MESSAGES[reason])

    def test_busy_or_missing_process(self) -> None:
        body = self._unload(self._enabled_app(None))
        self.assertFalse(body["success"])
        self.assertIsNone(body["loaded"])

        app = self._enabled_app(None)
        app.embeddings = None
        self.assertFalse(self._unload(app)["success"])


@patch("frigate.embeddings.lazy.trim_heap", return_value=False)
class TestEmbeddingsTextModelControl(unittest.TestCase):
    """Text model status and unloading for every way the model is built."""

    def _build(
        self,
        model: SemanticSearchModelEnum,
        idle_unload: int,
        split: bool = False,
    ) -> Embeddings:
        config = SimpleNamespace(
            semantic_search=SemanticSearchConfig(
                enabled=True,
                model=model,
                model_size="large" if split else "small",
                text_model_idle_unload=idle_unload,
            )
        )
        jina_v2 = MagicMock()
        jina_v2.uses_split_models = split
        jina_v2.text_runner = object()
        patches = [
            patch.object(embeddings_module, "InterProcessRequestor"),
            patch.object(
                embeddings_module, "JinaV1TextEmbedding", return_value=_FakeEmbedding()
            ),
            patch.object(embeddings_module, "JinaV1ImageEmbedding"),
            patch.object(embeddings_module, "JinaV2Embedding", return_value=jina_v2),
            patch.object(embeddings_module, "uses_split_models", return_value=split),
        ]

        for p in patches:
            p.start()

        try:
            emb = Embeddings(config, MagicMock(), MagicMock())
        finally:
            for p in patches:
                p.stop()

        self.addCleanup(emb.stop)
        return emb

    def test_jinav1_idle_unload(self, _trim: MagicMock) -> None:
        emb = self._build(SemanticSearchModelEnum.jinav1, 300)

        status = emb.get_text_model_status()
        self.assertEqual(
            status,
            {"supported": True, "loaded": False, "idle_seconds": None, "reason": None},
        )

        emb.text_embedding(["hello"])
        status = emb.get_text_model_status()
        self.assertTrue(status["loaded"])
        self.assertGreaterEqual(status["idle_seconds"], 0.0)

        self.assertEqual(
            emb.unload_text_model(),
            {"success": True, "unloaded": True, "loaded": False, "reason": None},
        )
        self.assertEqual(
            emb.unload_text_model(),
            {"success": True, "unloaded": False, "loaded": False, "reason": None},
        )

    def test_jinav2_split_idle_unload(self, _trim: MagicMock) -> None:
        emb = self._build(SemanticSearchModelEnum.jinav2, 300, split=True)

        self.assertTrue(emb.get_text_model_status()["loaded"])
        result = emb.unload_text_model()

        self.assertTrue(result["unloaded"])
        self.assertFalse(result["loaded"])
        self.assertIsNone(emb.embedding.text_runner)

    def test_idle_unload_disabled(self, _trim: MagicMock) -> None:
        for model in (SemanticSearchModelEnum.jinav1, SemanticSearchModelEnum.jinav2):
            emb = self._build(model, 0, split=model == SemanticSearchModelEnum.jinav2)

            self.assertEqual(
                emb.get_text_model_status(),
                {
                    "supported": False,
                    "loaded": None,
                    "idle_seconds": None,
                    "reason": TEXT_MODEL_IDLE_UNLOAD_DISABLED,
                },
            )
            self.assertEqual(
                emb.unload_text_model(),
                {
                    "success": False,
                    "unloaded": False,
                    "loaded": None,
                    "reason": TEXT_MODEL_IDLE_UNLOAD_DISABLED,
                },
            )

    def test_jinav2_not_split_is_unsupported(self, _trim: MagicMock) -> None:
        emb = self._build(SemanticSearchModelEnum.jinav2, 300, split=False)

        self.assertEqual(
            emb.get_text_model_status()["reason"], TEXT_MODEL_NOT_SUPPORTED
        )
        result = emb.unload_text_model()
        self.assertFalse(result["success"])
        self.assertEqual(result["reason"], TEXT_MODEL_NOT_SUPPORTED)

    def test_maintainer_answers_when_semantic_search_is_off(
        self, _trim: MagicMock
    ) -> None:
        maintainer = EmbeddingMaintainer.__new__(EmbeddingMaintainer)
        maintainer.config = SimpleNamespace(
            semantic_search=SemanticSearchConfig(enabled=False)
        )
        maintainer.embeddings = None
        maintainer.realtime_processors = []
        maintainer.post_processors = []
        maintainer.embeddings_responder = MagicMock()

        maintainer._process_requests()
        handler = maintainer.embeddings_responder.check_for_request.call_args[0][0]

        self.assertEqual(
            handler("get_text_model_status", {}),
            {
                "supported": False,
                "loaded": None,
                "idle_seconds": None,
                "reason": TEXT_MODEL_SEMANTIC_SEARCH_DISABLED,
            },
        )
        self.assertEqual(
            handler("unload_text_model", {}),
            {
                "success": False,
                "unloaded": False,
                "loaded": None,
                "reason": TEXT_MODEL_SEMANTIC_SEARCH_DISABLED,
            },
        )

    def test_maintainer_routes_to_embeddings(self, _trim: MagicMock) -> None:
        maintainer = EmbeddingMaintainer.__new__(EmbeddingMaintainer)
        maintainer.config = SimpleNamespace(
            semantic_search=SemanticSearchConfig(enabled=True)
        )
        maintainer.embeddings = MagicMock()
        maintainer.embeddings.get_text_model_status.return_value = {"a": 1}
        maintainer.embeddings.unload_text_model.return_value = {"b": 2}
        maintainer.embeddings_responder = MagicMock()

        maintainer._process_requests()
        handler = maintainer.embeddings_responder.check_for_request.call_args[0][0]

        self.assertEqual(handler("get_text_model_status", {}), {"a": 1})
        self.assertEqual(handler("unload_text_model", {}), {"b": 2})

    def test_context_treats_busy_reply_as_none(self, _trim: MagicMock) -> None:
        context = EmbeddingsContext.__new__(EmbeddingsContext)
        context.requestor = MagicMock()

        for reply in ("", [], None):
            context.requestor.send_data.return_value = reply
            self.assertIsNone(context.get_text_model_status())
            self.assertIsNone(context.unload_text_model())

        context.requestor.send_data.return_value = {"supported": True}
        self.assertEqual(context.get_text_model_status(), {"supported": True})
        context.requestor.send_data.assert_called_with("get_text_model_status", {})
        self.assertEqual(context.unload_text_model(), {"supported": True})
        context.requestor.send_data.assert_called_with("unload_text_model", {})


def _real_pg_url() -> str | None:
    return os.environ.get("FRIGATE_TEST_DB_URL")


if _real_pg_url():
    from frigate.test.test_postgres_integration import PostgresTestCase

    class TestTelemetryRealPostgres(PostgresTestCase):
        """Telemetry against a real PostgreSQL matches the SQLite structure."""

        def _app(self) -> Any:
            config = {
                "mqtt": {"host": "mqtt"},
                "database": {
                    "engine": "postgresql",
                    "url": _real_pg_url(),
                },
                "cameras": {
                    "front_door": {
                        "ffmpeg": {
                            "inputs": [
                                {
                                    "path": "rtsp://10.0.0.1:554/video",
                                    "roles": ["detect"],
                                }
                            ]
                        },
                        "detect": {"height": 1080, "width": 1920, "fps": 5},
                    }
                },
            }
            app = create_fastapi_app(
                FrigateConfig(**config),
                self.db,
                None,
                None,
                None,
                None,
                None,
                None,
                MagicMock(),
                DebugReplayManager(),
                enforce_default_admin=False,
            )
            app.embeddings = None
            return app

        def test_telemetry_on_postgresql(self) -> None:
            now = time.time()
            for rec_id, start, size in (
                ("p1", now - 100, 2.0),
                ("p2", now - 200, 1.0),
                ("p3", now - 3 * 86400, 5.0),
            ):
                Recordings.insert(
                    id=rec_id,
                    path=f"/media/{rec_id}.mp4",
                    camera="front_door",
                    start_time=start,
                    end_time=start + 10,
                    duration=10,
                    motion=0,
                    segment_size=size,
                ).execute()

            with (
                patch(
                    "frigate.api.falconview.shutil.disk_usage",
                    return_value=DiskUsage(100 << 30, 0, 30 << 20),
                ),
                AuthTestClient(self._app()) as client,
            ):
                resp = client.get("/falconview/system/telemetry")

            self.assertEqual(resp.status_code, 200)
            body = resp.json()
            assert_telemetry_shape(self, body)
            self.assertEqual(body["database"]["engine"], "postgresql")
            self.assertIsInstance(
                body["database"]["postgresql"]["max_connections"], int
            )
            self.assertIsInstance(
                body["database"]["postgresql"]["in_use_connections"], int
            )
            self.assertEqual(body["storage"]["recordings_bytes"], 8 << 20)
            self.assertEqual(
                body["storage"]["per_camera_daily_bytes"], {"front_door": 3 << 20}
            )
            self.assertEqual(body["storage"]["estimated_days_remaining"], 10.0)
            self.assertNotIn(urlparse_password(_real_pg_url()), resp.text)

        def test_daily_query_can_use_an_index(self) -> None:
            sql, params = falconview.daily_bytes_query(
                ["front_door"], time.time()
            ).sql()

            with self.db.atomic():
                # the table is tiny, so seq scans are turned off to show the
                # planner has an index for the bounds at all
                self.db.execute_sql("SET LOCAL enable_seqscan = off")
                plan = [
                    row[0]
                    for row in self.db.execute_sql(f"EXPLAIN {sql}", params).fetchall()
                ]

            text = "\n".join(plan)
            self.assertNotIn("Seq Scan on recordings", text)
            self.assertIn("Index", text)

        def test_recordings_bytes_query_can_use_index(self) -> None:
            with self.db.atomic():
                self.db.execute_sql("SET LOCAL enable_seqscan = off")
                plan = [
                    row[0]
                    for row in self.db.execute_sql(
                        f"EXPLAIN {falconview._POSTGRES_RECORDINGS_BYTES_SQL}"
                    ).fetchall()
                ]

            text = "\n".join(plan)
            self.assertNotIn("Seq Scan on recordings", text)
            self.assertIn("recordings_camera_segment_size", text)

        def test_telemetry_returns_200_on_inline_timeout_and_populates_in_background(
            self,
        ) -> None:
            now = time.time()
            for rec_id, start, size in (
                ("t1", now - 100, 3.0),
                ("t2", now - 200, 5.0),
            ):
                Recordings.insert(
                    id=rec_id,
                    path=f"/media/{rec_id}.mp4",
                    camera="front_door",
                    start_time=start,
                    end_time=start + 10,
                    duration=10,
                    motion=0,
                    segment_size=size,
                ).execute()

            app = self._app()
            app._recordings_bytes_cache = falconview._RecordingsBytesCache(
                inline_timeout_ms=50
            )
            real_query = falconview._query_recordings_bytes
            calls = 0
            # patching threading.Thread globally would also replace the thread
            # TestClient starts for its anyio portal and hang the client, so
            # track the background refresh method instead
            orig_background = falconview._RecordingsBytesCache._background_refresh
            background_runs: list[str] = []
            background_done = threading.Event()

            def tracked_background(
                cache: falconview._RecordingsBytesCache, db: Any
            ) -> None:
                background_runs.append(threading.current_thread().name)
                try:
                    orig_background(cache, db)
                finally:
                    background_done.set()

            def slow_then_real(db: Any = None) -> int:
                nonlocal calls
                calls += 1
                if calls == 1:
                    db.execute_sql("SELECT pg_sleep(0.3)")
                return real_query(db)

            with (
                patch(
                    "frigate.api.falconview.shutil.disk_usage",
                    return_value=DiskUsage(100 << 30, 0, 30 << 20),
                ),
                patch(
                    "frigate.api.falconview._query_recordings_bytes",
                    side_effect=slow_then_real,
                ),
                patch.object(
                    falconview._RecordingsBytesCache,
                    "_background_refresh",
                    tracked_background,
                ),
                AuthTestClient(app) as client,
            ):
                first = client.get("/falconview/system/telemetry")
                self.assertEqual(first.status_code, 200)
                first_body = first.json()
                assert_telemetry_shape(self, first_body)
                self.assertEqual(first_body["database"]["engine"], "postgresql")
                self.assertIsNone(first_body["storage"]["recordings_bytes"])

                self.assertTrue(background_done.wait(timeout=5))
                self.assertEqual(background_runs, ["fv-recordings-bytes"])

                second = client.get("/falconview/system/telemetry")
                self.assertEqual(second.status_code, 200)
                self.assertEqual(second.json()["storage"]["recordings_bytes"], 8 << 20)


def urlparse_password(url: str | None) -> str:
    from urllib.parse import urlsplit

    password = urlsplit(url or "").password
    # an empty marker never matches, when the URL has no password
    return password or "\x00no-password\x00"


if __name__ == "__main__":
    unittest.main()
