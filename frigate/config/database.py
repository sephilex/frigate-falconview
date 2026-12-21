from collections.abc import Iterable
from enum import Enum
from typing import Any, Self

from pydantic import Field, model_validator

from frigate.const import DEFAULT_DB_PATH
from frigate.db.url import redact_database_url

from .base import FrigateBaseModel
from .env import EnvString

__all__ = [
    "DatabaseConfig",
    "DatabaseEngineEnum",
    "PostgresPoolConfig",
    "SqliteConfig",
    "SqliteImportModeEnum",
    "SqliteVacuumConfig",
]

POSTGRES_URL_SCHEMES = ("postgres://", "postgresql://")


class DatabaseEngineEnum(str, Enum):
    sqlite = "sqlite"
    postgresql = "postgresql"


class SqliteImportModeEnum(str, Enum):
    prompt = "prompt"
    auto = "auto"
    ignore = "ignore"


class SqliteVacuumConfig(FrigateBaseModel):
    enabled: bool = Field(
        default=True,
        title="Enable vacuum",
        description="Periodically run VACUUM on the SQLite database at startup to reclaim unused space.",
    )
    interval_days: int = Field(
        default=14,
        ge=1,
        title="Vacuum interval (days)",
        description="Minimum number of days between VACUUM runs.",
    )
    min_freelist_ratio: float = Field(
        default=0.15,
        ge=0.0,
        le=1.0,
        title="Minimum free page ratio",
        description="Only run VACUUM when the fraction of free pages in the database is at least this value. Set to 0 to always run VACUUM when the interval has elapsed. Frigate databases use auto_vacuum FULL, which keeps the free page count near zero, so for those this check is skipped and VACUUM runs every interval to defragment the file.",
    )
    require_free_disk_ratio: float = Field(
        default=2.0,
        ge=0.0,
        title="Required free disk ratio",
        description="Only run VACUUM when the free disk space is at least this multiple of the database size, including its WAL file. VACUUM writes a full copy of the database to the SQLite temporary directory and another to the WAL, so both the database directory and the temporary directory are checked, and the requirement is doubled when they share a filesystem. Set to 0 to skip the check.",
    )


class SqliteConfig(FrigateBaseModel):
    cache_size_mb: int = Field(
        default=512,
        ge=1,
        title="Cache size (MB)",
        description="Size of the SQLite page cache for each database connection, in megabytes.",
    )
    vector_index_idle_unload: int = Field(
        default=600,
        ge=0,
        title="Vector index idle unload (seconds)",
        description="Seconds of inactivity after which the in-memory SQLite vector search index is unloaded and reloaded on the next search. Set to 0 to keep it loaded.",
    )
    vacuum: SqliteVacuumConfig = Field(
        default_factory=SqliteVacuumConfig,
        title="Vacuum",
        description="Settings that control when the SQLite database is vacuumed.",
    )


class PostgresPoolConfig(FrigateBaseModel):
    max_connections: int | None = Field(
        default=None,
        ge=1,
        title="Maximum connections",
        description="Maximum number of pooled PostgreSQL connections for each Frigate process. Leave empty to use a default that depends on the process.",
    )
    stale_timeout: int = Field(
        default=300,
        ge=1,
        title="Stale timeout (seconds)",
        description="Idle pooled connections older than this many seconds are closed instead of being reused.",
    )
    statement_timeout_ms: int = Field(
        default=30000,
        ge=0,
        title="Statement timeout (ms)",
        description="Maximum time a single PostgreSQL statement may run before it is canceled, in milliseconds. Applies to API requests and other regular work, schema migrations run without a timeout. Set to 0 to disable the timeout.",
    )
    maintenance_statement_timeout_ms: int = Field(
        default=600000,
        ge=0,
        title="Maintenance statement timeout (ms)",
        description="Maximum time a single PostgreSQL statement run by background maintenance, such as recording cleanup, may run before it is canceled, in milliseconds. Set to 0 to disable the timeout.",
    )
    hnsw_ef_search: int = Field(
        default=128,
        ge=1,
        le=1000,
        title="HNSW ef_search",
        description="Size of the pgvector HNSW candidate list used for semantic search. It must be at least the number of results requested for searches to return a full page.",
    )


class DatabaseConfig(FrigateBaseModel):
    engine: DatabaseEngineEnum = Field(
        default=DatabaseEngineEnum.sqlite,
        title="Database engine",
        description="Database engine used to store Frigate data. PostgreSQL support is experimental and requires the pgvector extension.",
    )
    url: EnvString | None = Field(
        default=None,
        title="PostgreSQL URL",
        description="Connection URL for the PostgreSQL database, such as postgresql://user:password@host:5432/frigate. Required when the engine is postgresql.",
    )
    path: str = Field(
        default=DEFAULT_DB_PATH,
        title="Database path",
        description="Filesystem path where the Frigate SQLite database file will be stored.",
    )  # noqa: F821
    sqlite: SqliteConfig = Field(
        default_factory=SqliteConfig,
        title="SQLite",
        description="SQLite specific tuning and maintenance settings.",
    )
    pool: PostgresPoolConfig = Field(
        default_factory=PostgresPoolConfig,
        title="PostgreSQL pool",
        description="PostgreSQL connection pool and session settings.",
    )
    sqlite_import: SqliteImportModeEnum = Field(
        default=SqliteImportModeEnum.prompt,
        title="SQLite import mode",
        description="What to do when PostgreSQL is empty and an existing SQLite database is found at the database path. prompt stops startup and logs the migration command, auto imports the SQLite data, and ignore starts with an empty PostgreSQL database.",
    )

    def __repr_args__(self) -> Iterable[tuple[str | None, Any]]:
        """Redact the password in the URL, which may come from a secret."""
        for name, value in super().__repr_args__():
            if name == "url" and isinstance(value, str):
                value = redact_database_url(value)

            yield name, value

    @model_validator(mode="after")
    def validate_postgres_url(self) -> Self:
        """Require a PostgreSQL connection URL when the postgresql engine is used."""
        if self.engine != DatabaseEngineEnum.postgresql:
            return self

        if not self.url:
            raise ValueError(
                "database.url is required when database.engine is postgresql"
            )

        if not self.url.startswith(POSTGRES_URL_SCHEMES):
            raise ValueError(
                "database.url must start with postgres:// or postgresql://"
            )

        return self
