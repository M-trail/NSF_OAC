/* A script error here is silent: the markup renders, the buttons are all
   present, and nothing at all happens when they are pressed. Saying so in the
   header costs eight lines and turns "it is broken" into a sentence naming the
   line. The title carries it too, which is how a headless browser can be asked
   whether the page is alive without a debugger attached. */
window.addEventListener("error", (event) => {
  const where = (event.filename || "").split("/").pop() + ":" + (event.lineno || 0);
  document.title = "SUMOtoRoadRunner - script error";
  const dot = document.getElementById("envDot");
  const text = document.getElementById("envText");
  if (dot) dot.className = "dot bad";
  if (text) text.textContent = "page script stopped: " + event.message + " (" + where + ")";
});
window.addEventListener("unhandledrejection", (event) => {
  document.title = "SUMOtoRoadRunner - script error";
  const text = document.getElementById("envText");
  if (text) text.textContent = "page script stopped: " + (event.reason && event.reason.message
    ? event.reason.message : event.reason);
});

const $ = (id) => document.getElementById(id);
const log = $("log");
let busy = false;
/* What is being done: "generation" (building a network from the form) or
   "simulation" (running a built one in SUMO and filming it in RoadRunner). */
let group = "generation";

function el(tag, cls, text) {
  const node = document.createElement(tag);
  if (cls) node.className = cls;
  if (text !== undefined) node.textContent = text;
  return node;
}

/* The page follows the output down, the way it did before: whatever arrives is
   at the bottom, so the bottom is where to be. The ask bar is fixed to the floor
   of the window, so the page has to leave room for it, and that room changes
   when the form opens or folds. */
function fitBar() {
  /* The header, measured rather than assumed: it is taller whenever it wraps. */
  const header = document.querySelector("header");
  if (header) {
    document.documentElement.style.setProperty("--head-h", header.offsetHeight + "px");
  }
  const ask = document.querySelector("form.ask");
  if (!ask) return;                 // the server stopped and took the bar with it
  const askHeight = ask.offsetHeight;
  document.body.style.paddingBottom = (askHeight + 24) + "px";
  /* The sidebar's height is measured against this. */
  document.documentElement.style.setProperty("--bar-h", askHeight + "px");
}

function scrollDown() {
  // Not smooth: each new section interrupts the previous animation, so a burst
  // of them leaves the page hundreds of pixels short of the bottom and the
  // output looks like it stopped arriving.
  window.scrollTo({ top: document.body.scrollHeight, behavior: "auto" });
}

window.addEventListener("resize", fitBar);
window.addEventListener("load", fitBar);

function addSaid(text) {
  log.append(el("div", "said", text));
  fitBar();
  scrollDown();
}
function addBlock(event) {
  /* A choice being put to the user. renderChoices() draws the same choice from
     the session state, as buttons with the real names on them, so the numbered
     list is not printed as well. */
  if (event.kind === "question") return;
  if (event.detail) { addDetailBlock(event); return; }
  const box = el("div", "block" + (event.kind === "debug" ? " debug" : ""));
  box.append(el("h3", null, event.title));
  if (event.lines && event.lines.length) box.append(el("pre", null, event.lines.join("\n")));
  log.append(box);
  fitBar();
  scrollDown();
}

function addDetailBlock(event) {
  const box = document.createElement("details");
  box.className = "block detail";
  box.append(el("summary", null, event.title));
  if (event.lines && event.lines.length) box.append(el("pre", null, event.lines.join(String.fromCharCode(10))));
  box.addEventListener("toggle", () => { fitBar(); scrollDown(); });
  log.append(box);
  fitBar();
  scrollDown();
}

function addNotice(text) {
  if (!text) return;
  log.append(el("div", "notice", text));
  fitBar();
  scrollDown();
}
function addError(message) {
  const box = el("div", "block error");
  box.append(el("h3", null, "Failed"));
  box.append(el("pre", null, message));
  log.append(box);
  fitBar();
  scrollDown();
}

let stepList = null;
const stepNodes = new Map();

/* A step that has been sitting on "..." for two minutes looks the same as a
   step that died. The marker cycles instead, so a long netconvert reads as
   working rather than stuck. */
const SPIN_FRAMES = [".     ", "..    ", "...   ", "..    "];
let spinFrame = 0;
let spinTimer = null;

/* What a step says about itself: what the server reported - "37%" while a big
   network is read - and how long it has been running. The seconds are the
   page's own, so a step whose work reports nothing still visibly ticks, and
   they stay on the line when it finishes: applying a change to a city is
   several minutes-long steps, and which one took them is worth keeping. */
function showStepTime(node) {
  const started = Number(node.dataset.started || 0);
  const ended = Number(node.dataset.ended || 0);
  const seconds = Math.round(((ended || Date.now()) - started) / 1000);
  const parts = [];
  if (node.dataset.note) parts.push(node.dataset.note);
  if (seconds >= 3) parts.push(seconds >= 90 ? Math.floor(seconds / 60) + " m " + (seconds % 60) + " s" : seconds + " s");
  node.querySelector(".note").textContent = parts.length ? "  " + parts.join(" \u00b7 ") : "";
}

function tickSpinner() {
  const running = document.querySelectorAll(".steps li.running");
  if (!running.length) { clearInterval(spinTimer); spinTimer = null; return; }
  spinFrame = (spinFrame + 1) % SPIN_FRAMES.length;
  running.forEach((node) => {
    node.querySelector(".marker").textContent = SPIN_FRAMES[spinFrame];
    showStepTime(node);
  });
}

function addStep(event) {
  if (!stepList) { stepList = el("ul", "steps"); log.append(stepList); }
  let node = stepNodes.get(event.step);
  if (!node) {
    node = el("li", "running");
    node.append(el("span", "marker", SPIN_FRAMES[spinFrame]), el("span", null, event.step),
                el("span", "note"));
    node.dataset.started = String(Date.now());
    stepNodes.set(event.step, node);
    stepList.append(node);
  }
  if (event.state === "note") { node.dataset.note = event.note || ""; showStepTime(node); return; }
  const done = event.state === "done";
  if (done) { node.dataset.ended = String(Date.now()); node.dataset.note = ""; }
  node.className = done ? "done" : "running";
  node.querySelector(".marker").textContent = done ? "done  " : SPIN_FRAMES[spinFrame];
  showStepTime(node);
  if (!done && !spinTimer) spinTimer = setInterval(tickSpinner, 220);
  scrollDown();
}

function endSteps() {
  stepList = null;
  stepNodes.clear();
  if (spinTimer) { clearInterval(spinTimer); spinTimer = null; }
}

/* ---- sidebar ---- */
/* The three files a build keeps: the SUMO network, the same roads as
   OpenDRIVE, and the OSM it was built from. The build deletes its working
   files. */
const MAIN_FILES = [
  { ending: ".net.xml", label: "SUMO network" },
  { ending: ".xodr", label: "OpenDRIVE (.xodr)" },
  { ending: ".osm.xml", label: "OSM, as downloaded" },
];

function fileRow(file, label) {
  const item = el("li");
  if (label) item.append(el("span", "what", label));
  const link = el("a", null, file.name);
  link.href = "/output/" + encodeURIComponent(file.name);
  link.setAttribute("download", file.name);
  item.append(link, el("span", "size", "  " + (file.size / 1024 / 1024).toFixed(1) + " MB"));
  return item;
}

function renderFiles(files) {
  const box = $("files");
  box.textContent = "";
  if (!files || !files.length) { box.append(el("p", "hint", "Nothing built yet.")); return; }
  const main = el("ul", "files main");
  const rest = el("ul", "files");
  let overlay = null;
  for (const file of files) {
    const kind = MAIN_FILES.find((m) => file.name.endsWith(m.ending));
    (kind ? main : rest).append(fileRow(file, kind ? kind.label : ""));
    /* The newest picture, not the first. The OSM-only picture is drawn after
       the build's overlay, so newest alone would pick it. */
    if (file.image && !file.osm_only && (!overlay || (file.mtime || 0) > (overlay.mtime || 0))) overlay = file;
  }
  if (overlay) overlay = overlay.name;
  /* The picture first: it is what says whether the build is right, and the
     file names under it are what gets picked up once it is. */
  if (overlay) {
    const image = el("img", "overlay");
    image.src = "/output/" + encodeURIComponent(overlay) + "?preview=1";
    image.alt = "network overlay";
    image.title = "Click to enlarge";
    image.loading = "lazy";
    const name = overlay;
    image.addEventListener("click", () => openViewer(name, image));
    box.append(image);
  }
  if (main.children.length) box.append(main);
  /* The .xodr is made after the network, and making it can fail on its own.
     The transcript's OpenDRIVE section says why; this says that it happened. */
  if (!files.some((file) => file.name.endsWith(".xodr"))) {
    box.append(el("p", "hint warn", "No .xodr was written for this build. "
      + "The transcript says why."));
  }
  box.append(rest);
}

/* ---- the overlay, full window ----
   Wheel zooms about the pointer, drag moves, double-click goes to 3x there and
   back. Zoom is relative to the whole picture fitting the window: 1 is Fit and
   12 is as far as it goes.

   It opens on the card's own 1600px preview, which is already loaded, and then
   asks the server for a 4000px copy and swaps that in when it has arrived and
   been decoded. The picture's size and place are set here in CSS pixels, so
   the swap moves nothing. The original is not an option: 11,000px and 100 MB. */
let bigPreview = 0;   // PREVIEW_BIG_SIDE from /api/status; 0 on a server without it
const VIEW_MAX = 12;
const VIEW_PAD = 24;
const viewer = { name: "", aspect: 1, zoom: 1, x: 0, y: 0, token: 0, drag: null, moved: false };

function viewerFitSize() {
  const stage = $("viewerStage");
  const w = Math.max(1, stage.clientWidth - 2 * VIEW_PAD);
  const h = Math.max(1, stage.clientHeight - 2 * VIEW_PAD);
  return w / h > viewer.aspect ? { w: h * viewer.aspect, h } : { w, h: w / viewer.aspect };
}

/* Centred along any side the picture does not fill, and otherwise kept from
   being pushed further than its own edge. */
function viewerClamp() {
  const stage = $("viewerStage");
  const fit = viewerFitSize();
  const w = fit.w * viewer.zoom, h = fit.h * viewer.zoom;
  const sw = stage.clientWidth, sh = stage.clientHeight;
  viewer.x = w + 2 * VIEW_PAD <= sw ? (sw - w) / 2
    : Math.min(VIEW_PAD, Math.max(sw - VIEW_PAD - w, viewer.x));
  viewer.y = h + 2 * VIEW_PAD <= sh ? (sh - h) / 2
    : Math.min(VIEW_PAD, Math.max(sh - VIEW_PAD - h, viewer.y));
  return { w, h, sw, sh };
}

function viewerDraw() {
  const { w, h, sw, sh } = viewerClamp();
  const img = $("viewerImg");
  img.style.width = w + "px";
  img.style.height = h + "px";
  img.style.transform = "translate(" + viewer.x + "px," + viewer.y + "px)";
  $("viewerPct").textContent = Math.round(viewer.zoom * 100) + "%";
  $("viewerOut").disabled = viewer.zoom <= 1.0001;
  $("viewerIn").disabled = viewer.zoom >= VIEW_MAX - 0.0001;
  const movable = w + 2 * VIEW_PAD > sw || h + 2 * VIEW_PAD > sh;
  $("viewerStage").classList.toggle("grab", movable && !viewer.drag);
}

/* To `zoom`, keeping the point (px, py) of the stage where it is. */
function viewerZoomTo(zoom, px, py) {
  const stage = $("viewerStage");
  if (px === undefined) { px = stage.clientWidth / 2; py = stage.clientHeight / 2; }
  const next = Math.min(VIEW_MAX, Math.max(1, zoom));
  const k = next / viewer.zoom;
  viewer.x = px - (px - viewer.x) * k;
  viewer.y = py - (py - viewer.y) * k;
  viewer.zoom = next;
  viewerDraw();
}

function viewerFit() {
  viewer.zoom = 1;
  viewerDraw();
}

function openViewer(name, cardImage) {
  const token = ++viewer.token;
  viewer.name = name;
  viewer.zoom = 1;
  viewer.drag = null;
  $("viewerName").textContent = name;
  $("viewerNote").textContent = "";

  /* A fresh element each time, so a sharper copy still arriving for the last
     picture cannot land in this one. */
  const img = document.createElement("img");
  img.id = "viewerImg";
  img.alt = "network overlay";
  img.draggable = false;
  $("viewerImg").replaceWith(img);

  const dialog = $("viewer");
  const shown = () => {
    if (token !== viewer.token) return;
    viewer.aspect = img.naturalWidth / img.naturalHeight || 1;
    viewerFit();
    fetchSharper(name, token);
  };
  img.addEventListener("load", shown, { once: true });
  img.addEventListener("error", () => {
    if (token === viewer.token) $("viewerNote").textContent = "the picture could not be loaded";
  }, { once: true });
  img.src = cardImage && cardImage.currentSrc
    ? cardImage.currentSrc
    : "/output/" + encodeURIComponent(name) + "?preview=1";
  if (!dialog.open) dialog.showModal();
  if (img.complete && img.naturalWidth) { img.removeEventListener("load", shown); shown(); }
}

async function fetchSharper(name, token) {
  if (!bigPreview) return;
  const note = $("viewerNote");
  note.textContent = "loading a sharper copy…";
  const big = new Image();
  big.alt = "network overlay";
  big.draggable = false;
  big.src = "/output/" + encodeURIComponent(name) + "?preview=big";
  try {
    await big.decode();
  } catch (err) {
    if (token === viewer.token) note.textContent = "";
    return;
  }
  if (token !== viewer.token || !$("viewer").open) return;
  const old = $("viewerImg");
  /* Only worth it if it really is larger: an overlay under 1600px comes back
     the same size either way. */
  if (big.naturalWidth > old.naturalWidth) {
    big.id = "viewerImg";
    big.style.cssText = old.style.cssText;
    old.replaceWith(big);
  }
  note.textContent = "";
}

(function bindViewer() {
  const dialog = $("viewer");
  const stage = $("viewerStage");

  $("viewerClose").addEventListener("click", () => dialog.close());
  $("viewerIn").addEventListener("click", () => viewerZoomTo(viewer.zoom * 1.5));
  $("viewerOut").addEventListener("click", () => viewerZoomTo(viewer.zoom / 1.5));
  $("viewerFit").addEventListener("click", viewerFit);

  dialog.addEventListener("close", () => {
    viewer.token++;          // a sharper copy still on its way is for nothing now
    viewer.drag = null;
    stage.classList.remove("grabbing");
  });

  /* Passive:false, or the wheel scrolls the page underneath instead. A pinch on
     a trackpad arrives as a wheel with ctrlKey and much smaller steps. */
  stage.addEventListener("wheel", (event) => {
    event.preventDefault();
    const rect = stage.getBoundingClientRect();
    const lines = event.deltaMode === 1 ? 16 : event.deltaMode === 2 ? stage.clientHeight : 1;
    const rate = event.ctrlKey ? 0.01 : 0.0015;
    const factor = Math.exp(-event.deltaY * lines * rate);
    viewerZoomTo(viewer.zoom * factor, event.clientX - rect.left, event.clientY - rect.top);
  }, { passive: false });
  /* Nor over the bar, where there is nothing to zoom but the page behind would
     still scroll. */
  dialog.addEventListener("wheel", (event) => event.preventDefault(), { passive: false });

  /* Pointer capture keeps the drag while the pointer is outside the window. */
  stage.addEventListener("pointerdown", (event) => {
    if (event.button !== 0) return;
    viewer.drag = { id: event.pointerId, sx: event.clientX, sy: event.clientY, x: viewer.x, y: viewer.y };
    viewer.moved = false;
    try { stage.setPointerCapture(event.pointerId); } catch (err) { /* pointer already gone */ }
    stage.classList.add("grabbing");
    stage.classList.remove("grab");
  });
  stage.addEventListener("pointermove", (event) => {
    const drag = viewer.drag;
    if (!drag || drag.id !== event.pointerId) return;
    const dx = event.clientX - drag.sx, dy = event.clientY - drag.sy;
    if (Math.abs(dx) + Math.abs(dy) > 4) viewer.moved = true;
    viewer.x = drag.x + dx;
    viewer.y = drag.y + dy;
    viewerDraw();
  });
  const endDrag = (event) => {
    if (!viewer.drag || viewer.drag.id !== event.pointerId) return;
    viewer.drag = null;
    stage.classList.remove("grabbing");
    viewerDraw();
  };
  stage.addEventListener("pointerup", endDrag);
  stage.addEventListener("pointercancel", endDrag);

  /* A click on the dark round the picture closes; a click on the picture, or
     the end of a drag anywhere, does not. With pointer capture the click is
     delivered to the stage whatever was under it, so which one it was is read
     from the point rather than from the event's target. */
  stage.addEventListener("click", (event) => {
    if (viewer.moved) { viewer.moved = false; return; }
    const r = $("viewerImg").getBoundingClientRect();
    const onPicture = event.clientX >= r.left && event.clientX <= r.right
      && event.clientY >= r.top && event.clientY <= r.bottom;
    if (!onPicture) dialog.close();
  });

  stage.addEventListener("dblclick", (event) => {
    const r = $("viewerImg").getBoundingClientRect();
    if (event.clientX < r.left || event.clientX > r.right
        || event.clientY < r.top || event.clientY > r.bottom) return;
    if (viewer.zoom > 1.01) { viewerFit(); return; }
    const rect = stage.getBoundingClientRect();
    viewerZoomTo(3, event.clientX - rect.left, event.clientY - rect.top);
  });

  dialog.addEventListener("keydown", (event) => {
    if (event.ctrlKey || event.metaKey || event.altKey) return;
    if (event.key === "+" || event.key === "=") viewerZoomTo(viewer.zoom * 1.5);
    else if (event.key === "-" || event.key === "_") viewerZoomTo(viewer.zoom / 1.5);
    else if (event.key === "0") viewerFit();
    else return;
    event.preventDefault();
  });

  window.addEventListener("resize", () => { if (dialog.open) viewerDraw(); });
})();

function renderChoices(snapshot) {
  const card = $("choiceCard");
  const box = $("choices");
  box.textContent = "";
  let rows = [];
  if (snapshot.mode === "awaiting_location") {
    $("choiceTitle").textContent = "Which place?";
    rows = snapshot.location_options.map((name, i) => ({ index: i + 1, label: (i + 1) + ". " + name }));
  } else if (snapshot.mode === "awaiting_road") {
    $("choiceTitle").textContent = "Which roads?";
    rows = snapshot.road_options.map((row, i) => ({ index: i + 1, label: row.key + " - " + row.summary }));
  }
  if (!rows.length) { card.hidden = true; fitBar(); return; }
  for (const row of rows) {
    const button = el("button", null, row.label);
    button.type = "button";
    button.addEventListener("click", () => choose(row.index, row.label));
    box.append(button);
  }
  card.hidden = false;
  fitBar();
  scrollDown();
}

/* ---- modes ---- */
/* Once a build has been asked for, the form has said what it had to say. It
   folds down to the one line describing it, and Edit brings it back. */
let selectionCollapsed = false;

function setSelectionCollapsed(collapsed) {
  selectionCollapsed = collapsed;
  applyLayout();
}

/* Which controls show follows from the mode: Generation has the area form and
   Build, Simulation its own form, card and Run. */
function applyLayout() {
  const sim = group === "simulation";
  $("modeGeneration").classList.toggle("on", !sim);
  $("modeSimulation").classList.toggle("on", sim);
  $("selectionPanel").hidden = sim || selectionCollapsed;
  $("editSelection").hidden = sim || !selectionCollapsed;
  $("build").hidden = sim;
  $("filler").hidden = sim;
  $("simulationPanel").hidden = !sim;
  $("simFiller").hidden = !sim;
  $("simRun").hidden = !sim;
  $("filesCard").hidden = sim;
  $("runCard").hidden = !sim;
  fitBar();
}

function setGroup(next) {
  group = next === "simulation" ? "simulation" : "generation";
  if (group === "simulation") loadSimulation();
  applyLayout();
}
/* Pressing Generation while already in it folds its form away, or opens it
   again: the form has said what it had to say and the room is wanted back. */
$("modeGeneration").addEventListener("click", () => {
  if (group === "generation") { setSelectionCollapsed(!selectionCollapsed); return; }
  setGroup("generation");
});
$("modeSimulation").addEventListener("click", () => setGroup("simulation"));
$("editSelection").addEventListener("click", () => setSelectionCollapsed(false));

/* Only the fields the chosen area kind actually uses. */
function syncAreaFields() {
  const chosen = $("areaMode").value;
  document.querySelectorAll("[data-area]").forEach((node) => {
    node.hidden = node.dataset.area !== chosen;
  });
  updateSelectionSummary();
  fitBar();
}
$("areaMode").addEventListener("change", syncAreaFields);

/* The form offers road classes, not the link roads that belong to them. Ticking
   motorway without motorway_link builds a motorway with no ramps on it, which is
   not a thing anyone means to ask for. */
let LINKED_HIGHWAYS = new Set();

function baseHighways(highways) {
  return (highways || []).filter((h) => !h.endsWith("_link"));
}

function withLinkRoads(bases) {
  const out = [];
  for (const base of bases) {
    out.push(base);
    if (LINKED_HIGHWAYS.has(base + "_link")) out.push(base + "_link");
  }
  return out;
}

function checkedHighways() {
  return Array.from(document.querySelectorAll("#highways input:checked")).map((i) => i.value);
}

function updateSelectionSummary() {
  const roads = checkedHighways();
  const withLinks = withLinkRoads(roads);
  $("roadHint").textContent = roads.length
    ? roads.length + " ticked, built as " + withLinks.length + " OSM classes: link roads come with them."
    : "Nothing ticked: SUMOtoRoadRunner asks which roads.";
  $("selectionSummary").textContent = describeSelection(selectionPayload());
}

function selectionPayload() {
  const areaMode = $("areaMode").value;
  const payload = {
    area_mode: areaMode,
    road_highways: withLinkRoads(checkedHighways()),
    /* Ticked ones by name, and a default that has been UNTICKED as "-name".
       Leaving a default out cannot mean "switch it off": an empty list means
       "the defaults" (generation/netconvert.py), so switching one off has to be
       said explicitly. */
    netconvert_options: Array.from(document.querySelectorAll("#convert input"))
      .filter((i) => i.checked || i.dataset.defaultOn)
      .map((i) => (i.checked ? i.value : "-" + i.value)),
  };
  if (areaMode === "place") {
    payload.place = $("place").value.trim();
    payload.region_hint = $("regionHint").value.trim();
  } else if (areaMode === "multi_place") {
    payload.places = $("places").value.split(",").map((s) => s.trim()).filter(Boolean);
  } else if (areaMode === "point_radius") {
    payload.center = $("center").value.trim();
    payload.radius = $("radius").value.trim();
  } else if (areaMode === "bbox") {
    payload.bbox = ["bboxW", "bboxS", "bboxE", "bboxN"].map((id) => $(id).value.trim());
  }
  return payload;
}

function describeSelection(payload) {
  const parts = [];
  if (payload.area_mode === "place") parts.push([payload.place, payload.region_hint].filter(Boolean).join(", ") || "no place yet");
  else if (payload.area_mode === "multi_place") parts.push((payload.places || []).join(" + ") || "no places yet");
  else if (payload.area_mode === "point_radius") parts.push((payload.radius || "?") + " around " + (payload.center || "?"));
  else parts.push("bbox " + (payload.bbox || []).filter(Boolean).join(" "));
  parts.push(payload.road_highways.length
    ? baseHighways(payload.road_highways).join("|") : "roads: ask me");
  parts.push(payload.netconvert_options.includes("roadrunner")
    ? "roadrunner" : "netconvert, fixed settings");
  return "selection: " + parts.join(" | ");
}

/* Nothing that would start a second turn stays live while one is running: the
   server refuses it anyway, and a control that looks pressable but does nothing
   reads as a broken page. */
function setBusy(state) {
  busy = state;
  $("build").disabled = state;
  $("build").textContent = state ? "Working" : "Build";
  $("simRun").disabled = state;
  $("simRun").textContent = state ? "Working" : "Run";
  $("modeGeneration").disabled = state;
  $("modeSimulation").disabled = state;
  document.querySelectorAll("#simulationPanel input, #simulationPanel select")
    .forEach((node) => { node.disabled = state; });
  document.querySelectorAll("#choices button").forEach((b) => { b.disabled = state; });
  document.querySelectorAll("#selectionPanel input, #selectionPanel select, #presets button")
    .forEach((node) => { node.disabled = state; });
}

async function stream(url, payload, echo) {
  if (busy) return;
  setBusy(true);
  $("choiceCard").hidden = true;
  addSaid(echo);
  endSteps();

  let response;
  try {
    response = await fetch(url, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
  } catch (err) {
    addError("The SUMOtoRoadRunner server is not reachable. " + err);
    setBusy(false);
    return;
  }
  if (!response.ok || !response.body) {
    let message = "HTTP " + response.status;
    try { message = (await response.json()).error || message; } catch (err) { /* keep status */ }
    addError(message);
    setBusy(false);
    return;
  }

  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  while (true) {
    const { value, done } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    let cut;
    while ((cut = buffer.indexOf("\n")) >= 0) {
      const line = buffer.slice(0, cut).trim();
      buffer = buffer.slice(cut + 1);
      if (!line) continue;
      let event;
      try { event = JSON.parse(line); } catch (err) { continue; }
      handle(event);
    }
  }
  endSteps();
  setBusy(false);
}

/* The answer to the question on screen: the number of the option picked. */
function choose(index, label) {
  return stream("/api/choose", { index: index }, label);
}

$("build").addEventListener("click", async () => {
  const payload = selectionPayload();
  setSelectionCollapsed(true);
  await stream("/api/selection", payload, describeSelection(payload));
});

function handle(event) {
  if (event.type === "progress") { addStep(event); return; }
  if (event.type === "block") { endSteps(); addBlock(event); return; }
  if (event.type === "notice") { addNotice(event.text); return; }
  if (event.type === "error") { endSteps(); addError(event.message); return; }
  if (event.type === "simulation") { renderSimulation(event); return; }
  if (event.type === "state") {
    renderChoices(event);
    renderFiles(event.files);
    $("modeText").textContent = event.area ? "area: " + event.area : "";
  }
}

/* ---- simulation ---- */
let simulationLoaded = false;

async function loadSimulation() {
  try {
    renderSimulation(await (await fetch("/api/simulation")).json());
  } catch (err) {
    $("simNetworkHint").textContent = "could not read the output folder";
  }
}

function networkLabel(row) {
  return row.prefix + (row.built ? "  (" + row.built + ")" : "")
    + (row.fits_roadrunner ? "" : "  - too large for RoadRunner");
}

function renderSimulation(snapshot) {
  const select = $("simNetwork");
  const keep = select.value;
  select.textContent = "";
  const rows = snapshot.networks || [];
  for (const row of rows) {
    const option = el("option", null, networkLabel(row));
    option.value = row.prefix;
    option.disabled = !row.fits_roadrunner;
    option.dataset.info = "network " + row.net_mb + " MB, .xodr " + row.xodr_mb + " MB; RoadRunner's map about "
      + row.map_mb_estimate + " MB of 26.2" + (row.fits_roadrunner ? "" : " - too large, build a smaller area");
    select.append(option);
  }
  const usable = rows.filter((row) => row.fits_roadrunner).map((row) => row.prefix);
  select.value = usable.includes(keep) ? keep : (usable[0] || "");
  if (!rows.length) $("simNetworkHint").textContent = "No network with an .xodr in output/ yet. Build one in Generation.";
  showNetworkInfo();
  /* The defaults go in once, as values, so what the form shows is what runs. */
  const d = snapshot.defaults || {};
  if (!simulationLoaded) {
    $("simRate").value = d.vehicles_per_hour ?? 600;
    $("simMinutes").value = d.minutes ?? 15;
    $("simSeed").value = d.seed ?? 42;
    $("simStart").value = d.video_start_min ?? 5;
    $("simSeconds").value = d.video_seconds ?? 120;
    simulationLoaded = true;
  }
  renderRun(snapshot.last_run);
  updateSimSummary();
}

function showNetworkInfo() {
  const option = $("simNetwork").selectedOptions[0];
  if (option) $("simNetworkHint").textContent = option.dataset.info || "";
}

function simulationPayload() {
  return {
    network: $("simNetwork").value,
    vehicles_per_hour: $("simRate").value.trim(),
    minutes: $("simMinutes").value.trim(),
    seed: $("simSeed").value.trim(),
    video_start_min: $("simStart").value.trim(),
    video_seconds: $("simSeconds").value.trim(),
  };
}

function describeSimulation(p) {
  const name = p.network ? p.network.replace(/_(motorway|trunk|primary|secondary|tertiar|all_roads).*$/, "") : "no network";
  return "simulation: " + name + " | " + (p.vehicles_per_hour || "?") + " veh/h for " + (p.minutes || "?")
    + " min, seed " + (p.seed || "?") + " | video from minute " + (p.video_start_min || "?") + ", "
    + (p.video_seconds || "?") + " s";
}

function updateSimSummary() {
  $("simSummary").textContent = describeSimulation(simulationPayload());
}

function renderRun(run) {
  const box = $("runFiles");
  box.textContent = "";
  if (!run) { box.append(el("p", "hint", "Nothing simulated yet.")); return; }
  box.append(el("p", "hint", run.network + (run.finished ? " - " + run.finished : "")));
  if (!run.ok) box.append(el("p", "hint warn", "This run stopped: " + (run.error || "see the transcript")));
  const main = el("ul", "files main");
  const rest = el("ul", "files");
  for (const file of run.files || []) {
    const item = el("li");
    if (file.main && file.label) item.append(el("span", "what", file.label));
    const link = el("a", null, file.name);
    link.href = file.url;
    link.target = "_blank";
    link.rel = "noopener";
    item.append(link, el("span", "size", "  " + (file.size / 1024 / 1024).toFixed(1) + " MB"));
    if (!file.main && file.label) item.title = file.label;
    (file.main ? main : rest).append(item);
  }
  if (main.children.length) box.append(main);
  box.append(el("p", "hint", "Folder: " + run.folder));
  if (rest.children.length) box.append(rest);
}

$("simNetwork").addEventListener("change", () => { showNetworkInfo(); updateSimSummary(); });
document.querySelectorAll("#simulationPanel input").forEach((input) => {
  input.addEventListener("input", updateSimSummary);
});
$("simRun").addEventListener("click", async () => {
  const payload = simulationPayload();
  if (!payload.network) { addError("Choose a network that fits in RoadRunner."); return; }
  await stream("/api/simulate", payload, describeSimulation(payload));
});

/* Enter in a field does not start a build: Build and Run are pressed. */
$("ask").addEventListener("submit", (e) => { e.preventDefault(); });

/* There is no console window to close, so the page is what keeps the server
   alive and what stops it. The ping says "someone still has this open"; Quit
   ends it outright. */
/* What was on disk when this page was loaded. Anything newer than this, and
   the page somebody is looking at is not the page that was written. */
let loadedAt = 0;

async function checkFreshness(first) {
  let news;
  try {
    news = await (await fetch("/api/freshness")).json();
  } catch (err) { return; }
  if (first) { loadedAt = news.page_written_at; return; }

  const pageStale = news.page_written_at > loadedAt + 0.001;
  const box = $("stale");
  if (!pageStale && !news.server_is_stale) { box.hidden = true; return; }
  const parts = [];
  if (pageStale) {
    parts.push("This page was written again after you opened it. "
      + "<b>Reload</b> to see the new one - a browser keeps the script it "
      + "loaded until you do.");
  }
  if (news.server_is_stale) {
    parts.push("The server is running code from before <code>"
      + news.newest_file + "</code> was last saved. "
      + "<b>Restart it</b> - Quit, then start it again - because it keeps the "
      + "Python it imported when it started.");
  }
  box.innerHTML = parts.join("<br>");
  box.hidden = false;
  fitBar();
}

let heartbeat = null;

async function ping() {
  try {
    await fetch("/api/ping", { method: "POST" });
  } catch (err) {
    showStopped("The SUMOtoRoadRunner server is no longer running.");
  }
}

/* Closing the window is the ordinary way people stop an app, and it used to
   leave the server running until the pings had been missing for 90 seconds -
   long enough that reopening inside that window reattached to the old session
   and showed the question that was on screen before.

   pagehide fires on close, and sendBeacon is the one request that still gets
   out while the page is going away. It also fires on reload, so the server
   waits a moment before acting: this page's replacement asks for /api/session
   on the way in, and that cancels it. */
window.addEventListener("pagehide", () => {
  try {
    navigator.sendBeacon("/api/leaving");
  } catch (err) {
    /* going away anyway */
  }
});

function showStopped(message) {
  if (heartbeat) { clearInterval(heartbeat); heartbeat = null; }
  const ask = document.querySelector("form.ask");
  if (ask) ask.remove();
  document.querySelector("main").innerHTML = "";
  const box = el("div", "stopped");
  box.append(el("h2", null, "SUMOtoRoadRunner has stopped"));
  box.append(el("p", null, message));
  box.append(el("p", null, "Run SUMOtoRoadRunner.bat again to start it."));
  document.querySelector("main").append(box);
  $("quit").disabled = true;
  document.body.style.paddingBottom = "0px";
}

$("quit").addEventListener("click", async () => {
  if (busy && !confirm("A build is running. Stop SUMOtoRoadRunner anyway?")) return;
  $("quit").disabled = true;
  try {
    await fetch("/api/quit", { method: "POST" });
  } catch (err) { /* it went away before it could answer */ }
  showStopped("You stopped it from this page.");
});

(async function start() {
  try {
    const status = await (await fetch("/api/status")).json();
    bigPreview = Number(status.big_preview) || 0;
    $("envDot").className = "dot " + (status.environment_ok ? "ok" : "bad");
    $("envText").textContent = status.environment_ok
      ? "SUMO ready"
      : "environment not ready - see temp/sumotoroadrunner_web.log";
  } catch (err) {
    $("envDot").className = "dot bad";
    $("envText").textContent = "server not reachable";
  }

  try {
    const catalog = await (await fetch("/api/options")).json();

    LINKED_HIGHWAYS = new Set((catalog.highways || []).filter((h) => h.endsWith("_link")));

    const boxes = $("highways");
    for (const highway of baseHighways(catalog.highways)) {
      const label = el("label");
      const input = document.createElement("input");
      input.type = "checkbox";
      input.value = highway;
      input.addEventListener("change", updateSelectionSummary);
      label.append(input, el("span", null, highway));
      if (LINKED_HIGHWAYS.has(highway + "_link")) {
        label.title = highway + " brings " + highway + "_link with it";
      }
      boxes.append(label);
    }

    const presets = $("presets");
    for (const road of catalog.roads || []) {
      const button = el("button", null, road.key);
      button.type = "button";
      button.title = road.summary;
      button.addEventListener("click", () => {
        const wanted = new Set(baseHighways(road.highways));
        document.querySelectorAll("#highways input").forEach((i) => { i.checked = wanted.has(i.value); });
        updateSelectionSummary();
      });
      presets.append(button);
    }
    const clear = el("button", null, "clear");
    clear.type = "button";
    clear.title = "untick everything and let SUMOtoRoadRunner ask";
    clear.addEventListener("click", () => {
      document.querySelectorAll("#highways input").forEach((i) => { i.checked = false; });
      updateSelectionSummary();
    });
    presets.append(clear);

    const convert = $("convert");
    for (const option of catalog.options || []) {
      const label = el("label");
      const input = document.createElement("input");
      input.type = "checkbox";
      input.value = option.key;
      /* A box starts at its default, and an unticked box is off: a form builds
         with what it shows. defaultOn remembers which ones are on by default,
         because leaving one of those out is not enough to switch it off
         (selectionPayload). */
      input.checked = Boolean(option.default_on);
      input.dataset.defaultOn = option.default_on ? "1" : "";
      input.addEventListener("change", updateSelectionSummary);
      label.append(input, el("span", null, option.key));
      label.title = "on:  " + option.on_description + "\noff: " + option.off_description;
      convert.append(label);
    }
    /* What netconvert converts the OSM with when roadrunner is unticked: fixed
       settings, not choices. */
    if (catalog.base) {
      $("convertHint").title = "netconvert's fixed settings, used when roadrunner is unticked:\n  "
        + catalog.base.replace(/ --/g, "\n  --");
    }
  } catch (err) {
    $("roadHint").textContent = "could not load the road and conversion lists";
  }

  document.querySelectorAll("#selectionPanel input").forEach((input) => {
    input.addEventListener("input", updateSelectionSummary);
  });

  syncAreaFields();
  applyLayout();
  heartbeat = setInterval(ping, 15000);
  checkFreshness(true);
  setInterval(() => checkFreshness(false), 5000);
  try { handle(await (await fetch("/api/session")).json()); } catch (err) { /* first run */ }
})();
