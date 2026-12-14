"""FalconView notification channels, rules and delivery history.

Every route is a plain sync function, so FastAPI runs it on a worker thread
and the database and key file access never block the event loop. Secret
channel fields are stored Fernet encrypted and are only ever returned as
REDACTED_CREDENTIAL_SENTINEL. Every successful write publishes
config/fv_notify on the config bus, so the notification dispatcher reloads
channels and rules without a restart.
"""

import asyncio
import logging
import re
import threading
import time
import uuid
from collections.abc import Iterator, Mapping
from collections.abc import Set as AbstractSet
from contextlib import contextmanager
from dataclasses import dataclass, field
from enum import Enum
from typing import Annotated, Any, ClassVar, Literal
from urllib.parse import urlsplit
from weakref import WeakSet

import zmq
from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse
from peewee import Database
from playhouse.sqliteq import SqliteQueueDatabase
from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StrictInt,
    StrictStr,
    ValidationError,
    field_validator,
)

from frigate.api.auth import require_role
from frigate.api.defs.tags import Tags
from frigate.const import REDACTED_CREDENTIAL_SENTINEL
from frigate.models import FvNotifyChannel, FvNotifyDelivery, FvNotifyRule
from frigate.notifications.client import FalconNotifyClient
from frigate.notifications.engine import MuteTracker
from frigate.notifications.senders import (
    NotificationMessage,
    SendResult,
    send_channel_notification,
)
from frigate.notifications.ssrf import create_ssrf_session, get_blocked_ports
from frigate.util.secrets import (
    SecretKeyError,
    decrypt_secrets,
    encrypt_secrets,
    mask_secrets,
    merge_secrets,
)

logger = logging.getLogger(__name__)

router = APIRouter(tags=[Tags.falconview])

NOTIFY_UPDATE_TOPIC = "config/fv_notify"

NAME_MAX_LENGTH = 100
URL_MAX_LENGTH = 2048
TEXT_MAX_LENGTH = 255
SECRET_MAX_LENGTH = 4096
ID_MAX_LENGTH = 36
LIST_MAX_ITEMS = 500
HEADERS_MAX_ITEMS = 32
INT32_MAX = 2**31 - 1
ALL_DAYS = [0, 1, 2, 3, 4, 5, 6]

HISTORY_DEFAULT_LIMIT = 50
HISTORY_MAX_LIMIT = 200

# RFC 9110 token characters for header names
_HEADER_NAME_RE = re.compile(r"^[!#$%&'*+.^_`|~0-9A-Za-z-]+$")
_TIME_RE = re.compile(r"^(\d{2}):(\d{2})$")
_CONTROL_CHARS = ("\r", "\n", "\x00")


class FvNotifyChannelType(str, Enum):
    webhook = "webhook"
    feishu = "feishu"
    wecom = "wecom"
    telegram = "telegram"
    bark = "bark"
    email = "email"
    webpush = "webpush"


class FvNotifyDeliveryStatus(str, Enum):
    success = "success"
    queued = "queued"
    failed = "failed"
    skipped = "skipped"


# field validators, their messages never include the submitted value


def _stripped_non_empty(value: str) -> str:
    value = value.strip()

    if not value:
        raise ValueError("must not be empty")

    return value


def _no_control_chars(value: str) -> str:
    if any(char in value for char in _CONTROL_CHARS):
        raise ValueError("must not contain line breaks or NUL characters")

    return value


def _http_url(value: str) -> str:
    value = value.strip()

    try:
        parts = urlsplit(value)
    except ValueError:
        raise ValueError("must be a valid http:// or https:// URL") from None

    if parts.scheme.lower() not in ("http", "https") or not parts.netloc:
        raise ValueError("must start with http:// or https:// and include a host")

    return _no_control_chars(value)


def _email_address(value: str) -> str:
    if "@" not in value:
        raise ValueError("must be an email address")

    return _no_control_chars(value)


def _unique(values: list[Any]) -> list[Any]:
    return list(dict.fromkeys(values))


def _valid_headers(headers: dict[str, str]) -> dict[str, str]:
    for name, value in headers.items():
        if not _HEADER_NAME_RE.match(name):
            raise ValueError("header names must be HTTP tokens")

        _no_control_chars(value)

    # sorted, so both database engines return the same key order
    return dict(sorted(headers.items()))


def _time_of_day(value: str, allow_end_of_day: bool) -> str:
    match = _TIME_RE.match(value)

    if match is not None:
        hours, minutes = int(match.group(1)), int(match.group(2))

        if hours < 24 and minutes < 60:
            return value

        if allow_end_of_day and value == "24:00":
            return value

    if allow_end_of_day:
        raise ValueError("must be a time between 00:00 and 24:00 in HH:MM format")

    raise ValueError("must be a time between 00:00 and 23:59 in HH:MM format")


def _start_time(value: str) -> str:
    return _time_of_day(value, allow_end_of_day=False)


def _end_time(value: str) -> str:
    return _time_of_day(value, allow_end_of_day=True)


Name = Annotated[
    StrictStr,
    AfterValidator(_stripped_non_empty),
    Field(max_length=NAME_MAX_LENGTH),
]
Text = Annotated[
    StrictStr,
    Field(max_length=TEXT_MAX_LENGTH),
    AfterValidator(_stripped_non_empty),
    AfterValidator(_no_control_chars),
]
HttpUrlStr = Annotated[
    StrictStr, Field(max_length=URL_MAX_LENGTH), AfterValidator(_http_url)
]
SecretValue = Annotated[StrictStr, Field(min_length=1, max_length=SECRET_MAX_LENGTH)]
EmailAddress = Annotated[Text, AfterValidator(_email_address)]
Headers = Annotated[
    dict[StrictStr, Annotated[StrictStr, Field(max_length=SECRET_MAX_LENGTH)]],
    Field(max_length=HEADERS_MAX_ITEMS),
    AfterValidator(_valid_headers),
]
TextList = Annotated[
    list[Annotated[Text, Field(max_length=NAME_MAX_LENGTH)]],
    Field(max_length=LIST_MAX_ITEMS),
    AfterValidator(_unique),
]
IdList = Annotated[
    list[Annotated[Text, Field(max_length=ID_MAX_LENGTH)]],
    Field(max_length=LIST_MAX_ITEMS),
    AfterValidator(_unique),
]
Days = Annotated[
    list[Annotated[StrictInt, Field(ge=0, le=6)]],
    Field(min_length=1, max_length=LIST_MAX_ITEMS),
    AfterValidator(_unique),
]
StartTime = Annotated[StrictStr, AfterValidator(_start_time)]
EndTime = Annotated[StrictStr, AfterValidator(_end_time)]
Cooldown = Annotated[StrictInt, Field(ge=0, le=INT32_MAX)]
Severity = Literal["alert", "detection", "all"]
MediaMode = Literal["none", "snapshot"]
MuteMinutes = Annotated[StrictInt, Field(ge=1, le=10080)]
MuteCamera = Annotated[
    StrictStr,
    Field(max_length=NAME_MAX_LENGTH),
    AfterValidator(_stripped_non_empty),
    AfterValidator(_no_control_chars),
]


# channel type configs, validated after secrets are merged in


class ChannelConfig(BaseModel):
    """Full config of a channel type, secret fields included."""

    model_config = ConfigDict(extra="forbid")

    SECRET_FIELDS: ClassVar[tuple[str, ...]] = ()


class WebhookConfig(ChannelConfig):
    SECRET_FIELDS = ("secret", "auth_header")

    url: HttpUrlStr
    headers: Headers = Field(default_factory=dict)
    secret: SecretValue | None = None
    auth_header: SecretValue | None = None


class FeishuConfig(ChannelConfig):
    SECRET_FIELDS = ("url", "secret")

    url: HttpUrlStr
    secret: SecretValue | None = None


class WecomConfig(ChannelConfig):
    SECRET_FIELDS = ("url",)

    url: HttpUrlStr


class TelegramConfig(ChannelConfig):
    SECRET_FIELDS = ("bot_token",)

    bot_token: SecretValue
    chat_id: Text


class BarkConfig(ChannelConfig):
    SECRET_FIELDS = ("device_key",)

    server_url: HttpUrlStr = "https://api.day.app"
    device_key: SecretValue


class EmailConfig(ChannelConfig):
    SECRET_FIELDS = ("password",)

    smtp_host: Text
    smtp_port: Annotated[StrictInt, Field(ge=1, le=65535)] = 465
    use_tls: StrictBool = True
    username: Text
    from_addr: EmailAddress | None = None
    to_addrs: Annotated[
        list[EmailAddress], Field(min_length=1, max_length=LIST_MAX_ITEMS)
    ]
    password: SecretValue


class WebpushConfig(ChannelConfig):
    target_users: TextList = Field(default_factory=list)


CHANNEL_CONFIGS: dict[FvNotifyChannelType, type[ChannelConfig]] = {
    FvNotifyChannelType.webhook: WebhookConfig,
    FvNotifyChannelType.feishu: FeishuConfig,
    FvNotifyChannelType.wecom: WecomConfig,
    FvNotifyChannelType.telegram: TelegramConfig,
    FvNotifyChannelType.bark: BarkConfig,
    FvNotifyChannelType.email: EmailConfig,
    FvNotifyChannelType.webpush: WebpushConfig,
}


# request bodies


class _RejectNullFields(BaseModel):
    """Partial update body, a field that is sent must not be null."""

    model_config = ConfigDict(extra="forbid")

    # defaults are not validated, so this only sees values that were sent,
    # and an error only echoes the null instead of the whole body
    @field_validator("*")
    @classmethod
    def _reject_null(cls, value: Any) -> Any:
        if value is None:
            raise ValueError("must not be null")

        return value


class ChannelCreateBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: Name
    channel_type: FvNotifyChannelType
    enabled: StrictBool = True
    config: dict[str, Any] = Field(default_factory=dict)


class ChannelUpdateBody(_RejectNullFields):
    name: Name | None = None
    channel_type: FvNotifyChannelType | None = None
    enabled: StrictBool | None = None
    config: dict[str, Any] | None = None


class RuleBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: Name
    enabled: StrictBool = True
    cameras: TextList = Field(default_factory=list)
    zones: TextList = Field(default_factory=list)
    labels: TextList = Field(default_factory=list)
    severity: Severity = "alert"
    days: Days = Field(default_factory=lambda: list(ALL_DAYS))
    time_from: StartTime = "00:00"
    time_to: EndTime = "24:00"
    quiet_enabled: StrictBool = False
    quiet_from: StartTime = "23:00"
    quiet_to: StartTime = "06:30"
    profiles: TextList = Field(default_factory=list)
    channel_ids: IdList = Field(default_factory=list)
    cooldown_seconds: Cooldown = 60
    media_mode: MediaMode = "snapshot"


class RuleUpdateBody(_RejectNullFields):
    name: Name | None = None
    enabled: StrictBool | None = None
    cameras: TextList | None = None
    zones: TextList | None = None
    labels: TextList | None = None
    severity: Severity | None = None
    days: Days | None = None
    time_from: StartTime | None = None
    time_to: EndTime | None = None
    quiet_enabled: StrictBool | None = None
    quiet_from: StartTime | None = None
    quiet_to: StartTime | None = None
    profiles: TextList | None = None
    channel_ids: IdList | None = None
    cooldown_seconds: Cooldown | None = None
    media_mode: MediaMode | None = None


RULE_FIELDS: tuple[str, ...] = tuple(RuleBody.model_fields)


class MuteBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    camera: MuteCamera | None = None
    duration_minutes: MuteMinutes


# responses and helpers


def _error(status_code: int, message: str) -> JSONResponse:
    return JSONResponse(
        status_code=status_code, content={"success": False, "message": message}
    )


def _validation_error(err: ValidationError, prefix: tuple[str, ...]) -> JSONResponse:
    """Answer like FastAPI request validation, without echoing the input.

    The submitted values may hold secrets, so only the location, type and
    message of each error are returned.
    """
    detail = [
        {
            "type": item["type"],
            "loc": [*prefix, *item["loc"]],
            "msg": item["msg"],
        }
        for item in err.errors(
            include_url=False, include_context=False, include_input=False
        )
    ]
    return JSONResponse(status_code=422, content={"detail": detail})


def _secret_field_error(name: str) -> JSONResponse:
    return JSONResponse(
        status_code=422,
        content={
            "detail": [
                {
                    "type": "string_type",
                    "loc": ["body", "config", name],
                    "msg": "Secret fields must be strings",
                }
            ]
        },
    )


def _publish_update(request: Request) -> None:
    """Tell the notification dispatcher to reload channels and rules."""
    client = _get_notify_client(request)
    if client is not None:
        client.request_reload()

    publisher = getattr(
        getattr(request.app, "config_publisher", None), "publisher", None
    )

    if publisher is None:
        return

    try:
        publisher.publish(NOTIFY_UPDATE_TOPIC, None)
    except zmq.ZMQError:
        # the change is saved, the dispatcher picks it up on its next reload
        logger.warning("Unable to publish the notification config update")


def _get_notify_client(request: Request) -> FalconNotifyClient | None:
    dispatcher = getattr(request.app, "dispatcher", None)
    client = getattr(dispatcher, "falcon_notify_client", None)
    if isinstance(getattr(client, "mute_tracker", None), MuteTracker):
        return client
    direct = getattr(request.app, "falcon_notify_client", None)
    if isinstance(getattr(direct, "mute_tracker", None), MuteTracker):
        return direct
    return None


def _get_mute_tracker(request: Request) -> MuteTracker:
    client = _get_notify_client(request)
    if client is not None:
        return client.mute_tracker
    tracker = getattr(request.app, "_fv_notify_mute_tracker", None)
    if not isinstance(tracker, MuteTracker):
        tracker = MuteTracker()
        request.app._fv_notify_mute_tracker = tracker
    return tracker


@dataclass(slots=True, weakref_slot=True, eq=False)
class _NotifyInflightGuard:
    """Prevents duplicate concurrent channel test or delivery retry runs."""

    lock: threading.Lock = field(default_factory=threading.Lock)
    active: set[tuple[str, str]] = field(default_factory=set)

    def acquire(self, kind: str, target_id: str) -> bool:
        key = (kind, target_id)
        with self.lock:
            if key in self.active:
                return False
            self.active.add(key)
            return True

    def release(self, kind: str, target_id: str) -> None:
        with self.lock:
            self.active.discard((kind, target_id))

    def clear(self) -> None:
        with self.lock:
            self.active.clear()


_MODULE_INFLIGHT_GUARD = _NotifyInflightGuard()
_ACTIVE_INFLIGHT_GUARDS: WeakSet[_NotifyInflightGuard] = WeakSet()


def _get_inflight_guard(request: Request) -> _NotifyInflightGuard:
    app = getattr(request, "app", None)
    if app is None:
        return _MODULE_INFLIGHT_GUARD
    guard = getattr(app, "_fv_notify_inflight_guard", None)
    if not isinstance(guard, _NotifyInflightGuard):
        guard = _NotifyInflightGuard()
        setattr(app, "_fv_notify_inflight_guard", guard)
        _ACTIVE_INFLIGHT_GUARDS.add(guard)
    return guard


def reset_notify_inflight_state(app: Any | None = None) -> None:
    """Clear in-flight test/retry locks (for tests)."""
    if app is not None:
        guard = getattr(app, "_fv_notify_inflight_guard", None)
        if isinstance(guard, _NotifyInflightGuard):
            guard.clear()
        return
    _MODULE_INFLIGHT_GUARD.clear()
    for guard in list(_ACTIVE_INFLIGHT_GUARDS):
        guard.clear()


def _busy_response(message: str) -> JSONResponse:
    return JSONResponse(
        status_code=429,
        content={"success": False, "message": message},
        headers={"Retry-After": "1"},
    )


async def _execute_immediate_send(
    *,
    channel_type: str,
    config: Mapping[str, Any],
    secrets: Mapping[str, str],
    message: NotificationMessage,
    blocked_ports: AbstractSet[int],
    web_push_client: Any | None,
) -> SendResult:
    async with create_ssrf_session(
        blocked_ports=blocked_ports,
        force_close=True,
    ) as session:
        return await send_channel_notification(
            session=session,
            channel_type=channel_type,
            config=config,
            secrets=secrets,
            message=message,
            blocked_ports=blocked_ports,
            web_push_client=web_push_client,
        )


def _send_immediate(
    request: Request,
    *,
    channel_type: str,
    config: Mapping[str, Any],
    secrets: Mapping[str, str],
    message: NotificationMessage,
) -> SendResult:
    dispatcher = getattr(request.app, "dispatcher", None)
    web_push_client = getattr(dispatcher, "web_push_client", None)
    blocked_ports = get_blocked_ports(getattr(request.app, "frigate_config", None))
    return asyncio.run(
        _execute_immediate_send(
            channel_type=channel_type,
            config=config,
            secrets=secrets,
            message=message,
            blocked_ports=blocked_ports,
            web_push_client=web_push_client,
        )
    )


def _load_runtime_channel(
    channel: FvNotifyChannel,
) -> tuple[dict[str, Any], dict[str, str]] | JSONResponse:
    model = _config_model(channel.channel_type)
    if model is None:
        return _error(400, "The channel type of this notification channel is unknown")

    try:
        stored_secrets = decrypt_secrets(channel.secrets_encrypted)
    except SecretKeyError:
        logger.warning(
            "Unable to decrypt the secrets of notification channel %s", channel.id
        )
        return _error(
            409,
            "The saved secrets of this channel can't be decrypted, "
            "submit every secret field again",
        )

    stored_config = channel.config if isinstance(channel.config, dict) else {}
    try:
        validated = model.model_validate(
            {**stored_config, **stored_secrets}
        ).model_dump()
    except ValidationError:
        return _error(
            400, "The stored configuration of this notification channel is invalid"
        )

    runtime_config = {
        name: value
        for name, value in validated.items()
        if name not in model.SECRET_FIELDS
    }
    runtime_secrets = {
        name: str(validated[name])
        for name in model.SECRET_FIELDS
        if isinstance(validated.get(name), str) and validated.get(name)
    }
    return runtime_config, runtime_secrets


@contextmanager
def _write_transaction(database: Database) -> Iterator[None]:
    """Group writes in a transaction where the database supports one.

    The SQLite queue database runs every write on its single writer thread
    and has no transactions, so there the writes are only ordered.
    """
    if isinstance(database, SqliteQueueDatabase):
        yield
        return

    with database.atomic():
        yield


def _channel_type(value: str) -> FvNotifyChannelType | None:
    try:
        return FvNotifyChannelType(value)
    except ValueError:
        return None


def _config_model(channel_type: str) -> type[ChannelConfig] | None:
    parsed = _channel_type(channel_type)
    return CHANNEL_CONFIGS[parsed] if parsed is not None else None


def _ordered_config(
    model: type[ChannelConfig] | None, stored: Mapping[str, Any]
) -> dict[str, Any]:
    """Return the stored config in model field order.

    JSONB does not keep key order, so ordering by the model keeps the SQLite
    and PostgreSQL responses identical.
    """
    if model is None:
        return dict(sorted(stored.items()))

    config: dict[str, Any] = {}

    for name, model_field in model.model_fields.items():
        if name in model.SECRET_FIELDS:
            continue

        value = (
            stored[name]
            if name in stored
            else model_field.get_default(call_default_factory=True)
        )

        if isinstance(value, dict):
            value = dict(sorted(value.items()))

        config[name] = value

    return config


def _serialize_channel(channel: FvNotifyChannel) -> dict[str, Any]:
    model = _config_model(channel.channel_type)
    secret_fields = model.SECRET_FIELDS if model is not None else ()
    stored_config = channel.config if isinstance(channel.config, dict) else {}
    config = _ordered_config(model, stored_config)

    try:
        masked = mask_secrets(decrypt_secrets(channel.secrets_encrypted), secret_fields)
    except SecretKeyError:
        logger.warning(
            "Unable to decrypt the secrets of notification channel %s", channel.id
        )
        # something is stored, it just can't be read with the current key
        masked = dict.fromkeys(secret_fields, REDACTED_CREDENTIAL_SENTINEL)

    for name in secret_fields:
        config[name] = masked.get(name)

    return {
        "id": channel.id,
        "name": channel.name,
        "channel_type": channel.channel_type,
        "enabled": bool(channel.enabled),
        "config": config,
        "has_secrets": bool(channel.secrets_encrypted),
        "created_at": channel.created_at,
        "updated_at": channel.updated_at,
    }


def _normalize_legacy_media_mode(value: Any) -> Any:
    """Normalize removed legacy media_mode values for stored rules."""
    return "snapshot" if value == "clip" else value


def _serialize_rule(rule: FvNotifyRule) -> dict[str, Any]:
    return {
        "id": rule.id,
        "name": rule.name,
        "enabled": bool(rule.enabled),
        "cameras": rule.cameras,
        "zones": rule.zones,
        "labels": rule.labels,
        "severity": rule.severity,
        "days": rule.days,
        "time_from": rule.time_from,
        "time_to": rule.time_to,
        "quiet_enabled": bool(rule.quiet_enabled),
        "quiet_from": rule.quiet_from,
        "quiet_to": rule.quiet_to,
        "profiles": rule.profiles,
        "channel_ids": rule.channel_ids,
        "cooldown_seconds": rule.cooldown_seconds,
        "media_mode": _normalize_legacy_media_mode(rule.media_mode),
        "created_at": rule.created_at,
        "updated_at": rule.updated_at,
    }


def _serialize_delivery(delivery: FvNotifyDelivery) -> dict[str, Any]:
    return {
        "id": delivery.id,
        "channel_id": delivery.channel_id,
        "channel_name": delivery.channel_name,
        "rule_id": delivery.rule_id,
        "rule_name": delivery.rule_name,
        "event_id": delivery.event_id,
        "camera": delivery.camera,
        "summary": delivery.summary,
        "status": delivery.status,
        "http_status": delivery.http_status,
        "duration_ms": delivery.duration_ms,
        "error_message": delivery.error_message,
        "is_test": bool(delivery.is_test),
        "created_at": delivery.created_at,
    }


def _build_channel_config(
    model: type[ChannelConfig],
    stored_config: Mapping[str, Any],
    stored_secrets: dict[str, str],
    incoming: Mapping[str, Any],
) -> tuple[dict[str, Any], dict[str, str]]:
    """Merge submitted config into the stored one and validate the result.

    Settings that are not secret are merged key by key, a null value resets
    the setting to its default. Secrets follow merge_secrets.

    Returns:
        The settings stored in the config column, and the secrets to encrypt

    Raises:
        ValidationError: When the merged config is not valid for the type
        ValueError: When a secret value is not a string
    """
    secrets = merge_secrets(stored_secrets, incoming, model.SECRET_FIELDS)
    settings = {
        name: value
        for name, value in stored_config.items()
        if name not in model.SECRET_FIELDS
    }

    for name, value in incoming.items():
        if name in model.SECRET_FIELDS:
            continue

        if value is None:
            settings.pop(name, None)
        else:
            settings[name] = value

    validated = model.model_validate({**settings, **secrets}).model_dump()
    config = {
        name: value
        for name, value in validated.items()
        if name not in model.SECRET_FIELDS
    }
    return config, {name: validated[name] for name in secrets}


def _first_bad_secret(
    model: type[ChannelConfig], incoming: Mapping[str, Any]
) -> str | None:
    for name in model.SECRET_FIELDS:
        value = incoming.get(name)

        if value is not None and not isinstance(value, str):
            return name

    return None


def _missing_channel_ids(channel_ids: list[str]) -> list[str]:
    if not channel_ids:
        return []

    existing = {
        row.id
        for row in FvNotifyChannel.select(FvNotifyChannel.id).where(
            FvNotifyChannel.id.in_(channel_ids)
        )
    }
    return [channel_id for channel_id in channel_ids if channel_id not in existing]


def _unknown_channels_error(missing: list[str]) -> JSONResponse:
    return _error(400, f"Unknown notification channels: {', '.join(missing)}")


def _encrypt_or_error(secrets: dict[str, str]) -> str | JSONResponse:
    try:
        return encrypt_secrets(secrets)
    except SecretKeyError as err:
        # the message names the key source only, never key material
        logger.error("Unable to encrypt notification channel secrets: %s", err)
        return _error(
            500,
            "Unable to encrypt the channel secrets, check the FalconView secret key",
        )


CHANNEL_NOT_FOUND = "Notification channel not found"
RULE_NOT_FOUND = "Notification rule not found"
DELIVERY_NOT_FOUND = "Notification delivery not found"


# channels


@router.get(
    "/falconview/notifications/channels",
    dependencies=[Depends(require_role(["admin"]))],
    summary="List notification channels",
    description="Every notification channel, oldest first. Secret fields "
    "that are set are returned as the saved credential sentinel, unset ones "
    "as null.",
)
def list_channels() -> JSONResponse:
    """Return every notification channel with masked secrets."""
    channels = FvNotifyChannel.select().order_by(
        FvNotifyChannel.created_at.asc(), FvNotifyChannel.id.asc()
    )
    return JSONResponse(content=[_serialize_channel(c) for c in channels])


@router.post(
    "/falconview/notifications/channels",
    status_code=201,
    dependencies=[Depends(require_role(["admin"]))],
    summary="Create a notification channel",
    description="Validates the config of the channel type, encrypts the "
    "secret fields and stores the channel. Unknown config fields are "
    "rejected.",
)
def create_channel(request: Request, body: ChannelCreateBody) -> JSONResponse:
    """Create a notification channel."""
    model = CHANNEL_CONFIGS[body.channel_type]
    bad_secret = _first_bad_secret(model, body.config)

    if bad_secret is not None:
        return _secret_field_error(bad_secret)

    try:
        config, secrets = _build_channel_config(model, {}, {}, body.config)
    except ValidationError as err:
        return _validation_error(err, ("body", "config"))

    encrypted = _encrypt_or_error(secrets)

    if isinstance(encrypted, JSONResponse):
        return encrypted

    now = time.time()
    channel = FvNotifyChannel.create(
        id=str(uuid.uuid4()),
        name=body.name,
        channel_type=body.channel_type.value,
        enabled=body.enabled,
        config=config,
        secrets_encrypted=encrypted,
        created_at=now,
        updated_at=now,
    )
    _publish_update(request)
    logger.info("Created notification channel %s", channel.id)
    return JSONResponse(status_code=201, content=_serialize_channel(channel))


@router.get(
    "/falconview/notifications/channels/{channel_id}",
    dependencies=[Depends(require_role(["admin"]))],
    summary="Get a notification channel",
    description="One notification channel with masked secrets.",
)
def get_channel(channel_id: str) -> JSONResponse:
    """Return one notification channel."""
    channel = FvNotifyChannel.get_or_none(FvNotifyChannel.id == channel_id)

    if channel is None:
        return _error(404, CHANNEL_NOT_FOUND)

    return JSONResponse(content=_serialize_channel(channel))


@router.put(
    "/falconview/notifications/channels/{channel_id}",
    dependencies=[Depends(require_role(["admin"]))],
    summary="Update a notification channel",
    description="Updates the name, enabled state or config. Config fields "
    "that are left out keep their value, a secret field sent as the saved "
    "credential sentinel is kept, and null or an empty string clears it. The "
    "channel type can't change.",
)
def update_channel(
    request: Request, channel_id: str, body: ChannelUpdateBody
) -> JSONResponse:
    """Update a notification channel."""
    channel = FvNotifyChannel.get_or_none(FvNotifyChannel.id == channel_id)

    if channel is None:
        return _error(404, CHANNEL_NOT_FOUND)

    if (
        body.channel_type is not None
        and body.channel_type.value != channel.channel_type
    ):
        return _error(400, "The channel type of a notification channel can't change")

    model = _config_model(channel.channel_type)
    changes: dict[Any, Any] = {}

    if body.name is not None:
        changes[FvNotifyChannel.name] = body.name

    if body.enabled is not None:
        changes[FvNotifyChannel.enabled] = body.enabled

    if body.config is not None:
        if model is None:
            return _error(
                400, "The channel type of this notification channel is unknown"
            )

        bad_secret = _first_bad_secret(model, body.config)

        if bad_secret is not None:
            return _secret_field_error(bad_secret)

        try:
            stored_secrets = decrypt_secrets(channel.secrets_encrypted)
        except SecretKeyError:
            logger.warning(
                "Unable to decrypt the secrets of notification channel %s", channel.id
            )
            resubmitted = all(
                body.config.get(name) not in (None, REDACTED_CREDENTIAL_SENTINEL)
                for name in model.SECRET_FIELDS
            )

            if not resubmitted:
                return _error(
                    409,
                    "The saved secrets of this channel can't be decrypted, "
                    "submit every secret field again",
                )

            stored_secrets = {}

        stored_config = channel.config if isinstance(channel.config, dict) else {}

        try:
            config, secrets = _build_channel_config(
                model, stored_config, stored_secrets, body.config
            )
        except ValidationError as err:
            return _validation_error(err, ("body", "config"))

        encrypted = _encrypt_or_error(secrets)

        if isinstance(encrypted, JSONResponse):
            return encrypted

        changes[FvNotifyChannel.config] = config
        changes[FvNotifyChannel.secrets_encrypted] = encrypted

    if changes:
        changes[FvNotifyChannel.updated_at] = time.time()
        FvNotifyChannel.update(changes).where(
            FvNotifyChannel.id == channel_id
        ).execute()
        _publish_update(request)

    updated = FvNotifyChannel.get_or_none(FvNotifyChannel.id == channel_id)

    if updated is None:
        return _error(404, CHANNEL_NOT_FOUND)

    return JSONResponse(content=_serialize_channel(updated))


@router.delete(
    "/falconview/notifications/channels/{channel_id}",
    dependencies=[Depends(require_role(["admin"]))],
    summary="Delete a notification channel",
    description="Deletes the channel and removes it from every rule that "
    "fans out to it. updated_rules is the number of rules changed.",
)
def delete_channel(request: Request, channel_id: str) -> JSONResponse:
    """Delete a notification channel and drop it from the rules."""
    if FvNotifyChannel.get_or_none(FvNotifyChannel.id == channel_id) is None:
        return _error(404, CHANNEL_NOT_FOUND)

    updated_rules = 0
    now = time.time()

    # rules are updated first, so no rule is left pointing at a deleted
    # channel when the writes can't be grouped in a transaction
    with _write_transaction(FvNotifyChannel._meta.database):
        for rule in FvNotifyRule.select(FvNotifyRule.id, FvNotifyRule.channel_ids):
            channel_ids = rule.channel_ids if isinstance(rule.channel_ids, list) else []

            if channel_id not in channel_ids:
                continue

            FvNotifyRule.update(
                {
                    FvNotifyRule.channel_ids: [
                        c for c in channel_ids if c != channel_id
                    ],
                    FvNotifyRule.updated_at: now,
                }
            ).where(FvNotifyRule.id == rule.id).execute()
            updated_rules += 1

        FvNotifyChannel.delete().where(FvNotifyChannel.id == channel_id).execute()

    _publish_update(request)
    logger.info(
        "Deleted notification channel %s, updated %d rules", channel_id, updated_rules
    )
    return JSONResponse(
        content={"success": True, "id": channel_id, "updated_rules": updated_rules}
    )


# rules


@router.get(
    "/falconview/notifications/rules",
    dependencies=[Depends(require_role(["admin"]))],
    summary="List notification rules",
    description="Every notification rule, oldest first.",
)
def list_rules() -> JSONResponse:
    """Return every notification rule."""
    rules = FvNotifyRule.select().order_by(
        FvNotifyRule.created_at.asc(), FvNotifyRule.id.asc()
    )
    return JSONResponse(content=[_serialize_rule(r) for r in rules])


@router.post(
    "/falconview/notifications/rules",
    status_code=201,
    dependencies=[Depends(require_role(["admin"]))],
    summary="Create a notification rule",
    description="Empty cameras, zones, labels and profiles lists match "
    "everything. Every channel id must belong to an existing channel.",
)
def create_rule(request: Request, body: RuleBody) -> JSONResponse:
    """Create a notification rule."""
    missing = _missing_channel_ids(body.channel_ids)

    if missing:
        return _unknown_channels_error(missing)

    now = time.time()
    rule = FvNotifyRule.create(
        id=str(uuid.uuid4()), created_at=now, updated_at=now, **body.model_dump()
    )
    _publish_update(request)
    logger.info("Created notification rule %s", rule.id)
    return JSONResponse(status_code=201, content=_serialize_rule(rule))


@router.get(
    "/falconview/notifications/rules/{rule_id}",
    dependencies=[Depends(require_role(["admin"]))],
    summary="Get a notification rule",
    description="One notification rule.",
)
def get_rule(rule_id: str) -> JSONResponse:
    """Return one notification rule."""
    rule = FvNotifyRule.get_or_none(FvNotifyRule.id == rule_id)

    if rule is None:
        return _error(404, RULE_NOT_FOUND)

    return JSONResponse(content=_serialize_rule(rule))


@router.put(
    "/falconview/notifications/rules/{rule_id}",
    dependencies=[Depends(require_role(["admin"]))],
    summary="Update a notification rule",
    description="Fields that are left out keep their value.",
)
def update_rule(request: Request, rule_id: str, body: RuleUpdateBody) -> JSONResponse:
    """Update a notification rule."""
    rule = FvNotifyRule.get_or_none(FvNotifyRule.id == rule_id)

    if rule is None:
        return _error(404, RULE_NOT_FOUND)

    current = {name: getattr(rule, name) for name in RULE_FIELDS}
    legacy_clip = current.get("media_mode") == "clip"
    if legacy_clip:
        current["media_mode"] = "snapshot"

    try:
        merged = RuleBody.model_validate(
            {**current, **body.model_dump(exclude_unset=True)}
        )
    except ValidationError as err:
        # a stored rule written outside this API may not validate any more
        return _validation_error(err, ("body",))

    if "channel_ids" in body.model_fields_set:
        missing = _missing_channel_ids(merged.channel_ids)

        if missing:
            return _unknown_channels_error(missing)

    changes = merged.model_dump(include=body.model_fields_set)
    if legacy_clip and "media_mode" not in changes:
        changes["media_mode"] = merged.media_mode

    if changes:
        FvNotifyRule.update(updated_at=time.time(), **changes).where(
            FvNotifyRule.id == rule_id
        ).execute()
        _publish_update(request)

    updated = FvNotifyRule.get_or_none(FvNotifyRule.id == rule_id)

    if updated is None:
        return _error(404, RULE_NOT_FOUND)

    return JSONResponse(content=_serialize_rule(updated))


@router.delete(
    "/falconview/notifications/rules/{rule_id}",
    dependencies=[Depends(require_role(["admin"]))],
    summary="Delete a notification rule",
    description="Deletes the rule, the delivery history keeps its name.",
)
def delete_rule(request: Request, rule_id: str) -> JSONResponse:
    """Delete a notification rule."""
    deleted = FvNotifyRule.delete().where(FvNotifyRule.id == rule_id).execute()

    if not deleted:
        return _error(404, RULE_NOT_FOUND)

    _publish_update(request)
    logger.info("Deleted notification rule %s", rule_id)
    return JSONResponse(content={"success": True, "id": rule_id})


# history


@router.get(
    "/falconview/notifications/history",
    dependencies=[Depends(require_role(["admin"]))],
    summary="Notification delivery history",
    description="Delivery attempts, newest first, optionally filtered by "
    "channel, rule or status. total counts every matching attempt.",
)
def list_history(
    channel_id: str | None = Query(None, max_length=ID_MAX_LENGTH),
    rule_id: str | None = Query(None, max_length=ID_MAX_LENGTH),
    status: FvNotifyDeliveryStatus | None = Query(None),
    limit: int = Query(HISTORY_DEFAULT_LIMIT, ge=1, le=HISTORY_MAX_LIMIT),
    offset: int = Query(0, ge=0),
) -> JSONResponse:
    """Return a page of the notification delivery history."""
    query = FvNotifyDelivery.select()

    if channel_id is not None:
        query = query.where(FvNotifyDelivery.channel_id == channel_id)

    if rule_id is not None:
        query = query.where(FvNotifyDelivery.rule_id == rule_id)

    if status is not None:
        query = query.where(FvNotifyDelivery.status == status.value)

    total = query.count()
    page = (
        query.order_by(FvNotifyDelivery.created_at.desc(), FvNotifyDelivery.id.desc())
        .limit(limit)
        .offset(offset)
    )
    return JSONResponse(
        content={
            "items": [_serialize_delivery(d) for d in page],
            "total": total,
            "limit": limit,
            "offset": offset,
        }
    )


@router.post(
    "/falconview/notifications/channels/{channel_id}/test",
    dependencies=[Depends(require_role(["admin"]))],
    summary="Send a test notification",
    description="Immediately sends a test message through the channel sender "
    "with SSRF protection enforced, records a test delivery row, and returns "
    "the attempt result.",
)
def test_channel(request: Request, channel_id: str) -> JSONResponse:
    """Send an immediate test notification through a channel."""
    channel = FvNotifyChannel.get_or_none(FvNotifyChannel.id == channel_id)

    if channel is None:
        return _error(404, CHANNEL_NOT_FOUND)

    loaded = _load_runtime_channel(channel)
    if isinstance(loaded, JSONResponse):
        return loaded

    guard = _get_inflight_guard(request)
    if not guard.acquire("test", channel_id):
        return _busy_response("A test notification for this channel is already running")

    try:
        runtime_config, runtime_secrets = loaded
        now = time.time()
        message = NotificationMessage(
            title="FalconView Test Notification",
            summary=f"Test notification for {channel.name}",
            severity="info",
            source_type="test",
            timestamp=now,
            direct_url="/",
            is_test=True,
        )
        result = _send_immediate(
            request,
            channel_type=channel.channel_type,
            config=runtime_config,
            secrets=runtime_secrets,
            message=message,
        )

        delivery_id = str(uuid.uuid4())
        FvNotifyDelivery.create(
            id=delivery_id,
            channel_id=channel.id,
            channel_name=channel.name,
            rule_id=None,
            rule_name="",
            event_id=None,
            camera=None,
            summary=message.summary,
            status=result.status,
            http_status=result.http_status,
            duration_ms=result.duration_ms,
            error_message=result.error_message,
            is_test=True,
            created_at=time.time(),
        )
    finally:
        guard.release("test", channel_id)

    return JSONResponse(
        content={
            "success": result.success,
            "delivery_id": delivery_id,
            "status": result.status,
            "http_status": result.http_status,
            "duration_ms": result.duration_ms,
            "error_message": result.error_message,
        }
    )


@router.post(
    "/falconview/notifications/history/{delivery_id}/retry",
    dependencies=[Depends(require_role(["admin"]))],
    summary="Retry a failed notification delivery",
    description="Retries a failed delivery against its channel, records a new "
    "delivery row, and returns the attempt result.",
)
def retry_delivery(request: Request, delivery_id: str) -> JSONResponse:
    """Retry a failed notification delivery."""
    delivery = FvNotifyDelivery.get_or_none(FvNotifyDelivery.id == delivery_id)

    if delivery is None:
        return _error(404, DELIVERY_NOT_FOUND)

    if delivery.status != FvNotifyDeliveryStatus.failed.value:
        return _error(400, "Only failed notification deliveries can be retried")

    channel = FvNotifyChannel.get_or_none(FvNotifyChannel.id == delivery.channel_id)

    if channel is None:
        return _error(404, CHANNEL_NOT_FOUND)

    loaded = _load_runtime_channel(channel)
    if isinstance(loaded, JSONResponse):
        return loaded

    guard = _get_inflight_guard(request)
    if not guard.acquire("retry", delivery_id):
        return _busy_response(
            "A retry for this notification delivery is already running"
        )

    try:
        runtime_config, runtime_secrets = loaded
        is_test = bool(delivery.is_test)
        summary = delivery.summary or f"Retry notification for {channel.name}"
        if is_test:
            title = "FalconView Test Notification"
        elif delivery.camera:
            title = f"FalconView Alert ({delivery.camera})"
        else:
            title = "FalconView Notification"

        now = time.time()
        message = NotificationMessage(
            title=title,
            summary=summary,
            camera=delivery.camera,
            camera_name=delivery.camera,
            event_id=delivery.event_id,
            severity="info" if is_test else "alert",
            source_type="test" if is_test else "retry",
            timestamp=now,
            direct_url=f"/review?id={delivery.event_id}" if delivery.event_id else "/",
            is_test=is_test,
        )
        result = _send_immediate(
            request,
            channel_type=channel.channel_type,
            config=runtime_config,
            secrets=runtime_secrets,
            message=message,
        )

        new_delivery_id = str(uuid.uuid4())
        FvNotifyDelivery.create(
            id=new_delivery_id,
            channel_id=channel.id,
            channel_name=channel.name,
            rule_id=delivery.rule_id,
            rule_name=delivery.rule_name,
            event_id=delivery.event_id,
            camera=delivery.camera,
            summary=delivery.summary,
            status=result.status,
            http_status=result.http_status,
            duration_ms=result.duration_ms,
            error_message=result.error_message,
            is_test=is_test,
            created_at=time.time(),
        )
    finally:
        guard.release("retry", delivery_id)

    return JSONResponse(
        content={
            "success": result.success,
            "delivery_id": new_delivery_id,
            "status": result.status,
            "http_status": result.http_status,
            "duration_ms": result.duration_ms,
            "error_message": result.error_message,
        }
    )


# quick mute


@router.get(
    "/falconview/notifications/mute",
    dependencies=[Depends(require_role(["admin"]))],
    summary="List active notification mutes",
    description="Returns the active global mute and per-camera quick mutes.",
)
def get_mutes(request: Request) -> JSONResponse:
    """Return active global and per-camera notification mutes."""
    tracker = _get_mute_tracker(request)
    return JSONResponse(content=tracker.snapshot(now=time.time()))


@router.post(
    "/falconview/notifications/mute",
    dependencies=[Depends(require_role(["admin"]))],
    summary="Mute notifications temporarily",
    description="Mutes all cameras (when camera is omitted or null) or a single "
    "camera for duration_minutes (1 to 10080) in memory without restart.",
)
def create_mute(request: Request, body: MuteBody) -> JSONResponse:
    """Activate a temporary global or per-camera notification mute."""
    tracker = _get_mute_tracker(request)
    now = time.time()
    muted_until = tracker.mute(
        camera=body.camera,
        duration_minutes=body.duration_minutes,
        now=now,
    )
    snapshot = tracker.snapshot(now=now)
    return JSONResponse(
        content={
            "success": True,
            "camera": body.camera,
            "duration_minutes": body.duration_minutes,
            "muted_until": muted_until,
            **snapshot,
        }
    )


@router.delete(
    "/falconview/notifications/mute",
    dependencies=[Depends(require_role(["admin"]))],
    summary="Clear notification mutes",
    description="Clears the quick mute for one camera when camera is provided, "
    "or clears all active mutes when omitted.",
)
def delete_mute(
    request: Request,
    camera: str | None = Query(None, min_length=1, max_length=NAME_MAX_LENGTH),
) -> JSONResponse:
    """Clear one camera's mute or all active notification mutes."""
    target_camera: str | None = None
    if camera is not None:
        target_camera = camera.strip()
        if not target_camera or any(ch in target_camera for ch in _CONTROL_CHARS):
            return JSONResponse(
                status_code=422,
                content={
                    "detail": [
                        {
                            "type": "value_error",
                            "loc": ["query", "camera"],
                            "msg": "must be a non-empty camera name",
                        }
                    ]
                },
            )

    tracker = _get_mute_tracker(request)
    now = time.time()
    cleared = tracker.unmute(camera=target_camera, now=now)
    snapshot = tracker.snapshot(now=now)
    return JSONResponse(
        content={
            "success": True,
            "camera": target_camera,
            "cleared": cleared,
            **snapshot,
        }
    )
