// The dead-zone tool on the planet page: click regions (on the flat projection or the globe) to put
// them in a zone, choose its strength and the year it begins, then declare it. The server lays a
// pinned `zone` event and runs everything after that year again; terrain and regions never change.
// Nothing here decides what is possible: it builds the request and the server checks it.
import { describeZoneStrength, formatYear, parseYear, toggleRegion, zoneRequest, zoneSummary } from "./lib.js";
import { h } from "./dom.js";

/** A fresh tool state: not picking, no regions, full strength, the year following the one shown. */
export function newZone() {
  return { on: false, regions: [], strength: 1, time: null, until: "", label: "" };
}

/** Toggle `region` (a number, or null for open water) in the zone; the zone is the same object. */
export function pickRegion(zone, region) {
  if (region === null || region === undefined) return zone;
  zone.regions = toggleRegion(zone.regions, region);
  return zone;
}

/**
 * The tool's form, filled into `container`. `ctx`: `zone` (the state from `newZone`), `api`, `guard`,
 * `toast`, `summary()`, `time()`, `selected()`, `regionName(n)`, `reload()` and `redraw()` (repaint the views).
 */
export function renderZone(container, ctx) {
  const z = ctx.zone;
  const names = () => z.regions.map((r) => ctx.regionName(r));
  const status = h("p", { className: "muted", id: "zone-status", "aria-live": "polite" },
    z.regions.length ? zoneSummary(names()) : "Click regions on the map to pick them.");
  const strengthNote = h("p", { className: "muted" }, describeZoneStrength(z.strength));
  const strength = h("input", {
    id: "zone-strength", type: "range", min: "0.1", max: "1", step: "0.05", value: String(z.strength), "aria-label": "Strength",
    oninput: (e) => { z.strength = Number(e.target.value); strengthNote.textContent = describeZoneStrength(z.strength); },
  });
  const send = async (action) => {
    // lifting with nothing picked acts on the region selected on the map
    const regions = z.regions.length ? z.regions : action === "clear" && ctx.selected() !== null ? [ctx.selected()] : [];
    const request = zoneRequest({
      action, regions, time: parseYear(container.querySelector("#zone-time")?.value, Math.round(ctx.time())),
      strength: z.strength, until: parseYear(z.until, null), label: z.label,
    });
    if (request.error) { ctx.toast(request.error, "error"); return; }
    const json = request.body;
    const verb = action === "clear" ? "Lift the dead zone over" : "Declare a dead zone over";
    const shown = regions.map((r) => ctx.regionName(r)).slice(0, 4).join(", ") + (regions.length > 4 ? ` and ${regions.length - 4} more` : "");
    if (!window.confirm(`${verb} ${shown} in ${formatYear(json.time)} and run everything after it again? Your pinned events stay.`)) return;
    const result = await ctx.guard(() => ctx.api(`/planets/${ctx.summary().slug}/zones`, { method: "POST", json }));
    if (!result) return;
    z.regions = [];
    z.on = false;
    await ctx.guard(ctx.reload);
    ctx.toast(result.edit_warnings?.length
      ? `Done, but ${result.edit_warnings.length} pinned event(s) could no longer happen (see the log).`
      : action === "clear" ? "The dead zone is lifted. The future was run again." : "The zone is declared. The future was run again from there.");
  };
  container.replaceChildren(
    h("p", { className: "muted" }, "Make land hard (or impossible) to live on from a year: a wasteland, a plague land, a barrier that cuts a realm in two. Only the future changes; terrain and regions stay as they are."),
    h("div", { className: "filters" },
      h("button", { type: "button", id: "zone-pick", "aria-pressed": String(z.on), onclick: () => { z.on = !z.on; ctx.redraw(); } }, z.on ? "Stop picking regions" : "Pick regions on the map"),
      h("button", { type: "button", onclick: () => { z.regions = []; ctx.redraw(); } }, "Clear picks")),
    status,
    h("label", {}, "Strength", strength),
    strengthNote,
    h("label", { className: "inline" }, "From year", h("input", { id: "zone-time", type: "number", step: "any", value: String(z.time ?? Math.round(ctx.time())), style: "width:6rem", oninput: (e) => { z.time = parseYear(e.target.value, null); } })),
    h("label", { className: "inline" }, "Until (blank = for ever)", h("input", { id: "zone-until", type: "number", step: "any", value: z.until, style: "width:6rem", oninput: (e) => { z.until = e.target.value; } })),
    h("label", {}, "Name (optional)", h("input", { id: "zone-label", type: "text", maxlength: "120", value: z.label, oninput: (e) => { z.label = e.target.value; } })),
    h("div", { className: "buttons left" },
      h("button", { type: "button", id: "zone-apply", className: "primary", disabled: z.regions.length === 0, onclick: () => send("paint") }, "Declare the dead zone"),
      h("button", { type: "button", id: "zone-lift", title: "Lifts the dead zone over the picked regions, or over the region selected on the map", onclick: () => send("clear") }, "Lift a dead zone")),
  );
}
