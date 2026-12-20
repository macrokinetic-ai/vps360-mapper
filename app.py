# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Benny Chan - MacroKinetic, London
"""vps360-mapper: a small local web app that maps 360 video time to floor-map positions.

Run:  python app.py --project examples/demo/project.json
Then open http://127.0.0.1:8360/
"""

from __future__ import annotations

import argparse
import re
import threading
from pathlib import Path

from flask import Flask, abort, jsonify, render_template, request, send_file

import mapper

MAP_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".svg"}
VIDEO_SUFFIXES = {".mp4", ".m4v", ".mov", ".webm"}
INT_RE = re.compile(r"^-?\d{1,12}$")


def create_app(project_path):
    app = Flask(__name__)
    app.json.sort_keys = False  # keep {"t_ms", "x_m", "y_m", "estimate"} in that order
    app.config["PROJECT_PATH"] = Path(project_path)
    lock = threading.Lock()

    def project_path_():
        return app.config["PROJECT_PATH"]

    def read_project():
        path = project_path_()
        if not path.exists():
            return mapper.new_project()
        return mapper.load(path)

    def error(message, status=400):
        return jsonify({"error": message}), status

    def media_status(project):
        p = project_path_()
        return {
            "map_ok": mapper.resolve_media(p, project["map"], MAP_SUFFIXES) is not None,
            "video_ok": mapper.resolve_media(p, project["video"], VIDEO_SUFFIXES) is not None,
        }

    def project_response(project):
        return jsonify({"project": project, **media_status(project),
                        "project_file": project_path_().name})

    @app.errorhandler(mapper.ProjectError)
    def _project_error(exc):
        return error(str(exc))

    @app.get("/")
    def index():
        return render_template("index.html")

    @app.get("/media/<kind>")
    def media(kind):
        # Only the map and video named in the project are served, and only
        # when they resolve to files inside the project folder.
        if kind not in ("map", "video"):
            abort(404)
        project = read_project()
        suffixes = MAP_SUFFIXES if kind == "map" else VIDEO_SUFFIXES
        path = mapper.resolve_media(project_path_(), project[kind], suffixes)
        if path is None:
            abort(404)
        return send_file(path, conditional=True, max_age=0)

    @app.get("/api/project")
    def get_project():
        return project_response(read_project())

    @app.post("/api/project")
    def post_project():
        body = request.get_json(silent=True)
        if not isinstance(body, dict):
            return error("expected a JSON object")
        allowed = {"video", "map", "origin_px", "metres_per_pixel"}
        unknown = set(body) - allowed
        if unknown:
            return error(f"unknown fields: {sorted(unknown)}")
        with lock:
            project = read_project()
            if project["anchors"] and any(
                    k in body and body[k] != project[k] for k in ("origin_px", "metres_per_pixel")):
                return error("origin and scale are locked while anchors exist; "
                             "delete the anchors first", 409)
            for kind, suffixes in (("map", MAP_SUFFIXES), ("video", VIDEO_SUFFIXES)):
                if kind in body and body[kind] and mapper.resolve_media(
                        project_path_(), body[kind], suffixes) is None:
                    return error(f"{kind} file not found inside the project folder "
                                 f"(or wrong file type): {body[kind]!r}")
            project = mapper.save(project_path_(), {**project, **body})
        return project_response(project)

    @app.post("/api/scale")
    def post_scale():
        body = request.get_json(silent=True) or {}
        try:
            p1, p2 = [float(v) for v in body["p1"]], [float(v) for v in body["p2"]]
            distance_m = body["distance_m"]
            if len(p1) != 2 or len(p2) != 2:
                raise ValueError
        except (KeyError, TypeError, ValueError):
            return error("expected {\"p1\": [x, y], \"p2\": [x, y], \"distance_m\": number}")
        mpp = mapper.scale_from_points(p1, p2, distance_m)
        with lock:
            project = read_project()
            if project["anchors"]:
                return error("origin and scale are locked while anchors exist; "
                             "delete the anchors first", 409)
            project = mapper.save(project_path_(), {**project, "metres_per_pixel": mpp})
        return project_response(project)

    @app.post("/api/anchors")
    def post_anchor():
        body = request.get_json(silent=True)
        if not isinstance(body, dict):
            return error("expected a JSON object")
        with lock:
            project = read_project()
            if project["origin_px"] is None or project["metres_per_pixel"] is None:
                return error("lock the origin and set the scale before adding anchors")
            if "x_px" in body or "y_px" in body:
                x, y = body.get("x_px"), body.get("y_px")
                if not (mapper._is_number(x) and mapper._is_number(y)):
                    return error("x_px and y_px must be numbers")
                x_m, y_m = mapper.px_to_m((x, y), project["origin_px"],
                                          project["metres_per_pixel"])
            else:
                x_m, y_m = body.get("x_m"), body.get("y_m")
            project = mapper.add_anchor(project, body.get("t_ms"), x_m, y_m)
            project = mapper.save(project_path_(), project)
        return project_response(project)

    @app.delete("/api/anchors/<int:t_ms>")
    def delete_anchor(t_ms):
        with lock:
            project = read_project()
            try:
                project = mapper.delete_anchor(project, t_ms)
            except KeyError:
                return error(f"no anchor at t_ms {t_ms}", 404)
            project = mapper.save(project_path_(), project)
        return project_response(project)

    @app.get("/position")
    def position():
        raw = request.args.get("t_ms")
        if raw is None or raw == "":
            return error("missing t_ms query parameter (integer milliseconds)")
        if not INT_RE.match(raw.strip()):
            return error(f"t_ms must be an integer number of milliseconds, got {raw!r}")
        t_ms = int(raw.strip())
        project = read_project()
        try:
            x_m, y_m = mapper.interpolate(project["anchors"], t_ms)
        except mapper.PositionError as exc:
            return error(str(exc))
        return jsonify({"t_ms": t_ms, "x_m": round(x_m, 4), "y_m": round(y_m, 4),
                        "estimate": True})

    return app


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--project", default="examples/demo/project.json",
                        help="path to project.json (created on first change if missing)")
    parser.add_argument("--host", default="127.0.0.1",
                        help="address to bind (default 127.0.0.1, local only)")
    parser.add_argument("--port", type=int, default=8360)
    args = parser.parse_args(argv)
    project = Path(args.project)
    if project.exists():
        mapper.load(project)  # fail fast on a bad file
    elif not project.parent.is_dir():
        parser.error(f"folder does not exist: {project.parent}")
    app = create_app(project)
    print(f"vps360-mapper: project {project.resolve()}")
    app.run(host=args.host, port=args.port, debug=False)


if __name__ == "__main__":
    main()
