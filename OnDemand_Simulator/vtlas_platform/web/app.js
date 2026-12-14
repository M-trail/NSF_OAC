"use strict";

const $ = (id) => document.getElementById(id);
const PHASES = {
  queued: "Waiting in queue",
  starting: "Starting simulation",
  loading: "Loading map and weather",
  warmup: "Warming up traffic (SUMO + CARLA)",
  record: "Recording camera",
  encoding: "Encoding video",
};
const FIELDS = ["weather", "traffic", "vehicle", "friction", "speed_pct", "camera"];

let schema = null;
let traffic = null;
let shownParams = null;
let pollTimer = null;
let pollingJob = null;

// ------------------------------------------------------------------ utils
async function api(path, opts) {
  const res = await fetch(path, opts);
  let body = {};
  try { body = await res.json(); } catch (_) { /* empty */ }
  if (!res.ok && res.status !== 202) throw new Error(body.error || `HTTP ${res.status}`);
  return body;
}
function fmtMinutes(s) {
  if (s == null) return "";
  const m = Math.max(1, Math.round(s / 60));
  return m === 1 ? "about 1 minute" : `about ${m} minutes`;
}
function fmtDate(ts, withTime) {
  const d = new Date(ts * 1000);
  const opts = { year: "numeric", month: "short", day: "numeric" };
  if (withTime) Object.assign(opts, { hour: "2-digit", minute: "2-digit" });
  return d.toLocaleString(undefined, opts);
}
function el(tag, attrs, text) {
  const n = document.createElement(tag);
  Object.assign(n, attrs || {});
  if (text != null) n.textContent = text;
  return n;
}

// ------------------------------------------------------------------- form
function fillSelect(sel, choices) {
  sel.innerHTML = "";
  const groups = {};
  for (const c of choices) {
    let parent = sel;
    if (c.group) {
      if (!groups[c.group]) {
        groups[c.group] = el("optgroup", { label: c.group });
        sel.appendChild(groups[c.group]);
      }
      parent = groups[c.group];
    }
    parent.appendChild(el("option", { value: c.value }, c.label));
  }
}

function buildForm(s, initial) {
  const f = s.fields;
  fillSelect($("f-weather"), f.weather.choices);
  fillSelect($("f-vehicle"), f.vehicle.choices);
  fillSelect($("f-camera"), f.camera.choices);

  const seg = $("f-traffic");
  seg.innerHTML = "";
  for (const c of f.traffic.choices) {
    const b = el("button", { type: "button", value: c.value }, c.label);
    b.setAttribute("role", "radio");
    b.addEventListener("click", () => { setTraffic(c.value); onChange(); });
    seg.appendChild(b);
  }

  for (const [id, spec] of [["f-friction", f.friction], ["f-speed", f.speed_pct]]) {
    Object.assign($(id), { min: spec.min, max: spec.max, step: spec.step });
  }
  const chips = $("friction-presets");
  chips.innerHTML = "";
  for (const p of f.friction.presets) {
    const b = el("button", { type: "button" }, p.label);
    b.dataset.value = p.value;
    b.addEventListener("click", () => { $("f-friction").value = p.value; onChange(); });
    chips.appendChild(b);
  }

  $("f-weather").value = initial.weather;
  $("f-vehicle").value = initial.vehicle;
  $("f-camera").value = initial.camera;
  $("f-friction").value = initial.friction;
  $("f-speed").value = initial.speed_pct;
  setTraffic(initial.traffic);

  const r = s.render;
  $("run-hint").textContent =
    `Scenarios simulated before load right away. A new combination is queued and simulated ` +
    `(${r.warmup_s}s traffic warm-up + ${r.duration_s}s recording at ${r.width}x${r.height}).`;
}

function setTraffic(v) {
  traffic = v;
  for (const b of $("f-traffic").children) b.setAttribute("aria-checked", String(b.value === v));
}

function readForm() {
  const p = {
    weather: $("f-weather").value,
    traffic,
    vehicle: $("f-vehicle").value,
    friction: Number($("f-friction").value),
    speed_pct: Number($("f-speed").value),
    camera: $("f-camera").value,
  };
  if (p.vehicle === "traffic") p.speed_pct = schema.defaults.speed_pct;
  return p;
}

function sameParams(a, b) {
  if (!a || !b) return false;
  return FIELDS.every((k) => String(a[k]) === String(b[k]));
}

function onChange() {
  const p = readForm();
  $("o-friction").textContent = `${p.friction.toFixed(2)} x dry`;
  for (const b of $("friction-presets").children) {
    b.classList.toggle("on", Math.abs(Number(b.dataset.value) - p.friction) < 1e-6);
  }
  const egoless = p.vehicle === "traffic";
  $("speed-field").classList.toggle("disabled", egoless);
  $("f-speed").disabled = egoless;
  $("o-speed").textContent = egoless ? "set by SUMO" : `${$("f-speed").value}% of limit`;
  $("speed-hint").textContent = egoless
    ? "Pick a vehicle model to control the ego's speed and record its safety summary."
    : "";
  $("stale").hidden = !shownParams || sameParams(p, shownParams);
  localStorage.setItem("vtlas.params", JSON.stringify(p));
}

// ----------------------------------------------------------------- status
async function refreshStatus() {
  try {
    const s = await api("api/status");
    const box = $("status");
    box.classList.toggle("online", s.simulator_online);
    box.classList.toggle("offline", !s.simulator_online);
    const q = s.jobs_active === 1 ? "1 job in queue" : `${s.jobs_active} jobs in queue`;
    $("status-text").textContent = s.simulator_online
      ? `Simulator online · ${q}`
      : `Simulator offline · ${q}`;
  } catch (_) {
    $("status-text").textContent = "Server unreachable";
    $("status").className = "status offline";
  }
}

// ------------------------------------------------------------------ stage
function showOverlay(title, sub, progress, retry) {
  $("overlay").hidden = false;
  $("ov-title").textContent = title;
  $("ov-sub").textContent = sub || "";
  $("bar").hidden = progress == null;
  if (progress != null) $("fill").style.width = `${Math.round(progress * 100)}%`;
  $("retry").hidden = !retry;
}

function showJob(j) {
  if (j.state === "queued") {
    const pos = j.position > 1 ? `Position ${j.position} in the queue. ` : "Next in the queue. ";
    showOverlay("Queued for simulation", pos + `Expected in ${fmtMinutes(j.eta_s)}.`, 0, false);
  } else if (j.state === "running") {
    const phase = PHASES[j.phase] || "Simulating";
    const att = j.attempt > 1 ? ` (retry ${j.attempt - 1})` : "";
    showOverlay(`${phase}${att}`, `Done in ${fmtMinutes(j.eta_s)}.`, j.progress, false);
  } else if (j.state === "failed") {
    showOverlay("The simulation did not finish", j.error || "", null, true);
  }
}

function showVideo(payload, params) {
  const v = payload.video;
  const video = $("video");
  if (!video.src.endsWith(v.url)) {
    video.src = v.url;
  }
  video.hidden = false;
  $("overlay").hidden = true;
  video.play().catch(() => { /* autoplay may be blocked; controls are visible */ });
  shownParams = params;
  $("stale").hidden = true;
  renderDetails(v);
}

function renderDetails(v) {
  $("details").hidden = false;
  const badge = $("badge");
  badge.className = `badge ${v.source}`;
  if (v.source === "on_demand") {
    badge.textContent = "Simulated on demand";
    const rt = v.render_s ? ` Render time ${fmtMinutes(v.render_s).replace("about ", "")}.` : "";
    $("provenance").textContent = `Simulated on ${fmtDate(v.simulated_at, true)}.${rt} Clip length ${Math.round(v.duration_s)} s.`;
  } else {
    badge.textContent = "Stored run";
    $("provenance").textContent = `This scenario was simulated before, on ${fmtDate(v.simulated_at, false)}. ` +
      `Showing its stored run (${Math.round(v.duration_s)} s).`;
  }
  const pl = $("param-list");
  pl.innerHTML = "";
  for (const row of v.details) {
    pl.appendChild(el("dt", {}, row.label));
    pl.appendChild(el("dd", {}, row.value));
  }
  const ml = $("metric-list");
  ml.innerHTML = "";
  const m = v.metrics;
  if (m) {
    const rows = [
      ["Mean speed", `${m.mean_speed_kmh} km/h`],
      ["Max speed", `${m.max_speed_kmh} km/h`],
      ["Distance", `${m.distance_m} m`],
      ["Hard-braking events", `${m.hard_brake_events}`],
      ["Collisions", `${m.collisions}`],
    ];
    for (const [a, b] of rows) {
      ml.appendChild(el("dt", {}, a));
      ml.appendChild(el("dd", {}, b));
    }
    $("metrics-note").textContent = "Hard braking: deceleration above 4 m/s². Measured over the recorded clip.";
  } else {
    $("metrics-note").textContent = v.source === "library"
      ? "Not recorded for stored runs. Pick a vehicle model to simulate a run with an instrumented ego."
      : "Recorded only when a vehicle model is selected (the ego is then driven by CARLA physics).";
  }
}

// -------------------------------------------------------------- run / poll
function stopPolling() {
  if (pollTimer) clearTimeout(pollTimer);
  pollTimer = null;
  pollingJob = null;
}

async function poll(jobId, params) {
  pollingJob = jobId;
  try {
    const j = await api(`api/jobs/${jobId}`);
    if (pollingJob !== jobId) return;
    if (j.state === "ready") {
      localStorage.removeItem("vtlas.job");
      stopPolling();
      $("run").disabled = false;
      showVideo(j, params);
      refreshStatus();
      return;
    }
    showJob(j);
    if (j.state === "failed") {
      localStorage.removeItem("vtlas.job");
      stopPolling();
      $("run").disabled = false;
      return;
    }
  } catch (e) {
    showOverlay("Lost contact with the server", "Retrying…", null, false);
  }
  pollTimer = setTimeout(() => poll(jobId, params), 2000);
}

function paramsToHash(p) {
  return "#" + FIELDS.map((k) => `${k}=${encodeURIComponent(p[k])}`).join("&");
}
function paramsFromHash() {
  if (location.hash.length < 2) return null;
  const out = {};
  for (const part of location.hash.slice(1).split("&")) {
    const [k, v] = part.split("=");
    if (FIELDS.includes(k) && v !== undefined) out[k] = decodeURIComponent(v);
  }
  return Object.keys(out).length ? out : null;
}

async function run() {
  const params = readForm();
  history.replaceState(null, "", paramsToHash(params));   // shareable link
  stopPolling();
  $("run").disabled = true;
  $("video").pause();
  $("video").hidden = true;
  showOverlay("Submitting scenario…", "", null, false);
  try {
    const res = await api("api/simulate", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(params),
    });
    if (res.state === "ready") {
      $("run").disabled = false;
      showVideo(res, params);
      return;
    }
    localStorage.setItem("vtlas.job", JSON.stringify({ id: res.job_id, params }));
    showJob(res);
    poll(res.job_id, params);
    refreshStatus();
  } catch (e) {
    $("run").disabled = false;
    showOverlay("Could not start the simulation", e.message, null, false);
  }
}

// ------------------------------------------------------------------- boot
async function boot() {
  try {
    const opts = await api("api/options");
    schema = opts.schema;
    let initial = Object.assign({}, schema.defaults);
    const linked = paramsFromHash();
    try {
      const saved = JSON.parse(localStorage.getItem("vtlas.params") || "null");
      if (saved && !linked) Object.assign(initial, saved);
    } catch (_) { /* ignore */ }
    if (linked) Object.assign(initial, linked);
    buildForm(schema, initial);
    onChange();
    if (linked) {
      localStorage.removeItem("vtlas.job");   // a shared link wins over a pending job
      run();
    }
  } catch (e) {
    showOverlay("The simulation server is not reachable", e.message, null, false);
    return;
  }
  $("form").addEventListener("input", onChange);
  $("form").addEventListener("submit", (ev) => { ev.preventDefault(); run(); });
  $("retry").addEventListener("click", run);
  refreshStatus();
  setInterval(refreshStatus, 10000);

  try {
    const pending = JSON.parse(localStorage.getItem("vtlas.job") || "null");
    if (pending && !paramsFromHash()) {
      $("run").disabled = true;
      poll(pending.id, pending.params);
    }
  } catch (_) { /* ignore */ }
}

boot();
