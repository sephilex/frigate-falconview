"""Tests for FalconView Milestone B2b multi-channel notification engine."""

import asyncio
import base64
import datetime
import hashlib
import hmac
import io
import json
import logging
import os
import socket
import tempfile
import threading
import time
import unittest
from contextlib import contextmanager
from typing import Any
from unittest.mock import MagicMock, patch

import aiohttp
from aiohttp import web
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from peewee import DatabaseError
from playhouse.sqliteq import SqliteQueueDatabase

from frigate.api.config_util import swap_runtime_config
from frigate.api.fastapi_app import create_fastapi_app
from frigate.app import FrigateApp
from frigate.comms.dispatcher import Dispatcher
from frigate.comms.webpush import WebPushClient
from frigate.config import FrigateConfig
from frigate.config.classification import TriggerAction, TriggerConfig, TriggerType
from frigate.debug_replay import DebugReplayManager
from frigate.models import FvNotifyChannel, FvNotifyDelivery, FvNotifyRule
from frigate.notifications import ssrf as ssrf_module
from frigate.notifications.client import FalconNotifyClient
from frigate.notifications.engine import (
    ChannelSnapshot,
    NotificationEngine,
    RuleSnapshot,
    local_datetime,
    parse_hhmm,
    rule_matches_event,
)
from frigate.notifications.senders import (
    NotificationMessage,
    SendResult,
    send_channel_notification,
)
from frigate.notifications.ssrf import (
    MAX_RESPONSE_BYTES,
    SSRFError,
    SSRFValidatingResolver,
    create_ssrf_session,
    get_blocked_ports,
    resolve_and_validate_host,
    sanitize_error_message,
    validate_ip_address,
    validate_url,
)
from frigate.test.http_api.base_http_test import AuthTestClient, BaseTestHttp
from frigate.util.secrets import SECRET_KEY_ENV, encrypt_secrets

NOTIFY_MODELS = [FvNotifyChannel, FvNotifyRule, FvNotifyDelivery]
CHANNELS_URL = "/falconview/notifications/channels"
HISTORY_URL = "/falconview/notifications/history"
MUTE_URL = "/falconview/notifications/mute"


@contextmanager
def _env_key(key: str | None):
    with patch.dict(os.environ, {}, clear=False):
        os.environ.pop(SECRET_KEY_ENV, None)
        if key is not None:
            os.environ[SECRET_KEY_ENV] = key
        yield


def _new_key() -> str:
    return Fernet.generate_key().decode()


def _minimal_config(
    *,
    internal_port: int = 5000,
    notify_enabled: bool = False,
    timezone: str | None = None,
    active_profile: str | None = None,
) -> FrigateConfig:
    cfg = FrigateConfig(
        mqtt={"host": "mqtt"},
        networking={"listen": {"internal": internal_port, "external": 8971}},
        ui={"timezone": timezone},
        cameras={
            "front_door": {
                "ffmpeg": {
                    "inputs": [
                        {"path": "rtsp://10.0.0.1:554/video", "roles": ["detect"]}
                    ]
                },
                "detect": {"height": 1080, "width": 1920, "fps": 5},
                "notifications": {"enabled": notify_enabled},
            }
        },
    )
    cfg.active_profile = active_profile
    return cfg


class _LoopbackHttpServer:
    """Ephemeral aiohttp web server bound to 127.0.0.1 for integration tests."""

    def __init__(self, handler: Any) -> None:
        self._handler = handler
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._ready = threading.Event()
        self.port: int = 0

    def __enter__(self) -> "_LoopbackHttpServer":
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()
        if not self._ready.wait(timeout=5.0):
            raise TimeoutError("Timed out starting local test HTTP server")
        return self

    def __exit__(self, *args: Any) -> None:
        if self._loop is not None:
            self._loop.call_soon_threadsafe(self._loop.stop)
        if self._thread is not None:
            self._thread.join(timeout=5.0)

    def _run(self) -> None:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        self._loop = loop
        app = web.Application()
        app.router.add_route("*", "/{tail:.*}", self._handler)
        runner = web.AppRunner(app)
        loop.run_until_complete(runner.setup())
        site = web.TCPSite(runner, "127.0.0.1", 0)
        loop.run_until_complete(site.start())
        sockets = site._server.sockets  # type: ignore[union-attr]
        self.port = int(sockets[0].getsockname()[1])
        self._ready.set()
        try:
            loop.run_forever()
        finally:
            loop.run_until_complete(runner.cleanup())
            loop.close()


class TestSSRFGuard(unittest.TestCase):
    def test_allows_rfc1918_ula_and_public_ips(self) -> None:
        for allowed in (
            "10.0.0.1",
            "172.16.0.1",
            "172.31.255.254",
            "192.168.1.50",
            "fc00::1",
            "fd12:3456:789a::1",
            "93.184.216.34",
            "2001:4860:4860::8888",
        ):
            with self.subTest(ip=allowed):
                validate_ip_address(allowed)

    def test_blocks_loopback_link_local_unspecified_multicast_and_mapped(self) -> None:
        for blocked in (
            "127.0.0.1",
            "127.255.0.1",
            "::1",
            "::ffff:127.0.0.1",
            "169.254.169.254",
            "169.254.0.1",
            "100.100.100.200",
            "fe80::1",
            "fe80::1%eth0",
            "fd00:ec2::254",
            "::ffff:169.254.169.254",
            "0.0.0.0",
            "0.1.2.3",
            "::",
            "::ffff:0.0.0.0",
            "224.0.0.1",
            "239.255.255.250",
            "ff02::1",
            "255.255.255.255",
        ):
            with self.subTest(ip=blocked):
                with self.assertRaises(SSRFError):
                    validate_ip_address(blocked)

    def test_blocks_teredo_and_nat64_embedded_blocked_ips_without_false_positives(
        self,
    ) -> None:
        # Teredo & NAT64 encodings targeting blocked IPv4 addresses must be rejected.
        for blocked in (
            # Teredo with obfuscated client 127.0.0.1 (0x7f000001 ^ 0xffffffff = 0x80fffffe)
            "2001:0:5ef5:79fb:8000:0:80ff:fffe",
            # Teredo with loopback server 127.0.0.1
            "2001:0:7f00:0001:8000:0:f5ff:fffe",
            # NAT64 Well-Known Prefix (64:ff9b::/96)
            "64:ff9b::127.0.0.1",
            "64:ff9b::169.254.169.254",
            "64:ff9b::100.100.100.200",
            # NAT64 Local-Use Prefix (64:ff9b:1::/48) /96, /64, /56, /48 embeddings
            "64:ff9b:1::127.0.0.1",
            "64:ff9b:1:fffe::169.254.169.254",
            "64:ff9b:1:1234:0:a9fe:a9fe:0",
            "64:ff9b:1:12a9:0:fea9:fe00:0",
            "64:ff9b:1:a9fe:00a9:fe00:0:0",
        ):
            with self.subTest(blocked=blocked):
                with self.assertRaises(SSRFError):
                    validate_ip_address(blocked)

        # Legitimate private/public hosts behind NAT64 or Teredo must stay allowed.
        for allowed in (
            "64:ff9b::10.0.0.1",
            "64:ff9b:1::10.0.0.1",
            "64:ff9b:1::10.0.0.0",
            "64:ff9b:1:0a00:0000:0100:0:0",
            "2001:0:5db8:d822::f5ff:fffe",
        ):
            with self.subTest(allowed=allowed):
                validate_ip_address(allowed)

    def test_blocks_schemes_localhost_and_numeric_obfuscations(self) -> None:
        for bad_url in (
            "ftp://example.com/file",
            "file:///etc/passwd",
            "http://localhost:8080/hook",
            "https://sub.localhost/hook",
            "http://127.1:8080/hook",
            "http://0177.0.0.1:8080/hook",
            "http://2130706433:8080/hook",
            "http://[::1]:8080/hook",
            "http://169.254.169.254/latest/meta-data/",
            "http://0.0.0.0:8080/hook",
            "http://0.42.0.1:8080/hook",
        ):
            with self.subTest(url=bad_url):
                with self.assertRaises(SSRFError):
                    validate_url(bad_url)

    def test_blocks_internal_ports_even_on_private_and_public_hosts(self) -> None:
        cfg = _minimal_config(internal_port=5055)
        blocked_ports = get_blocked_ports(cfg)
        self.assertEqual(blocked_ports, frozenset({5000, 5001, 5002, 8082, 1984, 5055}))

        for port in blocked_ports:
            for host in ("192.168.1.20", "10.0.0.5", "hooks.example.com"):
                with self.subTest(host=host, port=port):
                    with self.assertRaises(SSRFError):
                        validate_url(
                            f"http://{host}:{port}/api/notify",
                            blocked_ports=blocked_ports,
                        )

        # Standard external ports on RFC1918 and ULA remain allowed
        validate_url(
            "http://192.168.1.20:8123/api/webhook", blocked_ports=blocked_ports
        )
        validate_url("https://[fd00::10]:8443/hook", blocked_ports=blocked_ports)

    def test_dns_resolution_once_pins_ip_and_blocks_mixed_or_rebinding(self) -> None:
        async def run() -> None:
            resolver = SSRFValidatingResolver()
            loop = asyncio.get_running_loop()

            # Mixed response containing a blocked IP must fail
            mixed = [
                (
                    socket.AF_INET,
                    socket.SOCK_STREAM,
                    socket.IPPROTO_TCP,
                    "",
                    ("93.184.216.34", 443),
                ),
                (
                    socket.AF_INET,
                    socket.SOCK_STREAM,
                    socket.IPPROTO_TCP,
                    "",
                    ("127.0.0.1", 443),
                ),
            ]
            with patch.object(loop, "getaddrinfo", return_value=mixed):
                with self.assertRaises(SSRFError):
                    await resolver.resolve("rebind.example", 443)

            # Single-shot resolution preserves original hostname for SNI/Host and pins IP
            calls = 0

            async def fake_getaddrinfo(
                host: str, port: int, **kwargs: Any
            ) -> list[Any]:
                nonlocal calls
                calls += 1
                if calls == 1:
                    return [
                        (
                            socket.AF_INET,
                            socket.SOCK_STREAM,
                            socket.IPPROTO_TCP,
                            "",
                            ("93.184.216.34", port),
                        )
                    ]
                return [
                    (
                        socket.AF_INET,
                        socket.SOCK_STREAM,
                        socket.IPPROTO_TCP,
                        "",
                        ("127.0.0.1", port),
                    )
                ]

            with patch.object(loop, "getaddrinfo", side_effect=fake_getaddrinfo):
                resolved = await resolver.resolve("webhook.example", 443)

            self.assertEqual(calls, 1)
            self.assertEqual(len(resolved), 1)
            self.assertEqual(resolved[0]["hostname"], "webhook.example")
            self.assertEqual(resolved[0]["host"], "93.184.216.34")
            self.assertEqual(resolved[0]["port"], 443)

        asyncio.run(run())

    def test_session_pins_resolved_ip_and_preserves_tls_sni_against_rebinding(
        self,
    ) -> None:
        async def run() -> None:
            loop = asyncio.get_running_loop()
            gai_calls = 0

            async def rebinding_getaddrinfo(
                host: str, port: int, **kwargs: Any
            ) -> list[Any]:
                nonlocal gai_calls
                gai_calls += 1
                ip = "93.184.216.34" if gai_calls == 1 else "127.0.0.1"
                return [
                    (
                        socket.AF_INET,
                        socket.SOCK_STREAM,
                        socket.IPPROTO_TCP,
                        "",
                        (ip, port),
                    )
                ]

            recorded: list[tuple[Any, Any]] = []

            async def fake_wrap_conn(
                self_conn: Any,
                factory: Any,
                timeout: Any,
                addr_infos: Any,
                server_hostname: Any,
                req: Any,
                **kwargs: Any,
            ) -> Any:
                recorded.append((list(addr_infos), server_hostname))
                raise aiohttp.ClientConnectorError(
                    req.connection_key, OSError("synthetic connect stop")
                )

            async with create_ssrf_session() as session:
                with (
                    patch.object(
                        loop, "getaddrinfo", side_effect=rebinding_getaddrinfo
                    ),
                    patch.object(
                        aiohttp.TCPConnector,
                        "_wrap_create_connection",
                        autospec=True,
                        side_effect=fake_wrap_conn,
                    ),
                ):
                    res = await send_channel_notification(
                        session=session,
                        channel_type="webhook",
                        config={"url": "https://hooks.rebind.example/notify"},
                        secrets={},
                        message=NotificationMessage(title="T", summary="S"),
                    )

            self.assertFalse(res.success)
            self.assertEqual(gai_calls, 1)
            self.assertEqual(len(recorded), 1)
            addr_infos, server_hostname = recorded[0]
            self.assertEqual(server_hostname, "hooks.rebind.example")
            self.assertEqual(addr_infos[0][4][0], "93.184.216.34")

        asyncio.run(run())

    def test_sync_resolve_pins_ip_once_and_rejects_blocked_ip(self) -> None:
        valid = [
            (
                socket.AF_INET,
                socket.SOCK_STREAM,
                socket.IPPROTO_TCP,
                "",
                ("10.20.30.40", 587),
            ),
        ]
        with patch(
            "frigate.notifications.ssrf.socket.getaddrinfo", return_value=valid
        ) as mock_gai:
            pinned = resolve_and_validate_host("smtp.internal.lan", 587)
        mock_gai.assert_called_once()
        self.assertEqual(pinned[0].ip, "10.20.30.40")
        self.assertEqual(pinned[0].hostname, "smtp.internal.lan")

        blocked = [
            (
                socket.AF_INET,
                socket.SOCK_STREAM,
                socket.IPPROTO_TCP,
                "",
                ("169.254.169.254", 587),
            ),
        ]
        with patch(
            "frigate.notifications.ssrf.socket.getaddrinfo", return_value=blocked
        ):
            with self.assertRaises(SSRFError):
                resolve_and_validate_host("meta.internal.lan", 587)

    def test_redirects_disabled_and_body_capped_at_64kib(self) -> None:
        seen_paths: list[str] = []

        async def handler(request: web.Request) -> web.StreamResponse:
            seen_paths.append(request.path)
            if request.path == "/redirect":
                return web.HTTPFound(
                    location=f"http://127.0.0.1:{request.url.port}/secret"
                )
            if request.path == "/huge":
                resp = web.StreamResponse(status=200)
                await resp.prepare(request)
                await resp.write(b"A" * (MAX_RESPONSE_BYTES * 3))
                await resp.write_eof()
                return resp
            return web.Response(status=200, text="ok")

        with _LoopbackHttpServer(handler) as srv:
            # Allow loopback only in this local test server fixture after verifying
            # SSRF blocks real loopback above.
            async def run() -> None:
                with (
                    patch(
                        "frigate.notifications.ssrf.validate_ip_address",
                        side_effect=lambda v: __import__("ipaddress").ip_address(v),
                    ),
                    patch(
                        "frigate.notifications.ssrf._check_hostname_policy",
                        side_effect=lambda h: (
                            __import__("ipaddress").ip_address(h)
                            if h == "127.0.0.1"
                            else None
                        ),
                    ),
                ):
                    async with create_ssrf_session() as session:
                        res = await send_channel_notification(
                            session=session,
                            channel_type="webhook",
                            config={"url": f"http://127.0.0.1:{srv.port}/redirect"},
                            secrets={},
                            message=NotificationMessage(title="t", summary="s"),
                        )
                        self.assertFalse(res.success)
                        self.assertEqual(res.http_status, 302)
                        self.assertFalse(res.retryable)

                        # Test 64 KiB cap directly via read_capped_body
                        async with session.get(
                            f"http://127.0.0.1:{srv.port}/huge",
                            allow_redirects=False,
                        ) as resp:
                            body, truncated = await ssrf_module.read_capped_body(resp)
                            self.assertEqual(len(body), MAX_RESPONSE_BYTES)
                            self.assertTrue(truncated)

            asyncio.run(run())

        self.assertEqual(seen_paths, ["/redirect", "/huge"])

    def test_sanitize_error_message_scrubs_secrets_and_urls(self) -> None:
        secret = "123456:SuperSecretBotToken"
        raw = aiohttp.ClientError(
            f"POST https://api.telegram.org/bot{secret}/sendMessage failed: token={secret}"
        )
        cleaned = sanitize_error_message(raw, secrets=(secret,))
        self.assertNotIn(secret, cleaned)
        self.assertNotIn("sendMessage", cleaned)


class TestChannelSenders(unittest.TestCase):
    def _run_with_server(self, handler: Any, coro_fn: Any) -> Any:
        with _LoopbackHttpServer(handler) as srv:

            async def runner() -> Any:
                with (
                    patch(
                        "frigate.notifications.ssrf.validate_ip_address",
                        side_effect=lambda v: __import__("ipaddress").ip_address(v),
                    ),
                    patch(
                        "frigate.notifications.ssrf._check_hostname_policy",
                        side_effect=lambda h: (
                            __import__("ipaddress").ip_address(h)
                            if h == "127.0.0.1"
                            else None
                        ),
                    ),
                ):
                    async with create_ssrf_session() as session:
                        return await coro_fn(session, srv.port)

            return asyncio.run(runner())

    def test_webhook_sender_headers_auth_and_hmac(self) -> None:
        captured: dict[str, Any] = {}

        async def handler(request: web.Request) -> web.Response:
            captured["headers"] = dict(request.headers)
            captured["auth_all"] = request.headers.getall("Authorization")
            captured["sig_all"] = request.headers.getall("X-FalconView-Signature")
            captured["ct_all"] = request.headers.getall("Content-Type")
            captured["body"] = await request.read()
            return web.json_response({"ok": True})

        msg = NotificationMessage(
            title="Person detected",
            summary="Person detected on Front Door",
            camera="front_door",
            camera_name="Front Door",
            event_id="ev-1",
            severity="alert",
            labels=("person",),
            zones=("porch",),
            timestamp=1735689600.0,
        )

        async def run(session: aiohttp.ClientSession, port: int) -> SendResult:
            return await send_channel_notification(
                session=session,
                channel_type="webhook",
                config={
                    "url": f"http://127.0.0.1:{port}/hook",
                    "headers": {
                        "X-Custom": "val",
                        "Host": "evil.example",
                        "authorization": "Bearer wrong-case",
                        "x-falconview-signature": "wrong-sig",
                        "content-type": "application/cloudevents+json",
                    },
                },
                secrets={"secret": "hmac-key", "auth_header": "Bearer tok-123"},
                message=msg,
            )

        res = self._run_with_server(handler, run)
        self.assertTrue(res.success)
        self.assertEqual(res.http_status, 200)
        self.assertEqual(captured["auth_all"], ["Bearer tok-123"])
        self.assertEqual(captured["ct_all"], ["application/cloudevents+json"])
        self.assertEqual(captured["headers"]["X-Custom"], "val")
        self.assertTrue(captured["headers"]["Host"].startswith("127.0.0.1:"))

        expected_sig = hmac.new(
            b"hmac-key", captured["body"], hashlib.sha256
        ).hexdigest()
        self.assertEqual(captured["sig_all"], [f"sha256={expected_sig}"])
        decoded = json.loads(captured["body"])
        self.assertEqual(decoded["camera"], "front_door")
        self.assertEqual(decoded["labels"], ["person"])

    def test_http_error_status_omits_response_body_excerpt(self) -> None:
        status_holder = [400]

        async def handler(request: web.Request) -> web.Response:
            return web.Response(
                status=status_holder[0],
                text="INTERNAL_STACK_TRACE_WITH_SECRET_DETAIL",
            )

        msg = NotificationMessage(title="T", summary="S", camera="front_door")

        async def run(
            session: aiohttp.ClientSession, port: int
        ) -> tuple[SendResult, SendResult]:
            status_holder[0] = 400
            r400 = await send_channel_notification(
                session=session,
                channel_type="webhook",
                config={"url": f"http://127.0.0.1:{port}/hook"},
                secrets={},
                message=msg,
            )
            status_holder[0] = 502
            r502 = await send_channel_notification(
                session=session,
                channel_type="webhook",
                config={"url": f"http://127.0.0.1:{port}/hook"},
                secrets={},
                message=msg,
            )
            return r400, r502

        r400, r502 = self._run_with_server(handler, run)
        self.assertEqual(r400.error_message, "HTTP 400")
        self.assertFalse(r400.retryable)
        self.assertEqual(r502.error_message, "HTTP 502")
        self.assertTrue(r502.retryable)

    def test_feishu_and_wecom_senders(self) -> None:
        captured: list[dict[str, Any]] = []

        async def handler(request: web.Request) -> web.Response:
            body = await request.json()
            captured.append({"path": request.path, "body": body})
            if request.path == "/feishu-bad":
                return web.json_response({"code": 19021, "msg": "sign match fail"})
            if request.path == "/wecom-bad":
                return web.json_response({"errcode": 93000, "errmsg": "invalid key"})
            return web.json_response({"code": 0, "errcode": 0})

        msg = NotificationMessage(
            title="Alert", summary="Person at door", severity="alert"
        )

        async def run(
            session: aiohttp.ClientSession, port: int
        ) -> tuple[SendResult, ...]:
            feishu_ok = await send_channel_notification(
                session=session,
                channel_type="feishu",
                config={},
                secrets={"url": f"http://127.0.0.1:{port}/feishu", "secret": "fs-sec"},
                message=msg,
            )
            feishu_bad = await send_channel_notification(
                session=session,
                channel_type="feishu",
                config={},
                secrets={"url": f"http://127.0.0.1:{port}/feishu-bad"},
                message=msg,
            )
            wecom_ok = await send_channel_notification(
                session=session,
                channel_type="wecom",
                config={},
                secrets={"url": f"http://127.0.0.1:{port}/wecom"},
                message=msg,
            )
            wecom_bad = await send_channel_notification(
                session=session,
                channel_type="wecom",
                config={},
                secrets={"url": f"http://127.0.0.1:{port}/wecom-bad"},
                message=msg,
            )
            return feishu_ok, feishu_bad, wecom_ok, wecom_bad

        feishu_ok, feishu_bad, wecom_ok, wecom_bad = self._run_with_server(handler, run)
        self.assertTrue(feishu_ok.success)
        self.assertFalse(feishu_bad.success)
        self.assertFalse(feishu_bad.retryable)
        self.assertTrue(wecom_ok.success)
        self.assertFalse(wecom_bad.success)

        fs_body = captured[0]["body"]
        self.assertEqual(fs_body["msg_type"], "interactive")
        string_to_sign = f"{fs_body['timestamp']}\nfs-sec"
        expected_sign = base64.b64encode(
            hmac.new(string_to_sign.encode("utf-8"), digestmod=hashlib.sha256).digest()
        ).decode("utf-8")
        self.assertEqual(fs_body["sign"], expected_sign)
        self.assertEqual(captured[2]["body"]["msgtype"], "markdown")

    def test_telegram_and_bark_senders_never_leak_tokens(self) -> None:
        async def handler(request: web.Request) -> web.Response:
            return web.json_response({"code": 200, "message": "success"})

        msg = NotificationMessage(
            title="Front <Door>",
            summary="Person_detected",
            camera="front_door",
            direct_url="/review?id=1",
        )

        async def run(
            session: aiohttp.ClientSession, port: int
        ) -> tuple[SendResult, SendResult]:
            bark_res = await send_channel_notification(
                session=session,
                channel_type="bark",
                config={"server_url": f"http://127.0.0.1:{port}"},
                secrets={"device_key": "bark-secret-key"},
                message=msg,
            )
            with patch.object(
                session,
                "post",
                side_effect=aiohttp.ClientError(
                    "Cannot connect to https://api.telegram.org/bot999:SecretTok/sendMessage"
                ),
            ):
                tg_res = await send_channel_notification(
                    session=session,
                    channel_type="telegram",
                    config={"chat_id": "-1001"},
                    secrets={"bot_token": "999:SecretTok"},
                    message=msg,
                )
            return bark_res, tg_res

        bark_res, tg_res = self._run_with_server(handler, run)
        self.assertTrue(bark_res.success)
        self.assertFalse(tg_res.success)
        self.assertTrue(tg_res.retryable)
        self.assertNotIn("999:SecretTok", tg_res.error_message or "")
        self.assertNotIn("sendMessage", tg_res.error_message or "")

    def test_telegram_success_and_bark_error_via_server(self) -> None:
        captured: list[dict[str, Any]] = []

        async def handler(request: web.Request) -> web.Response:
            captured.append({"path": request.path, "body": await request.json()})
            if request.path == "/push":
                return web.json_response({"code": 400, "message": "bad device_key"})
            return web.json_response({"ok": True})

        with _LoopbackHttpServer(handler) as srv:

            async def run() -> tuple[SendResult, SendResult]:
                with (
                    patch(
                        "frigate.notifications.ssrf.validate_ip_address",
                        side_effect=lambda v: __import__("ipaddress").ip_address(v),
                    ),
                    patch(
                        "frigate.notifications.ssrf._check_hostname_policy",
                        side_effect=lambda h: (
                            __import__("ipaddress").ip_address(h)
                            if h == "127.0.0.1"
                            else None
                        ),
                    ),
                ):
                    async with create_ssrf_session() as session:
                        # Telegram URL is fixed to api.telegram.org, so verify payload via
                        # resolver pinning to 127.0.0.1 is clean; instead test Bark directly
                        # and verify Telegram via mocked post on session.
                        bark_fail = await send_channel_notification(
                            session=session,
                            channel_type="bark",
                            config={"server_url": f"http://127.0.0.1:{srv.port}"},
                            secrets={"device_key": "dev-secret-xyz"},
                            message=NotificationMessage(title="T", summary="S"),
                        )

                        with patch.object(
                            ssrf_module,
                            "resolve_and_validate_host",
                        ):
                            resp_mock = MagicMock()
                            resp_mock.status = 200
                            resp_mock.content.iter_chunked = MagicMock(
                                return_value=_async_iter([b'{"ok":true}'])
                            )
                            cm = MagicMock()
                            cm.__aenter__ = MagicMock(
                                return_value=_awaitable(resp_mock)
                            )
                            cm.__aexit__ = MagicMock(return_value=_awaitable(None))
                            with patch.object(
                                session, "post", return_value=cm
                            ) as post_mock:
                                tg_ok = await send_channel_notification(
                                    session=session,
                                    channel_type="telegram",
                                    config={"chat_id": "-100"},
                                    secrets={"bot_token": "tok-abc"},
                                    message=NotificationMessage(
                                        title="Alert <1>", summary="Body & more"
                                    ),
                                )
                                tg_call = post_mock.call_args
                        return bark_fail, (tg_ok, tg_call)  # type: ignore[return-value]

            bark_fail, (tg_ok, tg_call) = asyncio.run(run())  # type: ignore[misc]

        self.assertFalse(bark_fail.success)
        self.assertFalse(bark_fail.retryable)
        self.assertEqual(captured[0]["body"]["device_key"], "dev-secret-xyz")
        self.assertTrue(tg_ok.success)
        self.assertEqual(
            tg_call.args[0], "https://api.telegram.org/bottok-abc/sendMessage"
        )
        self.assertFalse(tg_call.kwargs["allow_redirects"])
        tg_body = json.loads(tg_call.kwargs["data"])
        self.assertIn("&lt;1&gt;", tg_body["text"])

    def test_email_sender_ssl_starttls_pinning_ssrf_and_redaction(self) -> None:
        msg = NotificationMessage(
            title="Motion\r\nInjected: bad",
            summary="Person detected",
            camera="front_door",
        )
        cfg = {
            "smtp_host": "smtp.home.lan",
            "smtp_port": 587,
            "use_tls": True,
            "username": "nvr@home.lan",
            "to_addrs": ["user@home.lan"],
        }
        secrets = {"password": "SuperSecretSmtpPassword"}

        # 1. SSRF blocks loopback & internal ports for SMTP
        async def run_ssrf() -> tuple[SendResult, SendResult]:
            async with create_ssrf_session() as session:
                loopback_res = await send_channel_notification(
                    session=session,
                    channel_type="email",
                    config={**cfg, "smtp_host": "127.0.0.1"},
                    secrets=secrets,
                    message=msg,
                )
                port_res = await send_channel_notification(
                    session=session,
                    channel_type="email",
                    config={**cfg, "smtp_host": "192.168.1.50", "smtp_port": 5000},
                    secrets=secrets,
                    message=msg,
                )
                return loopback_res, port_res

        loopback_res, port_res = asyncio.run(run_ssrf())
        self.assertFalse(loopback_res.success)
        self.assertFalse(loopback_res.retryable)
        self.assertFalse(port_res.success)
        self.assertFalse(port_res.retryable)

        # 2. Real _PinnedSMTP & _PinnedSMTPSSL connect to pinned IP with SNI=smtp_host
        fake_infos = [
            (
                socket.AF_INET,
                socket.SOCK_STREAM,
                socket.IPPROTO_TCP,
                "",
                ("192.168.1.25", 587),
            ),
        ]

        class _FakeSMTPSocket:
            def __init__(self, *, auth_fail: bool = False) -> None:
                self.connected_to: tuple[str, int] | None = None
                self.timeouts: list[float] = []
                self.sent_chunks: list[bytes] = []
                self._rx_buf = bytearray(b"220 smtp.home.lan ESMTP\r\n")
                self._auth_fail = auth_fail
                self._in_data = False
                self._ehlo_count = 0
                self.closed = False

            def settimeout(self, timeout: float) -> None:
                self.timeouts.append(timeout)

            def gettimeout(self) -> float | None:
                return self.timeouts[-1] if self.timeouts else None

            def connect(self, address: tuple[str, int]) -> None:
                self.connected_to = address

            def sendall(self, data: bytes) -> None:
                self.sent_chunks.append(data)
                if self._in_data:
                    if data.endswith(b"\r\n.\r\n"):
                        self._in_data = False
                        self._rx_buf.extend(b"250 2.0.0 Ok: queued\r\n")
                    return
                upper = data.decode("ascii", errors="ignore").upper()
                if upper.startswith("EHLO "):
                    self._ehlo_count += 1
                    if self._ehlo_count == 1:
                        self._rx_buf.extend(
                            b"250-smtp.home.lan\r\n250-STARTTLS\r\n250 AUTH PLAIN\r\n"
                        )
                    else:
                        self._rx_buf.extend(b"250-smtp.home.lan\r\n250 AUTH PLAIN\r\n")
                elif upper.startswith("STARTTLS"):
                    self._rx_buf.extend(b"220 2.0.0 Ready to start TLS\r\n")
                elif upper.startswith("AUTH "):
                    if self._auth_fail:
                        self._rx_buf.extend(
                            b"535 5.7.8 Auth failed for SuperSecretSmtpPassword\r\n"
                        )
                    else:
                        self._rx_buf.extend(b"235 2.7.0 Authentication successful\r\n")
                elif upper.startswith("MAIL FROM:") or upper.startswith("RCPT TO:"):
                    self._rx_buf.extend(b"250 2.1.0 Ok\r\n")
                elif upper.startswith("DATA"):
                    self._in_data = True
                    self._rx_buf.extend(b"354 End data with <CR><LF>.<CR><LF>\r\n")
                elif upper.startswith("QUIT"):
                    self._rx_buf.extend(b"221 2.0.0 Bye\r\n")

            def makefile(self, mode: str = "rb") -> io.BufferedReader:
                sock = self

                class _Raw(io.RawIOBase):
                    def readable(self) -> bool:
                        return True

                    def readinto(self, b: Any) -> int:
                        if not sock._rx_buf:
                            return 0
                        n = min(len(b), len(sock._rx_buf))
                        b[:n] = sock._rx_buf[:n]
                        del sock._rx_buf[:n]
                        return n

                return io.BufferedReader(_Raw())

            def close(self) -> None:
                self.closed = True

        created_sockets: list[_FakeSMTPSocket] = []
        sni_hostnames: list[str | None] = []

        class _FakeSSLContext:
            def __init__(self) -> None:
                self.check_hostname = True

            def wrap_socket(
                self, sock: _FakeSMTPSocket, *, server_hostname: str | None = None
            ) -> _FakeSMTPSocket:
                sni_hostnames.append(server_hostname)
                return sock

        def _make_sock(*args: Any, **kwargs: Any) -> _FakeSMTPSocket:
            s = _FakeSMTPSocket(auth_fail=False)
            created_sockets.append(s)
            return s

        async def run_starttls() -> SendResult:
            async with create_ssrf_session() as session:
                with (
                    patch(
                        "frigate.notifications.ssrf.socket.getaddrinfo",
                        return_value=fake_infos,
                    ),
                    patch(
                        "frigate.notifications.senders.socket.socket",
                        side_effect=_make_sock,
                    ),
                    patch(
                        "frigate.notifications.senders.ssl.create_default_context",
                        return_value=_FakeSSLContext(),
                    ),
                ):
                    return await send_channel_notification(
                        session=session,
                        channel_type="email",
                        config=cfg,
                        secrets=secrets,
                        message=msg,
                    )

        res = asyncio.run(run_starttls())
        self.assertTrue(res.success)
        self.assertEqual(len(created_sockets), 1)
        self.assertEqual(created_sockets[0].connected_to, ("192.168.1.25", 587))
        self.assertEqual(sni_hostnames, ["smtp.home.lan"])
        transcript = b"".join(created_sockets[0].sent_chunks).decode("ascii", "ignore")
        self.assertIn("Subject: Motion  Injected: bad", transcript)
        self.assertNotIn("Subject: Motion\r\nInjected", transcript)

        # 3. Implicit SSL on port 465 pins IP, sends hostname SNI, and redacts auth errors
        sni_hostnames.clear()
        created_sockets.clear()

        def _make_auth_fail_sock(*args: Any, **kwargs: Any) -> _FakeSMTPSocket:
            s = _FakeSMTPSocket(auth_fail=True)
            created_sockets.append(s)
            return s

        ssl_infos = [
            (
                socket.AF_INET,
                socket.SOCK_STREAM,
                socket.IPPROTO_TCP,
                "",
                ("192.168.1.25", 465),
            ),
        ]

        async def run_ssl_fail() -> SendResult:
            async with create_ssrf_session() as session:
                with (
                    patch(
                        "frigate.notifications.ssrf.socket.getaddrinfo",
                        return_value=ssl_infos,
                    ),
                    patch(
                        "frigate.notifications.senders.socket.socket",
                        side_effect=_make_auth_fail_sock,
                    ),
                    patch(
                        "frigate.notifications.senders.ssl.create_default_context",
                        return_value=_FakeSSLContext(),
                    ),
                ):
                    return await send_channel_notification(
                        session=session,
                        channel_type="email",
                        config={**cfg, "smtp_port": 465, "use_tls": True},
                        secrets=secrets,
                        message=msg,
                    )

        fail_res = asyncio.run(run_ssl_fail())
        self.assertFalse(fail_res.success)
        self.assertFalse(fail_res.retryable)
        self.assertEqual(created_sockets[0].connected_to, ("192.168.1.25", 465))
        self.assertEqual(sni_hostnames, ["smtp.home.lan"])
        self.assertNotIn("SuperSecretSmtpPassword", fail_res.error_message or "")

        # 4. Multi-IP deadline cap prevents N * timeout multiplication
        multi_infos = [
            (
                socket.AF_INET,
                socket.SOCK_STREAM,
                socket.IPPROTO_TCP,
                "",
                (f"192.168.1.{10 + idx}", 587),
            )
            for idx in range(5)
        ]
        clock_val = [100.0]
        attempts_count = [0]

        class _SlowFailSocket:
            def settimeout(self, timeout: float) -> None:
                pass

            def connect(self, address: tuple[str, int]) -> None:
                attempts_count[0] += 1
                clock_val[0] += 0.4
                raise TimeoutError("timed out")

            def close(self) -> None:
                pass

        async def run_deadline_cap() -> SendResult:
            async with create_ssrf_session() as session:
                with (
                    patch(
                        "frigate.notifications.ssrf.socket.getaddrinfo",
                        return_value=multi_infos,
                    ),
                    patch(
                        "frigate.notifications.senders.socket.socket",
                        side_effect=lambda *a, **k: _SlowFailSocket(),
                    ),
                    patch(
                        "frigate.notifications.senders.time.monotonic",
                        side_effect=lambda: clock_val[0],
                    ),
                ):
                    return await send_channel_notification(
                        session=session,
                        channel_type="email",
                        config=cfg,
                        secrets=secrets,
                        message=msg,
                        smtp_timeout=1.0,
                    )

        timeout_res = asyncio.run(run_deadline_cap())
        self.assertFalse(timeout_res.success)
        self.assertTrue(timeout_res.retryable)
        self.assertEqual(attempts_count[0], 3)

    def test_webpush_sender_reuses_client_and_respects_access(self) -> None:
        mock_wp = MagicMock(spec=WebPushClient)
        mock_wp.web_pushers = {
            "admin": [MagicMock()],
            "limited": [MagicMock()],
            "no_subs": [],
        }
        mock_wp._user_has_camera_access.side_effect = lambda user, cam: user == "admin"

        msg = NotificationMessage(
            title="Person",
            summary="Person at front_door",
            camera="front_door",
            event_id="ev-9",
            direct_url="/review?id=ev-9",
            image_path="/clips/thumb.webp",
        )

        async def run() -> tuple[SendResult, SendResult]:
            async with create_ssrf_session() as session:
                ok = await send_channel_notification(
                    session=session,
                    channel_type="webpush",
                    config={"target_users": []},
                    secrets={},
                    message=msg,
                    web_push_client=mock_wp,
                )
                no_client = await send_channel_notification(
                    session=session,
                    channel_type="webpush",
                    config={"target_users": []},
                    secrets={},
                    message=msg,
                    web_push_client=None,
                )
                return ok, no_client

        ok, no_client = asyncio.run(run())
        self.assertTrue(ok.success)
        self.assertEqual(ok.status, "queued")
        mock_wp.send_push_notification.assert_called_once()
        self.assertEqual(
            mock_wp.send_push_notification.call_args.kwargs["user"], "admin"
        )
        self.assertEqual(
            mock_wp.send_push_notification.call_args.kwargs["image"],
            "/clips/thumb.webp",
        )
        self.assertFalse(no_client.success)

        # Rule media_mode="none" suppresses image attachment even on WebPush
        mock_wp.send_push_notification.reset_mock()
        no_media_rule = RuleSnapshot(
            id="r-none",
            name="No media",
            enabled=True,
            cameras=frozenset(),
            zones=frozenset(),
            labels=frozenset(),
            severity="all",
            days=frozenset({0, 1, 2, 3, 4, 5, 6}),
            time_from_min=0,
            time_to_min=1440,
            quiet_enabled=False,
            quiet_from_min=1380,
            quiet_to_min=390,
            profiles=frozenset(),
            channel_ids=("ch-wp",),
            cooldown_seconds=0,
            media_mode="none",
        )
        engine = NotificationEngine(
            _minimal_config(),
            web_push_client=mock_wp,
        )
        ch_wp = ChannelSnapshot(
            id="ch-wp",
            name="WebPush",
            channel_type="webpush",
            enabled=True,
            config={"target_users": []},
            secrets={},
        )

        async def run_engine() -> tuple[SendResult, SendResult]:
            from dataclasses import replace

            async with create_ssrf_session() as session:
                r1, _ = await engine.deliver_channel(
                    session, ch_wp, msg, rule=no_media_rule, retry=False, persist=False
                )
                r2, _ = await engine.deliver_channel(
                    session,
                    ch_wp,
                    msg,
                    rule=replace(no_media_rule, id="r-snap", media_mode="snapshot"),
                    retry=False,
                    persist=False,
                )
                return r1, r2

        r_none, r_snap = asyncio.run(run_engine())
        self.assertEqual(r_none.status, "queued")
        self.assertEqual(r_snap.status, "queued")
        first_kwargs = mock_wp.send_push_notification.call_args_list[0].kwargs
        second_kwargs = mock_wp.send_push_notification.call_args_list[1].kwargs
        self.assertEqual(first_kwargs["image"], "")
        self.assertEqual(second_kwargs["image"], "/clips/thumb.webp")


async def _awaitable(value: Any) -> Any:
    return value


async def _async_iter(items: list[bytes]):
    for item in items:
        yield item


class TestRuleMatchingAndEngine(unittest.TestCase):
    def _make_rule(self, **overrides: Any) -> RuleSnapshot:
        defaults: dict[str, Any] = {
            "id": "r1",
            "name": "rule-1",
            "enabled": True,
            "cameras": frozenset(),
            "zones": frozenset(),
            "labels": frozenset(),
            "severity": "all",
            "days": frozenset({0, 1, 2, 3, 4, 5, 6}),
            "time_from_min": 0,
            "time_to_min": 1440,
            "quiet_enabled": False,
            "quiet_from_min": 23 * 60,
            "quiet_to_min": 6 * 60 + 30,
            "profiles": frozenset(),
            "channel_ids": ("ch1",),
            "cooldown_seconds": 60,
            "media_mode": "snapshot",
        }
        defaults.update(overrides)
        return RuleSnapshot(**defaults)

    def test_rule_predicates_schedule_overnight_quiet_hours_and_profiles(self) -> None:
        msg = NotificationMessage(
            title="Person",
            summary="Person on front_door",
            camera="front_door",
            severity="alert",
            labels=("person",),
            zones=("porch",),
        )
        # 2026-12-11 is Friday (Python weekday=4, UI Sunday=0 day=5)
        fri_night = datetime.datetime(2026, 12, 11, 23, 30, tzinfo=datetime.UTC)
        sat_early = datetime.datetime(2026, 12, 12, 2, 15, tzinfo=datetime.UTC)
        sat_morning = datetime.datetime(2026, 12, 12, 7, 0, tzinfo=datetime.UTC)
        thu_night = datetime.datetime(2026, 12, 10, 23, 30, tzinfo=datetime.UTC)

        overnight_rule = self._make_rule(
            cameras=frozenset({"front_door"}),
            zones=frozenset({"porch"}),
            labels=frozenset({"person"}),
            severity="alert",
            days=frozenset({5}),  # Friday night shift 22:00..06:00
            time_from_min=parse_hhmm("22:00"),
            time_to_min=parse_hhmm("06:00"),
            profiles=frozenset({"away"}),
        )

        self.assertTrue(
            rule_matches_event(
                overnight_rule, msg, local_dt=fri_night, active_profile="away"
            )
        )
        self.assertTrue(
            rule_matches_event(
                overnight_rule, msg, local_dt=sat_early, active_profile="away"
            )
        )
        self.assertFalse(
            rule_matches_event(
                overnight_rule, msg, local_dt=sat_morning, active_profile="away"
            )
        )
        self.assertFalse(
            rule_matches_event(
                overnight_rule, msg, local_dt=thu_night, active_profile="away"
            )
        )
        self.assertFalse(
            rule_matches_event(
                overnight_rule, msg, local_dt=fri_night, active_profile=None
            )
        )

        # Overnight quiet hours 23:00..06:30 suppress 23:30 and 02:15, allow 07:00
        quiet_rule = self._make_rule(
            quiet_enabled=True,
            quiet_from_min=parse_hhmm("23:00"),
            quiet_to_min=parse_hhmm("06:30"),
        )
        self.assertFalse(
            rule_matches_event(quiet_rule, msg, local_dt=fri_night, active_profile=None)
        )
        self.assertFalse(
            rule_matches_event(quiet_rule, msg, local_dt=sat_early, active_profile=None)
        )
        self.assertTrue(
            rule_matches_event(
                quiet_rule, msg, local_dt=sat_morning, active_profile=None
            )
        )

        # Boundary 23:59..00:00 and timezone resolution
        midnight_rule = self._make_rule(
            time_from_min=parse_hhmm("23:59"),
            time_to_min=parse_hhmm("00:00"),
        )
        self.assertTrue(
            rule_matches_event(
                midnight_rule,
                msg,
                local_dt=datetime.datetime(2026, 12, 11, 23, 59, tzinfo=datetime.UTC),
                active_profile=None,
            )
        )
        self.assertFalse(
            rule_matches_event(
                midnight_rule,
                msg,
                local_dt=datetime.datetime(2026, 12, 12, 0, 0, tzinfo=datetime.UTC),
                active_profile=None,
            )
        )
        ny_dt = local_datetime(
            datetime.datetime(2026, 12, 12, 4, 0, tzinfo=datetime.UTC).timestamp(),
            "America/New_York",
        )
        self.assertEqual((ny_dt.hour, (ny_dt.weekday() + 1) % 7), (23, 5))

    def test_retry_backoff_no_retry_on_4xx_and_ssrf_cooldown_and_semaphore(
        self,
    ) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        db = SqliteQueueDatabase(os.path.join(tmp.name, "engine.db"))
        db.bind(NOTIFY_MODELS)
        db.create_tables(NOTIFY_MODELS)
        self.addCleanup(db.stop)

        now_holder = [1_700_000_000.0]
        engine = NotificationEngine(
            _minimal_config(),
            max_retries=2,
            backoff_base_seconds=0.01,
            backoff_max_seconds=0.02,
            per_channel_concurrency=2,
            clock=lambda: now_holder[0],
        )

        ch_retry = ChannelSnapshot(
            id="ch-retry",
            name="Retry Hook",
            channel_type="webhook",
            enabled=True,
            config={"url": "https://hooks.example/500"},
            secrets={},
        )
        ch_4xx = ChannelSnapshot(
            id="ch-4xx",
            name="Client Err Hook",
            channel_type="webhook",
            enabled=True,
            config={"url": "https://hooks.example/401"},
            secrets={},
        )
        ch_ssrf = ChannelSnapshot(
            id="ch-ssrf",
            name="SSRF Hook",
            channel_type="webhook",
            enabled=True,
            config={"url": "http://127.0.0.1:8080/hook"},
            secrets={},
        )
        rule = self._make_rule(
            id="rule-cd",
            channel_ids=("ch-retry", "ch-4xx", "ch-ssrf"),
            cooldown_seconds=30,
        )
        engine.set_snapshot(
            {c.id: c for c in (ch_retry, ch_4xx, ch_ssrf)},
            [rule],
        )

        attempts: dict[str, int] = {"500": 0, "401": 0, "ssrf": 0}
        active_concurrent = 0
        max_concurrent = 0

        async def fake_send(**kwargs: Any) -> SendResult:
            nonlocal active_concurrent, max_concurrent
            url = kwargs["config"]["url"]
            if "127.0.0.1" in url:
                attempts["ssrf"] += 1
                return SendResult(
                    success=False,
                    status="failed",
                    error_message="Loopback blocked",
                    retryable=False,
                )
            if url.endswith("/401"):
                attempts["401"] += 1
                return SendResult(
                    success=False,
                    status="failed",
                    http_status=401,
                    error_message="HTTP 401",
                    retryable=False,
                )
            active_concurrent += 1
            max_concurrent = max(max_concurrent, active_concurrent)
            await asyncio.sleep(0.01)
            active_concurrent -= 1
            attempts["500"] += 1
            if attempts["500"] < 3:
                return SendResult(
                    success=False,
                    status="failed",
                    http_status=503,
                    error_message="HTTP 503",
                    retryable=True,
                )
            return SendResult(success=True, status="success", http_status=200)

        msg_front = NotificationMessage(title="T", summary="S", camera="front_door")
        msg_back = NotificationMessage(title="T", summary="S", camera="back_yard")

        async def run() -> None:
            async with create_ssrf_session() as session:
                with patch(
                    "frigate.notifications.engine.send_channel_notification",
                    side_effect=fake_send,
                ):
                    res1 = await engine.process_message(session, msg_front)
                    self.assertEqual(len(res1), 3)
                    # Same rule & same camera within cooldown -> suppressed
                    now_holder[0] += 10.0
                    res2 = await engine.process_message(session, msg_front)
                    self.assertEqual(res2, [])
                    # Same rule & different camera -> fires independently
                    res3 = await engine.process_message(session, msg_back)
                    self.assertEqual(len(res3), 3)
                    # Mute blocks front_door
                    engine.mute_tracker.mute("front_door", 5, now=now_holder[0])
                    now_holder[0] += 40.0
                    res4 = await engine.process_message(session, msg_front)
                    self.assertEqual(res4, [])
                    # Unmute + past cooldown -> fires again
                    engine.mute_tracker.unmute("front_door", now=now_holder[0])
                    res5 = await engine.process_message(session, msg_front)
                    self.assertEqual(len(res5), 3)

                    # Verify per-channel concurrency cap
                    await asyncio.gather(
                        *[
                            engine.deliver_channel(
                                session, ch_retry, msg_front, retry=False, persist=False
                            )
                            for _ in range(5)
                        ]
                    )

        asyncio.run(run())
        self.assertEqual(attempts["500"], 10)
        self.assertEqual(attempts["401"], 3)  # never retried
        self.assertEqual(attempts["ssrf"], 3)  # never retried
        self.assertLessEqual(max_concurrent, 2)
        self.assertEqual(FvNotifyDelivery.select().count(), 9)

    def test_legacy_clip_rule_normalized_on_engine_reload(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        db = SqliteQueueDatabase(os.path.join(tmp.name, "legacy_clip.db"))
        db.bind(NOTIFY_MODELS)
        db.create_tables(NOTIFY_MODELS)
        self.addCleanup(db.stop)

        with _env_key(_new_key()):
            FvNotifyChannel.create(
                id="ch-clip",
                name="Webhook",
                channel_type="webhook",
                enabled=True,
                config={"url": "https://hooks.example/clip", "headers": {}},
                secrets_encrypted=encrypt_secrets({}),
                created_at=1.0,
                updated_at=1.0,
            )
            FvNotifyRule.create(
                id="r-clip",
                name="Legacy Clip Rule",
                enabled=True,
                cameras=[],
                zones=[],
                labels=[],
                severity="all",
                days=[0, 1, 2, 3, 4, 5, 6],
                time_from="00:00",
                time_to="24:00",
                quiet_enabled=False,
                quiet_from="23:00",
                quiet_to="06:30",
                profiles=[],
                channel_ids=["ch-clip"],
                cooldown_seconds=0,
                media_mode="clip",
                created_at=1.0,
                updated_at=1.0,
            )

        engine = NotificationEngine(_minimal_config())
        delivered_modes: list[str] = []

        async def fake_send(**kwargs: Any) -> SendResult:
            delivered_modes.append(kwargs["message"].media_mode)
            return SendResult(success=True, status="success", http_status=200)

        async def run() -> None:
            await engine.reload_from_db()
            msg = NotificationMessage(
                title="Alert",
                summary="Person detected",
                camera="front_door",
                severity="alert",
                labels=("person",),
                image_path="/tmp/snap.jpg",
            )
            async with create_ssrf_session() as session:
                with patch(
                    "frigate.notifications.engine.send_channel_notification",
                    side_effect=fake_send,
                ):
                    await engine.process_message(session, msg)

        asyncio.run(run())
        self.assertEqual(delivered_modes, ["snapshot"])

    def test_review_lifecycle_dedupe_genai_and_bounded_eviction(self) -> None:
        now_holder = [1000.0]
        engine = NotificationEngine(
            _minimal_config(),
            backoff_base_seconds=0.0,
            review_dedupe_ttl_seconds=10.0,
            review_dedupe_max_entries=2,
            clock=lambda: now_holder[0],
        )
        ch = ChannelSnapshot(
            id="ch-1",
            name="Hook",
            channel_type="webhook",
            enabled=True,
            config={"url": "https://hooks.example.com/ok"},
            secrets={},
        )
        rule_zero_cd = RuleSnapshot(
            id="rule-zero",
            name="All Zero Cooldown",
            enabled=True,
            cameras=frozenset(),
            zones=frozenset(),
            labels=frozenset(),
            severity="all",
            days=frozenset({0, 1, 2, 3, 4, 5, 6}),
            time_from_min=0,
            time_to_min=1440,
            quiet_enabled=False,
            quiet_from_min=1380,
            quiet_to_min=390,
            profiles=frozenset(),
            channel_ids=("ch-1",),
            cooldown_seconds=0,
            media_mode="snapshot",
        )
        rule_person_cd = RuleSnapshot(
            id="rule-person",
            name="Person With Cooldown",
            enabled=True,
            cameras=frozenset(),
            zones=frozenset(),
            labels=frozenset({"person"}),
            severity="all",
            days=frozenset({0, 1, 2, 3, 4, 5, 6}),
            time_from_min=0,
            time_to_min=1440,
            quiet_enabled=False,
            quiet_from_min=1380,
            quiet_to_min=390,
            profiles=frozenset(),
            channel_ids=("ch-1",),
            cooldown_seconds=60,
            media_mode="snapshot",
        )
        engine.set_snapshot({"ch-1": ch}, [rule_zero_cd, rule_person_cd])

        deliveries: list[tuple[str, str, str]] = []

        async def fake_send(**kwargs: Any) -> SendResult:
            msg = kwargs["message"]
            deliveries.append((msg.review_id or "", msg.review_stage, msg.title))
            return SendResult(success=True, status="success", http_status=200)

        async def run() -> None:
            async with create_ssrf_session() as session:
                with (
                    patch(
                        "frigate.notifications.engine.send_channel_notification",
                        side_effect=fake_send,
                    ),
                    patch.object(engine, "_persist_attempt", return_value="del-mock"),
                ):
                    # 1. Initial review with "car": rule-zero fires, rule-person skips.
                    r1_new = NotificationMessage(
                        title="Car detected",
                        summary="Car detected",
                        camera="front_door",
                        review_id="rev-1",
                        source_type="review",
                        review_stage="new",
                        labels=("car",),
                    )
                    res1 = await engine.process_message(session, r1_new)
                    self.assertEqual([r[0] for r in res1], ["rule-zero"])

                    # 2. Upgraded update adding "person": rule-zero deduped, rule-person fires once.
                    now_holder[0] += 1.0
                    r1_update = NotificationMessage(
                        title="Person detected",
                        summary="Person detected",
                        camera="front_door",
                        review_id="rev-1",
                        source_type="review",
                        review_stage="update",
                        labels=("car", "person"),
                    )
                    res2 = await engine.process_message(session, r1_update)
                    self.assertEqual([r[0] for r in res2], ["rule-person"])

                    # 3. End stage deduped on BOTH rules even when cooldown_seconds=0.
                    now_holder[0] += 1.0
                    r1_end = NotificationMessage(
                        title="Person ended",
                        summary="Person ended",
                        camera="front_door",
                        review_id="rev-1",
                        source_type="review",
                        review_stage="end",
                        labels=("car", "person"),
                    )
                    self.assertEqual(await engine.process_message(session, r1_end), [])

                    # 4. Single GenAI summary allowed for rev-1 (even under 60s cooldown),
                    #    and a duplicate GenAI message is deduped.
                    now_holder[0] += 1.0
                    r1_genai = NotificationMessage(
                        title="Delivery person at door",
                        summary="Short GenAI summary",
                        camera="front_door",
                        review_id="rev-1",
                        source_type="review",
                        review_stage="genai",
                        labels=("car", "person"),
                    )
                    res4 = await engine.process_message(session, r1_genai)
                    self.assertEqual(
                        sorted(r[0] for r in res4), ["rule-person", "rule-zero"]
                    )
                    self.assertEqual(
                        await engine.process_message(session, r1_genai), []
                    )

                    # 5. Bounded max_entries=2 evicts oldest review entries cleanly.
                    engine.set_snapshot({"ch-1": ch}, [rule_zero_cd])
                    now_holder[0] += 1.0
                    for idx in range(3):
                        msg = NotificationMessage(
                            title=f"R{idx}",
                            summary=f"R{idx}",
                            camera="front_door",
                            review_id=f"bound-{idx}",
                            source_type="review",
                            review_stage="new",
                        )
                        await engine.process_message(session, msg)
                    self.assertLessEqual(len(engine._review_dedupe), 2)
                    # bound-0 was evicted, so it fires again while bound-2 stays deduped
                    self.assertEqual(
                        len(
                            await engine.process_message(
                                session,
                                NotificationMessage(
                                    title="R2",
                                    summary="R2",
                                    camera="front_door",
                                    review_id="bound-2",
                                    source_type="review",
                                    review_stage="end",
                                ),
                            )
                        ),
                        0,
                    )
                    self.assertEqual(
                        len(
                            await engine.process_message(
                                session,
                                NotificationMessage(
                                    title="R0",
                                    summary="R0",
                                    camera="front_door",
                                    review_id="bound-0",
                                    source_type="review",
                                    review_stage="new",
                                ),
                            )
                        ),
                        1,
                    )

                    # 6. TTL expiry allows bound-0 again after review_dedupe_ttl_seconds.
                    now_holder[0] += 11.0
                    self.assertEqual(
                        len(
                            await engine.process_message(
                                session,
                                NotificationMessage(
                                    title="R0 expired",
                                    summary="R0 expired",
                                    camera="front_door",
                                    review_id="bound-0",
                                    source_type="review",
                                    review_stage="new",
                                ),
                            )
                        ),
                        1,
                    )

        asyncio.run(run())
        self.assertEqual(len(deliveries), 9)


class TestFalconNotifyClientAndWiring(unittest.TestCase):
    def test_bounded_queue_drops_oldest_and_ignores_unrelated_topics(self) -> None:
        stop_event = threading.Event()
        started = threading.Event()
        gate = threading.Event()
        seen_ids: list[str] = []
        sub = MagicMock()
        sub.check_for_update.return_value = (None, None)

        async def blocking_process(
            session: Any, message: NotificationMessage
        ) -> list[Any]:
            seen_ids.append(message.event_id or "")
            if len(seen_ids) == 1:
                started.set()
                await asyncio.to_thread(gate.wait, 2.0)
            return []

        client = FalconNotifyClient(
            _minimal_config(),
            stop_event,
            max_queue_size=2,
            config_poll_interval=0.05,
            config_subscriber_factory=lambda: sub,
        )
        try:
            for i in range(10):
                client.publish("stats", {"cpu": i})
                client.publish("camera_activity", {"front_door": {}})
            self.assertEqual(client.dropped_count, 0)

            with patch.object(
                client.engine, "process_message", side_effect=blocking_process
            ):

                def _review(ev_id: str) -> str:
                    return json.dumps(
                        {
                            "type": "new",
                            "after": {
                                "id": ev_id,
                                "camera": "front_door",
                                "severity": "alert",
                                "data": {"objects": ["person"], "zones": []},
                            },
                        }
                    )

                # First message starts processing and blocks on gate
                client.publish("reviews", _review("first"))
                self.assertTrue(started.wait(timeout=2.0))

                # Publish 4 more while first is still blocked; queue keeps newest 2
                with patch.object(client, "_signal_wakeup"):
                    for idx in range(4):
                        client.publish("reviews", _review(f"q-{idx}"))

                self.assertEqual(client.dropped_count, 2)
                self.assertEqual(client.queue_size, 2)
                gate.set()

                deadline = time.time() + 2.0
                while len(seen_ids) < 3 and time.time() < deadline:
                    time.sleep(0.02)

            self.assertEqual(seen_ids, ["first", "q-2", "q-3"])
        finally:
            gate.set()
            client.stop()

    def test_hot_reload_via_config_subscriber_and_delivery_persistence(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        db = SqliteQueueDatabase(os.path.join(tmp.name, "hot_reload.db"))
        db.bind(NOTIFY_MODELS)
        db.create_tables(NOTIFY_MODELS)
        self.addCleanup(db.stop)

        with _env_key(_new_key()):
            FvNotifyChannel.create(
                id="ch-live",
                name="Live Hook",
                channel_type="webhook",
                enabled=True,
                config={"url": "https://hooks.example/live", "headers": {}},
                secrets_encrypted=encrypt_secrets({"secret": "live-secret"}),
                created_at=1.0,
                updated_at=1.0,
            )

            sub_updates: list[tuple[str | None, Any]] = []
            sub_lock = threading.Lock()
            delivered_event = threading.Event()
            delivered_urls: list[str] = []

            class FakeSubscriber:
                def check_for_update(self) -> tuple[str | None, Any]:
                    with sub_lock:
                        if sub_updates:
                            return sub_updates.pop(0)
                    return (None, None)

                def stop(self) -> None:
                    pass

            async def fake_send(**kwargs: Any) -> SendResult:
                delivered_urls.append(kwargs["config"]["url"])
                delivered_event.set()
                return SendResult(success=True, status="success", http_status=200)

            stop_event = threading.Event()
            with patch(
                "frigate.notifications.engine.send_channel_notification",
                side_effect=fake_send,
            ):
                client = FalconNotifyClient(
                    _minimal_config(),
                    stop_event,
                    config_poll_interval=0.05,
                    config_subscriber_factory=FakeSubscriber,
                )
                try:
                    # Initially no rules -> review does not deliver
                    review_payload = json.dumps(
                        {
                            "type": "new",
                            "before": {},
                            "after": {
                                "id": "rev-1",
                                "camera": "front_door",
                                "severity": "alert",
                                "thumb_path": "",
                                "data": {
                                    "objects": ["person-verified"],
                                    "zones": ["porch"],
                                    "sub_labels": [],
                                    "audio": [],
                                    "detections": ["ev-1"],
                                },
                            },
                        }
                    )
                    client.publish("reviews", review_payload)
                    time.sleep(0.15)
                    self.assertEqual(delivered_urls, [])

                    # Add rule and trigger ZMQ config/fv_notify hot reload
                    FvNotifyRule.create(
                        id="rule-live",
                        name="Porch Person",
                        enabled=True,
                        cameras=["front_door"],
                        zones=["porch"],
                        labels=["person"],
                        severity="alert",
                        days=[0, 1, 2, 3, 4, 5, 6],
                        time_from="00:00",
                        time_to="24:00",
                        quiet_enabled=False,
                        quiet_from="23:00",
                        quiet_to="06:30",
                        profiles=[],
                        channel_ids=["ch-live"],
                        cooldown_seconds=0,
                        media_mode="snapshot",
                        created_at=1.0,
                        updated_at=1.0,
                    )
                    with sub_lock:
                        sub_updates.append(("config/fv_notify", None))

                    # Wait briefly for hot reload poll, then publish review & trigger
                    time.sleep(0.15)
                    client.publish("reviews", review_payload)
                    self.assertTrue(delivered_event.wait(timeout=3.0))
                    self.assertEqual(delivered_urls, ["https://hooks.example/live"])

                    # Wait for delivery row persistence
                    deadline = time.time() + 2.0
                    while (
                        FvNotifyDelivery.select().count() == 0
                        and time.time() < deadline
                    ):
                        time.sleep(0.05)

                    row = FvNotifyDelivery.get()
                    self.assertEqual(row.channel_id, "ch-live")
                    self.assertEqual(row.rule_id, "rule-live")
                    self.assertEqual(row.event_id, "rev-1")
                    self.assertEqual(row.camera, "front_door")
                    self.assertEqual(row.status, "success")
                    self.assertFalse(row.is_test)

                    # Also verify triggers, camera_monitoring, and _replay_ skip
                    delivered_event.clear()
                    client.publish(
                        "triggers",
                        json.dumps(
                            {
                                "name": "package_trigger",
                                "camera": "front_door",
                                "event_id": "ev-trig-1",
                                "type": "text",
                                "score": 0.91,
                            }
                        ),
                    )
                    # Rule has zones=["porch"] & labels=["person"], so trigger without
                    # zones/labels doesn't match; add wildcard rule & reload
                    FvNotifyRule.create(
                        id="rule-wild",
                        name="All Alerts",
                        enabled=True,
                        cameras=[],
                        zones=[],
                        labels=[],
                        severity="alert",
                        days=[0, 1, 2, 3, 4, 5, 6],
                        time_from="00:00",
                        time_to="24:00",
                        quiet_enabled=False,
                        quiet_from="23:00",
                        quiet_to="06:30",
                        profiles=[],
                        channel_ids=["ch-live"],
                        cooldown_seconds=0,
                        media_mode="snapshot",
                        created_at=2.0,
                        updated_at=2.0,
                    )
                    client.request_reload()
                    time.sleep(0.1)
                    delivered_event.clear()
                    client.publish(
                        "camera_monitoring",
                        json.dumps(
                            {
                                "camera": "front_door",
                                "message": "Package arrived",
                                "job_id": "vlm-1",
                            }
                        ),
                    )
                    self.assertTrue(delivered_event.wait(timeout=3.0))

                    # Replay cameras are ignored
                    delivered_event.clear()
                    client.publish(
                        "camera_monitoring",
                        json.dumps(
                            {
                                "camera": "_replay_front_door",
                                "message": "Replay alert",
                                "job_id": "vlm-replay",
                            }
                        ),
                    )
                    time.sleep(0.1)
                    self.assertFalse(delivered_event.is_set())
                finally:
                    client.stop()

    def test_app_init_dispatcher_unconditionally_attaches_client(self) -> None:
        for notify_enabled in (False, True):
            with self.subTest(notify_enabled=notify_enabled):
                cfg = _minimal_config(notify_enabled=notify_enabled)
                app_obj = FrigateApp.__new__(FrigateApp)
                app_obj.config_holder = MagicMock(config=cfg)
                app_obj.stop_event = threading.Event()
                app_obj.inter_config_updater = MagicMock()
                app_obj.onvif_controller = MagicMock()
                app_obj.ptz_metrics = {}
                app_obj.inter_process_communicator = MagicMock()

                mock_wp = MagicMock(spec=WebPushClient)
                mock_notify = MagicMock(spec=FalconNotifyClient)
                with (
                    patch("frigate.app.WebPushClient", return_value=mock_wp) as wp_cls,
                    patch(
                        "frigate.app.FalconNotifyClient", return_value=mock_notify
                    ) as fn_cls,
                    patch("frigate.app.WebSocketClient"),
                    patch("frigate.comms.dispatcher.CameraActivityManager"),
                    patch("frigate.comms.dispatcher.AudioActivityManager"),
                ):
                    app_obj.init_dispatcher()

                if notify_enabled:
                    wp_cls.assert_called_once()
                    fn_cls.assert_called_once_with(
                        cfg, app_obj.stop_event, web_push_client=mock_wp
                    )
                    self.assertIs(app_obj.dispatcher.web_push_client, mock_wp)
                else:
                    wp_cls.assert_not_called()
                    fn_cls.assert_called_once_with(
                        cfg, app_obj.stop_event, web_push_client=None
                    )
                    self.assertIsNone(app_obj.dispatcher.web_push_client)

                self.assertIs(app_obj.dispatcher.falcon_notify_client, mock_notify)
                self.assertIn(mock_notify, app_obj.dispatcher.comms)

    def test_swap_runtime_config_updates_notify_client(self) -> None:
        cfg1 = _minimal_config()
        cfg2 = _minimal_config(timezone="Asia/Shanghai", active_profile="night")
        sub = MagicMock()
        sub.check_for_update.return_value = (None, None)
        client = FalconNotifyClient(
            cfg1,
            threading.Event(),
            config_subscriber_factory=lambda: sub,
        )
        try:
            with (
                patch("frigate.comms.dispatcher.CameraActivityManager"),
                patch("frigate.comms.dispatcher.AudioActivityManager"),
                patch("frigate.comms.dispatcher.RuntimeStatePersistence"),
            ):
                dispatcher = Dispatcher(cfg1, MagicMock(), MagicMock(), {}, [client])
            fake_app = MagicMock(
                config_holder=MagicMock(),
                genai_manager=MagicMock(),
                profile_manager=None,
                stats_emitter=None,
                dispatcher=dispatcher,
            )
            swap_runtime_config(fake_app, cfg2)
            self.assertIs(client.config, cfg2)
            self.assertIs(client.engine.config, cfg2)
        finally:
            client.stop()

    def test_unchanged_update_trigger_actions_rate_limited_logs_and_startup_backoff(
        self,
    ) -> None:
        cfg = _minimal_config()
        cfg.cameras["front_door"].semantic_search.triggers = {
            "sub_only": TriggerConfig(
                enabled=True,
                type=TriggerType.DESCRIPTION,
                data="delivery truck",
                actions=[TriggerAction.SUB_LABEL],
            ),
            "notify_me": TriggerConfig(
                enabled=True,
                type=TriggerType.DESCRIPTION,
                data="package",
                actions=[TriggerAction.NOTIFICATION],
            ),
            "disabled_trig": TriggerConfig(
                enabled=False,
                type=TriggerType.DESCRIPTION,
                data="cat",
                actions=[TriggerAction.NOTIFICATION],
            ),
        }

        mono_val = [10.0]
        sub_calls = [0]

        class _FlakySubscriber:
            def check_for_update(self) -> tuple[str | None, Any]:
                sub_calls[0] += 1
                raise RuntimeError("zmq error")

            def stop(self) -> None:
                pass

        reload_attempts = [0]
        reload_ready = threading.Event()

        def _fake_load() -> tuple[dict[str, Any], list[Any]]:
            reload_attempts[0] += 1
            if reload_attempts[0] < 3:
                raise DatabaseError("db not ready")
            reload_ready.set()
            return {}, []

        # 1. Startup DB reload failure retries cleanly with backoff until DB recovers.
        noop_sub = MagicMock()
        noop_sub.check_for_update.return_value = (None, None)
        with patch(
            "frigate.notifications.engine._load_snapshot_sync",
            side_effect=_fake_load,
        ):
            startup_client = FalconNotifyClient(
                cfg,
                threading.Event(),
                config_poll_interval=0.05,
                config_subscriber_factory=lambda: noop_sub,
            )
            try:
                self.assertTrue(reload_ready.wait(timeout=2.0))
                self.assertGreaterEqual(reload_attempts[0], 3)
            finally:
                startup_client.stop()

        # 2. Message filters and rate-limited drop / subscriber error warnings.
        with self.assertLogs(
            "frigate.notifications.client", level="WARNING"
        ) as captured_logs:
            with patch(
                "frigate.notifications.engine._load_snapshot_sync",
                return_value=({}, []),
            ):
                client = FalconNotifyClient(
                    cfg,
                    threading.Event(),
                    max_queue_size=1,
                    config_poll_interval=0.03,
                    config_subscriber_factory=_FlakySubscriber,
                    warning_log_interval_seconds=60.0,
                    monotonic_clock=lambda: mono_val[0],
                )
                try:
                    deadline = time.time() + 2.0
                    while sub_calls[0] < 3 and time.time() < deadline:
                        time.sleep(0.02)
                    self.assertGreaterEqual(sub_calls[0], 3)

                    # Unchanged review "update" is ignored; upgraded "update" builds with review_stage="update".
                    unchanged_payload = json.dumps(
                        {
                            "type": "update",
                            "before": {
                                "severity": "alert",
                                "data": {
                                    "objects": ["person"],
                                    "zones": ["porch"],
                                    "sub_labels": [],
                                    "audio": [],
                                },
                            },
                            "after": {
                                "id": "rev-u1",
                                "camera": "front_door",
                                "severity": "alert",
                                "data": {
                                    "objects": ["person"],
                                    "zones": ["porch"],
                                    "sub_labels": [],
                                    "audio": [],
                                },
                            },
                        }
                    )
                    upgraded_payload = json.dumps(
                        {
                            "type": "update",
                            "before": {
                                "severity": "alert",
                                "data": {"objects": ["person"], "zones": []},
                            },
                            "after": {
                                "id": "rev-u2",
                                "camera": "front_door",
                                "severity": "alert",
                                "data": {"objects": ["person", "package"], "zones": []},
                            },
                        }
                    )
                    from frigate.notifications.client import _build_message_from_event

                    self.assertIsNone(
                        _build_message_from_event(
                            "reviews", unchanged_payload, cfg, now=1.0
                        )
                    )
                    built_upd = _build_message_from_event(
                        "reviews", upgraded_payload, cfg, now=1.0
                    )
                    self.assertIsNotNone(built_upd)
                    assert built_upd is not None
                    self.assertEqual(built_upd.review_stage, "update")

                    # Trigger actions check: only triggers containing "notification" emit.
                    for trig_name, expected in (
                        ("sub_only", False),
                        ("disabled_trig", False),
                        ("notify_me", True),
                    ):
                        msg = _build_message_from_event(
                            "triggers",
                            json.dumps(
                                {
                                    "name": trig_name,
                                    "camera": "front_door",
                                    "event_id": "ev-t",
                                }
                            ),
                            cfg,
                            now=1.0,
                        )
                        self.assertEqual(msg is not None, expected, trig_name)

                    # Drop-warning rate limiting: 4 drops within 1s emit 1 warning;
                    # advancing monotonic clock beyond 60s emits a second warning.
                    with patch.object(client, "_signal_wakeup"):
                        for i in range(5):
                            client.publish("reviews", unchanged_payload)
                        mono_val[0] += 61.0
                        client.publish("reviews", unchanged_payload)
                finally:
                    client.stop()

        drop_warnings = [
            rec for rec in captured_logs.output if "Notification queue full" in rec
        ]
        sub_warnings = [
            rec
            for rec in captured_logs.output
            if "Failed polling notification config subscriber" in rec
        ]
        self.assertEqual(len(drop_warnings), 2)
        self.assertEqual(len(sub_warnings), 1)


class TestNotifyActionEndpoints(BaseTestHttp):
    def setUp(self) -> None:
        super().setUp(NOTIFY_MODELS)
        self.key = _new_key()
        env = _env_key(self.key)
        env.__enter__()
        self.addCleanup(env.__exit__, None, None, None)
        self.app = self.create_app()

    def client(self) -> AuthTestClient:
        return AuthTestClient(self.app)

    def _create_channel(
        self, client: TestClient, channel_type: str = "webhook", **config: Any
    ) -> dict[str, Any]:
        resp = client.post(
            CHANNELS_URL,
            json={
                "name": f"{channel_type} ch",
                "channel_type": channel_type,
                "config": config,
            },
        )
        self.assertEqual(resp.status_code, 201, resp.text)
        return resp.json()

    def test_channel_test_endpoint_success_ssrf_failure_404_and_409(self) -> None:
        with self.client() as client:
            # 404 on missing channel
            self.assertEqual(
                client.post(f"{CHANNELS_URL}/missing/test").status_code, 404
            )

            # SSRF-blocked target returns 200 with success=False and records delivery
            ssrf_ch = self._create_channel(
                client, "webhook", url="http://127.0.0.1:5000/internal"
            )
            ssrf_resp = client.post(f"{CHANNELS_URL}/{ssrf_ch['id']}/test")
            self.assertEqual(ssrf_resp.status_code, 200, ssrf_resp.text)
            body = ssrf_resp.json()
            self.assertFalse(body["success"])
            self.assertEqual(body["status"], "failed")
            self.assertIsNone(body["http_status"])
            self.assertIn("blocked", body["error_message"].lower())

            row = FvNotifyDelivery.get_by_id(body["delivery_id"])
            self.assertTrue(row.is_test)
            self.assertEqual(row.status, "failed")
            self.assertEqual(row.channel_id, ssrf_ch["id"])

            # 200 with success=True when sender succeeds
            ok_ch = self._create_channel(
                client,
                "webhook",
                url="https://hooks.example/ok",
                secret="secret-do-not-leak",
            )
            with patch(
                "frigate.api.falconview_notify.send_channel_notification",
                return_value=SendResult(
                    success=True, status="success", http_status=200, duration_ms=12
                ),
            ):
                ok_resp = client.post(f"{CHANNELS_URL}/{ok_ch['id']}/test")
            self.assertEqual(ok_resp.status_code, 200, ok_resp.text)
            ok_body = ok_resp.json()
            self.assertTrue(ok_body["success"])
            self.assertEqual(ok_body["status"], "success")
            self.assertEqual(ok_body["http_status"], 200)
            self.assertTrue(FvNotifyDelivery.get_by_id(ok_body["delivery_id"]).is_test)

            # 409 when stored secrets cannot be decrypted
            with (
                _env_key(_new_key()),
                self.assertLogs("frigate.api.falconview_notify", level="WARNING"),
            ):
                conflict_resp = client.post(f"{CHANNELS_URL}/{ok_ch['id']}/test")
            self.assertEqual(conflict_resp.status_code, 409)

    def test_history_retry_endpoint_cases(self) -> None:
        with self.client() as client:
            ch = self._create_channel(
                client, "webhook", url="https://hooks.example/retry"
            )
            failed_row = FvNotifyDelivery.create(
                id="deliv-failed",
                channel_id=ch["id"],
                channel_name=ch["name"],
                rule_id="rule-1",
                rule_name="Rule 1",
                event_id="ev-1",
                camera="front_door",
                summary="Person at front_door",
                status="failed",
                http_status=503,
                duration_ms=15,
                error_message="HTTP 503",
                is_test=False,
                created_at=100.0,
            )
            ok_row = FvNotifyDelivery.create(
                id="deliv-ok",
                channel_id=ch["id"],
                channel_name=ch["name"],
                status="success",
                http_status=200,
                duration_ms=10,
                created_at=200.0,
            )
            orphan_row = FvNotifyDelivery.create(
                id="deliv-orphan",
                channel_id="deleted-ch",
                channel_name="Deleted",
                status="failed",
                created_at=300.0,
            )

            self.assertEqual(
                client.post(f"{HISTORY_URL}/missing/retry").status_code, 404
            )
            self.assertEqual(
                client.post(f"{HISTORY_URL}/{ok_row.id}/retry").status_code, 400
            )
            self.assertEqual(
                client.post(f"{HISTORY_URL}/{orphan_row.id}/retry").status_code, 404
            )

            with patch(
                "frigate.api.falconview_notify.send_channel_notification",
                return_value=SendResult(
                    success=True, status="success", http_status=202, duration_ms=8
                ),
            ):
                retry_resp = client.post(f"{HISTORY_URL}/{failed_row.id}/retry")

            self.assertEqual(retry_resp.status_code, 200, retry_resp.text)
            retry_body = retry_resp.json()
            self.assertTrue(retry_body["success"])
            self.assertEqual(retry_body["status"], "success")
            self.assertEqual(retry_body["http_status"], 202)
            self.assertNotEqual(retry_body["delivery_id"], failed_row.id)

            new_row = FvNotifyDelivery.get_by_id(retry_body["delivery_id"])
            self.assertEqual(new_row.channel_id, ch["id"])
            self.assertEqual(new_row.rule_id, "rule-1")
            self.assertEqual(new_row.camera, "front_door")
            self.assertEqual(new_row.status, "success")
            self.assertFalse(new_row.is_test)
            # Original failed row remains intact
            self.assertEqual(FvNotifyDelivery.get_by_id(failed_row.id).status, "failed")

    def test_concurrent_test_and_retry_return_429(self) -> None:
        with self.client() as client:
            ch = self._create_channel(
                client, "webhook", url="https://hooks.example/concurrent"
            )
            failed_row = FvNotifyDelivery.create(
                id="deliv-concurrent",
                channel_id=ch["id"],
                channel_name=ch["name"],
                status="failed",
                created_at=100.0,
            )

            started = threading.Event()
            release = threading.Event()
            first_result: list[int] = []

            async def slow_send(**kwargs: Any) -> SendResult:
                started.set()
                await asyncio.to_thread(release.wait, 5.0)
                return SendResult(
                    success=True, status="success", http_status=200, duration_ms=10
                )

            def call_url(url: str) -> None:
                resp = client.post(url)
                first_result.append(resp.status_code)

            with patch(
                "frigate.api.falconview_notify.send_channel_notification",
                side_effect=slow_send,
            ):
                t = threading.Thread(
                    target=call_url, args=(f"{CHANNELS_URL}/{ch['id']}/test",)
                )
                t.start()
                self.assertTrue(started.wait(timeout=3.0))
                dup_test = client.post(f"{CHANNELS_URL}/{ch['id']}/test")
                self.assertEqual(dup_test.status_code, 429)
                self.assertEqual(dup_test.headers.get("Retry-After"), "1")
                release.set()
                t.join(timeout=3.0)
                self.assertEqual(first_result, [200])

                # Retrying after lock release succeeds, while concurrent retry returns 429
                started.clear()
                release.clear()
                first_result.clear()
                t2 = threading.Thread(
                    target=call_url, args=(f"{HISTORY_URL}/{failed_row.id}/retry",)
                )
                t2.start()
                self.assertTrue(started.wait(timeout=3.0))
                dup_retry = client.post(f"{HISTORY_URL}/{failed_row.id}/retry")
                self.assertEqual(dup_retry.status_code, 429)
                self.assertEqual(dup_retry.headers.get("Retry-After"), "1")
                release.set()
                t2.join(timeout=3.0)
                self.assertEqual(first_result, [200])

    def test_mute_endpoints_with_fallback_and_mounted_client(self) -> None:
        # 1. Fallback tracker when FalconNotifyClient is not mounted
        with self.client() as client:
            initial = client.get(MUTE_URL)
            self.assertEqual(initial.status_code, 200)
            self.assertFalse(initial.json()["muted_all"])
            self.assertEqual(initial.json()["cameras"], {})

            # Validation errors
            for bad in (
                {"duration_minutes": 0},
                {"duration_minutes": 10081},
                {"duration_minutes": True},
                {"camera": "", "duration_minutes": 10},
                {"camera": "   ", "duration_minutes": 10},
            ):
                self.assertEqual(client.post(MUTE_URL, json=bad).status_code, 422, bad)

            m_cam = client.post(
                MUTE_URL, json={"camera": "front_door", "duration_minutes": 30}
            )
            self.assertEqual(m_cam.status_code, 200)
            self.assertIn("front_door", m_cam.json()["cameras"])

            m_all = client.post(MUTE_URL, json={"duration_minutes": 15})
            self.assertEqual(m_all.status_code, 200)
            self.assertTrue(m_all.json()["muted_all"])

            # Clear single camera leaves global mute intact
            d_one = client.delete(MUTE_URL, params={"camera": "front_door"})
            self.assertEqual(d_one.status_code, 200)
            self.assertEqual(d_one.json()["cameras"], {})
            self.assertTrue(d_one.json()["muted_all"])

            # Clear all mutes
            d_all = client.delete(MUTE_URL)
            self.assertEqual(d_all.status_code, 200)
            self.assertFalse(d_all.json()["muted_all"])
            self.assertEqual(d_all.json()["mutes"], [])

        # 2. Mounted FalconNotifyClient shares its live MuteTracker with the API
        sub = MagicMock()
        sub.check_for_update.return_value = (None, None)
        notify_client = FalconNotifyClient(
            _minimal_config(),
            threading.Event(),
            config_subscriber_factory=lambda: sub,
        )
        try:
            self.app.dispatcher = MagicMock(
                falcon_notify_client=notify_client,
                web_push_client=None,
            )
            with self.client() as client:
                resp = client.post(
                    MUTE_URL, json={"camera": "front_door", "duration_minutes": 60}
                )
                self.assertEqual(resp.status_code, 200)
                self.assertTrue(notify_client.mute_tracker.is_muted("front_door"))
                self.assertFalse(notify_client.mute_tracker.is_muted("back_yard"))

                client.delete(MUTE_URL, params={"camera": "front_door"})
                self.assertFalse(notify_client.mute_tracker.is_muted("front_door"))
        finally:
            notify_client.stop()

    def test_action_parity_scenario_sqlite(self) -> None:
        with self.client() as client:
            results = _run_action_parity_scenario(client)
        statuses = {step: status for step, status, _ in results}
        self.assertEqual(statuses["test ok"], 200)
        self.assertEqual(statuses["test ssrf"], 200)
        self.assertEqual(statuses["test missing"], 404)
        self.assertEqual(statuses["retry ok"], 200)
        self.assertEqual(statuses["unmute all"], 200)


def _run_action_parity_scenario(client: TestClient) -> list[tuple[str, int, str]]:
    results: list[tuple[str, int, str]] = []

    def record(step: str, resp: Any) -> Any:
        results.append((step, resp.status_code, json.dumps(resp.json())))
        return resp.json()

    ch = record(
        "create webhook",
        client.post(
            CHANNELS_URL,
            json={
                "name": "parity hook",
                "channel_type": "webhook",
                "config": {
                    "url": "https://hooks.example/parity",
                    "secret": "parity-secret",
                },
            },
        ),
    )
    ssrf_ch = record(
        "create ssrf webhook",
        client.post(
            CHANNELS_URL,
            json={
                "name": "ssrf hook",
                "channel_type": "webhook",
                "config": {"url": "http://127.0.0.1:5000/hook"},
            },
        ),
    )

    with patch(
        "frigate.api.falconview_notify.send_channel_notification",
        return_value=SendResult(
            success=True, status="success", http_status=200, duration_ms=10
        ),
    ):
        record("test ok", client.post(f"{CHANNELS_URL}/{ch['id']}/test"))

    test_fail = record("test ssrf", client.post(f"{CHANNELS_URL}/{ssrf_ch['id']}/test"))
    record("test missing", client.post(f"{CHANNELS_URL}/missing/test"))

    with patch(
        "frigate.api.falconview_notify.send_channel_notification",
        return_value=SendResult(
            success=True, status="success", http_status=202, duration_ms=12
        ),
    ):
        record(
            "retry ok",
            client.post(f"{HISTORY_URL}/{test_fail['delivery_id']}/retry"),
        )

    record("mute get empty", client.get(MUTE_URL))
    record(
        "mute camera",
        client.post(MUTE_URL, json={"camera": "front_door", "duration_minutes": 15}),
    )
    record("mute all", client.post(MUTE_URL, json={"duration_minutes": 30}))
    record("unmute camera", client.delete(MUTE_URL, params={"camera": "front_door"}))
    record("unmute all", client.delete(MUTE_URL))
    return results


if os.environ.get("FRIGATE_TEST_DB_URL"):
    from frigate.test.test_postgres_integration import (
        MODELS as PG_MODELS,
    )
    from frigate.test.test_postgres_integration import (
        PostgresTestCase,
        _restore_frigate_json_fields,
    )

    class TestNotifyEngineRealPostgres(PostgresTestCase):
        """Verify engine DB operations and action endpoints on PostgreSQL 16."""

        CONFIG = {
            "mqtt": {"host": "mqtt"},
            "cameras": {
                "front_door": {
                    "ffmpeg": {
                        "inputs": [
                            {"path": "rtsp://10.0.0.1:554/video", "roles": ["detect"]}
                        ]
                    },
                    "detect": {"height": 1080, "width": 1920, "fps": 5},
                }
            },
        }

        def setUp(self) -> None:
            super().setUp()
            env = _env_key(_new_key())
            env.__enter__()
            self.addCleanup(env.__exit__, None, None, None)

        def _run_parity(self, database: Any) -> list[tuple[str, int, str]]:
            database.bind(NOTIFY_MODELS)
            app = create_fastapi_app(
                FrigateConfig(**self.CONFIG),
                database,
                None,
                None,
                None,
                None,
                None,
                None,
                MagicMock(),
                DebugReplayManager(),
                enforce_default_admin=False,
            )
            import itertools

            ids = (f"00000000-0000-4000-9000-{n:012d}" for n in itertools.count(1))
            clock = itertools.count(1_735_689_600.25, 0.5)
            with (
                patch(
                    "frigate.api.falconview_notify.uuid",
                    MagicMock(uuid4=MagicMock(side_effect=lambda: next(ids))),
                ),
                patch(
                    "frigate.api.falconview_notify.time",
                    MagicMock(time=MagicMock(side_effect=lambda: next(clock))),
                ),
                AuthTestClient(app) as client,
            ):
                results = _run_action_parity_scenario(client)

            # Normalize duration_ms on SSRF failure which includes live timer ms
            normalized: list[tuple[str, int, str]] = []
            for step, code, text in results:
                payload = json.loads(text)
                if (
                    isinstance(payload, dict)
                    and "duration_ms" in payload
                    and step == "test ssrf"
                ):
                    payload["duration_ms"] = 0
                normalized.append((step, code, json.dumps(payload)))
            return normalized

        def test_sqlite_and_postgresql_action_parity(self) -> None:
            with tempfile.TemporaryDirectory() as tmp:
                from frigate.config.database import DatabaseConfig
                from frigate.db.maintenance import run_migrations

                path = os.path.join(tmp, "frigate.db")
                run_migrations(DatabaseConfig(path=path))
                sqlite_db = SqliteQueueDatabase(path)
                try:
                    sqlite_results = self._run_parity(sqlite_db)
                finally:
                    sqlite_db.stop()
                    _restore_frigate_json_fields()
                    self.db.bind(PG_MODELS)

            # Release the connection checked out by PostgresTestCase.setUp()
            self.db.close()
            self.assertEqual(len(self.db._in_use), 0)
            pg_results = self._run_parity(self.db)
            self.assertEqual(sqlite_results, pg_results)
            self.assertEqual(len(self.db._in_use), 0)

        def test_async_engine_reload_and_delivery_releases_pg_pool(self) -> None:
            self.db.bind(NOTIFY_MODELS)
            ch = FvNotifyChannel.create(
                id="pg-ch-1",
                name="PG Hook",
                channel_type="webhook",
                enabled=True,
                config={"url": "https://hooks.example/pg", "headers": {}},
                secrets_encrypted=encrypt_secrets({"secret": "pg-sec"}),
                created_at=1.0,
                updated_at=1.0,
            )
            FvNotifyRule.create(
                id="pg-rule-1",
                name="PG Rule",
                enabled=True,
                cameras=["front_door"],
                zones=[],
                labels=["person"],
                severity="alert",
                days=[0, 1, 2, 3, 4, 5, 6],
                time_from="00:00",
                time_to="24:00",
                quiet_enabled=False,
                quiet_from="23:00",
                quiet_to="06:30",
                profiles=[],
                channel_ids=[ch.id],
                cooldown_seconds=0,
                media_mode="snapshot",
                created_at=1.0,
                updated_at=1.0,
            )
            self.db.close()

            engine = NotificationEngine(FrigateConfig(**self.CONFIG))

            async def run() -> None:
                await engine.reload_from_db()
                async with create_ssrf_session() as session:
                    with patch(
                        "frigate.notifications.engine.send_channel_notification",
                        return_value=SendResult(
                            success=True, status="success", http_status=200
                        ),
                    ):
                        res = await engine.process_message(
                            session,
                            NotificationMessage(
                                title="PG Alert",
                                summary="Person at front_door",
                                camera="front_door",
                                event_id="pg-ev-1",
                                severity="alert",
                                labels=("person",),
                            ),
                        )
                        self.assertEqual(len(res), 1)
                        self.assertTrue(res[0][2].success)

            asyncio.run(run())
            self.assertEqual(len(self.db._in_use), 0)
            row = FvNotifyDelivery.get()
            self.assertEqual(row.channel_id, "pg-ch-1")
            self.assertEqual(row.rule_id, "pg-rule-1")
            self.assertEqual(row.status, "success")
            self.db.close()


if __name__ == "__main__":
    logging.basicConfig(level=logging.WARNING)
    unittest.main()
