"""Helpers for handling database connection URLs without leaking secrets."""

import logging
import re
from typing import Any
from urllib.parse import parse_qsl, unquote, urlencode, urlsplit

logger = logging.getLogger(__name__)

__all__ = [
    "REDACTED_PASSWORD",
    "RESERVED_URL_PARAMS",
    "has_redacted_password",
    "parse_db_url",
    "redact_database_url",
    "redact_secrets_in_text",
    "restore_redacted_password",
]

REDACTED_PASSWORD = "*****"

# keyword arguments that configure the peewee pool rather than the libpq
# session, a URL query parameter must never override them
RESERVED_URL_PARAMS = frozenset(
    {
        "autoconnect",
        "autorollback",
        "connection_factory",
        "field_types",
        "isolation_level",
        "max_connections",
        "operations",
        "register_hstore",
        "server_side_cursors",
        "stale_timeout",
        "thread_safe",
        "timeout",
    }
)

# libpq accepts a password as a query parameter as well as in the netloc
_SECRET_QUERY_KEYS = frozenset({"password", "sslpassword"})

# key = value pairs of a libpq conninfo string, values may be single quoted
_CONNINFO_SECRET_RE = re.compile(
    r"(?P<key>\b(?:ssl)?password\s*=\s*)(?P<value>'(?:[^'\\]|\\.)*'|[^\s']*)",
    re.IGNORECASE,
)
_CONNINFO_RE = re.compile(r"^\s*[A-Za-z_]+\s*=")

# scheme://user:password@ anywhere in free text, such as a traceback
_TEXT_URL_SECRET_RE = re.compile(
    r"(?P<prefix>\b[A-Za-z][A-Za-z0-9+.-]*://[^\s:/?#@'\"]*:)"
    r"(?P<secret>[^\s'\"]*)(?P<at>@)"
)
# user:password@ without the scheme, as in a truncated repr such as
# "...ate:secret@db/frigate'"
_TEXT_USERINFO_SECRET_RE = re.compile(
    r"(?P<prefix>[^\s:/?#@'\"]*:)(?P<secret>[^\s@'\"/]+)(?P<at>@)"
)
_TEXT_QUERY_SECRET_RE = re.compile(
    r"(?P<prefix>[?&](?:ssl)?password=)(?P<secret>[^\s&'\"#]*)", re.IGNORECASE
)


def parse_db_url(url: str) -> dict[str, Any]:
    """Parse a postgres:// URL into psycopg2 connection parameters.

    Unlike playhouse.db_url.parse, percent-encoded user names, passwords, and
    database names are decoded, and query parameters stay strings, so a
    numeric password such as 0123 is not turned into the integer 123.

    Args:
        url: postgres:// or postgresql:// connection URL

    Returns:
        Keyword arguments for psycopg2.connect, with the database name under
        "database"

    Raises:
        ValueError: If the URL cannot be parsed
    """
    parts = urlsplit(url)
    params: dict[str, Any] = {}

    if parts.path and parts.path != "/":
        params["database"] = unquote(parts.path[1:])

    userinfo, has_userinfo, hostinfo = parts.netloc.rpartition("@")

    if not has_userinfo:
        hostinfo = parts.netloc

    if userinfo:
        user, has_password, password = userinfo.partition(":")

        if user:
            params["user"] = unquote(user)

        if has_password:
            params["password"] = unquote(password)

    # hostname lowercases the host, which would break unix socket paths
    if hostinfo.startswith("["):
        host = hostinfo[1 : hostinfo.find("]")]
    else:
        host = hostinfo.rpartition(":")[0] if ":" in hostinfo else hostinfo

    if host:
        params["host"] = unquote(host)

    if parts.port:
        params["port"] = parts.port

    for key, value in parse_qsl(parts.query, keep_blank_values=True):
        if key in RESERVED_URL_PARAMS or key == "database":
            logger.warning(
                "Ignoring the %s parameter in database.url, it is not a "
                "PostgreSQL connection option",
                key,
            )
            continue

        params[key] = value

    return params


def _join_url(scheme: str, netloc: str, path: str, query: str, fragment: str) -> str:
    """Rebuild a URL, keeping the // even when the netloc is empty.

    urlunsplit drops the // of postgresql:///frigate, which turns a local
    socket URL into a different, invalid one.
    """
    url = f"{scheme}://{netloc}{path}"

    if query:
        url += f"?{query}"

    if fragment:
        url += f"#{fragment}"

    return url


def _redact_conninfo(conninfo: str) -> str:
    """Redact the password values of a libpq key=value connection string."""
    if conninfo.count("'") % 2:
        # an unbalanced quote cannot be split reliably, so hide everything
        return REDACTED_PASSWORD

    return _CONNINFO_SECRET_RE.sub(
        lambda m: f"{m.group('key')}{REDACTED_PASSWORD}", conninfo
    )


def redact_database_url(url: str) -> str:
    """Return a database URL with any password replaced by a placeholder.

    The user name, host, port, database name, and non-secret query parameters
    are kept so the result is still useful in logs and the UI. Anything that
    cannot be split reliably is redacted completely, for example a password
    with an unencoded # ? or / that moves part of it out of the netloc.

    Args:
        url: A database URL, such as postgresql://user:secret@host/db, or a
            libpq conninfo string such as "host=db password=secret"

    Returns:
        The URL with its password redacted, or the URL unchanged when it holds
        no password
    """
    if not url:
        return url

    if "://" not in url:
        if _CONNINFO_RE.match(url):
            return _redact_conninfo(url)

        return url

    try:
        parts = urlsplit(url)
    except ValueError:
        # never echo back a URL that could not be parsed, it may hold a secret
        return REDACTED_PASSWORD

    # an @ after the netloc means the user info was split by a # ? or / in
    # the password, so part of the password would leak if it was kept
    after_netloc = url.split("://", 1)[1][len(parts.netloc) :]

    if "@" in after_netloc:
        return REDACTED_PASSWORD

    changed = False
    netloc = parts.netloc

    if "@" in netloc:
        userinfo, _, hostinfo = netloc.rpartition("@")

        if ":" in userinfo:
            user = userinfo.split(":", 1)[0]
            netloc = f"{user}:{REDACTED_PASSWORD}@{hostinfo}"
            changed = True

    query = parts.query

    if query:
        pairs = parse_qsl(query, keep_blank_values=True)

        if any(key.lower() in _SECRET_QUERY_KEYS for key, _ in pairs):
            query = urlencode(
                [
                    (key, REDACTED_PASSWORD if key.lower() in _SECRET_QUERY_KEYS else v)
                    for key, v in pairs
                ],
                safe="*",
            )
            changed = True

    if not changed:
        return url

    return _join_url(parts.scheme, netloc, parts.path, query, parts.fragment)


def redact_secrets_in_text(text: str) -> str:
    """Redact URL passwords and password query parameters inside free text.

    Used for tracebacks and validation errors, which can echo the database URL
    back with its password.
    """
    if not text:
        return text

    text = _TEXT_URL_SECRET_RE.sub(
        lambda m: f"{m.group('prefix')}{REDACTED_PASSWORD}{m.group('at')}", text
    )
    text = _TEXT_USERINFO_SECRET_RE.sub(
        lambda m: f"{m.group('prefix')}{REDACTED_PASSWORD}{m.group('at')}", text
    )
    text = _TEXT_QUERY_SECRET_RE.sub(
        lambda m: f"{m.group('prefix')}{REDACTED_PASSWORD}", text
    )
    return _CONNINFO_SECRET_RE.sub(
        lambda m: f"{m.group('key')}{REDACTED_PASSWORD}", text
    )


def _netloc_password(netloc: str) -> str | None:
    if "@" not in netloc:
        return None

    userinfo = netloc.rpartition("@")[0]

    if ":" not in userinfo:
        return None

    return userinfo.split(":", 1)[1]


def has_redacted_password(url: str) -> bool:
    """Return whether a URL still holds the placeholder written by redaction."""
    if not url or REDACTED_PASSWORD not in url:
        return False

    try:
        parts = urlsplit(url)
    except ValueError:
        return True

    if _netloc_password(parts.netloc) == REDACTED_PASSWORD:
        return True

    return any(
        key.lower() in _SECRET_QUERY_KEYS and value == REDACTED_PASSWORD
        for key, value in parse_qsl(parts.query, keep_blank_values=True)
    )


def restore_redacted_password(incoming: str, current: str) -> str | None:
    """Put the real password back into a URL edited from its redacted form.

    The settings UI receives the redacted URL, so when only the host, port,
    database, or a query parameter is edited, the password comes back as the
    placeholder and has to be taken from the current URL.

    Args:
        incoming: The URL sent by the client
        current: The URL currently in use, with its real password

    Returns:
        The URL with the current password restored, incoming unchanged when it
        holds no placeholder, or None when a placeholder has no password to
        restore
    """
    if not has_redacted_password(incoming):
        return incoming

    try:
        new = urlsplit(incoming)
        old = urlsplit(current)
    except ValueError:
        return None

    netloc = new.netloc
    new_password = _netloc_password(new.netloc)

    if new_password == REDACTED_PASSWORD:
        old_password = _netloc_password(old.netloc)

        if old_password is None:
            return None

        userinfo, _, hostinfo = new.netloc.rpartition("@")
        user = userinfo.split(":", 1)[0]
        netloc = f"{user}:{old_password}@{hostinfo}"

    query = new.query
    pairs = parse_qsl(new.query, keep_blank_values=True)

    if any(
        key.lower() in _SECRET_QUERY_KEYS and value == REDACTED_PASSWORD
        for key, value in pairs
    ):
        old_pairs = dict(parse_qsl(old.query, keep_blank_values=True))
        restored: list[tuple[str, str]] = []

        for key, value in pairs:
            if key.lower() in _SECRET_QUERY_KEYS and value == REDACTED_PASSWORD:
                if key not in old_pairs:
                    return None

                value = old_pairs[key]

            restored.append((key, value))

        query = urlencode(restored)

    return _join_url(new.scheme, netloc, new.path, query, new.fragment)
