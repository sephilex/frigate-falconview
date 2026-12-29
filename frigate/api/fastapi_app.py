import asyncio
import functools
import inspect
import logging
import re
from collections.abc import Callable
from typing import Any

from fastapi import Depends, FastAPI, Request
from fastapi.dependencies.models import Dependant
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from joserfc.jwk import OctKey
from peewee import DatabaseError, InterfaceError
from playhouse.pool import PooledDatabase
from slowapi import _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded
from slowapi.middleware import SlowAPIMiddleware
from starlette_context import middleware, plugins
from starlette_context.plugins import Plugin

from frigate.api import app as main_app
from frigate.api import (
    auth,
    camera,
    chat,
    classification,
    debug_replay,
    event,
    export,
    falconview,
    falconview_discover,
    falconview_notify,
    falconview_search,
    falconview_transcode,
    media,
    motion_search,
    notification,
    preview,
    record,
    review,
)
from frigate.api.auth import get_jwt_secret, limiter, require_admin_by_default
from frigate.camera.maintainer import CameraMaintainer
from frigate.comms.dispatcher import Dispatcher
from frigate.comms.event_metadata_updater import (
    EventMetadataPublisher,
)
from frigate.config import FrigateConfig
from frigate.config.camera.updater import CameraConfigUpdatePublisher
from frigate.config.frame_settings import RunningFrameSettings
from frigate.config.holder import ConfigHolder
from frigate.config.profile_manager import ProfileManager
from frigate.db.factory import FrigateDatabase
from frigate.debug_replay import DebugReplayManager, debug_replay_auto_stop_watchdog
from frigate.embeddings import EmbeddingsContext
from frigate.genai import GenAIClientManager
from frigate.notifications.client import FalconNotifyClient
from frigate.ptz.onvif import OnvifController
from frigate.stats.emitter import StatsEmitter
from frigate.storage import StorageMaintainer
from frigate.util.restart_state import RestartStateTracker
from frigate.view_transcode.live import live_transcoder
from frigate.view_transcode.recording import recording_transcoder

logger = logging.getLogger(__name__)


def check_csrf(request: Request) -> bool:
    if request.method in ["GET", "HEAD", "OPTIONS", "TRACE"]:
        return True
    if "origin" in request.headers and "x-csrf-token" not in request.headers:
        return False

    return True


# Used to retrieve the remote-user header: https://starlette-context.readthedocs.io/en/latest/plugins.html#easy-mode
class RemoteUserPlugin(Plugin):
    key = "Remote-User"


def _release_thread_connection(database: FrigateDatabase) -> None:
    """Return the calling thread's pooled connection, if it holds one.

    A connection in the middle of a transaction is left alone, the code that
    opened the transaction closes it.
    """
    try:
        if not database.is_closed() and not database.in_transaction():
            database.close()
    except (DatabaseError, InterfaceError):
        # the socket broke, the pool discards it on the next checkout
        logger.debug("Ignoring an error while releasing a database connection")


def _releasing_connection(
    call: Callable[..., Any], database: FrigateDatabase
) -> Callable[..., Any]:
    """Wrap a sync route or dependency so its worker thread releases its connection.

    FastAPI runs sync callables on AnyIO worker threads, and peewee keeps one
    connection per thread. Those threads live on between requests, so without
    this each one would hold a pooled connection until it exits. The wrapper
    runs on the same worker thread as the call, which a yield dependency's
    cleanup is not guaranteed to do.
    """

    @functools.wraps(call)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        try:
            return call(*args, **kwargs)
        finally:
            _release_thread_connection(database)

    return wrapper


def _is_plain_sync_callable(call: Any) -> bool:
    return (
        (inspect.isfunction(call) or inspect.ismethod(call))
        and not inspect.iscoroutinefunction(call)
        and not inspect.isgeneratorfunction(call)
        and not inspect.isasyncgenfunction(call)
    )


def _wrap_sync_dependant(
    dependant: Dependant, database: FrigateDatabase, seen: set[int]
) -> None:
    if id(dependant) in seen:
        return

    seen.add(id(dependant))

    if _is_plain_sync_callable(dependant.call):
        dependant.call = _releasing_connection(dependant.call, database)

    for sub_dependant in dependant.dependencies:
        _wrap_sync_dependant(sub_dependant, database, seen)


def install_connection_release(app: FastAPI, database: FrigateDatabase) -> None:
    """Release pooled connections taken by sync routes and dependencies.

    Only the route's call is replaced, after the route was created, so the
    OpenAPI schema and the auth markers read from the routes do not change.
    """
    seen: set[int] = set()

    for route in app.routes:
        if isinstance(route, APIRoute):
            _wrap_sync_dependant(route.dependant, database, seen)


def add_database_middleware(app: FastAPI, database: FrigateDatabase) -> None:
    """Check CSRF and manage the database connection around each request.

    SQLite connects before and closes after every request. PostgreSQL
    connects lazily on whichever thread runs a query: sync routes release
    their worker thread's connection themselves, see
    install_connection_release, and async routes share the event loop
    thread's connection, which is only returned once no request on the loop
    still uses it.
    """
    # Middleware to connect to DB before and close connection after request
    # https://github.com/fastapi/full-stack-fastapi-template/issues/224#issuecomment-737423886
    # https://fastapi.tiangolo.com/tutorial/middleware/#before-and-after-the-response
    pooled = isinstance(database, PooledDatabase)
    in_flight = 0

    @app.middleware("http")
    async def frigate_middleware(request: Request, call_next):
        nonlocal in_flight

        # Before request
        if not check_csrf(request):
            return JSONResponse(
                content={"success": False, "message": "Missing CSRF header"},
                status_code=401,
            )

        if not pooled:
            if database.is_closed():
                database.connect()

            response = await call_next(request)

            # After request https://stackoverflow.com/a/75487519
            if not database.is_closed():
                database.close()
            return response

        in_flight += 1

        try:
            return await call_next(request)
        finally:
            in_flight -= 1

            if in_flight == 0:
                _release_thread_connection(database)


def create_fastapi_app(
    frigate_config: FrigateConfig,
    database: FrigateDatabase,
    embeddings: EmbeddingsContext | None,
    detected_frames_processor,
    storage_maintainer: StorageMaintainer,
    onvif: OnvifController,
    stats_emitter: StatsEmitter,
    event_metadata_updater: EventMetadataPublisher,
    config_publisher: CameraConfigUpdatePublisher,
    replay_manager: DebugReplayManager,
    dispatcher: Dispatcher | None = None,
    profile_manager: ProfileManager | None = None,
    enforce_default_admin: bool = True,
    config_holder: ConfigHolder | None = None,
    camera_maintainer: CameraMaintainer | None = None,
):
    logger.info("Starting FastAPI app")
    app = FastAPI(
        debug=False,
        swagger_ui_parameters={"apisSorter": "alpha", "operationsSorter": "alpha"},
        dependencies=[Depends(require_admin_by_default())]
        if enforce_default_admin
        else [],
    )

    # update the request_address with the x-forwarded-for header from nginx
    # https://starlette-context.readthedocs.io/en/latest/plugins.html#forwarded-for
    app.add_middleware(
        middleware.ContextMiddleware,
        plugins=(plugins.ForwardedForPlugin(),),
    )

    add_database_middleware(app, database)

    @app.on_event("startup")
    async def startup():
        logger.info("FastAPI started")
        asyncio.create_task(
            debug_replay_auto_stop_watchdog(
                replay_manager, frigate_config, config_publisher
            )
        )
        # off the event loop, the clips disk may be slow or unavailable
        asyncio.create_task(
            asyncio.to_thread(recording_transcoder.cache.remove_temp_files)
        )
        # asks go2rtc from its own thread, it may not be up yet
        live_transcoder.start(lambda: app.frigate_config)

    # Rate limiter (used for login endpoint)
    if frigate_config.auth.failed_login_rate_limit is None:
        limiter.enabled = False
    else:
        auth.rateLimiter.set_limit(frigate_config.auth.failed_login_rate_limit)

    app.state.limiter = limiter
    app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)
    app.add_middleware(SlowAPIMiddleware)

    # Routes
    # Order of include_router matters: https://fastapi.tiangolo.com/tutorial/path-params/#order-matters
    app.include_router(auth.router)
    app.include_router(camera.router)
    app.include_router(chat.router)
    app.include_router(classification.router)
    app.include_router(review.router)
    app.include_router(main_app.router)
    app.include_router(preview.router)
    app.include_router(notification.router)
    app.include_router(export.router)
    app.include_router(event.router)
    app.include_router(media.router)
    app.include_router(motion_search.router)
    app.include_router(record.router)
    app.include_router(debug_replay.router)
    app.include_router(falconview.router)
    app.include_router(falconview_discover.router)
    app.include_router(falconview_notify.router)
    app.include_router(falconview_search.router)
    app.include_router(falconview_transcode.router)

    if isinstance(database, PooledDatabase):
        install_connection_release(app, database)
    # App Properties
    app.frigate_config = frigate_config
    # snapshot the port nginx bound at startup, the live config can be swapped
    app.auth_internal_port = frigate_config.networking.listen.internal_port
    app.genai_manager = GenAIClientManager(frigate_config)
    app.embeddings = embeddings
    app.detected_frames_processor = detected_frames_processor
    app.storage_maintainer = storage_maintainer
    app.camera_error_image = None
    app.onvif = onvif
    app.stats_emitter = stats_emitter
    app.event_metadata_updater = event_metadata_updater
    app.config_publisher = config_publisher
    app.replay_manager = replay_manager
    app.dispatcher = dispatcher
    falcon_notify_client = getattr(dispatcher, "falcon_notify_client", None)
    app.falcon_notify_client = (
        falcon_notify_client
        if isinstance(falcon_notify_client, FalconNotifyClient)
        else None
    )
    app.profile_manager = profile_manager
    app.config_holder = config_holder
    app.camera_maintainer = camera_maintainer
    # the cameras were started with this config
    app.frame_settings = RunningFrameSettings(frigate_config)

    if profile_manager is not None:
        profile_manager.frame_settings = app.frame_settings

    app.frigate_database = database
    # cleared by every restart, which builds a new app and tracker
    app.restart_state = RestartStateTracker()

    if dispatcher is not None:
        # autotracking calibration saves to the config file too
        dispatcher.restart_state = app.restart_state

    if frigate_config.auth.enabled:
        secret = get_jwt_secret()
        key_bytes = None
        if isinstance(secret, str):
            # If the secret looks like hex (e.g., generated by secrets.token_hex), use raw bytes
            if len(secret) % 2 == 0 and re.fullmatch(r"[0-9a-fA-F]+", secret or ""):
                try:
                    key_bytes = bytes.fromhex(secret)
                except ValueError:
                    key_bytes = secret.encode("utf-8")
            else:
                key_bytes = secret.encode("utf-8")
        elif isinstance(secret, (bytes, bytearray)):
            key_bytes = bytes(secret)
        else:
            key_bytes = str(secret).encode("utf-8")

        app.jwt_token = OctKey.import_key(key_bytes)
    else:
        app.jwt_token = None

    return app
