// A people's page on the planet: relationships, places, culture, faith, tales, rulers, wars and key
// events, built from `GET /planets/{slug}/peoples/{id}/details`. The wording comes from the shared
// `describe*` helpers in lib.js, so a planet's page reads exactly like a flat map's.
import {
  describeCulture, describeCultureStep, describeFaith, describeFaithStep, describePlace, describeRelation,
  describeRuler, describeWar, formatYear,
} from "./lib.js";
import { h, section, setChildren } from "./planet_dom.js";

/**
 * Fills `panel` with the page for `detail`. `ctx`: `nameOf(id)`, `regionName(n)`, `openPeople(id)`,
 * `showRegion(n)` and `textOf(event)`.
 */
export function renderPeopleDetails(panel, detail, person, status, ctx) {
  const { nameOf, regionName, openPeople, showRegion } = ctx;
  const head = [
    h("h3", {}, h("span", { className: "swatch", style: `background:${person.color}` }), ` ${person.name}`),
    h("p", { className: "muted" }, status),
  ];
  const rulers = detail.rulers ?? [];
  const places = detail.places ?? { held: [], ruins: [], founded: [] };
  const culture = describeCulture(detail.culture, nameOf);
  const cultureSteps = (detail.culture_history ?? []).map(describeCultureStep);
  const faith = describeFaith(detail.faith, nameOf);
  const faithSteps = (detail.faith_history ?? []).map(describeFaithStep);
  const myths = detail.myths ?? [];
  if (detail.epithet) head.splice(1, 0, h("p", { className: "epithet", title: `Because it ${detail.epithet.because}` }, `Known as ${detail.epithet.epithet}`));
  const reigning = rulers.find((r) => r.end === null || r.end === undefined);
  if (reigning) head.splice(2, 0, h("p", {}, `Ruled by ${reigning.title} since ${formatYear(reigning.start)}.`));

  const link = (id, name) => h("button", { type: "button", className: "link", onclick: () => openPeople(id) }, name);
  const described = (detail.relations ?? []).map((rel) => {
    const other = rel.a === person.id ? rel.b : rel.a;
    return { rel, other, ...describeRelation(rel, nameOf) };
  });
  const current = described.filter((d) => d.rel.at_war || d.rel.allied || d.rel.trading || d.rel.suzerain);
  const past = described.filter((d) => !current.includes(d));
  const relationRow = (d) => h("div", { className: "relation" },
    h("strong", {}, link(d.other, nameOf(d.other))),
    h("span", { className: "stats" }, d.status),
    d.war ? h("span", { className: "stats" }, `The ${d.war}`) : null,
    d.kin ? h("span", { className: "stats" }, d.kin) : null,
    d.faith ? h("span", { className: "stats" }, d.faith) : null,
    h("span", { className: "stats" }, d.history.join(" · ") || "—"));
  const placeRows = (list) => {
    if (!list.length) return [h("p", { className: "muted" }, "No named places.")];
    return [...list].sort((a, b) => Number(a.fell != null) - Number(b.fell != null)).map((place) => {
      const { title, status: kind, lines } = describePlace(place, regionName);
      return h("div", { className: `relation place-${kind}` },
        h("strong", { className: kind === "ruin" ? "dead" : "" }, title),
        ...lines.map((line) => h("span", { className: "stats" }, line)),
        h("button", { type: "button", className: "small", onclick: () => showRegion(place.region) }, "Show"));
    });
  };
  const steps = (list) => list.map((step) => h("div", { className: "relation" },
    h("strong", {}, step.title), h("span", { className: "stats" }, step.span), step.note ? h("span", { className: "stats" }, step.note) : null));
  const rulerRow = (ruler) => {
    const { title, span, note } = describeRuler(ruler);
    return h("div", { className: "relation" }, h("strong", {}, title), h("span", { className: "stats" }, span),
      note ? h("span", { className: "stats" }, note) : null);
  };
  const warCard = (war) => {
    const { title, status: kind, lines } = describeWar(war, person.id, nameOf, regionName);
    return h("div", { className: `relation war-${kind}` }, h("strong", {}, title), ...lines.map((line) => h("span", { className: "stats" }, line)));
  };
  const eventRow = (e) => h("div", { className: "relation" },
    h("span", { className: "stats" }, formatYear(e.time)), h("span", {}, e.rendered ?? ctx.textOf(e)));

  setChildren(panel,
    ...head,
    section("pd-relations", "Relationships now", [
      ...(current.length ? current.map(relationRow) : [h("p", { className: "muted" }, "No wars, treaties or trade routes at this moment.")]),
      past.length ? h("details", {}, h("summary", {}, `Past dealings (${past.length})`), ...past.map(relationRow)) : null,
    ], { count: current.length }),
    section("pd-places", "Places", [
      ...(places.held.length
        ? [h("p", { className: "muted" }, `Holds ${places.held.length} named place${places.held.length === 1 ? "" : "s"}; founded ${places.founded.length} in all.`), ...placeRows(places.held)]
        : [h("p", { className: "muted" }, "Holds no named places.")]),
      places.ruins.length ? h("details", {}, h("summary", {}, `Ruins in its lands or of its making (${places.ruins.length})`), ...placeRows(places.ruins)) : null,
    ], { count: places.held.length }),
    section("pd-culture", "Culture", [
      h("strong", {}, culture.title),
      ...culture.lines.map((line) => h("p", { className: "muted" }, line)),
      cultureSteps.length > 1 ? h("details", {}, h("summary", {}, `Cultural history (${cultureSteps.length} steps)`), ...steps(cultureSteps)) : null,
    ]),
    section("pd-faith", "Faith", [
      h("strong", {}, faith.title),
      ...faith.lines.map((line) => h("p", { className: "muted" }, line)),
      faithSteps.length > 1 ? h("details", {}, h("summary", {}, `Religious history (${faithSteps.length} steps)`), ...steps(faithSteps)) : null,
    ]),
    myths.length ? section("pd-myths", "Tales", myths.map((m) =>
      h("div", { className: "relation" }, h("strong", {}, m.war), h("span", { className: "stats" }, formatYear(m.year)), h("p", { className: "muted" }, m.text))),
    { open: false, count: myths.length }) : null,
    section("pd-rulers", "Rulers", rulers.length ? [...rulers].reverse().map(rulerRow) : [h("p", { className: "muted" }, "No rulers are recorded.")], { open: false, count: rulers.length }),
    section("pd-wars", "Wars", (detail.wars ?? []).length ? detail.wars.map(warCard) : [h("p", { className: "muted" }, "No wars yet.")], { open: false, count: (detail.wars ?? []).length }),
    section("pd-events", "Key events", (detail.key_events ?? []).length ? detail.key_events.map(eventRow) : [h("p", { className: "muted" }, "Nothing notable yet.")], { open: false, count: (detail.key_events ?? []).length }),
  );
}
