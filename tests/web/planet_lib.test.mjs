import test from "node:test";
import assert from "node:assert/strict";
import {
  dragView, eventText, globePoint, globePosition, labelSpots, pack, paintFlat, paintGlobe, pixelLonLat, rasterPixel, scarTints, viewBasis,
} from "../../src/cartulary/web/planet_lib.js";

const near = (a, b, eps = 1e-9) => assert.ok(Math.abs(a - b) < eps, `${a} is not within ${eps} of ${b}`);

test("the globe maths agrees with the Python reference (cartulary.planet.render)", () => {
  const [lon, lat] = globePoint(30, 70, 100, 40, 25);
  near(lon, 16.419362437566317, 1e-9);
  near(lat, -0.803494696059965, 1e-9);
  const [px, py] = globePosition(60, -10, 100, 40, 25);
  near(px, 66.84120444167326, 1e-9);
  near(py, 77.42383206864939, 1e-9);
  assert.equal(globePosition(-140, 0, 100, 40, 25), null);
});

test("the middle of the view is the place looked at, and the corners are outside the disc", () => {
  for (const [lon0, lat0] of [[0, 0], [75, -30], [-120, 60]]) {
    const [lon, lat] = globePoint(50, 50, 100, lon0, lat0);
    near(lon, lon0, 1e-9);
    near(lat, lat0, 1e-9);
    const [x, y] = globePosition(lon0, lat0, 100, lon0, lat0);
    near(x, 50, 1e-9);
    near(y, 50, 1e-9);
  }
  assert.equal(globePoint(0, 0, 100, 0, 0), null);
  assert.equal(globePoint(99.9, 0.1, 100, 0, 0), null);
});

test("a click and the marker it makes agree, for a spread of views", () => {
  for (const lon0 of [-170, -60, 0, 33, 120]) {
    for (const lat0 of [-70, -20, 0, 45, 80]) {
      for (const [px, py] of [[20, 30], [50, 50], [70, 80], [35, 65]]) {
        const spot = globePoint(px, py, 100, lon0, lat0);
        if (!spot) continue;
        const back = globePosition(spot[0], spot[1], 100, lon0, lat0);
        near(back[0], px, 1e-6);
        near(back[1], py, 1e-6);
      }
    }
  }
});

test("east is to the right and north is up, and the far side hides its markers", () => {
  const east = globePosition(30, 0, 100, 0, 0);
  const north = globePosition(0, 30, 100, 0, 0);
  assert.ok(east[0] > 50);
  near(east[1], 50, 1e-9);
  assert.ok(north[1] < 50);
  near(north[0], 50, 1e-9);
  assert.equal(globePosition(180, 0, 100, 0, 0), null);
  assert.equal(globePosition(0, -90, 100, 0, 80), null);
  assert.deepEqual(Object.keys(viewBasis(10, 20)), ["east", "north", "toward"]);
});

test("raster pixels and longitudes/latitudes convert both ways and wrap at the seam", () => {
  assert.deepEqual(rasterPixel(-180, 90, 720, 360), { col: 0, row: 0 });
  assert.deepEqual(rasterPixel(179.999, -90, 720, 360), { col: 719, row: 359 });
  assert.deepEqual(rasterPixel(181, 0, 720, 360), rasterPixel(-179, 0, 720, 360)); // wraps
  assert.deepEqual(rasterPixel(540, 0, 720, 360), rasterPixel(180, 0, 720, 360));
  const [lon, lat] = pixelLonLat(100, 50, 720, 360);
  assert.deepEqual(rasterPixel(lon, lat, 720, 360), { col: 100, row: 50 });
});

test("dragging turns the globe toward the drag, wraps longitude and stops short of the poles", () => {
  const [lon, lat] = dragView(0, 0, 50, 0, 200);
  assert.ok(lon < 0); // the surface follows the pointer: dragging right shows what lay to the west
  near(lat, 0);
  const [wrapped] = dragView(170, 0, -100, 0, 200);
  assert.ok(wrapped >= -180 && wrapped <= 180);
  assert.equal(dragView(0, 80, 0, -1000, 200)[1], -89);
  assert.equal(dragView(0, 80, 0, 1000, 200)[1], 89);
});

test("the flat projection tints owned land, marks borders and the selection, and wraps its seam", () => {
  // 4 x 2: regions 0 | 1 on the left half, water on the right; terrain 1 = land, 0 = water
  const regions = Int32Array.from([0, 1, -1, 0, 0, 1, -1, 0]);
  const terrain = Uint8Array.from([1, 1, 0, 1, 1, 1, 0, 1]);
  const colors = [[0, 0, 255], [0, 200, 0]];
  const tints = { 0: [255, 0, 0] };
  const plain = paintFlat(4, 2, regions, terrain, colors, tints, { borders: false });
  assert.equal(plain[2], pack([0, 0, 255])); // water untouched
  assert.notEqual(plain[0], pack([0, 200, 0])); // owned land is tinted
  assert.equal(plain[1], pack([0, 200, 0])); // unowned land is plain
  const walled = paintFlat(4, 2, regions, terrain, colors, tints, { borders: true });
  assert.notEqual(walled[0], plain[0]); // a border darkens
  assert.equal(walled[3], plain[3]); // column 3 and column 0 are both region 0: no wall at the seam
  const seam = Int32Array.from([0, -1, -1, 1]);
  const seamWalls = paintFlat(4, 1, seam, Uint8Array.from([1, 0, 0, 1]), colors, { 0: [255, 0, 0], 1: [0, 255, 0] });
  const seamPlain = paintFlat(4, 1, seam, Uint8Array.from([1, 0, 0, 1]), colors, { 0: [255, 0, 0], 1: [0, 255, 0] }, { borders: false });
  assert.notEqual(seamWalls[3], seamPlain[3]); // region 1 meets region 0 across the seam
  const picked = paintFlat(4, 2, regions, terrain, colors, tints, { borders: false, selected: 1 });
  assert.notEqual(picked[1], plain[1]);
});

test("vassal ties are drawn in gold between a suzerain's and a vassal's land", () => {
  const regions = Int32Array.from([0, 1, 1, 0]);
  const terrain = Uint8Array.from([1, 1, 1, 1]);
  const colors = [[0, 0, 0], [10, 10, 10]];
  const tints = { 0: [255, 0, 0], 1: [0, 255, 0] };
  const out = paintFlat(4, 1, regions, terrain, colors, tints, {
    borders: false, owners: ["a", "b"], ties: [{ suzerain: "a", vassal: "b" }],
  });
  assert.equal(out[0], pack([232, 190, 70]));
  assert.notEqual(out[3], pack([232, 190, 70]));
});

test("the globe reads the flat projection: the middle shows the place it is turned toward", () => {
  const w = 72;
  const h = 36;
  const flat = new Uint32Array(w * h);
  for (let y = 0; y < h; y++) for (let x = 0; x < w; x++) flat[y * w + x] = pack([x * 3, y * 6, 100]);
  const size = 41;
  const out = paintGlobe(flat, w, h, size, 90, 0, new Uint32Array(size * size));
  const centre = out[20 * size + 20];
  const { col, row } = rasterPixel(90, 0, w, h);
  assert.equal(centre, flat[row * w + col]);
  assert.equal(out[0], pack([14, 18, 28])); // outside the disc
  const lit = out.reduce((n, v) => n + (v !== pack([14, 18, 28]) ? 1 : 0), 0);
  assert.ok(Math.abs(lit - (Math.PI / 4) * size * size) < 0.05 * size * size);
});

test("event text names peoples and regions, and leaves unknown ones readable", () => {
  const text = "The {people:ar} take {region:7} from the {people:zz}.";
  const names = { ar: "Arem" };
  assert.equal(eventText(text, (id) => names[id] ?? id, (n) => `Region ${n}`), "The Arem take Region 7 from the zz.");
});

// ---- the setup dialog's pure helpers ---------------------------------------------------------

import { traitSummary, uniqueId } from "../../src/cartulary/web/planet_setup.js";

test("a people's summary names the traits that stand out from the middling", () => {
  const people = { belligerence: 0.9, martial: 0.5, ambition: 0.1, seafaring: 0.5, sociability: 0.5, mercantilism: 0.5, honor: 0.5, cohesion: 0.7 };
  assert.equal(traitSummary(people), "Belligerence 90% · Ambition 10% · Cohesion 70%");
  assert.equal(traitSummary({ ...people, belligerence: 0.5, ambition: 0.5, cohesion: 0.5 }).split(" · ").length, 3);
});

test("a new people gets an id from its name that no other people has", () => {
  assert.equal(uniqueId("Red Fords", new Set()), "red-fords");
  assert.equal(uniqueId("Red Fords", new Set(["red-fords"])), "red-fords-2");
  assert.equal(uniqueId("Red Fords", new Set(["red-fords", "red-fords-2"])), "red-fords-3");
  assert.equal(uniqueId("   ", new Set()), "people");
});

// ---- editing the history: the hand's request and the log's badges ----------------------------

import { eventBadges, handRequest } from "../../src/cartulary/web/planet_edit.js";

test("a hand order becomes a request body, or says what is missing", () => {
  const base = { order: "war", time: 120, first: "a", second: "b", region: null, disaster: "flood", severity: 0.5 };
  assert.deepEqual(handRequest(base).json, { order: "war", time: 120, actors: ["a", "b"] });
  assert.match(handRequest({ ...base, second: "a" }).error, /two different/);
  assert.match(handRequest({ ...base, second: null }).error, /two different/);
  assert.deepEqual(handRequest({ ...base, order: "extinction", second: null }).json, { order: "extinction", time: 120, actors: ["a"] });
  assert.match(handRequest({ ...base, order: "extinction", first: "" }).error, /living people/);
  assert.match(handRequest({ ...base, time: Number.NaN }).error, /year/);
  assert.deepEqual(handRequest({ ...base, order: "crown_figure", second: null, gift: "prophet", name: "  Ira " }).json, { order: "crown_figure", time: 120, actors: ["a"], gift: "prophet", name: "Ira" });
  assert.equal(handRequest({ ...base, order: "crown_figure", second: null, gift: "builder", name: " " }).json.name, undefined);
  assert.match(handRequest({ ...base, order: "crown_figure", second: null }).error, /gift/);
  assert.deepEqual(handRequest({ ...base, order: "end_figure", second: null }).json, { order: "end_figure", time: 120, actors: ["a"] });
  assert.match(handRequest({ ...base, order: "disaster" }).error, /Select a region/);
  assert.deepEqual(handRequest({ ...base, order: "disaster", region: 7 }).json, { order: "disaster", time: 120, region: 7, disaster: "flood", severity: 0.5 });
  assert.deepEqual(handRequest({ ...base, order: "disaster", region: 0 }).json.region, 0); // (region 0 is a region)
});

test("log rows show whose fact a pinned event is, and flag a pin that could not happen", () => {
  assert.deepEqual(eventBadges({ pinned: false, source: "sim", warning: false }), []);
  assert.deepEqual(eventBadges({ pinned: true, source: "dm", warning: false }), ["yours"]);
  assert.deepEqual(eventBadges({ pinned: true, source: "sim", warning: false }), ["pinned"]);
  assert.deepEqual(eventBadges({ pinned: false, source: "sim", warning: true }), ["could not happen"]);
});

// ---- colour-by and the log filters -----------------------------------------------------------

import { NO_GROUP, colorOf, filterEvents, legendFor, regionTints } from "../../src/cartulary/web/planet_lib.js";

const WORLD = {
  owners: ["a", "b", null, "a", "c"],
  peoples: {
    a: { color: "#ff0000", culture: { id: "cul-x", name: "Xan" }, faith: null },
    b: { color: "#00ff00", culture: { id: "cul-x", name: "Xan" }, faith: { id: "fa-1", name: "The Way" } },
    c: { color: "#0000ff", culture: null, faith: null },
  },
};

test("a people's land is coloured by the people, its culture or its faith", () => {
  assert.equal(colorOf(WORLD, "a", "people"), "#ff0000");
  assert.equal(colorOf(WORLD, "a", "culture"), colorOf(WORLD, "b", "culture")); // one culture, one colour
  assert.notEqual(colorOf(WORLD, "a", "culture"), "#ff0000");
  assert.equal(colorOf(WORLD, "a", "faith"), NO_GROUP); // no faith: grey
  assert.notEqual(colorOf(WORLD, "b", "faith"), NO_GROUP);
  assert.equal(colorOf(WORLD, "nobody", "culture"), NO_GROUP);
  const tints = regionTints(WORLD, "people");
  assert.deepEqual(tints[0], [255, 0, 0]);
  assert.equal(tints[2], undefined); // unowned land has no tint
  assert.deepEqual(Object.keys(tints), ["0", "1", "3", "4"]);
});

test("the colour key lists each culture or faith that holds land, biggest first", () => {
  assert.deepEqual(legendFor(WORLD, "people"), []); // (the peoples list is the key for that)
  const cultures = legendFor(WORLD, "culture");
  assert.deepEqual(cultures.map((g) => [g.name, g.regions]), [["Xan", 3], ["No culture", 1]]);
  assert.deepEqual(legendFor(WORLD, "faith").map((g) => [g.name, g.regions]), [["No faith", 3], ["The Way", 1]]);
  assert.deepEqual(legendFor(null, "culture"), []);
});

test("the log filter keeps a kind of event and/or those naming one people", () => {
  const events = [
    { kind: "war_declared", actors: ["a", "b"] },
    { kind: "alliance", actors: ["b", "c"] },
    { kind: "expansion", actors: ["a"] },
    { kind: "trade", actors: ["a", "c"] },
  ];
  assert.equal(filterEvents(events).length, 4);
  assert.deepEqual(filterEvents(events, { category: "military" }).map((e) => e.kind), ["war_declared"]);
  assert.deepEqual(filterEvents(events, { category: "diplomacy" }).map((e) => e.kind), ["alliance", "trade"]);
  assert.deepEqual(filterEvents(events, { person: "c" }).map((e) => e.kind), ["alliance", "trade"]);
  assert.deepEqual(filterEvents(events, { category: "diplomacy", person: "b" }).map((e) => e.kind), ["alliance"]);
  assert.deepEqual(filterEvents(events, { category: "nonsense" }), []);
});

test("the variants note says what the map shows, before and after the freeze", async () => {
  const { variantNote } = await import("../../src/cartulary/web/planet_lib.js");
  assert.equal(variantNote(null, null, 5, null), "");
  assert.match(variantNote(100, null, 150, null), /^Frozen at /);
  assert.match(variantNote(100, 2, 50, null), /matches the real history/);
  assert.match(variantNote(100, 2, 100, null), /matches the real history/, "at the freeze itself it is still the real past");
  const stats = { alive: 5, counts: { wars: 3 } };
  assert.match(variantNote(100, 2, 150, stats), /^Preview: variant 2 .*5 peoples alive, 3 wars so far/);
  assert.doesNotMatch(variantNote(100, 2, 150, null), /null|undefined/);
});

test("the compare rows line peoples up by id and flag what differs", async () => {
  const { compareRows } = await import("../../src/cartulary/web/planet_lib.js");
  const result = {
    current: { alive: 3, counts: { wars: 2, alliances: 1 }, peoples: [
      { id: "a", name: "Axe", alive: true, regions: 4, population: 12000 },
      { id: "b", name: "Bay", alive: false, regions: 0, population: 0 },
    ] },
    alternate: { alive: 2, counts: { wars: 2 }, peoples: [
      { id: "b", name: "Bay", alive: true, regions: 1, population: 50 },
    ] },
  };
  const rows = compareRows(result);
  assert.deepEqual(rows.map((r) => r.label), ["peoples alive", "wars", "alliances", "Axe", "Bay"]);
  assert.deepEqual(rows.map((r) => r.changed), [true, false, true, true, true]);
  assert.equal(rows[3].now, "4 regions, 12,000");
  assert.equal(rows[3].other, "none", "a people missing from the other timeline");
  assert.equal(rows[4].now, "gone");
});

test("label spots keep the heavier of two overlapping labels and drop the rest", () => {
  const kept = labelSpots([
    { id: 1, x: 50, y: 50, lines: ["Karmoor"], weight: 5 },
    { id: 2, x: 55, y: 52, lines: ["Eldfen Wood"], weight: 9 }, // overlaps 1, heavier
    { id: 3, x: 200, y: 50, lines: ["Far"], weight: 1 },
    { id: 4, x: 200, y: 50, lines: [], weight: 99 }, // nothing to write
  ], 6, 10);
  assert.deepEqual(kept.map((c) => c.id), [2, 3]);
});

test("scar tints colour only the regions with a tinting scar, by region number", () => {
  const tints = scarTints({
    4: { kind: "lake", from: 0, until: null, strength: 1 },
    9: { kind: "rich", from: 0, until: null, strength: 1 },
    x: { kind: "lake", from: 0, until: null, strength: 1 },
  });
  assert.deepEqual(tints, { 4: [58, 112, 176] });
  assert.deepEqual(scarTints(undefined), {});
});
