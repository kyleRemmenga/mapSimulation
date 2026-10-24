import test from "node:test";
import assert from "node:assert/strict";

// A just-enough DOM: elements with children, attributes, properties and listeners.
class FakeNode {}
class FakeText extends FakeNode {
  constructor(text) { super(); this.text = text; }
}
class FakeElement extends FakeNode {
  constructor(tag) {
    super();
    this.tag = tag; this.children = []; this.attrs = {}; this.listeners = {}; this.className = ""; this.title = "";
  }
  append(...kids) { this.children.push(...kids); }
  replaceChildren(...kids) { this.children = kids; }
  setAttribute(k, v) { this.attrs[k] = v; }
  addEventListener(name, fn) { this.listeners[name] = fn; }
}
globalThis.Node = FakeNode;
globalThis.document = { createElement: (tag) => new FakeElement(tag), createTextNode: (t) => new FakeText(t) };

const { h, setChildren } = await import("../../src/cartulary/web/dom.js");

test("h skips null, undefined and false children and props, and never writes the text 'null'", () => {
  const el = h("div", { title: null, hidden: false, className: "a" }, "x", null, undefined, false, ["y", null], 3);
  assert.deepEqual(el.children.map((c) => c.text), ["x", "y", "3"]);
  assert.equal(el.className, "a");
  assert.equal(el.title, "");
  assert.deepEqual(el.attrs, {});
});

test("h sets known properties directly, others as attributes, and true as an empty attribute", () => {
  const el = h("div", { title: "t", "data-fold": "k", flag: true, role: "x" });
  assert.equal(el.title, "t");
  assert.equal(el.attrs["data-fold"], "k");
  assert.equal(el.attrs.flag, "");
});

test("h lowercases listener names and ignores non-function on* props", () => {
  const fn = () => {};
  const el = h("button", { onClick: fn, onclick: fn, onfoo: "no" });
  assert.equal(el.listeners.click, fn);
  assert.deepEqual(Object.keys(el.listeners), ["click"]);
  assert.equal(el.attrs.onfoo, "no");
});

test("h appends nodes as they are and strings as text", () => {
  const child = h("span");
  const el = h("p", {}, child, "<b>hi</b>");
  assert.equal(el.children[0], child);
  assert.equal(el.children[1].text, "<b>hi</b>");
});

test("setChildren skips null, undefined and false", () => {
  const parent = h("div");
  const kid = h("i");
  setChildren(parent, kid, null, [undefined, false, kid]);
  assert.equal(parent.children.length, 2);
});
