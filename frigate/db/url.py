"""Helpers for handling database connection URLs without leaking secrets."""

from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

__all__ = ["REDACTED_PASSWORD", "redact_database_url"]

REDACTED_PASSWORD = "*****"

# libpq accepts a password as a query parameter as well as in the netloc
_SECRET_QUERY_KEYS = frozenset({"password", "sslpassword"})


def redact_database_url(url: str) -> str:
    """Return a database URL with any password replaced by a placeholder.

    The user name, host, port, database name, and non-secret query parameters
    are kept so the result is still useful in logs and the UI.

    Args:
        url: A database URL, such as postgresql://user:secret@host/db

    Returns:
        The URL with its password redacted, or the URL unchanged when it holds
        no password
    """
    if not url:
        return url

    try:
        parts = urlsplit(url)
    except ValueError:
        # never echo back a URL that could not be parsed, it may hold a secret
        return REDACTED_PASSWORD

    netloc = parts.netloc

    if "@" in netloc:
        userinfo, _, hostinfo = netloc.rpartition("@")

        if ":" in userinfo:
            user = userinfo.split(":", 1)[0]
            netloc = f"{user}:{REDACTED_PASSWORD}@{hostinfo}"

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

    return urlunsplit((parts.scheme, netloc, parts.path, query, parts.fragment))
