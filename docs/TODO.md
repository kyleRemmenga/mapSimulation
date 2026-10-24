# TODO and ideas

Things we will get around to. Add to this as ideas come up (Claude does too: see `CLAUDE.md`, "Ideas and todos"); do not
build an item just because it is listed. Mark one done by changing `[ ]` to `[x]` and moving it to **Done**.
Add one with `/todo <idea>` or by editing this file.

## Interface
- [ ] Real maps: roads drawn on the picture (rivers are done). Roads need a rule to mean something, e.g. easing the border barrier between the regions they join (a new `SimParams` effect, schema migration, re-pinned `GOLDEN`).

- [ ] Planet mode (in progress, separate from the flat map): simulate on a sphere shown as a rotatable globe and a flat projection side by side, live while it plays. Built: sphere tiling, 3-D-noise terrain, regions, sea gaps, the engine on a `PlanetMap` through `RegionGraph`, saved planets with a setup dialog (peoples, rules, world), a preview, and the planet page. Still to do: the planet editing items below, plus rivers and area-weighted capacity (capacity ignores `Sphere.weight`).




- [ ] Planets: paint terrain and drop stamps (mountains, lakes, rivers, forest, desert, island) on the sphere, saved as corrections that survive a re-simulation. Needs cell addressing for corrections on a sphere (today flat ones are x,y) and a brush that works in both views.

- [ ] Planets: import a flat picture of a map onto a planet (resample an equirectangular picture onto the cells, using the same palette and detail reading as flat maps).


## Lore
- [ ] AI summary of the largest events for each region and each people (a short narrative on the region panel and the Details page). Needs a decision on how it stays derived and deterministic (generated on request, cached outside the project's events, never read by the rules) and on which model/API key the DM supplies.
- [ ] Ask questions across the whole history: index the events (RAG over the chronicle, lore and state) so the DM can prompt about details anywhere in the sim and get answers that cite events. Shares the open model/key question with the AI summaries above.

## Export and sharing

## Simulation and tuning

- [ ] Disasters change the geography: a volcano, flood or meteor reshapes the terrain itself (new mountains, lakes, coast), not just ruins a region for a while. Needs a decision on how it stays event-sourced and derived (terrain changes recorded in the event payload, applied on read) and on its effect on region layout and the history guard.

- [ ] Key figures: now and then a notable person (a conqueror, prophet, reformer, great ruler) appears in a people and shifts the world more than ordinary rulers do. Today rulers and commanders are lore only and decide nothing. Needs a decision on how they act on the rules (a temporary trait or strength boost, a war, a schism or a reform) without breaking determinism or the lore/fate stream split, and on how the DM can place or remove one.

- [ ] Dead zones: the DM paints an area (regions, or cells on a flat map or planet) where living is difficult or impossible to some degree (a wasteland, a plague land, a barrier), to split a people or a realm in two, then re-simulates from there. Needs a decision on how it is stored (a recorded fact with a start year, like a disaster's ruins, so changing it later cannot invalidate saved history) and on how it acts on the rules (capacity, settlement, expansion odds, isolation splits).

- [ ] Meteor aftermath: a meteor may turn some of the regions it hits into water (an impact lake or sea), or leave a resource-rich zone (a mining or ore bonanza) in its crater; a rich zone gets its own symbol on the map and in the key. A special case of the geography item above, and it needs the same decision on how a changed region stays event-sourced (recorded in the disaster's payload), plus a new region trait the rules can read (richer land value or capacity).

## Tooling
- [ ] Rename the project to Cartulary: the Python package (`mapsimulation`), the repo and folder, the README and docs, the web UI title and header. Needs a decision on whether saved projects and existing imports keep working (a package rename touches every import and the `python -m mapsimulation.api` command).

## Inbox
- [ ] Bug report: planets may not be saving (the DM's report; not reproduced yet). Check by creating a planet, restarting the server with the same `--root`, and reloading the page. Planets are stored in a hidden `<root>/.planets/<slug>/planet.json`, apart from the flat projects, so they may look missing if the server was started with a different `--root` or the folder is hidden; also check for a failure that the page only shows briefly as a toast, an old schema-1 planet file that is now refused, and the "unreadable" entries in the planet list.
- [ ] A province that secedes after drifting regionally should take its regional culture as its inherited one, and a regional culture could feed `kinship` (today it is lore only).
(new ideas land here; sort them into a heading when we next look)

## Done
- [x] Real maps: rivers. A thin water line in an uploaded picture (a few pixels wide) is no longer outvoted by the land when the picture is shrunk: `ProjectConfig.keep_rivers` (a layout input, off for saved projects, on by default in the New project form) keeps it as a one-cell, 4-connected line (`mapgrid.thin_water_cells`) that layout 3 reads as a river.
- [x] Visual styles: a medieval look for the flat map UI (parchment, manuscript type, inked borders) and a sci-fi look for the planet UI (dark console panels, glowing globe and grid, monospace readouts). Shipped as `style-medieval.css` (`body.flat-page`) and `style-scifi.css` (`body.planet-page`), token-only layers over `style.css`.
- [x] Isolation can drift a cut-off province's culture without a full secession: a regional `culture` event (`event.region`, `payload.regions`) inside one realm, lore only (`isolation_effect`, lore stream).
- [x] Planets: region names (generated per region, DM-renamable from the region panel, anchored to a lat/lon so they follow their place when the region size changes) and name labels on the globe and flat views (a Names toggle; the most important place name is written beneath).
- [x] Shared page code: `h`, `section`, `setChildren`, `readFold` now live in `web/dom.js` and the people-details builder in `web/details.js`, used by both the flat and planet pages (one `h`: properties when the element has one, else attributes; listener names lowercased). No behaviour change; `tests/web/dom.test.mjs`.
- [x] Vassalage follow-ups: the DM's hand can order a vassalage (`vassalize`, suzerain first; refused up front when the pair is allied, at war, already bound or capped) and end one (`release_vassal`); the map draws gold borders between a suzerain's land and its vassal's (`lib.js vassalEdges`, Layers: "Vassal ties"); the timeline comparison counts vassalages (submissions only, `compare.timeline_stats`).
- [x] Planets: a people's story (relationships, places, culture, faith, tales, rulers, wars, key events, from `GET /planets/{slug}/peoples/{id}/details`, opened from any people's name) and a region's story (every event that concerns it, from `GET /planets/{slug}/regions/{n}/story`). The details payload builder moved to `api/views.py` and is shared with the flat route.
- [x] Planets: most reading views. Colour the map by people, culture or faith (with a key), a Relations panel (wars, treaties, trade, vassals), the ages of the world, Markdown export and a print page of the chronicle (regions named "Region N"), and log filters by kind and people. View builders moved from `create_app` into `api/views.py` and `history.py` is typed against a `HistoryWorld` protocol, so flat maps and planets read through the same code.
- [x] Planets: the DM's hand and editing the history. `edit.py` and `hand.py` are generic over an `EditableWorld` protocol (a flat `Project` and a `Planet` both provide it), so a planet gets pinned events, the hand's orders, rewording/moving/deleting events and re-rolling the future through `/api/planets/{slug}/hand`, `/events/{id}` and `/reroll`; a settings change re-runs the history but carries the pins over (dropping them, with the reason, when the world itself changed). The planet page has a hand panel, Edit buttons and pinned/yours badges in the log, and a pinned-only filter.
- [x] Planets: freeze a year and preview other futures from it, and compare timelines. `POST /api/planets/{slug}/variant-state` (re-rolled unsaved, in a small in-memory cache keyed by a digest of config and events) and `/compare` reuse `edit.reroll` and `compare.timeline_stats` (now typed against a `StatsWorld` protocol); the page has Freeze here, a variants strip with Keep this variant, and a Compare dialog.
- [x] Renamed the project to Cartulary: the Python package is now `cartulary` (`python -m cartulary.api`), with the display name, UI title, docs and CI updated. Saved projects hold no package name, so they are unaffected. The GitHub repository and the local folder are still called `mapSimulation` (renaming those is the owner's step).
- [x] Vassalization: on a decisive win (not a rout) the victor may bind the loser as a vassal instead of taking land (`SimParams.vassal_chance`, default 0.35; 0 = off; schema 8 zeroes it for saved projects). A `vassal` event kind (submit/release); a vassal pays `tribute_share` (0.15) of its capacity to its suzerain, answers its calls to war, picks no wars of its own, and may revolt (`revolt_chance`, a war with cause `rebellion`) or be released after about `vassal_years` (120). Balance, 36 worlds x 1000 years, `vassal_chance` 0 -> 0.35: 4 peoples wars/century 1.01 -> 1.01, extinct share 0.157 -> 0.130, 3.6 vassalages and 1.0 revolts per world; 8 peoples 1.84 -> 1.69, 0.295 -> 0.233, 7.1 and 1.8.
- [x] Review follow-up: `_river_crossings` joined bays and lake slivers. Shipped as a new region layout (3, `LAYOUT_RIVERS`: only a thin line of water of at least 6 cells is a river) rather than a history change, so layouts 1 and 2 and `GOLDEN` are untouched.

- [x] Wars with several fronts: `SimParams.front_strain` (default 0.5; 0 = off; schema 7 zeroes it for saved projects). A people at war can be targeted and can open up to 3 fronts, each extra war dividing its strength by 1 + strain. Balance, 12 worlds x 1000 years, 0 -> 0.5: 4 peoples wars/century 2.21 -> 2.15, extinct share 0.207 -> 0.176; 8 peoples 3.95 -> 4.34, 0.311 -> 0.313.
- [x] Map generation: richer terrain within a template: a `coast` noise gives bays, capes and peninsulas, `lakes` drops small enclosed lakes inland (never splitting a landmass), and continent and archipelago now get rivers (`mapgen._Profile`, `_add_lakes`). New projects only.
- [x] Real maps: a map scale. `ProjectConfig.km_per_cell` (display only, 0 = off, set in Settings) shows a scale bar by the zoom controls (`scaleBar` in `lib.js`).
- [x] Real maps: "Suggest colours" guesses each terrain's colour from the colours covering most of the picture (`mapgrid.suggest_palette`, `POST /map-palette`, `GET /projects/{slug}/map-palette`), in the New project dialog and Settings.
- [x] Real maps: re-read a project's stored picture with a new detail or palette from Settings ("How the picture is read"), behind the history guard; a new detail clears corrections and region names whose cells move.
- [x] Real maps, first step: the New project dialog shows the chosen picture beside the terrain it will be read as (`POST /map-preview`), with a detail setting (`detail` = `max_dimension`, up to 1024) and an editable colour palette (`ProjectConfig.palette`, laid over the default; "Pick" a terrain and click the picture to sample its colour). The sea range and sea bridge of a new map follow its size (`model.scaled_sea`: a tenth and two fifths of the longest side) instead of 25 and 100 cells.
- [x] Ten more map templates (pangaea, steppe, highlands, desert world, dry world, ice world, rift, cratered, jungle, marsh): new `_Profile`s with optional `craters`, `rift`, `polar` and `belt` features whose noise is drawn only when on, after the original draws, so the first seven templates make byte-identical maps (flat and planet); in the Generate form, the planet dialogs and the README. Land share on a flat map is capped near 0.8 by the forced ocean border.
- [x] Three more map templates: archipelago (a few large islands), wastes (dry, ridged, mostly desert) and tundra (cold, snow and mountain); profile-only additions in `mapgen.py`, in the Generate form and the README. Existing templates and saved maps are unchanged.
- [x] DM's hand toolset: History tab > "The DM's hand" orders a disaster (kind, severity, the selected region), a war, an alliance, a broken alliance or a trade route opening/closing at a year (`hand.order_event`, `POST /hand`, `engine.plan_disaster`); the server works out the facts from the world then (deterministic, favour shelters), pins the event and re-simulates the future. More tools (extinction, a split, a ruler's death) can follow.
- [x] Bug: the map jumped while hovering. The hover line wrapped the toolbar onto a second row once a region description was long (narrow windows), pushing the map down under the cursor. It is now one ellipsised line (full text in its tooltip); e2e hovers at a narrow width and checks the toolbar keeps its height.
- [x] Sharper terrain: the map canvas is redrawn at whole device pixels per cell for its displayed size (zoom, window and hi-dpi aware, debounced, bitmap capped at 3072 px); the layout size is unchanged (`S.layoutWidth`).
- [x] Plot armor: `People.favor` (0..1, DM-set, "Favour of fate" slider in the add/edit forms): full favour fights as if twice as strong, halves war and disaster losses and settles free land 50% more readily; no draws, neutral at 0. One favoured people in 6 on a continent, 80 worlds x 1000 years, favour 0 -> 0.5 -> 1: mean regions held 13 -> 22 -> 30 of ~108, survived 0.82 -> 0.94 -> 0.96, held a quarter of the map 17% -> 40% -> 56%.
- [x] README rewritten: Install, Run (all server options), a five-step "Your first world", and the feature list regrouped (Maps, History, tunable Rules, Editing, UI) instead of one long paragraph; Develop notes the pre-commit hook.
- [x] Islands never settled on big maps: `sea_range` is absolute cells, so wide gaps left whole island groups with no sea link (and groups with no founding people stay empty, which is fine). `SimParams.sea_bridge` (default 100, schema 6 zeroes it for saved projects) adds the shortest crossing that joins each separate group; checked on 300x200 islands maps over 6000 years: every landmass in a group a people can reach is now settled. Balance on 300x200 islands maps, 12 worlds x 1000 years, bridge 0 -> 100: 4 peoples wars/century 0.34 -> 0.39, extinct share 0.042 -> 0.042; 8 peoples 1.32 -> 1.47, 0.125 -> 0.115; sea settlements/world 2.9 -> 4.8 and 3.6 -> 6.0. Islands are calm (few wars) either way.
- [x] Crisp place markers and names: drawn on an overlay canvas sized to the displayed map times the device pixel ratio (`drawOverlay`), so they no longer blur when scaled or zoomed. The terrain canvas is still drawn at a fixed scale (see the sharper-map item).
- [x] Sea gaps: `SimParams.sea_gap_effect` (default 0.5; 0 = off) weighs sea settlement targets, the chance of sailing and naval war targets by 1 / (1 + effect x boat distance / sea_range) (`sea.compute_sea_gaps`, `SimContext.sea_gap`, schema 5 zeroes it for saved projects). The 12-world balance run had no water, so `GOLDEN` and the numbers did not move; check it on an islands map.
- [x] Epithets for peoples and tales from their greatest victories (`lore.epithet_of`, `lore.myths_of`, derived from wars, voyages and treaties): shown on the Details page ("Known as", a Tales section) and in each people's export section.
- [x] Printable chronicle by age and a per-region gazetteer: the Markdown export groups the chronicle under each age and ends with a Gazetteer (`history.gazetteer`); `GET /print.html` and a "Print chronicle" button open a print-ready page (all text escaped).
- [x] Compare timelines (not seeds, which redraw the map): Settings > Alternate timelines sets the history beside the same world re-rolled with a chosen variant (`POST /compare`, `compare.timeline_stats`), saves nothing, and can keep the other one via `/reroll`.
- [x] The map dims regions that the log's filters (people, kind, pinned, years, region) do not touch (`GET /events?touched=true` counts the regions of all chosen events; Layers: "Dim regions outside the log filter").
- [x] Map layers: Layers menu "Colour by" People / Culture / Faith (legend groups the peoples; `/state` now names each people's culture and faith).
- [x] Place names as labels on the map (Layers: "Place names", drawn from 150% zoom at a steady on-screen size).
- [x] Pinned (DM) facts stand out in the log (accent edge and badges) and a "Pinned only" filter (`GET /events?pinned=`).
- [x] Log filters by span of years and by the selected region ("Selected region only"); the map itself is not yet dimmed by them.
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
