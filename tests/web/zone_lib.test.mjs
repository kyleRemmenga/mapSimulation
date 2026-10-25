import assert from "node:assert/strict";
import test from "node:test";

import {
  EVENT_CATEGORIES,
  SCAR_LABELS,
  ZONE_MAX_CELLS,
  describeScar,
  describeZoneStrength,
  paintDisc,
  parseYear,
  scarTint,
  toggleRegion,
  zonePreviewBody,
  zoneRequest,
  zoneSummary,
} from "../../src/cartulary/web/lib.js";

const LAKE = { kind: "lake", from: 440, until: 740, strength: 1 };

test("a dead zone has its own label, tint and wording, and says when it is lifted", () => {
  const dead = { kind: "dead", from: 300, until: 500, strength: 0.7 };
  assert.equal(SCAR_LABELS.dead, "Dead zone");
  assert.ok(scarTint(dead));
  assert.notDeepEqual(scarTint(dead), scarTint(LAKE), "a dead zone is not tinted like a lake");
  assert.deepEqual(describeScar(dead, (r) => `Region ${r}`, 4).lines, ["Dead zone in Region 4", "Since Year 300", "Lifted in Year 500"]);
  assert.equal(describeScar({ ...dead, until: null }).lines[2], "Lasts for ever");
  assert.ok(EVENT_CATEGORIES.some((c) => c.kinds.includes("zone")), "zone events belong to a filter category");
});

test("paintDisc paints a clipped round brush once and reports the new cells", () => {
  const painted = new Set();
  assert.equal(paintDisc(painted, 5, 5, 0, 10, 10), 1);
  assert.equal(paintDisc(painted, 5, 5, 0, 10, 10), 0, "the same cell twice adds nothing");
  const disc = new Set();
  paintDisc(disc, 5, 5, 2, 20, 20);
  assert.ok(disc.has(5 * 20 + 5) && disc.has(5 * 20 + 7) && disc.has(7 * 20 + 5));
  assert.ok(!disc.has(7 * 20 + 7), "the corners of the square are not in the disc");
  const corner = new Set();
  paintDisc(corner, 0, 0, 3, 10, 10);
  assert.ok([...corner].every((k) => k >= 0 && k < 100), "clipped to the map");
  const edge = new Set();
  paintDisc(edge, 9, 9, 2, 10, 10);
  assert.ok([...edge].every((k) => k < 100 && k % 10 < 10));
  assert.equal(paintDisc(new Set(), -5, -5, 1, 10, 10), 0, "a brush wholly off the map paints nothing");
});

test("paintDisc stops at the server's limit on cells", () => {
  const full = new Set(Array.from({ length: ZONE_MAX_CELLS }, (_, i) => i));
  assert.equal(paintDisc(full, 5000, 20, 3, 100000, 100), 0);
  assert.equal(full.size, ZONE_MAX_CELLS);
});

test("the preview request lists painted cells as x, y pairs in row order", () => {
  assert.equal(zonePreviewBody(new Set(), 10), null);
  const painted = new Set([23, 2, 10]);
  assert.deepEqual(zonePreviewBody(painted, 10), { cells: [[2, 0], [0, 1], [3, 2]], min_cover: 0.5 });
  assert.equal(zonePreviewBody(painted, 10, 0.25).min_cover, 0.25);
});

test("toggleRegion adds a picked region and removes it on the second pick", () => {
  const once = toggleRegion([3, 9], 5);
  assert.deepEqual(once, [3, 5, 9]);
  assert.deepEqual(toggleRegion(once, 3), [5, 9]);
  assert.deepEqual(toggleRegion([], 0), [0]);
});

test("parseYear reads a typed year and falls back on blanks and junk", () => {
  assert.equal(parseYear(" 450.5 ", 1), 450.5);
  assert.equal(parseYear("", 7), 7);
  assert.equal(parseYear("soon", 7), 7);
  assert.equal(parseYear("Infinity", 7), 7);
  assert.equal(parseYear(undefined, 7), 7);
});

test("zoneRequest builds the body or says what is wrong", () => {
  assert.deepEqual(
    zoneRequest({ time: 300, regions: [2, 4], strength: 0.8, until: 500, label: " Ashen Waste " }),
    { body: { action: "paint", time: 300, regions: [2, 4], until: 500, strength: 0.8, label: "Ashen Waste" } },
  );
  assert.deepEqual(zoneRequest({ time: 300, regions: [2] }).body, { action: "paint", time: 300, regions: [2], strength: 1 });
  assert.deepEqual(zoneRequest({ action: "clear", time: 300, regions: [2], strength: 0 }).body, { action: "clear", time: 300, regions: [2] });
  for (const bad of [
    { time: 300, regions: [] },
    { time: Number.NaN, regions: [1] },
    { time: 300, regions: [1], strength: 0 },
    { time: 300, regions: [1], strength: 1.5 },
    { time: 300, regions: [1], until: 300 },
    { time: 300, regions: [1], until: Number.NaN },
    { time: 300, regions: new Array(5001).fill(1) },
  ]) assert.ok(zoneRequest(bad).error, JSON.stringify(bad).slice(0, 60));
  assert.equal(zoneRequest({ time: 300, regions: [1], label: "x".repeat(500) }).body.label.length, 120);
});

test("zoneSummary and describeZoneStrength read as plain sentences", () => {
  assert.equal(zoneSummary([]), "No region is covered yet.");
  assert.equal(zoneSummary(["Aldmoor"]), "1 region: Aldmoor.");
  assert.equal(zoneSummary(["A", "B", "C", "D", "E", "F"]), "6 regions: A, B, C, D and 2 more.");
  assert.match(describeZoneStrength(0.3), /supports 70%/);
  assert.doesNotMatch(describeZoneStrength(0.3), /wall|settle/);
  assert.match(describeZoneStrength(0.6), /wall/);
  assert.match(describeZoneStrength(1), /nobody can settle/);
});
