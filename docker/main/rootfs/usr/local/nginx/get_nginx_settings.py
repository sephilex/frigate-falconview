"""Prints the nginx settings as json to stdout."""

import json
import os
import sys
from typing import Any

from ruamel.yaml import YAML

if "/opt/frigate" not in sys.path and os.path.isdir("/opt/frigate/frigate"):
    sys.path.insert(0, "/opt/frigate")

from frigate.util.config import find_config_file

VALID_UI_DEFAULTS = ("classic", "fv")


def get_ui_default(raw_value: str | None = None) -> str:
    """Return the validated default entry UI ('classic' or 'fv')."""
    candidate = (
        os.environ.get("FALCONVIEW_UI_DEFAULT", "classic")
        if raw_value is None
        else raw_value
    )
    normalized = candidate.strip().lower()
    return normalized if normalized in VALID_UI_DEFAULTS else "classic"


def _extract_port(value: Any) -> Any:
    if isinstance(value, str):
        return int(value.split(":")[-1])
    return value


def build_nginx_settings(config_file: str | None = None) -> dict[str, Any]:
    """Load Frigate network/UI settings and format them for nginx templates."""
    yaml = YAML()
    resolved_file = config_file or find_config_file()
    config: dict[str, Any] = {}

    try:
        with open(resolved_file) as f:
            raw_config = f.read()

        if resolved_file.endswith((".yaml", ".yml")):
            loaded = yaml.load(raw_config)
            if isinstance(loaded, dict):
                config = loaded
        elif resolved_file.endswith(".json"):
            loaded = json.loads(raw_config)
            if isinstance(loaded, dict):
                config = loaded
    except FileNotFoundError:
        config = {}

    tls_config: dict[str, Any] = dict(config.get("tls") or {})
    tls_config.setdefault("enabled", True)

    networking_config: dict[str, Any] = config.get("networking") or {}
    ipv6_config: dict[str, Any] = dict(networking_config.get("ipv6") or {})
    ipv6_config.setdefault("enabled", False)

    listen_config: dict[str, Any] = dict(networking_config.get("listen") or {})
    listen_config.setdefault("internal", 5000)
    listen_config.setdefault("external", 8971)
    listen_config["internal_port"] = _extract_port(listen_config["internal"])
    listen_config["external_port"] = _extract_port(listen_config["external"])

    return {
        "tls": tls_config,
        "ipv6": ipv6_config,
        "listen": listen_config,
        "base_path": os.environ.get("FRIGATE_BASE_PATH", ""),
        "ui_default": get_ui_default(),
    }


if __name__ == "__main__":
    print(json.dumps(build_nginx_settings()))
