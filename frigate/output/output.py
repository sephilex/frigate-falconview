"""Handle outputting raw frigate frames"""

import datetime
import logging
import os
import shutil
import threading
from multiprocessing.synchronize import Event as MpEvent
from wsgiref.simple_server import make_server

from ws4py.server.wsgirefserver import (
    WebSocketWSGIHandler,
    WebSocketWSGIRequestHandler,
    WSGIServer,
)
from ws4py.server.wsgiutils import WebSocketWSGIApplication

from frigate.comms.config_updater import ConfigSubscriber
from frigate.comms.detections_updater import DetectionSubscriber, DetectionTypeEnum
from frigate.comms.logger_updater import LoggerConfigSubscriber
from frigate.comms.ws import WebSocket
from frigate.config import FrigateConfig
from frigate.config.auth import AuthConfig
from frigate.config.camera.updater import (
    CameraConfigUpdateEnum,
    CameraConfigUpdateSubscriber,
)
from frigate.const import (
    CACHE_DIR,
    CLIPS_DIR,
    PROCESS_PRIORITY_MED,
    REPLAY_CAMERA_PREFIX,
)
from frigate.output.birdseye import Birdseye
from frigate.output.camera import JsmpegCamera
from frigate.output.preview import PreviewRecorder
from frigate.output.ws_auth import ws_has_camera_access
from frigate.util.image import SharedMemoryFrameManager, get_blank_yuv_frame
from frigate.util.process import FrigateProcess

logger = logging.getLogger(__name__)


def check_disabled_camera_update(
    config: FrigateConfig,
    birdseye: Birdseye | None,
    previews: dict[str, PreviewRecorder],
    write_times: dict[str, float],
) -> None:
    """Check if camera is disabled / offline and needs an update."""
    now = datetime.datetime.now().timestamp()
    has_enabled_camera = False

    for camera, last_update in write_times.items():
        offline_time = now - last_update

        if config.cameras[camera].enabled:
            has_enabled_camera = True
        else:
            # flag camera as offline when it is disabled
            previews[camera].flag_offline(now)

        if offline_time > 1:
            # last camera update was more than 1 second ago
            # need to send empty data to birdseye because current
            # frame is now out of date
            cam_width = config.cameras[camera].detect.width
            cam_height = config.cameras[camera].detect.height

            if cam_width is None or cam_height is None:
                raise ValueError(f"Camera {camera} detect dimensions not configured")

            if birdseye and offline_time < 10:
                # we only need to send blank frames to birdseye at the beginning of a camera being offline
                birdseye.write_data(
                    camera,
                    [],
                    [],
                    now,
                    get_blank_yuv_frame(cam_width, cam_height),
                )

    if not has_enabled_camera and birdseye:
        birdseye.all_cameras_disabled()


class OutputProcess(FrigateProcess):
    def __init__(self, config: FrigateConfig, stop_event: MpEvent) -> None:
        super().__init__(
            stop_event, PROCESS_PRIORITY_MED, name="frigate.output", daemon=True
        )
        self.config = config

    def is_debug_replay_camera(self, camera: str) -> bool:
        return camera.startswith(REPLAY_CAMERA_PREFIX)

    def add_camera(
        self,
        camera: str,
        websocket_server: WSGIServer,
        jsmpeg_cameras: dict[str, JsmpegCamera],
        preview_recorders: dict[str, PreviewRecorder],
        preview_write_times: dict[str, float],
        birdseye: Birdseye | None,
        camera_stop_events: dict[str, threading.Event] | None = None,
    ) -> None:
        camera_config = self.config.cameras[camera]
        cam_stop_event: MpEvent | threading.Event = self.stop_event
        if camera_stop_events is not None:
            per_camera_stop = threading.Event()
            camera_stop_events[camera] = per_camera_stop
            cam_stop_event = per_camera_stop

        jsmpeg_cameras[camera] = JsmpegCamera(
            camera_config,
            self.config,
            cam_stop_event,
            websocket_server,
        )
        preview_recorders[camera] = PreviewRecorder(camera_config)
        preview_write_times[camera] = 0

        if birdseye is not None and self.config.birdseye.enabled:
            birdseye.add_camera(camera)

    def remove_camera(
        self,
        camera: str,
        frame_manager: SharedMemoryFrameManager,
        jsmpeg_cameras: dict[str, JsmpegCamera],
        preview_recorders: dict[str, PreviewRecorder],
        preview_write_times: dict[str, float],
        failed_frame_requests: dict[str, int],
        birdseye: Birdseye | None,
        camera_stop_events: dict[str, threading.Event] | None = None,
    ) -> None:
        """Stop output workers and close cached SHM handles for a camera."""
        frame_manager.close_camera_slots(camera)

        if camera_stop_events is not None:
            cam_stop_event = camera_stop_events.pop(camera, None)
            if cam_stop_event is not None:
                cam_stop_event.set()

        jsmpeg = jsmpeg_cameras.pop(camera, None)
        if jsmpeg is not None:
            jsmpeg.stop()

        preview = preview_recorders.pop(camera, None)
        if preview is not None:
            preview.stop()

        preview_write_times.pop(camera, None)
        failed_frame_requests.pop(camera, None)

        if birdseye is not None:
            birdseye.remove_camera(camera)

    def recycle_camera(
        self,
        camera: str,
        frame_manager: SharedMemoryFrameManager,
        websocket_server: WSGIServer,
        jsmpeg_cameras: dict[str, JsmpegCamera],
        preview_recorders: dict[str, PreviewRecorder],
        preview_write_times: dict[str, float],
        failed_frame_requests: dict[str, int],
        birdseye: Birdseye | None,
        camera_stop_events: dict[str, threading.Event] | None = None,
    ) -> None:
        """Rebuild output workers and drop stale SHM handles after detect/refresh."""
        if self.is_debug_replay_camera(camera):
            return

        if camera not in jsmpeg_cameras and camera not in preview_recorders:
            return

        self.remove_camera(
            camera,
            frame_manager,
            jsmpeg_cameras,
            preview_recorders,
            preview_write_times,
            failed_frame_requests,
            birdseye,
            camera_stop_events=camera_stop_events,
        )

        camera_config = self.config.cameras.get(camera)
        if camera_config is not None and camera_config.enabled_in_config:
            self.add_camera(
                camera,
                websocket_server,
                jsmpeg_cameras,
                preview_recorders,
                preview_write_times,
                birdseye,
                camera_stop_events=camera_stop_events,
            )

        failed_frame_requests[camera] = 0

    def check_auth_update(self, subscriber: ConfigSubscriber) -> None:
        """Apply changed roles, which limit who may watch a live stream."""
        # changes to users arrive on the same topic without a config
        while True:
            topic, auth_config = subscriber.check_for_update()

            if topic is None:
                return

            if isinstance(auth_config, AuthConfig):
                self.config.auth = auth_config
                logger.debug("Applied dynamic auth config update")

    def run(self) -> None:
        self.pre_run_setup(self.config.logger)

        frame_manager = SharedMemoryFrameManager()

        # start a websocket server on 8082
        WebSocketWSGIHandler.http_version = "1.1"
        websocket_server = make_server(
            "127.0.0.1",
            8082,
            server_class=WSGIServer,
            handler_class=WebSocketWSGIRequestHandler,
            app=WebSocketWSGIApplication(handler_cls=WebSocket),
        )
        websocket_server.initialize_websockets_manager()
        websocket_thread = threading.Thread(target=websocket_server.serve_forever)

        detection_subscriber = DetectionSubscriber(DetectionTypeEnum.video.value)
        config_subscriber = CameraConfigUpdateSubscriber(
            self.config,
            self.config.cameras,
            [
                CameraConfigUpdateEnum.add,
                CameraConfigUpdateEnum.birdseye,
                CameraConfigUpdateEnum.detect,
                CameraConfigUpdateEnum.enabled,
                CameraConfigUpdateEnum.record,
                CameraConfigUpdateEnum.refresh,
                CameraConfigUpdateEnum.remove,
            ],
        )
        birdseye_config_subscriber = ConfigSubscriber("config/birdseye", exact=True)
        auth_config_subscriber = ConfigSubscriber("config/auth", exact=True)
        logger_subscriber = LoggerConfigSubscriber()

        jsmpeg_cameras: dict[str, JsmpegCamera] = {}
        birdseye: Birdseye | None = None
        preview_recorders: dict[str, PreviewRecorder] = {}
        preview_write_times: dict[str, float] = {}
        failed_frame_requests: dict[str, int] = {}
        camera_stop_events: dict[str, threading.Event] = {}
        last_disabled_cam_check = datetime.datetime.now().timestamp()

        move_preview_frames("cache")

        for camera, cam_config in self.config.cameras.items():
            if not cam_config.enabled_in_config or self.is_debug_replay_camera(camera):
                continue

            self.add_camera(
                camera,
                websocket_server,
                jsmpeg_cameras,
                preview_recorders,
                preview_write_times,
                birdseye,
                camera_stop_events=camera_stop_events,
            )

        if self.config.birdseye.enabled:
            birdseye = Birdseye(self.config, self.stop_event, websocket_server)

        websocket_thread.start()

        while not self.stop_event.is_set():
            logger_subscriber.check_for_updates()
            update_topic, birdseye_config = (
                birdseye_config_subscriber.check_for_update()
            )

            if update_topic is not None and birdseye_config is not None:
                # only the global-only fields are applied here; the per-camera
                # enabled and mode arrive on config/cameras/<name>/birdseye,
                # already resolved against yaml by the config parse
                self.config.birdseye = birdseye_config
                logger.debug("Applied dynamic birdseye config update")

            self.check_auth_update(auth_config_subscriber)

            # check if there is an updated config
            updates = config_subscriber.check_for_updates()

            if CameraConfigUpdateEnum.add.name in updates:
                for camera in updates["add"]:
                    if not self.is_debug_replay_camera(camera):
                        self.add_camera(
                            camera,
                            websocket_server,
                            jsmpeg_cameras,
                            preview_recorders,
                            preview_write_times,
                            birdseye,
                            camera_stop_events=camera_stop_events,
                        )

            for camera in updates.get(CameraConfigUpdateEnum.remove.name, []):
                self.remove_camera(
                    camera,
                    frame_manager,
                    jsmpeg_cameras,
                    preview_recorders,
                    preview_write_times,
                    failed_frame_requests,
                    birdseye,
                    camera_stop_events=camera_stop_events,
                )

            refreshed_cameras = set(
                updates.get(CameraConfigUpdateEnum.refresh.name, [])
            )
            for camera in refreshed_cameras:
                self.recycle_camera(
                    camera,
                    frame_manager,
                    websocket_server,
                    jsmpeg_cameras,
                    preview_recorders,
                    preview_write_times,
                    failed_frame_requests,
                    birdseye,
                    camera_stop_events=camera_stop_events,
                )

            _result = detection_subscriber.check_for_update(timeout=1)
            if _result is None:
                continue
            (topic, data) = _result
            now = datetime.datetime.now().timestamp()

            if now - last_disabled_cam_check > 5:
                # check disabled cameras every 5 seconds
                last_disabled_cam_check = now
                check_disabled_camera_update(
                    self.config, birdseye, preview_recorders, preview_write_times
                )

                for jsmpeg in jsmpeg_cameras.values():
                    jsmpeg.stop_if_idle()

            if not topic or data is None:
                continue

            (
                camera,
                frame_name,
                frame_time,
                current_tracked_objects,
                motion_boxes,
                _,
            ) = data

            if (
                camera not in self.config.cameras
                or not self.config.cameras[camera].enabled
                or self.is_debug_replay_camera(camera)
            ):
                continue

            frame = frame_manager.get(
                frame_name, self.config.cameras[camera].frame_shape_yuv
            )

            if frame is None:
                logger.debug(f"Failed to get frame {frame_name} from SHM")
                failed_frame_requests[camera] = failed_frame_requests.get(camera, 0) + 1

                if (
                    failed_frame_requests[camera]
                    > self.config.cameras[camera].detect.fps
                ):
                    logger.warning(
                        f"Failed to retrieve many frames for {camera} from SHM, consider increasing SHM size if this continues."
                    )

                continue
            else:
                failed_frame_requests[camera] = 0

            # send frames for low fps recording
            preview_recorders[camera].write_data(
                current_tracked_objects, motion_boxes, frame_time, frame
            )
            preview_write_times[camera] = frame_time

            # send camera frame to ffmpeg process if websockets are connected
            if any(
                ws.environ["PATH_INFO"].endswith(camera)
                and ws_has_camera_access(ws, camera, self.config)
                for ws in websocket_server.manager
            ):
                # write to the converter for the camera if clients are listening to the specific camera
                jsmpeg_cameras[camera].write_frame(frame.tobytes())

            # send output data to birdseye if websocket is connected or restreaming
            if (
                self.config.birdseye.enabled
                and birdseye is not None
                and (
                    self.config.birdseye.restream
                    or any(
                        ws.environ["PATH_INFO"].endswith("birdseye")
                        and ws_has_camera_access(ws, "birdseye", self.config)
                        for ws in websocket_server.manager
                    )
                )
            ):
                birdseye.write_data(
                    camera,
                    current_tracked_objects,
                    motion_boxes,
                    frame_time,
                    frame,
                )

            frame_manager.close(frame_name)

        move_preview_frames("clips")

        while True:
            _cleanup_result = detection_subscriber.check_for_update(timeout=0)
            if _cleanup_result is None:
                break
            (topic, data) = _cleanup_result

            if not topic or data is None:
                break

            (
                camera,
                frame_name,
                frame_time,
                current_tracked_objects,
                motion_boxes,
                regions,
            ) = data

            frame = frame_manager.get(
                frame_name, self.config.cameras[camera].frame_shape_yuv
            )
            frame_manager.close(frame_name)

        detection_subscriber.stop()

        for cam_stop_event in camera_stop_events.values():
            cam_stop_event.set()

        for jsmpeg in jsmpeg_cameras.values():
            jsmpeg.stop()

        for preview in preview_recorders.values():
            preview.stop()

        if birdseye is not None:
            birdseye.stop()

        config_subscriber.stop()
        birdseye_config_subscriber.stop()
        auth_config_subscriber.stop()
        logger_subscriber.stop()
        websocket_server.manager.close_all()
        websocket_server.manager.stop()
        websocket_server.manager.join()
        websocket_server.shutdown()
        websocket_thread.join()
        logger.info("exiting output process...")


def move_preview_frames(loc: str) -> None:
    preview_holdover = os.path.join(CLIPS_DIR, "preview_restart_cache")
    preview_cache = os.path.join(CACHE_DIR, "preview_frames")

    if loc == "clips":
        src = preview_cache
        dst = preview_holdover
    elif loc == "cache":
        src = preview_holdover
        dst = preview_cache
    else:
        return

    try:
        if not os.path.exists(src):
            return

        shutil.move(src, dst)

    except PermissionError:
        logger.error(
            "Insufficient permissions while moving preview restart cache from %s to %s",
            src,
            dst,
        )
    except OSError as err:
        # shutil.Error is an OSError, a failing disk raises the plain one
        logger.error(
            "Failed to move preview restart cache from %s to %s: %s",
            src,
            dst,
            err,
        )
