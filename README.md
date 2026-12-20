# vps360-mapper

Match a 360 walk-through video to a floor map, by hand, and ask "where was the camera at time t?".

You load a floor-map image and an equirectangular 360 MP4 (for example one exported from the DJI app). You fix an origin on the map, set the scale from a known distance, then scrub the video and click the matching spot on the map a few times. Each click is an **anchor**: a video time plus a position in metres. Between anchors the tool estimates the position by straight-line interpolation, and a small local API returns that estimate for any time.

![Demo: load, lock origin, set scale, add anchors, play](docs/demo.gif)

Full-quality recording: [docs/demo.mp4](docs/demo.mp4) (about 27 s, no sound).

It is a small, local, single-user tool: Python 3.12 + Flask, plain JavaScript, an SVG overlay and one JSON file. No database, no cloud, no build step.

## Quick start

```sh
git clone https://github.com/macrokinetic-ai/vps360-mapper.git
cd vps360-mapper
python3.12 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python -m unittest
python app.py
```

Then open <http://127.0.0.1:8360/>. Use `python3.12` or any Python 3.12 you have; on Windows activate with `.venv\Scripts\activate`. The demo project in `examples/demo/` is already calibrated and has five anchors, so you can press Play and watch the red dot move.

The app writes changes straight into the project file. To get the demo back as it was: `git checkout examples/demo/project.json`.

Options: `python app.py --project path/to/project.json --port 8360 --host 127.0.0.1`. It binds to `127.0.0.1` (this computer only) by default. There is no login, so do not expose it on a network.

## Workflow

1. **Load.** Put the map image and the MP4 in the same folder as your `project.json` (a missing `project.json` is created on the first change). Type their file names in step 1 and press **Load**. Only files inside the project folder are served.
2. **Lock origin.** Press **Pick origin**, click a point on the map (for example the entrance), then **Lock origin**. All positions are measured from here.
3. **Set scale.** Press **Pick 2 points**, click two points you know the real distance between (a scale bar, a wall, a doorway), type the distance in metres and press **Set scale**. This sets `metres_per_pixel`.
4. **Scrub and anchor.** Press **Add anchors**. Scrub or step the video (buttons for 0.1 s and 1 s) to a moment where you recognise where the camera is, then click that spot on the map. Repeat. More anchors, especially at turns and speed changes, give better estimates. Click a time in the table to jump to it, or **x** to delete an anchor.
5. **Query.** Play the video: the red dot is the estimated position. Other programs can call `GET /position?t_ms=...`.

Origin and scale are locked once anchors exist, because anchors are stored in metres. Delete the anchors first if you need to change them.

## Coordinates

- Metres, relative to the locked origin.
- **X is to the right** on the map image, **Y is up** on the map image.
- Image pixels have y pointing down, so the y axis is flipped: `x_m = (x_px - origin_x) * metres_per_pixel` and `y_m = (origin_y - y_px) * metres_per_pixel`.
- Map pixels are the image's own (natural) pixels, whatever size it is shown at.

## project.json

```json
{
  "version": 1,
  "video": "walk-360.mp4",
  "map": "floor-map.png",
  "origin_px": [100.0, 540.0],
  "metres_per_pixel": 0.02,
  "anchors": [
    {"t_ms": 0, "x_m": 0.0, "y_m": 0.0},
    {"t_ms": 6000, "x_m": 10.0, "y_m": 0.5}
  ]
}
```

- `video` and `map` are paths relative to the folder that holds `project.json`.
- `origin_px` and `metres_per_pixel` are `null` until you set them.
- `anchors` are kept sorted by `t_ms` (integer milliseconds from the start of the video).
- Adding an anchor at a time that already has one **replaces** it (handy for fixing a wrong click). A file that contains two anchors with the same time is rejected.
- Files with any other `version`, unknown keys or bad values are rejected with a clear error.
- Every save is atomic: the app writes a temporary file in the same folder and renames it over `project.json`, so a crash never leaves a half-written file.

## API

All responses are JSON. Errors look like `{"error": "..."}`.

### `GET /position?t_ms=<integer>`

```sh
curl "http://127.0.0.1:8360/position?t_ms=3000"
```

```json
{"t_ms":3000,"x_m":5.0,"y_m":0.25,"estimate":true}
```

Times outside the anchored range are refused, never extrapolated:

```sh
curl -i "http://127.0.0.1:8360/position?t_ms=20000"
```

```
HTTP/1.1 400 BAD REQUEST
Content-Type: application/json
...
{"error":"t_ms 20000 is outside the anchored range 0..18000 ms"}
```

A missing or non-integer `t_ms` (for example `t_ms=1.5`) and a project with fewer than 2 anchors also return `400` with an explanation. The first and last anchor times are inside the range.

**`"estimate": true`** means the position is a linear interpolation between the two anchors either side of `t_ms`. It assumes the camera moved in a straight line at constant speed between them. It is not a measured position.

### Other routes (used by the page)

| Method and path | What it does |
| --- | --- |
| `GET /` | The page |
| `GET /media/map`, `GET /media/video` | The project's own map and video (with range requests for seeking) |
| `GET /api/project` | The current project |
| `POST /api/project` | Change `map`, `video`, `origin_px` or `metres_per_pixel` |
| `POST /api/scale` | `{"p1": [x, y], "p2": [x, y], "distance_m": 5}` sets `metres_per_pixel` |
| `POST /api/anchors` | `{"t_ms": 6000, "x_px": 600, "y_px": 515}` or `{"t_ms": 6000, "x_m": 10, "y_m": 0.5}` |
| `DELETE /api/anchors/<t_ms>` | Delete one anchor |

## Limitations

- **No automatic visual positioning.** Every anchor is a human judgement. The tool only interpolates between them.
- **The 360 video is shown flat** as the raw equirectangular frame. There is no 360 viewer or projection yet.
- **Accuracy depends on anchor density.** Between anchors the estimate is a straight line at constant speed, so it cuts corners and ignores stops. The demo video eases in and out between its route points on purpose, so you can see the estimate drift from the true path.
- **One floor, one video, one map** per project.
- **Not field-tested.** It has only been tried with the synthetic demo in this repo. Field tests with real footage start in 2027.

## DJI note

It works with ordinary equirectangular MP4 files, such as 360 videos exported from the DJI app. It does not use the DJI SDK and does not read DJI telemetry. This project is not affiliated with, or endorsed by, DJI.

## Demo files

Everything in `examples/demo/` is synthetic and generated by code in this repo: no photos or third-party footage. The floor plan is drawn with Pillow; the 18 s, 1280x640 equirectangular video shows labelled landmark posts, compass headings and a burnt-in timecode as a virtual camera walks a route. To rebuild them (needs Pillow and ffmpeg with libx264):

```sh
pip install Pillow
python examples/demo/make_demo.py
```

`docs/record_demo.py` is the end-to-end browser check that also records `docs/demo.mp4` and `docs/demo.gif`. It needs Playwright (`pip install playwright && playwright install chromium`), which is not needed to run the app.

## Licence

GNU Affero General Public License v3.0 only (`AGPL-3.0-only`), see [LICENSE](LICENSE).

In plain terms: you can use, study, change and share this code. If you share a changed version, you must share its source under the same licence. The AGPL adds one rule on top of the GPL: **if you run a changed version as a service that other people use over a network** (for example you host it for your team or customers), you must offer those users the source code of your changed version. Running it unchanged, or only for yourself on your own computer, needs nothing extra.

Benny Chan – MacroKinetic MediaTech Limited, London
