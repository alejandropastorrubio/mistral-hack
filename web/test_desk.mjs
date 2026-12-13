// The Desk, the ⌘K palette, the /live API client and the Desk ↔ Chamber routing, run against the real
// index.html in a small DOM. Zero dependencies: node:test + vm, like test_i18n.mjs.
//
//   node --test web/test_desk.mjs
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { inspect } from "node:util";
import test from "node:test";
import vm from "node:vm";

const read = (file) => readFileSync(new URL(`./${file}`, import.meta.url), "utf8");
const INDEX = read("index.html");
const SCRIPTS = Object.fromEntries(["i18n.js", "api.js", "desk.js", "palette.js", "app.js"].map((f) => [f, read(f)]));
await import("./i18n.js");
const EN = globalThis.I18N.STRINGS.en;
const fill = (key, vars = {}) => EN[key].replace(/\{(\w+)\}/g, (_, k) => String(vars[k]));

// ================================================================== a small DOM
const VOID = new Set(["area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr"]);
const RAW = new Set(["script", "style", "textarea", "title"]);
const ENTITIES = { amp: "&", lt: "<", gt: ">", quot: '"', apos: "'", nbsp: " ", times: "×", hellip: "…", mdash: "—", ndash: "–", middot: "·", rarr: "→", larr: "←", copy: "©" };
const decode = (s) => s.replace(/&(#x[0-9a-f]+|#\d+|[a-z]+);/gi, (m, e) => {
  if (e[0] === "#") return String.fromCodePoint(e[1].toLowerCase() === "x" ? parseInt(e.slice(2), 16) : parseInt(e.slice(1), 10));
  return ENTITIES[e.toLowerCase()] ?? m;
});
const escText = (s) => s.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
const escAttr = (s) => s.replace(/&/g, "&amp;").replace(/"/g, "&quot;");
const kebab = (k) => k.replace(/[A-Z]/g, (c) => `-${c.toLowerCase()}`);
const camel = (k) => k.replace(/-([a-z])/g, (_, c) => c.toUpperCase());

// ------------------------------------------------------------------ selectors: tag #id .class [attr op value] :not() :scope, " " and ">"
function splitTop(text, sep) {
  const out = [];
  let depth = 0, quote = null, cur = "";
  for (const ch of text) {
    if (quote) { cur += ch; if (ch === quote) quote = null; continue; }
    if (ch === '"' || ch === "'") quote = ch;
    else if (ch === "(" || ch === "[") depth++;
    else if (ch === ")" || ch === "]") depth--;
    if (depth === 0 && sep(ch)) { out.push(cur); cur = ""; continue; }
    cur += ch;
  }
  out.push(cur);
  return out;
}
function parseCompound(text) {
  const c = { tag: null, id: null, classes: [], attrs: [], nots: [], scope: false };
  let i = 0;
  const ident = () => { const m = /^[\w-]+/.exec(text.slice(i)); if (!m) throw new Error(`bad selector ${text}`); i += m[0].length; return m[0]; };
  while (i < text.length) {
    const ch = text[i];
    if (ch === "*") i++;
    else if (ch === "#") { i++; c.id = ident(); }
    else if (ch === ".") { i++; c.classes.push(ident()); }
    else if (ch === "[") {
      let end = i + 1, quote = null;
      for (; end < text.length; end++) {
        const x = text[end];
        if (quote) { if (x === quote) quote = null; } else if (x === '"' || x === "'") quote = x; else if (x === "]") break;
      }
      const m = /^\s*([\w-]+)\s*(?:([~^$*|]?=)\s*(?:"([^"]*)"|'([^']*)'|([^\]\s]+)))?\s*$/.exec(text.slice(i + 1, end));
      if (!m) throw new Error(`bad attribute selector ${text}`);
      c.attrs.push({ name: m[1].toLowerCase(), op: m[2] || null, value: m[3] ?? m[4] ?? m[5] ?? null });
      i = end + 1;
    } else if (text.startsWith(":not(", i)) {
      let depth = 1, j = i + 5;
      while (depth) { if (text[j] === "(") depth++; else if (text[j] === ")") depth--; j++; }
      c.nots.push(parseList(text.slice(i + 5, j - 1)));
      i = j;
    } else if (text.startsWith(":scope", i)) { c.scope = true; i += 6; }
    else c.tag = ident().toLowerCase();
  }
  return c;
}
function parseComplex(text) {
  const tokens = splitTop(text.trim().replace(/\s*>\s*/g, " > "), (ch) => ch === " ").filter(Boolean);
  const parts = [];
  for (let i = 0; i < tokens.length; i++) {
    if (tokens[i] === ">") { parts.push(">"); continue; }
    if (parts.length && typeof parts.at(-1) !== "string") parts.push(" ");
    parts.push(parseCompound(tokens[i]));
  }
  return parts;
}
const selectorCache = new Map();
function parseList(text) {
  if (!selectorCache.has(text)) selectorCache.set(text, splitTop(text, (ch) => ch === ",").map(parseComplex));
  return selectorCache.get(text);
}
function matchCompound(el, c, scope) {
  if (c.tag && el.localName !== c.tag) return false;
  if (c.id && el.getAttribute("id") !== c.id) return false;
  if (c.scope && el !== scope) return false;
  for (const cls of c.classes) if (!el.classList.contains(cls)) return false;
  for (const a of c.attrs) {
    const v = el.getAttribute(a.name);
    if (v === null) return false;
    if (a.op === "=" && v !== a.value) return false;
    if (a.op === "^=" && !v.startsWith(a.value)) return false;
    if (a.op === "$=" && !v.endsWith(a.value)) return false;
    if (a.op === "*=" && !v.includes(a.value)) return false;
    if (a.op === "~=" && !v.split(/\s+/).includes(a.value)) return false;
  }
  for (const list of c.nots) if (matchList(el, list, scope)) return false;
  return true;
}
function matchParts(el, parts, i, scope) {
  if (!el || el.nodeType !== 1 || !matchCompound(el, parts[i], scope)) return false;
  if (i === 0) return true;
  const comb = parts[i - 1];
  if (comb === ">") return matchParts(el.parentElement, parts, i - 2, scope);
  for (let p = el.parentElement; p; p = p.parentElement) if (matchParts(p, parts, i - 2, scope)) return true;
  return false;
}
const matchList = (el, list, scope) => list.some((parts) => matchParts(el, parts, parts.length - 1, scope));

// ------------------------------------------------------------------ nodes
class Node {
  constructor(doc) { this.ownerDocument = doc; this.parentNode = null; this.childNodes = []; }
  get parentElement() { return this.parentNode?.nodeType === 1 ? this.parentNode : null; }
  get isConnected() { let n = this; while (n.parentNode) n = n.parentNode; return n === this.ownerDocument; }
  get firstChild() { return this.childNodes[0] || null; }
  get lastChild() { return this.childNodes.at(-1) || null; }
  get children() { return this.childNodes.filter((n) => n.nodeType === 1); }
  get firstElementChild() { return this.children[0] || null; }
  get lastElementChild() { return this.children.at(-1) || null; }
  get nextElementSibling() { const s = this.parentNode?.children || []; return s[s.indexOf(this) + 1] || null; }
  remove() { if (this.parentNode) { const list = this.parentNode.childNodes; list.splice(list.indexOf(this), 1); this.parentNode = null; } }
  adopt(nodes) {
    return nodes.flatMap((n) => {
      if (typeof n === "string") return [new Text(this.ownerDocument, n)];
      if (n.nodeType === 11) { const kids = n.childNodes.slice(); kids.forEach((k) => k.remove()); return kids; }
      n.remove();
      return [n];
    });
  }
  insertAt(index, nodes) { const list = this.adopt(nodes); list.forEach((n) => { n.parentNode = this; }); this.childNodes.splice(index, 0, ...list); }
  append(...nodes) { this.insertAt(this.childNodes.length, nodes); }
  prepend(...nodes) { this.insertAt(0, nodes); }
  appendChild(node) { this.append(node); return node; }
  insertBefore(node, ref) { const i = ref ? this.childNodes.indexOf(ref) : -1; this.insertAt(i < 0 ? this.childNodes.length : i, [node]); return node; }
  replaceChildren(...nodes) { this.childNodes.slice().forEach((n) => n.remove()); this.append(...nodes); }
  contains(node) { for (let n = node; n; n = n.parentNode) if (n === this) return true; return false; }
  get textContent() { return this.childNodes.map((n) => n.textContent).join(""); }
  set textContent(value) { this.replaceChildren(...(String(value ?? "") ? [String(value)] : [])); }
  *descendants() { for (const n of this.childNodes) if (n.nodeType === 1) { yield n; yield* n.descendants(); } }
  querySelectorAll(selector) { const list = parseList(selector); return [...this.descendants()].filter((el) => matchList(el, list, this)); }
  querySelector(selector) { const list = parseList(selector); for (const el of this.descendants()) if (matchList(el, list, this)) return el; return null; }
}
class Text extends Node {
  constructor(doc, data) { super(doc); this.nodeType = 3; this.data = String(data); }
  get textContent() { return this.data; }
  set textContent(value) { this.data = String(value); }
}
class Fragment extends Node { constructor(doc) { super(doc); this.nodeType = 11; } }

class Element extends Node {
  constructor(doc, tag) {
    super(doc);
    this.nodeType = 1;
    this.localName = tag.toLowerCase();
    this.tagName = tag.toUpperCase();
    this.attrs = new Map();
    this.listeners = [];
    this.style = { setProperty: () => {}, removeProperty: () => {} };
    if (["video", "audio"].includes(this.localName)) Object.assign(this, { paused: true, currentTime: 0, duration: NaN, readyState: 0, seeking: false, playbackRate: 1 });
  }
  // assertion diffs print a short tag instead of walking the whole (cyclic) tree
  [inspect.custom]() { return `<${this.localName}${this.id ? `#${this.id}` : ""}${this.className ? `.${this.className.split(/\s+/).join(".")}` : ""}>`; }
  getAttribute(name) { return this.attrs.has(name.toLowerCase()) ? this.attrs.get(name.toLowerCase()) : null; }
  setAttribute(name, value) { this.attrs.set(name.toLowerCase(), String(value)); }
  removeAttribute(name) { this.attrs.delete(name.toLowerCase()); }
  hasAttribute(name) { return this.attrs.has(name.toLowerCase()); }
  toggleAttribute(name, force) { const on = force ?? !this.hasAttribute(name); on ? this.setAttribute(name, "") : this.removeAttribute(name); return on; }
  get id() { return this.getAttribute("id") || ""; }
  set id(v) { this.setAttribute("id", v); }
  get className() { return this.getAttribute("class") || ""; }
  set className(v) { this.setAttribute("class", v); }
  get hidden() { return this.hasAttribute("hidden"); }
  set hidden(v) { this.toggleAttribute("hidden", !!v); }
  get disabled() { return this.hasAttribute("disabled"); }
  set disabled(v) { this.toggleAttribute("disabled", !!v); }
  get tabIndex() { return Number(this.getAttribute("tabindex") ?? (["a", "button", "input", "select", "textarea"].includes(this.localName) ? 0 : -1)); }
  set tabIndex(v) { this.setAttribute("tabindex", v); }
  get checked() { return this._checked ?? this.hasAttribute("checked"); }
  set checked(v) { this._checked = !!v; }
  get options() { return this.querySelectorAll("option"); }
  get value() {
    if (this._value !== undefined) return this._value;
    if (this.localName === "textarea") return this.textContent;
    if (this.localName === "select") {
      const opts = this.options;
      const pick = opts.find((o) => o.hasAttribute("selected")) || opts[0];
      return pick ? pick.value : "";
    }
    return this.getAttribute("value") ?? (this.localName === "option" ? this.textContent : "");
  }
  set value(v) { this._value = String(v ?? ""); }
  get classList() {
    const el = this;
    const get = () => el.className.split(/\s+/).filter(Boolean);
    const set = (list) => el.setAttribute("class", [...new Set(list)].join(" "));
    return {
      add: (...names) => set([...get(), ...names]),
      remove: (...names) => set(get().filter((n) => !names.includes(n))),
      contains: (name) => get().includes(name),
      toggle(name, force) { const on = force === undefined ? !get().includes(name) : !!force; on ? this.add(name) : this.remove(name); return on; },
    };
  }
  get dataset() {
    const el = this;
    return new Proxy({}, {
      get: (_, k) => (typeof k === "string" ? el.getAttribute(`data-${kebab(k)}`) ?? undefined : undefined),
      set: (_, k, v) => { el.setAttribute(`data-${kebab(k)}`, v); return true; },
      deleteProperty: (_, k) => { el.removeAttribute(`data-${kebab(k)}`); return true; },
      has: (_, k) => el.hasAttribute(`data-${kebab(k)}`),
      ownKeys: () => [...el.attrs.keys()].filter((k) => k.startsWith("data-")).map((k) => camel(k.slice(5))),
      getOwnPropertyDescriptor: (_, k) => (el.hasAttribute(`data-${kebab(k)}`) ? { enumerable: true, configurable: true, value: el.getAttribute(`data-${kebab(k)}`) } : undefined),
    });
  }
  get innerHTML() { return this.childNodes.map(serialize).join(""); }
  set innerHTML(html) { this.replaceChildren(); this.append(...parseHTML(String(html ?? ""), this.ownerDocument)); }
  get outerHTML() { return serialize(this); }
  insertAdjacentHTML(position, html) {
    const nodes = parseHTML(html, this.ownerDocument);
    if (position === "beforeend") this.append(...nodes);
    else if (position === "afterbegin") this.prepend(...nodes);
    else if (position === "beforebegin") this.parentNode.insertAt(this.parentNode.childNodes.indexOf(this), nodes);
    else this.parentNode.insertAt(this.parentNode.childNodes.indexOf(this) + 1, nodes);
  }
  matches(selector) { return matchList(this, parseList(selector), null); }
  closest(selector) { const list = parseList(selector); for (let el = this; el?.nodeType === 1; el = el.parentNode) if (matchList(el, list, null)) return el; return null; }
  addEventListener(type, fn, opts) { if (fn) this.listeners.push({ type, fn, capture: opts === true || !!opts?.capture, once: !!opts?.once }); }
  removeEventListener(type, fn) { this.listeners = this.listeners.filter((l) => l.type !== type || l.fn !== fn); }
  dispatchEvent(ev) { return dispatch(this, ev); }
  click() { fire(this, "click"); }
  focus() { this.ownerDocument.activeElement = this; }
  blur() { if (this.ownerDocument.activeElement === this) this.ownerDocument.activeElement = this.ownerDocument.body; }
  select() {}
  scrollIntoView() {}
  getBoundingClientRect() { return { top: 0, left: 0, right: 0, bottom: 0, width: 0, height: 0 }; }
  get offsetParent() { for (let el = this; el?.nodeType === 1; el = el.parentNode) if (el.hidden) return null; return this.ownerDocument.body; }
  // media and canvas
  async play() { this.paused = false; fire(this, "play"); }
  pause() { if (!this.paused) { this.paused = true; fire(this, "pause"); } }
  load() {}
  canPlayType() { return "maybe"; }
  getContext() { return { drawImage() {}, clearRect() {}, fillRect() {}, beginPath() {}, moveTo() {}, lineTo() {}, stroke() {}, fill() {}, arc() {}, getImageData: () => ({ data: new Uint8ClampedArray(4) }) }; }
  toDataURL() { return "data:image/jpeg;base64,AA=="; }
}
function serialize(node) {
  if (node.nodeType === 3) return node.parentNode && RAW.has(node.parentNode.localName) && node.parentNode.localName !== "textarea" ? node.data : escText(node.data);
  const attrs = [...node.attrs].map(([k, v]) => (v === "" ? ` ${k}` : ` ${k}="${escAttr(v)}"`)).join("");
  if (VOID.has(node.localName)) return `<${node.localName}${attrs}>`;
  return `<${node.localName}${attrs}>${node.childNodes.map(serialize).join("")}</${node.localName}>`;
}
function parseHTML(html, doc) {
  const root = new Fragment(doc);
  const stack = [root];
  const top = () => stack.at(-1);
  let i = 0;
  while (i < html.length) {
    if (html.startsWith("<!--", i)) { const end = html.indexOf("-->", i); i = end < 0 ? html.length : end + 3; continue; }
    if (html.startsWith("<!", i)) { i = html.indexOf(">", i) + 1; continue; }
    if (html[i] === "<" && html[i + 1] === "/") {
      const end = html.indexOf(">", i);
      const name = html.slice(i + 2, end).trim().toLowerCase();
      const at = stack.map((n) => n.localName).lastIndexOf(name);
      if (at > 0) stack.length = at;
      i = end + 1;
      continue;
    }
    if (html[i] === "<" && /[a-z]/i.test(html[i + 1] || "")) {
      let j = i + 1, quote = null;
      for (; j < html.length; j++) {
        const ch = html[j];
        if (quote) { if (ch === quote) quote = null; } else if (ch === '"' || ch === "'") quote = ch; else if (ch === ">") break;
      }
      const inner = html.slice(i + 1, j);
      i = j + 1;
      const name = /^[\w-]+/.exec(inner)[0];
      const tag = name.toLowerCase();
      const el = new Element(doc, tag);
      const attrRe = /([^\s"'>/=]+)(?:\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+)))?/g;
      const rest = inner.slice(name.length);
      for (const m of rest.matchAll(attrRe)) el.attrs.set(m[1].toLowerCase(), decode(m[2] ?? m[3] ?? m[4] ?? ""));
      if ((tag === "li" && top().localName === "li") || (tag === "option" && top().localName === "option")) stack.pop();
      top().append(el);
      if (RAW.has(tag)) {
        const close = html.toLowerCase().indexOf(`</${tag}`, i);
        const end = close < 0 ? html.length : close;
        const text = html.slice(i, end);
        if (text) el.append(tag === "script" || tag === "style" ? text : decode(text));
        i = close < 0 ? html.length : html.indexOf(">", close) + 1;
      } else if (!VOID.has(tag) && !/\/\s*$/.test(rest)) stack.push(el);
      continue;
    }
    let end = html.indexOf("<", i + 1);
    while (end >= 0 && !/[a-z!/]/i.test(html[end + 1] || "")) end = html.indexOf("<", end + 1);
    if (end < 0) end = html.length;
    top().append(decode(html.slice(i, end)));
    i = end;
  }
  return root.childNodes.slice();
}

// ------------------------------------------------------------------ events
function makeEvent(type, props = {}) {
  return {
    type, bubbles: true, defaultPrevented: false, propagationStopped: false, button: 0,
    metaKey: false, ctrlKey: false, shiftKey: false, altKey: false,
    preventDefault() { this.defaultPrevented = true; },
    stopPropagation() { this.propagationStopped = true; },
    stopImmediatePropagation() { this.propagationStopped = true; },
    ...props,
  };
}
function dispatch(target, ev) {
  ev.target ??= target;
  const doc = target.ownerDocument || target.document;
  const path = [];
  for (let n = target; n; n = n.parentNode) path.push(n);
  if (doc && path.at(-1) === doc) path.push(doc.defaultView);
  const call = (node, capture) => {
    ev.currentTarget = node;
    for (const l of (node.listeners || []).slice()) {
      if (l.type !== ev.type || l.capture !== capture) continue;
      if (l.once) node.listeners = node.listeners.filter((x) => x !== l);
      l.fn.call(node, ev);
    }
    if (!capture && typeof node[`on${ev.type}`] === "function") node[`on${ev.type}`].call(node, ev);
  };
  for (const node of path.slice(1).reverse()) { call(node, true); if (ev.propagationStopped) return !ev.defaultPrevented; }
  call(target, true);
  if (!ev.propagationStopped) call(target, false);
  if (ev.bubbles) for (const node of path.slice(1)) { if (ev.propagationStopped) break; call(node, false); }
  return !ev.defaultPrevented;
}
const fire = (target, type, props) => { const ev = makeEvent(type, props); dispatch(target, ev); return ev; };

class Doc extends Node {
  constructor(html) {
    super(null);
    this.ownerDocument = this;
    this.nodeType = 9;
    this.listeners = [];
    this.title = "";
    this.append(...parseHTML(html, this));
    this.documentElement = this.querySelector("html");
    this.head = this.querySelector("head");
    this.body = this.querySelector("body");
    this.activeElement = this.body;
  }
  getElementById(id) { for (const el of this.descendants()) if (el.getAttribute("id") === id) return el; return null; }
  createElement(tag) { const el = new Element(this, tag); this.created.push(el); return el; }
  createTextNode(text) { return new Text(this, text); }
  createDocumentFragment() { return new Fragment(this); }
  addEventListener(type, fn, opts) { if (fn) this.listeners.push({ type, fn, capture: opts === true || !!opts?.capture, once: !!opts?.once }); }
  removeEventListener(type, fn) { this.listeners = this.listeners.filter((l) => l.type !== type || l.fn !== fn); }
  dispatchEvent(ev) { return dispatch(this, ev); }
}
Doc.prototype.created = null;

// ================================================================== the page: index.html, its scripts, a fake server and clock
const clone = (v) => (v === undefined ? undefined : JSON.parse(JSON.stringify(v)));
const emptyState = () => ({ seq: 1, speakers: [], claims: [], checks: [], topics: [], turns: [], insights: [], floor: [], divisions: [], briefing: null });

const sitting = (extra = {}) => ({
  id: "2026-11-18-pmqs", title: "Prime Minister's Questions", date: "2026-11-18", house: "House of Commons",
  source_language: "en", output_languages: ["en"], uk_commons: true, available: true, video: "/media/pmqs.mp4",
  start_at: 0, timezone: "Europe/London", country: "uk", imported: false, feed: "parliamentlive", clip_start_utc: "2026-11-18T12:00:00Z",
  ...extra,
});

function loadPage({ search = "", sessions = [sitting()], files = ["i18n.js", "api.js", "desk.js", "palette.js", "app.js"],
  routes = {}, confirm = () => true, storage = {} } = {}) {
  const doc = new Doc(INDEX);
  doc.created = [];
  const calls = [];
  const sources = [];
  const history = { entries: [], index: -1 };
  const server = { sessions: clone(sessions), jobs: [], state: emptyState(), routes: { ...routes } };

  // a clock that only moves when a test says so
  const clock = { now: 0, seq: 0, timers: [] };
  const setTimeoutFake = (fn, ms = 0) => { const id = ++clock.seq; clock.timers.push({ id, fn, at: clock.now + Math.max(0, Number(ms) || 0) }); return id; };
  const clearTimeoutFake = (id) => { clock.timers = clock.timers.filter((x) => x.id !== id); };
  clock.tick = async (ms) => {
    const until = clock.now + ms;
    for (let runs = 0; ; runs++) {
      if (runs > 500) throw new Error(`timers keep rescheduling: ${clock.timers.map((x) => String(x.fn).slice(0, 120)).join(" | ")}`);
      const due = clock.timers.filter((x) => x.at <= until).sort((a, b) => a.at - b.at || a.id - b.id)[0];
      if (!due) break;
      clock.timers = clock.timers.filter((x) => x !== due);
      clock.now = due.at;
      due.fn();
      await flush(3);
    }
    clock.now = until;
    await flush(3);
  };

  const url = new URL(`http://desk.test/${search}`);
  const location = {
    get search() { return url.search; },
    set search(v) { url.search = v; location.loads.push(url.search); },
    get pathname() { return url.pathname; },
    get href() { return url.href; },
    get host() { return url.host; },
    get protocol() { return url.protocol; },
    get hash() { return url.hash; },
    loads: [],
  };
  const historyApi = {
    calls: [],
    pushState(state, title, to) { this.calls.push(["push", to]); history.entries.splice(history.index + 1); history.entries.push(to); history.index++; url.href = new URL(to, url).href; },
    replaceState(state, title, to) { this.calls.push(["replace", to]); history.entries[Math.max(0, history.index)] = to; history.index = Math.max(0, history.index); url.href = new URL(to, url).href; },
    back() { if (history.index <= 0) return; history.index--; url.href = new URL(history.entries[history.index], url).href; dispatch(context, makeEvent("popstate", { bubbles: false })); },
    forward() { if (history.index >= history.entries.length - 1) return; history.index++; url.href = new URL(history.entries[history.index], url).href; dispatch(context, makeEvent("popstate", { bubbles: false })); },
  };
  history.entries.push(`${url.pathname}${url.search}`);
  history.index = 0;

  const store = new Map(Object.entries(storage));
  const localStorage = { getItem: (k) => (store.has(k) ? store.get(k) : null), setItem: (k, v) => store.set(k, String(v)), removeItem: (k) => store.delete(k) };

  function reply(status, body) {
    const text = body === undefined || body === null ? "" : JSON.stringify(body);
    return { ok: status >= 200 && status < 300, status, text: async () => text, json: async () => clone(body), blob: async () => new Blob([text]),
      headers: { get: () => null } };
  }
  async function fetchFake(path, options = {}) {
    const u = new URL(path, "http://desk.test");
    const method = (options.method || "GET").toUpperCase();
    const req = { method, pathname: u.pathname, params: u.searchParams, body: options.body, headers: options.headers || {} };
    req.json = () => JSON.parse(options.body);
    calls.push(req);
    const route = server.routes[`${method} ${u.pathname}`] || server.routes[u.pathname];
    if (route) {
      const r = await route(req, server);
      if (r) return reply(r.status ?? 200, r.body);
    }
    if (u.pathname === "/live/sessions") return reply(200, { sessions: clone(server.sessions) });
    if (u.pathname === "/live/jobs") return reply(200, { jobs: clone(server.jobs) });
    if (u.pathname === "/live/state") return reply(200, clone(server.state));
    if (u.pathname === "/live/chapters") return reply(200, { chapters: [] });
    if (u.pathname === "/live/briefing") return reply(204, null);
    return reply(200, {});
  }

  class EventSourceFake {
    constructor(src) { this.url = src; this.closed = false; sources.push(this); }
    close() { this.closed = true; }
    emit(data) { this.onmessage?.({ data: JSON.stringify(data) }); }
  }

  const context = vm.createContext({
    console, URLSearchParams, Intl, structuredClone, TextEncoder, TextDecoder,
    FormData, File, Blob, AbortController, Headers,
    URL: class extends URL {
      static createObjectURL() { return "blob:desk-test"; }
      static revokeObjectURL() {}
    },
    location, history: historyApi, localStorage,
    navigator: { platform: "MacIntel", userAgent: "Macintosh", language: "en-GB", languages: ["en-GB"],
      mediaDevices: { getDisplayMedia: async () => { throw new Error("not in tests"); }, getUserMedia: async () => { throw new Error("not in tests"); } },
      clipboard: { writeText: async () => {} } },
    document: doc,
    confirm: (msg) => { calls.confirms.push(msg); return confirm(msg); },
    alert: () => {}, prompt: () => null,
    setTimeout: setTimeoutFake, clearTimeout: clearTimeoutFake, setInterval: () => 0, clearInterval: () => {},
    requestAnimationFrame: () => 0, cancelAnimationFrame: () => {},
    matchMedia: () => ({ matches: false, addEventListener() {}, removeEventListener() {} }),
    scrollTo: () => {}, scrollY: 0, innerWidth: 1280, innerHeight: 800, devicePixelRatio: 1,
    getComputedStyle: () => ({ getPropertyValue: () => "" }),
    ResizeObserver: class { observe() {} unobserve() {} disconnect() {} },
    MutationObserver: class { observe() {} disconnect() {} },
    IntersectionObserver: class { observe() {} unobserve() {} disconnect() {} },
    EventSource: EventSourceFake,
    fetch: fetchFake,
  });
  calls.confirms = [];
  context.window = context;
  context.self = context;
  context.listeners = [];
  context.addEventListener = (type, fn, opts) => { if (fn) context.listeners.push({ type, fn, capture: opts === true || !!opts?.capture, once: !!opts?.once }); };
  context.removeEventListener = (type, fn) => { context.listeners = context.listeners.filter((l) => l.type !== type || l.fn !== fn); };
  context.dispatchEvent = (ev) => dispatch(context, ev);
  doc.defaultView = context;
  for (const file of files) vm.runInContext(SCRIPTS[file], context, { filename: file });
  fire(doc, "DOMContentLoaded", { bubbles: false });

  const $ = (id) => doc.getElementById(id);
  const page = {
    context, doc, $, calls, sources, server, clock, history, historyApi, store,
    get APP() { return context.DESPATCH_APP; },
    get DESK() { return context.DESPATCH_DESK; },
    get PALETTE() { return context.DESPATCH_PALETTE; },
    get location() { return url; },
    req: (method, pathname) => calls.filter((c) => c.method === method && c.pathname === pathname),
    jobStream: () => sources.find((s) => s.url === "/live/jobs/stream"),
    click: (el, props) => { assert.ok(el, "nothing to click"); return fire(el, "click", props); },
    key: (el, key, props = {}) => fire(el, "keydown", { key, ...props }),
    type(el, value) { el.value = value; fire(el, "input"); },
    change(el, value) { if (value !== undefined) el.value = value; fire(el, "change"); },
    deskOpen: () => !$("desk").hidden && doc.body.classList.contains("desk-open"),
  };
  return page;
}
const flush = async (turns = 1) => { for (let i = 0; i < turns; i++) await new Promise(setImmediate); };
async function boot(opts) {
  const page = loadPage(opts);
  await flush(10);
  return page;
}

// ================================================================== fixtures
const SPEAKERS = [
  { name: "Keir Starmer", photo: "/media/photos/starmer.jpg" },
  { name: "Kemi Badenoch", photo: "" },
  { name: "Ed Davey" },
  { name: "Sir Lindsay Hoyle", photo: "https://example.org/hoyle.jpg" },
  { name: "Rachel Reeves" },
];
const ARCHIVE = () => [
  sitting({
    id: "2026-11-18-pmqs", title: "Prime Minister's Questions", date: "2026-11-18",
    summary: { status: "complete", claims: 12, duration_s: 3725, coverage_pct: 42, headline: "Housing targets dominate",
      verdicts: { supported: 3, contradicted: 1, misleading: 2, context: 0, unverified: 1 },
      speakers: SPEAKERS, topics: ["Housing", "NHS waiting lists", "Defence", "Energy"], thumbnail: "/media/thumbs/pmqs.jpg" },
  }),
  sitting({
    id: "2026-12-01-upload-budget-120000", title: "Budget statement", date: "2026-12-01", house: "", imported: true, feed: "voice-only",
    uk_commons: false, source_kind: "upload", available: true, summary: { status: "analysing", claims: 3, active_job_id: "job-a" },
  }),
  sitting({
    id: "2026-12-02-url-senado-120000", title: "Debate en el Senado", date: "2026-12-02", house: "", imported: true, feed: "voice-only",
    uk_commons: false, source_language: "es", output_languages: ["en", "es"], country: "es", source_kind: "url", available: true,
    summary: { status: "empty", claims: 0 },
  }),
  sitting({
    id: "2026-12-03-upload-duma-120000", title: "Заседание Думы", date: "2026-12-03", house: "", imported: true, feed: "voice-only",
    uk_commons: false, source_language: "ru", output_languages: ["en", "ru"], country: "ru", source_kind: "upload", available: false,
    summary: { status: "complete", claims: 7, verdicts: { supported: 5 } },
  }),
  sitting({
    id: "2026-12-04-tab-120000", title: "Live browser tab", date: "2026-12-04", house: "Browser tab", imported: true, feed: "voice-only",
    uk_commons: false, tab_audio: true, available: true, video: "/media/", summary: { status: "partial", claims: 5, verdicts: { contradicted: 2 } },
  }),
];
// Jobs drop off the strip some minutes after they end: keep their times close to now, in order.
const recent = (iso) => new Date(Date.now() - 10 * 60 * 1000 + (Date.parse(iso) - Date.parse("2026-12-07T12:00:00Z"))).toISOString();
const cardIds = (page) => page.$("archive-content").querySelectorAll(".dossier-card").map((c) => c.dataset.session);
const rowIds = (page) => page.$("archive-content").querySelectorAll("tbody tr").map((r) => r.dataset.session);

// ================================================================== boot and routing
test("api.js, desk.js and palette.js load without a DOM and expose their globals", () => {
  const context = vm.createContext({ URLSearchParams, console });
  for (const file of ["i18n.js", "api.js", "desk.js", "palette.js"]) vm.runInContext(SCRIPTS[file], context, { filename: file });
  assert.equal(typeof context.DESPATCH_API.listSessions, "function");
  const { referenceUrl } = context.DESPATCH_API;
  assert.equal(referenceUrl("s", { url: "https://docs.arco.local/s/doc_123456abcdef" }), "/live/sessions/s/docs/doc_123456abcdef");
  assert.equal(referenceUrl("s", { doc_id: "../other" }), "");
  assert.equal(referenceUrl("s", { url: "https://docs.arco.local/other/doc_123456abcdef" }), "");
  assert.equal(referenceUrl("s", { url: "https://example.org/doc_123456abcdef" }), "");
  assert.equal(context.DESPATCH_DESK.isOpen, false);
  assert.equal(context.DESPATCH_DESK.mount(), false, "nothing to mount without a document");
  assert.equal(context.DESPATCH_PALETTE.isOpen, false);
  assert.equal(context.DESPATCH_API.subscribeJobs(() => {}).close(), undefined, "no EventSource: a no-op subscription");
  // the export helpers are plain URLs
  assert.equal(context.DESPATCH_API.exportDossierUrl("a b/c", "md"), "/live/sessions/a%20b%2Fc/export?format=md");
  assert.equal(context.DESPATCH_API.exportTranscriptUrl("s1", "srt", "original", "en"), "/live/transcript/export?session=s1&format=srt&mode=original&lang=en");
  // URLs from the server reach attributes only when they are http(s), same-origin paths or inline images
  const { safeUrl } = context.DESPATCH_DESK;
  assert.equal(safeUrl("javascript:alert(1)"), "");
  assert.equal(safeUrl(" JaVaScRiPt:alert(1)"), "");
  assert.equal(safeUrl("//evil.example/x.jpg"), "");
  assert.equal(safeUrl("data:text/html;base64,PHNjcmlwdD4="), "");
  assert.equal(safeUrl("/media/a.jpg"), "/media/a.jpg");
  assert.equal(safeUrl("https://example.org/a.jpg"), "https://example.org/a.jpg");
  assert.equal(safeUrl("data:image/png;base64,AAAA"), "data:image/png;base64,AAAA");
});

test("the API client sends the right method, path and body, and keeps the server's error text", async () => {
  const page = await boot({
    routes: {
      "PATCH /live/sessions/s%201": () => ({ status: 400, body: { error: "Title too long." } }),
      "/live/search": () => ({ body: { sittings: [], claims: [], speakers: [] } }),
    },
  });
  const api = page.context.DESPATCH_API;
  const patched = await api.patchSession("s 1", { title: "x" });
  assert.deepEqual(clone(patched), { ok: false, status: 400, data: { error: "Title too long." } });
  const [patch] = page.req("PATCH", "/live/sessions/s%201");
  assert.deepEqual(JSON.parse(patch.body), { title: "x" });
  assert.equal(patch.headers["Content-Type"], "application/json");

  await api.deleteSession("s1");
  await api.cancelJob("job/1");
  await api.startBatchAnalysis("s1", { force: true });
  await api.searchArchive("housing targets", { verdict: "false", lang: "" });
  await api.generateBriefing("s1", "ru", { existingOnly: true });
  assert.equal(page.req("DELETE", "/live/sessions/s1").length, 1);
  assert.equal(page.req("POST", "/live/jobs/job%2F1/cancel").length, 1);
  assert.deepEqual(JSON.parse(page.req("POST", "/live/sessions/s1/analyse")[0].body), { force: true });
  const [search] = page.req("GET", "/live/search");
  assert.deepEqual([...search.params], [["q", "housing targets"], ["verdict", "false"]]);
  const [brief] = page.req("POST", "/live/briefing");
  assert.deepEqual([...brief.params], [["session", "s1"], ["lang", "ru"], ["existing_only", "true"]]);

  const listed = await api.listSessions();
  assert.deepEqual(clone(listed), { default: null, sessions: [sitting()] });

  // a dossier file goes as multipart form data; a parsed dossier as JSON
  await api.importDossier(new File(['{"session":{}}'], "d.json", { type: "application/json" }));
  await api.importDossier({ session: { id: "x" } });
  const [multipart, json] = page.req("POST", "/live/sessions/import-dossier");
  assert.ok(multipart.body instanceof FormData);
  assert.equal(multipart.body.get("file").name, "d.json");
  assert.deepEqual(JSON.parse(json.body), { session: { id: "x" } });
});

test("bare / opens the Desk, not a sitting, and ?session= opens the Chamber directly", async () => {
  const sessions = ARCHIVE();
  const desk = await boot({ sessions });
  assert.equal(desk.$("desk").hidden, false);
  assert.ok(desk.doc.body.classList.contains("desk-open"));
  assert.ok(desk.deskOpen());
  // the Chamber is hidden by desk.css while the Desk is open
  assert.ok(desk.$("chamber").classList.contains("app"));
  assert.match(read("desk.css"), /body\.desk-open \.app \{ display: none; \}/);
  assert.equal(desk.$("desk-btn").getAttribute("aria-pressed"), "true");
  assert.equal(desk.doc.title, "Marx · Desk");
  assert.deepEqual(desk.historyApi.calls, [["replace", "/"]]);
  assert.equal(desk.location.search, "");
  assert.equal(desk.calls.filter((c) => c.pathname === "/live/state").length, 0, "no sitting is loaded behind the Desk");
  assert.ok(!desk.sources.some((s) => s.url.startsWith("/live/stream")), "no sitting stream");
  assert.ok(desk.jobStream(), "the Desk follows the jobs stream");
  assert.equal(desk.APP.getLiveInfo(), null);
  assert.deepEqual(cardIds(desk), ["2026-12-04-tab-120000", "2026-12-03-upload-duma-120000", "2026-12-02-url-senado-120000",
    "2026-12-01-upload-budget-120000", "2026-11-18-pmqs"], "newest first");
  assert.equal(desk.$("archive-count").textContent, "5");

  const chamber = await boot({ sessions, search: "?session=2026-11-18-pmqs" });
  assert.equal(chamber.$("desk").hidden, true);
  assert.ok(!chamber.doc.body.classList.contains("desk-open"));
  assert.equal(chamber.$("s-title").textContent, "Prime Minister's Questions");
  assert.equal(chamber.$("video").src, "/media/pmqs.mp4");
  assert.ok(chamber.calls.some((c) => c.pathname === "/live/state" && c.params.get("session") === "2026-11-18-pmqs"));
  assert.equal(chamber.doc.title, "Marx · Prime Minister's Questions");
  assert.deepEqual(chamber.historyApi.calls, [], "the address is already right");
  assert.equal(chamber.APP.getLiveInfo().id, "2026-11-18-pmqs");

  // without desk.js the page stays the older dashboard: bare / plays a recording
  const legacy = await boot({ sessions, files: ["i18n.js", "app.js"] });
  assert.equal(legacy.$("desk").hidden, true);
  assert.ok(!legacy.doc.body.classList.contains("desk-open"));
  assert.equal(legacy.$("s-title").textContent, "Prime Minister's Questions");
});

test("viewers browse, export and play saved results without initiating work", async () => {
  const s = ARCHIVE()[2];
  const page = await boot({ routes: {
    "/live/sessions": () => ({ body: { sessions: [s], access: { name: "ada", role: "viewer" } } }),
    "/live/state": () => ({ body: { ...emptyState(), briefing: { headline: "Saved briefing", until: 15 } } }),
  } });
  assert.equal(page.APP.readOnly, true);
  assert.ok(page.$("intake-section").hidden);
  assert.equal(page.$("desk-subtitle").textContent, "Read only");
  assert.match(page.$("settings-panel").textContent, /ada · Read only/);
  const logout = page.$("settings-panel").querySelector("form");
  assert.equal(logout.getAttribute("method"), "post");
  assert.equal(logout.getAttribute("action"), "/auth/logout");
  page.click(page.$("archive-content").querySelector(`[data-menu="${s.id}"]`));
  const menu = page.$("archive-content").querySelector(".overflow-menu");
  assert.equal(menu.querySelector("[data-action]"), null);
  assert.ok(menu.querySelector("a"));
  await page.DESK.openBriefing(s.id);
  await flush(5);
  assert.match(page.$("sheet-body").textContent, /Saved briefing/);
  assert.ok(page.$("sheet-again").hidden);
  await page.APP.openSession(s.id, { fresh: true });
  await flush(8);
  page.click(page.$("p-play"));
  await page.clock.tick(750);
  assert.equal(page.$("video").paused, false);
  assert.equal(await page.APP.resetCurrentSession({ confirmed: true }), false);
  assert.deepEqual(page.calls.filter(req => req.method !== "GET"), []);
});

test("openSession and showDesk move between rooms with pushState, keep ?lang=, and follow Back and Forward", async () => {
  const page = await boot({ sessions: ARCHIVE(), search: "?lang=en" });
  assert.ok(page.deskOpen());
  assert.deepEqual(page.historyApi.calls, [["replace", "/?lang=en"]]);

  await page.APP.openSession("2026-11-18-pmqs", { t: 95 });
  await flush(5);
  assert.equal(page.location.search, "?session=2026-11-18-pmqs&t=95&lang=en");
  assert.deepEqual(page.historyApi.calls.at(-1), ["push", "/?session=2026-11-18-pmqs&t=95&lang=en"]);
  assert.ok(!page.deskOpen());
  assert.equal(page.$("desk-btn").getAttribute("aria-pressed"), "false");
  assert.equal(page.$("s-title").textContent, "Prime Minister's Questions");
  assert.ok(page.calls.some((c) => c.pathname === "/live/state" && c.params.get("session") === "2026-11-18-pmqs"));

  page.APP.showDesk();
  assert.ok(page.deskOpen());
  assert.deepEqual(page.historyApi.calls.at(-1), ["push", "/?lang=en"]);
  assert.equal(page.doc.title, "Marx · Desk");
  const pushes = page.historyApi.calls.length;

  page.historyApi.back();                    // back to the sitting
  await flush(5);
  assert.ok(!page.deskOpen());
  assert.equal(page.location.search, "?session=2026-11-18-pmqs&t=95&lang=en");
  page.historyApi.back();                    // back to the Desk
  await flush(5);
  assert.ok(page.deskOpen());
  page.historyApi.forward();
  await flush(5);
  assert.ok(!page.deskOpen());
  assert.equal(page.historyApi.calls.length, pushes, "popstate never pushes a new entry");

  // the brand mark and the Desk button route too
  page.click(page.$("brand-home"));
  assert.ok(page.deskOpen());
  page.click(page.$("desk-btn"));            // on the Desk with a sitting open: back to it
  await flush(5);
  assert.ok(!page.deskOpen());
  assert.match(page.location.search, /^\?session=2026-11-18-pmqs/);
});

test("the Desk keeps a playing sitting going in the live dock, and Back to the live sitting restores the Chamber", async () => {
  const page = await boot({ sessions: ARCHIVE(), search: "?session=2026-11-18-pmqs" });
  const video = page.$("video");
  page.click(page.$("bigplay"));             // Start live analysis
  await flush(5);
  assert.equal(video.paused, false);
  assert.equal(page.APP.getLiveInfo().live, true);
  video.currentTime = 125;

  page.APP.showDesk();
  assert.ok(page.deskOpen());
  assert.equal(video.paused, false, "going to the Desk never stops the sitting");
  assert.equal(page.$("live-dock").hidden, false);
  assert.equal(page.$("live-dock-title").textContent, "Prime Minister's Questions");
  assert.equal(page.$("live-dock-time").textContent, fill("desk.live_elapsed", { time: "02:05" }));
  assert.equal(page.$("live-dock").getAttribute("aria-label"), fill("desk.live_dock_aria", { title: "Prime Minister's Questions" }));
  // the archive marks it live, and the Live filter finds it
  const badge = page.$("archive-content").querySelector('[data-session="2026-11-18-pmqs"] .dossier-badge');
  assert.equal(badge.dataset.state, "live");
  page.click(page.$("archive-filters").querySelector('[data-status="live"]'));
  assert.deepEqual(cardIds(page), ["2026-11-18-pmqs"]);
  assert.ok(!page.sources.find((s) => s.url.startsWith("/live/stream")).closed, "the sitting stream stays open");

  const loads = page.calls.filter((c) => c.pathname === "/live/state").length;
  page.click(page.$("live-dock-btn"));
  await flush(5);
  assert.ok(!page.deskOpen());
  assert.equal(page.$("live-dock").hidden, true);
  assert.equal(video.paused, false);
  assert.equal(page.location.search, "?session=2026-11-18-pmqs");
  assert.equal(page.calls.filter((c) => c.pathname === "/live/state").length, loads, "the same sitting is not loaded again");

  // a paused recording is not live: no dock
  video.pause();
  page.APP.showDesk();
  assert.equal(page.$("live-dock").hidden, true);
});

// ================================================================== the archive
test("cards show the verdict ribbon, coverage, duration, status, overlapping speakers and the top topics", async () => {
  const page = await boot({ sessions: ARCHIVE() });
  const box = page.$("archive-content");
  const pmqs = box.querySelector('[data-session="2026-11-18-pmqs"]');
  const ribbon = pmqs.querySelector(".verdict-ribbon");
  assert.deepEqual(ribbon.querySelectorAll("i").map((i) => [i.className, i.getAttribute("style")]),
    [["v-true", "flex:3"], ["v-false", "flex:1"], ["v-mislead", "flex:2"], ["v-unverified", "flex:1"]], "context 0 is left out");
  assert.equal(ribbon.getAttribute("aria-label"), fill("archive.verdicts_aria", { summary: "True 3, False 1, Misleading 2, Unverified 1" }));
  assert.deepEqual(pmqs.querySelectorAll(".verdict-legend span").map((s) => s.textContent), ["True 3", "False 1", "Misleading 2", "Unverified 1"]);
  assert.equal(pmqs.querySelector(".coverage-ribbon i").getAttribute("style"), "left:0;width:42%");
  assert.equal(pmqs.querySelector(".coverage-ribbon").getAttribute("title"), "42% analysed");
  assert.equal(pmqs.querySelector(".dossier-duration").textContent, "1:02:05");
  assert.equal(pmqs.querySelector(".dossier-badge").textContent, "Ready");
  assert.equal(pmqs.querySelector(".dossier-thumb img").getAttribute("src"), "/media/thumbs/pmqs.jpg");
  assert.equal(pmqs.querySelector(".dossier-headline").textContent, "Housing targets dominate");
  assert.deepEqual(pmqs.querySelectorAll(".dossier-meta span").map((s) => s.textContent), ["House of Commons", "18 Nov 2026", "English"]);
  const avatars = pmqs.querySelector(".avatars");
  assert.equal(avatars.getAttribute("aria-label"), fill("archive.speakers", { n: 5 }));
  assert.deepEqual(avatars.children.map((a) => a.localName === "img" ? a.getAttribute("src") : a.textContent),
    ["/media/photos/starmer.jpg", "KB", "ED", "https://example.org/hoyle.jpg", "+1"], "four faces, initials without a photo, then +1");
  assert.equal(avatars.querySelector(".more").getAttribute("title"), "1 more");
  assert.deepEqual(pmqs.querySelectorAll(".topic-pills span").map((s) => s.textContent), ["Housing", "NHS waiting lists", "Defence"]);
  assert.equal(pmqs.querySelector('[data-briefing="2026-11-18-pmqs"]').textContent, "Briefing");

  // a processing, an unanalysed and a missing-video sitting
  const state = (id) => box.querySelector(`[data-session="${id}"] .dossier-badge`);
  assert.deepEqual([state("2026-12-01-upload-budget-120000").dataset.state, state("2026-12-01-upload-budget-120000").textContent], ["processing", "Processing"]);
  assert.deepEqual([state("2026-12-02-url-senado-120000").dataset.state, state("2026-12-02-url-senado-120000").textContent], ["draft", "Not analysed"]);
  assert.deepEqual([state("2026-12-03-upload-duma-120000").dataset.state, state("2026-12-03-upload-duma-120000").textContent],
    ["novideo", "Video not downloaded yet"], "Needs video: no recording, no mic and no tab");
  assert.equal(state("2026-12-04-tab-120000").dataset.state, "partial", "a tab sitting remains accessible with incomplete analysis");
  const duma = box.querySelector('[data-session="2026-12-03-upload-duma-120000"]');
  assert.equal(duma.querySelector("h3 a").getAttribute("lang"), "ru");
  assert.equal(duma.querySelector(".thumb-fallback").textContent, "Uploads");
  // a half-analysed recording resumes where it stopped; a tab sitting just opens
  const pmqsPartial = await boot({ sessions: [sitting({ summary: { status: "partial", resume_at: 610.4 } })] });
  const resume = pmqsPartial.$("archive-content").querySelector(".dossier-foot [data-open]");
  assert.deepEqual([resume.textContent, resume.dataset.t, resume.getAttribute("href")], ["Jump to 10:10", "610", "?session=2026-11-18-pmqs&t=610"]);
  assert.equal(box.querySelector('[data-session="2026-12-04-tab-120000"] .dossier-foot [data-open]').textContent, "Open");
});

test("status, source, language and flagged filters, sorting and the table view", async () => {
  const page = await boot({ sessions: ARCHIVE() });
  const filters = page.$("archive-filters");
  const chip = (status) => filters.querySelector(`[data-status="${status}"]`);
  page.click(chip("processing"));
  assert.deepEqual(cardIds(page), ["2026-12-01-upload-budget-120000"]);
  assert.equal(chip("processing").getAttribute("aria-pressed"), "true");
  assert.equal(chip("all").getAttribute("aria-pressed"), "false");
  page.click(chip("ready").querySelector("span"));     // a click on the label inside the chip
  assert.deepEqual(cardIds(page), ["2026-11-18-pmqs"]);
  page.click(chip("partial"));
  assert.deepEqual(cardIds(page), ["2026-12-04-tab-120000"]);
  page.click(chip("draft"));
  assert.deepEqual(cardIds(page), ["2026-12-03-upload-duma-120000", "2026-12-02-url-senado-120000"], "draft includes sittings without a video");
  page.click(chip("live"));
  assert.equal(cardIds(page).length, 0);
  assert.equal(page.$("archive-content").querySelector(".archive-empty b").textContent, EN["archive.no_match"]);
  page.click(page.$("archive-content").querySelector('[data-action="clear-filters"]'));
  assert.equal(cardIds(page).length, 5);
  assert.equal(chip("all").getAttribute("aria-pressed"), "true");

  page.change(page.$("archive-source"), "upload");
  assert.deepEqual(cardIds(page), ["2026-12-03-upload-duma-120000", "2026-12-01-upload-budget-120000"]);
  page.change(page.$("archive-source"), "parliament");
  assert.deepEqual(cardIds(page), ["2026-11-18-pmqs"]);
  page.change(page.$("archive-source"), "any");

  const lang = page.$("archive-lang");
  assert.deepEqual(lang.options.map((o) => [o.value, o.textContent]), [["any", "Any language"], ["en", "English"], ["es", "Spanish"], ["ru", "Russian"]]);
  page.change(lang, "es");
  assert.deepEqual(cardIds(page), ["2026-12-02-url-senado-120000"]);
  page.change(lang, "any");

  page.click(page.$("archive-flagged"));
  assert.equal(page.$("archive-flagged").getAttribute("aria-pressed"), "true");
  assert.deepEqual(cardIds(page), ["2026-12-04-tab-120000", "2026-11-18-pmqs"], "only sittings with false or misleading claims");
  page.click(page.$("archive-flagged"));
  assert.equal(cardIds(page).length, 5);

  page.change(page.$("archive-sort"), "oldest");
  assert.equal(cardIds(page)[0], "2026-11-18-pmqs");
  page.change(page.$("archive-sort"), "title");
  assert.deepEqual(cardIds(page), ["2026-12-01-upload-budget-120000", "2026-12-02-url-senado-120000", "2026-12-04-tab-120000",
    "2026-11-18-pmqs", "2026-12-03-upload-duma-120000"]);
  page.change(page.$("archive-sort"), "claims");
  assert.deepEqual(cardIds(page).slice(0, 3), ["2026-11-18-pmqs", "2026-12-03-upload-duma-120000", "2026-12-04-tab-120000"]);

  // table view: one row per sitting, sortable headers, remembered for next time
  const view = page.$("archive-view");
  page.click(view.querySelector('[data-value="table"]'));
  assert.equal(page.store.get("desk.view"), "table");
  assert.equal(view.querySelector('[data-value="table"]').getAttribute("aria-pressed"), "true");
  assert.equal(view.querySelector('[data-value="grid"]').getAttribute("aria-pressed"), "false");
  assert.equal(cardIds(page).length, 0);
  assert.deepEqual(rowIds(page).slice(0, 3), ["2026-11-18-pmqs", "2026-12-03-upload-duma-120000", "2026-12-04-tab-120000"]);
  const table = page.$("archive-content").querySelector("table");
  assert.equal(table.querySelectorAll("th")[4].getAttribute("aria-sort"), "descending");
  const row = table.querySelector('tr[data-session="2026-11-18-pmqs"]');
  assert.deepEqual(row.querySelectorAll("td").slice(1, 5).map((td) => td.textContent), ["18 Nov 2026", "Parliament", "1:02:05", "12"]);
  assert.ok(row.querySelector(".verdict-ribbon"));
  assert.equal(row.querySelector(".verdict-legend"), null, "the table keeps only the ribbon");
  assert.equal(table.querySelector('tr[data-session="2026-12-02-url-senado-120000"] td.num').textContent, "–", "no duration");
  page.click(table.querySelector('[data-sort="title"]'));
  assert.equal(page.$("archive-sort").value, "title");
  assert.equal(rowIds(page)[0], "2026-12-01-upload-budget-120000");
  page.click(page.$("archive-content").querySelector('[data-sort="date"]'));
  assert.equal(page.$("archive-sort").value, "newest");
  page.click(page.$("archive-content").querySelector('[data-sort="date"]'));
  assert.equal(page.$("archive-sort").value, "oldest");

  const again = await boot({ sessions: ARCHIVE(), storage: { "desk.view": "table" } });
  assert.equal(rowIds(again).length, 5, "the table view is remembered");

  // the empty archive
  const empty = await boot({ sessions: [] });
  assert.equal(empty.$("archive-content").querySelector(".archive-empty b").textContent, EN["archive.empty_title"]);
});

test("titles, headlines, speaker names and URLs from the server are escaped or dropped", async () => {
  const evil = "<script>alert(1)</script>";
  const sessions = [sitting({
    id: "2026-12-05-upload-x-120000", title: evil, imported: true, source_kind: "upload", house: '"><img src=x onerror=alert(1)>',
    summary: { status: "complete", claims: 1, headline: `<img src=x onerror="alert(1)">${evil}`, thumbnail: "javascript:alert(1)",
      verdicts: { contradicted: 1 }, topics: [evil],
      speakers: [{ name: evil, photo: "javascript:alert(1)" }, { name: "Ann <b>Bold</b>", photo: "//evil.example/a.png" }] },
  })];
  const search = { sittings: [{ session_id: "2026-12-05-upload-x-120000", title: evil }],
    claims: [{ session_id: "2026-12-05-upload-x-120000", quote: evil, speaker: evil, verdict: "false", t_audio: 3, lang: "en" }],
    speakers: [{ name: evil, photo: "javascript:alert(1)", sittings: [{ session_id: "2026-12-05-upload-x-120000" }], claims_count: 1 }] };
  const page = await boot({ sessions, routes: { "/live/search": () => ({ body: search }) } });
  const check = (root, where) => {
    assert.equal(root.querySelector("script"), null, `${where}: no script element`);
    assert.equal(root.querySelectorAll("[onerror]").length, 0, `${where}: no inline handler`);
    for (const el of root.querySelectorAll("[src], [href]")) {
      const url = el.getAttribute("src") ?? el.getAttribute("href");
      assert.doesNotMatch(url, /^\s*javascript:|^\/\//i, `${where}: ${url}`);
    }
    assert.ok(root.textContent.includes(evil), `${where}: the text shows as text`);
  };
  check(page.$("archive-content"), "cards");
  const card = page.$("archive-content").querySelector(".dossier-card");
  assert.equal(card.querySelector("h3 a").textContent, evil);
  assert.equal(card.querySelector(".thumb-fallback").textContent, "Uploads", "an unsafe thumbnail falls back");
  assert.deepEqual(card.querySelectorAll(".avatars span").map((s) => s.textContent), ["<", "A<"], "unsafe photos become initials");
  assert.equal(card.querySelectorAll(".avatars img").length, 0);
  assert.equal(card.querySelector(".overflow-btn").getAttribute("aria-label"), fill("archive.more_actions", { title: evil }));

  page.click(page.$("archive-view").querySelector('[data-value="table"]'));
  check(page.$("archive-content"), "table");

  page.type(page.$("desk-search"), "alert");
  await page.clock.tick(220);
  check(page.$("search-results"), "search");
  assert.equal(page.$("search-results").querySelectorAll(".speaker-hit img").length, 0);
});

// ================================================================== intake
test("the intake tabs show one panel and carry the shared analysis settings into the panels that use them", async () => {
  const page = await boot();
  const panel = (mode) => page.$(`intake-panel-${mode}`);
  const shared = page.$("intake-shared");
  const visible = () => ["upload", "url", "parliament", "tab", "mic"].filter((m) => !panel(m).hidden);
  assert.deepEqual(visible(), ["upload"]);
  assert.ok(panel("upload").contains(shared));

  for (const [mode, settings, processing] of [["url", true, true], ["parliament", false, null], ["tab", true, false], ["mic", false, null], ["upload", true, true]]) {
    page.click(page.$(`intake-tab-${mode}`).querySelector("span"));
    assert.deepEqual(visible(), [mode]);
    assert.equal(page.$(`intake-tab-${mode}`).getAttribute("aria-selected"), "true");
    assert.equal(page.$(`intake-tab-${mode}`).tabIndex, 0);
    assert.equal(page.doc.querySelectorAll('[data-intake-tab][aria-selected="true"]').length, 1);
    assert.equal(shared.hidden, !settings, `${mode} settings`);
    if (settings) assert.ok(panel(mode).querySelector("[data-settings-slot]").contains(shared), `${mode} holds the settings`);
    if (processing !== null) assert.equal(page.$("processing-field").hidden, !processing, `${mode} processing`);
  }
  // arrow keys move along the tabs
  page.key(page.$("intake-tab-upload"), "ArrowLeft");
  assert.deepEqual(visible(), ["mic"]);
  assert.equal(page.doc.activeElement, page.$("intake-tab-mic"));
  page.key(page.$("intake-tab-mic"), "Home");
  assert.deepEqual(visible(), ["upload"]);

  // layout and processing segments, with their hints and the submit labels
  page.click(page.$("seg-layout").querySelector('[data-value="split"]'));
  assert.equal(page.$("seg-layout").querySelector('[data-value="split"]').getAttribute("aria-checked"), "true");
  assert.equal(page.$("layout-hint").textContent, EN["desk.layout_split_hint"]);
  assert.equal(page.$("up-btn").textContent, EN["desk.submit_upload"]);
  page.click(page.$("seg-processing").querySelector('[data-value="live"]'));
  assert.equal(page.$("processing-hint").textContent, EN["desk.processing_live_hint"]);
  assert.equal(page.$("up-btn").textContent, EN["upload.btn"]);
  assert.equal(page.$("url-import-btn").textContent, EN["url_import.btn"]);

  // one language picks the fact-check sources everywhere
  page.change(page.$("up-lang"), "zh");
  assert.deepEqual(["url-lang", "tab-lang"].map((id) => page.$(id).value), ["zh", "zh"]);
  assert.deepEqual(["up-country", "url-country", "tab-country"].map((id) => page.$(id).value), ["cn", "cn", "cn"]);
  page.change(page.$("tab-country"), "intl");
  assert.deepEqual(["up-country", "url-country"].map((id) => page.$(id).value), ["intl", "intl"]);
});

function uploadRoutes(server, { status = 200, body } = {}) {
  return {
    "POST /live/upload": (req) => {
      server.uploads.push(req.body);
      return { status, body };
    },
  };
}

test("a chosen file fills the preview and an empty title; batch stays on the Desk with a job, live opens the sitting, 413 says too large", async () => {
  const uploads = [];
  const job = { id: "job-9", kind: "analysis", session: "2026-12-07-upload-my-sitting-120000", title: "My sitting clip final",
    state: "queued", stage: "queued", progress: 0, created_at: recent("2026-12-07T12:00:00Z"), updated_at: recent("2026-12-07T12:00:00Z") };
  let response = { body: { session: job.session, job } };
  const page = await boot({ routes: { "POST /live/upload": (req) => { uploads.push(req.body); return response; } } });
  page.server.routes["/live/jobs"] = () => ({ body: { jobs: uploads.length ? [job] : [] } });

  // nothing chosen yet
  page.click(page.$("up-btn"));
  await flush(3);
  assert.equal(page.$("up-status").textContent, EN["desk.need_file"]);
  assert.equal(page.$("up-status").dataset.tone, "error");
  assert.equal(uploads.length, 0);

  const file = new File([new Uint8Array(2.5 * 1024 * 1024)], "my_sitting-clip.final.mp4", { type: "video/mp4" });
  page.$("up-file").files = [file];
  page.change(page.$("up-file"));
  const preview = page.$("up-preview");
  assert.equal(preview.hidden, false);
  assert.equal(preview.querySelector(".file-meta b").textContent, "my_sitting-clip.final.mp4");
  assert.equal(preview.querySelector(".file-icon").textContent, "mp4");
  assert.equal(preview.querySelector(".file-meta span").textContent, "2.5 MB");
  assert.equal(page.$("up-title").value, "My sitting clip final", "the extension and separators are cleaned");
  // the media duration arrives once the browser reads the metadata
  const probe = page.doc.created.find((el) => el.localName === "video" && el.src === "blob:desk-test");
  probe.duration = 754;
  probe.onloadedmetadata();
  await flush(2);
  assert.equal(page.$("up-preview").querySelector(".file-meta span").textContent, "2.5 MB · 12:34");

  // the shared settings travel with the file
  page.click(page.$("seg-layout").querySelector('[data-value="split"]'));
  page.$("recording-date").value = "2019-01-15";
  page.$("brief-notes").value = "  Second reading of the housing bill. ";
  page.$("brief-question").value = "Should the bill pass?";
  page.$("brief-terms").value = "Angela Rayner, Housing Secretary\nKemi Badenoch";
  page.change(page.$("up-lang"), "es");
  page.click(page.$("up-btn"));
  await flush(10);
  const [form] = uploads;
  assert.ok(form instanceof FormData);
  assert.equal(form.get("file").name, "my_sitting-clip.final.mp4");
  assert.equal(form.get("as_of"), "2019-01-15");
  assert.equal(form.get("evidence_mode"), "historical");
  assert.equal(page.$("recording-date").value, "");
  assert.deepEqual(Object.fromEntries(["title", "source_language", "country", "layout", "briefing", "question", "context_bias", "mode"].map((k) => [k, form.get(k)])), {
    title: "My sitting clip final", source_language: "es", country: "es", layout: "split", briefing: "Second reading of the housing bill.",
    question: "Should the bill pass?", context_bias: '["Angela Rayner","Housing Secretary","Kemi Badenoch"]', mode: "batch",
  });
  // batch: still on the Desk, with the job in the strip and the form cleared
  assert.ok(page.deskOpen());
  assert.equal(page.location.search, "");
  assert.equal(page.$("up-status").textContent, EN["desk.upload_done"]);
  assert.equal(page.$("up-preview").hidden, true);
  assert.equal(page.$("up-title").value, "");
  assert.equal(page.$("jobs-section").hidden, false);
  assert.equal(page.$("jobs-strip").querySelectorAll(".job-card").length, 1);
  assert.equal(page.$("jobs-strip").querySelector(".job-head b").textContent, "My sitting clip final");
  assert.equal(page.req("POST", "/live/sessions/2026-12-07-upload-my-sitting-120000/analyse").length, 0, "the server already started it");
  assert.equal(page.$("up-btn").disabled, false);
  assert.equal(page.$("up-progress").hidden, true);

  // live: the sitting opens in the Chamber
  page.server.sessions.push(sitting({ id: "2026-12-07-upload-live-120000", title: "Live upload", imported: true, source_kind: "upload" }));
  response = { body: { session: "2026-12-07-upload-live-120000" } };
  page.click(page.$("seg-processing").querySelector('[data-value="live"]'));
  page.$("up-file").files = [new File(["x"], "live.wav", { type: "audio/wav" })];
  page.change(page.$("up-file"));
  page.click(page.$("up-btn"));
  await flush(10);
  assert.equal(uploads[1].get("mode"), "live");
  assert.equal(page.location.search, "?session=2026-12-07-upload-live-120000");
  assert.ok(!page.deskOpen());
  assert.equal(page.$("s-title").textContent, "Live upload");

  // too large
  page.APP.showDesk();
  response = { status: 413, body: { error: "Request Entity Too Large" } };
  page.$("up-file").files = [new File(["x"], "huge.mkv", { type: "video/x-matroska" })];
  page.change(page.$("up-file"));
  page.click(page.$("up-btn"));
  await flush(10);
  assert.equal(page.$("up-status").textContent, EN["upload.too_large"]);
  assert.equal(page.$("up-status").dataset.tone, "error");
  assert.equal(page.$("up-btn").disabled, false);
  assert.ok(page.deskOpen());

  // a typed title is never replaced; a file that is not media is refused
  page.type(page.$("up-title"), "My own title");
  page.$("up-file").files = [new File(["x"], "another_one.mp3", { type: "audio/mpeg" })];
  page.change(page.$("up-file"));
  assert.equal(page.$("up-title").value, "My own title");
  page.$("up-file").files = [new File(["x"], "notes.txt", { type: "text/plain" })];
  page.change(page.$("up-file"));
  assert.equal(page.$("up-status").textContent, EN["desk.drop_unsupported"]);
});

test("queued imports display their state and stop polling on cancellation", async () => {
  let state = "queued";
  const page = await boot({ routes: {
    "POST /live/catalog/import-url": () => ({ body: { id: "job-1", state } }),
    "/live/catalog/job": () => ({ body: { id: "job-1", state, stage: state } }),
  } });
  page.click(page.$("intake-tab-url"));
  page.$("url-input").value = "https://example.com/budget";
  page.click(page.$("url-import-btn"));
  await flush(10);
  assert.equal(page.$("url-job").textContent, EN["jobs.stage_queued"]);
  assert.equal(page.$("url-import-btn").disabled, true);
  state = "cancelled";
  await page.clock.tick(1500);
  await flush(10);
  assert.equal(page.$("url-job").textContent, EN["jobs.stage_cancelled"]);
  assert.equal(page.$("url-import-btn").disabled, false);
  await page.clock.tick(3000);
  assert.equal(page.req("GET", "/live/catalog/job").length, 2);
  assert.ok(page.deskOpen());
});

test("a blocked link import offers the tab and the upload, carrying the title, language, country and the analyst's brief", async () => {
  const page = await boot({
    routes: {
      "POST /live/catalog/import-url": () => ({ body: { id: "job-1", state: "downloading", progress: 0 } }),
      "/live/catalog/job": () => ({ body: { id: "job-1", state: "failed", error_code: "blocked", session: null,
        message: "This site blocked the download from our server.", fallback_hint: "Use Listen to a browser tab instead." } }),
    },
  });
  page.click(page.$("intake-tab-url"));
  page.click(page.$("url-import-btn"));
  await flush(3);
  assert.equal(page.$("url-job").textContent, EN["desk.need_url"]);
  assert.equal(page.doc.activeElement, page.$("url-input"));

  page.$("url-input").value = " https://www.youtube.com/watch?v=abc ";
  page.$("url-title").value = "Rueda de prensa";
  page.$("recording-date").value = "2020-02-29";
  page.$("recording-mode").value = "current";
  page.change(page.$("url-lang"), "es");
  page.change(page.$("url-country"), "intl");
  page.$("brief-notes").value = "Watch the unemployment figures.";
  page.key(page.$("url-input"), "Enter");
  await flush(10);
  const [sent] = page.req("POST", "/live/catalog/import-url");
  assert.deepEqual(JSON.parse(sent.body), { url: "https://www.youtube.com/watch?v=abc", title: "Rueda de prensa", source_language: "es",
    country: "intl", minutes: 30, as_of: "2020-02-29", evidence_mode: "current", layout: "single", briefing: "Watch the unemployment figures.", question: "", context_bias: [], mode: "batch" });
  assert.equal(page.req("GET", "/live/catalog/job")[0].params.get("id"), "job-1");
  const box = page.$("url-job");
  const fallback = box.querySelector(".url-fallback.blocked");
  assert.ok(fallback);
  assert.equal(fallback.getAttribute("role"), "alert");
  assert.equal(fallback.querySelector(".url-error").textContent, "This site blocked the download from our server.");
  assert.equal(fallback.querySelector(".hint").textContent, "Use Listen to a browser tab instead.");
  assert.equal(page.$("url-import-btn").disabled, false);
  assert.ok(page.deskOpen(), "a failed import opens nothing");

  page.click(fallback.querySelector('[data-fallback="tab"]'));
  assert.equal(page.$("intake-panel-tab").hidden, false);
  assert.equal(page.$("intake-panel-url").hidden, true);
  assert.equal(page.$("intake-tab-tab").getAttribute("aria-selected"), "true");
  assert.equal(page.$("tab-title").value, "Rueda de prensa");
  assert.deepEqual([page.$("tab-lang").value, page.$("tab-country").value], ["es", "intl"]);
  assert.ok(page.$("intake-panel-tab").contains(page.$("brief-notes")));
  assert.equal(page.$("brief-notes").value, "Watch the unemployment figures.");
  assert.equal(page.doc.activeElement, page.$("tab-title"));

  page.click(page.$("intake-tab-url"));
  page.click(page.$("url-job").querySelector('[data-fallback="upload"]'));
  assert.equal(page.$("intake-panel-upload").hidden, false);
  assert.equal(page.$("up-title").value, "Rueda de prensa");
  assert.deepEqual([page.$("up-lang").value, page.$("up-country").value], ["es", "intl"]);
  assert.ok(page.$("intake-panel-upload").contains(page.$("brief-notes")));
  assert.equal(page.doc.activeElement, page.$("up-file"));

  // another interface language: the server's English hint gives way to the localized one
  const zh = await boot({ search: "?lang=zh", routes: page.server.routes });
  zh.$("url-input").value = "https://www.youtube.com/watch?v=abc";
  zh.click(zh.$("url-import-btn"));
  await flush(10);
  const hint = zh.$("url-job").querySelector(".url-fallback .hint").textContent;
  assert.equal(hint, globalThis.I18N.STRINGS.zh["url_import.blocked_fallback"]);
});

test("the Link tab asks for the whole recording or a chosen stretch, showing the minute fields only for a stretch", async () => {
  const page = await boot({
    routes: {
      "POST /live/catalog/import-url": () => ({ body: { id: "job-1", state: "downloading", progress: 0 } }),
      "/live/catalog/job": () => ({ body: { id: "job-1", state: "downloading", progress: 0.1, message: "Downloading: 10%" } }),
    },
  });
  page.click(page.$("intake-tab-url"));
  const ranges = () => page.doc.querySelectorAll("[data-url-range]").map((el) => el.hidden);
  assert.deepEqual(ranges(), [true, true]);
  page.$("url-input").value = "https://rutube.ru/video/abc/";
  page.change(page.$("url-span"), "all");
  assert.deepEqual(ranges(), [true, true]);
  page.click(page.$("url-import-btn"));
  await flush(10);
  assert.equal(JSON.parse(page.req("POST", "/live/catalog/import-url")[0].body).minutes, "all");

  page.change(page.$("url-span"), "range");
  assert.deepEqual(ranges(), [false, false]);
  page.$("url-from").value = "13";
  page.$("url-for").value = "240";
  page.$("url-import-btn").disabled = false;
  page.click(page.$("url-import-btn"));
  await flush(10);
  const body = JSON.parse(page.req("POST", "/live/catalog/import-url")[1].body);
  assert.deepEqual([body.start_minute, body.minutes], [13, 240]);
});

test("a parliamentlive.tv link loads that day's agenda, and importing it sends the chosen item", async () => {
  const event = "12345678-abcd-4ef0-9abc-123456789abc";
  const agenda = { title: "House of Commons", house: "Commons", video_start: "2026-12-03T11:30:00Z", timezone: "Europe/London",
    items: [{ label: "Prayers", t: 0, end_t: 120, speakers: [] },
      { label: "Oral Questions: Treasury", t: 300, end_t: 2100, speakers: ["Rachel Reeves", "Mel Stride"] }] };
  const page = await boot({
    routes: {
      "/live/catalog/agenda": (req) => (req.params.get("event") === event ? { body: agenda } : { status: 404, body: {} }),
      "POST /live/catalog/import": () => ({ body: { id: "job-p" } }),
      "/live/catalog/job": () => ({ body: { id: "job-p", state: "downloading", progress: 0.25, message: "Downloading…" } }),
    },
  });
  page.click(page.$("intake-tab-url"));
  page.type(page.$("url-input"), `https://parliamentlive.tv/Event/Index/${event}`);
  assert.equal(page.req("GET", "/live/catalog/agenda").length, 0, "waits for the typing to stop");
  await page.clock.tick(350);
  assert.equal(page.req("GET", "/live/catalog/agenda").length, 1);
  assert.equal(page.$("url-parl").hidden, false);
  const items = page.$("url-parl-agenda").querySelectorAll("[data-parl-item]");
  assert.deepEqual(items.map((b) => b.querySelector("b").textContent), ["Whole sitting", "Prayers", "Oral Questions: Treasury"]);
  assert.deepEqual(items.map((b) => b.getAttribute("aria-pressed")), ["true", "false", "false"]);
  assert.equal(items[2].querySelector("time").textContent, "11:35 · 30:00");
  assert.equal(items[2].querySelector(".parl-speakers").textContent, "Rachel Reeves, Mel Stride");

  page.click(items[2].querySelector("b"));
  assert.deepEqual(page.$("url-parl-agenda").querySelectorAll("[data-parl-item]").map((b) => b.getAttribute("aria-pressed")), ["false", "false", "true"]);
  page.click(page.$("url-import-btn"));
  await flush(10);
  assert.equal(page.req("POST", "/live/catalog/import-url").length, 0, "the official log route, not a plain download");
  assert.deepEqual(JSON.parse(page.req("POST", "/live/catalog/import")[0].body), { event, title: "Oral Questions: Treasury", house: "House of Commons",
    video_start: "2026-12-03T11:30:00Z", from_t: 295, minutes: 30 });
  assert.equal(page.$("url-job").querySelector(".progress i").getAttribute("style"), "width:25%");
  assert.equal(page.$("url-job").querySelector(".hint").textContent, "Downloading…");
  assert.equal(page.$("url-import-btn").disabled, true, "busy until the job ends");

  // a link that is not a parliamentlive event hides the agenda again
  page.type(page.$("url-input"), "https://example.org/video");
  await page.clock.tick(350);
  assert.equal(page.$("url-parl").hidden, true);
});

// ================================================================== jobs
test("the jobs stream moves the stage pills, progress and the Desk badge, and Cancel posts to the job", async () => {
  const page = await boot({
    sessions: ARCHIVE(),
    routes: {
      "POST /live/jobs/job-a/cancel": () => ({ body: { job: { id: "job-a", state: "cancelled", stage: "cancelled", updated_at: recent("2026-12-07T12:05:00Z") } } }),
    },
  });
  assert.equal(page.$("jobs-section").hidden, true);
  assert.equal(page.$("desk-job-badge").hidden, true);
  const es = page.jobStream();
  const base = { id: "job-a", kind: "analysis", session: "2026-12-01-upload-budget-120000", title: "Budget statement",
    created_at: recent("2026-12-07T12:00:00Z"), updated_at: recent("2026-12-07T12:01:00Z") };
  es.emit({ type: "job", job: { ...base, state: "running", stage: "transcribing", progress: 0.4 } });
  const card = () => page.$("jobs-strip").querySelector(".job-card");
  const pills = () => card().querySelectorAll(".job-stages li").map((li) => [li.textContent, li.dataset.state]);
  assert.equal(page.$("jobs-section").hidden, false);
  assert.equal(card().dataset.state, "busy");
  assert.deepEqual(pills().slice(0, 4), [["Queued", "done"], ["Converting", "done"], ["Transcribing", "busy"], [EN["jobs.stage_analyse"], ""]]);
  assert.equal(pills().length, 7, "a batch analysis shows every step");
  assert.equal(card().querySelector("progress").getAttribute("value"), "40");
  assert.equal(card().querySelector(".job-head span").textContent, "40% done");
  assert.equal(page.$("jobs-count").textContent, "1 running");
  const badge = page.$("desk-job-badge");
  assert.deepEqual([badge.hidden, badge.textContent, badge.dataset.state], [false, "1", "busy"]);
  assert.equal(card().querySelector('[data-open="2026-12-01-upload-budget-120000"]').textContent, EN["jobs.open"]);

  es.emit({ ...base, state: "running", stage: "factchecking", progress: 0.8 });       // a bare job event works too
  assert.deepEqual(pills().slice(2, 5).map(([, s]) => s), ["done", "done", "busy"]);
  assert.equal(card().querySelector("progress").getAttribute("value"), "80");

  // a second, import job arrives in a snapshot
  es.emit({ type: "jobs", jobs: [{ id: "job-b", kind: "import", title: "Lords", state: "downloading", stage: "downloading", progress: 0.1, updated_at: recent("2026-12-07T12:02:00Z") }] });
  assert.equal(page.$("jobs-strip").querySelectorAll(".job-card").length, 2);
  assert.equal(badge.textContent, "2");
  assert.deepEqual(page.$("jobs-strip").querySelectorAll(".job-card")[0].querySelectorAll(".job-stages li").map((li) => li.textContent),
    ["Queued", EN["jobs.stage_download"], EN["jobs.stage_done"]], "an import only downloads");

  const confirms = page.calls.confirms.length;
  page.click(page.$("jobs-strip").querySelector('[data-job-cancel="job-a"]'));
  await flush(5);
  assert.equal(page.calls.confirms.length, confirms + 1);
  assert.equal(page.calls.confirms.at(-1), fill("jobs.cancel_confirm", { title: "Budget statement" }));
  assert.equal(page.req("POST", "/live/jobs/job-a/cancel").length, 1);
  const cancelled = page.$("jobs-strip").querySelectorAll(".job-card").find((c) => c.querySelector(".job-head b").textContent === "Budget statement");
  assert.equal(cancelled.dataset.state, "failed");
  assert.ok(cancelled.querySelectorAll(".job-stages li").some((li) => li.textContent === "Cancelled" && li.dataset.state === "failed"));
  assert.equal(cancelled.querySelector("[data-job-cancel]"), null);
  assert.ok(cancelled.querySelector('[data-job-dismiss="job-a"]'));
  assert.equal(badge.textContent, "1");

  // a failure says why, and Dismiss removes it
  es.emit({ id: "job-b", kind: "import", title: "Lords", state: "failed", stage: "failed", message: "Video not found", updated_at: recent("2026-12-07T12:03:00Z") });
  const failed = page.$("jobs-strip").querySelectorAll(".job-card").find((c) => c.querySelector(".job-head b").textContent === "Lords");
  assert.equal(failed.querySelector(".job-error").textContent, fill("jobs.failed_reason", { error: "Video not found" }));
  assert.deepEqual([badge.hidden, badge.dataset.state], [false, "failed"]);
  page.click(failed.querySelector("[data-job-dismiss]"));
  assert.ok(!page.$("jobs-strip").textContent.includes("Lords"));

  // declining the confirm sends nothing
  const decline = await boot({ confirm: () => false });
  decline.jobStream().emit({ id: "job-c", kind: "analysis", title: "Third", state: "queued", stage: "queued" });
  decline.click(decline.$("jobs-strip").querySelector("[data-job-cancel]"));
  await flush(3);
  assert.equal(decline.calls.filter((c) => c.pathname.endsWith("/cancel")).length, 0);
  assert.equal(decline.$("jobs-strip").querySelector(".job-card progress").hasAttribute("value"), false, "queued: an indeterminate bar");
});

// ================================================================== sheets and per-sitting actions
const BRIEFING = {
  headline: "Housing targets dominate the session", summary: "The Prime Minister defended the 1.5 million homes target.",
  sides: [{ side: "Government", case: "On track" }, { side: "Opposition", case: "Missed every year" }],
  flagged: [{ speaker: "Kemi Badenoch", claim: "Not a single home was built", why: "ONS shows 200,000 completions", verdict: "contradicted" }],
  quotes: [{ speaker: "Keir Starmer", quote: "We will build.", source_lang: "en", t_start: 17 }],
  quotes_for_review: 2,
  key_moments: [{ time: "12:04", speaker: "Ed Davey", what: "Asked about care" }],
  watch_next: ["The housing bill's second reading"],
};

test("Briefing opens a preview sheet, and Escape or × closes it", async () => {
  const page = await boot({ sessions: ARCHIVE(), routes: { "POST /live/briefing": () => ({ body: BRIEFING }) } });
  const button = page.$("archive-content").querySelector('[data-briefing="2026-11-18-pmqs"]');
  button.focus();
  page.click(button);
  await flush(5);
  const bd = page.$("sheet-backdrop");
  assert.equal(bd.hidden, false);
  assert.equal(bd.querySelector("#sheet-title").textContent, EN["archive.briefing_title"]);
  const [req] = page.req("POST", "/live/briefing");
  assert.deepEqual([...req.params], [["session", "2026-11-18-pmqs"], ["lang", "en"], ["existing_only", "true"]]);
  const brief = bd.querySelector(".b-page");
  assert.ok(brief);
  assert.equal(brief.querySelector("h2").textContent, "Housing targets dominate the session");
  assert.equal(brief.querySelector(".b-kicker").textContent, "Prime Minister's Questions, 18 Nov 2026");
  assert.deepEqual(brief.querySelectorAll(".b-sides h3").map((h) => h.textContent), ["Government", "Opposition"]);
  assert.equal(brief.querySelector(".b-facts .verdict").textContent, EN["verdict.contradicted"]);
  assert.equal(brief.querySelector(".b-quotes cite").textContent, "Keir Starmer");
  assert.equal(brief.querySelector(".b-quotes a").getAttribute("href"), "?session=2026-11-18-pmqs&t=17");
  assert.match(brief.textContent, /Quotes withheld for review · 2/);
  assert.equal(bd.querySelector("#sheet-copy").hidden, false);
  assert.equal(bd.querySelector("[data-sheet-open]").getAttribute("href"), "?session=2026-11-18-pmqs");

  page.key(bd.querySelector("#sheet-copy"), "Escape");
  assert.equal(bd.hidden, true);
  assert.equal(bd.innerHTML, "");
  assert.equal(page.doc.activeElement, button, "focus returns to the Briefing button");

  // no briefing yet: offer to write one
  page.server.routes["POST /live/briefing"] = (r) => (r.params.get("existing_only") ? { status: 204 } : { body: BRIEFING });
  page.click(page.$("archive-content").querySelector('[data-briefing="2026-11-18-pmqs"]'));
  await flush(5);
  assert.equal(bd.querySelector(".archive-empty b").textContent, EN["archive.briefing_none"]);
  page.click(bd.querySelector("#sheet-generate"));
  await flush(5);
  assert.ok(bd.querySelector(".b-page"));
  assert.equal(page.req("POST", "/live/briefing").at(-1).params.get("existing_only"), null);
  page.click(bd.querySelector(".sheet-close"));
  assert.equal(bd.hidden, true);

  // Open from the sheet goes to the sitting
  page.click(page.$("archive-content").querySelector('[data-briefing="2026-11-18-pmqs"]'));
  await flush(5);
  page.click(bd.querySelector("[data-sheet-open]"));
  await flush(5);
  assert.equal(bd.hidden, true);
  assert.equal(page.location.search, "?session=2026-11-18-pmqs");
});

test("partial recordings show gaps and retry only failed steps, even after a conflict", async () => {
  const id = "2026-11-18-pmqs";
  const path = `/live/sessions/${id}/analyse`;
  const summary = { status: "partial", duration_s: 600, resume_at: 600, next_gap: 0, coverage_pct: 10,
    coverage: [[540, 600]], coverage_s: 60, speech_s: 10, checks_done: 0, checks_total: 2,
    checks_pending: 2, checks_provisional: 1, checks_deferred: 1, failed_phases: { points: 1 }, retryable_phases: { points: 1 } };
  const page = await boot({ sessions: [sitting({ summary })], routes: {
    [`POST ${path}`]: () => ({ status: 409, body: { code: "analysis_exists" } }),
  } });
  const box = page.$("archive-content");
  assert.equal(box.querySelector(".coverage-ribbon i").getAttribute("style"), "left:90%;width:10%");
  assert.equal(box.querySelector(".dossier-foot [data-open]").textContent, "Open");
  assert.match(box.querySelector(".dossier-progress").textContent, /01:00.*00:10.*0\/2.*Pending checks · 2.*Provisional 1.*Deferred 1.*Failed steps 1.*key points 1/);
  page.click(box.querySelector(`[data-menu="${id}"]`));
  page.click(box.querySelector('[data-action="retry"]'));
  await flush(10);
  assert.deepEqual(page.req("POST", path).map((r) => JSON.parse(r.body)), [{ retry_failed: true }]);
  assert.equal(page.calls.confirms.length, 0);
  page.jobStream().emit({ type: "job", job: { id: "partial", kind: "batch_analyse", session: id, state: "partial", stage: "partial" } });
  const card = page.$("jobs-strip").querySelector(".job-card");
  assert.equal(card.querySelector(".job-head span").textContent, "Partial");
  assert.equal(card.querySelector("progress"), null);
  assert.equal(card.querySelector("[data-job-cancel]"), null);
  assert.ok(card.querySelector("[data-open]"));
});

test("reanalysis confirms existing results before requesting a replacement", async () => {
  const id = "2026-12-01-upload-budget-120000";
  const path = `/live/sessions/${id}/analyse`;
  for (const accept of [false, true]) {
    const page = await boot({ sessions: ARCHIVE(), confirm: () => accept, routes: {
      [`POST ${path}`]: (req) => JSON.parse(req.body).replace
        ? { body: { job_id: "new" } } : { status: 409, body: { code: "analysis_exists" } },
    } });
    page.click(page.$("archive-content").querySelector(`[data-menu="${id}"]`));
    page.click(page.$("archive-content").querySelector('.overflow-menu [data-action="analyse"]'));
    await flush(10);
    assert.deepEqual(page.req("POST", path).map((r) => JSON.parse(r.body)), accept ? [{}, { replace: true }] : [{}]);
    assert.equal(page.calls.confirms.at(-1), fill("archive.reanalyse_confirm", { title: "Budget statement" }));
  }
});

test("archive removal explains retention and the document option in every Desk language", async () => {
  const id = "2026-12-01-upload-budget-120000";
  const path = `/live/sessions/${id}`;
  for (const [lang, terms] of [
    ["en", [/reference documents/i, /event log/i, /backups/i, /shared/i]],
    ["es", [/documentos de referencia/i, /registro de eventos/i, /copias de seguridad/i, /compartida/i]],
    ["ru", [/справочны/iu, /журнал/iu, /резервны/iu, /запись/iu]],
    ["zh", [/参考文件/, /事件日志/, /备份/, /共用/]],
  ]) {
    const page = await boot({ sessions: ARCHIVE(), search: `?lang=${lang}`, confirm: () => false,
      routes: { [`GET ${path}/removal`]: () => ({ body: { recording: "shared", listed_reference_documents: 3 } }) },
    });
    page.click(page.$("archive-content").querySelector(`[data-menu="${id}"]`));
    page.click(page.$("archive-content").querySelector('.overflow-menu [data-action="delete"]'));
    await flush(8);
    const message = page.calls.confirms.at(-1);
    for (const term of terms) assert.match(message, term);
    assert.ok(message.includes(globalThis.I18N.STRINGS[lang]["archive.action_edit"]), message);
    assert.match(message, /3/);
    assert.doesNotMatch(message, /for good|para siempre|навсегда|永久删除/i);
    assert.equal(page.req("DELETE", path).length, 0);
  }
});

test("document errors stay visible and cancelling removal from Edit preserves unsaved changes", async () => {
  const id = "2026-12-01-upload-budget-120000";
  const path = `/live/sessions/${id}`;
  let fail = true;
  const page = await boot({ sessions: ARCHIVE(), confirm: () => false, routes: {
    [`GET ${path}/docs`]: () => fail ? { status: 503 } : { body: { docs: [{ id: "doc_1", label: "Notes" }] } },
    [`DELETE ${path}/docs/doc_1`]: () => ({ status: 500 }),
    [`GET ${path}/removal`]: () => ({ status: 503 }),
  } });
  const edit = async () => {
    page.click(page.$("archive-content").querySelector(`[data-menu="${id}"]`));
    page.click(page.$("archive-content").querySelector('.overflow-menu [data-action="edit"]'));
    await flush(6);
  };
  await edit();
  assert.equal(page.$("edit-ref-docs-list").textContent, EN["desk.ref_docs_load_failed"]);
  page.key(page.$("edit-title"), "Escape");
  fail = false;
  await edit();
  const remove = page.$("edit-ref-docs-list").querySelector("[data-del-doc]");
  page.click(remove);
  await flush(6);
  assert.equal(page.$("sheet-status").textContent, EN["desk.ref_docs_remove_failed"]);
  assert.equal(remove.disabled, false);
  page.$("edit-title").value = "Work in progress";
  page.click(page.$("sheet-backdrop").querySelector('[data-action="delete"]'));
  await flush(6);
  assert.match(page.calls.confirms.at(-1), /reference documents stay on disk/i);
  assert.equal(page.req("DELETE", path).length, 0);
  assert.equal(page.$("edit-title").value, "Work in progress");
});

test("Edit sends PATCH and refreshes the archive; Delete asks first and sends DELETE; a .json dossier is imported", async () => {
  const page = await boot({
    sessions: ARCHIVE(),
    routes: {
      "PATCH /live/sessions/2026-12-01-upload-budget-120000": (req, server) => {
        Object.assign(server.sessions.find((s) => s.id === "2026-12-01-upload-budget-120000"), JSON.parse(req.body));
        return { body: { ok: true } };
      },
      "DELETE /live/sessions/2026-12-01-upload-budget-120000": (req, server) => {
        server.sessions = server.sessions.filter((s) => s.id !== "2026-12-01-upload-budget-120000");
        return { body: { ok: true } };
      },
      "POST /live/sessions/import-dossier": (req, server) => {
        server.sessions.push(sitting({ id: "2026-12-09-dossier-120000", title: "Imported hearing", date: "2026-12-09", imported: true, source_kind: "upload" }));
        return { body: { session: "2026-12-09-dossier-120000", title: "Imported hearing" } };
      },
    },
  });
  const id = "2026-12-01-upload-budget-120000";
  const openMenu = () => page.click(page.$("archive-content").querySelector(`[data-menu="${id}"]`));
  openMenu();
  const menu = page.$("archive-content").querySelector(".overflow-menu");
  assert.ok(menu);
  assert.equal(page.$("archive-content").querySelector(`[data-menu="${id}"]`).getAttribute("aria-expanded"), "true");
  const labels = menu.querySelectorAll("[role=menuitem]").map((m) => m.textContent);
  assert.ok(labels.includes(EN["archive.action_edit"]) && labels.includes(EN["archive.action_delete"]) && labels.includes(EN["archive.action_analyse"]));
  assert.ok(menu.querySelector(`a[href="/live/sessions/${id}/export?format=json"]`));
  assert.ok(menu.querySelector(`a[href="/live/transcript/export?session=${id}&format=srt&mode=original&lang=en"]`));
  assert.equal(page.doc.activeElement, menu.querySelector("[role=menuitem]"));

  page.click(menu.querySelector('[data-action="edit"]'));
  const bd = page.$("sheet-backdrop");
  assert.equal(bd.hidden, false);
  assert.ok(bd.querySelector(".sheet.modal"));
  assert.equal(page.$("edit-title").value, "Budget statement");
  page.$("edit-title").value = "  Autumn Budget 2026 ";
  page.$("edit-date").value = "2019-01-15";
  page.click(page.$("edit-layout").querySelector('[data-value="split"]'));
  assert.equal(page.$("edit-layout").querySelector('[data-value="split"]').getAttribute("aria-checked"), "true");
  page.$("edit-briefing").value = "Fiscal rules";
  page.$("edit-question").value = "Is the budget balanced?";
  page.$("edit-terms").value = "Rachel Reeves\nMel Stride, Shadow Chancellor";
  const listed = page.req("GET", "/live/sessions").length;
  page.click(page.$("edit-save"));
  await flush(10);
  const [patch] = page.req("PATCH", `/live/sessions/${id}`);
  assert.deepEqual(JSON.parse(patch.body), { title: "Autumn Budget 2026", as_of: "2019-01-15", evidence_mode: "historical", layout: "split", briefing: "Fiscal rules",
    question: "Is the budget balanced?", context_bias: ["Rachel Reeves", "Mel Stride", "Shadow Chancellor"] });
  assert.equal(page.$("sheet-status").textContent, EN["archive.edit_saved"]);
  assert.ok(page.req("GET", "/live/sessions").length > listed, "the archive is fetched again");
  assert.equal(page.$("archive-content").querySelector(`[data-session="${id}"] h3 a`).textContent, "Autumn Budget 2026");
  await page.clock.tick(600);
  assert.equal(bd.hidden, true, "the sheet closes after saving");

  // a refused edit keeps the sheet open with the server's reason
  page.server.routes[`PATCH /live/sessions/${id}`] = () => ({ status: 400, body: { error: "Title too long." } });
  openMenu();
  page.click(page.$("archive-content").querySelector('.overflow-menu [data-action="edit"]'));
  page.click(page.$("edit-save"));
  await flush(10);
  assert.equal(page.$("sheet-status").textContent, "Title too long.");
  assert.equal(page.$("sheet-status").dataset.tone, "error");
  page.key(page.$("edit-title"), "Escape");
  assert.equal(bd.hidden, true);

  // Delete: nothing without confirming
  page.context.confirm = () => false;
  openMenu();
  page.click(page.$("archive-content").querySelector('.overflow-menu [data-action="delete"]'));
  await flush(5);
  assert.equal(page.req("DELETE", `/live/sessions/${id}`).length, 0);
  page.context.confirm = (msg) => { page.calls.confirms.push(msg); return true; };
  openMenu();
  page.click(page.$("archive-content").querySelector('.overflow-menu [data-action="delete"]'));
  await flush(10);
  assert.equal(page.req("DELETE", `/live/sessions/${id}`).length, 1);
  const notice = page.calls.confirms.at(-1);
  assert.ok(notice.includes(fill("archive.delete_body", { title: "Autumn Budget 2026" })));
  assert.match(notice, /reference documents/i);
  assert.match(notice, /event log/i);
  assert.match(notice, /backups/i);
  assert.equal(page.$("toasts").firstElementChild.textContent, fill("archive.deleted", { title: "Autumn Budget 2026" }));
  assert.ok(!cardIds(page).includes(id));
  // built-in sittings cannot be deleted, only reset
  page.click(page.$("archive-content").querySelector('[data-menu="2026-11-18-pmqs"]'));
  assert.equal(page.$("archive-content").querySelector('.overflow-menu [data-action="delete"]'), null);
  assert.ok(page.$("archive-content").querySelector('.overflow-menu [data-action="reset"]'));
  page.click(page.doc.body);
  assert.equal(page.$("archive-content").querySelector(".overflow-menu"), null, "a click elsewhere closes the menu");

  // a dossier
  page.$("dossier-file").files = [new File(['{"session":{"title":"Imported hearing"}}'], "hearing.json", { type: "application/json" })];
  page.change(page.$("dossier-file"));
  await flush(10);
  const [dossier] = page.req("POST", "/live/sessions/import-dossier");
  assert.ok(dossier.body instanceof FormData);
  assert.equal(dossier.body.get("file").name, "hearing.json");
  assert.equal(page.$("dossier-status").textContent, fill("desk.import_dossier_done", { title: "Imported hearing" }));
  assert.equal(page.$("dossier-status").dataset.tone, "ok");
  assert.ok(cardIds(page).includes("2026-12-09-dossier-120000"));

  // a dossier chosen in the upload box is imported, not uploaded as media
  page.$("up-file").files = [new File(["{}"], "other.json", { type: "application/json" })];
  page.change(page.$("up-file"));
  await flush(10);
  assert.equal(page.req("POST", "/live/sessions/import-dossier").length, 2);
  assert.equal(page.req("POST", "/live/upload").length, 0);
});

// ================================================================== search
test("the Desk search lists claims, sittings and speakers, and a claim jumps to its moment in the sitting", async () => {
  const results = {
    sittings: [{ session_id: "2026-11-18-pmqs", title: "Prime Minister's Questions", date: "2026-11-18", house: "House of Commons", source_kind: "builtin", source_language: "en" }],
    claims: [{ session_id: "2026-11-18-pmqs", session_title: "Prime Minister's Questions", speaker: "Kemi Badenoch", verdict: "contradicted",
      quote: "Not a single home was built", t_audio: 95.6, lang: "en" }],
    speakers: [{ name: "Kemi Badenoch", party: "Conservative", photo: "/media/photos/kb.jpg", sittings: [{ session_id: "2026-11-18-pmqs" }], claims_count: 4 }],
  };
  const page = await boot({ sessions: ARCHIVE(), routes: { "/live/search": () => ({ body: results }) } });
  page.type(page.$("desk-search"), "home");
  assert.equal(page.$("desk-search-clear").hidden, false);
  assert.equal(page.req("GET", "/live/search").length, 0, "debounced");
  await page.clock.tick(220);
  assert.equal(page.req("GET", "/live/search")[0].params.get("q"), "home");
  assert.equal(page.$("search-section").hidden, false);
  assert.equal(page.$("search-title").textContent, fill("archive.search_title", { q: "home" }));
  const box = page.$("search-results");
  assert.deepEqual(box.querySelectorAll(".search-group h3").map((h) => h.textContent), ["Claims 1", "Sittings 1", "Speakers 1"]);
  const claim = box.querySelector(".search-group .search-hit");
  assert.equal(claim.querySelector(".verdict-tag").textContent, EN["archive.verdict_false"]);
  assert.equal(claim.querySelector(".verdict-tag").dataset.verdict, "false");
  assert.equal(claim.querySelector("blockquote").textContent, "“Not a single home was built”");
  assert.equal(claim.querySelector("blockquote mark").textContent, "home", "the query is highlighted");
  assert.equal(claim.querySelector(".hit-meta").textContent, "Kemi Badenoch · Prime Minister's Questions");
  assert.equal(claim.querySelector(".jump").textContent, "Jump to 01:35");
  assert.equal(claim.getAttribute("href"), "?session=2026-11-18-pmqs&t=95");
  const speaker = box.querySelector(".speaker-hit");
  assert.equal(speaker.querySelector("img").getAttribute("src"), "/media/photos/kb.jpg");
  assert.ok(speaker.textContent.includes(fill("archive.speaker_claims", { n: 4 })));

  page.click(claim.querySelector("blockquote"));
  await flush(5);
  assert.equal(page.location.search, "?session=2026-11-18-pmqs&t=95");
  assert.ok(!page.deskOpen());
  assert.equal(page.$("s-title").textContent, "Prime Minister's Questions");

  // a modified click keeps the link for a new tab
  page.APP.showDesk();
  const before = page.location.search;
  const ev = page.click(page.$("search-results").querySelector(".search-hit"), { metaKey: true });
  assert.equal(ev.defaultPrevented, false);
  assert.equal(page.location.search, before);

  // Escape clears; without the search endpoint the known sittings still match
  page.key(page.$("desk-search"), "Escape");
  assert.equal(page.$("desk-search").value, "");
  assert.equal(page.$("search-section").hidden, true);
  page.server.routes["/live/search"] = () => ({ status: 500, body: {} });
  page.type(page.$("desk-search"), "senado");
  await page.clock.tick(220);
  assert.equal(page.$("search-results").querySelector('[data-tone="error"]').textContent, EN["archive.search_failed"]);
  assert.equal(page.$("search-results").querySelector(".hit-title").textContent, "Debate en el Senado");
});

// ================================================================== ⌘K
test("⌘K and the sitting button open the palette, which filters actions and sittings and runs the choice with Enter", async () => {
  const page = await boot({ sessions: ARCHIVE(), search: "?lang=en", routes: { "/live/search": () => ({ body: { claims: [
    { session_id: "2026-11-18-pmqs", quote: "Not a single home was built", speaker: "Kemi Badenoch", t_audio: 95 }] } }) } });
  const bd = page.$("palette-backdrop");
  const search = page.$("desk-search");
  search.focus();
  page.key(search, "k", { metaKey: true });
  assert.ok(page.PALETTE.isOpen);
  assert.equal(bd.hidden, false);
  assert.ok(page.doc.body.classList.contains("palette-open"));
  const input = page.$("palette-input");
  assert.equal(page.doc.activeElement, input);
  const groups = () => bd.querySelectorAll(".palette-group").map((g) => g.textContent);
  const labels = () => bd.querySelectorAll(".palette-item .pi-label").map((l) => l.textContent);
  assert.deepEqual(groups(), [EN["palette.group_recent"], EN["palette.group_actions"]]);
  assert.equal(labels()[0], "Live browser tab", "the newest sitting first");
  assert.ok(labels().includes(EN["palette.action_desk"]) && labels().includes(EN["palette.action_upload"]));
  assert.equal(bd.querySelector(".palette-item").getAttribute("aria-selected"), "true");

  page.type(input, "senado");
  assert.deepEqual(labels(), ["Debate en el Senado"]);
  assert.deepEqual(groups(), [EN["palette.group_sittings"]]);
  page.type(input, "upld");                       // fuzzy
  assert.equal(labels()[0], EN["palette.action_upload"]);
  page.type(input, "zzzzqqq");
  assert.equal(bd.querySelector(".palette-empty").textContent, EN["palette.empty"]);

  // claims from the archive search join after a pause
  page.type(input, "single home");
  await page.clock.tick(260);
  assert.ok(groups().includes(EN["palette.group_claims"]));
  assert.ok(labels().includes("Not a single home was built"));

  // arrows move the selection, Enter runs it
  page.type(input, "");
  page.key(input, "ArrowDown");
  page.key(input, "ArrowDown");
  const selected = () => bd.querySelectorAll(".palette-item").findIndex((li) => li.getAttribute("aria-selected") === "true");
  assert.equal(selected(), 2);
  assert.equal(input.getAttribute("aria-activedescendant"), "palette-item-2");
  page.key(input, "ArrowUp");
  assert.equal(selected(), 1);
  page.key(input, "Enter");
  await flush(5);
  assert.ok(!page.PALETTE.isOpen);
  assert.equal(bd.hidden, true);
  assert.equal(page.location.search, "?session=2026-12-03-upload-duma-120000&lang=en", "the second most recent sitting");
  assert.equal(page.context.I18N.uiLang, "en", "?lang= keeps the interface language across the move");
  assert.ok(!page.deskOpen());

  // from the Chamber: the sitting button opens it, and the live sitting and its actions come first
  page.$("sitting-btn").focus();
  page.click(page.$("sitting-btn"));
  assert.ok(page.PALETTE.isOpen);
  assert.ok(labels().includes(EN["palette.action_briefing"]));
  page.key(page.$("palette-input"), "Escape");
  assert.ok(!page.PALETTE.isOpen);
  assert.equal(page.doc.activeElement, page.$("sitting-btn"), "focus goes back");
  assert.ok(!page.doc.body.classList.contains("palette-open"));

  // Ctrl+K toggles; typing in another field never opens it
  page.key(page.doc.body, "k", { ctrlKey: true });
  assert.ok(page.PALETTE.isOpen);
  page.key(page.$("palette-input"), "k", { ctrlKey: true });
  assert.ok(!page.PALETTE.isOpen);
  page.key(page.$("up-title"), "k", { metaKey: true });
  assert.ok(!page.PALETTE.isOpen);

  // an action: Upload a file goes to the Desk with the upload tab
  page.PALETTE.open({ query: "" });
  page.type(page.$("palette-input"), EN["palette.action_url"]);
  page.key(page.$("palette-input"), "Enter");
  await flush(5);
  assert.ok(page.deskOpen());
  assert.equal(page.$("intake-panel-url").hidden, false);
  assert.equal(page.doc.activeElement, page.$("url-input"));
});

test("staged reference documents upload on sitting creation and briefing sheets expose Word and PDF links", async () => {
  const uploaded = [];
  const page = await boot({
    sessions: ARCHIVE(),
    routes: {
      "POST /live/tab": () => ({ body: { session: "2026-12-08-tab-new" } }),
      "POST /live/sessions/2026-12-08-tab-new/docs": (req) => { uploaded.push(req); return { status: 201, body: { ok: true, doc: { id: "doc_1" } } }; },
      "POST /live/briefing": () => ({ body: { headline: "Budget brief", summary: "Summary text.", sides: [], flagged: [], quotes: [] } }),
    },
  });

  // Stage a reference doc in intake
  const refInput = page.$("ref-docs-file");
  refInput.files = [new File(["Clause 8 funds £12bn grid upgrades."], "energy-bill.txt", { type: "text/plain" })];
  page.change(refInput);
  assert.equal(page.$("ref-docs-count").hidden, false);
  assert.equal(page.$("ref-docs-count").textContent, "1");
  assert.ok(page.$("ref-docs-list").textContent.includes("energy-bill.txt"));

  // Briefing sheet exposes Word (.docx) and Print/PDF memo export links
  page.click(page.$("archive-content").querySelector('[data-briefing="2026-11-18-pmqs"]'));
  await flush(6);
  assert.equal(page.$("sheet-docx").hidden, false);
  assert.ok(page.$("sheet-docx").getAttribute("href").includes("/live/briefing/export?session=2026-11-18-pmqs&format=docx"));
  assert.equal(page.$("sheet-memo").hidden, false);
  assert.ok(page.$("sheet-memo").getAttribute("href").includes("/live/briefing/export?session=2026-11-18-pmqs&format=html"));
  page.click(page.$("sheet-backdrop").querySelector("[data-sheet-close]"));

  // Creating a tab sitting uploads staged reference docs automatically
  page.click(page.$("intake-tab-tab"));
  page.click(page.$("tab-create"));
  await flush(8);
  assert.equal(uploaded.length, 1);
  assert.equal(page.$("ref-docs-count").hidden, true);
});

test("a reference document marked as a Bill print carries its metadata, in the intake panel and in the Edit sheet", async () => {
  const uploaded = [];
  const sid = "2026-12-01-upload-budget-120000";
  const page = await boot({
    sessions: ARCHIVE(),
    routes: {
      "POST /live/tab": () => ({ body: { session: "2026-12-08-tab-new" } }),
      "POST /live/sessions/2026-12-08-tab-new/docs": (req) => { uploaded.push(req); return { status: 201, body: { ok: true, doc: { id: "doc_1" } } }; },
      [`GET /live/sessions/${sid}/docs`]: () => ({ body: { docs: [
        { id: "b1", label: "Civil Aviation Bill (HL Bill 40)", kind: "bill", bill: { clauses: 97 }, chars: 400000 },
        { id: "doc_" + "a".repeat(64), label: "Briefing book", chars: 1200 },
      ], history: [{ id: "doc_" + "b".repeat(64), label: "Old print", superseded: true, chars: 300 }] } }),
      [`POST /live/sessions/${sid}/docs`]: (req) => {
        uploaded.push(req);
        return req.body.get("kind") === "bill" && !req.body.get("canonical_url")
          ? { status: 400, body: { error: "Give the official URL." } }
          : { status: 201, body: { ok: true, doc: { id: "b2", kind: "bill", bill: { clauses: 3 } } } };
      },
    },
  });

  // Intake panel: one checkbox turns the next upload into a Bill print; missing metadata is refused locally.
  const box = page.$("ref-docs-bill");
  assert.equal(page.$("ref-docs-bill-fields").hidden, true);
  box.checked = true;
  page.change(box);
  assert.equal(page.$("ref-docs-bill-fields").hidden, false);
  assert.ok(page.$("ref-docs-file").getAttribute("accept").includes(".xml"));
  const print = new File(["<akomaNtoso/>"], "hl-bill-40.xml", { type: "application/xml" });
  page.$("ref-docs-file").files = [print];
  page.change(page.$("ref-docs-file"));
  assert.equal(page.$("ref-docs-status").textContent, EN["desk.ref_docs_bill_missing"]);
  assert.equal(page.$("ref-docs-count").hidden, true, "nothing staged without the Bill's metadata");
  page.$("ref-docs-bill-title").value = "Civil Aviation (Consumer Protection and Regulatory Reform) Bill [HL]";
  page.$("ref-docs-bill-id").value = "4125";
  page.$("ref-docs-bill-print").value = "HL Bill 40";
  page.$("ref-docs-bill-date").value = "2026-07-14";
  page.$("ref-docs-bill-url").value = "https://bills.parliament.uk/publications/67252/documents/8626";
  page.$("ref-docs-file").files = [print];
  page.change(page.$("ref-docs-file"));
  assert.equal(page.$("ref-docs-count").textContent, "1");
  assert.ok(page.$("ref-docs-list").querySelector("[data-bill] .ref-doc-badge"));
  assert.equal(box.checked, false, "the toggle resets, so the next document is generic");
  // A generic document in the same panel stays generic.
  page.$("ref-docs-file").files = [new File(["Notes"], "notes.txt", { type: "text/plain" })];
  page.change(page.$("ref-docs-file"));
  assert.equal(page.$("ref-docs-count").textContent, "2");

  page.click(page.$("intake-tab-tab"));
  page.click(page.$("tab-create"));
  await flush(8);
  assert.equal(uploaded.length, 2, "each document is uploaded once, through the one reference route");
  const [billForm, genericForm] = uploaded.map((req) => req.body);
  assert.equal(billForm.get("kind"), "bill");
  assert.equal(billForm.get("bill_id"), "4125");
  assert.equal(billForm.get("print_label"), "HL Bill 40");
  assert.equal(billForm.get("published_on"), "2026-07-14");
  assert.equal(billForm.get("canonical_url"), "https://bills.parliament.uk/publications/67252/documents/8626");
  assert.equal(billForm.get("file").name, "hl-bill-40.xml");
  assert.equal(genericForm.get("kind"), null);

  // Edit sheet: the same form adds a print to an existing sitting; the list shows Bills with their clause count.
  page.click(page.$("archive-content").querySelector(`[data-menu="${sid}"]`));
  page.click(page.$("archive-content").querySelector('.overflow-menu [data-action="edit"]'));
  await flush(6);
  const items = page.$("edit-ref-docs-list").querySelectorAll("li");
  assert.equal(items.length, 3, "one list for Bills, generic documents and historical texts");
  assert.equal(items[1].querySelector("a").getAttribute("href"), `/live/sessions/${sid}/docs/doc_${"a".repeat(64)}`);
  assert.match(items[1].textContent, /Version aaaaaaaaaa/);
  assert.match(items[2].textContent, /Previous print/);
  assert.ok(items[0].querySelector(".ref-doc-badge"));
  assert.ok(items[0].textContent.includes("97 clauses"));
  assert.equal(items[1].querySelector(".ref-doc-badge"), null);
  page.$("edit-ref-docs-bill").checked = true;
  page.change(page.$("edit-ref-docs-bill"));
  assert.equal(page.$("edit-ref-docs-bill-fields").hidden, false);
  page.$("edit-ref-docs-bill-title").value = "Civil Aviation Bill";
  page.$("edit-ref-docs-bill-date").value = "2026-10-20";
  page.$("edit-ref-docs-bill-url").value = "https://bills.parliament.uk/publications/68175";
  page.$("edit-ref-docs-file").files = [new File(["%PDF"], "commons-print.pdf", { type: "application/pdf" })];
  page.change(page.$("edit-ref-docs-file"));
  await flush(8);
  const last = uploaded.at(-1).body;
  assert.equal(last.get("kind"), "bill");
  assert.equal(last.get("title"), "Civil Aviation Bill");
  assert.equal(last.get("published_on"), "2026-10-20");
  assert.equal(page.$("edit-ref-docs-bill").checked, false);
});

test("the Edit sheet offers the publication awaiting a print and binds the upload to it explicitly", async () => {
  const uploaded = [];
  const sid = "2026-12-01-upload-budget-120000";
  const page = await boot({
    sessions: ARCHIVE(),
    routes: {
      [`GET /live/sessions/${sid}/docs`]: () => ({ body: { docs: [] } }),
      [`GET /live/sessions/${sid}/bills`]: () => ({ body: { session: sid, bills: { as_of: "2026-07-20", resolved: [], unresolved: [],
        needs_upload: [{ title: "Civil Aviation Bill", bill_id: "4125", house: "Commons", reason: "latest_print_not_indexed",
          choices: [{ publication_id: "67415", title: "Bill 160 as brought from the Lords", house: "Commons", display_date: "2026-07-21",
            url: "https://publications.parliament.uk/pa/bills/cbill/59-01/0160/240160.pdf" }] }] } } }),
      [`POST /live/sessions/${sid}/docs`]: (req) => { uploaded.push(req.body); return { status: 201, body: { ok: true, doc: { id: "b9", kind: "bill", bill: { clauses: 3 } } } }; },
    },
  });
  page.click(page.$("archive-content").querySelector(`[data-menu="${sid}"]`));
  page.click(page.$("archive-content").querySelector('.overflow-menu [data-action="edit"]'));
  await flush(6);
  assert.equal(page.$("edit-ref-docs-bill-pub-row").hidden, false, "the choice sits in the same reference panel");
  assert.equal(page.$("edit-ref-docs-bill-pub").value, "0", "a single choice is preselected: the simple path is deterministic");
  assert.equal(page.$("edit-ref-docs-bill-id").value, "4125");
  assert.equal(page.$("edit-ref-docs-bill-date").value, "", "a later listing cannot supply the print's publication date");
  assert.equal(page.$("edit-ref-docs-bill-print").value, "Bill 160 as brought from the Lords");
  page.$("edit-ref-docs-bill").checked = true;
  page.change(page.$("edit-ref-docs-bill"));
  page.$("edit-ref-docs-bill-date").value = "2026-07-19";
  page.$("edit-ref-docs-file").files = [new File(["%PDF"], "bill-160.pdf", { type: "application/pdf" })];
  page.change(page.$("edit-ref-docs-file"));
  await flush(8);
  const [form] = uploaded;
  assert.equal(form.get("published_on"), "2026-07-19");
  assert.equal(form.get("kind"), "bill");
  assert.equal(form.get("publication_id"), "67415");
  assert.equal(form.get("house"), "Commons");
  assert.equal(form.get("bill_id"), "4125");
  assert.equal(form.get("canonical_url"), "https://publications.parliament.uk/pa/bills/cbill/59-01/0160/240160.pdf");
});

function stageDocs(page, ...files) {
  page.$("ref-docs-file").files = files;
  page.change(page.$("ref-docs-file"));
}
function sendRecording(page, name) {
  page.$("up-file").files = [new File(["media"], name, { type: "video/mp4" })];
  page.change(page.$("up-file"));
  page.click(page.$("up-btn"));
}
const receipt = (id) => ({ status: 201, body: { ok: true, doc: { id } } });

test("interleaved URL and file imports use the documents, Bill metadata and settings captured at submit", async () => {
  let ready = false;
  const page = await boot({ routes: {
    "POST /live/catalog/import-url": () => ({ body: { id: "url-job" } }),
    "/live/catalog/job": () => ({ body: ready ? { id: "url-job", state: "ready", session: "first" } : { state: "queued" } }),
    "POST /live/upload": () => ({ body: { session: "second" } }),
    "POST /live/sessions/first/docs": () => receipt("a"),
    "POST /live/sessions/second/docs": () => receipt("b"),
  } });
  page.click(page.$("intake-tab-url"));
  page.$("url-input").value = "https://example.com/hearing";
  page.$("brief-question").value = "Original question";
  const print = new File(["Bill"], "print.pdf", { type: "application/pdf" });
  page.$("ref-docs-bill").checked = true;
  page.$("ref-docs-bill-title").value = "Original Bill";
  page.$("ref-docs-bill-date").value = "2026-07-14";
  page.$("ref-docs-bill-url").value = "https://example.org/bill";
  stageDocs(page, print);
  page.click(page.$("url-import-btn"));
  page.key(page.$("url-input"), "Enter");
  assert.equal(page.$("ref-docs-count").hidden, true);
  await flush(5);
  assert.equal(page.req("POST", "/live/catalog/import-url").length, 1);
  const link = page.req("POST", "/live/catalog/import-url")[0].json();
  assert.equal(link.mode, "live");
  assert.equal(link.pending_references, 1);
  page.click(page.$("intake-tab-upload"));
  page.$("brief-question").value = "Other question";
  stageDocs(page, new File(["Two"], "second.txt"));
  sendRecording(page, "second.mp4");
  await flush(10);
  assert.equal(page.req("POST", "/live/upload")[0].body.get("pending_references"), "1");
  assert.equal(page.req("POST", "/live/sessions/second/docs")[0].body.get("file").name, "second.txt");
  stageDocs(page, new File(["Three"], "third.txt"));
  ready = true;
  await page.clock.tick(1500);
  await flush(10);
  const [first] = page.req("POST", "/live/sessions/first/docs");
  assert.equal(first.body.get("file").name, "print.pdf");
  assert.equal(first.body.get("title"), "Original Bill");
  assert.equal(page.req("POST", "/live/sessions/first/docs").length, 1);
  const payload = page.req("POST", "/live/sessions/first/analyse")[0].json();
  assert.equal(payload.question, "Original question");
  assert.deepEqual(payload.reference_ids, ["a"]);
  assert.deepEqual(page.req("POST", "/live/sessions/second/analyse")[0].json().reference_ids, ["b"]);
  assert.match(page.$("ref-docs-list").textContent, /third.txt/);
});

test("failed documents hold analysis until a targeted retry or explicit continuation", async () => {
  for (const skip of [false, true]) {
    let failed = true;
    const path = "/live/sessions/saved";
    const page = await boot({ routes: {
      "POST /live/upload": () => ({ body: { session: "saved" } }),
      [`POST ${path}/docs`]: (req) => {
        const name = req.body.get("file").name;
        return failed && name === "bad.txt" ? { status: 400, body: { error: "Rejected <script>" } } : receipt(name);
      },
    } });
    stageDocs(page, new File(["one"], "ok.txt"), new File(["two"], "bad.txt"));
    sendRecording(page, "saved.mp4");
    await flush(10);
    assert.equal(page.req("POST", path + "/analyse").length, 0);
    const pending = page.$("ref-operations");
    assert.match(pending.textContent, /bad.txt/);
    assert.doesNotMatch(pending.textContent, /ok.txt/);
    assert.equal(pending.querySelector("script"), null);
    assert.ok(page.deskOpen());
    failed = false;
    const action = pending.querySelector(skip ? "[data-ref-skip]" : "[data-ref-retry]");
    page.click(action);
    page.click(action);
    await flush(12);
    assert.deepEqual(page.req("POST", path + "/docs").map(r => r.body.get("file").name),
      skip ? ["ok.txt", "bad.txt"] : ["ok.txt", "bad.txt", "bad.txt"]);
    const requests = page.req("POST", path + "/analyse");
    assert.equal(requests.length, 1);
    if (skip) assert.equal(requests[0].json().continue_without_references, true);
    else assert.deepEqual(requests[0].json().reference_ids, ["ok.txt", "bad.txt"]);
    assert.equal(pending.hidden, true);
  }
});

test("a tab sitting waits for a failed attachment to be retried before opening", async () => {
  let attempts = 0;
  const page = await boot({ sessions: [sitting({ id: "s1", tab_audio: true, video: "" })], routes: {
    "POST /live/tab": () => ({ body: { session: "s1" } }),
    "POST /live/sessions/s1/docs": () => ++attempts === 1 ? { body: { ok: false } } : receipt("saved"),
  } });
  page.click(page.$("intake-tab-tab"));
  stageDocs(page, new File(["text"], "first.txt"));
  page.click(page.$("tab-create"));
  await flush(10);
  assert.ok(page.deskOpen());
  assert.equal(attempts, 1);
  page.click(page.$("ref-operations").querySelector("[data-ref-retry]"));
  await flush(10);
  assert.equal(attempts, 2);
  assert.ok(!page.deskOpen());
  assert.equal(page.req("POST", "/live/sessions/s1/analyse").length, 0);
});

test("a polling outage keeps the job assigned and cancellation allows explicit recovery", async () => {
  let calls = 0;
  const page = await boot({ routes: {
    "POST /live/catalog/import-url": () => ({ body: { id: "j" } }),
    "/live/catalog/job": () => ++calls === 1 ? { status: 503 } : { body: { id: "j", state: "cancelled" } },
  } });
  page.click(page.$("intake-tab-url"));
  page.$("url-input").value = "https://example.com/hearing";
  stageDocs(page, new File(["text"], "first.txt"));
  page.click(page.$("url-import-btn"));
  await flush(8);
  const pending = page.$("ref-operations");
  assert.equal(pending.querySelector("[data-ref-restore]"), null);
  stageDocs(page, new File(["text"], "second.txt"));
  await page.clock.tick(1500);
  await flush(8);
  assert.equal(calls, 2);
  assert.equal(page.req("POST", "/live/catalog/import-url").length, 1);
  assert.doesNotMatch(page.$("ref-docs-list").textContent, /first.txt/);
  page.click(pending.querySelector("[data-ref-restore]"));
  assert.match(page.$("ref-docs-list").textContent, /first.txt/);
  assert.match(page.$("ref-docs-list").textContent, /second.txt/);
  assert.ok(pending.hidden);
});

test("after reload, starting a held batch from the archive requires explicit confirmation", async () => {
  const saved = { ...ARCHIVE()[2], pending_references: 1 };
  for (const accept of [false, true]) {
    const page = await boot({ sessions: [saved], confirm: () => accept });
    page.click(page.$("archive-content").querySelector(`[data-menu="${saved.id}"]`));
    page.click(page.$("archive-content").querySelector('.overflow-menu [data-action="analyse"]'));
    await flush(8);
    assert.equal(page.calls.confirms.at(-1), fill("desk.ref_reopen", { title: saved.title }));
    const requests = page.req("POST", `/live/sessions/${saved.id}/analyse`);
    assert.deepEqual(requests.map(req => req.json()), accept ? [{ continue_without_references: true }] : []);
  }
});

test("a queued document can be reclassified as a Bill print, and a batch waits for the staged documents", async () => {
  const order = [];
  const sid = "2026-12-07-upload-doc-first-120000";
  const page = await boot({
    routes: {
      "POST /live/upload": (req) => { order.push(["upload", req.body.get("mode")]); return { body: { session: sid } }; },
      [`POST /live/sessions/${sid}/docs`]: (req) => { order.push(["doc", req.body.get("kind"), req.body.get("title")]); return { status: 201, body: { ok: true, doc: { id: "d" } } }; },
      [`POST /live/sessions/${sid}/analyse`]: () => { order.push(["analyse"]); return { body: { job: { id: "job-1", session: sid, state: "queued" } } }; },
    },
  });
  page.$("ref-docs-file").files = [new File(["Clause 1 text"], "print.pdf", { type: "application/pdf" }),
    new File(["notes"], "notes.md", { type: "text/markdown" })];
  page.change(page.$("ref-docs-file"));
  const mark = (idx) => page.$("ref-docs-list").querySelectorAll("[data-bill-ref]")[idx];
  assert.equal(mark(0).textContent, EN["desk.ref_docs_mark_bill"]);
  page.click(mark(1));
  assert.equal(page.$("ref-docs-status").textContent, EN["desk.ref_docs_bill_type"], "a Markdown note cannot be a Bill print");
  page.click(mark(0));
  assert.equal(page.$("ref-docs-bill").checked, true, "marking opens the Bill fields");
  assert.equal(page.$("ref-docs-status").textContent, EN["desk.ref_docs_mark_hint"]);
  page.$("ref-docs-bill-title").value = "Civil Aviation Bill";
  page.$("ref-docs-bill-date").value = "2026-07-14";
  page.$("ref-docs-bill-url").value = "https://bills.parliament.uk/publications/67252/documents/8626";
  page.click(mark(0));
  assert.ok(page.$("ref-docs-list").querySelectorAll("li")[0].querySelector(".ref-doc-badge"));
  assert.equal(mark(0).textContent, EN["desk.ref_docs_unmark_bill"]);
  assert.equal(page.$("ref-docs-bill").checked, false);

  page.$("up-file").files = [new File(["x"], "doc-first.mp4", { type: "video/mp4" })];
  page.change(page.$("up-file"));
  page.click(page.$("up-btn"));
  await flush(12);
  assert.deepEqual(order, [["upload", "live"], ["doc", "bill", "Civil Aviation Bill"], ["doc", null, null], ["analyse"]],
    "the sitting is created without its job; the documents go first, then the batch starts");
});

test("Desk compares a turn with the parliamentary portrait and confirms only after operator review", async () => {
  const sessions = ARCHIVE(), s = sessions[1];
  Object.assign(s, { video: "/media/example.mp4", country: "uk" });
  const route = "/live/sessions/" + s.id + "/turns/t_1/identity";
  const calls = [];
  const page = await boot({ sessions, routes: {
    "GET /live/state": () => ({body: {turns: [{id: "t_1", speaker_key: "cluster:1",
      t_start: 4, t_end: 30, text: "The recorded words."}], speakers: []}}),
    ["POST " + route]: req => {
      const body = typeof req.body === "string" ? JSON.parse(req.body) : req.body;
      calls.push(body);
      if (body.action !== "lookup") return {body: {confirmed: "Baroness Coffey"}};
      return {body: {candidate: {name: "Baroness Coffey", portrait: "https://members-api.parliament.uk/api/Members/4098/Portrait",
        profile: "https://members.parliament.uk/member/4098/portrait", source: "https://hansard.parliament.uk/",
        quotes: ["one phrase", "another phrase"]}, token: "reviewed-turn"}};
    },
  }});
  page.click(page.$("archive-content").querySelector(`[data-menu="${s.id}"]`));
  page.click(page.$("archive-content").querySelector('.overflow-menu [data-action="edit"]'));
  const panel = page.$("identity-panel");
  panel.open = true;
  await panel.ontoggle();
  page.$("identity-turn").value = "t_1";
  assert.equal(page.$("identity-date").value, "", "a URL or upload date cannot date a parliamentary debate");
  page.$("identity-date").value = "2025-09-19";
  page.$("identity-house").value = "Lords";
  page.$("identity-house").onchange();
  await page.$("identity-lookup").onclick();
  assert.equal(calls.length, 1);
  assert.equal(page.$("identity-preview").querySelector("video").getAttribute("src"), "/media/example.mp4#t=4,30");
  assert.match(page.$("identity-result").querySelector("img").getAttribute("src"), /4098/);
  await page.$("identity-confirm").onclick({currentTarget: page.$("identity-confirm")});
  assert.deepEqual(calls[1], {action: "confirm", token: "reviewed-turn"});
  await page.$("identity-undo").onclick();
  assert.deepEqual(calls[2], {action: "undo", token: "reviewed-turn"});
});

test("An external panel recording keeps hints separate from confirmed turn and quote attribution", async () => {
  const sessions = ARCHIVE(), s = sessions[1];
  Object.assign(s, {video: "/media/panel.mp4", country: "es", review_recorded_speakers: true});
  const original = {id:"panel_2", speaker:"Speaker 2", speaker_key:"cluster:speaker_5", revision:3,
    t_start:15.7, t_end:30.3, text:"The next question."};
  const calls = [];
  let turn = {...original};
  const page = await boot({sessions, routes:{
    "GET /live/state": () => ({body:{turns:[turn], speakers:[]}}),
    ["POST /live/sessions/" + s.id + "/turns/panel_2/identity"]: req => {
      const data = JSON.parse(req.body);
      calls.push(data);
      if (data.action === "read_caption") {
        const suggestion = {source:"chyron", name:"Ana Ruiz", at:data.at};
        turn = {...turn, revision:4, identity_suggestions:[suggestion]};
        return {body:{turn, suggestion}};
      }
      if (data.action === "recording") turn = {...turn, speaker:data.name || original.speaker,
        identity_review_id:"turn-token", identity_evidence:{name:data.name}};
      if (data.action === "undo") turn = {...original};
      return {body:{turn}};
    }
  }});
  page.click(page.$("archive-content").querySelector(`[data-menu="${s.id}"]`));
  page.click(page.$("archive-content").querySelector('.overflow-menu [data-action="edit"]'));
  const panel = page.$("identity-panel");
  panel.open = true;
  await panel.ontoggle();
  assert.equal(page.$("identity-house"), null);
  assert.equal(page.$("identity-video").getAttribute("src"), "/media/panel.mp4#t=15.7,30.3");
  page.$("identity-video").currentTime = 23;
  const caption = page.$("identity-caption");
  await caption.onclick({currentTarget:caption});
  assert.deepEqual(calls, [{action:"read_caption", at:23}]);
  assert.equal(page.$("identity-manual").value, "");
  page.$("identity-hints").querySelector("[data-hint]").onclick();
  assert.equal(page.$("identity-manual").value, "Ana Ruiz");
  await page.$("identity-save").onclick();
  assert.deepEqual(calls[1], {action:"recording", name:"Ana Ruiz", expected:{
    speaker_key:original.speaker_key, text:original.text, t_start:15.7, t_end:30.3, revision:4}});
  assert.equal(page.$("identity-recording").hidden, true);
  await page.$("identity-undo").onclick();
  await page.$("identity-keep").onclick();
  assert.deepEqual(calls[2], {action:"undo", token:"turn-token"});
  assert.equal(calls[3].name, null);
  assert.equal(page.$("identity-recording").hidden, true);
});

test("video highlights play a bounded excerpt with its own verdict, source and full-recording link", async () => {
  const sessions = ARCHIVE(), s = sessions[1];
  Object.assign(s, {video:"/media/panel.mp4", available:true, review_recorded_speakers:true});
  s.summary.turns = 3;
  const base = {turn_id:"t1", speaker:"Speaker 1", start:5, end:18, claim_id:"c1", kind:"position",
    title:"Invest in schools", quote:"I want investment in schools.", explanation:"", sources:[]};
  const checked = {...base, turn_id:"t2", start:37.5, end:56, claim_id:"c2", kind:"misleading",
    title:"Education spending", quote:"Funding has doubled.", explanation:"The figure covers two budget years.",
    sources:[{label:"Budget report", url:"https://www.ons.gov.uk/report", quote:"Across two years."},
      {label:"Stored version", url:"https://docs.arco.local/s/doc_123456abcdef", doc_id:"doc_123456abcdef"}]};
  const page = await boot({sessions, routes:{
    ["GET /live/sessions/" + s.id + "/highlights"]: () => ({body:{moments:[base,checked]}}),
  }});
  const selector = `[data-highlights="${s.id}"]`;
  assert.ok(page.$("archive-content").querySelector(selector));
  const job = {id:"analysis-complete", kind:"batch_analyse", session:s.id, title:s.title,
    updated_at:recent("2026-12-07T12:01:00Z")};
  page.jobStream().emit({...job, state:"running", stage:"factchecking"});
  assert.equal(page.$("jobs-strip").querySelector(selector), null);
  page.jobStream().emit({...job, state:"ready", stage:"ready"});
  page.click(page.$("jobs-strip").querySelector(selector));
  await flush(8);
  assert.match(page.$("highlight-current").textContent, /Key position/);
  assert.doesNotMatch(page.$("highlight-current").textContent, /Budget report/);
  page.click(page.$("sheet-body").querySelector('[data-moment="1"]'));
  const detail = page.$("highlight-current"), video = detail.querySelector("video");
  assert.equal(video.getAttribute("src"), "/media/panel.mp4#t=37.5,56");
  assert.equal(video.paused, false);
  assert.match(detail.textContent, /Misleading/);
  assert.match(detail.textContent, /The figure covers two budget years/);
  assert.equal(detail.querySelector("details a").getAttribute("href"), checked.sources[0].url);
  assert.equal(detail.querySelectorAll("details a")[1].getAttribute("href"), `/live/sessions/${s.id}/docs/doc_123456abcdef`);
  video.currentTime = 56.2;
  video.ontimeupdate();
  assert.equal(video.paused, true);
  assert.match(detail.querySelector("[data-sheet-open]").getAttribute("href"), /t=37/);
  page.click(page.$("sheet-body").querySelector('[data-moment="0"]'));
  assert.doesNotMatch(page.$("highlight-current").textContent, /Misleading|Budget report/);
});

test("archive shows incomplete and stale briefings with links to the saved versions", async () => {
  const id = "2026-11-18-pmqs", previous = "a".repeat(32);
  const report = { ...BRIEFING, stale: true, pending_checks: 2, previous_versions: [previous], version_id: "b".repeat(32) };
  const page = await boot({ sessions: ARCHIVE(), routes: {
    "POST /live/briefing": () => ({ body: report }),
    "GET /live/briefing/status": () => ({ body: { stale: true, version_id: report.version_id } }),
  } });
  page.click(page.$("archive-content").querySelector(`[data-briefing="${id}"]`));
  await flush(5);
  const sheet = page.$("sheet-body");
  assert.match(sheet.querySelector(".b-notice").textContent, /Outdated briefing.*Pending checks · 2/);
  assert.equal(sheet.querySelector(".b-history a").getAttribute("href"),
    `/live/briefing/export?session=${id}&format=html&version=${previous}`);
  page.click(page.$("sheet-copy"));
  await flush(5);
  assert.match(page.$("sheet-status").textContent, /Outdated briefing/);
});
