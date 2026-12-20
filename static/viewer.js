// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Benny Chan - MacroKinetic, London
//
// vps360-mapper browser side: plain JS, no build step.
// The SVG overlay uses the map image's natural pixel size as its viewBox,
// so every overlay coordinate is an image pixel (x right, y down).
// Metres (X right, Y up from the origin) are converted with the project's
// origin_px and metres_per_pixel.
"use strict";

(() => {
  const $ = (id) => document.getElementById(id);
  const SVG_NS = "http://www.w3.org/2000/svg";
  // Same colours as the CSS variables in index.html
  const HALO = { "paint-order": "stroke", stroke: "#fff", "stroke-width": 3, "stroke-linejoin": "round" };
  const C = { origin: "#0a8a3a", scale: "#b35c00", anchor: "#6f42c1", pos: "#d1242f" };
  const video = $("video");
  const img = $("mapImg");
  const svg = $("overlay");

  const state = {
    project: null,
    mode: "idle",          // idle | origin | scale | anchor
    pendingOrigin: null,   // [x, y] px, before lock
    scalePts: [],          // up to two [x, y] px
    position: null,        // {x_m, y_m} or null
    natW: 0, natH: 0,
    lastQueried: null, lastAt: 0, inFlight: false,
    mapSrc: "", videoSrc: "",
  };

  // ------------------------------------------------------------------ helpers
  let statusTimer = null;
  function status(msg, isError = false) {
    const el = $("status");
    el.textContent = msg;
    el.className = "show" + (isError ? " err" : "");
    clearTimeout(statusTimer);
    statusTimer = setTimeout(() => { el.className = ""; }, isError ? 4500 : 2200);
  }

  async function api(method, url, body) {
    const opts = { method, headers: {} };
    if (body !== undefined) {
      opts.headers["Content-Type"] = "application/json";
      opts.body = JSON.stringify(body);
    }
    const res = await fetch(url, opts);
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.error || `${res.status} ${res.statusText}`);
    return data;
  }

  const fmt = (v, d = 2) => Number(v).toFixed(d);
  const nowMs = () => Math.round(video.currentTime * 1000);

  function pxToM(px) {
    const p = state.project;
    return [(px[0] - p.origin_px[0]) * p.metres_per_pixel,
            (p.origin_px[1] - px[1]) * p.metres_per_pixel];
  }
  function mToPx(m) {
    const p = state.project;
    return [p.origin_px[0] + m[0] / p.metres_per_pixel,
            p.origin_px[1] - m[1] / p.metres_per_pixel];
  }

  function el(tag, attrs, text) {
    const e = document.createElementNS(SVG_NS, tag);
    for (const [k, v] of Object.entries(attrs)) e.setAttribute(k, v);
    if (text !== undefined) e.textContent = text;
    return e;
  }

  // ------------------------------------------------------------------ project
  function applyProject(data) {
    state.project = data.project;
    const p = state.project;
    $("projectFile").textContent = data.project_file;
    $("mapPath").value = p.map;
    $("videoPath").value = p.video;

    const mapSrc = data.map_ok ? `/media/map?f=${encodeURIComponent(p.map)}` : "";
    if (mapSrc !== state.mapSrc) {
      state.mapSrc = mapSrc;
      if (mapSrc) { img.src = mapSrc; } else { img.hidden = true; svg.setAttribute("hidden", ""); $("mapPlaceholder").hidden = false; }
    }
    const videoSrc = data.video_ok ? `/media/video?f=${encodeURIComponent(p.video)}` : "";
    if (videoSrc !== state.videoSrc) {
      state.videoSrc = videoSrc;
      if (videoSrc) video.src = videoSrc; else video.removeAttribute("src");
    }

    const hasAnchors = p.anchors.length > 0;
    $("originVal").textContent = p.origin_px
      ? `locked at pixel (${fmt(p.origin_px[0], 0)}, ${fmt(p.origin_px[1], 0)})` : "not set";
    $("scaleVal").textContent = p.metres_per_pixel
      ? `${fmt(p.metres_per_pixel, 5)} m per pixel (${fmt(1 / p.metres_per_pixel, 1)} px per m)` : "not set";
    $("stepLoad").classList.toggle("done", data.map_ok && data.video_ok);
    $("stepOrigin").classList.toggle("done", !!p.origin_px);
    $("stepScale").classList.toggle("done", !!p.metres_per_pixel);
    $("stepAnchors").classList.toggle("done", p.anchors.length >= 2);
    $("pickOrigin").disabled = hasAnchors || !data.map_ok;
    $("pickScale").disabled = hasAnchors || !data.map_ok;
    $("pickAnchor").disabled = !(p.origin_px && p.metres_per_pixel && data.map_ok);
    $("pickOrigin").title = hasAnchors ? "Delete all anchors to change the origin" : "";
    $("pickScale").title = hasAnchors ? "Delete all anchors to change the scale" : "";

    const rows = $("anchorRows");
    rows.replaceChildren();
    for (const a of p.anchors) {
      const tr = document.createElement("tr");
      tr.innerHTML = `<td><a href="#" data-seek="${a.t_ms}">${fmt(a.t_ms / 1000, 3)}</a></td>` +
        `<td>${fmt(a.x_m)}</td><td>${fmt(a.y_m)}</td>` +
        `<td><button data-del="${a.t_ms}" title="Delete anchor">x</button></td>`;
      rows.appendChild(tr);
    }
    state.lastQueried = null; // force a fresh /position query
    draw();
  }

  async function reload() {
    try { applyProject(await api("GET", "/api/project")); }
    catch (e) { status(e.message, true); }
  }

  // ------------------------------------------------------------------ drawing
  function draw() {
    if (!state.natW || !state.project) return;
    const p = state.project;
    const r = state.natW / 110;        // marker size relative to the map
    const fs = state.natW / 55;        // label font size
    svg.replaceChildren();

    // Scale-picking line (while choosing two points)
    if (state.scalePts.length) {
      const [a, b] = [state.scalePts[0], state.scalePts[1] || state.scalePts[0]];
      svg.append(el("line", { x1: a[0], y1: a[1], x2: b[0], y2: b[1], stroke: C.scale,
        "stroke-width": 3, "vector-effect": "non-scaling-stroke", "stroke-dasharray": "6 4" }));
      for (const q of state.scalePts) svg.append(el("circle", { cx: q[0], cy: q[1], r: r * 0.6, fill: C.scale }));
      if (state.scalePts.length === 2) {
        const px = Math.hypot(b[0] - a[0], b[1] - a[1]);
        svg.append(el("text", { x: (a[0] + b[0]) / 2, y: (a[1] + b[1]) / 2 - r, "font-size": fs,
          fill: C.scale, "text-anchor": "middle", "font-weight": 700 }, `${px.toFixed(0)} px`));
      }
    }

    // Pending origin (picked, not yet locked)
    if (state.pendingOrigin) {
      const [x, y] = state.pendingOrigin;
      svg.append(el("circle", { cx: x, cy: y, r: r * 1.2, fill: "none", stroke: C.origin,
        "stroke-width": 3, "vector-effect": "non-scaling-stroke", "stroke-dasharray": "4 3" }));
    }

    if (p.origin_px) {
      const [ox, oy] = p.origin_px;
      const len = state.natW / 14;
      // Axes: X right, Y up
      svg.append(el("line", { x1: ox, y1: oy, x2: ox + len, y2: oy, stroke: C.origin, "stroke-width": 3, "vector-effect": "non-scaling-stroke" }));
      svg.append(el("line", { x1: ox, y1: oy, x2: ox, y2: oy - len, stroke: C.origin, "stroke-width": 3, "vector-effect": "non-scaling-stroke" }));
      svg.append(el("text", { x: ox + len + 4, y: oy + fs * 0.35, "font-size": fs, fill: C.origin, "font-weight": 700 }, "X"));
      svg.append(el("text", { x: ox - fs * 0.35, y: oy - len - 4, "font-size": fs, fill: C.origin, "font-weight": 700 }, "Y"));
      svg.append(el("circle", { cx: ox, cy: oy, r: r * 0.7, fill: C.origin }));
      svg.append(el("text", { x: ox + r, y: oy + fs * 1.3, "font-size": fs * 0.8, fill: C.origin, "font-weight": 700, ...HALO }, "origin (0, 0)"));

      // Scale reference: a bar of a round length along +X, drawn just below the origin.
      if (p.metres_per_pixel) {
        const metres = niceLength(state.natW * 0.25 * p.metres_per_pixel);
        const px = metres / p.metres_per_pixel;
        const y = oy + fs * 2.6;
        svg.append(el("line", { x1: ox, y1: y, x2: ox + px, y2: y, stroke: C.scale, "stroke-width": 4, "vector-effect": "non-scaling-stroke" }));
        for (const x of [ox, ox + px]) svg.append(el("line", { x1: x, y1: y - r * 0.6, x2: x, y2: y + r * 0.6, stroke: C.scale, "stroke-width": 3, "vector-effect": "non-scaling-stroke" }));
        svg.append(el("text", { x: ox + px / 2, y: y - r * 0.8, "font-size": fs * 0.8, fill: C.scale, "text-anchor": "middle", "font-weight": 700, ...HALO }, `${metres} m`));
      }
    }

    if (p.origin_px && p.metres_per_pixel && p.anchors.length) {
      // Route through anchors (what linear interpolation follows)
      const pts = p.anchors.map((a) => mToPx([a.x_m, a.y_m]));
      svg.append(el("polyline", { points: pts.map((q) => q.join(",")).join(" "), fill: "none",
        stroke: C.anchor, "stroke-width": 2, "stroke-dasharray": "6 5", "vector-effect": "non-scaling-stroke", opacity: 0.8 }));
      p.anchors.forEach((a, i) => {
        const [x, y] = pts[i];
        svg.append(el("rect", { x: x - r * 0.6, y: y - r * 0.6, width: r * 1.2, height: r * 1.2, fill: C.anchor, transform: `rotate(45 ${x} ${y})` }));
        svg.append(el("text", { x: x + r, y: y - r * 0.8, "font-size": fs * 0.75, fill: C.anchor, "font-weight": 700, ...HALO }, `${(a.t_ms / 1000).toFixed(1)} s`));
      });
    }

    if (state.position) {
      const [x, y] = mToPx([state.position.x_m, state.position.y_m]);
      svg.append(el("circle", { cx: x, cy: y, r: r * 1.9, fill: C.pos, opacity: 0.18 }));
      svg.append(el("circle", { cx: x, cy: y, r: r * 0.85, fill: C.pos, stroke: "#fff", "stroke-width": 2, "vector-effect": "non-scaling-stroke" }));
    }
  }

  function niceLength(m) {
    for (const v of [100, 50, 20, 10, 5, 2, 1, 0.5, 0.2, 0.1]) if (v <= m) return v;
    return 0.1;
  }

  // ------------------------------------------------------------------ modes
  function setMode(mode) {
    state.mode = state.mode === mode ? "idle" : mode;
    if (state.mode !== "origin") { state.pendingOrigin = null; $("lockOrigin").disabled = true; }
    if (state.mode !== "scale") { state.scalePts = []; $("applyScale").disabled = true; }
    for (const [id, m] of [["pickOrigin", "origin"], ["pickScale", "scale"], ["pickAnchor", "anchor"]])
      $(id).classList.toggle("active", state.mode === m);
    svg.classList.toggle("picking", state.mode !== "idle");
    $("modeLabel").textContent = {
      idle: "", origin: "- click to place the origin",
      scale: "- click two points", anchor: "- click to anchor the current video time",
    }[state.mode];
    draw();
  }

  function eventToPx(ev) {
    const rect = svg.getBoundingClientRect();
    return [Math.round((ev.clientX - rect.left) / rect.width * state.natW * 10) / 10,
            Math.round((ev.clientY - rect.top) / rect.height * state.natH * 10) / 10];
  }

  svg.addEventListener("click", async (ev) => {
    const px = eventToPx(ev);
    if (state.mode === "origin") {
      state.pendingOrigin = px;
      $("lockOrigin").disabled = false;
      draw();
    } else if (state.mode === "scale") {
      if (state.scalePts.length >= 2) state.scalePts = [];
      state.scalePts.push(px);
      $("applyScale").disabled = state.scalePts.length !== 2;
      if (state.scalePts.length === 2) $("scaleMetres").focus();
      draw();
    } else if (state.mode === "anchor") {
      if (!video.paused) video.pause();
      const t = nowMs();
      try {
        applyProject(await api("POST", "/api/anchors", { t_ms: t, x_px: px[0], y_px: px[1] }));
        const [x, y] = pxToM(px);
        status(`Anchor at ${(t / 1000).toFixed(3)} s -> (${fmt(x)}, ${fmt(y)}) m saved`);
      } catch (e) { status(e.message, true); }
    }
  });

  $("pickOrigin").onclick = () => setMode("origin");
  $("pickScale").onclick = () => setMode("scale");
  $("pickAnchor").onclick = () => setMode("anchor");

  $("lockOrigin").onclick = async () => {
    if (!state.pendingOrigin) return;
    try {
      applyProject(await api("POST", "/api/project", { origin_px: state.pendingOrigin }));
      setMode("idle");
      status("Origin locked and saved");
    } catch (e) { status(e.message, true); }
  };

  $("applyScale").onclick = async () => {
    const metres = parseFloat($("scaleMetres").value);
    if (!(metres > 0)) { status("Type the real distance in metres first", true); return; }
    const [p1, p2] = state.scalePts;
    try {
      applyProject(await api("POST", "/api/scale", { p1, p2, distance_m: metres }));
      setMode("idle");
      status("Scale set and saved");
    } catch (e) { status(e.message, true); }
  };

  $("loadBtn").onclick = async () => {
    try {
      applyProject(await api("POST", "/api/project", { map: $("mapPath").value.trim(), video: $("videoPath").value.trim() }));
      status("Map and video loaded");
    } catch (e) { status(e.message, true); }
  };

  $("anchorRows").addEventListener("click", async (ev) => {
    const t = ev.target;
    if (t.dataset.seek !== undefined) {
      ev.preventDefault();
      video.currentTime = Number(t.dataset.seek) / 1000;
    } else if (t.dataset.del !== undefined) {
      try {
        applyProject(await api("DELETE", `/api/anchors/${t.dataset.del}`));
        status("Anchor deleted");
      } catch (e) { status(e.message, true); }
    }
  });

  // ------------------------------------------------------------------ video
  document.querySelectorAll("[data-step]").forEach((b) => {
    b.onclick = () => {
      video.pause();
      const t = Math.max(0, Math.min(video.duration || 0, video.currentTime + Number(b.dataset.step) / 1000));
      video.currentTime = t;
    };
  });
  $("playPause").onclick = () => (video.paused ? video.play() : video.pause());
  video.addEventListener("play", () => { $("playPause").textContent = "Pause"; });
  video.addEventListener("pause", () => { $("playPause").textContent = "Play"; });

  img.addEventListener("load", () => {
    state.natW = img.naturalWidth;
    state.natH = img.naturalHeight;
    svg.setAttribute("viewBox", `0 0 ${state.natW} ${state.natH}`);
    img.hidden = false; svg.removeAttribute("hidden"); $("mapPlaceholder").hidden = true;
    draw();
  });
  img.addEventListener("error", () => status("Could not load the map image", true));
  video.addEventListener("error", () => { if (state.videoSrc) status("Could not load the video", true); });

  // Ask the server for the estimated position as the video time changes.
  async function updatePosition() {
    const t = nowMs();
    $("timeLabel").textContent = `${(t / 1000).toFixed(3)} s`;
    if (t === state.lastQueried || state.inFlight || !state.project) return;
    if (performance.now() - state.lastAt < 80) return; // about 12 queries a second at most
    state.lastAt = performance.now();
    state.lastQueried = t;
    const anchors = state.project.anchors;
    if (anchors.length < 2) {
      state.position = null;
      $("posText").textContent = "need 2+ anchors";
      draw();
      return;
    }
    // The server would answer 400 here; skip the request to keep the console clean.
    if (t < anchors[0].t_ms || t > anchors[anchors.length - 1].t_ms) {
      state.position = null;
      $("posText").textContent = "outside the anchored range";
      draw();
      return;
    }
    state.inFlight = true;
    try {
      const res = await fetch(`/position?t_ms=${t}`);
      const data = await res.json();
      if (res.ok) {
        state.position = data;
        $("posText").textContent = `X ${fmt(data.x_m)} m, Y ${fmt(data.y_m)} m`;
      } else {
        state.position = null;
        $("posText").textContent = "outside the anchored range";
      }
      draw();
    } catch (e) {
      // network hiccup: try again on the next frame
      state.lastQueried = null;
    } finally {
      state.inFlight = false;
    }
  }
  (function loop() { updatePosition(); requestAnimationFrame(loop); })();

  reload();
})();
