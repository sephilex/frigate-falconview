"""Unit tests for B3b-2 MQTT runtime hot reload and dynamic stats interval."""

import threading
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from frigate.comms.dispatcher import Dispatcher
from frigate.comms.mqtt import MqttClient
from frigate.const import FREQUENCY_STATS_POINTS
from frigate.stats.emitter import StatsEmitter


def _make_mqtt_config(**overrides) -> SimpleNamespace:
    """Build a minimal MqttConfig-like namespace."""
    defaults = {
        "enabled": True,
        "host": "broker.local",
        "port": 1883,
        "topic_prefix": "frigate",
        "client_id": "frigate",
        "stats_interval": 60,
        "user": None,
        "password": None,
        "tls_ca_certs": None,
        "tls_client_cert": None,
        "tls_client_key": None,
        "tls_insecure": None,
        "qos": 0,
    }
    defaults.update(overrides)
    return SimpleNamespace(**defaults)


def _make_config(mqtt_config: SimpleNamespace | None = None) -> MagicMock:
    """Build a minimal FrigateConfig mock for MqttClient tests."""
    config = MagicMock()
    config.mqtt = mqtt_config or _make_mqtt_config()
    config.cameras = {}
    config.notifications.enabled_in_config = False
    config.notifications.enabled = False
    config.active_profile = None
    return config


class TestMqttClientReload(unittest.TestCase):
    """Tests for MqttClient dormant state and reload() transitions."""

    def test_dormant_start_does_not_connect_and_safe_ops(self) -> None:
        config = _make_config(_make_mqtt_config(enabled=False))

        with patch("frigate.comms.mqtt.mqtt.Client") as client_cls:
            client = MqttClient(config)
            client.subscribe(MagicMock())

            client_cls.assert_not_called()
            self.assertIsNone(client.client)
            self.assertFalse(client.connected)

            # publish and stop must be silent, safe no-ops
            client.publish("available", "online", retain=True)
            client.stop()

    def test_reload_false_to_false_is_noop(self) -> None:
        config_a = _make_config(_make_mqtt_config(enabled=False, host="a.local"))
        config_b = _make_config(_make_mqtt_config(enabled=False, host="b.local"))

        with patch("frigate.comms.mqtt.mqtt.Client") as client_cls:
            client = MqttClient(config_a)
            client.subscribe(MagicMock())
            client.reload(config_b)

            client_cls.assert_not_called()
            self.assertIsNone(client.client)
            self.assertFalse(client.connected)

    def test_reload_false_to_true_starts_client(self) -> None:
        config_off = _make_config(_make_mqtt_config(enabled=False))
        config_on = _make_config(
            _make_mqtt_config(enabled=True, host="new.broker", port=1884)
        )

        with patch("frigate.comms.mqtt.mqtt.Client") as client_cls:
            paho_instance = MagicMock()
            client_cls.return_value = paho_instance

            client = MqttClient(config_off)
            client.subscribe(MagicMock())
            client_cls.assert_not_called()

            client.reload(config_on)

            client_cls.assert_called_once()
            paho_instance.connect_async.assert_called_once_with("new.broker", 1884, 60)
            paho_instance.loop_start.assert_called_once()
            self.assertIs(client.client, paho_instance)

    def test_reload_true_to_false_publishes_offline_and_stops_client(self) -> None:
        config_on = _make_config(
            _make_mqtt_config(enabled=True, topic_prefix="old_prefix", qos=1)
        )
        config_off = _make_config(_make_mqtt_config(enabled=False))

        with patch("frigate.comms.mqtt.mqtt.Client") as client_cls:
            old_paho = MagicMock()
            client_cls.return_value = old_paho

            client = MqttClient(config_on)
            client.subscribe(MagicMock())
            client.connected = True

            client.reload(config_off)

            old_paho.publish.assert_called_once_with(
                "old_prefix/available", "offline", qos=1, retain=True
            )
            old_paho.disconnect.assert_called_once()
            old_paho.loop_stop.assert_called_once()
            self.assertIsNone(client.client)
            self.assertFalse(client.connected)

    def test_reload_reconnects_on_connection_field_changes(self) -> None:
        field_changes = [
            ("host", "other.broker"),
            ("port", 8883),
            ("topic_prefix", "frigate2"),
            ("client_id", "frigate-2"),
            ("user", "alice"),
            ("password", "secret"),
            ("tls_ca_certs", "/etc/ssl/ca.pem"),
            ("tls_client_cert", "/etc/ssl/client.pem"),
            ("tls_client_key", "/etc/ssl/client.key"),
            ("tls_insecure", True),
        ]

        for field, new_value in field_changes:
            with self.subTest(field=field):
                old_paho = MagicMock()
                new_paho = MagicMock()
                old_cfg = _make_config(_make_mqtt_config(enabled=True))
                new_cfg = _make_config(
                    _make_mqtt_config(enabled=True, **{field: new_value})
                )

                with patch(
                    "frigate.comms.mqtt.mqtt.Client", side_effect=[old_paho, new_paho]
                ):
                    client = MqttClient(old_cfg)
                    client.subscribe(MagicMock())
                    client.connected = True

                    client.reload(new_cfg)

                    old_paho.publish.assert_called_once_with(
                        "frigate/available", "offline", qos=0, retain=True
                    )
                    old_paho.disconnect.assert_called_once()
                    old_paho.loop_stop.assert_called_once()
                    new_paho.connect_async.assert_called_once()
                    new_paho.loop_start.assert_called_once()
                    self.assertIs(client.client, new_paho)

    def test_reload_fast_path_stats_interval_keeps_client(self) -> None:
        old_cfg = _make_config(_make_mqtt_config(stats_interval=60))
        new_cfg = _make_config(_make_mqtt_config(stats_interval=30))

        with patch("frigate.comms.mqtt.mqtt.Client") as client_cls:
            paho_instance = MagicMock()
            client_cls.return_value = paho_instance

            client = MqttClient(old_cfg)
            client.subscribe(MagicMock())
            client.connected = True

            client.reload(new_cfg)

            self.assertEqual(client_cls.call_count, 1)
            paho_instance.disconnect.assert_not_called()
            paho_instance.loop_stop.assert_not_called()
            paho_instance.subscribe.assert_not_called()
            self.assertIs(client.client, paho_instance)

    def test_reload_fast_path_qos_resubscribes_without_reconnect(self) -> None:
        old_cfg = _make_config(_make_mqtt_config(qos=0, topic_prefix="frigate"))
        new_cfg = _make_config(_make_mqtt_config(qos=2, topic_prefix="frigate"))

        with patch("frigate.comms.mqtt.mqtt.Client") as client_cls:
            paho_instance = MagicMock()
            client_cls.return_value = paho_instance

            client = MqttClient(old_cfg)
            client.subscribe(MagicMock())
            client.connected = True

            client.reload(new_cfg)

            self.assertEqual(client_cls.call_count, 1)
            paho_instance.disconnect.assert_not_called()
            paho_instance.loop_stop.assert_not_called()
            paho_instance.subscribe.assert_called_once_with("frigate/#", qos=2)
            self.assertIs(client.client, paho_instance)

    def test_reload_failing_connect_async_logs_and_does_not_crash(self) -> None:
        old_cfg = _make_config(_make_mqtt_config(enabled=False))
        new_cfg = _make_config(_make_mqtt_config(enabled=True, host="bad.broker"))

        with patch("frigate.comms.mqtt.mqtt.Client") as client_cls:
            paho_instance = MagicMock()
            paho_instance.connect_async.side_effect = OSError("broker unreachable")
            client_cls.return_value = paho_instance

            client = MqttClient(old_cfg)
            client.subscribe(MagicMock())

            with self.assertLogs("frigate.comms.mqtt", level="ERROR") as logs:
                client.reload(new_cfg)

            self.assertTrue(
                any("Unable to connect to MQTT server" in msg for msg in logs.output)
            )
            self.assertIsNone(client.client)
            self.assertFalse(client.connected)

    def test_reload_retries_same_config_after_tls_failure(self) -> None:
        mqtt_cfg = _make_mqtt_config(
            enabled=True,
            host="tls.broker",
            port=8883,
            tls_ca_certs="/etc/ssl/ca.pem",
        )
        cfg_initial = _make_config(mqtt_cfg)
        cfg_resaved = _make_config(_make_mqtt_config(**vars(mqtt_cfg)))

        failing_paho = MagicMock()
        failing_paho.tls_set.side_effect = OSError("missing CA cert")
        working_paho = MagicMock()

        with patch(
            "frigate.comms.mqtt.mqtt.Client",
            side_effect=[failing_paho, working_paho],
        ) as client_cls:
            client = MqttClient(cfg_initial)
            with self.assertLogs("frigate.comms.mqtt", level="ERROR") as logs:
                client.subscribe(MagicMock())

            self.assertTrue(
                any("Unable to configure MQTT client" in msg for msg in logs.output)
            )
            self.assertIsNone(client.client)
            self.assertFalse(client.connected)

            # Re-saving identical config after fixing certs on disk must retry _start()
            client.reload(cfg_resaved)

            self.assertEqual(client_cls.call_count, 2)
            working_paho.tls_set.assert_called_once_with("/etc/ssl/ca.pem")
            working_paho.connect_async.assert_called_once_with("tls.broker", 8883, 60)
            working_paho.loop_start.assert_called_once()
            self.assertIs(client.client, working_paho)

    def test_stale_callbacks_ignored(self) -> None:
        cfg = _make_config(_make_mqtt_config(enabled=True))
        client = MqttClient(cfg)
        old_paho = MagicMock()
        new_paho = MagicMock()
        client.client = new_paho
        client.connected = True

        client._on_disconnect(old_paho, None, None, 0, None)
        self.assertTrue(client.connected)

        client.connected = False
        client._on_connect(old_paho, None, None, 0, None)
        self.assertFalse(client.connected)
        old_paho.subscribe.assert_not_called()

    def test_teardown_skips_loop_stop_on_paho_thread(self) -> None:
        cfg = _make_config(_make_mqtt_config(enabled=True))
        client = MqttClient(cfg)
        paho_instance = MagicMock()
        paho_instance._thread = threading.current_thread()

        client._teardown_client(paho_instance)

        paho_instance.disconnect.assert_called_once()
        paho_instance.loop_stop.assert_not_called()


class TestDispatcherReloadMqtt(unittest.TestCase):
    """Tests for Dispatcher.reload_mqtt wiring."""

    def test_reload_mqtt_delegates_to_mqtt_client(self) -> None:
        initial_cfg = _make_config(_make_mqtt_config(enabled=False))
        updated_cfg = _make_config(_make_mqtt_config(enabled=True, host="new.host"))
        mqtt_client = MagicMock(spec=MqttClient)

        with (
            patch("frigate.comms.dispatcher.CameraActivityManager"),
            patch("frigate.comms.dispatcher.AudioActivityManager"),
            patch("frigate.comms.dispatcher.RuntimeStatePersistence"),
        ):
            dispatcher = Dispatcher(
                initial_cfg,
                MagicMock(),
                MagicMock(),
                {},
                [mqtt_client],
            )

        self.assertIs(dispatcher.mqtt_client, mqtt_client)
        dispatcher.reload_mqtt(updated_cfg)
        self.assertIs(dispatcher.config, updated_cfg)
        mqtt_client.reload.assert_called_once_with(updated_cfg)


class TestStatsEmitterDynamicInterval(unittest.TestCase):
    """Tests for StatsEmitter dynamic mqtt.stats_interval handling."""

    def _make_emitter(self, stats_interval: int) -> StatsEmitter:
        cfg = _make_config(_make_mqtt_config(stats_interval=stats_interval))
        cfg.telemetry.version_check = False
        stop_event = MagicMock()
        with (
            patch("frigate.stats.emitter.InterProcessRequestor"),
            patch("frigate.stats.emitter.ConfigSubscriber"),
            patch("frigate.stats.emitter.LoggerConfigSubscriber"),
        ):
            emitter = StatsEmitter(cfg, {}, stop_event)
        emitter.requestor = MagicMock()
        emitter.telemetry_config_subscriber = MagicMock()
        emitter.mqtt_config_subscriber = MagicMock()
        emitter.logger_config_subscriber = MagicMock()
        emitter.telemetry_config_subscriber.check_for_update.return_value = (None, None)
        emitter.mqtt_config_subscriber.check_for_update.return_value = (None, None)
        return emitter

    def test_check_config_updates_applies_mqtt_and_stop_cleans_up(self) -> None:
        emitter = self._make_emitter(60)
        new_mqtt = _make_mqtt_config(stats_interval=FREQUENCY_STATS_POINTS)
        emitter.mqtt_config_subscriber.check_for_update.side_effect = [
            ("config/mqtt", new_mqtt),
            (None, None),
        ]

        emitter.check_config_updates()
        self.assertIs(emitter.config.mqtt, new_mqtt)

        emitter.stop()
        emitter.mqtt_config_subscriber.stop.assert_called_once()

    def test_run_adapts_to_shortened_lengthened_and_sub_tick_intervals(self) -> None:
        # Start at 3 * FREQUENCY_STATS_POINTS (emit on tick 1, 4, ...)
        emitter = self._make_emitter(FREQUENCY_STATS_POINTS * 3)
        # First wait(10) returns False; then run 7 loop ticks and stop
        wait_results = [False] + [False] * 7 + [True]
        emitter.stop_event.wait.side_effect = wait_results

        # Tick 1: interval = 3x -> emit (ticks=1)
        # Tick 2: interval = 3x -> skip (ticks=2)
        # Tick 3: shorten to 1x -> emit immediately (ticks=1)
        # Tick 4: lengthen to 3x -> skip (ticks=2)
        # Tick 5: still 3x -> skip (ticks=3)
        # Tick 6: still 3x -> emit (ticks=1)
        # Tick 7: sub-tick (< FREQUENCY_STATS_POINTS) -> emit (ticks=1)
        intervals_by_tick = [
            FREQUENCY_STATS_POINTS * 3,
            FREQUENCY_STATS_POINTS * 3,
            FREQUENCY_STATS_POINTS,
            FREQUENCY_STATS_POINTS * 3,
            FREQUENCY_STATS_POINTS * 3,
            FREQUENCY_STATS_POINTS * 3,
            max(1, FREQUENCY_STATS_POINTS - 5),
        ]
        emitted_ticks: list[int] = []
        tick_idx = 0

        def fake_check_updates() -> None:
            nonlocal tick_idx
            emitter.config.mqtt.stats_interval = intervals_by_tick[tick_idx]
            tick_idx += 1

        def fake_send_data(topic: str, data: str) -> None:
            emitted_ticks.append(tick_idx)

        emitter.check_config_updates = fake_check_updates
        emitter.requestor.send_data.side_effect = fake_send_data

        with patch("frigate.stats.emitter.stats_snapshot", return_value={"ok": True}):
            emitter.run()

        self.assertEqual(emitted_ticks, [1, 3, 6, 7])


if __name__ == "__main__":
    unittest.main()
