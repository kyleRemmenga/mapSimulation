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
page.on("pageerror", (e) => problems.push(`pageerror: ${e.message}`));
page.on("console", (m) => { if (m.type() === "error" && !/status of 400/.test(m.text())) problems.push(`console: ${m.text()}`); });
page.on("response", (r) => { if (r.status() >= 500) problems.push(`HTTP ${r.status()} ${r.url()}`); });

await page.goto(base);
await page.waitForSelector("#welcome:not([hidden])");
await page.click("#welcome-new");
await page.fill('#new-form input[name="name"]', "Test World");
await page.setInputFiles('#new-form input[name="map"]', `${dir}/map.png`);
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

// edit an event's text (record mode: nothing regenerated)
await page.click("#tab-log");
const before = await page.locator("#panel-log .event").count();
await page.click("#panel-log .event >> nth=2 >> text=Edit…");
await page.fill("#edit-dialog textarea", "A day the bards still sing about.");
await page.click('#edit-dialog button[type="submit"]');
await page.waitForFunction(() => [...document.querySelectorAll("#panel-log .event")].some((e) => e.textContent.includes("bards still sing")));
assert.equal(await page.locator("#panel-log .event").count(), before);

// settings: change a sim parameter and save
await page.click("#tab-settings");
await page.fill('#panel-settings input[name="sim.war_chance"]', "0.2");
await page.click('#panel-settings button.primary >> text=Save settings');
await page.waitForSelector(".toast:has-text('Settings saved')");

// changing the seed needs consent because it discards history
await page.fill('#panel-settings input[name="seed"]', "99");
await page.click('#panel-settings button.primary >> text=Save settings');
await page.waitForSelector("#confirm-dialog[open]");
await page.click('#confirm-dialog button[data-close]');
assert.ok(!(await page.locator("#clear-history").isHidden()), "history must survive a declined discard");


// ---- more of the UI -------------------------------------------------------------------------
// filter the log by one people
await page.click("#tab-peoples");
const firstName = await page.locator("#panel-peoples .people strong >> nth=0").innerText();
await page.click("#tab-log");
await page.selectOption('#panel-log select[aria-label="Filter by people"] >> nth=0', { label: firstName });
await page.waitForFunction((n) => { const rows = [...document.querySelectorAll("#panel-log .event")]; return rows.length > 0 && rows.length < 200; }, firstName);

// edit a people (rename) from the Peoples tab
await page.click("#tab-peoples");
await page.click("#panel-peoples .people >> nth=0 >> text=Edit");
await page.fill('#edit-dialog input[name="name"]', "Renamed Folk");
await page.click('#edit-dialog button[type="submit"]');
await page.waitForFunction(() => document.querySelector("#panel-peoples").textContent.includes("Renamed Folk"));
await page.waitForFunction(() => document.querySelector("#legend").textContent.includes("Renamed Folk"));

// choose a homeland by clicking the map
await page.click("#panel-peoples .people >> nth=1 >> text=Homeland");
await page.waitForSelector("#mode-hint:not([hidden])");
await page.mouse.click(box.x + box.width * 0.4, box.y + box.height * 0.4);
await page.waitForSelector(".toast:has-text('Homeland set')");

// play / pause
await page.evaluate(() => { const t = document.querySelector("#time"); t.value = "0"; t.dispatchEvent(new Event("input", { bubbles: true })); });
await page.waitForFunction(() => document.querySelector("#time-label").textContent === "Year 0");
await page.click("#play");
await page.waitForFunction(() => document.querySelector("#time-label").textContent !== "Year 0", null, { timeout: 15000 });
await page.click("#play");
assert.equal(await page.getAttribute("#play", "aria-label"), "Play");

// terrain painting: pending corrections, consent to discard history, then apply
await page.click("#tab-settings");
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

await page.screenshot({ path: `${dir}/ui2.png`, fullPage: true });
await browser.close();
assert.deepEqual(problems, [], problems.join("\n"));
console.log("UI smoke test passed");
