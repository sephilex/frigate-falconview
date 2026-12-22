"""Emit stats to listeners."""

import json
import logging
import threading
from multiprocessing.synchronize import Event as MpEvent
from typing import Any

from frigate.comms.config_updater import ConfigSubscriber
from frigate.comms.inter_process import InterProcessRequestor
from frigate.comms.logger_updater import LoggerConfigSubscriber
from frigate.config import FrigateConfig
from frigate.config.holder import ConfigHolder
from frigate.const import FREQUENCY_STATS_POINTS
from frigate.stats.prometheus import update_metrics
from frigate.stats.util import get_latest_version, stats_snapshot
from frigate.types import StatsTrackingTypes

logger = logging.getLogger(__name__)


MAX_STATS_POINTS = 80
_MAX_CONFIG_UPDATES_PER_POLL = 64


class StatsEmitter(threading.Thread):
    def __init__(
        self,
        config: FrigateConfig,
        stats_tracking: StatsTrackingTypes,
        stop_event: MpEvent,
        config_holder: ConfigHolder | None = None,
    ):
        super().__init__(name="frigate_stats_emitter")
        self._config = config
        self.config_holder = config_holder
        self._last_holder_config: FrigateConfig | None = (
            config_holder.config if config_holder is not None else None
        )
        self.stats_tracking = stats_tracking
        self.stop_event = stop_event
        self.hwaccel_errors: dict[str, float] = {}
        self.stats_history: list[dict[str, Any]] = []
        self._version_lock = threading.Lock()
        self._version_refresh_in_progress = False

        # create communication for stats
        self.requestor = InterProcessRequestor()
        self.telemetry_config_subscriber = ConfigSubscriber(
            "config/telemetry", exact=True
        )
        self.mqtt_config_subscriber = ConfigSubscriber("config/mqtt", exact=True)
        self.logger_config_subscriber = LoggerConfigSubscriber()

    @property
    def config(self) -> FrigateConfig:
        """Return the active config, reflecting ConfigHolder updates when wired."""
        if self.config_holder is not None:
            holder_config = self.config_holder.config
            if holder_config is not self._last_holder_config:
                self._last_holder_config = holder_config
                self._config = holder_config
        return self._config

    @config.setter
    def config(self, value: FrigateConfig) -> None:
        self._config = value

    def _update_cached_latest_version(self, version: str) -> None:
        self.stats_tracking["latest_frigate_version"] = version
        history = self.stats_history
        if history:
            service = history[-1].get("service")
            if isinstance(service, dict):
                service["latest_version"] = version

    def _refresh_latest_version(self, config: FrigateConfig) -> str:
        latest = get_latest_version(config)
        with self._version_lock:
            if not self.config.telemetry.version_check:
                self._update_cached_latest_version("disabled")
                return "disabled"
            self._update_cached_latest_version(latest)
            return latest

    def _refresh_latest_version_async(self, config: FrigateConfig) -> None:
        try:
            self._refresh_latest_version(config)
        finally:
            with self._version_lock:
                self._version_refresh_in_progress = False

    def sync_version_check(self, *, background: bool = False) -> str:
        """Synchronize latest_frigate_version with telemetry.version_check."""
        live_config = self.config
        if not live_config.telemetry.version_check:
            with self._version_lock:
                self._update_cached_latest_version("disabled")
            return "disabled"

        with self._version_lock:
            current = self.stats_tracking.get("latest_frigate_version")
            if current not in (None, "disabled"):
                return str(current)
            if self._version_refresh_in_progress:
                return str(current or "disabled")
            self._version_refresh_in_progress = True
            if background:
                threading.Thread(
                    target=self._refresh_latest_version_async,
                    args=(live_config,),
                    name="frigate_version_check_refresh",
                    daemon=True,
                ).start()
                return str(current or "disabled")

        try:
            return self._refresh_latest_version(live_config)
        finally:
            with self._version_lock:
                self._version_refresh_in_progress = False

    def check_config_updates(self) -> None:
        """Apply pending logger and telemetry config updates."""
        logger_sub = getattr(self, "logger_config_subscriber", None)
        if logger_sub is not None:
            logger_sub.check_for_updates()

        telemetry_sub = getattr(self, "telemetry_config_subscriber", None)
        if telemetry_sub is not None:
            for _ in range(_MAX_CONFIG_UPDATES_PER_POLL):
                topic, payload = telemetry_sub.check_for_update()
                if topic is None:
                    break
                if topic == "config/telemetry" and payload is not None:
                    self.config.telemetry = payload

        mqtt_sub = getattr(self, "mqtt_config_subscriber", None)
        if mqtt_sub is not None:
            for _ in range(_MAX_CONFIG_UPDATES_PER_POLL):
                topic, payload = mqtt_sub.check_for_update()
                if topic is None:
                    break
                if topic == "config/mqtt" and payload is not None:
                    self.config.mqtt = payload

        self.sync_version_check(background=False)

    def stop(self) -> None:
        """Stop IPC resources owned by the stats emitter."""
        for sub_name in (
            "logger_config_subscriber",
            "telemetry_config_subscriber",
            "mqtt_config_subscriber",
            "requestor",
        ):
            sub = getattr(self, sub_name, None)
            if sub is not None:
                sub.stop()

    def get_latest_stats(self) -> dict[str, Any]:
        """Get latest stats."""
        live_config = self.config
        if not live_config.telemetry.version_check:
            with self._version_lock:
                self._update_cached_latest_version("disabled")
        elif self.stats_tracking.get("latest_frigate_version") == "disabled":
            self.sync_version_check(background=True)

        if len(self.stats_history) > 0:
            return self.stats_history[-1]
        else:
            stats = stats_snapshot(
                live_config, self.stats_tracking, self.hwaccel_errors
            )
            self.stats_history.append(stats)
            return stats

    def get_stats_history(self, keys: list[str] | None = None) -> list[dict[str, Any]]:
        """Get stats history.

        Supports dot-notation for nested keys to avoid returning large objects
        when only specific subfields are needed. Handles two patterns:

        - Flat dict: "service.last_updated" returns {"service": {"last_updated": ...}}
        - Dict-of-dicts: "cameras.camera_fps" returns each camera entry filtered
          to only include "camera_fps"
        """
        if not keys:
            return self.stats_history

        # Pre-parse keys into top-level keys and dot-notation fields
        top_level_keys: list[str] = []
        nested_keys: dict[str, list[str]] = {}

        for k in keys:
            if "." in k:
                parent_key, child_key = k.split(".", 1)
                nested_keys.setdefault(parent_key, []).append(child_key)
            else:
                top_level_keys.append(k)

        selected_stats: list[dict[str, Any]] = []

        for s in self.stats_history:
            selected: dict[str, Any] = {}

            for k in top_level_keys:
                selected[k] = s.get(k)

            for parent_key, child_keys in nested_keys.items():
                parent = s.get(parent_key)

                if not isinstance(parent, dict):
                    selected[parent_key] = parent
                    continue

                # Check if values are dicts (dict-of-dicts like cameras/detectors)
                first_value = next(iter(parent.values()), None)

                if isinstance(first_value, dict):
                    # Filter each nested entry to only requested fields,
                    # omitting None values to preserve key-absence semantics
                    selected[parent_key] = {
                        entry_key: {
                            field: val
                            for field in child_keys
                            if (val := entry.get(field)) is not None
                        }
                        for entry_key, entry in parent.items()
                    }
                else:
                    # Flat dict (like service) - pick individual fields
                    if parent_key not in selected:
                        selected[parent_key] = {}

                    for child_key in child_keys:
                        selected[parent_key][child_key] = parent.get(child_key)

            selected_stats.append(selected)

        return selected_stats

    def stats_init(config, camera_metrics, detectors, processes):
        stats = {
            "cameras": camera_metrics,
            "detectors": detectors,
            "processes": processes,
        }
        # Update Prometheus metrics with initial stats
        update_metrics(stats)
        return stats

    def run(self) -> None:
        try:
            if self.stop_event.wait(10):
                return
            ticks_since_emit = 0
            while True:
                if self.stop_event.wait(FREQUENCY_STATS_POINTS):
                    break

                self.check_config_updates()
                logger.debug("Starting stats collection")
                stats = stats_snapshot(
                    self.config, self.stats_tracking, self.hwaccel_errors
                )
                self.stats_history.append(stats)
                self.stats_history = self.stats_history[-MAX_STATS_POINTS:]

                emit_every = max(
                    1, int(self.config.mqtt.stats_interval / FREQUENCY_STATS_POINTS)
                )
                if ticks_since_emit == 0 or ticks_since_emit >= emit_every:
                    self.requestor.send_data("stats", json.dumps(stats))
                    ticks_since_emit = 1
                else:
                    ticks_since_emit += 1

                logger.debug("Finished stats collection")
        finally:
            self.stop()

        logger.info("Exiting stats emitter...")
