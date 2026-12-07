from pydantic import Field

from frigate.const import DEFAULT_DB_PATH

from .base import FrigateBaseModel

__all__ = ["DatabaseConfig", "SqliteConfig", "SqliteVacuumConfig"]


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
        description="Only run VACUUM when the fraction of free pages in the database is at least this value. Set to 0 to always run VACUUM when the interval has elapsed.",
    )
    require_free_disk_ratio: float = Field(
        default=1.1,
        ge=0.0,
        title="Required free disk ratio",
        description="Only run VACUUM when the free disk space is at least this multiple of the database file size, since VACUUM writes a full copy of the database.",
    )


class SqliteConfig(FrigateBaseModel):
    cache_size_mb: int = Field(
        default=512,
        ge=1,
        title="Cache size (MB)",
        description="Size of the SQLite page cache for each database connection, in megabytes.",
    )
    vacuum: SqliteVacuumConfig = Field(
        default_factory=SqliteVacuumConfig,
        title="Vacuum",
        description="Settings that control when the SQLite database is vacuumed.",
    )


class DatabaseConfig(FrigateBaseModel):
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
