"""Tests for the config_set endpoint's wildcard camera propagation."""

import copy
import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, patch

import ruamel.yaml
from filelock import Timeout

from frigate.config import FrigateConfig
from frigate.config.camera.updater import (
    CameraConfigUpdateEnum,
    CameraConfigUpdatePublisher,
    CameraConfigUpdateTopic,
)
from frigate.config.frame_settings import RunningFrameSettings
from frigate.config.holder import ConfigHolder
from frigate.config.profile_manager import ProfileManager
from frigate.models import Event, Recordings, ReviewSegment
from frigate.test.http_api.base_http_test import AuthTestClient, BaseTestHttp


class TestConfigSetWildcardPropagation(BaseTestHttp):
    """Test that wildcard camera updates fan out to all cameras."""

    def setUp(self):
        super().setUp(models=[Event, Recordings, ReviewSegment])
        self.minimal_config = {
            "mqtt": {"host": "mqtt"},
            "cameras": {
                "front_door": {
                    "ffmpeg": {
                        "inputs": [
                            {"path": "rtsp://10.0.0.1:554/video", "roles": ["detect"]}
                        ]
                    },
                    "detect": {
                        "height": 1080,
                        "width": 1920,
                        "fps": 5,
                    },
                },
                "back_yard": {
                    "ffmpeg": {
                        "inputs": [
                            {"path": "rtsp://10.0.0.2:554/video", "roles": ["detect"]}
                        ]
                    },
                    "detect": {
                        "height": 720,
                        "width": 1280,
                        "fps": 10,
                    },
                },
            },
        }

    def _create_app_with_publisher(self):
        """Create app with a mocked config publisher."""
        from fastapi import Request

        from frigate.api.auth import get_allowed_cameras_for_filter, get_current_user
        from frigate.api.fastapi_app import create_fastapi_app

        mock_publisher = Mock(spec=CameraConfigUpdatePublisher)
        mock_publisher.publisher = MagicMock()

        app = create_fastapi_app(
            FrigateConfig(**self.minimal_config),
            self.db,
            None,
            None,
            None,
            None,
            None,
            None,
            mock_publisher,
            None,
            enforce_default_admin=False,
        )

        async def mock_get_current_user(request: Request):
            username = request.headers.get("remote-user")
            role = request.headers.get("remote-role")
            return {"username": username, "role": role}

        async def mock_get_allowed_cameras_for_filter(request: Request):
            return list(self.minimal_config.get("cameras", {}).keys())

        app.dependency_overrides[get_current_user] = mock_get_current_user
        app.dependency_overrides[get_allowed_cameras_for_filter] = (
            mock_get_allowed_cameras_for_filter
        )

        return app, mock_publisher

    def _create_app_with_dispatcher(self, dispatcher):
        """Create app with a mocked config publisher and a real-ish dispatcher."""
        from fastapi import Request

        from frigate.api.auth import get_allowed_cameras_for_filter, get_current_user
        from frigate.api.fastapi_app import create_fastapi_app

        mock_publisher = Mock(spec=CameraConfigUpdatePublisher)
        mock_publisher.publisher = MagicMock()

        app = create_fastapi_app(
            FrigateConfig(**self.minimal_config),
            self.db,
            None,
            None,
            None,
            None,
            None,
            None,
            mock_publisher,
            None,
            dispatcher=dispatcher,
            enforce_default_admin=False,
        )

        async def mock_get_current_user(request: Request):
            username = request.headers.get("remote-user")
            role = request.headers.get("remote-role")
            return {"username": username, "role": role}

        async def mock_get_allowed_cameras_for_filter(request: Request):
            return list(self.minimal_config.get("cameras", {}).keys())

        app.dependency_overrides[get_current_user] = mock_get_current_user
        app.dependency_overrides[get_allowed_cameras_for_filter] = (
            mock_get_allowed_cameras_for_filter
        )

        return app, mock_publisher

    @patch("frigate.api.app.find_config_file")
    def test_runtime_disabled_camera_survives_unrelated_save(self, mock_find_config):
        """A camera turned off at runtime stays off when another camera is saved."""
        config_path = self._write_config_file()
        mock_find_config.return_value = config_path

        dispatcher = MagicMock()
        dispatcher.comms = []

        # front_door was turned off via the UI: the override is on disk, and
        # yaml still says enabled: true. Stand in for the real replay, which
        # reads dispatcher.config - the object the endpoint just swapped in.
        def fake_reapply():
            dispatcher.config.cameras["front_door"].enabled = False

        dispatcher.reapply_runtime_state_to_config.side_effect = fake_reapply

        try:
            app, _ = self._create_app_with_dispatcher(dispatcher)

            with AuthTestClient(app) as client:
                resp = client.put(
                    "/config/set",
                    json={
                        "config_data": {
                            "cameras": {"back_yard": {"detect": {"fps": 7}}}
                        },
                        "requires_restart": 0,
                    },
                )

                self.assertEqual(resp.status_code, 200)
                self.assertTrue(resp.json()["success"])

                # the swap must be repaired: the new config object the API and
                # dispatcher now share has to still show front_door as off
                dispatcher.reapply_runtime_state_to_config.assert_called_once_with()
                self.assertFalse(app.frigate_config.cameras["front_door"].enabled)
                self.assertIs(dispatcher.config, app.frigate_config)

                # yaml-wins ordering: the surgical clear for rewritten keys
                # must run before the replay, or a save that rewrote a toggle
                # would have its old override resurrected
                call_names = [name for name, _, _ in dispatcher.mock_calls]
                self.assertLess(
                    call_names.index("clear_runtime_state_for_yaml_keys"),
                    call_names.index("reapply_runtime_state_to_config"),
                )
        finally:
            os.unlink(config_path)

    @patch("frigate.api.app.find_config_file")
    def test_no_reapply_when_config_is_not_swapped(self, mock_find_config):
        """A restart-required save with no update topic never swaps, so no replay."""
        config_path = self._write_config_file()
        mock_find_config.return_value = config_path

        dispatcher = MagicMock()
        dispatcher.comms = []

        try:
            app, _ = self._create_app_with_dispatcher(dispatcher)

            with AuthTestClient(app) as client:
                resp = client.put(
                    "/config/set",
                    json={
                        "config_data": {"mqtt": {"host": "other"}},
                        "requires_restart": 1,
                    },
                )

                self.assertEqual(resp.status_code, 200)
                dispatcher.reapply_runtime_state_to_config.assert_not_called()
        finally:
            os.unlink(config_path)

    def _write_config_file(self):
        """Write the minimal config to a temp YAML file and return the path."""
        yaml = ruamel.yaml.YAML()
        f = tempfile.NamedTemporaryFile(mode="w", suffix=".yml", delete=False)
        yaml.dump(self.minimal_config, f)
        f.close()
        return f.name

    @patch("frigate.api.app.find_config_file")
    def test_wildcard_detect_update_fans_out_to_all_cameras(self, mock_find_config):
        """config/cameras/*/detect fans out to all cameras."""
        config_path = self._write_config_file()
        mock_find_config.return_value = config_path

        try:
            app, mock_publisher = self._create_app_with_publisher()
            with AuthTestClient(app) as client:
                resp = client.put(
                    "/config/set",
                    json={
                        "config_data": {"detect": {"annotation_offset": 40}},
                        "update_topic": "config/cameras/*/detect",
                        "requires_restart": 0,
                    },
                )

                self.assertEqual(resp.status_code, 200)
                data = resp.json()
                self.assertTrue(data["success"])
                self.assertNotIn("requires_restart", data)

                # Verify publish_update called for each camera
                self.assertEqual(mock_publisher.publish_update.call_count, 2)

                published_cameras = set()
                for c in mock_publisher.publish_update.call_args_list:
                    topic = c[0][0]
                    self.assertIsInstance(topic, CameraConfigUpdateTopic)
                    self.assertEqual(topic.update_type, CameraConfigUpdateEnum.detect)
                    published_cameras.add(topic.camera)

                self.assertEqual(published_cameras, {"front_door", "back_yard"})

                # Global publisher should NOT be called for wildcard
                mock_publisher.publisher.publish.assert_not_called()
        finally:
            os.unlink(config_path)

    @patch("frigate.api.app.find_config_file")
    def test_wildcard_detect_fps_update_requires_restart(self, mock_find_config):
        """A global detect.fps change is saved for restart, not broadcast.

        Global detect width, height, and fps size every camera's ffmpeg command
        and frame buffers, so they are never hot-reloaded even when the client
        sends requires_restart=0.
        """
        config_path = self._write_config_file()
        mock_find_config.return_value = config_path

        try:
            app, mock_publisher = self._create_app_with_publisher()
            with AuthTestClient(app) as client:
                resp = client.put(
                    "/config/set",
                    json={
                        "config_data": {"detect": {"fps": 15}},
                        "update_topic": "config/cameras/*/detect",
                        "requires_restart": 0,
                    },
                )

                self.assertEqual(resp.status_code, 200)
                data = resp.json()
                self.assertTrue(data["success"])
                self.assertIs(data["requires_restart"], True)
                self.assertEqual(
                    data["restart_reason"], "Restart required for: detect.fps"
                )

                mock_publisher.publish_update.assert_not_called()
                mock_publisher.publisher.publish.assert_not_called()

            with open(config_path) as f:
                saved = ruamel.yaml.YAML(typ="safe").load(f)
            self.assertEqual(saved["detect"]["fps"], 15)
        finally:
            os.unlink(config_path)

    @patch("frigate.api.app.find_config_file")
    def test_wildcard_motion_update_fans_out(self, mock_find_config):
        """config/cameras/*/motion fans out to all cameras."""
        config_path = self._write_config_file()
        mock_find_config.return_value = config_path

        try:
            app, mock_publisher = self._create_app_with_publisher()
            with AuthTestClient(app) as client:
                resp = client.put(
                    "/config/set",
                    json={
                        "config_data": {"motion": {"threshold": 30}},
                        "update_topic": "config/cameras/*/motion",
                        "requires_restart": 0,
                    },
                )

                self.assertEqual(resp.status_code, 200)

                published_cameras = set()
                for c in mock_publisher.publish_update.call_args_list:
                    topic = c[0][0]
                    self.assertEqual(topic.update_type, CameraConfigUpdateEnum.motion)
                    published_cameras.add(topic.camera)

                self.assertEqual(published_cameras, {"front_door", "back_yard"})
        finally:
            os.unlink(config_path)

    @patch("frigate.api.app.find_config_file")
    def test_camera_specific_topic_only_updates_one_camera(self, mock_find_config):
        """config/cameras/front_door/detect only updates front_door."""
        config_path = self._write_config_file()
        mock_find_config.return_value = config_path

        try:
            app, mock_publisher = self._create_app_with_publisher()
            with AuthTestClient(app) as client:
                resp = client.put(
                    "/config/set",
                    json={
                        "config_data": {
                            "cameras": {
                                "front_door": {"detect": {"annotation_offset": 40}}
                            }
                        },
                        "update_topic": "config/cameras/front_door/detect",
                        "requires_restart": 0,
                    },
                )

                self.assertEqual(resp.status_code, 200)
                self.assertNotIn("requires_restart", resp.json())

                # Only one camera updated
                self.assertEqual(mock_publisher.publish_update.call_count, 1)
                topic, settings = mock_publisher.publish_update.call_args[0]
                self.assertEqual(topic.camera, "front_door")
                self.assertEqual(topic.update_type, CameraConfigUpdateEnum.detect)
                self.assertEqual(settings.annotation_offset, 40)

                # Global publisher should NOT be called
                mock_publisher.publisher.publish.assert_not_called()
        finally:
            os.unlink(config_path)

    @patch("frigate.api.app.calculate_camera_recycle_shm_plan")
    @patch("frigate.api.app.find_config_file")
    def test_camera_specific_detect_fps_recycles_one_camera(
        self, mock_find_config, mock_shm_plan
    ):
        """A camera detect.fps change recycles that camera and no other.

        The new fps only takes effect once the camera processes are rebuilt, so
        the save also sends the sections derived from detect, then refresh.
        """
        config_path = self._write_config_file()
        mock_find_config.return_value = config_path
        # keep the result independent of the host's /dev/shm size
        mock_shm_plan.return_value = {"feasible": True}

        try:
            app, mock_publisher = self._create_app_with_publisher()
            with AuthTestClient(app) as client:
                resp = client.put(
                    "/config/set",
                    json={
                        "config_data": {
                            "cameras": {"front_door": {"detect": {"fps": 20}}}
                        },
                        "update_topic": "config/cameras/front_door/detect",
                        "requires_restart": 0,
                    },
                )

                self.assertEqual(resp.status_code, 200)
                self.assertNotIn("requires_restart", resp.json())

                # refresh makes the camera maintainer rebuild the processes, so it
                # must follow the section updates
                published = [
                    call[0] for call in mock_publisher.publish_update.call_args_list
                ]
                self.assertEqual(
                    [topic.topic for topic, _ in published],
                    [
                        "config/cameras/front_door/detect",
                        "config/cameras/front_door/motion",
                        "config/cameras/front_door/objects",
                        "config/cameras/front_door/refresh",
                    ],
                )

                camera_config = app.frigate_config.cameras["front_door"]
                self.assertEqual(camera_config.detect.fps, 20)
                for (_, settings), expected in zip(
                    published,
                    [
                        camera_config.detect,
                        camera_config.motion,
                        camera_config.objects,
                        camera_config,
                    ],
                    strict=True,
                ):
                    self.assertIs(settings, expected)

                # Global publisher should NOT be called
                mock_publisher.publisher.publish.assert_not_called()
        finally:
            os.unlink(config_path)

    @patch("frigate.api.app.calculate_camera_recycle_shm_plan")
    @patch("frigate.api.app.find_config_file")
    def test_a_size_that_does_not_fit_is_never_published(
        self, mock_find_config, mock_shm_plan
    ):
        """Processes keep the running size until the restart, on every save."""
        self.minimal_config["cameras"]["back_yard"]["zones"] = {
            "yard": {"coordinates": "0,0,1,0,1,1,0,1"}
        }
        config_path = self._write_config_file()
        self.addCleanup(os.unlink, config_path)
        mock_find_config.return_value = config_path
        mock_shm_plan.return_value = {"feasible": False, "reason": "too small"}
        app, mock_publisher = self._create_app_with_publisher()

        def save(client, detect: dict) -> tuple[dict, list]:
            mock_publisher.publish_update.reset_mock()
            resp = client.put(
                "/config/set",
                json={
                    "config_data": {"cameras": {"back_yard": {"detect": detect}}},
                    "update_topic": "config/cameras/back_yard/detect",
                    "requires_restart": 0,
                },
            )
            self.assertEqual(resp.status_code, 200)
            return resp.json(), [
                call.args[1] for call in mock_publisher.publish_update.call_args_list
            ]

        with AuthTestClient(app) as client:
            # saving the same size again must not skip the check
            for _ in range(2):
                body, published = save(client, {"width": 1920, "height": 1080})
                self.assertTrue(body["requires_restart"])
                self.assertEqual(published, [])

            # another field of the same section still applies right away
            body, published = save(client, {"annotation_offset": 40})
            self.assertNotIn("requires_restart", body)
            (detect,) = published
            self.assertEqual(
                (detect.width, detect.height, detect.annotation_offset),
                (1280, 720, 40),
            )

            # everything that depends on the size matches the running frames
            camera = app.frigate_config.cameras["back_yard"]
            self.assertEqual(camera.frame_shape, (720, 1280))

            # derived from the frame rate, which has to stay the running one
            save(client, {"fps": 20})
            detect = app.frigate_config.cameras["back_yard"].detect
            self.assertEqual((detect.fps, detect.max_disappeared), (10, 50))
            self.assertEqual(detect.stationary.threshold, 100)
            camera = app.frigate_config.cameras["back_yard"]
            self.assertEqual(camera.motion.rasterized_mask.shape, (720, 1280))
            self.assertEqual(camera.zones["yard"].contour.max(axis=0).tolist()[0], 1280)

            # the settings page shows what was saved
            shown = client.get("/config").json()["cameras"]["back_yard"]["detect"]
            self.assertEqual((shown["width"], shown["height"]), (1920, 1080))

            # once it fits, the same save applies it
            mock_shm_plan.return_value = {"feasible": True}
            body, published = save(client, {"width": 1920, "height": 1080})
            self.assertNotIn("requires_restart", body)
            self.assertEqual(published[0].width, 1920)
            self.assertEqual(app.frame_settings.waiting, {})

    def _create_app_with_profile(self, detect: dict, active_at_start: bool):
        """Create an app whose back_yard camera has a profile named away."""
        self.minimal_config["profiles"] = {"away": {"friendly_name": "Away"}}
        self.minimal_config["cameras"]["back_yard"]["profiles"] = {
            "away": {"detect": detect}
        }
        config_path = self._write_config_file()
        self.addCleanup(os.unlink, config_path)
        patcher = patch("frigate.api.app.find_config_file", return_value=config_path)
        patcher.start()
        self.addCleanup(patcher.stop)
        patcher = patch.object(ProfileManager, "_persist_active_profile")
        patcher.start()
        self.addCleanup(patcher.stop)
        app, mock_publisher = self._create_app_with_publisher()
        manager = ProfileManager(app.frigate_config, mock_publisher)

        if active_at_start:
            self.assertIsNone(manager.activate_profile("away"))

        # the cameras start with the config as it is now
        app.frame_settings = RunningFrameSettings(app.frigate_config)
        manager.frame_settings = app.frame_settings
        app.profile_manager = manager

        if not active_at_start:
            self.assertIsNone(manager.activate_profile("away"))

        mock_publisher.publish_update.reset_mock()
        return app, mock_publisher, manager

    def _save_back_yard_detect(self, client, detect: dict, restart: int = 0) -> dict:
        resp = client.put(
            "/config/set",
            json={
                "config_data": {"cameras": {"back_yard": {"detect": detect}}},
                "update_topic": "config/cameras/back_yard/detect",
                "requires_restart": restart,
            },
        )
        self.assertEqual(resp.status_code, 200)
        return resp.json()

    @patch("frigate.api.app.calculate_camera_recycle_shm_plan")
    def test_other_detect_settings_do_not_recycle_with_a_profile(self, mock_shm_plan):
        # the camera runs with the profile only if it was active at the start
        for active_at_start, running_fps in ((True, 7), (False, 10)):
            with self.subTest(active_at_start=active_at_start):
                app, mock_publisher, _ = self._create_app_with_profile(
                    {"fps": 7}, active_at_start
                )

                with AuthTestClient(app) as client:
                    body = self._save_back_yard_detect(client, {"min_initialized": 4})

                self.assertNotIn("requires_restart", body)
                mock_shm_plan.assert_not_called()
                self.assertEqual(app.frigate_config.active_profile, "away")
                topics = [
                    call.args[0].topic
                    for call in mock_publisher.publish_update.call_args_list
                ]
                self.assertEqual(topics, ["config/cameras/back_yard/detect"])
                published = mock_publisher.publish_update.call_args.args[1]
                self.assertEqual(published.fps, running_fps)

    @patch("frigate.api.app.calculate_camera_recycle_shm_plan")
    def test_saving_the_base_value_again_keeps_a_profile_camera_running(
        self, mock_shm_plan
    ):
        app, mock_publisher, _ = self._create_app_with_profile({"fps": 7}, True)

        with AuthTestClient(app) as client:
            body = self._save_back_yard_detect(client, {"fps": 10})

        self.assertNotIn("requires_restart", body)
        mock_shm_plan.assert_not_called()
        self.assertEqual(app.frame_settings.waiting, {})
        self.assertEqual(mock_publisher.publish_update.call_args.args[1].fps, 7)

    def test_settings_waiting_for_a_restart_with_a_profile(self):
        app, mock_publisher, manager = self._create_app_with_profile({"fps": 7}, False)

        def shown(client) -> dict:
            return client.get("/config").json()["cameras"]["back_yard"]

        with AuthTestClient(app) as client:
            # the profile cannot change the frame rate of a running camera
            self.assertEqual(app.frigate_config.cameras["back_yard"].detect.fps, 10)
            self.assertEqual(shown(client)["detect"]["fps"], 7)

            self._save_back_yard_detect(client, {"width": 1920, "height": 1080}, 1)
            camera = shown(client)
            self.assertEqual(camera["detect"]["width"], 1920)
            self.assertEqual(camera["detect"]["fps"], 7)
            self.assertEqual(camera["base_config"]["detect"]["width"], 1920)
            self.assertEqual(camera["base_config"]["detect"]["fps"], 10)

            # switching the profile must not send the waiting size either
            mock_publisher.publish_update.reset_mock()
            manager.activate_profile(None)
            sizes = {
                call.args[1].width
                for call in mock_publisher.publish_update.call_args_list
                if call.args[0].topic == "config/cameras/back_yard/detect"
            }
            self.assertEqual(sizes, {1280})
            self.assertEqual(shown(client)["detect"]["width"], 1920)
            self.assertEqual(shown(client)["detect"]["fps"], 10)

    def test_a_profile_size_that_waits_is_reported(self):
        app, _, _ = self._create_app_with_profile({"annotation_offset": 5}, True)

        with AuthTestClient(app) as client:
            resp = client.put(
                "/config/set",
                json={
                    "config_data": {
                        "cameras": {
                            "back_yard": {"profiles": {"away": {"detect": {"fps": 7}}}}
                        }
                    },
                    "requires_restart": 0,
                },
            )
            self.assertEqual(resp.status_code, 200)
            self.assertTrue(resp.json()["requires_restart"])

        self.assertEqual(
            app.frame_settings.waiting["back_yard"]["detect"]["fps"],
            7,
        )
        self.assertIn(
            "cameras.back_yard.profiles.away.detect.fps",
            [entry["key"] for entry in app.restart_state.snapshot()["pending_changes"]],
        )

    @patch("frigate.api.app.calculate_camera_recycle_shm_plan")
    @patch("frigate.api.app.find_config_file")
    def test_shm_plan_counts_other_cameras_with_their_running_size(
        self, mock_find_config, mock_shm_plan
    ):
        self.minimal_config["cameras"]["front"] = copy.deepcopy(
            self.minimal_config["cameras"]["back_yard"]
        )
        config_path = self._write_config_file()
        self.addCleanup(os.unlink, config_path)
        mock_find_config.return_value = config_path
        planned: list[dict[str, int]] = []

        # the config changes afterwards, so read it during the call
        def plan(config, *args, **kwargs) -> dict:
            planned.append({n: c.detect.width for n, c in config.cameras.items()})
            return {"feasible": True, "shm_frame_count": 20}

        mock_shm_plan.side_effect = plan
        app, _ = self._create_app_with_publisher()

        def save(client, camera: str, width: int, restart: int) -> None:
            resp = client.put(
                "/config/set",
                json={
                    "config_data": {"cameras": {camera: {"detect": {"width": width}}}},
                    "update_topic": f"config/cameras/{camera}/detect",
                    "requires_restart": restart,
                },
            )
            self.assertEqual(resp.status_code, 200)

        with AuthTestClient(app) as client:
            save(client, "front", 640, 1)
            save(client, "back_yard", 1920, 0)

        self.assertEqual(len(planned), 1)
        self.assertEqual(planned[0]["back_yard"], 1920)
        self.assertEqual(planned[0]["front"], 1280)

    @patch("frigate.api.app.find_config_file")
    def test_cameras_resized_together_share_the_free_memory(self, mock_find_config):
        self.minimal_config["cameras"]["front"] = copy.deepcopy(
            self.minimal_config["cameras"]["back_yard"]
        )
        config_path = self._write_config_file()
        self.addCleanup(os.unlink, config_path)
        mock_find_config.return_value = config_path
        app, mock_publisher = self._create_app_with_publisher()
        app.camera_maintainer = SimpleNamespace(
            camera_shm_counts={"back_yard": 10, "front": 10}, shm_count=10
        )
        size = {"width": 1920, "height": 1080}

        # enough for either of the cameras, but not for both
        usage = SimpleNamespace(total=400 << 20, used=340 << 20, free=60 << 20)

        with (
            AuthTestClient(app) as client,
            patch("frigate.api.app.shutil.disk_usage", return_value=usage),
        ):
            resp = client.put(
                "/config/set",
                json={
                    "config_data": {
                        "cameras": {
                            "back_yard": {"detect": size},
                            "front": {"detect": size},
                        }
                    },
                    "requires_restart": 0,
                },
            )

        self.assertEqual(resp.status_code, 200)
        self.assertTrue(resp.json()["requires_restart"])
        cameras = app.frigate_config.cameras
        self.assertEqual(cameras["back_yard"].detect.width, 1920)
        self.assertEqual(cameras["front"].detect.width, 1280)
        self.assertEqual(app.frame_settings.waiting, {"front": {"detect": size}})
        refreshed = [
            call.args[0].topic
            for call in mock_publisher.publish_update.call_args_list
            if call.args[0].topic.endswith("/refresh")
        ]
        self.assertEqual(refreshed, ["config/cameras/back_yard/refresh"])

    @patch("frigate.api.app.find_config_file")
    def test_only_changed_settings_wait_for_a_restart(self, mock_find_config):
        config_path = self._write_config_file()
        self.addCleanup(os.unlink, config_path)
        mock_find_config.return_value = config_path
        app, _ = self._create_app_with_publisher()

        def pending() -> list[str]:
            return [
                entry["key"]
                for entry in app.restart_state.snapshot()["pending_changes"]
            ]

        with AuthTestClient(app) as client:
            self._save_back_yard_detect(client, {"width": 1920}, 1)
            self.assertEqual(
                app.frame_settings.waiting, {"back_yard": {"detect": {"width": 1920}}}
            )
            self._save_back_yard_detect(client, {"fps": 10})
            self.assertEqual(pending(), ["cameras.back_yard.detect.width"])

            # the memory only size replaces the saved one and leaves nothing behind
            with patch(
                "frigate.api.app.calculate_camera_recycle_shm_plan",
                return_value={"feasible": True},
            ):
                resp = client.put(
                    "/config/set",
                    json={
                        "config_data": {
                            "cameras": {"back_yard": {"detect": {"width": 640}}}
                        },
                        "update_topic": "config/cameras/back_yard/detect",
                        "requires_restart": 0,
                        "skip_save": True,
                    },
                )

            self.assertEqual(resp.status_code, 200)
            self.assertEqual(app.frame_settings.waiting, {})
            shown = client.get("/config").json()["cameras"]["back_yard"]["detect"]
            self.assertEqual(shown["width"], 640)

    def test_a_camera_added_again_starts_with_its_new_size(self):
        app, _ = self._create_app_with_publisher()
        config = FrigateConfig(**self.minimal_config)
        camera = config.cameras.pop("back_yard")
        app.frame_settings.hold(config)
        camera.detect.width = 640
        config.cameras["back_yard"] = camera
        app.frame_settings.hold(config)

        self.assertEqual(camera.detect.width, 640)
        self.assertEqual(app.frame_settings.waiting, {})

    @patch("frigate.api.app.calculate_camera_recycle_shm_plan")
    def test_an_in_memory_size_that_does_not_fit_changes_nothing(self, mock_shm_plan):
        mock_shm_plan.return_value = {"feasible": False, "reason": "too small"}
        app, mock_publisher = self._create_app_with_publisher()

        with AuthTestClient(app) as client:
            resp = client.put(
                "/config/set",
                json={
                    "config_data": {
                        "cameras": {"back_yard": {"detect": {"width": 640}}}
                    },
                    "update_topic": "config/cameras/back_yard/detect",
                    "requires_restart": 0,
                    "skip_save": True,
                },
            )

        self.assertTrue(resp.json()["requires_restart"])
        self.assertEqual(app.frigate_config.cameras["back_yard"].detect.width, 1280)
        mock_publisher.publish_update.assert_not_called()

    @patch("frigate.api.app.find_config_file")
    def test_raw_save_waits_for_other_config_writes(self, mock_find_config):
        config_path = self._write_config_file()
        self.addCleanup(os.unlink, config_path)
        mock_find_config.return_value = config_path
        app, _ = self._create_app_with_publisher()

        with open(config_path) as f:
            content = f.read()

        for error in (Timeout("config.lock"), PermissionError()):
            with (
                AuthTestClient(app) as client,
                patch("frigate.api.app.FileLock", side_effect=error),
            ):
                resp = client.post(
                    "/config/save?save_option=saveonly",
                    content=content + "# edited\n",
                    headers={"Content-Type": "text/plain"},
                )

            self.assertEqual(resp.status_code, 400)

        with open(config_path) as f:
            self.assertEqual(f.read(), content)

    @patch("frigate.api.app.find_config_file")
    def test_wildcard_sends_merged_per_camera_config(self, mock_find_config):
        """Wildcard fan-out sends each camera's own merged config."""
        # explicit override that must win over the new global value
        self.minimal_config["cameras"]["back_yard"]["detect"]["annotation_offset"] = -20

        config_path = self._write_config_file()
        mock_find_config.return_value = config_path

        try:
            app, mock_publisher = self._create_app_with_publisher()
            with AuthTestClient(app) as client:
                resp = client.put(
                    "/config/set",
                    json={
                        "config_data": {"detect": {"annotation_offset": 40}},
                        "update_topic": "config/cameras/*/detect",
                        "requires_restart": 0,
                    },
                )

                self.assertEqual(resp.status_code, 200)

                self.assertEqual(mock_publisher.publish_update.call_count, 2)
                published = {
                    call[0][0].camera: call[0][1]
                    for call in mock_publisher.publish_update.call_args_list
                }
                self.assertEqual(set(published), {"front_door", "back_yard"})

                # front_door inherits the new global value, back_yard keeps its
                # override, and both keep their own resolution and fps
                front_door = published["front_door"]
                self.assertEqual(front_door.annotation_offset, 40)
                self.assertEqual(
                    (front_door.width, front_door.height, front_door.fps),
                    (1920, 1080, 5),
                )
                back_yard = published["back_yard"]
                self.assertEqual(back_yard.annotation_offset, -20)
                self.assertEqual(
                    (back_yard.width, back_yard.height, back_yard.fps),
                    (1280, 720, 10),
                )
        finally:
            os.unlink(config_path)

    @patch("frigate.api.app.find_config_file")
    def test_non_camera_global_topic_uses_generic_publish(self, mock_find_config):
        """Non-camera topics (e.g. config/live) use the generic publisher."""
        config_path = self._write_config_file()
        mock_find_config.return_value = config_path

        try:
            app, mock_publisher = self._create_app_with_publisher()
            with AuthTestClient(app) as client:
                resp = client.put(
                    "/config/set",
                    json={
                        "config_data": {"live": {"height": 720}},
                        "update_topic": "config/live",
                        "requires_restart": 0,
                    },
                )

                self.assertEqual(resp.status_code, 200)

                # Global topic publisher called
                mock_publisher.publisher.publish.assert_called_once()

                # Camera-level publish_update NOT called
                mock_publisher.publish_update.assert_not_called()
        finally:
            os.unlink(config_path)

    @patch("frigate.api.app.find_config_file")
    def test_global_birdseye_save_fans_out_resolved_camera_configs(
        self, mock_find_config
    ):
        """A global birdseye save must also publish the per-camera values.

        Global birdseye only seeds enabled and mode; the camera copies are what
        the output process actually reads. Sending just the global object makes
        a worker guess which cameras were inheriting, and the only available
        guess (mode still equals the previous global) wrongly claims a camera
        whose explicit yaml mode happens to match.
        """
        self.minimal_config["birdseye"] = {"enabled": True, "mode": "motion"}
        # explicit override that matches the global value being replaced
        self.minimal_config["cameras"]["front_door"]["birdseye"] = {"mode": "motion"}

        config_path = self._write_config_file()
        mock_find_config.return_value = config_path

        try:
            app, mock_publisher = self._create_app_with_publisher()
            with AuthTestClient(app) as client:
                resp = client.put(
                    "/config/set",
                    json={
                        "config_data": {"birdseye": {"mode": "continuous"}},
                        "update_topic": "config/birdseye",
                        "requires_restart": 0,
                    },
                )

                self.assertEqual(resp.status_code, 200)

                # the global object still goes out on its own topic
                mock_publisher.publisher.publish.assert_called_once()
                topic, settings = mock_publisher.publisher.publish.call_args[0]
                self.assertEqual(topic, "config/birdseye")
                self.assertEqual(settings.mode.value, "continuous")

                published = {
                    call[0][0].camera: call[0][1]
                    for call in mock_publisher.publish_update.call_args_list
                }
                self.assertEqual(set(published), {"front_door", "back_yard"})

                for call in mock_publisher.publish_update.call_args_list:
                    self.assertEqual(
                        call[0][0].update_type, CameraConfigUpdateEnum.birdseye
                    )

                # the override survives, the inheriting camera follows global
                self.assertEqual(published["front_door"].mode.value, "motion")
                self.assertEqual(published["back_yard"].mode.value, "continuous")
        finally:
            os.unlink(config_path)

    @patch("frigate.api.app.find_config_file")
    def test_save_updates_the_config_holder(self, mock_find_config):
        """A save must move the holder onto the freshly parsed config.

        FrigateApp reads the holder when the watchdog rebuilds a crashed
        process; if the save leaves it on the boot config, that process comes
        back having lost every change made since Frigate started.
        """
        from fastapi import Request

        from frigate.api.auth import get_allowed_cameras_for_filter, get_current_user
        from frigate.api.fastapi_app import create_fastapi_app

        config_path = self._write_config_file()
        mock_find_config.return_value = config_path

        mock_publisher = Mock(spec=CameraConfigUpdatePublisher)
        mock_publisher.publisher = MagicMock()
        boot_config = FrigateConfig(**self.minimal_config)
        holder = ConfigHolder(boot_config)

        try:
            app = create_fastapi_app(
                boot_config,
                self.db,
                None,
                None,
                None,
                None,
                None,
                None,
                mock_publisher,
                None,
                enforce_default_admin=False,
                config_holder=holder,
            )

            async def mock_get_current_user(request: Request):
                return {"username": "admin", "role": "admin"}

            async def mock_get_allowed_cameras_for_filter(request: Request):
                return list(self.minimal_config.get("cameras", {}).keys())

            app.dependency_overrides[get_current_user] = mock_get_current_user
            app.dependency_overrides[get_allowed_cameras_for_filter] = (
                mock_get_allowed_cameras_for_filter
            )

            with AuthTestClient(app) as client:
                resp = client.put(
                    "/config/set",
                    json={
                        "config_data": {"birdseye": {"inactivity_threshold": 5}},
                        "update_topic": "config/birdseye",
                        "requires_restart": 0,
                    },
                )

                self.assertEqual(resp.status_code, 200)

            self.assertIsNot(holder.config, boot_config)
            self.assertIs(holder.config, app.frigate_config)
            self.assertEqual(holder.config.birdseye.inactivity_threshold, 5)
        finally:
            os.unlink(config_path)


class TestMaskedCameraPathRestoration(BaseTestHttp):
    """Test content-based credential restoration and masked clone/edit rejection."""

    def setUp(self):
        super().setUp(models=[Event, Recordings, ReviewSegment])
        self.multi_input_config = {
            "mqtt": {"host": "mqtt"},
            "cameras": {
                "front_door": {
                    "ffmpeg": {
                        "inputs": [
                            {
                                "path": "rtsp://admin:secret1@10.0.0.10:554/main",
                                "roles": ["record"],
                            },
                            {
                                "path": "rtsp://viewer:secret2@10.0.0.10:554/sub",
                                "roles": ["detect"],
                            },
                        ]
                    },
                    "detect": {"height": 720, "width": 1280, "fps": 5},
                }
            },
        }

    def _create_app(self, raw_cfg: dict | None = None):
        from fastapi import Request

        from frigate.api.auth import get_allowed_cameras_for_filter, get_current_user
        from frigate.api.fastapi_app import create_fastapi_app

        cfg_dict = raw_cfg or self.multi_input_config
        mock_publisher = Mock(spec=CameraConfigUpdatePublisher)
        mock_publisher.publisher = MagicMock()
        app = create_fastapi_app(
            FrigateConfig(**cfg_dict),
            self.db,
            None,
            None,
            None,
            None,
            None,
            None,
            mock_publisher,
            None,
            enforce_default_admin=False,
        )

        async def mock_get_current_user(request: Request):
            return {"username": "admin", "role": "admin"}

        async def mock_get_allowed_cameras_for_filter(request: Request):
            return list(cfg_dict["cameras"].keys())

        app.dependency_overrides[get_current_user] = mock_get_current_user
        app.dependency_overrides[get_allowed_cameras_for_filter] = (
            mock_get_allowed_cameras_for_filter
        )
        return app

    def _write_config_file(self) -> str:
        yaml = ruamel.yaml.YAML()
        with tempfile.NamedTemporaryFile(mode="w", suffix=".yml", delete=False) as f:
            yaml.dump(self.multi_input_config, f)
            return f.name

    @patch("frigate.api.app.find_config_file")
    def test_deleting_first_input_restores_remaining_by_content(self, mock_find_config):
        config_path = self._write_config_file()
        mock_find_config.return_value = config_path

        try:
            app = self._create_app()
            with AuthTestClient(app) as client:
                # Delete inputs[0] (/main), keeping masked inputs[1] (/sub) at index 0
                resp = client.put(
                    "/config/set",
                    json={
                        "config_data": {
                            "cameras": {
                                "front_door": {
                                    "ffmpeg": {
                                        "inputs": [
                                            {
                                                "path": "rtsp://*:*@10.0.0.10:554/sub",
                                                "roles": ["detect", "record"],
                                            }
                                        ]
                                    }
                                }
                            }
                        },
                        "requires_restart": 0,
                        "update_topic": "config/cameras/front_door/ffmpeg",
                    },
                )
                self.assertEqual(resp.status_code, 200, resp.text)

            with open(config_path) as f:
                saved = ruamel.yaml.YAML(typ="safe").load(f)
            inputs = saved["cameras"]["front_door"]["ffmpeg"]["inputs"]
            self.assertEqual(len(inputs), 1)
            self.assertEqual(
                inputs[0]["path"], "rtsp://viewer:secret2@10.0.0.10:554/sub"
            )
        finally:
            os.unlink(config_path)

    @patch("frigate.api.app.find_config_file")
    def test_reordering_masked_inputs_preserves_each_streams_credentials(
        self, mock_find_config
    ):
        config_path = self._write_config_file()
        mock_find_config.return_value = config_path

        try:
            app = self._create_app()
            with AuthTestClient(app) as client:
                resp = client.put(
                    "/config/set",
                    json={
                        "config_data": {
                            "cameras": {
                                "front_door": {
                                    "ffmpeg": {
                                        "inputs": [
                                            {
                                                "path": "rtsp://*:*@10.0.0.10:554/sub",
                                                "roles": ["detect"],
                                            },
                                            {
                                                "path": "rtsp://*:*@10.0.0.10:554/main",
                                                "roles": ["record"],
                                            },
                                        ]
                                    }
                                }
                            }
                        },
                        "requires_restart": 0,
                        "update_topic": "config/cameras/front_door/ffmpeg",
                    },
                )
                self.assertEqual(resp.status_code, 200, resp.text)

            with open(config_path) as f:
                saved = ruamel.yaml.YAML(typ="safe").load(f)
            inputs = saved["cameras"]["front_door"]["ffmpeg"]["inputs"]
            self.assertEqual(
                [i["path"] for i in inputs],
                [
                    "rtsp://viewer:secret2@10.0.0.10:554/sub",
                    "rtsp://admin:secret1@10.0.0.10:554/main",
                ],
            )
        finally:
            os.unlink(config_path)

    @patch("frigate.api.app.find_config_file")
    def test_unresolved_masked_path_on_edit_or_clone_returns_400(
        self, mock_find_config
    ):
        config_path = self._write_config_file()
        mock_find_config.return_value = config_path

        try:
            with open(config_path) as f:
                initial_raw = f.read()

            app = self._create_app()
            with AuthTestClient(app) as client:
                edit_resp = client.put(
                    "/config/set",
                    json={
                        "config_data": {
                            "cameras": {
                                "front_door": {
                                    "ffmpeg": {
                                        "inputs": [
                                            {
                                                "path": "rtsp://*:*@10.0.0.11:554/changed",
                                                "roles": ["detect"],
                                            }
                                        ]
                                    }
                                }
                            }
                        },
                        "requires_restart": 0,
                        "update_topic": "config/cameras/front_door/ffmpeg",
                    },
                )
                self.assertEqual(edit_resp.status_code, 400, edit_resp.text)

                clone_resp = client.put(
                    "/config/set",
                    json={
                        "config_data": {
                            "cameras": {
                                "front_door_copy": {
                                    "ffmpeg": {
                                        "inputs": [
                                            {
                                                "path": "rtsp://*:*@10.0.0.10:554/main",
                                                "roles": ["detect", "record"],
                                            }
                                        ]
                                    }
                                }
                            }
                        },
                        "requires_restart": 0,
                        "update_topic": "config/cameras/front_door_copy/add",
                    },
                )
                self.assertEqual(clone_resp.status_code, 400, clone_resp.text)

            with open(config_path) as f:
                self.assertEqual(f.read(), initial_raw)
        finally:
            os.unlink(config_path)

    def _duplicate_masked_config(self) -> dict:
        return {
            **self.multi_input_config,
            "cameras": {
                "front_door": {
                    "ffmpeg": {
                        "inputs": [
                            {
                                "path": "rtsp://alice:p1@10.0.0.10:554/stream",
                                "roles": ["detect"],
                            },
                            {
                                "path": "rtsp://bob:p2@10.0.0.10:554/stream",
                                "roles": ["record"],
                            },
                            {
                                "path": "rtsp://cam:p3@10.0.0.10:554/aux",
                                "roles": ["audio"],
                            },
                        ]
                    },
                    "detect": {"height": 720, "width": 1280, "fps": 5},
                }
            },
        }

    def _write_custom_config_file(self, data: dict) -> str:
        yaml = ruamel.yaml.YAML()
        with tempfile.NamedTemporaryFile(mode="w", suffix=".yml", delete=False) as f:
            yaml.dump(data, f)
            return f.name

    @patch("frigate.api.app.find_config_file")
    def test_duplicate_masked_urls_reject_delete_or_reorder_and_preserve_in_place_edits(
        self, mock_find_config
    ):
        from fastapi import Request

        from frigate.api.auth import get_allowed_cameras_for_filter, get_current_user
        from frigate.api.fastapi_app import create_fastapi_app

        raw_cfg = self._duplicate_masked_config()
        config_path = self._write_custom_config_file(raw_cfg)
        mock_find_config.return_value = config_path

        try:
            with open(config_path) as f:
                initial_raw = f.read()

            mock_publisher = Mock(spec=CameraConfigUpdatePublisher)
            mock_publisher.publisher = MagicMock()
            app = create_fastapi_app(
                FrigateConfig(**raw_cfg),
                self.db,
                None,
                None,
                None,
                None,
                None,
                None,
                mock_publisher,
                None,
                enforce_default_admin=False,
            )

            async def mock_user(request: Request):
                return {"username": "admin", "role": "admin"}

            async def mock_cams(request: Request):
                return ["front_door"]

            app.dependency_overrides[get_current_user] = mock_user
            app.dependency_overrides[get_allowed_cameras_for_filter] = mock_cams

            with AuthTestClient(app) as client:
                # Deleting one of two duplicate masked inputs is ambiguous -> 400
                del_resp = client.put(
                    "/config/set",
                    json={
                        "config_data": {
                            "cameras": {
                                "front_door": {
                                    "ffmpeg": {
                                        "inputs": [
                                            {
                                                "path": "rtsp://*:*@10.0.0.10:554/stream",
                                                "roles": ["record"],
                                            },
                                            {
                                                "path": "rtsp://*:*@10.0.0.10:554/aux",
                                                "roles": ["audio"],
                                            },
                                        ]
                                    }
                                }
                            }
                        },
                        "requires_restart": 0,
                        "update_topic": "config/cameras/front_door/ffmpeg",
                    },
                )
                self.assertEqual(del_resp.status_code, 400, del_resp.text)

                # Editing roles on duplicate masked inputs (breaking (path, roles) identity) -> 400
                role_edit_resp = client.put(
                    "/config/set",
                    json={
                        "config_data": {
                            "cameras": {
                                "front_door": {
                                    "ffmpeg": {
                                        "inputs": [
                                            {
                                                "path": "rtsp://*:*@10.0.0.10:554/stream",
                                                "roles": ["detect", "audio"],
                                            },
                                            {
                                                "path": "rtsp://*:*@10.0.0.10:554/stream",
                                                "roles": ["record"],
                                            },
                                            {
                                                "path": "rtsp://*:*@10.0.0.10:554/aux",
                                                "roles": [],
                                            },
                                        ]
                                    }
                                }
                            }
                        },
                        "requires_restart": 0,
                        "update_topic": "config/cameras/front_door/ffmpeg",
                    },
                )
                self.assertEqual(role_edit_resp.status_code, 400, role_edit_resp.text)

                with open(config_path) as f:
                    self.assertEqual(f.read(), initial_raw)

                # Deleting the unrelated /aux stream AND swapping [detect, record] -> [record, detect]
                # preserves each credential paired with its role
                swap_resp = client.put(
                    "/config/set",
                    json={
                        "config_data": {
                            "cameras": {
                                "front_door": {
                                    "ffmpeg": {
                                        "inputs": [
                                            {
                                                "path": "rtsp://*:*@10.0.0.10:554/stream",
                                                "roles": ["record"],
                                                "input_args": [
                                                    "-rtsp_transport",
                                                    "tcp",
                                                ],
                                            },
                                            {
                                                "path": "rtsp://*:*@10.0.0.10:554/stream",
                                                "roles": ["detect"],
                                            },
                                        ]
                                    }
                                }
                            }
                        },
                        "requires_restart": 0,
                        "update_topic": "config/cameras/front_door/ffmpeg",
                    },
                )
                self.assertEqual(swap_resp.status_code, 200, swap_resp.text)

            with open(config_path) as f:
                saved = ruamel.yaml.YAML(typ="safe").load(f)
            inputs = saved["cameras"]["front_door"]["ffmpeg"]["inputs"]
            self.assertEqual(inputs[0]["roles"], ["record"])
            self.assertEqual(inputs[1]["roles"], ["detect"])
            self.assertEqual(inputs[0]["input_args"], ["-rtsp_transport", "tcp"])
            self.assertEqual(
                [i["path"] for i in inputs],
                [
                    "rtsp://bob:p2@10.0.0.10:554/stream",
                    "rtsp://alice:p1@10.0.0.10:554/stream",
                ],
            )
        finally:
            os.unlink(config_path)

    @patch("frigate.api.app.find_config_file")
    def test_duplicate_indistinguishable_roles_reject_position_shift(
        self, mock_find_config
    ):
        from fastapi import Request

        from frigate.api.auth import get_allowed_cameras_for_filter, get_current_user
        from frigate.api.fastapi_app import create_fastapi_app

        raw_cfg = {
            **self.multi_input_config,
            "cameras": {
                "front_door": {
                    "ffmpeg": {
                        "inputs": [
                            {
                                "path": "rtsp://alice:p1@10.0.0.10:554/stream",
                                "roles": [],
                            },
                            {
                                "path": "rtsp://bob:p2@10.0.0.10:554/stream",
                                "roles": [],
                            },
                            {
                                "path": "rtsp://cam:p3@10.0.0.10:554/aux",
                                "roles": ["detect"],
                            },
                        ]
                    },
                    "detect": {"height": 720, "width": 1280, "fps": 5},
                }
            },
        }
        config_path = self._write_custom_config_file(raw_cfg)
        mock_find_config.return_value = config_path

        try:
            with open(config_path) as f:
                initial_raw = f.read()

            mock_publisher = Mock(spec=CameraConfigUpdatePublisher)
            mock_publisher.publisher = MagicMock()
            app = create_fastapi_app(
                FrigateConfig(**raw_cfg),
                self.db,
                None,
                None,
                None,
                None,
                None,
                None,
                mock_publisher,
                None,
                enforce_default_admin=False,
            )

            async def mock_user(request: Request):
                return {"username": "admin", "role": "admin"}

            async def mock_cams(request: Request):
                return ["front_door"]

            app.dependency_overrides[get_current_user] = mock_user
            app.dependency_overrides[get_allowed_cameras_for_filter] = mock_cams

            with AuthTestClient(app) as client:
                shift_resp = client.put(
                    "/config/set",
                    json={
                        "config_data": {
                            "cameras": {
                                "front_door": {
                                    "ffmpeg": {
                                        "inputs": [
                                            {
                                                "path": "rtsp://*:*@10.0.0.10:554/aux",
                                                "roles": ["detect"],
                                            },
                                            {
                                                "path": "rtsp://*:*@10.0.0.10:554/stream",
                                                "roles": [],
                                            },
                                            {
                                                "path": "rtsp://*:*@10.0.0.10:554/stream",
                                                "roles": [],
                                            },
                                        ]
                                    }
                                }
                            }
                        },
                        "requires_restart": 0,
                        "update_topic": "config/cameras/front_door/ffmpeg",
                    },
                )
                self.assertEqual(shift_resp.status_code, 400, shift_resp.text)

            with open(config_path) as f:
                self.assertEqual(f.read(), initial_raw)
        finally:
            os.unlink(config_path)

    @patch("frigate.api.app.find_config_file")
    def test_preserves_env_var_template_in_masked_camera_path(self, mock_find_config):
        raw_cfg = {
            **self.multi_input_config,
            "cameras": {
                "front_door": {
                    "ffmpeg": {
                        "inputs": [
                            {
                                "path": "rtsp://{FRIGATE_TEST_RTSP_USER}:{FRIGATE_TEST_RTSP_PASS}@10.0.0.50:554/stream",
                                "roles": ["detect"],
                            }
                        ]
                    },
                    "detect": {"height": 720, "width": 1280, "fps": 5},
                }
            },
        }
        config_path = self._write_custom_config_file(raw_cfg)
        mock_find_config.return_value = config_path

        try:
            with patch.dict(
                "frigate.config.env.FRIGATE_ENV_VARS",
                {
                    "FRIGATE_TEST_RTSP_USER": "envuser",
                    "FRIGATE_TEST_RTSP_PASS": "envsecret",
                },
            ):
                app = self._create_app(raw_cfg)
                with AuthTestClient(app) as client:
                    resp = client.put(
                        "/config/set",
                        json={
                            "config_data": {
                                "cameras": {
                                    "front_door": {
                                        "ffmpeg": {
                                            "hwaccel_args": "preset-vaapi",
                                            "inputs": [
                                                {
                                                    "path": "rtsp://*:*@10.0.0.50:554/stream",
                                                    "roles": ["detect"],
                                                }
                                            ],
                                        }
                                    }
                                }
                            },
                            "requires_restart": 0,
                            "update_topic": "config/cameras/front_door/ffmpeg",
                        },
                    )
                    self.assertEqual(resp.status_code, 200, resp.text)
                    self.assertEqual(
                        app.frigate_config.cameras["front_door"].ffmpeg.inputs[0].path,
                        "rtsp://envuser:envsecret@10.0.0.50:554/stream",
                    )

            with open(config_path) as f:
                saved_raw = f.read()
            self.assertIn("{FRIGATE_TEST_RTSP_USER}", saved_raw)
            self.assertIn("{FRIGATE_TEST_RTSP_PASS}", saved_raw)
            self.assertNotIn("envsecret", saved_raw)
        finally:
            os.unlink(config_path)

    @patch("frigate.api.app.find_config_file")
    def test_duplicate_masked_paths_with_empty_roles_same_positions_succeeds(
        self, mock_find_config
    ):
        raw_cfg = {
            **self.multi_input_config,
            "cameras": {
                "front_door": {
                    "ffmpeg": {
                        "inputs": [
                            {
                                "path": "rtsp://alice:p1@10.0.0.10:554/stream",
                                "roles": [],
                            },
                            {
                                "path": "rtsp://bob:p2@10.0.0.10:554/stream",
                                "roles": [],
                            },
                            {
                                "path": "rtsp://cam:p3@10.0.0.10:554/aux",
                                "roles": ["detect"],
                            },
                        ]
                    },
                    "detect": {"height": 720, "width": 1280, "fps": 5},
                }
            },
        }
        config_path = self._write_custom_config_file(raw_cfg)
        mock_find_config.return_value = config_path

        try:
            app = self._create_app(raw_cfg)
            with AuthTestClient(app) as client:
                resp = client.put(
                    "/config/set",
                    json={
                        "config_data": {
                            "cameras": {
                                "front_door": {
                                    "ffmpeg": {
                                        "inputs": [
                                            {
                                                "path": "rtsp://*:*@10.0.0.10:554/stream",
                                                "roles": [],
                                                "input_args": [
                                                    "-rtsp_transport",
                                                    "tcp",
                                                ],
                                            },
                                            {
                                                "path": "rtsp://*:*@10.0.0.10:554/stream",
                                                "roles": [],
                                            },
                                            {
                                                "path": "rtsp://*:*@10.0.0.10:554/aux",
                                                "roles": ["detect"],
                                            },
                                        ]
                                    }
                                }
                            }
                        },
                        "requires_restart": 0,
                        "update_topic": "config/cameras/front_door/ffmpeg",
                    },
                )
                self.assertEqual(resp.status_code, 200, resp.text)

            with open(config_path) as f:
                saved = ruamel.yaml.YAML(typ="safe").load(f)
            inputs = saved["cameras"]["front_door"]["ffmpeg"]["inputs"]
            self.assertEqual(
                [i["path"] for i in inputs],
                [
                    "rtsp://alice:p1@10.0.0.10:554/stream",
                    "rtsp://bob:p2@10.0.0.10:554/stream",
                    "rtsp://cam:p3@10.0.0.10:554/aux",
                ],
            )
            self.assertEqual(inputs[0]["input_args"], ["-rtsp_transport", "tcp"])
        finally:
            os.unlink(config_path)

    @patch("frigate.api.app.find_config_file")
    def test_rejects_masked_camera_path_when_raw_yaml_missing_camera(
        self, mock_find_config
    ):
        raw_cfg = {
            **self.multi_input_config,
            "cameras": {
                "front_door": {
                    "ffmpeg": {
                        "inputs": [
                            {
                                "path": "rtsp://{FRIGATE_TEST_RTSP_USER}:{FRIGATE_TEST_RTSP_PASS}@10.0.0.50:554/stream",
                                "roles": ["detect"],
                            }
                        ]
                    },
                    "detect": {"height": 720, "width": 1280, "fps": 5},
                }
            },
        }
        disk_without_camera = {**self.multi_input_config, "cameras": {}}
        config_path = self._write_custom_config_file(disk_without_camera)
        mock_find_config.return_value = config_path

        try:
            with patch.dict(
                "frigate.config.env.FRIGATE_ENV_VARS",
                {
                    "FRIGATE_TEST_RTSP_USER": "envuser",
                    "FRIGATE_TEST_RTSP_PASS": "envsecret",
                },
            ):
                app = self._create_app(raw_cfg)
                payload = {
                    "config_data": {
                        "cameras": {
                            "front_door": {
                                "ffmpeg": {
                                    "hwaccel_args": "preset-vaapi",
                                    "inputs": [
                                        {
                                            "path": "rtsp://*:*@10.0.0.50:554/stream",
                                            "roles": ["detect"],
                                        }
                                    ],
                                }
                            }
                        }
                    },
                    "requires_restart": 0,
                    "update_topic": "config/cameras/front_door/ffmpeg",
                }
                with open(config_path) as f:
                    initial_raw = f.read()

                with AuthTestClient(app) as client:
                    resp = client.put("/config/set", json=payload)
                    self.assertEqual(resp.status_code, 400, resp.text)

                    with open(config_path) as f:
                        self.assertEqual(f.read(), initial_raw)

                    # Unparseable YAML on disk must also fail closed instead of writing expanded secrets.
                    with open(config_path, "w") as f:
                        f.write("cameras: [broken")
                    bad_yaml_resp = client.put("/config/set", json=payload)
                    self.assertEqual(bad_yaml_resp.status_code, 400, bad_yaml_resp.text)
                    with open(config_path) as f:
                        self.assertEqual(f.read(), "cameras: [broken")
        finally:
            os.unlink(config_path)


if __name__ == "__main__":
    unittest.main()
