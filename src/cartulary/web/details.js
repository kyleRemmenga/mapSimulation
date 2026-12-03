// A people's Details page, shared by the flat page (Details tab) and the planet page (dialog):
// relationships, places, culture, faith, tales, rulers, wars and key events, built from
// `GET .../peoples/{id}/details`. The wording comes from the `describe*` helpers in lib.js.
import {
  describeCulture, describeCultureStep, describeFaith, describeFaithStep, describePlace, describeRelation,
  describeFigure, describeRuler, describeSpell, describeWar, formatYear,
} from "./lib.js";
import { h, section, setChildren } from "./dom.js";

/**
 * Fills `panel` with the page for `detail`; `status` is the line under the name. `ctx`:
 * - `nameOf(id)`, `regionName(n)`, `link(id, name)` (a button that opens that people), `eventRow(event)`;
 * - `foldPrefix` (fold ids are `<prefix>-relations` and so on, so each page keeps its own fold memory);
 * - optional: `headExtra` (nodes after the status), `mythClass`, and `extras`, an object of functions
 *   returning a node or null to add to a card: `place(place)`, `war(war)`, `culture(culture)`, `faith(faith)`.
 */
export function renderPeopleDetails(panel, detail, person, status, ctx) {
  const { nameOf, regionName, link, eventRow, foldPrefix } = ctx;
  const extras = ctx.extras ?? {};
  const head = [
    h("h3", {}, h("span", { className: "swatch", style: `background:${person.color}` }), ` ${person.name}`),
    h("p", { className: "muted" }, status),
    ...(ctx.headExtra ?? []),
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
        extras.place?.(place));
    });
  };
  const steps = (list) => list.map((step) => h("div", { className: "relation" },
    h("strong", {}, step.title), h("span", { className: "stats" }, step.span), step.note ? h("span", { className: "stats" }, step.note) : null));
  const rulerRow = (ruler) => {
    const { title, span, note, deeds } = describeRuler(ruler);
    return h("div", { className: "relation" }, h("strong", {}, title), h("span", { className: "stats" }, span),
      note ? h("span", { className: "stats" }, note) : null,
      ...deeds.map((deed) => h("span", { className: "stats" }, deed)));
  };
  const warCard = (war) => {
    const { title, status: kind, lines } = describeWar(war, person.id, nameOf, regionName);
    return h("div", { className: `relation war-${kind}` }, h("strong", {}, title), ...lines.map((line) => h("span", { className: "stats" }, line)),
      extras.war?.(war));
  };

  setChildren(panel,
    ...head,
    section(`${foldPrefix}-relations`, "Relationships now", [
      ...(current.length ? current.map(relationRow) : [h("p", { className: "muted" }, "No wars, treaties or trade routes at this moment.")]),
      past.length ? h("details", {}, h("summary", {}, `Past dealings (${past.length})`), ...past.map(relationRow)) : null,
    ], { count: current.length }),
    section(`${foldPrefix}-places`, "Places", [
      ...(places.held.length
        ? [h("p", { className: "muted" }, `Holds ${places.held.length} named place${places.held.length === 1 ? "" : "s"}; founded ${places.founded.length} in all.`), ...placeRows(places.held)]
        : [h("p", { className: "muted" }, "Holds no named places.")]),
      places.ruins.length ? h("details", {}, h("summary", {}, `Ruins in its lands or of its making (${places.ruins.length})`), ...placeRows(places.ruins)) : null,
    ], { count: places.held.length }),
    section(`${foldPrefix}-culture`, "Culture", [
      h("strong", {}, culture.title),
      extras.culture?.(detail.culture),
      ...culture.lines.map((line) => h("p", { className: "muted" }, line)),
      cultureSteps.length > 1 ? h("details", {}, h("summary", {}, `Cultural history (${cultureSteps.length} steps)`), ...steps(cultureSteps)) : null,
    ]),
    section(`${foldPrefix}-faith`, "Faith", [
      h("strong", {}, faith.title),
      extras.faith?.(detail.faith),
      ...faith.lines.map((line) => h("p", { className: "muted" }, line)),
      faithSteps.length > 1 ? h("details", {}, h("summary", {}, `Religious history (${faithSteps.length} steps)`), ...steps(faithSteps)) : null,
    ]),
    myths.length ? section(`${foldPrefix}-myths`, "Tales", myths.map((m) =>
      h("div", { className: "relation" }, h("strong", {}, m.war), h("span", { className: "stats" }, formatYear(m.year)), h("p", { className: `muted${ctx.mythClass ? ` ${ctx.mythClass}` : ""}` }, m.text))),
    { open: false, count: myths.length }) : null,
    section(`${foldPrefix}-rulers`, "Rulers", rulers.length ? [...rulers].reverse().map(rulerRow) : [h("p", { className: "muted" }, "No rulers are recorded.")], { open: false, count: rulers.length }),
    section(`${foldPrefix}-wars`, "Wars", (detail.wars ?? []).length ? detail.wars.map(warCard) : [h("p", { className: "muted" }, "No wars yet.")], { open: false, count: (detail.wars ?? []).length }),
    section(`${foldPrefix}-events`, "Key events", (detail.key_events ?? []).length ? detail.key_events.map(eventRow) : [h("p", { className: "muted" }, "Nothing notable yet.")], { open: false, count: (detail.key_events ?? []).length }),
  );
}

/**
 * Fills `panel` with the notable people and the vassal ties from `GET .../notable`. `ctx`:
 * `nameOf(id)`, `link(id, name)` (a button that opens that people) and `foldPrefix`.
 */
export function renderNotable(panel, data, ctx) {
  const { nameOf, link, foldPrefix } = ctx;
  const figures = (data.figures ?? []).map((f) => ({ f, ...describeFigure(f, nameOf) }));
  const ties = data.vassalage?.ties ?? [];
  const spells = (data.vassalage?.spells ?? []).map((sp) => ({ sp, ...describeSpell(sp, nameOf) }));
  const past = spells.filter((s) => !s.standing).reverse();
  const figureRow = (d) => h("div", { className: "relation" },
    h("strong", {}, d.title),
    h("span", { className: "stats" }, link(d.f.people, d.people), ` · ${d.span}${d.reigning ? " (reigning)" : ""}`),
    d.note ? h("span", { className: "stats" }, d.note) : null,
    d.renown ? h("span", { className: "stats" }, d.renown) : null,
    ...d.deeds.map((deed) => h("span", { className: "stats" }, deed)));
  const tieRow = (tie) => h("div", { className: "relation" },
    h("strong", {}, link(tie.vassal, nameOf(tie.vassal)), " is vassal of ", link(tie.suzerain, nameOf(tie.suzerain))),
    h("span", { className: "stats" }, `Since ${formatYear(tie.since)}`));
  const spellRow = (d) => h("div", { className: "relation" },
    h("strong", {}, d.title), h("span", { className: "stats" }, d.span), h("span", { className: "stats" }, d.note));
  setChildren(panel,
    h("p", { className: "muted" }, `Standing at ${formatYear(data.time)}; everything up to then.`),
    section(`${foldPrefix}-figures`, "Key figures",
      figures.length ? figures.map(figureRow) : [h("p", { className: "muted" }, "No key figures yet. A ruler may be one when the rules allow it, or the DM can crown one.")],
      { open: true, count: figures.length }),
    section(`${foldPrefix}-ties`, "Vassal ties now",
      ties.length ? ties.map(tieRow) : [h("p", { className: "muted" }, "No one is a vassal at this year.")],
      { open: true, count: ties.length }),
    section(`${foldPrefix}-spells`, "Past vassalages",
      past.length ? past.map(spellRow) : [h("p", { className: "muted" }, "None have ended yet.")],
      { count: past.length }));
}
