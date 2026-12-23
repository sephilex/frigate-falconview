"""Tests for push notifications about recording outages."""

import datetime
import json
import threading
import unittest
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

from frigate.comms.webpush import WebPushClient

START_TIME = 1_800_000_000.0


def _camera(friendly_name: str | None = None, notifications: bool = True) -> Any:
    return SimpleNamespace(
        friendly_name=friendly_name,
        notifications=SimpleNamespace(enabled=notifications, cooldown=3600),
        watch_recording_outages=True,
    )


class TestRecordingOutageNotifications(unittest.TestCase):
    def _client(self, cameras: dict[str, Any]) -> WebPushClient:
        client = WebPushClient.__new__(WebPushClient)
        client.config = SimpleNamespace(
            cameras=cameras,
            notifications=SimpleNamespace(
                enabled=True, email="user@example.com", cooldown=3600
            ),
        )
        client.config_lock = threading.Lock()
        client.global_config_subscriber = MagicMock()
        client.global_config_subscriber.check_for_update.return_value = (None, None)
        client.config_subscriber = MagicMock()
        client.config_subscriber.check_for_updates.return_value = {}
        client.web_pushers = {"admin": []}
        client.user_cameras = {"admin": set(cameras)}
        client.suspended_cameras = dict.fromkeys(cameras, 0)
        client.last_camera_notification_time = dict.fromkeys(cameras, 0)
        client.last_notification_time = 0
        client.check_registrations = MagicMock()
        client._init_delivery()
        return client

    def _publish(
        self, client: WebPushClient, cameras: list[str], message_type: str = "outage"
    ) -> list[Any]:
        client.publish(
            "recording_outage",
            json.dumps(
                {
                    "type": message_type,
                    "cameras": [
                        {"camera": name, "start_time": START_TIME, "duration": 7500}
                        for name in cameras
                    ],
                }
            ),
        )
        return list(client.notification_queue.queue)

    def test_camera_list_is_filtered_per_user(self):
        client = self._client({"front_door": _camera(), "garage": _camera("The Shed")})
        client.web_pushers = {"admin": [], "limited": [], "nobody": [], "new": []}
        client.user_cameras = {
            "admin": {"front_door", "garage"},
            "limited": {"garage"},
            "nobody": set(),
        }
        sent = {n.user: n for n in self._publish(client, ["front_door", "garage"])}

        self.assertEqual(set(sent), {"admin", "limited"})
        self.assertIn("Front Door", sent["admin"].message)
        self.assertIn("The Shed", sent["admin"].message)
        self.assertNotIn("Front Door", sent["limited"].message)
        self.assertNotIn("Front Door", sent["limited"].title)
        self.assertNotIn("2", sent["limited"].title)
        self.assertNotIn("front_door", json.dumps(sent["limited"].payload))

    def test_ignores_cooldown_and_suspension_without_touching_them(self):
        client = self._client({"front_door": _camera()})
        now = datetime.datetime.now().timestamp()
        client.last_notification_time = now
        client.last_camera_notification_time = {"front_door": now}
        client.suspended_cameras = {"front_door": now + 3600}

        self.assertEqual(len(self._publish(client, ["front_door"])), 1)
        self.assertEqual(client.last_notification_time, now)
        self.assertEqual(client.last_camera_notification_time, {"front_door": now})
        self.assertEqual(client.suspended_cameras, {"front_door": now + 3600})

    def test_respects_disabled_notifications_and_unknown_cameras(self):
        client = self._client(
            {"front_door": _camera(), "garage": _camera(notifications=False)}
        )
        self.assertEqual(self._publish(client, ["garage", "deleted"]), [])
        (sent,) = self._publish(client, ["front_door", "garage", "deleted"])
        self.assertNotIn("Garage", sent.message)

    def test_requires_an_email(self):
        client = self._client({"front_door": _camera()})
        client.config.notifications.email = None
        self.assertEqual(self._publish(client, ["front_door"]), [])

    def test_type_and_ttl(self):
        client = self._client({"front_door": _camera()})

        for message_type in ("outage", "reminder", "recovery"):
            self._publish(client, ["front_door"], message_type)

        self.assertEqual(client.notification_queue.qsize(), 3)

        for sent in client.notification_queue.queue:
            self.assertEqual(sent.notification_type, "recording_outage")
            self.assertGreaterEqual(sent.ttl, 2 * 3600)

    def test_texts(self):
        client = self._client({"front_door": _camera(), "garage": _camera("The Shed")})
        since = datetime.datetime.fromtimestamp(START_TIME).strftime("%b %d %H:%M")

        for message_type in ("outage", "reminder", "recovery"):
            self._publish(client, ["front_door", "garage"], message_type)

        outage, reminder, recovery = client.notification_queue.queue
        self.assertEqual(outage.title, "Recording Outage: 2 Cameras")
        self.assertEqual(
            outage.message,
            f"No new recordings from Front Door (since {since}), "
            f"The Shed (since {since})",
        )
        self.assertEqual(reminder.title, "Recording Outage Continues: 2 Cameras")
        self.assertEqual(reminder.message, outage.message)
        self.assertEqual(recovery.title, "Recording Restored: 2 Cameras")
        self.assertEqual(
            recovery.message,
            "Recording again on Front Door (after 2h 5m), The Shed (after 2h 5m)",
        )

    def test_links_to_a_single_camera(self):
        client = self._client({"front_door": _camera(), "garage": _camera()})
        (single,) = self._publish(client, ["front_door"])
        self.assertEqual(single.title, "Recording Outage: Front Door")
        self.assertEqual(single.direct_url, "/#front_door")
        self.assertEqual(
            self._publish(client, ["front_door", "garage"])[-1].direct_url, "/"
        )

    def test_long_lists_are_shortened(self):
        cameras = {f"cam_{i}": _camera("摄" * 100 + f" {i}") for i in range(12)}
        (sent,) = self._publish(self._client(cameras), list(cameras))
        self.assertTrue(sent.message.endswith(" and 7 more"))
        # push services only accept about 4 KB
        self.assertLess(len(json.dumps(sent.message)), 3000)


if __name__ == "__main__":
    unittest.main()
