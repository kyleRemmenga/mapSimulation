// Editing a planet's history from the page: the DM's hand (orders that become pinned events) and
// the event editor (reword, move, pin, delete, re-roll). Every change runs on the server and the
// page reloads the planet afterwards; nothing here decides what is possible.
import { DISASTERS, GIFTS, HAND_ORDERS, ONE_PEOPLE_ORDERS, formatYear } from "./lib.js";
import { h } from "./dom.js";

/** The request body for a hand order, or `{ error }` saying what is missing. */
export function handRequest({ order, time, first, second, region, disaster, severity, gift, name }) {
  if (!Number.isFinite(time)) return { error: "Choose a year." };
  if (order === "disaster") {
    if (region === null || region === undefined) return { error: "Select a region on the planet first: it is where the disaster strikes." };
    return { json: { order, time, region, disaster, severity } };
  }
  const one = ONE_PEOPLE_ORDERS.includes(order);
  if (!first || (!one && (!second || first === second))) {
    return { error: one ? "Choose a living people." : "Choose two different living peoples." };
  }
  const json = { order, time, actors: one ? [first] : [first, second] };
  if (order === "crown_figure") {
    if (!gift) return { error: "Choose the figure's gift." };
    json.gift = gift;
    const trimmed = typeof name === "string" ? name.trim() : "";
    if (trimmed) json.name = trimmed;
  }
  return { json };
}

/** The badges to show on an event row. */
export function eventBadges(event) {
  if (event.warning) return ["could not happen"];
  if (!event.pinned) return [];
  return [event.source === "dm" ? "yours" : "pinned"];
}

/**
 * The hand's form, filled into `container`. `ctx`: `api`, `summary()`, `world()` (the state at the
 * shown year), `selected()` (a region or null), `time()`, `regionName(n)`, `reload()` and `toast`.
 */
export function renderHand(container, ctx) {
  const world = ctx.world();
  if (!world) {
    container.replaceChildren();
    return;
  }
  const living = Object.entries(world.peoples).filter(([, p]) => p.alive).map(([id, p]) => ({ id, name: p.name }));
  // (the form is rebuilt only when what it offers changed, so playback frames do not steal focus or
  // swallow a click)
  const signature = JSON.stringify([ctx.summary().slug, ctx.selected(), living.map((p) => p.id)]);
  if (container.dataset.signature === signature && container.firstChild) return;
  container.dataset.signature = signature;
  const kept = ctx.kept;
  const remember = (name) => (event) => { kept[name] = event.target.value; };
  const pick = (name, label) => h("label", {}, label,
    h("select", { name, onchange: remember(name) }, living.map((p) => h("option", { value: p.id, selected: kept[name] === p.id }, p.name))));
  const order = h("select", { name: "order", onchange: remember("order") },
    HAND_ORDERS.map(([value, label]) => h("option", { value, selected: kept.order === value }, label)));
  const selected = ctx.selected();
  const disasterBox = h("div", {},
    h("label", {}, "Kind", h("select", { name: "disaster", onchange: remember("disaster") }, DISASTERS.map((d) => h("option", { value: d, selected: kept.disaster === d }, d)))),
    h("label", {}, "Severity", h("input", { name: "severity", type: "range", min: "0.05", max: "1", step: "0.05", value: kept.severity ?? "0.5", oninput: remember("severity") })),
    h("p", { className: "muted" }, selected === null || selected === undefined
      ? "Select a region on the planet to be the epicentre."
      : `Epicentre: ${ctx.regionName(selected)} (the selected region).`));
  const pairBox = h("div", {}, pick("first", "First people"), pick("second", "Second people"));
  const [firstLabel, second] = [pairBox.firstElementChild, pairBox.lastElementChild];
  const figureBox = h("div", {},
    h("label", {}, "Gift", h("select", { name: "gift", onchange: remember("gift") }, GIFTS.map(([value, label]) => h("option", { value, selected: kept.gift === value }, label)))),
    h("label", {}, "Name (optional)", h("input", { name: "figure_name", type: "text", maxlength: "120", value: kept.figure_name ?? "", oninput: remember("figure_name") })));
  const roles = { war: ["Aggressor", "Defender"], vassalize: ["Suzerain", "Vassal"], release_vassal: ["Suzerain", "Vassal"], crown_figure: ["People whose ruler it is", ""], end_figure: ["People whose ruler it is", ""] };
  const show = () => {
    const disaster = order.value === "disaster";
    disasterBox.hidden = !disaster;
    pairBox.hidden = disaster;
    second.hidden = ONE_PEOPLE_ORDERS.includes(order.value);
    figureBox.hidden = order.value !== "crown_figure";
    const [one, two] = roles[order.value] ?? ["First people", "Second people"];
    firstLabel.firstChild.textContent = one;
    second.firstChild.textContent = two;
  };
  order.addEventListener("change", show);
  show();
  const year = h("input", { name: "time", type: "number", step: "any", value: kept.time ?? Math.round(ctx.time()), required: true, style: "width:6rem", oninput: remember("time") });
  const form = h("form", {
    onsubmit: async (event) => {
      event.preventDefault();
      const data = new FormData(event.target);
      const request = handRequest({
        order: data.get("order"), time: Number(data.get("time")), first: data.get("first"), second: data.get("second"),
        region: selected, disaster: data.get("disaster"), severity: Number(data.get("severity")),
        gift: data.get("gift"), name: data.get("figure_name"),
      });
      if (request.error) { ctx.toast(request.error, "error"); return; }
      if (!window.confirm(`Make this happen in ${formatYear(request.json.time)} and run everything after it again? Your pinned events stay.`)) return;
      const button = event.target.querySelector('button[type="submit"]');
      button.disabled = true; // (one order at a time)
      try {
        const result = await ctx.guard(() => ctx.api(`/planets/${ctx.summary().slug}/hand`, { method: "POST", json: request.json }));
        if (!result) return;
        container.dataset.signature = ""; // (rebuild for the reloaded planet)
        await ctx.guard(ctx.reload);
        ctx.toast(result.edit_warnings?.length ? `It happens, but ${result.edit_warnings.length} pinned event(s) could no longer happen (see the log).` : "It happens. The future was run again from there.");
      } finally {
        button.disabled = false;
      }
    },
  },
  h("label", {}, "What happens", order),
  h("label", { className: "inline" }, "Year", year),
  disasterBox,
  pairBox,
  figureBox,
  h("button", { type: "submit" }, "Make it so"));
  container.replaceChildren(form);
}

/** Opens the editor for one event of the log in `dialog` (`ctx` as for `renderHand`, plus `textOf`). */
export function openEventEditor(dialog, event, ctx) {
  const text = h("textarea", { name: "text", rows: 4, maxlength: 2000 }, event.text);
  const time = h("input", { name: "time", type: "number", step: "any", value: event.time });
  const pinned = h("input", { name: "pinned", type: "checkbox", checked: event.pinned });
  const mode = h("select", { name: "mode" },
    h("option", { value: "" }, "Automatic (run again only if facts change)"),
    h("option", { value: "record" }, "Rewrite the record only"),
    h("option", { value: "resimulate" }, "Run everything after this again"));
  const slug = () => ctx.summary().slug;
  const finish = async (path, init, message) => {
    const result = await ctx.guard(() => ctx.api(path, init));
    if (!result) return;
    await ctx.guard(ctx.reload);
    ctx.toast(message);
  };
  const form = h("form", { method: "dialog" },
    h("h2", {}, `Edit event · ${formatYear(event.time)}`),
    h("p", { className: "muted" }, ctx.textOf(event)),
    event.warning ? h("p", { className: "form-error" }, "This note stands in for a pinned event that could no longer happen. It is tried again after each change; delete the note to give it up.") : null,
    h("label", {}, "Text (use {people:id} and {region:n} to follow renames)", text),
    h("label", {}, "Year", time),
    h("label", { className: "inline" }, pinned, "Pinned (a re-run keeps it as canon)"),
    h("label", {}, "When saving", mode),
    h("div", { className: "buttons" },
      h("button", { type: "button", className: "danger", onclick: async () => {
        if (!window.confirm("Delete this event and run what follows again? A similar event may happen again unless you pin an alternative.")) return;
        dialog.close("cancel");
        await finish(`/planets/${slug()}/events/${event.id}`, { method: "DELETE" }, "Deleted. The future was run again.");
      } }, "Delete…"),
      h("button", { type: "button", onclick: async () => {
        dialog.close("cancel");
        await finish(`/planets/${slug()}/reroll`, { method: "POST", json: { from_time: event.time, variant: Math.floor(Math.random() * 1000) } }, "Re-rolled the future from here.");
      } }, "Re-roll from here"),
      h("span", { className: "spacer" }),
      h("button", { type: "button", onclick: () => dialog.close("cancel") }, "Cancel"),
      h("button", { type: "submit", className: "primary", value: "save" }, "Save")));
  dialog.replaceChildren(form);
  dialog.returnValue = "";
  dialog.addEventListener("close", async () => {
    if (dialog.returnValue !== "save") return;
    const patch = {};
    if (text.value !== event.text) patch.text = text.value;
    if (time.value.trim() !== "" && Number.isFinite(Number(time.value)) && Number(time.value) !== event.time) patch.time = Number(time.value);
    if (pinned.checked !== event.pinned) patch.pinned = pinned.checked;
    if (!Object.keys(patch).length) return;
    await finish(`/planets/${slug()}/events/${event.id}`, { method: "PATCH", json: { patch, mode: mode.value || null } }, "Saved.");
  }, { once: true });
  dialog.showModal();
}

/**
 * A region's name box: save a new name, or restore the generated one. Names are flavour, so the
 * server does not re-run the history; the page only reloads to pick the name up. `ctx`: `api`,
 * `guard`, `toast`, `summary()`, `reload()`.
 */
export function nameForm(info, ctx) {
  const input = h("input", { name: "region-name", type: "text", maxlength: 60, value: info.name, "aria-label": "Region name" });
  const send = async (name, message) => {
    const result = await ctx.guard(() => ctx.api(`/planets/${ctx.summary().slug}/regions/${info.id}/name`, { method: "PUT", json: { name } }));
    if (!result) return;
    await ctx.guard(ctx.reload);
    ctx.toast(message);
  };
  return h("form", { className: "name-form", onsubmit: (event) => {
    event.preventDefault();
    if (input.value.trim() && input.value.trim() !== info.name) send(input.value.trim(), "Renamed.");
  } },
  input,
  h("button", { type: "submit" }, "Rename"),
  h("button", { type: "button", title: "Use the generated name again", onclick: () => send(null, "Name restored.") }, "Reset"));
}
