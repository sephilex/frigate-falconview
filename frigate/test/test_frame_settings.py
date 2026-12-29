"""Tests for keeping the running frame settings in a changed config."""

import copy
import pickle
import unittest
from unittest.mock import MagicMock, patch

from frigate.config import FrigateConfig
from frigate.config.frame_settings import RunningFrameSettings
from frigate.config.profile_manager import ProfileManager
from frigate.const import REPLAY_CAMERA_PREFIX
from frigate.debug_replay import DebugReplayManager
from frigate.util.config import apply_section_update

RUNNING_AREA = int(1280 * 720 * 0.01)


def _config(detect: dict | None = None, **camera) -> FrigateConfig:
    return FrigateConfig(
        mqtt={"enabled": False},
        profiles={"away": {"friendly_name": "Away"}},
        cameras={
            "front": {
                "ffmpeg": {
                    "inputs": [
                        {"path": "rtsp://10.0.0.1:554/video", "roles": ["detect"]}
                    ]
                },
                "detect": {"width": 1280, "height": 720, "fps": 5, **(detect or {})},
                "objects": {
                    "track": ["person", "car"],
                    "filters": {
                        "person": {"min_area": 0.01},
                        "car": {"min_area": 500},
                    },
                },
                "zones": {
                    "yard": {
                        "coordinates": "0,0,1,0,1,1,0,1",
                        "filters": {"person": {"min_area": 0.01}},
                    }
                },
                **camera,
            }
        },
    )


class TestRunningFrameSettings(unittest.TestCase):
    LARGE = {"width": 2560, "height": 1440}

    def _areas(self, config: FrigateConfig) -> tuple[int, int, int]:
        camera = config.cameras["front"]
        return (
            camera.objects.filters["person"].min_area,
            camera.zones["yard"].filters["person"].min_area,
            camera.objects.filters["car"].min_area,
        )

    def test_percentage_areas_match_the_running_size(self) -> None:
        config = _config(self.LARGE)
        self.assertEqual(self._areas(config), (36864, 36864, 500))

        RunningFrameSettings(_config()).hold(config)

        self.assertEqual(config.cameras["front"].detect.width, 1280)
        self.assertEqual(self._areas(config), (RUNNING_AREA, RUNNING_AREA, 500))

    def test_percentage_areas_survive_an_objects_update(self) -> None:
        config = _config()
        camera = config.cameras["front"]

        self.assertIsNone(apply_section_update(camera, "objects", {"track": ["dog"]}))
        self.assertIsNone(apply_section_update(camera, "detect", self.LARGE))

        self.assertEqual(self._areas(config), (36864, 36864, 500))

    def test_percentage_areas_survive_profile_switches(self) -> None:
        profiles = {
            "away": {"objects": {"filters": {"person": {"min_area": 0.02}}}},
        }
        running = RunningFrameSettings(_config(profiles=profiles))
        config = _config(self.LARGE, profiles=profiles)

        with patch.object(ProfileManager, "_persist_active_profile"):
            manager = ProfileManager(config, MagicMock())
            manager.frame_settings = running
            running.hold(config)

            self.assertIsNone(manager.activate_profile("away"))
            self.assertEqual(self._areas(config)[0], 2 * RUNNING_AREA)
            self.assertIsNone(manager.activate_profile(None))

        self.assertEqual(self._areas(config), (RUNNING_AREA, RUNNING_AREA, 500))
        self.assertEqual(running.waiting, {"front": {"detect": self.LARGE}})

    def test_pixel_areas_replace_percentages(self) -> None:
        config = _config()
        camera = config.cameras["front"]
        update = {"filters": {"person": {"min_area": 700}}}

        self.assertIsNone(apply_section_update(camera, "objects", update))
        self.assertIsNone(apply_section_update(camera, "detect", self.LARGE))

        self.assertEqual(self._areas(config)[0], 700)

    def test_percentage_areas_reach_other_processes(self) -> None:
        config = _config()
        camera = pickle.loads(pickle.dumps(copy.deepcopy(config.cameras["front"])))
        config.cameras["front"] = camera

        self.assertIsNone(apply_section_update(camera, "detect", self.LARGE))

        self.assertEqual(self._areas(config), (36864, 36864, 500))

    def test_zones_of_a_profile_use_percentage_areas(self) -> None:
        zone = {
            "coordinates": "0,0,0.5,0,0.5,0.5,0,0.5",
            "filters": {"person": {"min_area": 0.02}},
        }
        config = _config(profiles={"away": {"zones": {"yard": zone}}})

        with patch.object(ProfileManager, "_persist_active_profile"):
            manager = ProfileManager(config, MagicMock())
            self.assertIsNone(manager.activate_profile("away"))
            camera = config.cameras["front"]
            self.assertEqual(self._areas(config)[1], 2 * RUNNING_AREA)
            self.assertIsNone(apply_section_update(camera, "detect", self.LARGE))
            self.assertEqual(self._areas(config)[1], 73728)

        # the profile itself keeps what was configured
        profile_zone = camera.profiles["away"].zones["yard"]
        self.assertEqual(profile_zone.filters["person"].min_area, 0.02)

    def test_replay_cameras_keep_percentage_areas(self) -> None:
        config = _config()
        replay = DebugReplayManager._build_camera_config_dict(
            MagicMock(), config.cameras["front"], "_replay_front", "/tmp/clip.mp4"
        )

        self.assertEqual(replay["objects"]["filters"]["person"]["min_area"], 0.01)
        zone = replay["zones"]["yard"]
        self.assertEqual(zone["filters"]["person"]["min_area"], 0.01)

    def test_masks_match_the_running_size(self) -> None:
        config = _config(self.LARGE)
        RunningFrameSettings(_config()).hold(config)
        camera = config.cameras["front"]

        self.assertEqual(camera.motion.rasterized_mask.shape, (720, 1280))
        self.assertEqual(camera.zones["yard"].contour.max(), 1280)

    def test_values_counted_in_frames_wait_with_the_frame_rate(self) -> None:
        running = RunningFrameSettings(_config())
        config = _config({"fps": 10, "max_disappeared": 50})
        running.hold(config)
        detect = config.cameras["front"].detect

        self.assertEqual(detect.max_disappeared, 25)
        self.assertEqual(detect.stationary.threshold, 50)
        waiting = running.waiting["front"]["detect"]
        self.assertEqual(waiting["max_disappeared"], 50)
        self.assertEqual(waiting["stationary"], {"threshold": 100, "interval": 100})

        # only the setting that was replaced stops waiting
        running.camera_recycled(
            "front", config.cameras["front"], {"stationary": {"threshold": 70}}
        )
        self.assertEqual(
            running.waiting["front"]["detect"]["stationary"], {"interval": 100}
        )

        # the camera restarts with another frame rate, so nothing waits anymore
        running.camera_recycled("front", config.cameras["front"], {"fps": 8})
        self.assertEqual(running.waiting, {})

    def test_replay_cameras_are_not_held(self) -> None:
        name = f"{REPLAY_CAMERA_PREFIX}front"
        config = _config()
        camera = copy.deepcopy(config.cameras["front"])
        config.cameras[name] = camera
        running = RunningFrameSettings(config)

        # a second replay under the same name starts with its own size
        camera.detect.width = 640
        running.hold(config)

        self.assertEqual(camera.detect.width, 640)
        self.assertEqual(running.waiting, {})


if __name__ == "__main__":
    unittest.main()
