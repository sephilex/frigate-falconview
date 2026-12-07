"""Unit tests for the PostgreSQL compatibility layer that need no PostgreSQL server."""

import logging
import os
import sqlite3
import tempfile
import unittest
from unittest.mock import MagicMock, patch

import ruamel.yaml
from peewee import CharField, CompositeKey, FloatField, IntegerField, Model, fn
from playhouse import sqlite_ext
from playhouse.sqlite_ext import SqliteExtDatabase
from pydantic import ValidationError

from frigate.config.database import (
    DatabaseConfig,
    DatabaseEngineEnum,
    PostgresPoolConfig,
    SqliteImportModeEnum,
)
from frigate.db import maintenance
from frigate.db.factory import DbRole, create_database, create_migration_database
from frigate.db.fields import JSONField, pg_json_path_literal
from frigate.db.maintenance import (
    SqliteImportRequiredError,
    checkpoint_wal_if_needed,
    guard_sqlite_import,
    sqlite_database_has_data,
    vacuum_if_needed_for_config,
)
from frigate.db.pg_compat import glob_to_like
from frigate.db.pg_schema.schema import BASELINE_MIGRATIONS, MIGRATIONS_PG_DIR
from frigate.db.postgres import (
    DEFAULT_POOL_SIZES,
    FrigatePostgresDatabase,
    build_session_options,
)
from frigate.db.url import REDACTED_PASSWORD, redact_database_url
from frigate.models import Event, Recordings, ReviewSegment
from frigate.test.http_api.base_http_test import AuthTestClient, BaseTestHttp

PG_URL = "postgresql://frigate:s3cr3t-pw@db.example:5432/frigate"
SECRET = "s3cr3t-pw"

# nothing in these tests opens a connection, the URL only has to parse
pg_db = FrigatePostgresDatabase(PG_URL, role="tool", pool=PostgresPoolConfig())
sqlite_db = SqliteExtDatabase(":memory:")


class GoldenEvent(Model):
    id = CharField(primary_key=True)
    label = CharField()
    camera = CharField()
    start_time = FloatField()
    area = IntegerField(null=True)
    data = JSONField()

    class Meta:
        table_name = "event"


class StockEvent(Model):
    """The same model with the playhouse JSONField Frigate used before."""

    id = CharField(primary_key=True)
    label = CharField()
    camera = CharField()
    start_time = FloatField()
    area = IntegerField(null=True)
    data = sqlite_ext.JSONField()

    class Meta:
        table_name = "event"


class GoldenTrigger(Model):
    camera = CharField()
    name = CharField()
    threshold = FloatField()

    class Meta:
        table_name = "trigger"
        primary_key = CompositeKey("camera", "name")


def pg_sql(query_fn) -> tuple[str, list]:
    with pg_db.bind_ctx([GoldenEvent, GoldenTrigger]):
        return query_fn(GoldenEvent).sql()


def sqlite_sql(query_fn, model=GoldenEvent) -> tuple[str, list]:
    with sqlite_db.bind_ctx([model, GoldenTrigger]):
        return query_fn(model).sql()


# queries covering every pattern the hooks touch, built against either model
QUERIES = {
    "glob": lambda m: m.select().where(m.label % "*per?on*"),
    "glob_field": lambda m: m.select().where(m.label % m.camera),
    "contains": lambda m: m.select().where(m.label.contains("son")),
    "json_numeric": lambda m: m.select().where(m.data["score"] >= 0.5),
    "json_order": lambda m: m.select().order_by(m.data["score"].desc()),
    "json_is_null": lambda m: m.select().where(m.data["plate"].is_null()),
    "json_text": lambda m: m.select().where(m.data["max_severity"] != "detection"),
    "json_in": lambda m: m.select().where(m.data["label"] << ["a", "b"]),
    "json_between": lambda m: m.select().where(m.data["speed"].between(1, 2)),
    "json_cast_glob": lambda m: m.select().where(
        m.data["detections"].cast("text") % '*"1.0-abc"*'
    ),
    "json_cast_in": lambda m: m.select().where(
        m.data["plate"].cast("text").in_(["ABC"])
    ),
    "json_update": lambda m: m.update(data=m.data.update({"sub_label": ["a", 1]})),
    "cast_int": lambda m: m.select(((m.start_time + 3600) / 86400).cast("int")),
    "strftime": lambda m: m.select(
        fn.strftime(
            "%Y-%m-%d", fn.datetime(m.start_time, "unixepoch", "1 hour", "0 minute")
        )
    ),
    "insert": lambda m: m.insert(
        id="a", label="person", camera="c", start_time=1.0, data={"x": 1}
    ),
    "replace": lambda m: m.replace(
        id="a", label="person", camera="c", start_time=1.0, data={"x": 1}
    ),
    "upsert": lambda m: m.insert(
        id="a", label="person", camera="c", start_time=1.0, data={"x": 1}
    ).on_conflict(conflict_target=[m.id], update={m.data: {"x": 2}}),
    "sum": lambda m: m.select(fn.SUM(m.area), fn.AVG(m.area)),
}


class TestSqliteUnchanged(unittest.TestCase):
    """The compile hooks and the JSONField subclass must not change SQLite SQL."""

    def test_every_query_matches_the_stock_json_field(self):
        for name, query_fn in QUERIES.items():
            with self.subTest(query=name):
                self.assertEqual(
                    sqlite_sql(query_fn, GoldenEvent),
                    sqlite_sql(query_fn, StockEvent),
                )

    def test_sqlite_keeps_glob_and_json_extract(self):
        sql, params = sqlite_sql(QUERIES["glob"])
        self.assertIn('"t1"."label" GLOB ?', sql)
        self.assertEqual(params, ["*per?on*"])

        sql, params = sqlite_sql(QUERIES["json_numeric"])
        self.assertIn('json_extract("t1"."data", ?) >= ?', sql)
        self.assertEqual(params, ["$.score", 0.5])

        sql, _ = sqlite_sql(QUERIES["replace"])
        self.assertTrue(sql.startswith("INSERT OR REPLACE INTO"))

        sql, _ = sqlite_sql(QUERIES["cast_int"])
        self.assertIn("AS int)", sql)
        self.assertNotIn("TRUNC", sql)

    def test_models_use_the_frigate_json_field(self):
        # the upstream SQLite migrations swap fields on the model classes for
        # stock JSONFields when they run in process, so check the import
        import frigate.models

        self.assertIs(frigate.models.JSONField, JSONField)


class TestGlobToLike(unittest.TestCase):
    def test_wildcards_are_translated(self):
        self.assertEqual(glob_to_like("*per?on*"), "%per_on%")

    def test_like_wildcards_and_escape_are_escaped(self):
        self.assertEqual(glob_to_like("a%b_c\\d*"), "a\\%b\\_c\\\\d%")

    def test_character_classes_are_not_translated(self):
        self.assertIsNone(glob_to_like("[ab]c*"))


class TestPostgresGoldenSql(unittest.TestCase):
    """Golden SQL for each compile hook when compiled for PostgreSQL."""

    def test_b1_literal_glob_becomes_like(self):
        sql, params = pg_sql(QUERIES["glob"])
        self.assertIn('("t1"."label" LIKE %s)', sql)
        self.assertEqual(params, ["%per_on%"])

    def test_b1_character_class_falls_back_to_frigate_glob(self):
        sql, params = pg_sql(lambda m: m.select().where(m.label % "[pP]erson"))
        self.assertIn('(frigate_glob("t1"."label", %s))', sql)
        self.assertEqual(params, ["[pP]erson"])

    def test_b1_non_literal_falls_back_to_frigate_glob(self):
        sql, params = pg_sql(QUERIES["glob_field"])
        self.assertIn('(frigate_glob("t1"."label", "t1"."camera"))', sql)
        self.assertEqual(params, [])

    def test_b1_negated_glob(self):
        sql, params = pg_sql(lambda m: m.select().where(~(m.label % "*a*")))
        self.assertIn('NOT ("t1"."label" LIKE %s)', sql)
        self.assertEqual(params, ["%a%"])

    def test_ilike_is_untouched(self):
        sql, params = pg_sql(QUERIES["contains"])
        self.assertIn('("t1"."label" ILIKE %s)', sql)
        self.assertEqual(params, ["%son%"])

    def test_b2_numeric_comparison(self):
        sql, params = pg_sql(QUERIES["json_numeric"])
        self.assertIn('(("t1"."data" #>> %s)::double precision >= %s)', sql)
        self.assertEqual(params, ['{"score"}', 0.5])

    def test_b2_order_by_keeps_jsonb(self):
        sql, params = pg_sql(QUERIES["json_order"])
        self.assertIn('ORDER BY ("t1"."data" #> %s) DESC', sql)
        self.assertEqual(params, ['{"score"}'])

    def test_b2_is_null_uses_text(self):
        sql, params = pg_sql(QUERIES["json_is_null"])
        self.assertIn('(("t1"."data" #>> %s) IS NULL)', sql)
        self.assertEqual(params, ['{"plate"}'])

    def test_b2_text_comparison(self):
        sql, params = pg_sql(QUERIES["json_text"])
        self.assertIn('(("t1"."data" #>> %s) != %s)', sql)
        self.assertEqual(params, ['{"max_severity"}', "detection"])

    def test_b2_in_text_and_numbers(self):
        sql, params = pg_sql(QUERIES["json_in"])
        self.assertIn('(("t1"."data" #>> %s) IN (%s, %s))', sql)
        self.assertEqual(params, ['{"label"}', "a", "b"])

        sql, params = pg_sql(lambda m: m.select().where(m.data["n"].in_([1, 2.5])))
        self.assertIn('(("t1"."data" #>> %s)::double precision IN (%s, %s))', sql)

    def test_b2_between_numbers(self):
        sql, params = pg_sql(QUERIES["json_between"])
        self.assertIn('(("t1"."data" #>> %s)::double precision BETWEEN %s AND %s)', sql)
        self.assertEqual(params, ['{"speed"}', 1, 2])

    def test_b2_boolean_comparison_matches_json_text(self):
        sql, params = pg_sql(lambda m: m.select().where(m.data["flag"] == True))  # noqa: E712
        self.assertIn('(("t1"."data" #>> %s) = %s)', sql)
        self.assertEqual(params, ['{"flag"}', "true"])

    def test_b2_cast_text_and_glob(self):
        sql, params = pg_sql(QUERIES["json_cast_glob"])
        self.assertIn('(CAST(("t1"."data" #>> %s) AS text) LIKE %s)', sql)
        self.assertEqual(params, ['{"detections"}', '%"1.0-abc"%'])

    def test_b2_cast_text_in(self):
        sql, params = pg_sql(QUERIES["json_cast_in"])
        self.assertIn('(CAST(("t1"."data" #>> %s) AS text) IN (%s))', sql)

    def test_b2_nested_path(self):
        sql, params = pg_sql(lambda m: m.select().where(m.data["a"]["b"][0] > 1))
        self.assertEqual(params[0], '{"a","b","0"}')
        self.assertEqual(pg_json_path_literal((".a,b", '.c"d')), '{"a,b","c\\"d"}')

    def test_b3_update_merges_jsonb(self):
        sql, params = pg_sql(QUERIES["json_update"])
        self.assertEqual(
            sql, 'UPDATE "event" SET "data" = ("event"."data" || CAST(%s AS jsonb))'
        )
        self.assertEqual(params, ['{"sub_label": ["a", 1]}'])

    def test_b3_nested_update(self):
        sql, params = pg_sql(lambda m: m.update(data=m.data["attrs"].update({"a": 1})))
        self.assertIn(
            '"data" = jsonb_set("event"."data", %s, COALESCE(("event"."data" #> %s)',
            sql,
        )
        self.assertEqual(params, ['{"attrs"}', '{"attrs"}', '{"a": 1}'])

    def test_b4_int_cast_truncates(self):
        sql, params = pg_sql(QUERIES["cast_int"])
        self.assertIn('CAST(TRUNC((("t1"."start_time" + %s) / %s)) AS bigint)', sql)
        self.assertEqual(params, [3600, 86400])

    def test_b4_json_int_cast_truncates_numeric_path(self):
        sql, _ = pg_sql(lambda m: m.select(m.data["score"].cast("int")))
        self.assertIn(
            'CAST(TRUNC(("t1"."data" #>> %s)::double precision) AS bigint)', sql
        )

    def test_other_casts_are_untouched(self):
        sql, _ = pg_sql(lambda m: m.select(m.start_time.cast("text")))
        self.assertIn('CAST("t1"."start_time" AS text)', sql)

    def test_b5_function_calls_are_left_for_the_shims(self):
        sql, params = pg_sql(QUERIES["strftime"])
        self.assertIn('strftime(%s, datetime("t1"."start_time", %s, %s, %s))', sql)
        self.assertEqual(params, ["%Y-%m-%d", "unixepoch", "1 hour", "0 minute"])

    def test_json_values_are_cast_to_jsonb(self):
        sql, params = pg_sql(QUERIES["insert"])
        self.assertIn("VALUES (%s, %s, %s, %s, CAST(%s AS jsonb))", sql)
        self.assertEqual(params[-1], '{"x": 1}')

    def test_upsert_update_values_are_cast_to_jsonb(self):
        sql, _ = pg_sql(QUERIES["upsert"])
        self.assertIn(
            'ON CONFLICT ("id") DO UPDATE SET "data" = CAST(%s AS jsonb)', sql
        )

    def test_b6_replace_becomes_upsert_on_primary_key(self):
        sql, _ = pg_sql(QUERIES["replace"])
        self.assertTrue(sql.startswith('INSERT INTO "event"'))
        self.assertIn(
            'ON CONFLICT ("id") DO UPDATE SET "label" = EXCLUDED."label", '
            '"camera" = EXCLUDED."camera", "start_time" = EXCLUDED."start_time", '
            '"area" = EXCLUDED."area", "data" = EXCLUDED."data"',
            sql,
        )

    def test_b6_replace_with_composite_key(self):
        with pg_db.bind_ctx([GoldenTrigger]):
            sql, _ = GoldenTrigger.replace(camera="c", name="n", threshold=0.5).sql()

        self.assertIn(
            'ON CONFLICT ("camera", "name") DO UPDATE SET '
            '"threshold" = EXCLUDED."threshold"',
            sql,
        )

    def test_sum_and_avg_are_plain_sql(self):
        sql, _ = pg_sql(QUERIES["sum"])
        self.assertIn('SUM("t1"."area"), AVG("t1"."area")', sql)


class TestDatabaseConfig(unittest.TestCase):
    def test_defaults_keep_sqlite(self):
        cfg = DatabaseConfig()
        self.assertEqual(cfg.engine, DatabaseEngineEnum.sqlite)
        self.assertIsNone(cfg.url)
        self.assertEqual(cfg.sqlite_import, SqliteImportModeEnum.prompt)
        self.assertIsNone(cfg.pool.max_connections)
        self.assertEqual(cfg.pool.stale_timeout, 300)
        self.assertEqual(cfg.pool.statement_timeout_ms, 30000)
        self.assertEqual(cfg.pool.hnsw_ef_search, 128)

    def test_postgresql_requires_url(self):
        with self.assertRaises(ValidationError):
            DatabaseConfig(engine="postgresql")

    def test_postgresql_requires_postgres_scheme(self):
        with self.assertRaises(ValidationError) as ctx:
            DatabaseConfig(engine="postgresql", url=f"mysql://u:{SECRET}@h/db")

        self.assertNotIn(SECRET, str(ctx.exception).split("input_value")[0])

    def test_postgresql_accepts_both_schemes(self):
        for scheme in ("postgres", "postgresql"):
            cfg = DatabaseConfig(engine="postgresql", url=f"{scheme}://u:p@h/db")
            self.assertEqual(cfg.engine, DatabaseEngineEnum.postgresql)

    def test_url_supports_environment_substitution(self):
        with patch.dict(
            "frigate.config.env.FRIGATE_ENV_VARS", {"FRIGATE_PG_PASSWORD": SECRET}
        ):
            cfg = DatabaseConfig(
                engine="postgresql",
                url="postgresql://frigate:{FRIGATE_PG_PASSWORD}@db/frigate",
            )

        self.assertEqual(cfg.url, PG_URL.replace("db.example:5432", "db"))

    def test_sqlite_engine_ignores_url(self):
        cfg = DatabaseConfig(url="not a url")
        self.assertEqual(cfg.engine, DatabaseEngineEnum.sqlite)


class TestRedactDatabaseUrl(unittest.TestCase):
    def test_password_is_redacted(self):
        self.assertEqual(
            redact_database_url(PG_URL),
            f"postgresql://frigate:{REDACTED_PASSWORD}@db.example:5432/frigate",
        )

    def test_url_without_password_is_unchanged(self):
        url = "postgresql://frigate@db/frigate?sslmode=require"
        self.assertEqual(redact_database_url(url), url)

    def test_query_password_is_redacted(self):
        redacted = redact_database_url(
            f"postgresql://db/frigate?user=frigate&password={SECRET}&sslmode=require"
        )
        self.assertNotIn(SECRET, redacted)
        self.assertIn("sslmode=require", redacted)
        self.assertIn(f"password={REDACTED_PASSWORD}", redacted)

    def test_password_with_at_sign(self):
        redacted = redact_database_url("postgresql://u:p@ss@db/frigate")
        self.assertEqual(redacted, f"postgresql://u:{REDACTED_PASSWORD}@db/frigate")

    def test_empty_url(self):
        self.assertEqual(redact_database_url(""), "")


class TestPostgresFactory(unittest.TestCase):
    def test_role_pool_sizes(self):
        cfg = DatabaseConfig(engine="postgresql", url=PG_URL)

        for role in DbRole:
            db = create_database(cfg, role)
            self.assertIsInstance(db, FrigatePostgresDatabase)
            self.assertEqual(db._max_connections, DEFAULT_POOL_SIZES[role.value])
            self.assertTrue(db.is_closed())

        self.assertEqual(
            DEFAULT_POOL_SIZES,
            {"main": 48, "record": 4, "embeddings": 8, "migrate": 2, "tool": 4},
        )

    def test_pool_override_and_session_options(self):
        cfg = DatabaseConfig(
            engine="postgresql",
            url=PG_URL + "?sslmode=require",
            pool={"max_connections": 7, "statement_timeout_ms": 5000},
        )
        db = create_database(cfg, DbRole.MAIN)

        self.assertEqual(db._max_connections, 7)
        self.assertEqual(db._stale_timeout, 300)
        self.assertEqual(
            db.connect_params["options"],
            "-c statement_timeout=5000 -c hnsw.ef_search=128",
        )
        self.assertEqual(db.connect_params["sslmode"], "require")
        self.assertEqual(db.connect_params["password"], SECRET)
        self.assertNotIn(SECRET, db.redacted_url)

    def test_existing_options_are_kept(self):
        self.assertEqual(
            build_session_options(PostgresPoolConfig(), "-c search_path=frigate"),
            "-c search_path=frigate -c statement_timeout=30000 -c hnsw.ef_search=128",
        )

    def test_migration_database_is_postgres(self):
        cfg = DatabaseConfig(engine="postgresql", url=PG_URL)
        db = create_migration_database(cfg)
        self.assertIsInstance(db, FrigatePostgresDatabase)
        self.assertEqual(db.role, "migrate")

    def test_factory_logs_never_contain_the_password(self):
        cfg = DatabaseConfig(engine="postgresql", url=PG_URL)

        with self.assertLogs("frigate.db.factory", level="DEBUG") as logs:
            create_database(cfg, DbRole.RECORD)

        self.assertNotIn(SECRET, "\n".join(logs.output))
        self.assertIn(REDACTED_PASSWORD, "\n".join(logs.output))


class TestMigrationsLayout(unittest.TestCase):
    def test_baseline_covers_upstream_001_to_035(self):
        upstream_dir = os.path.join(os.path.dirname(__file__), "..", "..", "migrations")
        upstream = sorted(
            name[:-3]
            for name in os.listdir(upstream_dir)
            if name[:3].isdigit() and name.endswith(".py")
        )
        self.assertEqual(
            tuple(upstream[: len(BASELINE_MIGRATIONS)]), BASELINE_MIGRATIONS
        )

    def test_every_later_upstream_migration_has_a_postgres_version(self):
        upstream_dir = os.path.join(os.path.dirname(__file__), "..", "..", "migrations")
        later = {
            name
            for name in os.listdir(upstream_dir)
            if name[:3].isdigit()
            and name.endswith(".py")
            and name[:-3] not in BASELINE_MIGRATIONS
        }
        postgres = {
            name for name in os.listdir(MIGRATIONS_PG_DIR) if name[:3].isdigit()
        }
        self.assertEqual(later - postgres, set())


class TestSqliteImportGuard(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "frigate.db")

    def tearDown(self):
        self.tmp.cleanup()

    def _cfg(self, mode: str) -> DatabaseConfig:
        return DatabaseConfig(
            engine="postgresql", url=PG_URL, path=self.path, sqlite_import=mode
        )

    def _write_sqlite(self, with_rows: bool) -> None:
        conn = sqlite3.connect(self.path)
        conn.execute('CREATE TABLE "event" ("id" TEXT PRIMARY KEY)')
        conn.execute('CREATE TABLE "recordings" ("id" TEXT PRIMARY KEY)')

        if with_rows:
            conn.execute("INSERT INTO event VALUES ('1.0-abc')")

        conn.commit()
        conn.close()

    def test_missing_or_empty_sqlite_has_no_data(self):
        self.assertFalse(sqlite_database_has_data(self.path))
        open(self.path, "w").close()
        self.assertFalse(sqlite_database_has_data(self.path))

    def test_schema_without_rows_has_no_data(self):
        self._write_sqlite(with_rows=False)
        self.assertFalse(sqlite_database_has_data(self.path))

    def test_unreadable_file_counts_as_data(self):
        with open(self.path, "wb") as f:
            f.write(b"not a sqlite database at all" * 100)

        self.assertTrue(sqlite_database_has_data(self.path))

    def test_prompt_raises_and_logs_the_command_without_password(self):
        self._write_sqlite(with_rows=True)

        with self.assertLogs("frigate.db.maintenance", level="ERROR") as logs:
            with self.assertRaises(SqliteImportRequiredError):
                guard_sqlite_import(self._cfg("prompt"))

        output = "\n".join(logs.output)
        self.assertIn(
            "python3 -m frigate.db.tools.migrate_sqlite_to_pg "
            f"--source {self.path} --target",
            output,
        )
        self.assertIn(REDACTED_PASSWORD, output)
        self.assertNotIn(SECRET, output)

    def test_auto_without_the_tool_raises_with_a_hint(self):
        self._write_sqlite(with_rows=True)

        with patch(
            "frigate.db.maintenance.importlib.import_module",
            side_effect=ImportError("no tool"),
        ):
            with self.assertLogs("frigate.db.maintenance", level="ERROR") as logs:
                with self.assertRaises(SqliteImportRequiredError):
                    guard_sqlite_import(self._cfg("auto"))

        self.assertIn("not available in this build", "\n".join(logs.output))
        self.assertNotIn(SECRET, "\n".join(logs.output))

    def test_auto_calls_the_import_tool(self):
        self._write_sqlite(with_rows=True)
        tool = MagicMock()
        cfg = self._cfg("auto")

        with patch("frigate.db.maintenance.importlib.import_module", return_value=tool):
            guard_sqlite_import(cfg)

        tool.import_sqlite_database.assert_called_once_with(cfg)

    def test_ignore_starts_empty(self):
        self._write_sqlite(with_rows=True)
        guard_sqlite_import(self._cfg("ignore"))

    def test_no_sqlite_data_passes_in_every_mode(self):
        for mode in ("prompt", "auto", "ignore"):
            guard_sqlite_import(self._cfg(mode))

    def _run_with_tables(self, tables_exist: bool, mode: str = "prompt"):
        migrate_db = MagicMock()

        with (
            patch.object(
                maintenance, "create_migration_database", return_value=migrate_db
            ),
            patch(
                "frigate.db.pg_schema.schema.frigate_tables_exist",
                return_value=tables_exist,
            ),
            patch("frigate.db.pg_schema.schema.prepare_postgres_schema") as prepare,
        ):
            maintenance.run_migrations(self._cfg(mode))

        migrate_db.close_all.assert_called_once_with()
        return prepare

    def test_run_migrations_blocks_empty_postgres_with_sqlite_data(self):
        self._write_sqlite(with_rows=True)

        with self.assertLogs("frigate.db.maintenance", level="ERROR"):
            with self.assertRaises(SqliteImportRequiredError):
                self._run_with_tables(tables_exist=False)

    def test_run_migrations_skips_guard_once_tables_exist(self):
        self._write_sqlite(with_rows=True)
        prepare = self._run_with_tables(tables_exist=True)
        self.assertFalse(prepare.call_args.kwargs["create"])

    def test_run_migrations_creates_schema_when_ignored(self):
        self._write_sqlite(with_rows=True)
        prepare = self._run_with_tables(tables_exist=False, mode="ignore")
        self.assertTrue(prepare.call_args.kwargs["create"])


class TestPostgresMaintenanceGating(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg = DatabaseConfig(
            engine="postgresql",
            url=PG_URL,
            path=os.path.join(self.tmp.name, "frigate.db"),
        )

    def tearDown(self):
        self.tmp.cleanup()

    def test_vacuum_is_skipped(self):
        with patch.object(maintenance, "create_migration_database") as create:
            decision = vacuum_if_needed_for_config(self.cfg)

        self.assertFalse(decision.ran)
        self.assertEqual(decision.reason, "postgresql")
        create.assert_not_called()

    def test_wal_checkpoint_is_skipped(self):
        with open(f"{self.cfg.path}-wal", "wb") as f:
            f.write(b"\0" * 2 * 1024 * 1024)

        with patch.object(maintenance, "create_migration_database") as create:
            self.assertFalse(checkpoint_wal_if_needed(self.cfg, max_wal_mb=1))

        create.assert_not_called()

    def test_sqlite_vacuum_still_runs_through_the_config_helper(self):
        cfg = DatabaseConfig(path=self.cfg.path)

        with patch.object(maintenance, "vacuum_if_needed") as vacuum:
            vacuum_if_needed_for_config(cfg)

        self.assertEqual(vacuum.call_args.args[1], cfg.sqlite.vacuum)


class TestConfigApiRedaction(BaseTestHttp):
    def setUp(self):
        super().setUp([Event, Recordings, ReviewSegment])

        # the default labelmap only exists inside the container
        labels_patch = patch(
            "frigate.detectors.detector_config.load_labels",
            return_value={0: "person"},
        )
        labels_patch.start()
        self.addCleanup(labels_patch.stop)
        self.minimal_config["database"] = {
            "engine": "postgresql",
            "url": PG_URL,
            "sqlite_import": "ignore",
        }

    def test_config_response_redacts_database_password(self):
        app = super().create_app()

        with AuthTestClient(app) as client:
            response = client.get("/config")

        self.assertEqual(response.status_code, 200)
        database = response.json()["database"]
        self.assertEqual(database["url"], redact_database_url(PG_URL))
        self.assertNotIn(SECRET, response.text)

    def test_saving_the_redacted_url_keeps_the_original(self):
        yaml = ruamel.yaml.YAML()

        with tempfile.NamedTemporaryFile(mode="w", suffix=".yml", delete=False) as f:
            yaml.dump(self.minimal_config, f)
            config_path = f.name

        try:
            app = super().create_app()

            with (
                patch("frigate.api.app.find_config_file", return_value=config_path),
                AuthTestClient(app) as client,
            ):
                response = client.put(
                    "/config/set",
                    json={
                        "config_data": {
                            "database": {
                                "url": redact_database_url(PG_URL),
                                "sqlite_import": "prompt",
                            }
                        },
                        "requires_restart": 1,
                    },
                )

            self.assertEqual(response.status_code, 200, response.text)

            with open(config_path) as f:
                saved = yaml.load(f)

            self.assertEqual(saved["database"]["url"], PG_URL)
            self.assertEqual(saved["database"]["sqlite_import"], "prompt")
        finally:
            os.unlink(config_path)

    def test_a_new_url_is_saved(self):
        from frigate.api.app import _drop_masked_database_url

        app = super().create_app()
        new_url = "postgresql://frigate:other@db2/frigate"
        updates = {"database.url": new_url}

        self.assertEqual(
            _drop_masked_database_url(updates, app.frigate_config), updates
        )
        self.assertEqual(
            _drop_masked_database_url(
                {"database.url": redact_database_url(PG_URL)}, app.frigate_config
            ),
            {},
        )


if __name__ == "__main__":
    logging.disable(logging.NOTSET)
    unittest.main()
