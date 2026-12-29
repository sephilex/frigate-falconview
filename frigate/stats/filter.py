"""Limit stats to what a user who is not an admin may see."""

from collections.abc import Collection
from typing import Any


def filter_stats_for_cameras(
    stats: dict[str, Any], allowed_cameras: Collection[str]
) -> dict[str, Any]:
    """Return a copy of the stats without other cameras and command lines.

    Used by the stats API and by the stats WebSocket broadcast, which have to
    hide the same data.

    Args:
        stats: The full stats snapshot, it is not changed
        allowed_cameras: Names of the cameras the user has access to

    Returns:
        The stats the user may see
    """
    filtered = {**stats}

    for key in ("cameras", "bandwidth_usages"):
        usages = stats.get(key)

        if isinstance(usages, dict):
            filtered[key] = {
                name: data for name, data in usages.items() if name in allowed_cameras
            }

    # cmdline can leak camera URLs/paths; strip but keep cpu/mem so
    # client-side problem heuristics still work.
    cpu_usages = stats.get("cpu_usages")

    if isinstance(cpu_usages, dict):
        filtered["cpu_usages"] = {
            pid: {k: v for k, v in usage.items() if k != "cmdline"}
            for pid, usage in cpu_usages.items()
        }

    return filtered
