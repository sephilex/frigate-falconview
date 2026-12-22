"""Tests for Milestone B3a low-risk Tier-2 zero-restart hot reload."""

import logging
import os
import queue
import re
import tempfile
import threading
import time
import unittest
import uuid
from array import array
from collections import defaultdict
from contextlib import nullcontext
from multiprocessing import Event as MpEvent
from multiprocessing import Queue as MpQueue
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
from urllib.parse import urlsplit, urlunsplit

import numpy as np
import ruamel.yaml
import zmq

import frigate.comms.config_updater as config_updater_mod
from frigate.api import camera as camera_api
from frigate.api.fastapi_app import create_fastapi_app
from frigate.camera.state import CameraState
from frigate.comms.config_updater import ConfigPublisher
from frigate.comms.logger_updater import LoggerConfigSubscriber, apply_logger_config
from frigate.config import FrigateConfig, LoggerConfig, TelemetryConfig, UIConfig
from frigate.config.camera.updater import CameraConfigUpdatePublisher
from frigate.config.classification import SemanticSearchConfig, SemanticSearchModelEnum
from frigate.config.database import DatabaseConfig, PostgresPoolConfig
from frigate.config.env import FRIGATE_ENV_VARS
from frigate.config.holder import ConfigHolder
from frigate.config.logger import LogLevel
from frigate.db.factory import DbRole, create_database
from frigate.db.pg_compat import install_pg_compat
from frigate.db.postgres import FrigatePostgresDatabase
from frigate.embeddings.embeddings import (
    TEXT_MODEL_IDLE_UNLOAD_DISABLED,
    TEXT_MODEL_NOT_SUPPORTED,
    TEXT_MODEL_SEMANTIC_SEARCH_DISABLED,
    Embeddings,
)
from frigate.embeddings.lazy import IdleUnloadingModel
from frigate.embeddings.maintainer import EmbeddingMaintainer
from frigate.log import apply_log_levels
from frigate.models import Event, Recordings, ReviewSegment
from frigate.stats.emitter import StatsEmitter
from frigate.stats.util import stats_snapshot
from frigate.test.http_api.base_http_test import AuthTestClient, BaseTestHttp
from frigate.test.test_memory_and_lazy_embeddings import _FakeEmbedding, _wait_for
from frigate.track.object_processing import TrackedObjectProcessor
from frigate.track.tracked_object import TrackedObject
from frigate.util.restart_state import RestartStateTracker

PG_URL = "postgresql://u:p@db.example:5432/frigate"
TEST_DB_URL = os.environ.get("FRIGATE_TEST_DB_URL")


def _with_database(url: str, name: str) -> str:
    parts = urlsplit(url)
    return urlunsplit((parts.scheme, parts.netloc, f"/{name}", parts.query, ""))


def _vector(seed: int) -> bytes:
    values = [((seed * 7919 + i * 104729) % 1000) / 1000.0 + 0.001 for i in range(768)]
    return array("f", values).tobytes()


class _MutableFakeEmbedding(_FakeEmbedding):
    """Fake embedding that optionally starts already loaded."""

    def __init__(self, *, preloaded: bool = False) -> None:
        super().__init__()
        if preloaded:
            self.runner = object()
            self.feature_extractor = object()


class TestLoggerLevelsHotReload(unittest.TestCase):
    """Verify runtime logger level apply/change/reset and ZMQ propagation."""

    def setUp(self) -> None:
        root = logging.getLogger()
        self._orig_root_level = root.level
        self._test_logger_names = [
            f"frigate.test.hotreload.a.{uuid.uuid4().hex}",
            f"frigate.test.hotreload.b.{uuid.uuid4().hex}",
        ]

    def tearDown(self) -> None:
        apply_log_levels("info", {})
        for name in self._test_logger_names:
            logging.getLogger(name).setLevel(logging.NOTSET)
        logging.getLogger().setLevel(self._orig_root_level)

    def test_apply_log_levels_add_change_and_reset_removed_overrides(self) -> None:
        mod_a, mod_b = self._test_logger_names
        logger_a = logging.getLogger(mod_a)
        logger_b = logging.getLogger(mod_b)

        apply_log_levels("warning", {mod_a: "debug", mod_b: "error"})
        self.assertEqual(logging.getLogger().level, logging.WARNING)
        self.assertEqual(logger_a.level, logging.DEBUG)
        self.assertEqual(logger_b.level, logging.ERROR)

        # Update mod_a and drop mod_b; mod_b must reset back to NOTSET.
        apply_log_levels("warning", {mod_a: "info"})
        self.assertEqual(logger_a.level, logging.INFO)
        self.assertEqual(logger_b.level, logging.NOTSET)
        self.assertEqual(logger_b.getEffectiveLevel(), logging.WARNING)

        # Clear all overrides and change root back to error.
        apply_log_levels("error", {})
        self.assertEqual(logging.getLogger().level, logging.ERROR)
        self.assertEqual(logger_a.level, logging.NOTSET)
        self.assertEqual(logger_a.getEffectiveLevel(), logging.ERROR)

    def test_logger_config_subscriber_over_zmq_pubsub(self) -> None:
        mod_a = self._test_logger_names[0]
        logger_a = logging.getLogger(mod_a)

        with tempfile.TemporaryDirectory() as tmpdir:
            ipc_addr = f"ipc://{tmpdir}/config.ipc"
            with patch.object(config_updater_mod, "SOCKET_PUB_SUB", ipc_addr):
                publisher = ConfigPublisher()
                subscriber = LoggerConfigSubscriber()
                self.addCleanup(publisher.stop)
                self.addCleanup(subscriber.stop)

                # Wait briefly for ZMQ subscription handshake before publishing.
                time.sleep(0.1)

                publisher.publish(
                    "config/logger",
                    LoggerConfig(
                        default=LogLevel.warning, logs={mod_a: LogLevel.debug}
                    ),
                )

                self.assertTrue(
                    _wait_for(
                        lambda: (
                            subscriber.check_for_updates(),
                            logger_a.level == logging.DEBUG
                            and logging.getLogger().level == logging.WARNING,
                        )[1],
                        timeout=3.0,
                    )
                )

                # Removing override over ZMQ resets logger back to NOTSET.
                publisher.publish(
                    "config/logger",
                    LoggerConfig(default=LogLevel.error, logs={}),
                )

                self.assertTrue(
                    _wait_for(
                        lambda: (
                            subscriber.check_for_updates(),
                            logger_a.level == logging.NOTSET
                            and logging.getLogger().level == logging.ERROR,
                        )[1],
                        timeout=3.0,
                    )
                )

    def test_apply_logger_config_ignores_none_and_invalid(self) -> None:
        self.assertFalse(apply_logger_config(None))
        self.assertFalse(apply_logger_config({"invalid": True}))


class TestPostgresEfSearchHotReloadUnit(unittest.TestCase):
    """Verify query-level SET LOCAL hnsw.ef_search without server roundtrips."""

    def setUp(self) -> None:
        self.db = FrigatePostgresDatabase(
            PG_URL,
            role="embeddings",
            pool=PostgresPoolConfig(hnsw_ef_search=120),
        )
        self.calls: list[tuple[str, object]] = []

        def fake_execute(sql: str, params: object = None, commit: object = None):
            self.calls.append((sql, params))
            cursor = MagicMock()
            cursor.fetchall.return_value = []
            return cursor

        self.db.atomic = MagicMock(return_value=nullcontext())  # type: ignore[method-assign]
        self.db.execute_sql = fake_execute  # type: ignore[method-assign]
        self.db._existing_tables.add("vec_thumbnails")

    def test_validates_bounds_and_rejects_non_integers(self) -> None:
        self.assertEqual(self.db.hnsw_ef_search, 120)
        self.db.set_hnsw_ef_search(1)
        self.assertEqual(self.db.hnsw_ef_search, 1)
        self.db.set_hnsw_ef_search(1000)
        self.assertEqual(self.db.hnsw_ef_search, 1000)

        for bad_value in (0, -5, 1001, True, False, "200", 12.5):
            with self.assertRaises(ValueError):
                self.db.set_hnsw_ef_search(bad_value)  # type: ignore[arg-type]

    def test_search_embeddings_emits_updated_set_local_on_hnsw_path(self) -> None:
        self.db.search_embeddings("thumbnail", b"\0" * 3072, k=5, event_ids=None)
        self.db.atomic.assert_called_once()
        self.assertEqual(self.calls[0][0], "SET LOCAL hnsw.ef_search = 120")
        self.assertIn("ORDER BY distance LIMIT %s", self.calls[1][0])

        self.calls.clear()
        self.db.set_hnsw_ef_search(350)
        self.db.search_embeddings("thumbnail", b"\0" * 3072, k=5, event_ids=None)
        self.assertEqual(self.calls[0][0], "SET LOCAL hnsw.ef_search = 350")
        self.assertIn("ORDER BY distance LIMIT %s", self.calls[1][0])

        # Filtered searches bypass HNSW and should not emit SET LOCAL.
        self.calls.clear()
        self.db.search_embeddings("thumbnail", b"\0" * 3072, k=5, event_ids=["evt-1"])
        self.assertEqual(len(self.calls), 1)
        self.assertIn("WITH candidates AS MATERIALIZED", self.calls[0][0])


@unittest.skipUnless(TEST_DB_URL, "FRIGATE_TEST_DB_URL is not set")
class TestPostgresEfSearchHotReloadIntegration(unittest.TestCase):
    """Real PG16 + pgvector test verifying pooled connections observe SET LOCAL."""

    @classmethod
    def setUpClass(cls) -> None:
        assert TEST_DB_URL is not None
        cls.admin = create_database(
            DatabaseConfig(engine="postgresql", url=TEST_DB_URL), DbRole.TOOL
        )
        cls.db_name = f"frigate_hot_reload_{uuid.uuid4().hex[:10]}"
        cls.admin.execute_sql(f'CREATE DATABASE "{cls.db_name}"')
        cls.db: FrigatePostgresDatabase | None = None
        try:
            url = _with_database(TEST_DB_URL, cls.db_name)
            install_pg_compat()
            cls.db = FrigatePostgresDatabase(
                url,
                role="embeddings",
                pool=PostgresPoolConfig(max_connections=1, hnsw_ef_search=80),
            )
            cls.db.create_embeddings_tables()
            cls.db.upsert_embeddings(
                "vec_thumbnails", "thumbnail_embedding", {"evt-1": _vector(1)}
            )
        except Exception:
            cls._drop_database()
            raise

    @classmethod
    def _drop_database(cls) -> None:
        if cls.db is not None and not cls.db.is_closed():
            cls.db.close()
        cls.admin.execute_sql(
            "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
            "WHERE datname = %s AND pid <> pg_backend_pid()",
            (cls.db_name,),
        )
        cls.admin.execute_sql(f'DROP DATABASE IF EXISTS "{cls.db_name}"')
        cls.admin.close()

    @classmethod
    def tearDownClass(cls) -> None:
        cls._drop_database()

    def test_set_local_applies_on_existing_pooled_connection_without_reconnect(
        self,
    ) -> None:
        assert self.db is not None
        self.db.connect(reuse_if_open=True)
        pid_before = self.db.execute_sql("SELECT pg_backend_pid()").fetchone()[0]
        session_default = self.db.execute_sql("SHOW hnsw.ef_search").fetchone()[0]
        self.assertEqual(session_default, "80")

        seen_inside_tx: list[str] = []
        orig_execute = self.db.execute_sql

        def spy_execute(sql: str, params=None, *args, **kwargs):
            result = orig_execute(sql, params, *args, **kwargs)
            if sql.startswith('SELECT "id",') and "ORDER BY distance" in sql:
                show_row = orig_execute("SHOW hnsw.ef_search").fetchone()
                seen_inside_tx.append(show_row[0])
            return result

        with patch.object(self.db, "execute_sql", side_effect=spy_execute):
            rows_initial = self.db.search_embeddings("thumbnail", _vector(1), k=1)
            self.db.set_hnsw_ef_search(312)
            rows_updated = self.db.search_embeddings("thumbnail", _vector(1), k=1)

        pid_after = self.db.execute_sql("SELECT pg_backend_pid()").fetchone()[0]
        session_after = self.db.execute_sql("SHOW hnsw.ef_search").fetchone()[0]

        self.assertEqual(pid_before, pid_after)
        self.assertEqual(seen_inside_tx, ["80", "312"])
        # SET LOCAL reverts when the transaction commits, leaving pooled session intact.
        self.assertEqual(session_after, "80")
        self.assertEqual([r[0] for r in rows_initial], ["evt-1"])
        self.assertEqual([r[0] for r in rows_updated], ["evt-1"])


class TestSemanticSearchIdleUnloadHotReload(unittest.TestCase):
    """Verify IdleUnloadingModel and Embeddings.update_idle_unload live reload."""

    @patch("frigate.embeddings.lazy.trim_heap", return_value=False)
    def test_idle_unloading_model_set_timeout_pause_and_resume(
        self, _trim: MagicMock
    ) -> None:
        model = _FakeEmbedding()
        wrapper = IdleUnloadingModel(model, idle_timeout=60.0, check_interval=30.0)
        self.addCleanup(wrapper.stop, 2.0)

        wrapper(["hello"])
        self.assertTrue(wrapper.is_loaded)

        # Pause unloading with 0 without killing the watcher thread.
        wrapper.set_idle_timeout(0)
        self.assertTrue(wrapper.is_paused)
        self.assertTrue(wrapper._thread.is_alive())
        time.sleep(0.08)
        self.assertTrue(wrapper.is_loaded)

        # Resume with a short timeout and verify it wakes and unloads cleanly.
        wrapper.set_idle_timeout(0.04)
        self.assertFalse(wrapper.is_paused)
        self.assertEqual(wrapper._check_interval, 0.04)
        self.assertTrue(_wait_for(lambda: not wrapper.is_loaded, timeout=2.0))
        self.assertEqual(model.load_count, 1)

        # Lowering an already active positive timeout wakes watcher immediately too.
        wrapper(["reload"])
        self.assertTrue(wrapper.is_loaded)
        wrapper.pause()
        time.sleep(0.05)
        self.assertTrue(wrapper.is_loaded)
        wrapper.resume(0.03)
        self.assertTrue(_wait_for(lambda: not wrapper.is_loaded, timeout=2.0))

        for bad in (-1, True, float("nan"), float("inf")):
            with self.assertRaises(ValueError):
                wrapper.set_idle_timeout(bad)

    @patch("frigate.embeddings.lazy.trim_heap", return_value=False)
    def test_embeddings_update_idle_unload_jinav1_and_jinav2(
        self, _trim: MagicMock
    ) -> None:
        emb = Embeddings.__new__(Embeddings)
        emb._idle_lock = threading.Lock()
        emb._idle_models = []
        emb._text_idle_model = None
        emb._text_unload_reason = TEXT_MODEL_IDLE_UNLOAD_DISABLED
        emb.config = SimpleNamespace(
            semantic_search=SemanticSearchConfig(
                enabled=True,
                model=SemanticSearchModelEnum.jinav1,
                text_model_idle_unload=0,
            )
        )
        raw_text_model = _MutableFakeEmbedding(preloaded=True)
        emb._text_model = raw_text_model
        emb.text_embedding = raw_text_model
        self.addCleanup(emb.stop)

        # Initially disabled at 0.
        self.assertEqual(
            emb.get_text_model_status()["reason"], TEXT_MODEL_IDLE_UNLOAD_DISABLED
        )

        # Enable live idle unloading (wraps raw model lazily).
        emb.update_idle_unload(120)
        self.assertEqual(len(emb._idle_models), 1)
        self.assertTrue(emb.get_text_model_status()["supported"])
        self.assertTrue(emb.get_text_model_status()["loaded"])

        # Pause by setting back to 0 without losing wrapper thread.
        emb.update_idle_unload(0)
        self.assertEqual(len(emb._idle_models), 1)
        self.assertFalse(emb.get_text_model_status()["supported"])
        self.assertEqual(
            emb.get_text_model_status()["reason"], TEXT_MODEL_IDLE_UNLOAD_DISABLED
        )
        self.assertFalse(emb.unload_text_model()["success"])
        self.assertTrue(raw_text_model.runner is not None)

        # Re-enable with positive timeout on same wrapper.
        emb.update_idle_unload(15)
        self.assertEqual(len(emb._idle_models), 1)
        self.assertEqual(emb._text_idle_model.idle_timeout, 15.0)
        self.assertTrue(emb.get_text_model_status()["supported"])

        # JinaV2 split model updates cleanly.
        emb_v2 = Embeddings.__new__(Embeddings)
        emb_v2._idle_lock = threading.Lock()
        emb_v2._idle_models = []
        emb_v2._text_idle_model = None
        emb_v2._text_unload_reason = TEXT_MODEL_IDLE_UNLOAD_DISABLED
        emb_v2.config = SimpleNamespace(
            semantic_search=SemanticSearchConfig(
                enabled=True,
                model=SemanticSearchModelEnum.jinav2,
                text_model_idle_unload=0,
            )
        )
        split_model = _MutableFakeEmbedding(preloaded=False)
        split_model.uses_split_models = True
        split_model.text_runner = object()
        emb_v2.embedding = split_model
        self.addCleanup(emb_v2.stop)

        emb_v2.update_idle_unload(45)
        self.assertIsNotNone(emb_v2._text_idle_model)
        self.assertTrue(emb_v2.get_text_model_status()["supported"])

        # JinaV2 non-split and disabled semantic search never crash.
        emb_nonsplit = Embeddings.__new__(Embeddings)
        emb_nonsplit._idle_lock = threading.Lock()
        emb_nonsplit._idle_models = []
        emb_nonsplit._text_idle_model = None
        emb_nonsplit._text_unload_reason = TEXT_MODEL_NOT_SUPPORTED
        emb_nonsplit.config = SimpleNamespace(
            semantic_search=SemanticSearchConfig(
                enabled=True,
                model=SemanticSearchModelEnum.jinav2,
                text_model_idle_unload=300,
            )
        )
        emb_nonsplit.embedding = SimpleNamespace(uses_split_models=False)
        emb_nonsplit.update_idle_unload(60)
        self.assertEqual(
            emb_nonsplit.get_text_model_status()["reason"], TEXT_MODEL_NOT_SUPPORTED
        )

        emb_disabled = Embeddings.__new__(Embeddings)
        emb_disabled._idle_lock = threading.Lock()
        emb_disabled._idle_models = []
        emb_disabled._text_idle_model = None
        emb_disabled._text_unload_reason = TEXT_MODEL_SEMANTIC_SEARCH_DISABLED
        emb_disabled.config = SimpleNamespace(
            semantic_search=SemanticSearchConfig(
                enabled=False,
                text_model_idle_unload=0,
            )
        )
        emb_disabled.update_idle_unload(90)
        self.assertEqual(
            emb_disabled.get_text_model_status()["reason"],
            TEXT_MODEL_SEMANTIC_SEARCH_DISABLED,
        )

    def test_embedding_maintainer_check_enrichment_config_updates(self) -> None:
        maintainer = EmbeddingMaintainer.__new__(EmbeddingMaintainer)
        maintainer.config = SimpleNamespace(
            logger=LoggerConfig(),
            database=DatabaseConfig(),
            semantic_search=SemanticSearchConfig(),
            ui=UIConfig(),
            genai=None,
        )
        maintainer.genai_manager = MagicMock()
        maintainer.db = MagicMock()
        maintainer.embeddings = MagicMock()
        maintainer.realtime_processors = [MagicMock()]
        maintainer.post_processors = [MagicMock()]

        new_logger = LoggerConfig(default=LogLevel.debug)
        new_pool = PostgresPoolConfig(hnsw_ef_search=222)
        new_sem = SemanticSearchConfig(enabled=True, text_model_idle_unload=180)
        new_ui = UIConfig(unit_system="metric")

        maintainer.enrichment_config_subscriber = MagicMock()
        maintainer.enrichment_config_subscriber.check_for_update.side_effect = [
            ("config/logger", new_logger),
            ("config/database/pool", new_pool),
            ("config/semantic_search", new_sem),
            ("config/ui", new_ui),
            (None, None),
        ]

        with patch("frigate.embeddings.maintainer.apply_logger_config") as mock_log:
            maintainer._check_enrichment_config_updates()

        mock_log.assert_called_once_with(new_logger)
        maintainer.db.set_hnsw_ef_search.assert_called_once_with(222)
        maintainer.embeddings.update_idle_unload.assert_called_once_with(180)
        self.assertEqual(maintainer.config.ui.unit_system, "metric")
        maintainer.genai_manager.update_config.assert_not_called()


class TestLiveUiAndTelemetryHotReload(unittest.TestCase):
    """Verify telemetry.version_check and ui.unit_system hot reload."""

    def test_stats_snapshot_and_emitter_version_check_live_toggle(self) -> None:
        cfg_on = FrigateConfig(
            mqtt={"host": "mqtt"},
            cameras={},
            telemetry=TelemetryConfig(version_check=True),
        )
        cfg_off = FrigateConfig(
            mqtt={"host": "mqtt"},
            cameras={},
            telemetry=TelemetryConfig(version_check=False),
        )
        tracking = {
            "camera_metrics": {},
            "embeddings_metrics": SimpleNamespace(
                image_embeddings_speed=SimpleNamespace(value=0.0),
                image_embeddings_eps=SimpleNamespace(value=0.0),
                text_embeddings_speed=SimpleNamespace(value=0.0),
                text_embeddings_eps=SimpleNamespace(value=0.0),
                face_rec_speed=SimpleNamespace(value=0.0),
                face_rec_fps=SimpleNamespace(value=0.0),
                alpr_speed=SimpleNamespace(value=0.0),
                alpr_pps=SimpleNamespace(value=0.0),
                yolov9_plate_speed=SimpleNamespace(value=0.0),
                yolov9_plate_pps=SimpleNamespace(value=0.0),
                bird_speed=SimpleNamespace(value=0.0),
                bird_cps=SimpleNamespace(value=0.0),
                review_desc_speed=SimpleNamespace(value=0.0),
                review_desc_dps=SimpleNamespace(value=0.0),
                object_desc_speed=SimpleNamespace(value=0.0),
                object_desc_dps=SimpleNamespace(value=0.0),
                audio_transcription_speed=SimpleNamespace(value=0.0),
                audio_transcription_eps=SimpleNamespace(value=0.0),
                classification_speeds={},
                classification_cps={},
            ),
            "detectors": {},
            "started": 1000,
            "latest_frigate_version": "0.16.0",
            "last_updated": 1000,
            "processes": {},
        }

        snap_off = stats_snapshot(cfg_off, tracking, {})
        self.assertEqual(snap_off["service"]["latest_version"], "disabled")
        self.assertEqual(tracking["latest_frigate_version"], "disabled")

        with patch("frigate.stats.util.get_latest_version", return_value="0.17.1"):
            snap_on = stats_snapshot(cfg_on, tracking, {})
        self.assertEqual(snap_on["service"]["latest_version"], "0.17.1")

        # Exercise StatsEmitter with ConfigHolder and telemetry ZMQ subscriber.
        holder = ConfigHolder(cfg_on)
        with (
            patch("frigate.stats.emitter.InterProcessRequestor"),
            patch("frigate.stats.emitter.ConfigSubscriber") as mock_sub_cls,
            patch("frigate.stats.emitter.LoggerConfigSubscriber") as mock_log_sub_cls,
        ):
            mock_telemetry_sub = MagicMock()
            mock_telemetry_sub.check_for_update.return_value = (None, None)
            mock_mqtt_sub = MagicMock()
            mock_mqtt_sub.check_for_update.return_value = (None, None)

            def _make_config_sub(topic: str, **_kwargs):
                if topic == "config/telemetry":
                    return mock_telemetry_sub
                if topic == "config/mqtt":
                    return mock_mqtt_sub
                raise AssertionError(f"Unexpected ConfigSubscriber topic: {topic}")

            mock_sub_cls.side_effect = _make_config_sub
            mock_log_sub = mock_log_sub_cls.return_value
            emitter = StatsEmitter(cfg_on, tracking, MpEvent(), config_holder=holder)
            self.addCleanup(emitter.stop)

            emitter.stats_history.append(
                {"service": {"latest_version": "0.17.1", "version": "0.17.0"}}
            )

            holder.set(cfg_off)
            latest = emitter.get_latest_stats()
            self.assertEqual(latest["service"]["latest_version"], "disabled")
            self.assertEqual(tracking["latest_frigate_version"], "disabled")

            # get_latest_stats must never block waiting on GitHub when re-enabled.
            with patch.object(
                emitter, "sync_version_check", return_value="disabled"
            ) as mock_sync:
                holder.set(cfg_on)
                emitter.get_latest_stats()
                mock_sync.assert_called_once_with(background=True)

            # sync_version_check(background=False) skips when background refresh is active.
            with patch("frigate.stats.emitter.get_latest_version") as mock_get_ver:
                with emitter._version_lock:
                    emitter._version_refresh_in_progress = True
                try:
                    result = emitter.sync_version_check(background=False)
                finally:
                    with emitter._version_lock:
                        emitter._version_refresh_in_progress = False
                self.assertEqual(result, "disabled")
                mock_get_ver.assert_not_called()

            with patch(
                "frigate.stats.emitter.get_latest_version", return_value="0.18.0"
            ):
                mock_telemetry_sub.check_for_update.side_effect = [
                    ("config/telemetry", TelemetryConfig(version_check=True)),
                    (None, None),
                ]
                emitter.check_config_updates()
                mock_log_sub.check_for_updates.assert_called_once()
                self.assertEqual(tracking["latest_frigate_version"], "0.18.0")
                self.assertEqual(
                    emitter.stats_history[-1]["service"]["latest_version"], "0.18.0"
                )

    def test_tracked_object_ui_unit_system_live_switch(self) -> None:
        cameras_dict = {
            "front_door": {
                "ffmpeg": {
                    "inputs": [
                        {"path": "rtsp://10.0.0.1:554/video", "roles": ["detect"]}
                    ]
                },
                "detect": {"height": 100, "width": 100, "fps": 5},
                "objects": {
                    "track": ["person"],
                    "filters": {"person": {"threshold": 0.5}},
                },
                "zones": {
                    "road": {
                        "coordinates": "0,0,1,0,1,1,0,1",
                        "distances": [10, 10, 10, 10],
                        "inertia": 1,
                    }
                },
            }
        }
        cfg = FrigateConfig(
            mqtt={"host": "mqtt"},
            ui=UIConfig(unit_system="imperial"),
            model={"labelmap": {0: "person"}},
            cameras=cameras_dict,
        )
        cam_cfg = cfg.cameras["front_door"]
        obj_data = {
            "id": "obj-1",
            "label": "person",
            "score": 0.9,
            "score_history": [0.9],
            "box": [10, 10, 50, 50],
            "centroid": (30, 30),
            "area": 1600,
            "ratio": 1.0,
            "region": [0, 0, 100, 100],
            "start_time": 100.0,
            "frame_time": 101.0,
            "motionless_count": 0,
            "position_changes": 1,
            "estimate_velocity": np.array([1.0, 0.0]),
            "false_positive": False,
            "attributes": [],
        }

        holder = ConfigHolder(cfg)
        tracked = TrackedObject(
            cfg.model,
            cam_cfg,
            cfg.ui,
            {},
            dict(obj_data),
            config_holder=holder,
        )

        # Verify unit conversion picks up live changes across CameraState & TrackedObjectProcessor.
        with (
            patch(
                "frigate.track.tracked_object.calculate_real_world_speed",
                return_value=(10.0, 0.0),
            ),
            patch("frigate.track.tracked_object.cv2.pointPolygonTest", return_value=1),
        ):
            tracked.update(101.0, dict(obj_data), has_valid_frame=False)
            self.assertAlmostEqual(tracked.current_estimated_speed, 6.81818, places=4)

            cfg_metric = FrigateConfig(
                mqtt={"host": "mqtt"},
                ui=UIConfig(unit_system="metric"),
                model={"labelmap": {0: "person"}},
                cameras=cameras_dict,
            )
            holder.set(cfg_metric)
            second_frame = dict(obj_data)
            second_frame["frame_time"] = 102.0
            tracked.update(102.0, second_frame, has_valid_frame=False)
            self.assertAlmostEqual(tracked.current_estimated_speed, 36.0, places=4)

        # Also test TrackedObjectProcessor.update_ui_config updating CameraState objects.
        processor = TrackedObjectProcessor.__new__(TrackedObjectProcessor)
        processor.config = cfg
        state = CameraState("front_door", cfg, MagicMock(), MagicMock())
        state_obj = TrackedObject(
            cfg.model,
            cam_cfg,
            cfg.ui,
            {},
            dict(obj_data),
            ui_config_getter=lambda: state.config.ui,
        )
        state.tracked_objects["obj-2"] = state_obj
        processor.camera_states = {"front_door": state}

        processor.update_ui_config(UIConfig(unit_system="metric"))
        self.assertEqual(state_obj.ui_config.unit_system, "metric")

        processor.ui_config_subscriber = MagicMock()
        processor.ui_config_subscriber.check_for_update.side_effect = [
            ("config/ui", UIConfig(unit_system="imperial")),
            (None, None),
        ]
        processor._check_ui_config_updates()
        self.assertEqual(state_obj.ui_config.unit_system, "imperial")
        # Sanity ensure MpQueue reference stays unused cleanly
        self.assertIsNotNone(MpQueue)

    def test_swap_runtime_config_and_ui_updates_race_free_with_object_dict_mutations(
        self,
    ) -> None:
        from frigate.api.config_util import swap_runtime_config

        cfg_imperial = FrigateConfig(
            mqtt={"host": "mqtt"},
            ui=UIConfig(unit_system="imperial"),
            cameras={
                "front_door": {
                    "ffmpeg": {
                        "inputs": [
                            {"path": "rtsp://10.0.0.1:554/video", "roles": ["detect"]}
                        ]
                    },
                    "detect": {"height": 100, "width": 100, "fps": 5},
                }
            },
        )
        cfg_metric = FrigateConfig(
            mqtt={"host": "mqtt"},
            ui=UIConfig(unit_system="metric"),
            cameras={
                "front_door": {
                    "ffmpeg": {
                        "inputs": [
                            {"path": "rtsp://10.0.0.1:554/video", "roles": ["detect"]}
                        ]
                    },
                    "detect": {"height": 100, "width": 100, "fps": 5},
                }
            },
        )

        processor = TrackedObjectProcessor.__new__(TrackedObjectProcessor)
        processor.config = cfg_imperial
        state = CameraState("front_door", cfg_imperial, MagicMock(), MagicMock())
        processor.camera_states = {"front_door": state}
        ui_updates = [
            ("config/ui", UIConfig(unit_system="metric" if i % 2 == 0 else "imperial"))
            for i in range(200)
        ]
        idx = 0
        sub_lock = threading.Lock()

        def next_ui_update():
            nonlocal idx
            with sub_lock:
                if idx < len(ui_updates):
                    item = ui_updates[idx]
                    idx += 1
                    return item
                return (None, None)

        processor.ui_config_subscriber = MagicMock()
        processor.ui_config_subscriber.check_for_update.side_effect = next_ui_update

        fake_app = MagicMock()
        fake_app.config_holder = ConfigHolder(cfg_imperial)
        fake_app.profile_manager = None
        fake_app.stats_emitter = None
        fake_app.dispatcher = None
        fake_app.detected_frames_processor = processor

        errors: list[Exception] = []
        stop = threading.Event()

        def processor_loop() -> None:
            try:
                for step in range(200):
                    processor._check_ui_config_updates()
                    obj_id = f"obj-{step % 10}"
                    if step % 3 == 0 and obj_id in state.tracked_objects:
                        state.tracked_objects.pop(obj_id)
                    else:
                        dummy = SimpleNamespace(
                            _ui_config_getter=None, _config_holder=None
                        )
                        state.tracked_objects[obj_id] = dummy  # type: ignore[assignment]
            except Exception as exc:  # pragma: no cover - regression guard
                errors.append(exc)
            finally:
                stop.set()

        def swap_loop() -> None:
            try:
                for step in range(200):
                    if stop.is_set():
                        break
                    swap_runtime_config(
                        fake_app, cfg_metric if step % 2 == 0 else cfg_imperial
                    )
            except Exception as exc:  # pragma: no cover - regression guard
                errors.append(exc)

        t1 = threading.Thread(target=processor_loop)
        t2 = threading.Thread(target=swap_loop)
        t1.start()
        t2.start()
        t1.join(timeout=5)
        t2.join(timeout=5)

        self.assertEqual(errors, [])


class TestGo2rtcStreamLiveSync(BaseTestHttp):
    """Audit GET/PUT/DELETE /go2rtc/streams/{stream_name} edge cases."""

    def setUp(self) -> None:
        super().setUp(models=[Event, Recordings, ReviewSegment])
        self._orig_env = dict(FRIGATE_ENV_VARS)
        self.minimal_config = {
            "mqtt": {"host": "mqtt"},
            "cameras": {
                "front_door": {
                    "ffmpeg": {
                        "inputs": [
                            {"path": "rtsp://10.0.0.1:554/video", "roles": ["detect"]}
                        ]
                    },
                    "detect": {"height": 1080, "width": 1920, "fps": 5},
                }
            },
        }

    def tearDown(self) -> None:
        FRIGATE_ENV_VARS.clear()
        FRIGATE_ENV_VARS.update(self._orig_env)
        super().tearDown()

    def _app(self):
        return create_fastapi_app(
            FrigateConfig(**self.minimal_config),
            self.db,
            None,
            None,
            None,
            None,
            None,
            None,
            None,
            None,
            enforce_default_admin=False,
        )

    def test_put_single_and_multi_src_and_restrictions(self) -> None:
        app = self._app()
        ok_resp = type("R", (), {"ok": True, "status_code": 200, "text": "ok"})()

        with patch("frigate.api.camera.requests.put", return_value=ok_resp) as mock_put:
            with AuthTestClient(app) as client:
                # Single src preserves string type.
                resp_single = client.put(
                    "/go2rtc/streams/front_door?src=rtsp://10.0.0.1/main"
                )
                self.assertEqual(resp_single.status_code, 200)
                self.assertEqual(
                    mock_put.call_args.kwargs["params"],
                    {"name": "front_door", "src": "rtsp://10.0.0.1/main"},
                )

                # Multi-src forwards list[str] cleanly.
                mock_put.reset_mock()
                resp_multi = client.put(
                    "/go2rtc/streams/front_door?src=rtsp://10.0.0.1/main&src=ffmpeg:front_door%23audio=opus"
                )
                self.assertEqual(resp_multi.status_code, 200)
                self.assertEqual(
                    mock_put.call_args.kwargs["params"],
                    {
                        "name": "front_door",
                        "src": [
                            "rtsp://10.0.0.1/main",
                            "ffmpeg:front_door#audio=opus",
                        ],
                    },
                )

                # Multi-src containing any restricted source must fail with 400.
                mock_put.reset_mock()
                resp_bad = client.put(
                    "/go2rtc/streams/front_door?src=rtsp://10.0.0.1/main&src=exec:/bin/sh"
                )
                self.assertEqual(resp_bad.status_code, 400)
                mock_put.assert_not_called()

                # Env variable expanding to restricted source must fail with 400.
                FRIGATE_ENV_VARS["FRIGATE_BAD_SRC"] = "exec:/usr/bin/id"
                resp_env_bad = client.put(
                    "/go2rtc/streams/front_door?src={FRIGATE_BAD_SRC}"
                )
                self.assertEqual(resp_env_bad.status_code, 400)
                mock_put.assert_not_called()

    def test_invalid_stream_names_null_producers_and_request_errors(self) -> None:
        app = self._app()
        with AuthTestClient(app) as client:
            for invalid in ("foo..bar", "bad%20name", "bad%5Cname", "bad%0Aname"):
                for method in (client.put, client.delete):
                    resp = method(f"/go2rtc/streams/{invalid}")
                    self.assertEqual(resp.status_code, 400)
                    self.assertEqual(resp.json()["success"], False)

            # GET preserves upstream semantics except control characters.
            resp_get_ctrl = client.get("/go2rtc/streams/bad%0Aname")
            self.assertEqual(resp_get_ctrl.status_code, 400)
            self.assertEqual(resp_get_ctrl.json()["success"], False)

            upstream_err = type("R", (), {"ok": False, "status_code": 404})()
            with patch(
                "frigate.api.camera.requests.get", return_value=upstream_err
            ) as mock_get:
                resp_get_dot = client.get("/go2rtc/streams/cam.sub")
                self.assertEqual(resp_get_dot.status_code, 500)
                mock_get.assert_called_once()

            for direct_invalid in ("", "..", "bad/name"):
                self.assertEqual(
                    camera_api.go2rtc_add_stream(
                        request=MagicMock(),
                        stream_name=direct_invalid,
                        src="rtsp://10.0.0.1/main",
                    ).status_code,
                    400,
                )
                self.assertEqual(
                    camera_api.go2rtc_delete_stream(direct_invalid).status_code,
                    400,
                )
            self.assertEqual(
                camera_api.go2rtc_camera_stream(
                    request=MagicMock(),
                    stream_name="",
                ).status_code,
                400,
            )
            self.assertEqual(
                camera_api.go2rtc_camera_stream(
                    request=MagicMock(),
                    stream_name="bad\nname",
                ).status_code,
                400,
            )

            # Null producers from go2rtc must not crash GET /go2rtc/streams/{name}.
            null_prod_resp = MagicMock(ok=True, status_code=200)
            null_prod_resp.json.return_value = {"producers": None, "consumers": []}
            with patch("frigate.api.camera.requests.get", return_value=null_prod_resp):
                resp = client.get("/go2rtc/streams/front_door")
                self.assertEqual(resp.status_code, 200)
                self.assertIsNone(resp.json()["producers"])

            # RequestException returns clean 500 JSONResponse across GET endpoints.
            with patch(
                "frigate.api.camera.requests.get",
                side_effect=camera_api.requests.ConnectionError("go2rtc down"),
            ):
                resp_all = client.get("/go2rtc/streams")
                resp_one = client.get("/go2rtc/streams/front_door")
                self.assertEqual(resp_all.status_code, 500)
                self.assertEqual(resp_one.status_code, 500)

            # Upstream error status on PUT/DELETE is preserved.
            err_resp = type(
                "R", (), {"ok": False, "status_code": 404, "text": "not found"}
            )()
            with patch("frigate.api.camera.requests.delete", return_value=err_resp):
                resp_del = client.delete("/go2rtc/streams/front_door")
                self.assertEqual(resp_del.status_code, 404)


class TestConfigSetHotReloadEndpoint(BaseTestHttp):
    """Verify PUT /config/set dispatches B3a hot-reload without pending restart."""

    def setUp(self) -> None:
        super().setUp(models=[Event, Recordings, ReviewSegment])
        self.minimal_config = {
            "mqtt": {"host": "mqtt"},
            "cameras": {
                "front_door": {
                    "ffmpeg": {
                        "inputs": [
                            {"path": "rtsp://10.0.0.1:554/video", "roles": ["detect"]}
                        ]
                    },
                    "detect": {"height": 1080, "width": 1920, "fps": 5},
                }
            },
        }

    def _build_app(self, config_path: str):
        mock_publisher = MagicMock(spec=CameraConfigUpdatePublisher)
        mock_publisher.publisher = MagicMock()
        mock_stats_emitter = MagicMock(spec=StatsEmitter)
        mock_stats_emitter.sync_version_check = MagicMock()
        mock_frames_proc = MagicMock(spec=TrackedObjectProcessor)
        mock_frames_proc.update_ui_config = MagicMock()

        app = create_fastapi_app(
            FrigateConfig(**self.minimal_config),
            self.db,
            None,
            None,
            None,
            None,
            mock_stats_emitter,
            mock_frames_proc,
            mock_publisher,
            None,
            enforce_default_admin=False,
        )
        app.restart_state = RestartStateTracker(config_file=config_path)
        return app, mock_publisher

    @patch("frigate.api.app.apply_log_levels")
    @patch("frigate.api.app.find_config_file")
    def test_put_config_set_hot_reloads_all_b3a_sections(
        self,
        mock_find_config: MagicMock,
        mock_apply_logs: MagicMock,
    ) -> None:
        yaml = ruamel.yaml.YAML()
        with tempfile.NamedTemporaryFile(mode="w", suffix=".yml", delete=False) as f:
            yaml.dump(self.minimal_config, f)
            config_path = f.name
        self.addCleanup(lambda: os.path.exists(config_path) and os.unlink(config_path))
        mock_find_config.return_value = config_path

        app, mock_publisher = self._build_app(config_path)
        mock_pg_setter = MagicMock()
        app.frigate_database.set_hnsw_ef_search = mock_pg_setter  # type: ignore[attr-defined]

        payloads = [
            (
                {
                    "config_data": {
                        "logger": {
                            "default": "warning",
                            "logs": {"frigate.api": "debug"},
                        }
                    },
                    "requires_restart": 0,
                },
                "config/logger",
            ),
            (
                {
                    "config_data": {"database": {"pool": {"hnsw_ef_search": 240}}},
                    "requires_restart": 0,
                },
                "config/database/pool",
            ),
            (
                {
                    "config_data": {"semantic_search": {"text_model_idle_unload": 300}},
                    "requires_restart": 0,
                    "update_topic": "config/semantic_search",
                },
                "config/semantic_search",
            ),
            (
                {
                    "config_data": {"telemetry": {"version_check": False}},
                    "requires_restart": 0,
                },
                "config/telemetry",
            ),
            (
                {
                    "config_data": {"ui": {"unit_system": "metric"}},
                    "requires_restart": 0,
                },
                "config/ui",
            ),
        ]

        with AuthTestClient(app) as client:
            for body, expected_topic in payloads:
                mock_publisher.publisher.publish.reset_mock()
                resp = client.put("/config/set", json=body)
                self.assertEqual(resp.status_code, 200)
                self.assertEqual(
                    resp.json(),
                    {"success": True, "message": "Config successfully updated"},
                )
                published_topics = [
                    call.args[0]
                    for call in mock_publisher.publisher.publish.call_args_list
                ]
                self.assertEqual(published_topics, [expected_topic])

        mock_apply_logs.assert_called()
        mock_pg_setter.assert_called_once_with(240)
        self.assertFalse(app.restart_state.snapshot()["restart_required"])
        self.assertEqual(app.restart_state.snapshot()["pending_changes"], [])

        # Confirm restart_required DOES mark True for non-hot-reload updates.
        with AuthTestClient(app) as client:
            resp_restart = client.put(
                "/config/set",
                json={"config_data": {"mqtt": {"port": 1884}}, "requires_restart": 1},
            )
        self.assertEqual(resp_restart.status_code, 200)
        self.assertIn("restart to apply", resp_restart.json()["message"])
        self.assertTrue(app.restart_state.snapshot()["restart_required"])
        self.assertTrue(
            any(
                entry["key"] == "mqtt.port"
                for entry in app.restart_state.snapshot()["pending_changes"]
            )
        )

        # database.pool fields other than hnsw_ef_search must NOT hot-reload on config/database/pool.
        mock_pg_setter.reset_mock()
        mock_publisher.publisher.publish.reset_mock()
        with AuthTestClient(app) as client:
            resp_pool_other = client.put(
                "/config/set",
                json={
                    "config_data": {"database": {"pool": {"max_connections": 8}}},
                    "requires_restart": 0,
                },
            )
        self.assertEqual(resp_pool_other.status_code, 200)
        mock_pg_setter.assert_not_called()
        mock_publisher.publisher.publish.assert_not_called()

        # Post-save ZMQ error during hot reload must not return HTTP 500.
        mock_publisher.publisher.publish.side_effect = zmq.ZMQError()
        with AuthTestClient(app) as client:
            resp_zmq_err = client.put(
                "/config/set",
                json={
                    "config_data": {"ui": {"unit_system": "imperial"}},
                    "requires_restart": 0,
                },
            )
        self.assertEqual(resp_zmq_err.status_code, 200)
        self.assertTrue(resp_zmq_err.json()["success"])

    def test_frontend_camera_update_enum_matches_backend(self) -> None:
        from frigate.config.camera.updater import CameraConfigUpdateEnum

        repo_root = Path(__file__).resolve().parents[2]
        frontend_root = repo_root / "falconview-web"
        if not frontend_root.is_dir():
            self.skipTest(
                "falconview-web sources are not present in this runtime container"
            )
        effect_meta_path = frontend_root / "src/features/settings/effectMeta.ts"
        self.assertTrue(
            effect_meta_path.is_file(),
            f"Missing expected settings file: {effect_meta_path}",
        )
        effect_meta = effect_meta_path.read_text(encoding="utf-8")

        cam_match = re.search(
            r"export const BACKEND_CAMERA_UPDATE_ENUMS:\s*ReadonlySet<string>\s*=\s*new Set\(\[(.*?)\]\);",
            effect_meta,
            re.DOTALL,
        )
        self.assertIsNotNone(cam_match)
        frontend_camera_enums = set(re.findall(r'"([^"]+)"', cam_match.group(1)))
        backend_camera_enums = {member.value for member in CameraConfigUpdateEnum}
        self.assertEqual(frontend_camera_enums, backend_camera_enums)

        global_match = re.search(
            r"export const BACKEND_GLOBAL_SUBSCRIBER_TOPICS:\s*ReadonlySet<string>\s*=\s*new Set\(\[(.*?)\]\);",
            effect_meta,
            re.DOTALL,
        )
        self.assertIsNotNone(global_match)
        frontend_global_topics = set(re.findall(r'"([^"]+)"', global_match.group(1)))
        for forbidden in (
            "config/record",
            "config/ffmpeg",
            "config/proxy",
            "config/detect",
            "config/motion",
        ):
            self.assertNotIn(forbidden, frontend_global_topics)


class TestWorkerLoopHotReloadRegression(unittest.TestCase):
    """Smoke tests verifying worker loop control flow with LoggerConfigSubscriber."""

    def test_recording_maintainer_run_calls_move_files_and_sleeps(self) -> None:
        from frigate.record.maintainer import RecordingMaintainer

        maintainer = RecordingMaintainer.__new__(RecordingMaintainer)
        maintainer.config = MagicMock()
        maintainer.config.cameras = {}
        maintainer.stop_event = MagicMock()
        maintainer.stop_event.is_set.side_effect = [
            False,
            False,
            False,
            False,
            True,
        ]
        maintainer.config_subscriber = MagicMock()
        maintainer.detection_subscriber = MagicMock()
        maintainer.detection_subscriber.check_for_update.return_value = None
        maintainer.requestor = MagicMock()
        maintainer.recordings_publisher = MagicMock()
        maintainer.object_recordings_info = defaultdict(list)
        maintainer.audio_recordings_info = defaultdict(list)
        maintainer.move_files = AsyncMock()

        sleep_calls: list[float] = []
        with (
            patch("frigate.record.maintainer.LoggerConfigSubscriber") as mock_log_cls,
            patch(
                "frigate.record.maintainer.time.sleep",
                side_effect=lambda secs: sleep_calls.append(secs),
            ),
        ):
            maintainer.run()

        self.assertGreaterEqual(maintainer.move_files.await_count, 2)
        self.assertGreaterEqual(len(sleep_calls), 2)
        self.assertEqual(sleep_calls[0], 0.0)
        self.assertGreater(sleep_calls[1], 0.0)
        mock_log_cls.return_value.check_for_updates.assert_called()
        mock_log_cls.return_value.stop.assert_called_once()

    def test_review_maintainer_run_drains_detection_subscriber(self) -> None:
        from frigate.review.maintainer import ReviewSegmentMaintainer

        maintainer = ReviewSegmentMaintainer.__new__(ReviewSegmentMaintainer)
        maintainer.stop_event = MagicMock()
        maintainer.stop_event.is_set.side_effect = [False, True]
        maintainer.config_subscriber = MagicMock()
        maintainer.config_subscriber.check_for_updates.return_value = {}
        maintainer.detection_subscriber = MagicMock()
        maintainer.detection_subscriber.check_for_update.return_value = None
        maintainer.requestor = MagicMock()

        with patch("frigate.review.maintainer.LoggerConfigSubscriber") as mock_log_cls:
            maintainer.run()

        maintainer.detection_subscriber.check_for_update.assert_called_once_with(
            timeout=1
        )
        mock_log_cls.return_value.check_for_updates.assert_called_once()
        mock_log_cls.return_value.stop.assert_called_once()

    def test_camera_watchdog_run_executes_loop_body(self) -> None:
        from frigate.video.ffmpeg import CameraWatchdog

        watchdog = CameraWatchdog.__new__(CameraWatchdog)
        watchdog.stop_event = MagicMock()
        watchdog.stop_event.wait.side_effect = [False, True]
        watchdog.config = MagicMock()
        watchdog.config.name = "front_door"
        watchdog.config.enabled = False
        watchdog.config.record.enabled = False
        watchdog.config.record.enabled_in_config = False
        watchdog.was_enabled = False
        watchdog.was_record_enabled_in_config = False
        watchdog.sleeptime = 0
        watchdog.logger = MagicMock()
        watchdog.logpipe = MagicMock()
        watchdog.config_subscriber = MagicMock()
        watchdog.segment_subscriber = MagicMock()
        watchdog._update_enabled_state = MagicMock(return_value=False)
        watchdog._check_config_updates = MagicMock(return_value={})
        watchdog.stop_all_ffmpeg = MagicMock()

        with (
            patch("frigate.video.ffmpeg.LoggerConfigSubscriber") as mock_log_cls,
            patch("frigate.video.ffmpeg.time.sleep"),
        ):
            watchdog.run()

        watchdog._check_config_updates.assert_called_once()
        mock_log_cls.return_value.check_for_updates.assert_called_once()
        mock_log_cls.return_value.stop.assert_called_once()

    def test_detect_process_frames_exits_cleanly_on_empty_queue(self) -> None:
        from frigate.video.detect import process_frames

        model_cfg = MagicMock(
            attributes_map={},
            all_attributes=[],
            width=320,
            height=320,
            input_pixel_format="rgb",
        )
        cam_cfg = MagicMock(
            type="standard",
            enabled=True,
            detect=MagicMock(
                enabled=True,
                min_initialized=1,
                stationary=MagicMock(interval=1, threshold=1),
            ),
        )
        cam_cfg.name = "front_door"
        stop_event = MagicMock()
        stop_event.is_set.side_effect = [False, True]
        motion_detector = MagicMock()
        requestor = MagicMock()
        camera_metrics = MagicMock(frame_queue=queue.Queue())

        with (
            patch("frigate.video.detect.CameraConfigUpdateSubscriber") as mock_cfg_sub,
            patch("frigate.video.detect.LoggerConfigSubscriber") as mock_log_cls,
        ):
            mock_cfg_sub.return_value.check_for_updates.return_value = {}
            process_frames(
                requestor=requestor,
                frame_queue=queue.Queue(),
                frame_shape=(100, 100),
                model_config=model_cfg,
                camera_config=cam_cfg,
                frame_manager=MagicMock(),
                motion_detector=motion_detector,
                object_detector=MagicMock(),
                object_tracker=MagicMock(),
                detected_objects_queue=queue.Queue(),
                camera_metrics=camera_metrics,
                stop_event=stop_event,
                ptz_metrics=MagicMock(),
                region_grid=[],
                exit_on_empty=True,
            )

        mock_log_cls.return_value.check_for_updates.assert_called_once()
        mock_log_cls.return_value.stop.assert_called_once()
        motion_detector.stop.assert_called_once()


if __name__ == "__main__":
    unittest.main()
