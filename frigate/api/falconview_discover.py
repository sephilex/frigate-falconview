"""FalconView ONVIF and LAN camera discovery API endpoint."""

import asyncio
import logging
import math
import time
from dataclasses import dataclass, field
from typing import Any, Final
from weakref import WeakSet

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StrictStr,
    field_validator,
)

from frigate.api.auth import require_role
from frigate.api.defs.tags import Tags
from frigate.config import FrigateConfig
from frigate.util import onvif_discovery
from frigate.util.onvif_discovery import (
    MAX_TOTAL_TIMEOUT_SECONDS,
    validate_discovery_subnet,
)

logger = logging.getLogger(__name__)

router = APIRouter(tags=[Tags.falconview])

DISCOVERY_COOLDOWN_SECONDS: Final[float] = 5.0


@dataclass(slots=True, weakref_slot=True, eq=False)
class _DiscoveryGuard:
    """Tracks in-flight execution and cooldown timestamps for camera discovery."""

    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    last_completed_at: float | None = None

    def reset(self) -> None:
        self.lock = asyncio.Lock()
        self.last_completed_at = None


_MODULE_GUARD = _DiscoveryGuard()
_ACTIVE_GUARDS: WeakSet[_DiscoveryGuard] = WeakSet()


def _get_guard(request: Request) -> _DiscoveryGuard:
    app = getattr(request, "app", None)
    if app is None:
        return _MODULE_GUARD

    guard = getattr(app, "_discover_guard", None)
    if not isinstance(guard, _DiscoveryGuard):
        guard = _DiscoveryGuard()
        setattr(app, "_discover_guard", guard)
        _ACTIVE_GUARDS.add(guard)
    return guard


def reset_discovery_state(app: Any | None = None) -> None:
    """Reset discovery concurrency lock and cooldown state (for unit tests)."""
    if app is not None:
        guard = getattr(app, "_discover_guard", None)
        if isinstance(guard, _DiscoveryGuard):
            guard.reset()
        return

    _MODULE_GUARD.reset()
    for guard in list(_ACTIVE_GUARDS):
        guard.reset()


class DiscoverCamerasBody(BaseModel):
    """Request parameters for LAN camera discovery."""

    model_config = ConfigDict(extra="forbid")

    subnet: StrictStr | None = None
    timeout_seconds: float = Field(default=2.0, ge=0.5, le=5.0)
    include_port_scan: StrictBool = False

    @field_validator("subnet")
    @classmethod
    def _validate_subnet(cls, value: str | None) -> str | None:
        if value is None:
            return None
        network = validate_discovery_subnet(value)
        return str(network)

    @field_validator("timeout_seconds", mode="before")
    @classmethod
    def _reject_bool_timeout(cls, value: Any) -> Any:
        if isinstance(value, bool):
            raise ValueError("timeout_seconds must be a number, not a boolean")
        return value


def _rate_limit_response(message: str, retry_after_seconds: int) -> JSONResponse:
    return JSONResponse(
        status_code=429,
        content={
            "success": False,
            "message": message,
        },
        headers={"Retry-After": str(max(1, retry_after_seconds))},
    )


def _cooldown_remaining(guard: _DiscoveryGuard, now: float) -> float:
    if guard.last_completed_at is None:
        return 0.0
    elapsed = now - guard.last_completed_at
    if elapsed < 0 or elapsed >= DISCOVERY_COOLDOWN_SECONDS:
        return 0.0
    return DISCOVERY_COOLDOWN_SECONDS - elapsed


@router.post(
    "/falconview/cameras/discover",
    dependencies=[Depends(require_role(["admin"]))],
    summary="Discover ONVIF and RTSP cameras on the LAN",
    description=(
        "Runs 3-tier camera discovery (UDP multicast WS-Discovery, optional "
        "validated RFC1918 subnet unicast WS-Discovery, and bounded TCP/ONVIF "
        "port probing) and cross-references configured Frigate cameras without "
        "exposing credentials."
    ),
)
async def discover_cameras(
    request: Request,
    body: DiscoverCamerasBody | None = None,
) -> JSONResponse:
    """Run bounded 3-tier LAN camera discovery (admin only)."""
    payload = body or DiscoverCamerasBody()
    guard = _get_guard(request)

    if guard.lock.locked():
        return _rate_limit_response(
            "Camera discovery scan is already in progress",
            1,
        )

    remaining_cooldown = _cooldown_remaining(guard, time.monotonic())
    if remaining_cooldown > 0:
        retry_after = max(1, math.ceil(remaining_cooldown))
        return _rate_limit_response(
            f"Camera discovery cooldown active; retry after {retry_after}s",
            retry_after,
        )

    async with guard.lock:
        # Re-check cooldown inside lock in case a prior scan completed concurrently.
        remaining_cooldown = _cooldown_remaining(guard, time.monotonic())
        if remaining_cooldown > 0:
            retry_after = max(1, math.ceil(remaining_cooldown))
            return _rate_limit_response(
                f"Camera discovery cooldown active; retry after {retry_after}s",
                retry_after,
            )

        config: FrigateConfig | None = getattr(request.app, "frigate_config", None)
        total_timeout = min(
            MAX_TOTAL_TIMEOUT_SECONDS,
            onvif_discovery.MAX_TOTAL_TIMEOUT_SECONDS,
        )
        inner_timeout = (
            total_timeout * 0.9 if total_timeout <= 2.0 else total_timeout - 0.2
        )
        started = time.monotonic()

        try:
            result = await asyncio.wait_for(
                onvif_discovery.discover_cameras_on_lan(
                    config,
                    subnet=payload.subnet,
                    timeout_seconds=payload.timeout_seconds,
                    include_port_scan=payload.include_port_scan,
                    total_timeout_seconds=inner_timeout,
                ),
                timeout=total_timeout,
            )
        except TimeoutError:
            logger.warning(
                "Camera discovery hit overall %.1fs timeout bound",
                total_timeout,
            )
            elapsed_ms = max(0.0, round((time.monotonic() - started) * 1000.0, 1))
            methods_tried = [onvif_discovery.METHOD_WS_DISCOVERY_MULTICAST]
            if payload.subnet is not None:
                methods_tried.append(onvif_discovery.METHOD_WS_DISCOVERY_UNICAST)
                if payload.include_port_scan:
                    methods_tried.append(onvif_discovery.METHOD_PORT_SCAN)
            result = {
                "devices": [],
                "methods_tried": methods_tried,
                "elapsed_ms": elapsed_ms,
                "network_mode_hint": "ok",
                "warnings": ["Discovery reached total timeout limit before completing"],
            }
        finally:
            guard.last_completed_at = time.monotonic()

    return JSONResponse(content=result)
