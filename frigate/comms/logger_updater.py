"""Subscriber for runtime logger configuration updates."""

import logging
from typing import Any

from frigate.comms.config_updater import ConfigSubscriber
from frigate.log import apply_log_levels

logger = logging.getLogger(__name__)

_MAX_DRAIN_PER_POLL = 64


def apply_logger_config(payload: Any) -> bool:
    """Apply a LoggerConfig-like payload to the current process.

    Args:
        payload: LoggerConfig instance or dict containing ``default`` and optional
            ``logs`` mapping.

    Returns:
        True when log levels were applied, False when payload was missing or invalid.
    """
    if payload is None:
        return False

    default = getattr(payload, "default", None)
    logs = getattr(payload, "logs", None)

    if default is None and isinstance(payload, dict):
        default = payload.get("default")
        logs = payload.get("logs", {})

    if default is None:
        return False

    apply_log_levels(default, logs if isinstance(logs, dict) else {})
    return True


class LoggerConfigSubscriber:
    """Polls for ``config/logger`` updates and applies them in-process."""

    def __init__(self) -> None:
        self.subscriber = ConfigSubscriber("config/logger", exact=True)

    def check_for_updates(self) -> bool:
        """Drain pending ``config/logger`` messages and apply the latest levels."""
        latest_payload: Any = None
        received = False

        for _ in range(_MAX_DRAIN_PER_POLL):
            topic, payload = self.subscriber.check_for_update()
            if topic is None:
                break
            if payload is not None:
                latest_payload = payload
                received = True

        if not received:
            return False

        applied = apply_logger_config(latest_payload)
        if applied:
            logger.debug("Applied dynamic logger configuration update")
        return applied

    def stop(self) -> None:
        """Close the underlying ZMQ config subscriber."""
        self.subscriber.stop()
