"""Unit tests for the PostgreSQL compatibility layer that need no PostgreSQL server."""

import logging
import os
import sqlite3
import tempfile
import threading
import unittest
from contextlib import nullcontext
from unittest.mock import MagicMock, patch

import ruamel.yaml
from peewee import (
    BooleanField,
    CharField,
    CompositeKey,
    DatabaseError,
    FloatField,
    IntegerField,
    Model,
    Value,
    fn,
)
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
from frigate.db.pg_schema.schema import (
    BASELINE_MIGRATIONS,
    FALCONVIEW_MIGRATIONS,
    MIGRATIONS_PG_DIR,
    SQLITE_ONLY_MIGRATIONS,
)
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
    "json_append": lambda m: m.update(data=m.data.append({"endpoint": "x"})),
    "json_append_path": lambda m: m.update(data=m.data["tokens"].append("t")),
    "json_length": lambda m: m.select().where(m.data.length() == 0),
    "json_length_path": lambda m: m.select().where(m.data.length("$.a") == 0),
    "json_path_length": lambda m: m.select().where(m.data["zones"].length() > 1),
    "json_set": lambda m: m.update(data=m.data["a"].set(1)),
    "json_insert": lambda m: m.update(data=m.data["a"].insert("x")),
    "json_replace": lambda m: m.update(data=m.data["a"].replace([1])),
    "json_remove": lambda m: m.update(data=m.data["a"].remove()),
    "json_remove_paths": lambda m: m.update(data=m.data.remove("$.a", "$.b[0]")),
    "json_type": lambda m: m.select(m.data["a"].json_type(), m.data.json_type()),
    "regexp": lambda m: m.select().where(m.data["plate"].cast("text").regexp("^A")),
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

    def test_existing_options_are_kept_and_override_defaults(self):
        # libpq applies -c options in order, so the URL's own come last
        self.assertEqual(
            build_session_options(
                PostgresPoolConfig(), "-c search_path=frigate -c statement_timeout=0"
            ),
            "-c statement_timeout=30000 -c hnsw.ef_search=128 "
            "-c search_path=frigate -c statement_timeout=0",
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
            and name[:-3] not in SQLITE_ONLY_MIGRATIONS
        }
        postgres = {
            name for name in os.listdir(MIGRATIONS_PG_DIR) if name[:3].isdigit()
        }
        self.assertEqual(later - postgres, set())

    def test_sqlite_only_migrations_exist_and_are_registered(self):
        upstream_dir = os.path.join(os.path.dirname(__file__), "..", "..", "migrations")
        upstream = {
            name[:-3]
            for name in os.listdir(upstream_dir)
            if name[:3].isdigit() and name.endswith(".py")
        }
        postgres = {
            name[:-3]
            for name in os.listdir(MIGRATIONS_PG_DIR)
            if name[:3].isdigit() and name.endswith(".py")
        }
        for name in SQLITE_ONLY_MIGRATIONS:
            self.assertIn(name, upstream)
            self.assertIn(name, FALCONVIEW_MIGRATIONS)
            self.assertNotIn(name, postgres)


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

    def _run_with_tables(
        self, tables_exist: bool, mode: str = "prompt", incomplete: bool = False
    ):
        migrate_db = MagicMock()

        with (
            patch.object(
                maintenance, "create_migration_database", return_value=migrate_db
            ),
            patch(
                "frigate.db.pg_schema.schema.frigate_tables_exist",
                return_value=tables_exist,
            ),
            patch(
                "frigate.db.pg_schema.schema.import_incomplete",
                return_value=incomplete,
            ),
            patch("frigate.db.pg_schema.schema.prepare_postgres_schema") as prepare,
        ):
            maintenance.run_migrations(self._cfg(mode))

        # always closed at the end, and also before an import
        migrate_db.close_all.assert_called_with()
        self.assertEqual(
            migrate_db.close_all.call_count,
            2 if (not tables_exist or incomplete) else 1,
        )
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

    def _put_config(self, config_data: dict) -> tuple[object, dict]:
        yaml = ruamel.yaml.YAML()

        with tempfile.NamedTemporaryFile(mode="w", suffix=".yml", delete=False) as f:
            yaml.dump(self.minimal_config, f)
            config_path = f.name

        self.addCleanup(os.unlink, config_path)
        app = super().create_app()

        with (
            patch("frigate.api.app.find_config_file", return_value=config_path),
            AuthTestClient(app) as client,
        ):
            response = client.put(
                "/config/set",
                json={"config_data": config_data, "requires_restart": 1},
            )

        with open(config_path) as f:
            saved = yaml.load(f)

        return response, saved

    def test_editing_the_host_keeps_the_real_password(self):
        masked = "postgresql://frigate:*****@db2.example:6543/frigate"
        response, saved = self._put_config({"database": {"url": masked}})

        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(
            saved["database"]["url"],
            f"postgresql://frigate:{SECRET}@db2.example:6543/frigate",
        )

    def test_masked_password_without_a_real_one_is_rejected(self):
        from frigate.api.app import MaskedDatabaseUrlError, _drop_masked_database_url

        app = super().create_app()
        config = app.frigate_config

        with self.assertRaises(MaskedDatabaseUrlError):
            _drop_masked_database_url(
                {"database.url": "postgresql://frigate:*****@db2/frigate"},
                config,
                raw_url="{FRIGATE_DB_URL}",
            )

        with self.assertRaises(MaskedDatabaseUrlError):
            _drop_masked_database_url(
                {"database.url": "postgresql://frigate:*****@db2/frigate"},
                config,
                raw_url=None,
            )

        config.database.url = "postgresql://frigate@db/frigate"
        with self.assertRaises(MaskedDatabaseUrlError):
            _drop_masked_database_url(
                {"database.url": "postgresql://frigate:*****@db2/frigate"}, config
            )

    def test_unchanged_passwordless_url_is_dropped(self):
        from frigate.api.app import _drop_masked_database_url

        app = super().create_app()
        config = app.frigate_config
        config.database.url = "postgresql://frigate@db/frigate"

        self.assertEqual(
            _drop_masked_database_url(
                {"database.url": "postgresql://frigate@db/frigate", "a": 1}, config
            ),
            {"a": 1},
        )

    def test_masked_env_password_is_rejected_over_http(self):
        self.minimal_config["database"]["url"] = "{FRIGATE_TEST_DB_URL_PLACEHOLDER}"

        with patch.dict(
            "frigate.config.env.FRIGATE_ENV_VARS",
            {"FRIGATE_TEST_DB_URL_PLACEHOLDER": PG_URL},
        ):
            response, saved = self._put_config(
                {"database": {"url": "postgresql://frigate:*****@db2/frigate"}}
            )

        self.assertEqual(response.status_code, 400, response.text)
        self.assertEqual(saved["database"]["url"], "{FRIGATE_TEST_DB_URL_PLACEHOLDER}")

    def test_validation_errors_never_log_the_password(self):
        with self.assertLogs("frigate.api.app", level="ERROR") as logs:
            response, saved = self._put_config(
                {"database": {"url": "mysql://frigate:hunter9@db/frigate"}}
            )

        self.assertEqual(response.status_code, 400, response.text)
        self.assertNotIn("hunter9", "\n".join(logs.output))
        self.assertNotIn("hunter9", response.text)
        self.assertEqual(saved["database"]["url"], PG_URL)


class TestPostgresJsonOperations(unittest.TestCase):
    """JSONField helpers that playhouse only implements with SQLite functions."""

    def test_append_to_document(self):
        sql, params = pg_sql(QUERIES["json_append"])
        self.assertIn(
            '"data" = (COALESCE("event"."data", \'[]\'::jsonb) || '
            "jsonb_build_array(CAST(%s AS jsonb)))",
            sql,
        )
        self.assertEqual(params, ['{"endpoint": "x"}'])
        self.assertNotIn("json_set", sql)

    def test_append_to_nested_array(self):
        sql, params = pg_sql(QUERIES["json_append_path"])
        self.assertIn(
            'jsonb_set(COALESCE("event"."data", \'{}\'::jsonb), %s::text[]', sql
        )
        self.assertIn("jsonb_build_array(CAST(%s AS jsonb)), true)", sql)
        self.assertEqual(params, ['{"tokens"}', '{"tokens"}', '"t"'])

    def test_length(self):
        sql, params = pg_sql(QUERIES["json_length"])
        self.assertIn('jsonb_array_length("t1"."data")', sql)
        self.assertNotIn("json_array_length", sql.replace("jsonb_array_length", ""))
        self.assertEqual(params, [0])

        sql, params = pg_sql(QUERIES["json_length_path"])
        self.assertIn('jsonb_array_length(("t1"."data" #> %s::text[]))', sql)
        self.assertEqual(params[0], '{"a"}')

    def test_set_insert_replace_remove_and_type(self):
        sql, _ = pg_sql(QUERIES["json_set"])
        self.assertIn(
            'jsonb_set("event"."data", %s::text[], CAST(%s AS jsonb), true)', sql
        )

        sql, _ = pg_sql(QUERIES["json_insert"])
        self.assertIn("IS NULL THEN jsonb_set(", sql)

        sql, _ = pg_sql(QUERIES["json_replace"])
        self.assertIn("CAST(%s AS jsonb), false)", sql)

        sql, params = pg_sql(QUERIES["json_remove_paths"])
        self.assertIn('(("event"."data" #- %s::text[]) #- %s::text[])', sql)
        self.assertEqual(params, ['{"a"}', '{"b","0"}'])

        sql, _ = pg_sql(QUERIES["json_type"])
        self.assertIn("jsonb_typeof", sql)
        self.assertNotIn("json_type(", sql)

    def test_unsupported_operations_raise_cleanly(self):
        from frigate.db.fields import PgUnsupportedJSONError

        with self.assertRaises(PgUnsupportedJSONError):
            pg_sql(lambda m: m.select(m.data.children()))

        with self.assertRaises(PgUnsupportedJSONError):
            pg_sql(lambda m: m.update(data=m.data["a"]["#"].set(1)))

        # the same nodes still compile on SQLite
        sqlite_sql(lambda m: m.update(data=m.data["a"]["#"].set(1)))

    def test_sqlite_path_parsing(self):
        from frigate.db.fields import sqlite_path_to_parts

        self.assertEqual(sqlite_path_to_parts("$.a.b[2]"), (".a", ".b", "[2]"))
        self.assertEqual(sqlite_path_to_parts('$."x.y"'), (".x.y",))

        for bad in ("a", "$a", "$.a[", "$[x]"):
            with self.subTest(path=bad), self.assertRaises(ValueError):
                sqlite_path_to_parts(bad)


class TestPostgresCompatFixes(unittest.TestCase):
    def test_int_cast_of_text_or_bool_is_not_truncated(self):
        class Typed(Model):
            name = CharField()
            flag = BooleanField()
            score = FloatField()

            class Meta:
                table_name = "typed"

        with pg_db.bind_ctx([Typed]):
            sql, _ = Typed.select(
                Typed.name.cast("int"),
                Typed.flag.cast("int"),
                Typed.score.cast("int"),
                fn.strftime("%s", Typed.score).cast("int"),
            ).sql()

        self.assertIn('CAST("t1"."name" AS int)', sql)
        self.assertIn('CAST("t1"."flag" AS int)', sql)
        self.assertIn('CAST(TRUNC("t1"."score") AS bigint)', sql)
        self.assertNotIn("TRUNC(strftime", sql)

    def test_json_path_on_the_right_is_narrowed_numerically(self):
        sql, params = pg_sql(lambda m: m.select().where(Value(0.5) <= m.data["score"]))
        self.assertIn('(%s <= ("t1"."data" #>> %s)::double precision)', sql)
        self.assertEqual(params, [0.5, '{"score"}'])

    def test_wrapped_and_listed_booleans_match_json_text(self):
        sql, params = pg_sql(lambda m: m.select().where(m.data["flag"] == Value(True)))
        self.assertIn('(("t1"."data" #>> %s) = %s)', sql)
        self.assertEqual(params, ['{"flag"}', "true"])

        sql, params = pg_sql(
            lambda m: m.select().where(m.data["flag"] << [True, False])
        )
        self.assertIn('(("t1"."data" #>> %s) IN (%s, %s))', sql)
        self.assertEqual(params, ['{"flag"}', "true", "false"])

    def test_like_pattern_is_never_converted(self):
        sql, params = pg_sql(lambda m: m.select().where(m.data % "*abc*"))
        self.assertIn('("t1"."data" LIKE %s)', sql)
        self.assertEqual(params, ["%abc%"])

    def test_regexp_uses_the_safe_function(self):
        sql, params = pg_sql(QUERIES["regexp"])
        self.assertIn('(frigate_regexp(CAST(("t1"."data" #>> %s) AS text), %s))', sql)
        self.assertEqual(params, ['{"plate"}', "^A"])

        sql, _ = sqlite_sql(QUERIES["regexp"])
        self.assertIn(" REGEXP ", sql)


class TestDatabaseUrlParsing(unittest.TestCase):
    def test_percent_encoded_credentials_are_decoded(self):
        from frigate.db.postgres import parse_db_url

        params = parse_db_url("postgresql://fri%40gate:p%40ss%2Fw%23rd@db:5433/my%20db")

        self.assertEqual(params["user"], "fri@gate")
        self.assertEqual(params["password"], "p@ss/w#rd")
        self.assertEqual(params["host"], "db")
        self.assertEqual(params["port"], 5433)
        self.assertEqual(params["database"], "my db")

    def test_numeric_values_stay_strings(self):
        from frigate.db.postgres import parse_db_url

        params = parse_db_url(
            "postgresql://u:0123@db/frigate?password=0456&connect_timeout=10"
        )

        self.assertEqual(params["password"], "0456")
        self.assertEqual(params["connect_timeout"], "10")

    def test_socket_host_keeps_its_case(self):
        from frigate.db.postgres import parse_db_url

        params = parse_db_url("postgresql://u@%2Fvar%2FRun%2Fpg/frigate")
        self.assertEqual(params["host"], "/var/Run/pg")

        self.assertNotIn("host", parse_db_url("postgresql:///frigate"))

    def test_reserved_pool_parameters_are_ignored(self):
        url = (
            PG_URL + "?max_connections=999&timeout=1&stale_timeout=1"
            "&register_hstore=true&sslmode=require"
        )

        with self.assertLogs("frigate.db.postgres", level="WARNING") as logs:
            db = FrigatePostgresDatabase(url, role="main", pool=PostgresPoolConfig())

        self.assertEqual(db._max_connections, DEFAULT_POOL_SIZES["main"])
        self.assertEqual(db._stale_timeout, 300)
        self.assertNotIn("max_connections", db.connect_params)
        self.assertNotIn("register_hstore", db.connect_params)
        self.assertEqual(db.connect_params["sslmode"], "require")
        self.assertNotIn(SECRET, "\n".join(logs.output))

    def test_url_options_override_session_defaults(self):
        url = PG_URL + "?options=-c%20statement_timeout%3D5"
        db = FrigatePostgresDatabase(url, role="main", pool=PostgresPoolConfig())

        self.assertTrue(
            db.connect_params["options"].endswith("-c statement_timeout=5"),
            db.connect_params["options"],
        )

    def test_role_timeouts(self):
        from frigate.db.postgres import role_statement_timeout_ms

        pool = PostgresPoolConfig()
        self.assertEqual(role_statement_timeout_ms("main", pool), 30000)
        self.assertEqual(role_statement_timeout_ms("record", pool), 30000)
        self.assertEqual(role_statement_timeout_ms("migrate", pool), 0)
        self.assertEqual(pool.maintenance_statement_timeout_ms, 600000)

        cfg = DatabaseConfig(engine="postgresql", url=PG_URL)
        self.assertIn(
            "-c statement_timeout=0 ",
            create_migration_database(cfg).connect_params["options"],
        )
        self.assertIn(
            "-c statement_timeout=30000 ",
            create_database(cfg, DbRole.MAIN).connect_params["options"],
        )

    def test_hnsw_index_name_is_shared(self):
        from frigate.db.postgres import hnsw_index_name
        from frigate.db.tools import migrate_sqlite_to_pg

        self.assertEqual(
            hnsw_index_name("vec_thumbnails", "thumbnail_embedding"),
            "vec_thumbnails_thumbnail_embedding_hnsw",
        )
        self.assertIs(migrate_sqlite_to_pg.hnsw_index_name, hnsw_index_name)


class TestPostgresVectorStoreUnit(unittest.TestCase):
    """Vector store SQL without a server, execute_sql is replaced."""

    def setUp(self):
        self.db = FrigatePostgresDatabase(
            PG_URL, role="embeddings", pool=PostgresPoolConfig()
        )
        self.calls: list[tuple[str, object]] = []
        self.rows: list[tuple] = []
        self.fail_on: str | None = None

        def fake_execute(sql, params=None, commit=None):
            if self.fail_on and self.fail_on in sql:
                from peewee import ProgrammingError

                raise ProgrammingError("permission denied")

            self.calls.append((sql, params))
            cursor = MagicMock()
            cursor.fetchone.return_value = self.rows[0] if self.rows else None
            cursor.fetchall.return_value = self.rows
            return cursor

        self.db.atomic = lambda *a, **kw: nullcontext()  # type: ignore[method-assign]
        self.db.execute_sql = fake_execute  # type: ignore[method-assign]

    def test_empty_filter_returns_nothing_without_a_query(self):
        self.db._existing_tables.add("vec_thumbnails")
        self.assertEqual(
            self.db.search_embeddings("thumbnail", b"\0" * 3072, event_ids=[]), []
        )
        self.assertEqual(self.calls, [])

    def test_filtered_search_is_exact_and_drops_nan(self):
        self.db._existing_tables.add("vec_thumbnails")
        self.rows = [("a", 0.1), ("b", float("nan")), ("c", float("inf")), ("d", 0.3)]

        result = self.db.search_embeddings(
            "thumbnail", b"\0" * 3072, k=5, event_ids=["a", "b", "c", "d"]
        )

        self.assertEqual(result, [("a", 0.1), ("d", 0.3)])
        sql, params = self.calls[-1]
        self.assertIn("WITH candidates AS MATERIALIZED", sql)
        self.assertIn('WHERE "id" = ANY(%s)', sql)
        self.assertIn("ORDER BY dist ASC LIMIT %s", sql)
        self.assertEqual(params[1:], [["a", "b", "c", "d"], 5])

    def test_unfiltered_search_keeps_the_index_query(self):
        self.db._existing_tables.add("vec_thumbnails")
        self.db.search_embeddings("thumbnail", b"\0" * 3072, k=3)
        sql, _ = self.calls[-1]
        self.assertNotIn("MATERIALIZED", sql)
        self.assertIn("ORDER BY distance LIMIT %s", sql)

    def test_missing_pgvector_without_privileges_is_not_fatal(self):
        self.rows = [(False,)]
        self.fail_on = "CREATE EXTENSION"

        with self.assertLogs("frigate.db.postgres", level="WARNING"):
            self.db.create_embeddings_tables()

        self.assertFalse(any("CREATE TABLE" in sql for sql, _ in self.calls))

    def test_existing_tables_are_cached_until_dropped(self):
        self.rows = [(True,)]

        self.assertTrue(self.db._table_exists("vec_thumbnails"))
        self.assertTrue(self.db._table_exists("vec_thumbnails"))
        lookups = [sql for sql, _ in self.calls if "to_regclass" in sql]
        self.assertEqual(len(lookups), 1)

        self.db.drop_embeddings_tables()
        self.rows = [(False,)]
        self.assertFalse(self.db._table_exists("vec_thumbnails"))
        self.assertFalse(self.db._table_exists("vec_thumbnails"))
        lookups = [sql for sql, _ in self.calls if "to_regclass" in sql]
        self.assertEqual(len(lookups), 3)

    def test_index_uses_the_shared_name(self):
        self.rows = [(True,)]
        self.db.create_embeddings_tables()
        self.assertTrue(
            any(
                '"vec_thumbnails_thumbnail_embedding_hnsw"' in sql
                for sql, _ in self.calls
            )
        )


class TestPostgresConnectionHandling(unittest.TestCase):
    def setUp(self):
        self.db = FrigatePostgresDatabase(
            PG_URL, role="main", pool=PostgresPoolConfig()
        )

    def test_broken_connections_are_detected(self):
        import psycopg2.extensions

        closed = MagicMock(closed=2)
        unknown = MagicMock(closed=0)
        unknown.get_transaction_status.return_value = (
            psycopg2.extensions.TRANSACTION_STATUS_UNKNOWN
        )
        idle = MagicMock(closed=0)
        idle.get_transaction_status.return_value = (
            psycopg2.extensions.TRANSACTION_STATUS_IDLE
        )

        self.assertTrue(self.db._connection_is_broken(closed))
        self.assertTrue(self.db._connection_is_broken(unknown))
        self.assertFalse(self.db._connection_is_broken(idle))
        self.assertTrue(self.db._is_closed(closed))
        self.assertFalse(self.db._can_reuse(unknown))

    def test_is_closed_discards_a_broken_state_connection(self):
        broken = MagicMock(closed=1)
        self.db._state.set_connection(broken)
        self.db._in_use[self.db.conn_key(broken)] = object()

        self.assertTrue(self.db.is_closed())
        self.assertNotIn(self.db.conn_key(broken), self.db._in_use)
        broken.close.assert_called_once_with()

    def test_fork_hooks_hold_and_reset_the_pool_locks(self):
        self.db._acquire_fork_locks()
        self.assertTrue(self.db._fork_locks_held)
        self.db._release_fork_locks()
        self.assertFalse(self.db._fork_locks_held)
        # releasing twice is harmless
        self.db._release_fork_locks()

        self.db._pool_available = threading.Condition(self.db._pool_lock)
        old_condition = self.db._pool_available
        self.db._acquire_fork_locks()
        self.db._discard_inherited_connections()
        self.assertIsNot(self.db._pool_available, old_condition)
        self.assertFalse(self.db._fork_locks_held)
        # the fresh locks are free
        self.assertTrue(self.db._pool_lock.acquire(blocking=False))
        self.db._pool_lock.release()

    def test_maintenance_timeout_is_a_noop_on_sqlite(self):
        from frigate.db.factory import maintenance_timeout

        with maintenance_timeout(sqlite_db):
            pass

        with maintenance_timeout(None):
            pass


class TestSecretRedaction(unittest.TestCase):
    def test_unencoded_separators_in_the_password_fail_closed(self):
        for url in (
            "postgresql://u:pa#ss@db/frigate",
            "postgresql://u:pa?ss@db/frigate",
            "postgresql://u:pa/ss@db/frigate",
        ):
            with self.subTest(url=url):
                redacted = redact_database_url(url)
                self.assertNotIn("pa", redacted.replace("postgresql", ""))
                self.assertNotIn("ss@", redacted)

    def test_conninfo_strings_are_redacted(self):
        self.assertEqual(
            redact_database_url("host=db user=u password=secret dbname=x"),
            f"host=db user=u password={REDACTED_PASSWORD} dbname=x",
        )
        self.assertEqual(
            redact_database_url("host=db password='se cret' dbname=x"),
            f"host=db password={REDACTED_PASSWORD} dbname=x",
        )
        self.assertEqual(
            redact_database_url("host=db password='unbalanced"), REDACTED_PASSWORD
        )

    def test_urls_without_secrets_are_untouched(self):
        for url in (
            "postgresql:///frigate",
            "postgresql://u@db/frigate?sslmode=require&application_name=a%20b",
            "postgresql://db:5432/frigate",
        ):
            with self.subTest(url=url):
                self.assertEqual(redact_database_url(url), url)

    def test_empty_netloc_keeps_its_slashes(self):
        self.assertEqual(
            redact_database_url("postgresql:///frigate?password=x"),
            f"postgresql:///frigate?password={REDACTED_PASSWORD}",
        )

    def test_secrets_in_free_text(self):
        from frigate.db.url import redact_secrets_in_text

        text = (
            "Value error, input_value={'url': 'postgresql://u:hunter2@db/x'} "
            "other postgresql://db/x?sslmode=require&password=hunter3 "
            "conninfo host=db password=hunter4 "
            "truncated input_value={'engine': ...ate:hunter5@db/frigate'} "
            "at sign postgresql://u:hun@ter6@db/x"
        )
        redacted = redact_secrets_in_text(text)

        for secret in ("hunter2", "hunter3", "hunter4", "hunter5", "ter6", "hun"):
            self.assertNotIn(secret, redacted)

        self.assertIn("postgresql://u:*****@db/x", redacted)

    def test_config_repr_never_shows_the_password(self):
        cfg = DatabaseConfig(engine="postgresql", url=PG_URL)

        self.assertNotIn(SECRET, repr(cfg))
        self.assertNotIn(SECRET, str(cfg))
        self.assertIn(REDACTED_PASSWORD, repr(cfg))
        # the value itself is untouched
        self.assertEqual(cfg.url, PG_URL)

    def test_restore_redacted_password(self):
        from frigate.db.url import restore_redacted_password

        masked = "postgresql://frigate:*****@db2.example:6543/frigate?sslmode=require"
        self.assertEqual(
            restore_redacted_password(masked, PG_URL),
            "postgresql://frigate:s3cr3t-pw@db2.example:6543/frigate?sslmode=require",
        )
        self.assertEqual(
            restore_redacted_password(
                "postgresql://u@db/x?password=*****",
                "postgresql://u@db/x?password=p%26w",
            ),
            "postgresql://u@db/x?password=p%26w",
        )
        self.assertIsNone(
            restore_redacted_password(
                "postgresql://u:*****@db/x", "postgresql://u@db/x"
            )
        )
        self.assertEqual(restore_redacted_password(PG_URL, "ignored"), PG_URL)


class TestImportSentinel(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def _cfg(self, mode: str) -> DatabaseConfig:
        return DatabaseConfig(
            engine="postgresql",
            url=PG_URL,
            path=os.path.join(self.tmp.name, "frigate db?.db"),
            sqlite_import=mode,
        )

    def test_prompt_raises_with_a_quoted_resume_command(self):
        with self.assertLogs("frigate.db.maintenance", level="ERROR") as logs:
            with self.assertRaises(SqliteImportRequiredError):
                maintenance.resume_incomplete_import(self._cfg("prompt"))

        output = "\n".join(logs.output)
        self.assertIn("--source '", output)
        self.assertNotIn(SECRET, output)

    def test_ignore_continues_with_a_warning(self):
        with self.assertLogs("frigate.db.maintenance", level="WARNING"):
            maintenance.resume_incomplete_import(self._cfg("ignore"))

    def test_auto_resumes_through_the_tool(self):
        tool = MagicMock()

        with patch.object(maintenance.importlib, "import_module", return_value=tool):
            maintenance.resume_incomplete_import(self._cfg("auto"))

        tool.import_sqlite_database.assert_called_once()

    def test_run_migrations_checks_the_sentinel_once_tables_exist(self):
        migrate_db = MagicMock()

        with (
            patch.object(
                maintenance, "create_migration_database", return_value=migrate_db
            ),
            patch(
                "frigate.db.pg_schema.schema.frigate_tables_exist", return_value=True
            ),
            patch("frigate.db.pg_schema.schema.import_incomplete", return_value=True),
            patch("frigate.db.pg_schema.schema.prepare_postgres_schema") as prepare,
            self.assertLogs("frigate.db.maintenance", level="ERROR"),
            self.assertRaises(SqliteImportRequiredError),
        ):
            maintenance.run_migrations(self._cfg("prompt"))

        prepare.assert_not_called()
        migrate_db.close_all.assert_called()

    def test_import_incomplete_reads_the_sentinel_row(self):
        from frigate.db.pg_schema.schema import import_incomplete

        db = MagicMock()
        db.execute_sql.return_value.fetchone.side_effect = [(True,), ("running",)]
        self.assertTrue(import_incomplete(db))

        db.execute_sql.return_value.fetchone.side_effect = [(True,), ("done",)]
        self.assertFalse(import_incomplete(db))

        db.execute_sql.return_value.fetchone.side_effect = [(True,), None]
        self.assertFalse(import_incomplete(db))

        db.execute_sql.return_value.fetchone.side_effect = [(False,)]
        self.assertFalse(import_incomplete(db))


class TestSchemaFiles(unittest.TestCase):
    def test_baseline_has_no_varchar_limits_or_lz4(self):
        from importlib import resources

        baseline = (
            resources.files("frigate.db.pg_schema").joinpath("baseline.sql").read_text()
        )

        statements = "\n".join(
            line for line in baseline.splitlines() if not line.startswith("--")
        ).upper()
        self.assertFalse("VARCHAR" in statements, "baseline.sql has VARCHAR")
        self.assertFalse("COMPRESSION" in statements, "baseline.sql sets lz4")
        self.assertIn('"false_positive" BOOLEAN DEFAULT FALSE', baseline)
        self.assertIn(
            "\"notification_tokens\" JSONB NOT NULL DEFAULT '[]'::jsonb", baseline
        )
        self.assertIn('"segment_size" DOUBLE PRECISION NOT NULL DEFAULT 0', baseline)
        self.assertIn('"userreviewstatus_review_segment_id"', baseline)

    def test_no_em_dashes_in_schema_files(self):
        for name in ("baseline.sql", "functions.sql"):
            text = os.path.join(os.path.dirname(MIGRATIONS_PG_DIR), "pg_schema", name)
            with open(text) as f:
                self.assertNotIn(chr(0x2014), f.read())

    def test_execute_script_raises_peewee_errors(self):
        import psycopg2

        from frigate.db.pg_schema.schema import _execute_script

        db = FrigatePostgresDatabase(PG_URL, role="migrate", pool=PostgresPoolConfig())
        conn = MagicMock()
        conn.cursor.return_value.__enter__.return_value.execute.side_effect = (
            psycopg2.ProgrammingError("syntax error")
        )

        with (
            patch.object(db, "connection", return_value=conn),
            self.assertRaises(DatabaseError),
        ):
            _execute_script(db, "SELEC 1")

    def test_stamp_baseline_never_duplicates(self):
        from frigate.db.pg_schema import schema

        history = MagicMock()
        history.select.return_value = [
            MagicMock(name=name) for name in BASELINE_MIGRATIONS[:3]
        ]
        for row, name in zip(history.select.return_value, BASELINE_MIGRATIONS[:3]):
            row.name = name

        with patch.object(schema, "_history_router") as router:
            router.return_value.model = history
            schema.stamp_baseline(MagicMock())

        inserted = [row["name"] for row in history.insert_many.call_args.args[0]]
        self.assertEqual(inserted, list(BASELINE_MIGRATIONS[3:]))


class TestApiConnectionRelease(unittest.TestCase):
    """Pooled connections around API requests, with a pooled SQLite stand in."""

    def setUp(self):
        import asyncio

        from fastapi import Depends, FastAPI
        from playhouse.pool import PooledSqliteDatabase

        from frigate.api.fastapi_app import (
            add_database_middleware,
            install_connection_release,
        )

        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = PooledSqliteDatabase(
            os.path.join(self.tmp.name, "pool.db"),
            max_connections=4,
            check_same_thread=False,
        )
        self.addCleanup(self.db.close_all)
        self.db.execute_sql("CREATE TABLE t (v INTEGER)")
        self.db.close()

        db = self.db
        app = FastAPI()
        add_database_middleware(app, db)

        def sync_dependency() -> int:
            return db.execute_sql("SELECT 1").fetchone()[0]

        @app.get("/sync")
        def sync_route():
            return {"v": db.execute_sql("SELECT 2").fetchone()[0]}

        @app.get("/dependency")
        async def dependency_route(v: int = Depends(sync_dependency)):
            return {"v": v}

        @app.get("/async")
        async def async_route(delay: float = 0.0):
            db.execute_sql("SELECT 1")
            conn = db.connection()
            await asyncio.sleep(delay)
            # another request finishing must not hand this connection back
            still_open = not db.is_closed() and db.connection() is conn
            return {"still_open": still_open}

        self.openapi_before = app.openapi()
        app.openapi_schema = None
        install_connection_release(app, db)
        self.app = app

    def test_sync_routes_and_dependencies_release_their_connection(self):
        from fastapi.testclient import TestClient

        with TestClient(self.app) as client:
            for _ in range(20):
                self.assertEqual(client.get("/sync").json(), {"v": 2})
                self.assertEqual(client.get("/dependency").json(), {"v": 1})

        self.assertEqual(len(self.db._in_use), 0)

    def test_concurrent_async_requests_never_close_each_other(self):
        import asyncio

        import httpx

        async def run() -> list[int]:
            transport = httpx.ASGITransport(app=self.app)
            async with httpx.AsyncClient(
                transport=transport, base_url="http://test"
            ) as client:
                responses = await asyncio.gather(
                    *(client.get(f"/async?delay={0.02 * i}") for i in range(5))
                )
            return [r.json()["still_open"] for r in responses]

        self.assertEqual(asyncio.run(run()), [True] * 5)
        self.assertEqual(len(self.db._in_use), 0)

    def test_openapi_is_unchanged(self):
        self.app.openapi_schema = None
        self.assertEqual(self.app.openapi(), self.openapi_before)


if __name__ == "__main__":
    logging.disable(logging.NOTSET)
    unittest.main()
