// Browser smoke test of the whole UI (see scripts/e2e.sh). Not part of check.sh: it needs
// Playwright + Chromium, which are not project dependencies.
import { createRequire } from "node:module";
import assert from "node:assert/strict";

// PLAYWRIGHT_FROM: a directory (with trailing slash) whose node_modules has `playwright`.
const require = createRequire(process.env.PLAYWRIGHT_FROM || `${process.cwd()}/`);
const { chromium } = require("playwright");

const base = process.env.BASE || "http://127.0.0.1:8765";
const dir = process.env.DIR; // holds map.png; screenshots are written here too
const browser = await chromium.launch();
const page = await browser.newPage({ viewport: { width: 1280, height: 900 } });
const problems = [];
/** Opens the foldable section `id` (they remember being open, so only click if it is closed). */
async function openFold(page, id) {
  const open = await page.evaluate((i) => document.querySelector(`[data-fold="${i}"]`).open, id);
  if (!open) await page.click(`[data-fold="${id}"] > summary`);
  assert.ok(await page.evaluate((i) => document.querySelector(`[data-fold="${i}"]`).open, id), `${id} opens`);
}
/** No panel may show a stray "null" or "undefined" (an element that was meant to be left out). */
async function assertNoStrayText(page, selector) {
  const text = await page.locator(selector).innerText();
  assert.ok(!/\b(null|undefined)\b/.test(text), `${selector} shows stray text: ${text.slice(0, 300)}`);
}
page.on("pageerror", (e) => problems.push(`pageerror: ${e.message}`));
page.on("console", (m) => { if (m.type() === "error" && !/status of 400/.test(m.text())) problems.push(`console: ${m.text()}`); });
page.on("response", (r) => { if (r.status() >= 500) problems.push(`HTTP ${r.status()} ${r.url()}`); });

await page.goto(base);
await page.waitForSelector("#welcome:not([hidden])");
assert.equal(await page.isVisible("#workspace"), false, "with no projects only the welcome shows (not an empty workspace)");
await page.click("#welcome-new");
await page.fill('#new-form input[name="name"]', "Test World");
await page.setInputFiles('#new-form input[name="map"]', `${dir}/map.png`);
// choosing a picture shows how it will be read, and the detail changes that
await page.waitForSelector("#upload-tools:not([hidden])");
await page.waitForFunction(() => document.querySelector("#up-canvas").width > 1);
assert.equal(await page.evaluate(() => document.querySelector("#pick-canvas").width), 80, "the picture is shown");
await page.fill('#new-form input[name="detail"]', "40");
await page.waitForFunction(() => document.querySelector("#up-canvas").width === 40);
// picking a colour: choose Pick for water, click the picture's sea (its corner)
await page.click('#palette-rows .palette-row:has-text("water") button');
await page.click("#pick-canvas", { position: { x: 1, y: 1 } });
assert.equal(await page.inputValue('#palette-rows input[aria-label="water colour"]'), "#346eaa", "the picked colour is the picture's sea");
const suggested = page.waitForResponse((r) => r.url().endsWith("/api/map-palette") && r.ok());
await page.click('#new-form button:has-text("Suggest colours")');
const colours = await (await suggested).json();
assert.ok(colours.water && colours.forest, "the picture's sea and land are suggested: " + JSON.stringify(colours));
await page.fill('#new-form input[name="detail"]', "256");
await page.fill('#new-form input[name="target"]', "40");
await page.click('#new-form button[type="submit"]');
await page.waitForSelector("#workspace:not([hidden])");
await page.waitForFunction(() => { const c = document.querySelector("#map"); return c.getContext("2d").getImageData(2, 2, 1, 1).data[3] === 255; });
console.log("project created; canvas", await page.evaluate(() => `${document.querySelector("#map").width}x${document.querySelector("#map").height}`));
assert.equal(await page.inputValue("#project-select"), "test-world");

// map shows terrain: not a single colour
const distinct = await page.evaluate(() => {
  const c = document.querySelector("#map");
  const d = c.getContext("2d").getImageData(0, 0, c.width, c.height).data;
  const seen = new Set();
  for (let i = 0; i < d.length; i += 4) seen.add((d[i] << 16) | (d[i + 1] << 8) | d[i + 2]);
  return seen.size;
});
assert.ok(distinct >= 3, `expected several colours on the map, saw ${distinct}`);

// with no peoples yet the forms to add some start open (and fold away once there are peoples)
assert.equal(await page.evaluate(() => document.querySelector('[data-fold="peoples-add"]').open), true);
assert.equal(await page.evaluate(() => document.querySelector('[data-fold="peoples-fill"]').open), true);

// simulate (no peoples yet -> offers to add random ones)
await page.click("#simulate");
await page.waitForSelector("#confirm-dialog[open]");
await page.click("#confirm-ok");
await page.waitForFunction(() => document.querySelector("#clear-history") && !document.querySelector("#clear-history").hidden, null, { timeout: 60000 });
await page.click("#tab-log");
await page.waitForSelector("#panel-log .event");
const eventCount = await page.locator("#panel-log .event").count();
console.log("events shown:", eventCount);
assert.ok(eventCount >= 10);
const firstText = await page.locator("#panel-log .event >> nth=0").innerText();
assert.ok(!firstText.includes("{"), `unrendered placeholder: ${firstText}`);

// the timeline changes the map
const snapshot = () => page.evaluate(() => document.querySelector("#map").toDataURL());
const atEnd = await snapshot();
await page.evaluate(() => { const t = document.querySelector("#time"); t.value = "0"; t.dispatchEvent(new Event("input", { bubbles: true })); });
await page.waitForFunction(() => document.querySelector("#time-label").textContent === "Year 0");
await page.waitForTimeout(400);
const atStart = await snapshot();
assert.notEqual(atEnd, atStart, "map should differ between year 0 and the end");
await page.evaluate(() => { const t = document.querySelector("#time"); t.value = t.max; t.dispatchEvent(new Event("input", { bubbles: true })); });
await page.waitForTimeout(400);

// click a region -> Region tab, rename it, see it in the log
const box = await page.locator("#map").boundingBox();
await page.mouse.click(box.x + box.width * 0.5, box.y + box.height * 0.5);
await page.waitForSelector("#tab-region[aria-selected=true]");
const original = await page.locator("#panel-region h2").innerText();
await page.fill('#panel-region input[name="name"]', "Skyhold Reach");
await page.click('#panel-region button[type="submit"]');
await page.waitForFunction(() => document.querySelector("#panel-region h2")?.textContent === "Skyhold Reach");
console.log("renamed:", original, "->", "Skyhold Reach");
const regionText = await page.locator("#panel-region").innerText();
assert.match(regionText, /Borders:/, "the Region panel lists its borders");
assert.ok(!/undefined|NaN/.test(regionText), "no stray undefined/NaN in the Region panel");

// edit an event's text (record mode: nothing regenerated)
await page.click("#tab-log");
const before = await page.locator("#panel-log .event").count();
await page.click("#panel-log .event >> nth=2 >> text=Edit…");
await page.fill("#edit-dialog textarea", "A day the bards still sing about.");
await page.click('#edit-dialog button[type="submit"]');
await page.waitForFunction(() => [...document.querySelectorAll("#panel-log .event")].some((e) => e.textContent.includes("bards still sing")));
assert.equal(await page.locator("#panel-log .event").count(), before);

// the chronicle opens as a print-ready page
const [printPage] = await Promise.all([page.context().waitForEvent("page"), page.click("#print-history")]);
await printPage.waitForLoadState();
assert.ok((await printPage.locator("h1").count()) === 1, "the print page has the world's title");
assert.ok((await printPage.locator("h2").count()) >= 2, "and its sections");
await printPage.close();

// the named ages show above the log when the history has more than the dawn
const ageCount = await page.evaluate(async () => {
  const projects = await (await fetch("/api/projects")).json();
  const slug = (projects.projects ?? projects)[0].slug;
  return (await (await fetch(`/api/projects/${slug}/eras`)).json()).eras.length;
});
assert.equal(await page.locator('#panel-log [data-fold="log-ages"]').count(), ageCount > 1 ? 1 : 0, "the Ages section follows the eras");

// the events fold away so the DM's hand is reachable without scrolling past them, and unfold again
await page.click('#panel-log [data-fold="log-events"] > summary');
assert.equal(await page.locator("#panel-log .event >> nth=0").isVisible(), false, "folding the events hides them");
assert.ok(await page.locator('#panel-log [data-fold="log-hand"]').isVisible(), "the DM's hand stays in view");
await page.click('#panel-log [data-fold="log-events"] > summary');
assert.ok(await page.locator("#panel-log .event >> nth=0").isVisible(), "unfolding shows the events again");

// the events the DM wrote or pinned are set apart, and can be listed on their own
await page.click('#panel-log .chip:has-text("Pinned only")');
await page.waitForFunction(() => document.querySelectorAll("#panel-log .event").length > 0
  && [...document.querySelectorAll("#panel-log .event")].every((e) => e.classList.contains("canon")));
await page.click('#panel-log .chip:has-text("Pinned only")');
await page.waitForFunction((n) => document.querySelectorAll("#panel-log .event").length === n, before);

// a span of years narrows the log, and "Clear where and when" brings everything back
const mapBefore = await page.evaluate(() => document.querySelector("#map").toDataURL());
await page.fill('#panel-log input[aria-label="From year"]', "100000");
await page.press('#panel-log input[aria-label="From year"]', "Enter");
await page.waitForFunction(() => document.querySelectorAll("#panel-log .event").length === 0);
await page.waitForFunction((was) => document.querySelector("#map").toDataURL() !== was, mapBefore);
await page.click('#panel-log button:has-text("Clear where and when")');
await page.waitForFunction((n) => document.querySelectorAll("#panel-log .event").length === n, before);
await page.waitForFunction((was) => document.querySelector("#map").toDataURL() === was, mapBefore);

// settings: change a sim parameter and save
await page.click("#tab-settings");
const foldOpen = (page, id) => page.evaluate((i) => document.querySelector(`[data-fold="${i}"]`).open, id);
assert.equal(await foldOpen(page, "settings-world"), true, "the World section starts open");
assert.equal(await foldOpen(page, "settings-sim"), false, "the long tuning list starts folded");
assert.match(await page.locator('[data-fold="settings-sim"] > summary .count').innerText(), /^\d+$/);
await openFold(page, "settings-sim");
await page.fill('#panel-settings input[name="sim.war_chance"]', "0.2");
await page.click('#panel-settings button.primary >> text=Save settings');
await page.waitForSelector(".toast:has-text('Settings saved')");

// unsaved edits survive the panel rebuilding when paint mode is toggled
await page.fill('#panel-settings input[name="sim.war_chance"]', "0.3");
await openFold(page, "settings-terrain");
await page.click('#panel-settings button >> text=Paint terrain');
await page.click('#panel-settings button >> text=Stop painting');
assert.equal(await page.locator('#panel-settings input[name="sim.war_chance"]').inputValue(), "0.3", "unsaved settings must survive a rebuild");
await openFold(page, "settings-sim");
await page.fill('#panel-settings input[name="sim.war_chance"]', "0.2");

// roads: draw a stroke across the map, save it, and the API lists the cells and the region pairs it joins;
// the region panel then names a road on a border, and nothing about the history changes
{
  const slug = await page.evaluate(() => localStorage.getItem("slug"));
  const eventsBefore = (await page.evaluate(async (s) => (await (await fetch(`/api/projects/${s}`)).json()).event_count, slug));
  await openFold(page, "settings-roads");
  await page.selectOption('#panel-settings select[aria-label="Road brush size"]', "0");
  await page.click('#panel-settings button >> text=Draw roads');
  await page.waitForSelector("#mode-hint:not([hidden])");
  const mapBox = await page.locator("#map").boundingBox();
  await page.mouse.move(mapBox.x + mapBox.width * 0.05, mapBox.y + mapBox.height * 0.5);
  await page.mouse.down();
  await page.mouse.move(mapBox.x + mapBox.width * 0.95, mapBox.y + mapBox.height * 0.5, { steps: 40 });
  await page.mouse.up();
  await page.waitForFunction(() => /^[1-9]\d* unsaved cells?/.test(document.querySelector("#road-status").textContent));
  await assertNoStrayText(page, "#panel-settings");
  await page.click('#panel-settings button >> text=Save roads');
  await page.waitForSelector(".toast:has-text('Roads saved')");
  const roads = await page.evaluate(async (s) => (await fetch(`/api/projects/${s}/roads`)).json(), slug);
  const cells = roads.roads_rle.filter(([v]) => v === 1).reduce((n, [, c]) => n + c, 0);
  assert.ok(cells > 20, `the stroke is saved as road cells: ${cells}`);
  assert.ok(roads.links.length > 0, "a road across the map joins some regions");
  assert.equal(await page.evaluate(async (s) => (await (await fetch(`/api/projects/${s}`)).json()).event_count, slug), eventsBefore, "roads leave the history alone");
  assert.equal(await page.isHidden("#mode-hint"), true, "the brush is put down once the roads are saved");
  // (clear them again so later steps see the map as before)
  await page.evaluate(async (s) => {
    const config = (await (await fetch(`/api/projects/${s}`)).json()).config;
    await fetch(`/api/projects/${s}/roads`, { method: "PUT", headers: { "content-type": "application/json" }, body: JSON.stringify({ road_color: null, edits: [] }) });
    return config;
  }, slug);
  await page.reload();
  await page.waitForSelector("#map");
  await page.click("#tab-settings");
}

// alternate timelines: compare a re-roll beside the current history, then change nothing
await openFold(page, "settings-picture");
await page.waitForFunction(() => {
  const canvases = document.querySelectorAll("#panel-settings [data-fold='settings-picture'] canvas");
  return canvases.length === 2 && canvases[0].width > 1 && canvases[1].width > 1;
});
assert.equal(await page.locator("#panel-settings .palette-row").count(), 6, "one colour row per terrain");
await openFold(page, "settings-compare");
await page.fill('#panel-settings input[name="variant"]', "2");
await page.click('#panel-settings button:has-text("Compare")');
await page.waitForSelector('#panel-settings table.compare');
assert.match(await page.locator("#panel-settings table.compare").innerText(), /wars/, "the table counts wars");
assert.match(await page.locator("#panel-settings table.compare thead").innerText(), /Variant 2/);

// freeze a year, preview another future from it on the map, then go back to the real history
await page.evaluate(() => {
  const slider = document.querySelector("#time");
  slider.value = String(Math.round((Number(slider.min) + Number(slider.max)) / 2));
  slider.dispatchEvent(new Event("input", { bubbles: true }));
});
await page.click("#freeze");
await page.waitForSelector("#variants:not([hidden])");
assert.equal(await page.locator("#freeze-tick").isVisible(), true, "the freeze is marked on the slider");
await page.click('#variants button:has-text("+ New variant")');
await page.waitForSelector('#variants button[aria-pressed="true"]:has-text("V1")');
assert.match(await page.locator("#variants").innerText(), /Variant 1 matches the real history/, "at the freeze year the variant is still the real history");
await page.evaluate(() => {
  const slider = document.querySelector("#time");
  slider.value = slider.max;
  slider.dispatchEvent(new Event("input", { bubbles: true }));
});
await page.waitForFunction(() => /Preview: variant 1 from/.test(document.querySelector("#variants").innerText));
await assertNoStrayText(page, "#variants");
await page.click('#variants button:has-text("Original")');
await page.waitForSelector('#variants button[aria-pressed="true"]:has-text("Original")');
await page.click("#freeze");
await page.waitForSelector("#variants", { state: "hidden" });

// changing the seed needs consent because it discards history
await page.fill('#panel-settings input[name="seed"]', "99");
await page.click('#panel-settings button.primary >> text=Save settings');
await page.waitForSelector("#confirm-dialog[open]");
await page.click('#confirm-dialog button[data-close]');
assert.ok(!(await page.locator("#clear-history").isHidden()), "history must survive a declined discard");

// the region layout: new projects follow ridges and rivers; switching it also needs consent
assert.equal(await page.locator('#panel-settings select[name="layout_version"]').inputValue(), "3");
await page.selectOption('#panel-settings select[name="layout_version"]', "1");
await page.click('#panel-settings button.primary >> text=Save settings');
await page.waitForSelector("#confirm-dialog[open]");
await page.click('#confirm-dialog button[data-close]');
assert.ok(!(await page.locator("#clear-history").isHidden()), "history must survive a declined layout switch");
await page.selectOption('#panel-settings select[name="layout_version"]', "3");


// ---- more of the UI -------------------------------------------------------------------------
// filter the log by one people
await page.click("#tab-peoples");
const firstName = await page.locator("#panel-peoples .people button.link >> nth=0").innerText();
await page.click("#tab-log");
await page.selectOption('#panel-log select[aria-label="Filter by people"] >> nth=0', { label: firstName });
await page.waitForFunction((n) => { const rows = [...document.querySelectorAll("#panel-log .event")]; return rows.length > 0 && rows.length < 200; }, firstName);

// relationships between peoples, and a people's details page
await page.click("#tab-relations");
await page.waitForFunction(() => document.querySelectorAll("#panel-relations .relation").length > 0);
await assertNoStrayText(page, "#panel-relations");
await page.click("#tab-peoples");
await page.click("#panel-peoples .people button.link >> nth=0");
await page.waitForFunction((n) => {
  const panel = document.querySelector("#panel-details");
  return !panel.hidden && panel.textContent.includes(n) && panel.querySelector(".event") !== null;
}, firstName);
await assertNoStrayText(page, "#panel-details");
// the long sections start folded (with counts), open on a click, and stay as left when the page redraws
assert.equal(await foldOpen(page, "details-relations"), true);
assert.equal(await foldOpen(page, "details-wars"), false);
assert.equal(await foldOpen(page, "details-events"), false);
assert.match(await page.locator('[data-fold="details-wars"] > summary .count').innerText(), /^\d+$/);
assert.equal(await page.locator('[data-fold="details-wars"] .relation').first().isVisible(), false, "a folded section hides its body");
await openFold(page, "details-wars");
assert.equal(await page.locator('[data-fold="details-wars"] .relation').first().isVisible(), true);
await page.click("#panel-details [data-fold='details-relations'] > summary"); // close one, then redraw the page
await page.click("#tab-peoples");
await page.click("#tab-details"); // (loads the details again, which redraws them)
assert.equal(await foldOpen(page, "details-wars"), true, "an opened section stays open");
assert.equal(await foldOpen(page, "details-relations"), false, "a closed section stays closed");
await page.click("#panel-details [data-fold='details-relations'] > summary"); // and back to open
const detailsText = await page.locator("#panel-details").innerText();
assert.ok(detailsText.includes("Relationships now") && detailsText.includes("Places") && detailsText.includes("Culture") && detailsText.includes("Faith") && detailsText.includes("Rulers") && detailsText.includes("Wars") && detailsText.includes("Key events"), "details page sections");
await page.screenshot({ path: `${dir}/details.png`, fullPage: true });

// rename a culture from its Details section: the new name shows there and in the log text
const cultureRename = page.locator('[data-fold="details-culture"] button:has-text("Rename")');
assert.ok(await cultureRename.count() > 0, "a people's culture can be renamed");
{
  await openFold(page, "details-culture");
  page.once("dialog", (dialog) => dialog.accept("Renamed Folk"));
  await cultureRename.first().click();
  await page.waitForSelector(".toast:has-text('Renamed everywhere')");
  await page.waitForFunction(() => document.querySelector('[data-fold="details-culture"]')?.innerText.includes("Renamed Folk"));
}

// edit a people (rename) from the Peoples tab
await page.click("#tab-peoples");
// (a living people: the legend lists those, and a people can die out in a changed history)
const livingName = (await page.locator("#legend .legend-item >> nth=0").innerText()).trim();
await page.click(`#panel-peoples .people:has(button.link:text-is("${livingName}")) >> button:text-is("Edit")`);
await page.fill('#edit-dialog input[name="name"]', "Renamed Folk");
await page.click('#edit-dialog button[type="submit"]');
await page.waitForFunction(() => document.querySelector("#panel-peoples").textContent.includes("Renamed Folk"));
await page.waitForFunction(() => document.querySelector("#legend").textContent.includes("Renamed Folk"));

// choose a homeland by clicking the map
await page.click("#panel-peoples .people >> nth=1 >> text=Homeland");
await page.waitForSelector("#mode-hint:not([hidden])");
await page.mouse.click(box.x + box.width * 0.4, box.y + box.height * 0.4);
await page.waitForSelector(".toast:has-text('Homeland set')");

// the DM's hand: select a region, order a disaster there, and the history gains a pinned disaster
await page.mouse.click(box.x + box.width * 0.4, box.y + box.height * 0.4);
await page.click("#tab-log");
await page.click("#panel-log summary:has-text(\"The DM's hand\")");
await page.selectOption('#panel-log select[name="order"]', "disaster");
await page.selectOption('#panel-log select[name="disaster"]', "earthquake");
await page.fill('#panel-log form input[name="time"] >> nth=1', "40");
await page.click('#panel-log button:has-text("Make it so")');
await page.waitForSelector("#confirm-dialog[open]");
await page.click("#confirm-ok");
await page.waitForSelector(".toast:has-text('It happens')");
// a dead zone: paint an area with the brush, the preview lists the regions under it, declare it from a year,
// and the history gains a pinned zone event while the state shows a dead scar over those regions
{
  await page.click("#tab-log");
  await openFold(page, "log-zone");
  await page.selectOption('#panel-log select[aria-label="Brush size"]', "12");
  await page.click("#zone-brush");
  await page.waitForSelector("#mode-hint:not([hidden])");
  assert.ok(await page.isDisabled("#zone-apply"), "nothing painted yet: nothing to declare");
  await page.mouse.move(box.x + box.width * 0.55, box.y + box.height * 0.5);
  await page.mouse.down();
  await page.mouse.move(box.x + box.width * 0.62, box.y + box.height * 0.52, { steps: 6 });
  await page.mouse.up();
  await page.waitForFunction(() => /\d+ regions?:/.test(document.querySelector("#zone-status").textContent) && !document.querySelector("#zone-apply").disabled, null, { timeout: 15000 });
  await assertNoStrayText(page, "#panel-log");
  await page.fill("#zone-time", "60");
  await page.fill("#zone-label", "Ashen Waste");
  await page.click("#zone-apply");
  await page.waitForSelector("#confirm-dialog[open]");
  await page.click("#confirm-ok");
  await page.waitForSelector(".toast:has-text('zone is declared')");
  const slug = await page.evaluate(() => localStorage.getItem("slug"));
  const scars = await page.evaluate(async (s) => (await (await fetch(`/api/projects/${s}/state`)).json()).scars, slug);
  assert.ok(Object.values(scars).some((scar) => scar.kind === "dead"), `a dead scar stands at the end: ${JSON.stringify(scars)}`);
  assert.equal(await page.isHidden("#mode-hint"), true, "the brush is put down once the zone is declared");
  await page.click('#panel-log [aria-label="Filter by kind of event"] >> text=Disaster');
  await page.waitForFunction(() => document.querySelector("#panel-log").innerText.includes("dead zone"), null, { timeout: 15000 });
  await page.click('#panel-log [aria-label="Filter by kind of event"] >> text=Disaster'); // off again
  await assertNoStrayText(page, "#panel-log");
}
// a people can be ordered out of history too (one picker only)
await page.click("#tab-log");
await page.selectOption('#panel-log select[name="order"]', "extinction");
assert.equal(await page.isVisible('#panel-log select[name="second"]'), false, "an extinction names one people");
await page.click("#tab-log");
await page.click('#panel-log [aria-label="Filter by kind of event"] >> text=Disaster');
await page.click('#panel-log .chip:has-text("Pinned only")');
await page.waitForFunction(() => document.querySelectorAll("#panel-log .event").length > 0);
await page.click('#panel-log .chip:has-text("Pinned only")'); // off again
await page.click('#panel-log [aria-label="Filter by kind of event"] >> text=Disaster'); // off again

// a people's history from the Peoples tab, narrowed by category chips
await page.click("#tab-log");
await page.selectOption('#panel-log select[aria-label="Filter by people"] >> nth=0', { value: "" }); // clear the earlier filter
await page.click("#tab-peoples");
const secondName = await page.locator("#panel-peoples .people button.link >> nth=1").innerText();
await page.click("#panel-peoples .people >> nth=1 >> text=History");
await page.waitForSelector("#panel-log:not([hidden])");
await page.waitForFunction((n) => {
  const select = document.querySelector('#panel-log select[aria-label="Filter by people"]');
  return select && select.selectedOptions[0] && select.selectedOptions[0].textContent === n
    && document.querySelectorAll("#panel-log .event").length > 0;
}, secondName).catch(() => {}); // (the assertion below reports a miss)
const chosenName = await page.locator('#panel-log select[aria-label="Filter by people"] >> nth=0 >> option:checked').innerText();
assert.equal(chosenName, secondName, "the History button must filter the log to that people");
const allRows = await page.locator("#panel-log .event").count();
await page.click('#panel-log [aria-label="Filter by kind of event"] >> text=Expansion');
await page.waitForFunction((n) => {
  const kinds = [...document.querySelectorAll("#panel-log .event .meta span:nth-child(2)")].map((e) => e.textContent);
  return kinds.length > 0 && kinds.length <= n && kinds.every((k) => k === "founding" || k === "expansion");
}, allRows);
assert.equal(await page.locator('#panel-log .chip[aria-pressed="true"]').count(), 1);
await page.click('#panel-log [aria-label="Filter by kind of event"] >> text=Expansion'); // off again
await page.waitForFunction((n) => document.querySelectorAll("#panel-log .event").length === n, allRows);

// a region's history: find a region with something in it
await page.click("#tab-region");
const regionOptions = await page.locator("#panel-region select option").count();
let storyRows = 0;
let shownIndex = 1;
for (let i = 1; i < Math.min(regionOptions, 60) && storyRows === 0; i++) {
  shownIndex = i;
  await page.selectOption("#panel-region select", { index: i });
  await page.waitForFunction(() => !document.querySelector("#panel-region").textContent.includes("Loading its history"));
  storyRows = await page.locator("#panel-region .event").count();
}
assert.ok(storyRows > 0, "some region must have a history");
await page.waitForSelector("#panel-region h3:has-text('History here')");
await page.waitForSelector("#panel-region h3:has-text('Places here')");
await assertNoStrayText(page, "#panel-region");

// the map's place markers can be switched off and on again without trouble
assert.ok(await page.locator("#place-key").isVisible(), "the place key shows with the markers");
const keyText = await page.locator("#place-key").innerText();
for (const label of ["Capital", "City", "Port", "Fortress", "Holy site", "Monument", "Battlefield", "Ruin"]) {
  assert.ok(keyText.includes(label), `the key explains ${label}`);
}
assert.equal(await page.locator("#place-key canvas").count(), 8, "one drawn mark per kind plus the ruin");
await page.screenshot({ path: `${dir}/place-key.png`, fullPage: true });

// the Layers menu: closed by default, opens on a click, closes on Escape or a click elsewhere
assert.equal(await page.isVisible("#show-places"), false, "the layer checkboxes are tucked into the menu");
await page.click("#layers > summary");
assert.equal(await page.isVisible("#show-places"), true, "the menu opens");
await page.screenshot({ path: `${dir}/layers.png`, fullPage: false });
await page.keyboard.press("Escape");
assert.equal(await page.isVisible("#show-places"), false, "Escape closes the menu");
await page.click("#layers > summary");
await page.click("#time-label"); // a click elsewhere
assert.equal(await page.isVisible("#show-places"), false, "a click elsewhere closes the menu");
await page.click("#layers > summary");
await page.focus("#show-places");
assert.equal(await page.isVisible("#show-places"), true, "focus inside keeps the menu open");
await page.focus("#play"); // focus moves out of the menu
assert.equal(await page.isVisible("#show-places"), false, "moving focus out closes the menu");
await page.click("#layers > summary");
await page.uncheck("#show-places");
assert.ok(await page.locator("#place-key").isHidden(), "the key hides with the markers");
assert.ok(await page.locator("#scar-key").isVisible(), "the scar key stays while scars are shown");
assert.equal(await page.locator("#scar-key canvas").count(), 3, "one drawn mark each for a lake, rich ore and a dead zone");
await page.uncheck("#show-scars");
assert.ok(await page.locator("#place-key-wrap").isHidden(), "the heading goes when neither is shown");
await page.check("#show-scars");
await page.check("#show-places");
assert.ok(await page.locator("#show-places").isChecked(), "places toggle");

// place names are drawn only once zoomed in; toggling and zooming must not break the map
await page.check("#show-place-names");
await page.click("#zoom-in");
await page.click("#zoom-in");
await page.click("#zoom-in");
// (names and markers are drawn on the overlay canvas, at screen resolution, not on the map canvas)
const overlayPixels = () => page.evaluate(() => document.querySelector("#overlay").toDataURL());
const withNames = await overlayPixels();
await page.click("#layers > summary");
await page.uncheck("#show-place-names");
const without = await overlayPixels();
assert.notEqual(withNames, without, "place names change what the overlay draws at the same zoom");
await page.check("#show-place-names");
await page.click("#zoom-fit"); // (a click outside closed the Layers menu)
await page.click("#layers > summary");
await page.uncheck("#show-place-names");

// colouring the map by culture, then faith, relabels the legend by group; People restores it
const legendText = () => page.locator("#legend").innerText();
const byPeople = await legendText();
await page.selectOption("#color-by", "culture");
const byCulture = await legendText();
assert.notEqual(byCulture, byPeople, "the legend follows the colour mode");
assert.match(byCulture, /\(\d+\)/, "each culture shows how many peoples hold it");
await page.selectOption("#color-by", "faith");
assert.match(await legendText(), /\(\d+\)/, "and so does each faith");
await page.selectOption("#color-by", "people");
assert.equal(await legendText(), byPeople, "People restores the usual legend");
assert.ok(await page.locator("#place-key").isVisible(), "the key returns with the markers");
await page.uncheck("#show-borders"); // (the other layers draw without trouble)
await page.check("#show-borders");
await page.keyboard.press("Escape");

// the key folds away on its own and remembers it
await page.click("#place-key-wrap > summary");
assert.equal(await page.isVisible("#place-key"), false, "the key folds");
await page.waitForFunction(() => localStorage.getItem("fold:place-key") === "0"); // (the toggle event is async)
await page.click("#place-key-wrap > summary");
assert.equal(await page.isVisible("#place-key"), true, "and unfolds");

// a failing history fetch shows an error once and does not loop; "Try again" recovers
let failedCalls = 0;
const failing = (route) => { failedCalls += 1; route.fulfill({ status: 400, contentType: "application/json", body: '{"detail":"boom"}' }); };
await page.route("**/api/projects/*/events?region=*", failing);
await page.selectOption("#panel-region select", { index: shownIndex === 1 ? 2 : 1 }); // not the cached one
await page.waitForSelector("#panel-region :text('Could not load its history')");
await page.waitForTimeout(1500);
assert.equal(failedCalls, 1, "a failed history fetch must not be retried by itself");
await page.unroute("**/api/projects/*/events?region=*", failing);
await page.click("#panel-region >> text=Try again");
await page.waitForFunction(() => !document.querySelector("#panel-region").textContent.includes("Could not load"));

// play / pause
await page.evaluate(() => { const t = document.querySelector("#time"); t.value = "0"; t.dispatchEvent(new Event("input", { bubbles: true })); });
await page.waitForFunction(() => document.querySelector("#time-label").textContent === "Year 0");
await page.click("#play");
await page.waitForFunction(() => document.querySelector("#time-label").textContent !== "Year 0", null, { timeout: 15000 });
await page.click("#play");
assert.equal(await page.getAttribute("#play", "aria-label"), "Play");
// paused means paused: the year must not move afterwards, and the map has caught up with it
const pausedAt = await page.textContent("#time-label");
await page.waitForTimeout(700);
assert.equal(await page.textContent("#time-label"), pausedAt, "the year kept changing after pause");

// terrain painting: pending corrections, consent to discard history, then apply
await page.click("#tab-settings");
await openFold(page, "settings-terrain");
await page.click("text=Paint terrain");
await page.waitForSelector("#mode-hint:not([hidden])");
await page.mouse.move(box.x + box.width * 0.3, box.y + box.height * 0.3);
await page.mouse.down();
await page.mouse.move(box.x + box.width * 0.34, box.y + box.height * 0.3, { steps: 4 });
await page.mouse.up();
await page.waitForFunction(() => /Apply [1-9]\d* correction/.test(document.querySelector("#panel-settings").textContent));
await page.click("#panel-settings button:has-text('Apply')");
await page.waitForSelector("#confirm-dialog[open]");
await page.click("#confirm-ok");
await page.waitForSelector(".toast:has-text('Terrain corrected')");
assert.ok(await page.locator("#clear-history").isHidden(), "history was discarded with consent");
assert.ok(await page.locator("#simulate").isVisible());

// delete the project
await page.click("#delete-project");
await page.waitForSelector("#confirm-dialog[open]");
await page.click("#confirm-ok");
await page.waitForSelector("#welcome:not([hidden])");

// generate a map from a template, preview it, create the project, then stamp a lake on it
await page.click("#welcome-new");
await page.check('#new-form input[name="source"][value="generate"]');
await page.selectOption('#new-form select[name="template"]', "continent");
await page.click("#gen-reroll");
await page.waitForSelector("#gen-canvas:not([hidden])");
await page.fill('#new-form input[name="name"]', "Generated World");
await page.click('#new-form button[type="submit"]');
await page.waitForSelector("#workspace:not([hidden])");
assert.equal(await page.inputValue("#project-select"), "generated-world");
await page.click("#tab-settings");
await openFold(page, "settings-features");
await page.selectOption('select[aria-label="Feature to place"]', "lake");
await page.click("text=Place features");
await page.waitForSelector("#mode-hint:not([hidden])");
const gbox = await page.locator("#map").boundingBox();
await page.mouse.click(gbox.x + gbox.width * 0.5, gbox.y + gbox.height * 0.5);
await page.waitForFunction(() => /Apply [1-9]\d* correction/.test(document.querySelector("#panel-settings").textContent));
await page.click("text=Undo last feature");
await page.waitForFunction(() => /Apply 0 correction/.test(document.querySelector("#panel-settings").textContent));
await page.mouse.click(gbox.x + gbox.width * 0.5, gbox.y + gbox.height * 0.5);
await page.waitForFunction(() => /Apply [1-9]\d* correction/.test(document.querySelector("#panel-settings").textContent));
await page.click("#panel-settings button:has-text('Apply')");
await page.waitForSelector(".toast:has-text('Terrain corrected')");

{
// ---- the layout: one row of tabs, a sticky resizable side panel, keyboard tabs -----------------
await page.click("#tab-peoples");
const tabBoxes = [];
for (const name of ["peoples", "log", "details", "relations", "notable", "region", "settings"]) {
  tabBoxes.push(await page.locator(`#tab-${name}`).boundingBox());
}
assert.ok(tabBoxes.every((b) => b && Math.abs(b.y - tabBoxes[0].y) < 1.5), "all seven tabs share one row");
for (let i = 0; i < tabBoxes.length - 1; i++) {
  assert.ok(tabBoxes[i].x + tabBoxes[i].width <= tabBoxes[i + 1].x + 1, `tab ${i} overlaps the next`);
}
// the Notable tab lists key figures and vassal ties (empty states are fine; no stray null)
await page.click("#tab-notable");
await page.waitForFunction(() => document.querySelector("#panel-notable").innerText.includes("Key figures"));
const notableText = await page.locator("#panel-notable").innerText();
assert.ok(notableText.includes("Vassal ties now"), "the Notable tab has a vassal ties section");
assert.ok(!/\bnull\b|undefined/.test(notableText), "the Notable tab shows no stray null/undefined");
await page.click("#tab-peoples");
await page.screenshot({ path: `${dir}/layout.png`, fullPage: false });

// the panel stays beside the map when the page is scrolled (use a short window so it scrolls)
await page.setViewportSize({ width: 1280, height: 520 });
await page.evaluate(() => window.scrollTo(0, document.body.scrollHeight));
const stuck = await page.locator("aside.side").boundingBox();
assert.ok(stuck.y >= 0 && stuck.y < 160, `the side panel scrolled away (top ${stuck.y})`);
assert.ok(stuck.y + stuck.height <= 521, "the side panel is cut off by the window");
await page.setViewportSize({ width: 1280, height: 900 });
await page.evaluate(() => window.scrollTo(0, 0));

// a field the browser rejects must not hide in a folded section: Save opens the fold
await page.click("#tab-settings");
await openFold(page, "settings-sim");
await page.fill('#panel-settings input[name="sim.war_chance"]', "");
await page.click('[data-fold="settings-sim"] > summary');
assert.equal(await foldOpen(page, "settings-sim"), false);
await page.click("#panel-settings button:has-text('Save settings')");
await page.waitForFunction(() => document.querySelector('[data-fold="settings-sim"]').open);
await page.fill('#panel-settings input[name="sim.war_chance"]', "0.2");
await page.click("#tab-peoples");

// tabs: arrows, Home and End move between them, and only the selected tab is a tab stop
await page.focus("#tab-peoples");
await page.keyboard.press("ArrowRight");
assert.equal(await page.getAttribute("#tab-log", "aria-selected"), "true");
assert.equal(await page.evaluate(() => document.activeElement.id), "tab-log");
assert.equal(await page.getAttribute("#tab-peoples", "tabindex"), "-1");
assert.equal(await page.getAttribute("#tab-log", "tabindex"), "0");
await page.keyboard.press("End");
assert.equal(await page.getAttribute("#tab-settings", "aria-selected"), "true");
await page.keyboard.press("ArrowRight"); // wraps round to the first
assert.equal(await page.getAttribute("#tab-peoples", "aria-selected"), "true");
await page.keyboard.press("ArrowLeft"); // and back to the last
assert.equal(await page.getAttribute("#tab-settings", "aria-selected"), "true");
await page.keyboard.press("Home");
assert.equal(await page.getAttribute("#tab-peoples", "aria-selected"), "true");
assert.equal(await page.isHidden("#panel-log"), true);

// resizing: the arrow keys, then a drag, and the width is remembered across a reload
const sideWidth = async () => (await page.locator("aside.side").boundingBox()).width;
await page.focus("#side-resizer");
await page.keyboard.press("Enter"); // the default width
const defaultWidth = await sideWidth();
await page.keyboard.press("ArrowLeft");
await page.keyboard.press("ArrowLeft");
const wider = await sideWidth();
assert.ok(wider > defaultWidth + 25, `the arrow keys should widen the panel (${defaultWidth} -> ${wider})`);
await page.keyboard.press("ArrowRight");
assert.ok((await sideWidth()) < wider, "ArrowRight narrows it again");
const handle = await page.locator("#side-resizer").boundingBox();
const startX = handle.x + handle.width / 2;
const startY = handle.y + 200;
const before = await sideWidth();
await page.mouse.move(startX, startY);
await page.mouse.down();
await page.mouse.move(startX - 90, startY, { steps: 6 });
await page.mouse.up();
const dragged = await sideWidth();
assert.ok(dragged > before + 60, `dragging the handle left should widen the panel (${before} -> ${dragged})`);
const shownWidth = await page.getAttribute("#side-resizer", "aria-valuenow");
await page.waitForFunction(() => localStorage.getItem("fold:details-wars") === "1"); // (the toggle event is async)
await page.reload();
await page.waitForSelector("#workspace:not([hidden])");
assert.equal(await page.getAttribute("#side-resizer", "aria-valuenow"), shownWidth, "the width is remembered");
assert.equal(await page.evaluate(() => localStorage.getItem("fold:details-wars")), "1", "an opened fold is remembered");
assert.ok(Math.abs((await sideWidth()) - dragged) < 6, "the remembered width is applied");
await page.keyboard.press("Escape");
await page.focus("#side-resizer");
await page.keyboard.press("End");
assert.ok((await sideWidth()) > dragged, "End goes to the widest the window allows");
await page.keyboard.press("Home");
assert.ok((await sideWidth()) < defaultWidth, "Home goes to the narrowest");
await page.keyboard.press("Enter");
await assertNoStrayText(page, "#panel-peoples");

// a narrow window: the panel stacks under the map, the tabs are all reachable, nothing sticks or hides the handle
const widthBeforeNarrow = await sideWidth();
await page.setViewportSize({ width: 700, height: 900 });
assert.equal(await page.isHidden("#side-resizer"), true, "no resize handle when stacked");
const narrowSide = await page.locator("aside.side").boundingBox();
assert.ok(narrowSide.width <= 700, "the panel fits the narrow window");
const narrowMap = await page.locator(".stage").boundingBox();
assert.ok(narrowSide.y >= narrowMap.y + narrowMap.height - 2, "the panel sits below the map when stacked");
await page.locator("#tab-settings").scrollIntoViewIfNeeded();
await page.click("#tab-settings");
assert.equal(await page.getAttribute("#tab-settings", "aria-selected"), "true");
await page.screenshot({ path: `${dir}/narrow.png`, fullPage: true });
await page.setViewportSize({ width: 1280, height: 900 });
assert.ok(Math.abs((await sideWidth()) - widthBeforeNarrow) < 4, "narrowing and widening the window keeps the panel width you chose");
}

// hovering never changes the toolbar's height (a wrapping hover line once pushed the map down under the cursor)
{
  const wideView = page.viewportSize();
  await page.setViewportSize({ width: 520, height: wideView.height });
  const bar = () => page.evaluate(() => document.querySelector(".map-tools").getBoundingClientRect().height);
  const box = await page.locator("#map").boundingBox();
  const idle = await bar();
  for (let k = 1; k < 8; k++) {
    await page.mouse.move(box.x + (box.width * k) / 8, box.y + (box.height * k) / 8);
    assert.equal(await bar(), idle, "the toolbar keeps its height while hovering");
  }
  await page.setViewportSize(wideView);
}

// ---- zooming and panning the map ------------------------------------------------------------
{
  const canvas = page.locator("#map");
  const width = async () => (await canvas.boundingBox()).width;
  const frameScroll = () =>
    page.evaluate(() => { const w = document.querySelector(".canvas-wrap"); return { left: w.scrollLeft, top: w.scrollTop }; });
  const label = () => page.locator("#zoom-label").innerText();
  const fit = await width();
  assert.equal(await label(), "100%");
  assert.equal(await page.isDisabled("#zoom-fit"), true, "nothing to fit at fit");
  assert.equal(await page.isDisabled("#zoom-out"), true, "cannot zoom out past fit");

  // zoom with the wheel at a point: the spot of the map under the pointer must stay under it
  const box = await canvas.boundingBox();
  const px = box.x + box.width * 0.42;
  const py = box.y + box.height * 0.47;
  const spot = async () => {
    const r = await canvas.boundingBox();
    return { x: (px - r.x) / r.width, y: (py - r.y) / r.height };
  };
  await page.mouse.move(px, py);
  const was = await spot();
  await page.mouse.wheel(0, -120);
  await page.waitForFunction(() => document.querySelector("#zoom-label").textContent !== "100%");
  assert.equal(await label(), "125%");
  assert.ok((await width()) > fit * 1.2, "the wheel zooms in");
  assert.equal(await page.evaluate(() => window.scrollY), 0, "zooming does not scroll the page");
  // the terrain is redrawn at the displayed size, so a zoomed map is sharper than the fitted one
  await page.waitForFunction(() => document.querySelector("#map").width > 880);
  const once = await spot();
  assert.ok(Math.abs(once.x - was.x) < 0.006 && Math.abs(once.y - was.y) < 0.006, `the pointer drifted (${JSON.stringify(was)} -> ${JSON.stringify(once)})`);
  await page.mouse.wheel(0, -120);
  await page.mouse.wheel(0, -120);
  await page.waitForFunction(() => document.querySelector("#zoom-label").textContent === "195%");
  const thrice = await spot();
  assert.ok(Math.abs(thrice.x - was.x) < 0.006 && Math.abs(thrice.y - was.y) < 0.006, `the pointer drifted over three steps (${JSON.stringify(was)} -> ${JSON.stringify(thrice)})`);
  // and what the map says is under the pointer follows: hovering shows a region, and a click selects it
  await page.mouse.move(px + 1, py);
  await page.mouse.move(px, py);
  const hover = await page.locator("#hover-info").innerText();
  assert.ok(hover.length > 0, "hovering a zoomed map still describes what is under the pointer");

  // the zoom is remembered per project across a reload
  await page.reload();
  await page.waitForFunction(() => document.querySelector("#zoom-label").textContent === "195%");

  // a sideways scroll (a trackpad) is not a zoom
  await page.mouse.move(px, py);
  const beforeSideways = await frameScroll();
  await page.mouse.wheel(90, 0);
  await page.waitForFunction(
    (left) => document.querySelector(".canvas-wrap").scrollLeft !== left, beforeSideways.left, { timeout: 3000 },
  );
  assert.equal(await label(), "195%", "a sideways scroll leaves the zoom alone");
  assert.ok((await frameScroll()).left > beforeSideways.left, "and scrolls a zoomed map sideways as usual");

  // keys: + - 0 and the arrows (the map has focus)
  await page.focus("#map");
  await page.keyboard.press("0");
  assert.equal(await label(), "100%");
  assert.ok(Math.abs((await width()) - fit) < 1.5, "0 fits the whole map again");

  // touch: two fingers moving apart zoom in, and moving together zoom back out
  const pinch = (from, to) => page.evaluate(([a, b]) => {
    const canvas = document.querySelector("#map");
    const box = canvas.getBoundingClientRect();
    const fire = (type, id, x, y) => canvas.dispatchEvent(new PointerEvent(type, {
      pointerId: id, pointerType: "touch", clientX: box.left + x, clientY: box.top + y, bubbles: true, isPrimary: id === 1,
    }));
    fire("pointerdown", 1, box.width / 2 - a, box.height / 2);
    fire("pointerdown", 2, box.width / 2 + a, box.height / 2);
    fire("pointermove", 1, box.width / 2 - b, box.height / 2);
    fire("pointermove", 2, box.width / 2 + b, box.height / 2);
    fire("pointerup", 1, box.width / 2 - b, box.height / 2);
    fire("pointerup", 2, box.width / 2 + b, box.height / 2);
  }, [from, to]);
  await pinch(40, 80);
  assert.equal(await label(), "200%", "spreading two fingers doubles the zoom");
  await pinch(80, 40);
  assert.equal(await label(), "100%", "pinching them together zooms back out");

  await page.keyboard.press("+");
  await page.keyboard.press("+");
  await page.keyboard.press("+");
  assert.equal(await label(), "195%");
  const start = await frameScroll();
  await page.keyboard.press("ArrowRight");
  await page.keyboard.press("ArrowDown");
  const panned = await frameScroll();
  assert.ok(panned.left > start.left && panned.top >= start.top, "the arrow keys pan a zoomed map");
  await page.keyboard.press("ArrowLeft");
  assert.ok((await frameScroll()).left < panned.left, "and back");
  await page.keyboard.press("-");
  assert.equal(await label(), "156%");

  // dragging with the middle button, or with Space held, pans instead of clicking or painting
  const selectedTab = () => page.evaluate(() => document.querySelector('[role="tab"][aria-selected="true"]').id);
  const tabBeforePanning = await selectedTab();
  const wrapBox = await page.locator(".canvas-wrap").boundingBox();
  const cx = wrapBox.x + wrapBox.width / 2;
  const cy = wrapBox.y + wrapBox.height / 2;
  const before = await frameScroll();
  await page.mouse.move(cx, cy);
  await page.mouse.down({ button: "middle" });
  await page.mouse.move(cx - 60, cy - 40, { steps: 5 });
  await page.mouse.up({ button: "middle" });
  const dragged = await frameScroll();
  assert.ok(dragged.left > before.left + 20, `a middle-button drag pans (${before.left} -> ${dragged.left})`);
  await page.keyboard.down(" ");
  await page.mouse.move(cx, cy);
  await page.mouse.down();
  await page.mouse.move(cx + 40, cy, { steps: 4 });
  await page.mouse.up();
  await page.keyboard.up(" ");
  assert.ok((await frameScroll()).left < dragged.left - 10, "a Space-drag pans too");
  assert.equal(await selectedTab(), tabBeforePanning, "panning must not select a region or change tabs");
  await page.screenshot({ path: `${dir}/zoomed.png`, fullPage: false });

  // the buttons, and the limits
  await page.click("#zoom-in");
  assert.equal(await label(), "195%");
  await page.click("#zoom-fit");
  assert.equal(await label(), "100%");
  assert.ok(Math.abs((await width()) - fit) < 1.5);
  await page.focus("#map");
  for (let i = 0; i < 12; i++) await page.keyboard.press("+");
  assert.equal(await label(), "800%", "the zoom stops at its limit");
  assert.equal(await page.isDisabled("#zoom-in"), true);
  await page.click("#zoom-fit");
  assert.equal(await page.evaluate(() => document.querySelector(".canvas-wrap").scrollLeft), 0);
}

await page.screenshot({ path: `${dir}/ui2.png`, fullPage: true });

// ---- planets: one world shown as a flat projection and as a globe ------------------------------
{
  await page.goto(`${base}/planet.html`);
  await page.waitForSelector("#empty:not([hidden])");
  await page.click("#new-planet");
  // the dialog previews the planet while its settings are chosen, as a globe and a projection
  await page.waitForFunction(() => document.querySelector("#preview-info").textContent.includes("cells"), null, { timeout: 30000 });
  const previewPicture = () => page.evaluate(() => document.querySelector("#preview-flat").toDataURL());
  const firstPreview = await previewPicture();
  await page.selectOption('#new-form select[name="template"]', "islands");
  await page.waitForFunction((was) => document.querySelector("#preview-flat").toDataURL() !== was, firstPreview, { timeout: 30000 });
  const globePreview = await page.evaluate(() => document.querySelector("#preview-globe").toDataURL());
  const pbox = await page.locator("#preview-globe").boundingBox();
  await page.mouse.move(pbox.x + pbox.width / 2, pbox.y + pbox.height / 2);
  await page.mouse.down();
  await page.mouse.move(pbox.x + pbox.width / 2 + 60, pbox.y + pbox.height / 2, { steps: 4 });
  await page.mouse.up();
  assert.notEqual(await page.evaluate(() => document.querySelector("#preview-globe").toDataURL()), globePreview, "the preview globe turns");
  const beforeReroll = await previewPicture();
  await page.click("#reroll-seed");
  await page.waitForFunction((was) => document.querySelector("#preview-flat").toDataURL() !== was, beforeReroll, { timeout: 30000 });
  await page.selectOption('#new-form select[name="template"]', "continent");
  await page.fill('#new-form input[name="name"]', "Smoke");
  await page.fill('#new-form input[name="frequency"]', "12");
  await page.fill('#new-form input[name="peoples"]', "4");
  await page.fill('#new-form input[name="years"]', "400");
  await page.click('#new-form button[type="submit"]');
  await page.waitForSelector("#planet-workspace:not([hidden])", { timeout: 60000 });
  await page.waitForFunction(() => document.querySelector("#status").textContent.includes("regions"), null, { timeout: 60000 });
  await assertNoStrayText(page, "#peoples");
  await assertNoStrayText(page, "#region");
  await assertNoStrayText(page, "#log");
  const painted = (selector) => page.evaluate((sel) => {
    const c = document.querySelector(sel);
    const data = c.getContext("2d").getImageData(0, 0, c.width, c.height).data;
    const seen = new Set();
    for (let i = 0; i < data.length; i += 4 * 97) seen.add(`${data[i]},${data[i + 1]},${data[i + 2]}`);
    return seen.size;
  }, selector);
  assert.ok((await painted("#flat")) > 5, "the flat projection is painted");
  assert.ok((await painted("#globe")) > 5, "the globe is painted");

  // a click on either view selects a region and shows it in the panel
  const flat = await page.locator("#flat").boundingBox();
  for (const fraction of [0.2, 0.3, 0.4, 0.5, 0.6]) {
    await page.mouse.click(flat.x + flat.width * fraction, flat.y + flat.height * 0.45);
    // (the panel fills a moment after the click; a slow runner must not count it as a miss)
    if (await page.locator("#region strong").first().waitFor({ timeout: 1500 }).then(() => true, () => false)) break;
  }
  assert.ok(await page.locator("#region strong").count(), "clicking the projection selects a region");
  assert.equal(await page.isDisabled("#centre"), false);
  await assertNoStrayText(page, "#region");

  // reading views: colour by culture (the map recolours and a key appears), relations, ages, export, log filters
  const flatPicture = () => page.evaluate(() => document.querySelector("#flat").toDataURL());
  const byPeople = await flatPicture();
  await page.selectOption("#color-by", "culture");
  await page.waitForFunction(() => document.querySelectorAll("#legend span").length > 0);
  assert.notEqual(await flatPicture(), byPeople, "colouring by culture changes the map");
  await page.selectOption("#color-by", "people");
  await page.waitForFunction(() => document.querySelectorAll("#legend span").length === 0);
  if (!(await page.evaluate(() => document.querySelector('[data-fold="relations"]').open))) await page.click('[data-fold="relations"] > summary');
  await page.waitForFunction(() => document.querySelectorAll("#relations .relation-row").length > 0, null, { timeout: 15000 });
  await assertNoStrayText(page, "#relations");
  if (!(await page.evaluate(() => document.querySelector('[data-fold="notable"]').open))) await page.click('[data-fold="notable"] > summary');
  await page.waitForFunction(() => document.querySelector("#notable").innerText.includes("Key figures"), null, { timeout: 15000 });
  await assertNoStrayText(page, "#notable");
  if (!(await page.evaluate(() => document.querySelector('[data-fold="ages"]').open))) await page.click('[data-fold="ages"] > summary');
  await assertNoStrayText(page, "#ages");
  const exported = await page.evaluate(async () => {
    const md = await fetch(document.querySelector("#export-link").href);
    const html = await fetch(document.querySelector("#print-link").href);
    return [md.status, (await md.text()).startsWith("# Smoke"), html.status];
  });
  assert.deepEqual(exported, [200, true, 200], "the chronicle exports as Markdown and as a print page");
  const everything = await page.locator("#log .event-row").count();
  await page.selectOption("#log-kind", "disasters");
  assert.ok((await page.locator("#log .event-row").count()) < everything, "the kind filter narrows the log");
  await page.selectOption("#log-kind", "");

  // a people's story opens from its name, and a region has its own story
  await page.locator("#peoples .people-row button.link").first().click();
  await page.waitForSelector("#details-dialog[open]");
  await page.waitForFunction(() => document.querySelector("#details-body").innerText.includes("Relationships now"), null, { timeout: 15000 });
  await assertNoStrayText(page, "#details-body");
  await page.click('#details-body [data-fold="pd-rulers"] > summary');
  assert.ok(await page.locator("#details-body", { hasText: "Rulers" }).count());
  await page.click("#close-details");
  await page.waitForSelector("#details-dialog", { state: "hidden" });
  await page.waitForFunction(() => document.querySelector("#region").innerText.includes("Recent here") || document.querySelector("#region").innerText.includes("Held by"), null, { timeout: 15000 });
  await assertNoStrayText(page, "#region");

  // the setup dialog: add a people (made up and random), change a rule, and run the history again
  const rows = () => page.locator("#peoples .people-row").count();
  await page.click("#setup-planet");
  await page.waitForSelector("#setup-dialog[open]");
  await assertNoStrayText(page, "#setup-dialog");
  await page.click('#setup-dialog button:has-text("Add a people")');
  await page.fill('#setup-dialog [data-tab="peoples"] input[maxlength="60"]', "Redwater Clans");
  await page.click('#setup-dialog [data-tab="peoples"] button.primary');
  await page.click("#add-random");
  await page.waitForFunction(() => document.querySelectorAll("#setup-dialog .people-edit-row").length >= 6, null, { timeout: 15000 });
  await page.click('#setup-dialog [role="tab"]:has-text("Rules")');
  await page.locator("#setup-dialog .rules-grid label", { hasText: "War chance" }).locator("input").fill("0.3");
  await page.click("#setup-dialog .apply-setup");
  await page.waitForSelector("#setup-dialog", { state: "hidden", timeout: 60000 });
  await page.waitForFunction(() => document.querySelector("#peoples").innerText.includes("Redwater Clans"), null, { timeout: 30000 });
  assert.ok(await page.locator("#peoples", { hasText: "Redwater Clans" }).count(), "the added people is in the history");
  const saved = await page.evaluate(async () => (await (await fetch("/api/planets/smoke")).json()).config.peoples.length);
  assert.equal(saved, 6, "the planet now starts with the four generated peoples plus the two added");
  assert.ok((await rows()) >= 6);
  await assertNoStrayText(page, "#peoples");

  // the DM's hand and the event editor: order a disaster, see it pinned as ours, reword it, delete it
  for (const fraction of [0.2, 0.3, 0.4, 0.5, 0.6]) {
    await page.mouse.click(flat.x + flat.width * fraction, flat.y + flat.height * 0.45);
    // (the panel fills a moment after the click; a slow runner must not count it as a miss)
    if (await page.locator("#region strong").first().waitFor({ timeout: 1500 }).then(() => true, () => false)) break;
  }
  if (!(await page.evaluate(() => document.querySelector('[data-fold="hand"]').open))) await page.click('[data-fold="hand"] > summary');
  await page.fill('#hand input[name="time"]', "100");
  page.once("dialog", (d) => d.accept());
  await page.click('#hand button[type="submit"]');
  await page.check("#log-pinned"); // (the recent log is only the last events; the DM's facts have a filter)
  await page.waitForFunction(() => document.querySelector("#log").innerText.includes("yours"), null, { timeout: 30000 });
  await assertNoStrayText(page, "#log");
  assert.ok(await page.locator("#region strong").count(), "the selected region survives the planet reloading");
  const mine = page.locator("#log .event-row", { hasText: "yours" }).first();
  await mine.locator("button.edit").click();
  await page.waitForSelector("#edit-dialog[open]");
  await page.fill('#edit-dialog textarea[name="text"]', "The Great Flood of the smoke test.");
  await page.click('#edit-dialog button[value="save"]');
  await page.waitForFunction(() => document.querySelector("#log").innerText.includes("The Great Flood of the smoke test."), null, { timeout: 30000 });
  await page.locator("#log .event-row", { hasText: "The Great Flood of the smoke test." }).first().locator("button.edit").click();
  await page.waitForSelector("#edit-dialog[open]");
  page.once("dialog", (d) => d.accept());
  await page.click('#edit-dialog button.danger');
  await page.waitForFunction(() => !document.querySelector("#log").innerText.includes("The Great Flood of the smoke test."), null, { timeout: 30000 });
  await page.uncheck("#log-pinned");

  // a dead zone: pick regions on the flat view, declare the zone from a year, and see the state and log carry it
  await openFold(page, "zone");
  await page.click("#zone-pick");
  assert.equal(await page.getAttribute("#zone-pick", "aria-pressed"), "true");
  for (const fraction of [0.2, 0.3, 0.4, 0.5, 0.6]) {
    await page.mouse.click(flat.x + flat.width * fraction, flat.y + flat.height * 0.45);
    if (await page.locator("#zone-apply:not([disabled])").waitFor({ timeout: 1500 }).then(() => true, () => false)) break;
  }
  assert.match(await page.locator("#zone-status").innerText(), /\d+ regions?:/, "the picked regions are listed");
  await assertNoStrayText(page, "#zone");
  await page.fill("#zone-time", "120");
  page.once("dialog", (d) => d.accept());
  await page.click("#zone-apply");
  await page.waitForFunction(async () => {
    const state = await (await fetch("/api/planets/smoke/state")).json();
    return Object.values(state.scars).some((scar) => scar.kind === "dead");
  }, null, { timeout: 30000 });
  await page.check("#log-pinned");
  await page.waitForFunction(() => /dead zone/.test(document.querySelector("#log").innerText), null, { timeout: 30000 });
  await assertNoStrayText(page, "#log");
  await page.uncheck("#log-pinned");

  // dragging the globe turns it (the picture changes) and a click on it selects too
  const before = await page.evaluate(() => document.querySelector("#globe").toDataURL());
  const globe = await page.locator("#globe").boundingBox();
  await page.mouse.move(globe.x + globe.width / 2, globe.y + globe.height / 2);
  await page.mouse.down();
  await page.mouse.move(globe.x + globe.width / 2 + 90, globe.y + globe.height / 2 - 20, { steps: 5 });
  await page.mouse.up();
  assert.notEqual(await page.evaluate(() => document.querySelector("#globe").toDataURL()), before, "dragging turns the globe");

  // the timeline drives both views and the log, and playback advances it
  await page.fill("#time", "0");
  await page.dispatchEvent("#time", "input");
  await page.waitForFunction(() => document.querySelector("#year").textContent === "Year 0");
  await page.click("#play");
  await page.waitForFunction(() => Number(document.querySelector("#time").value) > 40, null, { timeout: 15000 });
  await page.click("#play");
  assert.equal(await page.getAttribute("#play", "aria-pressed"), "false");
  await page.click("#spin");
  assert.equal(await page.getAttribute("#spin", "aria-pressed"), "true");
  await page.click("#spin");
  await page.screenshot({ path: `${dir}/planet.png`, fullPage: true });
  await page.once("dialog", (d) => d.accept());
  await page.click("#delete-planet");
  await page.waitForSelector("#empty:not([hidden])");
}

await browser.close();
assert.deepEqual(problems, [], problems.join("\n"));
console.log("UI smoke test passed");
