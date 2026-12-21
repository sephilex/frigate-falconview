import logging
import ssl
import threading
from collections.abc import Callable
from typing import Any

import paho.mqtt.client as mqtt
from paho.mqtt.enums import CallbackAPIVersion

from frigate.comms.base_communicator import Communicator
from frigate.config import FrigateConfig

logger = logging.getLogger(__name__)

_RECONNECT_FIELDS = (
    "host",
    "port",
    "topic_prefix",
    "client_id",
    "user",
    "password",
    "tls_ca_certs",
    "tls_client_cert",
    "tls_client_key",
    "tls_insecure",
)


class MqttClient(Communicator):
    """Frigate wrapper for mqtt client."""

    def __init__(self, config: FrigateConfig) -> None:
        self.config = config
        self.mqtt_config = config.mqtt
        self.connected = False
        self.client: mqtt.Client | None = None
        self._dispatcher: Callable | None = None
        self._lock = threading.RLock()

    def subscribe(self, receiver: Callable) -> None:
        """Wrapper for allowing dispatcher to subscribe."""
        self._dispatcher = receiver
        if self.mqtt_config.enabled:
            self._start()

    def _publish_on_client(
        self,
        client: mqtt.Client,
        prefix: str,
        qos: int,
        topic: str,
        payload: Any,
        retain: bool = False,
    ) -> None:
        """Publish directly to a specific paho client instance."""
        try:
            client.publish(
                f"{prefix}/{topic}",
                payload,
                qos=qos,
                retain=retain,
            )
        except (OSError, ValueError, RuntimeError) as err:
            logger.warning("Failed to publish MQTT topic %s: %s", topic, err)

    def _teardown_client(self, old_client: mqtt.Client) -> None:
        """Disconnect and stop a paho client outside the internal lock."""
        try:
            old_client.disconnect()
        except (OSError, ValueError, RuntimeError) as err:
            logger.warning("Failed to disconnect MQTT client cleanly: %s", err)

        # Never call loop_stop() from the paho client's own network thread
        if threading.current_thread() is not getattr(old_client, "_thread", None):
            try:
                old_client.loop_stop()
            except (OSError, ValueError, RuntimeError) as err:
                logger.warning("Failed to stop MQTT client loop cleanly: %s", err)

    def publish(self, topic: str, payload: Any, retain: bool = False) -> None:
        """Wrapper for publishing when client is in valid state."""
        with self._lock:
            mqtt_config = self.mqtt_config
            if not mqtt_config.enabled:
                return
            if not self.connected or self.client is None:
                logger.debug("Unable to publish to %s: client is not connected", topic)
                return
            client = self.client
            prefix = mqtt_config.topic_prefix
            qos = mqtt_config.qos

            client.publish(
                f"{prefix}/{topic}",
                payload,
                qos=qos,
                retain=retain,
            )

    def stop(self) -> None:
        """Stop the MQTT client if it is running."""
        with self._lock:
            old_client = self.client
            mqtt_config = self.mqtt_config
            if old_client is not None and self.connected:
                self._publish_on_client(
                    old_client,
                    mqtt_config.topic_prefix,
                    mqtt_config.qos,
                    "available",
                    "stopped",
                    retain=True,
                )
            self.client = None
            self.connected = False

        if old_client is not None:
            self._teardown_client(old_client)

    def reload(self, new_config: FrigateConfig) -> None:
        """Reload MQTT client settings from a new configuration."""
        old_client: mqtt.Client | None = None
        should_start = False

        with self._lock:
            old_mqtt = self.mqtt_config
            new_mqtt = new_config.mqtt
            self.config = new_config
            self.mqtt_config = new_mqtt

            old_enabled = bool(old_mqtt.enabled)
            new_enabled = bool(new_mqtt.enabled)

            if not old_enabled and not new_enabled:
                return

            if old_enabled and not new_enabled:
                if self.client is not None and self.connected:
                    self._publish_on_client(
                        self.client,
                        old_mqtt.topic_prefix,
                        old_mqtt.qos,
                        "available",
                        "offline",
                        retain=True,
                    )
                old_client = self.client
                self.client = None
                self.connected = False
            elif not old_enabled and new_enabled:
                should_start = True
            else:
                needs_reconnect = any(
                    getattr(old_mqtt, field) != getattr(new_mqtt, field)
                    for field in _RECONNECT_FIELDS
                )
                if not needs_reconnect and self.client is not None:
                    if old_mqtt.qos != new_mqtt.qos and self.connected:
                        try:
                            self.client.subscribe(
                                f"{new_mqtt.topic_prefix}/#", qos=new_mqtt.qos
                            )
                        except (OSError, ValueError, RuntimeError) as err:
                            logger.warning(
                                "Failed to re-subscribe MQTT topics with QoS %s: %s",
                                new_mqtt.qos,
                                err,
                            )
                    return

                if self.client is not None and self.connected:
                    self._publish_on_client(
                        self.client,
                        old_mqtt.topic_prefix,
                        old_mqtt.qos,
                        "available",
                        "offline",
                        retain=True,
                    )
                old_client = self.client
                self.client = None
                self.connected = False
                should_start = True

        if old_client is not None:
            self._teardown_client(old_client)

        if should_start:
            self._start()

    def _notifications_enabled_in_config(self) -> bool:
        """Whether notifications are configured globally or on any camera.

        Notifications can be enabled per camera with the global config left
        disabled, so the global topics must consider both (matching how
        app.py decides to create the WebPushClient).
        """
        return self.config.notifications.enabled_in_config or any(
            cam.enabled and cam.notifications.enabled_in_config
            for cam in self.config.cameras.values()
        )

    def _set_initial_topics(self) -> None:
        """Set initial state topics."""
        for camera_name, camera in self.config.cameras.items():
            self.publish(
                f"{camera_name}/enabled/state",
                "ON" if camera.enabled_in_config else "OFF",
                retain=True,
            )
            self.publish(
                f"{camera_name}/recordings/state",
                "ON" if camera.record.enabled_in_config else "OFF",
                retain=True,
            )
            self.publish(
                f"{camera_name}/snapshots/state",
                "ON" if camera.snapshots.enabled else "OFF",
                retain=True,
            )
            self.publish(
                f"{camera_name}/audio/state",
                "ON" if camera.audio.enabled_in_config else "OFF",
                retain=True,
            )
            self.publish(
                f"{camera_name}/audio_transcription/state",
                "ON" if camera.audio_transcription.live_enabled else "OFF",
                retain=True,
            )
            self.publish(
                f"{camera_name}/detect/state",
                "ON" if camera.detect.enabled else "OFF",
                retain=True,
            )
            self.publish(
                f"{camera_name}/motion/state",
                "ON",
                retain=True,
            )
            self.publish(
                f"{camera_name}/improve_contrast/state",
                "ON" if camera.motion.improve_contrast else "OFF",
                retain=True,
            )
            self.publish(
                f"{camera_name}/ptz_autotracker/state",
                "ON" if camera.onvif.autotracking.enabled_in_config else "OFF",
                retain=True,
            )
            self.publish(
                f"{camera_name}/motion_threshold/state",
                camera.motion.threshold,
                retain=True,
            )
            self.publish(
                f"{camera_name}/motion_contour_area/state",
                camera.motion.contour_area,
                retain=True,
            )
            self.publish(
                f"{camera_name}/motion",
                "OFF",
                retain=False,
            )
            self.publish(
                f"{camera_name}/birdseye/state",
                "ON" if camera.birdseye.enabled else "OFF",
                retain=True,
            )
            self.publish(
                f"{camera_name}/birdseye_mode/state",
                (
                    camera.birdseye.mode.value.upper()
                    if camera.birdseye.enabled
                    else "OFF"
                ),
                retain=True,
            )
            self.publish(
                f"{camera_name}/review_alerts/state",
                "ON" if camera.review.alerts.enabled_in_config else "OFF",
                retain=True,
            )
            self.publish(
                f"{camera_name}/review_detections/state",
                "ON" if camera.review.detections.enabled_in_config else "OFF",
                retain=True,
            )
            self.publish(
                f"{camera_name}/object_descriptions/state",
                "ON" if camera.objects.genai.enabled_in_config else "OFF",
                retain=True,
            )
            self.publish(
                f"{camera_name}/review_descriptions/state",
                "ON" if camera.review.genai.enabled_in_config else "OFF",
                retain=True,
            )

            for mask_name, motion_mask in camera.motion.mask.items():
                if motion_mask:
                    self.publish(
                        f"{camera_name}/motion_mask/{mask_name}/state",
                        "ON" if motion_mask.enabled else "OFF",
                        retain=True,
                    )

            for mask_name, object_mask in camera.objects.mask.items():
                if object_mask:
                    self.publish(
                        f"{camera_name}/object_mask/{mask_name}/state",
                        "ON" if object_mask.enabled else "OFF",
                        retain=True,
                    )

            for zone_name, zone in camera.zones.items():
                self.publish(
                    f"{camera_name}/zone/{zone_name}/state",
                    "ON" if zone.enabled else "OFF",
                    retain=True,
                )

        if self._notifications_enabled_in_config():
            self.publish(
                "notifications/state",
                "ON" if self.config.notifications.enabled else "OFF",
                retain=True,
            )

        self.publish(
            "profile/state",
            self.config.active_profile or "none",
            retain=True,
        )
        self.publish("available", "online", retain=True)

    def on_mqtt_command(
        self, client: mqtt.Client, userdata: Any, message: mqtt.MQTTMessage
    ) -> None:
        with self._lock:
            dispatcher = self._dispatcher
            prefix = self.mqtt_config.topic_prefix
        if dispatcher is None:
            return
        dispatcher(
            message.topic.replace(f"{prefix}/", "", 1),
            message.payload.decode(),
        )

    def _on_connect(
        self,
        client: mqtt.Client,
        userdata: Any,
        flags: Any,
        reason_code: mqtt.ReasonCode,  # type: ignore[name-defined]
        properties: Any,
    ) -> None:
        """Mqtt connection callback."""
        threading.current_thread().name = "mqtt"
        if reason_code != 0:
            if reason_code == "Server unavailable":
                logger.error(
                    "Unable to connect to MQTT server: MQTT Server unavailable"
                )
            elif reason_code == "Bad user name or password":
                logger.error(
                    "Unable to connect to MQTT server: MQTT Bad username or password"
                )
            elif reason_code == "Not authorized":
                logger.error("Unable to connect to MQTT server: MQTT Not authorized")
            else:
                logger.error(
                    "Unable to connect to MQTT server: Connection refused. Error code: %s",
                    reason_code.getName(),
                )

        with self._lock:
            if client is not self.client:
                return
            self.connected = True
            prefix = self.mqtt_config.topic_prefix
            qos = self.mqtt_config.qos

        logger.debug("MQTT connected")
        client.subscribe(f"{prefix}/#", qos=qos)
        self._set_initial_topics()

    def _on_disconnect(
        self,
        client: mqtt.Client,
        userdata: Any,
        flags: Any,
        reason_code: mqtt.ReasonCode,  # type: ignore[name-defined]
        properties: Any,
    ) -> None:
        """Mqtt disconnection callback."""
        with self._lock:
            if client is not self.client:
                return
            self.connected = False
        logger.error("MQTT disconnected")

    def _start(self) -> None:
        """Start mqtt client."""
        with self._lock:
            config = self.config
            mqtt_config = self.mqtt_config

        client = mqtt.Client(
            callback_api_version=CallbackAPIVersion.VERSION2,
            client_id=mqtt_config.client_id,
        )
        client.on_connect = self._on_connect
        client.on_disconnect = self._on_disconnect
        client.will_set(
            mqtt_config.topic_prefix + "/available",
            payload="offline",
            qos=1,
            retain=True,
        )

        # register callbacks
        callback_types = [
            "enabled",
            "recordings",
            "snapshots",
            "detect",
            "audio",
            "audio_transcription",
            "motion",
            "improve_contrast",
            "ptz_autotracker",
            "motion_threshold",
            "motion_contour_area",
            "birdseye",
            "birdseye_mode",
            "review_alerts",
            "review_detections",
            "object_descriptions",
            "review_descriptions",
            "notifications",
        ]

        for name in config.cameras.keys():
            for callback in callback_types:
                client.message_callback_add(
                    f"{mqtt_config.topic_prefix}/{name}/{callback}/set",
                    self.on_mqtt_command,
                )

            # notifications suspend doesn't follow the /set topic pattern
            client.message_callback_add(
                f"{mqtt_config.topic_prefix}/{name}/notifications/suspend",
                self.on_mqtt_command,
            )

            if config.cameras[name].onvif.host:
                client.message_callback_add(
                    f"{mqtt_config.topic_prefix}/{name}/ptz",
                    self.on_mqtt_command,
                )

            for mask_name in config.cameras[name].motion.mask.keys():
                client.message_callback_add(
                    f"{mqtt_config.topic_prefix}/{name}/motion_mask/{mask_name}/set",
                    self.on_mqtt_command,
                )

            for mask_name in config.cameras[name].objects.mask.keys():
                client.message_callback_add(
                    f"{mqtt_config.topic_prefix}/{name}/object_mask/{mask_name}/set",
                    self.on_mqtt_command,
                )

            for zone_name in config.cameras[name].zones.keys():
                client.message_callback_add(
                    f"{mqtt_config.topic_prefix}/{name}/zone/{zone_name}/set",
                    self.on_mqtt_command,
                )

        if self._notifications_enabled_in_config():
            client.message_callback_add(
                f"{mqtt_config.topic_prefix}/notifications/set",
                self.on_mqtt_command,
            )

        client.message_callback_add(
            f"{mqtt_config.topic_prefix}/profile/set",
            self.on_mqtt_command,
        )

        client.message_callback_add(
            f"{mqtt_config.topic_prefix}/onConnect", self.on_mqtt_command
        )

        client.message_callback_add(
            f"{mqtt_config.topic_prefix}/restart", self.on_mqtt_command
        )

        try:
            if mqtt_config.tls_ca_certs is not None:
                if (
                    mqtt_config.tls_client_cert is not None
                    and mqtt_config.tls_client_key is not None
                ):
                    client.tls_set(
                        mqtt_config.tls_ca_certs,
                        mqtt_config.tls_client_cert,
                        mqtt_config.tls_client_key,
                    )
                else:
                    client.tls_set(mqtt_config.tls_ca_certs)
            if mqtt_config.tls_insecure is not None:
                client.tls_insecure_set(mqtt_config.tls_insecure)
            if mqtt_config.user is not None:
                client.username_pw_set(mqtt_config.user, password=mqtt_config.password)
        except (OSError, ValueError, ssl.SSLError, RuntimeError) as err:
            logger.error("Unable to configure MQTT client: %s", err)
            return

        with self._lock:
            self.client = client

        try:
            # https://stackoverflow.com/a/55390477
            # with connect_async, retries are handled automatically
            client.connect_async(mqtt_config.host, mqtt_config.port, 60)
            client.loop_start()
        except (OSError, ValueError, ssl.SSLError, RuntimeError) as err:
            logger.error("Unable to connect to MQTT server: %s", err)
            with self._lock:
                if self.client is client:
                    self.client = None
                    self.connected = False
            return
