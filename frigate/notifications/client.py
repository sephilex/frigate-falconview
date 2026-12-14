"""FalconView notification communicator with bounded queue and async worker."""

import asyncio
import json
import logging
import threading
import time
from collections import deque
from collections.abc import Callable, Mapping
from multiprocessing.synchronize import Event as MpEvent
from typing import Any

import aiohttp
import zmq
from peewee import DatabaseError, InterfaceError
from titlecase import titlecase

from frigate.comms.base_communicator import Communicator
from frigate.comms.config_updater import ConfigSubscriber
from frigate.config import FrigateConfig
from frigate.const import BASE_DIR, REPLAY_CAMERA_PREFIX

from .engine import (
    DEFAULT_BACKOFF_BASE_SECONDS,
    DEFAULT_BACKOFF_MAX_SECONDS,
    DEFAULT_MAX_RETRIES,
    DEFAULT_PER_CHANNEL_CONCURRENCY,
    MuteTracker,
    NotificationEngine,
)
from .senders import NotificationMessage
from .ssrf import (
    DEFAULT_CONNECT_TIMEOUT,
    DEFAULT_TOTAL_TIMEOUT,
    create_ssrf_session,
    get_blocked_ports,
)

logger = logging.getLogger(__name__)

_HANDLED_TOPICS = frozenset({"reviews", "triggers", "camera_monitoring"})
DEFAULT_MAX_QUEUE_SIZE = 256
DEFAULT_CONFIG_POLL_INTERVAL = 0.5
DEFAULT_MAX_IN_FLIGHT_TASKS = 64
DEFAULT_WARNING_LOG_INTERVAL_SECONDS = 60.0
DEFAULT_STARTUP_RELOAD_BACKOFF_BASE = 0.25
DEFAULT_STARTUP_RELOAD_BACKOFF_MAX = 5.0


def _decode_payload(payload: Any) -> dict[str, Any] | None:
    if isinstance(payload, dict):
        return payload
    if isinstance(payload, bytes):
        try:
            parsed = json.loads(payload.decode("utf-8", errors="replace"))
        except ValueError:
            return None
        return parsed if isinstance(parsed, dict) else None
    if isinstance(payload, str):
        try:
            parsed = json.loads(payload)
        except ValueError:
            return None
        return parsed if isinstance(parsed, dict) else None
    return None


def _camera_friendly_name(config: Any, camera: str) -> str:
    cameras = getattr(config, "cameras", None)
    if isinstance(cameras, Mapping) and camera in cameras:
        friendly = getattr(cameras[camera], "friendly_name", None)
        if isinstance(friendly, str) and friendly.strip():
            return friendly.strip()
    return str(titlecase(camera.replace("_", " ")))


def _build_review_message(
    decoded: dict[str, Any],
    config: Any,
    *,
    now: float,
) -> NotificationMessage | None:
    after = decoded.get("after")
    if not isinstance(after, dict):
        return None
    camera = after.get("camera")
    if (
        not isinstance(camera, str)
        or not camera
        or camera.startswith(REPLAY_CAMERA_PREFIX)
    ):
        return None

    severity = str(after.get("severity") or "alert")
    event_type = str(decoded.get("type") or "new")
    raw_data = after.get("data")
    data: dict[str, Any] = raw_data if isinstance(raw_data, dict) else {}

    raw_objects_val = data.get("objects")
    raw_objects: list[Any] = (
        raw_objects_val if isinstance(raw_objects_val, list) else []
    )
    raw_sub_val = data.get("sub_labels")
    sub_labels: list[Any] = raw_sub_val if isinstance(raw_sub_val, list) else []
    raw_audio_val = data.get("audio")
    audio_labels: list[Any] = raw_audio_val if isinstance(raw_audio_val, list) else []
    raw_zones_val = data.get("zones")
    raw_zones: list[Any] = raw_zones_val if isinstance(raw_zones_val, list) else []

    before = decoded.get("before")
    if event_type == "update" and isinstance(before, dict):
        raw_before_data = before.get("data")
        before_data: dict[str, Any] = (
            raw_before_data if isinstance(raw_before_data, dict) else {}
        )
        before_objects = before_data.get("objects")
        before_zones = before_data.get("zones")
        before_sub_labels = before_data.get("sub_labels")
        before_audio = before_data.get("audio")
        if (
            before.get("severity") == after.get("severity")
            and len(before_objects if isinstance(before_objects, list) else ())
            == len(raw_objects)
            and len(before_zones if isinstance(before_zones, list) else ())
            == len(raw_zones)
            and len(before_sub_labels if isinstance(before_sub_labels, list) else ())
            == len(sub_labels)
            and len(before_audio if isinstance(before_audio, list) else ())
            == len(audio_labels)
        ):
            return None

    zones = tuple(str(z) for z in raw_zones if isinstance(z, str) and z)

    match_labels: list[str] = []
    display_labels: list[str] = []
    for obj in raw_objects:
        if not isinstance(obj, str) or not obj:
            continue
        match_labels.append(obj)
        if obj.endswith("-verified"):
            base_label = obj[: -len("-verified")]
            if base_label:
                match_labels.append(base_label)
        else:
            display_labels.append(obj)

    for sub in sub_labels:
        if isinstance(sub, str) and sub:
            match_labels.append(sub)
            display_labels.append(sub)

    for aud in audio_labels:
        if isinstance(aud, str) and aud:
            match_labels.append(aud)
            display_labels.append(aud)

    review_id = str(after.get("id") or "") or None
    raw_detections_val = data.get("detections")
    detections: list[Any] = (
        raw_detections_val if isinstance(raw_detections_val, list) else []
    )
    raw_event_id = review_id or (
        str(detections[0]) if detections and isinstance(detections[0], str) else ""
    )
    event_id = raw_event_id[:64] or None

    raw_metadata = data.get("metadata")
    metadata: dict[str, Any] | None = (
        raw_metadata if isinstance(raw_metadata, dict) else None
    )
    cam_name = _camera_friendly_name(config, camera)

    if event_type == "genai" and metadata and metadata.get("title"):
        title = str(metadata["title"])
        summary = str(metadata.get("shortSummary") or f"Detected on {cam_name}")
    else:
        unique_display = list(dict.fromkeys(display_labels))
        what = (
            titlecase(", ".join(unique_display).replace("_", " "))
            if unique_display
            else "Activity"
        )
        where = f" in {', '.join(zones)}" if zones else ""
        title = f"{what} detected on {cam_name}{where}"
        summary = title

    ended = event_type in ("end", "genai")
    direct_url = f"/review?id={review_id}" if ended and review_id else f"/#{camera}"
    thumb_path = str(after.get("thumb_path") or "")
    image_path = thumb_path.replace(BASE_DIR, "") if thumb_path else ""
    ts = after.get("start_time")
    timestamp = (
        float(ts) if isinstance(ts, (int, float)) and not isinstance(ts, bool) else now
    )

    return NotificationMessage(
        title=title,
        summary=summary,
        camera=camera,
        camera_name=cam_name,
        event_id=event_id,
        review_id=review_id,
        severity=severity,
        source_type="review",
        review_stage=event_type,
        labels=tuple(dict.fromkeys(match_labels)),
        zones=zones,
        timestamp=timestamp,
        direct_url=direct_url,
        image_path=image_path,
        raw_payload=decoded,
    )


def _build_trigger_message(
    decoded: dict[str, Any],
    config: Any,
    *,
    now: float,
) -> NotificationMessage | None:
    camera = decoded.get("camera")
    if (
        not isinstance(camera, str)
        or not camera
        or camera.startswith(REPLAY_CAMERA_PREFIX)
    ):
        return None

    name = str(decoded.get("name") or "trigger")
    cameras = getattr(config, "cameras", None)
    if isinstance(cameras, Mapping) and camera in cameras:
        semantic = getattr(cameras[camera], "semantic_search", None)
        triggers = getattr(semantic, "triggers", None)
        if isinstance(triggers, Mapping) and name in triggers:
            trigger_cfg = triggers[name]
            if not getattr(trigger_cfg, "enabled", True):
                return None
            raw_actions = getattr(trigger_cfg, "actions", None)
            if isinstance(raw_actions, (list, tuple, set, frozenset)):
                action_names = {getattr(a, "value", a) for a in raw_actions}
                if "notification" not in action_names:
                    return None

    trigger_event_id = decoded.get("event_id")
    event_id = str(trigger_event_id)[:64] if trigger_event_id else None
    trigger_type = str(decoded.get("type") or "semantic")
    score = decoded.get("score")
    cam_name = _camera_friendly_name(config, camera)
    title = f"{name.replace('_', ' ')} triggered on {cam_name}"
    score_text = (
        f" (score {score:.2f})"
        if isinstance(score, (int, float)) and not isinstance(score, bool)
        else ""
    )
    summary = f"{titlecase(trigger_type)} trigger fired for {cam_name}{score_text}"
    direct_url = f"/explore?event_id={event_id}" if event_id else f"/#{camera}"
    image_path = f"clips/triggers/{camera}/{event_id}.webp" if event_id else ""

    return NotificationMessage(
        title=title,
        summary=summary,
        camera=camera,
        camera_name=cam_name,
        event_id=event_id,
        severity="alert",
        source_type="trigger",
        timestamp=now,
        direct_url=direct_url,
        image_path=image_path,
        raw_payload=decoded,
    )


def _build_monitoring_message(
    decoded: dict[str, Any],
    config: Any,
    *,
    now: float,
) -> NotificationMessage | None:
    camera = decoded.get("camera")
    if (
        not isinstance(camera, str)
        or not camera
        or camera.startswith(REPLAY_CAMERA_PREFIX)
    ):
        return None

    cam_name = _camera_friendly_name(config, camera)
    raw_text = str(
        decoded.get("message")
        or decoded.get("reasoning")
        or decoded.get("condition")
        or "Monitoring condition met"
    )
    summary = (raw_text[:197] + "...") if len(raw_text) > 200 else raw_text
    title = f"{cam_name}: Monitoring Alert"
    job_id = decoded.get("job_id")
    event_id = str(job_id)[:64] if job_id else None

    return NotificationMessage(
        title=title,
        summary=summary,
        camera=camera,
        camera_name=cam_name,
        event_id=event_id,
        severity="alert",
        source_type="camera_monitoring",
        timestamp=now,
        direct_url=f"/#{camera}",
        raw_payload=decoded,
    )


def _build_message_from_event(
    topic: str,
    payload: Any,
    config: Any,
    *,
    now: float,
) -> NotificationMessage | None:
    decoded = _decode_payload(payload)
    if decoded is None:
        return None

    if topic == "reviews":
        return _build_review_message(decoded, config, now=now)
    if topic == "triggers":
        return _build_trigger_message(decoded, config, now=now)
    if topic == "camera_monitoring":
        return _build_monitoring_message(decoded, config, now=now)
    return None


class FalconNotifyClient(Communicator):
    """Non-blocking notification communicator backed by a dedicated async worker."""

    def __init__(
        self,
        config: FrigateConfig,
        stop_event: MpEvent | threading.Event,
        web_push_client: Any | None = None,
        *,
        max_queue_size: int = DEFAULT_MAX_QUEUE_SIZE,
        config_poll_interval: float = DEFAULT_CONFIG_POLL_INTERVAL,
        max_retries: int = DEFAULT_MAX_RETRIES,
        backoff_base_seconds: float = DEFAULT_BACKOFF_BASE_SECONDS,
        backoff_max_seconds: float = DEFAULT_BACKOFF_MAX_SECONDS,
        per_channel_concurrency: int = DEFAULT_PER_CHANNEL_CONCURRENCY,
        connect_timeout: float = DEFAULT_CONNECT_TIMEOUT,
        total_timeout: float = DEFAULT_TOTAL_TIMEOUT,
        config_subscriber_factory: Callable[[], Any] | None = None,
        session_factory: Callable[[], aiohttp.ClientSession] | None = None,
        clock: Callable[[], float] = time.time,
        warning_log_interval_seconds: float = DEFAULT_WARNING_LOG_INTERVAL_SECONDS,
        monotonic_clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._config = config
        self.stop_event = stop_event
        self.web_push_client = web_push_client
        self.mute_tracker = MuteTracker()
        self.engine = NotificationEngine(
            config,
            mute_tracker=self.mute_tracker,
            web_push_client=web_push_client,
            max_retries=max_retries,
            backoff_base_seconds=backoff_base_seconds,
            backoff_max_seconds=backoff_max_seconds,
            per_channel_concurrency=per_channel_concurrency,
            connect_timeout=connect_timeout,
            total_timeout=total_timeout,
            clock=clock,
        )

        self._max_queue_size = max(1, max_queue_size)
        self._config_poll_interval = max(0.05, config_poll_interval)
        self._connect_timeout = connect_timeout
        self._total_timeout = total_timeout
        self._config_subscriber_factory = config_subscriber_factory
        self._session_factory = session_factory
        self._clock = clock
        self._warning_log_interval = max(0.0, warning_log_interval_seconds)
        self._monotonic = monotonic_clock

        self._queue: deque[tuple[str, Any]] = deque()
        self._queue_lock = threading.Lock()
        self._dropped_count = 0
        self._drops_since_log = 0
        self._last_drop_log_at: float | None = None
        self._last_subscriber_err_log_at: float | None = None
        self._reload_requested = False
        self._local_stop = threading.Event()

        self._loop_lock = threading.Lock()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._wakeup_event: asyncio.Event | None = None

        self._worker_thread = threading.Thread(
            target=self._run_worker,
            name="falconview_notify",
            daemon=True,
        )
        self._worker_thread.start()

    @property
    def config(self) -> FrigateConfig:
        return self._config

    @config.setter
    def config(self, value: FrigateConfig) -> None:
        self._config = value
        self.engine.update_config(value)

    @property
    def dropped_count(self) -> int:
        with self._queue_lock:
            return self._dropped_count

    @property
    def queue_size(self) -> int:
        with self._queue_lock:
            return len(self._queue)

    def subscribe(self, receiver: Callable[..., Any]) -> None:
        """Communicator interface hook; outbound-only so nothing is forwarded back."""
        return None

    def publish(self, topic: str, payload: Any, retain: bool = False) -> None:
        """Enqueue a notification event in O(1) without ever blocking Dispatcher."""
        if topic not in _HANDLED_TOPICS or self._local_stop.is_set():
            return

        should_log_drop = False
        dropped_since_log = 0
        dropped_total = 0

        with self._queue_lock:
            if len(self._queue) >= self._max_queue_size:
                self._queue.popleft()
                self._dropped_count += 1
                self._drops_since_log += 1
                now_mono = self._monotonic()
                if (
                    self._last_drop_log_at is None
                    or (now_mono - self._last_drop_log_at) >= self._warning_log_interval
                ):
                    self._last_drop_log_at = now_mono
                    should_log_drop = True
                    dropped_since_log = self._drops_since_log
                    dropped_total = self._dropped_count
                    self._drops_since_log = 0
            self._queue.append((topic, payload))

        if should_log_drop:
            logger.warning(
                "Notification queue full, dropped %d event(s) since last warning (total %d)",
                dropped_since_log,
                dropped_total,
            )

        self._signal_wakeup()

    def request_reload(self) -> None:
        """Schedule an immediate channel/rule reload on the worker thread."""
        with self._queue_lock:
            self._reload_requested = True
        self._signal_wakeup()

    def stop(self) -> None:
        """Signal the worker thread to exit and wait briefly for shutdown."""
        self._local_stop.set()
        self._signal_wakeup()
        if self._worker_thread.is_alive():
            self._worker_thread.join(timeout=5.0)

    def _should_stop(self) -> bool:
        return self._local_stop.is_set() or self.stop_event.is_set()

    def _signal_wakeup(self) -> None:
        with self._loop_lock:
            loop = self._loop
            event = self._wakeup_event

        if loop is None or event is None or loop.is_closed():
            return

        try:
            loop.call_soon_threadsafe(event.set)
        except RuntimeError:
            pass

    def _drain_queue(self) -> list[tuple[str, Any]]:
        with self._queue_lock:
            if not self._queue:
                return []
            items = list(self._queue)
            self._queue.clear()
            return items

    def _consume_reload_flag(self) -> bool:
        with self._queue_lock:
            requested = self._reload_requested
            self._reload_requested = False
            return requested

    def _run_worker(self) -> None:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        try:
            loop.run_until_complete(self._async_main(loop))
        except Exception:
            logger.exception("FalconView notification worker terminated unexpectedly")
        finally:
            with self._loop_lock:
                self._loop = None
                self._wakeup_event = None
            try:
                loop.close()
            except Exception:
                pass

    def _create_subscriber(self) -> Any | None:
        if self._config_subscriber_factory is not None:
            return self._config_subscriber_factory()
        try:
            return ConfigSubscriber("config/fv_notify")
        except zmq.ZMQError:
            logger.warning("Unable to subscribe to config/fv_notify updates")
            return None

    def _poll_subscriber(self, subscriber: Any | None) -> bool:
        if subscriber is None:
            return False
        updated = False
        while True:
            try:
                topic, _payload = subscriber.check_for_update()
            except Exception:
                now_mono = self._monotonic()
                if (
                    self._last_subscriber_err_log_at is None
                    or (now_mono - self._last_subscriber_err_log_at)
                    >= self._warning_log_interval
                ):
                    self._last_subscriber_err_log_at = now_mono
                    logger.warning("Failed polling notification config subscriber")
                break
            if topic is None:
                break
            updated = True
        return updated

    async def _safe_reload(self) -> bool:
        try:
            await self.engine.reload_from_db()
            return True
        except (DatabaseError, InterfaceError):
            logger.debug("Notification database not ready during reload")
        except Exception:
            logger.exception("Failed reloading notification channels and rules")
        return False

    async def _dispatch_item(
        self,
        session: aiohttp.ClientSession,
        topic: str,
        payload: Any,
    ) -> None:
        message = _build_message_from_event(
            topic,
            payload,
            self.engine.config,
            now=self._clock(),
        )
        if message is None:
            return
        await self.engine.process_message(session, message)

    async def _async_main(self, loop: asyncio.AbstractEventLoop) -> None:
        wakeup_event = asyncio.Event()
        with self._loop_lock:
            self._loop = loop
            self._wakeup_event = wakeup_event

        subscriber = self._create_subscriber()
        session = (
            self._session_factory()
            if self._session_factory is not None
            else create_ssrf_session(
                blocked_ports=get_blocked_ports(self._config),
                connect_timeout=self._connect_timeout,
                total_timeout=self._total_timeout,
            )
        )
        in_flight: set[asyncio.Task[None]] = set()

        try:
            initial_loaded = await self._safe_reload()
            startup_backoff = min(
                DEFAULT_STARTUP_RELOAD_BACKOFF_BASE, self._config_poll_interval
            )
            next_retry_at = (
                0.0 if initial_loaded else self._monotonic() + startup_backoff
            )

            while not self._should_stop():
                needs_reload = self._poll_subscriber(subscriber)
                if self._consume_reload_flag():
                    needs_reload = True
                if not initial_loaded and self._monotonic() >= next_retry_at:
                    needs_reload = True
                if needs_reload:
                    if await self._safe_reload():
                        initial_loaded = True
                    elif not initial_loaded:
                        startup_backoff = min(
                            max(startup_backoff * 2.0, 0.05),
                            DEFAULT_STARTUP_RELOAD_BACKOFF_MAX,
                        )
                        next_retry_at = self._monotonic() + startup_backoff

                batch = self._drain_queue()
                for topic, payload in batch:
                    if self._should_stop():
                        break
                    while len(in_flight) >= DEFAULT_MAX_IN_FLIGHT_TASKS:
                        done, _pending = await asyncio.wait(
                            set(in_flight), return_when=asyncio.FIRST_COMPLETED
                        )
                        in_flight.difference_update(done)
                        for completed in done:
                            self._consume_task_exception(completed)

                    task = asyncio.create_task(
                        self._dispatch_item(session, topic, payload)
                    )
                    in_flight.add(task)
                    task.add_done_callback(in_flight.discard)
                    task.add_done_callback(self._consume_task_exception)

                with self._queue_lock:
                    if self._queue or self._reload_requested or self._should_stop():
                        continue
                    wakeup_event.clear()

                wait_timeout = self._config_poll_interval
                if not initial_loaded:
                    remaining_retry = max(0.01, next_retry_at - self._monotonic())
                    wait_timeout = min(wait_timeout, remaining_retry)

                try:
                    await asyncio.wait_for(
                        wakeup_event.wait(),
                        timeout=wait_timeout,
                    )
                except TimeoutError:
                    pass
        finally:
            if in_flight:
                pending = list(in_flight)
                _done, still_running = await asyncio.wait(pending, timeout=2.0)
                for task in still_running:
                    task.cancel()
                if still_running:
                    await asyncio.gather(*still_running, return_exceptions=True)

            try:
                await session.close()
            except Exception:
                pass

            if subscriber is not None:
                try:
                    subscriber.stop()
                except Exception:
                    pass

    @staticmethod
    def _consume_task_exception(task: asyncio.Task[None]) -> None:
        if task.cancelled():
            return
        exc = task.exception()
        if exc is not None:
            logger.error(
                "Unhandled exception in notification worker task: %s",
                type(exc).__name__,
            )
