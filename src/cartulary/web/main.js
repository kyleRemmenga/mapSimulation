// Cartulary front end: no build step, no dependencies. All user-supplied text is inserted
// with textContent (never innerHTML).
import {
  DETECT_COLORS, EVENT_CATEGORIES, MAX_CORRECTIONS, TERRAIN_COLORS, applyStamp, borderMasks, vassalEdges, cellAt, correctionCount, debounce,
  decodeRle, describePlace, describeRelation, PLACE_LABELS, describeWarning, borderWord, formatYear, groupColor, hexToRgb, kindsFor, mix, readFavor, readTraits, FAVOR, simplifyPoints, slugify, TRAIT_GROUPS, undoStamp, placeMark, drawPlaceMark, SCAR_LABELS, scarMarks, drawScarMark, scarTint, scarTintAmount, describeScar, SIM_LABELS, HAND_ORDERS, DISASTERS, GIFTS, ONE_PEOPLE_ORDERS, placeLabel, clampSideWidth, tabAfterKey, zoomStep, clampZoom, timeAfterChange, nextPlayTime, nextVariant, usesVariant, freezeFraction, scaleBar, pinchZoom, savedZoom, scrollForZoom, panStep, ZOOM_MAX, SIDE_DEFAULT_REM, SIDE_MIN_REM, SIDE_MAX_REM, hexOf, paletteFor,
  paintDisc, roadLinkSet, borderWithRoad, brushRoad, mergeRoadEdits, isRoadCell, zonePreviewBody, zoneRequest, zoneSummary, describeZoneStrength, parseYear,
} from "./lib.js";
import { h, readFold, section, setChildren } from "./dom.js";
import { renderNotable, renderPeopleDetails } from "./details.js";

const $ = (selector, root = document) => root.querySelector(selector);

// ---- talking to the server ------------------------------------------------------------------------

class ApiError extends Error {
  constructor(status, message) { super(message); this.status = status; }
}

function messageFrom(body, fallback) {
  const detail = body && body.detail;
  if (typeof detail === "string") return detail;
  if (Array.isArray(detail)) return detail.map((d) => `${(d.loc || []).slice(1).join(".")}: ${d.msg}`).join("; ");
  return fallback;
}

function savedToken() {
  try { return sessionStorage.getItem("token"); } catch { return null; }
}

async function api(path, { method = "GET", json, form } = {}, retried = false) {
  const init = { method, headers: {} };
  const token = savedToken();
  if (token) init.headers.authorization = `Bearer ${token}`;
  if (json !== undefined) {
    init.headers["content-type"] = "application/json";
    init.body = JSON.stringify(json);
  } else if (form) {
    init.body = form;
  }
  const response = await fetch(`/api${path}`, init);
  if (response.status === 204) return null;
  let body = null;
  try { body = await response.json(); } catch { /* not JSON */ }
  if (response.status === 401 && !retried) {
    // the server wants an access token: ask once, remember it for this browser session only
    const entered = window.prompt("This server needs an access token:");
    if (entered) {
      try { sessionStorage.setItem("token", entered); } catch { /* storage unavailable */ }
      return api(path, { method, json, form }, true);
    }
  }
  if (!response.ok) throw new ApiError(response.status, messageFrom(body, response.statusText));
  return body;
}

// ---- state ---------------------------------------------------------------------------------------------

const S = {
  slug: null, summary: null, terrain: null, regions: null, labels: null, masks: null,
  world: null, time: 0, selected: null, mode: null, homelandFor: null,
  paint: new Map(), brush: "water", radius: 0,
  roads: { mask: null, links: new Set() }, // the saved roads (a 0/1 array over the map) and the region pairs they join
  roadPending: new Map(), roadErase: false, roadRadius: 1, // the road brush (S.mode === "road"): "x,y" -> true (lay) or false (clear)
  zone: { painted: new Set(), radius: 3, strength: 1, minCover: 0.5, regions: [], names: [], token: 0, time: null, until: "", label: "" }, // the dead-zone brush (S.mode === "zone"); `time` null follows the year shown
  stamp: "mountains", stampSize: 6, stamps: [], // stamps: undo records for stamps still in the pending paint
  settingsDraft: null, // unsaved Settings form values for the open project
  freeze: null, variants: [], variant: null, // a frozen year, the variant numbers tried from it, and the one on the map (null = the real history)
  compare: null, // the last "Alternate timelines" result (POST /compare), dropped on any change
  eras: [], // the history's named ages (GET /eras), loaded with the log
  log: { events: [], total: 0, people: "", categories: new Set(), pinnedOnly: false, from: "", to: "", region: null, touched: null },
  detailId: null, detail: null, // the people shown on the Details tab and its data at S.time
  notable: null, // the key figures and vassal ties for the Notable tab at S.time; null = not loaded
  relations: null, relationsPeople: "", // relations: rows for the Relations tab at S.time; null = not loaded
  story: null, // { region, events, total } (or { ..., failed: true }) for the selected region; null = not loaded
  generation: 0, // bumped whenever the project changes, so late responses about the old one are dropped
  logToken: 0, logMore: false,
  colorBy: "people", // what the map colours regions by: "people", "culture" or "faith"
  playing: null, // the running playback's token (an object compared by identity), or null scale: 1, hover: null, zoom: 1,
};

function remember(slug) { try { localStorage.setItem("slug", slug); } catch { /* storage unavailable */ } }
function remembered() { try { return localStorage.getItem("slug"); } catch { return null; } }

function toast(message, kind = "info") {
  const el = h("div", { className: `toast ${kind}`, role: kind === "error" ? "alert" : "status" }, message);
  const box = $("#toasts");
  box.append(el);
  while (box.children.length > 3) box.firstElementChild.remove(); // never bury the page in messages
  setTimeout(() => el.remove(), kind === "error" ? 9000 : 3500);
}

async function guard(fn) {
  try { return await fn(); } catch (error) { toast(error.message || String(error), "error"); return undefined; }
}

function ask(text, okLabel = "OK") {
  const dialog = $("#confirm-dialog");
  $("#confirm-text").textContent = text;
  const ok = $("#confirm-ok");
  ok.textContent = okLabel;
  ok.value = "ok";
  return new Promise((resolve) => {
    dialog.addEventListener("close", () => resolve(dialog.returnValue === "ok"), { once: true });
    dialog.returnValue = "";
    dialog.showModal();
  });
}

for (const dialog of document.querySelectorAll("dialog")) {
  dialog.addEventListener("click", (event) => {
    if (event.target instanceof HTMLElement && event.target.hasAttribute("data-close")) dialog.close("cancel");
  });
}

// ---- loading ---------------------------------------------------------------------------------------------

async function loadProjectList(select = null) {
  const projects = await api("/projects");
  const picker = $("#project-select");
  picker.replaceChildren(...projects.map((p) => h("option", { value: p.slug }, p.name)));
  $("#welcome").hidden = projects.length > 0;
  $("#workspace").hidden = projects.length === 0;
  for (const id of ["delete-project"]) $(`#${id}`).hidden = projects.length === 0;
  $("#simulate").hidden = true;
  $("#clear-history").hidden = true;
  $("#export-history").hidden = true;
  $("#print-history").hidden = true;
  if (!projects.length) { S.slug = null; return; }
  const wanted = select || remembered();
  const slug = projects.some((p) => p.slug === wanted) ? wanted : projects[0].slug;
  picker.value = slug;
  await loadProject(slug);
}

async function loadProject(slug) {
  stopPlaying();
  S.slug = slug;
  remember(slug);
  S.selected = null;
  S.hand = null;
  S.log.people = ""; // (the log's filters belong to the project they were set in)
  S.log.categories = new Set();
  S.log.pinnedOnly = false;
  S.log.from = "";
  S.log.to = "";
  S.log.region = null;
  S.log.touched = null;
  S.compare = null;
  clearFreeze();
  S.story = null;
  setZoom(1, null, { save: false }); // (fitted until the map is drawn; the project's own zoom comes back below)
  S.relations = null;
  S.notable = null;
  S.relationsPeople = "";
  S.detailId = null;
  S.detail = null;
  S.generation += 1;
  S.paint.clear();
  S.roadPending.clear();
  S.roads = { mask: null, links: new Set() };
  S.stamps = [];
  S.mode = null;
  S.homelandFor = null;
  resetZone();
  const [summary, terrain] = await Promise.all([api(`/projects/${slug}`), api(`/projects/${slug}/terrain`)]);
  S.summary = summary;
  S.terrain = terrain;
  S.time = summary.config.end_year;
  await loadRegions();
  configureTimeline();
  await loadWorld();
  await loadBackdrop(slug);
  renderAll();
  let zoom = 1;
  try { zoom = savedZoom(localStorage.getItem(`zoom:${slug}`)); } catch { /* storage unavailable */ }
  if (zoom !== 1 && slug === S.slug) setZoom(zoom, null, { save: false });
  await loadLog(true);
}

async function loadBackdrop(slug) {
  // fetched (not <img src=...>) so the access token header is sent when the server needs one
  const headers = {};
  const token = savedToken();
  if (token) headers.authorization = `Bearer ${token}`;
  const response = await fetch(`/api/projects/${encodeURIComponent(slug)}/map`, { headers });
  if (!response.ok) return;
  const image = $("#backdrop");
  const old = image.src;
  image.src = URL.createObjectURL(await response.blob());
  if (old.startsWith("blob:")) URL.revokeObjectURL(old);
}

async function loadRegions() {
  S.regions = await api(`/projects/${S.slug}/regions`);
  S.labels = decodeRle(S.regions.labels_rle, S.regions.width * S.regions.height);
  S.masks = borderMasks(S.labels, S.regions.width, S.regions.height);
  await loadRoads();
}

async function loadRoads() {
  const roads = await api(`/projects/${S.slug}/roads`);
  S.roads = {
    mask: roads.roads_rle.length ? decodeRle(roads.roads_rle, roads.width * roads.height) : null,
    links: roadLinkSet(roads.links),
  };
}

async function loadWorld() {
  const { generation, time } = { generation: S.generation, time: S.time };
  const { freeze, variant } = { freeze: S.freeze, variant: S.variant };
  const world = usesVariant(freeze, variant, time)
    ? await api(`/projects/${S.slug}/variant-state`, { method: "POST", json: { from_time: freeze, variant, time } })
    : await api(`/projects/${S.slug}/state?time=${time}`);
  if (generation !== S.generation || time !== S.time || freeze !== S.freeze || variant !== S.variant) return false; // superseded in flight: keep the newer world
  S.world = world;
  // (the open tab's own data follows the timeline; its failure must not break the world refresh)
  if (!$("#panel-relations").hidden) guard(loadRelations);
  if (!$("#panel-notable").hidden) guard(loadNotable);
  if (!$("#panel-details").hidden) guard(loadDetails);
  return true;
}

async function loadDetails() {
  const id = S.detailId;
  if (!id) return;
  const { generation, time } = { generation: S.generation, time: S.time };
  const body = await api(`/projects/${S.slug}/peoples/${encodeURIComponent(id)}/details?time=${time}`);
  if (generation !== S.generation || id !== S.detailId || time !== S.time) return; // superseded in flight
  S.detail = body;
  renderDetails();
}

async function loadNotable() {
  const { generation, time } = { generation: S.generation, time: S.time };
  const body = await api(`/projects/${S.slug}/notable?time=${time}`);
  if (generation !== S.generation || time !== S.time) return; // superseded in flight
  S.notable = body;
  renderNotablePanel();
}

function renderNotablePanel() {
  const panel = $("#panel-notable");
  if (!S.summary || panel.hidden || !S.notable) return;
  const names = peopleById();
  renderNotable(panel, S.notable, {
    nameOf: (id) => names.get(id)?.name ?? id, link: (id, name) => nameButton({ id, name }), foldPrefix: "notable",
  });
}

async function loadRelations() {
  const { generation, time, relationsPeople: people } = { generation: S.generation, time: S.time, relationsPeople: S.relationsPeople };
  const query = people ? `&people=${encodeURIComponent(people)}` : "";
  const body = await api(`/projects/${S.slug}/relations?time=${time}${query}`);
  // drop the answer if the project, the moment or the filter changed while it was in flight
  if (generation !== S.generation || time !== S.time || people !== S.relationsPeople) return;
  S.relations = body.relations;
  renderRelations();
}

function configureTimeline() {
  const { start_year: start, end_year: end } = S.summary.config;
  const slider = $("#time");
  slider.min = String(start);
  slider.max = String(end);
  slider.value = String(S.time);
  updateTimeLabel();
  showScale();
}

function updateTimeLabel() { $("#time-label").textContent = formatYear(S.time); }

/** After any change on the server: take the new summary, reload what depends on it. */
async function applyChange(summary, { regions = true, log = true } = {}) {
  const warnings = summary.edit_warnings || [];
  const oldEnd = S.summary?.config.end_year;
  S.summary = summary;
  S.compare = null; // (a comparison describes the history as it was)
  clearFreeze(); // (so does a preview of other futures)
  S.time = timeAfterChange(S.time, oldEnd, summary.config.start_year, summary.config.end_year);
  configureTimeline();
  S.story = null;
  S.generation += 1;
  if (regions) await loadRegions();
  await loadWorld();
  renderAll();
  if (log) await loadLog(true);
  for (const w of warnings) toast(`Warning: ${describeWarning(w)}`, "error");
}

async function mutate(path, options, message) {
  return guard(async () => {
    const summary = await api(`/projects/${S.slug}${path}`, options);
    await applyChange(summary);
    if (message) toast(message);
    return summary;
  });
}

// ---- the map -------------------------------------------------------------------------------------------------

// (peoples the history gives birth to, by splits, are listed after the DM's own)
const allPeoples = () => [...S.summary.peoples, ...(S.summary.derived_peoples ?? [])];
const peopleById = () => new Map(allPeoples().map((p) => [p.id, p]));

/** The colour a living people shows on the map: its own, or its culture's or faith's (grey when it has none). */
function peopleColor(id, people) {
  if (S.colorBy !== "people") {
    const group = S.world.peoples[id]?.[S.colorBy];
    return group ? groupColor(group.id) : "#888888";
  }
  const p = people.get(id);
  return p ? p.color : "#888888";
}

function ownerColor(regionId, people) {
  const owner = S.world && S.world.owners[regionId];
  if (owner === null || owner === undefined) return null;
  return hexToRgb(peopleColor(owner, people));
}

/** Whole device pixels per map cell for the map as displayed now (never below the layout scale; bitmap held to MAP_MAX_SIDE). */
function bitmapScale(width, height, layoutScale) {
  const shown = $("#map").clientWidth || S.layoutWidth || width * layoutScale;
  const wanted = Math.ceil((shown * (window.devicePixelRatio || 1)) / width);
  return Math.max(layoutScale, Math.min(wanted, Math.floor(MAP_MAX_SIDE / Math.max(width, height))));
}

const MAP_MAX_SIDE = 3072; // the longest side of the terrain bitmap, in device pixels

function drawMap() {
  const { width, height } = S.terrain;
  const canvas = $("#map");
  // The layout size stays what the old fixed drawing gave (fit and zoom are worked out from it); the bitmap itself
  // is drawn at whole device pixels per cell for the size now displayed, so it is sharp when zoomed or on a hi-dpi screen.
  const layoutScale = Math.max(1, Math.floor(900 / Math.max(width, height)));
  S.layoutWidth = width * layoutScale;
  S.layoutHeight = height * layoutScale;
  const scale = bitmapScale(width, height, layoutScale);
  S.scale = scale;
  canvas.width = width * scale;
  canvas.height = height * scale;
  const ctx = canvas.getContext("2d");
  const image = ctx.createImageData(canvas.width, canvas.height);
  const pixels = new Uint32Array(image.data.buffer);
  const people = peopleById();
  const showOwners = $("#show-owners").checked;
  const showBorders = $("#show-borders").checked;
  const showScars = $("#show-scars").checked;
  const showRoads = $("#show-roads").checked;
  const dim = Boolean(S.log.touched) && $("#dim-filtered").checked;
  const zoneRegions = new Set(S.mode === "zone" ? S.zone.regions : []);
  const palette = Object.fromEntries(
    Object.entries(S.terrain.legend).map(([ch, name]) => [ch, hexToRgb(TERRAIN_COLORS[name])]),
  );
  const regionTint = new Map();
  if (showOwners) {
    for (const r of S.regions.regions) {
      const color = ownerColor(r.id, people);
      if (color) regionTint.set(r.id, color);
    }
  }
  const pack = ([r, g, b]) => (255 << 24) | (b << 16) | (g << 8) | r;
  const cellColor = new Array(width * height);
  for (let y = 0; y < height; y++) {
    for (let x = 0; x < width; x++) {
      const i = y * width + x;
      const painted = S.paint.get(`${x},${y}`);
      let rgb = painted ? hexToRgb(TERRAIN_COLORS[painted]) : palette[S.terrain.rows[y][x]];
      const region = S.labels[i];
      if (region >= 0) {
        const tint = regionTint.get(region);
        if (tint) rgb = mix(rgb, tint, 0.58);
        const scar = showScars ? S.world?.scars?.[region] : null;
        const scarColor = scar ? scarTint(scar) : null;
        if (scarColor) rgb = mix(rgb, scarColor, scarTintAmount(scar)); // (a lake: the region reads as water, its borders unchanged)
        if (dim && !S.log.touched[region]) rgb = mix(rgb, [70, 70, 70], 0.65); // outside the log filter
        if (zoneRegions.has(region)) rgb = mix(rgb, [150, 40, 60], 0.45); // (regions the brush would turn into a dead zone)
        if (region === S.selected) rgb = mix(rgb, [255, 255, 255], 0.4);
      }
      if (S.mode === "zone" && S.zone.painted.has(i)) rgb = mix(rgb, [210, 30, 60], 0.55); // (the brush strokes themselves)
      if (showRoads && isRoadCell(S.roads.mask, S.roadPending, i, x, y)) rgb = mix(rgb, [150, 100, 50], 0.8); // (a road, unsaved ones too)
      cellColor[i] = rgb;
    }
  }
  // borders between a suzerain's land and its vassal's, drawn over the region borders in gold
  const ties = $("#show-vassal-ties").checked && S.world
    ? vassalEdges(S.labels, S.world.owners, S.world.vassals ?? [], width, height) : null;
  const tie = pack([232, 190, 70]);
  for (let y = 0; y < height; y++) {
    for (let x = 0; x < width; x++) {
      const i = y * width + x;
      const solid = pack(cellColor[i]);
      const edge = pack(mix(cellColor[i], [0, 0, 0], 0.55));
      for (let dy = 0; dy < scale; dy++) {
        const row = (y * scale + dy) * canvas.width + x * scale;
        for (let dx = 0; dx < scale; dx++) {
          let value = solid;
          if (showBorders && scale > 1) {
            if (dx === scale - 1 && S.masks.right[i]) value = edge;
            if (dy === scale - 1 && S.masks.below[i]) value = edge;
          }
          // (ties show with or without the region borders, as long as a cell has pixels to spare)
          if (ties && scale > 1 && ((dx === scale - 1 && ties.right[i]) || (dy === scale - 1 && ties.below[i]))) value = tie;
          pixels[row + dx] = value;
        }
      }
    }
  }
  ctx.putImageData(image, 0, 0);
  if (S.zoom <= 1) canvas.style.width = `${S.layoutWidth}px`; // (a bigger bitmap must not make the map bigger)
  drawOverlay();
  syncKeys();
  $("#backdrop").hidden = !$("#show-backdrop").checked;
  canvas.style.opacity = $("#show-backdrop").checked ? "0.55" : "1";
  sharpenSoon(); // (the first draw happens before the map has its displayed size)
}

/**
 * Draws place markers and names on the overlay canvas, which is sized to the map's displayed size times
 * the device pixel ratio (not the low-resolution map canvas), so they stay crisp at any zoom.
 */
function drawOverlay() {
  const overlay = $("#overlay");
  const canvas = $("#map");
  const ctx = overlay.getContext("2d");
  const wide = canvas.clientWidth;
  const high = canvas.clientHeight;
  const draw = Boolean(S.terrain && S.regions && ($("#show-places").checked || $("#show-scars").checked) && wide && high);
  // (browsers cap a canvas's size, so the bitmap is held to OVERLAY_MAX_SIDE px however far the map is zoomed)
  const ratio = draw ? Math.min(window.devicePixelRatio || 1, OVERLAY_MAX_SIDE / Math.max(wide, high)) : 1;
  overlay.style.left = `${canvas.offsetLeft}px`;
  overlay.style.top = `${canvas.offsetTop}px`;
  overlay.style.width = `${wide}px`;
  overlay.style.height = `${high}px`;
  overlay.width = draw ? Math.max(1, Math.round(wide * ratio)) : 1; // (resizing also clears it)
  overlay.height = draw ? Math.max(1, Math.round(high * ratio)) : 1;
  if (!draw) return;
  ctx.setTransform(ratio, 0, 0, ratio, 0, 0);
  if ($("#show-places").checked) drawPlaces(ctx, wide / S.terrain.width);
  if ($("#show-scars").checked) drawScars(ctx, wide / S.terrain.width);
}

/** One symbol per scarred region (a lake, rich ore), at its centre; the same drawing as the key below the map. */
function drawScars(ctx, perCell) {
  for (const { region: id, kind } of scarMarks(S.world?.scars)) {
    const region = S.regions.regions[id];
    if (region) drawScarMark(ctx, kind, region.centroid[0] * perCell, region.centroid[1] * perCell, 5);
  }
}

const OVERLAY_MAX_SIDE = 4096; // the longest side of the overlay's bitmap, in device pixels

const NAME_ZOOM = 1.5; // place names appear on the map from this zoom

/** One small mark per region with places: the most important place there, hollow if a ruin. `perCell` is CSS px per map cell. */
function drawPlaces(ctx, perCell) {
  const places = S.world?.places ?? {};
  // marks and names are drawn at a steady on-screen size; names only once the map is zoomed enough to hold them
  const fontPx = 12;
  const showNames = $("#show-place-names").checked && S.zoom >= NAME_ZOOM;
  for (const [id, list] of Object.entries(places)) {
    const mark = placeMark(list);
    const region = S.regions.regions[Number(id)];
    if (!mark || !region) continue;
    const x = region.centroid[0] * perCell;
    const y = region.centroid[1] * perCell;
    const r = 4;
    drawPlaceMark(ctx, mark.kind, mark.ruin, x, y, r);
    if (showNames) {
      ctx.save();
      ctx.font = `${fontPx}px sans-serif`;
      ctx.textAlign = "center";
      ctx.textBaseline = "top";
      ctx.lineWidth = fontPx / 4;
      ctx.lineJoin = "round";
      ctx.strokeStyle = "rgba(255,255,255,0.9)";
      ctx.fillStyle = mark.ruin ? "#555" : "#111";
      const name = placeLabel(list);
      ctx.strokeText(name, x, y + r * 1.6);
      ctx.fillText(name, x, y + r * 1.6);
      ctx.restore();
    }
  }
}

/** The key to the place markers, drawn with the same code as the markers themselves. */
function renderPlaceKey() {
  const key = $("#place-key");
  const swatch = (kind, ruin) => {
    const canvas = h("canvas", { className: "key-mark", width: 26, height: 26, "aria-hidden": "true" });
    drawPlaceMark(canvas.getContext("2d"), kind, ruin, 13, 13, 6);
    return canvas;
  };
  key.replaceChildren(
    ...Object.entries(PLACE_LABELS).map(([kind, label]) =>
      h("span", { className: "legend-item" }, swatch(kind, false), label)),
    h("span", { className: "legend-item" }, swatch("city", true), "Ruin (hollow, grey)"),
  );
  const scarSwatch = (kind) => {
    const canvas = h("canvas", { className: "key-mark", width: 26, height: 26, "aria-hidden": "true" });
    drawScarMark(canvas.getContext("2d"), kind, 13, 13, 6);
    return canvas;
  };
  $("#scar-key").replaceChildren(
    ...["lake", "rich", "dead"].map((kind) => h("span", { className: "legend-item" }, scarSwatch(kind), SCAR_LABELS[kind])),
  );
  syncKeys();
}

// The key shows the places and/or the scars that are drawn on the map; the fold is hidden when neither is.
function syncKeys() {
  const places = $("#show-places").checked;
  const scars = $("#show-scars").checked;
  $("#place-key").hidden = !places;
  $("#scar-key").hidden = !scars;
  $("#place-key-wrap").hidden = !places && !scars;
}

function regionAtCell(cell) {
  if (!cell) return null;
  const id = S.labels[cell.y * S.regions.width + cell.x];
  return id >= 0 ? S.regions.regions[id] : null;
}

// "" unless the region is still in ruins at the time shown
function ruinNote(regionId) {
  const until = S.world && S.world.ruined && S.world.ruined[regionId];
  return until == null ? "" : ` · in ruins until ${formatYear(until)}`;
}

// "" unless a scar (a lake, rich ore) stands on the region at the time shown
function scarNote(regionId) {
  const scar = S.world?.scars?.[regionId];
  return scar ? ` · ${describeScar(scar).title.toLowerCase()}` : "";
}

function describeRegion(region) {
  if (!region) return "Water";
  const owner = S.world.owners[region.id];
  const p = owner ? peopleById().get(owner) : null;
  const here = (S.world.places?.[region.id] ?? []).filter((x) => x.fell == null).map((x) => x.name);
  const places = here.length ? ` · ${here.join(", ")}` : "";
  return `${region.name} · ${region.dominant_terrain} · ${p ? p.name : "unclaimed"}${ruinNote(region.id)}${scarNote(region.id)}${places}`;
}

// ---- zooming and panning the map ----------------------------------------------------------------------------------

/**
 * The width the map has when it fits its frame: its drawn width, or the frame's if that is smaller.
 * (Worked out from sizes, not measured: scrollbars on a zoomed frame would change a measurement.)
 */
function fitWidth() {
  return Math.min(S.layoutWidth ?? $("#map").width, $(".canvas-wrap").getBoundingClientRect().width);
}

/** The height of the frame when the map fits it (so a zoomed frame keeps that size). */
function fitHeight() {
  const canvas = $("#map");
  return canvas.height ? (fitWidth() * canvas.height) / canvas.width : 0; // (the bitmap's aspect equals the layout's)
}

/** Re-applies the zoom after the frame changed size (a window or panel resize). */
function refreshZoom() {
  if (S.zoom <= 1) { if (S.terrain) drawOverlay(); return; }
  const wrap = $(".canvas-wrap");
  $("#map").style.width = `${fitWidth() * S.zoom}px`;
  wrap.style.height = `${fitHeight()}px`;
  if (S.terrain) drawOverlay();
  sharpenSoon();
}

let sharpenTimer = null;

/** Redraws the terrain when the map's displayed size now wants a different bitmap resolution (debounced: zooming is bursty). */
function sharpenSoon() {
  clearTimeout(sharpenTimer);
  sharpenTimer = setTimeout(() => {
    if (!S.terrain || !S.regions) return;
    const { width, height } = S.terrain;
    const layoutScale = Math.max(1, Math.floor(900 / Math.max(width, height)));
    if (bitmapScale(width, height, layoutScale) !== S.scale) drawMap();
  }, 150);
}

function showZoom() {
  $("#zoom-label").textContent = `${Math.round(S.zoom * 100)}%`;
  $("#zoom-out").disabled = S.zoom <= 1;
  $("#zoom-fit").disabled = S.zoom <= 1;
  $("#zoom-in").disabled = S.zoom >= ZOOM_MAX;
  $("#map").classList.toggle("pannable", S.zoom > 1);
  showScale();
}

/** The scale bar beside the zoom controls: a bar of a round distance at the size the map is shown now. */
function showScale() {
  const box = $("#scale");
  const kmPerCell = S.summary?.config.km_per_cell ?? 0;
  const width = S.terrain?.width ?? 0;
  const shown = width ? $("#map").getBoundingClientRect().width / width : 0;
  const bar = scaleBar(kmPerCell, shown);
  box.hidden = !bar;
  if (!bar) return;
  box.querySelector(".scale-bar").style.width = `${Math.round(bar.px)}px`;
  box.querySelector(".scale-label").textContent = bar.label;
  box.title = `One cell is ${kmPerCell} km across`;
}

/**
 * Zooms the map to `zoom` (a multiple of its fitted size). The point under (`clientX`, `clientY`)
 * stays put, or the middle of the frame when none is given. The canvas keeps its drawing and only
 * changes its displayed size inside the scrolling frame, so pointer-to-cell mapping stays exact.
 */
function setZoom(zoom, at = null, { save = true } = {}) {
  const wrap = $(".canvas-wrap");
  const canvas = $("#map");
  const next = clampZoom(zoom);
  if (next === S.zoom) return;
  const frame = wrap.getBoundingClientRect();
  const pointerX = at ? at.clientX - frame.left : wrap.clientWidth / 2;
  const pointerY = at ? at.clientY - frame.top : wrap.clientHeight / 2;
  const fit = next === 1 ? 0 : fitWidth();
  const oldZoom = S.zoom;
  // the frame keeps the height it had when fitted, so zooming scrolls it instead of growing it
  wrap.style.height = next === 1 ? "" : `${fitHeight()}px`;
  S.zoom = next;
  canvas.style.width = next === 1 ? `${S.layoutWidth}px` : `${fit * next}px`;
  canvas.style.maxWidth = next === 1 ? "" : "none";
  wrap.classList.toggle("zoomed", next > 1);
  const to = scrollForZoom({ scrollLeft: wrap.scrollLeft, scrollTop: wrap.scrollTop, pointerX, pointerY, oldZoom, newZoom: next });
  wrap.scrollLeft = to.left;
  wrap.scrollTop = to.top;
  showZoom();
  if (S.terrain) drawOverlay(); // (marks and names keep their screen size and stay crisp)
  sharpenSoon();
  if (save && S.slug) {
    try { localStorage.setItem(`zoom:${S.slug}`, String(next)); } catch { /* storage unavailable */ }
  }
}

/**
 * Touch: two fingers zoom (pinch) and pan (both moving together). The pinch ends the instant a
 * finger lifts, and none of its events reach the click, paint or stamp handlers.
 */
function setupPinch(canvas, wrap) {
  const touches = new Map(); // pointerId -> { x, y } for fingers currently down
  let pinch = null; // { distance, zoom, mid } as the second finger landed / last moved
  const geometry = () => {
    const [a, b] = [...touches.values()];
    return { distance: Math.hypot(a.x - b.x, a.y - b.y), mid: { clientX: (a.x + b.x) / 2, clientY: (a.y + b.y) / 2 } };
  };
  let gesture = false; // from the second finger landing until every finger is up
  let cancelling = false; // our own pointercancel, sent to end what the first finger began
  canvas.addEventListener("pointerdown", (event) => {
    if (event.pointerType !== "touch") return;
    const first = [...touches.keys()][0];
    touches.set(event.pointerId, { x: event.clientX, y: event.clientY });
    if (touches.size >= 2) {
      event.stopImmediatePropagation();
      if (touches.size === 2) {
        const { distance, mid } = geometry();
        pinch = { distance, zoom: S.zoom, mid };
      }
      if (!gesture) { // a paint or stamp stroke the first finger began ends here
        gesture = true;
        cancelling = true;
        canvas.dispatchEvent(new PointerEvent("pointercancel", { pointerId: first, pointerType: "touch", bubbles: true }));
        cancelling = false;
      }
    }
  }, true);
  canvas.addEventListener("pointermove", (event) => {
    if (event.pointerType !== "touch" || !touches.has(event.pointerId)) return;
    touches.set(event.pointerId, { x: event.clientX, y: event.clientY });
    if (!gesture) return;
    event.stopImmediatePropagation();
    if (!pinch || touches.size !== 2) return;
    const { distance, mid } = geometry();
    setZoom(pinchZoom(pinch.zoom, pinch.distance, distance), mid);
    wrap.scrollLeft -= mid.clientX - pinch.mid.clientX;
    wrap.scrollTop -= mid.clientY - pinch.mid.clientY;
    pinch.mid = mid;
  }, true);
  const lift = (event) => {
    if (event.pointerType !== "touch" || cancelling) return;
    if (gesture) event.stopImmediatePropagation(); // (no finger of a pinch is a tap, however it lifts)
    touches.delete(event.pointerId);
    if (touches.size < 2) pinch = null;
    if (touches.size === 0) gesture = false;
  };
  canvas.addEventListener("pointerup", lift, true);
  canvas.addEventListener("pointercancel", lift, true);
}

function setupZoom() {
  const wrap = $(".canvas-wrap");
  const canvas = $("#map");
  $("#zoom-in").addEventListener("click", () => setZoom(zoomStep(S.zoom, 1)));
  $("#zoom-out").addEventListener("click", () => setZoom(zoomStep(S.zoom, -1)));
  $("#zoom-fit").addEventListener("click", () => setZoom(1));
  // the wheel over the map zooms around the pointer; at a limit it is left to scroll the page
  let wheel = 0; // scroll distance gathered towards the next zoom step (a trackpad sends many small ones)
  canvas.addEventListener("wheel", (event) => {
    if (event.shiftKey || event.ctrlKey || Math.abs(event.deltaY) <= Math.abs(event.deltaX)) return; // (sideways scrolls are left alone)
    const next = zoomStep(S.zoom, event.deltaY < 0 ? 1 : -1);
    if (next === S.zoom) { wheel = 0; return; } // at a limit: left to scroll the page
    event.preventDefault();
    wheel += event.deltaY * (event.deltaMode === 1 ? 16 : 1); // (lines to pixels)
    if (Math.abs(wheel) < 50) return;
    const direction = wheel < 0 ? 1 : -1;
    wheel = 0;
    setZoom(zoomStep(S.zoom, direction), event);
  }, { passive: false });
  canvas.addEventListener("keydown", (event) => {
    if (event.altKey || event.ctrlKey || event.metaKey) return;
    if (event.key === "+" || event.key === "=") setZoom(zoomStep(S.zoom, 1));
    else if (event.key === "-" || event.key === "_") setZoom(zoomStep(S.zoom, -1));
    else if (event.key === "0" || event.key === "Home") setZoom(1);
    else {
      const pan = S.zoom > 1 ? panStep(event.key, wrap.clientWidth, wrap.clientHeight) : null;
      if (!pan) return;
      wrap.scrollBy(pan.dx, pan.dy);
    }
    event.preventDefault();
  });
  // pan by dragging with the middle button, or with Space held (painting and stamping keep the left button)
  let spaceDown = false;
  canvas.addEventListener("keydown", (event) => { if (event.key === " ") { spaceDown = true; event.preventDefault(); } });
  canvas.addEventListener("keyup", (event) => { if (event.key === " ") spaceDown = false; });
  canvas.addEventListener("blur", () => { spaceDown = false; });
  let drag = null;
  canvas.addEventListener("pointerdown", (event) => {
    if (S.zoom <= 1 || !(event.button === 1 || (event.button === 0 && spaceDown))) return;
    event.preventDefault();
    event.stopImmediatePropagation(); // (not a click, a paint or a stamp)
    canvas.setPointerCapture(event.pointerId);
    canvas.classList.add("panning");
    drag = { x: event.clientX, y: event.clientY, left: wrap.scrollLeft, top: wrap.scrollTop };
  }, true);
  canvas.addEventListener("pointermove", (event) => {
    if (!drag) return;
    event.stopImmediatePropagation();
    wrap.scrollLeft = drag.left - (event.clientX - drag.x);
    wrap.scrollTop = drag.top - (event.clientY - drag.y);
  }, true);
  const end = (event) => {
    if (!drag) return;
    event.stopImmediatePropagation();
    drag = null;
    canvas.classList.remove("panning");
  };
  canvas.addEventListener("pointerup", end, true);
  canvas.addEventListener("pointercancel", end, true);
  canvas.addEventListener("mousedown", (event) => { if (event.button === 1) event.preventDefault(); }); // (no autoscroll)
  setupPinch(canvas, wrap);
  showZoom();
}

function setupMapEvents() {
  const canvas = $("#map");
  const pointerCell = (event) =>
    cellAt(event.clientX, event.clientY, canvas.getBoundingClientRect(), S.terrain.width, S.terrain.height);
  let painting = false;
  let zoning = false; // dragging the dead-zone brush
  let roading = false; // dragging the road brush
  let dragPath = null; // cells visited while dragging a stamp

  const paintAt = (cell) => {
    if (!cell) return;
    for (let dy = -S.radius; dy <= S.radius; dy++) {
      for (let dx = -S.radius; dx <= S.radius; dx++) {
        const x = cell.x + dx;
        const y = cell.y + dy;
        if (x < 0 || y < 0 || x >= S.terrain.width || y >= S.terrain.height) continue;
        S.paint.set(`${x},${y}`, S.brush);
      }
    }
    S.stamps = []; // hand-painted cells may overlap earlier stamps, so those can no longer be undone cleanly
    drawMap();
    renderSettings();
  };

  const roadAt = (cell) => {
    if (!cell || brushRoad(S.roadPending, cell.x, cell.y, S.roadRadius, S.roadErase, S.terrain.width, S.terrain.height) === 0) return;
    drawMap();
    renderRoadStatus();
  };

  canvas.addEventListener("pointerdown", (event) => {
    if (!S.terrain) return;
    const cell = pointerCell(event);
    if (S.mode === "road") {
      roading = true;
      canvas.setPointerCapture(event.pointerId);
      roadAt(cell);
      return;
    }
    if (S.mode === "paint") {
      painting = true;
      canvas.setPointerCapture(event.pointerId);
      paintAt(cell);
      return;
    }
    if (S.mode === "zone") {
      zoning = true;
      canvas.setPointerCapture(event.pointerId);
      zonePaintAt(cell);
      return;
    }
    if (S.mode === "stamp") {
      if (!cell) return;
      dragPath = [cell];
      canvas.setPointerCapture(event.pointerId);
      return;
    }
    const region = regionAtCell(cell);
    if (S.mode === "homeland" && S.homelandFor) {
      if (!region) { toast("Choose a land region.", "error"); return; }
      const who = S.homelandFor;
      S.mode = null;
      S.homelandFor = null;
      renderHint();
      mutate(`/peoples/${who}/homeland`, { method: "PUT", json: { region: region.id } }, "Homeland set.");
      return;
    }
    S.selected = region ? region.id : null;
    drawMap();
    renderRegion();
    renderLogPanel(); // (its "Selected region only" chip follows the selection)
    if (region) selectTab("region");
  });
  canvas.addEventListener("pointermove", (event) => {
    if (!S.terrain) return;
    const cell = pointerCell(event);
    if (painting) paintAt(cell);
    if (zoning) zonePaintAt(cell);
    if (roading) roadAt(cell);
    if (dragPath && cell) {
      const last = dragPath[dragPath.length - 1];
      if (last.x !== cell.x || last.y !== cell.y) dragPath.push(cell);
    }
    const info = cell ? describeRegion(regionAtCell(cell)) : "";
    $("#hover-info").textContent = info;
    $("#hover-info").title = info; // (the line is cut to one row; the tooltip has all of it)
  });
  const stop = () => { painting = false; zoning = false; roading = false; dragPath = null; };
  canvas.addEventListener("pointerup", () => {
    const path = dragPath;
    const brushed = zoning;
    stop();
    if (path) placeStamp(path);
    if (brushed) previewZone();
  });
  canvas.addEventListener("pointercancel", stop);
  canvas.addEventListener("pointerleave", () => { $("#hover-info").textContent = ""; });
  for (const id of ["show-owners", "show-borders", "show-places", "show-scars", "show-place-names", "show-vassal-ties", "show-roads", "dim-filtered", "show-backdrop"]) $(`#${id}`).addEventListener("change", drawMap);
}

// ---- timeline -------------------------------------------------------------------------------------------------

const scrub = debounce(async () => {
  await guard(async () => { await loadWorld(); drawMap(); renderLegend(); renderPeoples(); renderRegion(); renderVariants(); syncZoneTime(); });
}, 50);

// Playback is one frame at a time: wait for the map to be drawn, then pause, then step. A timer would
// start a frame before the last one finished, so a pause could be followed by frames still in flight
// and the year shown would not be the year drawn. `S.playing` holds the run's token; a stale run stops.
function stopPlaying() {
  S.playing = null;
  $("#play").textContent = "▶";
  $("#play").setAttribute("aria-label", "Play");
}

const PLAY_FRAME_MS = 140;

async function playFrom(token, step) {
  try {
    while (S.playing === token) {
      await new Promise((resolve) => setTimeout(resolve, PLAY_FRAME_MS));
      if (S.playing !== token) return; // paused while waiting: leave the year where it is
      const end = S.summary.config.end_year; // (read each frame: the history may have changed length)
      S.time = nextPlayTime(S.time, step, end);
      $("#time").value = String(S.time);
      updateTimeLabel();
      const drawn = await guard(async () => {
        if (!(await loadWorld())) return false;
        drawMap(); renderLegend(); renderPeoples(); renderVariants();
        return true;
      });
      if (!drawn || S.time >= end) return; // a failed frame ends playback rather than toasting every 140 ms
    }
  } finally {
    if (S.playing === token) stopPlaying();
  }
}

// ---- freezing a year and trying other futures from it ----------------------------------------------------------

function clearFreeze() {
  S.freeze = null;
  S.variants = [];
  S.variant = null;
}

/** Show the variant strip and the freeze mark for the current freeze (hidden when nothing is frozen). */
function renderVariants() {
  const strip = $("#variants");
  const tick = $("#freeze-tick");
  const button = $("#freeze");
  const frozen = S.freeze !== null;
  const fraction = frozen ? freezeFraction(S.freeze, S.summary.config.start_year, S.summary.config.end_year) : null;
  tick.hidden = fraction === null;
  if (fraction !== null) tick.style.left = `calc(${fraction * 100}% + ${(0.5 - fraction) * 16}px)`;
  button.textContent = frozen ? "Unfreeze" : "Freeze here";
  strip.hidden = !frozen;
  if (!frozen) return;
  const choice = (label, value) => {
    const b = h("button", { type: "button" }, label);
    b.setAttribute("aria-pressed", String(S.variant === value));
    b.addEventListener("click", () => chooseVariant(value));
    return b;
  };
  const onVariant = usesVariant(S.freeze, S.variant, S.time);
  const stats = onVariant && S.world?.stats ? S.world.stats : null;
  const note = S.variant === null
    ? `Frozen at ${formatYear(S.freeze)}. Add a variant to try another future from here.`
    : onVariant
      ? `Preview: variant ${S.variant} from ${formatYear(S.freeze)}${stats ? `, ${stats.alive} peoples alive, ${stats.counts.wars} wars so far` : ""}. The log and other tabs still show the real history.`
      : `Variant ${S.variant} matches the real history up to ${formatYear(S.freeze)}; move the slider past it to see the difference.`;
  const keep = h("button", { type: "button" }, "Keep this variant");
  keep.hidden = S.variant === null;
  keep.addEventListener("click", keepVariant);
  setChildren(strip,
    choice("Original", null),
    ...S.variants.map((v) => choice(`V${v}`, v)),
    (() => { const add = h("button", { type: "button" }, "+ New variant"); add.addEventListener("click", () => chooseVariant(nextVariant(S.variants))); return add; })(),
    keep,
    h("span", { className: "muted variant-note" }, note),
  );
}

async function chooseVariant(variant) {
  if (variant !== null && !S.variants.includes(variant)) S.variants.push(variant);
  S.variant = variant;
  await guard(async () => {
    S.generation += 1;
    try {
      await loadWorld();
      drawMap(); renderLegend(); renderPeoples(); renderRegion();
    } finally {
      renderVariants();
    }
  });
}

async function keepVariant() {
  if (S.variant === null) return;
  const { freeze, variant } = S;
  if (!window.confirm(`Keep variant ${variant} as the real history from ${formatYear(freeze)}? The current future is replaced.`)) return;
  await mutate("/reroll", { method: "POST", json: { from_time: freeze, variant } }, `Kept variant ${variant}`);
}

function setupTimeline() {
  $("#freeze").addEventListener("click", () => {
    stopPlaying();
    if (S.freeze !== null) {
      clearFreeze();
      renderVariants();
      chooseVariant(null);
    } else {
      S.freeze = S.time;
      renderVariants();
    }
  });
  $("#time").addEventListener("input", (event) => {
    stopPlaying(); // dragging the slider takes over from playback
    S.time = Number(event.target.value);
    updateTimeLabel();
    scrub();
  });
  $("#play").addEventListener("click", () => {
    if (S.playing) { stopPlaying(); return; }
    const { start_year: start, end_year: end } = S.summary.config;
    if (S.time >= end) S.time = start;
    const step = Math.max(1, Math.round((end - start) / 200));
    $("#play").textContent = "❚❚";
    $("#play").setAttribute("aria-label", "Pause");
    S.playing = {};
    playFrom(S.playing, step);
  });
}

// ---- tabs ------------------------------------------------------------------------------------------------------

function selectTab(name, { focus = false } = {}) {
  for (const tab of document.querySelectorAll('[role="tab"]')) {
    const active = tab.id === `tab-${name}`;
    tab.setAttribute("aria-selected", String(active));
    tab.tabIndex = active ? 0 : -1; // (only the selected tab is a tab stop; arrows move between tabs)
    if (active && focus) tab.focus();
    $(`#${tab.getAttribute("aria-controls")}`).hidden = !active;
  }
  if (name === "relations" && S.summary) guard(loadRelations);
  if (name === "notable" && S.summary) { renderNotablePanel(); guard(loadNotable); } // (show what we have while it reloads)
  if (name === "details" && S.summary) guard(loadDetails);
}

function setupTabs() {
  const tabs = [...document.querySelectorAll('[role="tab"]')];
  tabs.forEach((tab, index) => {
    tab.addEventListener("click", () => selectTab(tab.id.replace("tab-", "")));
    tab.addEventListener("keydown", (event) => {
      const target = tabAfterKey(event.key, index, tabs.length);
      if (target === null) return;
      event.preventDefault();
      selectTab(tabs[target].id.replace("tab-", ""), { focus: true });
    });
  });
}

// ---- the layout: a resizable side panel under a sticky header -----------------------------------------------------

const remPx = () => parseFloat(getComputedStyle(document.documentElement).fontSize) || 16;

function readSideWidth() {
  try {
    const stored = localStorage.getItem("sideWidth");
    return stored === null ? null : clampSideWidth(Number(stored));
  } catch { return null; /* storage unavailable */ }
}

let chosenWidth = null; // the side width the user last chose (or had saved), in rem; null = the default

function setSideWidth(rem, { remember = true } = {}) {
  const shown = $("main").clientWidth; // (0 while the workspace is hidden: then there is no limit to apply)
  const width = clampSideWidth(rem, shown ? shown / remPx() - 12 : SIDE_MAX_REM); // leave the map 12rem
  document.documentElement.style.setProperty("--side-w", `${width}rem`);
  const bar = $("#side-resizer");
  if (remember) chosenWidth = width;
  bar.setAttribute("aria-valuenow", String(Math.round(width)));
  bar.setAttribute("aria-valuetext", `${Math.round(width)} rem wide`);
  refreshZoom(); // (the map's frame changes width with the panel)
  if (remember) { try { localStorage.setItem("sideWidth", String(width)); } catch { /* storage unavailable */ } }
  return width;
}

function setupLayout() {
  const topbar = $(".topbar");
  const syncTopbar = () => document.documentElement.style.setProperty("--topbar-h", `${topbar.offsetHeight}px`);
  syncTopbar();
  if (typeof ResizeObserver === "function") new ResizeObserver(syncTopbar).observe(topbar);
  window.addEventListener("resize", syncTopbar);
  window.addEventListener("resize", debounce(showScale, 100)); // (a fitted map changes size with the window)

  const bar = $("#side-resizer");
  bar.setAttribute("aria-valuemin", String(SIDE_MIN_REM));
  bar.setAttribute("aria-valuemax", String(SIDE_MAX_REM));
  const saved = readSideWidth();
  if (saved !== null) { chosenWidth = saved; setSideWidth(saved, { remember: false }); }
  else bar.setAttribute("aria-valuenow", String(Math.round($(".side").getBoundingClientRect().width / remPx())));
  const current = () => $(".side").getBoundingClientRect().width / remPx();
  bar.addEventListener("pointerdown", (event) => {
    if (event.button !== 0) return;
    event.preventDefault();
    bar.setPointerCapture(event.pointerId);
    bar.classList.add("dragging");
    const startX = event.clientX; // (the width changes by how far the pointer has moved: no jump on grabbing)
    const startWidth = current();
    const move = (e) => setSideWidth(startWidth + (startX - e.clientX) / remPx(), { remember: false });
    const stop = () => {
      bar.classList.remove("dragging");
      bar.removeEventListener("pointermove", move);
      bar.removeEventListener("pointerup", stop);
      bar.removeEventListener("pointercancel", stop);
      setSideWidth(current()); // (remember where it ended)
    };
    bar.addEventListener("pointermove", move);
    bar.addEventListener("pointerup", stop);
    bar.addEventListener("pointercancel", stop);
  });
  bar.addEventListener("keydown", (event) => {
    const step = event.shiftKey ? 4 : 1;
    if (event.key === "ArrowLeft") setSideWidth(current() + step);
    else if (event.key === "ArrowRight") setSideWidth(current() - step);
    else if (event.key === "Home") setSideWidth(SIDE_MIN_REM);
    else if (event.key === "End") setSideWidth(SIDE_MAX_REM);
    else if (event.key === "Enter") setSideWidth(SIDE_DEFAULT_REM); // back to the default
    else return;
    event.preventDefault();
  });
  window.addEventListener("resize", () => {
    // stay within the window: re-apply the width the user chose (not the measured one: below the
    // breakpoint the panel is stacked and full width, and that is not a choice to keep)
    if (chosenWidth !== null && bar.offsetParent !== null) setSideWidth(chosenWidth, { remember: false });
    refreshZoom();
  });

  // the Layers menu closes on Escape or a click elsewhere; the place key remembers whether it was folded
  const layers = $("#layers");
  document.addEventListener("click", (event) => { if (layers.open && !layers.contains(event.target)) layers.open = false; });
  layers.addEventListener("keydown", (event) => {
    if (event.key === "Escape" && layers.open) { layers.open = false; layers.querySelector("summary").focus(); }
  });
  layers.addEventListener("focusout", (event) => { // tabbing out of the menu closes it
    if (layers.open && event.relatedTarget && !layers.contains(event.relatedTarget)) layers.open = false;
  });
  const colorBy = $("#color-by");
  try { const saved = localStorage.getItem("colorBy"); if (["people", "culture", "faith"].includes(saved)) S.colorBy = saved; } catch { /* storage unavailable */ }
  colorBy.value = S.colorBy;
  colorBy.addEventListener("change", () => {
    S.colorBy = colorBy.value;
    try { localStorage.setItem("colorBy", S.colorBy); } catch { /* storage unavailable */ }
    drawMap();
    renderLegend();
  });
  const keyWrap = $("#place-key-wrap");
  keyWrap.open = readFold("place-key", true);
  keyWrap.addEventListener("toggle", () => {
    try { localStorage.setItem("fold:place-key", keyWrap.open ? "1" : "0"); } catch { /* storage unavailable */ }
  });
}

// ---- rendering the panels -----------------------------------------------------------------------------------------

function renderAll() {
  renderVariants();
  renderHeader();
  renderWarnings();
  drawMap();
  renderLegend();
  renderPeoples();
  renderLogPanel();
  renderRegion();
  renderRelations();
  renderDetails();
  renderSettings();
  renderHint();
}

function renderHeader() {
  const hasHistory = S.summary.event_count > 0;
  $("#simulate").hidden = hasHistory;
  $("#clear-history").hidden = !hasHistory;
  $("#export-history").hidden = !hasHistory;
  $("#print-history").hidden = !hasHistory;
}

function renderWarnings() {
  const box = $("#warnings");
  const warnings = S.summary.warnings;
  box.hidden = warnings.length === 0;
  box.replaceChildren(
    ...(warnings.length
      ? [
          h("strong", {}, `${warnings.length} pinned event${warnings.length > 1 ? "s" : ""} could not happen`),
          h("ul", {}, warnings.map((w) => h("li", {}, describeWarning(w)))),
        ]
      : []),
  );
}

function renderLegend() {
  const legend = $("#legend");
  if (!S.world) return;
  renderPlaceKey();
  const people = peopleById();
  const living = Object.entries(S.world.peoples).filter(([, v]) => v.alive);
  if (S.colorBy !== "people") { // one swatch per culture or faith, naming the peoples that hold it
    const groups = new Map();
    for (const [id, v] of living) {
      const group = v[S.colorBy];
      const key = group ? group.id : "";
      if (!groups.has(key)) groups.set(key, { name: group ? group.name : `No ${S.colorBy}`, color: peopleColor(id, people), members: [] });
      groups.get(key).members.push(people.get(id)?.name ?? id);
    }
    legend.replaceChildren(...[...groups.values()].map((g) =>
      h("span", { className: "legend-item", title: g.members.join(", ") },
        h("span", { className: "swatch", style: `background:${g.color}` }), `${g.name} (${g.members.length})`)));
    return;
  }
  legend.replaceChildren(
    ...living.map(([id, v]) => {
      const p = people.get(id);
      return h("span", { className: "legend-item", title: `${Math.round(v.population).toLocaleString()} people, ${v.regions} regions` },
        h("span", { className: "swatch", style: `background:${p ? p.color : "#888"}` }), p ? p.name : id);
    }),
  );
}

function renderHint() {
  const hint = $("#mode-hint");
  let text = "";
  if (S.mode === "homeland" && S.homelandFor) {
    const p = peopleById().get(S.homelandFor);
    text = `Click a land region to make it the homeland of ${p ? p.name : S.homelandFor}.`;
  } else if (S.mode === "paint") {
    text = "Paint mode: drag over the map to correct terrain, then apply the corrections in Settings.";
  } else if (S.mode === "road") {
    text = `Road brush: drag over the map to ${S.roadErase ? "clear roads" : "lay roads"}, then save them in Settings. A road eases the border it crosses (Settings > How the world behaves); the history follows once you re-roll it.`;
  } else if (S.mode === "zone") {
    text = "Dead-zone brush: drag over the map to paint the area (the regions it covers are tinted red), then declare it in the History tab. Set “Chance a cut-off province secedes” above 0 in Settings if a painted band should split a realm.";
  } else if (S.mode === "stamp") {
    const what = S.stamp === "mountains" || S.stamp === "river" ? "drag along the path you want" : "click where you want it";
    text = `Stamp mode (${S.stamp}): ${what}. Features are shaped from the saved map (not your unsaved paint), previewed here, and saved when you apply the corrections in Settings.`;
  }
  hint.hidden = !text;
  hint.textContent = text;
}

function slider(label, name, value, onchange) {
  const input = h("input", { type: "range", min: 0, max: 1, step: 0.05, value, name });
  if (onchange) input.addEventListener("change", () => onchange(Number(input.value)));
  return [h("label", { for: `s-${name}` }, label), Object.assign(input, { id: `s-${name}` })];
}

// Open the History tab filtered to one people (all kinds of event until a category is picked).
async function showPeopleHistory(peopleId) {
  S.log.people = peopleId;
  S.log.categories = new Set();
  selectTab("log");
  await loadLog(true);
}

function renderPeoples() {
  const panel = $("#panel-peoples");
  const world = S.world;
  const items = S.summary.peoples.map((p) => {
    const live = world.peoples[p.id];
    const status = !live ? "not yet founded" : live.alive ? `${Math.round(live.population).toLocaleString()} people · ${live.regions} regions` : "gone";
    const row = h("div", { className: "people" },
      h("span", { className: "swatch", style: `background:${p.color}` }),
      nameButton(p, live && !live.alive),
      h("span", {},
        h("button", { className: "small", type: "button", onclick: () => showPeopleHistory(p.id) }, "History"),
        " ",
        h("button", { className: "small", type: "button", onclick: () => editPeople(p.id) }, "Edit"),
        " ",
        h("button", { className: "small", type: "button", onclick: () => beginHomeland(p.id) }, "Homeland"),
      ),
      h("span", { className: "stats" }, `${p.temperament} · ${status}` + (p.home_region !== null ? ` · homeland: ${S.regions.regions[p.home_region]?.name ?? p.home_region}` : "")),
    );
    return row;
  });
  const born = (S.summary.derived_peoples ?? []).filter((p) => {
    const live = Object.hasOwn(world.peoples, p.id) ? world.peoples[p.id] : null;
    return live && p.born <= S.time; // (shown from the moment they split away)
  }).map((p) => {
    const live = world.peoples[p.id];
    const parent = peopleById().get(p.parent);
    const status = live.alive ? `${Math.round(live.population).toLocaleString()} people · ${live.regions} regions` : "gone";
    return h("div", { className: "people" },
      h("span", { className: "swatch", style: `background:${p.color}` }),
      nameButton(p, !live.alive),
      h("span", {},
        h("button", { className: "small", type: "button", onclick: () => showPeopleHistory(p.id) }, "History"),
        " ",
        h("button", { className: "small", type: "button", onclick: () => editPeople(p.id) }, "Edit"),
      ),
      h("span", { className: "stats" }, `${p.temperament} · split from ${parent ? parent.name : p.parent} in ${formatYear(p.born)} · ${status}`),
    );
  });
  const empty = allPeoples().length === 0; // (with none yet, the forms to add some start open)
  const add = h("form", { id: "add-people", onsubmit: (event) => { event.preventDefault(); addPeople(new FormData(event.target)); } },
    section("peoples-add", "Add a people", [
      h("label", {}, "Name", h("input", { name: "name", required: true, maxlength: 80, autocomplete: "off" })),
      traitSliders("add", (key) => (key === "favor" ? 0 : 0.5)),
      h("div", { className: "buttons left" }, h("button", { type: "submit" }, "Add people")),
    ], { open: empty }),
  );
  const fill = h("form", { onsubmit: (event) => { event.preventDefault(); fillPeoples(Number(new FormData(event.target).get("count"))); } },
    section("peoples-fill", "Or add random peoples", [
      h("label", { className: "inline" }, "How many", h("input", { name: "count", type: "number", min: 1, max: 50, value: 4 })),
      h("button", { type: "submit" }, "Add"),
    ], { open: empty }),
  );
  setChildren(panel, 
    h("p", { className: "muted" }, `At ${formatYear(S.time)}.`),
    ...(items.length ? items : [h("p", { className: "muted" }, "No peoples yet. Add some, then simulate.")]),
    ...(born.length ? [section("peoples-born", "Born in the history", born, { count: born.length })] : []),
    add,
    fill,
  );
}

async function addPeople(form) {
  const name = String(form.get("name")).trim();
  const taken = new Set(allPeoples().map((p) => p.id));
  const base = slugify(name) || "people";
  let id = base;
  for (let n = 2; taken.has(id); n++) id = `${base.slice(0, 28)}-${n}`;
  const palette = ["#c0504d", "#4f81bd", "#9bbb59", "#8064a2", "#f79646", "#2c9fab", "#c9a227", "#6d8764"];
  await mutate("/peoples", {
    method: "POST",
    json: {
      id, name, color: palette[S.summary.peoples.length % palette.length],
      ...readTraits(form), ...readFavor(form),
    },
  }, `Added ${name}.`);
}

async function fillPeoples(count) {
  await mutate("/peoples/fill", { method: "POST", json: { count } }, `Added ${count} random peoples.`);
}

function beginHomeland(id) {
  S.mode = "homeland";
  S.homelandFor = id;
  renderHint();
  toast("Click a region on the map.");
}

/** One slider per personality axis, grouped, each with a hint and its current value. */
function traitSliders(prefix, valueOf) {
  const slider = ({ key, label, hint }) => {
    const value = valueOf(key) ?? 0;
    const input = h("input", { id: `${prefix}-${key}`, type: "range", min: 0, max: 1, step: 0.05, name: key, value, title: hint });
    const shown = h("span", { className: "trait-value" }, String(value));
    input.addEventListener("input", () => { shown.textContent = input.value; });
    return h("div", { className: "trait-row", title: hint }, h("label", { for: `${prefix}-${key}` }, label), input, shown);
  };
  return h("div", { className: "trait-groups" },
    TRAIT_GROUPS.map((group) =>
      h("fieldset", { className: "trait-group" }, h("legend", {}, group.title), group.traits.map(slider))),
    h("fieldset", { className: "trait-group" }, h("legend", {}, "The DM's hand"), slider(FAVOR)));
}

function editPeople(id) {
  const p = peopleById().get(id);
  const born = p.origin === "split";
  const dialog = $("#edit-dialog");
  const name = h("input", { name: "name", value: p.name, maxlength: 80, required: true });
  const color = h("input", { name: "color", type: "color", value: p.color });
  const traits = traitSliders("edit", (key) => p[key]);
  const form = h("form", { method: "dialog" },
    h("h2", {}, "Edit people"),
    h("label", {}, "Name", name),
    h("label", {}, "Colour", color),
    traits,
    ...(born ? [h("p", { className: "muted" }, "Born in the history: saving rewrites this people inside the split that created it and pins that split (with any siblings born in it), so re-simulating keeps it as a fixed fact.")] : []),
    h("div", { className: "buttons" },
      ...(born ? [] : [h("button", { type: "button", className: "danger", onclick: async () => {
        if (!(await ask(`Remove ${p.name}? This is only possible before any history exists.`, "Remove"))) return;
        dialog.close("cancel");
        await mutate(`/peoples/${id}`, { method: "DELETE" }, `Removed ${p.name}.`);
      } }, "Remove")]),
      h("span", { className: "spacer" }),
      h("button", { type: "button", "data-close": true }, "Cancel"),
      h("button", { type: "submit", className: "primary", value: "save" }, "Save"),
    ),
  );
  dialog.replaceChildren(form);
  dialog.returnValue = "";
  dialog.addEventListener("close", async () => {
    if (dialog.returnValue !== "save") return;
    const data = new FormData(form);
    await mutate(`/peoples/${id}`, {
      method: "PATCH",
      json: {
        name: String(data.get("name")).trim(), color: data.get("color"),
        ...readTraits(data), ...readFavor(data),
      },
    }, "Saved.");
  }, { once: true });
  dialog.showModal();
}

// ---- history ------------------------------------------------------------------------------------------------------------

async function loadLog(reset = false) {
  if (!S.slug) return;
  if (!reset && S.logMore) return; // a "load more" is already on its way
  if (reset) S.log.events = [];
  const token = reset ? ++S.logToken : S.logToken; // a newer reset makes this response stale
  const params = new URLSearchParams({ limit: "100", offset: String(S.log.events.length) });
  if (S.log.people) params.set("people", S.log.people);
  for (const kind of kindsFor(S.log.categories)) params.append("kind", kind);
  if (S.log.pinnedOnly) params.set("pinned", "true");
  if (S.log.from !== "") params.set("start", S.log.from);
  if (S.log.to !== "") params.set("end", S.log.to);
  if (S.log.region !== null) params.set("region", String(S.log.region));
  const narrowed = S.log.people || S.log.categories.size || S.log.pinnedOnly || S.log.from !== "" || S.log.to !== "" || S.log.region !== null;
  if (reset && narrowed) params.set("touched", "true");
  if (!reset) S.logMore = true;
  try {
    await guard(async () => {
      const page = await api(`/projects/${S.slug}/events?${params}`);
      if (token !== S.logToken) return;
      S.log.events = [...S.log.events, ...page.events];
      S.log.total = page.total;
      if (reset) S.log.touched = narrowed ? page.touched ?? {} : null; // regions the chosen events concern
      if (reset) S.eras = (await api(`/projects/${S.slug}/eras`)).eras;
      renderLogPanel();
      if (reset) drawMap();
    });
  } finally {
    if (!reset) S.logMore = false;
  }
}

function eventCard(e) {
  const isWarning = e.kind === "note" && e.payload && e.payload.warning === "skipped_pinned_event";
  const canon = e.pinned || e.source === "dm"; // facts the DM fixed, set apart from simulated ones
  return h("div", { className: `event${isWarning ? " note-warning" : ""}${canon ? " canon" : ""}`, "data-id": e.id },
    h("div", { className: "meta" },
      h("span", {}, formatYear(e.time)),
      h("span", {}, e.kind.replace(/_/g, " ")),
      e.pinned ? h("span", { className: "badge canon", title: "Re-simulation keeps this as canon" }, "pinned") : null,
      e.source === "dm" ? h("span", { className: "badge canon", title: "Written or edited by you" }, "yours") : null,
    ),
    h("div", {}, e.rendered),
    h("div", { className: "actions" },
      h("button", { className: "small", type: "button", onclick: () => editEvent(e) }, "Edit…"),
      h("button", { className: "small", type: "button", onclick: () => jumpTo(e.time) }, "Show on map"),
    ),
  );
}

function renderLogPanel() {
  const panel = $("#panel-log");
  if (!S.summary) return;
  const peopleSelect = h("select", { "aria-label": "Filter by people", onchange: (e) => { S.log.people = e.target.value; loadLog(true); } },
    h("option", { value: "" }, "All peoples"),
    allPeoples().map((p) => h("option", { value: p.id, selected: p.id === S.log.people }, p.name)));
  const categoryChips = EVENT_CATEGORIES.map((c) => {
    const on = S.log.categories.has(c.id);
    return h("button", {
      type: "button", className: `chip${on ? " on" : ""}`, "aria-pressed": String(on),
      onclick: () => { if (on) S.log.categories.delete(c.id); else S.log.categories.add(c.id); loadLog(true); },
    }, c.label);
  });
  const pinnedChip = h("button", {
    type: "button", className: `chip${S.log.pinnedOnly ? " on" : ""}`, "aria-pressed": String(S.log.pinnedOnly),
    title: "Only the events you wrote, edited or pinned",
    onclick: () => { S.log.pinnedOnly = !S.log.pinnedOnly; loadLog(true); },
  }, "Pinned only");
  // where and when: a span of years, and the region selected on the map
  const year = (name, label) => h("label", { className: "inline" }, label,
    h("input", {
      type: "number", step: "any", value: S.log[name], style: "width:6rem", "aria-label": `${label} year`,
      onchange: (e) => { S.log[name] = e.target.value.trim(); loadLog(true); },
    }));
  const selectedRegion = S.selected !== null && S.selected !== undefined ? S.regions.regions[S.selected] : null;
  const regionChip = h("button", {
    type: "button", className: `chip${S.log.region !== null ? " on" : ""}`, "aria-pressed": String(S.log.region !== null),
    disabled: S.log.region === null && !selectedRegion,
    title: "Only events that touch the region selected on the map",
    onclick: () => { S.log.region = S.log.region !== null ? null : selectedRegion.id; loadLog(true); },
  }, S.log.region !== null ? `Region: ${S.regions.regions[S.log.region]?.name ?? S.log.region}` : "Selected region only");
  const narrowed = S.log.from !== "" || S.log.to !== "" || S.log.region !== null;
  const clearNarrow = narrowed ? h("button", {
    type: "button", className: "small",
    onclick: () => { S.log.from = ""; S.log.to = ""; S.log.region = null; loadLog(true); },
  }, "Clear where and when") : null;
  const events = S.log.events.map(eventCard);
  const more = S.log.events.length < S.log.total
    ? h("button", { type: "button", onclick: () => loadLog(false) }, `Load more (${S.log.total - S.log.events.length} left)`)
    : null;
  const addNote = h("form", { onsubmit: (event) => { event.preventDefault(); addNoteFrom(new FormData(event.target)); } },
    section("log-add", "Add your own entry", [
      h("label", { className: "inline" }, "Year", h("input", { name: "time", type: "number", step: "any", value: Math.round(S.time), required: true, style: "width:6rem" })),
      h("label", {}, "What happened", h("textarea", { name: "text", rows: 2, required: true, maxlength: 2000 })),
      h("button", { type: "submit" }, "Add to history"),
    ], { open: false }),
  );
  const hand = handForm();
  const ages = S.eras.length > 1 ? section("log-ages", "Ages of the world", S.eras.map((age) =>
    h("div", { className: "age" },
      h("strong", {}, `${age.name.charAt(0).toUpperCase()}${age.name.slice(1)}`),
      h("span", { className: "muted" }, ` ${formatYear(age.start)} – ${formatYear(age.end)}`),
      age.legend ? h("p", { className: "muted legend-text" }, age.legend) : null)),
    { open: false, count: S.eras.length }) : null;
  // the events fold away, so the DM's hand and the entry form below them are one click from the top
  const eventsFold = section("log-events", "Events", [
    h("div", { className: "filters" }, peopleSelect),
    h("div", { className: "filters", role: "group", "aria-label": "Filter by kind of event" }, categoryChips, pinnedChip),
    h("div", { className: "filters", role: "group", "aria-label": "Filter by place and time" }, year("from", "From"), year("to", "to"), regionChip, clearNarrow),
    ...(events.length ? events : [h("p", { className: "muted" }, "No history yet. Add peoples and press “Simulate history”.")]),
    more,
  ], { open: true, count: S.log.total });
  setChildren(panel, ages, eventsFold, addNote, hand, zoneForm());
}

// ---- dead zones: the brush, its preview and the two orders (lay, lift) ---------------------------------------------

function resetZone() {
  const { radius, strength } = S.zone;
  S.zone = { painted: new Set(), radius, strength, minCover: 0.5, regions: [], names: [], token: 0, time: null, until: "", label: "" };
}

/** Forget the strokes and the regions they covered (the map is redrawn by the caller). */
function clearZoneBrush() {
  const z = S.zone;
  z.painted.clear();
  z.regions = [];
  z.names = [];
  z.token += 1;
}

function updateZoneStatus() {
  const status = $("#zone-status");
  if (status) status.textContent = S.zone.painted.size ? zoneSummary(S.zone.names) : "Drag over the map to paint the area.";
  const apply = $("#zone-apply");
  if (apply) apply.disabled = S.zone.regions.length === 0;
}

/** The year field follows the year shown on the timeline until the DM types one. */
function syncZoneTime() {
  const input = $("#zone-time");
  if (input && S.zone.time === null) input.value = String(Math.round(S.time));
}

function zonePaintAt(cell) {
  if (!cell) return;
  if (paintDisc(S.zone.painted, cell.x, cell.y, S.zone.radius, S.terrain.width, S.terrain.height) === 0) return;
  S.zone.token += 1; // (any preview in flight is for fewer strokes; the next one will say which regions)
  S.zone.regions = [];
  S.zone.names = [];
  drawMap();
  updateZoneStatus();
}

// (a preview is asked for once the brush has rested a moment; a late answer for an older brush is dropped)
const previewZone = debounce(async () => {
  const z = S.zone;
  const body = zonePreviewBody(z.painted, S.terrain.width, z.minCover);
  const token = ++z.token;
  if (!body) {
    z.regions = [];
    z.names = [];
    drawMap();
    updateZoneStatus();
    return;
  }
  const slug = S.slug;
  const generation = S.generation;
  await guard(async () => {
    const result = await api(`/projects/${slug}/zone-preview`, { method: "POST", json: body });
    if (slug !== S.slug || generation !== S.generation || token !== z.token) return;
    z.regions = result.regions;
    z.names = result.names;
    drawMap();
    updateZoneStatus();
  });
}, 120);

async function sendZone(action) {
  const z = S.zone;
  // lifting with nothing painted acts on the region selected on the map
  const regions = z.regions.length ? z.regions : action === "clear" && S.selected !== null ? [S.selected] : [];
  const { body, error } = zoneRequest({
    action, regions, time: parseYear($("#zone-time")?.value, Math.round(S.time)),
    strength: z.strength, until: parseYear(z.until, null), label: z.label,
  });
  if (error) { toast(error, "error"); return; }
  const names = regions.map((r) => S.regions.regions[r]?.name ?? `region ${r}`);
  const what = action === "clear" ? "Lift the dead zone over" : "Declare a dead zone over";
  if (!(await ask(`${what} ${zoneSummary(names).replace(/^\d+ regions?: /, "").replace(/\.$/, "")} in ${formatYear(body.time)} and re-simulate everything after it? Your pinned events stay.`, action === "clear" ? "Lift it" : "Declare it"))) return;
  const summary = await mutate("/zones", { method: "POST", json: body }, action === "clear" ? "The dead zone is lifted. The future was re-simulated." : "The zone is declared. The future was re-simulated from there.");
  if (summary) {
    clearZoneBrush();
    S.mode = null;
    renderHint();
    renderLogPanel();
    drawMap();
  }
}

/** The brush for a dead zone, with its year, strength, optional end and name, and the two orders. */
function zoneForm() {
  const z = S.zone;
  const on = S.mode === "zone";
  const strengthNote = h("p", { className: "muted", id: "zone-strength-note" }, describeZoneStrength(z.strength));
  const radius = h("select", { "aria-label": "Brush size", onchange: (e) => { z.radius = Number(e.target.value); } },
    [1, 2, 3, 5, 8, 12].map((r) => h("option", { value: r, selected: r === z.radius }, `radius ${r}`)));
  const strength = h("input", {
    id: "zone-strength", type: "range", min: "0.1", max: "1", step: "0.05", value: String(z.strength), "aria-label": "Strength",
    oninput: (e) => { z.strength = Number(e.target.value); strengthNote.textContent = describeZoneStrength(z.strength); },
  });
  return section("log-zone", "Dead zone", [
    h("p", { className: "muted" }, "Paint land that is hard (or impossible) to live on, from a year on: a wasteland, a plague land, a barrier that cuts a realm in two. Only the future changes. Terrain and regions stay as they are. A region counts when half of it is painted."),
    h("div", { className: "filters" },
      h("button", { type: "button", id: "zone-brush", "aria-pressed": String(on), onclick: () => {
        S.mode = S.mode === "zone" ? null : "zone";
        renderHint();
        renderLogPanel();
        drawMap();
      } }, on ? "Stop painting" : "Paint a dead zone"),
      radius,
      h("button", { type: "button", onclick: () => { clearZoneBrush(); drawMap(); updateZoneStatus(); } }, "Clear brush")),
    h("p", { className: "muted", id: "zone-status", "aria-live": "polite" }, z.painted.size ? zoneSummary(z.names) : "Pick the brush, then drag over the map to paint the area."),
    h("label", {}, "Strength", strength),
    strengthNote,
    h("label", { className: "inline" }, "From year", h("input", { id: "zone-time", name: "zone-time", type: "number", step: "any", value: String(z.time ?? Math.round(S.time)), style: "width:6rem", oninput: (e) => { z.time = parseYear(e.target.value, null); } })),
    h("label", { className: "inline" }, "Until (blank = for ever)", h("input", { id: "zone-until", type: "number", step: "any", value: z.until, style: "width:6rem", oninput: (e) => { z.until = e.target.value; } })),
    h("label", {}, "Name (optional)", h("input", { id: "zone-label", type: "text", maxlength: "120", value: z.label, oninput: (e) => { z.label = e.target.value; } })),
    h("div", { className: "buttons left" },
      h("button", { type: "button", id: "zone-apply", className: "primary", disabled: z.regions.length === 0, onclick: () => sendZone("paint") }, "Declare the dead zone"),
      h("button", { type: "button", id: "zone-lift", title: "Lifts the dead zone over the painted regions, or over the region selected on the map", onclick: () => sendZone("clear") }, "Lift a dead zone")),
  ], { open: false });
}

/**
 * The DM's hand: orders a disaster, war, alliance or trade change at a year. The server works out the
 * facts from the world at that moment, pins the event and re-simulates the future from there.
 */
function handForm() {
  const living = allPeoples().filter((p) => S.world?.peoples[p.id]?.alive);
  // (what was chosen survives the panel being rebuilt, e.g. by selecting a region on the map)
  const kept = S.hand ?? (S.hand = {});
  const remember = (name) => (event) => { kept[name] = event.target.value; };
  const pick = (name, label) => h("label", {}, label,
    h("select", { name, onchange: remember(name) }, living.map((p) => h("option", { value: p.id, selected: kept[name] === p.id }, p.name))));
  const order = h("select", { name: "order", onchange: remember("order") },
    HAND_ORDERS.map(([value, label]) => h("option", { value, selected: kept.order === value }, label)));
  const disasterBox = h("div", {},
    h("label", {}, "Kind", h("select", { name: "disaster", onchange: remember("disaster") }, DISASTERS.map((d) => h("option", { value: d, selected: kept.disaster === d }, d)))),
    h("label", {}, "Severity", h("input", { name: "severity", type: "range", min: "0.05", max: "1", step: "0.05", value: kept.severity ?? "0.5", oninput: remember("severity") })),
    h("p", { className: "muted" }, S.selected !== null && S.selected !== undefined
      ? `Epicentre: ${S.regions.regions[S.selected].name} (the region selected on the map).`
      : "Select a region on the map to be its epicentre."));
  const pairBox = h("div", {}, pick("first", "First people"), pick("second", "Second people"));
  const [firstLabel, second] = [pairBox.firstElementChild, pairBox.lastElementChild];
  const figureBox = h("div", {},
    h("label", {}, "Gift", h("select", { name: "gift", onchange: remember("gift") }, GIFTS.map(([value, label]) => h("option", { value, selected: kept.gift === value }, label)))),
    h("label", {}, "Name (optional)", h("input", { name: "figure_name", type: "text", maxlength: "120", value: kept.figure_name ?? "", oninput: remember("figure_name") })));
  // (who is "first" and "second" depends on the order; the label's text is its first child node)
  const roles = { war: ["Aggressor", "Defender"], vassalize: ["Suzerain", "Vassal"], release_vassal: ["Suzerain", "Vassal"], crown_figure: ["People whose ruler it is", ""], end_figure: ["People whose ruler it is", ""] };
  const show = () => {
    const [one, two] = roles[order.value] ?? ["First people", "Second people"];
    figureBox.hidden = order.value !== "crown_figure";
    if (firstLabel?.firstChild) firstLabel.firstChild.textContent = one;
    if (second?.firstChild) second.firstChild.textContent = two;
    const disaster = order.value === "disaster";
    disasterBox.hidden = !disaster;
    pairBox.hidden = disaster;
    second.hidden = ONE_PEOPLE_ORDERS.includes(order.value); // (one people only)
  };
  order.addEventListener("change", show);
  show();
  return h("form", {
    onsubmit: async (event) => {
      event.preventDefault();
      const form = new FormData(event.target);
      const disaster = form.get("order") === "disaster";
      const json = { order: form.get("order"), time: Number(form.get("time")) };
      if (disaster) {
        if (S.selected === null || S.selected === undefined) { toast("Select a region on the map first.", "error"); return; }
        Object.assign(json, { region: S.selected, disaster: form.get("disaster"), severity: Number(form.get("severity")) });
      } else {
        const [first, other] = [form.get("first"), form.get("second")];
        const one = ONE_PEOPLE_ORDERS.includes(form.get("order"));
        if (!first || (!one && (!other || first === other))) { toast(one ? "Choose a living people." : "Choose two different living peoples.", "error"); return; }
        Object.assign(json, { actors: one ? [first] : [first, other] });
        if (json.order === "crown_figure") {
          json.gift = form.get("gift");
          const figureName = String(form.get("figure_name") ?? "").trim();
          if (figureName) json.name = figureName;
        }
      }
      if (!(await ask(`Make this happen in ${formatYear(json.time)} and re-simulate everything after it? Your pinned events stay.`, "Do it"))) return;
      await mutate("/hand", { method: "POST", json }, "It happens. The future was re-simulated from there.");
    },
  }, section("log-hand", "The DM's hand", [
    h("label", {}, "What happens", order),
    h("label", { className: "inline" }, "Year", h("input", { name: "time", type: "number", step: "any", value: kept.time ?? Math.round(S.time), required: true, style: "width:6rem", oninput: remember("time") })),
    disasterBox,
    pairBox,
    figureBox,
    h("button", { type: "submit" }, "Make it so"),
  ], { open: false }));
}

/** A people's name as a button that opens its Details tab. */
function nameButton(p, gone = false) {
  return h("button", { type: "button", className: `link${gone ? " dead" : ""}`, onclick: () => showPeopleDetails(p.id) }, p.name);
}

async function showPeopleDetails(id) {
  S.detailId = id;
  S.detail = null;
  selectTab("details"); // (loads the data)
  renderDetails();
}

/** Cards for places (standing first, then ruins), or a note when there are none. */
function placeRows(places) {
  if (!places.length) return [h("p", { className: "muted" }, "No named places.")];
  const regionName = (r) => S.regions?.regions[r]?.name ?? `region ${r}`;
  const ordered = [...places].sort((a, b) => Number(a.fell != null) - Number(b.fell != null));
  return ordered.map((place) => {
    const { title, status, lines } = describePlace(place, regionName);
    return h("div", { className: `relation place-${status}` },
      h("strong", { className: status === "ruin" ? "dead" : "" }, title),
      ...lines.map((line) => h("span", { className: "stats" }, line)),
      place.id && place.name ? renameButton("place", place.id, place.name) : null);
  });
}

/** Asks for a new name and renames a war, faith, culture or place everywhere the record uses it. */
async function renameLore(kind, id, current) {
  const entered = window.prompt(`New name for ${current}:`, current);
  const name = entered === null ? "" : entered.trim();
  if (!name || name === current) return;
  await mutate("/rename", { method: "POST", json: { kind, id, name } }, "Renamed everywhere it appears.");
  await loadDetails();
}

function renameButton(kind, id, current) {
  return h("button", { className: "small", type: "button", title: `Rename ${current}`, onclick: () => renameLore(kind, id, current) }, "Rename…");
}

function renderDetails() {
  const panel = $("#panel-details");
  if (!S.summary || panel.hidden) return;
  const names = peopleById();
  const people = names.get(S.detailId);
  if (!people) {
    const everyone = allPeoples();
    setChildren(panel,
      h("p", { className: "muted" }, everyone.length ? "Choose a people to see its story (or click a people's name anywhere)." : "Add peoples to see their stories."),
      h("div", { className: "filters" }, everyone.map((p) =>
        h("button", { type: "button", className: "chip", onclick: () => showPeopleDetails(p.id) }, p.name))));
    return;
  }
  const nameOf = (id) => names.get(id)?.name ?? id;
  const live = S.world && Object.hasOwn(S.world.peoples, people.id) ? S.world.peoples[people.id] : null;
  const status = !live ? "not yet founded" : live.alive ? `${Math.round(live.population).toLocaleString()} people · ${live.regions} regions` : "gone";
  const head = [
    h("h3", {}, h("span", { className: "swatch", style: `background:${people.color}` }), ` ${people.name}`),
    h("p", { className: "muted" }, `${people.temperament ?? ""} · ${status} · at ${formatYear(S.time)}`),
    h("button", { className: "small", type: "button", onclick: () => showPeopleHistory(people.id) }, "Full history"),
  ];
  if (!S.detail || S.detail.people !== people.id) {
    setChildren(panel, ...head, h("p", { className: "muted" }, "Loading…"));
    return;
  }
  const status2 = `${people.temperament ?? ""} · ${status} · at ${formatYear(S.time)}`;
  renderPeopleDetails(panel, S.detail, people, status2, {
    nameOf, regionName: (r) => S.regions?.regions[r]?.name ?? `region ${r}`, foldPrefix: "details",
    link: (id, name) => nameButton({ id, name }),
    eventRow: eventCard,
    mythClass: "legend-text",
    headExtra: [h("button", { className: "small", type: "button", onclick: () => showPeopleHistory(people.id) }, "Full history")],
    extras: {
      place: (place) => (place.id && place.name ? renameButton("place", place.id, place.name) : null),
      war: (war) => (war.name ? renameButton("war", war.name, war.name) : null),
      culture: (culture) => (culture ? renameButton("culture", culture.id, culture.name) : null),
      faith: (faith) => (faith ? renameButton("faith", faith.id, faith.name) : null),
    },
  });
}

function renderRelations() {
  const panel = $("#panel-relations");
  if (!S.summary || panel.hidden) return;
  const names = peopleById();
  const nameOf = (id) => names.get(id)?.name ?? id;
  const select = h("select", { "aria-label": "Filter by people", onchange: async (e) => { S.relationsPeople = e.target.value; await guard(loadRelations); } },
    h("option", { value: "" }, "All peoples"),
    allPeoples().map((p) => h("option", { value: p.id, selected: p.id === S.relationsPeople }, p.name)));
  const rows = (S.relations ?? []).map((rel) => {
    const { status, history, war, kin, faith } = describeRelation(rel, nameOf);
    return h("div", { className: "relation" },
      h("strong", {}, `${nameOf(rel.a)} & ${nameOf(rel.b)}`),
      h("span", { className: "stats" }, status),
      war ? h("span", { className: "stats" }, `The ${war}`) : null,
      kin ? h("span", { className: "stats" }, kin) : null,
      faith ? h("span", { className: "stats" }, faith) : null,
      h("span", { className: "stats" }, history.join(" · ") || "—"),
      h("span", { className: "stats" }, `Dealings ${formatYear(rel.first_contact)} to ${formatYear(rel.last_contact)}`),
    );
  });
  setChildren(panel, 
    h("div", { className: "filters" }, select),
    h("p", { className: "muted" }, `Standing at ${formatYear(S.time)}; the tallies cover everything up to then.`),
    ...(rows.length ? rows : [h("p", { className: "muted" }, "No dealings between peoples yet.")]),
  );
}

async function jumpTo(time) {
  S.time = time;
  $("#time").value = String(time);
  updateTimeLabel();
  await guard(async () => { await loadWorld(); drawMap(); renderLegend(); renderPeoples(); });
}

async function addNoteFrom(form) {
  await mutate("/events", {
    method: "POST",
    json: { time: Number(form.get("time")), kind: "note", text: String(form.get("text")) },
  }, "Added to the history.");
}

function editEvent(event) {
  const dialog = $("#edit-dialog");
  const text = h("textarea", { name: "text", rows: 4, maxlength: 2000 }, event.text);
  const time = h("input", { name: "time", type: "number", step: "any", value: event.time });
  const pinned = h("input", { name: "pinned", type: "checkbox", checked: event.pinned });
  const mode = h("select", { name: "mode" },
    h("option", { value: "" }, "Automatic (re-simulate only if facts change)"),
    h("option", { value: "record" }, "Rewrite the record only"),
    h("option", { value: "resimulate" }, "Re-simulate everything after this"));
  const form = h("form", { method: "dialog" },
    h("h2", {}, `Edit event · ${formatYear(event.time)}`),
    h("p", { className: "muted" }, event.rendered),
    h("label", {}, "Text (use {people:id} and {region:n} to follow renames)", text),
    h("label", {}, "Year", time),
    h("label", { className: "inline" }, pinned, "Pinned (re-simulation keeps it as canon)"),
    h("label", {}, "When saving", mode),
    h("div", { className: "buttons" },
      h("button", { type: "button", className: "danger", onclick: async () => {
        if (!(await ask("Delete this event and re-simulate what follows? A similar event may happen again unless you pin an alternative.", "Delete"))) return;
        dialog.close("cancel");
        await mutate(`/events/${event.id}`, { method: "DELETE" }, "Deleted. The future was regenerated.");
      } }, "Delete…"),
      h("button", { type: "button", onclick: async () => {
        dialog.close("cancel");
        await mutate("/reroll", { method: "POST", json: { from_time: event.time, variant: Math.floor(Math.random() * 1000) } }, "Re-rolled the future from here.");
      } }, "Re-roll from here"),
      h("span", { className: "spacer" }),
      h("button", { type: "button", "data-close": true }, "Cancel"),
      h("button", { type: "submit", className: "primary", value: "save" }, "Save"),
    ),
  );
  dialog.replaceChildren(form);
  dialog.returnValue = "";
  dialog.addEventListener("close", async () => {
    if (dialog.returnValue !== "save") return;
    const patch = {};
    if (text.value !== event.text) patch.text = text.value;
    if (Number(time.value) !== event.time) patch.time = Number(time.value);
    if (pinned.checked !== event.pinned) patch.pinned = pinned.checked;
    if (!Object.keys(patch).length) return;
    await mutate(`/events/${event.id}`, { method: "PATCH", json: { patch, mode: mode.value || null } }, "Saved.");
  }, { once: true });
  dialog.showModal();
}

// ---- regions ---------------------------------------------------------------------------------------------------------------

function anchorCell(region) {
  const [cx, cy] = region.centroid;
  const { width } = S.regions;
  let best = null;
  let bestDistance = Infinity;
  for (let i = 0; i < S.labels.length; i++) {
    if (S.labels[i] !== region.id) continue;
    const x = i % width;
    const y = Math.floor(i / width);
    const d = (x - cx) ** 2 + (y - cy) ** 2;
    if (d < bestDistance) { bestDistance = d; best = { x, y }; }
  }
  return best;
}

// Everything that happened in the selected region, fetched once per selection (and after any change).
async function loadStory(regionId) {
  if (!S.slug || (S.story && S.story.region === regionId) || S.storyLoading === regionId) return;
  const generation = S.generation;
  S.storyLoading = regionId;
  try {
    const page = await api(`/projects/${S.slug}/events?region=${regionId}&limit=500`);
    if (generation === S.generation && S.selected === regionId) {
      S.story = { region: regionId, events: page.events, total: page.total };
    }
  } catch (error) {
    // remember the failure so the panel does not ask again by itself (a retry button does)
    if (generation === S.generation && S.selected === regionId) {
      S.story = { region: regionId, events: [], total: 0, failed: true };
    }
    toast(error.message || String(error), "error");
  } finally {
    if (S.storyLoading === regionId) S.storyLoading = null;
  }
  if (S.selected === regionId) renderRegion();
}

function storySection(regionId) {
  if (!S.story || S.story.region !== regionId) {
    S.story = null;
    loadStory(regionId);
    return h("p", { className: "muted" }, "Loading its history…");
  }
  if (S.story.failed) {
    return h("p", { className: "muted" }, "Could not load its history. ",
      h("button", { className: "small", type: "button", onclick: () => { S.story = null; renderRegion(); } }, "Try again"));
  }
  const { events, total } = S.story;
  if (!events.length) return h("p", { className: "muted" }, "Nothing has happened here yet.");
  return h("div", {},
    h("p", { className: "muted" }, `${total} event${total === 1 ? "" : "s"}${total > events.length ? `, showing the first ${events.length}` : ""}`),
    events.map(eventCard));
}

function renderRegion() {
  const panel = $("#panel-region");
  if (!S.regions) return;
  const choose = h("label", {}, "Choose a region",
    h("select", { onchange: (e) => { S.selected = e.target.value === "" ? null : Number(e.target.value); drawMap(); renderRegion(); } },
      h("option", { value: "" }, "(click the map or pick here)"),
      S.regions.regions.map((r) => h("option", { value: r.id, selected: r.id === S.selected }, r.name))));
  if (S.selected === null) {
    setChildren(panel, choose, h("p", { className: "muted" }, "Select a region to rename it or see who holds it."));
    return;
  }
  const region = S.regions.regions[S.selected];
  const owner = S.world.owners[region.id];
  const people = peopleById();
  const nameInput = h("input", { name: "name", value: region.name, maxlength: 100, required: true });
  setChildren(panel, 
    choose,
    h("h2", {}, region.name),
    h("p", {}, `${region.dominant_terrain}${region.coastal ? ", coastal" : ""} · ${region.cells} cells · landmass ${region.landmass}`),
    region.value > 1 ? h("p", { className: "muted" }, `Worth ${region.value.toFixed(2)}× an ordinary region${region.coastal ? " (fresh water)" : ""}.`) : null,
    h("p", {}, owner ? `Held by ${people.get(owner)?.name ?? owner} at ${formatYear(S.time)}.` : `Unclaimed at ${formatYear(S.time)}${ruinNote(region.id)}.`),
    S.world.scars?.[region.id] ? h("p", { className: "muted" }, describeScar(S.world.scars[region.id], (r) => S.regions.regions[r]?.name ?? `region ${r}`, region.id).lines.join(" · ")) : null,
    h("p", { className: "muted" }, region.neighbors.length ? "Borders:" : "Borders: none (an island)"),
    region.neighbors.length ? h("ul", { className: "muted" }, ...region.neighbors.map((n) =>
      h("li", {}, `${S.regions.regions[n].name} (${borderWithRoad(region.barriers?.[String(n)], S.roads.links.has(`${Math.min(region.id, n)}|${Math.max(region.id, n)}`))})`))) : null,
    h("form", { onsubmit: (event) => { event.preventDefault(); renameRegion(region, nameInput.value.trim()); } },
      h("label", {}, "Name", nameInput),
      h("div", { className: "buttons left" },
        h("button", { type: "submit" }, "Rename"),
        h("button", { type: "button", onclick: () => resetRegionName(region) }, "Restore generated name"),
      )),
    S.regions.orphaned_names.length
      ? h("p", { className: "muted" }, `${S.regions.orphaned_names.length} of your region names no longer point at land.`)
      : null,
    section("region-places", "Places here", placeRows(S.world.places?.[region.id] ?? []), { count: (S.world.places?.[region.id] ?? []).length }),
    section("region-history", "History here", [storySection(region.id)]),
  );
}

async function renameRegion(region, name) {
  const cell = anchorCell(region);
  await mutate("/region-names", { method: "PUT", json: { x: cell.x, y: cell.y, name } }, "Renamed. Past history reads with the new name.");
}

async function resetRegionName(region) {
  const cell = anchorCell(region);
  await mutate(`/region-names?x=${cell.x}&y=${cell.y}`, { method: "DELETE" }, "Name restored.");
}

// ---- settings and terrain ----------------------------------------------------------------------------------------------------

function renderSettings() {
  const panel = $("#panel-settings");
  if (!S.summary) return;
  const c = S.summary.config;
  // unsaved edits survive a rebuild (toggling paint or stamp mode redraws this panel)
  if (S.settingsDraft?.slug !== S.slug) S.settingsDraft = { slug: S.slug, values: {} };
  const draft = S.settingsDraft.values;
  const num = (name, value, extra = {}) => h("input", { name, type: "number", step: "any", value: draft[name] ?? value, required: true, ...extra });
  const layoutValue = draft.layout_version ?? String(c.layout_version);
  const simInputs = Object.entries(c.sim).map(([key, value]) =>
    h("label", {}, SIM_LABELS[key] ?? key, num(`sim.${key}`, value)));
  const form = h("form", {
    onsubmit: (event) => { event.preventDefault(); saveConfig(new FormData(event.target)); },
    oninput: (event) => { if (event.target.name) draft[event.target.name] = event.target.type === "checkbox" ? event.target.checked : event.target.value; },
  },
    section("settings-world", "World", [
      h("label", {}, "Name", h("input", { name: "name", value: draft.name ?? c.name, required: true, maxlength: 100 })),
      h("div", { className: "settings-grid" },
        h("label", {}, "First year", num("start_year", c.start_year)),
        h("label", {}, "Last year", num("end_year", c.end_year)),
        h("label", {}, "Seed", num("seed", c.seed, { min: 0 })),
        h("label", { title: "Shows a scale bar by the zoom controls; 0 for none. Display only." }, "Kilometres per cell", num("km_per_cell", c.km_per_cell ?? 0, { min: 0, step: "any" })),
        h("label", {}, "Region size (cells)", num("target_cells_per_region", c.target_cells_per_region, { min: 1 })),
      ),
      h("label", {}, "Region layout", h("select", { name: "layout_version" },
        h("option", { value: "1", selected: layoutValue === "1" }, "Classic (even blobs)"),
        h("option", { value: "2", selected: layoutValue === "2" }, "Follows ridges and rivers (also joins across bays)"),
        h("option", { value: "3", selected: layoutValue === "3" }, "Follows ridges and rivers (rivers only)"))),
      h("p", { className: "muted" }, "Changing the seed, region size or layout redraws the regions and discards existing history."),
    ]),
    pictureSection(c, draft),
    section("settings-sim", "How the world behaves", [
      h("p", { className: "muted" }, "Rates and limits for wars, alliances, trade, disasters, splits, kinship and faith."),
      h("div", { className: "settings-grid" }, simInputs),
    ], { open: false, count: simInputs.length }),
    h("div", { className: "buttons left" }, h("button", { type: "submit", className: "primary" }, "Save settings")),
  );
  const variantInput = h("input", { name: "variant", type: "number", step: "1", value: String(S.compare?.variant ?? 1), style: "width:6rem", "aria-label": "Timeline variant" });
  const compare = section("settings-compare", "Alternate timelines", [
    h("p", { className: "muted" }, "Re-roll the whole history with other dice and set it beside this one. Nothing changes until you keep it."),
    h("div", { className: "filters" },
      h("label", { className: "inline" }, "Variant", variantInput),
      h("button", { type: "button", disabled: S.summary.event_count === 0, onclick: () => compareTimelines(Number(variantInput.value) || 0) }, "Compare")),
    S.compare ? compareTable(S.compare) : null,
  ], { open: false });
  // a field the browser rejects must not hide in a folded section: open it so the message can show
  form.addEventListener("invalid", (event) => {
    const fold = event.target.closest?.("details");
    if (fold) fold.open = true;
  }, true);
  const brush = h("select", { "aria-label": "Terrain brush", onchange: (e) => { S.brush = e.target.value; } },
    Object.keys(TERRAIN_COLORS).map((t) => h("option", { value: t, selected: t === S.brush }, t)));
  const radius = h("select", { "aria-label": "Brush size", onchange: (e) => { S.radius = Number(e.target.value); } },
    [0, 1, 2, 3].map((r) => h("option", { value: r, selected: r === S.radius }, r === 0 ? "1 cell" : `${2 * r + 1}×${2 * r + 1}`)));
  const stampKind = h("select", { "aria-label": "Feature to place", onchange: (e) => { S.stamp = e.target.value; renderHint(); } },
    ["mountains", "lake", "river", "forest", "desert", "island"].map((k) => h("option", { value: k, selected: k === S.stamp }, k)));
  const stampSize = h("select", { "aria-label": "Feature size", onchange: (e) => { S.stampSize = Number(e.target.value); } },
    [3, 6, 10, 16, 24, 40].map((r) => h("option", { value: r, selected: r === S.stampSize }, `size ${r}`)));
  const terrain = h("div", {},
    section("settings-terrain", "Terrain", [
      h("p", { className: "muted" }, "The picture is read automatically. Paint corrections where it guessed wrong."),
      h("div", { className: "filters" },
        brush, radius,
        h("button", { type: "button", "aria-pressed": String(S.mode === "paint"), onclick: () => { S.mode = S.mode === "paint" ? null : "paint"; renderHint(); renderSettings(); } },
          S.mode === "paint" ? "Stop painting" : "Paint terrain")),
    ], { open: false }),
    section("settings-features", "Add features", [
      h("p", { className: "muted" }, "Stamp a shaped feature onto the map. Mountains and rivers follow a drag; the rest are placed with a click."),
      h("div", { className: "filters" },
        stampKind, stampSize,
        h("button", { type: "button", "aria-pressed": String(S.mode === "stamp"), onclick: () => { S.mode = S.mode === "stamp" ? null : "stamp"; renderHint(); renderSettings(); } },
          S.mode === "stamp" ? "Stop stamping" : "Place features"),
        h("button", { type: "button", disabled: S.stamps.length === 0, title: "Hand-painting after a feature makes it permanent until you discard", onclick: undoLastStamp }, "Undo last feature")),
    ], { open: false }),
    roadsSection(c),
    h("div", { className: "buttons left" },
      h("button", { type: "button", className: "primary", disabled: S.paint.size === 0, onclick: applyTerrain }, `Apply ${S.paint.size} correction${S.paint.size === 1 ? "" : "s"}`),
      h("button", { type: "button", disabled: S.paint.size === 0, onclick: () => { S.paint.clear(); S.stamps = []; drawMap(); renderSettings(); } }, "Discard"),
      h("span", { className: "muted" }, `${c.terrain_overrides.length} saved correction${c.terrain_overrides.length === 1 ? "" : "s"}`)),
  );
  setChildren(panel, form, compare, terrain);
}

/** The Settings section for roads: read them from the picture, and lay or clear them with a brush. */
function roadsSection(c) {
  const colorBox = h("input", { type: "checkbox", checked: c.road_color !== null && c.road_color !== undefined });
  const color = h("input", { type: "color", value: c.road_color ?? "#c82828", "aria-label": "Road colour in the picture" });
  const erase = h("select", { "aria-label": "Lay or clear roads", onchange: (e) => { S.roadErase = e.target.value === "erase"; renderHint(); } },
    h("option", { value: "lay", selected: !S.roadErase }, "Lay roads"), h("option", { value: "erase", selected: S.roadErase }, "Clear roads"));
  const radius = h("select", { "aria-label": "Road brush size", onchange: (e) => { S.roadRadius = Number(e.target.value); } },
    [0, 1, 2, 3].map((r) => h("option", { value: r, selected: r === S.roadRadius }, r === 0 ? "1 cell" : `${2 * r + 1}×${2 * r + 1}`)));
  return section("settings-roads", "Roads", [
    h("p", { className: "muted" }, "A road joining two neighbouring regions eases the barrier between them (mountains, hills, rivers), so peoples settle, trade and fight across it more readily. A road over a narrow river counts as a bridge; a road over the sea does not. Roads never change the terrain or the regions, so your history stays; re-roll it for the future to follow them."),
    h("div", { className: "filters" },
      h("label", { className: "inline" }, colorBox, "Read roads from the picture, drawn in"), color),
    h("div", { className: "filters" },
      erase, radius,
      h("button", { type: "button", "aria-pressed": String(S.mode === "road"), onclick: () => { S.mode = S.mode === "road" ? null : "road"; renderHint(); renderSettings(); } },
        S.mode === "road" ? "Stop drawing" : "Draw roads")),
    h("div", { className: "buttons left" },
      h("button", { type: "button", className: "primary", onclick: () => applyRoads(colorBox.checked ? color.value : null) }, "Save roads"),
      h("button", { type: "button", disabled: S.roadPending.size === 0, onclick: () => { S.roadPending.clear(); drawMap(); renderSettings(); } }, "Discard"),
      h("span", { id: "road-status", className: "muted" }, roadStatus(c))),
  ], { open: false });
}

function roadStatus(c) {
  const saved = c.road_edits?.length ?? 0;
  return `${S.roadPending.size} unsaved cell${S.roadPending.size === 1 ? "" : "s"} · ${saved} saved edit${saved === 1 ? "" : "s"}`;
}

function renderRoadStatus() {
  const status = $("#road-status");
  if (status) status.textContent = roadStatus(S.summary.config);
}

async function applyRoads(roadColor) {
  const edits = mergeRoadEdits(S.summary.config.road_edits ?? [], S.roadPending);
  await guard(async () => {
    const summary = await withDiscardRetry((discard) =>
      api(`/projects/${S.slug}/roads`, { method: "PUT", json: { road_color: roadColor, edits, discard_history: discard } }));
    if (!summary) return;
    S.roadPending.clear();
    S.mode = null;
    await applyChange(summary);
    toast("Roads saved. Re-roll the history for the future to follow them.");
  });
}

async function compareTimelines(variant) {
  await guard(async () => {
    const slug = S.slug;
    const result = await api(`/projects/${slug}/compare`, { method: "POST", json: { variant } });
    if (slug !== S.slug) return;
    S.compare = result;
    renderSettings();
  });
}

async function keepOtherTimeline() {
  const { variant, from_time: from } = S.compare;
  if (!(await ask("Replace this history with the other timeline? Pinned and written events are kept.", "Keep the other timeline"))) return;
  await mutate("/reroll", { method: "POST", json: { from_time: from, variant } }, "Now following the other timeline.");
}

/** The side-by-side table of two timelines: counts first, then each people. */
function compareTable(result) {
  const cell = (text) => h("td", {}, String(text));
  const countRows = Object.keys(result.current.counts).map((label) => {
    const a = result.current.counts[label];
    const b = result.alternate.counts[label];
    return h("tr", {}, h("th", { scope: "row" }, label), cell(a), cell(b));
  });
  const standing = (p) => (p ? (p.alive ? `${p.regions} regions, ${p.population.toLocaleString()}` : "gone") : "—");
  const others = new Map(result.alternate.peoples.map((p) => [p.id, p]));
  const peopleRows = result.current.peoples.map((p) =>
    h("tr", {}, h("th", { scope: "row" }, p.name), cell(standing(p)), cell(standing(others.get(p.id)))));
  const head = h("thead", {}, h("tr", {}, h("th", {}, ""), h("th", {}, "Now"), h("th", {}, `Variant ${result.variant}`)));
  return h("div", {},
    h("table", { className: "compare" }, head,
      h("tbody", {}, h("tr", {}, h("th", { scope: "row" }, "peoples alive"), cell(result.current.alive), cell(result.alternate.alive)), ...countRows, ...peopleRows)),
    result.warnings ? h("p", { className: "muted" }, `${result.warnings} pinned event${result.warnings === 1 ? "" : "s"} could not happen in the other timeline.`) : null,
    h("div", { className: "buttons left" }, h("button", { type: "button", onclick: keepOtherTimeline }, "Keep the other timeline")));
}

async function withDiscardRetry(request) {
  try {
    return await request(false);
  } catch (error) {
    if (!(error instanceof ApiError) || !error.message.includes("discard_history")) throw error;
    if (!(await ask("This change would alter the map's regions, so the existing history can't be kept. Discard the history and apply it?", "Discard history and apply"))) return null;
    return request(true);
  }
}

async function saveConfig(form) {
  const c = S.summary.config;
  const sim = Object.fromEntries(Object.keys(c.sim).map((k) => [k, Number(form.get(`sim.${k}`))]));
  const config = {
    ...c, name: String(form.get("name")).trim(), start_year: Number(form.get("start_year")),
    end_year: Number(form.get("end_year")), seed: Number(form.get("seed")),
    target_cells_per_region: Number(form.get("target_cells_per_region")),
    km_per_cell: Number(form.get("km_per_cell") || 0),
    layout_version: Number(form.get("layout_version")), sim,
    max_dimension: Number(form.get("max_dimension")), keep_rivers: form.get("keep_rivers") === "on", palette: paletteFor(JSON.parse(S.settingsDraft?.values.palette ?? JSON.stringify(c.palette ?? {}))),
  };
  await guard(async () => {
    const summary = await withDiscardRetry((discard) =>
      api(`/projects/${S.slug}/config`, { method: "PUT", json: { config, discard_history: discard } }));
    if (summary) { S.settingsDraft = null; await applyChange(summary); toast("Settings saved."); }
  });
}

async function placeStamp(path) {
  const slug = S.slug;
  const generation = S.generation;
  const points = simplifyPoints(path, 200).map((p) => [p.x, p.y]);
  const single = S.stamp !== "mountains" && S.stamp !== "river";
  await guard(async () => {
    const { cells } = await api(`/projects/${slug}/terrain-stamp`, {
      method: "POST",
      json: { kind: S.stamp, points: single ? points.slice(0, 1) : points, size: S.stampSize, seed: Math.floor(Math.random() * 2 ** 31) },
    });
    if (slug !== S.slug || generation !== S.generation || S.mode !== "stamp") return; // moved on while we waited
    if (!cells.length) { toast("That feature would not change anything there.", "info"); return; }
    if (correctionCount(S.summary.config.terrain_overrides, S.paint) + cells.length > MAX_CORRECTIONS) {
      toast("Too many terrain corrections for one project.", "error");
      return;
    }
    S.stamps.push(applyStamp(S.paint, cells));
    drawMap();
    renderSettings();
  });
}

function undoLastStamp() {
  const record = S.stamps.pop();
  if (!record) return;
  undoStamp(S.paint, record);
  drawMap();
  renderSettings();
}

async function applyTerrain() {
  const existing = new Map(S.summary.config.terrain_overrides.map((o) => [`${o.x},${o.y}`, o.terrain]));
  for (const [key, terrain] of S.paint) existing.set(key, terrain);
  const corrections = [...existing].map(([key, terrain]) => {
    const [x, y] = key.split(",").map(Number);
    return { x, y, terrain };
  });
  await guard(async () => {
    const summary = await withDiscardRetry((discard) =>
      api(`/projects/${S.slug}/terrain-corrections`, { method: "PUT", json: { corrections, discard_history: discard } }));
    if (!summary) return;
    S.paint.clear();
    S.stamps = [];
    S.mode = null;
    S.terrain = await api(`/projects/${S.slug}/terrain`);
    await applyChange(summary);
    toast("Terrain corrected.");
  });
}

/** Draws a terrain payload (rows of legend characters) onto `canvas`, one pixel per cell. */
function paintTerrain(canvas, terrain) {
  canvas.width = terrain.width;
  canvas.height = terrain.height;
  const image = new ImageData(terrain.width, terrain.height);
  const colors = Object.fromEntries(Object.entries(terrain.legend).map(([c, t]) => [c, hexToRgb(TERRAIN_COLORS[t])]));
  terrain.rows.forEach((row, y) => {
    for (let x = 0; x < terrain.width; x++) {
      const [r, g, b] = colors[row[x]];
      image.data.set([r, g, b, 255], (y * terrain.width + x) * 4);
    }
  });
  canvas.getContext("2d").putImageData(image, 0, 0);
}

/**
 * One colour per terrain, each editable or picked from a picture: press Pick, then click that terrain on the
 * canvas given to `watch`. `onChange` runs after any colour changes. Used by the New project dialog and Settings.
 */
function paletteEditor(initial, onChange) {
  const colors = { ...DETECT_COLORS, ...initial };
  let picking = null;
  let canvas = null;
  const inputs = {};
  const buttons = {};
  const element = h("div", { className: "palette-rows" });
  const stopPicking = () => {
    picking = null;
    for (const b of Object.values(buttons)) b.setAttribute("aria-pressed", "false");
    canvas?.classList.remove("picking");
  };
  for (const terrain of Object.keys(DETECT_COLORS)) {
    inputs[terrain] = h("input", {
      type: "color", value: colors[terrain], "aria-label": `${terrain} colour`,
      oninput: (e) => { colors[terrain] = e.target.value; onChange(); },
    });
    buttons[terrain] = h("button", {
      type: "button", className: "small",
      onclick: () => {
        const next = picking === terrain ? null : terrain;
        stopPicking();
        picking = next;
        if (next) { buttons[next].setAttribute("aria-pressed", "true"); canvas?.classList.add("picking"); }
      },
    }, "Pick");
    buttons[terrain].setAttribute("aria-pressed", "false");
    element.append(h("div", { className: "palette-row" }, h("span", { className: "name" }, terrain), inputs[terrain], buttons[terrain]));
  }
  return {
    element,
    colors,
    watch(pickCanvas) {
      canvas = pickCanvas;
      pickCanvas.addEventListener("click", (event) => {
        if (!picking) return;
        const box = pickCanvas.getBoundingClientRect();
        const x = Math.min(pickCanvas.width - 1, Math.floor(((event.clientX - box.left) / box.width) * pickCanvas.width));
        const y = Math.min(pickCanvas.height - 1, Math.floor(((event.clientY - box.top) / box.height) * pickCanvas.height));
        const [r, g, b] = pickCanvas.getContext("2d").getImageData(x, y, 1, 1).data;
        colors[picking] = hexOf(r, g, b);
        inputs[picking].value = colors[picking];
        stopPicking();
        onChange();
      });
    },
    /** Takes colours such as the server's suggestion ({water: "#rrggbb", ...}); terrains it lacks keep their colour. */
    apply(suggested) {
      for (const [terrain, input] of Object.entries(inputs)) {
        if (/^#[0-9a-f]{6}$/.test(suggested?.[terrain] ?? "")) { colors[terrain] = suggested[terrain]; input.value = colors[terrain]; }
      }
      onChange();
    },
    reset() {
      Object.assign(colors, DETECT_COLORS);
      for (const [terrain, input] of Object.entries(inputs)) input.value = colors[terrain];
      stopPicking();
    },
  };
}

/** A button that asks the server for colours the picture seems to use (`request` returns the promise) and applies them. */
function suggestButton(editor, request) {
  return h("button", {
    type: "button", className: "small",
    title: "Guess each terrain's colour from the colours that cover most of the picture; edit them afterwards",
    onclick: () => guard(async () => {
      const suggested = await request();
      if (!suggested || Object.keys(suggested).length === 0) { toast("No clear colours found in the picture."); return; }
      editor.apply(suggested);
    }),
  }, "Suggest colours");
}

/** Draws a picture (a File or Blob) onto `canvas`, at most 480 px on its longest side, so colours can be picked from it. */
async function drawPicture(canvas, blob) {
  const bitmap = await createImageBitmap(blob);
  const scale = Math.min(1, 480 / Math.max(bitmap.width, bitmap.height));
  canvas.width = Math.max(1, Math.round(bitmap.width * scale));
  canvas.height = Math.max(1, Math.round(bitmap.height * scale));
  canvas.getContext("2d", { willReadFrequently: true }).drawImage(bitmap, 0, 0, canvas.width, canvas.height);
}

/**
 * The upload half of the New project dialog: shows the picture and how it will be read, with the detail
 * and the colours the DM can change (press Pick, then click the picture). Returns what the form submits.
 */
function setupUploadTools(newForm) {
  let token = 0;
  const pickCanvas = $("#pick-canvas");
  const preview = debounce(async () => {
    const file = newForm.elements.map.files[0];
    if (!file) return;
    const detail = Number(newForm.elements.detail.value || 256);
    if (!Number.isInteger(detail) || detail < 16 || detail > 1024) return; // (typing; wait for a usable number)
    const mine = ++token;
    const form = new FormData();
    form.set("map", file);
    form.set("detail", String(detail));
    form.set("palette", JSON.stringify(paletteFor(editor.colors)));
    form.set("keep_rivers", String(newForm.elements.keep_rivers.checked));
    await guard(async () => {
      const terrain = await api("/map-preview", { method: "POST", form });
      if (mine === token && $("#new-dialog").open) paintTerrain($("#up-canvas"), terrain);
    });
  }, 250);
  const editor = paletteEditor({}, preview);
  editor.watch(pickCanvas);
  $("#palette-rows").replaceWith(editor.element);
  editor.element.id = "palette-rows";
  editor.element.before(suggestButton(editor, () => {
    if (!newForm.elements.map.files[0]) { toast("Choose a picture first."); return null; }
    const form = new FormData();
    form.set("map", newForm.elements.map.files[0]);
    return api("/map-palette", { method: "POST", form });
  }));
  newForm.elements.detail.addEventListener("input", preview);
  newForm.elements.keep_rivers.addEventListener("change", preview);
  newForm.elements.map.addEventListener("change", async () => {
    const file = newForm.elements.map.files[0];
    $("#upload-tools").hidden = !file;
    if (!file) return;
    try {
      await drawPicture(pickCanvas, file);
    } catch { /* the browser could not draw it; the server's reading below still shows */ }
    preview();
  });
  return {
    reset() {
      editor.reset();
      $("#upload-tools").hidden = true;
    },
    fields: () => ({
      detail: String(newForm.elements.detail.value || 256), palette: JSON.stringify(paletteFor(editor.colors)),
      keep_rivers: String(newForm.elements.keep_rivers.checked),
    }),
  };
}

/**
 * Settings: read the project's stored picture again with another detail or palette. Shows the picture beside
 * the terrain it would give; saving goes through the ordinary settings save (and its history guard).
 */
function pictureSection(c, draft) {
  const slug = S.slug;
  let token = 0;
  const detailInput = h("input", { name: "max_dimension", type: "number", min: 16, max: 1024, step: 1, required: true, value: draft.max_dimension ?? c.max_dimension });
  const pickCanvas = h("canvas", { width: 1, height: 1, "aria-label": "The stored picture; click a colour to pick it" });
  const readCanvas = h("canvas", { width: 1, height: 1, "aria-label": "The terrain it would be read as" });
  const riversInput = h("input", { name: "keep_rivers", type: "checkbox", checked: draft.keep_rivers ?? c.keep_rivers ?? false });
  const palette = JSON.parse(draft.palette ?? JSON.stringify(c.palette ?? {}));
  const ed = paletteEditor(palette, () => { draft.palette = JSON.stringify(paletteFor(ed.colors)); show(); });
  ed.watch(pickCanvas);
  const fold = section("settings-picture", "How the picture is read", [
    h("p", { className: "muted" }, "Re-read the stored picture with a finer or coarser grid, or other colours. Changing these redraws the terrain and regions and discards existing history. A new detail also clears hand-painted terrain and region names (their cells move); a new palette keeps them."),
    h("label", {}, "Detail (cells across the longest side)", detailInput),
    h("label", { className: "inline" }, riversInput, " Keep thin river lines when the picture is shrunk"),
    suggestButton(ed, () => api(`/projects/${slug}/map-palette`)),
    ed.element,
    h("div", { className: "upload-previews" },
      h("figure", {}, pickCanvas, h("figcaption", { className: "muted" }, "The stored picture")),
      h("figure", {}, readCanvas, h("figcaption", { className: "muted" }, "As the simulation would read it"))),
  ], { open: false });
  // (the picture and its reading are only fetched while the section is open, and only while this project is shown)
  const live = () => fold.open && slug === S.slug;
  const show = debounce(async () => {
    const detail = Number(detailInput.value);
    if (!live() || !Number.isInteger(detail) || detail < 16 || detail > 1024) return;
    const mine = ++token;
    await guard(async () => {
      const terrain = await api(`/projects/${slug}/map-reading`, { method: "POST", json: { detail, palette: paletteFor(ed.colors), keep_rivers: riversInput.checked } });
      if (mine === token && live()) paintTerrain(readCanvas, terrain);
    });
  }, 250);
  let loaded = false;
  const load = async () => {
    if (!live()) return;
    if (!loaded) {
      loaded = true;
      try {
        const response = await fetch(`/api/projects/${encodeURIComponent(slug)}/map`);
        if (response.ok) await drawPicture(pickCanvas, await response.blob());
      } catch { /* no picture to pick from; the colours can still be typed */ }
    }
    show();
  };
  detailInput.addEventListener("input", show);
  riversInput.addEventListener("change", show);
  fold.addEventListener("toggle", load);
  load();
  return fold;
}

// ---- projects ------------------------------------------------------------------------------------------------------------------

function setupProjectControls() {
  $("#project-select").addEventListener("change", (e) => guard(() => loadProject(e.target.value)));
  const newForm = $("#new-form");
  const generating = () => newForm.elements.source.value === "generate";
  const syncSource = () => {
    $("#source-upload").hidden = generating();
    $("#source-generate").hidden = !generating();
    newForm.elements.map.required = !generating();
  };
  const upload = setupUploadTools(newForm);
  let previewToken = 0;
  const previewMap = async () => {
    const token = ++previewToken;
    const body = {
      template: newForm.elements.template.value,
      width: Number(newForm.elements.width.value),
      height: Number(newForm.elements.height.value),
      seed: Number(newForm.elements.map_seed.value || newForm.elements.seed.value || 0),
    };
    await guard(async () => {
      const terrain = await api("/map-templates/preview", { method: "POST", json: body });
      if (token !== previewToken || !$("#new-dialog").open) return; // a newer preview, or the dialog closed
      const canvas = $("#gen-canvas");
      paintTerrain(canvas, terrain);
      canvas.hidden = false;
    });
  };
  for (const radio of newForm.elements.source) radio.addEventListener("change", syncSource);
  $("#gen-preview").addEventListener("click", previewMap);
  $("#gen-reroll").addEventListener("click", () => {
    newForm.elements.map_seed.value = String(Math.floor(Math.random() * 1_000_000));
    previewMap();
  });
  const open = () => { newForm.reset(); $("#gen-canvas").hidden = true; upload.reset(); syncSource(); $("#new-dialog").showModal(); };
  $("#new-project").addEventListener("click", open);
  $("#welcome-new").addEventListener("click", open);
  $("#new-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const data = new FormData(event.target);
    const name = String(data.get("name")).trim();
    const existing = new Set([...$("#project-select").options].map((o) => o.value));
    const base = slugify(name, 56) || "world";
    let slug = base;
    for (let n = 2; existing.has(slug); n++) slug = `${base}-${n}`;
    const form = new FormData();
    form.set("slug", slug);
    form.set("name", name);
    form.set("seed", String(data.get("seed")));
    form.set("target_cells_per_region", String(data.get("target")));
    if (data.get("source") === "generate") {
      form.set("template", String(data.get("template")));
      form.set("width", String(data.get("width")));
      form.set("height", String(data.get("height")));
      if (String(data.get("map_seed")).trim()) form.set("map_seed", String(data.get("map_seed")).trim());
    } else {
      form.set("map", data.get("map"));
      for (const [key, value] of Object.entries(upload.fields())) form.set(key, value);
    }
    $("#new-dialog").close();
    await guard(async () => {
      await api("/projects", { method: "POST", form });
      await loadProjectList(slug);
      toast(`Created ${name}.`);
    });
  });
  $("#delete-project").addEventListener("click", async () => {
    const name = S.summary.name;
    if (!(await ask(`Delete “${name}” and all its history? This cannot be undone.`, "Delete forever"))) return;
    const slug = S.slug;
    S.slug = null; // nothing (a pending picture preview) may fetch from the project while it is being deleted
    await guard(async () => {
      try {
        await api(`/projects/${slug}?confirm=${slug}`, { method: "DELETE" });
      } catch (error) {
        S.slug = slug;
        throw error;
      }
      await loadProjectList();
      toast(`Deleted ${name}.`);
    });
  });
  $("#simulate").addEventListener("click", async () => {
    if (!S.summary.peoples.length) {
      if (!(await ask("There are no peoples yet. Add 6 random peoples and simulate?", "Add and simulate"))) return;
      await mutate("/peoples/fill", { method: "POST", json: { count: 6 } });
    }
    await mutate("/simulate", { method: "POST" }, "History simulated.");
    selectTab("log");
  });
  $("#export-history").addEventListener("click", async () => {
    // fetched (not a plain link) so the access token header is sent when the server needs one
    const headers = {};
    const token = savedToken();
    if (token) headers.authorization = `Bearer ${token}`;
    const response = await fetch(`/api/projects/${encodeURIComponent(S.slug)}/export.md`, { headers });
    if (!response.ok) throw new ApiError(response.status, response.statusText);
    const url = URL.createObjectURL(await response.blob());
    const link = h("a", { href: url, download: `${S.slug}-history.md` });
    document.body.append(link);
    link.click();
    link.remove();
    URL.revokeObjectURL(url);
  });
  $("#print-history").addEventListener("click", async () => {
    // fetched (not a plain link) so the access token header is sent when the server needs one
    const headers = {};
    const token = savedToken();
    if (token) headers.authorization = `Bearer ${token}`;
    const response = await fetch(`/api/projects/${encodeURIComponent(S.slug)}/print.html`, { headers });
    if (!response.ok) throw new ApiError(response.status, response.statusText);
    const url = URL.createObjectURL(await response.blob());
    const page = window.open(url, "_blank");
    if (!page) toast("The browser blocked the print page; allow pop-ups for this site.", "error");
    setTimeout(() => URL.revokeObjectURL(url), 60_000);
  });
  $("#clear-history").addEventListener("click", async () => {
    if (!(await ask("Clear all history? The map, peoples and settings stay.", "Clear history"))) return;
    await mutate("/history", { method: "DELETE" }, "History cleared.");
  });
}

setupTabs();
setupLayout();
setupMapEvents();
setupZoom();
setupTimeline();
setupProjectControls();
guard(() => loadProjectList());
