# TODO and ideas

Things we will get around to. Add to this as ideas come up (Claude does too: see `CLAUDE.md`, "Ideas and todos"); do not
build an item just because it is listed. Mark one done by changing `[ ]` to `[x]` and moving it to **Done**.
Add one with `/todo <idea>` or by editing this file.

## Interface
- [ ] Map layers: colour the map by culture or faith, not only by people (kinship and holy-war lines at a glance).
- [ ] Place names as labels on the map (hover or zoom), not only markers; click a marker to open its region.
- [ ] Clearer display of pinned (DM) facts versus simulated ones.
- [ ] Map filters by location (a region, landmass or people's holdings) and by time period (a span of years), to show
      or highlight only what happened there and then.

## Lore
- [ ] Epithets for peoples, and myths grown from real events beyond the age legends (e.g. a hero's tale per great war).
- [ ] Wars with several fronts.

## Export and sharing
- [ ] A printable chronicle by era, and a per-region gazetteer.

## Simulation and tuning
- [ ] Balance pass on real maps (wars per century, extinction rate) after trying a few of the DM's own.
- [ ] Compare two seeds side by side.

## Tooling

## Inbox
- [ ] Sea gaps: let the width of a sea crossing affect sea settlement and sea wars the way land barriers do.
- [ ] Isolation could also drift a cut-off province's culture without a full secession (a regional culture inside one realm).
- [ ] Review follow-ups: an isolation "core" is the largest piece, not the capital's; `_river_crossings` also joins
      bays and lake slivers. (Each changes histories: re-pin `GOLDEN` and run the balance check.)
(new ideas land here; sort them into a heading when we next look)

## Done
- [x] DM renaming of wars, faiths, cultures and places (`edit.rename_lore`, `POST /rename`, "Rename…" buttons on the Details page): rewritten in payloads and event text as a record edit; lore events are pinned so a re-simulation keeps the name, a war's are not.
- [x] Eras and legends: named ages folded from the events (`lore.eras_of`: a meteor, a collapse, an extinction or a war that took 3+ regions opens one, at least 100 years apart, at most 12), each with a legend; `GET /eras`, an Ages section in the History tab and an Ages section in the export. Derived, nothing stored.
- [x] Named treaties: every war ends under a named truce or peace ("the Peace of the Red Ford"), stored as `treaty` in the `war_ended` payload; lore only (`DECISIONS` unchanged). Shown in the log text, the Details wars and the export.
- [x] Isolation's core is the piece holding the capital (the richest piece when there is none or several).
- [x] Faiths drive more wars: a rival creed among the peoples one can reach raises its odds of going to war by `faith_effect` x the rivalry (`_crusade`; no extra draw). Balance over 12 worlds x 1000 years, effect 0 -> 0.3: 4 peoples wars/century 1.77 -> 1.86, extinct 0.14 -> 0.12; 8 peoples 3.58 -> 3.75, 0.32 -> 0.29. `GOLDEN` re-pinned.
- [x] Places boost capacity (`SimParams.place_effect`, default 0.2; capital 1.0, port 0.6, city 0.5 of a region's capacity). Which places stand is now rolled on the fate stream. Balance over 12 worlds x 1000 years, effect 0 -> 0.2: 4 peoples wars/century 1.65 -> 1.84, extinct share 0.18 -> 0.15; 8 peoples 3.2 -> 3.54, 0.29 -> 0.29. `GOLDEN` re-pinned.
- [x] Capital moves: a people that loses its capital (conquest, sack, disaster) raises a new one in its richest held region (`_reseat`; place event `reason: relocation`). `GOLDEN` re-pinned.
- [x] Alliance and trade weigh a sea crossing as a moderate barrier (`_SEA_BARRIER`), so a walled-off neighbour is no longer worse than a stranger across the water.
- [x] `_try_split` and `_try_isolation` share one `_may_split` guard (no change to any history).
- [x] `scripts/e2e.sh` runs in CI as its own `e2e` job (Playwright installed in the workflow; first run on GitHub still to be watched).
- [x] Touch support for the map: two-finger pinch to zoom and pan.
- [x] `test_invariants_on_worlds_with_water` no longer trips Hypothesis's nested-given check (its `check_history` import ran inside the test body).
- [x] Markdown export: each people's section now has Rulers, Wars, Culture, Faith and Places.
- [x] Map zoom is remembered per project (localStorage `zoom:<slug>`).
- [x] Place names show in the hover line and a click on a marker selects its region (a marker sits inside its region).
- [x] Settings form keeps unsaved edits when the panel rebuilds (paint/stamp toggles).
- [x] Spread the UI out: one row of tabs, a wider sticky resizable side panel, foldable sections, a Layers menu, keyboard tabs.
- [x] Zoom and pan on the map (scroll wheel, +/-/0, arrow keys, middle-drag or Space-drag).
- [x] Land value: coasts, ore and good soil make land worth more to settle and fight over (`land_value`, geography phase 2).
- [x] Geographic barriers: regions drawn along ridges and rivers (new projects), border strength, and a travel-cost rule (`barrier_effect`; geography phases 1 and 3).
- [x] Geographic isolation: a province cut off from its realm's core may secede peacefully (`isolation_effect`; geography phase 4). A sea-settled holding is now its own piece.
