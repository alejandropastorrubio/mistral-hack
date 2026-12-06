import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { readFileSync } from "node:fs";
import test from "node:test";
import vm from "node:vm";

await import("./i18n.js");
const { t, tx, quoteParts, setSession, attachTranslation, fmtTime, fmtDate, joinCaptions, trim, tokenCount, STRINGS } = globalThis.I18N;

test("Russian selects all three integer plural forms, including 21", () => {
  setSession({ source_language: "ru" });
  assert.deepEqual([1, 2, 5, 21].map((n) => t("count.speeches", { n })), [
    "1 выступление", "2 выступления", "5 выступлений", "21 выступление",
  ]);
});

test("Chinese keeps the same form for every count and uses native punctuation", () => {
  setSession({ source_language: "zh" });
  assert.deepEqual([0, 1, 2, 5, 21].map((n) => t("count.points", { n })), [
    "0 个论点", "1 个论点", "2 个论点", "5 个论点", "21 个论点",
  ]);
  assert.equal(t("quote.wrap", { text: "公交线路" }), "「公交线路」");
  assert.equal(trim("公交线路预算", 4), "公交线…");
  assert.equal(trim("公交𠀀线路", 4), "公交𠀀…");
  assert.equal(joinCaptions(["公交", "线路"]), "公交线路");
  assert.equal(tokenCount("公交线路，公开预算"), 8);
});

test("language precedence respects the offered options and unavailable storage", () => {
  const code = readFileSync(new URL("./i18n.js", import.meta.url), "utf8");
  function choose(search, readStored, cfg) {
    const context = vm.createContext({ URLSearchParams, location: { search }, localStorage: { getItem: readStored } });
    vm.runInContext(code, context);
    context.I18N.setSession(cfg);
    return context.I18N.lang;
  }
  const cfg = { source_language: "ru", output_languages: ["en", "ru"] };
  assert.equal(choose("?lang=ru-RU", () => "en", cfg), "ru");
  assert.equal(choose("?lang=missing", () => "en", cfg), "en");
  assert.equal(choose("", () => "es", cfg), "ru");
  assert.equal(choose("", () => { throw new Error("storage denied"); }, cfg), "ru");
  assert.equal(choose("", () => null, {}), "en");
});

test("times use the session timezone and numbers use the viewer's locale", () => {
  setSession({ source_language: "ru", timezone: "Europe/Moscow" });
  assert.equal(fmtTime("2026-12-05T23:30:00Z"), "02:30:00");
  assert.equal(fmtDate("2026-12-05T23:30:00Z", { day: "numeric" }), "6");
  assert.equal(t("count.points", { n: 5000 }), "5\u00a0000 тезисов");
});

test("only an exact, current translation replaces native display text", () => {
  setSession({ source_language: "zh", output_languages: ["en"] });
  const item = {
    source_lang: "zh", revision: 2, source_hash: "current", translation_pending: true,
    argument: "预算", status: "context", quote: "预算尚未公布。",
  };
  const companion = {
    lang: "en", revision: 2, source_hash: "current",
    fields: { argument: "Budget", status: "supported", quote: "DO NOT RENDER", quote_en: "The budget is still unpublished." },
  };
  assert.deepEqual(tx(item, "argument"), { text: "预算", lang: "zh", pending: true });
  for (const stale of [{ revision: 1 }, { source_hash: "stale" }, { lang: "ru" }]) {
    const rejected = { ...companion, ...stale };
    assert.equal(attachTranslation(item, rejected), false);
    assert.deepEqual(tx({ ...item, translation: rejected }, "argument"), { text: "预算", lang: "zh", pending: true });
  }
  assert.equal(attachTranslation(item, companion), true);
  assert.deepEqual(tx(item, "argument"), { text: "Budget", lang: "en", pending: false });
  assert.equal(tx(item, "status").text, "context");
  assert.equal(tx(item, "quote").text, "预算尚未公布。");
  assert.equal(tx(item, "quote_en").text, "The budget is still unpublished.");
  setSession({ source_language: "zh" });
  assert.deepEqual(tx(item, "argument"), { text: "预算", lang: "zh", pending: false });
  setSession({ source_language: "en" });
  assert.deepEqual(tx({ ...item, translation: null, translation_pending: false }, "argument"), { text: "预算", lang: "zh", pending: false });
});

test("evidence quote translations match native sources by URL", () => {
  setSession({ source_language: "en" });
  const item = {
    source_lang: "zh", revision: 1, source_hash: "current",
    sources: [{ url: "/first" }, { url: "/second", quote: "第二条证据" }],
    translation: { lang: "en", revision: 1, source_hash: "current", fields: {
      sources: [{ url: "/second", quote_en: "Second source" }],
    } },
  };
  assert.equal(tx(item, ["sources", 0, "quote_en"]).text, "");
  assert.equal(tx(item, ["sources", 1, "quote_en"]).text, "Second source");
});

test("Latin-script evidence in Russian and Chinese debates keeps English punctuation without a duplicate", () => {
  for (const [lang, native] of [["ru", "Бюджет опубликован."], ["zh", "预算已公布。"]]) {
    const english = "  The café's budget was published. ";
    const item = {
      source_lang: lang, revision: 1, source_hash: "current",
      sources: [{ url: "/english", quote: english }, { url: "/native", quote: native }],
      translation: { lang: "en", revision: 1, source_hash: "current", fields: {
        sources: [{ url: "/english", quote_en: english.trim() }, { url: "/native", quote_en: "The budget was published." }],
      } },
    };
    const path = ["sources", 0, "quote"];
    for (const display of [lang, "en"]) {
      setSession({ source_language: lang, output_languages: [display] });
      const { original, companion } = quoteParts(item, path);
      assert.equal(original.lang, "en");
      assert.equal(original.text, english);
      assert.equal(t("quote.wrap", { text: original.text.trim() }, original.lang), "“The café's budget was published.”");
      assert.equal(companion.text, "");
    }
    const translated = quoteParts(item, ["sources", 1, "quote"]);
    assert.equal(translated.original.lang, lang);
    assert.equal(translated.original.text, native);
    assert.equal(translated.companion.text, "The budget was published.");
    item.translation.fields.sources[1].quote_en = ` ${native} `;
    assert.equal(quoteParts(item, ["sources", 1, "quote"]).companion.text, "");
  }
});

test("dashboard language changes only request an existing briefing", async () => {
  const elements = new Map();
  const noOp = () => {};
  const element = () => ({
    hidden: true, children: [], dataset: {}, options: [{}, {}],
    classList: { add: noOp, remove: noOp, toggle: noOp },
    addEventListener: noOp, removeAttribute: noOp, setAttribute: noOp,
    append(child) { this.children.push(child); },
    querySelector: () => element(), querySelectorAll: () => [],
  });
  const getElementById = (id) => {
    if (!elements.has(id)) elements.set(id, element());
    return elements.get(id);
  };
  const benches = { children: [element(), element()] };
  const cfg = {
    id: "s", title: "Бюджет", source_language: "ru", output_languages: ["en", "ru"],
    available: true, date: "2026-12-01", clip_start_utc: "2026-12-01T12:00:00Z",
  };
  const state = {
    seq: 1, speakers: [], claims: [], checks: [], topics: [], turns: [], insights: [], floor: [], divisions: [],
    briefing: null,
  };
  const requests = [];
  let subscriptions = 0;
  const context = vm.createContext({
    URLSearchParams, location: { search: "?session=s" },
    document: {
      getElementById, addEventListener: noOp, createElement: element, querySelectorAll: () => [],
      querySelector: (selector) => selector === ".benches" ? benches : element(),
    },
    addEventListener: noOp, setInterval: noOp,
    ResizeObserver: class { observe() {} },
    MutationObserver: class { observe() {} },
    EventSource: class { constructor() { subscriptions++; } close() {} },
    fetch: async (path, options) => {
      const { pathname, searchParams } = new URL(path, "http://test");
      if (pathname === "/live/briefing") requests.push({ method: options.method, params: searchParams });
      const body = pathname === "/live/sessions" ? { sessions: [cfg] } : structuredClone(state);
      return { ok: true, status: 200, json: async () => pathname === "/live/briefing" ? body.briefing : body };
    },
  });
  context.window = context;
  for (const file of ["i18n.js", "app.js"]) {
    vm.runInContext(readFileSync(new URL(`./${file}`, import.meta.url), "utf8"), context, { filename: file });
  }
  const flush = () => new Promise(setImmediate);
  await flush();
  assert.equal(subscriptions, 1, getElementById("screen-note").textContent);

  context.I18N.set("en");
  await flush();
  assert.equal(subscriptions, 2);
  assert.deepEqual(requests, []);

  state.briefing = { headline: "Бюджет", until: 20, turns: 2 };
  context.I18N.set("ru");
  await flush();
  assert.equal(subscriptions, 3);
  assert.equal(requests.length, 1);
  assert.equal(requests[0].method, "POST");
  assert.equal(requests[0].params.get("existing_only"), "true");
});

test("an exact terminal failure shows native text and clears the pending marker", () => {
  setSession({ source_language: "zh", output_languages: ["en"] });
  const item = { source_lang: "zh", revision: 2, source_hash: "current", summary: "预算", translation_pending: true };
  const failed = { lang: "en", revision: 2, source_hash: "current", status: "failed" };
  for (const stale of [{ revision: 1 }, { source_hash: "old" }, { lang: "ru" }]) {
    assert.equal(attachTranslation(item, { ...failed, ...stale }), false);
    assert.deepEqual(tx(item, "summary"), { text: "预算", lang: "zh", pending: true });
  }
  assert.equal(attachTranslation(item, failed), true);
  assert.equal(item.translation, null);
  assert.deepEqual(tx(item, "summary"), { text: "预算", lang: "zh", pending: false, failed: true });
  assert.equal(t("tx.failed"), "translation unavailable");
  assert.equal(t("tx.failed", null, "ru"), "перевод недоступен");
  setSession({ source_language: "zh" });
  assert.deepEqual(tx(item, "summary"), { text: "预算", lang: "zh", pending: false });
});

test("English keeps the existing dashboard copy, including punctuation and plurals", () => {
  setSession({ source_language: "en" });
  const examples = [
    ["card.more_points", { n: 1 }, "Show 1 more point"],
    ["card.more_points", { n: 2 }, "Show 2 more points"],
    ["proof.took", { s: 4, n: 0 }, "Checked live in 4 s, against 0 official sources."],
    ["proof.took", { s: 4, n: 1 }, "Checked live in 4 s, against 1 official source."],
    ["verdict.unverified", null, "Can't verify"],
    ["source.state", null, "State source"],
    ["source.snippet", null, "Search excerpt"],
    ["count.speeches", { n: 2 }, "2 speeches"],
    ["result.approved_by", { n: 1 }, "Approved by 1 votes"],
    ["checks.searching", null, "Searching official sources…"],
    ["brief.written_meta", { s: 4, n: 2 }, "Written live in 4 s from 2 speeches."],
    ["setup.create_btn", null, "Create the debate"],
  ];
  for (const [key, vars, expected] of examples) assert.equal(t(key, vars), expected, key);

  // Pin the legacy copy separately from the messages added after it.
  const added = {
    "tx.failed": "translation unavailable",
    "player.note_rejected": "The transcription service rejected the API key. Check MISTRAL_API_KEY and restart the server.",
    "player.note_stopped": "The live connection stopped. Press play to reconnect.",
    "mic.note_stopped": "The live connection stopped. Press Resume to reconnect.",
  };
  for (const [key, text] of Object.entries(added)) assert.equal(STRINGS.en[key], text, key);
  const legacy = Object.fromEntries(Object.entries(STRINGS.en).filter(([key]) => !(key in added)));
  const digest = createHash("sha256").update(JSON.stringify(legacy)).digest("hex");
  assert.equal(digest, "ae4703ea8df0000232d73c103783b7d607e9aa749ae46775feda7eca799d2898");
  for (const lang of ["es", "ru", "zh"]) assert.deepEqual(Object.keys(STRINGS[lang]).sort(), Object.keys(STRINGS.en).sort());
});
