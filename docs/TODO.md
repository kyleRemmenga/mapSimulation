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
- [ ] Eras and legends: named ages after great events (a meteor, a collapse), epithets for peoples, myths grown from
      real events.
- [ ] Named treaties and peace settlements; wars with several fronts.
- [ ] Let the DM rename or rewrite a war, faith, culture or place without editing raw events.
- [ ] Capital moves; a people's seat relocating after a defeat.
- [ ] Optional rules that read lore: places boosting capacity (ports, capitals), faiths driving more wars. Each is a
      deliberate rule change (re-pin `GOLDEN`, balance check).

## Export and sharing
- [ ] Markdown export: per-people sections for Rulers, Wars, Culture, Faith and Places (today only the event text
      carries them).
- [ ] A printable chronicle by era, and a per-region gazetteer.

## Simulation and tuning
- [ ] Balance pass on real maps (wars per century, extinction rate) after trying a few of the DM's own.
- [ ] Compare two seeds side by side.

## Tooling
- [ ] Run `scripts/e2e.sh` in CI (needs Playwright installed in the workflow).
- [ ] `tests/test_sim_hardening.py::test_invariants_on_worlds_with_water` can fail a Hypothesis health check when run
      alone (nested `@given`); make it robust.

## Inbox
- [ ] Sea gaps: let the width of a sea crossing affect sea settlement and sea wars the way land barriers do.
- [ ] Isolation could also drift a cut-off province's culture without a full secession (a regional culture inside one realm).
- [ ] Review follow-ups: `_border_ease` treats "no land border" as 1.0 for alliance/trade, so a walled-off neighbour is
      weighed below a distant stranger; an isolation "core" is the largest piece, not the capital's; `_river_crossings`
      also joins bays and lake slivers; extract a shared `_can_split()` from `_try_split`/`_try_isolation`.
(new ideas land here; sort them into a heading when we next look)
- [ ] The Settings panel rebuilds when you toggle paint/stamp mode and loses unsaved edits; keep the form's values.
- [ ] Touch support for the map: pinch to zoom, two-finger pan.
- [ ] Click a place marker on the map to open its region; show a place's name in a hover tooltip near the marker.
- [ ] Remember the map zoom per project (it resets to fit on load).

## Done
- [x] Spread the UI out: one row of tabs, a wider sticky resizable side panel, foldable sections, a Layers menu, keyboard tabs.
- [x] Zoom and pan on the map (scroll wheel, +/-/0, arrow keys, middle-drag or Space-drag).
- [x] Land value: coasts, ore and good soil make land worth more to settle and fight over (`land_value`, geography phase 2).
- [x] Geographic barriers: regions drawn along ridges and rivers (new projects), border strength, and a travel-cost rule (`barrier_effect`; geography phases 1 and 3).
- [x] Geographic isolation: a province cut off from its realm's core may secede peacefully (`isolation_effect`; geography phase 4). A sea-settled holding is now its own piece.
