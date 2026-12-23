"""Tests for the format and the retries of recording outage pushes.

They run the real Dispatcher, WebPushClient and outage monitor and only
replace the network request that sends a push.
"""

import json
import os
import tempfile
import threading
import time
import unittest
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

import requests
from peewee import SqliteDatabase

from frigate.comms.dispatcher import Dispatcher
from frigate.comms.webpush import WebPushClient
from frigate.config import FrigateConfig
from frigate.config.holder import ConfigHolder
from frigate.models import Recordings
from frigate.record.outage_monitor import RecordingOutageMonitor
from frigate.test.test_webpush_delivery import (
    FakePusher,
    _make_client,
    _start,
    _wait_until,
)

CAMERAS = ("front", "back")
OFFLINE = requests.ConnectionError("network is unreachable")


def _config() -> FrigateConfig:
    return FrigateConfig(
        mqtt={"enabled": False},
        notifications={"enabled": True, "email": "user@example.com", "cooldown": 0},
        record={
            "enabled": True,
            "continuous": {"days": 7},
            "outage_alert": {"enabled": True},
        },
        cameras={
            name: {
                "ffmpeg": {
                    "inputs": [
                        {
                            "path": f"rtsp://10.0.0.1:554/{name}",
                            "roles": ["detect", "record"],
                        }
                    ]
                },
                "detect": {"height": 1080, "width": 1920, "fps": 5},
            }
            for name in CAMERAS
        },
    )


class ScriptedPusher(FakePusher):
    """A FakePusher that remembers which pushes were accepted."""

    def __init__(self, endpoint: str, **kwargs: Any) -> None:
        super().__init__(endpoint, **kwargs)
        self.accepted: list[dict[str, Any]] = []

    def send(self, headers, ttl, data, timeout):
        response = super().send(headers, ttl, data, timeout)

        if 200 <= response.status_code < 300:
            self.accepted.append(json.loads(data))

        return response

    def go_online(self) -> None:
        self.raises = None
        self.status = 201


class _OutagePushTestCase(unittest.TestCase):
    def setUp(self) -> None:
        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        self.state_path = os.path.join(temp_dir.name, "state.json")

        for context in (
            patch.dict(os.environ, {"CONFIG_FILE": f"{temp_dir.name}/config.yml"}),
            # these open sockets that would block the garbage collector
            patch("frigate.comms.dispatcher.AudioActivityManager"),
            patch("frigate.comms.dispatcher.CameraActivityManager"),
        ):
            context.start()
            self.addCleanup(context.stop)

        self.config = _config()
        self.phone = ScriptedPusher("https://fcm.example.com/t/phone")
        self.tablet = ScriptedPusher("https://apple.example.com/t/tablet")

    def _set_up(self, *pushers: ScriptedPusher, **kwargs: Any) -> WebPushClient:
        kwargs.setdefault("breaker_backoff_seconds", (0.01,))
        client = _make_client(**kwargs)
        client.config = self.config
        client.config_lock = threading.Lock()
        client.global_config_subscriber = MagicMock()
        client.global_config_subscriber.check_for_update.return_value = (None, None)
        client.config_subscriber = MagicMock()
        client.config_subscriber.check_for_updates.return_value = {}
        client.suspended_cameras = dict.fromkeys(CAMERAS, 0)
        client.last_camera_notification_time = dict.fromkeys(CAMERAS, 0)
        client.last_notification_time = 0
        client.user_cameras = {"admin": set(CAMERAS), "viewer": set(CAMERAS)}
        client.web_pushers = {"admin": list(pushers)} if pushers else {}
        client._outage_retry_backoff = (0.01,)
        self.client = client
        self.addCleanup(client.stop)
        _start(client)

        self.mqtt = MagicMock()
        self.websocket = MagicMock()
        self.dispatcher = Dispatcher(
            self.config,
            MagicMock(),
            MagicMock(),
            {},
            [self.mqtt, client, self.websocket],
        )
        return client

    def _publish(self, message_type: str, *cameras: str) -> None:
        self.dispatcher.publish(
            "recording_outage",
            json.dumps(
                {
                    "type": message_type,
                    "cameras": [
                        {"camera": name, "start_time": 1.8e9, "duration": 960}
                        for name in cameras
                    ],
                }
            ),
        )

    def _wait_for_failures(self, *pushers: ScriptedPusher, count: int = 1) -> None:
        self.assertTrue(
            _wait_until(lambda: all(p.finished_count >= count for p in pushers), 10)
        )

    def _wait_for_idle(self) -> None:
        self.assertTrue(_wait_until(lambda: not self.client._outage_messages, 10))

    def _titles(self, pusher: ScriptedPusher) -> list[str]:
        return [push["title"] for push in pusher.accepted]


class TestOutagePushRetry(_OutagePushTestCase):
    # failures

    def test_retries_after_the_component_raised(self):
        client = self._set_up(self.phone)
        sign = client.vapid.sign.side_effect
        failures = iter([RuntimeError("signing failed")])

        def flaky(claim: dict[str, Any]) -> dict[str, str]:
            for error in failures:
                raise error
            return sign(claim)

        client.vapid.sign.side_effect = flaky
        self._publish("outage", *CAMERAS)
        self.assertTrue(_wait_until(lambda: len(self.phone.accepted) == 1, 10))
        self._wait_for_idle()
        self.assertEqual(self._titles(self.phone), ["Recording Outage: 2 Cameras"])
        self.assertEqual(self.mqtt.publish.call_count, 1)
        self.assertEqual(self.websocket.publish.call_count, 1)

    def test_failing_config_update_does_not_lose_the_message(self):
        client = self._set_up(self.phone)
        client.config_subscriber.check_for_updates.side_effect = RuntimeError("zmq")
        self._publish("outage", "front")
        self.assertTrue(_wait_until(lambda: len(self.phone.accepted) == 1, 10))

    def test_retries_until_the_network_is_back(self):
        self.phone.raises = self.tablet.raises = OFFLINE
        self._set_up(self.phone, self.tablet)
        self._publish("outage", *CAMERAS)
        self._wait_for_failures(self.phone, self.tablet, count=2)

        self.phone.go_online()
        self.tablet.go_online()
        self._wait_for_idle()
        # whichever came back in time got it, but nobody got it twice
        self.assertTrue(self.phone.accepted or self.tablet.accepted)
        self.assertLessEqual(len(self.phone.accepted), 1)
        self.assertLessEqual(len(self.tablet.accepted), 1)
        self.assertEqual(self.mqtt.publish.call_count, 1)
        self.assertEqual(self.websocket.publish.call_count, 1)

    def test_retries_error_responses(self):
        for status in (429, 503, 400):
            with self.subTest(status=status):
                pusher = ScriptedPusher(
                    f"https://fcm.example.com/t/{status}", status=status
                )
                self._set_up(pusher)
                self._publish("outage", "front")
                self._wait_for_failures(pusher)
                self.assertEqual(pusher.accepted, [])
                pusher.go_online()
                self.assertTrue(_wait_until(lambda: len(pusher.accepted) == 1, 10))

    def test_retries_while_the_endpoint_is_paused(self):
        self.phone.raises = OFFLINE
        self._set_up(
            self.phone, breaker_failure_threshold=1, breaker_backoff_seconds=(1.5,)
        )
        self._publish("outage", "front")
        self._wait_for_failures(self.phone)
        self.phone.go_online()
        self.assertTrue(_wait_until(lambda: len(self.phone.accepted) == 1, 10))
        self.assertGreaterEqual(
            next(iter(self.client._lanes.values())).skipped_count, 1
        )

    # no duplicates

    def test_partial_success_is_not_repeated(self):
        self.tablet.status = 503
        self._set_up(self.phone, self.tablet)
        self._publish("outage", *CAMERAS)
        self._wait_for_failures(self.phone, self.tablet)
        self._wait_for_idle()
        # longer than the coordinator needs to notice a due retry
        time.sleep(1.2)
        self.assertEqual(self.phone.send_count, 1)
        self.assertEqual(self.tablet.send_count, 1)

    def test_success_for_one_of_several_users_is_enough(self):
        self.tablet.status = 503
        client = self._set_up(self.phone)
        client.web_pushers = {"admin": [self.phone], "viewer": [self.tablet]}
        self._publish("outage", *CAMERAS)
        self._wait_for_failures(self.phone, self.tablet)
        self._wait_for_idle()
        self.assertEqual(self.phone.send_count, 1)

    def test_does_not_retry_while_a_delivery_is_running(self):
        gate = threading.Event()
        self.addCleanup(gate.set)
        self.tablet.gate = gate
        self.phone.raises = OFFLINE
        self._set_up(self.phone, self.tablet)
        self._publish("outage", "front")
        self._wait_for_failures(self.phone)
        time.sleep(1.2)
        self.assertEqual(self.phone.send_count, 1)
        gate.set()
        self._wait_for_idle()
        self.assertEqual(self.phone.send_count, 1)
        self.assertEqual(len(self.tablet.accepted), 1)

    # outdated messages

    def test_recovery_replaces_an_undelivered_outage(self):
        self.phone.raises = OFFLINE
        self._set_up(self.phone)
        self._publish("outage", *CAMERAS)
        self._wait_for_failures(self.phone)
        self._publish("recovery", *CAMERAS)
        self.phone.go_online()
        self._wait_for_idle()
        self.assertEqual(self._titles(self.phone), ["Recording Restored: 2 Cameras"])

    def test_partial_recovery_keeps_the_other_cameras(self):
        self.phone.raises = OFFLINE
        self._set_up(self.phone)
        self._publish("outage", *CAMERAS)
        self._wait_for_failures(self.phone)
        self._publish("recovery", "front")
        self.phone.go_online()
        self._wait_for_idle()
        self.assertEqual(
            sorted(self._titles(self.phone)),
            ["Recording Outage: Back", "Recording Restored: Front"],
        )

    def test_reminder_replaces_an_undelivered_outage(self):
        self.phone.raises = OFFLINE
        self._set_up(self.phone)
        self._publish("outage", "front")
        self._wait_for_failures(self.phone)
        self._publish("reminder", "front")
        self.phone.go_online()
        self._wait_for_idle()
        self.assertEqual(
            self._titles(self.phone), ["Recording Outage Continues: Front"]
        )

    def test_cameras_that_were_turned_off_are_dropped(self):
        self.phone.raises = OFFLINE
        self._set_up(self.phone)
        self._publish("outage", *CAMERAS)
        self._wait_for_failures(self.phone)
        self.config.cameras["front"].enabled = False
        self.config.cameras["back"].record.enabled = False
        self._wait_for_idle()
        self.phone.go_online()
        self.assertEqual(self.phone.accepted, [])

    # nothing to retry

    def test_no_retry_without_subscriptions(self):
        self._set_up()
        self._publish("outage", *CAMERAS)
        self._wait_for_idle()

    def test_expired_subscriptions_end_the_retries(self):
        self.phone.status = 410
        client = self._set_up(self.phone)

        def cleanup() -> None:
            client.expired_subs = {}
            client.web_pushers = {}

        client.cleanup_registrations = cleanup
        self._publish("outage", *CAMERAS)
        self._wait_for_failures(self.phone)
        self._wait_for_idle()

    def test_other_notifications_are_not_retried(self):
        self.phone.status = 503
        client = self._set_up(self.phone)
        self.dispatcher.publish("notification_test", "")
        self.dispatcher.publish(
            "camera_monitoring", json.dumps({"camera": "front", "message": "m"})
        )
        self._wait_for_failures(self.phone, count=2)
        time.sleep(1.2)
        self.assertEqual(self.phone.send_count, 2)
        self.assertEqual(client._outage_messages, [])

    # threads

    def test_dropped_queue_entries_are_retried(self):
        """A full lane discards its oldest entry, which must not be forgotten."""
        gate = threading.Event()
        self.addCleanup(gate.set)
        blocker = ScriptedPusher("https://fcm.example.com/t/blocker", gate=gate)
        client = self._set_up(blocker, per_host_workers=1, host_queue_size=1)
        self.dispatcher.publish("notification_test", "")
        self.assertTrue(blocker.started.wait(5))

        client.web_pushers = {"admin": [self.phone]}
        self._publish("outage", "front")
        self.assertTrue(
            _wait_until(lambda: next(iter(client._lanes.values()))._queue.qsize() == 1)
        )
        self.dispatcher.publish("notification_test", "")
        self.assertTrue(
            _wait_until(lambda: next(iter(client._lanes.values())).dropped_count >= 1)
        )
        gate.set()
        self.assertTrue(
            _wait_until(
                lambda: "Recording Outage: Front" in self._titles(self.phone), 10
            )
        )

    def test_stop_is_quick_while_waiting_to_retry(self):
        self.phone.raises = OFFLINE
        client = self._set_up(self.phone)
        client._outage_retry_backoff = (300.0,)
        self._publish("outage", *CAMERAS)
        self._wait_for_failures(self.phone)
        started = time.monotonic()
        client.stop()
        self.assertLess(time.monotonic() - started, 1.5)
        self.assertFalse(client.notification_thread.is_alive())
        self.assertEqual(self.phone.send_count, 1)

    def test_monitor_alert_arrives_without_waiting_for_the_reminder(self):
        """The network and the cameras fail together, then the network returns."""
        self.phone.raises = OFFLINE
        self._set_up(self.phone)
        clock = [0.0]
        db = SqliteDatabase(":memory:")
        self.addCleanup(db.close)

        with db.bind_ctx([Recordings]):
            db.create_tables([Recordings])
            monitor = RecordingOutageMonitor(
                ConfigHolder(self.config),
                self.dispatcher,
                threading.Event(),
                state_path=self.state_path,
                monotonic=lambda: clock[0],
            )

            for _ in range(17):
                clock[0] += 60
                monitor.check()

            self._wait_for_failures(self.phone)
            self.phone.go_online()
            self._wait_for_idle()

            for _ in range(30):
                clock[0] += 60
                monitor.check()

        self.assertEqual(self._titles(self.phone), ["Recording Outage: 2 Cameras"])
        self.assertEqual(self.mqtt.publish.call_count, 1)


class StrictPusher(ScriptedPusher):
    """A push service that only knows the notification types of upstream."""

    def send(self, headers, ttl, data, timeout):
        push = json.loads(data)

        if push["type"] != "test" and not (push["type"] == "alert" and push["id"]):
            self.status = 400
            self.content = b'{"error": {"code": "INVALID_NOTIFICATION_SCHEMA"}}'

        return super().send(headers, ttl, data, timeout)


class TestOutagePushFormat(_OutagePushTestCase):
    def test_strict_push_service_accepts_every_message(self):
        phone = StrictPusher("https://push.example.com/t/phone")
        self._set_up(phone)

        for count, message_type in enumerate(("outage", "reminder", "recovery"), 1):
            self._publish(message_type, "front")
            self._wait_for_failures(phone, count=count)

        self._wait_for_idle()
        self.assertEqual(
            self._titles(phone),
            [
                "Recording Outage: Front",
                "Recording Outage Continues: Front",
                "Recording Restored: Front",
            ],
        )
        self.assertEqual(phone.send_count, 3)
        self.assertEqual({call["ttl"] for call in phone.calls}, {12 * 3600})
        self.assertEqual(
            set(phone.accepted[0]),
            {"title", "message", "direct_url", "image", "id", "type"},
        )
        self.assertEqual(phone.accepted[0]["direct_url"], "/#front")
        # an alert would be opened as the review item with that id
        self.assertEqual({push["type"] for push in phone.accepted}, {"test"})
        self.assertTrue(all(push["id"] for push in phone.accepted))

    def test_ids_are_unique_and_differ_from_review_ids(self):
        self._set_up(self.phone)

        # the clock can stand still or repeat between messages
        with patch("frigate.comms.webpush._now", return_value=1718987129.308396):
            for count in range(1, 21):
                self._publish("outage", "front")
                self._wait_for_failures(self.phone, count=count)

        ids = [push["id"] for push in self.phone.accepted]
        self.assertEqual(len(set(ids)), 20)

        for push_id in ids:
            self.assertRegex(push_id, r"^[0-9]+\.[0-9]{6}-[a-z0-9]+$")
            self.assertLessEqual(len(push_id), 30)
            # review and event ids always end in 6 random characters
            self.assertNotRegex(push_id, r"-[a-z0-9]{6}$")

    def test_retries_keep_the_id(self):
        self.phone.raises = OFFLINE
        self._set_up(self.phone)
        self._publish("outage", *CAMERAS)
        self._wait_for_failures(self.phone, count=2)
        # still the same message after one of its cameras recovered
        self._publish("recovery", "front")
        self.phone.go_online()
        self._wait_for_idle()

        ids: dict[str, set[str]] = {
            "Recording Outage": set(),
            "Recording Restored": set(),
        }

        for call in self.phone.calls:
            push = json.loads(call["data"])
            ids[push["title"].split(":")[0]].add(push["id"])

        self.assertEqual([len(found) for found in ids.values()], [1, 1])
        self.assertTrue(all(all(found) for found in ids.values()))
        self.assertNotEqual(*ids.values())

    def test_every_device_gets_the_same_id(self):
        client = self._set_up(self.phone, self.tablet)
        client.web_pushers = {"admin": [self.phone], "viewer": [self.tablet]}
        self._publish("outage", "front")
        self._wait_for_failures(self.phone, self.tablet)
        self.assertEqual(self.phone.accepted[0]["id"], self.tablet.accepted[0]["id"])

    def test_mqtt_and_websocket_payload_is_unchanged(self):
        self._set_up(self.phone)
        payload = json.dumps(
            {
                "type": "outage",
                "cameras": [{"camera": "front", "start_time": 1.8e9, "duration": 960}],
            }
        )
        self.dispatcher.publish("recording_outage", payload)
        self._wait_for_failures(self.phone)

        for communicator in (self.mqtt, self.websocket):
            communicator.publish.assert_called_once_with(
                "recording_outage", payload, False
            )

    def test_other_notifications_are_unchanged(self):
        client = self._set_up(self.phone)
        front = self.config.cameras["front"]
        front.semantic_search.triggers = {
            "car": SimpleNamespace(actions=["notification"])
        }
        review = {
            "id": "1718987129.308396-fqk5ka",
            "camera": "front",
            "severity": "alert",
            "thumb_path": "/media/frigate/clips/review/thumb.webp",
            "data": {"objects": ["person"], "sub_labels": [], "zones": ["yard"]},
        }
        messages = [
            ("notification_test", ""),
            (
                "camera_monitoring",
                json.dumps({"camera": "front", "message": "Someone is here"}),
            ),
            (
                "triggers",
                json.dumps(
                    {
                        "name": "car",
                        "camera": "front",
                        "event_id": "1.2-abcdef",
                        "type": "thumbnail",
                        "score": 0.85,
                    }
                ),
            ),
            (
                "reviews",
                json.dumps({"type": "new", "before": review, "after": review}),
            ),
        ]

        for count, (topic, payload) in enumerate(messages, 1):
            self.dispatcher.publish(topic, payload)
            self._wait_for_failures(self.phone, count=count)

        self.assertEqual(client.last_notification_time > 0, True)
        self.assertEqual([call["ttl"] for call in self.phone.calls], [0, 0, 0, 0])
        self.assertEqual(
            self.phone.accepted,
            [
                {
                    "title": "Test Notification",
                    "message": "This is a test notification from Frigate.",
                    "direct_url": "/",
                    "image": "",
                    "id": "",
                    "type": "test",
                },
                {
                    "title": "Front: Monitoring Alert",
                    "message": "Someone is here",
                    "direct_url": "",
                    "image": "",
                    "id": "",
                    "type": "alert",
                },
                {
                    "title": "car triggered on Front",
                    "message": "Thumbnail trigger fired for Front with score 0.85",
                    "direct_url": "/explore?event_id=1.2-abcdef",
                    "image": "clips/triggers/front/1.2-abcdef.webp",
                    "id": "",
                    "type": "alert",
                },
                {
                    "title": "Person detected in Yard",
                    "message": "Detected on Front",
                    "direct_url": "/#front",
                    "image": "/clips/review/thumb.webp",
                    "id": "1718987129.308396-fqk5ka",
                    "type": "alert",
                },
            ],
        )


if __name__ == "__main__":
    unittest.main()
