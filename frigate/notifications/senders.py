"""Multi-channel notification senders with SSRF enforcement and redaction."""

import asyncio
import base64
import datetime
import email.utils
import hashlib
import hmac
import html
import json
import logging
import smtplib
import socket
import ssl
import time
from collections.abc import Iterable, Mapping
from collections.abc import Set as AbstractSet
from dataclasses import dataclass, field
from email.message import EmailMessage
from typing import Any

import aiohttp

from .ssrf import (
    DEFAULT_BLOCKED_INTERNAL_PORTS,
    DEFAULT_TOTAL_TIMEOUT,
    MAX_RESPONSE_BYTES,
    SSRFError,
    read_capped_body,
    resolve_and_validate_host,
    sanitize_error_message,
    validate_url,
)

logger = logging.getLogger(__name__)

_HEADER_STRIP_CHARS = ("\r", "\n", "\x00")
_FORBIDDEN_CUSTOM_HEADERS = frozenset({"host", "content-length", "transfer-encoding"})


@dataclass(frozen=True, slots=True)
class NotificationMessage:
    """Normalized notification payload dispatched to channel senders."""

    title: str
    summary: str
    camera: str | None = None
    camera_name: str | None = None
    event_id: str | None = None
    review_id: str | None = None
    severity: str = "alert"
    source_type: str = "review"
    review_stage: str = ""
    labels: tuple[str, ...] = ()
    zones: tuple[str, ...] = ()
    timestamp: float = 0.0
    direct_url: str = ""
    image_path: str = ""
    media_mode: str = "snapshot"
    is_test: bool = False
    raw_payload: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class SendResult:
    """Outcome of a single outbound delivery attempt."""

    success: bool
    status: str
    http_status: int | None = None
    duration_ms: int = 0
    error_message: str | None = None
    retryable: bool = False


def _elapsed_ms(start_ns: int) -> int:
    return max(0, int((time.monotonic_ns() - start_ns) / 1_000_000))


def _sanitize_header_value(value: str) -> str:
    cleaned = value
    for ch in _HEADER_STRIP_CHARS:
        cleaned = cleaned.replace(ch, " ")
    return cleaned.strip()


def _format_detail_lines(message: NotificationMessage) -> str:
    lines: list[str] = []
    if message.summary and message.summary != message.title:
        lines.append(message.summary)
    if message.camera_name or message.camera:
        lines.append(f"Camera: {message.camera_name or message.camera}")
    if message.labels:
        lines.append(f"Labels: {', '.join(message.labels)}")
    if message.zones:
        lines.append(f"Zones: {', '.join(message.zones)}")
    if message.severity and not message.is_test:
        lines.append(f"Severity: {message.severity}")
    if message.timestamp > 0:
        dt = datetime.datetime.fromtimestamp(message.timestamp, tz=datetime.UTC)
        lines.append(f"Time (UTC): {dt.strftime('%Y-%m-%d %H:%M:%S')}")
    if not lines:
        return message.summary or message.title
    return "\n".join(lines)


def _decode_json_body(raw_body: bytes) -> dict[str, Any] | None:
    if not raw_body:
        return None
    try:
        parsed = json.loads(raw_body.decode("utf-8", errors="replace"))
    except ValueError:
        return None
    return parsed if isinstance(parsed, dict) else None


async def _post_json(
    session: aiohttp.ClientSession,
    url: str,
    body_bytes: bytes,
    *,
    headers: Mapping[str, str] | None = None,
    blocked_ports: AbstractSet[int] = DEFAULT_BLOCKED_INTERNAL_PORTS,
    secrets: Iterable[str] = (),
    body_validator: Any | None = None,
) -> SendResult:
    start_ns = time.monotonic_ns()
    secret_tuple = tuple(s for s in secrets if s)

    try:
        validate_url(url, blocked_ports=blocked_ports)
    except SSRFError as err:
        return SendResult(
            success=False,
            status="failed",
            http_status=None,
            duration_ms=_elapsed_ms(start_ns),
            error_message=sanitize_error_message(err, secret_tuple),
            retryable=False,
        )

    req_headers: dict[str, str] = {"Content-Type": "application/json"}
    header_keys: dict[str, str] = {"content-type": "Content-Type"}
    if headers:
        for k, v in headers.items():
            sanitized_key = _sanitize_header_value(str(k))
            lower_key = sanitized_key.lower()
            if not sanitized_key or lower_key in _FORBIDDEN_CUSTOM_HEADERS:
                continue
            existing_key = header_keys.get(lower_key)
            if existing_key is not None and existing_key != sanitized_key:
                req_headers.pop(existing_key, None)
            header_keys[lower_key] = sanitized_key
            req_headers[sanitized_key] = _sanitize_header_value(str(v))

    try:
        async with session.post(
            url,
            data=body_bytes,
            headers=req_headers,
            allow_redirects=False,
        ) as resp:
            raw_body, _truncated = await read_capped_body(resp, MAX_RESPONSE_BYTES)
            status = int(resp.status)
    except SSRFError as err:
        return SendResult(
            success=False,
            status="failed",
            http_status=None,
            duration_ms=_elapsed_ms(start_ns),
            error_message=sanitize_error_message(err, secret_tuple),
            retryable=False,
        )
    except TimeoutError as err:
        return SendResult(
            success=False,
            status="failed",
            http_status=None,
            duration_ms=_elapsed_ms(start_ns),
            error_message=sanitize_error_message(err, secret_tuple),
            retryable=True,
        )
    except aiohttp.ClientConnectorCertificateError as err:
        return SendResult(
            success=False,
            status="failed",
            http_status=None,
            duration_ms=_elapsed_ms(start_ns),
            error_message=sanitize_error_message(err, secret_tuple),
            retryable=False,
        )
    except (aiohttp.ClientError, OSError) as err:
        return SendResult(
            success=False,
            status="failed",
            http_status=None,
            duration_ms=_elapsed_ms(start_ns),
            error_message=sanitize_error_message(err, secret_tuple),
            retryable=True,
        )

    duration_ms = _elapsed_ms(start_ns)

    if 300 <= status < 400:
        return SendResult(
            success=False,
            status="failed",
            http_status=status,
            duration_ms=duration_ms,
            error_message=f"HTTP redirect ({status}) rejected",
            retryable=False,
        )

    if 400 <= status < 500:
        return SendResult(
            success=False,
            status="failed",
            http_status=status,
            duration_ms=duration_ms,
            error_message=f"HTTP {status}",
            retryable=False,
        )

    if status >= 500:
        return SendResult(
            success=False,
            status="failed",
            http_status=status,
            duration_ms=duration_ms,
            error_message=f"HTTP {status}",
            retryable=True,
        )

    if body_validator is not None and 200 <= status < 300:
        app_err = body_validator(raw_body, secret_tuple)
        if app_err is not None:
            return SendResult(
                success=False,
                status="failed",
                http_status=status,
                duration_ms=duration_ms,
                error_message=app_err,
                retryable=False,
            )

    if 200 <= status < 300:
        return SendResult(
            success=True,
            status="success",
            http_status=status,
            duration_ms=duration_ms,
            error_message=None,
            retryable=False,
        )

    return SendResult(
        success=False,
        status="failed",
        http_status=status,
        duration_ms=duration_ms,
        error_message=f"Unexpected HTTP status {status}",
        retryable=False,
    )


async def send_webhook(
    session: aiohttp.ClientSession,
    config: Mapping[str, Any],
    secrets: Mapping[str, str],
    message: NotificationMessage,
    *,
    blocked_ports: AbstractSet[int] = DEFAULT_BLOCKED_INTERNAL_PORTS,
) -> SendResult:
    """Send a JSON webhook with optional Authorization and HMAC-SHA256 signature."""
    url = str(config.get("url") or "")
    secret = secrets.get("secret") or ""
    auth_header = secrets.get("auth_header") or ""

    payload: dict[str, Any] = {
        "source": "falconview",
        "type": message.source_type,
        "is_test": message.is_test,
        "title": message.title,
        "summary": message.summary,
        "camera": message.camera,
        "camera_name": message.camera_name,
        "event_id": message.event_id,
        "review_id": message.review_id,
        "severity": message.severity,
        "labels": list(message.labels),
        "zones": list(message.zones),
        "media_mode": message.media_mode,
        "direct_url": message.direct_url,
        "timestamp": message.timestamp,
    }
    body_bytes = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode(
        "utf-8"
    )

    headers: dict[str, str] = {}
    header_keys: dict[str, str] = {}

    def _set_header(raw_key: str, raw_val: str) -> None:
        key = _sanitize_header_value(raw_key)
        if not key:
            return
        lower = key.lower()
        existing = header_keys.get(lower)
        if existing is not None and existing != key:
            headers.pop(existing, None)
        header_keys[lower] = key
        headers[key] = _sanitize_header_value(raw_val)

    raw_headers = config.get("headers")
    if isinstance(raw_headers, Mapping):
        for k, v in raw_headers.items():
            _set_header(str(k), str(v))

    if auth_header:
        _set_header("Authorization", auth_header)

    if secret:
        digest = hmac.new(
            secret.encode("utf-8"), body_bytes, hashlib.sha256
        ).hexdigest()
        _set_header("X-FalconView-Signature", f"sha256={digest}")

    return await _post_json(
        session,
        url,
        body_bytes,
        headers=headers,
        blocked_ports=blocked_ports,
        secrets=(secret, auth_header),
    )


def _validate_feishu_body(raw_body: bytes, secrets: tuple[str, ...]) -> str | None:
    data = _decode_json_body(raw_body)
    if data is None:
        return None
    code = data.get("code")
    if code is None:
        code = data.get("StatusCode")
    if isinstance(code, int) and code != 0:
        msg = str(data.get("msg") or data.get("StatusMessage") or "Feishu error")
        return f"Feishu error ({code}): {sanitize_error_message(msg, secrets, 200)}"
    return None


async def send_feishu(
    session: aiohttp.ClientSession,
    config: Mapping[str, Any],
    secrets: Mapping[str, str],
    message: NotificationMessage,
    *,
    blocked_ports: AbstractSet[int] = DEFAULT_BLOCKED_INTERNAL_PORTS,
) -> SendResult:
    """Send an interactive card message to a Feishu custom bot webhook."""
    url = str(secrets.get("url") or "")
    secret = secrets.get("secret") or ""
    detail_text = _format_detail_lines(message)

    payload: dict[str, Any] = {
        "msg_type": "interactive",
        "card": {
            "header": {
                "title": {"tag": "plain_text", "content": message.title},
                "template": "red" if message.severity == "alert" else "blue",
            },
            "elements": [
                {
                    "tag": "div",
                    "text": {"tag": "lark_md", "content": detail_text},
                }
            ],
        },
    }

    if secret:
        timestamp = str(int(time.time()))
        string_to_sign = f"{timestamp}\n{secret}"
        hmac_code = hmac.new(
            string_to_sign.encode("utf-8"), digestmod=hashlib.sha256
        ).digest()
        payload["timestamp"] = timestamp
        payload["sign"] = base64.b64encode(hmac_code).decode("utf-8")

    body_bytes = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode(
        "utf-8"
    )

    return await _post_json(
        session,
        url,
        body_bytes,
        blocked_ports=blocked_ports,
        secrets=(url, secret),
        body_validator=_validate_feishu_body,
    )


def _validate_wecom_body(raw_body: bytes, secrets: tuple[str, ...]) -> str | None:
    data = _decode_json_body(raw_body)
    if data is None:
        return None
    errcode = data.get("errcode")
    if isinstance(errcode, int) and errcode != 0:
        errmsg = str(data.get("errmsg") or "WeCom error")
        return (
            f"WeCom error ({errcode}): {sanitize_error_message(errmsg, secrets, 200)}"
        )
    return None


async def send_wecom(
    session: aiohttp.ClientSession,
    config: Mapping[str, Any],
    secrets: Mapping[str, str],
    message: NotificationMessage,
    *,
    blocked_ports: AbstractSet[int] = DEFAULT_BLOCKED_INTERNAL_PORTS,
) -> SendResult:
    """Send a markdown message to an Enterprise WeChat (WeCom) webhook."""
    url = str(secrets.get("url") or "")
    detail_text = _format_detail_lines(message)
    content = f"**{message.title}**\n{detail_text}"

    payload = {
        "msgtype": "markdown",
        "markdown": {"content": content},
    }
    body_bytes = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode(
        "utf-8"
    )

    return await _post_json(
        session,
        url,
        body_bytes,
        blocked_ports=blocked_ports,
        secrets=(url,),
        body_validator=_validate_wecom_body,
    )


def _validate_telegram_body(raw_body: bytes, secrets: tuple[str, ...]) -> str | None:
    data = _decode_json_body(raw_body)
    if data is None:
        return None
    if data.get("ok") is False:
        desc = str(data.get("description") or "Telegram API error")
        return f"Telegram error: {sanitize_error_message(desc, secrets, 200)}"
    return None


async def send_telegram(
    session: aiohttp.ClientSession,
    config: Mapping[str, Any],
    secrets: Mapping[str, str],
    message: NotificationMessage,
    *,
    blocked_ports: AbstractSet[int] = DEFAULT_BLOCKED_INTERNAL_PORTS,
) -> SendResult:
    """Send an HTML-formatted message via the Telegram Bot sendMessage API."""
    bot_token = str(secrets.get("bot_token") or "")
    chat_id = str(config.get("chat_id") or "")
    if not bot_token or not chat_id:
        return SendResult(
            success=False,
            status="failed",
            error_message="Telegram bot_token or chat_id is missing",
            retryable=False,
        )

    url = f"https://api.telegram.org/bot{bot_token}/sendMessage"
    detail_text = _format_detail_lines(message)
    text = f"<b>{html.escape(message.title)}</b>\n{html.escape(detail_text)}"
    payload = {
        "chat_id": chat_id,
        "text": text,
        "parse_mode": "HTML",
        "disable_web_page_preview": True,
    }
    body_bytes = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode(
        "utf-8"
    )

    return await _post_json(
        session,
        url,
        body_bytes,
        blocked_ports=blocked_ports,
        secrets=(bot_token,),
        body_validator=_validate_telegram_body,
    )


def _validate_bark_body(raw_body: bytes, secrets: tuple[str, ...]) -> str | None:
    data = _decode_json_body(raw_body)
    if data is None:
        return None
    code = data.get("code")
    if isinstance(code, int) and code >= 400:
        msg = str(data.get("message") or "Bark error")
        return f"Bark error ({code}): {sanitize_error_message(msg, secrets, 200)}"
    return None


async def send_bark(
    session: aiohttp.ClientSession,
    config: Mapping[str, Any],
    secrets: Mapping[str, str],
    message: NotificationMessage,
    *,
    blocked_ports: AbstractSet[int] = DEFAULT_BLOCKED_INTERNAL_PORTS,
) -> SendResult:
    """Send a push notification via Bark's JSON /push endpoint."""
    server_url = str(config.get("server_url") or "https://api.day.app").rstrip("/")
    device_key = str(secrets.get("device_key") or "")
    if not device_key:
        return SendResult(
            success=False,
            status="failed",
            error_message="Bark device_key is missing",
            retryable=False,
        )

    url = f"{server_url}/push"
    payload: dict[str, Any] = {
        "device_key": device_key,
        "title": message.title,
        "body": _format_detail_lines(message),
        "group": message.camera_name or message.camera or "FalconView",
    }
    if message.direct_url:
        payload["url"] = message.direct_url

    body_bytes = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode(
        "utf-8"
    )

    return await _post_json(
        session,
        url,
        body_bytes,
        blocked_ports=blocked_ports,
        secrets=(device_key,),
        body_validator=_validate_bark_body,
    )


class _PinnedSMTP(smtplib.SMTP):
    """SMTP client that connects directly to a pre-validated pinned IP."""

    def __init__(
        self,
        *,
        pinned_ip: str,
        pinned_family: int,
        timeout: float,
    ) -> None:
        self._pinned_ip = pinned_ip
        self._pinned_family = pinned_family
        super().__init__(timeout=timeout)

    def _get_socket(self, host: str, port: int, timeout: Any) -> socket.socket:
        if timeout is not None and not timeout:
            raise ValueError("Non-blocking socket (timeout=0) is not supported")
        self._host = host
        sock = socket.socket(self._pinned_family, socket.SOCK_STREAM)
        try:
            if timeout is not None:
                sock.settimeout(timeout)
            sock.connect((self._pinned_ip, port))
            return sock
        except BaseException:
            sock.close()
            raise


class _PinnedSMTPSSL(smtplib.SMTP_SSL):
    """SMTP_SSL client connecting directly to a pinned IP with hostname SNI."""

    def __init__(
        self,
        *,
        pinned_ip: str,
        pinned_family: int,
        timeout: float,
        context: ssl.SSLContext,
    ) -> None:
        self._pinned_ip = pinned_ip
        self._pinned_family = pinned_family
        super().__init__(timeout=timeout, context=context)

    def _get_socket(self, host: str, port: int, timeout: Any) -> ssl.SSLSocket:
        if timeout is not None and not timeout:
            raise ValueError("Non-blocking socket (timeout=0) is not supported")
        self._host = host
        new_socket = socket.socket(self._pinned_family, socket.SOCK_STREAM)
        try:
            if timeout is not None:
                new_socket.settimeout(timeout)
            new_socket.connect((self._pinned_ip, port))
            return self.context.wrap_socket(new_socket, server_hostname=host)
        except BaseException:
            new_socket.close()
            raise


def _send_email_sync(
    config: Mapping[str, Any],
    secrets: Mapping[str, str],
    message: NotificationMessage,
    *,
    blocked_ports: AbstractSet[int],
    timeout: float,
) -> SendResult:
    start_ns = time.monotonic_ns()
    smtp_host = str(config.get("smtp_host") or "").strip()
    raw_port = config.get("smtp_port", 465)
    smtp_port = int(raw_port) if isinstance(raw_port, int) else 465
    use_tls = bool(config.get("use_tls", True))
    username = str(config.get("username") or "").strip()
    from_addr = str(config.get("from_addr") or username).strip()
    raw_to = config.get("to_addrs") or []
    to_addrs = [str(addr).strip() for addr in raw_to if str(addr).strip()]
    password = str(secrets.get("password") or "")

    if not smtp_host or not to_addrs or not password:
        return SendResult(
            success=False,
            status="failed",
            duration_ms=_elapsed_ms(start_ns),
            error_message="Email channel configuration is incomplete",
            retryable=False,
        )

    try:
        pinned = resolve_and_validate_host(
            smtp_host,
            smtp_port,
            blocked_ports=blocked_ports,
        )
    except SSRFError as err:
        return SendResult(
            success=False,
            status="failed",
            duration_ms=_elapsed_ms(start_ns),
            error_message=sanitize_error_message(err, (password,)),
            retryable=False,
        )
    except OSError as err:
        return SendResult(
            success=False,
            status="failed",
            duration_ms=_elapsed_ms(start_ns),
            error_message=sanitize_error_message(err, (password,)),
            retryable=True,
        )

    email_msg = EmailMessage()
    email_msg["Subject"] = _sanitize_header_value(message.title)
    email_msg["From"] = _sanitize_header_value(from_addr)
    email_msg["To"] = ", ".join(_sanitize_header_value(addr) for addr in to_addrs)
    email_msg.set_content(_format_detail_lines(message))
    envelope_from = email.utils.parseaddr(from_addr)[1] or from_addr

    ssl_context = ssl.create_default_context()
    deadline = time.monotonic() + max(0.01, float(timeout))
    last_exc: BaseException | None = None

    for addr in pinned:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            if last_exc is None:
                last_exc = TimeoutError("SMTP connection timed out")
            break

        client: smtplib.SMTP | None = None
        try:
            if use_tls and smtp_port == 465:
                client = _PinnedSMTPSSL(
                    pinned_ip=addr.ip,
                    pinned_family=addr.family,
                    timeout=remaining,
                    context=ssl_context,
                )
            else:
                client = _PinnedSMTP(
                    pinned_ip=addr.ip,
                    pinned_family=addr.family,
                    timeout=remaining,
                )

            reply = client.connect(smtp_host, smtp_port)
            if (
                isinstance(reply, tuple)
                and len(reply) >= 1
                and isinstance(reply[0], int)
                and reply[0] != 220
            ):
                raise smtplib.SMTPConnectError(
                    reply[0], reply[1] if len(reply) > 1 else b""
                )

            if use_tls and smtp_port != 465:
                client.ehlo()
                client.starttls(context=ssl_context)
                client.ehlo()

            if username:
                client.login(username, password)

            client.send_message(
                email_msg,
                from_addr=envelope_from,
                to_addrs=to_addrs,
            )
            return SendResult(
                success=True,
                status="success",
                http_status=None,
                duration_ms=_elapsed_ms(start_ns),
                error_message=None,
                retryable=False,
            )
        except smtplib.SMTPAuthenticationError:
            return SendResult(
                success=False,
                status="failed",
                duration_ms=_elapsed_ms(start_ns),
                error_message="SMTP authentication failed",
                retryable=False,
            )
        except ssl.SSLCertVerificationError as err:
            return SendResult(
                success=False,
                status="failed",
                duration_ms=_elapsed_ms(start_ns),
                error_message=sanitize_error_message(err, (password,)),
                retryable=False,
            )
        except smtplib.SMTPResponseException as err:
            retryable = 400 <= err.smtp_code < 500
            return SendResult(
                success=False,
                status="failed",
                duration_ms=_elapsed_ms(start_ns),
                error_message=f"SMTP error {err.smtp_code}",
                retryable=retryable,
            )
        except (smtplib.SMTPException, OSError, TimeoutError) as err:
            last_exc = err
        finally:
            if client is not None:
                try:
                    client.quit()
                except Exception:
                    try:
                        client.close()
                    except Exception:
                        pass

    return SendResult(
        success=False,
        status="failed",
        duration_ms=_elapsed_ms(start_ns),
        error_message=sanitize_error_message(
            last_exc or OSError("SMTP connection failed"),
            (password,),
        ),
        retryable=True,
    )


async def send_email(
    config: Mapping[str, Any],
    secrets: Mapping[str, str],
    message: NotificationMessage,
    *,
    blocked_ports: AbstractSet[int] = DEFAULT_BLOCKED_INTERNAL_PORTS,
    timeout: float = DEFAULT_TOTAL_TIMEOUT,
) -> SendResult:
    """Send an email notification via SMTP off the event loop."""
    return await asyncio.to_thread(
        _send_email_sync,
        config,
        secrets,
        message,
        blocked_ports=blocked_ports,
        timeout=timeout,
    )


async def send_webpush(
    config: Mapping[str, Any],
    message: NotificationMessage,
    *,
    web_push_client: Any | None = None,
) -> SendResult:
    """Reuse the attached WebPushClient without duplicating subscriptions."""
    start_ns = time.monotonic_ns()
    if web_push_client is None:
        return SendResult(
            success=False,
            status="failed",
            duration_ms=_elapsed_ms(start_ns),
            error_message=(
                "WebPush client is not active; enable notifications on at least "
                "one camera and restart Frigate to use WebPush channels"
            ),
            retryable=False,
        )

    raw_pushers = getattr(web_push_client, "web_pushers", None)
    if not isinstance(raw_pushers, Mapping):
        return SendResult(
            success=False,
            status="failed",
            duration_ms=_elapsed_ms(start_ns),
            error_message="WebPush subscriptions are unavailable",
            retryable=False,
        )

    raw_targets = config.get("target_users") or []
    target_users = [str(u) for u in raw_targets if isinstance(u, str) and u]
    candidates = target_users if target_users else list(raw_pushers.keys())

    push_payload = message.raw_payload or {
        "after": {"id": message.event_id or message.review_id or ""}
    }
    notification_type = "test" if message.is_test else "alert"
    ttl = 0 if message.is_test else 3600

    sent_users = 0
    for user in candidates:
        subs = raw_pushers.get(user)
        if not subs:
            continue
        if (
            not message.is_test
            and message.camera
            and hasattr(web_push_client, "_user_has_camera_access")
            and not web_push_client._user_has_camera_access(user, message.camera)
        ):
            continue

        web_push_client.send_push_notification(
            user=user,
            payload=push_payload,
            title=message.title,
            message=message.summary,
            direct_url=message.direct_url,
            image="" if message.media_mode == "none" else message.image_path,
            notification_type=notification_type,
            ttl=ttl,
        )
        sent_users += 1

    if sent_users == 0:
        return SendResult(
            success=False,
            status="failed",
            duration_ms=_elapsed_ms(start_ns),
            error_message="No registered WebPush subscriptions for target users",
            retryable=False,
        )

    return SendResult(
        success=True,
        status="queued",
        http_status=None,
        duration_ms=_elapsed_ms(start_ns),
        error_message=None,
        retryable=False,
    )


async def send_channel_notification(
    *,
    session: aiohttp.ClientSession,
    channel_type: str,
    config: Mapping[str, Any],
    secrets: Mapping[str, str],
    message: NotificationMessage,
    blocked_ports: AbstractSet[int] = DEFAULT_BLOCKED_INTERNAL_PORTS,
    web_push_client: Any | None = None,
    smtp_timeout: float = DEFAULT_TOTAL_TIMEOUT,
) -> SendResult:
    """Dispatch a NotificationMessage through the requested channel type."""
    if channel_type == "webhook":
        return await send_webhook(
            session, config, secrets, message, blocked_ports=blocked_ports
        )
    if channel_type == "feishu":
        return await send_feishu(
            session, config, secrets, message, blocked_ports=blocked_ports
        )
    if channel_type == "wecom":
        return await send_wecom(
            session, config, secrets, message, blocked_ports=blocked_ports
        )
    if channel_type == "telegram":
        return await send_telegram(
            session, config, secrets, message, blocked_ports=blocked_ports
        )
    if channel_type == "bark":
        return await send_bark(
            session, config, secrets, message, blocked_ports=blocked_ports
        )
    if channel_type == "email":
        return await send_email(
            config,
            secrets,
            message,
            blocked_ports=blocked_ports,
            timeout=smtp_timeout,
        )
    if channel_type == "webpush":
        return await send_webpush(
            config,
            message,
            web_push_client=web_push_client,
        )

    return SendResult(
        success=False,
        status="failed",
        error_message=f"Unsupported notification channel type: {channel_type}",
        retryable=False,
    )
