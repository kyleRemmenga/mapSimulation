// A tiny element builder shared by the planet page's modules. Children that are null, undefined or
// false are skipped (never shown as the text "null"); strings become text nodes, never markup.
export function h(tag, props = {}, ...children) {
  const el = document.createElement(tag);
  for (const [key, value] of Object.entries(props)) {
    if (key === "className") el.className = value;
    else if (key.startsWith("on")) el.addEventListener(key.slice(2).toLowerCase(), value);
    else if (value !== false && value !== null && value !== undefined) el.setAttribute(key, value === true ? "" : value);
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

function readFold(id, fallback) {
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
