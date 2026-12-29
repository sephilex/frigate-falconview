"""Integration tests for Milestone B3b API hot-reload wiring."""

import json
import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from frigate.api import app as app_api
from frigate.api.defs.request.app_body import AppConfigSetBody
from frigate.config.camera.updater import (
    CameraConfigUpdateEnum,
    CameraConfigUpdateSubscriber,
)
from frigate.util.restart_state import RestartStateTracker


def _make_camera(
    name: str = "front",
    *,
    detect_width: int = 1280,
    detect_height: int = 720,
    detect_fps: int = 5,
    motion_frame_height: int = 100,
    face_enabled: bool = False,
    lpr_enabled: bool = False,
    zones: dict | None = None,
) -> SimpleNamespace:
    return SimpleNamespace(
        name=name,
        enabled=True,
        enabled_in_config=True,
        detect=SimpleNamespace(
            enabled=True,
            width=detect_width,
            height=detect_height,
            fps=detect_fps,
        ),
        motion=SimpleNamespace(enabled=True, frame_height=motion_frame_height),
        mqtt=SimpleNamespace(enabled=True, quality=70),
        face_recognition=SimpleNamespace(enabled=face_enabled),
        lpr=SimpleNamespace(enabled=lpr_enabled),
        objects=SimpleNamespace(track=["person"]),
        zones=zones or {"yard": SimpleNamespace(objects=["person"])},
    )


def _make_config(
    *,
    cameras: dict[str, SimpleNamespace] | None = None,
    semantic_model: str = "jinav1",
    semantic_enabled: bool = True,
    semantic_model_size: str = "small",
    semantic_device: str = "CPU",
    semantic_reindex: bool = False,
    face_model_size: str = "small",
    face_device: str = "CPU",
    face_enabled: bool = False,
    face_min_area: int = 750,
    lpr_model_size: str = "small",
    lpr_device: str = "CPU",
    lpr_enabled: bool = False,
    lpr_threshold: float = 0.7,
    bird_enabled: bool = False,
    global_detect_width: int = 1280,
    global_detect_height: int = 720,
    global_detect_fps: int = 5,
    global_motion_frame_height: int = 100,
    mqtt_stats_interval: int = 60,
    audio_device: str = "CPU",
    audio_model_size: str = "small",
) -> SimpleNamespace:
    cams = cameras if cameras is not None else {"front": _make_camera("front")}
    return SimpleNamespace(
        cameras=cams,
        logger=SimpleNamespace(default=SimpleNamespace(value="info"), logs={}),
        database=SimpleNamespace(pool=SimpleNamespace(hnsw_ef_search=120)),
        semantic_search=SimpleNamespace(
            enabled=semantic_enabled,
            model=semantic_model,
            model_size=semantic_model_size,
            device=semantic_device,
            reindex=semantic_reindex,
            text_model_idle_unload=300,
        ),
        face_recognition=SimpleNamespace(
            enabled=face_enabled,
            model_size=face_model_size,
            device=face_device,
            min_area=face_min_area,
        ),
        lpr=SimpleNamespace(
            enabled=lpr_enabled,
            model_size=lpr_model_size,
            device=lpr_device,
            recognition_threshold=lpr_threshold,
        ),
        classification=SimpleNamespace(
            bird=SimpleNamespace(enabled=bird_enabled),
        ),
        audio_transcription=SimpleNamespace(
            enabled=False,
            device=audio_device,
            model_size=audio_model_size,
            language="en",
            live_enabled=False,
        ),
        detect=SimpleNamespace(
            width=global_detect_width,
            height=global_detect_height,
            fps=global_detect_fps,
        ),
        motion=SimpleNamespace(frame_height=global_motion_frame_height),
        mqtt=SimpleNamespace(enabled=True, stats_interval=mqtt_stats_interval),
        telemetry=SimpleNamespace(stats=SimpleNamespace(network_bandwidth=False)),
        ui=SimpleNamespace(timezone="UTC"),
        birdseye=SimpleNamespace(restream=False),
        get_nested_object=lambda topic: _resolve_topic(cams, topic),
    )


def _resolve_topic(cams: dict[str, SimpleNamespace], topic: str) -> object:
    parts = topic.split("/")
    if len(parts) == 4 and parts[0] == "config" and parts[1] == "cameras":
        return getattr(cams[parts[2]], parts[3])
    return SimpleNamespace(topic=topic)


class _RecordingPublisher:
    def __init__(self) -> None:
        self.events: list[tuple[str, object]] = []

    def publish(self, topic: str, settings: object) -> None:
        self.events.append((topic, settings))


class _RecordingConfigPublisher:
    def __init__(self) -> None:
        self.publisher = _RecordingPublisher()
        self.camera_events: list[tuple[str, object]] = []

    def publish_update(self, topic_obj: object, settings: object) -> None:
        self.camera_events.append((topic_obj.topic, settings))


def _make_request(
    *,
    old_config: SimpleNamespace,
    config_file: str,
    restart_state: RestartStateTracker,
    query: str = "",
) -> SimpleNamespace:
    config_publisher = _RecordingConfigPublisher()
    dispatcher = MagicMock()
    dispatcher.comms = []
    app = SimpleNamespace(
        frigate_config=old_config,
        config_publisher=config_publisher,
        config_holder=None,
        genai_manager=MagicMock(),
        profile_manager=None,
        stats_emitter=None,
        dispatcher=dispatcher,
        frigate_database=None,
        restart_state=restart_state,
    )
    url = f"http://localhost/api/config/set{f'?{query}' if query else ''}"
    return SimpleNamespace(
        app=app,
        url=url,
        headers={"remote-user": "admin"},
    )


class TestCameraConfigUpdateSubscriberB3b(unittest.TestCase):
    """Verify refresh and mqtt handling in CameraConfigUpdateSubscriber."""

    def _make_subscriber(
        self,
        config: SimpleNamespace | None,
        camera_configs: dict[str, SimpleNamespace],
        topics: list[CameraConfigUpdateEnum],
    ) -> CameraConfigUpdateSubscriber:
        with patch("frigate.config.camera.updater.ConfigSubscriber"):
            return CameraConfigUpdateSubscriber(config, camera_configs, topics)

    def test_refresh_updates_global_and_local_camera_configs(self) -> None:
        old_cam = _make_camera("front", detect_width=1280, detect_height=720)
        new_cam = _make_camera("front", detect_width=1920, detect_height=1080)
        global_cfg = _make_config(cameras={"front": old_cam})
        local_cams = {"front": old_cam}

        sub = self._make_subscriber(
            global_cfg,
            local_cams,
            [CameraConfigUpdateEnum.refresh],
        )
        sub.subscriber.check_for_update.side_effect = [
            ("config/cameras/front/refresh", new_cam),
            (None, None),
        ]

        updated = sub.check_for_updates()
        self.assertEqual(updated, {"refresh": ["front"]})
        self.assertIs(global_cfg.cameras["front"], old_cam)
        self.assertIs(local_cams["front"], old_cam)
        self.assertEqual(global_cfg.cameras["front"].detect.width, 1920)
        self.assertEqual(global_cfg.cameras["front"].detect.height, 1080)

    def test_refresh_handles_none_global_config(self) -> None:
        old_cam = _make_camera("front")
        new_cam = _make_camera("front", detect_fps=10)
        local_cams = {"front": old_cam}

        sub = self._make_subscriber(
            None,
            local_cams,
            [CameraConfigUpdateEnum.refresh],
        )
        sub.subscriber.check_for_update.side_effect = [
            ("config/cameras/front/refresh", new_cam),
            (None, None),
        ]

        updated = sub.check_for_updates()
        self.assertEqual(updated, {"refresh": ["front"]})
        self.assertIs(local_cams["front"], old_cam)
        self.assertEqual(local_cams["front"].detect.fps, 10)

    def test_mqtt_updates_camera_mqtt_config(self) -> None:
        cam = _make_camera("front")
        new_mqtt = SimpleNamespace(enabled=False, quality=85)
        local_cams = {"front": cam}

        sub = self._make_subscriber(
            None,
            local_cams,
            [CameraConfigUpdateEnum.mqtt],
        )
        sub.subscriber.check_for_update.side_effect = [
            ("config/cameras/front/mqtt", new_mqtt),
            (None, None),
        ]

        updated = sub.check_for_updates()
        self.assertEqual(updated, {"mqtt": ["front"]})
        self.assertIs(cam.mqtt, new_mqtt)


class TestB3bTier3Guards(unittest.TestCase):
    """Verify Tier-3 guard detection ignores unchanged sibling fields."""

    def test_detects_changed_tier3_fields(self) -> None:
        old_cfg = _make_config()
        new_cfg = _make_config(
            semantic_model="jinav2",
            face_model_size="large",
            lpr_device="GPU",
            global_detect_fps=10,
            audio_device="GPU",
        )
        flagged = app_api._find_tier3_restart_keys(
            old_cfg,
            new_cfg,
            [
                "semantic_search.model",
                "face_recognition.model_size",
                "lpr.device",
                "detect.fps",
                "audio_transcription.device",
            ],
        )
        self.assertEqual(
            flagged,
            [
                "semantic_search.model",
                "face_recognition.model_size",
                "lpr.device",
                "detect.fps",
                "audio_transcription.device",
            ],
        )

    def test_ignores_unchanged_siblings_in_same_section(self) -> None:
        old_cfg = _make_config()
        new_cfg = _make_config(face_min_area=1200, lpr_threshold=0.85)
        flagged = app_api._find_tier3_restart_keys(
            old_cfg,
            new_cfg,
            ["semantic_search", "face_recognition", "lpr", "detect", "motion"],
        )
        self.assertEqual(flagged, [])

    def test_ignores_camera_level_detect_and_motion(self) -> None:
        old_cfg = _make_config()
        new_cfg = _make_config(cameras={"front": _make_camera("front", detect_fps=15)})
        flagged = app_api._find_tier3_restart_keys(
            old_cfg,
            new_cfg,
            ["cameras.front.detect.fps", "cameras.front.motion.frame_height"],
        )
        self.assertEqual(flagged, [])


class TestB3bConfigSetApi(unittest.TestCase):
    """Verify config_set wires B3b-1, B3b-2, B3b-3, and Tier-3 guards."""

    def _run_config_set(
        self,
        old_cfg: SimpleNamespace,
        new_cfg: SimpleNamespace,
        body: AppConfigSetBody,
        *,
        shm_plan: dict | None = None,
    ) -> tuple[dict, SimpleNamespace, dict]:
        with tempfile.TemporaryDirectory() as tmpdir:
            cfg_path = os.path.join(tmpdir, "config.yml")
            with open(cfg_path, "w") as f:
                f.write("cameras: {}\n")
            tracker = RestartStateTracker(config_file=cfg_path)
            request = _make_request(
                old_config=old_cfg,
                config_file=cfg_path,
                restart_state=tracker,
            )
            plan = shm_plan or {"feasible": True, "shm_frame_count": 20, "reason": ""}

            with (
                patch.object(app_api, "find_config_file", return_value=cfg_path),
                patch.object(app_api, "update_yaml_file_bulk"),
                patch.object(app_api.FrigateConfig, "parse", return_value=new_cfg),
                patch.object(app_api, "_restricted_go2rtc_response", return_value=None),
                patch.object(app_api, "swap_runtime_config"),
                patch.object(
                    app_api,
                    "calculate_camera_recycle_shm_plan",
                    return_value=plan,
                ),
            ):
                response = app_api.config_set(request, body)

            snapshot = tracker.snapshot()
            payload = json.loads(response.body.decode("utf-8"))
            return payload, request, snapshot

    def test_camera_detect_resize_feasible_publishes_refresh_without_pending(
        self,
    ) -> None:
        old_cfg = _make_config()
        new_cfg = _make_config(
            cameras={"front": _make_camera("front", detect_width=1920)}
        )
        body = AppConfigSetBody(
            requires_restart=0,
            update_topic="config/cameras/front/detect",
            config_data={"cameras": {"front": {"detect": {"width": 1920}}}},
        )

        payload, request, snapshot = self._run_config_set(
            old_cfg,
            new_cfg,
            body,
            shm_plan={"feasible": True, "shm_frame_count": 24, "reason": ""},
        )

        self.assertTrue(payload["success"])
        self.assertNotIn("requires_restart", payload)
        topics = [t for t, _ in request.app.config_publisher.camera_events]
        self.assertEqual(
            topics,
            [
                "config/cameras/front/detect",
                "config/cameras/front/motion",
                "config/cameras/front/objects",
                "config/cameras/front/zones",
                "config/cameras/front/refresh",
            ],
        )
        self.assertFalse(snapshot["restart_required"])
        self.assertEqual(snapshot["pending_changes"], [])

    def test_camera_detect_infeasible_with_update_topic_skips_detect_and_refresh(
        self,
    ) -> None:
        old_cfg = _make_config()
        new_cfg = _make_config(
            cameras={"front": _make_camera("front", detect_width=1920)}
        )
        body = AppConfigSetBody(
            requires_restart=0,
            update_topic="config/cameras/front/detect",
            config_data={"cameras": {"front": {"detect": {"width": 1920}}}},
        )

        payload, request, snapshot = self._run_config_set(
            old_cfg,
            new_cfg,
            body,
            shm_plan={
                "feasible": False,
                "shm_frame_count": 0,
                "reason": "Insufficient /dev/shm for front",
            },
        )

        self.assertTrue(payload["success"])
        self.assertTrue(payload["requires_restart"])
        self.assertEqual(payload["restart_reason"], "Insufficient /dev/shm for front")
        topics = [t for t, _ in request.app.config_publisher.camera_events]
        self.assertNotIn("config/cameras/front/detect", topics)
        self.assertNotIn("config/cameras/front/refresh", topics)
        self.assertTrue(snapshot["restart_required"])
        self.assertEqual(
            [e["key"] for e in snapshot["pending_changes"]],
            ["cameras.front.detect.width"],
        )

    def test_camera_motion_frame_height_infeasible_skips_refresh_and_records_pending(
        self,
    ) -> None:
        old_cfg = _make_config()
        new_cfg = _make_config(
            cameras={"front": _make_camera("front", motion_frame_height=200)}
        )
        body = AppConfigSetBody(
            requires_restart=0,
            config_data={"cameras": {"front": {"motion": {"frame_height": 200}}}},
        )

        payload, request, snapshot = self._run_config_set(
            old_cfg,
            new_cfg,
            body,
            shm_plan={
                "feasible": False,
                "shm_frame_count": 0,
                "reason": "Insufficient /dev/shm for front",
            },
        )

        self.assertTrue(payload["success"])
        self.assertTrue(payload["requires_restart"])
        self.assertEqual(payload["restart_reason"], "Insufficient /dev/shm for front")
        topics = [t for t, _ in request.app.config_publisher.camera_events]
        self.assertNotIn("config/cameras/front/refresh", topics)
        self.assertTrue(snapshot["restart_required"])
        self.assertEqual(
            [e["key"] for e in snapshot["pending_changes"]],
            ["cameras.front.motion.frame_height"],
        )

    def test_requires_restart_1_with_camera_detect_topic_does_not_recycle(self) -> None:
        old_cfg = _make_config()
        new_cfg = _make_config(
            cameras={"front": _make_camera("front", detect_width=1920)}
        )
        body = AppConfigSetBody(
            requires_restart=1,
            update_topic="config/cameras/front/detect",
            config_data={"cameras": {"front": {"detect": {"width": 1920}}}},
        )

        payload, request, snapshot = self._run_config_set(old_cfg, new_cfg, body)

        self.assertTrue(payload["success"])
        topics = [t for t, _ in request.app.config_publisher.camera_events]
        self.assertEqual(topics, ["config/cameras/front/detect"])
        self.assertNotIn("config/cameras/front/refresh", topics)
        self.assertEqual(
            [e["key"] for e in snapshot["pending_changes"]],
            ["cameras.front.detect.width"],
        )

    def test_unchanged_camera_detect_fps_does_not_publish_refresh(self) -> None:
        old_cfg = _make_config()
        new_cfg = _make_config(cameras={"front": _make_camera("front", detect_fps=5)})
        body = AppConfigSetBody(
            requires_restart=0,
            config_data={"cameras": {"front": {"detect": {"fps": 5}}}},
        )

        payload, request, snapshot = self._run_config_set(old_cfg, new_cfg, body)

        self.assertTrue(payload["success"])
        self.assertNotIn("requires_restart", payload)
        topics = [t for t, _ in request.app.config_publisher.camera_events]
        self.assertNotIn("config/cameras/front/refresh", topics)
        self.assertFalse(snapshot["restart_required"])
        self.assertEqual(snapshot["pending_changes"], [])

    def test_wildcard_camera_detect_blocked_by_global_tier3_guard(self) -> None:
        old_cfg = _make_config(global_detect_width=1280)
        new_cfg = _make_config(global_detect_width=1920)
        body = AppConfigSetBody(
            requires_restart=0,
            update_topic="config/cameras/*/detect",
            config_data={"detect": {"width": 1920}},
        )

        payload, request, snapshot = self._run_config_set(old_cfg, new_cfg, body)

        self.assertTrue(payload["success"])
        self.assertTrue(payload["requires_restart"])
        self.assertIn("detect.width", payload["restart_reason"])
        topics = [t for t, _ in request.app.config_publisher.camera_events]
        self.assertEqual(topics, [])
        self.assertTrue(snapshot["restart_required"])
        self.assertEqual(
            [e["key"] for e in snapshot["pending_changes"]],
            ["detect.width"],
        )

    def test_global_detect_fps_hits_tier3_guard(self) -> None:
        old_cfg = _make_config(global_detect_fps=5)
        new_cfg = _make_config(global_detect_fps=10)
        body = AppConfigSetBody(
            requires_restart=0,
            config_data={"detect": {"fps": 10}},
        )

        payload, request, snapshot = self._run_config_set(old_cfg, new_cfg, body)

        self.assertTrue(payload["success"])
        self.assertTrue(payload["requires_restart"])
        self.assertIn("detect.fps", payload["restart_reason"])
        topics = [t for t, _ in request.app.config_publisher.camera_events]
        self.assertEqual(topics, [])
        self.assertTrue(snapshot["restart_required"])
        self.assertEqual(
            [e["key"] for e in snapshot["pending_changes"]],
            ["detect.fps"],
        )

    def test_global_and_camera_mqtt_reload(self) -> None:
        old_cfg = _make_config(mqtt_stats_interval=60)
        new_cfg = _make_config(mqtt_stats_interval=15)
        body = AppConfigSetBody(
            requires_restart=0,
            config_data={
                "mqtt": {"stats_interval": 15},
                "cameras": {"front": {"mqtt": {"quality": 85}}},
            },
        )

        payload, request, snapshot = self._run_config_set(old_cfg, new_cfg, body)

        self.assertTrue(payload["success"])
        self.assertNotIn("requires_restart", payload)
        request.app.dispatcher.reload_mqtt.assert_called_once_with(new_cfg)
        global_topics = [t for t, _ in request.app.config_publisher.publisher.events]
        camera_topics = [t for t, _ in request.app.config_publisher.camera_events]
        self.assertIn("config/mqtt", global_topics)
        self.assertIn("config/cameras/front/mqtt", camera_topics)
        self.assertFalse(snapshot["restart_required"])
        self.assertEqual(snapshot["pending_changes"], [])

    def test_safe_ai_updates_publish_global_and_per_camera_without_pending(
        self,
    ) -> None:
        old_cfg = _make_config()
        new_cfg = _make_config(
            cameras={
                "front": _make_camera("front", face_enabled=True, lpr_enabled=True)
            },
            face_enabled=True,
            face_min_area=900,
            lpr_enabled=True,
            lpr_threshold=0.8,
            bird_enabled=True,
        )
        body = AppConfigSetBody(
            requires_restart=0,
            config_data={
                "face_recognition": {"enabled": True, "min_area": 900},
                "lpr": {"enabled": True, "recognition_threshold": 0.8},
                "classification": {"bird": {"enabled": True}},
            },
        )

        payload, request, snapshot = self._run_config_set(old_cfg, new_cfg, body)

        self.assertTrue(payload["success"])
        self.assertNotIn("requires_restart", payload)
        global_topics = [t for t, _ in request.app.config_publisher.publisher.events]
        camera_topics = [t for t, _ in request.app.config_publisher.camera_events]
        self.assertIn("config/face_recognition", global_topics)
        self.assertIn("config/lpr", global_topics)
        self.assertIn("config/classification", global_topics)
        self.assertIn("config/cameras/front/face_recognition", camera_topics)
        self.assertIn("config/cameras/front/lpr", camera_topics)
        self.assertFalse(snapshot["restart_required"])
        self.assertEqual(snapshot["pending_changes"], [])

    def test_unsafe_ai_updates_blocked_by_tier3_guard(self) -> None:
        for update_topic, field_data, override, expected_key in (
            (
                "config/lpr",
                {"lpr": {"device": "GPU"}},
                {"lpr_device": "GPU"},
                "lpr.device",
            ),
            (
                "config/face_recognition",
                {"face_recognition": {"model_size": "large"}},
                {"face_model_size": "large"},
                "face_recognition.model_size",
            ),
            (
                "config/face_recognition",
                {"face_recognition": {"device": "GPU"}},
                {"face_device": "GPU"},
                "face_recognition.device",
            ),
            (
                "config/semantic_search",
                {"semantic_search": {"model": "jinav2"}},
                {"semantic_model": "jinav2"},
                "semantic_search.model",
            ),
        ):
            with self.subTest(update_topic=update_topic, expected_key=expected_key):
                old_cfg = _make_config()
                new_cfg = _make_config(**override)
                body = AppConfigSetBody(
                    requires_restart=0,
                    update_topic=update_topic,
                    config_data=field_data,
                )

                payload, request, snapshot = self._run_config_set(
                    old_cfg, new_cfg, body
                )

                self.assertTrue(payload["success"])
                self.assertTrue(payload["requires_restart"])
                global_topics = [
                    t for t, _ in request.app.config_publisher.publisher.events
                ]
                self.assertNotIn(update_topic, global_topics)
                self.assertTrue(snapshot["restart_required"])
                self.assertEqual(
                    [e["key"] for e in snapshot["pending_changes"]],
                    [expected_key],
                )

    def test_mixed_tier3_shm_failure_and_hot_logger_records_exact_pending_keys(
        self,
    ) -> None:
        old_cfg = _make_config()
        new_cfg = _make_config(
            cameras={"front": _make_camera("front", detect_width=1920)},
            lpr_model_size="large",
        )
        body = AppConfigSetBody(
            requires_restart=0,
            config_data={
                "lpr": {"model_size": "large", "min_area": 500},
                "cameras": {"front": {"detect": {"width": 1920}}},
                "logger": {"default": "debug"},
            },
        )

        with patch.object(app_api, "apply_log_levels"):
            payload, request, snapshot = self._run_config_set(
                old_cfg,
                new_cfg,
                body,
                shm_plan={
                    "feasible": False,
                    "shm_frame_count": 0,
                    "reason": "Insufficient /dev/shm for front",
                },
            )

        self.assertTrue(payload["success"])
        self.assertTrue(payload["requires_restart"])
        global_topics = [t for t, _ in request.app.config_publisher.publisher.events]
        self.assertNotIn("config/lpr", global_topics)
        self.assertIn("config/logger", global_topics)
        pending_keys = [e["key"] for e in snapshot["pending_changes"]]
        self.assertEqual(
            set(pending_keys),
            {"lpr.model_size", "lpr.min_area", "cameras.front.detect.width"},
        )
        self.assertNotIn("logger.default", pending_keys)


if __name__ == "__main__":
    unittest.main()
