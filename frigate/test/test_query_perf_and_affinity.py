"""Unit tests for detector CPU affinity and query performance helpers."""

from __future__ import annotations

import os
import unittest
from unittest.mock import patch

from frigate.object_detection.base import (
    _apply_detector_cpu_affinity,
    _parse_cpu_list,
)


class TestDetectorCpuAffinity(unittest.TestCase):
    """Verify Linux CPU list parsing and safe affinity application."""

    def test_parse_single_and_ranges(self) -> None:
        self.assertEqual(_parse_cpu_list("4-7"), {4, 5, 6, 7})
        self.assertEqual(_parse_cpu_list("0,2,4-6"), {0, 2, 4, 5, 6})
        self.assertEqual(_parse_cpu_list(" 3 "), {3})

    def test_parse_rejects_invalid_specs(self) -> None:
        for bad in ("", "4-2", "-1", "1-2-3", "abc", "4,"):
            with self.subTest(spec=bad):
                with self.assertRaises(ValueError):
                    _parse_cpu_list(bad)

    def test_apply_noop_when_unset(self) -> None:
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("FRIGATE_DETECTOR_CPU_AFFINITY", None)
            _apply_detector_cpu_affinity("cpu1")

    def test_apply_intersects_with_allowed_cpus(self) -> None:
        applied: list[tuple[int, set[int]]] = []

        def fake_get(pid: int) -> set[int]:
            return {0, 1, 4, 5}

        def fake_set(pid: int, cpus: set[int]) -> None:
            applied.append((pid, set(cpus)))

        with (
            patch.dict(os.environ, {"FRIGATE_DETECTOR_CPU_AFFINITY": "4-7"}),
            patch.object(os, "sched_getaffinity", fake_get, create=True),
            patch.object(os, "sched_setaffinity", fake_set, create=True),
        ):
            _apply_detector_cpu_affinity("rknn_0")

        self.assertEqual(applied, [(0, {4, 5})])

    def test_apply_skips_on_empty_intersection(self) -> None:
        applied: list[tuple[int, set[int]]] = []

        with (
            patch.dict(os.environ, {"FRIGATE_DETECTOR_CPU_AFFINITY": "6-7"}),
            patch.object(
                os, "sched_getaffinity", lambda pid: {0, 1, 2, 3}, create=True
            ),
            patch.object(
                os,
                "sched_setaffinity",
                lambda pid, cpus: applied.append((pid, cpus)),
                create=True,
            ),
        ):
            _apply_detector_cpu_affinity("rknn_0")

        self.assertEqual(applied, [])


if __name__ == "__main__":
    unittest.main()
