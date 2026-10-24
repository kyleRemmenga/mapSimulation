// DOM helpers shared by the flat page (main.js) and the planet page (planet*.js). Children that are
// null, undefined or false are skipped (never shown as the text "null"); strings become text nodes,
// never markup, so server text can only ever be inserted as text.

/**
 * Tiny element builder: h("button", {className: "x", onclick: fn}, "text", child...). Null,
 * undefined and false props are skipped; `on*` function props become listeners; other props are set
 * as properties when the element has one of that name (value, checked, open, style...), else as
 * attributes (`true` gives an empty attribute).
 */
export function h(tag, props = {}, ...children) {
  const el = document.createElement(tag);
  for (const [key, value] of Object.entries(props)) {
    if (value === undefined || value === null || value === false) continue;
    if (key.startsWith("on") && typeof value === "function") el.addEventListener(key.slice(2).toLowerCase(), value);
    else if (key === "className") el.className = value;
    else if (key in el && key !== "list") el[key] = value;
    else el.setAttribute(key, value === true ? "" : value);
  }
  for (const child of children.flat()) {
    if (child === null || child === undefined || child === false) continue;
    el.append(child instanceof Node ? child : document.createTextNode(String(child)));
  }
  return el;
}

/** `parent.replaceChildren(...)` that skips null, undefined and false instead of writing "null". */
export function setChildren(parent, ...children) {
  parent.replaceChildren(...children.flat().filter((c) => c !== null && c !== undefined && c !== false));
}

const foldMemory = new Map(); // (folds keep their state for the page even if storage is unavailable)

/** Whether the fold `id` was left open (`fallback` if never toggled or storage is unavailable). */
export function readFold(id, fallback) {
  try {
    const stored = localStorage.getItem(`fold:${id}`);
    if (stored !== null) return stored === "1";
  } catch { /* storage unavailable */ }
  return foldMemory.has(id) ? foldMemory.get(id) : fallback;
}

/**
 * A foldable section: a native `<details>` whose summary is the heading (with a count when given).
 * Whether it is open is remembered per `id`. `children` may contain null (skipped).
 */
export function section(id, title, children, { open = true, count = null } = {}) {
  const el = h("details", { className: "fold", open: readFold(id, open), "data-fold": id },
    h("summary", {}, h("h3", {}, title), count === null ? null : h("span", { className: "count" }, String(count))),
    h("div", { className: "fold-body" }, ...children));
  el.addEventListener("toggle", () => {
    foldMemory.set(id, el.open);
    try { localStorage.setItem(`fold:${id}`, el.open ? "1" : "0"); } catch { /* storage unavailable */ }
  });
  return el;
}
