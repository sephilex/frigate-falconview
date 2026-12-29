"""Handle sending notifications for Frigate via Firebase."""

import contextlib
import datetime
import hashlib
import json
import logging
import math
import os
import queue
import random
import re
import string
import threading
import time
from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass, field
from email.utils import parsedate_to_datetime
from multiprocessing.synchronize import Event as MpEvent
from typing import Any, cast
from urllib.parse import urlparse

import requests
from py_vapid import Vapid01
from pywebpush import WebPusher
from titlecase import titlecase

from frigate.comms.base_communicator import Communicator
from frigate.comms.config_updater import ConfigSubscriber
from frigate.config import FrigateConfig
from frigate.config.auth import AuthConfig
from frigate.config.camera.updater import (
    CameraConfigUpdateEnum,
    CameraConfigUpdateSubscriber,
)
from frigate.const import BASE_DIR, CONFIG_DIR
from frigate.db.connection import release_pooled_connection
from frigate.models import User

logger = logging.getLogger(__name__)

# Delivery workers per push service host, created lazily as load requires
DEFAULT_PER_HOST_WORKERS = 6
# Pending deliveries buffered per host before the oldest one is dropped
DEFAULT_HOST_QUEUE_SIZE = 64
# Distinct push hosts that get a dedicated lane, the rest share one overflow lane
DEFAULT_MAX_HOST_LANES = 32
# (connect, read) timeout handed to requests for a single push
DEFAULT_SEND_TIMEOUT: tuple[float, float] = (3.05, 7.0)
# A realtime (ttl == 0) notification older than this is no longer useful
DEFAULT_REALTIME_MAX_AGE_SECONDS = 60.0
# Upper bound on how long a ttl > 0 notification may wait for delivery
DEFAULT_MAX_TTL_AGE_SECONDS = 300.0
DEFAULT_BREAKER_FAILURE_THRESHOLD = 3
DEFAULT_BREAKER_BACKOFF_SECONDS: tuple[float, ...] = (30.0, 60.0, 120.0, 300.0)
DEFAULT_BREAKER_MAX_BACKOFF_SECONDS = 300.0
# Total time stop() may spend joining the coordinator and every lane
DEFAULT_STOP_TIMEOUT_SECONDS = 5.0
# RFC 8292 caps the VAPID exp at 24 hours. Claims are re-signed every hour, so
# a 12 hour expiry leaves a wide margin for clock skew on the push service.
VAPID_CLAIM_EXPIRY_SECONDS = 12 * 3600
VAPID_REFRESH_INTERVAL_SECONDS = 3600
# How long push services keep outage messages for devices that are offline
RECORDING_OUTAGE_TTL_SECONDS = 12 * 3600
# Pauses before an outage message that no endpoint accepted is sent again. The
# last one repeats and must not be shorter than the longest breaker pause
RECORDING_OUTAGE_RETRY_BACKOFF_SECONDS: tuple[float, ...] = (30.0, 60.0, 120.0, 300.0)
RECORDING_OUTAGE_MAX_LISTED_CAMERAS = 5
RECORDING_OUTAGE_MAX_NAME_LENGTH = 40
# Larger responses of push services are not searched for an error code
MAX_ERROR_BODY_BYTES = 4096

_BREAKER_CLOSED = "closed"
_BREAKER_OPEN = "open"
_BREAKER_HALF_OPEN = "half_open"


def _user_database() -> Any:
    """Return the database bound to the User model, if any."""
    return getattr(getattr(User, "_meta", None), "database", None)


def _now() -> float:
    """Return the wall clock time, isolated so tests can pin it."""
    return time.time()


def _new_outage_id() -> str:
    """Return a unique id for an outage message in the style of review ids.

    Browsers replace notifications with the same id, so a repeated push is only
    shown once. Review ids end in only 6 random characters, so this can never be
    the id of a review item.
    """
    rand_id = "".join(random.choices(string.ascii_lowercase + string.digits, k=6))
    return f"{_now():.6f}-outage{rand_id}"


class _DeliveryTracker:
    """Reports once everything that belongs to one message was handled.

    Every queued notification and delivery holds the tracker until it was
    accepted, failed, or dropped for any reason.
    """

    def __init__(self, on_done: Callable[[bool, bool], None]) -> None:
        """Start with one hold, owned by the caller.

        Args:
            on_done: Called with whether any endpoint accepted the message, and
                whether anything failed
        """
        self._on_done = on_done
        self._lock = threading.Lock()
        self._holds = 1
        self._accepted = False
        self._failed = False

    def hold(self) -> None:
        """Wait for one more part of the message."""
        with self._lock:
            self._holds += 1

    def release(self, *, accepted: bool = False, failed: bool = False) -> None:
        """Finish one part of the message."""
        with self._lock:
            self._holds -= 1
            self._accepted |= accepted
            self._failed |= failed

            if self._holds > 0:
                return

        self._on_done(self._accepted, self._failed)


@dataclass(eq=False)
class _OutageMessage:
    """A recording outage message that no endpoint has accepted yet."""

    state: str
    cameras: list[dict[str, Any]]
    # shared by all attempts, so that devices can recognize a repeated push
    id: str = field(default_factory=_new_outage_id)
    attempts: int = 0
    # monotonic time of the next attempt, None while one is running
    retry_at: float | None = None


@dataclass
class PushNotification:
    user: str
    payload: dict[str, Any]
    title: str
    message: str
    direct_url: str = ""
    image: str = ""
    notification_type: str = "alert"
    ttl: int = 0
    tracker: _DeliveryTracker | None = None


class _NoRedirectRequests:
    """Posts pushes like requests does, but never follows a redirect.

    Any user can register a push endpoint. Following its redirects would let it
    aim requests at services only this host can reach, such as the internal
    port, where every request counts as admin.
    """

    @staticmethod
    def post(url: str, **kwargs: Any) -> requests.Response:
        """Send one post request, returning a redirect as the response."""
        return requests.post(url, **{**kwargs, "allow_redirects": False})


# WebPusher only calls post() on its session. A real session would be shared
# between the delivery workers, which requests does not support
_PUSH_REQUESTS = cast(requests.Session, _NoRedirectRequests())


def _build_web_pushers(user: str, subs: list[dict[str, Any]]) -> list[WebPusher]:
    """Build pushers for a user's stored subscriptions, skipping unusable ones."""
    pushers: list[WebPusher] = []

    for sub in subs:
        # WebPusher decodes the stored keys and raises on malformed ones
        try:
            pushers.append(WebPusher(sub, requests_session=_PUSH_REQUESTS))
        except Exception:
            logger.warning("Skipping invalid notification subscription for %s", user)

    return pushers


def _pusher_endpoint(pusher: WebPusher) -> str:
    """Return the endpoint url of a pusher, or an empty string if it has none."""
    info = getattr(pusher, "subscription_info", None) or {}
    endpoint = info.get("endpoint", "")
    return endpoint if isinstance(endpoint, str) else ""


def _audience_key(endpoint: str) -> str:
    """Return the VAPID audience (scheme and authority) for a push endpoint.

    Matches the historic ``endpoint[: endpoint.index("/", 10)]`` slice for every
    valid https endpoint, but returns an empty string instead of raising when
    the url is malformed.
    """
    try:
        parsed = urlparse(endpoint)
    except ValueError:
        return ""

    if not parsed.scheme or not parsed.netloc:
        return ""

    return f"{parsed.scheme}://{parsed.netloc}"


def _endpoint_host(endpoint: str) -> str:
    """Return a log-safe host label that never includes userinfo or the path."""
    try:
        hostname = urlparse(endpoint).hostname
    except ValueError:
        hostname = None

    return hostname or "unknown"


def _endpoint_short_id(endpoint: str) -> str:
    """Return a short stable hash that identifies an endpoint in logs."""
    return hashlib.sha256(endpoint.encode("utf-8")).hexdigest()[:8]


def _parse_error_code(resp: Any) -> str | None:
    """Return the error code from the response of a push service, if it has one.

    Nothing else may be logged, since the body can contain the endpoint, tokens,
    or request ids.
    """
    try:
        content = resp.content

        if not isinstance(content, bytes) or len(content) > MAX_ERROR_BODY_BYTES:
            return None

        body = json.loads(content)
    except Exception:
        # reading the reason must never get in the way of the delivery
        return None

    if not isinstance(body, dict):
        return None

    error = body.get("error")

    for code in (
        error.get("code") if isinstance(error, dict) else None,
        body.get("code"),
    ):
        if isinstance(code, str) and re.fullmatch(r"[A-Za-z0-9_]{1,40}", code):
            return code

    return None


def _parse_retry_after(header_value: str | None, now: float) -> float | None:
    """Parse a Retry-After header into a capped, non-negative delay in seconds.

    Args:
        header_value: Raw header value, either delta seconds or an HTTP-date
        now: Current wall clock time used to resolve HTTP-dates

    Returns:
        The delay in seconds, or None when the header is missing or invalid
    """
    if not header_value or not isinstance(header_value, str):
        return None

    value = header_value.strip()

    try:
        seconds = float(value)
    except ValueError:
        try:
            retry_at = parsedate_to_datetime(value)
        except (TypeError, ValueError, IndexError):
            return None

        if retry_at.tzinfo is None:
            retry_at = retry_at.replace(tzinfo=datetime.UTC)

        seconds = retry_at.timestamp() - now

    if math.isnan(seconds):
        return None

    return min(max(seconds, 0.0), DEFAULT_BREAKER_MAX_BACKOFF_SECONDS)


@dataclass
class _BreakerState:
    consecutive_failures: int = 0
    state: str = _BREAKER_CLOSED
    cooldown_until: float = 0.0
    backoff_step: int = 0
    probe_in_flight: bool = False


class _EndpointBreakerRegistry:
    """Thread-safe in-memory circuit breaker tracked per push endpoint."""

    def __init__(
        self,
        *,
        failure_threshold: int = DEFAULT_BREAKER_FAILURE_THRESHOLD,
        backoff_seconds: tuple[float, ...] = DEFAULT_BREAKER_BACKOFF_SECONDS,
        max_backoff_seconds: float = DEFAULT_BREAKER_MAX_BACKOFF_SECONDS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._lock = threading.Lock()
        self._states: dict[str, _BreakerState] = {}
        self._failure_threshold = max(1, failure_threshold)
        self._backoff_seconds = backoff_seconds or (max_backoff_seconds,)
        self._max_backoff_seconds = max_backoff_seconds
        self._clock = clock

    def state_of(self, endpoint: str) -> str:
        """Return the breaker state name for an endpoint."""
        with self._lock:
            entry = self._states.get(endpoint)
            return entry.state if entry is not None else _BREAKER_CLOSED

    def is_healthy(self, endpoint: str) -> bool:
        """Return True when the endpoint has no recent failures."""
        with self._lock:
            entry = self._states.get(endpoint)
            return entry is None or (
                entry.state == _BREAKER_CLOSED and entry.consecutive_failures == 0
            )

    def try_acquire(self, endpoint: str, now: float | None = None) -> bool:
        """Return True when a send to the endpoint may proceed.

        An open breaker whose cooldown has elapsed lets exactly one probe
        through and moves to half open until that probe is recorded.
        """
        current = self._clock() if now is None else now

        with self._lock:
            entry = self._states.get(endpoint)

            if entry is None or entry.state == _BREAKER_CLOSED:
                return True

            if entry.state == _BREAKER_HALF_OPEN:
                return False

            if current < entry.cooldown_until or entry.probe_in_flight:
                return False

            entry.probe_in_flight = True
            entry.state = _BREAKER_HALF_OPEN
            return True

    def record_success(self, endpoint: str) -> bool:
        """Close the breaker, returning True if it was open or half open."""
        with self._lock:
            entry = self._states.get(endpoint)

            if entry is None:
                return False

            recovered = entry.state != _BREAKER_CLOSED
            self._reset(entry)
            return recovered

    def record_neutral(self, endpoint: str) -> None:
        """Record an outcome that proves the push service host is reachable.

        Used for expired subscriptions and client errors: the server answered,
        so the endpoint must not trip, and a pending probe is released.
        """
        with self._lock:
            entry = self._states.get(endpoint)

            if entry is not None:
                self._reset(entry)

    def record_failure(
        self,
        endpoint: str,
        *,
        retry_after: float | None = None,
        now: float | None = None,
    ) -> tuple[bool, int, float]:
        """Record a host failure for the endpoint.

        Returns:
            (just_opened, consecutive_failures, pause_seconds), where
            pause_seconds is 0.0 when the breaker stays closed
        """
        current = self._clock() if now is None else now

        with self._lock:
            entry = self._states.setdefault(endpoint, _BreakerState())
            entry.probe_in_flight = False
            entry.consecutive_failures += 1
            previous = entry.state

            if (
                previous != _BREAKER_HALF_OPEN
                and entry.consecutive_failures < self._failure_threshold
            ):
                return (False, entry.consecutive_failures, 0.0)

            step = min(entry.backoff_step, len(self._backoff_seconds) - 1)
            pause = min(self._backoff_seconds[step], self._max_backoff_seconds)

            if retry_after is not None:
                pause = min(max(retry_after, 0.0), self._max_backoff_seconds)

            entry.backoff_step = min(
                entry.backoff_step + 1, len(self._backoff_seconds) - 1
            )
            entry.cooldown_until = current + pause
            entry.state = _BREAKER_OPEN
            return (previous == _BREAKER_CLOSED, entry.consecutive_failures, pause)

    def prune(self, active_endpoints: set[str]) -> None:
        """Forget endpoints that are no longer subscribed."""
        with self._lock:
            for endpoint in [e for e in self._states if e not in active_endpoints]:
                del self._states[endpoint]

    @staticmethod
    def _reset(entry: _BreakerState) -> None:
        entry.probe_in_flight = False
        entry.consecutive_failures = 0
        entry.backoff_step = 0
        entry.cooldown_until = 0.0
        entry.state = _BREAKER_CLOSED


@dataclass
class _DeliveryTask:
    user: str
    endpoint: str
    pusher: WebPusher
    headers: dict[str, str]
    data: str
    ttl: int
    enqueued_at: float = field(default_factory=time.monotonic)
    tracker: _DeliveryTracker | None = None

    def finish(self, accepted: bool) -> None:
        """Report the outcome, must be called exactly once per task."""
        if self.tracker is not None:
            self.tracker.release(accepted=accepted, failed=not accepted)


class _HostLane:
    """Bounded delivery queue with lazily started workers for one push host.

    Each push service host gets its own lane so a slow or unreachable host can
    only ever stall its own workers, never deliveries to other hosts.
    """

    def __init__(
        self,
        label: str,
        breaker: _EndpointBreakerRegistry,
        on_expired: Callable[[str, str], None],
        *,
        max_workers: int = DEFAULT_PER_HOST_WORKERS,
        queue_size: int = DEFAULT_HOST_QUEUE_SIZE,
        send_timeout: tuple[float, float] = DEFAULT_SEND_TIMEOUT,
        realtime_max_age: float = DEFAULT_REALTIME_MAX_AGE_SECONDS,
        max_ttl_age: float = DEFAULT_MAX_TTL_AGE_SECONDS,
        stop_event: threading.Event | MpEvent | None = None,
    ) -> None:
        self.label = label
        self._breaker = breaker
        self._on_expired = on_expired
        self._max_workers = max(1, max_workers)
        self._queue: queue.Queue[_DeliveryTask | None] = queue.Queue(
            maxsize=max(1, queue_size)
        )
        self._send_timeout = send_timeout
        self._realtime_max_age = realtime_max_age
        self._max_ttl_age = max_ttl_age
        self._stop_event = stop_event
        self._stopping = False
        self._worker_lock = threading.Lock()
        self._workers: list[threading.Thread] = []
        self._idle_workers = 0
        self.dropped_count = 0
        self.stale_count = 0
        self.skipped_count = 0

    @property
    def worker_count(self) -> int:
        """Return how many worker threads this lane has started."""
        with self._worker_lock:
            return len(self._workers)

    def _is_stopping(self) -> bool:
        return self._stopping or (
            self._stop_event is not None and self._stop_event.is_set()
        )

    def _put_dropping_oldest(self, item: _DeliveryTask | None) -> bool:
        """Put an item, evicting the oldest one if full. Returns True on eviction."""
        dropped = False

        while True:
            try:
                self._queue.put_nowait(item)
                return dropped
            except queue.Full:
                try:
                    evicted = self._queue.get_nowait()
                except queue.Empty:
                    continue

                dropped = True

                if evicted is not None:
                    evicted.finish(False)

    def enqueue(self, task: _DeliveryTask) -> None:
        """Queue a delivery and start another worker if none is free."""
        if self._put_dropping_oldest(task):
            with self._worker_lock:
                self.dropped_count += 1
                dropped = self.dropped_count

            logger.warning(
                "Push lane %s queue full, dropped oldest notification "
                "(total dropped %d)",
                self.label,
                dropped,
            )

        self._maybe_spawn_worker()

    def _maybe_spawn_worker(self) -> None:
        """Start one more worker when queued work outnumbers idle workers."""
        with self._worker_lock:
            # Compare pending work against idle workers rather than only checking
            # for zero idle workers, so a burst queued before an idle worker
            # wakes up still fans out across the lane
            if (
                self._is_stopping()
                or len(self._workers) >= self._max_workers
                or self._idle_workers >= self._queue.qsize()
            ):
                return

            worker = threading.Thread(
                target=self._worker_loop,
                name=f"webpush-{self.label}-{len(self._workers)}",
                daemon=True,
            )
            self._workers.append(worker)

        worker.start()

    def _worker_loop(self) -> None:
        while not self._is_stopping():
            with self._worker_lock:
                self._idle_workers += 1

            try:
                task = self._queue.get(timeout=1.0)
            except queue.Empty:
                continue
            finally:
                with self._worker_lock:
                    self._idle_workers -= 1

            if task is None or self._is_stopping():
                break

            # This worker was still counted as idle while it dequeued, so an
            # enqueue in that window may have skipped spawning a needed worker
            self._maybe_spawn_worker()

            accepted = False

            try:
                accepted = self._deliver(task)
            except Exception as exc:
                # Never let one delivery kill the worker, and never log the
                # exception text since request errors embed the endpoint url
                logger.error(
                    "Unexpected error delivering push notification via %s: %s",
                    self.label,
                    type(exc).__name__,
                )
            finally:
                task.finish(accepted)

    def _deliver(self, task: _DeliveryTask) -> bool:
        """Send one push, returning whether the push service accepted it."""
        max_age = (
            self._realtime_max_age
            if task.ttl == 0
            else min(float(task.ttl), self._max_ttl_age)
        )
        age = time.monotonic() - task.enqueued_at
        host = _endpoint_host(task.endpoint)
        short_id = _endpoint_short_id(task.endpoint)

        if age > max_age:
            with self._worker_lock:
                self.stale_count += 1

            logger.debug(
                "Dropping stale notification for %s to %s (%s), queued %.1f s ago",
                task.user,
                host,
                short_id,
                age,
            )
            return False

        if not self._breaker.try_acquire(task.endpoint):
            with self._worker_lock:
                self.skipped_count += 1

            logger.debug(
                "Skipping notification for %s to %s (%s), circuit open",
                task.user,
                host,
                short_id,
            )
            return False

        started = time.monotonic()
        recorded = False

        try:
            try:
                resp = task.pusher.send(
                    headers=task.headers,
                    ttl=task.ttl,
                    data=task.data,
                    timeout=self._send_timeout,
                )
            except Exception as exc:
                elapsed_ms = int((time.monotonic() - started) * 1000)
                just_opened, failures, pause = self._breaker.record_failure(
                    task.endpoint
                )
                recorded = True
                logger.debug(
                    "Failed to send notification to %s via %s (%s): %s after %d ms",
                    task.user,
                    host,
                    short_id,
                    type(exc).__name__,
                    elapsed_ms,
                )

                if just_opened:
                    logger.warning(
                        "Pausing push endpoint %s (%s) for %.0f s after %d "
                        "consecutive failures",
                        host,
                        short_id,
                        pause,
                        failures,
                    )
                return False

            elapsed_ms = int((time.monotonic() - started) * 1000)
            status = int(getattr(resp, "status_code", 0) or 0)

            if 200 <= status < 300:
                recovered = self._breaker.record_success(task.endpoint)
                recorded = True

                if recovered:
                    logger.info("Push endpoint %s (%s) recovered", host, short_id)
            elif status in (404, 410):
                self._breaker.record_neutral(task.endpoint)
                recorded = True
                logger.debug(
                    "Notification endpoint %s (%s) expired for %s, received %d",
                    host,
                    short_id,
                    task.user,
                    status,
                )
                self._on_expired(task.user, task.endpoint)
            elif status == 429 or status >= 500:
                retry_after = None

                if status in (429, 503):
                    headers = getattr(resp, "headers", None) or {}
                    retry_after = _parse_retry_after(headers.get("Retry-After"), _now())

                just_opened, failures, pause = self._breaker.record_failure(
                    task.endpoint, retry_after=retry_after
                )
                recorded = True
                logger.debug(
                    "Failed to send notification to %s via %s (%s) :: %d after %d ms",
                    task.user,
                    host,
                    short_id,
                    status,
                    elapsed_ms,
                )

                if just_opened:
                    logger.warning(
                        "Pausing push endpoint %s (%s) for %.0f s after %d "
                        "consecutive failures",
                        host,
                        short_id,
                        pause,
                        failures,
                    )
            else:
                self._breaker.record_neutral(task.endpoint)
                recorded = True
                code = _parse_error_code(resp) if 400 <= status < 500 else None
                logger.warning(
                    "Failed to send notification to %s via %s (%s) :: %d after %d ms%s",
                    task.user,
                    host,
                    short_id,
                    status,
                    elapsed_ms,
                    f", error code {code}" if code else "",
                )
        finally:
            # A BaseException escaping send() must still release a half open
            # probe, otherwise the endpoint would stay paused forever
            if not recorded:
                self._breaker.record_failure(task.endpoint)

        return 200 <= status < 300

    def signal_stop(self) -> None:
        """Ask every worker to exit as soon as its current send finishes."""
        with self._worker_lock:
            self._stopping = True
            sentinels = len(self._workers)

        for _ in range(sentinels):
            self._put_dropping_oldest(None)

    def join(self, deadline: float) -> None:
        """Wait for workers to exit, but never past the monotonic deadline."""
        with self._worker_lock:
            workers = list(self._workers)

        for worker in workers:
            worker.join(timeout=max(0.0, deadline - time.monotonic()))

    def stop(self, deadline: float) -> None:
        """Stop the lane, waiting for workers no later than the deadline."""
        self.signal_stop()
        self.join(deadline)


class WebPushClient(Communicator):
    """Frigate wrapper for webpush client."""

    def __init__(
        self,
        config: FrigateConfig,
        stop_event: MpEvent,
        *,
        per_host_workers: int = DEFAULT_PER_HOST_WORKERS,
        host_queue_size: int = DEFAULT_HOST_QUEUE_SIZE,
        max_host_lanes: int = DEFAULT_MAX_HOST_LANES,
        send_timeout: tuple[float, float] = DEFAULT_SEND_TIMEOUT,
        realtime_max_age_seconds: float = DEFAULT_REALTIME_MAX_AGE_SECONDS,
        max_ttl_age_seconds: float = DEFAULT_MAX_TTL_AGE_SECONDS,
        breaker_failure_threshold: int = DEFAULT_BREAKER_FAILURE_THRESHOLD,
        breaker_backoff_seconds: tuple[float, ...] = DEFAULT_BREAKER_BACKOFF_SECONDS,
        stop_timeout_seconds: float = DEFAULT_STOP_TIMEOUT_SECONDS,
    ) -> None:
        self.config = config
        self.stop_event = stop_event
        self.claim_headers: dict[str, dict[str, str]] = {}
        self.refresh: int = 0
        self.web_pushers: dict[str, list[WebPusher]] = {}
        self.expired_subs: dict[str, list[str]] = {}
        self.suspended_cameras: dict[str, int] = {
            c.name: 0  # type: ignore[misc]
            for c in self.config.cameras.values()
        }
        self.suspension_broadcaster: Callable[[str, Any, bool], None] | None = None
        self.config_lock = threading.Lock()
        self.last_camera_notification_time: dict[str, float] = {
            c.name: 0  # type: ignore[misc]
            for c in self.config.cameras.values()
        }
        self.last_notification_time: float = 0
        self.user_cameras: dict[str, set[str]] = {}
        self._init_delivery(
            per_host_workers=per_host_workers,
            host_queue_size=host_queue_size,
            max_host_lanes=max_host_lanes,
            send_timeout=send_timeout,
            realtime_max_age_seconds=realtime_max_age_seconds,
            max_ttl_age_seconds=max_ttl_age_seconds,
            breaker_failure_threshold=breaker_failure_threshold,
            breaker_backoff_seconds=breaker_backoff_seconds,
            stop_timeout_seconds=stop_timeout_seconds,
        )

        if not self.config.notifications.email:
            logger.warning("Email must be provided for push notifications to be sent.")

        # Pull keys from PEM or generate if they do not exist
        self.vapid = Vapid01.from_file(os.path.join(CONFIG_DIR, "notifications.pem"))

        users: list[dict[str, Any]] = (
            User.select(User.username, User.notification_tokens).dicts().iterator()
        )
        web_pushers: dict[str, list[WebPusher]] = {}
        for user in users:
            web_pushers[user["username"]] = _build_web_pushers(
                user["username"], user["notification_tokens"] or []
            )
        self.web_pushers = web_pushers

        # notification and auth config updater
        self.global_config_subscriber = ConfigSubscriber("config/")
        self.config_subscriber = CameraConfigUpdateSubscriber(
            self.config,
            self.config.cameras,
            [CameraConfigUpdateEnum.add, CameraConfigUpdateEnum.notifications],
        )
        self._refresh_user_cameras()

        # Start the background threads only once every attribute they read exists
        self.notification_thread = threading.Thread(
            target=self._process_notifications, daemon=True
        )
        self.notification_thread.start()
        self.suspension_thread = threading.Thread(
            target=self._process_suspensions, daemon=True
        )
        self.suspension_thread.start()

    def _init_delivery(
        self,
        *,
        per_host_workers: int = DEFAULT_PER_HOST_WORKERS,
        host_queue_size: int = DEFAULT_HOST_QUEUE_SIZE,
        max_host_lanes: int = DEFAULT_MAX_HOST_LANES,
        send_timeout: tuple[float, float] = DEFAULT_SEND_TIMEOUT,
        realtime_max_age_seconds: float = DEFAULT_REALTIME_MAX_AGE_SECONDS,
        max_ttl_age_seconds: float = DEFAULT_MAX_TTL_AGE_SECONDS,
        breaker_failure_threshold: int = DEFAULT_BREAKER_FAILURE_THRESHOLD,
        breaker_backoff_seconds: tuple[float, ...] = DEFAULT_BREAKER_BACKOFF_SECONDS,
        stop_timeout_seconds: float = DEFAULT_STOP_TIMEOUT_SECONDS,
    ) -> None:
        """Create the delivery state shared by the coordinator and lanes."""
        self._subs_lock = threading.Lock()
        self._lanes_lock = threading.Lock()
        self._local_stop = threading.Event()
        self._dirty_users: set[str] = set()
        self._outage_lock = threading.Lock()
        self._outage_messages: list[_OutageMessage] = []
        self._outage_retry_backoff = RECORDING_OUTAGE_RETRY_BACKOFF_SECONDS
        self._lanes: dict[str, _HostLane] = {}
        self._overflow_lane: _HostLane | None = None
        self._overflow_warned = False
        self._per_host_workers = per_host_workers
        self._host_queue_size = host_queue_size
        self._max_host_lanes = max_host_lanes
        self._send_timeout = send_timeout
        self._realtime_max_age = realtime_max_age_seconds
        self._max_ttl_age = max_ttl_age_seconds
        self._stop_timeout = stop_timeout_seconds
        self._breaker = _EndpointBreakerRegistry(
            failure_threshold=breaker_failure_threshold,
            backoff_seconds=breaker_backoff_seconds,
        )
        self.notification_queue: queue.Queue[PushNotification | None] = queue.Queue()

    def _subs_guard(self) -> AbstractContextManager[Any]:
        """Return the subscription lock, tolerating partially built instances."""
        lock: threading.Lock | None = getattr(self, "_subs_lock", None)

        if lock is None:
            return contextlib.nullcontext()

        return lock

    def _should_stop(self) -> bool:
        local_stop = getattr(self, "_local_stop", None)
        return (local_stop is not None and local_stop.is_set()) or (
            self.stop_event.is_set()
        )

    def subscribe(self, receiver: Callable) -> None:
        """Wrapper for allowing dispatcher to subscribe."""
        pass

    def check_registrations(self, *, force: bool = False) -> None:
        """Sign VAPID claims for every push host in use when they are stale.

        Args:
            force: Re-sign even when the current claims look valid
        """
        now = _now()

        # Read the subscription map, claims, and refresh deadline as one
        # consistent snapshot so a concurrent swap cannot pair them up wrongly
        with self._subs_guard():
            pushers_by_user = self.web_pushers
            current = self.claim_headers
            refresh = self.refresh

        audiences: set[str] = set()

        for pushers in pushers_by_user.values():
            for push in pushers:
                audience = _audience_key(_pusher_endpoint(push))

                if audience:
                    audiences.add(audience)

        if not audiences:
            # Nothing to sign: avoid taking the write lock on every call while
            # no one is subscribed, but drop claims left over from removed hosts
            if not current:
                return

            with self._subs_guard():
                self.claim_headers = {}
                self.refresh = int(now + VAPID_REFRESH_INTERVAL_SECONDS)
            return

        if not (
            force
            or not current
            or refresh < now
            or not audiences.issubset(current.keys())
        ):
            return

        # Sign outside the lock and publish claims and refresh time together so
        # a reader never sees a refreshed deadline paired with stale claims
        exp = int(now + VAPID_CLAIM_EXPIRY_SECONDS)
        new_refresh = int(now + VAPID_REFRESH_INTERVAL_SECONDS)
        new_claims: dict[str, dict[str, str]] = {}

        for audience in audiences:
            claim = {
                "sub": f"mailto:{self.config.notifications.email}",
                "aud": audience,
                "exp": exp,
            }
            new_claims[audience] = self.vapid.sign(claim)

        with self._subs_guard():
            self.claim_headers = new_claims
            self.refresh = new_refresh

    def _active_endpoints(self) -> set[str]:
        return {
            _pusher_endpoint(push)
            for pushers in self.web_pushers.values()
            for push in pushers
        }

    def _mark_expired(self, user: str, endpoint: str) -> None:
        """Queue an expired endpoint for removal by the coordinator thread."""
        with self._subs_guard():
            expired = self.expired_subs.setdefault(user, [])

            if endpoint not in expired:
                expired.append(endpoint)

        # Wake the coordinator so the cleanup does not wait for the next alert
        notification_queue = getattr(self, "notification_queue", None)

        if notification_queue is not None:
            notification_queue.put(None)

    def cleanup_registrations(self) -> None:
        """Remove expired subscriptions from the database and live pushers."""
        with self._subs_guard():
            expired_map, self.expired_subs = self.expired_subs, {}

        if not expired_map:
            return

        failed_expired: dict[str, list[str]] = {}
        rebuilt: dict[str, list[WebPusher] | None] = {}

        try:
            for user, expired in expired_map.items():
                expired_set = set(expired)

                try:
                    stored_user = User.get_or_none(User.username == user)

                    if stored_user is None:
                        rebuilt[user] = None
                        continue

                    user_subs = [
                        token
                        for token in stored_user.notification_tokens or []
                        if not (
                            isinstance(token, dict)
                            and token.get("endpoint") in expired_set
                        )
                    ]

                    # overwrite the database and reset web pushers
                    User.update(notification_tokens=user_subs).where(
                        User.username == user
                    ).execute()
                except Exception as exc:
                    failed_expired[user] = list(expired)
                    logger.error(
                        "Failed to clean up notification subscriptions for %s: %s",
                        user,
                        type(exc).__name__,
                    )
                    continue

                rebuilt[user] = _build_web_pushers(user, user_subs)
                logger.info(
                    "Cleaned up %d notification subscriptions for %s",
                    len(expired_set),
                    user,
                )
        finally:
            release_pooled_connection(_user_database())

        with self._subs_guard():
            new_pushers = dict(self.web_pushers)

            for user, pushers in rebuilt.items():
                if pushers is None:
                    new_pushers.pop(user, None)
                else:
                    new_pushers[user] = pushers

            self.web_pushers = new_pushers

            for user, expired in failed_expired.items():
                pending = self.expired_subs.setdefault(user, [])
                pending.extend(e for e in expired if e not in pending)

        breaker = getattr(self, "_breaker", None)

        if breaker is not None:
            breaker.prune(self._active_endpoints())

        self.check_registrations()

    def request_reload(self, username: str) -> None:
        """Ask the coordinator thread to reload a user's subscriptions."""
        with self._subs_guard():
            self._dirty_users.add(username)

        self.notification_queue.put(None)

    def _reload_dirty_users(self) -> None:
        with self._subs_guard():
            dirty, self._dirty_users = self._dirty_users, set()

        if not dirty:
            return

        reloaded: dict[str, list[WebPusher] | None] = {}
        failed: set[str] = set()

        try:
            for username in dirty:
                try:
                    row = (
                        User.select(User.username, User.notification_tokens)
                        .where(User.username == username)
                        .dicts()
                        .first()
                    )
                except Exception as exc:
                    failed.add(username)
                    logger.error(
                        "Failed to reload notification subscriptions for %s: %s",
                        username,
                        type(exc).__name__,
                    )
                    continue

                reloaded[username] = (
                    None
                    if row is None
                    else _build_web_pushers(username, row["notification_tokens"] or [])
                )
        finally:
            release_pooled_connection(_user_database())

        with self._subs_guard():
            new_pushers = dict(self.web_pushers)

            for username, pushers in reloaded.items():
                if pushers is None:
                    new_pushers.pop(username, None)
                else:
                    new_pushers[username] = pushers

            self.web_pushers = new_pushers
            self._dirty_users |= failed

        self._breaker.prune(self._active_endpoints())

        for username, pushers in reloaded.items():
            logger.debug(
                "Reloaded %d notification subscriptions for %s",
                len(pushers or []),
                username,
            )

        self.check_registrations()

    def _run_maintenance(self) -> None:
        """Apply pending subscription cleanup and reloads on the coordinator."""
        with self._subs_guard():
            if not self.expired_subs and not self._dirty_users:
                return

            has_expired = bool(self.expired_subs)
            has_dirty = bool(self._dirty_users)

        try:
            if has_expired:
                self.cleanup_registrations()

            if has_dirty:
                self._reload_dirty_users()
        except Exception as exc:
            logger.error(
                "Error maintaining notification subscriptions: %s",
                type(exc).__name__,
            )

    def suspend_notifications(self, camera: str, minutes: int) -> None:
        """Suspend notifications for a specific camera."""
        suspend_until = int(
            (datetime.datetime.now() + datetime.timedelta(minutes=minutes)).timestamp()
        )
        self.suspended_cameras[camera] = suspend_until
        logger.info(
            f"Notifications for {camera} suspended until {datetime.datetime.fromtimestamp(suspend_until).strftime('%Y-%m-%d %H:%M:%S')}"
        )

    def unsuspend_notifications(self, camera: str) -> None:
        """Unsuspend notifications for a specific camera."""
        self.suspended_cameras[camera] = 0
        logger.info(f"Notifications for {camera} unsuspended")

    def is_camera_suspended(self, camera: str) -> bool:
        return datetime.datetime.now().timestamp() <= self.suspended_cameras[camera]

    def set_suspension_broadcaster(
        self, broadcaster: Callable[[str, Any, bool], None]
    ) -> None:
        """Register the callback used to broadcast suspension state changes."""
        self.suspension_broadcaster = broadcaster

    def _process_suspensions(self) -> None:
        while not self.stop_event.wait(1):
            self._clear_expired_suspensions()

    def _clear_expired_suspensions(self) -> None:
        """Reset and broadcast cameras whose suspension window has elapsed."""
        now = datetime.datetime.now().timestamp()
        for camera, suspended_until in list(self.suspended_cameras.items()):
            if suspended_until and now > suspended_until:
                self.unsuspend_notifications(camera)
                if self.suspension_broadcaster is not None:
                    self.suspension_broadcaster(
                        f"{camera}/notifications/suspended", "0", True
                    )

    def _apply_config_updates(self) -> None:
        """Pick up notification, auth, and camera config changes."""
        with self.config_lock:
            # check for updated global config (notifications, auth)
            while True:
                config_topic, config_payload = (
                    self.global_config_subscriber.check_for_update()
                )
                if config_topic is None:
                    break
                if config_topic == "config/notifications" and config_payload:
                    self.config.notifications = config_payload
                elif config_topic == "config/auth":
                    if isinstance(config_payload, AuthConfig):
                        self.config.auth = config_payload
                    self._refresh_user_cameras()

            updates = self.config_subscriber.check_for_updates()

            if "add" in updates:
                for camera in updates["add"]:
                    self.suspended_cameras[camera] = 0
                    self.last_camera_notification_time[camera] = 0

                self._refresh_user_cameras()

    def publish(self, topic: str, payload: Any, retain: bool = False) -> None:
        """Wrapper for publishing when client is in valid state."""
        if topic == "recording_outage":
            self._publish_recording_outage(json.loads(payload))
            return

        self._apply_config_updates()

        if topic == "reviews":
            decoded = json.loads(payload)
            camera = decoded["before"]["camera"]
            if not self.config.cameras[camera].notifications.enabled:
                return
            if self.is_camera_suspended(camera):
                logger.debug(f"Notifications for {camera} are currently suspended.")
                return
            self.send_alert(decoded)
        if topic == "triggers":
            decoded = json.loads(payload)

            camera = decoded["camera"]
            name = decoded["name"]

            # ensure notifications are enabled and the specific trigger has
            # notification action enabled
            if (
                not self.config.cameras[camera].notifications.enabled
                or name not in self.config.cameras[camera].semantic_search.triggers
                or "notification"
                not in self.config.cameras[camera]
                .semantic_search.triggers[name]
                .actions
            ):
                return

            if self.is_camera_suspended(camera):
                logger.debug(f"Notifications for {camera} are currently suspended.")
                return
            self.send_trigger(decoded)
        elif topic == "camera_monitoring":
            decoded = json.loads(payload)
            camera = decoded["camera"]
            if not self.config.cameras[camera].notifications.enabled:
                return
            if self.is_camera_suspended(camera):
                logger.debug(f"Notifications for {camera} are currently suspended.")
                return
            self.send_camera_monitoring(decoded)
        elif topic == "notification_test":
            if not self.config.notifications.enabled and not any(
                cam.notifications.enabled for cam in self.config.cameras.values()
            ):
                logger.debug(
                    "No cameras have notifications enabled, test notification not sent"
                )
                return
            self.send_notification_test()

    def send_push_notification(
        self,
        user: str,
        payload: dict[str, Any],
        title: str,
        message: str,
        direct_url: str = "",
        image: str = "",
        notification_type: str = "alert",
        ttl: int = 0,
        tracker: _DeliveryTracker | None = None,
    ) -> None:
        notification = PushNotification(
            user=user,
            payload=payload,
            title=title,
            message=message,
            direct_url=direct_url,
            image=image,
            notification_type=notification_type,
            ttl=ttl,
            tracker=tracker,
        )

        if tracker is not None:
            tracker.hold()

        self.notification_queue.put(notification)

    def _process_notifications(self) -> None:
        """Coordinator loop that fans notifications out to per-host lanes."""
        while not self._should_stop():
            self._retry_recording_outages()

            try:
                notification = self.notification_queue.get(timeout=1.0)
            except queue.Empty:
                if not self._should_stop():
                    self._run_maintenance()
                continue

            # None is a wakeup sentinel used for stop and subscription reloads
            if notification is None:
                # Never start database maintenance once shutdown has begun
                if self._should_stop():
                    break

                self._run_maintenance()
                continue

            failed = False

            try:
                self._dispatch_notification(notification)
            except Exception as exc:
                failed = True
                logger.error("Error processing notification: %s", type(exc).__name__)
            finally:
                if notification.tracker is not None:
                    notification.tracker.release(failed=failed)

            if not self._should_stop():
                self._run_maintenance()

    def _dispatch_notification(self, notification: PushNotification) -> None:
        self.check_registrations()
        pushers = list(self.web_pushers.get(notification.user, ()))

        if not pushers:
            return

        claims = self.claim_headers
        payload_data = json.dumps(
            {
                "title": notification.title,
                "message": notification.message,
                "direct_url": notification.direct_url,
                "image": notification.image,
                "id": notification.payload.get("after", {}).get("id", ""),
                "type": notification.notification_type,
            }
        )

        # Healthy endpoints first so they never queue behind failing ones
        pushers.sort(key=lambda p: not self._breaker.is_healthy(_pusher_endpoint(p)))
        enqueued_at = time.monotonic()
        forced = False

        for pusher in pushers:
            endpoint = _pusher_endpoint(pusher)
            audience = _audience_key(endpoint)

            if not audience:
                logger.warning(
                    "Skipping notification subscription with an invalid endpoint "
                    "for %s",
                    notification.user,
                )
                continue

            base_headers = claims.get(audience)

            if base_headers is None and not forced:
                # A subscription registered after the last signing round
                forced = True
                self.check_registrations(force=True)
                claims = self.claim_headers
                base_headers = claims.get(audience)

            if base_headers is None:
                logger.warning(
                    "Missing VAPID claim for push host %s (%s), skipping",
                    _endpoint_host(endpoint),
                    _endpoint_short_id(endpoint),
                )
                continue

            headers = dict(base_headers)
            headers["urgency"] = "high"

            if notification.tracker is not None:
                notification.tracker.hold()

            self._get_or_create_lane(audience).enqueue(
                _DeliveryTask(
                    user=notification.user,
                    endpoint=endpoint,
                    pusher=pusher,
                    headers=headers,
                    data=payload_data,
                    ttl=notification.ttl,
                    enqueued_at=enqueued_at,
                    tracker=notification.tracker,
                )
            )

    def _new_lane(self, label: str) -> _HostLane:
        return _HostLane(
            label,
            self._breaker,
            self._mark_expired,
            max_workers=self._per_host_workers,
            queue_size=self._host_queue_size,
            send_timeout=self._send_timeout,
            realtime_max_age=self._realtime_max_age,
            max_ttl_age=self._max_ttl_age,
            stop_event=self._local_stop,
        )

    def _get_or_create_lane(self, audience: str) -> _HostLane:
        """Return the delivery lane for a push host, creating it on first use."""
        with self._lanes_lock:
            lane = self._lanes.get(audience)

            if lane is not None:
                return lane

            if len(self._lanes) < self._max_host_lanes:
                lane = self._new_lane(_endpoint_host(audience))
                self._lanes[audience] = lane
                return lane

            if not self._overflow_warned:
                self._overflow_warned = True
                logger.warning(
                    "More than %d push hosts in use, sharing one delivery lane "
                    "for the rest",
                    self._max_host_lanes,
                )

            if self._overflow_lane is None:
                self._overflow_lane = self._new_lane("overflow")

            return self._overflow_lane

    def _refresh_user_cameras(self) -> None:
        """Rebuild the user-to-cameras access cache from the database."""
        all_camera_names = set(self.config.cameras.keys())
        roles_dict = self.config.auth.roles
        updated: dict[str, set[str]] = {}
        for user in User.select(User.username, User.role).dicts().iterator():
            allowed = User.get_allowed_cameras(
                user["role"], roles_dict, all_camera_names
            )
            updated[user["username"]] = set(allowed)
            logger.debug(
                "User %s has access to cameras: %s",
                user["username"],
                ", ".join(allowed),
            )
        self.user_cameras = updated

    def _user_has_camera_access(self, username: str, camera: str) -> bool:
        """Check if a user has access to a specific camera based on cached roles."""
        allowed = self.user_cameras.get(username)
        if allowed is None:
            logger.debug(f"No camera access information found for user {username}")
            return False
        return camera in allowed

    def _within_cooldown(self, camera: str) -> bool:
        now = datetime.datetime.now().timestamp()
        if now - self.last_notification_time < self.config.notifications.cooldown:
            logger.debug(
                f"Skipping notification for {camera} - in global cooldown period"
            )
            return True
        if (
            now - self.last_camera_notification_time[camera]
            < self.config.cameras[camera].notifications.cooldown
        ):
            logger.debug(
                f"Skipping notification for {camera} - in camera-specific cooldown period"
            )
            return True
        return False

    def send_notification_test(self) -> None:
        if not self.config.notifications.email:
            return

        self.check_registrations()

        logger.debug("Sending test notification")

        for user in self.web_pushers:
            self.send_push_notification(
                user=user,
                payload={},
                title="Test Notification",
                message="This is a test notification from Frigate.",
                direct_url="/",
                notification_type="test",
            )

    def send_alert(self, payload: dict[str, Any]) -> None:
        if (
            not self.config.notifications.email
            or payload["after"]["severity"] != "alert"
        ):
            return

        camera: str = payload["after"]["camera"]
        camera_name: str = getattr(
            self.config.cameras[camera], "friendly_name", None
        ) or titlecase(camera.replace("_", " "))
        current_time = datetime.datetime.now().timestamp()

        if self._within_cooldown(camera):
            return

        self.check_registrations()

        state = payload["type"]

        # Don't notify if message is an update and important fields don't have an update
        if (
            state == "update"
            and payload["before"]["severity"] == payload["after"]["severity"]
            and len(payload["before"]["data"]["objects"])
            == len(payload["after"]["data"]["objects"])
            and len(payload["before"]["data"]["zones"])
            == len(payload["after"]["data"]["zones"])
        ):
            logger.debug(
                f"Skipping notification for {camera} - message is an update and important fields don't have an update"
            )
            return

        self.last_camera_notification_time[camera] = current_time
        self.last_notification_time = current_time

        reviewId = payload["after"]["id"]
        sorted_objects: set[str] = set()

        for obj in payload["after"]["data"]["objects"]:
            if "-verified" not in obj:
                sorted_objects.add(obj)

        sorted_objects.update(payload["after"]["data"]["sub_labels"])

        image = f"{payload['after']['thumb_path'].replace(BASE_DIR, '')}"
        ended = state == "end" or state == "genai"

        if state == "genai" and payload["after"]["data"]["metadata"]:
            base_title = payload["after"]["data"]["metadata"]["title"]
            threat_level = payload["after"]["data"]["metadata"].get(
                "potential_threat_level", 0
            )

            # Add prefix for threat levels 1 and 2
            if threat_level == 1:
                title = f"Needs Review: {base_title}"
            elif threat_level == 2:
                title = f"Security Concern: {base_title}"
            else:
                title = base_title

            if payload["after"]["data"]["metadata"].get("shortSummary"):
                message = payload["after"]["data"]["metadata"]["shortSummary"]
            else:
                message = f"Detected on {camera_name}"
        else:
            zone_names = payload["after"]["data"]["zones"]
            formatted_zone_names = []

            for zone_name in zone_names:
                if zone_name in self.config.cameras[camera].zones:
                    formatted_zone_names.append(
                        self.config.cameras[camera]
                        .zones[zone_name]
                        .get_formatted_name(zone_name)
                    )
                else:
                    formatted_zone_names.append(titlecase(zone_name.replace("_", " ")))

            title = f"{titlecase(', '.join(sorted_objects).replace('_', ' '))}{' was' if state == 'end' else ''} detected in {', '.join(formatted_zone_names)}"
            message = f"Detected on {camera_name}"

        if ended:
            logger.debug(
                f"Sending a notification with state {state} and message {message}"
            )

        # if event is ongoing open to live view otherwise open to recordings view
        direct_url = f"/review?id={reviewId}" if ended else f"/#{camera}"
        ttl = 3600 if ended else 0

        logger.debug(f"Sending push notification for {camera}, review ID {reviewId}")

        for user in self.web_pushers:
            if not self._user_has_camera_access(user, camera):
                logger.debug(
                    "Skipping notification for user %s - no access to camera %s",
                    user,
                    camera,
                )
                continue

            self.send_push_notification(
                user=user,
                payload=payload,
                title=title,
                message=message,
                direct_url=direct_url,
                image=image,
                ttl=ttl,
            )

    def send_trigger(self, payload: dict[str, Any]) -> None:
        if not self.config.notifications.email:
            return

        camera: str = payload["camera"]
        camera_name: str = getattr(
            self.config.cameras[camera], "friendly_name", None
        ) or titlecase(camera.replace("_", " "))
        current_time = datetime.datetime.now().timestamp()

        if self._within_cooldown(camera):
            return

        self.check_registrations()

        self.last_camera_notification_time[camera] = current_time
        self.last_notification_time = current_time

        trigger_type = payload["type"]
        event_id = payload["event_id"]
        name = payload["name"]
        score = payload["score"]

        title = f"{name.replace('_', ' ')} triggered on {camera_name}"
        message = f"{titlecase(trigger_type)} trigger fired for {camera_name} with score {score:.2f}"
        image = f"clips/triggers/{camera}/{event_id}.webp"

        direct_url = f"/explore?event_id={event_id}"
        ttl = 0

        logger.debug(
            f"Sending push notification for {camera_name}, trigger name {name}"
        )

        for user in self.web_pushers:
            if not self._user_has_camera_access(user, camera):
                logger.debug(
                    "Skipping notification for user %s - no access to camera %s",
                    user,
                    camera,
                )
                continue

            self.send_push_notification(
                user=user,
                payload=payload,
                title=title,
                message=message,
                direct_url=direct_url,
                image=image,
                ttl=ttl,
            )

    def send_camera_monitoring(self, payload: dict[str, Any]) -> None:
        camera: str = payload["camera"]
        camera_name: str = getattr(
            self.config.cameras[camera], "friendly_name", None
        ) or titlecase(camera.replace("_", " "))

        self.check_registrations()

        text: str = payload.get("message") or payload.get("reasoning", "")
        title = f"{camera_name}: Monitoring Alert"
        message = (text[:197] + "...") if len(text) > 200 else text

        logger.debug(f"Sending camera monitoring push notification for {camera_name}")

        for user in self.web_pushers:
            if not self._user_has_camera_access(user, camera):
                logger.debug(
                    "Skipping notification for user %s - no access to camera %s",
                    user,
                    camera,
                )
                continue

            self.send_push_notification(
                user=user,
                payload=payload,
                title=title,
                message=message,
            )

    def _format_recording_outage(
        self, state: str, cameras: list[dict[str, Any]]
    ) -> tuple[str, str]:
        """Return the title and message for the cameras a user may see."""
        labels: list[str] = []

        for entry in cameras[:RECORDING_OUTAGE_MAX_LISTED_CAMERAS]:
            camera: str = entry["camera"]
            name: str = getattr(
                self.config.cameras[camera], "friendly_name", None
            ) or titlecase(camera.replace("_", " "))

            if len(name) > RECORDING_OUTAGE_MAX_NAME_LENGTH:
                name = f"{name[: RECORDING_OUTAGE_MAX_NAME_LENGTH - 3]}..."

            if len(cameras) == 1:
                subject = name

            if state == "recovery":
                hours, minutes = divmod(int(entry["duration"]) // 60, 60)
                detail = f"after {hours}h {minutes}m" if hours else f"after {minutes}m"
            else:
                since = datetime.datetime.fromtimestamp(entry["start_time"])
                detail = f"since {since.strftime('%b %d %H:%M')}"

            labels.append(f"{name} ({detail})")

        if len(cameras) > 1:
            subject = f"{len(cameras)} Cameras"

        listed = ", ".join(labels)

        if len(cameras) > len(labels):
            listed += f" and {len(cameras) - len(labels)} more"

        if state == "recovery":
            return f"Recording Restored: {subject}", f"Recording again on {listed}"

        title = (
            "Recording Outage Continues" if state == "reminder" else "Recording Outage"
        )
        return f"{title}: {subject}", f"No new recordings from {listed}"

    def _publish_recording_outage(self, payload: dict[str, Any]) -> None:
        """Send an outage message, and keep it until an endpoint accepts it.

        Failures are handled here since the dispatcher only logs errors. The
        message replaces what is still undelivered about the same cameras.
        """
        try:
            self._apply_config_updates()
        except Exception:
            logger.exception("Failed to apply config updates for notifications")

        message = _OutageMessage(payload["type"], payload["cameras"])
        updated = {entry["camera"] for entry in message.cameras}

        with self._outage_lock:
            for pending in self._outage_messages:
                pending.cameras = [
                    entry for entry in pending.cameras if entry["camera"] not in updated
                ]

            self._outage_messages = [m for m in self._outage_messages if m.cameras]
            self._outage_messages.append(message)

        self._attempt_recording_outage(message)

    def _retry_recording_outages(self) -> None:
        """Send the outage messages again whose pause has elapsed."""
        now = time.monotonic()
        due: list[_OutageMessage] = []

        with self._outage_lock:
            for message in self._outage_messages:
                if message.retry_at is not None and message.retry_at <= now:
                    message.retry_at = None
                    due.append(message)

        for message in due:
            self._attempt_recording_outage(message)

    def _attempt_recording_outage(self, message: _OutageMessage) -> None:
        """Queue a message for delivery without waiting for the outcome."""
        tracker = _DeliveryTracker(
            lambda accepted, failed: self._finish_outage_attempt(
                message, accepted, failed
            )
        )
        failed = False

        with self._outage_lock:
            payload = {
                "type": message.state,
                "id": message.id,
                "cameras": message.cameras,
            }

        try:
            self.send_recording_outage(payload, tracker)
        except Exception as exc:
            failed = True
            logger.error(
                "Error sending recording outage notification: %s", type(exc).__name__
            )
        finally:
            tracker.release(failed=failed)

    def _finish_outage_attempt(
        self, message: _OutageMessage, accepted: bool, failed: bool
    ) -> None:
        """Forget a message, or schedule another attempt if nobody got it."""
        with self._outage_lock:
            if message not in self._outage_messages:
                return

            # Without a failure there was nobody to send it to
            if accepted or not failed:
                self._outage_messages.remove(message)
                delay = None
            else:
                step = min(message.attempts, len(self._outage_retry_backoff) - 1)
                delay = self._outage_retry_backoff[step]
                message.attempts += 1
                message.retry_at = time.monotonic() + delay

        if delay is not None:
            logger.log(
                logging.WARNING if message.attempts == 1 else logging.DEBUG,
                "No push service accepted the recording %s notification, "
                "trying again in %.0f s",
                message.state,
                delay,
            )
        elif accepted and message.attempts:
            logger.info(
                "Delivered the recording %s notification after %d failed attempts",
                message.state,
                message.attempts,
            )

    def send_recording_outage(
        self, payload: dict[str, Any], tracker: _DeliveryTracker | None = None
    ) -> None:
        """Notify users about recording outages of the cameras they may see.

        Neither the cooldowns nor suspended notifications hold these back, as
        they are rare and mean that footage is being lost.

        Args:
            payload: Message type and id, and the affected cameras
            tracker: Learns whether any push service accepted the message
        """
        if not self.config.notifications.email:
            return

        cameras = [
            entry
            for entry in payload["cameras"]
            if entry["camera"] in self.config.cameras
            and self.config.cameras[entry["camera"]].notifications.enabled
            # can change before a retry
            and self.config.cameras[entry["camera"]].watch_recording_outages
        ]

        if not cameras:
            return

        self.check_registrations()

        for user in self.web_pushers:
            visible = [
                entry
                for entry in cameras
                if self._user_has_camera_access(user, entry["camera"])
            ]

            if not visible:
                logger.debug(
                    "Skipping notification for user %s - no access to any camera "
                    "with a recording outage",
                    user,
                )
                continue

            title, message = self._format_recording_outage(payload["type"], visible)
            self.send_push_notification(
                user=user,
                payload={"after": {"id": payload["id"]}},
                title=title,
                message=message,
                direct_url=f"/#{visible[0]['camera']}" if len(visible) == 1 else "/",
                # Third-party push relays reject types that upstream does not
                # have, and treat an alert as the review item with its id. A
                # test notification is shown as it is
                notification_type="test",
                ttl=RECORDING_OUTAGE_TTL_SECONDS,
                tracker=tracker,
            )

    def stop(self) -> None:
        logger.info("Closing notification queue")
        local_stop = getattr(self, "_local_stop", None)

        if local_stop is not None:
            local_stop.set()

        self.notification_queue.put(None)
        deadline = time.monotonic() + getattr(
            self, "_stop_timeout", DEFAULT_STOP_TIMEOUT_SECONDS
        )
        thread = getattr(self, "notification_thread", None)

        if thread is not None and thread.is_alive():
            thread.join(timeout=max(0.0, deadline - time.monotonic()))

        lanes_lock = getattr(self, "_lanes_lock", None)

        if lanes_lock is None:
            return

        with lanes_lock:
            lanes = list(self._lanes.values())

            if self._overflow_lane is not None:
                lanes.append(self._overflow_lane)

        # Wake every lane first so they all wind down in parallel, then share a
        # single deadline across the joins
        for lane in lanes:
            lane.signal_stop()

        for lane in lanes:
            lane.join(deadline)
