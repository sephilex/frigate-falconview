"""Dialect aware JSON field that keeps SQLite SQL unchanged and supports PostgreSQL.

On SQLite every node in this module compiles to exactly the SQL produced by
playhouse.sqlite_ext. When a query is compiled for a FrigatePostgresDatabase,
JSON paths are rendered with the jsonb path operators instead of json_extract,
so that comparisons and ordering keep the semantics they have on SQLite.
"""

import re
from collections.abc import Callable
from enum import Enum
from typing import Any

from peewee import (
    OP,
    SQL,
    Cast,
    ColumnBase,
    Context,
    Function,
    Node,
    NodeList,
    Value,
)
from playhouse import sqlite_ext

__all__ = [
    "PG_CONTEXT_FLAG",
    "JSONField",
    "JSONPath",
    "JSONPathMode",
    "infer_pg_json_mode",
    "unwrap_value",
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


SQL_OPEN = SQL("(")
SQL_CLOSE = SQL(")")
SQL_PATH_JSON = SQL(" #> ")
SQL_TEXT_ARRAY = SQL("::text[]")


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


def unwrap_value(value: Any) -> Any:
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
            if all(_is_number(unwrap_value(v)) for v in values):
                return JSONPathMode.NUMERIC

        return JSONPathMode.TEXT

    if op == OP.BETWEEN and isinstance(rhs, NodeList) and len(rhs.nodes) == 3:
        low, high = unwrap_value(rhs.nodes[0]), unwrap_value(rhs.nodes[2])

        if _is_number(low) and _is_number(high):
            return JSONPathMode.NUMERIC

        return JSONPathMode.TEXT

    if op in _COMPARISON_OPS and _is_number(unwrap_value(rhs)):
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


_SQLITE_PATH_PART_RE = re.compile(r'\.(?:"([^"]*)"|([^.\[]+))|\[(\d+)\]')


def sqlite_path_to_parts(path: str) -> tuple[str, ...]:
    """Convert a SQLite JSON path string such as '$.a.b[0]' to path parts.

    Args:
        path: A path starting with $

    Returns:
        Parts in the form JSONPath accumulates them, such as ('.a', '.b', '[0]')

    Raises:
        ValueError: If the path is not a SQLite JSON path Frigate supports
    """
    if not isinstance(path, str) or not path.startswith("$"):
        raise ValueError(f"Unsupported JSON path {path!r}")

    parts: list[str] = []
    rest = path[1:]
    position = 0

    for match in _SQLITE_PATH_PART_RE.finditer(rest):
        if match.start() != position:
            raise ValueError(f"Unsupported JSON path {path!r}")

        key, plain, index = match.groups()
        parts.append(f"[{index}]" if index is not None else f".{key or plain}")
        position = match.end()

    if position != len(rest):
        raise ValueError(f"Unsupported JSON path {path!r}")

    return tuple(parts)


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


class DialectNode(ColumnBase):
    """A node that compiles to stock SQLite SQL, or to its own PostgreSQL SQL.

    The SQLite node is exactly what playhouse.sqlite_ext would have built, so
    SQL compiled for SQLite does not change.
    """

    def __init__(self, sqlite_node: Node, pg_sql: Callable[[Context], Any]) -> None:
        super().__init__()
        self.sqlite_node = sqlite_node
        self.pg_sql = pg_sql

    def __sql__(self, ctx: Context) -> Any:
        if not is_postgres_context(ctx):
            return ctx.sql(self.sqlite_node)

        return self.pg_sql(ctx)


class PgUnsupportedJSONError(NotImplementedError):
    """A SQLite JSON function that has no PostgreSQL translation was compiled."""


def _pg_unsupported(name: str) -> Callable[[Context], Any]:
    def render(ctx: Context) -> Any:
        raise PgUnsupportedJSONError(
            f"JSONField.{name}() is not supported on PostgreSQL"
        )

    return render


def _pg_renderer(
    path: tuple[str, ...], operation: str, build: Callable[[], Callable]
) -> Callable[[Context], Any]:
    """Build the PostgreSQL renderer, or one that raises for a [#] path.

    [#] means one past the end of an array, which only append translates.
    The error is raised when compiling for PostgreSQL, SQLite is unaffected.
    """
    if "[#]" in path:
        return _pg_unsupported(f"{operation} with a [#] path")

    return build()


def _pg_json_argument(field: "JSONField", value: Any) -> Node:
    """Return a jsonb expression for a value passed to set, insert, or append.

    json_set stores a Python string as a JSON string and a number as a JSON
    number, so every Python value is serialized as JSON, and a SQL node is
    converted with to_jsonb.
    """
    if isinstance(value, Node):
        return Function("to_jsonb", (value,))

    return JSONValue(field._json_dumps(value))


def _pg_path_value(path: tuple[str, ...]) -> Node:
    return NodeList(
        (Value(pg_json_path_literal(path), converter=False), SQL_TEXT_ARRAY), glue=""
    )


def _pg_extract(field: "JSONField", path: tuple[str, ...]) -> Node:
    """The jsonb value at a path, the whole document when the path is empty."""
    if not path:
        return field

    return NodeList(
        (SQL_OPEN, field, SQL_PATH_JSON, _pg_path_value(path), SQL_CLOSE), glue=""
    )


def _pg_append(field: "JSONField", path: tuple[str, ...], item: Node) -> Callable:
    def render(ctx: Context) -> Any:
        element = Function("jsonb_build_array", (item,))

        if not path:
            return (
                ctx.literal("(COALESCE(")
                .sql(field)
                .literal(", '[]'::jsonb) || ")
                .sql(element)
                .literal(")")
            )

        return (
            ctx.literal("jsonb_set(COALESCE(")
            .sql(field)
            .literal(", '{}'::jsonb), ")
            .sql(_pg_path_value(path))
            .literal(", COALESCE(")
            .sql(_pg_extract(field, path))
            .literal(", '[]'::jsonb) || ")
            .sql(element)
            .literal(", true)")
        )

    return render


def _pg_array_length(field: "JSONField", path: tuple[str, ...]) -> Callable:
    def render(ctx: Context) -> Any:
        # json_array_length returns 0 for a JSON value that is not an array
        # and NULL for a missing one, jsonb_array_length raises for both
        target = _pg_extract(field, path)
        return (
            ctx.literal("(CASE WHEN jsonb_typeof(")
            .sql(target)
            .literal(") = 'array' THEN jsonb_array_length(")
            .sql(target)
            .literal(") WHEN ")
            .sql(target)
            .literal(" IS NULL THEN NULL ELSE 0 END)")
        )

    return render


def _pg_json_type(field: "JSONField", path: tuple[str, ...]) -> Callable:
    def render(ctx: Context) -> Any:
        # map jsonb_typeof names to the ones json_type returns on SQLite
        target = _pg_extract(field, path)
        return (
            ctx.literal("(CASE jsonb_typeof(")
            .sql(target)
            .literal(") WHEN 'string' THEN 'text' WHEN 'boolean' THEN (")
            .sql(target)
            .literal(")::text WHEN 'number' THEN CASE WHEN (")
            .sql(target)
            .literal(
                ")::text ~ '^-?[0-9]+$' THEN 'integer' ELSE 'real' END ELSE jsonb_typeof("
            )
            .sql(target)
            .literal(") END)")
        )

    return render


def _pg_set(
    field: "JSONField", path: tuple[str, ...], value: Node, mode: str
) -> Callable:
    """set writes the path, insert only when missing, replace only when present."""

    def render(ctx: Context) -> Any:
        if not path:
            if mode == "insert":
                return ctx.sql(field)

            return ctx.sql(value)

        create_missing = "false" if mode == "replace" else "true"
        update = NodeList(
            (
                SQL("jsonb_set("),
                field,
                SQL(", "),
                _pg_path_value(path),
                SQL(", "),
                value,
                SQL(f", {create_missing})"),
            ),
            glue="",
        )

        if mode != "insert":
            return ctx.sql(update)

        return (
            ctx.literal("(CASE WHEN ")
            .sql(_pg_extract(field, path))
            .literal(" IS NULL THEN ")
            .sql(update)
            .literal(" ELSE ")
            .sql(field)
            .literal(" END)")
        )

    return render


def _pg_remove(field: "JSONField", paths: list[tuple[str, ...]]) -> Callable:
    def render(ctx: Context) -> Any:
        # json_remove(doc, '$') returns NULL
        if any(not path for path in paths):
            return ctx.literal("NULL::jsonb")

        ctx.literal("(" * len(paths)).sql(field)

        for path in paths:
            ctx.literal(" #- ").sql(_pg_path_value(path)).literal(")")

        return ctx

    return render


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

    def append(self, value: Any, as_json: bool | None = None) -> DialectNode:
        """Append a value to the JSON array at this path."""
        return DialectNode(
            super().append(value, as_json),
            _pg_renderer(
                self._path,
                "append",
                lambda: _pg_append(
                    self._field, self._path, _pg_json_argument(self._field, value)
                ),
            ),
        )

    def _write(self, mode: str, value: Any, as_json: bool | None) -> DialectNode:
        sqlite_node = getattr(super(), mode)(value, as_json)
        return DialectNode(
            sqlite_node,
            _pg_renderer(
                self._path,
                mode,
                lambda: _pg_set(
                    self._field,
                    self._path,
                    _pg_json_argument(self._field, value),
                    mode,
                ),
            ),
        )

    def set(self, value: Any, as_json: bool | None = None) -> DialectNode:
        """Write a value at this path, creating it when missing."""
        return self._write("set", value, as_json)

    def insert(self, value: Any, as_json: bool | None = None) -> DialectNode:
        """Write a value at this path only when nothing is there yet."""
        return self._write("insert", value, as_json)

    def replace(self, value: Any, as_json: bool | None = None) -> DialectNode:
        """Write a value at this path only when something is there already."""
        return self._write("replace", value, as_json)

    def remove(self) -> DialectNode:
        """Remove the value at this path."""
        return DialectNode(
            super().remove(),
            _pg_renderer(
                self._path, "remove", lambda: _pg_remove(self._field, [self._path])
            ),
        )

    def json_type(self) -> DialectNode:
        """Return the SQLite json_type name of the value at this path."""
        return DialectNode(
            super().json_type(),
            _pg_renderer(
                self._path, "json_type", lambda: _pg_json_type(self._field, self._path)
            ),
        )

    def length(self) -> DialectNode:
        """Return the length of the JSON array at this path."""
        return DialectNode(
            super().length(),
            _pg_renderer(
                self._path, "length", lambda: _pg_array_length(self._field, self._path)
            ),
        )

    def children(self) -> DialectNode:
        """json_each, only available on SQLite."""
        return DialectNode(super().children(), _pg_unsupported("children"))

    def tree(self) -> DialectNode:
        """json_tree, only available on SQLite."""
        return DialectNode(super().tree(), _pg_unsupported("tree"))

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

    def remove(self, *paths: str) -> DialectNode:
        """Remove the values at SQLite JSON paths, or the whole document."""
        if not paths:
            return self.Path(self).remove()

        sqlite_node = super().remove(*paths)

        try:
            parts = [sqlite_path_to_parts(path) for path in paths]
        except ValueError as err:
            return DialectNode(sqlite_node, _pg_unsupported(f"remove({err})"))

        return DialectNode(sqlite_node, _pg_remove(self, parts))

    def json_type(self) -> DialectNode:
        """Return the SQLite json_type name of the document."""
        return DialectNode(super().json_type(), _pg_json_type(self, ()))

    def length(self, path: str | None = None) -> DialectNode:
        """Return the length of the JSON array at a SQLite path or the document."""
        sqlite_node = super().length(path)

        try:
            parts = sqlite_path_to_parts(path) if path else ()
        except ValueError as err:
            return DialectNode(sqlite_node, _pg_unsupported(f"length({err})"))

        return DialectNode(sqlite_node, _pg_array_length(self, parts))

    def children(self) -> DialectNode:
        """json_each, only available on SQLite."""
        return DialectNode(super().children(), _pg_unsupported("children"))

    def tree(self) -> DialectNode:
        """json_tree, only available on SQLite."""
        return DialectNode(super().tree(), _pg_unsupported("tree"))

    def db_value(self, value: Any) -> Any:
        """Serialize a Python value, leaving SQL nodes untouched."""
        if value is not None:
            if not isinstance(value, Node):
                value = JSONValue(self._json_dumps(value))
            return value

        return None
