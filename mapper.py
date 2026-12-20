# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Benny Chan - MacroKinetic, London
"""Pure logic for vps360-mapper: coordinates, interpolation and project files.

Coordinate convention
---------------------
Map images use pixel coordinates with x to the right and y *down*.
World coordinates are metres relative to the locked origin, with X to the
right and Y *up*. So the image y axis is flipped when converting.

This module has no Flask import, so it can be used and tested on its own.
"""

from __future__ import annotations

import json
import math
import os
import tempfile
from pathlib import Path

PROJECT_VERSION = 1
PROJECT_KEYS = {"version", "video", "map", "origin_px", "metres_per_pixel", "anchors"}
ANCHOR_KEYS = {"t_ms", "x_m", "y_m"}


class ProjectError(ValueError):
    """The project data is invalid (bad version, bad field, duplicate anchor...)."""


class PositionError(ValueError):
    """A position cannot be estimated (too few anchors, time out of range...)."""


# --------------------------------------------------------------------------
# Pixel <-> metre conversion
# --------------------------------------------------------------------------

def px_to_m(px, origin_px, metres_per_pixel):
    """Convert an image pixel (x right, y down) to metres (X right, Y up)."""
    x_px, y_px = px
    ox, oy = origin_px
    return ((x_px - ox) * metres_per_pixel, (oy - y_px) * metres_per_pixel)


def m_to_px(m, origin_px, metres_per_pixel):
    """Convert metres (X right, Y up) back to an image pixel (x right, y down)."""
    x_m, y_m = m
    ox, oy = origin_px
    return (ox + x_m / metres_per_pixel, oy - y_m / metres_per_pixel)


def scale_from_points(p1, p2, distance_m):
    """Metres per pixel from two clicked pixels and the known distance between them."""
    if not _is_number(distance_m) or distance_m <= 0:
        raise ProjectError("distance_m must be a positive number")
    pixels = math.dist(p1, p2)
    if pixels <= 0:
        raise ProjectError("the two scale points must be different")
    return distance_m / pixels


# --------------------------------------------------------------------------
# Interpolation
# --------------------------------------------------------------------------

def interpolate(anchors, t_ms):
    """Linear estimate of (x_m, y_m) at video time t_ms.

    ``anchors`` must be sorted by t_ms (as stored in a validated project).
    Times exactly on the first or last anchor are inside the range.
    Raises PositionError for fewer than 2 anchors or a time outside the
    anchored range: we never extrapolate.
    """
    if len(anchors) < 2:
        raise PositionError(
            f"need at least 2 anchors to estimate a position (have {len(anchors)})")
    first, last = anchors[0]["t_ms"], anchors[-1]["t_ms"]
    if t_ms < first or t_ms > last:
        raise PositionError(
            f"t_ms {t_ms} is outside the anchored range {first}..{last} ms")
    for a, b in zip(anchors, anchors[1:]):
        if a["t_ms"] <= t_ms <= b["t_ms"]:
            f = (t_ms - a["t_ms"]) / (b["t_ms"] - a["t_ms"])
            return (a["x_m"] + f * (b["x_m"] - a["x_m"]),
                    a["y_m"] + f * (b["y_m"] - a["y_m"]))
    raise PositionError("anchors are not sorted by t_ms")  # pragma: no cover


# --------------------------------------------------------------------------
# Project data
# --------------------------------------------------------------------------

def new_project(video="", map_path=""):
    """An empty, not yet calibrated project."""
    return {"version": PROJECT_VERSION, "video": video, "map": map_path,
            "origin_px": None, "metres_per_pixel": None, "anchors": []}


def _is_number(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def _is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def validate_anchor(anchor):
    """Return a clean copy of one anchor or raise ProjectError."""
    if not isinstance(anchor, dict):
        raise ProjectError("each anchor must be an object")
    keys = set(anchor)
    if keys != ANCHOR_KEYS:
        raise ProjectError(f"anchor must have exactly the keys {sorted(ANCHOR_KEYS)}")
    if not _is_int(anchor["t_ms"]) or anchor["t_ms"] < 0:
        raise ProjectError("anchor t_ms must be a non-negative integer")
    for k in ("x_m", "y_m"):
        if not _is_number(anchor[k]):
            raise ProjectError(f"anchor {k} must be a finite number")
    return {"t_ms": anchor["t_ms"], "x_m": float(anchor["x_m"]), "y_m": float(anchor["y_m"])}


def validate(data):
    """Check a project dict and return a normalised copy (anchors sorted).

    Rejects unknown versions, unknown keys, bad values and duplicate anchor
    times. ``origin_px`` and ``metres_per_pixel`` may be null while a project
    is still being calibrated, but anchors need both.
    """
    if not isinstance(data, dict):
        raise ProjectError("project must be a JSON object")
    version = data.get("version")
    if not _is_int(version) or version != PROJECT_VERSION:
        raise ProjectError(
            f"unsupported project version {version!r} (this tool reads version {PROJECT_VERSION})")
    unknown = set(data) - PROJECT_KEYS
    if unknown:
        raise ProjectError(f"unknown project keys: {sorted(unknown)}")
    missing = PROJECT_KEYS - set(data)
    if missing:
        raise ProjectError(f"missing project keys: {sorted(missing)}")

    for k in ("video", "map"):
        if not isinstance(data[k], str):
            raise ProjectError(f"{k} must be a string path")

    origin = data["origin_px"]
    if origin is not None:
        if (not isinstance(origin, list) or len(origin) != 2
                or not all(_is_number(v) for v in origin)):
            raise ProjectError("origin_px must be [x, y] or null")
        origin = [float(origin[0]), float(origin[1])]

    mpp = data["metres_per_pixel"]
    if mpp is not None:
        if not _is_number(mpp) or mpp <= 0:
            raise ProjectError("metres_per_pixel must be a positive number or null")
        mpp = float(mpp)

    if not isinstance(data["anchors"], list):
        raise ProjectError("anchors must be a list")
    anchors = [validate_anchor(a) for a in data["anchors"]]
    times = [a["t_ms"] for a in anchors]
    if len(times) != len(set(times)):
        raise ProjectError("duplicate anchor t_ms values")
    if anchors and (origin is None or mpp is None):
        raise ProjectError("anchors need origin_px and metres_per_pixel to be set")
    anchors.sort(key=lambda a: a["t_ms"])

    return {"version": PROJECT_VERSION, "video": data["video"], "map": data["map"],
            "origin_px": origin, "metres_per_pixel": mpp, "anchors": anchors}


def add_anchor(project, t_ms, x_m, y_m):
    """Return a new project with the anchor added.

    An anchor at an existing t_ms *replaces* the old one (so you can correct
    a click). Anchors stay sorted by t_ms.
    """
    anchor = validate_anchor({"t_ms": t_ms, "x_m": x_m, "y_m": y_m})
    anchors = [a for a in project["anchors"] if a["t_ms"] != anchor["t_ms"]]
    anchors.append(anchor)
    return validate({**project, "anchors": anchors})


def delete_anchor(project, t_ms):
    """Return a new project without the anchor at t_ms (KeyError if absent)."""
    anchors = [a for a in project["anchors"] if a["t_ms"] != t_ms]
    if len(anchors) == len(project["anchors"]):
        raise KeyError(t_ms)
    return validate({**project, "anchors": anchors})


# --------------------------------------------------------------------------
# Files
# --------------------------------------------------------------------------

def load(path):
    """Read and validate a project.json file."""
    with open(path, encoding="utf-8") as fh:
        try:
            data = json.load(fh)
        except json.JSONDecodeError as exc:
            raise ProjectError(f"project file is not valid JSON: {exc}") from exc
    return validate(data)


def save(path, project):
    """Validate and write the project atomically (temp file + rename).

    A crash mid-write leaves either the old file or the new one, never a
    half-written file.
    """
    clean = validate(project)
    path = Path(path)
    text = json.dumps(clean, indent=2) + "\n"
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass
        raise
    return clean


def resolve_media(project_path, rel_path, allowed_suffixes):
    """Resolve a media path from project.json, refusing anything unsafe.

    The path is relative to the project file's folder and must stay inside
    that folder, exist, and have an allowed file extension. Returns a Path
    or None.
    """
    if not rel_path:
        return None
    base = Path(project_path).resolve().parent
    candidate = (base / rel_path).resolve()
    if base != candidate and base not in candidate.parents:
        return None
    if candidate.suffix.lower() not in allowed_suffixes or not candidate.is_file():
        return None
    return candidate
