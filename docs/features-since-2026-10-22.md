# Features added since 2026-10-22

Merged PRs from #26 onward (dates are the merge date, UTC; roads merged 12-03), then what is still open. Fixes and docs-only PRs are listed at the end.

## Simulation

- **Vassalage** (#28, 10-23). After a decisive win short of a rout, the victor may bind the loser as a vassal instead of taking land. A vassal pays a share of its capacity as tribute, answers its suzerain's calls to war, picks no wars of its own, and may revolt or be released after about 120 years. `SimParams.vassal_chance` (0 = off).
- **Vassalage follow-ups** (#29, 10-24). The DM's hand can order a vassalage (`vassalize`) or end one (`release_vassal`). The map draws gold borders between a suzerain and its vassal, and the timeline comparison counts vassalages.
- **Key figures** (#43, 10-24). A new ruler may be gifted: a conqueror, prophet, reformer or builder. They act at once (a forced war, a new faith or schism, a reform, a monument) and give a small lingering boost. The DM's hand can crown or end one. The Details page shows their gift and deeds.
- **Terrain scars** (#45, 10-24). A meteor may leave crater lakes (unsettleable, recovering after a set number of years) and rich ore (more capacity and value) in the regions it hits, as a time-stamped overlay. Terrain and regions never change. The map draws lakes and ore with a key.
- **Dead zones** (#46, 10-25 UTC). The DM paints an area where living is hard or impossible, from a chosen year, to split a people or a realm in two. The history re-simulates from there. A brush on the flat map, region picking on the planet, with a live preview of the covered regions.
- **Isolation can drift a province's culture** (#39, 10-24). A cut-off province that does not secede may drift into a culture of its own inside the realm. This is lore only; no decision changes.
- **Places named for key figures** (#48, 11-28). A gifted ruler's new settlements, replacement capital and holy sites are named for them half the time ("Doricford", "Doric's Minster").

## Planet mode

- **Planet mode** (#32, 10-24). A separate world type: a sphere of near-equal cells with generated terrain, regions, setup and editing, with the same simulation running on it. Includes the DM's hand, pinned events, re-rolls, and reading views (colour by people, culture or faith, relations, ages of the world, Markdown export and a print page).
- **People's and region stories** on planets, shown from any people's name or a region.
- **Region names and labels** (#34). Generated per region, renamable, anchored to a lat/lon so a name follows its place when the region size changes. A Names toggle writes them on both views.
- **Freeze a year, preview variants and compare timelines** (#35), the same design as the flat map.

## Maps

- **Roads** (#50, 12-03). Roads read from an uploaded picture or drawn by the DM on flat maps, easing the border barrier they cross. Planets have none yet.
- **Ten more map templates** (#37, 10-24): pangaea, steppe, highlands, desert world, dry world, ice world, rift, cratered, jungle and marsh. Older templates produce byte-identical maps.
- **Rivers in uploaded pictures** (#30, 10-24). A thin water line a few pixels wide is no longer lost when the picture is shrunk (`keep_rivers`).

## Interface

- **Freeze a year and preview other futures on the map** (#26, 10-22). A variants strip, "Keep this variant", and a frozen-year marker on the slider.
- **Visual styles** (#38, 10-24). A medieval look for the flat page (parchment, manuscript type, inked borders) and a sci-fi look for the planet page (dark console, glowing globe, monospace readouts).
- **Shared page code** (#33, 10-24). The flat and planet pages now share their DOM helpers and the people-details builder.

## Under the hood

- **Rename to Cartulary** (#31, 10-24). The Python package is now `cartulary`. Saved projects are unaffected.
- **Browsers revalidate the UI files on every load** (#42, 10-24).


## Still open

- **Regional culture inheritance** (#47) and **regional culture follows a seceding province** (#49): a province that secedes after drifting takes its regional culture. #49's last CI run had a failing job.

## Other merged changes (docs, tests, tooling)

- #27: STATUS update. #36: e2e waits for the region panel after a map click. #40, #41: TODO tidy. #44: a note that CI was off until the Actions minutes reset (since removed).
