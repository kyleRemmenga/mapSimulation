// Pure helpers (no DOM), unit-tested with `node --test tests/web`.

/** Expand [[value, count], ...] into an Int32Array of `total` entries. */
export function decodeRle(rle, total) {
  const out = new Int32Array(total);
  let at = 0;
  for (const [value, count] of rle) {
    out.fill(value, at, at + count);
    at += count;
  }
  if (at !== total) throw new Error(`region labels cover ${at} cells, expected ${total}`);
  return out;
}

/** "The Ash Clans!" -> "the-ash-clans" (a valid project/people id). */
export function slugify(text, maxLength = 32) {
  const slug = text
    .normalize("NFKD")
    .replace(/[̀-ͯ]/g, "")
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, "-")
    .replace(/^-+|-+$/g, "")
    .slice(0, maxLength)
    .replace(/-+$/g, "");
  return slug;
}

/** Years can be fractional or negative: show whole years, "12 BE" style for negatives. */
export function formatYear(t) {
  const year = Math.floor(t);
  return year < 0 ? `${-year} BE` : `Year ${year}`;
}

export function hexToRgb(hex) {
  const n = parseInt(hex.slice(1), 16);
  return [(n >> 16) & 255, (n >> 8) & 255, n & 255];
}

/** Mix colour `a` toward `b` by fraction t (arrays of [r, g, b]). */
export function mix(a, b, t) {
  return [0, 1, 2].map((i) => Math.round(a[i] * (1 - t) + b[i] * t));
}

/** Does the cell have a region border to its right / below? Returns {right, below} masks. */
export function borderMasks(labels, width, height) {
  const right = new Uint8Array(width * height);
  const below = new Uint8Array(width * height);
  for (let y = 0; y < height; y++) {
    for (let x = 0; x < width; x++) {
      const i = y * width + x;
      if (x + 1 < width && labels[i] !== labels[i + 1]) right[i] = 1;
      if (y + 1 < height && labels[i] !== labels[i + width]) below[i] = 1;
    }
  }
  return { right, below };
}

/** Which cell of a canvas displayed at `rect` size does the pointer hit? null if outside. */
export function cellAt(clientX, clientY, rect, width, height) {
  const x = Math.floor(((clientX - rect.left) / rect.width) * width);
  const y = Math.floor(((clientY - rect.top) / rect.height) * height);
  return x >= 0 && y >= 0 && x < width && y < height ? { x, y } : null;
}

export function debounce(fn, ms) {
  let timer = null;
  return (...args) => {
    clearTimeout(timer);
    timer = setTimeout(() => fn(...args), ms);
  };
}

/** The one-line description of a skipped-pinned-event warning. */
export function describeWarning(w) {
  return `${formatYear(w.time)}: pinned ${w.kind.replace(/_/g, " ")} (${w.event_id}) could not happen: ${w.reason}`;
}

/** Terrain colours used for the map (by name from the API legend). */
export const TERRAIN_COLORS = {
  water: "#3b6ea5",
  plains: "#8cb26a",
  forest: "#3d6b43",
  mountain: "#7d756b",
  desert: "#dccb8b",
  snow: "#eef3f7",
};

/** Groups of event kinds the History panel filters by (an empty selection means everything). */
export const EVENT_CATEGORIES = [
  { id: "expansion", label: "Expansion", kinds: ["founding", "expansion"] },
  { id: "military", label: "Military", kinds: ["war_declared", "war_ended"] },
  { id: "diplomacy", label: "Diplomacy", kinds: ["alliance", "treaty_broken", "trade"] },
  { id: "disasters", label: "Disasters", kinds: ["disaster", "collapse", "extinction"] },
  { id: "notes", label: "Notes", kinds: ["note"] },
];

/** The event kinds covered by the chosen category ids (unknown ids are ignored). */
export function kindsFor(categoryIds) {
  const chosen = new Set(categoryIds);
  return EVENT_CATEGORIES.filter((c) => chosen.has(c.id)).flatMap((c) => c.kinds);
}
