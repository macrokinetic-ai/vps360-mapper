# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Benny Chan - MacroKinetic, London
"""Rebuild the synthetic demo: floor map PNG, 360 MP4 and project.json.

Everything here is drawn from code. No photos or real footage are used.

Needs Pillow and ffmpeg (with libx264) on PATH:
    pip install Pillow
    python examples/demo/make_demo.py

The video is an equirectangular (2:1) frame sequence of a camera walking a
route through the floor plan. Landmarks from the map (doors, pillar, sink...)
appear as labelled posts at the right bearing and size, the compass headings
slide as the camera turns, and a timecode is burnt in so anchors are easy to
match by eye.
"""

from __future__ import annotations

import json
import math
import shutil
import subprocess
import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

HERE = Path(__file__).resolve().parent
MAP_FILE = HERE / "floor-map.png"
VIDEO_FILE = HERE / "walk-360.mp4"
PROJECT_FILE = HERE / "project.json"

# ---------------------------------------------------------------- the plan
# Map geometry is defined in metres (X right, Y up, origin at the entrance)
# and drawn at a fixed scale.
PX_PER_M = 50
ORIGIN_PX = (100, 540)
MAP_SIZE = (1000, 680)

ROOMS = [  # name, x0, y0, x1, y1 (metres)
    ("Corridor", -1, -1, 17, 2),
    ("Office A", -1, 2, 5, 9),
    ("Office B", 5, 2, 10, 9),
    ("Lab", 10, 2, 17, 9),
]
DOORS_Y2 = [2.0, 7.5, 13.0]  # door centres (X, metres) in the wall at Y = 2
DOOR_W = 1.2

LANDMARKS = [  # label, X, Y, colour (shown on the map and in the video)
    ("EXIT", -1.0, 0.5, (200, 40, 40)),
    ("DOOR A", 2.0, 2.0, (30, 110, 220)),
    ("DOOR B", 7.5, 2.0, (30, 150, 90)),
    ("DOOR LAB", 13.0, 2.0, (150, 70, 200)),
    ("PILLAR", 5.0, -0.6, (120, 120, 120)),
    ("FIRE", 10.0, -1.0, (230, 90, 20)),
    ("SINK", 11.5, 8.6, (20, 150, 170)),
    ("BENCH", 16.5, 6.0, (170, 120, 40)),
    ("SHELF", 14.0, 8.8, (90, 90, 160)),
]

# Route: (t_ms, X, Y). The demo project.json uses these as anchors.
ROUTE = [
    (0, 0.0, 0.0),
    (6000, 10.0, 0.5),
    (9000, 13.0, 0.6),
    (13000, 13.0, 5.5),
    (18000, 16.0, 7.0),
]
DURATION_S = 18
FPS = 25
VIDEO_SIZE = (1280, 640)  # equirectangular 2:1
CAMERA_HEIGHT_M = 1.5


def m_to_px(x, y):
    return (ORIGIN_PX[0] + x * PX_PER_M, ORIGIN_PX[1] - y * PX_PER_M)


def font(size):
    # Pillow's bundled font: no system fonts needed, same output everywhere.
    return ImageFont.load_default(size=size)


# ---------------------------------------------------------------- floor map
def make_map():
    img = Image.new("RGB", MAP_SIZE, (255, 255, 255))
    d = ImageDraw.Draw(img)
    # light 1 m grid
    for xm in range(-2, 19):
        x, _ = m_to_px(xm, 0)
        d.line([(x, 0), (x, MAP_SIZE[1])], fill=(238, 241, 246))
    for ym in range(-3, 11):
        _, y = m_to_px(0, ym)
        d.line([(0, y), (MAP_SIZE[0], y)], fill=(238, 241, 246))
    # room fills and labels
    fills = [(246, 246, 240), (236, 243, 252), (236, 248, 240), (246, 238, 250)]
    for (name, x0, y0, x1, y1), fill in zip(ROOMS, fills):
        a, b = m_to_px(x0, y1), m_to_px(x1, y0)
        d.rectangle([a, b], fill=fill)
        cx, cy = m_to_px((x0 + x1) / 2, (y0 + y1) / 2 + (0.0 if name == "Corridor" else 2.0))
        d.text((cx, cy), name, fill=(60, 66, 80), font=font(22), anchor="mm")
    wall = (40, 44, 52)
    W = 6
    # outer walls
    d.rectangle([m_to_px(-1, 9), m_to_px(17, -1)], outline=wall, width=W)
    # corridor wall at Y=2 with door gaps
    xs = [-1.0]
    for dx in DOORS_Y2:
        xs += [dx - DOOR_W / 2, dx + DOOR_W / 2]
    xs.append(17.0)
    for x0, x1 in zip(xs[0::2], xs[1::2]):
        d.line([m_to_px(x0, 2), m_to_px(x1, 2)], fill=wall, width=W)
    # room dividers
    for xm in (5, 10):
        d.line([m_to_px(xm, 2), m_to_px(xm, 9)], fill=wall, width=W)
    # entrance gap in the west wall (exit)
    d.line([m_to_px(-1, -0.2), m_to_px(-1, 1.2)], fill=(255, 255, 255), width=W + 2)
    # landmarks
    for label, x, y, col in LANDMARKS:
        px, py = m_to_px(x, y)
        d.ellipse([px - 7, py - 7, px + 7, py + 7], fill=col, outline=(255, 255, 255), width=2)
        dy = 16 if y < 2.5 and label.startswith("DOOR") else -16
        if label in ("EXIT",):
            d.text((px + 12, py), label, fill=col, font=font(15), anchor="lm")
        else:
            d.text((px, py + dy), label, fill=col, font=font(15), anchor="mm")
    # entrance marker (no origin drawn: the user sets it)
    ex, ey = m_to_px(0, 0)
    d.line([(ex - 9, ey), (ex + 9, ey)], fill=(120, 120, 120), width=2)
    d.line([(ex, ey - 9), (ex, ey + 9)], fill=(120, 120, 120), width=2)
    d.text((ex + 10, ey + 22), "entrance", fill=(120, 120, 120), font=font(14), anchor="lm")
    # 5 m scale bar
    sx, sy = 690, 630
    L = 5 * PX_PER_M
    d.rectangle([sx, sy - 5, sx + L, sy + 5], outline=wall, width=2)
    for i in range(5):
        if i % 2 == 0:
            d.rectangle([sx + i * PX_PER_M, sy - 5, sx + (i + 1) * PX_PER_M, sy + 5], fill=wall)
    d.line([(sx, sy - 12), (sx, sy + 12)], fill=wall, width=2)
    d.line([(sx + L, sy - 12), (sx + L, sy + 12)], fill=wall, width=2)
    d.text((sx + L / 2, sy - 22), "5 m", fill=wall, font=font(18), anchor="mm")
    d.text((sx - 10, sy), "0", fill=wall, font=font(14), anchor="rm")
    # title, north arrow
    d.text((50, 30), "Demo floor plan (synthetic)", fill=wall, font=font(24), anchor="lm")
    d.text((50, 60), "Ground floor - 1 m grid", fill=(110, 116, 128), font=font(15), anchor="lm")
    nx, ny = 930, 40
    d.polygon([(nx, ny - 22), (nx - 10, ny + 8), (nx + 10, ny + 8)], fill=wall)
    d.text((nx, ny + 22), "N", fill=wall, font=font(18), anchor="mm")
    img.save(MAP_FILE, optimize=True)


# ---------------------------------------------------------------- camera path
def smoothstep(f):
    return f * f * (3 - 2 * f)


def camera_at(t_ms):
    """Ground-truth camera position. Speed eases in and out between route
    points, so straight-line-in-time interpolation is only an estimate."""
    if t_ms >= ROUTE[-1][0]:
        return ROUTE[-1][1], ROUTE[-1][2]
    for (ta, xa, ya), (tb, xb, yb) in zip(ROUTE, ROUTE[1:]):
        if ta <= t_ms <= tb:
            f = smoothstep((t_ms - ta) / (tb - ta))
            return xa + f * (xb - xa), ya + f * (yb - ya)
    return ROUTE[0][1], ROUTE[0][2]


def heading_at(t_ms):
    """Compass heading (radians, 0 = +Y "north", clockwise) along the path."""
    dt = 250
    x0, y0 = camera_at(max(0, t_ms - dt))
    x1, y1 = camera_at(min(ROUTE[-1][0], t_ms + dt))
    if math.hypot(x1 - x0, y1 - y0) < 1e-3:
        x0, y0 = camera_at(ROUTE[-1][0] - 2 * dt)
        x1, y1 = camera_at(ROUTE[-1][0])
    return math.atan2(x1 - x0, y1 - y0)


# ---------------------------------------------------------------- 360 frames
def wrap(a):
    return (a + math.pi) % (2 * math.pi) - math.pi


def make_background():
    w, h = VIDEO_SIZE
    bg = Image.new("RGB", VIDEO_SIZE)
    d = ImageDraw.Draw(bg)
    for y in range(h):
        if y < h // 2:
            f = y / (h / 2)
            col = (int(70 + 110 * f), int(110 + 95 * f), int(170 + 70 * f))  # ceiling/sky
        else:
            f = (y - h / 2) / (h / 2)
            col = (int(150 - 70 * f), int(140 - 65 * f), int(125 - 60 * f))  # floor
        d.line([(0, y), (w, y)], fill=col)
    # elevation grid every 15 degrees
    for el in range(-75, 90, 15):
        y = h / 2 - el / 180 * h
        d.line([(0, y), (w, y)], fill=(255, 255, 255) if el == 0 else (215, 220, 230),
               width=3 if el == 0 else 1)
    return bg


def yaw_to_x(rel):
    w = VIDEO_SIZE[0]
    return w / 2 + rel / (2 * math.pi) * w


def elev_to_y(el):
    h = VIDEO_SIZE[1]
    return h / 2 - el / math.pi * h


def draw_frame(bg, t_ms, frame_no):
    w, h = VIDEO_SIZE
    img = bg.copy()
    d = ImageDraw.Draw(img)
    cx, cy = camera_at(t_ms)
    heading = heading_at(t_ms)

    # compass ticks and labels slide with the heading
    names = {0: "N", 45: "NE", 90: "E", 135: "SE", 180: "S", 225: "SW", 270: "W", 315: "NW"}
    for deg in range(0, 360, 15):
        rel = wrap(math.radians(deg) - heading)
        for x in (yaw_to_x(rel), yaw_to_x(rel) + w, yaw_to_x(rel) - w):
            if -40 <= x <= w + 40:
                major = deg % 45 == 0
                d.line([(x, h / 2 - (14 if major else 7)), (x, h / 2 + (14 if major else 7))],
                       fill=(255, 255, 255), width=2)
                if deg in names:
                    d.text((x, h / 2 + 32), names[deg], fill=(255, 255, 255),
                           font=font(26 if len(names[deg]) == 1 else 18), anchor="mm",
                           stroke_width=2, stroke_fill=(30, 30, 30))

    # landmarks as posts: far ones first so near ones are drawn on top
    marks = []
    for label, lx, ly, col in LANDMARKS:
        dist = math.hypot(lx - cx, ly - cy)
        if dist < 0.3 or dist > 14:
            continue
        marks.append((dist, label, lx, ly, col))
    for dist, label, lx, ly, col in sorted(marks, reverse=True):
        rel = wrap(math.atan2(lx - cx, ly - cy) - heading)
        top = elev_to_y(math.atan2(2.1 - CAMERA_HEIGHT_M, dist))
        bottom = elev_to_y(math.atan2(0.0 - CAMERA_HEIGHT_M, dist))
        half = max(6, (math.atan2(0.35, dist) / (2 * math.pi)) * w)
        size = int(max(14, min(40, 160 / max(dist, 1))))
        for x in (yaw_to_x(rel), yaw_to_x(rel) + w, yaw_to_x(rel) - w):
            if -200 <= x <= w + 200:
                d.rectangle([x - half, top, x + half, bottom], fill=col, outline=(255, 255, 255), width=2)
                d.text((x, top - 6), label, fill=(255, 255, 255), font=font(size), anchor="mb",
                       stroke_width=3, stroke_fill=col)
                d.text((x, bottom + 6), f"{dist:.1f} m", fill=(255, 255, 255), font=font(15),
                       anchor="mt", stroke_width=2, stroke_fill=(30, 30, 30))

    # burnt-in timecode and info
    secs = t_ms / 1000
    d.rounded_rectangle([16, 14, 330, 92], radius=10, fill=(20, 24, 32))
    d.text((30, 38), f"t = {secs:06.3f} s", fill=(255, 230, 90), font=font(34), anchor="lm")
    d.text((30, 74), f"frame {frame_no:04d}   heading {math.degrees(heading) % 360:05.1f} deg",
           fill=(210, 215, 225), font=font(15), anchor="lm")
    d.text((w / 2, h - 16), "SYNTHETIC 360 DEMO - generated by make_demo.py, not real footage",
           fill=(255, 255, 255), font=font(16), anchor="mb", stroke_width=2, stroke_fill=(30, 30, 30))
    d.text((w - 20, 20), "equirectangular 2:1", fill=(255, 255, 255), font=font(15), anchor="rt",
           stroke_width=2, stroke_fill=(30, 30, 30))
    return img


def make_video():
    if not shutil.which("ffmpeg"):
        sys.exit("ffmpeg not found on PATH")
    w, h = VIDEO_SIZE
    cmd = ["ffmpeg", "-y", "-loglevel", "error",
           "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{w}x{h}", "-r", str(FPS), "-i", "-",
           "-c:v", "libx264", "-preset", "slow", "-crf", "26", "-pix_fmt", "yuv420p",
           "-g", str(FPS), "-movflags", "+faststart", "-map_metadata", "-1",
           "-metadata", "title=vps360-mapper synthetic demo", str(VIDEO_FILE)]
    bg = make_background()
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE)
    for n in range(DURATION_S * FPS):
        t_ms = round(n * 1000 / FPS)
        proc.stdin.write(draw_frame(bg, t_ms, n).tobytes())
    proc.stdin.close()
    if proc.wait() != 0:
        sys.exit("ffmpeg failed")


def make_project():
    project = {
        "version": 1,
        "video": VIDEO_FILE.name,
        "map": MAP_FILE.name,
        "origin_px": [float(ORIGIN_PX[0]), float(ORIGIN_PX[1])],
        "metres_per_pixel": 1 / PX_PER_M,
        "anchors": [{"t_ms": t, "x_m": float(x), "y_m": float(y)} for t, x, y in ROUTE],
    }
    PROJECT_FILE.write_text(json.dumps(project, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    make_map()
    print("wrote", MAP_FILE.name)
    make_project()
    print("wrote", PROJECT_FILE.name)
    make_video()
    print("wrote", VIDEO_FILE.name, f"({VIDEO_FILE.stat().st_size / 1e6:.1f} MB)")
