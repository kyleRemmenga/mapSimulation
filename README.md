# mapSimulation

Upload (or generate) a map, add peoples, and simulate history on it: expansion, wars, alliances, trade,
disasters and cataclysms, all logged per people. Every part of the history is editable.

## Run

```
uv sync
uv run python -m mapsimulation.api --root worlds      # API at http://127.0.0.1:8000/api (docs at /api/docs)
```

Projects are stored as plain folders under `worlds/` (`project.json` plus the map image).

Open http://127.0.0.1:8000/ for the browser UI: upload a map, add peoples (or random ones),
press **Simulate history**, drag the timeline, click regions to rename them, and edit any event
from the **History** tab. Click a region to see everything that happened there (and how hard each border is to cross: open, rough going, over a river, over hills, across mountains), or press
**History** on a people to see theirs; narrow either by Expansion, Military, Diplomacy, Upheaval, Culture, Faith, Places, Disasters
or Notes. Click a people's name for its **Details** page (key events, its line of rulers, every war it fought with its name, cause, commander and result, its culture and cultural history, its faith and religious history, the places it holds and has lost, and who it is at war, allied or trading with), or open the **Relations** tab for every pair's standing and history, both following the timeline. Wars end under named treaties, and the History tab lists the named ages of the world with their legends (also in the export). On a people's Details page, **Rename...** gives a war, faith, culture or place a new name everywhere it appears. Overextended peoples fracture: provinces secede, rebels start civil wars and great
realms shatter into successor peoples (listed under "Born in the history", where you can edit their name, colour and traits), so long runs
keep several peoples instead of one empire. Peoples of one culture (or related ones) ally and trade more readily and fight each other less; the strength is the **Kinship between cultures** setting (0 turns it off). Most peoples found a faith that spreads through trade, alliance and conquest and can split into heresies; a shared faith draws peoples together, rival faiths and heresies push them toward holy wars (**Effect of shared or rival faiths**, 0 turns it off; holy-war labels still appear). Capitals, cities, ports, fortresses, holy sites, monuments and battlefields appear as named markers on the map (toggle with **Places** in the map's **Layers** menu; a foldable key under the map explains the shapes); a standing place makes its region support more people (**Extra people a capital, port or city supports**, 0 turns it off), a people that loses its capital raises a new one, and ruins stay on the map. Each people has eight personality sliders, from
belligerence and martial skill to cohesion (how large a realm it can hold together). No map handy? Choose **Generate one** when creating a project (continent, islands,
mountainous or river valley; preview and re-roll before you commit), then use **Settings → Add
features** to stamp mountain ranges, lakes, rivers, forests, deserts or islands wherever you
want them. Features are previewed, can be undone, and are saved as ordinary terrain corrections.
New projects draw their regions so borders follow ridges and rivers; **Settings → Region layout** switches between that and the classic even blobs (changing it redraws the regions and discards history). Projects made earlier keep the classic layout. Border strength matters: a border across mountains, hills or a river is harder to cross, so peoples settle past it, fight over it, ally and trade across it less often (the `barrier_effect` setting, 0 turns it off; sea crossings are unaffected by it for settlement and war; for alliances and trade they count as a moderate barrier). Regions are not all worth the same: coasts (fresh water), mountains (ore) and plains (grain) make a region worth more, which draws settlers and wars and gets richer border land seized first (**Worth of coasts, ore and good soil**, 0 turns it off); the Region panel shows a region's worth. A province cut off from the rest of a realm by mountains, a river or the sea may secede peacefully (**Chance a cut-off province secedes**, 0 turns it off). Wider water is crossed less often: sea settlement and naval wars fade with the width of the strait (**sea_gap_effect**, 0 turns it off; projects saved earlier keep it off). A people's Details page also shows an epithet it has earned ("Known as ...") and **Tales** of its greatest victories.
The UI is plain HTML/JS served by the same server (no build step).

Getting around the UI: the side panel is sticky and scrolls on its own, with its six tabs on one row (arrow keys, Home and End
move between them). Drag the bar between the map and the panel to resize it, or focus it and use the arrow keys (Shift for
bigger steps), Home, End, and Enter to reset; the width is remembered. Below 62rem wide the panel stacks under the map. Long
panels are split into foldable sections (Details, Settings, Peoples, History, Region); each remembers whether you left it open.
The **Layers** menu above the map switches peoples, borders, places, place names (shown from 150% zoom) and the original map on and off,
and **Colour by** People, Culture or Faith recolours the regions (Escape or a click outside closes it). The History tab marks pinned and
DM-written events and can show only those (**Pinned only**), narrow to a span of years, or to the region selected on the map. Zoom the map from 1x to 8x with the scroll wheel (around the pointer), the **+**, **Fit** and **-** buttons, or, with
the map focused, `+`, `-`, `0`/`Home` (fit) and the arrow keys (pan); pan by middle-button drag or by holding Space and dragging. On a touch screen, pinch to zoom and drag with two fingers to pan. The zoom is remembered per project, and unsaved edits in Settings survive the panel redrawing. **Export Markdown** gives the chronicle (grouped by age) plus, per people, Rulers, Wars, Culture, Faith, Places and Tales sections, and a Gazetteer of regions; **Print chronicle** opens the same as a page to print or save as PDF. When the log is narrowed (people, kind, years, region), the map dims regions the shown events do not touch (**Dim regions outside the log filter** in Layers). **Settings > Alternate timelines** re-rolls the whole history with other dice (a variant number) and sets it beside the current one without saving; **Keep the other timeline** makes it the history. (It compares timelines, not seeds: a new seed redraws the map.)

## Typical flow (HTTP)

1. `POST /api/projects` (multipart: `slug`, `name`, then either a `map` image or a `template`
   (`continent`, `islands`, `mountainous`, `river_valley`) with optional `width`, `height`,
   `map_seed`; optional `seed`). `POST /api/map-templates/preview` shows a template without saving;
   `GET .../regions` lists each region's neighbours and a `barriers` map (neighbour id to 0 open .. 1 a wall) and a `value` (1 = ordinary); `POST .../terrain-stamp` previews a feature (`kind`, `points`, `size`) as terrain corrections.
2. `POST /api/projects/{slug}/peoples` or `.../peoples/fill {"count": 8}`
3. `POST /api/projects/{slug}/simulate`
4. `GET /api/projects/{slug}/events` (filters: `people`, `region`, repeatable `kind`, `pinned`, `start`, `end`; `touched=true` adds per-region counts of the chosen events),
   `GET .../peoples/{id}/log`
5. Edit: `PATCH .../events/{id}`, `DELETE .../events/{id}`, `POST .../events`, `POST .../reroll`.
   `GET .../eras` (named ages), `POST .../rename` (`kind`, `id`, `name`), `GET .../relations` (optional `people`, `time`) and `GET .../peoples/{id}/details` give the derived
   relationships and a people's page (key events, rulers, wars with their names, causes and commanders, culture, faith, places).
   `POST .../compare` (`variant`) returns the current history and a re-rolled one side by side without saving; `GET .../export.md` and `GET .../print.html` export the chronicle.
   Edits are `record` (rewrite only) or `resimulate` (regenerate what follows; pinned events are
   kept, and any that can no longer happen come back as visible warnings).

## Security

There are no accounts. The server binds to loopback by default and only answers the hosts `localhost`
and `127.0.0.1` (add more with `--allow-host`). Unsafe requests must be same-origin. To expose it
beyond your machine, set `MAPSIM_TOKEN` (or `--token`); every `/api/*` call except `/api/health` then
needs `Authorization: Bearer <token>`. Request bodies, simulation steps and run time are bounded.
`PUT .../config` replaces the whole config rather than merging.

## Develop

- `./scripts/check.sh`: format, lint, strict types, tests (also runs before every commit).
- `./scripts/e2e.sh`: drives the whole UI in Chromium (needs Playwright; see the script header). CI runs it as a separate `e2e` job.

See `CLAUDE.md` for the architecture and conventions.
