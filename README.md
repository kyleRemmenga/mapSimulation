# Cartulary

Upload (or generate) a map, add peoples, and simulate history on it: expansion, wars, alliances, trade,
disasters and cataclysms, all logged per people. Every part of the history is editable.

## Install

You need Python 3.12 or newer and [uv](https://docs.astral.sh/uv/getting-started/installation/) (it installs the
dependencies into a local `.venv`). Nothing else: the browser UI is plain HTML/JS with no build step.

```
git clone <this repository> Cartulary
cd Cartulary
uv sync
```

## Run

```
uv run python -m cartulary.api --root worlds
```

Then open <http://127.0.0.1:8000/> for the browser UI (the API is at `/api`, its docs at `/api/docs`).
Options: `--root` (folder for projects, default `worlds`), `--host` and `--port` (default `127.0.0.1:8000`),
`--allow-host` and `--token` for serving other machines (see Security). Stop the server with Ctrl+C.

Planets: open <http://127.0.0.1:8000/planet.html> (or the 'Planets' switch in the top bar). Make a planet with
"New planet" (template, seed, size, peoples, years; while you choose, a preview globe and projection of the terrain show what it will look like, and "Random" tries another seed); it is simulated on a sphere and shown as a flat projection and a
draggable globe side by side, with a timeline scrubber and playback, click-to-select in either view, places, vassal ties
and peoples/region/event panels. A planet is stored as a folder under `<root>/.planets/<slug>` holding only its settings
and events. 'Setup…' opens the planet's settings (tabs World, Rules and Peoples: trait sliders, favour, colour, a homeland taken from the selected region, add a random people or remove one); 'Apply and run again' replaces the planet's history with a fresh run. Planets also have the DM's hand (order a disaster, war, alliance and the like at a moment), editing and deleting events, and re-rolling the future, with pinned events and warnings badged in the log and a 'Pinned and flagged only' filter; pinned events are kept when you apply new settings where they still fit (the rest are listed). Reading the history works too: 'Colour by' people, culture or faith (with a legend), Relations, Notable people and Ages of the world sections, event-log filters by kind and people, and Export / Print chronicle links. Click a people's name in the Peoples or Relations panel for its Details page (a dialog that follows the timeline year), and the Region panel lists a region's whole story. Freeze/compare, painting, picture import and region names (planets show "Region N") are flat-map only for now.

Projects are plain folders under the root (`project.json` plus the map image), so you can back them up,
copy them or put them in git. The default `worlds/` folder is ignored by this repository's git.

## Your first world

1. **New project…**: give it a name, then either upload a map image (PNG, JPEG, WEBP, GIF or BMP; water, plains,
   forest, mountains, desert and snow are told apart by colour; once a file is chosen you can set the detail
   (cells across the longest side), see your picture beside the terrain it will be read as, and change the colours it
   looks for, typing one or pressing **Pick** and clicking that terrain on the picture; any cell can still be corrected
   afterwards in Settings) or choose **Generate one** (continent, islands, mountainous, river valley, archipelago, wastes, tundra, pangaea, steppe, highlands, desert world, dry world, ice world, rift, cratered, jungle or marsh; preview and re-roll
   before you commit; coasts are ragged with bays and peninsulas, and most templates hold a few inland lakes and rivers).
2. Add peoples by hand, or use **Or add random peoples** to roll a set with their own temperaments.
3. Press **Simulate history**, then drag the timeline to watch the map change.
4. Click a region to see everything that happened there, click a people's name for its **Details** page, and use
   the **History** tab to filter the log and edit any event.
5. **Export Markdown** (or **Print chronicle**) gives the chronicle as a document.

## What you can do

**Maps**
- Upload a map or generate one; **Settings → Add features** stamps mountain ranges, lakes, rivers, forests,
  deserts or islands where you want them. Features are previewed, can be undone, and are saved as ordinary
  terrain corrections.
- New projects draw their regions so borders follow ridges and rivers, and regions are neighbours across a river
  only where it is a real one (a thin line of water at least 6 cells long; not an inlet, pool or bay mouth).
  **Settings → Region layout** switches between that, the older "follows ridges and rivers (also joins across
  bays)" layout and the classic even blobs (changing it redraws the regions and discards history). Projects made
  earlier keep the layout they had.
- **Settings → How the picture is read** re-reads the stored picture with another detail (cells across the longest
  side) or colours, showing the picture beside the terrain it would give (`Pick` a terrain, then click the picture).
  Saving redraws the terrain and regions and discards history; a new detail also clears hand-painted terrain and
  region names (their cells move), a new palette keeps them. **Suggest colours** (here and in the New project
  dialog) fills the colour rows with a guess from the colours that cover most of the picture; edit them afterwards.
  **Keep thin river lines** (a checkbox in both places; on by default for a new project) keeps a river drawn a few pixels wide as a one-cell
  river when the picture is shrunk, instead of letting the land around it swallow it; changing it on a saved project redraws the terrain and discards history.
- **Settings → Roads** reads roads from the picture (thin lines in a colour you choose) and lets you lay or clear road cells with a brush, then **Save roads**. A road joining two neighbouring regions eases the barrier between them (a road over a narrow river counts as a bridge; over the sea it does nothing), so peoples settle, trade and fight across it more readily (**Settings → How the world behaves**, `road_effect`, 0 turns it off). Roads never change the terrain or regions, so the history stays; re-roll it for the future to follow them. The Region panel says 'with a road' for a bordering region joined by one.
- Zoom from 1x to 8x with the scroll wheel (around the pointer), the **+**, **Fit** and **-** buttons, or, with the
  map focused, `+`, `-`, `0`/`Home` (fit) and the arrow keys (pan); pan by middle-button drag or by holding Space
  and dragging. On a touch screen, pinch to zoom and drag with two fingers to pan. The zoom is remembered per
  project. Set **Settings → Kilometres per cell** to show a scale bar beside the zoom controls (0 hides it; display
  only). The **Layers** menu switches peoples, borders, places, vassal ties (gold borders between a suzerain's and its vassal's land), roads, place names (from 150% zoom) and the original
  map on and off, and **Colour by** People, Culture or Faith recolours the regions.

**History and the world**
- Expansion (including sea crossings), wars, alliances, trade, vassalage, disasters and cataclysms, all logged per people.
  Wars end under named treaties, and the History tab lists the named ages of the world with their legends.
- Click a region for its history and how hard each border is to cross (open, rough going, over a river, over
  hills, across mountains); press **History** on a people to see theirs. Narrow either by Expansion, Military,
  Diplomacy, Upheaval, Culture, Faith, Places, Disasters or Notes, by span of years, or by the selected region;
  **Pinned only** shows the DM's own events. When the log is narrowed, the map dims regions the shown events do not
  touch (**Dim regions outside the log filter** in Layers).
- A people's **Details** page: key events, its line of rulers, every war with its name, cause, commander and
  result, its culture and faith (and their histories), the places it holds and has lost, who it is at war, allied or
  trading with, an epithet it has earned ("Known as ...") and **Tales** of its greatest victories. The **Relations**
  tab shows every pair's standing and history, and the **Notable** tab lists the key figures (gifted rulers, reigning first) and who is a vassal of whom, now and in the past, at the year on the timeline. **Rename...** gives a war, faith, culture or place a new name
  everywhere it appears.
- Overextended peoples fracture: provinces secede, rebels start civil wars and great realms shatter into
  successor peoples (listed under "Born in the history", where you can edit their name, colour and traits), so long
  runs keep several peoples instead of one empire.
- Each people has eight personality sliders, from belligerence and martial skill to cohesion (how large a realm it
  can hold together), plus **Favour of fate** (plot armor, 0 = none): the more of it, the likelier the people wins
  wars, the fewer people it loses to wars and disasters, and the likelier it settles new land. It tilts the odds
  and never guarantees anything; changes show after the next simulate or re-roll.

**Rules you can tune in Settings** (each has a setting where 0 turns it off)
- **Kinship between cultures**: peoples of one culture (or related ones) ally and trade more readily and fight each
  other less.
- **Effect of shared or rival faiths**: most peoples found a faith that spreads through trade, alliance and
  conquest and can split into heresies; a shared faith draws peoples together, rival faiths and heresies push them
  toward holy wars (holy-war labels still appear with it off).
- **Extra people a capital, port or city supports**: capitals, cities, ports, fortresses, holy sites, monuments and
  battlefields appear as named markers on the map (**Places** in **Layers**; a foldable key under the map explains
  the shapes). A people that loses its capital raises a new one, and ruins stay on the map.
- `barrier_effect`: a border across mountains, hills or a river is harder to cross, so peoples settle past it,
  fight over it, ally and trade across it less often (sea crossings are unaffected for settlement and war; for
  alliances and trade they count as a moderate barrier).
- **Worth of coasts, ore and good soil**: coasts (fresh water), mountains (ore) and plains (grain) make a region
  worth more, which draws settlers and wars and gets richer border land seized first. The Region panel shows a
  region's worth.
- **Chance a cut-off province secedes**: a province cut off from the rest of a realm by mountains, a river or the
  sea may secede peacefully.
- `sea_gap_effect`: wider water is crossed less often. `sea_bridge`: extra reach that joins far-off island groups
  to the rest, so no island is out of reach for ever. Projects saved earlier keep both off.
- `front_strain`: a people may fight several wars at once (up to three), each extra front weakening it, and a people
  already at war is a likelier target. Projects saved earlier keep it off.
- `vassal_chance`: after a decisive (not overwhelming) win, the victor may bind the loser as a vassal instead of taking
  land. A vassal keeps its land but pays the suzerain a share of its capacity (`tribute_share`), answers the
  suzerain's calls to war, and may revolt (`revolt_chance`) or be freed after about `vassal_years`. Projects saved
  earlier keep it off.
- `scar_effect`, `scar_lake_years`: a meteor may leave a crater lake in some regions it ruins (it dries up after
  `scar_lake_years`; 0 = never) and rich ore in some others (a bigger population there, worth more to fight over).
  The terrain and region borders never change: the map shows the lakes and ore as a layer ("Scars") that follows
  the year, and a lake cannot be settled while it stands. Projects saved earlier keep it off.
- `figure_chance`, `figure_effect`: now and then a new ruler is a key figure (a conqueror, prophet, reformer or builder
  of some renown) who acts at once (a war, a faith or schism, a reform, a monument); `figure_effect` adds a small
  boost while they reign (a conqueror's strength and war odds, a builder's hold on a large realm). The Details page lists
  their gift and deeds, and half the time a gifted ruler's new settlement, replacement capital or (for a prophet or reformer) holy site is named for them ("Doricford"; flavour only). The DM's hand can crown one or end a reign. Projects and planets saved with their own rules keep both off (a planet saved with default rules takes the new defaults when it is run again).

**Editing and comparing**
- Every event is editable from the **History** tab, either as a record edit (rewrite only) or by re-simulating
  what follows (pinned events are kept; any that can no longer happen come back as visible warnings).
- **History > The DM's hand** makes something happen at a year you choose: a disaster (kind, severity, centred on the
  region selected on the map), a war, an alliance or its breaking, a trade route opening or closing, a people bowing to another as its vassal or being released, or a people dying out. The facts are
  worked out from the world at that moment (no dice), the event is pinned, and everything after it is re-simulated.
- **History > Dead zone** (and the *Dead zone* section on the planet page) declares land hard or impossible to live on
  from a year you choose: a wasteland, a plague land, a barrier that cuts a realm in two. On a flat map, pick *Paint a
  dead zone* and drag a brush over the map (a region counts when half of it is painted; the preview tints it); on a
  planet, click regions on the flat view or the globe. Set a strength (the share of the usual people the land loses; from
  0.9 nobody can settle it; from 0.5 it also walls a realm in two, which splits it when *Chance a cut-off province
  secedes* is above 0), a start year, an optional end year and a name, then declare it. The event is pinned and everything
  after it is re-simulated; the terrain and regions never change (the zone shows as a layer, "Scars"). It acts whatever
  *scar_effect* is. *Lift a dead zone* ends it from a year, and the zone can be edited or deleted like any event.
- **Settings > Alternate timelines** re-rolls the whole history with other dice (a variant number) and sets it
  beside the current one without saving; **Keep the other timeline** makes it the history. (It compares
  timelines, not seeds: a new seed redraws the map.)
- **Freeze here** (beside the time slider) marks the year shown and opens a strip of variants: **+ New variant** re-rolls
  the future from that year with other dice and draws it on the map as you scrub past the freeze (the years before it
  stay the real history); **Keep this variant** makes it the history, **Unfreeze** drops the preview. Nothing is saved
  until you keep one.
- **Export Markdown** gives the chronicle (grouped by age) plus, per people, Rulers, Wars, Culture, Faith, Places
  and Tales sections, and a Gazetteer of regions; **Print chronicle** opens the same as a page to print or save as
  PDF.

**Getting around the UI**
- The side panel is sticky and scrolls on its own, with its seven tabs on one row (arrow keys, Home and End move
  between them). Drag the bar between the map and the panel to resize it, or focus it and use the arrow keys (Shift
  for bigger steps), Home, End, and Enter to reset; the width is remembered. Below 62rem wide the panel stacks
  under the map. Long panels are split into foldable sections that each remember whether you left them open (in the History tab the event list folds away, so adding an entry or using the DM's hand needs no scrolling).
  Unsaved edits in Settings survive the panel redrawing.

## Typical flow (HTTP)

1. `POST /api/projects` (multipart: `slug`, `name`, then either a `map` image or a `template`
   (`continent`, `islands`, `mountainous`, `river_valley`, `archipelago`, `wastes`, `tundra`, `pangaea`, `steppe`, `highlands`, `desert_world`, `dry_world`, `ice_world`, `rift`, `cratered`, `jungle`, `marsh`) with optional `width`, `height`,
   `map_seed`; optional `seed`; for an image, optional `detail` and a `palette` JSON object such as `{"water": "#346eaa"}` and `keep_rivers`, default false). A new map's
   `sea_range` and `sea_bridge` are set from its size. `POST /api/map-templates/preview` shows a template without saving, and `POST /api/map-preview` (`map`, optional `detail`, `palette`, `keep_rivers`, `road_color`) shows the terrain a picture would be read as (and its roads as `roads_rle`), and `POST .../map-reading` (`detail`, `palette`, `keep_rivers`, `road_color`) does the same for a saved project's stored picture (nothing saved; saving is `PUT .../config`); `POST /api/map-palette` (`map`) and `GET .../map-palette` suggest a palette from a picture's dominant colours (nothing saved);
   `GET /api/projects/{slug}/roads` returns the roads (`width`, `height`, `road_color`, `roads_rle`, and the region pairs they join as `links`) and `PUT` (`road_color`, `edits`, optional `discard_history`) saves a road colour and the DM's edits (the history stays); `GET .../regions` lists each region's neighbours and a `barriers` map (neighbour id to 0 open .. 1 a wall) and a `value` (1 = ordinary); `POST .../terrain-stamp` previews a feature (`kind`, `points`, `size`) as terrain corrections.
2. `POST /api/projects/{slug}/peoples` or `.../peoples/fill {"count": 8}`
3. `POST /api/projects/{slug}/simulate`
4. `GET /api/projects/{slug}/events` (filters: `people`, `region`, repeatable `kind`, `pinned`, `start`, `end`; `touched=true` adds per-region counts of the chosen events),
   `GET .../peoples/{id}/log`
5. Edit: `PATCH .../events/{id}`, `DELETE .../events/{id}`, `POST .../events`, `POST .../reroll`.
   `POST .../hand` (`order`, `time`, plus `actors` for a war, alliance, trade, vassalage (`vassalize`, `release_vassal`; suzerain first), extinction or key-figure order (`crown_figure` with a `gift` and optional `name`, `end_figure`; one people), or `region`, `disaster`, `severity` for a disaster) inserts a pinned order and re-simulates what follows.
   `GET .../eras` (named ages), `POST .../rename` (`kind`, `id`, `name`), `GET .../relations` (optional `people`, `time`) `GET .../notable` (optional `time`: key figures and vassal ties) and `GET .../peoples/{id}/details` give the derived
   relationships and a people's page (key events, rulers, wars with their names, causes and commanders, culture, faith, places).
   `POST .../compare` (`variant`) returns the current history and a re-rolled one side by side without saving; `POST .../variant-state` (`from_time`, `variant`, optional `time`) returns the world at that time in a re-rolled future, in the shape of `GET .../state` plus `variant`, `from_time`, `end_year`, `stats` and `warnings`, also without saving; `GET .../export.md` and `GET .../print.html` export the chronicle.
   Planets: `GET /api/planets`, `POST /api/planets/preview` (JSON: `template`, `seed`, `frequency`, `target_cells_per_region`; terrain and regions of what that planet would look like, nothing saved), `POST /api/planets` (JSON: `slug`, `name`, optional `template`, `seed`, `frequency`, `target_cells_per_region`, `peoples`, `start_year`, `end_year`; simulates and saves), `POST /api/planets/new-peoples` (JSON: `count`, `seed`, `existing_ids`, `existing_names`; randomly rolled peoples, nothing saved), `GET /api/planets/{slug}`, `PUT /api/planets/{slug}` (the whole settings including `peoples` and optional `sim`; runs the history again and replaces it), `DELETE /api/planets/{slug}?confirm={slug}`, `GET .../globe` (region raster and regions), `GET .../state?time=` and `GET .../events`, the reading routes `GET .../relations?people=&time=`, `GET .../peoples/{id}/details?time=`, `GET .../notable?time=`, `GET .../regions/{n}/story?time=`, `GET .../eras`, `GET .../export.md` and `GET .../print.html` (like the flat ones), and the editing routes `POST .../hand` (like the flat hand), `PATCH`/`DELETE .../events/{id}` and `POST .../reroll` (like the flat ones), which return the planet summary plus `edit_warnings`; `PUT` also returns `dropped_pins`.
   Edits are `record` (rewrite only) or `resimulate` (regenerate what follows; pinned events are
   kept, and any that can no longer happen come back as visible warnings).

## Security

There are no accounts. The server binds to loopback by default and only answers the hosts `localhost`
and `127.0.0.1` (add more with `--allow-host`). Unsafe requests must be same-origin. To expose it
beyond your machine, set `MAPSIM_TOKEN` (or `--token`); every `/api/*` call except `/api/health` then
needs `Authorization: Bearer <token>`. Request bodies, simulation steps and run time are bounded.
`PUT .../config` replaces the whole config rather than merging.

## Develop

After cloning, enable the pre-commit hook once: `git config core.hooksPath .githooks` (it runs `scripts/check.sh`).

- `./scripts/check.sh`: format, lint, strict types, tests (also runs before every commit).
- `./scripts/e2e.sh`: drives the whole UI in Chromium (needs Playwright; see the script header). CI runs it as a separate `e2e` job.

See `CLAUDE.md` for the architecture and conventions.
