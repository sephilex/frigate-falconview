"""Tests for concurrent WebPush delivery, circuit breaking, and maintenance."""

import json
import logging
import os
import tempfile
import threading
import time
import unittest
from base64 import urlsafe_b64encode
from collections.abc import Callable
from email.utils import format_datetime
from http.server import BaseHTTPRequestHandler, HTTPServer
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

import requests
from peewee import DatabaseError, InterfaceError, SqliteDatabase
from playhouse.pool import PooledSqliteDatabase

from frigate.api.notification import register_notifications
from frigate.comms import webpush
from frigate.comms.webpush import (
    PushNotification,
    WebPushClient,
    _audience_key,
    _build_web_pushers,
    _DeliveryTask,
    _endpoint_host,
    _endpoint_short_id,
    _EndpointBreakerRegistry,
    _HostLane,
    _parse_retry_after,
)
from frigate.db.connection import release_pooled_connection
from frigate.models import User
from frigate.notifications import engine

VALID_P256DH = urlsafe_b64encode(b"\x04" + bytes(64)).decode()
VALID_AUTH = "YXV0aC1zZWNyZXQ"


def _wait_until(predicate: Callable[[], bool], timeout: float = 3.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.005)
    return predicate()


def _subscription(endpoint: str, auth: str = VALID_AUTH) -> dict[str, Any]:
    return {"endpoint": endpoint, "keys": {"p256dh": VALID_P256DH, "auth": auth}}


class FakeResponse:
    def __init__(
        self,
        status_code: int,
        headers: dict[str, str] | None = None,
        content: bytes = b"",
    ):
        self.status_code = status_code
        self.headers = headers or {}
        self.content = content


class FakePusher:
    """Stand-in for WebPusher that records sends and returns a scripted result."""

    def __init__(
        self,
        endpoint: str,
        status: int = 201,
        delay: float = 0.0,
        raises: BaseException | None = None,
        gate: threading.Event | None = None,
        headers: dict[str, str] | None = None,
        content: bytes = b"",
    ) -> None:
        self.subscription_info = {"endpoint": endpoint}
        self.status = status
        self.delay = delay
        self.raises = raises
        self.gate = gate
        self.headers = headers
        self.content = content
        self.lock = threading.Lock()
        self.calls: list[dict[str, Any]] = []
        self.finished: list[float] = []
        self.active = 0
        self.max_active = 0
        self.started = threading.Event()

    def send(self, headers, ttl, data, timeout):
        with self.lock:
            self.calls.append({"headers": headers, "ttl": ttl, "data": data})
            self.active += 1
            self.max_active = max(self.max_active, self.active)
        self.started.set()
        try:
            if self.gate is not None:
                self.gate.wait(10)
            if self.delay:
                time.sleep(self.delay)
            if self.raises is not None:
                raise self.raises
            return FakeResponse(self.status, self.headers, self.content)
        finally:
            with self.lock:
                self.active -= 1
                self.finished.append(time.monotonic())

    @property
    def send_count(self) -> int:
        with self.lock:
            return len(self.calls)

    @property
    def finished_count(self) -> int:
        with self.lock:
            return len(self.finished)


def _make_client(**kwargs: Any) -> WebPushClient:
    client = WebPushClient.__new__(WebPushClient)
    client.config = SimpleNamespace(notifications=SimpleNamespace(email="a@b.co"))
    client.stop_event = threading.Event()
    client.claim_headers = {}
    client.refresh = 0
    client.web_pushers = {}
    client.expired_subs = {}
    client.vapid = MagicMock()
    client.vapid.sign.side_effect = lambda claim: {
        "Authorization": f"vapid aud={claim['aud']}"
    }
    kwargs.setdefault("stop_timeout_seconds", 1.0)
    client._init_delivery(**kwargs)
    return client


def _start(client: WebPushClient) -> None:
    client.notification_thread = threading.Thread(
        target=client._process_notifications,
        name="webpush-coordinator",
        daemon=True,
    )
    client.notification_thread.start()


def _notify(client: WebPushClient, user: str = "admin", ttl: int = 0) -> None:
    client.send_push_notification(
        user=user, payload={}, title="t", message="m", ttl=ttl
    )


class _ClientTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.gates: list[threading.Event] = []
        self.clients: list[WebPushClient] = []

    def tearDown(self) -> None:
        for gate in self.gates:
            gate.set()
        for client in self.clients:
            client.stop()

    def client(self, **kwargs: Any) -> WebPushClient:
        client = _make_client(**kwargs)
        self.clients.append(client)
        _start(client)
        return client

    def gate(self) -> threading.Event:
        gate = threading.Event()
        self.gates.append(gate)
        return gate


class _UserDbTestCase(unittest.TestCase):
    """Bind User to a temporary SQLite file shared by all threads."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db = SqliteDatabase(os.path.join(self.tmp.name, "users.db"))
        self.bind = self.db.bind_ctx([User])
        self.bind.__enter__()
        self.db.create_tables([User])

    def tearDown(self) -> None:
        self.bind.__exit__(None, None, None)
        self.db.close()
        self.tmp.cleanup()

    def add_user(self, username: str, tokens: list[dict[str, Any]]) -> None:
        User.insert(
            username=username,
            role="admin",
            password_hash="x",
            notification_tokens=tokens,
        ).execute()

    def tokens(self, username: str) -> list[dict[str, Any]]:
        return User.get_by_id(username).notification_tokens


class TestEndpointHelpers(unittest.TestCase):
    def test_audience_matches_legacy_slice_for_valid_endpoints(self):
        for endpoint in (
            "https://fcm.googleapis.com/fcm/send/abc",
            "https://updates.push.services.mozilla.com/wpush/v2/abc",
            "https://web.push.apple.com/abc",
            "https://fcm.googleapis.com:443/fcm/send/abc",
        ):
            with self.subTest(endpoint=endpoint):
                self.assertEqual(
                    _audience_key(endpoint), endpoint[: endpoint.index("/", 10)]
                )

    def test_audience_is_empty_for_malformed_endpoints(self):
        for endpoint in ("", "not a url", "https://", "//host/path"):
            with self.subTest(endpoint=endpoint):
                self.assertEqual(_audience_key(endpoint), "")

    def test_log_labels_never_include_userinfo(self):
        endpoint = "https://user:pw@push.example.com/wpush/TOKEN"
        self.assertEqual(_endpoint_host(endpoint), "push.example.com")
        self.assertEqual(_endpoint_host("garbage"), "unknown")
        self.assertEqual(len(_endpoint_short_id(endpoint)), 8)


class TestHostLaneIsolation(_ClientTestCase):
    def test_bad_host_does_not_delay_healthy_hosts(self):
        """Case 1: cross-host bulkhead plus concurrency inside a host."""
        client = self.client()
        bad = [
            FakePusher(f"https://bad.example.com/t/{i}", status=502, delay=1.5)
            for i in range(7)
        ]
        host_a = [FakePusher("https://a.example.com/t/0")]
        host_b = [
            FakePusher(f"https://b.example.com/t/{i}", delay=0.05) for i in range(5)
        ]
        client.web_pushers = {"admin": bad + host_a + host_b}
        healthy = host_a + host_b

        start = time.monotonic()
        _notify(client)

        self.assertTrue(
            _wait_until(lambda: all(p.finished_count == 1 for p in healthy), 2.0)
        )
        last = max(p.finished[0] for p in healthy)
        self.assertLess(last - start, 0.5)

    def test_workers_spawn_lazily_per_host(self):
        """Case 2: one worker for one token, five for five, capped at six."""
        client = self.client(per_host_workers=6)
        gate = self.gate()
        single = [FakePusher("https://one.example.com/t/0")]
        many = [
            FakePusher(f"https://many.example.com/t/{i}", gate=gate) for i in range(5)
        ]
        client.web_pushers = {"admin": single + many}

        _notify(client)

        self.assertTrue(_wait_until(lambda: all(p.send_count == 1 for p in many)))
        self.assertTrue(_wait_until(lambda: single[0].finished_count == 1))
        lanes = client._lanes
        self.assertEqual(lanes["https://one.example.com"].worker_count, 1)
        self.assertEqual(lanes["https://many.example.com"].worker_count, 5)

        overload = [
            FakePusher(f"https://many.example.com/x/{i}", gate=gate) for i in range(4)
        ]
        client.web_pushers = {"admin": many + overload}
        _notify(client)
        self.assertTrue(
            _wait_until(lambda: lanes["https://many.example.com"].worker_count == 6)
        )
        time.sleep(0.1)
        self.assertEqual(lanes["https://many.example.com"].worker_count, 6)

    def test_second_notification_does_not_wait_for_first(self):
        """Case 3: notification two reaches a healthy host immediately."""
        client = self.client()
        gate = self.gate()
        bad = [
            FakePusher(f"https://bad.example.com/t/{i}", status=502, gate=gate)
            for i in range(3)
        ]
        good = FakePusher("https://good.example.com/t/0")
        client.web_pushers = {"slow": bad, "fast": [good]}

        _notify(client, user="slow")
        self.assertTrue(_wait_until(lambda: all(p.send_count == 1 for p in bad)))

        start = time.monotonic()
        _notify(client, user="fast")
        self.assertTrue(_wait_until(lambda: good.finished_count == 1, 1.0))
        self.assertLess(good.finished[0] - start, 0.3)
        self.assertTrue(all(p.finished_count == 0 for p in bad))


class TestEndpointBreakerIsolation(_ClientTestCase):
    def test_failing_endpoints_trip_without_affecting_same_host_peers(self):
        """Case 4: per-endpoint breakers isolate devices on one host."""
        client = self.client()
        failing = [
            FakePusher(f"https://push.example.com/bad/{i}", status=502)
            for i in range(3)
        ]
        healthy = [FakePusher(f"https://push.example.com/ok/{i}") for i in range(2)]
        client.web_pushers = {"admin": failing + healthy}
        rounds = 6

        for current in range(1, rounds + 1):
            _notify(client)
            expected_failing = min(current, 3)
            expected_skipped = 3 * max(0, current - 3)

            def settled(
                current: int = current,
                expected_failing: int = expected_failing,
                expected_skipped: int = expected_skipped,
            ) -> bool:
                lane = client._lanes.get("https://push.example.com")
                return (
                    lane is not None
                    and all(p.finished_count == current for p in healthy)
                    and all(p.finished_count == expected_failing for p in failing)
                    and lane.skipped_count == expected_skipped
                )

            self.assertTrue(_wait_until(settled), f"round {current} did not settle")

        for pusher in failing:
            self.assertEqual(client._breaker.state_of(_endpoint(pusher)), "open")
        for pusher in healthy:
            self.assertEqual(pusher.send_count, rounds)
            self.assertTrue(client._breaker.is_healthy(_endpoint(pusher)))


def _endpoint(pusher: FakePusher) -> str:
    return pusher.subscription_info["endpoint"]


class _Clock:
    def __init__(self, value: float = 1000.0) -> None:
        self.value = value

    def __call__(self) -> float:
        return self.value


class _Escape(BaseException):
    """BaseException that bypasses ordinary except Exception handlers."""


class TestBreakerLifecycle(unittest.TestCase):
    def setUp(self) -> None:
        self.clock = _Clock()
        self.breaker = _EndpointBreakerRegistry(clock=self.clock)
        self.endpoint = "https://push.example.com/t/1"
        self.gates: list[threading.Event] = []
        self.lanes: list[_HostLane] = []

    def tearDown(self) -> None:
        for gate in self.gates:
            gate.set()
        for lane in self.lanes:
            lane.stop(time.monotonic() + 1.0)

    def lane(self, **kwargs: Any) -> _HostLane:
        lane = _HostLane("push.example.com", self.breaker, MagicMock(), **kwargs)
        self.lanes.append(lane)
        return lane

    def trip(self) -> None:
        for _ in range(3):
            self.breaker.record_failure(self.endpoint)

    def test_opens_after_threshold_and_skips_send(self):
        """Case 5: three failures open the breaker and the lane skips sends."""
        self.assertEqual(self.breaker.record_failure(self.endpoint), (False, 1, 0.0))
        self.assertEqual(self.breaker.record_failure(self.endpoint), (False, 2, 0.0))
        self.assertFalse(self.breaker.is_healthy(self.endpoint))
        self.assertEqual(self.breaker.record_failure(self.endpoint), (True, 3, 30.0))
        self.assertEqual(self.breaker.state_of(self.endpoint), "open")

        lane = self.lane()
        pusher = FakePusher(self.endpoint)
        lane._deliver(_task(pusher))
        self.assertEqual(pusher.send_count, 0)
        self.assertEqual(lane.skipped_count, 1)

    def test_half_open_allows_exactly_one_concurrent_probe(self):
        """Case 5: only one of many workers probes after the cooldown."""
        self.trip()
        self.clock.value += 31
        gate = threading.Event()
        self.gates.append(gate)
        pusher = FakePusher(self.endpoint, gate=gate)
        lane = self.lane(max_workers=6)

        for _ in range(6):
            lane.enqueue(_task(pusher))

        self.assertTrue(_wait_until(lambda: lane.skipped_count == 5))
        self.assertEqual(pusher.send_count, 1)
        self.assertEqual(self.breaker.state_of(self.endpoint), "half_open")

        with self.assertLogs("frigate.comms.webpush", level="INFO") as logs:
            gate.set()
            self.assertTrue(_wait_until(lambda: pusher.finished_count == 1))
            _wait_until(lambda: self.breaker.state_of(self.endpoint) == "closed", 1.0)
        self.assertEqual(self.breaker.state_of(self.endpoint), "closed")
        self.assertTrue(any("recovered" in m for m in logs.output))
        self.assertEqual(pusher.max_active, 1)

    def test_failed_probe_reopens_with_longer_backoff(self):
        self.trip()
        self.clock.value += 31
        self.assertTrue(self.breaker.try_acquire(self.endpoint))
        self.assertFalse(self.breaker.try_acquire(self.endpoint))
        self.assertEqual(self.breaker.record_failure(self.endpoint), (False, 4, 60.0))
        self.assertFalse(self.breaker.try_acquire(self.endpoint))

    def test_probe_exception_releases_probe(self):
        """Case 5: an exception in the probe never leaves it stuck in flight."""
        self.trip()
        self.clock.value += 31
        lane = self.lane()
        lane._deliver(_task(FakePusher(self.endpoint, raises=RuntimeError("boom"))))
        state = self.breaker._states[self.endpoint]
        self.assertFalse(state.probe_in_flight)
        self.assertEqual(state.state, "open")

        self.clock.value += 61
        with self.assertRaises(_Escape):
            lane._deliver(_task(FakePusher(self.endpoint, raises=_Escape())))
        self.assertFalse(state.probe_in_flight)
        self.assertEqual(state.state, "open")

        self.clock.value += 121
        self.assertTrue(self.breaker.try_acquire(self.endpoint))

    def test_retry_after_is_honored_and_capped(self):
        """Case 5: Retry-After drives the pause but never exceeds 300 s."""
        now = 1_700_000_000.0
        self.assertEqual(_parse_retry_after("120", now), 120.0)
        self.assertEqual(_parse_retry_after("9999", now), 300.0)
        self.assertEqual(_parse_retry_after("-5", now), 0.0)
        self.assertIsNone(_parse_retry_after(None, now))
        self.assertIsNone(_parse_retry_after("soon", now))
        self.assertIsNone(_parse_retry_after("nan", now))
        http_date = format_datetime(
            webpush.datetime.datetime.fromtimestamp(now + 90, webpush.datetime.UTC),
            usegmt=True,
        )
        self.assertAlmostEqual(_parse_retry_after(http_date, now), 90.0, delta=1)

        for _ in range(2):
            self.breaker.record_failure(self.endpoint)
        self.assertEqual(
            self.breaker.record_failure(self.endpoint, retry_after=9999.0),
            (True, 3, 300.0),
        )

        other = "https://push.example.com/t/2"
        lane = self.lane()
        for _ in range(3):
            lane._deliver(
                _task(FakePusher(other, status=429, headers={"Retry-After": "45"}))
            )
        self.assertEqual(self.breaker._states[other].cooldown_until, 1045.0)

    def test_client_errors_do_not_trip(self):
        """Case 5: 400, 401, 403, and 413 prove the host is alive."""
        lane = self.lane()
        for status in (400, 401, 403, 413, 400, 401):
            pusher = FakePusher(self.endpoint, status=status)
            with self.assertLogs("frigate.comms.webpush", level="WARNING"):
                lane._deliver(_task(pusher))
            self.assertEqual(pusher.send_count, 1)
        self.assertEqual(self.breaker.state_of(self.endpoint), "closed")
        self.assertTrue(self.breaker.is_healthy(self.endpoint))

    def test_neutral_outcome_closes_half_open_probe(self):
        self.trip()
        self.clock.value += 31
        self.assertTrue(self.breaker.try_acquire(self.endpoint))
        self.breaker.record_neutral(self.endpoint)
        self.assertEqual(self.breaker.state_of(self.endpoint), "closed")
        self.assertTrue(self.breaker.try_acquire(self.endpoint))

    def test_prune_forgets_removed_endpoints(self):
        self.trip()
        self.breaker.prune(set())
        self.assertEqual(self.breaker._states, {})


def _task(pusher: FakePusher, ttl: int = 0, age: float = 0.0) -> _DeliveryTask:
    return _DeliveryTask(
        user="admin",
        endpoint=_endpoint(pusher),
        pusher=pusher,  # type: ignore[arg-type]
        headers={"urgency": "high"},
        data="{}",
        ttl=ttl,
        enqueued_at=time.monotonic() - age,
    )


class TestSubscriptionErrors(_ClientTestCase):
    def test_exception_does_not_abort_other_subscriptions(self):
        """Case 6: request errors on one device leave the others unaffected."""
        client = self.client()
        timeout = FakePusher(
            "https://push.example.com/t/timeout", raises=requests.Timeout()
        )
        refused = FakePusher(
            "https://push.example.com/t/refused", raises=requests.ConnectionError()
        )
        good = FakePusher("https://push.example.com/t/good")
        other_host = FakePusher("https://other.example.com/t/good")
        client.web_pushers = {"admin": [timeout, refused, good, other_host]}

        _notify(client)

        self.assertTrue(
            _wait_until(
                lambda: good.finished_count == 1 and other_host.finished_count == 1
            )
        )
        self.assertEqual(timeout.send_count, 1)
        self.assertEqual(refused.send_count, 1)
        payload = json.loads(good.calls[0]["data"])
        self.assertEqual(payload["title"], "t")
        self.assertEqual(good.calls[0]["headers"]["urgency"], "high")


class TestExpiredCleanup(_UserDbTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.client = _make_client()

    def tearDown(self) -> None:
        # Stop the coordinator before the database it uses is closed and deleted
        self.client.stop()
        super().tearDown()

    def test_expired_endpoints_cleaned_on_coordinator(self):
        """Case 7: 404 and 410 cleanup runs on the coordinator thread only."""
        gone = "https://push.example.com/t/gone"
        expired = "https://push.example.com/t/expired"
        flaky = "https://push.example.com/t/flaky"
        good = "https://push.example.com/t/good"
        self.add_user(
            "admin",
            [_subscription(e) for e in (gone, expired, flaky, good)],
        )
        pushers = [
            FakePusher(gone, status=404),
            FakePusher(expired, status=410),
            FakePusher(flaky, status=502),
            FakePusher(good),
        ]
        self.client.web_pushers = {"admin": pushers}  # type: ignore[dict-item]
        threads: list[str] = []
        original_cleanup = self.client.cleanup_registrations

        def tracked_cleanup() -> None:
            threads.append(threading.current_thread().name)
            original_cleanup()

        self.client.cleanup_registrations = tracked_cleanup  # type: ignore[method-assign]

        with patch.object(
            webpush, "release_pooled_connection", wraps=release_pooled_connection
        ) as release:
            _start(self.client)
            _notify(self.client)
            self.assertTrue(
                _wait_until(
                    lambda: (
                        [t["endpoint"] for t in self.tokens("admin")] == [flaky, good]
                    )
                )
            )
            self.assertTrue(release.called)

        self.assertTrue(threads)
        self.assertEqual(set(threads), {"webpush-coordinator"})
        self.assertTrue(
            _wait_until(lambda: len(self.client.web_pushers.get("admin", [])) == 2)
        )
        self.assertIsInstance(self.client.web_pushers, dict)
        self.assertIsInstance(self.client.web_pushers["admin"], list)
        self.assertEqual(
            [p.subscription_info["endpoint"] for p in self.client.web_pushers["admin"]],
            [flaky, good],
        )
        self.assertEqual(self.client.expired_subs, {})

    def test_server_errors_never_delete_subscriptions(self):
        """Case 7: repeated 502 responses keep the subscription stored."""
        flaky = "https://push.example.com/t/flaky"
        self.add_user("admin", [_subscription(flaky)])
        pusher = FakePusher(flaky, status=502)
        self.client.web_pushers = {"admin": [pusher]}  # type: ignore[dict-item]
        _start(self.client)

        for _ in range(3):
            _notify(self.client)

        self.assertTrue(_wait_until(lambda: pusher.finished_count == 3))
        time.sleep(0.05)
        self.assertEqual(self.client.expired_subs, {})
        self.assertEqual([t["endpoint"] for t in self.tokens("admin")], [flaky])

    def test_database_error_requeues_expired_subscriptions(self):
        """Case 7: a failed cleanup keeps the expired endpoints for a retry."""
        gone = "https://push.example.com/t/gone"
        self.add_user("admin", [_subscription(gone)])
        self.client.expired_subs = {"admin": [gone]}

        with (
            patch.object(User, "update", side_effect=DatabaseError("db down")),
            patch.object(webpush, "release_pooled_connection") as release,
            self.assertLogs("frigate.comms.webpush", level="ERROR"),
        ):
            self.client.cleanup_registrations()

        release.assert_called_once()
        self.assertEqual(self.client.expired_subs, {"admin": [gone]})
        self.assertEqual(len(self.tokens("admin")), 1)

        self.client.cleanup_registrations()
        self.assertEqual(self.tokens("admin"), [])
        self.assertEqual(self.client.expired_subs, {})


class TestLogRedaction(unittest.TestCase):
    def test_logs_use_host_and_hash_only(self):
        """Case 8: logs never expose the endpoint path, query, or userinfo."""
        breaker = _EndpointBreakerRegistry()
        lane = _HostLane("push.example.com", breaker, MagicMock())
        base = "https://alice:SECRETPW@push.example.com/wpush/SECRETTOKEN?k=QUERYVAL"
        outcomes = [
            FakePusher(f"{base}1", status=502),
            FakePusher(f"{base}1", status=503),
            FakePusher(f"{base}1", status=500),
            FakePusher(f"{base}2", status=400),
            FakePusher(f"{base}3", status=404),
            FakePusher(f"{base}4", raises=requests.ConnectionError(base)),
            FakePusher(f"{base}4", raises=requests.Timeout(base)),
            FakePusher(f"{base}4", raises=requests.Timeout(base)),
        ]

        with self.assertLogs("frigate.comms.webpush", level="DEBUG") as logs:
            for pusher in outcomes:
                lane._deliver(_task(pusher))

        messages = [record.getMessage() for record in logs.records]
        self.assertTrue(messages)
        for message in messages:
            for secret in ("SECRETPW", "SECRETTOKEN", "QUERYVAL", "/wpush", "alice"):
                self.assertNotIn(secret, message)
            self.assertFalse(message.endswith("."), message)

        warnings = [r.getMessage() for r in logs.records if r.levelno >= 30]
        self.assertTrue(any(_endpoint_short_id(f"{base}1") in m for m in warnings))
        self.assertTrue(any(_endpoint_short_id(f"{base}4") in m for m in warnings))
        self.assertTrue(all("push.example.com" in m for m in warnings))


class TestErrorCodeLogging(unittest.TestCase):
    ENDPOINT = "https://push.example.com/wpush/SECRETTOKEN"

    def _deliver(self, content: Any, status: int = 400) -> str:
        """Deliver to a service that answers with the content, return the log."""
        lane = _HostLane("push.example.com", _EndpointBreakerRegistry(), MagicMock())
        pusher = FakePusher(self.ENDPOINT, status=status, content=content)

        with self.assertLogs("frigate.comms.webpush", level="DEBUG") as logs:
            self.assertFalse(lane._deliver(_task(pusher)))

        self.assertEqual(len(logs.records), 1)
        self.assertEqual(lane._breaker.state_of(self.ENDPOINT), "closed")
        return logs.records[0].getMessage()

    def test_error_code_is_logged_without_the_rest_of_the_body(self):
        for body in (
            {
                "error": {
                    "code": "INVALID_NOTIFICATION_SCHEMA",
                    "message": "SECRETBODY",
                    "requestId": "SECRETREQUEST",
                },
                "endpoint": self.ENDPOINT,
            },
            {"code": "INVALID_NOTIFICATION_SCHEMA", "requestId": "SECRETREQUEST"},
        ):
            with self.subTest(body=body):
                message = self._deliver(json.dumps(body).encode())
                self.assertTrue(
                    message.endswith(", error code INVALID_NOTIFICATION_SCHEMA"),
                    message,
                )
                self.assertNotIn("SECRET", message)
                self.assertNotIn("wpush", message)

    def test_unusable_bodies_are_ignored(self):
        def code(value: Any) -> bytes:
            return json.dumps({"error": {"code": value}}).encode()

        for content in (
            b"",
            b"SECRETBODY",
            b"\xff\xfe\x00",
            b"[" * 4000,
            b'"SECRET"',
            b"null",
            b'{"error": "SECRET"}',
            b'{"error": ["SECRET"]}',
            code(400),
            code(None),
            code(["SECRET"]),
            code(""),
            code("SECRET CODE"),
            code("SECRET\n"),
            code("SECRÉT"),
            code("https://push.example.com/SECRET"),
            code("SECRET" * 20),
            json.dumps({"code": "SECRET", "pad": "x" * 1_000_000}).encode(),
            None,
            "SECRET",
            MagicMock(),
        ):
            with self.subTest(content=repr(content)[:60]):
                message = self._deliver(content)
                self.assertIn(" :: 400 after ", message)
                self.assertTrue(message.endswith(" ms"), message)
                self.assertNotIn("SECR", message)

    def test_unreadable_body_does_not_stop_the_delivery(self):
        class BrokenResponse:
            status_code = 403

            @property
            def content(self) -> bytes:
                raise RuntimeError("SECRETBODY")

        lane = _HostLane("push.example.com", _EndpointBreakerRegistry(), MagicMock())
        pusher = FakePusher(self.ENDPOINT)

        with (
            patch.object(pusher, "send", return_value=BrokenResponse()),
            self.assertLogs("frigate.comms.webpush", level="DEBUG") as logs,
        ):
            self.assertFalse(lane._deliver(_task(pusher)))

        self.assertEqual(len(logs.records), 1)
        self.assertNotIn("SECRET", logs.records[0].getMessage())

    def test_statuses_with_their_own_handling_do_not_log_a_code(self):
        content = b'{"error": {"code": "SOME_CODE"}}'

        for status in (404, 410, 429, 503):
            with self.subTest(status=status):
                self.assertNotIn("SOME_CODE", self._deliver(content, status))


class TestStaleAndOverflow(unittest.TestCase):
    def setUp(self) -> None:
        self.breaker = _EndpointBreakerRegistry()
        self.lane = _HostLane("push.example.com", self.breaker, MagicMock())

    def tearDown(self) -> None:
        self.lane.stop(time.monotonic() + 1.0)

    def test_stale_tasks_are_dropped(self):
        """Case 9: realtime tasks expire after 60 s, ttl tasks at 300 s."""
        pusher = FakePusher("https://push.example.com/t/1")
        self.lane._deliver(_task(pusher, ttl=0, age=61))
        self.assertEqual(pusher.send_count, 0)
        self.lane._deliver(_task(pusher, ttl=0, age=5))
        self.assertEqual(pusher.send_count, 1)
        self.lane._deliver(_task(pusher, ttl=3600, age=200))
        self.assertEqual(pusher.send_count, 2)
        self.lane._deliver(_task(pusher, ttl=3600, age=301))
        self.lane._deliver(_task(pusher, ttl=30, age=31))
        self.assertEqual(pusher.send_count, 2)
        self.assertEqual(self.lane.stale_count, 3)

    def test_full_queue_drops_oldest(self):
        """Case 9: overflow evicts the oldest pending task."""
        lane = _HostLane(
            "push.example.com",
            self.breaker,
            MagicMock(),
            max_workers=1,
            queue_size=2,
        )
        self.addCleanup(lane.stop, time.monotonic() + 1.0)
        gate = threading.Event()
        self.addCleanup(gate.set)
        blocker = FakePusher("https://push.example.com/t/block", gate=gate)
        lane.enqueue(_task(blocker))
        self.assertTrue(blocker.started.wait(2))

        queued = [FakePusher(f"https://push.example.com/t/{i}") for i in range(3)]
        with self.assertLogs("frigate.comms.webpush", level="WARNING") as logs:
            for pusher in queued:
                lane.enqueue(_task(pusher))

        self.assertEqual(lane.dropped_count, 1)
        self.assertIn("queue full", logs.output[0])
        gate.set()
        self.assertTrue(
            _wait_until(lambda: all(p.finished_count == 1 for p in queued[1:]))
        )
        self.assertEqual(queued[0].send_count, 0)


class TestStopBudget(unittest.TestCase):
    def test_stop_shares_one_deadline_across_lanes(self):
        """Case 10: several blocked lanes still stop within the budget."""
        client = _make_client(stop_timeout_seconds=0.5)
        _start(client)
        gate = threading.Event()
        self.addCleanup(gate.set)
        pushers = [
            FakePusher(f"https://host{i}.example.com/t/{j}", gate=gate)
            for i in range(3)
            for j in range(2)
        ]
        client.web_pushers = {"admin": pushers}  # type: ignore[dict-item]
        _notify(client)
        self.assertTrue(_wait_until(lambda: all(p.send_count == 1 for p in pushers)))
        self.assertEqual(len(client._lanes), 3)

        start = time.monotonic()
        client.stop()
        self.assertLess(time.monotonic() - start, 1.0)
        self.assertFalse(client.notification_thread.is_alive())


class TestOverflowLane(unittest.TestCase):
    def test_hosts_beyond_limit_share_overflow_lane(self):
        """Hosts past max_host_lanes share one lane and warn only once."""
        client = _make_client(max_host_lanes=2)
        self.addCleanup(client.stop)

        with self.assertLogs("frigate.comms.webpush", level="WARNING") as logs:
            first = client._get_or_create_lane("https://a.example.com")
            second = client._get_or_create_lane("https://b.example.com")
            third = client._get_or_create_lane("https://c.example.com")
            fourth = client._get_or_create_lane("https://d.example.com")

        self.assertIsNot(first, second)
        self.assertEqual(
            set(client._lanes), {"https://a.example.com", "https://b.example.com"}
        )
        self.assertIs(third, client._overflow_lane)
        self.assertIs(fourth, third)
        self.assertIs(client._get_or_create_lane("https://a.example.com"), first)
        overflow_warnings = [m for m in logs.output if "push hosts in use" in m]
        self.assertEqual(len(overflow_warnings), 1)


class TestVapidClaims(unittest.TestCase):
    def test_claim_expiry_and_refresh_margin(self):
        """Case 11: exp is 12 h ahead while claims are re-signed hourly."""
        client = _make_client()
        client.web_pushers = {
            "admin": [FakePusher("https://push.example.com/t/1")]  # type: ignore[list-item]
        }

        with patch.object(webpush, "_now", return_value=1_000_000.0):
            client.check_registrations()

        claim = client.vapid.sign.call_args.args[0]
        self.assertEqual(claim["exp"], 1_000_000 + 12 * 3600)
        self.assertEqual(claim["aud"], "https://push.example.com")
        self.assertEqual(claim["sub"], "mailto:a@b.co")
        self.assertEqual(client.refresh, 1_000_000 + 3600)
        self.assertIn("https://push.example.com", client.claim_headers)

        client.vapid.sign.reset_mock()
        with patch.object(webpush, "_now", return_value=1_000_000.0 + 1800):
            client.check_registrations()
        client.vapid.sign.assert_not_called()

        with patch.object(webpush, "_now", return_value=1_000_000.0 + 3601):
            client.check_registrations()
        client.vapid.sign.assert_called_once()

    def test_no_subscriptions_skip_signing_and_clear_stale_claims(self):
        client = _make_client()
        client.check_registrations()
        client.vapid.sign.assert_not_called()
        self.assertEqual(client.claim_headers, {})
        self.assertEqual(client.refresh, 0)

        client.claim_headers = {"https://gone.example.com": {"Authorization": "x"}}
        with patch.object(webpush, "_now", return_value=1_000_000.0):
            client.check_registrations()
        client.vapid.sign.assert_not_called()
        self.assertEqual(client.claim_headers, {})
        self.assertEqual(client.refresh, 1_000_000 + 3600)

    def test_new_audience_forces_signing(self):
        client = _make_client()
        client.web_pushers = {
            "admin": [FakePusher("https://a.example.com/t/1")]  # type: ignore[list-item]
        }
        client.check_registrations()
        client.web_pushers = {
            "admin": [
                FakePusher("https://a.example.com/t/1"),  # type: ignore[list-item]
                FakePusher("https://b.example.com/t/1"),  # type: ignore[list-item]
            ]
        }
        client.check_registrations()
        self.assertEqual(
            set(client.claim_headers),
            {"https://a.example.com", "https://b.example.com"},
        )


class TestRequestReload(_UserDbTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.client = _make_client()

    def tearDown(self) -> None:
        # Stop the coordinator before the database it uses is closed and deleted
        self.client.stop()
        super().tearDown()

    def test_reload_updates_pushers_and_claims_on_coordinator(self):
        """Case 12: a reload picks up new subscriptions and signs new hosts."""
        client = self.client
        old = "https://old.example.com/t/1"
        new = "https://new.example.com/t/1"
        self.add_user("admin", [_subscription(old), _subscription(new)])
        client.web_pushers = {
            "admin": [FakePusher(old)]  # type: ignore[list-item]
        }
        client.check_registrations()
        self.assertEqual(set(client.claim_headers), {"https://old.example.com"})

        threads: list[str] = []
        original_reload = client._reload_dirty_users

        def tracked_reload() -> None:
            threads.append(threading.current_thread().name)
            original_reload()

        client._reload_dirty_users = tracked_reload  # type: ignore[method-assign]
        _start(client)
        client.request_reload("admin")

        self.assertTrue(
            _wait_until(lambda: len(client.web_pushers.get("admin", [])) == 2)
        )
        self.assertTrue(
            _wait_until(lambda: "https://new.example.com" in client.claim_headers)
        )
        self.assertEqual(set(threads), {"webpush-coordinator"})
        self.assertEqual(
            [p.subscription_info["endpoint"] for p in client.web_pushers["admin"]],
            [old, new],
        )

    def test_reload_failure_is_retried(self):
        client = self.client
        self.add_user("admin", [_subscription("https://a.example.com/t/1")])
        client._dirty_users = {"admin"}

        with (
            patch.object(User, "select", side_effect=InterfaceError("gone")),
            self.assertLogs("frigate.comms.webpush", level="ERROR"),
        ):
            client._run_maintenance()

        self.assertEqual(client._dirty_users, {"admin"})
        client._run_maintenance()
        self.assertEqual(client._dirty_users, set())
        self.assertEqual(len(client.web_pushers["admin"]), 1)


def _request(dispatcher: Any = None) -> Any:
    app = SimpleNamespace(
        frigate_config=SimpleNamespace(auth=SimpleNamespace(enabled=False))
    )
    if dispatcher is not None:
        app.dispatcher = dispatcher
    return SimpleNamespace(app=app, headers={})


class TestRegisterDeduplication(_UserDbTestCase):
    def test_reregistering_replaces_existing_endpoint(self):
        """Case 13: the same endpoint is stored once with the newest keys."""
        endpoint = "https://fcm.googleapis.com/fcm/send/abc"
        other = "https://web.push.apple.com/xyz"
        self.add_user("admin", [_subscription(endpoint, "b2xk"), _subscription(other)])
        web_push_client = MagicMock()
        request = _request(SimpleNamespace(web_push_client=web_push_client))

        response = register_notifications(
            request, {"sub": _subscription(endpoint, "bmV3")}
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            json.loads(response.body),
            {
                "success": True,
                "message": "Successfully saved token.",
                "restart_required": False,
            },
        )
        tokens = self.tokens("admin")
        self.assertEqual([t["endpoint"] for t in tokens], [other, endpoint])
        self.assertEqual(tokens[1]["keys"]["auth"], "bmV3")
        web_push_client.request_reload.assert_called_once_with("admin")

        register_notifications(request, {"sub": _subscription(endpoint, "bmV3")})
        self.assertEqual(len(self.tokens("admin")), 2)

    def test_missing_user_keeps_upstream_success(self):
        web_push_client = MagicMock()
        request = _request(SimpleNamespace(web_push_client=web_push_client))

        response = register_notifications(
            request, {"sub": _subscription("https://fcm.googleapis.com/fcm/send/a")}
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(User.select().count(), 0)
        web_push_client.request_reload.assert_not_called()

    def test_works_without_dispatcher(self):
        self.add_user("admin", [])
        response = register_notifications(
            _request(), {"sub": _subscription("https://fcm.googleapis.com/fcm/send/a")}
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(self.tokens("admin")), 1)

    def test_restart_required_without_push_client(self):
        """No push client runs when notifications were off at startup."""
        self.add_user("admin", [])
        response = register_notifications(
            _request(SimpleNamespace(web_push_client=None)),
            {"sub": _subscription("https://fcm.googleapis.com/fcm/send/a")},
        )
        self.assertEqual(response.status_code, 200)
        self.assertIs(json.loads(response.body)["restart_required"], True)
        self.assertEqual(len(self.tokens("admin")), 1)

    def test_invalid_subscription_still_rejected(self):
        self.add_user("admin", [])
        with self.assertLogs("frigate.api.notification", level="WARNING"):
            response = register_notifications(
                _request(), {"sub": _subscription("https://localhost/t")}
            )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(self.tokens("admin"), [])


class TestReleasePooledConnection(unittest.TestCase):
    def _pooled(self, *, closed: bool = False, in_tx: bool = False) -> MagicMock:
        db = MagicMock(spec=PooledSqliteDatabase)
        db.is_closed.return_value = closed
        db.in_transaction.return_value = in_tx
        return db

    def test_closes_idle_pooled_connection(self):
        """Case 14: an idle pooled connection is returned to the pool."""
        db = self._pooled()
        release_pooled_connection(db)
        db.close.assert_called_once()

    def test_skips_open_transaction_and_closed_connection(self):
        for db in (self._pooled(in_tx=True), self._pooled(closed=True)):
            release_pooled_connection(db)
            db.close.assert_not_called()

    def test_ignores_non_pooled_databases(self):
        db = MagicMock()
        release_pooled_connection(db)
        release_pooled_connection(None)
        db.close.assert_not_called()

    def test_swallows_driver_errors(self):
        db = self._pooled()
        db.close.side_effect = InterfaceError("already closed")
        with self.assertLogs("frigate.db.connection", level="DEBUG"):
            release_pooled_connection(db)

    def test_engine_reuses_shared_helper(self):
        self.assertIs(engine._release_pooled_db_connection, release_pooled_connection)


class TestRedirects(unittest.TestCase):
    def test_a_redirect_is_a_failed_delivery(self):
        breaker = MagicMock()
        on_expired = MagicMock()
        lane = _HostLane("push.example.com", breaker, on_expired)
        pusher = FakePusher("https://push.example.com/token", status=307)

        with self.assertLogs("frigate.comms.webpush", level="WARNING"):
            self.assertFalse(lane._deliver(_task(pusher)))

        breaker.record_success.assert_not_called()
        on_expired.assert_not_called()

    def test_a_redirect_is_returned_and_not_followed(self):
        paths: list[str] = []

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                paths.append(self.path)
                self.send_response(307 if self.path == "/push" else 200)
                self.send_header("Location", "/api/restart")
                self.send_header("Content-Length", "0")
                self.end_headers()

            def log_message(self, *args: Any) -> None:
                pass

        server = HTTPServer(("127.0.0.1", 0), Handler)
        self.addCleanup(server.server_close)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        endpoint = f"http://127.0.0.1:{server.server_port}/push"

        (pusher,) = _build_web_pushers("viewer", [_subscription(endpoint)])
        response = pusher.send(timeout=5)

        self.assertEqual(paths, ["/push"])
        self.assertEqual(response.status_code, 307)


class TestBareClientCompatibility(unittest.TestCase):
    def test_send_paths_work_without_delivery_state(self):
        client = WebPushClient.__new__(WebPushClient)
        client.notification_queue = MagicMock()
        client.web_pushers = {"admin": []}
        client.config = SimpleNamespace(notifications=SimpleNamespace(email="a@b.co"))
        client.check_registrations = MagicMock()
        client.send_notification_test()
        notification = client.notification_queue.put.call_args.args[0]
        self.assertIsInstance(notification, PushNotification)


if __name__ == "__main__":
    logging.disable(logging.NOTSET)
    unittest.main()
