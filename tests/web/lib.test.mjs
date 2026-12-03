import assert from "node:assert/strict";
import test from "node:test";

import {
  DETECT_COLORS,
  EVENT_CATEGORIES,
  MAX_CORRECTIONS,
  TRAIT_KEYS,
  applyStamp,
  borderMasks,
  vassalEdges,
  borderWord,
  borderWithRoad,
  brushRoad,
  isRoadCell,
  mergeRoadEdits,
  roadLinkSet,
  correctionCount,
  hexOf,
  paletteFor,
  cellAt,
  debounce,
  decodeRle,
  describeCulture,
  describeCultureStep,
  describeFaith,
  describeFaithStep,
  describePlace,
  placeMark,
  SCAR_LABELS,
  describeScar,
  drawScarMark,
  scarMarks,
  scarTint,
  scarTintAmount,
  clampSideWidth,
  clampZoom,
  scaleBar,
  nextPlayTime,
  nextVariant,
  usesVariant,
  freezeFraction,
  timeAfterChange,
  savedZoom,
  pinchZoom,
  groupColor,
  placeLabel,
  panStep,
  scrollForZoom,
  tabAfterKey,
  zoomStep,
  ZOOM_MAX,
  ZOOM_MIN,
  SIDE_DEFAULT_REM,
  SIDE_MAX_REM,
  SIDE_MIN_REM,
  describeRelation,
  describeRuler,
  describeFigure,
  describeSpell,
  describeWar,
  describeWarning,
  formatYear,
  hexToRgb,
  kindsFor,
  mix,
  readTraits,
  readFavor,
  FAVOR,
  simplifyPoints,
  slugify,
  undoStamp,
} from "../../src/cartulary/web/lib.js";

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

test("vassalEdges marks only borders between a suzerain's land and its vassal's", () => {
  // regions 0 | 1 | 2 | 3 in a row of four cells; 0 and 1 are tied, 2 is unrelated, 3 is unowned
  const labels = [0, 1, 2, 3];
  const owners = ["a", "b", "c", null];
  const { right, below } = vassalEdges(labels, owners, [{ suzerain: "a", vassal: "b" }], 4, 1);
  assert.deepEqual([...right], [1, 0, 0, 0]);
  assert.deepEqual([...below], [0, 0, 0, 0]);
  const reversed = vassalEdges(labels, owners, [{ suzerain: "b", vassal: "a" }], 4, 1);
  assert.deepEqual([...reversed.right], [1, 0, 0, 0]); // (either way round)
  assert.deepEqual([...vassalEdges(labels, owners, [], 4, 1).right], [0, 0, 0, 0]);
  const stacked = vassalEdges([0, 1], ["a", "b"], [{ suzerain: "a", vassal: "b" }], 1, 2);
  assert.deepEqual([...stacked.below], [1, 0]); // (and downward)
  assert.deepEqual([...vassalEdges([-1, 1], ["a", "b"], [{ suzerain: "a", vassal: "b" }], 2, 1).right], [0, 0]);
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
  assert.deepEqual(kindsFor(new Set(["diplomacy", "nope"])), ["alliance", "treaty_broken", "trade", "vassal"]);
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

test("favour is its own field, not a personality axis, and reads as 0 when missing", () => {
  assert.ok(!TRAIT_KEYS.includes(FAVOR.key));
  assert.deepEqual(readFavor(new Map([["favor", "0.6"]])), { favor: 0.6 });
  assert.deepEqual(readFavor(new Map()), { favor: 0 });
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

test("describeRelation names a vassal and its suzerain, below war but above treaties", () => {
  const name = (id) => id.toUpperCase();
  const base = { a: "a", b: "b", at_war: false, allied: false, trading: true, wars: 0, wins: {}, stalemates: 0, alliances: 0, betrayals: {}, routes: 0 };
  assert.equal(describeRelation({ ...base, suzerain: "a", vassalages: 2 }, name).status, "B is A's vassal, trading");
  assert.equal(describeRelation({ ...base, suzerain: "b" }, name).status, "A is B's vassal, trading");
  assert.equal(describeRelation({ ...base, suzerain: "a", at_war: true }, name).status, "At war");
  assert.deepEqual(describeRelation({ ...base, vassalages: 2 }, name).history, ["2 vassalages"]);
});

test("describeRelation names the war now open and its cause", () => {
  const base = { at_war: true, allied: false, trading: false, wars: 1, wins: {}, stalemates: 0, alliances: 0, betrayals: {}, routes: 0 };
  assert.equal(describeRelation({ ...base, war_name: "War of Tests", war_cause: "over a border" }, String).war, "War of Tests, over a border");
  assert.equal(describeRelation({ ...base, war_name: "War of Tests" }, String).war, "War of Tests");
  assert.equal(describeRelation(base, String).war, null);
  assert.equal(describeRelation({ ...base, at_war: false, war_name: "Old" }, String).war, null);
});

test("describeWar tells the story of one war from either side", () => {
  const name = (id) => id.toUpperCase();
  const war = { name: "War of Tests", started: 10, ended: 14, against: "b", aggressor: "a", civil_war: false, intervention: false, cause_text: "to avenge an earlier defeat", outcome: "attacker_victory", winner: "a", regions_taken: 2, battle: { name: "the Battle of X", region: 7 } };
  const won = describeWar(war, "a", name, (r) => `Hills ${r}`);
  assert.equal(won.title, "War of Tests");
  assert.equal(won.status, "won");
  assert.deepEqual(won.lines, ["Declared war on B", "To avenge an earlier defeat", "Year 10 to Year 14", "Victory, taking 2 regions", "The Battle of X (Hills 7) decided it"]);
  const sealed = describeWar({ ...war, treaty: "the Peace of the Red Ford" }, "a", name);
  assert.ok(sealed.lines.includes("Sealed by The Peace of the Red Ford"));
  const attacked = describeWar({ ...war, aggressor: "b" }, "a", name);
  assert.equal(attacked.status, "won"); // a is still the winner
  assert.equal(attacked.lines[0], "B declared war");
  const defeat = describeWar({ ...war, winner: "b", regions_taken: 1 }, "a", name);
  assert.equal(defeat.status, "lost");
  assert.ok(defeat.lines.includes("Defeat, losing 1 region"));
});

test("describeWar copes with missing lore, open wars, stalemates and civil wars", () => {
  const name = (id) => id.toUpperCase();
  const open = describeWar({ started: 5, ended: null, against: "b", aggressor: "b", civil_war: false, intervention: true }, "a", name);
  assert.equal(open.title, "War with B");
  assert.equal(open.status, "ongoing");
  assert.deepEqual(open.lines, ["Joined the war against B", "Year 5 to the present"]);
  const draw = describeWar({ started: 1, ended: 2, against: "b", aggressor: "a", outcome: "stalemate", winner: null }, "a", name);
  assert.equal(draw.status, "stalemate");
  assert.ok(draw.lines.includes("Ended in a stalemate"));
  const rebellion = { started: 1, ended: null, against: "r", aggressor: "r", civil_war: true, name: "Brothers' War" };
  const civil = describeWar(rebellion, "p", name);
  assert.equal(civil.title, "Brothers' War");
  assert.equal(civil.lines[0], "Faced a rebellion by R");
  assert.equal(describeWar({ ...rebellion, aggressor: "p" }, "p", name).lines[0], "Rebelled against R");
  const unknownStart = describeWar({ started: null, ended: 3, against: "b", aggressor: "a", outcome: "stalemate" }, "a", name);
  assert.ok(unknownStart.lines.includes("an earlier time to Year 3"));
});

test("describeRuler gives a title, a span and how they came to power", () => {
  const sitting = describeRuler({ title: "Doric II the Bold", start: 12, end: null, reason: "usurpation" });
  assert.deepEqual(sitting, { title: "Doric II the Bold", span: "Year 12 to the present", note: "Seized power", deeds: [] });
  const figure = describeRuler({ title: "Doric the Conqueror", start: 1, end: 5, reason: "heir", gift: "conqueror", deeds: ["Led the Conqueror's War", 7] });
  assert.equal(figure.note, "Came to power as heir. Key figure: a conqueror");
  assert.deepEqual(figure.deeds, ["Led the Conqueror's War"]);
  assert.deepEqual(describeRuler({ title: "X", start: 1, reason: "heir", deeds: ["ignored"] }).deeds, []); // (an ordinary ruler has none)
  assert.equal(describeRuler({ title: "X", start: -5, end: 3, reason: "founding" }).span, "5 BE to Year 3");
  assert.equal(describeRuler({ title: "X", start: 1, end: 2, reason: "something new" }).note, "");
  assert.equal(describeRuler({ title: "X", start: 1, reason: "secession" }).note, "Led the breakaway");
});

test("describeFigure words a key figure's reign and says whose it was", () => {
  const name = (id) => id.toUpperCase();
  const reigning = describeFigure({ people: "a", title: "Doric the Bold", start: 12, end: null, reason: "heir", gift: "builder", renown: 0.8, deeds: ["Raised a monument"] }, name);
  assert.equal(reigning.people, "A");
  assert.equal(reigning.reigning, true);
  assert.equal(reigning.renown, "80% renown");
  assert.equal(reigning.span, "Year 12 to the present");
  assert.deepEqual(reigning.deeds, ["Raised a monument"]);
  const past = describeFigure({ people: "b", title: "X", start: 1, end: 5, reason: "heir", gift: "prophet" }, name);
  assert.equal(past.reigning, false);
  assert.equal(past.renown, ""); // (no renown recorded)
});

test("describeSpell says who was whose vassal, for how long and how it ended", () => {
  const name = (id) => id.toUpperCase();
  const standing = describeSpell({ suzerain: "a", vassal: "b", start: 3, end: null, ended: null }, name);
  assert.deepEqual(standing, { title: "B, vassal of A", span: "Year 3 to the present", note: "", standing: true });
  const revolt = describeSpell({ suzerain: "a", vassal: "b", start: 3, end: 9, ended: "revolt" }, name);
  assert.equal(revolt.note, "ended in a revolt");
  assert.equal(revolt.standing, false);
  assert.equal(describeSpell({ suzerain: "a", vassal: "b", start: 3, end: 9, ended: "extinction" }, name).note, "ended when a people died out");
  assert.equal(describeSpell({ suzerain: "a", vassal: "b", start: 3, end: 9, ended: null }, name).note, "ended");
});

test("describeWar credits the victorious commander and names the one who beat you", () => {
  const name = (id) => id.toUpperCase();
  const war = { started: 1, ended: 3, against: "b", aggressor: "a", outcome: "attacker_victory", winner: "a", commander: { name: "Doric the Bold", ruler: true } };
  assert.ok(describeWar(war, "a", name).lines.includes("Led by Doric the Bold (its ruler)"));
  assert.ok(describeWar(war, "b", name).lines.includes("Beaten by an army under Doric the Bold"));
  const general = describeWar({ ...war, commander: { name: "Aldis Ironhand", ruler: false } }, "a", name);
  assert.ok(general.lines.includes("Led by Aldis Ironhand"));
  const junk = describeWar({ ...war, commander: { name: 7 } }, "a", name);
  assert.ok(!junk.lines.some((l) => l.startsWith("Led by")));
});

test("describeRelation tags how close two peoples' cultures are", () => {
  const base = { at_war: false, allied: false, trading: false, wars: 0, wins: {}, stalemates: 0, alliances: 0, betrayals: {}, routes: 0 };
  assert.equal(describeRelation({ ...base, kinship: 1 }, String).kin, "Same culture");
  assert.equal(describeRelation({ ...base, kinship: 0.5 }, String).kin, "Related cultures");
  assert.equal(describeRelation({ ...base, kinship: 0 }, String).kin, null);
  assert.equal(describeRelation(base, String).kin, null);
});

test("describeCulture mentions a regional culture inside the realm", () => {
  const { lines } = describeCulture(
    { name: "Aldori", customs: [], lineage: [], regional: [{ id: "r", name: "Noraldori", regions: [3, 4] }] },
    String,
  );
  assert.deepEqual(lines, ["Regional culture: the Noraldori in 2 cut-off provinces"]);
});

test("describeCulture lists lineage, customs and who shares or is akin to it", () => {
  const name = (id) => id.toUpperCase();
  const culture = {
    name: "Noraldori",
    customs: ["burial in barrows", "masks worn in battle"],
    lineage: [{ id: "c0", name: "Aldori" }, { id: "c1", name: "Aldorish" }, { id: "c2", name: "Noraldori" }],
    kindred: ["b"],
    related: ["c", "d"],
  };
  const { title, lines } = describeCulture(culture, name);
  assert.equal(title, "Noraldori");
  assert.deepEqual(lines, [
    "Drifted from Aldorish, itself from Aldori",
    "Customs: burial in barrows; masks worn in battle",
    "Shared with B",
    "Kin to the cultures of C, D",
  ]);
  assert.deepEqual(describeCulture({ name: "Solo", customs: [], lineage: [{ id: "x", name: "Solo" }] }, name), { title: "Solo", lines: [] });
  assert.equal(describeCulture(null, name).title, "No culture is recorded");
});

test("describeCultureStep gives the culture, the span and how the people came to it", () => {
  assert.deepEqual(describeCultureStep({ name: "Aldori", start: 0, end: 40, reason: "founding" }), { title: "Aldori", span: "Year 0 to Year 40", note: "Founded it" });
  assert.equal(describeCultureStep({ name: "X", start: 5, end: null, reason: "drift" }).span, "Year 5 to the present");
  assert.equal(describeCultureStep({ name: "X", start: 5, reason: "elsewhere" }).note, "");
});

test("describeRelation tags how two peoples' faiths stand", () => {
  const base = { at_war: false, allied: false, trading: false, wars: 0, wins: {}, stalemates: 0, alliances: 0, betrayals: {}, routes: 0 };
  assert.equal(describeRelation({ ...base, bond: 1 }, String).faith, "Same faith");
  assert.equal(describeRelation({ ...base, bond: -1 }, String).faith, "A faith and its heresy");
  assert.equal(describeRelation({ ...base, bond: -0.5 }, String).faith, "Different faiths");
  assert.equal(describeRelation({ ...base, bond: 0 }, String).faith, null);
  assert.equal(describeRelation(base, String).faith, null);
});

test("describeFaith lists the parent faith, tenets and who shares, rivals or differs", () => {
  const name = (id) => id.toUpperCase();
  const faith = {
    name: "the Reformed Path of the Silver Tide",
    tenets: ["song is the only true prayer", "idols are never carved"],
    lineage: [{ id: "f0", name: "the Path of the Silver Tide" }, { id: "f1", name: "the Reformed Path of the Silver Tide" }],
    followers: ["b"],
    heretics: ["c"],
    unbelievers: ["d", "e"],
  };
  const { title, lines } = describeFaith(faith, name);
  assert.equal(title, "the Reformed Path of the Silver Tide");
  assert.deepEqual(lines, [
    "Split from the Path of the Silver Tide",
    "Holds that song is the only true prayer; idols are never carved",
    "Shared with B",
    "Heresy or parent faith followed by C",
    "Other creeds: D, E",
  ]);
  assert.deepEqual(describeFaith({ name: "Solo", tenets: [], lineage: [{ id: "x", name: "Solo" }] }, name), { title: "Solo", lines: [] });
  assert.deepEqual(describeFaith(null, name), { title: "No faith", lines: [] });
});

test("describeFaithStep gives the faith, the span and how the people came to it", () => {
  assert.deepEqual(describeFaithStep({ name: "the Old Way", start: 0, end: 90, via: "founding" }), { title: "the Old Way", span: "Year 0 to Year 90", note: "Founded it" });
  assert.equal(describeFaithStep({ name: "X", start: 5, end: null, via: "conquest" }).span, "Year 5 to the present");
  assert.equal(describeFaithStep({ name: "X", start: 5, via: "conquest" }).note, "Was made to take it up by conquest");
  assert.equal(describeFaithStep({ name: "X", start: 5, via: "mystery" }).note, "");
});

test("describePlace says what and where a place is, when it was founded and how it fell", () => {
  const where = (r) => `Hills ${r}`;
  const standing = describePlace({ name: "Dorlaford", kind: "city", region: 4, founded: 120, fell: null, cause: null }, where);
  assert.deepEqual(standing, { title: "Dorlaford", status: "standing", lines: ["city in Hills 4", "Founded Year 120"] });
  const ruin = describePlace({ name: "Karhold", kind: "capital", region: 9, founded: 0, fell: 340, cause: "disaster" }, where);
  assert.equal(ruin.status, "ruin");
  assert.deepEqual(ruin.lines, ["Ruined capital in Hills 9", "Founded Year 0", "Fell Year 340: destroyed by a disaster"]);
  assert.equal(describePlace({ name: "X", kind: "holy_site", region: 1, founded: 5, fell: 8, cause: "war" }).lines[2], "Fell Year 8: sacked in a war");
  assert.equal(describePlace({ name: "X", kind: "port", region: 1, founded: 5, fell: 8, cause: null }).lines[2], "Fell Year 8");
  assert.equal(describePlace({ name: "X", kind: "mystery", region: 1, founded: 5 }).lines[0], "place in region 1");
});

test("placeMark picks the most important standing place, else the most important ruin", () => {
  const p = (kind, fell = null) => ({ kind, fell });
  assert.deepEqual(placeMark([p("monument"), p("capital"), p("city")]), { kind: "capital", ruin: false });
  assert.deepEqual(placeMark([p("battlefield"), p("port")]), { kind: "port", ruin: false });
  assert.deepEqual(placeMark([p("capital", 5), p("city")]), { kind: "city", ruin: false }); // the standing one wins
  assert.deepEqual(placeMark([p("city", 5), p("capital", 7)]), { kind: "capital", ruin: true });
  assert.equal(placeMark([]), null);
  assert.equal(placeMark(undefined), null);
});

test("clampSideWidth keeps the panel between its limits, fits small windows and rejects junk", () => {
  assert.equal(clampSideWidth(36), 36);
  assert.equal(clampSideWidth(5), SIDE_MIN_REM);
  assert.equal(clampSideWidth(500), SIDE_MAX_REM);
  assert.equal(clampSideWidth(50, 30), 30); // a small window leaves the map its room
  assert.equal(clampSideWidth(50, 10), SIDE_MIN_REM); // but never below the minimum
  assert.equal(clampSideWidth(30.13), 30.25); // quarter-rem steps
  for (const junk of [NaN, Infinity, undefined, "wide", null, "", true]) {
    assert.equal(clampSideWidth(junk), SIDE_DEFAULT_REM); // (null and "" are not 0)
  }
  assert.equal(clampSideWidth("30"), 30); // a stored string reads fine
});

test("tabAfterKey moves between tabs the way the tabs pattern says", () => {
  assert.equal(tabAfterKey("ArrowRight", 0, 6), 1);
  assert.equal(tabAfterKey("ArrowRight", 5, 6), 0); // wraps
  assert.equal(tabAfterKey("ArrowLeft", 0, 6), 5);
  assert.equal(tabAfterKey("ArrowLeft", 3, 6), 2);
  assert.equal(tabAfterKey("Home", 4, 6), 0);
  assert.equal(tabAfterKey("End", 1, 6), 5);
  assert.equal(tabAfterKey("Enter", 1, 6), null);
  assert.equal(tabAfterKey("ArrowRight", 0, 0), null);
});

test("clampZoom and zoomStep stay within the limits and snap back to fit", () => {
  assert.equal(clampZoom(0.2), ZOOM_MIN);
  assert.equal(clampZoom(99), ZOOM_MAX);
  assert.equal(clampZoom(3), 3);
  for (const junk of [NaN, Infinity, undefined, "big"]) assert.equal(clampZoom(junk), ZOOM_MIN);
  assert.equal(zoomStep(1, 1), 1.25);
  assert.equal(zoomStep(1.25, 1), 1.563);
  assert.equal(zoomStep(1.25, -1), 1); // steps out snap exactly back to fit
  assert.equal(zoomStep(1, -1), ZOOM_MIN); // and cannot go below it
  assert.equal(zoomStep(ZOOM_MAX, 1), ZOOM_MAX);
  assert.equal(zoomStep(2, 0), 2);
  let zoom = 1;
  for (let i = 0; i < 40; i++) zoom = zoomStep(zoom, 1);
  assert.equal(zoom, ZOOM_MAX); // many steps in end at the limit
  for (let i = 0; i < 40; i++) zoom = zoomStep(zoom, -1);
  assert.equal(zoom, ZOOM_MIN); // and many out end exactly at fit
});

test("placeLabel names the place the map mark stands for", () => {
  const city = { kind: "city", name: "Eldford", fell: null };
  const capital = { kind: "capital", name: "Hightower", fell: null };
  const ruin = { kind: "fortress", name: "Old Keep", fell: 40 };
  assert.equal(placeLabel([city, capital]), "Hightower");
  assert.equal(placeLabel([ruin, city]), "Eldford"); // a standing place beats a ruin
  assert.equal(placeLabel([ruin]), "Old Keep");
  assert.equal(placeLabel([]), "");
  assert.equal(placeLabel(undefined), "");
  assert.equal(placeLabel([{ kind: "city", fell: null }]), "");
});

test("groupColor is a steady hex colour per id", () => {
  assert.match(groupColor("cul-abc"), /^#[0-9a-f]{6}$/);
  assert.equal(groupColor("cul-abc"), groupColor("cul-abc"));
  const colors = new Set(["cul-a", "cul-b", "cul-c", "fth-a", "fth-b", "fth-c"].map(groupColor));
  assert.ok(colors.size >= 5, "different ids mostly differ");
  for (const junk of [undefined, null, 5, {}]) assert.match(groupColor(junk), /^#[0-9a-f]{6}$/);
});

test("pinchZoom follows the finger spread within the limits", () => {
  assert.equal(pinchZoom(1, 100, 200), 2);
  assert.equal(pinchZoom(2, 100, 50), 1);
  assert.equal(pinchZoom(1, 100, 10), ZOOM_MIN);
  assert.equal(pinchZoom(1, 100, 1e6), ZOOM_MAX);
  for (const start of [0, -5, NaN]) assert.equal(pinchZoom(1.5, start, 80), 1.5);
  assert.equal(pinchZoom(1.5, 100, NaN), 1.5);
  assert.equal(pinchZoom(1.5, 100, -3), 1.5);
});

test("savedZoom reads a stored zoom and falls back to fit", () => {
  assert.equal(savedZoom("2.5"), 2.5);
  assert.equal(savedZoom("99"), ZOOM_MAX);
  for (const junk of [null, undefined, "", "big", "NaN"]) assert.equal(savedZoom(junk), ZOOM_MIN);
});

test("scrollForZoom keeps the map point under the pointer fixed", () => {
  // the point under the pointer, in map fractions, before and after (cases where the result is not clamped)
  const frac = (scroll, pointer, zoom, frame) => (scroll + pointer) / (zoom * frame);
  const frame = 600;
  for (const [sl, st, px, py, oldZoom, newZoom] of [[10, 10, 300, 200, 1, 2], [120, 80, 50, 400, 2, 2.5], [900, 700, 590, 10, 3, 4], [400, 400, 100, 100, 4, 2]]) {
    const { left, top } = scrollForZoom({ scrollLeft: sl, scrollTop: st, pointerX: px, pointerY: py, oldZoom, newZoom });
    assert.ok(left > 0 && top > 0, "these cases do not clamp");
    assert.ok(Math.abs(frac(sl, px, oldZoom, frame) - frac(left, px, newZoom, frame)) < 1e-9);
    assert.ok(Math.abs(frac(st, py, oldZoom, frame) - frac(top, py, newZoom, frame)) < 1e-9);
  }
  // zooming out near the edge never asks for a negative scroll
  assert.deepEqual(scrollForZoom({ scrollLeft: 10, scrollTop: 0, pointerX: 0, pointerY: 0, oldZoom: 4, newZoom: 1 }), { left: 2.5, top: 0 });
  assert.deepEqual(scrollForZoom({ scrollLeft: 0, scrollTop: 0, pointerX: 500, pointerY: 500, oldZoom: 2, newZoom: 1 }), { left: 0, top: 0 });
});

test("panStep moves a tenth of the frame for arrow keys and nothing for others", () => {
  assert.deepEqual(panStep("ArrowRight", 800, 600), { dx: 80, dy: 0 });
  assert.deepEqual(panStep("ArrowLeft", 800, 600), { dx: -80, dy: 0 });
  assert.deepEqual(panStep("ArrowDown", 800, 600), { dx: 0, dy: 60 });
  assert.deepEqual(panStep("ArrowUp", 800, 600), { dx: 0, dy: -60 });
  assert.deepEqual(panStep("ArrowRight", 10, 10), { dx: 8, dy: 0 }); // a minimum step
  assert.equal(panStep("a", 800, 600), null);
});

test("borderWord describes a barrier strength and tolerates junk", () => {
  assert.equal(borderWord(0), "open");
  assert.equal(borderWord(0.3), "rough going");
  assert.equal(borderWord(0.5), "over hills");
  assert.equal(borderWord(0.6), "over a river");
  assert.equal(borderWord(0.7), "over hills");
  assert.equal(borderWord(1), "across mountains");
  for (const junk of [undefined, null, NaN, "x", -1]) assert.equal(borderWord(junk), "open");
});

test("paletteFor keeps only the colours that differ from the defaults", () => {
  assert.deepEqual(paletteFor({}), {});
  assert.deepEqual(paletteFor(DETECT_COLORS), {});
  assert.deepEqual(paletteFor({ ...DETECT_COLORS, water: "#008080" }), { water: "#008080" });
  assert.deepEqual(paletteFor({ water: "#008080".toUpperCase() }), { water: "#008080" });
  assert.deepEqual(paletteFor({ water: "teal", plains: 5 }), {}, "junk is ignored");
  assert.deepEqual(paletteFor(null), {});
});

test("hexOf writes a pixel as a colour and clamps", () => {
  assert.equal(hexOf(0, 128, 128), "#008080");
  assert.equal(hexOf(300, -5, 15.6), "#ff0010");
});

test("scaleBar picks a round distance that fits and sizes the bar to it", () => {
  const bar = scaleBar(5, 2); // 5 km a cell shown 2px wide: 120px would be 300 km
  assert.equal(bar.km, 200);
  assert.equal(bar.px, 80);
  assert.equal(bar.label, "200 km");
  assert.equal(scaleBar(1, 10).km, 10); // 12 km fits: 10
  assert.equal(scaleBar(0.25, 100).label, "0.2 km"); // 0.3 km fits: 0.2
  for (const bad of [0, -1, NaN, Infinity, undefined]) assert.equal(scaleBar(bad, 2), null);
  assert.equal(scaleBar(5, 0), null);
});

test("timeAfterChange follows a longer history only from its end", () => {
  assert.equal(timeAfterChange(1000, 1000, 0, 2000), 2000); // resting at the end: follow it
  assert.equal(timeAfterChange(400, 1000, 0, 2000), 400); // looking at the past: stay
  assert.equal(timeAfterChange(1000, 1000, 0, 600), 600); // a shorter history clamps
  assert.equal(timeAfterChange(-50, 1000, 0, 2000), 0);
  assert.equal(timeAfterChange(NaN, 1000, 0, 2000), 2000);
  assert.equal(timeAfterChange(500, undefined, 0, 2000), 500);
});

test("nextPlayTime steps on and stops at the end", () => {
  assert.equal(nextPlayTime(100, 5, 1000), 105);
  assert.equal(nextPlayTime(998, 5, 1000), 1000);
  assert.equal(nextPlayTime(1000, 5, 1000), 1000);
  assert.equal(nextPlayTime(10, 0, 1000), 11); // a zero step still moves
});

test("nextVariant is one past the highest tried", () => {
  assert.equal(nextVariant([]), 1);
  assert.equal(nextVariant([1, 2, 5]), 6);
  assert.equal(nextVariant([3, 1]), 4);
});

test("usesVariant needs a freeze and a variant and a time past the freeze", () => {
  assert.equal(usesVariant(100, 2, 150), true);
  assert.equal(usesVariant(100, 2, 100), false, "at the freeze the variant is the real history");
  assert.equal(usesVariant(100, 2, 50), false);
  assert.equal(usesVariant(null, 2, 150), false);
  assert.equal(usesVariant(100, null, 150), false);
});

test("freezeFraction places the mark along the slider", () => {
  assert.equal(freezeFraction(50, 0, 100), 0.5);
  assert.equal(freezeFraction(-5, 0, 100), 0);
  assert.equal(freezeFraction(500, 0, 100), 1);
  assert.equal(freezeFraction(null, 0, 100), null);
  assert.equal(freezeFraction(5, 10, 10), null);
});

const LAKE = { kind: "lake", from: 440, until: 740, strength: 1 };
const ORE = { kind: "rich", from: 440, until: null, strength: 0.8 };

test("a lake tints its region water-blue and rich ore only gets a symbol", () => {
  assert.deepEqual(scarTint(LAKE), [58, 112, 176]);
  assert.equal(scarTint(ORE), null);
  assert.equal(scarTint(undefined), null);
  assert.equal(scarTintAmount(LAKE), 0.8);
  assert.equal(scarTintAmount({ kind: "lake", strength: 5 }), 0.8, "strength is clamped to 0..1");
  assert.equal(scarTintAmount({ kind: "lake", strength: "x" }), 0, "junk is no tint");
});

test("scarMarks lists the scars in region order and drops unknown kinds and junk keys", () => {
  const marks = scarMarks({ 12: ORE, 3: LAKE, 5: { kind: "swamp" }, x: LAKE, 7: null });
  assert.deepEqual(marks.map((m) => [m.region, m.kind]), [[3, "lake"], [12, "rich"]]);
  assert.deepEqual(scarMarks(undefined), []);
});

test("describeScar says what it is, since when, and when the land recovers", () => {
  const lake = describeScar(LAKE, (r) => `Region ${r}`, 3);
  assert.equal(lake.title, SCAR_LABELS.lake);
  assert.deepEqual(lake.lines, ["Crater lake in Region 3", "Since Year 440", "Recovers in Year 740"]);
  assert.equal(describeScar(ORE).lines[2], "Lasts for ever");
});

test("every scar kind draws a mark, and the key and the map share the one drawing", () => {
  for (const kind of [...Object.keys(SCAR_LABELS), "unknown"]) {
    let calls = 0;
    const ctx = new Proxy({}, { get: (_, name) => (name === "save" || name === "restore" || typeof name === "symbol" ? () => {} : () => { calls += 1; }), set: () => true });
    drawScarMark(ctx, kind, 10, 10, 5);
    assert.ok(calls > 0, `${kind} drew nothing`);
  }
});

test("a road is named in a border's description", () => {
  assert.equal(borderWithRoad(0.9, false), "across mountains");
  assert.equal(borderWithRoad(0.9, true), "across mountains, with a road");
  assert.equal(borderWithRoad(0, true), "open, with a road");
});

test("road links are read as unordered pairs", () => {
  const links = roadLinkSet([[3, 1], [2, 5]]);
  assert.ok(links.has("1|3"));
  assert.ok(links.has("2|5"));
  assert.ok(!links.has("3|1"));
  assert.equal(roadLinkSet(undefined).size, 0);
});

test("the road brush lays and clears a disc, staying on the map", () => {
  const pending = new Map();
  assert.equal(brushRoad(pending, 0, 0, 0, false, 5, 5), 1);
  assert.equal(pending.get("0,0"), true);
  assert.equal(brushRoad(pending, 0, 0, 1, false, 5, 5), 4); // the 3x3 square at a corner keeps 4 cells
  assert.ok(![...pending.keys()].some((k) => k.startsWith("-")));
  brushRoad(pending, 0, 0, 0, true, 5, 5);
  assert.equal(pending.get("0,0"), false);
  assert.equal(brushRoad(pending, 9, 9, 1, false, 5, 5), 0); // off the map
});

test("saved road edits and the unsaved brush merge, later winning", () => {
  const saved = [{ x: 1, y: 1, road: true }, { x: 2, y: 2, road: true }];
  const pending = new Map([["2,2", false], ["3,3", true]]);
  assert.deepEqual(mergeRoadEdits(saved, pending), [
    { x: 1, y: 1, road: true }, { x: 2, y: 2, road: false }, { x: 3, y: 3, road: true },
  ]);
  assert.deepEqual(saved[1], { x: 2, y: 2, road: true }); // (the saved list is untouched)
});

test("a cell is a road if the picture says so unless an unsaved edit says otherwise", () => {
  const mask = new Uint8Array([0, 1, 0, 0]); // 2x2: only (1, 0)
  const pending = new Map([["1,0", false], ["0,1", true]]);
  assert.equal(isRoadCell(mask, new Map(), 1, 1, 0), true);
  assert.equal(isRoadCell(mask, pending, 1, 1, 0), false);
  assert.equal(isRoadCell(mask, pending, 2, 0, 1), true);
  assert.equal(isRoadCell(null, new Map(), 0, 0, 0), false);
});
