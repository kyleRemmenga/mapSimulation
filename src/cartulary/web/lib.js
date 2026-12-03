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

/**
 * A steady colour (`#rrggbb`) for a culture or faith id: the same id always gives the same
 * colour, and different ids spread around the hue wheel. Anything that is not a string reads as "".
 */
export function groupColor(id) {
  const text = typeof id === "string" ? id : "";
  let hash = 2166136261; // FNV-1a
  for (let i = 0; i < text.length; i++) hash = Math.imul(hash ^ text.charCodeAt(i), 16777619) >>> 0;
  const hue = (hash % 360) / 360;
  const sat = 0.55 + ((hash >>> 9) % 20) / 100;
  const light = 0.5;
  const q = light + sat * Math.min(light, 1 - light);
  const p = 2 * light - q;
  const channel = (t) => {
    const u = ((t % 1) + 1) % 1;
    if (u < 1 / 6) return p + (q - p) * 6 * u;
    if (u < 1 / 2) return q;
    if (u < 2 / 3) return p + (q - p) * (2 / 3 - u) * 6;
    return p;
  };
  const hex = (v) => Math.round(v * 255).toString(16).padStart(2, "0");
  return `#${hex(channel(hue + 1 / 3))}${hex(channel(hue))}${hex(channel(hue - 1 / 3))}`;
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

/**
 * Like `borderMasks`, but only where neighbouring cells belong to a suzerain and its vassal.
 * `owners` maps a region id to its people (or null); `vassals` is `GET /state` `vassals`
 * ({vassal, suzerain}). Unowned land and cells outside any region (label < 0) never mark.
 */
export function vassalEdges(labels, owners, vassals, width, height) {
  const right = new Uint8Array(width * height);
  const below = new Uint8Array(width * height);
  const tied = new Set(vassals.flatMap((v) => [`${v.suzerain}|${v.vassal}`, `${v.vassal}|${v.suzerain}`]));
  if (!tied.size) return { right, below };
  const bound = (a, b) => {
    if (a < 0 || b < 0 || a === b) return false;
    const [p, q] = [owners[a], owners[b]];
    return p !== null && p !== undefined && q !== null && q !== undefined && tied.has(`${p}|${q}`);
  };
  for (let y = 0; y < height; y++) {
    for (let x = 0; x < width; x++) {
      const i = y * width + x;
      if (x + 1 < width && bound(labels[i], labels[i + 1])) right[i] = 1;
      if (y + 1 < height && bound(labels[i], labels[i + width])) below[i] = 1;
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

/** The colours a picture is read by unless the DM changes them (the server's default palette). */
export const DETECT_COLORS = {
  water: "#346eaa",
  plains: "#82b45a",
  forest: "#286437",
  mountain: "#786e64",
  desert: "#e1c882",
  snow: "#f0f5fa",
};

/** Only the colours that differ from the defaults, as the server's palette object (empty when untouched). */
export function paletteFor(colors) {
  const palette = {};
  for (const [terrain, fallback] of Object.entries(DETECT_COLORS)) {
    const chosen = String(colors?.[terrain] ?? fallback).toLowerCase();
    if (/^#[0-9a-f]{6}$/.test(chosen) && chosen !== fallback) palette[terrain] = chosen;
  }
  return palette;
}

/** "#rrggbb" for a pixel's red, green and blue (0..255, clamped). */
export function hexOf(r, g, b) {
  return `#${[r, g, b].map((v) => Math.max(0, Math.min(255, Math.round(v))).toString(16).padStart(2, "0")).join("")}`;
}

/** Groups of event kinds the History panel filters by (an empty selection means everything). */
export const EVENT_CATEGORIES = [
  { id: "expansion", label: "Expansion", kinds: ["founding", "expansion"] },
  { id: "military", label: "Military", kinds: ["war_declared", "war_ended"] },
  { id: "diplomacy", label: "Diplomacy", kinds: ["alliance", "treaty_broken", "trade", "vassal"] },
  { id: "politics", label: "Upheaval", kinds: ["split", "collapse"] },
  { id: "rulers", label: "Rulers", kinds: ["succession"] },
  { id: "culture", label: "Culture", kinds: ["culture"] },
  { id: "faith", label: "Faith", kinds: ["faith"] },
  { id: "places", label: "Places", kinds: ["place"] },
  { id: "disasters", label: "Disasters", kinds: ["disaster", "extinction", "zone"] },
  { id: "notes", label: "Notes", kinds: ["note"] },
];

/** The event kinds covered by the chosen category ids (unknown ids are ignored). */
export function kindsFor(categoryIds) {
  const chosen = new Set(categoryIds);
  return EVENT_CATEGORIES.filter((c) => chosen.has(c.id)).flatMap((c) => c.kinds);
}

/** Largest number of saved terrain corrections the server accepts. */
export const MAX_CORRECTIONS = 200000;

/** Thin a dragged path to at most `max` points: drops repeats, keeps both ends, spreads the rest evenly. */
export function simplifyPoints(points, max) {
  const out = [];
  for (const p of points) {
    const last = out[out.length - 1];
    if (!last || last.x !== p.x || last.y !== p.y) out.push(p);
  }
  if (out.length <= max) return out;
  const thinned = [];
  for (let i = 0; i < max; i++) thinned.push(out[Math.round((i * (out.length - 1)) / (max - 1))]);
  return thinned;
}

/**
 * Add stamp cells ({x, y, terrain}) to a pending-paint Map ("x,y" -> terrain name).
 * Returns an undo record for `undoStamp`.
 */
export function applyStamp(paint, cells) {
  const previous = [];
  for (const { x, y, terrain } of cells) {
    const key = `${x},${y}`;
    previous.push([key, paint.get(key)]);
    paint.set(key, terrain);
  }
  return previous;
}

/** Reverse one `applyStamp` (later stamps must be undone first). */
export function undoStamp(paint, previous) {
  for (let i = previous.length - 1; i >= 0; i--) {
    const [key, before] = previous[i];
    if (before === undefined) paint.delete(key);
    else paint.set(key, before);
  }
}

/** How many corrections would be saved if the pending paint were applied on top of the saved ones. */
export function correctionCount(saved, paint) {
  const keys = new Set(saved.map((o) => `${o.x},${o.y}`));
  for (const key of paint.keys()) keys.add(key);
  return keys.size;
}

/** The personality axes, grouped for display. Keys match `TRAIT_FIELDS` in model.py. */
export const TRAIT_GROUPS = [
  { title: "Conflict", traits: [
    { key: "belligerence", label: "Belligerence", hint: "How readily it starts wars" },
    { key: "martial", label: "Martial skill", hint: "How well it fights, attacking or defending" },
  ] },
  { title: "Growth", traits: [
    { key: "ambition", label: "Ambition", hint: "Hunger for new land, and how often it acts" },
    { key: "seafaring", label: "Seafaring", hint: "Willingness to settle across the water" },
  ] },
  { title: "Diplomacy", traits: [
    { key: "sociability", label: "Sociability", hint: "Forming alliances" },
    { key: "mercantilism", label: "Mercantilism", hint: "Opening trade routes" },
    { key: "honor", label: "Honor", hint: "Keeping treaties and answering allies' calls" },
  ] },
  { title: "Society", traits: [
    { key: "cohesion", label: "Cohesion", hint: "How large a realm it can hold together before provinces break away" },
  ] },
];
export const TRAIT_KEYS = TRAIT_GROUPS.flatMap((g) => g.traits.map((t) => t.key));

/** The DM's plot armor: not a personality axis, so it is kept out of `TRAIT_GROUPS`. */
export const FAVOR = {
  key: "favor",
  label: "Favour of fate",
  hint: "Plot armor: 0 = none. The more, the likelier it wins wars, the fewer people it loses in wars and disasters, and the likelier it settles new land",
};

/** Read the favour from a FormData-like object (0 when the field is missing). */
export function readFavor(data) {
  const value = Number(data.get(FAVOR.key));
  return { [FAVOR.key]: Number.isFinite(value) ? value : 0 };
}

/** Read every trait from a FormData-like object (`get(name)`) into {key: number}. */
export function readTraits(data) {
  return Object.fromEntries(TRAIT_KEYS.map((key) => [key, Number(data.get(key))]));
}

/**
 * Plain-language summary of one relation from `GET /relations`: `status` is what holds right now
 * (war outranks a treaty, which outranks trade), `history` the lifetime tally as short phrases.
 * `nameOf` maps a people id to its display name.
 */
export function describeRelation(rel, nameOf) {
  const vassal = rel.suzerain ? (rel.suzerain === rel.a ? rel.b : rel.a) : null;
  const status = rel.at_war ? "At war" : vassal ? `${nameOf(vassal)} is ${nameOf(rel.suzerain)}'s vassal${rel.trading ? ", trading" : ""}` : rel.allied && rel.trading ? "Allied, trading" : rel.allied ? "Allied" : rel.trading ? "Trading" : "No standing ties";
  const plural = (n, word) => `${n} ${word}${n === 1 ? "" : "s"}`;
  const history = [];
  if (rel.wars) {
    const won = Object.entries(rel.wins).map(([id, n]) => `${nameOf(id)} won ${n}`);
    if (rel.stalemates) won.push(`${plural(rel.stalemates, "stalemate")}`);
    history.push(`${plural(rel.wars, "war")}${won.length ? ` (${won.join(", ")})` : ""}`);
  }
  if (rel.alliances) history.push(plural(rel.alliances, "alliance"));
  if (rel.vassalages) history.push(plural(rel.vassalages, "vassalage"));
  for (const [id, n] of Object.entries(rel.betrayals)) history.push(`${nameOf(id)} betrayed the treaty${n > 1 ? ` ${n} times` : ""}`);
  if (rel.routes) history.push(plural(rel.routes, "trade route"));
  // the war now open, as the events name it ("War of the Broken Oath, to punish a broken oath")
  const war = rel.at_war && rel.war_name ? [rel.war_name, rel.war_cause].filter(Boolean).join(", ") : null;
  // how close their cultures are (1 the same, 0.5 related), as a short tag
  const kin = rel.kinship === 1 ? "Same culture" : rel.kinship === 0.5 ? "Related cultures" : null;
  // how their faiths stand (1 the same, -1 a heresy of the other's, -0.5 other faiths)
  const faith = rel.bond === 1 ? "Same faith" : rel.bond === -1 ? "A faith and its heresy" : rel.bond === -0.5 ? "Different faiths" : null;
  return { status, history, war, kin, faith };
}

/**
 * One war of a people's, from `GET .../details` `wars`, as a card: a title (the war's name, or
 * "War with X" when the events give none), a status (`ongoing`, `won`, `lost`, `stalemate`, `ended`) and
 * plain-language lines. `selfId` is the people whose page it is; `regionName` names a region number.
 */
export function describeWar(war, selfId, nameOf, regionName = (r) => `region ${r}`) {
  const other = nameOf(war.against);
  const mine = war.aggressor === selfId;
  const lines = [];
  if (war.civil_war) lines.push(mine ? `Rebelled against ${other}` : `Faced a rebellion by ${other}`);
  else if (war.intervention) lines.push(`Joined the war against ${other}`);
  else lines.push(mine ? `Declared war on ${other}` : `${other} declared war`);
  if (war.cause_text) lines.push(war.cause_text.charAt(0).toUpperCase() + war.cause_text.slice(1));
  const began = war.started === null || war.started === undefined ? "an earlier time" : formatYear(war.started);
  lines.push(war.ended === null || war.ended === undefined ? `${began} to the present` : `${began} to ${formatYear(war.ended)}`);
  let status = "ongoing";
  if (war.outcome === "extinction") {
    status = "ended";
    lines.push(war.ended_by === selfId ? "Ended with the fall of this people" : `Ended when ${nameOf(war.ended_by)} fell`);
  } else if (war.outcome) {
    if (war.outcome === "stalemate" || !war.winner) { status = "stalemate"; lines.push("Ended in a stalemate"); }
    else {
      status = war.winner === selfId ? "won" : "lost";
      const land = war.regions_taken ? `, ${status === "won" ? "taking" : "losing"} ${war.regions_taken} region${war.regions_taken === 1 ? "" : "s"}` : "";
      lines.push(`${status === "won" ? "Victory" : "Defeat"}${land}`);
    }
  }
  if (war.commander && typeof war.commander.name === "string" && war.commander.name && status !== "ongoing") {
    if (status === "won") lines.push(`Led by ${war.commander.name}${war.commander.ruler ? " (its ruler)" : ""}`);
    else if (status === "lost") lines.push(`Beaten by an army under ${war.commander.name}`);
  }
  if (typeof war.treaty === "string" && war.treaty) {
    lines.push(`Sealed by ${war.treaty.charAt(0).toUpperCase()}${war.treaty.slice(1)}`);
  }
  if (war.battle && typeof war.battle.name === "string" && war.battle.name) {
    const name = war.battle.name.charAt(0).toUpperCase() + war.battle.name.slice(1);
    lines.push(`${name}${Number.isInteger(war.battle.region) ? ` (${regionName(war.battle.region)})` : ""} decided it`);
  }
  return { title: war.name || `War with ${other}`, status, lines };
}

const REIGN_NOTES = {
  founding: "First ruler",
  heir: "Came to power as heir",
  usurpation: "Seized power",
  secession: "Led the breakaway",
};

const GIFT_NOTES = { conqueror: "a conqueror", prophet: "a prophet", reformer: "a reformer", builder: "a builder" };

/**
 * One reign from `GET .../details` `rulers`: `title` ("Doric II the Bold"), `span` ("Year 12 to
 * Year 40", or "... to the present") and `note` (how they came to power, and the gift of a key figure; "" when unknown) and `deeds`
 * (what a key figure did, as plain texts).
 */
export function describeRuler(ruler) {
  const to = ruler.end === null || ruler.end === undefined ? "the present" : formatYear(ruler.end);
  const gift = GIFT_NOTES[ruler.gift];
  const note = [REIGN_NOTES[ruler.reason], gift ? `Key figure: ${gift}` : ""].filter(Boolean).join(". ");
  const deeds = gift && Array.isArray(ruler.deeds) ? ruler.deeds.filter((d) => typeof d === "string") : [];
  return { title: ruler.title, span: `${formatYear(ruler.start)} to ${to}`, note, deeds };
}

const SPELL_ENDS = {
  revolt: "ended in a revolt",
  war: "ended when war broke out",
  freed: "ended when the suzerain let it go",
  extinction: "ended when a people died out",
};

/**
 * One vassalage from `GET .../notable` `vassalage.spells`: `title` ("Orsk, vassal of Varn"), `span`
 * ("Year 12 to Year 40", or "Year 12 to the present") and `note` (how it ended; "" while it stands).
 */
export function describeSpell(spell, nameOf) {
  const standing = spell.end === null || spell.end === undefined;
  const to = standing ? "the present" : formatYear(spell.end);
  return {
    title: `${nameOf(spell.vassal)}, vassal of ${nameOf(spell.suzerain)}`,
    span: `${formatYear(spell.start)} to ${to}`,
    note: standing ? "" : SPELL_ENDS[spell.ended] ?? "ended",
    standing,
  };
}

/**
 * One key figure from `GET .../notable` `figures`: the reign as `describeRuler` words it, plus
 * `people` (whose ruler it was) and `renown` as a percentage.
 */
export function describeFigure(figure, nameOf) {
  const ruler = describeRuler(figure);
  const renown = typeof figure.renown === "number" ? `${Math.round(figure.renown * 100)}% renown` : "";
  return { ...ruler, people: nameOf(figure.people), renown, reigning: figure.end === null || figure.end === undefined };
}

const CULTURE_NOTES = {
  founding: "Founded it",
  birth: "Born into it",
  drift: "Drifted into it",
  adoption: "Adopted it",
  reform: "Remade by a reformer",
};

/**
 * One step of a people's cultural history from `GET .../details` `culture_history`: `title` (the
 * culture), `span` ("Year 12 to Year 40" or "... to the present") and `note` (how they came to it).
 */
export function describeCultureStep(step) {
  const to = step.end === null || step.end === undefined ? "the present" : formatYear(step.end);
  return { title: step.name, span: `${formatYear(step.start)} to ${to}`, note: CULTURE_NOTES[step.reason] ?? "" };
}

/**
 * The lines that describe a people's culture from `GET .../details` `culture` (or null): the
 * lineage ("Drifted from X, itself from Y"), customs, and who shares or is akin to it.
 * `nameOf` maps a people id to its name.
 */
export function describeCulture(culture, nameOf) {
  if (!culture) return { title: "No culture is recorded", lines: [] };
  const lines = [];
  const ancestors = (culture.lineage ?? []).slice(0, -1).reverse(); // nearest ancestor first
  if (ancestors.length) lines.push(`Drifted from ${ancestors.map((c) => c.name).join(", itself from ")}`);
  if (culture.customs?.length) lines.push(`Customs: ${culture.customs.join("; ")}`);
  if (culture.kindred?.length) lines.push(`Shared with ${culture.kindred.map(nameOf).join(", ")}`);
  if (culture.related?.length) lines.push(`Kin to the cultures of ${culture.related.map(nameOf).join(", ")}`);
  for (const r of culture.regional ?? []) {
    const n = r.regions?.length ?? 0;
    lines.push(`Regional culture: the ${r.name} in ${n} cut-off ${n === 1 ? "province" : "provinces"}`);
  }
  return { title: culture.name, lines };
}

const FAITH_VIAS = {
  founding: "founded it",
  birth: "born into it",
  trade: "took it up through trade",
  alliance: "took it up through an alliance",
  conquest: "was made to take it up by conquest",
  heresy: "broke away as a heresy",
  reform: "followed a reforming ruler",
  prophecy: "followed a prophet",
};

/**
 * One step of a people's religious history from `GET .../details` `faith_history`: `title` (the
 * faith), `span` ("Year 12 to Year 40" or "... to the present") and `note` (how they came to it).
 */
export function describeFaithStep(step) {
  const to = step.end === null || step.end === undefined ? "the present" : formatYear(step.end);
  const how = FAITH_VIAS[step.via] ?? "";
  return { title: step.name, span: `${formatYear(step.start)} to ${to}`, note: how.charAt(0).toUpperCase() + how.slice(1) };
}

/**
 * The lines that describe a people's faith from `GET .../details` `faith` (or null): the faith it
 * split from, tenets, and who shares it, follows a heresy of it, or follows another creed.
 * `nameOf` maps a people id to its name.
 */
export function describeFaith(faith, nameOf) {
  if (!faith) return { title: "No faith", lines: [] };
  const lines = [];
  const parents = (faith.lineage ?? []).slice(0, -1).reverse(); // nearest first
  if (parents.length) lines.push(`Split from ${parents.map((f) => f.name).join(", itself from ")}`);
  if (faith.tenets?.length) lines.push(`Holds that ${faith.tenets.join("; ")}`);
  if (faith.followers?.length) lines.push(`Shared with ${faith.followers.map(nameOf).join(", ")}`);
  if (faith.heretics?.length) lines.push(`Heresy or parent faith followed by ${faith.heretics.map(nameOf).join(", ")}`);
  if (faith.unbelievers?.length) lines.push(`Other creeds: ${faith.unbelievers.map(nameOf).join(", ")}`);
  return { title: faith.name, lines };
}

export const PLACE_LABELS = {
  capital: "Capital",
  city: "City",
  port: "Port",
  fortress: "Fortress",
  holy_site: "Holy site",
  monument: "Monument",
  battlefield: "Battlefield",
};
const PLACE_CAUSES = { war: "sacked in a war", disaster: "destroyed by a disaster", abandonment: "abandoned" };
const PLACE_RANK = ["capital", "city", "port", "fortress", "holy_site", "monument", "battlefield"];

/**
 * One place from `GET /state` `places` or `GET .../details` `places`: `title` (its name), `status`
 * (`standing` or `ruin`) and plain-language lines. `regionName` names a region number.
 */
export function describePlace(place, regionName = (r) => `region ${r}`) {
  const label = PLACE_LABELS[place.kind] ?? "Place";
  const ruin = place.fell !== null && place.fell !== undefined;
  const lines = [`${ruin ? "Ruined " : ""}${label.toLowerCase()} in ${regionName(place.region)}`];
  lines.push(`Founded ${formatYear(place.founded)}`);
  if (ruin) lines.push(`Fell ${formatYear(place.fell)}${PLACE_CAUSES[place.cause] ? `: ${PLACE_CAUSES[place.cause]}` : ""}`);
  return { title: place.name, status: ruin ? "ruin" : "standing", lines };
}

/**
 * The one mark to draw on the map for a region's places: the most important standing place,
 * else the most important ruin (`{ kind, ruin }`), or null when there are none.
 */
export function placeMark(places) {
  const rank = (kind) => (PLACE_RANK.includes(kind) ? PLACE_RANK.indexOf(kind) : PLACE_RANK.length); // (unknown last)
  const pick = (list) => [...list].sort((a, b) => rank(a.kind) - rank(b.kind))[0];
  const standing = (places ?? []).filter((p) => p.fell === null || p.fell === undefined);
  if (standing.length) return { kind: pick(standing).kind, ruin: false };
  const fallen = (places ?? []).filter((p) => p.fell !== null && p.fell !== undefined);
  return fallen.length ? { kind: pick(fallen).kind, ruin: true } : null;
}

/**
 * The name to write beside a region's mark: the same place `placeMark` draws (the most important
 * standing place, else the most important ruin), or "" when there is none or it has no name.
 */
export function placeLabel(places) {
  const rank = (kind) => (PLACE_RANK.includes(kind) ? PLACE_RANK.indexOf(kind) : PLACE_RANK.length);
  const pick = (list) => [...list].sort((a, b) => rank(a.kind) - rank(b.kind))[0];
  const standing = (places ?? []).filter((p) => p.fell === null || p.fell === undefined);
  const fallen = (places ?? []).filter((p) => p.fell !== null && p.fell !== undefined);
  const chosen = standing.length ? pick(standing) : fallen.length ? pick(fallen) : null;
  return chosen && typeof chosen.name === "string" ? chosen.name : "";
}

/** Draws one place marker of `kind` centred on (x, y): a ruin is hollow and grey. */
export function drawPlaceMark(ctx, kind, ruin, x, y, r) {
  ctx.save();
  ctx.lineWidth = 1.5;
  ctx.strokeStyle = ruin ? "#555" : "#111";
  ctx.fillStyle = ruin ? "rgba(255,255,255,0)" : "#fff";
  ctx.beginPath();
  if (kind === "capital") {
    for (let k = 0; k < 10; k++) { // a five-pointed star
      const rad = k % 2 === 0 ? r * 1.5 : r * 0.65;
      const a = -Math.PI / 2 + (k * Math.PI) / 5;
      ctx.lineTo(x + rad * Math.cos(a), y + rad * Math.sin(a));
    }
    ctx.closePath();
  } else if (kind === "fortress") {
    ctx.moveTo(x, y - r); ctx.lineTo(x + r, y + r); ctx.lineTo(x - r, y + r); ctx.closePath();
  } else if (kind === "port") {
    ctx.arc(x, y, r * 0.9, 0, 2 * Math.PI);
  } else if (kind === "holy_site") {
    ctx.moveTo(x, y - r); ctx.lineTo(x, y + r); ctx.moveTo(x - r, y); ctx.lineTo(x + r, y);
  } else if (kind === "monument") {
    ctx.moveTo(x, y - r); ctx.lineTo(x + r, y); ctx.lineTo(x, y + r); ctx.lineTo(x - r, y); ctx.closePath();
  } else if (kind === "battlefield") {
    ctx.moveTo(x - r, y - r); ctx.lineTo(x + r, y + r); ctx.moveTo(x + r, y - r); ctx.lineTo(x - r, y + r);
  } else {
    ctx.rect(x - r * 0.8, y - r * 0.8, r * 1.6, r * 1.6); // a city, or anything unknown
  }
  if (kind !== "holy_site" && kind !== "battlefield") ctx.fill();
  ctx.stroke();
  ctx.restore();
}

// ---- scars: a time-stamped trait laid over a region (a meteor's crater lake, rich ore) -------------------------------
// The terrain and region borders never change; `GET /state` lists the scars standing at the year shown.

export const SCAR_LABELS = { lake: "Crater lake", rich: "Rich ore", mountain: "Raised ground", dead: "Dead zone" };
const SCAR_TINTS = { lake: [58, 112, 176], dead: [112, 98, 84] };

/** The [r, g, b] a scar tints its region toward (water-blue for a lake), or null when it only gets a symbol. */
export function scarTint(scar) {
  return SCAR_TINTS[scar?.kind] ?? null;
}

/** How strongly a tinting scar colours its region (0..1; a full-strength lake is mostly water). */
export function scarTintAmount(scar) {
  const strength = Number.isFinite(scar?.strength) ? Math.min(1, Math.max(0, scar.strength)) : 0;
  return 0.8 * strength;
}

/** The scars of `GET /state` as a sorted list of `{ region, kind, scar }` (unknown kinds and junk are left out). */
export function scarMarks(scars) {
  return Object.entries(scars ?? {})
    .filter(([key, scar]) => /^\d+$/.test(key) && scar && typeof scar.kind === "string" && scar.kind in SCAR_LABELS)
    .map(([key, scar]) => ({ region: Number(key), kind: scar.kind, scar }))
    .sort((a, b) => a.region - b.region);
}

/** One scar in plain words: `title` and `lines` (what it is, since when, and when the land recovers). */
export function describeScar(scar, regionName = (r) => `region ${r}`, region = null) {
  const label = SCAR_LABELS[scar.kind] ?? "Scar";
  const lines = [region === null ? label : `${label} in ${regionName(region)}`];
  lines.push(`Since ${formatYear(scar.from)}`);
  lines.push(scar.until === null || scar.until === undefined ? "Lasts for ever" : `${scar.kind === "dead" ? "Lifted" : "Recovers"} in ${formatYear(scar.until)}`);
  return { title: label, lines };
}

/** Draws one scar marker of `kind` centred on (x, y): a lake is a blue pool with ripples, rich ground a gold gem. */
export function drawScarMark(ctx, kind, x, y, r) {
  ctx.save();
  ctx.lineWidth = 1.5;
  ctx.strokeStyle = "#111";
  ctx.beginPath();
  if (kind === "lake") {
    ctx.ellipse(x, y, r * 1.4, r * 0.95, 0, 0, 2 * Math.PI);
    ctx.fillStyle = "#6fa8e6";
    ctx.fill();
    ctx.stroke();
    ctx.beginPath(); // ripples
    ctx.moveTo(x - r * 0.8, y - r * 0.2); ctx.quadraticCurveTo(x - r * 0.4, y - r * 0.6, x, y - r * 0.2); ctx.quadraticCurveTo(x + r * 0.4, y + r * 0.2, x + r * 0.8, y - r * 0.2);
    ctx.moveTo(x - r * 0.5, y + r * 0.35); ctx.quadraticCurveTo(x - r * 0.2, y + r * 0.05, x + r * 0.1, y + r * 0.35);
    ctx.lineWidth = 1;
    ctx.strokeStyle = "#fff";
    ctx.stroke();
  } else if (kind === "rich") {
    ctx.moveTo(x - r, y - r * 0.4); ctx.lineTo(x - r * 0.5, y - r); ctx.lineTo(x + r * 0.5, y - r); ctx.lineTo(x + r, y - r * 0.4); ctx.lineTo(x, y + r); ctx.closePath();
    ctx.fillStyle = "#f0c64a";
    ctx.fill();
    ctx.stroke();
    ctx.beginPath(); // facets
    ctx.moveTo(x - r, y - r * 0.4); ctx.lineTo(x + r, y - r * 0.4); ctx.moveTo(x - r * 0.5, y - r); ctx.lineTo(x, y + r); ctx.moveTo(x + r * 0.5, y - r); ctx.lineTo(x, y + r);
    ctx.lineWidth = 1;
    ctx.stroke();
  } else if (kind === "mountain") {
    ctx.moveTo(x - r * 1.2, y + r * 0.8); ctx.lineTo(x, y - r); ctx.lineTo(x + r * 1.2, y + r * 0.8); ctx.closePath();
    ctx.fillStyle = "#b9b29c";
    ctx.fill();
    ctx.stroke();
  } else {
    ctx.arc(x, y, r, 0, 2 * Math.PI); // dead land: a crossed circle
    ctx.fillStyle = "#8a7a68";
    ctx.fill();
    ctx.stroke();
    ctx.beginPath();
    ctx.moveTo(x - r * 0.6, y - r * 0.6); ctx.lineTo(x + r * 0.6, y + r * 0.6); ctx.moveTo(x + r * 0.6, y - r * 0.6); ctx.lineTo(x - r * 0.6, y + r * 0.6);
    ctx.stroke();
  }
  ctx.restore();
}

// ---- dead zones: land the DM declares hard (or impossible) to live on, from a chosen year ---------------------------
// The brush paints cells (a Set of y * width + x), the server maps them to regions (`POST .../zone-preview`), and
// applying lays a pinned `zone` event; the terrain, regions and layout never change.

/** Most cells one preview may send, and most regions one zone may name (the server's limits). */
export const ZONE_MAX_CELLS = 200000;
export const ZONE_MAX_REGIONS = 5000;

/**
 * Paint a round brush of `radius` cells (0 = one cell) centred on (cx, cy) into `painted`, clipped to the map and
 * to `ZONE_MAX_CELLS`. Returns how many cells were new.
 */
export function paintDisc(painted, cx, cy, radius, width, height) {
  let added = 0;
  const r = Math.max(0, Math.floor(radius));
  for (let dy = -r; dy <= r; dy++) {
    for (let dx = -r; dx <= r; dx++) {
      if (dx * dx + dy * dy > r * r + r) continue; // (a disc: radius 1 is the 3x3 square, radius 2 drops its corners)
      const x = cx + dx;
      const y = cy + dy;
      if (x < 0 || y < 0 || x >= width || y >= height) continue;
      const key = y * width + x;
      if (painted.has(key)) continue;
      if (painted.size >= ZONE_MAX_CELLS) return added;
      painted.add(key);
      added += 1;
    }
  }
  return added;
}

/** The body of `POST .../zone-preview` for painted cells: `[x, y]` pairs in row order, or null when nothing is painted. */
export function zonePreviewBody(painted, width, minCover = 0.5) {
  if (!painted.size) return null;
  const cells = [...painted].sort((a, b) => a - b).map((key) => [key % width, Math.floor(key / width)]);
  return { cells, min_cover: minCover };
}

/** Add `id` to the picked regions, or take it out when already there (sorted, a new array). */
export function toggleRegion(regions, id) {
  const set = new Set(regions);
  if (set.has(id)) set.delete(id);
  else set.add(id);
  return [...set].sort((a, b) => a - b);
}

/** A year typed in a form field: its number, or `fallback` when blank or not a finite number. */
export function parseYear(text, fallback) {
  const trimmed = String(text ?? "").trim();
  if (trimmed === "") return fallback;
  const value = Number(trimmed);
  return Number.isFinite(value) ? value : fallback;
}

/**
 * The body of `POST .../zones` from the form values, or `{ error }` saying what is missing. `until` null means for
 * ever; `strength` is above 0 and at most 1; a lifting (`action: "clear"`) needs no strength.
 */
export function zoneRequest({ action = "paint", time, regions, strength = 1, until = null, label = "" }) {
  if (!Array.isArray(regions) || regions.length === 0) return { error: "Pick or paint at least one region first." };
  if (regions.length > ZONE_MAX_REGIONS) return { error: `A zone may cover at most ${ZONE_MAX_REGIONS} regions.` };
  if (!Number.isFinite(time)) return { error: "Give the year the zone takes effect." };
  const body = { action, time, regions: [...regions] };
  if (action === "clear") return { body };
  if (!Number.isFinite(strength) || strength <= 0 || strength > 1) return { error: "Strength must be above 0 and at most 1." };
  if (until !== null && until !== undefined) {
    if (!Number.isFinite(until) || until <= time) return { error: "The zone must end after the year it starts." };
    body.until = until;
  }
  body.strength = strength;
  const name = String(label ?? "").trim();
  if (name) body.label = name.slice(0, 120);
  return { body };
}

/** The line under the brush: how many regions are covered, and which (the first few by name). */
export function zoneSummary(names, shown = 4) {
  if (!names.length) return "No region is covered yet.";
  const listed = names.slice(0, shown).join(", ");
  const more = names.length > shown ? ` and ${names.length - shown} more` : "";
  return `${names.length} region${names.length === 1 ? "" : "s"}: ${listed}${more}.`;
}

/** What a zone of this strength does, in plain words (the server's thresholds: settlement stops from 0.9, a wall from 0.5). */
export function describeZoneStrength(strength) {
  const pct = Math.round(Math.min(1, Math.max(0, strength)) * 100);
  const parts = [`supports ${100 - pct}% of the usual people`];
  if (strength >= 0.9) parts.push("nobody can settle it");
  if (strength >= 0.5) parts.push("a wall that can split a realm in two (“Chance a cut-off province secedes” in Settings must be above 0)");
  return parts.join("; ");
}

/** What each rule setting (`SimParams` field) is called on the settings forms. */
export const SIM_LABELS = {
  people_per_cell: "People per plains cell", growth_rate: "Growth rate / year", action_interval: "Years between decisions",
  founding_fraction: "Starting population share", expansion_threshold: "Crowding before expanding",
  war_chance: "War chance", war_duration: "War length (years)", truce_years: "Truce (years)",
  stalemate_chance: "Stalemate chance", defender_bonus: "Defender bonus", min_viable_population: "Smallest viable people",
  sea_range: "Sea range (cells; 0 = none)", sea_settlement_chance: "Sea settlement chance",
  alliance_chance: "Alliance chance", alliance_duration: "Alliance length (years)", betrayal_chance: "Betrayal chance",
  intervention_chance: "Allies joining wars", trade_chance: "Trade chance", trade_duration: "Trade route length (years)",
  trade_bonus: "Trade bonus", disaster_rate: "Disasters per century", cataclysm_chance: "Cataclysm chance",
  ruin_years: "Ruin recovery (years)", split_chance: "Chance an overextended people splits",
  cohesion_share: "Share of the map a middling people holds", collapse_share: "Share of the map where a realm may shatter",
  civil_war_share: "Share of its land that rebels take", max_peoples: "Most peoples alive (no splits above)", culture_affinity: "Kinship between cultures (0 = none)", faith_effect: "Effect of shared or rival faiths (0 = none)",
  land_value: "Worth of coasts, ore and good soil (0 = none)",
  isolation_effect: "Chance a cut-off province secedes (0 = none)",
  place_effect: "Extra people a capital, port or city supports (0 = none)",
  sea_gap_effect: "Difficulty of crossing wide water (0 = none)",
  sea_bridge: "Extra reach to join far-off islands (cells; 0 = none)",
  barrier_effect: "Difficulty of crossing mountains, hills and rivers (0 = none)",
  road_effect: "How much a road eases the border it crosses (0 = not at all, 1 = as open ground)",
  front_strain: "Strength lost to each extra war a people fights at once (0 = one war at a time)",
  vassal_chance: "Chance a decisive victor binds the loser as a vassal instead of taking land (0 = never)",
  tribute_share: "Share of a vassal's capacity paid to its suzerain", revolt_chance: "Vassal revolt chance",
  vassal_years: "Vassalage length (years)",
  figure_chance: "Chance a new ruler is a key figure: a conqueror, prophet, reformer or builder who acts at once (0 = never)",
  scar_effect: "How often a meteor leaves a crater lake or rich ore in the regions it hits (0 = never)",
  scar_lake_years: "Years before a crater lake dries up and the land recovers (0 = never)",
  figure_effect: "Lingering boost of a conqueror's strength and war odds, or a builder's hold on a large realm (0 = none)",
};

/** The gifts a key figure can have (value, label), for the hand's "crown a figure" order. */
export const GIFTS = [
  ["conqueror", "Conqueror (makes war)"],
  ["prophet", "Prophet (founds a faith)"],
  ["reformer", "Reformer (reforms a faith or culture)"],
  ["builder", "Builder (raises a monument)"],
];

/** What the DM's hand can order (value, label), and the kinds of disaster it can send. */
export const HAND_ORDERS = [
  ["disaster", "A disaster strikes"],
  ["war", "One people declares war"],
  ["alliance", "Two peoples ally"],
  ["break_alliance", "An alliance is broken"],
  ["open_trade", "A trade route opens"],
  ["close_trade", "A trade route closes"],
  ["vassalize", "A people bows to another as its vassal"],
  ["release_vassal", "A vassal is released"],
  ["crown_figure", "A key figure takes the throne"],
  ["end_figure", "A key figure's reign ends"],
  ["extinction", "A people dies out"],
];
/** Hand orders that name one people (not two). */
export const ONE_PEOPLE_ORDERS = ["extinction", "crown_figure", "end_figure"];
export const DISASTERS = ["flood", "earthquake", "volcano", "wildfire", "drought", "blizzard", "plague", "meteor"];

export const SIDE_MIN_REM = 24;
export const SIDE_MAX_REM = 60;
export const SIDE_DEFAULT_REM = 32;

/**
 * The side panel's width in rem kept within [`SIDE_MIN_REM`, `SIDE_MAX_REM`] (and no wider than
 * `maxFit` rem, when the window is small), rounded to a quarter rem; anything that is not a finite
 * number gives the default.
 */
export function clampSideWidth(rem, maxFit = SIDE_MAX_REM) {
  const value = rem === null || rem === "" || typeof rem === "boolean" ? NaN : Number(rem); // (null is not 0)
  if (!Number.isFinite(value)) return SIDE_DEFAULT_REM;
  const ceiling = Math.max(SIDE_MIN_REM, Math.min(SIDE_MAX_REM, maxFit));
  return Math.round(Math.min(ceiling, Math.max(SIDE_MIN_REM, value)) * 4) / 4;
}

/**
 * The tab to select after pressing `key` on tab number `index` of `count` (Left/Right wrap around,
 * Home/End jump to the ends), or null for a key that does not move between tabs.
 */
export function tabAfterKey(key, index, count) {
  if (count <= 0) return null;
  if (key === "ArrowRight") return (index + 1) % count;
  if (key === "ArrowLeft") return (index - 1 + count) % count;
  if (key === "Home") return 0;
  if (key === "End") return count - 1;
  return null;
}

export const ZOOM_MIN = 1;
export const ZOOM_MAX = 8;
const ZOOM_FACTOR = 1.25;

/** A border's character in words, from its barrier strength (0 open .. 1 a wall; junk reads as open). */
export function borderWord(barrier) {
  const b = Number(barrier);
  if (!Number.isFinite(b) || b < 0.15) return "open";
  if (b < 0.45) return "rough going";
  if (b < 0.58) return "over hills";
  if (b < 0.62) return "over a river"; // a river crossing is exactly 0.6 (RIVER_BARRIER)
  if (b < 0.8) return "over hills";
  return "across mountains";
}

/** Does a road join this region pair? `links` is the set of "low|high" keys built by `roadLinkSet`. */
export function roadLinkSet(links) {
  return new Set((links ?? []).map(([a, b]) => `${Math.min(a, b)}|${Math.max(a, b)}`));
}

/** A border in words: its barrier, and ", with a road" when a road joins the two regions. */
export function borderWithRoad(barrier, linked) {
  return linked ? `${borderWord(barrier)}, with a road` : borderWord(barrier);
}

/**
 * Lays (or, with `erase`, clears) a disc of road cells around `(cx, cy)` into `pending`, a Map from
 * "x,y" to true (a road) or false (cleared). Returns how many cells it touched.
 */
export function brushRoad(pending, cx, cy, radius, erase, width, height) {
  const disc = new Set();
  paintDisc(disc, cx, cy, radius, width, height);
  for (const key of disc) pending.set(`${key % width},${Math.floor(key / width)}`, !erase);
  return disc.size;
}

/** The saved road edits with `pending` laid over them (later wins): the list `PUT .../roads` takes. */
export function mergeRoadEdits(saved, pending) {
  const all = new Map(saved.map((e) => [`${e.x},${e.y}`, e.road]));
  for (const [key, road] of pending) all.set(key, road);
  return [...all].map(([key, road]) => {
    const [x, y] = key.split(",").map(Number);
    return { x, y, road };
  });
}

/** Is cell `i` (`x,y`) a road once `pending` is laid over the saved `mask` (a 0/1 array or null)? */
export function isRoadCell(mask, pending, i, x, y) {
  const edit = pending.size ? pending.get(`${x},${y}`) : undefined; // (no string key per cell when nothing is unsaved)
  return edit === undefined ? Boolean(mask && mask[i]) : edit;
}

/**
 * A scale bar for the map: the longest "nice" distance (1, 2 or 5 times a power of ten kilometres) whose bar fits
 * in `maxPx` pixels, given `kmPerCell` and the pixels one cell is shown at. Null when there is no usable scale.
 */
export function scaleBar(kmPerCell, pxPerCell, maxPx = 120) {
  if (!(kmPerCell > 0) || !(pxPerCell > 0) || !Number.isFinite(kmPerCell) || !Number.isFinite(pxPerCell)) return null;
  const fits = (maxPx / pxPerCell) * kmPerCell;
  if (!(fits > 0) || !Number.isFinite(fits)) return null;
  const power = Math.pow(10, Math.floor(Math.log10(fits)));
  const km = [5, 2, 1].map((m) => m * power).find((v) => v <= fits) ?? power;
  return { km, px: (km / kmPerCell) * pxPerCell, label: `${Number(km.toPrecision(3))} km` };
}

/**
 * The year the time slider shows after the project's years change: a viewer resting at the old
 * last year follows the new one (so a longer simulation does not leave the slider at 1000), anyone
 * earlier stays put, and the result is kept within [`start`, `newEnd`].
 */
export function timeAfterChange(time, oldEnd, newStart, newEnd) {
  const follows = !Number.isFinite(time) || (Number.isFinite(oldEnd) && time >= oldEnd);
  const wanted = follows ? newEnd : time;
  return Math.min(newEnd, Math.max(newStart, wanted));
}

/** The year playback moves to from `time`: one `step` on, never past `end`. */
export function nextPlayTime(time, step, end) {
  return Math.min(end, time + Math.max(1, step));
}

/** The next variant number to try: one past the highest in `variants` (1 when there are none). */
export function nextVariant(variants) {
  return variants.reduce((high, v) => Math.max(high, v), 0) + 1;
}

/** Whether the map at `time` must come from the re-rolled future: a variant chosen and `time` past the freeze. */
export function usesVariant(freeze, variant, time) {
  return Number.isFinite(freeze) && Number.isFinite(variant) && time > freeze;
}

/** Where the freeze mark sits along the slider, 0..1 (`null` when nothing is frozen or the span is empty). */
export function freezeFraction(freeze, start, end) {
  if (!Number.isFinite(freeze) || !(end > start)) return null;
  return Math.min(1, Math.max(0, (freeze - start) / (end - start)));
}

/** `zoom` kept within [`ZOOM_MIN`, `ZOOM_MAX`]; anything that is not a finite number gives the minimum. */
export function clampZoom(zoom) {
  const value = Number(zoom);
  if (!Number.isFinite(value)) return ZOOM_MIN;
  return Math.min(ZOOM_MAX, Math.max(ZOOM_MIN, value));
}

/**
 * The zoom a pinch gives: the zoom when the second finger landed, scaled by how far the fingers
 * have moved apart or together since (`startDistance` -> `distance`), kept within the limits. A
 * start distance that is not positive (both fingers on one spot) leaves the zoom unchanged.
 */
export function pinchZoom(startZoom, startDistance, distance) {
  if (!(startDistance > 0) || !Number.isFinite(distance) || distance < 0) return clampZoom(startZoom);
  return clampZoom(startZoom * (distance / startDistance));
}

/** A zoom read back from storage: `clampZoom` of it, or fit (1) when it is missing or not a number. */
export function savedZoom(raw) {
  if (raw === null || raw === undefined || raw === "") return ZOOM_MIN;
  return clampZoom(Number(raw));
}

/**
 * The zoom one step in (`direction` > 0) or out (`direction` < 0) from `zoom`: a fixed factor per
 * step, clamped, rounded to a thousandth, and snapping back to exactly 1 when within a hair of it.
 * A direction of 0 changes nothing.
 */
export function zoomStep(zoom, direction) {
  if (!direction) return clampZoom(zoom);
  const next = clampZoom(zoom * (direction > 0 ? ZOOM_FACTOR : 1 / ZOOM_FACTOR));
  const rounded = Math.round(next * 1000) / 1000;
  return rounded < 1.02 ? ZOOM_MIN : rounded;
}

/**
 * The scroll offsets that keep the map point under the pointer fixed while the zoom changes from
 * `oldZoom` to `newZoom`. `pointerX`/`pointerY` are the pointer's position inside the scrolling frame
 * (not the page); the result is never negative (the browser clamps it to the far edge).
 */
export function scrollForZoom({ scrollLeft, scrollTop, pointerX, pointerY, oldZoom, newZoom }) {
  const ratio = newZoom / oldZoom;
  return {
    left: Math.max(0, (scrollLeft + pointerX) * ratio - pointerX),
    top: Math.max(0, (scrollTop + pointerY) * ratio - pointerY),
  };
}

/** How far an arrow key pans a frame of the given size (a tenth of it), or null for other keys. */
export function panStep(key, width, height) {
  const dx = Math.max(8, Math.round(width / 10));
  const dy = Math.max(8, Math.round(height / 10));
  if (key === "ArrowLeft") return { dx: -dx, dy: 0 };
  if (key === "ArrowRight") return { dx, dy: 0 };
  if (key === "ArrowUp") return { dx: 0, dy: -dy };
  if (key === "ArrowDown") return { dx: 0, dy };
  return null;
}
