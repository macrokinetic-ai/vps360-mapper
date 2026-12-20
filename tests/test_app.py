# SPDX-License-Identifier: AGPL-3.0-only
import json
import shutil
import tempfile
import unittest
from pathlib import Path

import mapper
from app import create_app

DEMO = Path(__file__).resolve().parent.parent / "examples" / "demo"


class AppTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        for name in ("project.json", "floor-map.png", "walk-360.mp4"):
            shutil.copy(DEMO / name, self.dir / name)
        self.path = self.dir / "project.json"
        self.client = create_app(self.path).test_client()

    def tearDown(self):
        self.tmp.cleanup()

    def blank(self):
        mapper.save(self.path, mapper.new_project("walk-360.mp4", "floor-map.png"))

    # /position -----------------------------------------------------------
    def test_position_on_anchor_and_between(self):
        r = self.client.get("/position?t_ms=0")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.get_json(), {"t_ms": 0, "x_m": 0.0, "y_m": 0.0, "estimate": True})
        r = self.client.get("/position?t_ms=3000")  # halfway from (0,0)@0 to (10,0.5)@6000
        self.assertEqual(r.get_json(), {"t_ms": 3000, "x_m": 5.0, "y_m": 0.25, "estimate": True})

    def test_position_last_anchor_is_in_range(self):
        r = self.client.get("/position?t_ms=18000")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.get_json()["x_m"], 16.0)

    def test_position_out_of_range(self):
        for t in ("-1", "18001"):
            r = self.client.get(f"/position?t_ms={t}")
            self.assertEqual(r.status_code, 400)
            self.assertIn("outside the anchored range 0..18000 ms", r.get_json()["error"])

    def test_position_bad_or_missing_t_ms(self):
        for q in ("", "?t_ms=", "?t_ms=abc", "?t_ms=1.5", "?t_ms=1e3"):
            r = self.client.get(f"/position{q}")
            self.assertEqual(r.status_code, 400, q)
            self.assertIn("t_ms", r.get_json()["error"])

    def test_position_needs_two_anchors(self):
        p = mapper.load(self.path)
        p["anchors"] = p["anchors"][:1]
        mapper.save(self.path, p)
        r = self.client.get("/position?t_ms=0")
        self.assertEqual(r.status_code, 400)
        self.assertIn("at least 2 anchors", r.get_json()["error"])

    # workflow ------------------------------------------------------------
    def test_full_workflow(self):
        self.blank()
        c = self.client
        self.assertEqual(c.post("/api/project", json={"origin_px": [100, 540]}).status_code, 200)
        r = c.post("/api/scale", json={"p1": [690, 630], "p2": [940, 630], "distance_m": 5})
        self.assertAlmostEqual(r.get_json()["project"]["metres_per_pixel"], 0.02)
        for t, x, y in ((9000, 750, 510), (0, 100, 540), (6000, 600, 515)):
            self.assertEqual(c.post("/api/anchors", json={"t_ms": t, "x_px": x, "y_px": y}).status_code, 200)
        saved = json.loads(self.path.read_text())
        self.assertEqual([a["t_ms"] for a in saved["anchors"]], [0, 6000, 9000])
        self.assertAlmostEqual(saved["anchors"][2]["x_m"], 13.0)
        self.assertAlmostEqual(saved["anchors"][2]["y_m"], 0.6)
        # same time replaces
        c.post("/api/anchors", json={"t_ms": 6000, "x_m": 10.0, "y_m": 0.5})
        self.assertEqual(len(mapper.load(self.path)["anchors"]), 3)
        r = c.get("/position?t_ms=7500")
        self.assertEqual(r.get_json(), {"t_ms": 7500, "x_m": 11.5, "y_m": 0.55, "estimate": True})
        # origin is locked while anchors exist
        self.assertEqual(c.post("/api/project", json={"origin_px": [0, 0]}).status_code, 409)
        self.assertEqual(c.post("/api/scale", json={"p1": [0, 0], "p2": [1, 0], "distance_m": 1}).status_code, 409)
        self.assertEqual(c.delete("/api/anchors/6000").status_code, 200)
        self.assertEqual(c.delete("/api/anchors/6000").status_code, 404)

    def test_anchor_needs_calibration(self):
        self.blank()
        r = self.client.post("/api/anchors", json={"t_ms": 0, "x_px": 1, "y_px": 1})
        self.assertEqual(r.status_code, 400)

    def test_bad_anchor_is_rejected(self):
        for body in ({"t_ms": "x", "x_m": 0, "y_m": 0}, {"x_m": 0, "y_m": 0}, {"t_ms": 1, "x_px": "a", "y_px": 0}):
            self.assertEqual(self.client.post("/api/anchors", json=body).status_code, 400, body)

    def test_post_project_rejects_unknown_version_field(self):
        r = self.client.post("/api/project", json={"version": 2})
        self.assertEqual(r.status_code, 400)

    # media ---------------------------------------------------------------
    def test_media_serves_project_files(self):
        r = self.client.get("/media/map")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.mimetype, "image/png")
        r.close()
        r = self.client.get("/media/video", headers={"Range": "bytes=0-99"})
        self.assertEqual(r.status_code, 206)
        self.assertEqual(len(r.data), 100)
        r.close()

    def test_media_refuses_paths_outside_project(self):
        r = self.client.post("/api/project", json={"map": "../../etc/hosts"})
        self.assertEqual(r.status_code, 400)
        r = self.client.post("/api/project", json={"map": "/etc/hosts"})
        self.assertEqual(r.status_code, 400)
        self.assertEqual(self.client.get("/media/other").status_code, 404)
        self.assertEqual(self.client.get("/media/../project.json").status_code, 404)
        # even a hand-edited project.json cannot point outside the folder
        p = json.loads(self.path.read_text())
        p["map"] = "../" + self.dir.name + "/../x.png"
        self.path.write_text(json.dumps(p))
        self.assertEqual(self.client.get("/media/map").status_code, 404)

    def test_index_page(self):
        r = self.client.get("/")
        self.assertEqual(r.status_code, 200)
        self.assertIn(b"viewer.js", r.data)

    def test_missing_project_file_starts_empty(self):
        client = create_app(self.dir / "new.json").test_client()
        p = client.get("/api/project").get_json()["project"]
        self.assertEqual(p["anchors"], [])
        self.assertFalse((self.dir / "new.json").exists())


if __name__ == "__main__":
    unittest.main()
