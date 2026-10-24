// The planet's setup dialog: the world's kind and size, the rules of the simulation, and its peoples.
// It edits a draft; "Apply and run again" sends the whole thing, and the planet's history is rerun.
import { FAVOR, SIM_LABELS, TRAIT_GROUPS, slugify, tabAfterKey } from "./lib.js";
import { h } from "./dom.js";

const KINDS = [
  ["continent", "Continents"], ["islands", "Islands"], ["archipelago", "Archipelago"], ["mountainous", "Mountainous"],
  ["river_valley", "River valleys"], ["wastes", "Wastes"], ["tundra", "Tundra"],
  ["pangaea", "Pangaea"],
  ["steppe", "Steppe"],
  ["highlands", "Highlands"],
  ["desert_world", "Desert world"],
  ["dry_world", "Dry world"],
  ["ice_world", "Ice world"],
  ["rift", "Rift"],
  ["cratered", "Cratered"],
  ["jungle", "Jungle"],
  ["marsh", "Marsh"],
];
const MAX_PEOPLES = 24;
const SWATCHES = ["#c0504d", "#4f81bd", "#9bbb59", "#8064a2", "#f79646", "#2c9fab", "#c9a227", "#6d8764"];

/** A one-line summary of a people's strongest traits, for the list. */
export function traitSummary(people) {
  const traits = TRAIT_GROUPS.flatMap((g) => g.traits);
  const ranked = [...traits].sort((a, b) => Math.abs(people[b.key] - 0.5) - Math.abs(people[a.key] - 0.5));
  return ranked.slice(0, 3).map((t) => `${t.label} ${Math.round(people[t.key] * 100)}%`).join(" · ");
}

/** An id for a new people from its name, not in `taken`. */
export function uniqueId(name, taken) {
  const base = slugify(name) || "people";
  let id = base;
  for (let n = 2; taken.has(id); n++) id = `${base.slice(0, 28)}-${n}`;
  return id;
}

/**
 * Opens the dialog `dialog` (with an empty `.setup-body` and an `.apply-setup` button) for a planet.
 * `summary` is `GET /planets/{slug}`; `selected` is the region selected on the page (a homeland
 * can be set from it); `api` is the page's fetch helper; `apply(body)` runs the new settings and
 * `done(result)` (the apply's result) follows once the dialog has closed (a failure there must not look like a failed apply).
 */
export function openSetup({ dialog, summary, selected, api, apply, done = () => {} }) {
  const draft = structuredClone({ ...summary.config, sim: summary.sim });
  const saved = summary.config;
  let rulesTouched = false;
  let busy = false;
  const layoutChanged = () => ["template", "seed", "frequency", "target_cells_per_region"].some((k) => draft[k] !== saved[k]);
  const tabs = { world: h("div"), rules: h("div"), peoples: h("div") };
  for (const [key, panel] of Object.entries(tabs)) panel.dataset.tab = key;
  const tabButtons = {};
  const say = (text) => { dialog.querySelector(".setup-error").textContent = text; };
  let editing = null; // the people being edited (a copy), or null for the list

  const show = (name) => {
    for (const [key, panel] of Object.entries(tabs)) {
      panel.hidden = key !== name;
      tabButtons[key].setAttribute("aria-selected", String(key === name));
      tabButtons[key].tabIndex = key === name ? 0 : -1; // (one tab stop; the arrow keys move between them)
    }
  };

  // ---- world
  const field = (label, input) => h("label", {}, label, input);
  const reading = (e) => (e.target.value.trim() === "" ? Number.NaN : Number(e.target.value)); // (blank is not 0)
  const LAYOUT_KEYS = ["seed", "frequency", "target_cells_per_region"];
  const numberInput = (key, extra = {}) => h("input", {
    type: "number", step: "any", value: draft[key], "data-setting": key,
    oninput: (e) => {
      draft[key] = reading(e);
      if (LAYOUT_KEYS.includes(key)) releaseHomelands();
    }, ...extra,
  });
  // a different world has different regions, so homelands chosen on the old one mean nothing
  const releaseHomelands = () => {
    if (!layoutChanged() || !draft.peoples.some((p) => p.home_region !== null && p.home_region !== undefined)) return;
    draft.peoples = draft.peoples.map((p) => ({ ...p, home_region: null }));
    say("The world changed, so every homeland was cleared (the simulation will choose them).");
    if (!editing) renderPeoples();
  };
  const seedInput = numberInput("seed", { min: 0, max: 2147483647, step: 1 });
  tabs.world.append(
    h("p", { className: "muted" }, "Changing the kind, seed, detail or region size makes a different world; any change runs the history again."),
    field("Name", h("input", { value: draft.name, maxlength: 60, required: true, oninput: (e) => { draft.name = e.target.value; } })),
    field("Kind", h("select", { onchange: (e) => { draft.template = e.target.value; releaseHomelands(); } },
      KINDS.map(([value, label]) => h("option", { value, selected: draft.template === value }, label)))),
    field("Seed", h("span", { className: "seed-row" }, seedInput, h("button", { type: "button", onclick: () => {
      draft.seed = Math.floor(Math.random() * 100000);
      seedInput.value = String(draft.seed);
      releaseHomelands();
    } }, "Random"))),
    field("Detail (cells = 10 x detail² + 2)", numberInput("frequency", { min: 4, max: 48, step: 1 })),
    field("Cells per region", numberInput("target_cells_per_region", { min: 4, max: 400, step: 1 })),
    field("First year", numberInput("start_year")),
    field("Last year", numberInput("end_year")),
  );

  // ---- rules
  tabs.rules.append(
    h("p", { className: "muted" }, "How wars, alliances, trade, disasters, splits, vassals and the rest behave. The defaults are tuned; change them to see what follows."),
    h("div", { className: "rules-grid" }, Object.keys(draft.sim).map((key) => field(SIM_LABELS[key] ?? key,
      h("input", { type: "number", step: "any", value: draft.sim[key], "data-rule": key, oninput: (e) => { rulesTouched = true; draft.sim[key] = reading(e); } })))),
  );

  // ---- peoples
  const renderPeoples = () => {
    if (editing) return renderEditor();
    tabs.peoples.replaceChildren(
      h("p", { className: "muted" }, "The peoples that start the history. Homelands left open are chosen for you."),
      ...draft.peoples.map((p) => h("div", { className: "people-edit-row" },
        h("span", { className: "name" }, h("span", { className: "swatch", style: `background:${p.color}` }), p.name,
          p.home_region !== null && p.home_region !== undefined ? ` (home: Region ${p.home_region})` : ""),
        h("span", { className: "muted traits" }, traitSummary(p)),
        h("button", { type: "button", onclick: () => { editing = { ...structuredClone(p), original: p.id }; renderPeoples(); } }, "Edit"),
        h("button", { type: "button", disabled: draft.peoples.length <= 1, onclick: () => { draft.peoples = draft.peoples.filter((q) => q.id !== p.id); renderPeoples(); } }, "Remove"))),
      h("div", { className: "people-actions" },
        h("button", { type: "button", onclick: () => { editing = blankPeople(); renderPeoples(); } }, "Add a people…"),
        h("button", { type: "button", id: "add-random", disabled: draft.peoples.length >= MAX_PEOPLES, onclick: addRandom }, "Add a random people")),
    );
  };

  const blankPeople = () => ({
    id: "", name: "", color: SWATCHES[draft.peoples.length % SWATCHES.length], origin: "dm", favor: 0, home_region: null,
    ...Object.fromEntries(TRAIT_GROUPS.flatMap((g) => g.traits.map((t) => [t.key, 0.5]))), original: null,
  });

  let rolling = false;
  async function addRandom() {
    if (rolling || draft.peoples.length >= MAX_PEOPLES) return; // (a second click while one is rolling)
    rolling = true;
    const made = await api("/planets/new-peoples", { method: "POST", json: {
      count: 1, seed: Math.floor(Math.random() * 1_000_000),
      existing_ids: draft.peoples.map((p) => p.id), existing_names: draft.peoples.map((p) => p.name),
    } }).catch((error) => { say(error.message); return null; });
    rolling = false;
    if (made && draft.peoples.length < MAX_PEOPLES) { draft.peoples.push(...made.peoples.slice(0, MAX_PEOPLES - draft.peoples.length)); say(""); }
    if (!editing) renderPeoples();
  }

  const slider = (person, key, label, hint) => {
    const out = h("output", {}, `${Math.round(person[key] * 100)}%`);
    return h("label", { title: hint }, h("span", {}, label, " ", out),
      h("input", { type: "range", min: 0, max: 1, step: 0.05, value: person[key], oninput: (e) => { person[key] = Number(e.target.value); out.textContent = `${Math.round(person[key] * 100)}%`; } }));
  };

  function renderEditor() {
    const person = editing;
    const home = h("span", { className: "muted" });
    const showHome = () => { home.textContent = person.home_region === null ? "chosen by the simulation" : `Region ${person.home_region}`; };
    showHome();
    const error = h("p", { className: "form-error", role: "alert" });
    tabs.peoples.replaceChildren(
      h("h3", {}, person.original === null ? "New people" : `Edit ${draft.peoples.find((p) => p.id === person.original)?.name ?? "people"}`),
      field("Name", h("input", { value: person.name, maxlength: 60, required: true, oninput: (e) => { person.name = e.target.value; } })),
      field("Colour", h("input", { type: "color", value: person.color, oninput: (e) => { person.color = e.target.value; } })),
      ...TRAIT_GROUPS.flatMap((g) => [h("strong", {}, g.title), ...g.traits.map((t) => slider(person, t.key, t.label, t.hint))]),
      slider(person, FAVOR.key, FAVOR.label, FAVOR.hint),
      h("div", {}, "Homeland: ", home, " ",
        h("button", { type: "button", disabled: selected === null || selected === undefined || layoutChanged(), title: layoutChanged() ? "The world was changed in this dialog: apply that first" : "The region selected on the planet page", onclick: () => { person.home_region = selected; showHome(); } },
          selected === null || selected === undefined ? "Select a region first" : layoutChanged() ? "Apply the new world first" : `Use Region ${selected}`),
        h("button", { type: "button", onclick: () => { person.home_region = null; showHome(); } }, "Let the simulation choose")),
      error,
      h("div", { className: "people-actions" },
        h("button", { type: "button", className: "primary", onclick: () => {
          const name = person.name.trim();
          const others = draft.peoples.filter((p) => p.id !== person.original);
          if (!name) { error.textContent = "Give the people a name."; return; }
          if (others.some((p) => p.name.toLowerCase() === name.toLowerCase())) { error.textContent = "Another people already has that name."; return; }
          const { original, ...saved } = person;
          saved.name = name;
          saved.id = original ?? uniqueId(name, new Set(draft.peoples.map((p) => p.id)));
          draft.peoples = original === null ? [...draft.peoples, saved] : draft.peoples.map((p) => (p.id === original ? saved : p));
          editing = null;
          renderPeoples();
        } }, person.original === null ? "Add" : "Done"),
        h("button", { type: "button", onclick: () => { editing = null; renderPeoples(); } }, "Cancel")),
    );
  }

  renderPeoples();

  // ---- the dialog
  const body = dialog.querySelector(".setup-body");
  const order = Object.keys(tabs);
  const bar = h("div", { className: "tabs", role: "tablist", "aria-label": "Kinds of setting" }, order.map((key) => {
    tabs[key].id = `setup-panel-${key}`;
    tabs[key].setAttribute("role", "tabpanel");
    tabs[key].setAttribute("aria-labelledby", `setup-tab-${key}`);
    tabButtons[key] = h("button", {
      type: "button", role: "tab", id: `setup-tab-${key}`, "aria-controls": `setup-panel-${key}`,
      onclick: () => show(key),
      onkeydown: (event) => {
        const to = tabAfterKey(event.key, order.indexOf(key), order.length);
        if (to === null) return;
        event.preventDefault();
        show(order[to]);
        tabButtons[order[to]].focus();
      },
    }, { world: "World", rules: "Rules", peoples: "Peoples" }[key]);
    return tabButtons[key];
  }));
  body.replaceChildren(bar, ...Object.values(tabs));
  show("peoples");
  const applyButton = dialog.querySelector(".apply-setup");
  const cancelButton = dialog.querySelector(".cancel-setup");
  /** The names of settings that are blank or not numbers, so they can be named to the DM. */
  const unusable = () => {
    const bad = [];
    if (!draft.name.trim()) bad.push("Name");
    for (const key of ["seed", "frequency", "target_cells_per_region", "start_year", "end_year"]) {
      if (!Number.isFinite(draft[key])) bad.push({ seed: "Seed", frequency: "Detail", target_cells_per_region: "Cells per region", start_year: "First year", end_year: "Last year" }[key]);
    }
    for (const [key, value] of Object.entries(draft.sim)) if (!Number.isFinite(value)) bad.push(SIM_LABELS[key] ?? key);
    return bad;
  };
  applyButton.onclick = async () => {
    if (busy) return;
    if (editing) { say("Finish or cancel the people you are editing first."); return; }
    const bad = unusable();
    if (bad.length) { say(`Fill in a number for: ${bad.slice(0, 4).join(", ")}${bad.length > 4 ? "…" : ""}`); return; }
    say("");
    busy = true;
    applyButton.disabled = true;
    cancelButton.disabled = true;
    applyButton.textContent = "Running the history…";
    let applied = false;
    let result = null;
    try {
      const { peoples, sim, name, template, seed, frequency, target_cells_per_region: target, start_year: start, end_year: end } = draft;
      // (rules the DM never touched stay "the defaults for this size", so a new detail rescales the seas)
      const rules = saved.sim === null && !rulesTouched ? null : sim;
      result = await apply({ name: name.trim(), template, seed, frequency, target_cells_per_region: target, start_year: start, end_year: end, peoples, sim: rules });
      applied = true;
    } catch (error) {
      say(error.message);
    } finally {
      busy = false;
      applyButton.disabled = false;
      cancelButton.disabled = false;
      applyButton.textContent = "Apply and run again";
    }
    if (applied) {
      dialog.close();
      await done(result);
    }
  };
  cancelButton.onclick = () => { if (!busy) dialog.close(); };
  dialog.oncancel = (event) => { if (busy) event.preventDefault(); }; // (Escape must not drop a running apply)
  dialog.showModal();
}
