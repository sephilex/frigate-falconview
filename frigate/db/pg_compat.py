"""Compile hooks that give PostgreSQL the SQLite semantics Frigate queries rely on.

Every hook is gated on the frigate_pg context flag that only
FrigatePostgresDatabase sets, so SQL compiled for SQLite is unchanged.

B1: peewee maps OP.LIKE (the % operator) to GLOB on SQLite. On PostgreSQL a
    literal GLOB pattern is translated to LIKE, anything else falls back to
    the frigate_glob(text, text) function from functions.sql.
B2: JSON paths compared with a value are narrowed to text or double
    precision based on the right hand side, see frigate.db.fields.
B4: CAST(x AS int) truncates toward zero on SQLite but rounds on
    PostgreSQL, so it is compiled as CAST(TRUNC(x) AS bigint).
B6: INSERT OR REPLACE is rewritten to ON CONFLICT (<pk>) DO UPDATE.
"""

import logging
from collections.abc import Callable
from typing import Any

from peewee import (
    OP,
    SQL,
    Cast,
    Context,
    Entity,
    Expression,
    Insert,
    NodeList,
    Value,
    fn,
)

from frigate.db.fields import (
    INT_CAST_TYPES,
    JSONPath,
    JSONPathMode,
    JSONPathView,
    infer_pg_json_mode,
    is_postgres_context,
)

logger = logging.getLogger(__name__)

__all__ = [
    "build_replace_conflict_update",
    "glob_to_like",
    "install_pg_compat",
]

_GLOB_CLASS_CHARS = frozenset("[]")

_installed = False
_original_expression_sql: Callable[[Expression, Context], Any] | None = None
_original_cast_sql: Callable[[Cast, Context], Any] | None = None


def glob_to_like(pattern: str) -> str | None:
    """Translate a GLOB pattern to an equivalent LIKE pattern.

    LIKE wildcards and the escape character already in the pattern are escaped
    with a backslash, the default LIKE escape character on PostgreSQL.

    Args:
        pattern: A GLOB pattern using * and ?

    Returns:
        The LIKE pattern, or None if the pattern uses a [...] character class
        that LIKE cannot express
    """
    if any(c in _GLOB_CLASS_CHARS for c in pattern):
        return None

    out: list[str] = []

    for char in pattern:
        if char in ("\\", "%", "_"):
            out.append("\\" + char)
        elif char == "*":
            out.append("%")
        elif char == "?":
            out.append("_")
        else:
            out.append(char)

    return "".join(out)


def _literal_pattern(rhs: Any) -> str | None:
    """Return the string pattern of a LIKE right hand side, if it is a literal."""
    if isinstance(rhs, str):
        return rhs

    if isinstance(rhs, Value) and not rhs.multi and isinstance(rhs.value, str):
        return rhs.value

    return None


def _narrow_json_lhs(expr: Expression) -> Expression:
    """Pin a JSON path on either side of a comparison to a rendering mode."""
    lhs, rhs = expr.lhs, expr.rhs

    if isinstance(lhs, JSONPath):
        mode = infer_pg_json_mode(expr.op, rhs)

        # json_extract returns 1 and 0 for JSON true and false
        if isinstance(rhs, bool) and expr.op in (OP.EQ, OP.NE):
            rhs = "true" if rhs else "false"

        lhs = JSONPathView(lhs, mode)

    if isinstance(rhs, JSONPath):
        rhs = JSONPathView(rhs, JSONPathMode.TEXT)

    if lhs is expr.lhs and rhs is expr.rhs:
        return expr

    return Expression(lhs, expr.op, rhs, flat=expr.flat)


def _expression_sql(self: Expression, ctx: Context) -> Any:
    """Expression.__sql__ with the B1 and B2 PostgreSQL rewrites."""
    assert _original_expression_sql is not None

    if not is_postgres_context(ctx):
        return _original_expression_sql(self, ctx)

    expr = _narrow_json_lhs(self)

    if expr.op == OP.LIKE:
        pattern = _literal_pattern(expr.rhs)
        like = glob_to_like(pattern) if pattern is not None else None

        if like is not None:
            expr = Expression(expr.lhs, OP.LIKE, like, flat=expr.flat)
        else:
            rhs = expr.rhs if pattern is None else Value(pattern, converter=False)
            node = fn.frigate_glob(expr.lhs, rhs)

            if expr.flat:
                return ctx.sql(node)

            return ctx.literal("(").sql(node).literal(")")

    return _original_expression_sql(expr, ctx)


def _cast_sql(self: Cast, ctx: Context) -> Any:
    """Cast.__sql__ that truncates toward zero for integer casts on PostgreSQL."""
    assert _original_cast_sql is not None

    if (
        not is_postgres_context(ctx)
        or str(getattr(self, "_cast")).strip().lower() not in INT_CAST_TYPES
    ):
        return _original_cast_sql(self, ctx)

    return ctx.literal("CAST(TRUNC(").sql(self.node).literal(") AS bigint)")


def build_replace_conflict_update(query: Insert) -> NodeList:
    """Build ON CONFLICT (<pk>) DO UPDATE SET ... for an INSERT OR REPLACE.

    REPLACE deletes the conflicting row and inserts the new one, so every
    non key column is overwritten, including columns left at their defaults.

    Args:
        query: The insert query being compiled

    Returns:
        The conflict clause

    Raises:
        ValueError: If the target table has no primary key
    """
    model = getattr(query, "model", None)
    meta = getattr(model, "_meta", None)

    if meta is None or not meta.primary_key:
        raise ValueError("INSERT OR REPLACE on PostgreSQL requires a primary key")

    pk_names = (
        list(meta.primary_key.field_names)
        if hasattr(meta.primary_key, "field_names")
        else [meta.primary_key.name]
    )
    pk_fields = [meta.fields[name] for name in pk_names]
    pk_columns = {field.column_name for field in pk_fields}

    target = NodeList(
        [Entity(field.column_name) for field in pk_fields], glue=", ", parens=True
    )
    updates = [
        NodeList(
            (
                Entity(field.column_name),
                SQL("="),
                NodeList((SQL("EXCLUDED"), Entity(field.column_name)), glue="."),
            )
        )
        for field in meta.sorted_fields
        if field.column_name not in pk_columns
    ]

    if not updates:
        return NodeList((SQL("ON CONFLICT"), target, SQL("DO NOTHING")))

    return NodeList(
        (
            SQL("ON CONFLICT"),
            target,
            SQL("DO UPDATE SET"),
            NodeList(updates, glue=", "),
        )
    )


def install_pg_compat() -> None:
    """Install the dialect gated compile hooks, once per process."""
    global _installed, _original_expression_sql, _original_cast_sql

    if _installed:
        return

    _original_expression_sql = Expression.__sql__
    _original_cast_sql = Cast.__sql__
    Expression.__sql__ = _expression_sql  # type: ignore[method-assign]
    Cast.__sql__ = _cast_sql  # type: ignore[method-assign]
    _installed = True
    logger.debug("Installed PostgreSQL compile hooks")


install_pg_compat()
