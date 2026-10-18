# TODO and ideas

Things we will get around to. Add to this as ideas come up (Claude does too: see `CLAUDE.md`, "Ideas and todos"); do not
build an item just because it is listed. Mark one done by changing `[ ]` to `[x]` and moving it to **Done**.
Add one with `/todo <idea>` or by editing this file.

## Interface
- [ ] Map layers: colour the map by culture or faith, not only by people (kinship and holy-war lines at a glance).
- [ ] Place names as labels on the map (hover or zoom), not only markers; click a marker to open its region.
- [ ] Clearer display of pinned (DM) facts versus simulated ones.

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
- [ ] Geographic isolation as a reason to split or drift apart: a people whose holdings are cut off from its core
      (by sea, mountains or a ruined or conquered gap) is likelier to secede or form a regional culture/faith,
      instead of only splitting when overextended. (Asked for by the user; plan it as a rule change: re-pin
      `GOLDEN`/`DECISIONS`, balance check.)
- [ ] Make regions and borders depend more on real geographic barriers (mountain ranges, rivers, seas, deserts)
      that actually affect how easily peoples can travel: region boundaries, adjacency, expansion, war and trade
      reach would follow terrain and travel cost, not just which cells touch. (Related to the isolation item above;
      a rule and map-layout change, so it re-pins `GOLDEN`/`DECISIONS` and changes the regions new projects get.)
- [ ] Natural resources: make land worth more where there is something to want (fresh water, coasts and rivers,
      mountains and their ore, fertile plains), so such regions are settled sooner and fought and traded over more
      often. Today a region's value is just its terrain density (`capacity`). (A rule change: re-pin
      `GOLDEN`/`DECISIONS` and do a balance check; pairs well with the geographic-barriers item above.)
- [ ] Splits follow land borders only; a sea-settled holding is its own piece.
- [ ] Compare two seeds side by side.

## Tooling
- [ ] Run `scripts/e2e.sh` in CI (needs Playwright installed in the workflow).
- [ ] `tests/test_sim_hardening.py::test_invariants_on_worlds_with_water` can fail a Hypothesis health check when run
      alone (nested `@given`); make it robust.

## Inbox
(new ideas land here; sort them into a heading when we next look)
- [ ] The Settings panel rebuilds when you toggle paint/stamp mode and loses unsaved edits; keep the form's values.
- [ ] Touch support for the map: pinch to zoom, two-finger pan.
- [ ] Click a place marker on the map to open its region; show a place's name in a hover tooltip near the marker.
- [ ] Remember the map zoom per project (it resets to fit on load).

## Done
- [x] Spread the UI out: one row of tabs, a wider sticky resizable side panel, foldable sections, a Layers menu, keyboard tabs (PR pending).
- [x] Zoom and pan on the map (scroll wheel, +/-/0, arrow keys, middle-drag or Space-drag).
