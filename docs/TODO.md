# TODO and ideas

Things we will get around to. Add to this as ideas come up (Claude does too: see `CLAUDE.md`, "Ideas and todos"); do not
build an item just because it is listed. Mark one done by changing `[ ]` to `[x]` and moving it to **Done**.
Add one with `/todo <idea>` or by editing this file.

## Interface
- [ ] Spread the UI out: the side-panel tabs (Peoples, History, Details, Relations, Region, Settings) wrap onto two
      rows and the panels feel crowded.
- [ ] Map layers: colour the map by culture or faith, not only by people (kinship and holy-war lines at a glance).
- [ ] Place names as labels on the map (hover or zoom), not only markers; click a marker to open its region.
- [ ] Zoom and pan on the map.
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
- [ ] Splits follow land borders only; a sea-settled holding is its own piece.
- [ ] Compare two seeds side by side.

## Tooling
- [ ] Run `scripts/e2e.sh` in CI (needs Playwright installed in the workflow).
- [ ] `tests/test_sim_hardening.py::test_invariants_on_worlds_with_water` can fail a Hypothesis health check when run
      alone (nested `@given`); make it robust.

## Inbox
(new ideas land here; sort them into a heading when we next look)

## Done
