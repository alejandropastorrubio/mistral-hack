import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { readFileSync } from "node:fs";
import test from "node:test";
import vm from "node:vm";

await import("./i18n.js");
const { t, tx, setSession, attachTranslation, fmtTime, fmtDate, joinCaptions, trim, tokenCount, STRINGS } = globalThis.I18N;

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

  // Pin the legacy copy separately from the new failure message.
  const { "tx.failed": failure, ...legacy } = STRINGS.en;
  assert.equal(failure, "translation unavailable");
  const digest = createHash("sha256").update(JSON.stringify(legacy)).digest("hex");
  assert.equal(digest, "ae4703ea8df0000232d73c103783b7d607e9aa749ae46775feda7eca799d2898");
  for (const lang of ["es", "ru", "zh"]) assert.deepEqual(Object.keys(STRINGS[lang]).sort(), Object.keys(STRINGS.en).sort());
});
