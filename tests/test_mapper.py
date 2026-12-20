# SPDX-License-Identifier: AGPL-3.0-only
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import mapper

A = [{"t_ms": 0, "x_m": 0.0, "y_m": 0.0},
     {"t_ms": 1000, "x_m": 10.0, "y_m": 0.0},
     {"t_ms": 3000, "x_m": 10.0, "y_m": 4.0}]


def project(**kw):
    p = {"version": 1, "video": "v.mp4", "map": "m.png", "origin_px": [100.0, 500.0],
         "metres_per_pixel": 0.02, "anchors": [dict(a) for a in A]}
    p.update(kw)
    return p


class InterpolationTests(unittest.TestCase):
    def test_endpoints_are_exact(self):
        self.assertEqual(mapper.interpolate(A, 0), (0.0, 0.0))
        self.assertEqual(mapper.interpolate(A, 3000), (10.0, 4.0))

    def test_on_inner_anchor(self):
        self.assertEqual(mapper.interpolate(A, 1000), (10.0, 0.0))

    def test_between_anchors(self):
        self.assertEqual(mapper.interpolate(A, 500), (5.0, 0.0))
        x, y = mapper.interpolate(A, 2500)
        self.assertAlmostEqual(x, 10.0)
        self.assertAlmostEqual(y, 3.0)

    def test_out_of_range(self):
        for t in (-1, 3001, 10**9):
            with self.assertRaisesRegex(mapper.PositionError, "outside the anchored range 0..3000"):
                mapper.interpolate(A, t)

    def test_single_anchor_is_rejected(self):
        with self.assertRaisesRegex(mapper.PositionError, "at least 2 anchors"):
            mapper.interpolate(A[:1], 0)

    def test_no_anchors_is_rejected(self):
        with self.assertRaises(mapper.PositionError):
            mapper.interpolate([], 0)


class ConversionTests(unittest.TestCase):
    O, S = (100, 500), 0.02

    def test_origin_is_zero(self):
        self.assertEqual(mapper.px_to_m((100, 500), self.O, self.S), (0.0, 0.0))

    def test_y_is_flipped(self):
        # 50 px up in the image (smaller y) is +1 m in Y
        x, y = mapper.px_to_m((100, 450), self.O, self.S)
        self.assertAlmostEqual(y, 1.0)
        x, y = mapper.px_to_m((100, 550), self.O, self.S)
        self.assertAlmostEqual(y, -1.0)

    def test_x_is_right(self):
        x, y = mapper.px_to_m((150, 500), self.O, self.S)
        self.assertAlmostEqual(x, 1.0)
        x, y = mapper.px_to_m((50, 500), self.O, self.S)
        self.assertAlmostEqual(x, -1.0)

    def test_round_trip(self):
        for px in [(0, 0), (123.4, 567.8), (999, 1)]:
            back = mapper.m_to_px(mapper.px_to_m(px, self.O, self.S), self.O, self.S)
            self.assertAlmostEqual(back[0], px[0])
            self.assertAlmostEqual(back[1], px[1])

    def test_scale_from_points(self):
        self.assertAlmostEqual(mapper.scale_from_points((0, 0), (300, 400), 10), 0.02)
        with self.assertRaises(mapper.ProjectError):
            mapper.scale_from_points((1, 1), (1, 1), 5)
        with self.assertRaises(mapper.ProjectError):
            mapper.scale_from_points((0, 0), (10, 0), 0)


class ValidationTests(unittest.TestCase):
    def test_valid_project_sorts_anchors(self):
        p = mapper.validate(project(anchors=list(reversed(A))))
        self.assertEqual([a["t_ms"] for a in p["anchors"]], [0, 1000, 3000])

    def test_unknown_versions_are_rejected(self):
        for v in (0, 2, "1", None, True, 1.0):
            with self.assertRaisesRegex(mapper.ProjectError, "version"):
                mapper.validate(project(version=v))

    def test_missing_version_is_rejected(self):
        p = project()
        del p["version"]
        with self.assertRaisesRegex(mapper.ProjectError, "version"):
            mapper.validate(p)

    def test_unknown_key_is_rejected(self):
        with self.assertRaisesRegex(mapper.ProjectError, "unknown"):
            mapper.validate(project(extra=1))

    def test_duplicate_times_in_file_are_rejected(self):
        with self.assertRaisesRegex(mapper.ProjectError, "duplicate"):
            mapper.validate(project(anchors=[A[0], dict(A[0])]))

    def test_bad_values_are_rejected(self):
        bad = [dict(metres_per_pixel=0), dict(metres_per_pixel=-1), dict(origin_px=[1]),
               dict(origin_px=[1, float("nan")]),
               dict(anchors=[{"t_ms": 1.5, "x_m": 0, "y_m": 0}]),
               dict(anchors=[{"t_ms": -1, "x_m": 0, "y_m": 0}]),
               dict(anchors=[{"t_ms": 1, "x_m": "a", "y_m": 0}]),
               dict(anchors=A, origin_px=None)]
        for kw in bad:
            with self.subTest(kw=kw), self.assertRaises(mapper.ProjectError):
                mapper.validate(project(**kw))

    def test_add_anchor_replaces_same_time_and_keeps_order(self):
        p = mapper.add_anchor(mapper.validate(project()), 1000, 7.0, 7.0)
        self.assertEqual(len(p["anchors"]), 3)
        self.assertEqual(p["anchors"][1], {"t_ms": 1000, "x_m": 7.0, "y_m": 7.0})
        p = mapper.add_anchor(p, 500, 1.0, 1.0)
        self.assertEqual([a["t_ms"] for a in p["anchors"]], [0, 500, 1000, 3000])

    def test_delete_anchor(self):
        p = mapper.delete_anchor(mapper.validate(project()), 1000)
        self.assertEqual([a["t_ms"] for a in p["anchors"]], [0, 3000])
        with self.assertRaises(KeyError):
            mapper.delete_anchor(p, 1000)


class PersistenceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.path = self.dir / "project.json"

    def tearDown(self):
        self.tmp.cleanup()

    def test_round_trip(self):
        saved = mapper.save(self.path, project())
        self.assertEqual(mapper.load(self.path), saved)
        self.assertEqual(json.loads(self.path.read_text())["version"], 1)

    def test_load_rejects_unknown_version(self):
        self.path.write_text(json.dumps(project(version=99)))
        with self.assertRaisesRegex(mapper.ProjectError, "unsupported project version 99"):
            mapper.load(self.path)

    def test_load_rejects_bad_json(self):
        self.path.write_text("{not json")
        with self.assertRaisesRegex(mapper.ProjectError, "not valid JSON"):
            mapper.load(self.path)

    def test_save_uses_temp_file_and_rename(self):
        mapper.save(self.path, project())
        with mock.patch("mapper.os.replace", wraps=os.replace) as replace:
            mapper.save(self.path, project(metres_per_pixel=0.05))
        replace.assert_called_once()
        src, dst = replace.call_args.args
        self.assertEqual(Path(dst), self.path)
        self.assertEqual(Path(src).parent, self.dir)  # same folder, so rename is atomic
        self.assertEqual(mapper.load(self.path)["metres_per_pixel"], 0.05)
        self.assertEqual(sorted(p.name for p in self.dir.iterdir()), ["project.json"])

    def test_failed_write_keeps_old_file(self):
        mapper.save(self.path, project())
        before = self.path.read_text()
        with mock.patch("mapper.os.replace", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                mapper.save(self.path, project(metres_per_pixel=0.05))
        self.assertEqual(self.path.read_text(), before)
        self.assertEqual(sorted(p.name for p in self.dir.iterdir()), ["project.json"])

    def test_invalid_project_is_not_written(self):
        with self.assertRaises(mapper.ProjectError):
            mapper.save(self.path, project(version=2))
        self.assertFalse(self.path.exists())

    def test_resolve_media_stays_inside_project_folder(self):
        (self.dir / "m.png").write_bytes(b"x")
        (self.dir / "notes.txt").write_bytes(b"x")
        ok = {".png"}
        self.assertEqual(mapper.resolve_media(self.path, "m.png", ok), (self.dir / "m.png").resolve())
        self.assertIsNone(mapper.resolve_media(self.path, "../m.png", ok))
        self.assertIsNone(mapper.resolve_media(self.path, "/etc/hosts", ok))
        self.assertIsNone(mapper.resolve_media(self.path, "notes.txt", ok))
        self.assertIsNone(mapper.resolve_media(self.path, "missing.png", ok))
        self.assertIsNone(mapper.resolve_media(self.path, "", ok))


if __name__ == "__main__":
    unittest.main()
