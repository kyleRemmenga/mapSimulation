import assert from "node:assert/strict";
import test from "node:test";

import { ZONE_PICK_TINT, zoneTints } from "../../src/cartulary/web/planet_lib.js";
import { newZone, pickRegion } from "../../src/cartulary/web/planet_zone.js";

test("a new zone tool is off, empty, full strength and follows the year shown", () => {
  const zone = newZone();
  assert.deepEqual(zone, { on: false, regions: [], strength: 1, time: null, until: "", label: "" });
  assert.notEqual(newZone(), zone, "each call is its own state");
});

test("clicking a region picks it and clicking it again drops it; open water picks nothing", () => {
  const zone = newZone();
  pickRegion(zone, 7);
  pickRegion(zone, 2);
  assert.deepEqual(zone.regions, [2, 7]);
  pickRegion(zone, 7);
  assert.deepEqual(zone.regions, [2]);
  pickRegion(zone, null);
  pickRegion(zone, undefined);
  assert.deepEqual(zone.regions, [2]);
  assert.equal(pickRegion(zone, 0), zone, "the same state object comes back");
});

test("picked regions are painted red by region number, and junk is ignored", () => {
  assert.deepEqual(zoneTints([3, 5, 3]), { 3: ZONE_PICK_TINT, 5: ZONE_PICK_TINT });
  assert.deepEqual(zoneTints([-1, 1.5, "2", null]), {});
  assert.deepEqual(zoneTints(undefined), {});
});
