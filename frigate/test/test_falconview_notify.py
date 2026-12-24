"""Tests for the FalconView secret store and the notification CRUD API."""

import itertools
import json
import logging
import os
import stat
import tempfile
import unittest
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any
from unittest.mock import MagicMock, patch

import zmq
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from playhouse.sqliteq import SqliteQueueDatabase

from frigate.api import falconview_notify
from frigate.api.fastapi_app import create_fastapi_app
from frigate.config import FrigateConfig
from frigate.const import REDACTED_CREDENTIAL_SENTINEL as SENTINEL
from frigate.debug_replay import DebugReplayManager
from frigate.models import FvNotifyChannel, FvNotifyDelivery, FvNotifyRule
from frigate.test.http_api.base_http_test import AuthTestClient, BaseTestHttp
from frigate.util import secrets as secrets_module
from frigate.util.secrets import (
    SECRET_KEY_ENV,
    SecretKeyError,
    decrypt_secrets,
    encrypt_secrets,
    load_or_create_fernet,
    mask_secrets,
    merge_secrets,
)

NOTIFY_MODELS = [FvNotifyChannel, FvNotifyRule, FvNotifyDelivery]
CHANNELS_URL = "/falconview/notifications/channels"
RULES_URL = "/falconview/notifications/rules"
HISTORY_URL = "/falconview/notifications/history"
TOPIC = "config/fv_notify"

# channel type: (submitted config, expected masked config, expected stored secrets)
CHANNEL_CASES: dict[str, tuple[dict[str, Any], dict[str, Any], dict[str, str]]] = {
    "webhook": (
        {
            "url": "https://ha.home.lan/api/webhook/front",
            "headers": {"X-B": "2", "X-A": "1"},
            "secret": "webhook-signing-secret",
            "auth_header": "Bearer webhook-token",
        },
        {
            "url": "https://ha.home.lan/api/webhook/front",
            "headers": {"X-A": "1", "X-B": "2"},
            "secret": SENTINEL,
            "auth_header": SENTINEL,
        },
        {
            "secret": "webhook-signing-secret",
            "auth_header": "Bearer webhook-token",
        },
    ),
    "feishu": (
        {
            "url": "https://open.feishu.cn/open-apis/bot/v2/hook/feishu-hook-id",
            "secret": "feishu-sign-secret",
        },
        {"url": SENTINEL, "secret": SENTINEL},
        {
            "url": "https://open.feishu.cn/open-apis/bot/v2/hook/feishu-hook-id",
            "secret": "feishu-sign-secret",
        },
    ),
    "wecom": (
        {"url": "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=wecom-key"},
        {"url": SENTINEL},
        {"url": "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=wecom-key"},
    ),
    "telegram": (
        {"bot_token": "123456:telegram-bot-token", "chat_id": "-1001234567890"},
        {"chat_id": "-1001234567890", "bot_token": SENTINEL},
        {"bot_token": "123456:telegram-bot-token"},
    ),
    "bark": (
        {"device_key": "bark-device-key"},
        {"server_url": "https://api.day.app", "device_key": SENTINEL},
        {"device_key": "bark-device-key"},
    ),
    "email": (
        {
            "smtp_host": "smtp.home.lan",
            "username": "nvr@home.lan",
            "to_addrs": ["family@home.lan"],
            "password": "smtp-password",
        },
        {
            "smtp_host": "smtp.home.lan",
            "smtp_port": 465,
            "use_tls": True,
            "username": "nvr@home.lan",
            "from_addr": None,
            "to_addrs": ["family@home.lan"],
            "password": SENTINEL,
        },
        {"password": "smtp-password"},
    ),
    "webpush": ({}, {"target_users": []}, {}),
}

CHANNEL_KEYS = {
    "id",
    "name",
    "channel_type",
    "enabled",
    "config",
    "has_secrets",
    "created_at",
    "updated_at",
}
RULE_KEYS = {
    "id",
    "name",
    "enabled",
    "cameras",
    "zones",
    "labels",
    "severity",
    "days",
    "time_from",
    "time_to",
    "quiet_enabled",
    "quiet_from",
    "quiet_to",
    "profiles",
    "channel_ids",
    "cooldown_seconds",
    "media_mode",
    "created_at",
    "updated_at",
}
DELIVERY_KEYS = {
    "id",
    "channel_id",
    "channel_name",
    "rule_id",
    "rule_name",
    "event_id",
    "camera",
    "summary",
    "status",
    "http_status",
    "duration_ms",
    "error_message",
    "is_test",
    "created_at",
}


def _new_key() -> str:
    return Fernet.generate_key().decode()


@contextmanager
def _env_key(key: str | None) -> Iterator[None]:
    with patch.dict(os.environ, {}, clear=False):
        os.environ.pop(SECRET_KEY_ENV, None)

        if key is not None:
            os.environ[SECRET_KEY_ENV] = key

        yield


class TestSecretKeyStore(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.key_path = os.path.join(self.tmp.name, "nested", "dir", ".fv_secret.key")
        env = _env_key(None)
        env.__enter__()
        self.addCleanup(env.__exit__, None, None, None)

    def _mode(self) -> int:
        return stat.S_IMODE(os.stat(self.key_path).st_mode)

    def test_creates_a_0600_key_file_and_reuses_it(self) -> None:
        with self.assertLogs("frigate.util.secrets", level="INFO") as logs:
            first = load_or_create_fernet(self.key_path)

        self.assertTrue(os.path.exists(self.key_path))
        self.assertEqual(self._mode(), 0o600)

        with open(self.key_path, "rb") as f:
            key = f.read().strip()

        Fernet(key)
        self.assertNotIn(key.decode(), "\n".join(logs.output))

        token = first.encrypt(b"payload")
        self.assertEqual(
            load_or_create_fernet(self.key_path).decrypt(token), b"payload"
        )

        with open(self.key_path, "rb") as f:
            self.assertEqual(f.read().strip(), key)

    def test_key_file_is_0600_with_a_permissive_umask(self) -> None:
        previous = os.umask(0)

        try:
            load_or_create_fernet(self.key_path)
        finally:
            os.umask(previous)

        self.assertEqual(self._mode(), 0o600)

    def test_wide_existing_key_file_is_restricted(self) -> None:
        os.makedirs(os.path.dirname(self.key_path))

        with open(self.key_path, "wb") as f:
            f.write(Fernet.generate_key())

        os.chmod(self.key_path, 0o644)

        with self.assertLogs("frigate.util.secrets", level="WARNING"):
            load_or_create_fernet(self.key_path)

        self.assertEqual(self._mode(), 0o600)

    def test_concurrent_creation_reads_the_existing_key(self) -> None:
        os.makedirs(os.path.dirname(self.key_path))
        key = Fernet.generate_key()

        with open(self.key_path, "wb") as f:
            f.write(key)

        os.chmod(self.key_path, 0o600)
        token = Fernet(key).encrypt(b"x")

        # another process created the file between the check and os.open
        with patch.object(secrets_module.os.path, "exists", return_value=False):
            fernet = load_or_create_fernet(self.key_path)

        self.assertEqual(fernet.decrypt(token), b"x")

        with open(self.key_path, "rb") as f:
            self.assertEqual(f.read(), key)

    def test_empty_key_file_is_an_error(self) -> None:
        os.makedirs(os.path.dirname(self.key_path))
        open(self.key_path, "wb").close()
        os.chmod(self.key_path, 0o600)

        with (
            patch.object(secrets_module, "_KEY_READ_ATTEMPTS", 2),
            patch.object(secrets_module, "_KEY_READ_INTERVAL", 0),
            self.assertRaises(SecretKeyError),
        ):
            load_or_create_fernet(self.key_path)

    def test_environment_key_takes_precedence(self) -> None:
        file_fernet = load_or_create_fernet(self.key_path)
        env_key = _new_key()

        with _env_key(f"  {env_key}\n"):
            token = encrypt_secrets({"password": "pw"}, self.key_path)
            self.assertEqual(decrypt_secrets(token, self.key_path), {"password": "pw"})

        self.assertEqual(
            Fernet(env_key.encode()).decrypt(token.encode()), b'{"password":"pw"}'
        )

        with self.assertRaises(Exception):
            file_fernet.decrypt(token.encode())

    def test_blank_environment_key_falls_back_to_the_file(self) -> None:
        with _env_key("   "):
            token = encrypt_secrets({"a": "b"}, self.key_path)

        self.assertTrue(os.path.exists(self.key_path))
        self.assertEqual(decrypt_secrets(token, self.key_path), {"a": "b"})

    def test_invalid_environment_key_does_not_leak(self) -> None:
        bad = "not-a-valid-fernet-key-value-1234567890"

        with _env_key(bad), self.assertRaises(SecretKeyError) as ctx:
            load_or_create_fernet(self.key_path)

        self.assertNotIn(bad, str(ctx.exception))
        self.assertIsNone(ctx.exception.__cause__)
        self.assertTrue(ctx.exception.__suppress_context__)
        self.assertFalse(os.path.exists(self.key_path))

    def test_invalid_key_file_does_not_leak(self) -> None:
        os.makedirs(os.path.dirname(self.key_path))
        bad = "corrupted-key-file-contents"

        with open(self.key_path, "w") as f:
            f.write(bad)

        os.chmod(self.key_path, 0o600)

        with self.assertRaises(SecretKeyError) as ctx:
            load_or_create_fernet(self.key_path)

        self.assertNotIn(bad, str(ctx.exception))
        self.assertIsNone(ctx.exception.__cause__)

    def test_round_trip(self) -> None:
        secrets = {"password": 'p@ss "word"', "token": "密钥"}
        token = encrypt_secrets(secrets, self.key_path)

        self.assertNotIn("p@ss", token)
        self.assertEqual(decrypt_secrets(token, self.key_path), secrets)

    def test_empty_secrets_are_not_encrypted(self) -> None:
        self.assertEqual(encrypt_secrets({}, self.key_path), "")
        self.assertEqual(encrypt_secrets({"a": "", "b": ""}, self.key_path), "")
        self.assertEqual(decrypt_secrets("", self.key_path), {})
        # nothing to encrypt, so no key file is needed
        self.assertFalse(os.path.exists(self.key_path))

        token = encrypt_secrets({"a": "", "b": "x"}, self.key_path)
        self.assertEqual(decrypt_secrets(token, self.key_path), {"b": "x"})

    def test_non_string_secret_is_rejected(self) -> None:
        with self.assertRaises(TypeError):
            encrypt_secrets({"port": 5}, self.key_path)  # type: ignore[dict-item]

    def test_bad_token_does_not_leak(self) -> None:
        load_or_create_fernet(self.key_path)

        for token in ("gAAAAABgarbage-token-value", "ééé", "x" * 200):
            with self.assertRaises(SecretKeyError) as ctx:
                decrypt_secrets(token, self.key_path)

            self.assertNotIn(token, str(ctx.exception))
            self.assertIsNone(ctx.exception.__cause__)

    def test_token_from_another_key_is_rejected(self) -> None:
        with _env_key(_new_key()):
            token = encrypt_secrets({"password": "pw"})

        with self.assertRaises(SecretKeyError) as ctx:
            decrypt_secrets(token, self.key_path)

        self.assertNotIn("pw", str(ctx.exception))

    def test_token_with_unexpected_payload_is_rejected(self) -> None:
        fernet = load_or_create_fernet(self.key_path)

        for payload in (b"[1, 2]", b'{"a": 1}', b"not json", b"\xff\xfe"):
            token = fernet.encrypt(payload).decode()

            with self.assertRaises(SecretKeyError):
                decrypt_secrets(token, self.key_path)

    def test_mask_secrets(self) -> None:
        self.assertEqual(
            mask_secrets(
                {"url": "https://x", "secret": "", "other": "kept-out"},
                ("url", "secret", "missing"),
            ),
            {"url": SENTINEL},
        )

    def test_merge_secrets(self) -> None:
        existing = {"a": "old-a", "b": "old-b", "c": "old-c", "d": "old-d"}
        incoming = {
            "b": SENTINEL,
            "c": None,
            "d": "",
            "e": "new-e",
            "ignored": "not a secret field",
        }

        self.assertEqual(
            merge_secrets(existing, incoming, ("a", "b", "c", "d", "e", "f")),
            {"a": "old-a", "b": "old-b", "e": "new-e"},
        )
        self.assertEqual(
            merge_secrets(existing, {"a": "new-a"}, ("a",)), {"a": "new-a"}
        )
        self.assertEqual(merge_secrets({}, {"a": SENTINEL}, ("a",)), {})

        with self.assertRaises(ValueError) as ctx:
            merge_secrets(existing, {"a": 12345}, ("a",))

        self.assertNotIn("12345", str(ctx.exception))


class NotifyHttpTestCase(BaseTestHttp):
    def setUp(self) -> None:
        super().setUp(NOTIFY_MODELS)
        self.minimal_config["auth"] = {"roles": {"limited": ["front_door"]}}
        self.key = _new_key()
        env = _env_key(self.key)
        env.__enter__()
        self.addCleanup(env.__exit__, None, None, None)
        self.app = self.create_app()
        self.publisher = MagicMock()
        self.app.config_publisher = MagicMock(publisher=self.publisher)

    def client(self) -> AuthTestClient:
        return AuthTestClient(self.app)

    def create_channel(
        self, client: TestClient, channel_type: str = "telegram", **body: Any
    ) -> dict[str, Any]:
        payload = {
            "name": body.pop("name", f"{channel_type} channel"),
            "channel_type": channel_type,
            "config": body.pop("config", dict(CHANNEL_CASES[channel_type][0])),
            **body,
        }
        resp = client.post(CHANNELS_URL, json=payload)
        self.assertEqual(resp.status_code, 201, resp.text)
        return resp.json()

    def create_rule(self, client: TestClient, **body: Any) -> dict[str, Any]:
        resp = client.post(RULES_URL, json={"name": "rule", **body})
        self.assertEqual(resp.status_code, 201, resp.text)
        return resp.json()

    def stored_secrets(self, channel_id: str) -> dict[str, str]:
        row = FvNotifyChannel.get_by_id(channel_id)
        return decrypt_secrets(row.secrets_encrypted)

    def assert_422(self, resp: Any, loc: list[Any] | None = None) -> None:
        self.assertEqual(resp.status_code, 422, resp.text)

        if loc is not None:
            locs = [item["loc"] for item in resp.json()["detail"]]
            self.assertIn(loc, locs, resp.text)


class TestNotifyChannels(NotifyHttpTestCase):
    def test_create_and_read_every_channel_type(self) -> None:
        with self.client() as client:
            for channel_type, (config, masked, secrets) in CHANNEL_CASES.items():
                with self.subTest(channel_type=channel_type):
                    body = self.create_channel(client, channel_type)

                    self.assertEqual(set(body), CHANNEL_KEYS)
                    self.assertEqual(body["channel_type"], channel_type)
                    self.assertTrue(body["enabled"])
                    self.assertEqual(body["config"], masked)
                    self.assertEqual(body["has_secrets"], bool(secrets))
                    self.assertIsInstance(body["created_at"], float)
                    self.assertEqual(body["created_at"], body["updated_at"])

                    fetched = client.get(f"{CHANNELS_URL}/{body['id']}")
                    self.assertEqual(fetched.status_code, 200)
                    self.assertEqual(fetched.json(), body)

                    row = FvNotifyChannel.get_by_id(body["id"])
                    self.assertEqual(self.stored_secrets(body["id"]), secrets)
                    self.assertEqual(row.secrets_encrypted == "", not secrets)
                    self.assertFalse(set(row.config) & set(secrets))

                    for value in secrets.values():
                        self.assertNotIn(value, fetched.text)
                        self.assertNotIn(value, row.secrets_encrypted)
                        self.assertNotIn(value, json.dumps(row.config))

            listed = client.get(CHANNELS_URL)

        self.assertEqual(listed.status_code, 200)
        self.assertEqual(
            [c["channel_type"] for c in listed.json()], list(CHANNEL_CASES)
        )
        self.assertNotIn("secrets_encrypted", listed.text)

        for _, _, secrets in CHANNEL_CASES.values():
            for value in secrets.values():
                self.assertNotIn(value, listed.text)

    def test_unset_optional_secrets_are_null(self) -> None:
        with self.client() as client:
            body = self.create_channel(
                client, "webhook", config={"url": "http://192.168.1.10:8123/hook"}
            )

        self.assertEqual(
            body["config"],
            {
                "url": "http://192.168.1.10:8123/hook",
                "headers": {},
                "secret": None,
                "auth_header": None,
            },
        )
        self.assertFalse(body["has_secrets"])

    def test_values_are_normalized(self) -> None:
        with self.client() as client:
            body = self.create_channel(
                client,
                "email",
                name="  Mail  ",
                enabled=False,
                config={
                    "smtp_host": " smtp.home.lan ",
                    "smtp_port": 587,
                    "use_tls": False,
                    "username": "nvr",
                    "from_addr": "NVR <nvr@home.lan>",
                    "to_addrs": ["a@home.lan", "b@home.lan"],
                    "password": "pw",
                },
            )

        self.assertEqual(body["name"], "Mail")
        self.assertFalse(body["enabled"])
        self.assertEqual(body["config"]["smtp_host"], "smtp.home.lan")
        self.assertEqual(body["config"]["smtp_port"], 587)
        self.assertFalse(body["config"]["use_tls"])
        self.assertEqual(body["config"]["from_addr"], "NVR <nvr@home.lan>")

    def test_partial_update_keeps_secrets(self) -> None:
        with self.client() as client:
            channel = self.create_channel(client, "telegram")
            token = FvNotifyChannel.get_by_id(channel["id"]).secrets_encrypted

            resp = client.put(
                f"{CHANNELS_URL}/{channel['id']}",
                json={"name": "Duty", "enabled": False},
            )
            self.assertEqual(resp.status_code, 200, resp.text)
            self.assertEqual(resp.json()["name"], "Duty")
            self.assertFalse(resp.json()["enabled"])
            self.assertGreaterEqual(resp.json()["updated_at"], channel["updated_at"])
            # the config is untouched, so the token is not even re-encrypted
            self.assertEqual(
                FvNotifyChannel.get_by_id(channel["id"]).secrets_encrypted, token
            )

            resp = client.put(
                f"{CHANNELS_URL}/{channel['id']}", json={"config": {"chat_id": "-200"}}
            )
            self.assertEqual(resp.status_code, 200, resp.text)
            self.assertEqual(
                resp.json()["config"], {"chat_id": "-200", "bot_token": SENTINEL}
            )

            resp = client.put(
                f"{CHANNELS_URL}/{channel['id']}",
                json={"config": {"bot_token": SENTINEL, "chat_id": "-300"}},
            )
            self.assertEqual(resp.status_code, 200, resp.text)

        self.assertEqual(
            self.stored_secrets(channel["id"]),
            {"bot_token": "123456:telegram-bot-token"},
        )
        self.assertEqual(
            FvNotifyChannel.get_by_id(channel["id"]).config, {"chat_id": "-300"}
        )

    def test_replace_and_clear_secrets(self) -> None:
        with self.client() as client:
            channel = self.create_channel(client, "webhook")
            url = f"{CHANNELS_URL}/{channel['id']}"

            resp = client.put(url, json={"config": {"secret": "rotated-secret"}})
            self.assertEqual(resp.status_code, 200, resp.text)
            self.assertNotIn("rotated-secret", resp.text)
            self.assertEqual(
                self.stored_secrets(channel["id"]),
                {"secret": "rotated-secret", "auth_header": "Bearer webhook-token"},
            )

            resp = client.put(url, json={"config": {"secret": None}})
            self.assertEqual(resp.json()["config"]["secret"], None)
            self.assertEqual(resp.json()["config"]["auth_header"], SENTINEL)
            self.assertTrue(resp.json()["has_secrets"])

            resp = client.put(url, json={"config": {"auth_header": ""}})
            self.assertEqual(resp.status_code, 200, resp.text)
            self.assertFalse(resp.json()["has_secrets"])

        self.assertEqual(FvNotifyChannel.get_by_id(channel["id"]).secrets_encrypted, "")

    def test_clearing_a_required_secret_is_rejected(self) -> None:
        with self.client() as client:
            channel = self.create_channel(client, "telegram")
            url = f"{CHANNELS_URL}/{channel['id']}"

            for value in ("", None):
                resp = client.put(url, json={"config": {"bot_token": value}})
                self.assert_422(resp, ["body", "config", "bot_token"])

        self.assertEqual(
            self.stored_secrets(channel["id"]),
            {"bot_token": "123456:telegram-bot-token"},
        )

    def test_null_resets_a_setting_to_its_default(self) -> None:
        with self.client() as client:
            channel = self.create_channel(
                client,
                "bark",
                config={"server_url": "https://bark.home.lan", "device_key": "k"},
            )
            self.assertEqual(channel["config"]["server_url"], "https://bark.home.lan")

            resp = client.put(
                f"{CHANNELS_URL}/{channel['id']}", json={"config": {"server_url": None}}
            )

        self.assertEqual(resp.json()["config"]["server_url"], "https://api.day.app")
        self.assertEqual(self.stored_secrets(channel["id"]), {"device_key": "k"})

    def test_config_validation_errors(self) -> None:
        cases = [
            ("webhook", {"urll": "https://x"}, ["body", "config", "urll"]),
            ("webhook", {"url": "ftp://x/y"}, ["body", "config", "url"]),
            ("webhook", {"url": "https://"}, ["body", "config", "url"]),
            (
                "webhook",
                {"url": "https://x", "headers": {"X-A": "a\r\nInjected: 1"}},
                ["body", "config", "headers"],
            ),
            (
                "webhook",
                {"url": "https://x", "headers": {"Bad Name": "a"}},
                ["body", "config", "headers"],
            ),
            ("webhook", {"url": "https://x", "headers": {"X-A": 1}}, None),
            ("feishu", {}, ["body", "config", "url"]),
            ("feishu", {"url": "javascript:alert(1)"}, ["body", "config", "url"]),
            (
                "wecom",
                {"url": "https://x", "secret": "s"},
                ["body", "config", "secret"],
            ),
            ("telegram", {"bot_token": "t"}, ["body", "config", "chat_id"]),
            (
                "telegram",
                {"bot_token": "t", "chat_id": "  "},
                ["body", "config", "chat_id"],
            ),
            (
                "telegram",
                {"bot_token": "t", "chat_id": -100},
                ["body", "config", "chat_id"],
            ),
            ("telegram", {"chat_id": "1"}, ["body", "config", "bot_token"]),
            (
                "telegram",
                {"chat_id": "1", "bot_token": 123},
                ["body", "config", "bot_token"],
            ),
            ("bark", {"server_url": "https://x"}, ["body", "config", "device_key"]),
            (
                "bark",
                {"device_key": "k", "server_url": "x"},
                ["body", "config", "server_url"],
            ),
            (
                "email",
                {**CHANNEL_CASES["email"][0], "smtp_port": 0},
                ["body", "config", "smtp_port"],
            ),
            (
                "email",
                {**CHANNEL_CASES["email"][0], "smtp_port": 65536},
                ["body", "config", "smtp_port"],
            ),
            (
                "email",
                {**CHANNEL_CASES["email"][0], "smtp_port": "465"},
                ["body", "config", "smtp_port"],
            ),
            (
                "email",
                {**CHANNEL_CASES["email"][0], "use_tls": "yes"},
                ["body", "config", "use_tls"],
            ),
            (
                "email",
                {**CHANNEL_CASES["email"][0], "to_addrs": []},
                ["body", "config", "to_addrs"],
            ),
            (
                "email",
                {**CHANNEL_CASES["email"][0], "to_addrs": "a@b"},
                ["body", "config", "to_addrs"],
            ),
            (
                "email",
                {**CHANNEL_CASES["email"][0], "to_addrs": ["not-an-address"]},
                ["body", "config", "to_addrs", 0],
            ),
            (
                "email",
                {**CHANNEL_CASES["email"][0], "password": ""},
                ["body", "config", "password"],
            ),
            (
                "email",
                {**CHANNEL_CASES["email"][0], "smtp_host": ""},
                ["body", "config", "smtp_host"],
            ),
            ("webpush", {"target_users": "admin"}, ["body", "config", "target_users"]),
            ("webpush", {"url": "https://x"}, ["body", "config", "url"]),
        ]

        with self.client() as client:
            for channel_type, config, loc in cases:
                with self.subTest(channel_type=channel_type, config=config):
                    resp = client.post(
                        CHANNELS_URL,
                        json={
                            "name": "n",
                            "channel_type": channel_type,
                            "config": config,
                        },
                    )
                    self.assert_422(resp, loc)

        self.assertEqual(FvNotifyChannel.select().count(), 0)
        self.publisher.publish.assert_not_called()

    def test_body_validation_errors(self) -> None:
        cases = [
            {"channel_type": "webpush"},
            {"name": "", "channel_type": "webpush"},
            {"name": "   ", "channel_type": "webpush"},
            {"name": "x" * 101, "channel_type": "webpush"},
            {"name": 5, "channel_type": "webpush"},
            {"name": "n", "channel_type": "sms"},
            {"name": "n"},
            {"name": "n", "channel_type": "webpush", "enabled": "yes"},
            {"name": "n", "channel_type": "webpush", "config": "url"},
            {"name": "n", "channel_type": "webpush", "unknown": 1},
        ]

        with self.client() as client:
            for body in cases:
                with self.subTest(body=body):
                    self.assert_422(client.post(CHANNELS_URL, json=body))

        self.assertEqual(FvNotifyChannel.select().count(), 0)

    def test_validation_errors_never_echo_secrets(self) -> None:
        config = {
            **CHANNEL_CASES["email"][0],
            "password": "TopSecretPassword",
            "smtp_port": "bad",
        }

        with self.client() as client:
            resp = client.post(
                CHANNELS_URL,
                json={"name": "n", "channel_type": "email", "config": config},
            )
            self.assert_422(resp)
            self.assertNotIn("TopSecretPassword", resp.text)

            channel = self.create_channel(client, "email")
            resp = client.put(
                f"{CHANNELS_URL}/{channel['id']}",
                json={"name": None, "config": {"password": "TopSecretPassword"}},
            )
            self.assert_422(resp, ["body", "name"])
            self.assertNotIn("TopSecretPassword", resp.text)

            resp = client.put(
                f"{CHANNELS_URL}/{channel['id']}",
                json={"config": {"password": "TopSecretPassword", "smtp_port": -1}},
            )
            self.assert_422(resp, ["body", "config", "smtp_port"])
            self.assertNotIn("TopSecretPassword", resp.text)

    def test_update_validation(self) -> None:
        with self.client() as client:
            channel = self.create_channel(client, "telegram")
            url = f"{CHANNELS_URL}/{channel['id']}"

            self.assert_422(client.put(url, json={"name": None}), ["body", "name"])
            self.assert_422(
                client.put(url, json={"enabled": None}), ["body", "enabled"]
            )
            self.assert_422(client.put(url, json={"config": None}), ["body", "config"])
            self.assert_422(client.put(url, json={"secrets_encrypted": "x"}))
            self.assert_422(
                client.put(url, json={"config": {"chat": "1"}}),
                ["body", "config", "chat"],
            )

        self.assertEqual(
            FvNotifyChannel.get_by_id(channel["id"]).name, "telegram channel"
        )

    def test_channel_type_is_immutable(self) -> None:
        with self.client() as client:
            channel = self.create_channel(client, "telegram")
            url = f"{CHANNELS_URL}/{channel['id']}"

            resp = client.put(
                url, json={"channel_type": "bark", "config": {"device_key": "k"}}
            )
            self.assertEqual(resp.status_code, 400, resp.text)
            self.assertFalse(resp.json()["success"])

            resp = client.put(url, json={"channel_type": "telegram", "name": "same"})
            self.assertEqual(resp.status_code, 200, resp.text)

        self.assertEqual(
            FvNotifyChannel.get_by_id(channel["id"]).channel_type, "telegram"
        )

    def test_unknown_channel_is_404(self) -> None:
        with self.client() as client:
            url = f"{CHANNELS_URL}/missing"
            self.assertEqual(client.get(url).status_code, 404)
            self.assertEqual(client.put(url, json={"name": "x"}).status_code, 404)
            resp = client.delete(url)

        self.assertEqual(resp.status_code, 404)
        self.assertEqual(
            resp.json(), {"success": False, "message": "Notification channel not found"}
        )
        self.publisher.publish.assert_not_called()

    def test_delete_channel_removes_rule_references(self) -> None:
        with self.client() as client:
            a = self.create_channel(client, "webpush", name="a")
            b = self.create_channel(client, "webpush", name="b")
            both = self.create_rule(client, name="both", channel_ids=[a["id"], b["id"]])
            only_b = self.create_rule(client, name="only b", channel_ids=[b["id"]])
            only_a = self.create_rule(client, name="only a", channel_ids=[a["id"]])

            resp = client.delete(f"{CHANNELS_URL}/{b['id']}")
            self.assertEqual(resp.status_code, 200, resp.text)
            self.assertEqual(
                resp.json(), {"success": True, "id": b["id"], "updated_rules": 2}
            )

            rules = {r["id"]: r for r in client.get(RULES_URL).json()}
            self.assertEqual(client.get(f"{CHANNELS_URL}/{b['id']}").status_code, 404)

        self.assertEqual(rules[both["id"]]["channel_ids"], [a["id"]])
        self.assertEqual(rules[only_b["id"]]["channel_ids"], [])
        self.assertEqual(rules[only_a["id"]], only_a)
        self.assertGreaterEqual(rules[both["id"]]["updated_at"], both["updated_at"])
        self.assertEqual([c.id for c in FvNotifyChannel.select()], [a["id"]])

    def test_undecryptable_secrets(self) -> None:
        with self.client() as client:
            channel = self.create_channel(client, "telegram")
            url = f"{CHANNELS_URL}/{channel['id']}"

            with (
                _env_key(_new_key()),
                self.assertLogs("frigate.api.falconview_notify", level="WARNING"),
            ):
                resp = client.get(url)
                self.assertEqual(resp.status_code, 200)
                self.assertEqual(resp.json()["config"]["bot_token"], SENTINEL)

                # changes that leave the secrets alone still work
                self.assertEqual(
                    client.put(url, json={"name": "renamed"}).status_code, 200
                )

                resp = client.put(url, json={"config": {"chat_id": "-5"}})
                self.assertEqual(resp.status_code, 409, resp.text)

                resp = client.put(
                    url, json={"config": {"chat_id": "-5", "bot_token": "fresh"}}
                )
                self.assertEqual(resp.status_code, 200, resp.text)
                self.assertEqual(
                    self.stored_secrets(channel["id"]), {"bot_token": "fresh"}
                )

    def test_invalid_key_fails_the_write_without_leaking(self) -> None:
        bad = "invalid-fernet-key-material-0123456789"

        with (
            self.client() as client,
            _env_key(bad),
            self.assertLogs("frigate.api.falconview_notify", level="ERROR") as logs,
        ):
            resp = client.post(
                CHANNELS_URL,
                json={
                    "name": "n",
                    "channel_type": "telegram",
                    "config": CHANNEL_CASES["telegram"][0],
                },
            )

        self.assertEqual(resp.status_code, 500)
        self.assertNotIn(bad, resp.text)
        self.assertNotIn(bad, "\n".join(logs.output))
        self.assertNotIn("telegram-bot-token", "\n".join(logs.output))
        self.assertEqual(FvNotifyChannel.select().count(), 0)
        self.publisher.publish.assert_not_called()


class TestNotifyRules(NotifyHttpTestCase):
    def test_create_with_defaults(self) -> None:
        with self.client() as client:
            rule = self.create_rule(client, name="  Door  ")

        self.assertEqual(set(rule), RULE_KEYS)
        self.assertEqual(
            {
                k: v
                for k, v in rule.items()
                if k not in ("id", "created_at", "updated_at")
            },
            {
                "name": "Door",
                "enabled": True,
                "cameras": [],
                "zones": [],
                "labels": [],
                "severity": "alert",
                "days": [0, 1, 2, 3, 4, 5, 6],
                "time_from": "00:00",
                "time_to": "24:00",
                "quiet_enabled": False,
                "quiet_from": "23:00",
                "quiet_to": "06:30",
                "profiles": [],
                "channel_ids": [],
                "cooldown_seconds": 60,
                "media_mode": "snapshot",
            },
        )

    def test_create_full_rule(self) -> None:
        with self.client() as client:
            channel = self.create_channel(client, "webpush")
            rule = self.create_rule(
                client,
                name="门口有人",
                enabled=False,
                cameras=["front_door", "driveway", "front_door"],
                zones=["门廊"],
                labels=["person"],
                severity="all",
                days=[1, 2, 3, 4, 5, 6, 0, 1],
                time_from="19:00",
                time_to="24:00",
                quiet_enabled=True,
                quiet_from="23:00",
                quiet_to="06:30",
                profiles=["away", "night"],
                channel_ids=[channel["id"], channel["id"]],
                cooldown_seconds=0,
                media_mode="none",
            )
            fetched = client.get(f"{RULES_URL}/{rule['id']}").json()

        self.assertEqual(fetched, rule)
        self.assertEqual(rule["cameras"], ["front_door", "driveway"])
        self.assertEqual(rule["days"], [1, 2, 3, 4, 5, 6, 0])
        self.assertEqual(rule["channel_ids"], [channel["id"]])
        self.assertEqual(rule["cooldown_seconds"], 0)
        self.assertFalse(rule["enabled"])

    def test_unknown_channel_ids_are_rejected(self) -> None:
        with self.client() as client:
            channel = self.create_channel(client, "webpush")
            resp = client.post(
                RULES_URL, json={"name": "r", "channel_ids": [channel["id"], "ghost"]}
            )

        self.assertEqual(resp.status_code, 400, resp.text)
        self.assertFalse(resp.json()["success"])
        self.assertIn("ghost", resp.json()["message"])
        self.assertNotIn(channel["id"], resp.json()["message"])
        self.assertEqual(FvNotifyRule.select().count(), 0)

    def test_field_validation(self) -> None:
        cases = [
            ({}, ["body", "name"]),
            ({"name": ""}, ["body", "name"]),
            ({"name": "r", "severity": "high"}, ["body", "severity"]),
            ({"name": "r", "media_mode": "video"}, ["body", "media_mode"]),
            ({"name": "r", "media_mode": "clip"}, ["body", "media_mode"]),
            ({"name": "r", "days": []}, ["body", "days"]),
            ({"name": "r", "days": [7]}, ["body", "days", 0]),
            ({"name": "r", "days": [-1]}, ["body", "days", 0]),
            ({"name": "r", "days": ["1"]}, ["body", "days", 0]),
            ({"name": "r", "days": [True]}, ["body", "days", 0]),
            ({"name": "r", "time_from": "24:00"}, ["body", "time_from"]),
            ({"name": "r", "time_from": "7:00"}, ["body", "time_from"]),
            ({"name": "r", "time_from": "23:60"}, ["body", "time_from"]),
            ({"name": "r", "time_to": "24:01"}, ["body", "time_to"]),
            ({"name": "r", "time_to": "25:00"}, ["body", "time_to"]),
            ({"name": "r", "quiet_from": "aa:bb"}, ["body", "quiet_from"]),
            ({"name": "r", "quiet_to": "24:00"}, ["body", "quiet_to"]),
            ({"name": "r", "cooldown_seconds": -1}, ["body", "cooldown_seconds"]),
            ({"name": "r", "cooldown_seconds": "60"}, ["body", "cooldown_seconds"]),
            ({"name": "r", "cooldown_seconds": 1.5}, ["body", "cooldown_seconds"]),
            ({"name": "r", "cooldown_seconds": 2**31}, ["body", "cooldown_seconds"]),
            ({"name": "r", "cameras": "front_door"}, ["body", "cameras"]),
            ({"name": "r", "cameras": [""]}, ["body", "cameras", 0]),
            ({"name": "r", "channel_ids": [1]}, ["body", "channel_ids", 0]),
            ({"name": "r", "enabled": "true"}, ["body", "enabled"]),
            ({"name": "r", "sev": "alert"}, ["body", "sev"]),
        ]

        with self.client() as client:
            for body, loc in cases:
                with self.subTest(body=body):
                    self.assert_422(client.post(RULES_URL, json=body), loc)

            self.create_rule(client, time_from="23:59", time_to="00:00")

        self.assertEqual(FvNotifyRule.select().count(), 1)

    def test_update_rule(self) -> None:
        with self.client() as client:
            a = self.create_channel(client, "webpush", name="a")
            rule = self.create_rule(client, channel_ids=[a["id"]], labels=["person"])
            url = f"{RULES_URL}/{rule['id']}"

            resp = client.put(url, json={"name": "renamed", "days": [6, 6, 0]})
            self.assertEqual(resp.status_code, 200, resp.text)
            updated = resp.json()
            self.assertEqual(updated["name"], "renamed")
            self.assertEqual(updated["days"], [6, 0])
            self.assertEqual(updated["labels"], ["person"])
            self.assertEqual(updated["channel_ids"], [a["id"]])
            self.assertEqual(updated["created_at"], rule["created_at"])
            self.assertGreaterEqual(updated["updated_at"], rule["updated_at"])

            resp = client.put(url, json={"channel_ids": [a["id"], "ghost"]})
            self.assertEqual(resp.status_code, 400, resp.text)

            for body, loc in (
                ({"name": None}, ["body", "name"]),
                ({"days": None}, ["body", "days"]),
                ({"time_to": "24:30"}, ["body", "time_to"]),
                ({"cooldown_seconds": -5}, ["body", "cooldown_seconds"]),
                ({"id": "other"}, ["body", "id"]),
            ):
                with self.subTest(body=body):
                    self.assert_422(client.put(url, json=body), loc)

            resp = client.put(url, json={"channel_ids": []})
            self.assertEqual(resp.json()["channel_ids"], [])

            self.assertEqual(
                client.put(f"{RULES_URL}/missing", json={"name": "x"}).status_code, 404
            )
            final = client.get(url).json()

        self.assertEqual(final["name"], "renamed")

    def test_legacy_clip_rule_can_be_listed_and_updated(self) -> None:
        with self.client() as client:
            rule = self.create_rule(client, name="Legacy clip", media_mode="snapshot")
            FvNotifyRule.update(media_mode="clip").where(
                FvNotifyRule.id == rule["id"]
            ).execute()

            listed = client.get(RULES_URL).json()
            self.assertEqual(listed[0]["media_mode"], "snapshot")
            fetched = client.get(f"{RULES_URL}/{rule['id']}").json()
            self.assertEqual(fetched["media_mode"], "snapshot")

            disable_resp = client.put(
                f"{RULES_URL}/{rule['id']}", json={"enabled": False}
            )
            self.assertEqual(disable_resp.status_code, 200, disable_resp.text)
            self.assertFalse(disable_resp.json()["enabled"])
            self.assertEqual(disable_resp.json()["media_mode"], "snapshot")

            stored = FvNotifyRule.get_by_id(rule["id"])
            self.assertEqual(stored.media_mode, "snapshot")
            self.assertFalse(bool(stored.enabled))

            self.assert_422(
                client.put(f"{RULES_URL}/{rule['id']}", json={"media_mode": "clip"}),
                ["body", "media_mode"],
            )

    def test_delete_rule(self) -> None:
        with self.client() as client:
            rule = self.create_rule(client)
            resp = client.delete(f"{RULES_URL}/{rule['id']}")
            self.assertEqual(resp.status_code, 200)
            self.assertEqual(resp.json(), {"success": True, "id": rule["id"]})
            self.assertEqual(client.get(f"{RULES_URL}/{rule['id']}").status_code, 404)
            self.assertEqual(
                client.delete(f"{RULES_URL}/{rule['id']}").status_code, 404
            )

        self.assertEqual(FvNotifyRule.select().count(), 0)

    def test_lists_are_ordered_by_creation(self) -> None:
        clock = itertools.count(1000.0, 1.0)

        with (
            patch(
                "frigate.api.falconview_notify.time",
                MagicMock(time=MagicMock(side_effect=lambda: next(clock))),
            ),
            self.client() as client,
        ):
            names = ["c", "a", "b"]

            for name in names:
                self.create_rule(client, name=name)
                self.create_channel(client, "webpush", name=name)

            rules = client.get(RULES_URL).json()
            channels = client.get(CHANNELS_URL).json()

        self.assertEqual([r["name"] for r in rules], names)
        self.assertEqual([c["name"] for c in channels], names)


class TestNotifyHistory(NotifyHttpTestCase):
    def setUp(self) -> None:
        super().setUp()
        rows = [
            ("d1", "ch1", "r1", "success", 100.0, 200, None),
            ("d2", "ch1", "r2", "failed", 200.0, 401, "Unauthorized"),
            ("d3", "ch2", "r1", "skipped", 300.0, None, None),
            ("d4", "ch2", None, "success", 400.0, 201, None),
            ("d5", "ch1", "r1", "failed", 500.0, None, "timeout"),
        ]

        for delivery_id, channel, rule, status, ts, code, error in rows:
            FvNotifyDelivery.create(
                id=delivery_id,
                channel_id=channel,
                channel_name=f"name {channel}",
                rule_id=rule,
                rule_name=f"name {rule}" if rule else "",
                event_id=f"event-{delivery_id}" if rule else None,
                camera="front_door" if rule else None,
                summary=f"summary {delivery_id}",
                status=status,
                http_status=code,
                duration_ms=int(ts),
                error_message=error,
                is_test=rule is None,
                created_at=ts,
            )

    def history(self, client: TestClient, **params: Any) -> Any:
        return client.get(HISTORY_URL, params=params)

    def ids(self, resp: Any) -> list[str]:
        return [item["id"] for item in resp.json()["items"]]

    def test_default_page(self) -> None:
        with self.client() as client:
            resp = self.history(client)

        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertEqual(set(body), {"items", "total", "limit", "offset"})
        self.assertEqual((body["total"], body["limit"], body["offset"]), (5, 50, 0))
        self.assertEqual(self.ids(resp), ["d5", "d4", "d3", "d2", "d1"])
        self.assertEqual(set(body["items"][0]), DELIVERY_KEYS)
        self.assertEqual(
            body["items"][1],
            {
                "id": "d4",
                "channel_id": "ch2",
                "channel_name": "name ch2",
                "rule_id": None,
                "rule_name": "",
                "event_id": None,
                "camera": None,
                "summary": "summary d4",
                "status": "success",
                "http_status": 201,
                "duration_ms": 400,
                "error_message": None,
                "is_test": True,
                "created_at": 400.0,
            },
        )

    def test_pagination(self) -> None:
        with self.client() as client:
            first = self.history(client, limit=2)
            second = self.history(client, limit=2, offset=2)
            last = self.history(client, limit=2, offset=4)
            beyond = self.history(client, limit=2, offset=10)

        self.assertEqual(self.ids(first), ["d5", "d4"])
        self.assertEqual(self.ids(second), ["d3", "d2"])
        self.assertEqual(self.ids(last), ["d1"])
        self.assertEqual(self.ids(beyond), [])
        self.assertEqual(beyond.json()["total"], 5)
        self.assertEqual((second.json()["limit"], second.json()["offset"]), (2, 2))

    def test_filters(self) -> None:
        with self.client() as client:
            by_channel = self.history(client, channel_id="ch1")
            by_rule = self.history(client, rule_id="r1")
            by_status = self.history(client, status="failed")
            combined = self.history(
                client, channel_id="ch1", rule_id="r1", status="failed"
            )
            empty = self.history(client, channel_id="nothing")

        self.assertEqual(self.ids(by_channel), ["d5", "d2", "d1"])
        self.assertEqual(by_channel.json()["total"], 3)
        self.assertEqual(self.ids(by_rule), ["d5", "d3", "d1"])
        self.assertEqual(self.ids(by_status), ["d5", "d2"])
        self.assertEqual(self.ids(combined), ["d5"])
        self.assertEqual(combined.json()["total"], 1)
        self.assertEqual(
            empty.json(), {"items": [], "total": 0, "limit": 50, "offset": 0}
        )

    def test_empty_history(self) -> None:
        FvNotifyDelivery.delete().execute()

        with self.client() as client:
            resp = self.history(client)

        self.assertEqual(
            resp.json(), {"items": [], "total": 0, "limit": 50, "offset": 0}
        )

    def test_invalid_parameters(self) -> None:
        with self.client() as client:
            for params in (
                {"limit": 0},
                {"limit": 201},
                {"limit": "many"},
                {"offset": -1},
                {"status": "pending"},
            ):
                with self.subTest(params=params):
                    self.assertEqual(self.history(client, **params).status_code, 422)

            self.assertEqual(self.history(client, limit=200).status_code, 200)

    def test_queued_status_filter(self) -> None:
        FvNotifyDelivery.create(
            id="d-queued",
            channel_id="ch-wp",
            channel_name="WebPush",
            rule_id=None,
            rule_name="",
            summary="Queued push",
            status="queued",
            http_status=None,
            duration_ms=2,
            error_message=None,
            is_test=True,
            created_at=600.0,
        )
        with self.client() as client:
            resp = self.history(client, status="queued")

        self.assertEqual(resp.status_code, 200)
        self.assertEqual(self.ids(resp), ["d-queued"])
        self.assertEqual(resp.json()["total"], 1)


class TestNotifyRbac(NotifyHttpTestCase):
    def endpoints(self) -> list[tuple[str, str, dict[str, Any] | None]]:
        channel = FvNotifyChannel.create(
            id="ch-rbac",
            name="rbac",
            channel_type="webpush",
            config={"target_users": []},
            created_at=1.0,
            updated_at=1.0,
        )
        rule = FvNotifyRule.create(
            id="rule-rbac",
            name="rbac",
            cameras=[],
            zones=[],
            labels=[],
            days=[0],
            profiles=[],
            channel_ids=[],
            created_at=1.0,
            updated_at=1.0,
        )
        delivery = FvNotifyDelivery.create(
            id="deliv-rbac",
            channel_id=channel.id,
            channel_name=channel.name,
            status="failed",
            created_at=1.0,
        )
        return [
            ("get", CHANNELS_URL, None),
            ("post", CHANNELS_URL, {"name": "n", "channel_type": "webpush"}),
            ("get", f"{CHANNELS_URL}/{channel.id}", None),
            ("put", f"{CHANNELS_URL}/{channel.id}", {"name": "x"}),
            ("post", f"{CHANNELS_URL}/{channel.id}/test", None),
            ("get", RULES_URL, None),
            ("post", RULES_URL, {"name": "n"}),
            ("get", f"{RULES_URL}/{rule.id}", None),
            ("put", f"{RULES_URL}/{rule.id}", {"name": "x"}),
            ("get", HISTORY_URL, None),
            ("post", f"{HISTORY_URL}/{delivery.id}/retry", None),
            ("get", "/falconview/notifications/mute", None),
            ("post", "/falconview/notifications/mute", {"duration_minutes": 5}),
            ("delete", "/falconview/notifications/mute", None),
            ("delete", f"{RULES_URL}/{rule.id}", None),
            ("delete", f"{CHANNELS_URL}/{channel.id}", None),
        ]

    def call(
        self, client: TestClient, method: str, url: str, body: Any, **kwargs: Any
    ) -> Any:
        if body is None:
            return getattr(client, method)(url, **kwargs)

        return getattr(client, method)(url, json=body, **kwargs)

    def test_admin_allowed(self) -> None:
        with self.client() as client:
            for method, url, body in self.endpoints():
                resp = self.call(client, method, url, body)
                self.assertIn(resp.status_code, (200, 201), (method, url, resp.text))

    def test_viewer_and_custom_role_forbidden(self) -> None:
        endpoints = self.endpoints()

        with self.client() as client:
            for role in ("viewer", "limited", "viewer,limited"):
                for method, url, body in endpoints:
                    resp = self.call(
                        client,
                        method,
                        url,
                        body,
                        headers={"remote-user": "u", "remote-role": role},
                    )
                    self.assertEqual(resp.status_code, 403, (role, method, url))

        self.assertEqual(FvNotifyChannel.select().count(), 1)
        self.assertEqual(FvNotifyChannel.get_by_id("ch-rbac").name, "rbac")
        self.assertEqual(FvNotifyRule.select().count(), 1)
        self.publisher.publish.assert_not_called()

    def test_unauthenticated_rejected(self) -> None:
        endpoints = self.endpoints()

        for enforce in (False, True):
            app = self.create_app(enforce_default_admin=enforce)

            with TestClient(app) as client:
                for method, url, body in endpoints:
                    resp = self.call(client, method, url, body)
                    self.assertIn(resp.status_code, (401, 403), (enforce, method, url))

        self.assertEqual(FvNotifyChannel.select().count(), 1)

    def test_routes_declare_admin_dependency(self) -> None:
        routes = falconview_notify.router.routes
        self.assertEqual(len(routes), 16)

        for route in routes:
            calls = [dep.call for dep in route.dependant.dependencies]
            self.assertTrue(
                any(
                    getattr(c, "__qualname__", "").startswith("require_role")
                    for c in calls
                ),
                route.path,
            )
            # sync handlers run on the threadpool, never on the event loop
            self.assertFalse(
                getattr(route.endpoint, "__code__").co_flags & 0x80, route.path
            )


class TestNotifyHotReload(NotifyHttpTestCase):
    def test_every_write_publishes_and_reads_do_not(self) -> None:
        with self.client() as client:
            client.get(CHANNELS_URL)
            client.get(RULES_URL)
            client.get(HISTORY_URL)
            self.publisher.publish.assert_not_called()

            channel = self.create_channel(client, "telegram")
            self.assertEqual(self.publisher.publish.call_count, 1)

            client.put(f"{CHANNELS_URL}/{channel['id']}", json={"name": "x"})
            rule = self.create_rule(client, channel_ids=[channel["id"]])
            client.put(f"{RULES_URL}/{rule['id']}", json={"name": "y"})
            client.delete(f"{RULES_URL}/{rule['id']}")
            client.delete(f"{CHANNELS_URL}/{channel['id']}")

            # rejected writes change nothing, so nothing is published
            client.post(RULES_URL, json={"name": "r", "channel_ids": ["ghost"]})
            client.put(f"{RULES_URL}/missing", json={"name": "y"})
            client.post(CHANNELS_URL, json={"name": "n", "channel_type": "bark"})

        self.assertEqual(self.publisher.publish.call_count, 6)

        for call in self.publisher.publish.call_args_list:
            self.assertEqual(call.args, (TOPIC, None))

    def test_publish_failure_does_not_fail_the_write(self) -> None:
        self.publisher.publish.side_effect = zmq.ZMQError()

        with (
            self.client() as client,
            self.assertLogs("frigate.api.falconview_notify", level="WARNING"),
        ):
            channel = self.create_channel(client, "webpush")

        self.assertEqual(FvNotifyChannel.get_by_id(channel["id"]).name, channel["name"])

    def test_missing_publisher_is_skipped(self) -> None:
        for publisher in (None, MagicMock(spec=[])):
            self.app.config_publisher = publisher

            with self.client() as client:
                self.create_rule(client)

        self.assertEqual(FvNotifyRule.select().count(), 2)


def run_parity_scenario(client: TestClient) -> list[tuple[str, int, str]]:
    """Exercise every endpoint and return (step, status, JSON text) tuples.

    Ids and timestamps are made deterministic by the caller, so the result
    is the same text for SQLite and PostgreSQL when the responses match.
    """
    results: list[tuple[str, int, str]] = []

    def record(step: str, resp: Any) -> Any:
        results.append((step, resp.status_code, json.dumps(resp.json())))
        return resp.json()

    channels: dict[str, str] = {}

    for channel_type, (config, _, _) in CHANNEL_CASES.items():
        body = record(
            f"create {channel_type}",
            client.post(
                CHANNELS_URL,
                json={
                    "name": f"{channel_type} 通知",
                    "channel_type": channel_type,
                    "config": config,
                },
            ),
        )
        channels[channel_type] = body["id"]

    record(
        "update webhook",
        client.put(
            f"{CHANNELS_URL}/{channels['webhook']}",
            json={
                "enabled": False,
                "config": {"headers": {"Z": "1", "Long-Header": "2"}, "secret": None},
            },
        ),
    )
    record(
        "invalid config",
        client.post(
            CHANNELS_URL,
            json={"name": "n", "channel_type": "email", "config": {"smtp_port": 0}},
        ),
    )
    record(
        "type change",
        client.put(
            f"{CHANNELS_URL}/{channels['bark']}", json={"channel_type": "email"}
        ),
    )
    record("missing channel", client.get(f"{CHANNELS_URL}/missing"))

    rule = record(
        "create rule",
        client.post(
            RULES_URL,
            json={
                "name": "门口",
                "cameras": ["front_door"],
                "days": [1, 2, 0],
                "channel_ids": [channels["webhook"], channels["bark"]],
                "cooldown_seconds": 300,
                "media_mode": "none",
            },
        ),
    )
    record("create default rule", client.post(RULES_URL, json={"name": "default"}))
    record(
        "unknown channel rule",
        client.post(RULES_URL, json={"name": "r", "channel_ids": ["ghost"]}),
    )
    record("invalid rule", client.post(RULES_URL, json={"name": "r", "days": [9]}))
    record(
        "update rule",
        client.put(f"{RULES_URL}/{rule['id']}", json={"quiet_enabled": True}),
    )
    record("delete bark", client.delete(f"{CHANNELS_URL}/{channels['bark']}"))
    record("list channels", client.get(CHANNELS_URL))
    record("list rules", client.get(RULES_URL))
    record("get rule", client.get(f"{RULES_URL}/{rule['id']}"))
    record("history", client.get(HISTORY_URL))
    record("history page", client.get(HISTORY_URL, params={"limit": 2, "offset": 1}))
    record(
        "history filtered",
        client.get(HISTORY_URL, params={"channel_id": "ch-a", "status": "failed"}),
    )
    record("history queued", client.get(HISTORY_URL, params={"status": "queued"}))
    record("history empty", client.get(HISTORY_URL, params={"rule_id": "none"}))
    record("delete rule", client.delete(f"{RULES_URL}/{rule['id']}"))
    record("delete missing rule", client.delete(f"{RULES_URL}/{rule['id']}"))
    return results


def seed_parity_history() -> None:
    for index, (channel, rule, status) in enumerate(
        [
            ("ch-a", "r-1", "success"),
            ("ch-a", None, "failed"),
            ("ch-b", "r-1", "skipped"),
            ("ch-a", "r-2", "failed"),
        ]
    ):
        FvNotifyDelivery.create(
            id=f"delivery-{index}",
            channel_id=channel,
            channel_name=channel,
            rule_id=rule,
            rule_name=rule or "",
            event_id=f"17356896{index}.0-abc" if rule else None,
            camera="front_door" if rule else None,
            summary=f"front_door, person {index}",
            status=status,
            http_status=200 if status == "success" else None,
            duration_ms=100 + index,
            error_message="timeout" if status == "failed" else None,
            is_test=rule is None,
            # created_at ties are broken by id
            created_at=1_735_689_600.5 + (index // 2),
        )


@contextmanager
def deterministic_ids_and_clock() -> Iterator[None]:
    ids = (f"00000000-0000-4000-8000-{n:012d}" for n in itertools.count(1))
    clock = itertools.count(1_735_689_600.25, 0.5)

    with (
        # only the names the API module uses are patched, the database pool
        # also reads time.time and must not consume clock ticks
        patch(
            "frigate.api.falconview_notify.uuid",
            MagicMock(uuid4=MagicMock(side_effect=lambda: next(ids))),
        ),
        patch(
            "frigate.api.falconview_notify.time",
            MagicMock(time=MagicMock(side_effect=lambda: next(clock))),
        ),
    ):
        yield


class TestNotifyParityScenarioSqlite(NotifyHttpTestCase):
    """The parity scenario on SQLite, compared with PostgreSQL when available."""

    def test_scenario_structure(self) -> None:
        seed_parity_history()

        with deterministic_ids_and_clock(), self.client() as client:
            results = run_parity_scenario(client)

        statuses = {step: status for step, status, _ in results}
        self.assertEqual(statuses["create webhook"], 201)
        self.assertEqual(statuses["invalid config"], 422)
        self.assertEqual(statuses["type change"], 400)
        self.assertEqual(statuses["missing channel"], 404)
        self.assertEqual(statuses["unknown channel rule"], 400)
        self.assertEqual(statuses["invalid rule"], 422)
        self.assertEqual(statuses["delete missing rule"], 404)

        bodies = {step: json.loads(text) for step, _, text in results}
        webhook = bodies["update webhook"]
        # headers are returned sorted, whatever order the engine stores them in
        self.assertEqual(list(webhook["config"]["headers"]), ["Long-Header", "Z"])
        self.assertEqual(bodies["delete bark"]["updated_rules"], 1)
        self.assertEqual(
            [i["id"] for i in bodies["history"]["items"]],
            ["delivery-3", "delivery-2", "delivery-1", "delivery-0"],
        )
        self.assertEqual(
            [i["id"] for i in bodies["history filtered"]["items"]],
            ["delivery-3", "delivery-1"],
        )


def _real_pg_url() -> str | None:
    return os.environ.get("FRIGATE_TEST_DB_URL")


if _real_pg_url():
    from frigate.test.test_postgres_integration import (
        MODELS,
        PostgresTestCase,
        _restore_frigate_json_fields,
    )

    class TestNotifyRealPostgres(PostgresTestCase):
        """The notification API returns the same JSON on SQLite and PostgreSQL."""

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

        def _app(self, database: Any) -> Any:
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
            return app

        def _run(self, database: Any) -> list[tuple[str, int, str]]:
            database.bind(NOTIFY_MODELS)
            seed_parity_history()

            with (
                deterministic_ids_and_clock(),
                AuthTestClient(self._app(database)) as client,
            ):
                return run_parity_scenario(client)

        def test_sqlite_and_postgresql_responses_match(self) -> None:
            with tempfile.TemporaryDirectory() as tmp:
                from frigate.config.database import DatabaseConfig
                from frigate.db.maintenance import run_migrations

                path = os.path.join(tmp, "frigate.db")
                run_migrations(DatabaseConfig(path=path))
                sqlite_db = SqliteQueueDatabase(path)

                try:
                    sqlite_results = self._run(sqlite_db)
                finally:
                    sqlite_db.stop()
                    # the upstream SQLite migrations rebind and patch the real
                    # model classes, so restore what the PostgreSQL tests use
                    _restore_frigate_json_fields()
                    self.db.bind(MODELS)

            postgres_results = self._run(self.db)

            self.assertEqual(len(sqlite_results), len(postgres_results))

            for sqlite_step, postgres_step in zip(sqlite_results, postgres_results):
                self.assertEqual(sqlite_step, postgres_step)

        def test_tables_and_indexes_exist(self) -> None:
            indexes = {
                row[0]
                for row in self.db.execute_sql(
                    "SELECT indexname FROM pg_indexes WHERE tablename LIKE %s",
                    ("fv_notify_%",),
                ).fetchall()
            }
            self.assertTrue(
                {
                    "fvnotifychannel_channel_type",
                    "fvnotifydelivery_channel_id",
                    "fvnotifydelivery_rule_id",
                    "fvnotifydelivery_event_id",
                    "fvnotifydelivery_status",
                    "fvnotifydelivery_created_at",
                }
                <= indexes,
                indexes,
            )
            types = dict(
                self.db.execute_sql(
                    "SELECT column_name, data_type FROM information_schema.columns "
                    "WHERE table_name = 'fv_notify_rule'"
                ).fetchall()
            )
            self.assertEqual(types["days"], "jsonb")
            self.assertEqual(types["enabled"], "boolean")
            self.assertEqual(types["created_at"], "double precision")
            self.assertEqual(types["cooldown_seconds"], "integer")
            self.assertEqual(types["name"], "text")


if __name__ == "__main__":
    logging.basicConfig(level=logging.WARNING)
    unittest.main()
