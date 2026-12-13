"""Fernet encryption for the FalconView secrets stored in the database.

The key comes from the FALCONVIEW_SECRET_KEY environment variable, or from a
key file in the config directory that is created on first use. Key bytes,
tokens and secret values never appear in log messages or exception messages.
"""

import json
import logging
import os
import stat
import time
from collections.abc import Iterable, Mapping
from typing import Any

from cryptography.fernet import Fernet, InvalidToken

from frigate.const import CONFIG_DIR, REDACTED_CREDENTIAL_SENTINEL

logger = logging.getLogger(__name__)

__all__ = [
    "SECRET_KEY_ENV",
    "SECRET_KEY_FILENAME",
    "SecretKeyError",
    "decrypt_secrets",
    "default_key_path",
    "encrypt_secrets",
    "load_or_create_fernet",
    "mask_secrets",
    "merge_secrets",
]

SECRET_KEY_ENV = "FALCONVIEW_SECRET_KEY"
SECRET_KEY_FILENAME = ".fv_secret.key"
KEY_FILE_MODE = 0o600

# another process that just created the key file may not have written the key
# yet, so an empty file is read again for a short while
_KEY_READ_ATTEMPTS = 50
_KEY_READ_INTERVAL = 0.02


class SecretKeyError(RuntimeError):
    """The secret key is unusable, or stored secrets can't be decrypted."""


def default_key_path() -> str:
    """Return the path of the key file in the config directory."""
    return os.path.join(CONFIG_DIR, SECRET_KEY_FILENAME)


def _fernet(key: bytes, source: str) -> Fernet:
    try:
        return Fernet(key)
    except (ValueError, TypeError):
        # from None, so the traceback never carries the rejected key
        raise SecretKeyError(
            f"The FalconView secret key from {source} is not a valid Fernet key"
        ) from None


def _restrict_permissions(path: str) -> None:
    """Narrow an existing key file that other users can read to 0o600."""
    try:
        mode = stat.S_IMODE(os.stat(path).st_mode)
    except OSError:
        return

    if mode & ~KEY_FILE_MODE == 0:
        return

    logger.warning(
        "FalconView secret key file permissions are %s, restricting them to 600",
        oct(mode),
    )

    try:
        os.chmod(path, KEY_FILE_MODE)
    except OSError:
        logger.warning("Unable to restrict the FalconView secret key file permissions")


def _read_key_file(path: str) -> bytes:
    for _ in range(_KEY_READ_ATTEMPTS):
        try:
            with open(path, "rb") as f:
                key = f.read().strip()
        except OSError:
            raise SecretKeyError(
                "The FalconView secret key file can't be read"
            ) from None

        if key:
            return key

        time.sleep(_KEY_READ_INTERVAL)

    raise SecretKeyError("The FalconView secret key file is empty")


def _create_key_file(path: str) -> bytes | None:
    """Create the key file atomically.

    Returns:
        The new key, or None when another process created the file first
    """
    parent = os.path.dirname(path)

    try:
        if parent:
            os.makedirs(parent, exist_ok=True)

        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, KEY_FILE_MODE)
    except FileExistsError:
        return None
    except OSError:
        raise SecretKeyError(
            "Unable to create the FalconView secret key file"
        ) from None

    key = Fernet.generate_key()

    try:
        # the umask can only narrow the mode, this keeps it exactly 0o600
        os.fchmod(fd, KEY_FILE_MODE)
        os.write(fd, key)
        os.fsync(fd)
    except OSError:
        os.close(fd)

        # a partial key file would make every later start fail
        try:
            os.unlink(path)
        except OSError:
            pass

        raise SecretKeyError("Unable to write the FalconView secret key file") from None

    os.close(fd)
    logger.info("Created the FalconView secret key file")
    return key


def load_or_create_fernet(key_path: str | None = None) -> Fernet:
    """Return the Fernet instance for the FalconView secret key.

    Args:
        key_path: Key file to use instead of CONFIG_DIR/.fv_secret.key, the
            environment variable still takes precedence

    Returns:
        A Fernet instance

    Raises:
        SecretKeyError: When the key is invalid or the key file can't be
            read or created
    """
    env_key = os.environ.get(SECRET_KEY_ENV, "").strip()

    if env_key:
        return _fernet(env_key.encode("utf-8"), f"the {SECRET_KEY_ENV} variable")

    path = key_path or default_key_path()

    if not os.path.exists(path):
        created = _create_key_file(path)

        if created is not None:
            return _fernet(created, "the key file")

    _restrict_permissions(path)
    return _fernet(_read_key_file(path), "the key file")


def encrypt_secrets(secrets: dict[str, str], key_path: str | None = None) -> str:
    """Encrypt secret values into a Fernet token.

    Args:
        secrets: Secret field names mapped to string values, empty values are
            dropped
        key_path: Key file override, see load_or_create_fernet

    Returns:
        The token, or an empty string when there is nothing to store

    Raises:
        SecretKeyError: When the key is unusable
        TypeError: When a value is not a string
    """
    values: dict[str, str] = {}

    for name, value in secrets.items():
        if not isinstance(value, str):
            raise TypeError(f"Secret field {name} must be a string")

        if value:
            values[name] = value

    if not values:
        return ""

    payload = json.dumps(values, sort_keys=True, separators=(",", ":"))
    token = load_or_create_fernet(key_path).encrypt(payload.encode("utf-8"))
    return token.decode("ascii")


def decrypt_secrets(token: str, key_path: str | None = None) -> dict[str, str]:
    """Decrypt a token written by encrypt_secrets.

    Args:
        token: The stored token, an empty string means no secrets
        key_path: Key file override, see load_or_create_fernet

    Returns:
        Secret field names mapped to their values

    Raises:
        SecretKeyError: When the key is unusable, or the token was not
            written with it or was altered
    """
    if not token:
        return {}

    fernet = load_or_create_fernet(key_path)

    try:
        payload = fernet.decrypt(token.encode("utf-8"))
    except (InvalidToken, ValueError, TypeError):
        raise SecretKeyError(
            "Unable to decrypt the stored secrets, the FalconView secret key "
            "may have changed"
        ) from None

    try:
        values = json.loads(payload.decode("utf-8"))
    except ValueError:
        # UnicodeDecodeError and JSONDecodeError are both ValueError
        raise SecretKeyError("The stored secrets are not valid") from None

    if not isinstance(values, dict) or not all(
        isinstance(name, str) and isinstance(value, str)
        for name, value in values.items()
    ):
        raise SecretKeyError("The stored secrets are not valid")

    return values


def mask_secrets(
    secrets: dict[str, str], secret_fields: Iterable[str]
) -> dict[str, str]:
    """Replace every stored secret value with the redaction sentinel.

    Args:
        secrets: Decrypted secrets
        secret_fields: The secret field names of the channel type

    Returns:
        The fields with a non-empty value mapped to REDACTED_CREDENTIAL_SENTINEL
    """
    return {
        name: REDACTED_CREDENTIAL_SENTINEL
        for name in secret_fields
        if secrets.get(name)
    }


def merge_secrets(
    existing: dict[str, str],
    incoming: Mapping[str, Any],
    secret_fields: Iterable[str],
) -> dict[str, str]:
    """Apply submitted secret values to the stored ones.

    A field that is missing or holds REDACTED_CREDENTIAL_SENTINEL keeps the
    stored value, None or an empty string clears it, and any other string
    replaces it. Only secret_fields are returned.

    Args:
        existing: The stored secrets
        incoming: The submitted values, other keys are ignored
        secret_fields: The secret field names of the channel type

    Returns:
        The merged secrets, without empty values

    Raises:
        ValueError: When a submitted value is not a string or None
    """
    merged: dict[str, str] = {}

    for name in secret_fields:
        if name not in incoming or incoming[name] == REDACTED_CREDENTIAL_SENTINEL:
            if existing.get(name):
                merged[name] = existing[name]
            continue

        value = incoming[name]

        if value is None or value == "":
            continue

        if not isinstance(value, str):
            raise ValueError(f"Secret field {name} must be a string")

        merged[name] = value

    return merged
