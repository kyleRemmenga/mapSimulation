// Cartulary: the planet page. One world, shown twice from one set of data: a flat projection and a
// globe you can turn, both following the same timeline. No build step, no dependencies. All text
// from the server is inserted with textContent only.
import {
  EVENT_CATEGORIES, TERRAIN_COLORS, decodeRle, describeRelation, drawPlaceMark, drawScarMark, SCAR_LABELS, scarMarks, describeScar, formatYear, freezeFraction, hexToRgb, nextVariant,
  placeLabel, placeMark, usesVariant,
} from "./lib.js";
import { h, setChildren } from "./dom.js";
import { renderNotable, renderPeopleDetails } from "./details.js";
import { eventBadges, nameForm, openEventEditor, renderHand } from "./planet_edit.js";
import { openSetup } from "./planet_setup.js";
import { newZone, pickRegion, renderZone } from "./planet_zone.js";
import {
  colorOf, compareRows, filterEvents, labelSpots, legendFor, regionTints, scarTints, zoneTints,
  dragView, eventText, globePoint, globePosition, pack, paintFlat, paintGlobe, pixelLonLat, rasterPixel, variantNote,
} from "./planet_lib.js";

const $ = (selector) => document.querySelector(selector);
const SPIN_DEGREES_PER_SECOND = 14;
const LOG_SHOWN = 80;

const S = {
  slug: null,
  summary: null,
  width: 0,
  height: 0,
  regions: null, // Int32Array per raster pixel
  terrain: null, // Uint8Array per raster pixel
  regionInfo: [], // [{id, lat, lon, terrain, neighbors, ...}]
  terrainColors: [],
  world: null, // the state at S.time
  events: [],
  time: 0,
  selected: null,
  lon0: 20,
  lat0: 20,
  spinning: false,
  playing: 0, // token of the running playback loop (0 = stopped)
  flat: null, // the packed flat projection (also what the globe reads)
  dragging: null,
  colorBy: "people", // what the map's colours stand for: people, culture or faith
  detailId: null, // the people whose page is open (or null)
  detail: null,
  story: null, // {region, events, total}: the selected region's events up to the year shown
  notable: null, // the key figures and vassal ties at the year shown (loaded while that fold is open)
  relations: [], // the dealings between peoples at the year shown (loaded while that fold is open)
  ages: [],
  handKept: {}, // what the DM's hand form was left showing (it survives re-renders)
  zone: newZone(), // the dead-zone tool: while `zone.on`, a click on either view picks or drops a region
  freeze: null, variants: [], variant: null, // a frozen year, the variant numbers tried from it, and the one on the map (null = the real history)
  compare: null, // the last compare result (POST /compare), dropped on any change
  generation: 0, // bumped on every planet switch: late replies for another planet are dropped
};

// ---- small helpers --------------------------------------------------------------------------

function toast(message, kind = "info") {
  const el = h("div", { className: `toast ${kind === "error" ? "error" : ""}`, role: kind === "error" ? "alert" : "status" }, message);
  $("#toasts").append(el);
  setTimeout(() => el.remove(), kind === "error" ? 7000 : 3500);
}

async function api(path, { method = "GET", json } = {}) {
  const response = await fetch(`/api${path}`, {
    method,
    headers: json ? { "Content-Type": "application/json" } : {},
    body: json ? JSON.stringify(json) : undefined,
  });
  if (response.status === 204) return null;
  const body = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(typeof body.detail === "string" ? body.detail : `request failed (${response.status})`);
  return body;
}

async function guard(work) {
  try {
    return await work();
  } catch (error) {
    toast(error.message, "error");
    return undefined;
  }
}

const peopleName = (id) => S.world?.peoples[id]?.name ?? S.summary?.peoples.find((p) => p.id === id)?.name ?? id;
const regionName = (n) => S.regionInfo[n]?.name ?? `Region ${n}`;
const textOf = (event) => eventText(event.text, peopleName, regionName);

// ---- loading --------------------------------------------------------------------------------

async function refreshList(select = null) {
  const { planets } = await api("/planets");
  const picker = $("#planet-select");
  picker.replaceChildren(...planets.map((p) => h("option", { value: p.slug }, p.broken ? `${p.name} (unreadable)` : `${p.name} (${p.template}, ${p.peoples} peoples)`)));
  $("#empty").hidden = planets.length > 0;
  $("#planet-workspace").hidden = planets.length === 0;
  $("#delete-planet").hidden = planets.length === 0;
  $("#setup-planet").hidden = planets.length === 0;
  if (!planets.length) {
    S.slug = null;
    return;
  }
  const readable = planets.filter((p) => !p.broken); // (an unreadable one must not be the default)
  const target = select ?? (planets.some((p) => p.slug === S.slug) ? S.slug : (readable[0] ?? planets[0]).slug);
  picker.value = target;
  if (target !== S.slug) await loadPlanet(target);
}

async function loadPlanet(slug) {
  const generation = ++S.generation;
  stopPlaying();
  clearFreeze(); // (a frozen year and its variants belong to the planet and history they were made from)
  clearTimeout(scrubTimer);
  $("#status").textContent = "Loading…";
  let loaded;
  try {
    loaded = await Promise.all([
      api(`/planets/${slug}`), api(`/planets/${slug}/globe`), api(`/planets/${slug}/events`), api(`/planets/${slug}/eras`),
    ]);
  } catch (error) {
    if (generation === S.generation) $("#status").textContent = "";
    throw error;
  }
  const [summary, globe, events, eras] = loaded;
  if (generation !== S.generation) return;
  const sameplanet = S.summary?.slug === slug; // (a reload keeps the filters; another planet resets them)
  S.slug = slug;
  S.handKept = {}; // (a year typed for another planet means nothing here)
  S.zone = newZone();
  S.detail = null;
  S.story = null;
  if (!sameplanet) {
    S.detailId = null;
    $("#details-dialog").close(); // (another planet's page must not stay open over this one)
  }
  S.world = null; // (the old world's owners must not be read against the new planet's regions)
  S.summary = summary;
  S.width = globe.width;
  S.height = globe.height;
  S.regions = decodeRle(globe.region_rle, globe.width * globe.height);
  S.terrain = Uint8Array.from(decodeRle(globe.terrain_rle, globe.width * globe.height));
  S.regionInfo = globe.regions;
  S.terrainColors = globe.legend.map((name) => hexToRgb(TERRAIN_COLORS[name]));
  S.events = events.events;
  S.eventsTruncated = events.truncated;
  S.ages = eras.eras;
  renderAges();
  S.relations = [];
  S.notable = null;
  renderRelations();
  $("#notable").replaceChildren();
  fillChoices(summary, sameplanet);
  $("#export-link").href = `/api/planets/${encodeURIComponent(slug)}/export.md`;
  $("#print-link").href = `/api/planets/${encodeURIComponent(slug)}/print.html`;
  $("#export-link").hidden = false;
  $("#print-link").hidden = false;
  // (a reload of the same planet keeps the selected region; another planet starts with none)
  S.selected = sameplanet && S.selected !== null && S.selected < globe.regions.length ? S.selected : null;
  const slider = $("#time");
  slider.min = String(summary.start_year);
  slider.max = String(summary.end_year);
  S.time = summary.end_year;
  slider.value = String(S.time);
  $("#flat").width = globe.width;
  $("#flat").height = globe.height;
  $("#flat-overlay").width = globe.width;
  $("#flat-overlay").height = globe.height;
  await loadWorld();
  if (generation !== S.generation) return;
  $("#status").textContent = `${summary.region_count} regions, ${summary.cells.toLocaleString()} cells, ${summary.event_count} events`;
  render();
}

async function loadWorld() {
  const generation = S.generation;
  const time = S.time;
  const { freeze, variant } = { freeze: S.freeze, variant: S.variant };
  const world = usesVariant(freeze, variant, time)
    ? await api(`/planets/${S.slug}/variant-state`, { method: "POST", json: { from_time: freeze, variant, time } })
    : await api(`/planets/${S.slug}/state?time=${time}`);
  if (generation !== S.generation || time !== S.time || freeze !== S.freeze || variant !== S.variant) return false; // superseded: keep the newer one
  S.world = world;
  return true;
}

// ---- drawing --------------------------------------------------------------------------------

function tints() {
  const owned = regionTints(S.world, S.colorBy);
  const withScars = $("#show-scars").checked ? { ...owned, ...scarTints(S.world?.scars) } : owned;
  return S.zone.on ? { ...withScars, ...zoneTints(S.zone.regions) } : withScars; // (regions picked for a dead zone)
}

/** The key to the scar symbols, drawn with the same code as the markers on the views. */
function renderScarKey() {
  const swatch = (kind) => {
    const canvas = h("canvas", { className: "key-mark", width: 26, height: 26, "aria-hidden": "true" });
    drawScarMark(canvas.getContext("2d"), kind, 13, 13, 6);
    return canvas;
  };
  $("#scar-key").replaceChildren(...["lake", "rich", "dead"].map((kind) => h("span", { className: "legend-item" }, swatch(kind), SCAR_LABELS[kind])));
  $("#scar-key").hidden = !$("#show-scars").checked;
}

function renderLegend() {
  renderScarKey();
  const entries = legendFor(S.world, S.colorBy);
  $("#legend").replaceChildren(...entries.map((g) =>
    h("span", {}, h("span", { className: "swatch", style: `background:${g.color}` }), `${g.name} (${g.regions})`)));
}

function repaintFlat() {
  S.flat = paintFlat(S.width, S.height, S.regions, S.terrain, S.terrainColors, tints(), {
    selected: S.selected,
    borders: $("#show-borders").checked,
    ties: $("#show-ties").checked ? S.world?.vassals ?? [] : [],
    owners: S.world?.owners ?? [],
  });
  const ctx = $("#flat").getContext("2d");
  const image = ctx.createImageData(S.width, S.height);
  new Uint32Array(image.data.buffer).set(S.flat);
  ctx.putImageData(image, 0, 0);
}

/** The scar symbol of each scarred region (a crater lake, rich ore), where `at(info)` gives a position (or null). */
function drawScars(ctx, at, radius) {
  if (!$("#show-scars").checked) return;
  for (const { region, kind } of scarMarks(S.world?.scars)) {
    const info = S.regionInfo[region];
    const spot = info ? at(info) : null;
    if (spot) drawScarMark(ctx, kind, spot[0], spot[1], radius);
  }
}

/** The mark of each region's most important place, on a canvas where `at(info)` gives a position (or null). */
function drawPlaces(ctx, at, radius) {
  if (!$("#show-places").checked || !S.world?.places) return;
  for (const [region, places] of Object.entries(S.world.places)) {
    const mark = placeMark(places);
    const info = S.regionInfo[Number(region)];
    if (!mark || !info) continue;
    const spot = at(info);
    if (spot) drawPlaceMark(ctx, mark.kind, mark.ruin, spot[0], spot[1], radius);
  }
}

/**
 * Region names (and the name of its most important place, when it has one) written on a view.
 * `at(info)` gives a position on the canvas or null (far side); `fontPx` sets the type, and labels
 * that would overlap a bigger region's are left out, so zooming the view in by turning shows more.
 */
function drawNames(ctx, at, fontPx) {
  if (!$("#show-names").checked) return;
  const showPlaces = $("#show-places").checked;
  const candidates = [];
  for (const info of S.regionInfo) {
    const spot = at(info);
    if (!spot) continue;
    const place = showPlaces && S.world?.places ? placeLabel(S.world.places[String(info.id)]) : "";
    candidates.push({ id: info.id, x: spot[0], y: spot[1] + fontPx, lines: place ? [info.name, place] : [info.name], weight: info.cells });
  }
  ctx.save();
  ctx.font = `${fontPx}px sans-serif`;
  ctx.textAlign = "center";
  ctx.textBaseline = "middle";
  ctx.lineJoin = "round";
  ctx.lineWidth = Math.max(2, fontPx / 3);
  for (const label of labelSpots(candidates, fontPx * 0.55, fontPx * 1.15)) {
    label.lines.forEach((line, i) => {
      const y = label.y + (i - (label.lines.length - 1) / 2) * fontPx * 1.15;
      ctx.strokeStyle = "rgba(0,0,0,.75)";
      ctx.strokeText(line, label.x, y);
      ctx.fillStyle = i === 0 ? "#fff" : "#f3d98b";
      ctx.fillText(line, label.x, y);
    });
  }
  ctx.restore();
}

function drawGlobe() {
  const canvas = $("#globe");
  const size = canvas.width;
  const ctx = canvas.getContext("2d");
  if (!S.globeImage || S.globeImage.width !== size) S.globeImage = ctx.createImageData(size, size);
  paintGlobe(S.flat, S.width, S.height, size, S.lon0, S.lat0, new Uint32Array(S.globeImage.data.buffer), pack([14, 18, 28]));
  ctx.putImageData(S.globeImage, 0, 0);
  // the rim, and a ring on the selected region when it faces us
  ctx.strokeStyle = "rgba(255,255,255,.25)";
  ctx.lineWidth = 2;
  ctx.beginPath();
  ctx.arc(size / 2, size / 2, size / 2 - 1, 0, Math.PI * 2);
  ctx.stroke();
  drawPlaces(ctx, (info) => globePosition(info.lon, info.lat, size, S.lon0, S.lat0), size / 90);
  drawScars(ctx, (info) => globePosition(info.lon, info.lat, size, S.lon0, S.lat0), size / 90);
  // (only the middle of the disc: names near the rim are squashed and unreadable)
  drawNames(ctx, (info) => {
    const spot = globePosition(info.lon, info.lat, size, S.lon0, S.lat0);
    return spot && Math.hypot(spot[0] - size / 2, spot[1] - size / 2) < size * 0.4 ? spot : null;
  }, Math.max(9, size / 40));
  const info = S.selected === null ? null : S.regionInfo[S.selected];
  if (info) {
    const at = globePosition(info.lon, info.lat, size, S.lon0, S.lat0);
    if (at) ring(ctx, at[0], at[1], size / 40);
  }
}

function ring(ctx, x, y, radius) {
  ctx.lineWidth = 3;
  ctx.strokeStyle = "rgba(0,0,0,.7)";
  ctx.beginPath();
  ctx.arc(x, y, radius, 0, Math.PI * 2);
  ctx.stroke();
  ctx.lineWidth = 1.5;
  ctx.strokeStyle = "#ffffff";
  ctx.stroke();
}

function drawFlatOverlay() {
  const canvas = $("#flat-overlay");
  const ctx = canvas.getContext("2d");
  ctx.clearRect(0, 0, canvas.width, canvas.height);
  const toPixel = ([lon, lat]) => {
    const { col, row } = rasterPixel(lon, lat, S.width, S.height);
    return [col + 0.5, row + 0.5];
  };
  // the edge of what the globe shows, as a line on the projection
  ctx.lineWidth = 2;
  ctx.strokeStyle = "rgba(255,255,255,.85)";
  ctx.setLineDash([6, 4]);
  ctx.beginPath();
  let previous = null;
  for (let step = 0; step <= 120; step++) {
    const angle = (step / 120) * Math.PI * 2;
    const spot = globePoint(50 + 50 * Math.cos(angle) * 0.9999, 50 + 50 * Math.sin(angle) * 0.9999, 100, S.lon0, S.lat0);
    if (!spot) continue;
    const [x, y] = toPixel(spot);
    if (previous && Math.abs(x - previous[0]) < S.width / 2) ctx.lineTo(x, y);
    else ctx.moveTo(x, y);
    previous = [x, y];
  }
  ctx.stroke();
  ctx.setLineDash([]);
  drawPlaces(ctx, (info) => toPixel([info.lon, info.lat]), S.width / 190);
  drawScars(ctx, (info) => toPixel([info.lon, info.lat]), S.width / 190);
  drawNames(ctx, (info) => toPixel([info.lon, info.lat]), Math.max(9, S.width / 70));
  const [cx, cy] = toPixel([S.lon0, S.lat0]);
  ring(ctx, cx, cy, 5);
  const info = S.selected === null ? null : S.regionInfo[S.selected];
  if (info) {
    const [x, y] = toPixel([info.lon, info.lat]);
    ring(ctx, x, y, 9);
  }
}

function render() {
  if (!S.world) return;
  repaintFlat();
  drawGlobe();
  drawFlatOverlay();
  renderTimeline();
  renderPeoples();
  renderRegion();
  renderHand($("#hand"), editing());
  renderZone($("#zone"), { ...editing(), zone: S.zone, redraw: render });
  renderLog();
  renderLegend();
  if (!S.playing) refreshReadings();
}

/** Reload what is read from the server for the year shown (skipped frame by frame while playing). */
function refreshReadings() {
  loadRelations();
  loadNotable();
  loadDetails();
  loadStory();
}

/** What the editing module needs of the page. */
function editing() {
  return {
    api, guard, toast, kept: S.handKept, reload,
    summary: () => S.summary, world: () => S.world, selected: () => S.selected, time: () => S.time,
    regionName, textOf,
  };
}

/** Reload the planet after the server changed it, staying at the year being looked at. */
async function reload() {
  const { time, slug, selected } = { time: S.time, slug: S.slug, selected: S.selected };
  S.slug = null; // (so the list reloads the planet)
  await refreshList(slug);
  S.selected = selected !== null && selected < S.regionInfo.length ? selected : null;
  S.time = Math.min(S.summary.end_year, Math.max(S.summary.start_year, time));
  $("#time").value = String(S.time);
  if (await loadWorld()) render();
}

function renderTimeline() {
  $("#year").textContent = formatYear(S.time);
  renderVariants();
}

// ---- freezing a year and trying other futures from it ------------------------------------------

function clearFreeze() {
  S.freeze = null;
  S.variants = [];
  S.variant = null;
  S.compare = null;
  if (S.summary) renderVariants();
}

/** Show the variants strip and the freeze mark (hidden when nothing is frozen). */
function renderVariants() {
  const strip = $("#variants");
  const tick = $("#freeze-tick");
  const frozen = S.freeze !== null;
  const fraction = frozen && S.summary ? freezeFraction(S.freeze, S.summary.start_year, S.summary.end_year) : null;
  tick.hidden = fraction === null;
  if (fraction !== null) tick.style.left = `calc(${fraction * 100}% + ${(0.5 - fraction) * 16}px)`;
  $("#freeze").textContent = frozen ? "Unfreeze" : "Freeze here";
  strip.hidden = !frozen;
  if (!frozen) return;
  const choice = (label, value) => {
    const b = h("button", { type: "button", onclick: () => chooseVariant(value) }, label);
    b.setAttribute("aria-pressed", String(S.variant === value));
    return b;
  };
  const onVariant = usesVariant(S.freeze, S.variant, S.time);
  setChildren(strip,
    choice("Original", null),
    ...S.variants.map((v) => choice(`V${v}`, v)),
    h("button", { type: "button", onclick: () => chooseVariant(nextVariant(S.variants)) }, "+ New variant"),
    S.variant === null ? null : h("button", { type: "button", onclick: keepVariant }, "Keep this variant"),
    h("span", { className: "muted variant-note" }, variantNote(S.freeze, S.variant, S.time, onVariant ? S.world?.stats : null)),
  );
}

async function chooseVariant(variant) {
  stopPlaying();
  const before = { variant: S.variant, variants: [...S.variants] };
  if (variant !== null && !S.variants.includes(variant)) S.variants.push(variant);
  S.variant = variant;
  renderVariants();
  const slug = S.slug;
  const ok = await guard(async () => {
    const loaded = await loadWorld();
    if (loaded) render();
    return true;
  });
  if (ok === undefined && slug === S.slug && S.variant === variant) { // (the request failed: the map still shows the old world)
    S.variant = before.variant;
    S.variants = before.variants;
  }
  if (slug === S.slug) renderVariants();
}

async function keepVariant() {
  if (S.variant === null) return;
  const { freeze, variant, slug } = S;
  if (!window.confirm(`Keep variant ${variant} as the real history from ${formatYear(freeze)}? The current future is replaced.`)) return;
  stopPlaying();
  await guard(async () => {
    await api(`/planets/${slug}/reroll`, { method: "POST", json: { from_time: freeze, variant } });
    toast(`Kept variant ${variant}.`);
    await reload(); // (clears the freeze: the history it was made from is gone)
  });
}

// ---- comparing whole timelines ---------------------------------------------------------------

function renderCompare() {
  const body = $("#compare-body");
  const result = S.compare;
  $("#compare-keep").hidden = !result;
  if (!result) { setChildren(body); return; }
  const cell = (text, changed = false) => h("td", { className: changed ? "changed" : "" }, text);
  setChildren(body,
    h("table", { className: "compare" },
      h("thead", {}, h("tr", {}, h("th", {}, ""), h("th", {}, "Now"), h("th", {}, `Variant ${result.variant}`))),
      h("tbody", {}, ...compareRows(result).map((r) =>
        h("tr", {}, h("th", { scope: "row" }, r.label), cell(r.now), cell(r.other, r.changed))))),
    result.warnings ? h("p", { className: "muted" }, `${result.warnings} pinned event${result.warnings === 1 ? "" : "s"} could not happen in the other timeline.`) : null);
}

async function runCompare() {
  const variant = Math.trunc(Number($("#compare-variant").value)) || 0;
  const slug = S.slug;
  S.compare = null;
  renderCompare();
  $("#compare-run").disabled = true;
  try {
    await guard(async () => {
      const result = await api(`/planets/${slug}/compare`, { method: "POST", json: { variant } });
      if (slug !== S.slug) return;
      S.compare = result;
      renderCompare();
    });
  } finally {
    $("#compare-run").disabled = false;
  }
}

async function keepOtherTimeline() {
  if (!S.compare) return;
  const { variant, from_time: from } = S.compare;
  const slug = S.slug;
  if (!window.confirm("Replace this history with the other timeline? Pinned and written events are kept.")) return;
  stopPlaying();
  await guard(async () => {
    await api(`/planets/${slug}/reroll`, { method: "POST", json: { from_time: from, variant } });
    $("#compare-dialog").close();
    toast("Now following the other timeline.");
    await reload();
  });
}

function renderPeoples() {
  const rows = Object.entries(S.world.peoples)
    .map(([id, p]) => ({ id, ...p }))
    .sort((a, b) => b.regions - a.regions || a.name.localeCompare(b.name));
  const ties = new Map((S.world.vassals ?? []).map((v) => [v.vassal, v.suzerain]));
  $("#peoples").replaceChildren(...rows.map((p) =>
    h("div", { className: `people-row ${p.alive ? "" : "dead"}` },
      h("span", { className: "name" }, h("span", { className: "swatch", style: `background:${colorOf(S.world, p.id, S.colorBy)}` }),
        h("button", { type: "button", className: "link", title: "Open this people's story", onclick: () => openPeople(p.id) }, p.name),
        ties.has(p.id) ? ` (vassal of ${peopleName(ties.get(p.id))})` : ""),
      h("span", { className: "stats" }, p.alive ? `${p.regions} regions, ${p.population.toLocaleString()}` : "gone"))));
}

/** The rename form, kept between playback frames so a half-typed name and the fold survive them. */
function renameBox(info) {
  const key = `${S.slug}:${info.id}:${info.name}`;
  if (S.nameBox?.key !== key) {
    S.nameBox = { key, el: h("details", {}, h("summary", {}, "Rename this region"), nameForm(info, editing())) };
  }
  return S.nameBox.el;
}

function renderRegion() {
  const panel = $("#region");
  if (S.selected === null) {
    panel.replaceChildren(h("p", { className: "muted" }, "Click a region on either view."));
    $("#centre").disabled = true;
    return;
  }
  $("#centre").disabled = false;
  const info = S.regionInfo[S.selected];
  const owner = S.world.owners[S.selected];
  const ownerName = owner ? peopleName(owner) : "Nobody";
  const ruined = S.world.ruined?.[String(S.selected)];
  const scar = S.world.scars?.[String(S.selected)];
  const places = S.world.places?.[String(S.selected)] ?? [];
  const story = S.story && S.story.region === S.selected && S.story.time === S.time ? S.story : null;
  const touching = story ? story.events.slice(-8).reverse() : S.events.filter((e) => e.region === S.selected && e.time <= S.time).slice(-6).reverse();
  const parts = [
    h("p", {}, h("strong", {}, regionName(info.id)), ` · ${info.terrain}${info.coastal ? ", coastal" : ""} · ${info.cells} cells · ${info.lat.toFixed(1)}°, ${info.lon.toFixed(1)}°`),
    renameBox(info),
    h("p", {}, "Held by ", h("strong", {}, ownerName), ruined ? `. In ruins until ${formatYear(ruined)}.` : "."),
    scar ? h("p", { className: "muted" }, describeScar(scar, regionName, info.id).lines.join(" · ")) : null,
    placeLabel(places) ? h("p", {}, `Known for ${placeLabel(places)}${places.length > 1 ? ` and ${places.length - 1} more place${places.length > 2 ? "s" : ""}` : ""}.`) : null,
    h("div", {}, h("em", {}, "Borders"), ...info.neighbors.map((n) => h("div", { className: "neighbour-row" },
      h("button", { type: "button", onclick: () => select(n, true) }, regionName(n)),
      h("span", { className: "muted" }, S.world.owners[n] ? peopleName(S.world.owners[n]) : "unclaimed")))),
    touching.length ? h("div", {}, h("em", {}, "Recent here"), ...touching.map((e) => h("div", { className: "story-row" }, `${formatYear(e.time)}: ${story ? e.rendered : textOf(e)}`))) : null,
    story && story.total > touching.length ? h("details", {}, h("summary", {}, `Its whole story (${story.total} events)`),
      ...story.events.map((e) => h("div", { className: "story-row" }, `${formatYear(e.time)}: ${e.rendered}`))) : null,
  ];
  // (a bare null would be shown as the text "null": leave the entries that are not wanted out)
  panel.replaceChildren(...parts.filter((part) => part !== null));
}

function renderLog() {
  const pinnedOnly = $("#log-pinned").checked; // (the DM's own facts, however long ago)
  const filtered = filterEvents(S.events, { category: $("#log-kind").value, person: $("#log-people").value });
  const shown = filtered.filter((e) => e.time <= S.time && (!pinnedOnly || e.pinned || e.warning)).slice(-LOG_SHOWN).reverse();
  const note = S.eventsTruncated ? [h("p", { className: "muted" }, "Only the earliest events are listed; later ones are not shown here.")] : [];
  $("#log").replaceChildren(...note, ...(shown.length ? shown.map((e) =>
    h("div", { className: `event-row kind-${e.kind}`, tabindex: "0", role: "button", onclick: () => focusEvent(e), onkeydown: (k) => { if (k.key === "Enter" && k.target === k.currentTarget) focusEvent(e); } },
      h("span", { className: "when" }, formatYear(e.time)),
      h("span", { className: "what" }, textOf(e), " ", ...eventBadges(e).map((b) => h("span", { className: `badge ${e.warning ? "warn" : b === "yours" ? "yours" : ""}` }, b))),
      h("button", { type: "button", className: "edit", onclick: (click) => { click.stopPropagation(); openEventEditor($("#edit-dialog"), e, editing()); } }, "Edit"))) : [h("p", { className: "muted" }, "Nothing has happened yet.")]));
}

// ---- interaction ----------------------------------------------------------------------------

function select(region, faceIt = false) {
  if (S.zone.on && !faceIt) { // (picking regions for a dead zone: a click on the map picks, it does not select)
    pickRegion(S.zone, region);
    render();
    return;
  }
  S.selected = region;
  if (faceIt && region !== null) face(region);
  render();
}

function face(region) {
  const info = S.regionInfo[region];
  if (info) [S.lon0, S.lat0] = [info.lon, Math.max(-85, Math.min(85, info.lat))];
}

function focusEvent(event) {
  if (event.region !== null && event.region !== undefined) select(event.region, true);
}

function regionAt(col, row) {
  const region = S.regions[row * S.width + col];
  return region >= 0 ? region : null;
}

function hoverText(col, row) {
  const [lon, lat] = pixelLonLat(col, row, S.width, S.height);
  const region = regionAt(col, row);
  const where = `${Math.abs(lat).toFixed(1)}°${lat >= 0 ? "N" : "S"} ${Math.abs(lon).toFixed(1)}°${lon >= 0 ? "E" : "W"}`;
  if (region === null) return `${where} · open water`;
  const owner = S.world?.owners[region];
  return `${where} · ${regionName(region)} (${S.regionInfo[region].terrain}) · ${owner ? peopleName(owner) : "unclaimed"}`;
}

function setupFlat() {
  const canvas = $("#flat");
  const pixel = (event) => {
    const rect = canvas.getBoundingClientRect();
    return {
      col: Math.max(0, Math.min(S.width - 1, Math.floor(((event.clientX - rect.left) / rect.width) * S.width))),
      row: Math.max(0, Math.min(S.height - 1, Math.floor(((event.clientY - rect.top) / rect.height) * S.height))),
    };
  };
  canvas.addEventListener("pointermove", (event) => {
    if (!S.world) return;
    const { col, row } = pixel(event);
    $("#flat-hover").textContent = hoverText(col, row);
  });
  canvas.addEventListener("pointerleave", () => { $("#flat-hover").textContent = " "; });
  canvas.addEventListener("click", (event) => {
    if (!S.world) return;
    const { col, row } = pixel(event);
    select(regionAt(col, row));
  });
}

function setupGlobe() {
  const canvas = $("#globe");
  const local = (event) => {
    const rect = canvas.getBoundingClientRect();
    const size = canvas.width;
    return { x: ((event.clientX - rect.left) / rect.width) * size, y: ((event.clientY - rect.top) / rect.height) * size };
  };
  const under = (event) => {
    const { x, y } = local(event);
    const spot = globePoint(x, y, canvas.width, S.lon0, S.lat0);
    if (!spot) return null;
    const { col, row } = rasterPixel(spot[0], spot[1], S.width, S.height);
    return { col, row };
  };
  const stopDragging = () => { S.dragging = null; canvas.classList.remove("dragging"); };
  canvas.addEventListener("pointerdown", (event) => {
    if (!S.world || event.button !== 0) return;
    canvas.setPointerCapture(event.pointerId);
    // (a click is resolved from where it began, however much the pointer jittered)
    S.dragging = { ...local(event), moved: 0, lon0: S.lon0, lat0: S.lat0, start: under(event) };
    canvas.classList.add("dragging");
  });
  canvas.addEventListener("pointermove", (event) => {
    if (!S.world) return;
    if (S.dragging) {
      const now = local(event);
      const dx = now.x - S.dragging.x;
      const dy = now.y - S.dragging.y;
      S.dragging.moved = Math.max(S.dragging.moved, Math.hypot(dx, dy));
      if (S.dragging.moved >= 4) { // (less than that is a click that shook a little: the view stays)
        [S.lon0, S.lat0] = dragView(S.dragging.lon0, S.dragging.lat0, dx, dy, canvas.width);
        drawGlobe();
        drawFlatOverlay();
      }
      return;
    }
    const cell = under(event);
    $("#globe-hover").textContent = cell ? hoverText(cell.col, cell.row) : " ";
  });
  canvas.addEventListener("pointerup", () => {
    if (!S.dragging) return;
    const { moved, start } = S.dragging;
    stopDragging();
    if (moved < 4 && start) select(regionAt(start.col, start.row));
  });
  canvas.addEventListener("pointercancel", stopDragging);
  canvas.addEventListener("lostpointercapture", stopDragging);
  canvas.addEventListener("pointerleave", () => { if (!S.dragging) $("#globe-hover").textContent = " "; });
  canvas.addEventListener("keydown", (event) => {
    if (event.key === "Enter" || event.key === " ") { // select the region at the middle of the view
      event.preventDefault();
      const spot = globePoint(canvas.width / 2, canvas.height / 2, canvas.width, S.lon0, S.lat0);
      if (spot && S.world) {
        const { col, row } = rasterPixel(spot[0], spot[1], S.width, S.height);
        select(regionAt(col, row));
      }
      return;
    }
    const step = 10;
    const moves = { ArrowLeft: [-step, 0], ArrowRight: [step, 0], ArrowUp: [0, step], ArrowDown: [0, -step] };
    const move = moves[event.key];
    if (!move) return;
    event.preventDefault();
    S.lon0 = ((((S.lon0 + move[0] + 180) % 360) + 360) % 360) - 180;
    S.lat0 = Math.max(-89, Math.min(89, S.lat0 + move[1]));
    drawGlobe();
    drawFlatOverlay();
  });
}

// ---- time -----------------------------------------------------------------------------------

function stopPlaying() {
  S.playing = 0;
  $("#play").textContent = "Play";
  $("#play").setAttribute("aria-pressed", "false");
}

async function playFrom() {
  const token = (S.playing = (S.playing % 1e9) + 1);
  $("#play").textContent = "Pause";
  $("#play").setAttribute("aria-pressed", "true");
  const { start_year: start, end_year: end } = S.summary;
  if (S.time >= end) S.time = start;
  while (S.playing === token) {
    const step = ((end - start) / 240) * Number($("#speed").value); // (the speed can change mid-play)
    S.time = Math.min(end, S.time + step);
    $("#time").value = String(S.time);
    const ok = await guard(loadWorld);
    if (S.playing !== token) return;
    if (ok) render();
    if (S.time >= end) break;
    await new Promise((resolve) => setTimeout(resolve, 90));
  }
  if (S.playing === token) {
    stopPlaying();
    refreshReadings(); // (playback skips them frame by frame; show the year it stopped at)
  }
}

let scrubTimer = null;
function scrub() {
  stopPlaying();
  S.time = Number($("#time").value);
  renderTimeline();
  clearTimeout(scrubTimer);
  scrubTimer = setTimeout(async () => {
    if (await guard(loadWorld)) render();
  }, 60);
}

let lastFrame = 0;
function spinLoop(now) {
  if (!S.spinning) return; // (the loop only runs while the globe spins)
  if (S.world && !S.dragging) {
    const seconds = Math.min(0.1, (now - lastFrame) / 1000);
    S.lon0 = ((((S.lon0 + SPIN_DEGREES_PER_SECOND * seconds + 180) % 360) + 360) % 360) - 180;
    drawGlobe();
    drawFlatOverlay();
  }
  lastFrame = now;
  requestAnimationFrame(spinLoop);
}

// ---- new planet, delete ---------------------------------------------------------------------

function slugOf(name) {
  return name.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-+|-+$/g, "").slice(0, 40) || "planet";
}

async function createPlanet(form) {
  const data = new FormData(form);
  const name = String(data.get("name")).trim();
  const years = Number(data.get("years"));
  const existing = new Set([...$("#planet-select").options].map((o) => o.value));
  let slug = slugOf(name);
  for (let n = 2; existing.has(slug); n++) slug = `${slugOf(name)}-${n}`;
  $("#status").textContent = "Simulating…";
  const submit = $("#new-form button[type=\"submit\"]");
  submit.disabled = true;
  const made = await guard(() => api("/planets", {
    method: "POST",
    json: {
      slug, name, template: data.get("template"), seed: Number(data.get("seed")),
      frequency: Number(data.get("frequency")), peoples: Number(data.get("peoples")), end_year: years,
    },
  }));
  $("#status").textContent = "";
  submit.disabled = false;
  if (!made) return;
  S.slug = null;
  await refreshList(slug);
  toast(`${name} is ready.`);
}

// ---- the new-planet preview ---------------------------------------------------------------------

const P = { token: 0, timer: null, world: null, lon0: 20, lat0: 20, drag: null, flat: null };

function previewSettings() {
  const form = $("#new-form");
  return {
    template: form.elements.template.value,
    seed: Number(form.elements.seed.value),
    frequency: Number(form.elements.frequency.value),
  };
}

function paintPreviewGlobe() {
  if (!P.flat) return;
  const canvas = $("#preview-globe");
  const ctx = canvas.getContext("2d");
  const image = ctx.createImageData(canvas.width, canvas.height);
  paintGlobe(P.flat, P.world.width, P.world.height, canvas.width, P.lon0, P.lat0, new Uint32Array(image.data.buffer), pack([14, 18, 28]));
  ctx.putImageData(image, 0, 0);
}

async function refreshPreview() {
  const settings = previewSettings();
  const valid = Number.isInteger(settings.seed) && settings.seed >= 0 && Number.isInteger(settings.frequency)
    && settings.frequency >= 4 && settings.frequency <= 48;
  if (!valid) return; // (still typing: wait for a usable number)
  const mine = ++P.token;
  $("#preview-info").textContent = "Making a preview…";
  const world = await guard(() => api("/planets/preview", { method: "POST", json: settings }));
  if (!world || mine !== P.token || !$("#new-dialog").open) return;
  const total = world.width * world.height;
  const regions = decodeRle(world.region_rle, total);
  const terrain = Uint8Array.from(decodeRle(world.terrain_rle, total));
  const colors = world.legend.map((name) => hexToRgb(TERRAIN_COLORS[name]));
  P.world = world;
  P.flat = paintFlat(world.width, world.height, regions, terrain, colors, {}, { borders: true });
  const flat = $("#preview-flat");
  const ctx = flat.getContext("2d");
  const image = ctx.createImageData(world.width, world.height);
  new Uint32Array(image.data.buffer).set(P.flat);
  ctx.putImageData(image, 0, 0);
  paintPreviewGlobe();
  const land = Math.round((world.land_cells / world.cells) * 100);
  $("#preview-info").textContent = `${world.cells.toLocaleString()} cells · ${land}% land · ${world.landmasses} landmasses · ${world.region_count} regions`;
}

const previewSoon = () => { clearTimeout(P.timer); P.timer = setTimeout(refreshPreview, 250); };

function setupPreview() {
  const form = $("#new-form");
  for (const name of ["template", "seed", "frequency"]) {
    form.elements[name].addEventListener("input", previewSoon);
    form.elements[name].addEventListener("change", previewSoon);
  }
  $("#reroll-seed").addEventListener("click", () => {
    form.elements.seed.value = String(Math.floor(Math.random() * 100000));
    refreshPreview();
  });
  const globe = $("#preview-globe");
  globe.addEventListener("pointerdown", (event) => {
    if (event.button !== 0) return;
    globe.setPointerCapture(event.pointerId);
    P.drag = { x: event.clientX, y: event.clientY, lon0: P.lon0, lat0: P.lat0 };
  });
  globe.addEventListener("pointermove", (event) => {
    if (!P.drag) return;
    const scale = globe.width / globe.getBoundingClientRect().width;
    [P.lon0, P.lat0] = dragView(P.drag.lon0, P.drag.lat0, (event.clientX - P.drag.x) * scale, (event.clientY - P.drag.y) * scale, globe.width);
    paintPreviewGlobe();
  });
  for (const type of ["pointerup", "pointercancel", "lostpointercapture"]) globe.addEventListener(type, () => { P.drag = null; });
}

/** The people and kind choices of the filters, for the planet just loaded (their choice is kept if it still exists). */
function fillChoices(summary, keepChoices) {
  const fill = (select, options, first) => {
    const keep = keepChoices ? select.value : "";
    select.replaceChildren(h("option", { value: "" }, first), ...options.map(([value, label]) => h("option", { value }, label)));
    if (options.some(([value]) => value === keep)) select.value = keep;
  };
  const peoples = summary.peoples.map((p) => [p.id, p.name]);
  fill($("#log-people"), peoples, "everyone");
  fill($("#relations-people"), peoples, "everyone");
  fill($("#log-kind"), EVENT_CATEGORIES.map((c) => [c.id, c.label]), "all");
}

// ---- a people's story and a region's story ---------------------------------------------------

function openPeople(id) {
  stopPlaying(); // (a page shown over a running playback would stay at the year it opened in)
  S.detailId = id;
  S.detail = null;
  $("#details-dialog").showModal();
  renderDetails();
  loadDetails();
}

async function loadDetails() {
  if (!S.slug || !S.world || S.detailId === null || !$("#details-dialog").open) return;
  const { generation, time, id } = { generation: S.generation, time: S.time, id: S.detailId };
  const body = await guard(() => api(`/planets/${S.slug}/peoples/${encodeURIComponent(id)}/details?time=${time}`));
  if (!body || generation !== S.generation || id !== S.detailId || time !== S.time) return; // (superseded)
  S.detail = body;
  renderDetails();
}

function renderDetails() {
  const person = S.summary?.peoples.find((p) => p.id === S.detailId);
  const body = $("#details-body");
  if (!person) { body.replaceChildren(); return; }
  const live = S.world?.peoples[person.id];
  const status = !live ? "not yet founded" : live.alive ? `${live.population.toLocaleString()} people · ${live.regions} regions · at ${formatYear(S.time)}` : `gone · at ${formatYear(S.time)}`;
  $("#details-title").textContent = person.name;
  if (!S.detail || S.detail.people !== person.id) {
    body.replaceChildren(h("p", { className: "muted" }, "Loading…"));
    return;
  }
  renderPeopleDetails(body, S.detail, person, status, {
    nameOf: peopleName, regionName, foldPrefix: "pd",
    link: (id, name) => h("button", { type: "button", className: "link", onclick: () => openPeople(id) }, name),
    eventRow: (e) => h("div", { className: "relation" },
      h("span", { className: "stats" }, formatYear(e.time)), h("span", {}, e.rendered ?? textOf(e))),
    extras: {
      place: (place) => h("button", { type: "button", className: "small",
        onclick: () => { $("#details-dialog").close(); select(place.region, true); } }, "Show"),
    },
  });
}

async function loadStory() {
  if (!S.slug || !S.world || S.selected === null) return;
  const { generation, time, region } = { generation: S.generation, time: S.time, region: S.selected };
  if (S.story && S.story.region === region && S.story.time === time) return;
  const body = await guard(() => api(`/planets/${S.slug}/regions/${region}/story?time=${time}`));
  if (!body || generation !== S.generation || region !== S.selected || time !== S.time) return;
  S.story = body;
  renderRegion();
}

// ---- relations and ages ---------------------------------------------------------------------

async function loadRelations() {
  if (!S.slug || !S.world || !$('[data-fold="relations"]').open) return; // (S.slug is null mid-reload)
  const { generation, time } = { generation: S.generation, time: S.time };
  const people = $("#relations-people").value;
  const query = `time=${time}${people ? `&people=${encodeURIComponent(people)}` : ""}`;
  const body = await guard(() => api(`/planets/${S.slug}/relations?${query}`));
  if (!body || generation !== S.generation || time !== S.time) return; // (superseded: keep the newer one)
  S.relations = body.relations;
  renderRelations();
}

async function loadNotable() {
  if (!S.slug || !S.world || !$('[data-fold="notable"]').open) return;
  const { generation, time } = { generation: S.generation, time: S.time };
  const body = await guard(() => api(`/planets/${S.slug}/notable?time=${time}`));
  if (!body || generation !== S.generation || time !== S.time) return; // (superseded)
  S.notable = body;
  renderNotable($("#notable"), body, {
    nameOf: peopleName, foldPrefix: "pnotable",
    link: (id, name) => h("button", { type: "button", className: "link", onclick: () => openPeople(id) }, name),
  });
}

function renderRelations() {
  const described = S.relations.map((rel) => ({ rel, ...describeRelation(rel, peopleName) }));
  const standing = (d) => d.rel.at_war || d.rel.allied || d.rel.trading || d.rel.suzerain;
  const ordered = [...described.filter(standing), ...described.filter((d) => !standing(d))];
  $("#relations").replaceChildren(...(ordered.length ? ordered.map((d) =>
    h("div", { className: "relation-row" },
      h("strong", {}, h("button", { type: "button", className: "link", onclick: () => openPeople(d.rel.a) }, peopleName(d.rel.a)), " and ",
        h("button", { type: "button", className: "link", onclick: () => openPeople(d.rel.b) }, peopleName(d.rel.b))), " ",
      h("span", { className: "status" }, d.status),
      d.war ? h("div", {}, `The ${d.war}`) : null,
      d.kin || d.faith ? h("div", { className: "muted" }, [d.kin, d.faith].filter(Boolean).join(" · ")) : null,
      h("div", { className: "history" }, d.history.join(" · ") || "no dealings yet"))) : [h("p", { className: "muted" }, "No dealings by this year.")]));
}

function renderAges() {
  $("#ages").replaceChildren(...(S.ages.length ? S.ages.map((a) =>
    h("div", { className: "era-row" }, h("strong", {}, a.name), " ", h("span", { className: "years" }, `${formatYear(a.start)} to ${formatYear(a.end)}`),
      a.legend ? h("div", {}, a.legend) : null)) : [h("p", { className: "muted" }, "No named ages yet.")]));
}

function setupControls() {
  $("#planet-select").addEventListener("change", (e) => guard(() => loadPlanet(e.target.value)));
  $("#new-planet").addEventListener("click", () => { $("#new-dialog").showModal(); refreshPreview(); });
  $("#cancel-new").addEventListener("click", () => $("#new-dialog").close());
  $("#new-form").addEventListener("submit", (event) => {
    event.preventDefault();
    $("#new-dialog").close();
    createPlanet(event.target);
  });
  $("#delete-planet").addEventListener("click", async () => {
    const slug = $("#planet-select").value; // (not S.slug: an unreadable planet never becomes the loaded one)
    if (!slug || !window.confirm(`Delete the planet "${slug}" and its history?`)) return;
    await guard(() => api(`/planets/${slug}?confirm=${encodeURIComponent(slug)}`, { method: "DELETE" }));
    S.slug = null;
    await guard(() => refreshList());
  });
  $("#setup-planet").addEventListener("click", () => {
    if (!S.summary) return;
    openSetup({
      dialog: $("#setup-dialog"), summary: S.summary, selected: S.selected, api,
      apply: async (body) => {
        stopPlaying();
        return api(`/planets/${S.slug}`, { method: "PUT", json: body });
      },
      done: (result) => guard(async () => {
        const slug = S.slug;
        S.slug = null; // (so the list reloads the planet and its new name)
        await refreshList(slug);
        toast("The history was run again.");
        const lost = result?.dropped_pins ?? [];
        if (lost.length) { // (the DM's facts that could not be kept must never vanish quietly)
          const shown = lost.slice(0, 3).map((d) => `${formatYear(d.time)} ${d.kind.replace(/_/g, " ")} (${d.reason})`).join("; ");
          toast(`${lost.length} pinned event${lost.length === 1 ? "" : "s"} could not be kept: ${shown}${lost.length > 3 ? "…" : ""}`, "error");
        }
        if (result?.edit_warnings?.length) toast(`${result.edit_warnings.length} pinned event(s) could no longer happen; see the log.`, "error");
      }),
    });
  });
  $("#play").addEventListener("click", () => {
    if (S.playing) { stopPlaying(); refreshReadings(); } else playFrom();
  });
  $("#time").addEventListener("input", scrub);
  $("#freeze").addEventListener("click", () => {
    if (!S.summary) return;
    stopPlaying();
    if (S.freeze !== null) {
      clearFreeze();
      chooseVariant(null);
    } else {
      S.freeze = S.time;
      renderVariants();
    }
  });
  $("#compare").addEventListener("click", () => { if (S.summary) { renderCompare(); $("#compare-dialog").showModal(); } });
  $("#compare-run").addEventListener("click", runCompare);
  $("#compare-keep").addEventListener("click", keepOtherTimeline);
  $("#compare-close").addEventListener("click", () => $("#compare-dialog").close());
  $("#spin").addEventListener("click", () => {
    S.spinning = !S.spinning;
    $("#spin").setAttribute("aria-pressed", String(S.spinning));
    $("#spin").textContent = S.spinning ? "Stop spinning" : "Spin";
    if (S.spinning) { lastFrame = performance.now(); requestAnimationFrame(spinLoop); }
  });
  $("#centre").addEventListener("click", () => { if (S.selected !== null) { face(S.selected); render(); } });
  $("#close-details").addEventListener("click", () => $("#details-dialog").close());
  $("#log-pinned").addEventListener("change", () => { if (S.world) renderLog(); });
  for (const id of ["log-kind", "log-people"]) $(`#${id}`).addEventListener("change", () => { if (S.world) renderLog(); });
  $("#color-by").addEventListener("change", (event) => {
    S.colorBy = event.target.value;
    try { localStorage.setItem("planet:colorBy", S.colorBy); } catch { /* the choice just is not remembered */ }
    if (S.world) render();
  });
  $("#relations-people").addEventListener("change", () => loadRelations());
  $('[data-fold="relations"]').addEventListener("toggle", () => loadRelations());
  $('[data-fold="notable"]').addEventListener("toggle", () => loadNotable());
  $('[data-fold="ages"]').addEventListener("toggle", renderAges);
  for (const id of ["show-borders", "show-ties", "show-places", "show-scars", "show-names"]) $(`#${id}`).addEventListener("change", () => { if (S.world) render(); });
}

async function main() {
  try {
    const saved = localStorage.getItem("planet:colorBy");
    if (saved === "culture" || saved === "faith") S.colorBy = saved;
  } catch { /* no remembered choice */ }
  $("#color-by").value = S.colorBy;
  setupControls();
  setupPreview();
  setupFlat();
  setupGlobe();
  await guard(() => refreshList());
}

main();
