import assert from "node:assert/strict";
import test from "node:test";

import {
  EVENT_CATEGORIES,
  MAX_CORRECTIONS,
  TRAIT_KEYS,
  applyStamp,
  borderMasks,
  correctionCount,
  cellAt,
  debounce,
  decodeRle,
  describeRelation,
  describeWarning,
  formatYear,
  hexToRgb,
  kindsFor,
  mix,
  readTraits,
  simplifyPoints,
  slugify,
  undoStamp,
} from "../../src/mapsimulation/web/lib.js";

test("decodeRle expands runs and checks the total", () => {
  assert.deepEqual([...decodeRle([[-1, 2], [3, 3], [0, 1]], 6)], [-1, -1, 3, 3, 3, 0]);
  assert.throws(() => decodeRle([[1, 2]], 5), /cover 2 cells, expected 5/);
  assert.deepEqual([...decodeRle([], 0)], []);
});

test("slugify produces valid ids", () => {
  assert.equal(slugify("The Ash Clans!"), "the-ash-clans");
  assert.equal(slugify("  Ünïcode  Nämé "), "unicode-name");
  assert.equal(slugify("---"), "");
  assert.equal(slugify("a".repeat(100)).length, 32);
  assert.equal(slugify("ab cd", 4), "ab-c");
  assert.equal(slugify("ab c-", 3), "ab");
  assert.match(slugify("Weird / Name ../x"), /^[a-z0-9][a-z0-9-]*$/);
});

test("formatYear", () => {
  assert.equal(formatYear(12.9), "Year 12");
  assert.equal(formatYear(0), "Year 0");
  assert.equal(formatYear(-5), "5 BE");
  assert.equal(formatYear(-0.5), "1 BE");
});

test("colour helpers", () => {
  assert.deepEqual(hexToRgb("#ff8000"), [255, 128, 0]);
  assert.deepEqual(mix([0, 0, 0], [100, 200, 50], 0.5), [50, 100, 25]);
  assert.deepEqual(mix([10, 20, 30], [90, 80, 70], 0), [10, 20, 30]);
});

test("borderMasks marks where neighbouring labels differ", () => {
  // 3x2:  0 0 1
  //       2 2 1
  const labels = Int32Array.from([0, 0, 1, 2, 2, 1]);
  const { right, below } = borderMasks(labels, 3, 2);
  assert.deepEqual([...right], [0, 1, 0, 0, 1, 0]);
  assert.deepEqual([...below], [1, 1, 0, 0, 0, 0]);
});

test("cellAt maps pointer positions onto grid cells", () => {
  const rect = { left: 10, top: 20, width: 100, height: 50 };
  assert.deepEqual(cellAt(10, 20, rect, 10, 5), { x: 0, y: 0 });
  assert.deepEqual(cellAt(109.9, 69.9, rect, 10, 5), { x: 9, y: 4 });
  assert.equal(cellAt(5, 30, rect, 10, 5), null);
  assert.equal(cellAt(110, 30, rect, 10, 5), null);
  assert.equal(cellAt(50, 70, rect, 10, 5), null);
});

test("debounce keeps only the last call", async () => {
  const calls = [];
  const f = debounce((v) => calls.push(v), 10);
  f(1);
  f(2);
  f(3);
  await new Promise((r) => setTimeout(r, 40));
  assert.deepEqual(calls, [3]);
});

test("describeWarning mentions the year, the kind and the reason", () => {
  const text = describeWarning({ time: 400.5, kind: "war_declared", event_id: "e1", reason: "x is dead" });
  assert.match(text, /Year 400/);
  assert.match(text, /war declared/);
  assert.match(text, /e1/);
  assert.match(text, /x is dead/);
});

test("kindsFor expands chosen categories and ignores unknown ones", () => {
  assert.deepEqual(kindsFor([]), []);
  assert.deepEqual(kindsFor(["military"]), ["war_declared", "war_ended"]);
  assert.deepEqual(kindsFor(new Set(["diplomacy", "nope"])), ["alliance", "treaty_broken", "trade"]);
  assert.deepEqual(kindsFor(["notes", "expansion"]), ["founding", "expansion", "note"]);
});

test("no event kind is in two categories", () => {
  const all = EVENT_CATEGORIES.flatMap((c) => c.kinds);
  assert.equal(new Set(all).size, all.length);
});

test("simplifyPoints drops repeats and keeps the ends when thinning", () => {
  const pts = [{ x: 0, y: 0 }, { x: 0, y: 0 }, { x: 1, y: 0 }, { x: 2, y: 0 }, { x: 3, y: 0 }, { x: 4, y: 0 }];
  assert.deepEqual(simplifyPoints(pts, 10).map((p) => p.x), [0, 1, 2, 3, 4]);
  const thin = simplifyPoints(pts, 3);
  assert.equal(thin.length, 3);
  assert.equal(thin[0].x, 0);
  assert.equal(thin[2].x, 4);
  const long = Array.from({ length: 1000 }, (_, i) => ({ x: i, y: 0 }));
  assert.equal(simplifyPoints(long, 200).length, 200);
  assert.deepEqual(simplifyPoints([], 5), []);
});

test("applyStamp and undoStamp restore earlier paint exactly", () => {
  const paint = new Map([["1,1", "water"]]);
  const first = applyStamp(paint, [{ x: 1, y: 1, terrain: "forest" }, { x: 2, y: 2, terrain: "forest" }]);
  const second = applyStamp(paint, [{ x: 2, y: 2, terrain: "mountain" }]);
  assert.equal(paint.get("2,2"), "mountain");
  undoStamp(paint, second);
  assert.equal(paint.get("2,2"), "forest");
  undoStamp(paint, first);
  assert.deepEqual([...paint], [["1,1", "water"]]);
});

test("correctionCount merges saved and pending cells without double counting", () => {
  const saved = [{ x: 1, y: 1, terrain: "water" }, { x: 2, y: 2, terrain: "water" }];
  const paint = new Map([["1,1", "forest"], ["3,3", "forest"]]);
  assert.equal(correctionCount(saved, paint), 3);
  assert.ok(MAX_CORRECTIONS > 0);
});

test("trait groups cover every axis once and readTraits reads them all", () => {
  assert.deepEqual(
    [...TRAIT_KEYS].sort(),
    ["ambition", "belligerence", "cohesion", "honor", "martial", "mercantilism", "seafaring", "sociability"],
  );
  assert.equal(new Set(TRAIT_KEYS).size, TRAIT_KEYS.length);
  const data = new Map(TRAIT_KEYS.map((k, i) => [k, String(i / 10)]));
  const read = readTraits(data);
  assert.equal(Object.keys(read).length, TRAIT_KEYS.length);
  assert.equal(read[TRAIT_KEYS[3]], 0.3);
});

test("describeRelation ranks war over treaties over trade and tallies the history", () => {
  const name = (id) => id.toUpperCase();
  const base = { at_war: false, allied: false, trading: false, wars: 0, wins: {}, stalemates: 0, alliances: 0, betrayals: {}, routes: 0 };
  assert.equal(describeRelation({ ...base, at_war: true, allied: true }, name).status, "At war");
  assert.equal(describeRelation({ ...base, allied: true, trading: true }, name).status, "Allied, trading");
  assert.equal(describeRelation({ ...base, trading: true }, name).status, "Trading");
  assert.equal(describeRelation(base, name).status, "No standing ties");
  assert.deepEqual(describeRelation(base, name).history, []);
  const full = describeRelation({ ...base, wars: 3, wins: { a: 2 }, stalemates: 1, alliances: 1, betrayals: { b: 2 }, routes: 1 }, name);
  assert.deepEqual(full.history, ["3 wars (A won 2, 1 stalemate)", "1 alliance", "B betrayed the treaty 2 times", "1 trade route"]);
});
