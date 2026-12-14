"""Async notification rule matcher, mute tracker, retry executor, and DB store."""

import asyncio
import datetime
import logging
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import aiohttp
from peewee import DatabaseError, InterfaceError
from playhouse.pool import PooledDatabase

from frigate.config import FrigateConfig
from frigate.models import FvNotifyChannel, FvNotifyDelivery, FvNotifyRule
from frigate.util.secrets import SecretKeyError, decrypt_secrets

from .senders import NotificationMessage, SendResult, send_channel_notification
from .ssrf import (
    DEFAULT_CONNECT_TIMEOUT,
    DEFAULT_TOTAL_TIMEOUT,
    get_blocked_ports,
)

logger = logging.getLogger(__name__)

DEFAULT_MAX_RETRIES = 2
DEFAULT_BACKOFF_BASE_SECONDS = 0.5
DEFAULT_BACKOFF_MAX_SECONDS = 4.0
DEFAULT_PER_CHANNEL_CONCURRENCY = 4
DEFAULT_REVIEW_DEDUPE_TTL_SECONDS = 3600.0
DEFAULT_REVIEW_DEDUPE_MAX_ENTRIES = 4096


def _model_database(model: Any) -> Any:
    meta = getattr(model, "_meta", None)
    return getattr(meta, "database", None)


def _release_pooled_db_connection(db: Any) -> None:
    """Return a worker thread's PostgreSQL pooled connection if one is held."""
    if not isinstance(db, PooledDatabase):
        return
    pooled_db: Any = db
    try:
        if not pooled_db.is_closed() and not pooled_db.in_transaction():
            pooled_db.close()
    except (DatabaseError, InterfaceError):
        logger.debug("Ignoring error while releasing notification DB connection")


def parse_hhmm(value: str, *, default: int = 0) -> int:
    """Parse an HH:MM string (allowing 24:00) into minutes since midnight."""
    if not isinstance(value, str) or ":" not in value:
        return default
    parts = value.split(":", 1)
    try:
        hours = int(parts[0])
        minutes = int(parts[1])
    except ValueError:
        return default
    if hours == 24 and minutes == 0:
        return 1440
    if 0 <= hours < 24 and 0 <= minutes < 60:
        return hours * 60 + minutes
    return default


def resolve_timezone(tz_name: str | None) -> datetime.tzinfo:
    """Resolve configured IANA timezone or fall back to server local timezone."""
    if tz_name:
        try:
            return ZoneInfo(tz_name)
        except (ZoneInfoNotFoundError, ValueError):
            logger.debug("Invalid configured ui.timezone %r, using local time", tz_name)

    local_tz = datetime.datetime.now().astimezone().tzinfo
    return local_tz if local_tz is not None else datetime.UTC


def local_datetime(ts: float, tz_name: str | None = None) -> datetime.datetime:
    """Convert a UTC epoch timestamp to the configured local timezone."""
    return datetime.datetime.fromtimestamp(ts, tz=resolve_timezone(tz_name))


def in_schedule_window(
    local_dt: datetime.datetime,
    days: frozenset[int],
    start_min: int,
    end_min: int,
) -> bool:
    """Evaluate active weekday and time-of-day window including overnight spans.

    Day numbering follows Sunday=0 .. Saturday=6 (matching UI Date.getDay()).
    """
    if not days:
        return False

    now_min = local_dt.hour * 60 + local_dt.minute
    today_dow = (local_dt.weekday() + 1) % 7
    yesterday_dow = (today_dow - 1) % 7

    if start_min < end_min:
        return today_dow in days and start_min <= now_min < end_min

    if start_min > end_min:
        return (today_dow in days and now_min >= start_min) or (
            yesterday_dow in days and now_min < end_min
        )

    return False


def in_quiet_window(
    local_dt: datetime.datetime,
    quiet_enabled: bool,
    quiet_from_min: int,
    quiet_to_min: int,
) -> bool:
    """Return True if local_dt falls inside an active quiet hours window."""
    if not quiet_enabled:
        return False

    now_min = local_dt.hour * 60 + local_dt.minute

    if quiet_from_min < quiet_to_min:
        return quiet_from_min <= now_min < quiet_to_min

    if quiet_from_min > quiet_to_min:
        return now_min >= quiet_from_min or now_min < quiet_to_min

    return False


@dataclass(frozen=True, slots=True)
class ChannelSnapshot:
    """In-memory snapshot of a notification channel with decrypted secrets."""

    id: str
    name: str
    channel_type: str
    enabled: bool
    config: dict[str, Any]
    secrets: dict[str, str]
    secrets_error: str | None = None


@dataclass(frozen=True, slots=True)
class RuleSnapshot:
    """In-memory snapshot of a notification rule."""

    id: str
    name: str
    enabled: bool
    cameras: frozenset[str]
    zones: frozenset[str]
    labels: frozenset[str]
    severity: str
    days: frozenset[int]
    time_from_min: int
    time_to_min: int
    quiet_enabled: bool
    quiet_from_min: int
    quiet_to_min: int
    profiles: frozenset[str]
    channel_ids: tuple[str, ...]
    cooldown_seconds: int
    media_mode: str


def rule_matches_event(
    rule: RuleSnapshot,
    message: NotificationMessage,
    *,
    local_dt: datetime.datetime,
    active_profile: str | None,
) -> bool:
    """Evaluate all non-cooldown predicates for a rule against an event."""
    if not rule.enabled:
        return False

    if not rule.channel_ids:
        return False

    if rule.cameras and (not message.camera or message.camera not in rule.cameras):
        return False

    if rule.zones and not (set(message.zones) & rule.zones):
        return False

    if rule.labels and not (set(message.labels) & rule.labels):
        return False

    if rule.severity != "all" and message.severity != rule.severity:
        return False

    if rule.profiles and (not active_profile or active_profile not in rule.profiles):
        return False

    if not in_schedule_window(
        local_dt, rule.days, rule.time_from_min, rule.time_to_min
    ):
        return False

    if in_quiet_window(
        local_dt, rule.quiet_enabled, rule.quiet_from_min, rule.quiet_to_min
    ):
        return False

    return True


class MuteTracker:
    """Thread-safe in-memory tracker for global and per-camera quick mutes."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._global_muted_until: float | None = None
        self._camera_mutes: dict[str, float] = {}

    def _prune_locked(self, now: float) -> None:
        if self._global_muted_until is not None and now >= self._global_muted_until:
            self._global_muted_until = None
        expired = [cam for cam, until in self._camera_mutes.items() if now >= until]
        for cam in expired:
            del self._camera_mutes[cam]

    def mute(
        self,
        camera: str | None = None,
        duration_minutes: int = 60,
        *,
        now: float | None = None,
    ) -> float:
        """Mute all notifications or a single camera for ``duration_minutes``."""
        ts = time.time() if now is None else now
        until = ts + float(duration_minutes) * 60.0

        with self._lock:
            self._prune_locked(ts)
            if camera is None:
                self._global_muted_until = until
            else:
                self._camera_mutes[camera] = until

        return until

    def unmute(self, camera: str | None = None, *, now: float | None = None) -> int:
        """Clear a single camera mute or all active mutes (when camera is None)."""
        ts = time.time() if now is None else now

        with self._lock:
            self._prune_locked(ts)
            if camera is None:
                cleared = (1 if self._global_muted_until is not None else 0) + len(
                    self._camera_mutes
                )
                self._global_muted_until = None
                self._camera_mutes.clear()
                return cleared

            removed = self._camera_mutes.pop(camera, None)
            return 1 if removed is not None else 0

    def is_muted(self, camera: str | None = None, *, now: float | None = None) -> bool:
        """Return True if global mute or the given camera's mute is active."""
        ts = time.time() if now is None else now

        with self._lock:
            self._prune_locked(ts)
            if self._global_muted_until is not None and ts < self._global_muted_until:
                return True
            if camera is not None:
                until = self._camera_mutes.get(camera)
                if until is not None and ts < until:
                    return True
            return False

    def snapshot(self, *, now: float | None = None) -> dict[str, Any]:
        """Return a deterministic JSON-serializable snapshot of active mutes."""
        ts = time.time() if now is None else now

        with self._lock:
            self._prune_locked(ts)
            cameras = {
                cam: self._camera_mutes[cam] for cam in sorted(self._camera_mutes)
            }
            mutes: list[dict[str, Any]] = []
            if self._global_muted_until is not None:
                mutes.append({"camera": None, "muted_until": self._global_muted_until})
            for cam, until in cameras.items():
                mutes.append({"camera": cam, "muted_until": until})

            return {
                "muted_all": self._global_muted_until is not None,
                "global_muted_until": self._global_muted_until,
                "cameras": cameras,
                "mutes": mutes,
            }


def _load_snapshot_sync() -> tuple[dict[str, ChannelSnapshot], list[RuleSnapshot]]:
    db = _model_database(FvNotifyChannel)
    try:
        channels: dict[str, ChannelSnapshot] = {}
        for row in FvNotifyChannel.select().order_by(
            FvNotifyChannel.created_at.asc(), FvNotifyChannel.id.asc()
        ):
            cfg = dict(row.config) if isinstance(row.config, dict) else {}
            secrets: dict[str, str] = {}
            secrets_error: str | None = None
            try:
                secrets = decrypt_secrets(row.secrets_encrypted)
            except SecretKeyError:
                logger.warning(
                    "Unable to decrypt secrets for notification channel %s", row.id
                )
                secrets_error = "Stored channel secrets could not be decrypted"

            channels[row.id] = ChannelSnapshot(
                id=row.id,
                name=row.name,
                channel_type=row.channel_type,
                enabled=bool(row.enabled),
                config=cfg,
                secrets=secrets,
                secrets_error=secrets_error,
            )

        rules: list[RuleSnapshot] = []
        for row in FvNotifyRule.select().order_by(
            FvNotifyRule.created_at.asc(), FvNotifyRule.id.asc()
        ):
            raw_days = row.days if isinstance(row.days, list) else []
            days = frozenset(
                int(d)
                for d in raw_days
                if isinstance(d, int) and not isinstance(d, bool) and 0 <= d <= 6
            )
            rules.append(
                RuleSnapshot(
                    id=row.id,
                    name=row.name,
                    enabled=bool(row.enabled),
                    cameras=frozenset(
                        str(c) for c in (row.cameras or []) if isinstance(c, str)
                    ),
                    zones=frozenset(
                        str(z) for z in (row.zones or []) if isinstance(z, str)
                    ),
                    labels=frozenset(
                        str(lbl) for lbl in (row.labels or []) if isinstance(lbl, str)
                    ),
                    severity=str(row.severity or "alert"),
                    days=days,
                    time_from_min=parse_hhmm(row.time_from, default=0),
                    time_to_min=parse_hhmm(row.time_to, default=1440),
                    quiet_enabled=bool(row.quiet_enabled),
                    quiet_from_min=parse_hhmm(row.quiet_from, default=23 * 60),
                    quiet_to_min=parse_hhmm(row.quiet_to, default=6 * 60 + 30),
                    profiles=frozenset(
                        str(p) for p in (row.profiles or []) if isinstance(p, str)
                    ),
                    channel_ids=tuple(
                        str(cid)
                        for cid in (row.channel_ids or [])
                        if isinstance(cid, str)
                    ),
                    cooldown_seconds=max(0, int(row.cooldown_seconds or 0)),
                    media_mode=(
                        "snapshot"
                        if str(row.media_mode or "snapshot") == "clip"
                        else str(row.media_mode or "snapshot")
                    ),
                )
            )

        return channels, rules
    finally:
        _release_pooled_db_connection(db)


def persist_delivery_sync(
    *,
    channel_id: str,
    channel_name: str,
    rule_id: str | None,
    rule_name: str,
    event_id: str | None,
    camera: str | None,
    summary: str,
    result: SendResult,
    is_test: bool,
    created_at: float | None = None,
) -> str:
    """Persist a notification delivery outcome to FvNotifyDelivery."""
    db = _model_database(FvNotifyDelivery)
    delivery_id = str(uuid.uuid4())
    ts = time.time() if created_at is None else created_at
    try:
        FvNotifyDelivery.create(
            id=delivery_id,
            channel_id=channel_id,
            channel_name=channel_name[:100],
            rule_id=rule_id,
            rule_name=rule_name[:100],
            event_id=event_id[:64] if event_id else None,
            camera=camera[:64] if camera else None,
            summary=summary,
            status=result.status,
            http_status=result.http_status,
            duration_ms=result.duration_ms,
            error_message=result.error_message,
            is_test=is_test,
            created_at=ts,
        )
        return delivery_id
    finally:
        _release_pooled_db_connection(db)


class NotificationEngine:
    """Evaluates rules, enforces cooldown/mute, retries sends, and logs deliveries."""

    def __init__(
        self,
        config: FrigateConfig | Any,
        *,
        mute_tracker: MuteTracker | None = None,
        web_push_client: Any | None = None,
        max_retries: int = DEFAULT_MAX_RETRIES,
        backoff_base_seconds: float = DEFAULT_BACKOFF_BASE_SECONDS,
        backoff_max_seconds: float = DEFAULT_BACKOFF_MAX_SECONDS,
        per_channel_concurrency: int = DEFAULT_PER_CHANNEL_CONCURRENCY,
        connect_timeout: float = DEFAULT_CONNECT_TIMEOUT,
        total_timeout: float = DEFAULT_TOTAL_TIMEOUT,
        review_dedupe_ttl_seconds: float = DEFAULT_REVIEW_DEDUPE_TTL_SECONDS,
        review_dedupe_max_entries: int = DEFAULT_REVIEW_DEDUPE_MAX_ENTRIES,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._state_lock = threading.Lock()
        self._config = config
        self._blocked_ports = get_blocked_ports(config)
        self.mute_tracker = mute_tracker if mute_tracker is not None else MuteTracker()
        self.web_push_client = web_push_client
        self.max_retries = max(0, max_retries)
        self.backoff_base_seconds = max(0.0, backoff_base_seconds)
        self.backoff_max_seconds = max(0.0, backoff_max_seconds)
        self.per_channel_concurrency = max(1, per_channel_concurrency)
        self.connect_timeout = connect_timeout
        self.total_timeout = total_timeout
        self._review_dedupe_ttl_seconds = max(0.0, review_dedupe_ttl_seconds)
        self._review_dedupe_max_entries = max(1, review_dedupe_max_entries)
        self._clock = clock

        self._channels: dict[str, ChannelSnapshot] = {}
        self._rules: list[RuleSnapshot] = []
        self._cooldowns: dict[tuple[str, str], float] = {}
        self._review_dedupe: dict[tuple[str, str], tuple[bool, bool, float]] = {}
        self._semaphores: dict[str, asyncio.Semaphore] = {}

    @property
    def config(self) -> Any:
        with self._state_lock:
            return self._config

    @property
    def blocked_ports(self) -> frozenset[int]:
        with self._state_lock:
            return self._blocked_ports

    def update_config(self, config: Any) -> None:
        """Swap the live FrigateConfig reference after config hot reload."""
        with self._state_lock:
            self._config = config
            self._blocked_ports = get_blocked_ports(config)

    def _get_semaphore(self, channel_id: str) -> asyncio.Semaphore:
        sem = self._semaphores.get(channel_id)
        if sem is None:
            sem = asyncio.Semaphore(self.per_channel_concurrency)
            self._semaphores[channel_id] = sem
        return sem

    def _prune_review_dedupe_locked(self, now: float) -> None:
        if self._review_dedupe_ttl_seconds > 0.0:
            expired = [
                key
                for key, (_base, _genai, ts) in self._review_dedupe.items()
                if (now - ts) >= self._review_dedupe_ttl_seconds
            ]
            for key in expired:
                del self._review_dedupe[key]
        else:
            self._review_dedupe.clear()

        while len(self._review_dedupe) > self._review_dedupe_max_entries:
            oldest_key = next(iter(self._review_dedupe))
            del self._review_dedupe[oldest_key]

    def set_snapshot(
        self, channels: dict[str, ChannelSnapshot], rules: list[RuleSnapshot]
    ) -> None:
        """Replace in-memory channel and rule snapshots atomically."""
        active_rule_ids = {rule.id for rule in rules}
        now = self._clock()
        with self._state_lock:
            self._channels = dict(channels)
            self._rules = list(rules)
            stale_keys = [
                key for key in self._cooldowns if key[0] not in active_rule_ids
            ]
            for key in stale_keys:
                del self._cooldowns[key]
            stale_dedupe = [
                key for key in self._review_dedupe if key[0] not in active_rule_ids
            ]
            for key in stale_dedupe:
                del self._review_dedupe[key]
            self._prune_review_dedupe_locked(now)

    async def reload_from_db(self) -> None:
        """Reload channels and rules from the database off the event loop."""
        channels, rules = await asyncio.to_thread(_load_snapshot_sync)
        self.set_snapshot(channels, rules)
        logger.debug(
            "Reloaded notification engine state: %d channels, %d rules",
            len(channels),
            len(rules),
        )

    async def deliver_channel(
        self,
        session: aiohttp.ClientSession,
        channel: ChannelSnapshot,
        message: NotificationMessage,
        *,
        rule: RuleSnapshot | None = None,
        retry: bool = True,
        persist: bool = True,
    ) -> tuple[SendResult, str | None]:
        """Deliver to one channel with per-channel concurrency cap and optional retry."""
        if channel.secrets_error is not None:
            result = SendResult(
                success=False,
                status="failed",
                error_message=channel.secrets_error,
                retryable=False,
            )
            delivery_id: str | None = None
            if persist:
                delivery_id = await self._persist_attempt(
                    channel, message, result, rule
                )
            return result, delivery_id

        effective_media_mode = (
            rule.media_mode if rule is not None else message.media_mode
        )
        effective_image_path = (
            "" if effective_media_mode == "none" else message.image_path
        )
        effective_message = message
        if (
            effective_media_mode != message.media_mode
            or effective_image_path != message.image_path
        ):
            effective_message = NotificationMessage(
                title=message.title,
                summary=message.summary,
                camera=message.camera,
                camera_name=message.camera_name,
                event_id=message.event_id,
                review_id=message.review_id,
                severity=message.severity,
                source_type=message.source_type,
                review_stage=message.review_stage,
                labels=message.labels,
                zones=message.zones,
                timestamp=message.timestamp,
                direct_url=message.direct_url,
                image_path=effective_image_path,
                media_mode=effective_media_mode,
                is_test=message.is_test,
                raw_payload=message.raw_payload,
            )

        max_attempts = 1 + (self.max_retries if retry else 0)
        sem = self._get_semaphore(channel.id)
        start_ns = time.monotonic_ns()
        final_result = SendResult(
            success=False,
            status="failed",
            error_message="Delivery failed",
            retryable=False,
        )

        async with sem:
            blocked_ports = self.blocked_ports
            for attempt in range(max_attempts):
                final_result = await send_channel_notification(
                    session=session,
                    channel_type=channel.channel_type,
                    config=channel.config,
                    secrets=channel.secrets,
                    message=effective_message,
                    blocked_ports=blocked_ports,
                    web_push_client=self.web_push_client,
                    smtp_timeout=self.total_timeout,
                )
                if (
                    final_result.success
                    or not final_result.retryable
                    or attempt + 1 >= max_attempts
                ):
                    break

                delay = min(
                    self.backoff_base_seconds * (2**attempt),
                    self.backoff_max_seconds,
                )
                if delay > 0:
                    await asyncio.sleep(delay)

        total_duration_ms = max(
            final_result.duration_ms,
            int((time.monotonic_ns() - start_ns) / 1_000_000),
        )
        recorded_result = SendResult(
            success=final_result.success,
            status=final_result.status,
            http_status=final_result.http_status,
            duration_ms=total_duration_ms,
            error_message=final_result.error_message,
            retryable=final_result.retryable,
        )

        delivery_id = None
        if persist:
            delivery_id = await self._persist_attempt(
                channel, effective_message, recorded_result, rule
            )

        return recorded_result, delivery_id

    async def _persist_attempt(
        self,
        channel: ChannelSnapshot,
        message: NotificationMessage,
        result: SendResult,
        rule: RuleSnapshot | None,
    ) -> str | None:
        try:
            return await asyncio.to_thread(
                persist_delivery_sync,
                channel_id=channel.id,
                channel_name=channel.name,
                rule_id=rule.id if rule is not None else None,
                rule_name=rule.name if rule is not None else "",
                event_id=message.event_id,
                camera=message.camera,
                summary=message.summary,
                result=result,
                is_test=message.is_test,
                created_at=self._clock(),
            )
        except Exception:
            logger.exception(
                "Failed to persist notification delivery for channel %s", channel.id
            )
            return None

    async def process_message(
        self,
        session: aiohttp.ClientSession,
        message: NotificationMessage,
    ) -> list[tuple[str, str, SendResult]]:
        """Evaluate rules for one event and fan out deliveries concurrently."""
        now = self._clock()
        if self.mute_tracker.is_muted(message.camera, now=now):
            logger.debug(
                "Notifications muted for camera %s, skipping dispatch",
                message.camera,
            )
            return []

        with self._state_lock:
            config = self._config
            channels = self._channels
            rules = self._rules

        if not rules or not channels:
            return []

        ui_cfg = getattr(config, "ui", None)
        tz_name = getattr(ui_cfg, "timezone", None)
        active_profile = getattr(config, "active_profile", None)
        local_dt = local_datetime(now, tz_name if isinstance(tz_name, str) else None)

        dispatches: list[tuple[RuleSnapshot, ChannelSnapshot]] = []
        camera_key = message.camera or ""
        is_review = message.source_type == "review" and bool(message.review_id)
        is_genai = message.review_stage == "genai"

        for rule in rules:
            if not rule_matches_event(
                rule,
                message,
                local_dt=local_dt,
                active_profile=active_profile
                if isinstance(active_profile, str)
                else None,
            ):
                continue

            targets = [
                channels[cid]
                for cid in rule.channel_ids
                if cid in channels and channels[cid].enabled
            ]
            if not targets:
                continue

            with self._state_lock:
                sent_base = False
                sent_genai = False
                dedupe_key: tuple[str, str] | None = None
                if is_review and message.review_id is not None:
                    dedupe_key = (rule.id, message.review_id)
                    existing = self._review_dedupe.get(dedupe_key)
                    if existing is not None:
                        prev_base, prev_genai, recorded_at = existing
                        if (
                            self._review_dedupe_ttl_seconds > 0.0
                            and (now - recorded_at) < self._review_dedupe_ttl_seconds
                        ):
                            sent_base = prev_base
                            sent_genai = prev_genai
                        else:
                            del self._review_dedupe[dedupe_key]

                    if is_genai:
                        if sent_genai:
                            continue
                    elif sent_base:
                        continue

                allow_genai_followup = is_genai and sent_base
                if rule.cooldown_seconds > 0 and not allow_genai_followup:
                    last_sent = self._cooldowns.get((rule.id, camera_key))
                    if (
                        last_sent is not None
                        and (now - last_sent) < rule.cooldown_seconds
                    ):
                        continue

                if not allow_genai_followup:
                    self._cooldowns[(rule.id, camera_key)] = now

                if dedupe_key is not None:
                    new_base = True
                    new_genai = sent_genai or is_genai
                    self._review_dedupe.pop(dedupe_key, None)
                    self._review_dedupe[dedupe_key] = (new_base, new_genai, now)
                    self._prune_review_dedupe_locked(now)

            for channel in targets:
                dispatches.append((rule, channel))

        if not dispatches:
            return []

        coros = [
            self.deliver_channel(
                session,
                channel,
                message,
                rule=rule,
                retry=True,
                persist=True,
            )
            for rule, channel in dispatches
        ]
        outcomes = await asyncio.gather(*coros, return_exceptions=True)

        results: list[tuple[str, str, SendResult]] = []
        for (rule, channel), outcome in zip(dispatches, outcomes, strict=True):
            if isinstance(outcome, BaseException):
                logger.error(
                    "Unexpected notification dispatch error for rule %s channel %s: %s",
                    rule.id,
                    channel.id,
                    type(outcome).__name__,
                )
                continue
            send_result, _delivery_id = outcome
            results.append((rule.id, channel.id, send_result))

        return results
