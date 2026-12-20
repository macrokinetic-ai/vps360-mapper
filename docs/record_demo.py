# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Benny Chan - MacroKinetic, London
"""End-to-end browser check and demo recording (developer tool).

Starts the app on a fresh copy of the demo media, then drives a headless
Chromium through the whole workflow: load, lock origin, set scale, add three
anchors, play, reload, and query /position. It fails loudly if anything is
off, including browser console errors.

Needs Playwright (not in requirements.txt, which is for running the app):
    pip install playwright && playwright install chromium
    python docs/record_demo.py --video-dir /some/tmp/folder

With --video-dir, the run is recorded as a .webm in that folder. Convert it
with ffmpeg to docs/demo.mp4 and docs/demo.gif (see README).
"""

from __future__ import annotations

import argparse
import json
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent.parent
DEMO = ROOT / "examples" / "demo"

# Fake cursor and click ripple: headless recordings do not show the mouse.
CURSOR_JS = """
window.addEventListener('DOMContentLoaded', () => {
  const c = document.createElement('div');
  c.style.cssText = 'position:fixed;left:0;top:0;width:22px;height:22px;z-index:99999;pointer-events:none;' +
    'transform:translate(-3px,-2px);background:no-repeat url("data:image/svg+xml,' +
    encodeURIComponent('<svg xmlns=\\'http://www.w3.org/2000/svg\\' width=\\'22\\' height=\\'22\\'><path d=\\'M3 2 L3 19 L8 14 L11 21 L14 20 L11 13 L18 13 Z\\' fill=\\'black\\' stroke=\\'white\\' stroke-width=\\'1.5\\'/></svg>') + '")';
  document.body.appendChild(c);
  document.addEventListener('mousemove', e => { c.style.left = e.clientX + 'px'; c.style.top = e.clientY + 'px'; }, true);
  document.addEventListener('mousedown', e => {
    const r = document.createElement('div');
    r.style.cssText = `position:fixed;left:${e.clientX - 18}px;top:${e.clientY - 18}px;width:36px;height:36px;` +
      'border-radius:50%;border:3px solid #ff3b30;z-index:99998;pointer-events:none;transition:all .5s ease-out;opacity:1';
    document.body.appendChild(r);
    requestAnimationFrame(() => { r.style.transform = 'scale(1.8)'; r.style.opacity = '0'; });
    setTimeout(() => r.remove(), 700);
  }, true);
});
"""


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def wait_http(url, timeout=15):
    end = time.time() + timeout
    while time.time() < end:
        try:
            urllib.request.urlopen(url, timeout=1).read()
            return
        except OSError:
            time.sleep(0.2)
    raise RuntimeError(f"server did not start: {url}")


def check(cond, msg):
    if not cond:
        raise AssertionError(msg)
    print("  ok:", msg)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--video-dir", help="record the browser session into this folder")
    ap.add_argument("--pace", type=float, default=1.0, help="multiply the pauses (bigger = slower)")
    args = ap.parse_args()

    work = Path(tempfile.mkdtemp(prefix="vps360-e2e-"))
    for name in ("floor-map.png", "walk-360.mp4"):
        shutil.copy(DEMO / name, work / name)
    project_file = work / "project.json"  # does not exist yet: a fresh project
    port = free_port()
    base = f"http://127.0.0.1:{port}"
    server = subprocess.Popen([sys.executable, str(ROOT / "app.py"), "--project", str(project_file),
                               "--port", str(port)], stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    console_errors = []
    try:
        wait_http(base + "/api/project")
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            ctx_args = {"viewport": {"width": 1280, "height": 800}}
            if args.video_dir:
                ctx_args["record_video_dir"] = args.video_dir
                ctx_args["record_video_size"] = {"width": 1280, "height": 800}
            ctx = browser.new_context(**ctx_args)
            ctx.add_init_script(CURSOR_JS)
            page = ctx.new_page()
            page.on("console", lambda m: m.type == "error" and console_errors.append(m.text))
            page.on("pageerror", lambda e: console_errors.append(str(e)))

            def pause(s):
                page.wait_for_timeout(int(s * 1000 * args.pace))

            last_xy = [None]

            def move_click(locator=None, xy=None, wait=0.5):
                if locator is not None:
                    box = locator.bounding_box()
                    xy = (box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
                if xy != last_xy[0]:
                    page.mouse.move(*xy, steps=18)
                    pause(0.25)
                last_xy[0] = xy
                page.mouse.click(*xy)
                pause(wait)

            def map_xy(px, py):
                box = page.locator("#mapImg").bounding_box()
                nat = page.evaluate("[mapImg.naturalWidth, mapImg.naturalHeight]")
                return (box["x"] + px / nat[0] * box["width"], box["y"] + py / nat[1] * box["height"])

            def seek_with_buttons(target_s):
                cur = page.evaluate("video.currentTime")
                step = page.locator('[data-step="1000"]')
                n = round(target_s - cur)
                for _ in range(n):
                    move_click(step, wait=0.12)
                page.wait_for_function(f"Math.abs(video.currentTime - {target_s}) < 0.001 && !video.seeking")
                pause(0.4)

            print("1. open and load")
            page.goto(base + "/")
            pause(1.2)
            page.locator("#mapPath").click()
            page.locator("#mapPath").type("floor-map.png", delay=40)
            page.locator("#videoPath").click()
            page.locator("#videoPath").type("walk-360.mp4", delay=40)
            move_click(page.locator("#loadBtn"), wait=0.3)
            page.wait_for_function("mapImg.complete && mapImg.naturalWidth > 0 && video.readyState >= 2")
            pause(1.0)
            check(json.loads(project_file.read_text())["map"] == "floor-map.png", "map and video saved")

            print("2. origin")
            move_click(page.locator("#pickOrigin"))
            move_click(xy=map_xy(100, 540), wait=0.6)
            move_click(page.locator("#lockOrigin"), wait=1.0)
            check(json.loads(project_file.read_text())["origin_px"] is not None, "origin locked")

            print("3. scale")
            move_click(page.locator("#pickScale"))
            move_click(xy=map_xy(690, 630), wait=0.4)
            move_click(xy=map_xy(940, 630), wait=0.6)
            page.locator("#scaleMetres").type("5", delay=120)
            pause(0.4)
            move_click(page.locator("#applyScale"), wait=1.0)
            mpp = json.loads(project_file.read_text())["metres_per_pixel"]
            check(abs(mpp - 0.02) < 0.0005, f"scale ~0.02 m/px (got {mpp:.5f})")

            print("4. anchors")
            move_click(page.locator("#pickAnchor"), wait=0.4)
            move_click(xy=map_xy(100, 540), wait=0.8)              # t = 0 s at the entrance
            seek_with_buttons(6.0)
            move_click(xy=map_xy(600, 515), wait=0.8)              # t = 6 s near DOOR B / corridor
            seek_with_buttons(13.0)
            move_click(xy=map_xy(750, 265), wait=0.8)              # t = 13 s inside the Lab
            move_click(page.locator("#pickAnchor"), wait=0.3)      # leave anchor mode
            saved = json.loads(project_file.read_text())
            check([a["t_ms"] for a in saved["anchors"]] == [0, 6000, 13000], "3 anchors saved, sorted")

            print("5. play")
            move_click(page.locator('#anchorRows a[data-seek="0"]'), wait=0.6)
            move_click(page.locator("#playPause"), wait=0)
            page.evaluate("video.playbackRate = 1.5")
            pause(5.5)
            page.evaluate("video.pause()")
            pos = page.locator("#posText").inner_text()
            check(pos.startswith("X "), f"live position shown: {pos}")
            pause(0.8)

            print("6. reload")
            page.reload()
            page.wait_for_function("document.querySelectorAll('#anchorRows tr').length === 3")
            page.wait_for_function("mapImg.complete && mapImg.naturalWidth > 0")
            check(page.locator("#anchorRows tr").count() == 3, "anchors restored after reload")
            page.evaluate("video.currentTime = 9.0")
            pause(1.5)
            check(page.locator("#posText").inner_text().startswith("X "), "position after reload")

            print("7. /position")
            r = page.request.get(base + "/position?t_ms=3000")
            body = r.json()
            check(r.status == 200 and body["estimate"] is True, f"/position?t_ms=3000 -> {body}")
            check(abs(body["x_m"] - 5.0) < 0.05 and abs(body["y_m"] - 0.25) < 0.05, "expected about (5.0, 0.25)")
            r = page.request.get(base + "/position?t_ms=20000")
            check(r.status == 400, f"/position?t_ms=20000 -> {r.status} {r.json()}")
            pause(0.5)
            ctx.close()
            browser.close()
        check(not console_errors, f"no browser console errors {console_errors}")
        print("project.json:\n" + project_file.read_text())
    finally:
        server.terminate()
        server.wait(timeout=5)
        shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    main()
