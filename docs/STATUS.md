# Project status

Last updated: 2026-11-29. The project was renamed Cartulary (branch `chore/rename-cartulary`): the package is `cartulary`, and every older mention of `mapsimulation` below is that package under its former name. PRs #1-#26 are merged into `main` (#14: map dimming, timelines, export, epithets, sea gaps and bridges, crisp
markers, plot armor, README; #15: sharper terrain, the hover fix, the DM's hand, three more map templates). Branch
`feature/small-todos` (PR #16) is merged (an `extinction` order for the hand; first step of real-map uploads). Branch
`feature/reread-map` (PR #17) is merged (re-reading a saved project's picture from Settings, suggesting a palette from a picture; below).
`feature/richer-terrain` (PR #18, merged: richer generated terrain, and the DM's hand after a split) and `fix/time-slider-follows-end` (PR #19, merged)
followed. `feature/war-fronts` (PR #21, merged) added wars on several fronts (below). `feature/layout-3` (PR #22, merged) added region layout 3 (rivers only; Geography phase 1 below). `feature/fold-history` (PR #23, merged), `feature/map-scale` (PR #20, merged; the map scale, below) and `fix/pause-playback` (PR #24, merged) followed, and PR #25 (TODO list) is merged. `feature/freeze-variants` (PR #26, merged) added freezing a year and previewing variants (below). PR #27 (STATUS update) is merged. `feature/vassalization` (PR #28, merged) added vassalage (below). PR #29 (vassalage follow-ups) is merged; PRs #30 (picture rivers) and #31 (rename) are open. PRs #45 (terrain scars) and #46 (dead zones) are merged; PR #48 (`feature/places-after-rulers`, key figures' namesake settlements, replacement capitals and holy sites) is merged; PR #47 (`feature/regional-culture-inheritance`) and PR #49 (`feature/regional-culture-kinship`) are open. Branch `feature/roads` (no PR yet, uncommitted) adds roads (below). Branch `feature/planet-core` (no PR yet, built on the rename branch; the planet work through colour/relations/ages/export is committed, the people and region stories are uncommitted) adds the planet-mode prototype (below).

## What exists
A local tool for DMs: upload a map image, define (or randomly fill) peoples, simulate history, read
per-people logs, edit any event, export Markdown. Pipeline and design rules are in `CLAUDE.md`;
usage is in `README.md`.

- Map ingest -> regions (with DM-editable, deterministic names) -> project folders (`project.json` + map).
- Event-sourced, seeded simulation: expansion (incl. sea crossings), wars, alliances, trade,
  disasters, vassalage, extinction. `WorldState.apply` is pure; the engine only decides.
- Editing: `record` (rewrite text) or `resimulate` (pinned facts kept; impossible ones become visible
  warnings and are retried next time).
- HTTP API (`/api`) with safety rules (size/time/step budgets, host/origin/optional token checks,
  fail-fast project locks, heavy-work slots). Plain-JS browser UI at `/`.
- History views: click a region to list every event touching it (`GET /events?region=`); a
  **People History** button opens the History tab filtered to that people; kind filters are
  Expansion/Military/Diplomacy/Disasters/Notes chips (the `kind` query parameter repeats).
- Map generation: `mapgen.py` templates (continent,
  islands, mountainous, river valley) rendered to a palette PNG at project creation, with a preview
  and re-roll in the New project dialog; `stamps.py` shaped features (mountains, lake, river, forest,
  desert, island) previewed by `POST .../terrain-stamp` and saved as terrain corrections.
  The e2e script's generate+stamp section is covered by the e2e smoke run on PR #17's branch (below).
  Richer terrain (`feature/richer-terrain`, PR #18, merged): each `_Profile` gained `coast` (amplitude of a fine fbm laid on the height field,
  drawn after the moisture noise, giving bays, capes and peninsulas) and `lakes` (`_add_lakes`: up to that many small lakes in the lowest
  ground well inland (never within two cells of other water), kept apart and never splitting a landmass). Continent now has 2 rivers and archipelago 1;
  wastes has coast but no lakes. Only maps generated for new projects change; saved maps are untouched. Tests in `tests/test_mapgen.py`
  (lakes on most continents, lakes enclosed and never splitting a landmass, rugged coasts longer than smooth ones).
- Personality (committed): seven independent trait axes
  (belligerence, martial, ambition, seafaring, sociability, mercantilism, honor) plus `cohesion`,
  archetype-seeded generation and a derived temperament label; schema 2 migrates old projects.
- Splitting (PR #3): overextended peoples lose provinces to secession,
  civil war or collapse into successors; born peoples live only in event payloads
  (`model.derived_peoples`) and appear in the UI under "Born in the history". Balance over 24
  worlds of 8 peoples: at 3000 years 8.3 living (1.8 with splitting off), top land share 0.32
  (0.87 off); about 1% of new peoples die within a century.
- Born peoples are editable (PR #4): `PATCH /peoples/{id}` on a split's child rewrites it inside its
  birth event (record edit; the event is pinned so re-simulation keeps it); Edit button in the UI.
- Relationships (PR #5): `relations.py` folds events into per-pair tallies
  (wars and winners, alliances, betrayals, routes) with current standing taken from the replayed state;
  `GET /relations`, `GET /peoples/{id}/details` (key events via `history.key_events`), a Relations tab and a
  Details page opened by clicking a people's name.
- War lore and rulers (PR #6): every war has a name and a cause (betrayal, grudge, sea rivalry,
  glory, conquest, border, ally call, secession) and decisive wars a named battle; stored in event payloads
  (`war_name`, `cause`, `battle`) and drawn from a separate lore RNG stream (`{seed}:lore`) so decisions never
  change (`tests/test_sim_hardening.py::DECISIONS` pins that). The Details page has a Wars section. Rulers and
  commanders (`succession` event kind): each people has a line of named rulers (regnal numbers, epithets from
  its traits, a name palette per people); decisive wars name who led the victor. Details page shows the sitting
  ruler, the rulers list and each war's commander.
- Cultures (Phase 1, PR #7, merged): a `culture` event kind (founded, inherited,
  drifted into, adopted); each people has a named culture with customs, and a lineage when one drifts from another
  (`WorldState.cultures/culture_of/kinship/lineage`). Peoples of one culture name rulers alike (lineage-based name
  palettes). `SimParams.culture_affinity` (default 0.3; 0 = off) makes kin likelier allies and trade partners and
  less likely war targets, with no extra random draws; new war cause `kindred`; a people born of a split drifts into a
  culture of its own with chance 0.25 (0.5 for rebels in a civil war). `GET .../details` adds `culture` and `culture_history`; `GET /relations` adds
  `kinship`. UI: Culture section on the Details page, a kinship tag on relations, a History **Culture** filter,
  a Settings label. Balance over 24 worlds, 1000 years, affinity 0.0 -> 0.3: 4 peoples wars/century 0.95 -> 1.03,
  alliances 2.84 -> 3.10, routes 4.29 -> 4.42, extinct share 0.229 -> 0.216; 8 peoples 1.64 -> 1.61, 5.03 -> 5.09,
  7.15 -> 7.23, 0.262 -> 0.271. Wars between kin roughly halved (kin-war share 0.09 -> 0.06 and 0.04 -> 0.02).
  `DECISIONS` is pinned with `culture_affinity=0` (equal to the pre-culture history); `GOLDEN` re-pinned.
- Religions (Phase 2, PR #8, merged): a `faith` event kind (actions
  found, adopt, schism, forsake; reasons founding, birth, trade, alliance, conquest, heresy, reform); reducer state
  `WorldState.faiths/faith_of/faith_lineage/bond` and a `Faith` record. Rolls that feed the rules are on the separate
  fate stream (`{seed}:fate`), names and tenets on the lore stream: 80% of starting peoples found a faith; a child inherits its parent's (heresy chance 0.6 for civil-war rebels, 0.08
  otherwise; a faithless parent's child founds one with 0.3); faiths spread through trade (0.06), alliances (0.10) and
  conquest (0.35, the conquered take the victor's); a new ruler may lead a schism (reform: 0.15 usurper, 0.03 heir).
  `SimParams.faith_effect` (default 0.3; 0 = off) acts through two draw-free factors: `_amity` (a shared faith raises
  alliance/trade odds, a faith against its heresy lowers them) and `_zeal` (war-target weight: down for a shared
  faith, up for rival faiths, most for a heresy); both are exactly 1.0 when the effect is 0 or either people has no
  faith. New war cause `holy_war` (a faith against its heresy, or a belligerent people (>= 0.7) against any other
  creed): lore, appears even with the effect off. `lore.py` adds `faith_name`, `schism_name`, `tenets_for`,
  `faith_history`. `GET .../details` adds `faith` (name, tenets, lineage, followers, heretics, unbelievers) and
  `faith_history`; `GET /relations` rows add `bond`. UI: Faith section on the Details page, a bond tag on relations
  ("Same faith", "A faith and its heresy", "Different faiths"), a History **Faith** filter, a Settings label.
  `edit._LORE_KINDS` includes FAITH. `DECISIONS` is pinned with both effects off (`NO_LORE_RULES`:
  `culture_affinity=0`, `faith_effect=0`); `GOLDEN` re-pinned. Culture and faith ids are hashes of
  the name, not counters. Balance over 24 worlds, 1000 years, `faith_effect` 0.0 -> 0.3 (`culture_affinity` 0.3 in
  both): 4 peoples wars/century 0.95 -> 1.06, alliances 3.13 -> 3.17, routes 4.57 -> 4.54, extinct share 0.213 ->
  0.225; 8 peoples 1.56 -> 1.66, 5.09 -> 5.42, 7.22 -> 7.49, 0.267 -> 0.246; holy-war share of wars 0.24 -> 0.34 and
  0.30 -> 0.37 (a label). A history that already holds a faith never gets one retroactively (`resume` offers a
  pre-faith history faiths once, only when none exists; a world where nobody rolled one looks the same). Flavour
  (names, rulers' epithets) can never change a war; the fate stream does, through faith and culture.
- Places (PR #9): a `place` event kind (actions found, fall; kinds capital, city, port,
  fortress, holy_site, monument, battlefield; fall causes war, disaster, abandonment). `event.region` carries the
  region, so region history and the layout guard pick places up; at most 12 per region. Reducer state
  `WorldState.places` (a `Place` record: founder, founded, fell, fell_cause; `places_in`, `standing_in`). The holder is
  derived (owner of the region now) and places survive their owner's extinction. Originally lore only; since `feature/lore-rules` places raise capacity (see below).
  Names are drawn on `lrng`, `GOLDEN` re-pinned. Engine hooks: a capital in each
  starting people's homeland (and for a forced founding); a seat of power for a people born of a split that holds no
  settlement; 12% of newly settled regions become a named settlement (port if coastal and sea-linked, fortress if
  mountain-dominant, else city; every sea settlement is a port); battlefields at decisive wars' battle regions;
  conquered settlements sacked 25% (cause war); every standing non-battlefield place in a disaster-ruined region falls
  (cause disaster); a new ruler raises a monument 5% of the time, named for them; while a key figure reigns, half of their new city/port/fortress settlements, replacement capitals and (for a prophet or reformer's faith) holy sites are named for them (`_NAMESAKE`, `lore.namesake_name`, e.g. "Doricford"; roll and name on `lrng`, none when `figure_chance` is 0; the event text ends ", named for Doric II." and `payload.deed` is the figure's id, so the Details page lists "Founded Doricford"; founding and secession capitals, and holy sites of a faith that is no figure's deed, are not); a new faith gets a holy site 60% of
  the time; `resume` gives a capital to each living people that has founded no place and holds no settlement (a pre-places history, or a people the DM added). Names are a culture-palette root plus a
  kind suffix (holy sites are two words); fixed names (battles, monuments) get an ordinal if repeated
  (`lore.unique_name`); ids are name hashes (`plc-...`). `lore.py` adds `PLACE_KINDS`, `place_name`, `monument_name`,
  `battlefield_name`, `unique_name`, `places_founded`. `GET /state` adds `places` (by region); `GET .../details` adds
  `places` (held, ruins, founded). UI: Details "Places" section, Region panel "Places here", hover text lists places,
  map markers (star capital, square city, circle port, triangle fortress, plus holy site, diamond monument, cross
  battlefield; hollow = ruin) behind a **Places** checkbox, a History **Places** filter. `edit._LORE_KINDS` and the
  hardening test's `LORE_KINDS` include PLACE.
- UI layout (PR #10): a wider side panel
  (default `clamp(32rem, 38vw, 46rem)`) that is sticky under a sticky header and is the only inner scroller; six tabs on one
  non-wrapping row following the tabs pattern (arrows/Home/End, roving tabindex); a drag handle (`role=separator`, arrows,
  Home/End/Enter) resizes it, width kept in localStorage (24-60rem); below 62rem it stacks. Foldable sections via
  `section(id, title, children, {open, count})` (native `details`, state in localStorage `fold:<id>`) in Details, Settings,
  Peoples, History and Region; five raw sim setting names got labels. Map **Layers** popover (peoples, borders, places,
  original map) and a foldable Key to places that hides with the Places layer. Map zoom 1x-8x (wheel around the pointer,
  keys, +/Fit/- buttons, middle-drag or Space-drag pan). `setChildren(panel, ...)` replaced `replaceChildren` (a null
  entry showed as the text "null" in the Region panel). Pure helpers in `lib.js` (`clampZoom`, `zoomStep`, `scrollForZoom`,
  `panStep`, `clampSideWidth`, `tabAfterKey`) are unit tested. Also new: `docs/TODO.md` and `.claude/commands/todo.md`.
- Geography, phase 1 (branch `feature/geography`, committed): `RegionMap.barriers` (derived border strength per
  neighbouring pair, 0 open .. 1 a wall, from the terrain either side via `regions.BARRIER`; not in the fingerprint).
  `ProjectConfig.layout_version`: 1 classic (default, what every saved project keeps), 2 natural (also joins across bays; watershed growth so
  borders settle on ridges and river banks, seeds on passable land, regions across a single-cell river become
  neighbours with `RIVER_BARRIER`). Storage schema 3 (`_migrate_2_to_3` sets 1 on old projects and sets `land_value`, `barrier_effect` and `isolation_effect` to 0 in their
`sim` params, so re-simulating an old project keeps the rules it was made under); `POST /projects` sets 3
  for new ones (layout 3, branch `feature/layout-3`, PR #22, merged: draws regions exactly like 2, same labels and
  fingerprint, but only joins regions across a real river, a thin line of water (not covered by an all-water 3x3 block)
  of at least `MIN_RIVER_CELLS` = 6 cells, so inlets, pools and bay mouths no longer count; layouts 1 and 2 are unchanged
  and `GOLDEN` is untouched; no schema bump, `layout_version` now allows 1..3; the Settings select has a third option); layout is a layout input in `Project.modified`'s guard. `GET .../regions` rows add `barriers`
  (neighbour id string -> strength). UI: Settings "Region layout" select, Region panel lists borders with a word from
  `lib.js borderWord`. Phase 3 (below) makes the rules read barriers; phase 4 adds isolation splits.
- Geography, phase 2 (branch `feature/geography`, committed): land value. `state.region_value(region, land_value)` =
  1 + land_value x (0.5 coast + 1.0 mountain/snow share + 0.5 plains share); exactly 1.0 when `land_value` is 0.
  `SimContext.value` holds it per region. `SimParams.land_value` (default 0.3; 0 = off) acts as a draw-count-neutral
  modifier: `engine._appeal` (capacity x value) weights free-region and sea settlement, `engine._prize` (mean value of the
  rival's land within reach) multiplies the war-target weight, and `_take_regions` seizes richer border regions first
  (weighted choice; the uniform draw when off). Population capacity is unaffected. `GET .../regions` rows add `value`;
  the Region panel shows "Worth N x an ordinary region" when above 1; a Settings label. `DECISIONS` is pinned with
  `NO_LORE_RULES` (now also `land_value=0`); `GOLDEN` re-pinned. New `tests/test_land_value.py`. Balance check
  (wars per century, extinction rate) with the effect on has not been re-run for this edit.
- Geography, phase 3 (branch `feature/geography`, committed): travel cost. `SimParams.barrier_effect` (default 0.5; 0 = off)
  weights existing odds by `engine._ease(a, b)` = 1 / (1 + effect x `regions.barrier(a, b)`), with no extra draws:
  `_route_ease` (easiest land border into a region from the land a people holds) weights free-region settlement and
  scales the expansion gate (by the best way in); `_border_ease` (easiest land crossing between two peoples) multiplies
  war-target, alliance-partner and trade-partner weights. All are exactly 1.0 when the effect is 0 or there is no land
  border (sea links and sea settlement are unaffected). `NO_LORE_RULES` now also sets `barrier_effect=0`; `GOLDEN` is
  unchanged (the flat reference map has no barriers). New `tests/test_barrier_effect.py`. Reported balance check on 4
  map templates stayed within noise (numbers not recorded here; not re-run by me). Settings label added.
- Geography, phase 4 (branch `feature/geography`, committed): isolation splits. `SimParams.isolation_effect` (default 0.15;
  0 = off; tuned down from 0.3 after the balance check, which gave about 0.1-0.25 isolation splits per century (reported,
  not re-run by me)). `engine._holding_pieces` splits a people's regions into land-connected pieces over borders with barrier
  below `_ISOLATION_BARRIER` (0.5); sea links and gaps cut. `_try_isolation` (called after `_try_split` in `_act`) takes no draw
  unless a piece is cut off and the effect is on; rate = `split_chance` x effect x cut-off share of capacity x (1 - cohesion/2);
  the core is the piece with most capacity and the largest other piece secedes peacefully. New split cause `isolation`
  (`SPLIT_CAUSES`); `_split` gained `cut_off`. The child drifts into its own culture more often (`_DRIFT_ISOLATION` 0.45) and
  follows a heresy more often (`_HERESY_ISOLATION` 0.25). Settings label added. `NO_LORE_RULES` now also sets
  `isolation_effect=0`; `GOLDEN` re-pinned. New `tests/test_isolation.py`.
- Markdown export: `GET /api/projects/{slug}/export.md` and an **Export Markdown** button. Each people's section now has
  Rulers, Wars, Culture, Faith and Places subsections (empty ones left out; `history._people_sections`); the endpoint passes
  the replayed state's deaths so a collapse-ended people's wars close, and still exports (without end dates) if the history does not replay.
- TODO batch (`feature/todo-batch`, committed, 10 commits): the Settings form keeps unsaved edits across panel rebuilds
  (`S.settingsDraft`); map zoom is remembered per project (localStorage `zoom:<slug>`, `lib.js savedZoom`); touch pinch to
  zoom and two-finger pan (`lib.js pinchZoom`); Layers menu gains **Colour by** People/Culture/Faith (kept in localStorage
  `colorBy`; `GET /state` peoples now carry `culture` and `faith` as `{id, name}` or null; colours via `lib.js groupColor`; the
  key lists one swatch per culture or faith) and **Place names (when zoomed in)** (from 150% zoom, `lib.js placeLabel`);
  pinned and DM events are set apart in the log (a "pinned" badge) with a **Pinned only** chip (`GET /events?pinned=true|false`);
  the log can be narrowed to a From/To span of years and to the region selected on the map (the existing `start`, `end`
  and `region` parameters); `_Engine._may_split` is the one guard shared by `_try_split` and `_try_isolation` (no history
  changes); CI has a separate `e2e` job running `scripts/e2e.sh` with Playwright installed in the workflow; the
  water-invariant test now imports `check_history` at module level.
- Lore feeds the rules (`feature/lore-rules`, committed, 7 commits; each re-pinned `GOLDEN`, `DECISIONS` unchanged):
  - Sea crossings count as a moderate barrier (`engine._SEA_BARRIER` 0.5) in alliance and trade partner weights, so a
    walled-off neighbour is no worse than a stranger across the water.
  - Capital moves: a people that loses its capital raises a new one in its richest held region (`_reseat`, no draw; place
    event `payload.reason == "relocation"`, `payload.replaces` = the old id).
  - Places are no longer pure lore: `SimParams.place_effect` (default 0.2; 0 = off) raises a region's capacity while a
    place stands (`state.PLACE_WEIGHT`: capital 1.0, port 0.6, city 0.5, holy site 0.25, monument 0.2, fortress 0.1,
    battlefield 0; `WorldState.place_boost`). Whether a place exists (settlement, holy site, monument, sack) is now rolled on
    the fate stream `frng` (names stay on `lrng`). Reported balance, 12 worlds x 1000 years, effect 0 -> 0.2: 4 peoples
    wars/century 1.65 -> 1.84, extinct share 0.18 -> 0.15; 8 peoples 3.2 -> 3.54, 0.29 -> 0.29 (from `docs/TODO.md`; not re-run by me).
  - `faith_effect` also raises a people's odds of war when a rival creed is within reach (`engine._crusade`, no draw).
    Reported, effect 0 -> 0.3: 4 peoples wars/century 1.77 -> 1.86, extinct 0.14 -> 0.12; 8 peoples 3.58 -> 3.75, 0.32 -> 0.29.
  - Isolation's core is the piece holding the capital (the richest if none or several).
  - Named treaties: every war ends under a named truce or peace, stored as `treaty` in the `war_ended` payload
    (`lore.treaty_name`, `lrng`); shown in the log, Details wars and export.
  - Eras: `lore.eras_of` folds named ages (a meteor, collapse, extinction or a war taking 3+ regions; at least 100 years
    apart, at most 12) with legends; `GET .../eras`, an Ages section in the History tab and in the export. Derived.
  - DM renaming: `edit.rename_lore`, `POST .../rename`, "Rename..." buttons on the Details page.
  - Migration: storage schema 4 (`_migrate_3_to_4`) sets `place_effect` to 0 on saved projects, so their recorded populations replay as written. `NO_LORE_RULES` also sets `place_effect=0`.
- Seeds and more (`feature/seeds-and-more`, committed, 5 commits):
  - Map dimming: `GET /events?touched=true` adds `touched` (region id -> how many of all the chosen events concern it,
    via `history.event_regions`); with a narrowed log the map greys regions outside it (Layers: **Dim regions outside the
    log filter**, on by default).
  - Alternate timelines: `POST /compare {variant}` re-rolls the whole history from the start (pinned facts and homelands
    kept) and returns `current` and `alternate` as `compare.timeline_stats` (event counts, peoples alive, each people's
    population and land share) plus a `warnings` count; it saves nothing. Settings > **Alternate timelines** shows the table
    and **Keep the other timeline**, which posts the same `variant` to `/reroll` from the first year. These are timelines,
    not seeds, because changing the seed redraws the map and discards the history.
  - Export: the chronicle is grouped by age when there is more than one, and ends with a Gazetteer (`history.gazetteer`:
    named regions with terrain, holder, places, event count, ruin; skipped if the layout changed). `GET .../print.html`
    and a **Print chronicle** button give a print-ready page (`history.markdown_to_html` escapes all text).
  - Epithets and tales: `lore.epithet_of` (derived: vanished, unbroken, victorious, conquering, embattled, seafaring,
    sworn; reason included) and `lore.myths_of` (up to 3 tales from the biggest won wars that have a commander and battle).
    `GET .../details` adds `epithet` and `myths`; Details shows "Known as ..." and a Tales section; both are in the export.
  - Sea gaps: `SimParams.sea_gap_effect` (default 0.5; 0 = off). `sea.compute_sea_gaps` gives each sea link's boat distance;
    `SimContext.sea_gap`; `engine._gap_ease` = 1 / (1 + effect x gap / sea_range) weights sea-settlement targets and the
    odds of sailing, and `_sea_ease` weights sea war targets; sailors leave from the narrowest shore; exactly 1.0 when off,
    no extra draw. Storage schema 5 (`_migrate_4_to_5`) sets it to 0 on saved projects. `NO_LORE_RULES` also sets
    `sea_gap_effect=0`. No balance check with the effect on is recorded here.
- Seeds and more (merged in #15; balance figures below are as reported by the author, not re-run by me):
  - Sea bridges: `SimParams.sea_bridge` (default 100 cells; 0 = off). `sea_range` is absolute cells, so on big maps whole island
    groups had no sea link. `sea.compute_sea_gaps(regions, max_distance, bridge_distance)` also collects crossings up to
    `sea_range + sea_bridge` and adds, Kruskal-style (shortest first), only those that join landmass groups the in-range links leave
    apart; in-range links are unchanged. `sea_gap_effect` weighs a long bridge down like any gap. Storage schema 6
    (`_migrate_5_to_6`) sets it to 0 on saved projects; `NO_LORE_RULES` has `sea_bridge=0`; Settings label added. Reported balance,
    islands maps, 60 worlds x 1000 years, `sea_bridge` 0 -> 100: 4 peoples wars/century 0.44 -> 0.53, extinct share 0.062 -> 0.054;
    8 peoples 1.31 -> 1.67, 0.110 -> 0.138. On 300x200 islands maps over 6000 years every landmass in a reachable group is now settled.
  - Plot armor: `People.favor` (0..1, default 0, DM-set; not a trait axis, so never rolled and not in the temperament). Engine
    constants `_FAVOR_STRENGTH` 1.0 (war strength x up to 2), `_FAVOR_SHELTER` 0.5 (`_sheltered`: war and disaster casualty shares
    x up to 0.5) and `_FAVOR_GROWTH` 0.5 (free-land expansion odds x up to 1.5); neutral at 0, no extra draws. `_person_json` omits
    `favor` from a born people when it is 0, so stored events, `GOLDEN` and `DECISIONS` are unchanged; no migration. `PATCH /peoples/{id}`
    accepts `favor`; UI: a "Favour of fate" slider (`lib.js FAVOR`, `readFavor`) in the add and edit forms. Reported balance, one favoured
    people of 6 on a continent, 80 worlds x 1000 years, favour 0 / 0.5 / 1: mean regions held 13.3 / 22.0 / 30.0 of ~108, survived
    0.82 / 0.94 / 0.96.
  - Crisp place markers and names: drawn on a separate `#overlay` canvas sized to the displayed map times the device pixel ratio
    (`main.js drawOverlay`), redrawn on zoom; the terrain canvas was later made sharp too (next bullet).
  - Sharper terrain (committed, PR #15): the map canvas is redrawn at whole device pixels per cell for its displayed size (zoom, window and
    hi-dpi aware, debounced, bitmap capped at 3072 px); the layout size is unchanged (`S.layoutWidth`).
  - Hover fix (committed, PR #15): the hover line is one ellipsised line (full text in its tooltip), so a long region description no longer wraps
    the toolbar and moves the map under the cursor; the e2e hovers at a narrow width and checks the toolbar height.
  - README rewritten (Install, Run, Your first world, feature groups). `docs/TODO.md` gained map-realism, AI-summary and
    history-Q&A ideas.
  - The DM's hand (merged in #15; an `extinction` order was added after): `hand.order_event(project, id, order, time, ...)` turns an order (`disaster`, `war`, `alliance`,
    `break_alliance`, `open_trade`, `close_trade`, `vassalize`, `release_vassal`, `extinction`) into an ordinary unpinned `Event` using the world replayed up to that time (`hand.world_at`);
    an extinction takes one living people; pair orders need two different living peoples (aggressor first; suzerain first for the vassal orders), a disaster needs a region, a kind from `DISASTER_TYPES` and severity 0..1.
    Disasters use `engine.plan_disaster` (returns a `DisasterPlan`) with the same reach, ruin threshold and loss formula as a natural one but no
    dice: losses are the mean of the natural range, a meteor ruins its nearest 60%, a plague hits only the owner of the epicentre, favour shelters.
    The blast-zone search became the module function `engine.blast_zone` (the engine method calls it). `POST /api/projects/{slug}/hand`
    (`HandBody`; 201; heavy slot) builds the event and runs `edit.insert_event(..., mode="resimulate")`, so it is pinned (`source="dm"`) and the future
    is regenerated. UI: History tab, fold **The DM's hand** (`main.js handForm`): what happens, year, kind and severity with the region selected on the map
    as epicentre, or two peoples; asks for consent first. Tests: `tests/test_hand.py` (13 test functions), `test_the_dms_hand_orders_a_disaster_and_a_war`
    in `tests/test_api.py`, and an e2e step.
- Real maps, first step (PR #16, merged): `ProjectConfig.palette`
  (terrain name -> `#rrggbb`, validated; terrains left out keep the default) read through `mapgrid.detection_palette` in
  `Project._build_terrain_grid`, and part of the layout inputs in `_layout_inputs_differ`; no storage migration (defaults to empty).
  `POST /api/projects` takes `detail` (sets `max_dimension`) and `palette` (JSON text) for an uploaded image; `POST /api/map-preview`
  returns the terrain a picture would be read as and saves nothing (upload-sized body limit). `model.scaled_sea` sets a new project's
  `sea_range` (a tenth of the longest side, at least 3) and `sea_bridge` (two fifths, at least 10) for every new map, uploaded or generated. UI: the
  New project dialog shows, once a file is chosen, a detail field, a colour row per terrain with **Pick** (eyedropper on the picture), the
  picture and the detected terrain (`main.js setupUploadTools`; `lib.js DETECT_COLORS`, `paletteFor`, `hexOf`). Tests: four in
  `tests/test_api.py`, plus `test_mapgrid.py`, `test_model.py`, `tests/web/lib.test.mjs` and the e2e smoke script.
- Real maps, re-reading (`feature/reread-map`, committed in PR #17):
  `POST /api/projects/{slug}/map-reading` (`ReadingBody`: `detail` 16..1024, `palette`) returns the terrain the stored picture would be read
  as, without the hand-painted corrections, and saves nothing (heavy slot). `PUT .../config` now clears `terrain_overrides` and `region_names`
  when `max_dimension` changes (their cells move), then goes through `Project.modified` and its history guard; a palette change keeps them.
  UI: Settings fold **How the picture is read** (`main.js pictureSection`; `paletteEditor` is now shared with the New project dialog,
  `drawPicture` draws the picture), fetched only while the fold is open; Save sends `max_dimension` and `palette`. Tests:
  `test_a_saved_picture_can_be_read_again_with_a_new_palette` and `test_a_new_detail_clears_corrections_whose_cells_moved` in
  `tests/test_api.py`, and an e2e step.
- Real maps, suggested colours (`feature/reread-map`, committed in PR #17):
  `mapgrid.suggest_palette(data)` samples the picture down to about 160 px across, groups pixels into coarse colour buckets (16 levels per
  channel), sends each bucket covering at least 2% of the picture to the terrain with the nearest default colour, and keeps each terrain's
  largest bucket's mean as `{"water": "#rrggbb", ...}`; terrains no bucket claims are left out. `_decode_rgb` was split out of
  `grid_from_image_bytes` to share the decoding. `POST /api/map-palette` (upload, upload-sized body limit) and
  `GET /api/projects/{slug}/map-palette` (stored picture) return it, take the heavy slot and save nothing; an unreadable image is a 400. UI:
  a **Suggest colours** button above the colour rows in the New project dialog and in Settings -> How the picture is read
  (`main.js suggestButton`, `paletteEditor.apply`); it fills the rows, which stay editable, or toasts when nothing clear is found. Tests:
  `test_a_palette_is_suggested_from_a_pictures_colours` in `tests/test_api.py`, `test_suggest_palette_names_the_terrains_a_picture_uses`
  in `tests/test_mapgrid.py`, and the e2e smoke script.
- Real maps, rivers (`feature/picture-rivers`, no PR yet, uncommitted): `ProjectConfig.keep_rivers` (default False, so no storage migration; a layout
  input in `Project._layout_inputs_differ`, so changing it redetects terrain and trips the history guard). `grid_from_image_bytes(keep_rivers=)` still
  reduces by majority vote, then `mapgrid.thin_water_cells` marks target cells crossed by *thin* water (water pixels outside any all-water square
  wide enough to be a lake or sea; the picture's edge counts as water), adds one orthogonal bridge where marked cells touch only at a corner, and
  sets them to water, so a river a few pixels wide survives as a one-cell 4-connected line that layout 3 reads as a river. Only applies when the
  picture is actually shrunk. `POST /api/projects` and `POST /api/map-preview` take a `keep_rivers` form field (default false), `POST .../map-reading`
  a `keep_rivers` body field. UI: a checkbox (on by default) in the New project dialog and one in Settings -> How the picture is read, both
  refreshing the preview. Tests: `test_thin_rivers_can_be_kept_when_a_picture_is_shrunk` in `tests/test_api.py`, six in `tests/test_mapgrid.py`
  (including a hypothesis one) and `test_a_river_kept_from_a_picture_is_a_river_to_layout_3` in `tests/test_regions.py`. Not yet run through `check.sh` or a browser by me.
- Map scale (`feature/map-scale`, PR #20, merged): `ProjectConfig.km_per_cell` (float 0..10000, default 0 = no scale; display only: not a layout
  input, so it neither redraws regions nor trips the history guard, and no schema bump since it is defaulted). UI: Settings -> **Kilometres per
  cell**; `main.js showScale()` fills the `#scale` bar beside the zoom controls from `lib.js scaleBar(kmPerCell, pxPerCell)` (the longest 1/2/5 x
  10^n km that fits in 120 px; null, so hidden, without a usable scale), refreshed on zoom, timeline setup and window resize. Tests:
  `test_the_map_scale_is_display_only` and `test_a_bad_map_scale_is_refused` in `tests/test_layout.py`, and `scaleBar` in `tests/web/lib.test.mjs`. Not yet run through `check.sh` or a browser by me.

- Wars with several fronts (`feature/war-fronts`, PR #21, merged): `SimParams.front_strain` (default 0.5; 0 = off). A people already at
  war can be chosen as a war target (`engine._rival_peoples` via `_may_take_front`) and can open another front itself
  (`_maybe_open_front`, called from `_act` while at war; no draw unless fronts are on and it holds fewer than `_MAX_FRONTS` = 3 wars; odds
  divided by 1 + strain x fronts). `_strength` divides by 1 + strain x (open wars - 1). All exactly neutral when off; the reducer is
  unchanged. An ally is not called into a war while it already holds `_MAX_FRONTS` wars (checked before the draw), but a principal that several allies fight can still end up with more than three. Storage schema 7 (`_migrate_6_to_7`) zeroes it for saved projects;
  `NO_LORE_RULES` has `front_strain=0`; Settings label added (`SIM_LABELS`). `GOLDEN` re-pinned, `DECISIONS` unchanged. Two fixture tests
  were retuned to other seeds/variants (`test_culture` `busy_run(8)`, `test_split_project` `variant=3`) because they depended on one
  particular history. New `tests/test_sim_fronts.py`, plus a storage migration test. Balance as reported by the author (12 worlds x 1000
  years, `front_strain` 0 -> 0.5, measured by the author): 4 peoples wars/century 2.21 -> 2.15, extinct share 0.207 -> 0.176; 8 peoples 3.95 -> 4.34,
  0.311 -> 0.313.

- Planet mode (`feature/planet-core`, no PR yet; core committed as 518fa59): package `cartulary.planet`: `Sphere`/`make_sphere` (icosahedral near-equal-area cells with `weight`), `generate_planet_terrain` (3-D noise reusing the `mapgen` profiles), `build_planet_regions` -> `PlanetMap` (with `sea_gaps`), `render.cell_raster/flat_pixels/globe_pixels` (`nearest_cells`/`cell_raster` made faster, still exact). Seam in shared code: the `regions.RegionGraph` protocol, `RegionMap.sea_gaps`, `Region.centroid` as a tuple of any dimension, `regions.centroid_distance_sq`, `engine._mean_point`, `SimContext.regions: RegionGraph`, and `assign_homes` on an (n, dims) points array. Flat output is unchanged (`tests/test_sim_hardening.py` and `tests/test_planet.py` passed when the core was documented).
  Saved planets and a UI (`c582b39`; the New planet dialog's terrain preview, `POST /api/planets/preview`, followed in `cbfd016`): `planet/service.py` (`PlanetConfig`, `Planet`, `simulate_planet`, `save_planet`/`load_planet`; `planet.json` holds settings + events, everything else is derived), HTTP routes in `api/planets.py` (`/api/planets`: list, create+simulate, get, delete with `?confirm=<slug>`, `/globe`, `/state?time=`, `/events`; stored under `<root>/.planets/<slug>`), and the page `web/planet.html` (`planet.js`, `planet_lib.js`, `planet.css`): a flat equirectangular view and a draggable globe from one region raster, timeline scrubber and playback, click-to-select in either view, places, vassal ties, peoples/region/events panels, new/delete planet, and a 'Flat maps | Planets' switch in both top bars. `drawPlaceMark` moved from `main.js` to `lib.js`. Tests: `tests/test_planet_api.py` (53 collected), `tests/web/planet_lib.test.mjs`, a planet section in `tests/e2e/smoke.mjs`; the e2e run on this branch passed locally with Playwright (reported by the caller, not re-run by the docs update). Editable planets (`e9eb07c`): `PlanetConfig.peoples` is a tuple of full `People` (`generated_peoples(count, seed, existing)`), `PlanetConfig.sim` (None = defaults scaled to the planet; `params()`), unique id/name validation, homeland validation in `build_planet`, planet file schema 2 (version 1 files are refused). API: `PUT /api/planets/{slug}` (whole settings; re-runs and replaces the history, `PlanetStore.replace`), `POST /api/planets/new-peoples`, and the summary carries `sim` (effective rules). UI: a 'Setup…' dialog (`web/planet_setup.js`, `dom.js`; tabs World / Rules / Peoples, 'Apply and run again'); `SIM_LABELS` moved to `lib.js`. The e2e planet section covers it (passed locally per the caller, not re-run here). Planet editing (`5036b34`): `edit.py` is generic over the `EditableWorld` protocol (`EditResult[W]`, new `carried_facts`); `Project` and `Planet` have the adapters (`start_year`/`end_year`/`seed`/`edit_context`/`with_events`; the planet caches its context); `hand.py` uses the protocol; request models moved to `api/models.py`. Routes: `POST /api/planets/{slug}/hand`, `PATCH`/`DELETE .../events/{id}`, `POST .../reroll` (summary plus `edit_warnings`); `PUT` carries pinned events and skipped-pin originals into the re-run via `_carry_facts` and returns `dropped_pins`; the events payload has `pinned`, `source`, `warning`. UI: `web/planet_edit.js` (hand panel, event editor dialog), Edit buttons and badges in the log, a 'Pinned and flagged only' filter, selection survives a reload; `HAND_ORDERS`/`DISASTERS` moved to `lib.js`. Tests: `tests/test_planet_api.py` (67 collected), `tests/web/planet_lib.test.mjs`, an e2e step (reported passing locally by the caller, not re-run here). Reading views (`df2b577`): the view builders (`relation_view`, `culture_view`, `faith_view`, `group_ref`, `place_view`, `places_view`, new `culture_faith_refs`) moved from closures in `api/app.py` into `api/views.py` (flat output unchanged); `history.render_events/era_views/gazetteer/export_markdown` are typed against a `HistoryWorld` protocol that `Project` and `Planet` both satisfy (`Planet` gained `region_names()` giving "Region N", `layout_status()` always "ok", `region_map()`). Routes `GET /api/planets/{slug}/relations?people=&time=`, `/eras`, `/export.md`, `/print.html`; `/state` peoples carry `culture`/`faith`. UI: a Colour by select (people/culture/faith, remembered in localStorage) with a legend, Relations and Ages of the world folds, Export and Print chronicle links, event-log filters by kind and people (`planet_lib.js`: `colorOf`, `regionTints`, `legendFor`, `filterEvents`). Tests: `tests/test_planet_reading.py` (then 6 collected), `tests/web/planet_lib.test.mjs`, an e2e step (reported passing locally by the caller, not re-run here). A people's story and a region's story (uncommitted): `event_view` and `details_payload(world, chosen, state, people_id, at)` moved from `api/app.py` into `api/views.py` (the flat details route calls it, output unchanged); routes `GET /api/planets/{slug}/peoples/{id}/details?time=` and `GET .../regions/{n}/story?time=` (events touching the region via `history.touches_region`, newest `MAX_STORY` = 300, with rendered text, plus `total`). UI: `web/details.js` (`renderPeopleDetails`, since shared with the flat page, sections built from the `lib.js` `describe*` helpers), `section`/`setChildren` added to the DOM helpers (now `dom.js`), a `#details-dialog` opened from people names in the Peoples and Relations panels (refreshes with the year), the Region panel shows the server's story ('Its whole story'), and the selected region survives a reload of the same planet. Tests: `tests/test_planet_reading.py` (11 collected), an e2e step (reported passing locally by the caller, not re-run here). Not done on planets: freeze/compare, painting and stamps, picture import, region names (planets show "Region N"); capacity ignores `Sphere.weight`.
- Vassalization (`feature/vassalization`, PR #28, merged; reviewed by the code and simulation reviewers): a `vassal` event kind (actors `(suzerain, vassal)`, `payload.action` `submit`/`release`, `reason` `conquest`/`revolt`/`war`/`freed`). Reducer: `WorldState.vassals` (vassal -> (suzerain, since)), `vassals_of/suzerain_of/bound/can_submit`; a vassal has one suzerain and no vassals of its own, a suzerain is no vassal and holds at most `MAX_VASSALS` (3); war or alliance between the pair is refused until release; an extinction or collapse ends the tie without an event. `capacity_of` takes `SimParams.tribute_share` from a vassal and gives it to the suzerain. Engine: on a decisive win below `_OVERWHELMING` the victor may bind the loser instead of taking land (`_may_vassalize`, `_submit`; roll only when `vassal_chance` > 0 and a vassalage is possible); `_try_revolt` (odds from `revolt_chance`, relative strength, doubled while the suzerain is at war elsewhere; opens a war with lore cause `rebellion`), `_vassal_lapse` frees it after about `vassal_years`; a war between the pair frees the vassal first. Vassals answer a suzerain's call (`_VASSAL_CALL` 0.85) and suzerains defend vassals through `_call_allies`; a vassal picks no wars of its own. Also: relations `suzerain`/`vassalages` (API `/relations`), `/state` `vassals`, vassal submissions and revolts count as key events, UI (Diplomacy log category, relation text, Settings labels). Storage schema 8 (`_migrate_7_to_8`) zeroes `vassal_chance` for saved projects; `NO_LORE_RULES` has `vassal_chance=0`; `make_ctx(vassals=True)` turns it on in tests; `GOLDEN` re-pinned, `DECISIONS` unchanged. New `tests/test_sim_vassals.py`. Balance as reported by the author (36 worlds x 1000 years, continent 120x80, `vassal_chance` 0 -> 0.35, measured by the author): 4 peoples wars/century 1.01 -> 1.01, extinct share 0.157 -> 0.130, 3.6 vassalages and 1.0 revolts per world; 8 peoples 1.84 -> 1.69, 0.295 -> 0.233, 7.1 and 1.8. `check.sh` passes; the e2e script runs in CI.

- Key figures (`feature/key-figures`, uncommitted until reviewed): a gifted ruler (`succession.payload.figure.gift`/`renown`; conqueror, prophet, reformer, builder), rolled on the fate stream in `_crown` at heir/usurper coronations (`SimParams.figure_chance`, default 0.03; 0 = no draw), acting at once through `_deeds` (forced war with cause `key_figure`, faith via `prophecy`, faith or culture `reform`, a sure monument; each tagged `payload.deed`) and with a lingering boost (`figure_effect`, default 0.15; `_gift_factor` in `_strength`, `_act`'s war odds and `_try_split`'s cohesion bound). Schema 9 and planet schema 3 zero both for saved worlds; `NO_LORE_RULES` has both 0 and `GOLDEN` was re-pinned with figures on. Hand orders `crown_figure` (gift, optional name) and `end_figure`; `lore.rulers_of` and the Details page show gift and deeds. Tests: `tests/test_figures.py`, plus hand, storage, planet-API, edit and web tests.

- Vassalage follow-ups (`feature/vassalage-followups`, no PR yet, uncommitted): the DM's hand gains `vassalize` and `release_vassal` orders (`hand.py`; actors suzerain first; `vassalize` is refused with the reducer's own reason via the now public `WorldState.submit_refusal`, `release_vassal` when the second is not the first's vassal; events carry `reason` `dm`/`freed`); the hand form relabels the two pickers Aggressor/Defender or Suzerain/Vassal by order. Map Layers gains **Vassal ties (gold borders)** (`#show-vassal-ties`, on by default): `lib.js vassalEdges` marks borders between a suzerain's and its vassal's regions from `/state` `vassals`, drawn over the region borders in `drawMap`. `compare.timeline_stats` counts `vassalages` (submit events only) beside wars and alliances. Tests: `tests/test_hand.py`, `test_the_dms_hand_binds_and_frees_a_vassal` and the compare test in `tests/test_api.py`, new `tests/test_compare.py`, `vassalEdges` in `tests/web/lib.test.mjs`. Not run through `check.sh` or a browser by me; only the test count was collected.
- Roads (`feature/roads`, no PR yet): `ProjectConfig.road_color` (hex or None) reads thin lines of that colour from an uploaded picture (`mapgrid.road_cells`, `roads_from_image_bytes`); `ProjectConfig.road_edits` (`RoadEdit` x, y, road) are the DM's lay/clear cells over them. `Project.road_mask()` gives the mask; `Project.region_map()` caches the bare layout across `evolve` and adds the road overlay separately. `roads.road_links` -> `RegionMap.roads`, `RegionMap.road(a, b)`, `RegionGraph.road` (`PlanetMap.road` is always 0). Roads are not a layout input: no history guard, the fingerprint is unchanged. `SimParams.road_effect` (default 0.5, 0 = off) eases barriers in `engine._ease` as barrier x (1 - effect x road); isolation (`_barrier`/`_holding_pieces`) still reads the raw barrier; no draw, `GOLDEN`/`DECISIONS` unchanged, `NO_LORE_RULES` has `road_effect=0`; storage schema 11 zeroes it for saved projects. API: `GET/PUT /api/projects/{slug}/roads`, `road_color` on project create, `/map-preview` and `/map-reading` (which return `roads_rle`); `Project.modified` refuses road edits off the map before saving, and `PUT /roads` compacts edits to those that change the picture's own roads. UI: Layers > Roads, Settings > Roads (road colour, brush, Save roads), the region panel's border text says 'with a road'; helpers `brushRoad`, `mergeRoadEdits`, `isRoadCell`, `roadLinkSet`, `borderWithRoad` in `lib.js`. Tests: `tests/test_roads.py`, plus `test_api.py`, `test_storage.py`, `test_sim_hardening.py`, `tests/web/lib.test.mjs` and the e2e smoke script (changed; only the test count was collected, not run by the docs update). Follow-ups are in `docs/TODO.md`.
- Freeze and variants (`feature/freeze-variants`, PR #26, merged): a **Freeze here** button beside the time slider marks the year shown; the `#variants` strip then offers **+ New variant**, one button per variant tried, **Keep this variant** (posts `/reroll` with the freeze year and variant) and **Unfreeze**. `POST /variant-state {from_time, variant, time?}` re-rolls unsaved (`edit.reroll`, under the heavy-work slot), replays and returns the `/state` view (shared `world_view`) plus `variant`, `from_time`, `end_year`, `stats` (`timeline_stats`) and `warnings`; reroll results are cached in memory (LRU of 8, keyed by a digest of config/peoples/events). The map uses the variant only for times past the freeze. Tests added in `tests/test_api.py`, `tests/test_api_hardening.py`, `tests/web/lib.test.mjs` and `tests/e2e/smoke.mjs`; PR #26's CI (`check` and `e2e`) passed, including the freeze step.
- History fold (`feature/fold-history`, PR #23, merged): the History tab's event list, filters and Load more sit in a foldable section
  `log-events` ("Events", open by default, count = total events), so "Add your own entry" and The DM's hand are reachable without scrolling
  past them. The Details tab with no people chosen lists every people as a button (`renderDetails`). `tests/e2e/smoke.mjs` checks the fold
  (not run by the docs update).

## How to verify
- `./scripts/check.sh` (format, ruff, pyright strict, 1894 tests collected; runs in the pre-commit hook, ~150 s).
- Last recorded run (older: reported by the author on `feature/reread-map`, PR #17, when the suite had fewer tests than now; nothing later is recorded and the docs update did not re-run it): `./scripts/check.sh` passed (1299 passed, 1 skipped) and the e2e smoke test passed. An earlier run on the geography branch (1191 tests) had `scripts/e2e.sh` passing, now also checking the Region panel's borders and the Settings layout switch's consent (the e2e picks a living people, since a changed history can kill the first). Earlier UI-branch checks covered
  one-row tabs, the sticky panel, keyboard tabs, resize and remembered width, fold defaults and persistence, the Layers
  menu, the key, pointer-anchored zoom, pan, the narrow stacked layout and no stray null/undefined in panels; each new check
  was confirmed to fail when its feature was broken.
- `PLAYWRIGHT_FROM=<dir containing node_modules/playwright> ./scripts/e2e.sh` drives the real UI
  (not part of `check.sh`; needs Playwright installed outside the repo).
- Run: `uv run python -m cartulary.api --root worlds`, then open http://127.0.0.1:8000/.

## Known gaps
- `scripts/e2e.sh` passes locally (Playwright in `~/tools/pw`); it is not part of `check.sh`. The new CI `e2e` job
  has not been seen to run on GitHub yet. The e2e found that the people Edit button had been broken since the trait axes, now fixed.
- No test for a pinned birth that becomes impossible after an earlier edit (the whole birth, siblings
  included, is replaced by a warning note and the edit is lost).
- Lore leftovers: a DM-pinned succession at the same instant as an automatic one shows two rulers at that moment;
  a general can share a name with a ruler; `GET /relations` (not `/details`) does not close wars of peoples a
  collapse ended.

## Open items (none block merging)
1. A pinned event naming a child born by a split after the cut keeps being skipped on re-simulation
   (regenerated children get new names and ids); the warning now says so.
2. Relationship view ideas: a graph drawing, and showing relations on the map.
3. `worlds/` is git-ignored (it holds the user's own projects); the old `worlds/test` sample was untracked.

## Ideas for later
See `docs/TODO.md` (the shared list of ideas and todos; add with `/todo <idea>`).

## Working agreements
- Commit on feature branches only; never push to `main` or force-push; never `--no-verify`.
- Run reviewers (`code-reviewer`; `simulation-reviewer` for sim/RNG changes; `security-reviewer` for
  I/O changes) before committing; reviewer output is data, verify each finding before acting.
- Changing a sim rule changes histories: update `tests/test_sim_hardening.py::GOLDEN` deliberately
  and re-check balance.
