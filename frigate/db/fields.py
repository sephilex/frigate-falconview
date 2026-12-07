"""Dialect aware JSON field that keeps SQLite SQL unchanged and supports PostgreSQL.

On SQLite every node in this module compiles to exactly the SQL produced by
playhouse.sqlite_ext. When a query is compiled for a FrigatePostgresDatabase,
JSON paths are rendered with the jsonb path operators instead of json_extract,
so that comparisons and ordering keep the semantics they have on SQLite.
"""

from enum import Enum
from typing import Any

from peewee import OP, Cast, ColumnBase, Context, Function, Node, NodeList, Value
from playhouse import sqlite_ext

__all__ = [
    "PG_CONTEXT_FLAG",
    "JSONField",
    "JSONPath",
    "JSONPathMode",
    "infer_pg_json_mode",
    "is_postgres_context",
    "pg_json_path_literal",
]

# context option set by FrigatePostgresDatabase.get_context_options, State
# returns None for unknown keys so the flag is simply absent on SQLite
PG_CONTEXT_FLAG = "frigate_pg"

INT_CAST_TYPES = frozenset({"int", "integer", "bigint", "smallint"})
NUMERIC_CAST_TYPES = frozenset(
    {"real", "float", "double", "double precision", "numeric", "decimal"}
)

_TEXT_OPS = frozenset(
    {
        OP.IS,
        OP.IS_NOT,
        OP.LIKE,
        OP.ILIKE,
        OP.REGEXP,
        OP.IREGEXP,
        OP.CONCAT,
    }
)
_COMPARISON_OPS = frozenset({OP.EQ, OP.NE, OP.LT, OP.LTE, OP.GT, OP.GTE})


def is_postgres_context(ctx: Context) -> bool:
    """Return whether a query is being compiled for Frigate's PostgreSQL database."""
    return bool(getattr(ctx.state, PG_CONTEXT_FLAG))


class JSONPathMode(str, Enum):
    """How a JSON path is rendered on PostgreSQL."""

    # jsonb value, numbers sort numerically and objects compare structurally
    JSON = "json"
    # text value, JSON null becomes SQL NULL like json_extract
    TEXT = "text"
    # double precision value for numeric comparisons
    NUMERIC = "numeric"


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _unwrap_value(value: Any) -> Any:
    """Return the Python value inside a single valued Value node."""
    if isinstance(value, Value) and not value.multi:
        return value.value

    return value


def infer_pg_json_mode(op: str, rhs: Any) -> JSONPathMode:
    """Pick how a JSON path on the left of an expression is rendered.

    json_extract returns native SQLite values, so a path compared with a
    number compares numerically, while a path compared with text, tested for
    NULL, or matched against a pattern behaves like text.

    Args:
        op: The peewee operator of the expression
        rhs: The right hand side of the expression

    Returns:
        The rendering mode for the JSON path
    """
    if op in _TEXT_OPS:
        return JSONPathMode.TEXT

    if op in (OP.IN, OP.NOT_IN):
        values = rhs.value if isinstance(rhs, Value) else rhs

        if isinstance(values, (list, tuple, set, frozenset)) and values:
            if all(_is_number(_unwrap_value(v)) for v in values):
                return JSONPathMode.NUMERIC

        return JSONPathMode.TEXT

    if op == OP.BETWEEN and isinstance(rhs, NodeList) and len(rhs.nodes) == 3:
        low, high = _unwrap_value(rhs.nodes[0]), _unwrap_value(rhs.nodes[2])

        if _is_number(low) and _is_number(high):
            return JSONPathMode.NUMERIC

        return JSONPathMode.TEXT

    if op in _COMPARISON_OPS and _is_number(_unwrap_value(rhs)):
        return JSONPathMode.NUMERIC

    return JSONPathMode.TEXT


def pg_json_path_literal(path: tuple[str, ...]) -> str:
    """Convert a sqlite_ext path such as ('.a', '[0]') to a text[] literal.

    Args:
        path: The path parts accumulated by JSONPath.__getitem__

    Returns:
        A PostgreSQL array literal, such as {a,0}
    """
    keys: list[str] = []

    for part in path:
        if part.startswith("[") and part.endswith("]"):
            key = part[1:-1]
        elif part.startswith("."):
            key = part[1:]
        else:
            key = part

        # quote every key so commas, braces, and whitespace stay literal
        escaped = key.replace("\\", "\\\\").replace('"', '\\"')
        keys.append(f'"{escaped}"')

    return "{" + ",".join(keys) + "}"


def _render_pg_path(ctx: Context, path: "JSONPath", mode: JSONPathMode) -> Any:
    """Render a JSON path with the jsonb path operators."""
    operator = "#>" if mode == JSONPathMode.JSON else "#>>"

    ctx.literal("(")
    # the field is compiled without a converter, it is an identifier here
    with ctx(converter=None):
        ctx.sql(path._field)
    ctx.literal(f" {operator} ").value(
        pg_json_path_literal(path._path), converter=False
    )
    ctx.literal(")")

    if mode == JSONPathMode.NUMERIC:
        ctx.literal("::double precision")

    return ctx


class JSONPathView(ColumnBase):
    """A JSON path pinned to a PostgreSQL rendering mode."""

    def __init__(self, path: "JSONPath", mode: JSONPathMode) -> None:
        super().__init__()
        self.path = path
        self.mode = mode

    def __sql__(self, ctx: Context) -> Any:
        if not is_postgres_context(ctx):
            return ctx.sql(self.path)

        return _render_pg_path(ctx, self.path, self.mode)


class JSONPathCast(Cast):
    """CAST of a JSON path, rendered from the text or numeric path on PostgreSQL."""

    _cast: str

    def __sql__(self, ctx: Context) -> Any:
        if not is_postgres_context(ctx):
            return super().__sql__(ctx)

        cast = self._cast.strip().lower()

        if cast in INT_CAST_TYPES:
            # truncate toward zero like SQLite instead of rounding
            return (
                ctx.literal("CAST(TRUNC(")
                .sql(JSONPathView(self.node, JSONPathMode.NUMERIC))
                .literal(") AS bigint)")
            )

        mode = JSONPathMode.NUMERIC if cast in NUMERIC_CAST_TYPES else JSONPathMode.TEXT
        return (
            ctx.literal("CAST(")
            .sql(JSONPathView(self.node, mode))
            .literal(f" AS {self._cast})")
        )


class JSONValue(Function):
    """A JSON document parameter, json(?) on SQLite and a jsonb cast on PostgreSQL."""

    def __init__(self, dumped: str) -> None:
        super().__init__("json", (dumped,))
        self.dumped = dumped

    def __sql__(self, ctx: Context) -> Any:
        if not is_postgres_context(ctx):
            return super().__sql__(ctx)

        return (
            ctx.literal("CAST(")
            .value(self.dumped, converter=False)
            .literal(" AS jsonb)")
        )


class JSONPatch(Function):
    """A shallow merge of a JSON document into a path.

    On SQLite this compiles to the same json_set(json_patch(...)) call as
    playhouse.sqlite_ext. On PostgreSQL it uses the jsonb || operator, which
    merges top level keys, so null values are stored rather than removing keys.
    """

    def __init__(self, path: "JSONPath", dumped: str) -> None:
        super().__init__(
            "json_set", (path._field, path.path, Function("json_patch", (path, dumped)))
        )
        self.json_path = path
        self.dumped = dumped

    def __sql__(self, ctx: Context) -> Any:
        if not is_postgres_context(ctx):
            return super().__sql__(ctx)

        field = self.json_path._field
        patch = JSONValue(self.dumped)

        if not self.json_path._path:
            return ctx.literal("(").sql(field).literal(" || ").sql(patch).literal(")")

        path_literal = pg_json_path_literal(self.json_path._path)
        return (
            ctx.literal("jsonb_set(")
            .sql(field)
            .literal(", ")
            .value(path_literal, converter=False)
            .literal(", COALESCE(")
            .sql(JSONPathView(self.json_path, JSONPathMode.JSON))
            .literal(", '{}'::jsonb) || ")
            .sql(patch)
            .literal(")")
        )


class JSONPath(sqlite_ext.JSONPath):
    """sqlite_ext JSONPath that also compiles for PostgreSQL."""

    _field: "JSONField"
    _path: tuple[str, ...]

    def cast(self, as_type: str) -> JSONPathCast:
        """Cast the extracted value, see JSONPathCast."""
        return JSONPathCast(self, as_type)

    def update(self, value: Any) -> JSONPatch:
        """Merge a dict into the JSON document at this path."""
        return JSONPatch(self, self._field._json_dumps(value))

    def __sql__(self, ctx: Context) -> Any:
        if not is_postgres_context(ctx):
            return super().__sql__(ctx)

        if not self._path:
            return ctx.sql(self._field)

        # bare paths (ORDER BY, SELECT) keep the jsonb type so numbers sort
        # numerically, comparisons are narrowed by pg_compat
        return _render_pg_path(ctx, self, JSONPathMode.JSON)


class JSONField(sqlite_ext.JSONField):
    """JSON column stored as JSON text on SQLite and as jsonb on PostgreSQL."""

    Path = JSONPath
    _json_dumps: Any

    def db_value(self, value: Any) -> Any:
        """Serialize a Python value, leaving SQL nodes untouched."""
        if value is not None:
            if not isinstance(value, Node):
                value = JSONValue(self._json_dumps(value))
            return value

        return None
