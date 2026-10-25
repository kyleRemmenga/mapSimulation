// Pure helpers for the planet page (no DOM): the globe's projection maths, the paint of the flat
// projection and the globe from one region raster. Mirrors cartulary/planet/render.py, whose
// numbers the unit tests (tests/web/planet_lib.test.mjs) are checked against.
//
// Conventions: longitude -180..180 east of the prime meridian, latitude -90..90, the raster is an
// equirectangular image (row 0 at the north pole, column 0 at longitude -180), a pixel's position
// is its top-left corner, and the globe is a `size` x `size` square with the disc inscribed.

import { EVENT_CATEGORIES, borderMasks, formatYear, groupColor, hexToRgb, mix, scarTint, usesVariant } from "./lib.js";

const RAD = Math.PI / 180;
const DEG = 180 / Math.PI;

/** World-frame unit vectors (screen right, screen up, toward the viewer) for a view centred on (lon0, lat0). */
export function viewBasis(lon0, lat0) {
  const lam = lon0 * RAD;
  const phi = lat0 * RAD;
  return {
    east: [-Math.sin(lam), Math.cos(lam), 0],
    north: [-Math.sin(phi) * Math.cos(lam), -Math.sin(phi) * Math.sin(lam), Math.cos(phi)],
    toward: [Math.cos(phi) * Math.cos(lam), Math.cos(phi) * Math.sin(lam), Math.sin(phi)],
  };
}

/** The [lon, lat] under screen position (px, py) of a `size` square globe, or null outside the disc. */
export function globePoint(px, py, size, lon0, lat0) {
  const sx = (px / size) * 2 - 1;
  const sy = -((py / size) * 2 - 1);
  const rest = 1 - sx * sx - sy * sy;
  if (rest < 0) return null;
  const { east, north, toward } = viewBasis(lon0, lat0);
  const sz = Math.sqrt(rest);
  const w = [0, 1, 2].map((i) => sx * east[i] + sy * north[i] + sz * toward[i]);
  return [Math.atan2(w[1], w[0]) * DEG, Math.asin(Math.max(-1, Math.min(1, w[2]))) * DEG];
}

/** Where [lon, lat] appears on the globe as [px, py], or null on the far side (hide markers there). */
export function globePosition(lon, lat, size, lon0, lat0) {
  const lam = lon * RAD;
  const phi = lat * RAD;
  const w = [Math.cos(phi) * Math.cos(lam), Math.cos(phi) * Math.sin(lam), Math.sin(phi)];
  const { east, north, toward } = viewBasis(lon0, lat0);
  const dot = (v) => v[0] * w[0] + v[1] * w[1] + v[2] * w[2];
  if (dot(toward) < 0) return null;
  return [((dot(east) + 1) / 2) * size, ((1 - dot(north)) / 2) * size];
}

/** The raster pixel {col, row} holding [lon, lat] (longitude wraps; rows clamp at the poles). */
export function rasterPixel(lon, lat, width, height) {
  const wrapped = ((((lon + 180) % 360) + 360) % 360) / 360;
  const col = Math.min(width - 1, Math.floor(wrapped * width));
  const row = Math.max(0, Math.min(height - 1, Math.floor(((90 - lat) / 180) * height)));
  return { col, row };
}

/** The [lon, lat] at the centre of raster pixel (col, row). */
export function pixelLonLat(col, row, width, height) {
  return [((col + 0.5) / width) * 360 - 180, 90 - ((row + 0.5) / height) * 180];
}

/** Turn the view by a drag of (dx, dy) screen pixels on a `size` globe: dragging pulls the surface along. */
export function dragView(lon0, lat0, dx, dy, size) {
  const perPixel = 180 / size; // half a turn across the globe's width
  let lon = lon0 - dx * perPixel;
  lon = ((((lon + 180) % 360) + 360) % 360) - 180;
  const lat = Math.max(-89, Math.min(89, lat0 + dy * perPixel));
  return [lon, lat];
}

/** A colour packed for a little-endian ImageData Uint32Array (r, g, b opaque). */
export function pack([r, g, b]) {
  return ((255 << 24) | (b << 16) | (g << 8) | r) >>> 0;
}

/**
 * Masks of the raster edges (right of / below a pixel) that lie between a suzerain's land and its
 * vassal's. `owners` maps a region id to its people (or null); `ties` is the state's `vassals`.
 */
export function tieMasks(regions, owners, ties, width, height) {
  const right = new Uint8Array(width * height);
  const below = new Uint8Array(width * height);
  const tied = new Set(ties.flatMap((t) => [`${t.suzerain}|${t.vassal}`, `${t.vassal}|${t.suzerain}`]));
  if (!tied.size) return { right, below };
  const bound = (a, b) => {
    if (a < 0 || b < 0 || a === b) return false;
    const [p, q] = [owners[a], owners[b]];
    return p != null && q != null && tied.has(`${p}|${q}`);
  };
  for (let y = 0; y < height; y++) {
    for (let x = 0; x < width; x++) {
      const i = y * width + x;
      if (x + 1 < width && bound(regions[i], regions[i + 1])) right[i] = 1;
      if (y + 1 < height && bound(regions[i], regions[i + width])) below[i] = 1;
    }
  }
  return { right, below };
}

/**
 * The flat projection as packed pixels. `regions` and `terrain` are per-pixel arrays; `terrainColors`
 * is [r, g, b] by terrain index; `tints` maps a region id to the [r, g, b] of its owner (or undefined).
 * Options: `selected` (a region id), `borders`, `ties` (the state's `vassals`, drawn in gold).
 */
export function paintFlat(width, height, regions, terrain, terrainColors, tints, options = {}) {
  const { selected = null, borders = true, ties = [], owners = [] } = options;
  const out = new Uint32Array(width * height);
  const wall = borders ? borderMasks(regions, width, height) : null;
  const wrap = new Uint8Array(height); // the seam: the last column borders the first
  if (borders) {
    for (let y = 0; y < height; y++) {
      const a = regions[y * width + width - 1];
      const b = regions[y * width];
      if (a !== b) wrap[y] = 1;
    }
  }
  const gold = ties.length ? tieMasks(regions, owners, ties, width, height) : null;
  for (let y = 0; y < height; y++) {
    for (let x = 0; x < width; x++) {
      const i = y * width + x;
      let rgb = terrainColors[terrain[i]];
      const region = regions[i];
      if (region >= 0) {
        const tint = tints[region];
        if (tint) rgb = mix(rgb, tint, 0.58);
        if (region === selected) rgb = mix(rgb, [255, 255, 255], 0.42);
      }
      const edgeRight = wall && (x === width - 1 ? wrap[y] : wall.right[i]);
      const edgeBelow = wall && wall.below[i];
      if (edgeRight || edgeBelow) rgb = mix(rgb, [0, 0, 0], 0.4);
      if (gold && (gold.right[i] || gold.below[i])) rgb = [232, 190, 70];
      out[i] = pack(rgb);
    }
  }
  return out;
}

/**
 * The globe as packed pixels, read from the packed flat projection `flat` (width x height). Pixels
 * outside the disc get `background`. Writes into `out` (size x size) and returns it.
 */
export function paintGlobe(flat, width, height, size, lon0, lat0, out, background = pack([14, 18, 28])) {
  const { east, north, toward } = viewBasis(lon0, lat0);
  out.fill(background);
  for (let py = 0; py < size; py++) {
    const sy = -(((py + 0.5) / size) * 2 - 1);
    for (let px = 0; px < size; px++) {
      const sx = ((px + 0.5) / size) * 2 - 1;
      const rest = 1 - sx * sx - sy * sy;
      if (rest < 0) continue;
      const sz = Math.sqrt(rest);
      const wx = sx * east[0] + sy * north[0] + sz * toward[0];
      const wy = sx * east[1] + sy * north[1] + sz * toward[1];
      const wz = sx * east[2] + sy * north[2] + sz * toward[2];
      const lon = Math.atan2(wy, wx) * DEG;
      const lat = Math.asin(wz > 1 ? 1 : wz < -1 ? -1 : wz) * DEG;
      const col = Math.min(width - 1, Math.floor(((lon + 180) / 360) * width));
      const row = Math.max(0, Math.min(height - 1, Math.floor(((90 - lat) / 180) * height)));
      out[py * size + px] = flat[row * width + col];
    }
  }
  return out;
}

/** Event text with {people:id} and {region:n} replaced by names (unknown ids are left readable). */
export function eventText(text, peopleName, regionName) {
  return text
    .replace(/\{people:([^}]+)\}/g, (_, id) => peopleName(id))
    .replace(/\{region:(\d+)\}/g, (_, n) => regionName(Number(n)));
}

// ---- colour-by and the log filters (pure, so they can be tested without a page) -------------------

export const NO_GROUP = "#8a8a8a"; // what a people with no culture or faith is drawn in

/** The colour (#rrggbb) of a people's land when colouring by "people", "culture" or "faith". */
export function colorOf(world, id, colorBy) {
  const who = world.peoples[id];
  if (!who) return NO_GROUP;
  if (colorBy === "culture" || colorBy === "faith") {
    const group = who[colorBy];
    return group ? groupColor(group.id) : NO_GROUP;
  }
  return who.color;
}

/** The [r, g, b] tint of each owned region, by region id. */
export function regionTints(world, colorBy) {
  const out = {};
  (world?.owners ?? []).forEach((owner, region) => {
    if (owner !== null && owner !== undefined) out[region] = hexToRgb(colorOf(world, owner, colorBy));
  });
  return out;
}

/** The [r, g, b] each region with a tinting scar (a crater lake: water-blue) is painted, by region id; they win over owners. */
export function scarTints(scars) {
  const out = {};
  for (const [key, scar] of Object.entries(scars ?? {})) {
    const tint = scarTint(scar);
    if (tint && /^\d+$/.test(key)) out[Number(key)] = tint;
  }
  return out;
}

/** The red the regions picked for a dead zone are painted while the tool is picking. */
export const ZONE_PICK_TINT = [210, 30, 60];

/** `{ region: tint }` for the picked regions (junk and duplicates dropped); painted over owners and scars. */
export function zoneTints(regions) {
  const out = {};
  for (const r of regions ?? []) if (Number.isInteger(r) && r >= 0) out[r] = ZONE_PICK_TINT;
  return out;
}

/**
 * The legend for colouring by culture or faith: one entry per group that holds land, with the
 * number of regions it covers (biggest first). Empty when colouring by people.
 */
export function legendFor(world, colorBy) {
  if (colorBy !== "culture" && colorBy !== "faith") return [];
  const found = new Map();
  for (const owner of world?.owners ?? []) {
    if (owner === null || owner === undefined) continue;
    const group = world.peoples[owner]?.[colorBy];
    const key = group ? group.id : "";
    const entry = found.get(key) ?? { id: key, name: group ? group.name : `No ${colorBy}`, color: colorOf(world, owner, colorBy), regions: 0 };
    entry.regions += 1;
    found.set(key, entry);
  }
  return [...found.values()].sort((a, b) => b.regions - a.regions || a.name.localeCompare(b.name));
}

/** The events a log filter keeps: those of a category (`EVENT_CATEGORIES` id) and/or naming a people. */
export function filterEvents(events, { category = "", person = "" } = {}) {
  const kinds = category ? new Set(EVENT_CATEGORIES.find((c) => c.id === category)?.kinds ?? []) : null;
  return events.filter((e) => (!kinds || kinds.has(e.kind)) && (!person || e.actors.includes(person)));
}

/**
 * The line under the variants strip: what the map shows now. `stats` is the `stats` of the
 * variant's world (only read while the map is past the freeze).
 */
export function variantNote(freeze, variant, time, stats) {
  if (!Number.isFinite(freeze)) return "";
  if (!Number.isFinite(variant)) return `Frozen at ${formatYear(freeze)}. Add a variant to try another future from here.`;
  if (!usesVariant(freeze, variant, time)) {
    return `Variant ${variant} matches the real history up to ${formatYear(freeze)}; move the slider past it to see the difference.`;
  }
  const soFar = stats ? `, ${stats.alive} peoples alive, ${stats.counts.wars} wars so far` : "";
  return `Preview: variant ${variant} from ${formatYear(freeze)}${soFar}. The log and other panels still show the real history.`;
}

/**
 * The rows of the compare table from a `/compare` result: the counts first, then each people
 * (matched by id), as `{label, now, other, changed}` with display text in `now` and `other`.
 */
export function compareRows(result) {
  const standing = (p) => (p ? (p.alive ? `${p.regions} regions, ${p.population.toLocaleString("en-US")}` : "gone") : "none");
  const row = (label, now, other) => ({ label, now: String(now), other: String(other), changed: String(now) !== String(other) });
  const rows = [row("peoples alive", result.current.alive, result.alternate.alive)];
  for (const label of Object.keys(result.current.counts)) {
    rows.push(row(label, result.current.counts[label], result.alternate.counts[label] ?? 0));
  }
  const others = new Map(result.alternate.peoples.map((p) => [p.id, p]));
  for (const p of result.current.peoples) rows.push(row(p.name, standing(p), standing(others.get(p.id))));
  return rows;
}

/**
 * Which labels to write on a view without them piling up. `candidates`: `{ id, x, y, lines, weight }`
 * (a position on the view, the text lines, and how much the region matters, e.g. its size);
 * `charWidth` and `lineHeight` are in the units of x and y. Heavier labels win; a label is dropped
 * when its box would overlap one already kept. Returns the kept ones.
 */
export function labelSpots(candidates, charWidth, lineHeight) {
  const box = (c) => {
    const w = Math.max(...c.lines.map((line) => line.length)) * charWidth;
    const height = c.lines.length * lineHeight;
    return { left: c.x - w / 2, right: c.x + w / 2, top: c.y - height / 2, bottom: c.y + height / 2 };
  };
  const kept = [];
  const boxes = [];
  for (const c of [...candidates].sort((a, b) => b.weight - a.weight || a.id - b.id)) {
    if (!c.lines.length) continue;
    const b = box(c);
    if (boxes.some((o) => b.left < o.right && o.left < b.right && b.top < o.bottom && o.top < b.bottom)) continue;
    kept.push(c);
    boxes.push(b);
  }
  return kept;
}
