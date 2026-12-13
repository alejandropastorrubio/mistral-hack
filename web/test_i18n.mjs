import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { readFileSync } from "node:fs";
import test from "node:test";
import vm from "node:vm";

await import("./i18n.js");
const TOUR_KEY = /^(tour|qtour|settings)\./;
const DESK_KEY = /^(desk|palette|jobs|archive)\./;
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

// A minimal DOM: enough for app.js to boot, hydrate and run both tours.
function loadDashboard({ search = "?session=s", cfg, state, storage = null, respond = null, globals = {} }) {
  const elements = new Map();
  const noOp = () => {};
  const classList = () => {
    const set = new Set();
    return {
      add: (...names) => names.forEach((n) => set.add(n)),
      remove: (...names) => names.forEach((n) => set.delete(n)),
      toggle(name, force) {
        const on = force === undefined ? !set.has(name) : !!force;
        on ? set.add(name) : set.delete(name);
        return on;
      },
      contains: (name) => set.has(name),
    };
  };
  const element = () => {
    const listeners = {};
    return {
    hidden: true, children: [], dataset: {}, options: [{}, {}], textContent: "", style: { setProperty: noOp },
    classList: classList(),
    // handlers are kept so a test can fire an event: el.dispatch("scroll")
    addEventListener(type, fn) { (listeners[type] ||= []).push(fn); },
    dispatch(type, ev = {}) { for (const fn of listeners[type] || []) fn(ev); },
    removeAttribute: noOp, setAttribute: noOp, focus: noOp, remove: noOp, prepend: noOp,
    insertAdjacentHTML(position, html) { this.children.push(html); }, insertBefore: noOp,
    pause: noOp, load: noOp, play: async () => {}, scrollIntoView: noOp, getBoundingClientRect: () => ({ top: 0 }),
    contains: () => false, matches: () => false, closest: () => null, click: noOp,
    append(child) { this.children.push(child); },
    querySelector: () => element(), querySelectorAll: () => [],
    // a canvas: records what is drawn and encodes its size as the JPEG
    getContext() { const el = this; return { drawImage: (...args) => (el.draws ||= []).push(args) }; },
    toDataURL(type) { return `data:${type};base64,${Buffer.from(`${this.width}x${this.height}`).toString("base64")}`; },
    };
  };
  const getElementById = (id) => {
    if (!elements.has(id)) elements.set(id, element());
    return elements.get(id);
  };
  // no classList on purpose: renderSession must hide the benches with .hidden
  const benches = { hidden: false, children: [element(), element()] };
  const created = [];
  const requests = [];
  const counts = { subscriptions: 0 };
  const sources = [];
  const calls = [];
  const downloads = { created: [], revoked: [] };
  const context = vm.createContext({
    URLSearchParams, location: { search }, CSS: { escape: (value) => value },
    ...(storage ? { localStorage: storage } : {}),
    ...globals,
    document: {
      getElementById, addEventListener: noOp, querySelectorAll: () => [],
      createElement: () => { const el = element(); created.push(el); return el; },
      querySelector: (selector) => selector === ".benches" ? benches : element(),
      body: element(),
    },
    addEventListener: noOp, setInterval: noOp, setTimeout: () => 0, clearTimeout: noOp, requestAnimationFrame: noOp,
    matchMedia: () => ({ matches: false }), scrollTo: noOp, scrollY: 0,
    ResizeObserver: class { observe() {} },
    MutationObserver: class { observe() {} },
    EventSource: class { constructor(url) { this.url = url; counts.subscriptions++; sources.push(this); } close() {} },
    URL: class extends URL {
      static createObjectURL(blob) { downloads.created.push(blob); return "blob:test"; }
      static revokeObjectURL(href) { downloads.revoked.push(href); }
    },
    fetch: async (path, options = {}) => {
      const { pathname, searchParams } = new URL(path, "http://test");
      calls.push({ pathname, params: searchParams, method: options.method || "GET", body: options.body });
      if (pathname === "/live/briefing") requests.push({ method: options.method, params: searchParams });
      const custom = respond?.(pathname, searchParams, options);
      if (custom) {
        const reply = await custom;
        return { ok: (reply.status ?? 200) < 400, status: reply.status ?? 200, json: async () => structuredClone(reply.body),
          blob: async () => reply.blob, headers: { get: (name) => reply.headers?.[name.toLowerCase()] ?? null } };
      }
      const body = pathname === "/live/sessions" ? { sessions: [cfg] } : structuredClone(state);
      return { ok: true, status: 200, json: async () => pathname === "/live/briefing" ? body.briefing : body };
    },
  });
  context.window = context;
  for (const file of ["i18n.js", "app.js"]) {
    vm.runInContext(readFileSync(new URL(`./${file}`, import.meta.url), "utf8"), context, { filename: file });
  }
  return { context, getElementById, requests, counts, created, benches, sources, calls, downloads };
}
const flush = async (turns = 1) => { for (let i = 0; i < turns; i++) await new Promise(setImmediate); };
const emptyState = () => ({
  seq: 1, speakers: [], claims: [], checks: [], topics: [], turns: [], insights: [], floor: [], divisions: [],
  briefing: null,
});

test("dashboard language changes only request an existing briefing", async () => {
  const cfg = {
    id: "s", title: "Бюджет", source_language: "ru", output_languages: ["en", "ru"],
    available: true, date: "2026-12-01", clip_start_utc: "2026-12-01T12:00:00Z",
  };
  const state = emptyState();
  const { context, getElementById, requests, counts } = loadDashboard({ cfg, state });
  await flush();
  assert.equal(counts.subscriptions, 1, getElementById("screen-note").textContent);

  context.I18N.set("en");
  await flush();
  assert.equal(counts.subscriptions, 2);
  assert.deepEqual(requests, []);

  state.briefing = { headline: "Бюджет", until: 20, turns: 2 };
  context.I18N.set("ru");
  await flush();
  assert.equal(counts.subscriptions, 3);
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

  // Pin the legacy copy separately from the messages added after it and the tour and settings copy (pinned below).
  const added = {
    "drawer.reset_hint": "Clears the current analysis. The event history stays.",
    "drawer.reset_confirm": "Start over? This clears the current analysis. The recording, documents, event history and backups stay.",
    "tx.failed": "translation unavailable",
    "player.note_rejected": "The transcription service rejected the API key. Check MISTRAL_API_KEY and restart the server.",
    "player.note_stopped": "The live connection stopped. Press play to reconnect.",
    "mic.note_stopped": "The live connection stopped. Press Resume to reconnect.",
    "speaker.unidentified_speaker": "Unidentified speaker",
    "role.candidate": "Candidate",
    "role.moderator": "Moderator",
    "transcript.side_by_side": "Side-by-side translation",
    "transcript.target_lang_aria": "Translation language",
    "transcript.export_mode_aria": "What to download",
    "transcript.export_format_aria": "File format",
    "transcript.mode_original": "Original",
    "transcript.mode_translated": "Translated",
    "transcript.mode_bilingual": "Bilingual",
    "transcript.download": "Download",
    "transcript.downloading": "Preparing the download…",
    "transcript.download_failed": "The download failed. Try again.",
    "transcript.translating": "Translating the transcript…",
    "transcript.unavailable": "Translation is not available right now.",
    "transcript.some_failed": "Some turns could not be translated.",
    "transcript.wait_turn": "The translation appears when this turn ends.",
    // PR 5: browser tab audio, file upload and media URL import
    "setup.country_intl": "International (intl)",
    "media.title_optional": "Title (optional)",
    "media.fact_sources": "Fact-check sources",
    "tab.setup_title": "Listen to a browser tab",
    "tab.setup_hint": "Analyse any tab live: a YouTube video, a stream, a call or a briefing. Your browser shares the tab’s sound as it plays, so nothing is downloaded on the server.",
    "tab.title_placeholder": "Live press briefing",
    "tab.create": "Create and open",
    "tab.creating": "Creating…",
    "tab.create_failed": "Could not create it.",
    "tab.state_off": "Tab audio off",
    "tab.start": "Share a tab",
    "tab.resume": "Share the tab again",
    "tab.hint": "Press Share a tab, choose the tab that is playing and turn on Share tab audio. Chrome and Edge on a computer can share a tab’s sound.",
    "tab.unsupported": "This browser cannot share a tab’s sound. Use Chrome or Edge on a computer.",
    "tab.no_audio": "No sound came with the shared tab. Share it again and turn on Share tab audio.",
    "tab.blocked": "Sharing was cancelled or blocked. Press Share a tab to try again.",
    "tab.ended": "The tab stopped sharing. Press Share the tab again to carry on.",
    "mode.live_tab": "Live from browser tab",
    "upload.setup_title": "Upload an audio or video file",
    "upload.setup_hint": "MP4, WebM, MP3, WAV, M4A, OGG and Opus files play as they are. MKV, MOV, M4V, FLAC and AAC files are converted first.",
    "upload.file": "File",
    "upload.btn": "Upload and open",
    "upload.uploading": "Uploading…",
    "upload.no_file": "Choose a file first.",
    "upload.too_large": "The file is too large.",
    "upload.failed": "Could not upload it.",
    "url_import.setup_title": "Import from a media URL",
    "url_import.setup_hint": "Paste the address of a public video or audio page. Some sites block downloads from servers: if that happens, listen to the tab or upload the file instead.",
    "url_import.url": "Page address",
    "url_import.btn": "Import",
    "url_import.starting": "Starting the download…",
    "url_import.no_url": "Paste an address first.",
    "url_import.failed": "Could not import it.",
    "url_import.ready": "Ready. Opening it…",
    "url_import.lost": "Lost contact with the import. It may still be running.",
    "url_import.blocked_fallback": "Listen to the browser tab instead (it captures the sound live in Chrome or Edge, with no server download), or download the file yourself and upload it.",
    "url_import.use_tab": "Use browser tab audio",
    "url_import.use_upload": "Upload a file",
    // Commercial pilot readiness: Word/PDF briefing exports, BYO reference docs and on-demand verification
    "brief.docx_btn": "Download Word (.docx)",
    "brief.memo_btn": "Print / PDF memo",
    "source.reference": "Reference doc",
    "checks.verify_now": "Verify now",
    "checks.verify_queued": "Verification queued…",
    "checks.verify_failed": "Could not start verification.",
  };
  for (const [key, text] of Object.entries(added)) assert.equal(STRINGS.en[key], text, key);
  const legacy = Object.fromEntries(Object.entries(STRINGS.en).filter(([key]) => !(key in added) && !TOUR_KEY.test(key) && !DESK_KEY.test(key)));
  const digest = createHash("sha256").update(JSON.stringify(legacy)).digest("hex");
  assert.equal(digest, "4d3b36f7a0edd56b05b3813bcc0efe93f4d459bd7fcba463f1fbc5c072258c1d");
  for (const lang of ["es", "ru", "zh"]) assert.deepEqual(Object.keys(STRINGS[lang]).sort(), Object.keys(STRINGS.en).sort());
});

test("every tour, quote-tour and settings key exists in en, ru and zh, and the dashboard only uses those keys", () => {
  const keys = Object.keys(STRINGS.en).filter((key) => TOUR_KEY.test(key));
  assert.ok(keys.length > 70);
  for (const lang of ["ru", "zh"]) {
    for (const key of keys) {
      assert.equal(typeof STRINGS[lang][key], "string", `${lang} ${key}`);
      assert.ok(STRINGS[lang][key].trim(), `${lang} ${key}`);
      assert.deepEqual(STRINGS[lang][key].match(/\{\w+\}/g), STRINGS.en[key].match(/\{\w+\}/g), `${lang} ${key} placeholders`);
    }
  }
  const source = ["app.js", "index.html"].map((file) => readFileSync(new URL(`./${file}`, import.meta.url), "utf8")).join("\n");
  // Quoted keys only; prefixes completed at run time ("qtour.step_" + key) are enumerated below.
  const used = new Set([...source.matchAll(/["'`]((?:tour|qtour|settings)\.[a-z_]*[a-z])["'`]/g)].map((m) => m[1]));
  for (const step of ["watch_commons", "watch_debate", "speaker", "transcript", "argument", "topics", "stand", "compare", "checks", "briefing"]) {
    used.add(`tour.${step}_title`);
  }
  for (const step of ["watch", "speaker", "transcript", "argument", "topics", "stand", "compare", "checks", "briefing"]) {
    used.add(`tour.${step}_text`);
  }
  for (const step of ["voice", "words", "argument", "verdict", "source"]) {
    for (const part of ["step", "title", "copy"]) used.add(`qtour.${part}_${step}`);
  }
  for (const key of used) {
    if (keys.includes(key)) continue;
    assert.fail(`app.js or index.html uses missing key ${key}`);
  }
  // Chinese copy: Simplified characters and Chinese punctuation.
  for (const key of keys) {
    const zh = STRINGS.zh[key];
    assert.doesNotMatch(zh, /[這個與們會議發開論點時間錄證據來結讀聽確實際觀條遞]/u, `${key} uses a Traditional character`);
    assert.doesNotMatch(zh.replace(/\{\w+\}/g, ""), /[,.;:!?"]|\p{Script=Han}\s+[,.]/u, `${key} uses Western punctuation`);
  }
});

test("every Desk, palette, jobs and archive key exists in en, es, ru and zh, and the Desk only uses existing keys", () => {
  const keys = Object.keys(STRINGS.en).filter((key) => DESK_KEY.test(key));
  assert.ok(keys.length > 200, `only ${keys.length} Desk keys`);
  for (const lang of ["en", "es", "ru", "zh"]) {
    for (const key of keys) {
      assert.equal(typeof STRINGS[lang][key], "string", `${lang} ${key}`);
      assert.ok(STRINGS[lang][key].trim(), `${lang} ${key} is empty`);
      assert.deepEqual(STRINGS[lang][key].match(/\{\w+\}/g), STRINGS.en[key].match(/\{\w+\}/g), `${lang} ${key} placeholders`);
      if (lang !== "en") assert.notEqual(STRINGS[lang][key], STRINGS.en[key], `${lang} ${key} is translated`);
    }
  }
  for (const key of keys) {
    const zh = STRINGS.zh[key];
    assert.match(zh, /\p{Script=Han}/u, `${key} has no Han characters`);
    assert.doesNotMatch(zh, /[這個與們會議發開論點時間錄證據來結讀聽確實際觀條遞譯語載檔顯標籤頁傳選擇聲網聯絡務]/u, `${key} uses a Traditional character: ${zh}`);
    assert.doesNotMatch(zh, /[,.;:!?"]/u, `${key} uses Western punctuation: ${zh}`);
  }

  const read = (file) => readFileSync(new URL(`./${file}`, import.meta.url), "utf8");
  const source = ["desk.js", "palette.js", "index.html", "app.js"].map(read).join("\n");
  const quoted = [...source.matchAll(/["'`]((?:desk|archive|jobs|palette|settings)\.[a-z0-9_]*[a-z0-9])["'`]/g)].map((m) => m[1]);
  // Not i18n keys: script and stylesheet names in index.html, and the Desk's remembered view in localStorage.
  const notKeys = new Set(["desk.js", "desk.css", "palette.js", "desk.view"]);
  const used = new Set(quoted.filter((key) => !notKeys.has(key)));
  assert.ok(used.size > 200, `only ${used.size} keys found in the Desk sources`);
  // Prefixes completed at run time, enumerated with every value the code can build.
  const dynamic = {
    "archive.source_": ["parliament", "upload", "url", "tab", "mic"],          // sourceLabel(sourceGroup(kind))
    "archive.status_": ["live", "processing", "ready", "failed", "draft"],      // statusLabel(st)
    "archive.verdict_": ["true", "false", "misleading", "context", "unverified"],
    "jobs.stage_": ["queued", "convert", "download", "transcribe", "analyse", "factcheck", "briefing", "done", "failed", "cancelled"],
    "desk.failed_": ["claims", "reading", "points", "briefing", "checks"],
    "desk.layout_": ["single", "split", "single_hint", "split_hint"],
    "desk.processing_": ["batch", "live", "batch_hint", "live_hint"],
  };
  for (const [prefix, values] of Object.entries(dynamic)) {
    assert.ok(source.includes(prefix), `${prefix} is no longer built at run time; update this list`);
    for (const value of values) used.add(prefix + value);
  }
  const composed = [...source.matchAll(/["'`]((?:desk|archive|jobs|palette)\.[a-z0-9_]*_)\$\{/g)].map((m) => m[1]);
  for (const prefix of composed) assert.ok(prefix in dynamic, `${prefix}\${...} is composed at run time but not enumerated`);
  const missing = [...used].filter((key) => typeof STRINGS.en[key] !== "string");
  assert.deepEqual(missing, [], "the Desk uses keys missing from STRINGS.en");
});

test("English tour and quote-tour copy is unchanged", () => {
  setSession({ source_language: "en" });
  const expected = {
    "tour.start": "Tour",
    "tour.aria": "Guided tour",
    "tour.pause": "Pause tour",
    "tour.play": "Play tour",
    "tour.back": "Back",
    "tour.next": "Next",
    "tour.finish": "Finish",
    "tour.exit": "Exit",
    "tour.exit_aria": "Exit tour",
    "tour.meter_aria": "Tour progress",
    "tour.example_tag": "Recorded example · 15 January 2019",
    "tour.watch_commons_title": "Watch the Commons floor",
    "tour.watch_debate_title": "Watch the debate",
    "tour.watch_text": "Play the recording here. As you listen, the dashboard transcribes the debate and builds a record of each intervention.",
    "tour.speaker_title": "Meet the speaker",
    "tour.speaker_text": "Follow the handover as the speaker changes. Their profile brings together their role, party and contributions to this sitting.",
    "tour.transcript_title": "Hear it in their own words",
    "tour.transcript_text": "Read each turn in order. Select its timestamp to hear the original words in the recording.",
    "tour.argument_title": "Trace an argument",
    "tour.argument_text": "When a turn ends, its card breaks the speech into points. Open a point to inspect its wording and supporting detail.",
    "tour.topics_title": "Follow a topic across speakers",
    "tour.topics_text": "See how different speakers address the same issue. Choose Show in timeline to follow that topic through the debate.",
    "tour.stand_title": "See where speakers stand",
    "tour.stand_text": "The motion anchors the comparison. Speakers are grouped by the position expressed in their remarks, including those whose stance is still unclear.",
    "tour.compare_title": "Compare the speakers",
    "tour.compare_text": "The scorecard collects each speaker’s interventions, how directly they answered and their fact-check results.",
    "tour.checks_title": "Check the evidence",
    "tour.checks_text": "Compare the claim with the verdict, then open the cited source. A claim can remain unverified when the evidence is insufficient.",
    "tour.briefing_title": "Take away the briefing",
    "tour.briefing_text": "Choose Write the briefing to turn the analysed speeches into a report. Once ready, you can copy the key moments and follow-up questions.",
    "qtour.start": "Follow a quote",
    "qtour.start_title": "Follow a quote from speech to source",
    "qtour.unavailable_title": "Available once a checkable quote is extracted",
    "qtour.aria": "Follow a quote",
    "qtour.close_aria": "Close quote tour",
    "qtour.steps_aria": "Quote tour steps",
    "qtour.video_aria": "Tour speech excerpt",
    "qtour.play_excerpt": "Play excerpt",
    "qtour.open_brief": "Open briefing",
    "qtour.restart": "Restart with May’s recorded quote",
    "qtour.pause": "Pause",
    "qtour.play": "Play tour",
    "qtour.back": "Back",
    "qtour.next": "Next",
    "qtour.finish": "Finish",
    "qtour.saved_tag": "Recorded example · 15 Jan 2019",
    "qtour.live_tag": "From this session",
    "qtour.step_voice": "Voice",
    "qtour.step_words": "Words",
    "qtour.step_argument": "Argument",
    "qtour.step_verdict": "Verdict",
    "qtour.step_source": "Source",
    "qtour.copy_voice": "Listen to the original exchange.",
    "qtour.copy_words": "Read the words in the speaker’s own voice.",
    "qtour.copy_argument": "See the factual point extracted from the speech.",
    "qtour.copy_verdict": "See what the available evidence establishes.",
    "qtour.copy_source": "Compare the words with the passage used to check them.",
    "qtour.title_words": "Find the exact words",
    "qtour.title_argument": "Isolate the claim",
    "qtour.title_verdict": "Read the verdict",
    "qtour.title_source": "Read the evidence",
    "qtour.saved_source_copy": "Article 126 establishes the period. The expectation of business certainty is May’s political judgment.",
    "qtour.still_checking": "The check is still running. Continue to see its current evidence or return later.",
    "qtour.audio_unavailable": "Audio unavailable. Choose Next to read the quote.",
    "qtour.saved_verdict": "Supported",
    "qtour.saved_argument": "The draft Withdrawal Agreement provides for an implementation period.",
    "qtour.saved_summary": "Article 126 provides for a transition period. Business certainty is May’s assessment of its effect.",
    "qtour.searching": "Searching for a source for this claim.",
    "qtour.saved_source_title": "Withdrawal Agreement · Article 126",
    "qtour.saved_source_link": "Read Article 126 · page 197",
    "qtour.source_link": "Read the original document",
    "qtour.no_source": "A source passage is not available for this claim yet.",
  };
  for (const [key, value] of Object.entries(expected)) assert.equal(t(key), value, key);
  // Previously built by concatenation: "Guided tour  /  " + "03" + " of " + 8, and "Hear " + speaker.
  assert.equal(t("tour.progress", { n: "03", total: 8 }), "Guided tour  /  03 of 8");
  assert.equal(t("qtour.title_voice", { speaker: "Theresa May" }), "Hear Theresa May");
});

test("changing the language re-renders the open tour step and keeps a UK session's content in English", async () => {
  const cfg = {
    id: "s", title: "Prime Minister's Questions", source_language: "en", output_languages: ["en"], uk_commons: true,
    available: true, date: "2026-12-01", clip_start_utc: "2026-12-01T12:00:00Z", start_at: 0,
  };
  const { context, getElementById, counts } = loadDashboard({ search: "?session=s&tour", cfg, state: emptyState() });
  await flush(5);
  const title = getElementById("tour-title"), copy = getElementById("tour-copy");
  assert.equal(getElementById("screen-note").textContent, "", "boot failed");
  assert.equal(title.textContent, "Watch the Commons floor");
  assert.equal(getElementById("tour-progress").textContent, "Guided tour  /  01 of 8");
  assert.equal(getElementById("tour-next").textContent, "Next");
  const subscriptions = counts.subscriptions;

  context.I18N.set("zh");
  await flush();
  assert.equal(context.I18N.uiLang, "zh");
  assert.equal(context.I18N.lang, "en", "a UK session only offers English content");
  assert.equal(counts.subscriptions, subscriptions, "an interface-only change does not reload the content");
  assert.equal(title.textContent, STRINGS.zh["tour.watch_commons_title"]);
  assert.equal(copy.textContent, STRINGS.zh["tour.watch_text"]);
  assert.equal(getElementById("tour-progress").textContent, "功能导览  /  第 01 步，共 8 步");
  assert.equal(getElementById("tour-next").textContent, "下一步");
  assert.equal(getElementById("tour-auto").textContent, "暂停导览");

  context.I18N.set("ru");
  await flush();
  assert.equal(title.textContent, STRINGS.ru["tour.watch_commons_title"]);
  context.I18N.set("en");
  await flush();
  assert.equal(title.textContent, "Watch the Commons floor");
  assert.equal(copy.textContent, STRINGS.en["tour.watch_text"]);
});

test("changing the language re-renders the open quote tour step", async () => {
  const cfg = {
    id: "2019-01-15-meaningful-vote", title: "Meaningful vote", source_language: "en", output_languages: ["en"], uk_commons: true,
    available: false, video: "/v.mp4", date: "2019-01-15", clip_start_utc: "2019-01-15T12:00:00Z", start_at: 0,
  };
  const { context, getElementById } = loadDashboard({ search: "?session=2019-01-15-meaningful-vote&tour=quote", cfg, state: emptyState() });
  await flush(5);
  assert.equal(getElementById("quote-title").textContent, "Hear Theresa May");
  assert.equal(getElementById("quote-label").textContent, "Recorded example · 15 Jan 2019");
  context.I18N.set("ru");
  await flush();
  assert.equal(getElementById("quote-title").textContent, "Послушайте: Theresa May");
  assert.equal(getElementById("quote-copy").textContent, STRINGS.ru["qtour.copy_voice"]);
  assert.equal(getElementById("quote-next").textContent, STRINGS.ru["qtour.next"]);
});

test("the interface language is any of en, ru, zh while content stays within the session's languages", () => {
  const code = readFileSync(new URL("./i18n.js", import.meta.url), "utf8");
  const load = (storage, search = "") => {
    const context = vm.createContext({ URLSearchParams, location: { search }, localStorage: storage });
    vm.runInContext(code, context);
    return context.I18N;
  };
  const memory = () => {
    const data = new Map();
    return { data, getItem: (k) => data.get(k) ?? null, setItem: (k, v) => data.set(k, String(v)) };
  };
  const uk = { source_language: "en", output_languages: ["en"] };
  const ru = { source_language: "ru", output_languages: ["en", "ru"] };

  // A Russian session: the interface choice moves the content too when the session offers it.
  const store = memory();
  let i18n = load(store);
  i18n.setSession(ru);
  assert.deepEqual([i18n.uiLang, i18n.lang], ["ru", "ru"]);
  i18n.set("en");
  assert.deepEqual([i18n.uiLang, i18n.lang], ["en", "en"]);
  i18n.set("zh");
  assert.deepEqual([i18n.uiLang, i18n.lang], ["zh", "en"], "content cannot follow into Chinese");
  assert.equal(i18n.t("settings.language"), "语言");
  i18n.setContent("ru");
  assert.deepEqual([i18n.uiLang, i18n.lang], ["zh", "ru"], "content choice keeps the interface");
  i18n.setContent("zh");
  assert.equal(i18n.lang, "ru", "content is limited to the session's output languages");

  // The choice is stored and read back, and a UK session keeps English content.
  i18n = load(store);
  i18n.setSession(ru);
  assert.deepEqual([i18n.uiLang, i18n.lang], ["zh", "ru"]);
  i18n.setSession(uk);
  assert.deepEqual([i18n.uiLang, i18n.lang], ["zh", "en"]);
  assert.deepEqual([...i18n.uiLangs], ["en", "ru", "zh"]);
  i18n.set("es");
  assert.equal(i18n.uiLang, "zh", "Spanish is only offered where the session has Spanish content");

  // Never chosen: the interface follows the content, as before.
  i18n = load(memory());
  i18n.setSession(ru);
  assert.deepEqual([i18n.uiLang, i18n.lang], ["ru", "ru"]);
});

test("the language setting survives blocked localStorage", () => {
  const code = readFileSync(new URL("./i18n.js", import.meta.url), "utf8");
  const blocked = {
    getItem() { throw new Error("SecurityError"); },
    setItem() { throw new Error("QuotaExceededError"); },
  };
  for (const storage of [blocked, undefined]) {
    const context = vm.createContext({ URLSearchParams, location: { search: "" }, localStorage: storage });
    vm.runInContext(code, context);
    const i18n = context.I18N;
    const seen = [];
    i18n.onChange((lang, changed) => seen.push([lang, changed.ui, changed.content]));
    i18n.setSession({ source_language: "en", output_languages: ["en"] });
    assert.equal(i18n.uiLang, "en");
    i18n.set("zh");
    assert.deepEqual([i18n.uiLang, i18n.lang], ["zh", "en"]);
    assert.equal(i18n.t("tour.start"), "导览");
    i18n.set("ru");
    assert.equal(i18n.t("tour.start"), "Обзор");
    assert.deepEqual(seen.map((entry) => [...entry]), [["en", true, false], ["en", true, false]]);
  }
});

test("unidentified voice clusters stay out of the scorecard and briefing tallies and read as Unidentified speaker", async () => {
  const cfg = {
    id: "z", title: "Брифинг", source_language: "ru", output_languages: ["en", "ru"], uk_commons: false,
    available: true, date: "2026-12-02", clip_start_utc: "2026-12-02T00:00:00Z", start_at: 0, question: null,
    government_parties: ["МИД России"], stance_labels: ["МИД России", "Журналисты"], voice_policy: "open",
  };
  const turn = (id, speaker, speaker_key, side, t) => ({
    type: "turn", id, session: "z", speaker, speaker_key, side, party: side === "government" ? "МИД России" : null,
    name_source: side === "government" ? "voice_reference" : "unknown", t_start: t, t_end: t + 5, text: "раз два три", continues: false,
  });
  const claim = (id, turn_id, speaker_key, side) => ({
    type: "claim", id, turn_id, speaker_key, side, speaker: "x", topic: "T", topic_id: "t", argument: "A", quote: "q",
    checkable: true, t_audio: 1,
  });
  const state = emptyState();
  state.turns = [
    turn("t_0001", "Мария Захарова", "мариязахарова", "government", 0),
    turn("t_0002", "Unidentified member", "cluster:speaker_1", "unknown", 10),
    turn("t_0003", "Unidentified member", "cluster:speaker_2", "unknown", 20),
  ];
  state.claims = [
    claim("c_1", "t_0001", "мариязахарова", "government"),
    claim("c_2", "t_0002", "cluster:speaker_1", "unknown"),
    claim("c_3", "t_0003", "cluster:speaker_2", "opposition"),
  ];
  state.checks = state.claims.map((c) => ({ type: "check", id: `k_${c.id}`, claim_id: c.id, status: "contradicted", final: true }));
  state.briefing = { headline: "Брифинг", until: 30, turns: 3 };
  const { getElementById, created } = loadDashboard({ search: "?session=z&lang=en", cfg, state });
  await flush(5);
  assert.equal(getElementById("screen-note").textContent, "", "boot failed");

  const scorecard = getElementById("groups").innerHTML;
  assert.equal((scorecard.match(/<li>/g) || []).length, 1, scorecard);
  assert.match(scorecard, /Мария Захарова/);
  assert.doesNotMatch(scorecard, /Unidentified (member|speaker)/);

  const briefing = getElementById("briefing").innerHTML;
  const tallies = briefing.match(/<div class="b-tally">.*?<\/div>/g) || [];
  assert.equal(tallies.length, 1, briefing);
  assert.match(tallies[0], /МИД России/);
  assert.match(tallies[0], />1 /);

  const cards = created.filter((el) => el.dataset.turn && /card/.test(el.className || ""));
  const html = (id) => cards.find((el) => el.dataset.turn === id).innerHTML;
  assert.match(html("t_0002"), /Unidentified speaker/);
  assert.match(html("t_0003"), /Unidentified speaker/);
  assert.doesNotMatch(html("t_0002"), /Unidentified member/);
  assert.doesNotMatch(html("t_0002"), /cluster:/);
});

// ------------------------------------------------------------------ adaptive timeline layout
const sitting = (extra) => ({
  id: "s", title: "Sitting", source_language: "en", output_languages: ["en"], available: true,
  date: "2026-12-01", clip_start_utc: "2026-12-01T12:00:00Z", start_at: 0, ...extra,
});
const layoutTurn = (id, side, t, speaker_key = `key_${id}`) => ({
  type: "turn", id, session: "s", speaker: side === "unknown" ? "Unidentified member" : `Speaker ${id}`, speaker_key, side,
  party: null, name_source: side === "unknown" ? "unknown" : "voice_reference", t_start: t, t_end: t + 5,
  text: "one two three", continues: false,
});
async function layoutOf(cfg, turns = []) {
  const state = emptyState();
  state.turns = turns;
  const loaded = loadDashboard({ search: `?session=${encodeURIComponent(cfg.id)}&lang=en`, cfg, state });
  await flush(5);
  assert.equal(loaded.getElementById("screen-note").textContent, "", "boot failed");
  const rows = loaded.created.filter((el) => el.dataset.turn && /\brow\b/.test(el.className || ""));
  return { ...loaded, floor: loaded.getElementById("floor"), rows };
}
const DUMA_CFG = sitting({
  id: "2022-01-25-duma", source_language: "ru", output_languages: ["en", "ru"], uk_commons: false,
  format: "briefing", layout: "single", government_parties: ["Единая Россия"],
});
const ZAKHAROVA_CFG = sitting({
  id: "2026-12-02-zakharova-qa", source_language: "ru", output_languages: ["en", "ru"], uk_commons: false,
  format: "press_conference", layout: "single", government_parties: ["МИД России"],
  stance_labels: ["МИД России", "Журналисты"], voice_policy: "open",
});

test("briefings and the Zakharova press conference use a single column without benches", async () => {
  for (const cfg of [DUMA_CFG, ZAKHAROVA_CFG]) {
    const turns = [layoutTurn("t_0001", "government", 0), layoutTurn("t_0002", "opposition", 10),
      layoutTurn("t_0003", "unknown", 20, "cluster:speaker_1")];
    const { floor, benches, rows } = await layoutOf(cfg, turns);
    assert.ok(floor.classList.contains("single"), cfg.id);
    assert.equal(benches.hidden, true, cfg.id);
    assert.equal(rows.length, 3, cfg.id);
    for (const row of rows) {
      assert.equal(row.className, "row", `${cfg.id} ${row.dataset.turn}: no neutral-row in single`);
      assert.equal(row.children.length, 2);
      assert.match(row.children[0], /class="when"/);
      assert.match(row.children[1].className, /^card /);
      assert.doesNotMatch(row.children[0], /<span><\/span>/, "no spacer in single");
    }
  }
});

test("the NPC press conference stays split, with its own lane labels", async () => {
  const cfg = sitting({
    id: "2026-03-06-npc", source_language: "zh", output_languages: ["en", "zh"], uk_commons: false,
    format: "press_conference", layout: "split", lane_labels: ["发布方", "提问方"], government_parties: ["中国共产党"],
  });
  const { floor, benches, rows } = await layoutOf(cfg, [layoutTurn("t_0001", "opposition", 0), layoutTurn("t_0002", "government", 16)]);
  assert.ok(!floor.classList.contains("single"));
  assert.equal(benches.hidden, false);
  assert.equal(benches.children[0].textContent, "发布方");
  assert.equal(benches.children[1].textContent, "提问方");
  const [opp, gov] = rows;
  assert.equal(opp.children.length, 2);
  assert.match(opp.children[0], /^<span><\/span><button class="when"/);
  assert.match(opp.children[1].className, /^card opp\b/);
  assert.equal(gov.children.length, 2);
  assert.match(gov.children[0].className, /^card gov\b/);
  assert.match(gov.children[1], /^<button class="when".*<span><\/span>$/);
});

test("Commons, the Spanish debate and mic debates keep the split floor", async () => {
  const cfgs = [
    sitting({ id: "2016-02-22-european-council", uk_commons: true, government_parties: ["Conservative"] }),
    sitting({ id: "2026-11-19-sanchez-feijoo", source_language: "es", output_languages: ["en", "es"], uk_commons: false,
      government_parties: ["PSOE"], participant_parties: { "Pedro Sánchez": "PSOE", "Alberto Núñez Feijóo": "PP" } }),
    sitting({ id: "mic", uk_commons: false, mic: true, format: "debate", stance_labels: ["Yes", "No"] }),
    sitting({ id: "panel-split", uk_commons: true, format: "panel" }),
  ];
  for (const cfg of cfgs) {
    const { floor, benches } = await layoutOf(cfg);
    assert.ok(!floor.classList.contains("single"), cfg.id);
    assert.equal(benches.hidden, false, cfg.id);
  }
  const { floor } = await layoutOf(sitting({ id: "monologue", uk_commons: false, format: "monologue" }));
  assert.ok(floor.classList.contains("single"), "monologue defaults to single");
});

test("an unidentified voice sits centred across the aisle in split", async () => {
  const cfg = sitting({ id: "2026-11-19-sanchez-feijoo", uk_commons: false, government_parties: ["PSOE"] });
  const { rows } = await layoutOf(cfg, [layoutTurn("t_0001", "unknown", 0, "cluster:speaker_1")]);
  assert.equal(rows.length, 1);
  const [row] = rows;
  assert.equal(row.className, "row neutral-row");
  assert.match(row.children[0], /class="when"/);
  assert.match(row.children[1].className, /^card neutral\b/);
  assert.equal(row.children.length, 2);
  assert.doesNotMatch(row.children[0], /<span><\/span>/);
});

// ------------------------------------------------------------------ localized roles and unidentified speakers
async function renderSitting(cfg, turns, { lang = "en", speakers = [] } = {}) {
  const state = emptyState();
  state.turns = turns;
  state.speakers = speakers;
  const loaded = loadDashboard({ search: `?session=${encodeURIComponent(cfg.id)}&lang=${lang}`, cfg, state });
  await flush(5);
  assert.equal(loaded.getElementById("screen-note").textContent, "", "boot failed");
  const cards = loaded.created.filter((el) => el.dataset.turn && /\bcard\b/.test(el.className || ""));
  const card = (id) => cards.find((el) => el.dataset.turn === id).innerHTML;
  loaded.getElementById("strip").onclick();
  return { ...loaded, card, cards: cards.map((el) => el.innerHTML).join("\n"),
    transcript: loaded.getElementById("transcript").innerHTML };
}
const roleTurn = (id, speaker, speaker_key, side, t, extra = {}) => ({
  type: "turn", id, session: "x", speaker, speaker_key, side, party: null, t_start: t, t_end: t + 5,
  text: "one two three", continues: false, name_source: side === "unknown" ? "unknown" : "voice_reference", ...extra,
});

test("Russian and Chinese sittings never show English candidate or unidentified member labels", async () => {
  const cases = [
    [DUMA_CFG, "ru", "Николай Коломейцев", "Неопознанный выступающий"],
    [ZAKHAROVA_CFG, "ru", "Мария Захарова", "Неопознанный выступающий"],
    [sitting({ id: "2026-03-06-npc", source_language: "zh", output_languages: ["en", "zh"], uk_commons: false,
      format: "press_conference", layout: "split", lane_labels: ["发布方", "提问方"], government_parties: ["中国共产党"] }),
     "zh", "郑栅洁", "未识别发言人"],
  ];
  for (const [cfg, lang, name, unknown] of cases) {
    const turns = [roleTurn("t_0001", name, `k_${cfg.id}`, "government", 0, { party: cfg.government_parties[0] }),
      roleTurn("t_0002", "Unidentified speaker", "cluster:speaker_1", "unknown", 10)];
    const { card, cards, transcript } = await renderSitting(cfg, turns, { lang });
    for (const html of [cards, transcript]) {
      assert.doesNotMatch(html, /Candidate|Unidentified member|Unidentified speaker/, `${cfg.id}: ${html}`);
    }
    assert.match(card("t_0002"), new RegExp(unknown), cfg.id);
    assert.match(transcript, new RegExp(unknown), cfg.id);
    assert.match(card("t_0001"), new RegExp(name), cfg.id);
  }
});

const SPAIN_CFG = sitting({
  id: "2026-11-19-sanchez-feijoo", source_language: "es", output_languages: ["en", "es"], uk_commons: false,
  government_parties: ["PSOE"], chair: "María Casado",
  participant_parties: { "Pedro Sánchez": "PSOE", "Alberto Núñez Feijóo": "PP" },
  participants: [
    { name: "Pedro Sánchez", display_name: "Pedro Sánchez", surname: "Sánchez", party: "PSOE", side: "for", role: "candidate" },
    { name: "Alberto Núñez Feijóo", display_name: "Alberto Núñez Feijóo", surname: "Feijóo", party: "PP", side: "against", role: "candidate" },
    { name: "María Casado", display_name: "María Casado", surname: "Casado", side: "neutral", role: "moderator" },
  ],
});
const spainTurns = () => [
  roleTurn("t_0001", "María Casado", "maríacasado", "chair", 0, { role: "moderator" }),
  roleTurn("t_0002", "Alberto Núñez Feijóo", "albertonúñezfeijóo", "opposition", 10, { role: "candidate", party: "PP" }),
  // no role on the event: the participant config supplies it
  roleTurn("t_0003", "Pedro Sánchez", "pedrosánchez", "government", 20, { party: "PSOE" }),
];

test("the Spanish debate localizes candidate and moderator roles", async () => {
  for (const [lang, candidate, moderator] of [["es", "Candidato", "Moderador"], ["en", "Candidate", "Moderator"]]) {
    const { card, transcript } = await renderSitting(SPAIN_CFG, spainTurns(), { lang });
    // chair turns have no card; the transcript shows the moderator
    assert.match(card("t_0002"), new RegExp(`who-role">PP, ${candidate}<`), lang);
    assert.match(card("t_0003"), new RegExp(`who-role">PSOE, ${candidate}<`), lang);
    assert.equal((transcript.match(new RegExp(candidate, "g")) || []).length, 2, `${lang}: ${transcript}`);
    assert.match(transcript, new RegExp(`tr-role">${moderator}<`), lang);
    assert.doesNotMatch(transcript, /\bcandidate\b|\bmoderator\b/, lang);
    if (lang === "es") assert.doesNotMatch(card("t_0002") + transcript, /Candidate|Moderator/);
  }
});

test("Commons English speaker labels stay byte-identical", async () => {
  const cfg = sitting({ id: "2016-02-22-european-council", uk_commons: true, government_parties: ["Conservative"] });
  const speakers = [{ type: "speaker", id: "janedoe", name: "Jane Doe", member_id: 7 }];
  const turns = [
    roleTurn("t_0001", "Mr Speaker", "speaker", "chair", 0),
    roleTurn("t_0002", "Jane Doe", "janedoe", "opposition", 10),
    roleTurn("t_0003", "Unidentified member", "unknown", "unknown", 20),
  ];
  const { card, transcript } = await renderSitting(cfg, turns, { speakers });
  assert.match(card("t_0002"), /who-role">Backbench MP</);
  assert.match(card("t_0003"), /who-name"><span class="content-text" lang="en">Unidentified member<\/span>/);
  assert.match(transcript, />Unidentified member<\/span> <span class="tr-role">/);
  assert.match(transcript, /tr-role">Speaker of the House</);
  assert.match(transcript, /tr-role">Backbench MP</);
  assert.doesNotMatch(card("t_0002") + card("t_0003") + transcript, /Unidentified speaker|Moderator|Candidate/);
});

// ------------------------------------------------------------------ voices that introduce themselves
const RU_UNKNOWN = "Неопознанный выступающий";
const introTurns = () => [
  roleTurn("t_0001", "Мария Захарова", "мариязахарова", "government", 0, { party: "МИД России" }),
  roleTurn("t_0002", "Unidentified speaker", "cluster:speaker_1", "unknown", 10),
  roleTurn("t_0003", "Unidentified speaker", "cluster:speaker_2", "unknown", 20),
  roleTurn("t_0004", "Unidentified speaker", "cluster:speaker_1", "unknown", 30),
];
const whoName = (html) => html.match(/who-name">(.*?)<\/span><\/span>/)[1];
const whoRole = (html) => html.match(/who-role">(.*?)<\/span>/)[1];
const push = (sources, ev) => sources.at(-1).onmessage({ data: JSON.stringify({ session: "2026-12-02-zakharova-qa", ...ev }) });

test("a correction clears the dashboard verdict and a late check cannot replace the new one", async () => {
  const state = emptyState();
  state.turns = introTurns();
  const claim = { type: "claim", id: "c_1", turn_id: "t_0001", speaker_key: "мариязахарова",
    argument: "Costs rose", quote: "Costs rose", speaker: "x", side: "government", t_audio: 1, topic_id: "t", topic: "Costs", checkable: true, evidence_fp: "old" };
  const check = { type: "check", claim_id: claim.id, claim_fp: "old", status: "supported", final: true, revision: 8 };
  state.claims = [claim];
  state.checks = [check];
  const { sources, getElementById } = loadDashboard({ search: `?session=${ZAKHAROVA_CFG.id}&lang=en`, cfg: ZAKHAROVA_CFG, state });
  await flush(5);
  const count = () => getElementById("n-checks").textContent;
  assert.equal(count(), "1/1");
  push(sources, { ...check, revision: 9, status: "unverified", on_demand_ready: true });
  assert.equal(count(), "0/1");
  push(sources, { ...check, revision: 10, check_failed: true, status: "unverified" });
  assert.equal(count(), "0/1");
  push(sources, { ...check, revision: 11, final: false });
  assert.equal(count(), "0/1");
  push(sources, { ...claim, argument: "Costs fell", quote: "Costs fell", evidence_fp: "new" });
  assert.equal(count(), "0/1");
  push(sources, check);
  assert.equal(count(), "0/1");
  push(sources, { ...check, claim_fp: "new", revision: 1 });
  assert.equal(count(), "1/1");
  push(sources, { type: "evidence.cutoff", evidence_cutoff: "2019-01-15", event_date: "2019-01-15", evidence_mode: "historical" });
  assert.equal(count(), "0/1");
  push(sources, { ...check, claim_fp: "new", evidence_cutoff: "2025-01-01" });
  assert.equal(count(), "0/1");
  push(sources, { ...check, claim_fp: "new", evidence_cutoff: "2019-01-15" });
  assert.equal(count(), "1/1");
});

test("a voice cluster that introduces itself is named live on its cards and transcript rows", async () => {
  for (const [lang, unknown] of [["ru", RU_UNKNOWN], ["en", "Unidentified speaker"]]) {
    const { card, getElementById, sources } = await renderSitting(ZAKHAROVA_CFG, introTurns(), { lang });
    for (const id of ["t_0002", "t_0003", "t_0004"]) assert.match(whoName(card(id)), new RegExp(unknown), `${lang} ${id}`);
    assert.doesNotMatch(card("t_0002"), /Иван Петров/);

    push(sources, { type: "speaker", id: "cluster:speaker_1", name: "Иван Петров", kind: "member", source: "self_intro", party: "РИА Новости" });
    for (const id of ["t_0002", "t_0004"]) {
      assert.match(whoName(card(id)), /Иван Петров/, `${lang} ${id}`);
      assert.equal(whoRole(card(id)), "РИА Новости", `${lang} ${id}`);
      assert.doesNotMatch(card(id), new RegExp(unknown));
    }
    assert.match(whoName(card("t_0003")), new RegExp(unknown), "another voice stays unidentified");
    const transcript = getElementById("transcript").innerHTML;
    assert.equal((transcript.match(/Иван Петров<\/span> <span class="tr-role">РИА Новости</g) || []).length, 2, transcript);
    assert.equal((transcript.match(new RegExp(unknown, "g")) || []).length, 1, transcript);

    // an outlet alone is its name, never repeated as the role line
    push(sources, { type: "speaker", id: "cluster:speaker_2", name: "BBC News", kind: "member", source: "self_intro" });
    assert.match(whoName(card("t_0003")), /BBC News/);
    assert.equal(whoRole(card("t_0003")), "");
    assert.equal((card("t_0003").match(/BBC News/g) || []).length, 1);
    push(sources, { type: "speaker", id: "cluster:speaker_2", party: "BBC News" });
    assert.equal(whoRole(card("t_0003")), "", "party equal to the name is not a role");
    assert.equal((getElementById("transcript").innerHTML.match(/BBC News/g) || []).length, 1);
  }
});

test("a self-introduced voice hydrates with its name but stays out of the scorecard and briefing tallies", async () => {
  const state = emptyState();
  state.turns = introTurns();
  state.speakers = [
    { type: "speaker", id: "мариязахарова", name: "Мария Захарова", party: "МИД России" },
    { type: "speaker", id: "cluster:speaker_1", name: "Иван Петров", kind: "member", source: "self_intro", party: "РИА Новости" },
  ];
  const claim = (id, turn_id, speaker_key, side) => ({
    type: "claim", id, turn_id, speaker_key, side, speaker: "x", topic: "T", topic_id: "t", argument: "A", quote: "q",
    checkable: true, t_audio: 1,
  });
  state.claims = [claim("c_1", "t_0001", "мариязахарова", "government"), claim("c_2", "t_0002", "cluster:speaker_1", "opposition")];
  state.checks = state.claims.map((c) => ({ type: "check", id: `k_${c.id}`, claim_id: c.id, status: "contradicted", final: true }));
  state.briefing = { headline: "Брифинг", until: 40, turns: 4 };
  const loaded = loadDashboard({ search: `?session=${ZAKHAROVA_CFG.id}&lang=ru`, cfg: ZAKHAROVA_CFG, state });
  await flush(5);
  assert.equal(loaded.getElementById("screen-note").textContent, "", "boot failed");
  const cards = loaded.created.filter((el) => el.dataset.turn && /\bcard\b/.test(el.className || ""));
  const card = (id) => cards.find((el) => el.dataset.turn === id).innerHTML;
  assert.match(whoName(card("t_0002")), /Иван Петров/);
  assert.equal(whoRole(card("t_0002")), "РИА Новости");
  assert.match(whoName(card("t_0003")), new RegExp(RU_UNKNOWN));
  loaded.getElementById("strip").onclick();
  assert.match(loaded.getElementById("transcript").innerHTML, /Иван Петров<\/span> <span class="tr-role">РИА Новости</);

  const scorecard = loaded.getElementById("groups").innerHTML;
  assert.equal((scorecard.match(/<li>/g) || []).length, 1, scorecard);
  assert.doesNotMatch(scorecard, /Иван Петров|РИА Новости/);
  const tallies = loaded.getElementById("briefing").innerHTML.match(/<div class="b-tally">.*?<\/div>/g) || [];
  assert.equal(tallies.length, 1, tallies.join("\n"));
  assert.match(tallies[0], /МИД России/);
});

test("a photo-only cluster profile and the bare unknown key keep the unidentified label", async () => {
  const turns = [
    roleTurn("t_0001", "Unidentified speaker", "cluster:speaker_1", "unknown", 0),
    roleTurn("t_0002", "Unidentified speaker", "unknown", "unknown", 10),
  ];
  const speakers = [
    { type: "speaker", id: "cluster:speaker_1", photo: "/faces/z/a.jpg", photo_source: "camera" },
    { type: "speaker", id: "unknown", name: "Ghost Writer", source: "self_intro" },
  ];
  const { card, transcript } = await renderSitting(ZAKHAROVA_CFG, turns, { lang: "ru", speakers });
  assert.match(whoName(card("t_0001")), new RegExp(RU_UNKNOWN));
  assert.match(card("t_0001"), /<img src="\/faces\/z\/a.jpg"/);
  assert.match(whoName(card("t_0002")), new RegExp(RU_UNKNOWN));
  assert.doesNotMatch(card("t_0001") + card("t_0002") + transcript, /Ghost Writer|Unidentified/);
  assert.equal((transcript.match(new RegExp(RU_UNKNOWN, "g")) || []).length, 2, transcript);
});

// ------------------------------------------------------------------ transcript translation and download
test("every new transcript key exists in en, es, ru and zh, with Simplified Chinese punctuation", () => {
  const keys = Object.keys(STRINGS.en).filter((key) => /^transcript\.(side_by_side|target_lang_aria|export_|mode_|download|translating|unavailable|some_failed|wait_turn)/.test(key));
  assert.equal(keys.length, 14);
  for (const lang of ["es", "ru", "zh"]) {
    for (const key of keys) {
      assert.equal(typeof STRINGS[lang][key], "string", `${lang} ${key}`);
      assert.ok(STRINGS[lang][key].trim(), `${lang} ${key}`);
    }
  }
  for (const key of keys) {
    const zh = STRINGS.zh[key];
    assert.doesNotMatch(zh, /[這個與們會議發開論點時間錄證據來結讀聽確實際觀條遞譯語載檔顯]/u, `${key} uses a Traditional character`);
    assert.doesNotMatch(zh, /[,.;:!?"]/u, `${key} uses Western punctuation`);
    assert.match(zh, /\p{Script=Han}/u, key);
  }
  const html = readFileSync(new URL("./index.html", import.meta.url), "utf8");
  for (const key of ["transcript.side_by_side", "transcript.target_lang_aria", "transcript.download", "transcript.mode_bilingual"]) {
    assert.match(html, new RegExp(`"${key.replace(".", "\\.")}"`), key);
  }
});

const TR_CFG = sitting({
  id: "2026-12-02-zakharova-qa", source_language: "ru", output_languages: ["en", "ru"], uk_commons: false,
  format: "press_conference", layout: "single", government_parties: ["МИД России"], voice_policy: "open",
});
const trTurn = (id, t, text, extra = {}) => ({
  type: "turn", id, session: TR_CFG.id, speaker: "Мария Захарова", speaker_key: "мариязахарова", side: "government",
  party: "МИД России", t_start: t, t_end: t + 5, text, continues: false, revision: 1, source_hash: `h_${id}`,
  source_lang: "ru", ...extra,
});
const trTx = (turn, lang, text, extra = {}) => ({
  type: "translation", session: TR_CFG.id, target_type: "turn", id: turn.id, revision: turn.revision,
  source_hash: turn.source_hash, lang, model: "mistral-small-2603", fields: { text }, ...extra,
});

test("side-by-side translation subscribes with turn_lang, translates closed turns and updates live", async () => {
  const state = emptyState();
  const t1 = trTurn("t_0001", 0, "Инфляция составила 9,52%.");
  const t2 = trTurn("t_0002", 10, "Бюджет утверждён.");
  state.turns = [t1, t2];
  const translate = [];
  const respond = (pathname, params, options) => {
    if (pathname !== "/live/transcript/translate") return null;
    translate.push({ lang: params.get("lang"), body: JSON.parse(options.body) });
    return { body: { session: TR_CFG.id, source_lang: "ru", lang: "en", translated: 1, cached: 1, failed: [],
      translations: { t_0001: trTx(t1, "en", "Inflation was 9.52%."), t_0002: trTx(t2, "en", "The budget is approved.") } } };
  };
  const { context, getElementById, sources, calls, counts } = loadDashboard({ search: `?session=${TR_CFG.id}`, cfg: TR_CFG, state, respond });
  await flush(5);
  assert.equal(getElementById("screen-note").textContent, "", "boot failed");
  const subscribed = counts.subscriptions;
  assert.doesNotMatch(sources.at(-1).url, /turn_lang/);
  assert.equal(calls.filter((c) => c.pathname.startsWith("/live/transcript/")).length, 0, "nothing translated on load");
  assert.equal(getElementById("tr-lang").value, "en");
  assert.match(getElementById("tr-lang").innerHTML, /value="es"/);
  assert.doesNotMatch(getElementById("tr-lang").innerHTML, /value="ru"/);
  assert.equal(getElementById("tr-export-btn").disabled, false);

  // a language change with the toggle off adds no subscription parameters or translate calls
  assert.equal(context.I18N.lang, "ru");
  context.I18N.set("en");
  await flush(3);
  assert.doesNotMatch(sources.at(-1).url, /turn_lang/);
  assert.equal(calls.filter((c) => c.pathname.startsWith("/live/transcript/")).length, 0);

  getElementById("strip").onclick();
  getElementById("tr-side-by-side").checked = true;
  getElementById("tr-side-by-side").onchange();
  assert.ok(counts.subscriptions > subscribed);
  assert.match(sources.at(-1).url, /&turn_lang=en(&|$)/);
  await flush(3);
  assert.deepEqual(translate, [{ lang: "en", body: { turn_ids: ["t_0001", "t_0002"] } }]);
  let html = getElementById("transcript").innerHTML;
  assert.ok(getElementById("transcript").classList.contains("side-by-side"));
  assert.match(html, /<div class="tr-cols"><p class="tr-text content-text" lang="ru">Инфляция составила 9,52%\.<\/p><p class="tr-text tr-translation content-text" lang="en">Inflation was 9\.52%\.<\/p><\/div>/);
  assert.match(html, /tr-col-head/);

  // a new turn arrives pending, then its live translation fills the right column without another request
  const t3 = trTurn("t_0003", 20, "Следующий вопрос.");
  push(sources, { ...t3, translation_pending: true });
  context.setTimeout = (fn) => { fn(); return 0; };
  getElementById("strip").onclick();
  html = getElementById("transcript").innerHTML;
  assert.match(html, /Следующий вопрос\.<\/p><p class="tr-text tr-muted" lang="[a-z]+">[^<]+<\/p>/);
  push(sources, trTx({ ...t3, revision: 0 }, "en", "Stale text."));     // a stale revision is ignored
  push(sources, trTx(t3, "en", "Next question."));
  html = getElementById("transcript").innerHTML;
  assert.match(html, /lang="en">Next question\.<\/p>/);
  assert.doesNotMatch(html, /Stale text/);
  assert.equal(translate.length, 1);

  // the open caption row keeps its words on the left and only a note on the right, never a word-by-word call
  push(sources, { type: "caption", t: 30, text: "Итак, коллеги", speaker: "Мария Захарова", speaker_key: "мариязахарова", side: "government", turn_id: null });
  getElementById("strip").onclick();
  html = getElementById("transcript").innerHTML;
  assert.match(html, new RegExp(`<div class="tr live">.*Итак, коллеги.*${STRINGS[context.I18N.uiLang]["transcript.wait_turn"]}`));
  assert.equal(translate.length, 1);

  // off: the stream drops turn_lang and the transcript is a single column again
  getElementById("tr-side-by-side").checked = false;
  getElementById("tr-side-by-side").onchange();
  assert.doesNotMatch(sources.at(-1).url, /turn_lang/);
  html = getElementById("transcript").innerHTML;
  assert.doesNotMatch(html, /tr-cols|tr-col-head/);
  assert.ok(!getElementById("transcript").classList.contains("side-by-side"));
});

test("an original download fetches the export only and saves it under the server's filename", async () => {
  const state = emptyState();
  state.turns = [trTurn("t_0001", 0, "Инфляция составила 9,52%.")];
  const blob = { size: 42 };
  const respond = (pathname) => pathname === "/live/transcript/export"
    ? { blob, headers: { "content-disposition": `attachment; filename="${TR_CFG.id}-transcript-ru.srt"` } } : null;
  const { getElementById, calls, created, downloads } = loadDashboard({ search: `?session=${TR_CFG.id}&lang=en`, cfg: TR_CFG, state, respond });
  await flush(5);
  getElementById("tr-export-mode").value = "original";
  getElementById("tr-export-format").value = "srt";
  getElementById("tr-export-btn").onclick();
  assert.equal(getElementById("tr-export-btn").disabled, true, "disabled while downloading");
  await flush(4);
  const exports = calls.filter((c) => c.pathname === "/live/transcript/export");
  assert.equal(exports.length, 1);
  assert.equal(exports[0].params.get("mode"), "original");
  assert.equal(exports[0].params.get("format"), "srt");
  assert.equal(exports[0].params.get("session"), TR_CFG.id);
  assert.equal(calls.filter((c) => c.pathname === "/live/transcript/translate").length, 0);
  assert.deepEqual(downloads.created, [blob]);
  const link = created.find((el) => el.download);
  assert.equal(link.download, `${TR_CFG.id}-transcript-ru.srt`);
  assert.equal(link.href, "blob:test");
  assert.equal(getElementById("tr-export-btn").disabled, false);
});

// ------------------------------------------------------------------ recorded video: a face for every card
const frameSize = (dataUrl) => Buffer.from(dataUrl.split(",")[1], "base64").toString();
async function videoSitting({ speakers = [], replies = {} } = {}) {
  const state = emptyState();
  state.turns = introTurns();
  state.speakers = speakers;
  const locate = [], photos = [];
  const respond = (pathname, params, options) => {
    if (pathname === "/live/video/locate") {
      const body = JSON.parse(options.body);
      locate.push(body);
      const queue = replies[body.speaker] || [];
      return { body: queue.length > 1 ? queue.shift() : queue[0] || { speaking_visible: false, seat: null, chyron: null } };
    }
    if (pathname === "/live/camera/photo") {
      const body = JSON.parse(options.body);
      photos.push(body);
      return { body: { photo: `/faces/z/${body.speaker}.jpg`, speaker: body.speaker } };
    }
    return null;
  };
  const loaded = loadDashboard({ search: `?session=${ZAKHAROVA_CFG.id}&lang=ru`, cfg: ZAKHAROVA_CFG, state, respond });
  await flush(5);
  assert.equal(loaded.getElementById("screen-note").textContent, "", "boot failed");
  const { context } = loaded;
  let now = 1_000_000;
  vm.runInContext("Date", context).now = () => now;     // the sandbox's own Date
  context.setTimeout = (fn, ms) => { if (ms === 450) fn(); return 0; };     // the frames are 450 ms apart
  const video = loaded.getElementById("video");
  Object.assign(video, { videoWidth: 1280, videoHeight: 720, readyState: 4, paused: false });
  const cards = () => loaded.created.filter((el) => el.dataset.turn && /\bcard\b/.test(el.className || ""));
  const card = (id) => cards().find((el) => el.dataset.turn === id).innerHTML;
  const speak = async (speaker_key, speaker = "Unidentified speaker") => {
    push(loaded.sources, { type: "caption", t: 40, text: "вопрос", speaker, speaker_key, side: "unknown", turn_id: null });
    await flush(8);
  };
  return { ...loaded, locate, photos, video, card, speak, later: (ms) => { now += ms; } };
}

test("a recorded speaker without a photo gets one from three 640x360 frames, once", async () => {
  const seat = { x: 0.5, y: 0.3, h: 0.2 };
  const v = await videoSitting({
    speakers: [
      { type: "speaker", id: "мариязахарова", name: "Мария Захарова", party: "МИД России" },
      { type: "speaker", id: "cluster:speaker_2", photo: "/portraits/official.jpg" },
    ],
    replies: { "мариязахарова": [{ speaking_visible: true, seat, photo_quality: 0.8, chyron: null }] },
  });
  await v.speak("мариязахарова", "Мария Захарова");
  assert.equal(v.locate.length, 1);
  const [req] = v.locate;
  assert.deepEqual([req.session, req.speaker, req.name], [ZAKHAROVA_CFG.id, "мариязахарова", "Мария Захарова"]);
  assert.equal(req.frames.length, 3);
  for (const f of req.frames) {
    assert.match(f, /^data:image\/jpeg;base64,/);
    assert.equal(frameSize(f), "640x360");
  }
  assert.equal(v.photos.length, 1);
  assert.equal(v.photos[0].speaker, "мариязахарова");
  assert.equal(frameSize(v.photos[0].jpeg), "320x320");
  // the face is cropped on the canvas around the seat, like the webcam crop
  const crop = v.created.find((el) => el.width === 320 && el.height === 320);
  const [source, sx, sy, sw, sh, dx, dy, dw, dh] = crop.draws[0];
  assert.deepEqual([source.width, source.height], [640, 360]);
  assert.ok(Math.abs(sw - 151.2) < 1e-9 && sw === sh, String(sw));
  assert.ok(Math.abs(sx - 244.4) < 1e-9 && Math.abs(sy - 24.84) < 1e-9, `${sx} ${sy}`);
  assert.deepEqual([dx, dy, dw, dh], [0, 0, 320, 320]);

  assert.doesNotMatch(v.card("t_0001"), /<img/);
  push(v.sources, { type: "speaker", id: "мариязахарова", photo: "/faces/z/a.jpg?v=1", photo_source: "video" });
  assert.match(v.card("t_0001"), /<img src="\/faces\/z\/a\.jpg\?v=1"/);
  assert.match(v.card("t_0001"), /Мария Захарова/);

  v.later(60_000);
  await v.speak("мариязахарова", "Мария Захарова");
  await v.speak("cluster:speaker_2");                  // already has a photo: no vision call
  await v.speak("unknown");                            // never for the bare unknown key
  v.video.paused = true;
  await v.speak("cluster:speaker_1");                  // a paused video sends nothing
  v.video.paused = false;
  v.video.videoWidth = 0;
  await v.speak("cluster:speaker_3");                  // no picture yet
  assert.equal(v.locate.length, 1, JSON.stringify(v.locate.map((r) => r.speaker)));
  assert.equal(v.photos.length, 1);
});

test("an off-screen speaker is looked for again at most twice, and a chyron names the voice", async () => {
  const off = { speaking_visible: false, seat: null, chyron: null };
  const v = await videoSitting({
    replies: {
      "cluster:speaker_1": [off, off, { speaking_visible: true, seat: { x: 0.4, y: 0.35, h: 0.25 }, photo_quality: 0.7,
        chyron: { name: "Anna Smith", role: "Correspondent", org: "Reuters", confidence: 0.93 }, chyron_applied: true }],
      "cluster:speaker_2": [off],
    },
  });
  await v.speak("cluster:speaker_1");
  assert.equal(v.locate.length, 1);
  assert.equal(v.locate[0].name, null, "an anonymous voice sends no name");
  await v.speak("cluster:speaker_1");
  assert.equal(v.locate.length, 1, "no retry within the cooldown");

  // the speaker stops mid-capture: nothing is sent and no try is spent
  v.later(5000);
  v.context.setTimeout = (fn, ms) => {
    if (ms === 450) { push(v.sources, { type: "caption", t: 41, text: "x", speaker: "?", speaker_key: "unknown", side: "unknown" }); fn(); }
    return 0;
  };
  await v.speak("cluster:speaker_1");
  assert.equal(v.locate.length, 1);
  v.context.setTimeout = (fn, ms) => { if (ms === 450) fn(); return 0; };

  await v.speak("cluster:speaker_1");
  assert.equal(v.locate.length, 2, "second try once the cooldown is over");
  v.later(5000);
  await v.speak("cluster:speaker_1");
  assert.equal(v.locate.length, 3);
  assert.equal(v.photos.length, 1);
  assert.equal(v.photos[0].speaker, "cluster:speaker_1");
  push(v.sources, { type: "speaker", id: "cluster:speaker_1", photo: "/faces/z/cluster_speaker_1.jpg?v=2", photo_source: "video" });
  push(v.sources, { type: "speaker", id: "cluster:speaker_1", name: "Anna Smith", kind: "member", source: "chyron",
    role: "Correspondent", party: "Reuters" });
  for (const id of ["t_0002", "t_0004"]) {
    assert.match(v.card(id), /<img src="\/faces\/z\/cluster_speaker_1\.jpg\?v=2"/, id);
    assert.match(whoName(v.card(id)), /Anna Smith/, id);
    assert.equal(whoRole(v.card(id)), "Reuters, Correspondent", id);
  }
  assert.match(whoName(v.card("t_0003")), new RegExp(RU_UNKNOWN));
  const scorecard = v.getElementById("groups").innerHTML;
  assert.doesNotMatch(scorecard, /Anna Smith|Reuters/, "a chyron-named voice stays out of the scorecard");
  v.later(60_000);
  await v.speak("cluster:speaker_1");
  assert.equal(v.locate.length, 3, "photographed: never asked again");

  // a voice that is never on screen: three tries, then never again
  for (let i = 0; i < 5; i++) { v.later(5000); await v.speak("cluster:speaker_2"); }
  assert.equal(v.locate.filter((r) => r.speaker === "cluster:speaker_2").length, 3);
  assert.equal(v.photos.length, 1);
});

test("one video locate at a time: speaker 2 waits until speaker 1's face is identified and saved", async () => {
  const seat = { x: 0.5, y: 0.3, h: 0.2 };
  const v = await videoSitting({
    replies: {
      "cluster:speaker_1": [{ speaking_visible: true, seat, photo_quality: 0.8, chyron: null }],
      "cluster:speaker_2": [{ speaking_visible: true, seat, photo_quality: 0.8, chyron: null }],
    },
  });
  const original = v.context.fetch;
  const order = [];
  let release = null;
  v.context.fetch = async (path, options) => {
    const pathname = String(path).split("?")[0];
    if (pathname === "/live/video/locate" || pathname === "/live/camera/photo") {
      order.push(`${pathname}:${JSON.parse(options.body).speaker}`);
    }
    if (pathname === "/live/video/locate" && JSON.parse(options.body).speaker === "cluster:speaker_1" && !release) {
      await new Promise((resolve) => { release = resolve; });      // speaker 1 is still being identified
    }
    return original(path, options);
  };
  await v.speak("cluster:speaker_1");
  assert.equal(typeof release, "function", "speaker 1's request is in flight");
  await v.speak("cluster:speaker_2");
  v.later(5000);
  await v.speak("cluster:speaker_2");
  assert.deepEqual(order, ["/live/video/locate:cluster:speaker_1"], "no concurrent request for speaker 2");

  release();
  await flush(8);
  assert.deepEqual(order, ["/live/video/locate:cluster:speaker_1", "/live/camera/photo:cluster:speaker_1"]);
  await v.speak("cluster:speaker_2");
  assert.deepEqual(order, ["/live/video/locate:cluster:speaker_1", "/live/camera/photo:cluster:speaker_1",
    "/live/video/locate:cluster:speaker_2", "/live/camera/photo:cluster:speaker_2"]);
  assert.deepEqual(v.photos.map((p) => p.speaker), ["cluster:speaker_1", "cluster:speaker_2"]);
});

// the three captured frames differ in size, so a crop's source canvas tells which shot it came from
function distinctFrames(v) {
  const widths = [1280, 960, 640];            // at 720 high: shots of 640x360, 480x360 and 320x360
  let tick = 0;
  v.context.setTimeout = (fn, ms) => { if (ms === 450) { v.video.videoWidth = widths[++tick]; fn(); } return 0; };
  return () => { tick = 0; v.video.videoWidth = widths[0]; v.video.videoHeight = 720; };
}
const crops = (v) => v.created.filter((el) => el.width === 320 && el.height === 320);

test("the face is cropped from the frame the model picked, not always the last one", async () => {
  const seat = { x: 0.5, y: 0.3, h: 0.2 };
  const v = await videoSitting({
    replies: { "cluster:speaker_1": [{ speaking_visible: true, seat, photo_quality: 0.9, best_frame: 0, chyron: null }] },
  });
  const rewind = distinctFrames(v);
  rewind();
  await v.speak("cluster:speaker_1");
  assert.deepEqual(v.locate[0].frames.map(frameSize), ["640x360", "480x360", "320x360"]);
  assert.equal(v.photos.length, 1);
  assert.equal(crops(v).length, 1);
  assert.deepEqual([crops(v)[0].draws[0][0].width, crops(v)[0].draws[0][0].height], [640, 360], "shot 0, not shot 2");
});

test("a looking-down portrait fills the card at once and is upgraded only by a clearly better, forward-looking one", async () => {
  const seat = { x: 0.5, y: 0.3, h: 0.2 };
  const v = await videoSitting({
    replies: {
      "cluster:speaker_1": [
        { speaking_visible: true, seat, photo_quality: 0.4, best_frame: 0, chyron: null },     // looking down
        { speaking_visible: true, seat, photo_quality: 0.35, best_frame: 2, chyron: null },    // no better
        { speaking_visible: true, seat, photo_quality: 0.85, best_frame: 1, chyron: null },    // looking ahead
      ],
      "cluster:speaker_2": [
        { speaking_visible: true, seat, photo_quality: 0.3, best_frame: 2, chyron: null },
        { speaking_visible: true, seat, photo_quality: 0.9, best_frame: 0, chyron: null },
      ],
    },
  });
  const rewind = distinctFrames(v);
  const located = (key) => v.locate.filter((r) => r.speaker === key).length;

  rewind();
  await v.speak("cluster:speaker_1");
  assert.equal(v.photos.length, 1, "the card is not left blank while waiting for a better frame");
  assert.equal(crops(v)[0].draws[0][0].width, 640, "cropped from shot 0");
  // the server broadcasts the saved photo: it is this browser's own poor crop, so it may still be upgraded
  push(v.sources, { type: "speaker", id: "cluster:speaker_1", photo: "/faces/z/s1.jpg?v=1", photo_source: "video" });
  assert.match(v.card("t_0002"), /<img src="\/faces\/z\/s1\.jpg\?v=1"/);

  rewind();
  await v.speak("cluster:speaker_1");
  assert.equal(located("cluster:speaker_1"), 1, "no retry within the cooldown");
  v.later(5000);
  rewind();
  await v.speak("cluster:speaker_1");
  assert.equal(located("cluster:speaker_1"), 2);
  assert.equal(v.photos.length, 1, "a portrait no better than the saved one does not overwrite it");

  v.later(5000);
  rewind();
  await v.speak("cluster:speaker_1");
  assert.equal(located("cluster:speaker_1"), 3);
  assert.equal(v.photos.length, 2, "the forward-looking portrait replaces the looking-down one");
  assert.equal(v.photos[1].speaker, "cluster:speaker_1");
  assert.equal(crops(v)[1].draws[0][0].width, 480, "cropped from shot 1");
  push(v.sources, { type: "speaker", id: "cluster:speaker_1", photo: "/faces/z/s1.jpg?v=2", photo_source: "video" });
  assert.match(v.card("t_0002"), /<img src="\/faces\/z\/s1\.jpg\?v=2"/);

  // a good portrait on the second try locks the speaker before the try limit
  rewind();
  await v.speak("cluster:speaker_2");
  push(v.sources, { type: "speaker", id: "cluster:speaker_2", photo: "/faces/z/s2.jpg?v=1", photo_source: "video" });
  v.later(5000);
  rewind();
  await v.speak("cluster:speaker_2");
  assert.equal(located("cluster:speaker_2"), 2);
  assert.equal(v.photos.length, 4);
  assert.equal(crops(v)[2].draws[0][0].width, 320, "speaker 2's first crop from shot 2");
  assert.equal(crops(v)[3].draws[0][0].width, 640, "speaker 2's upgrade from shot 0");
  for (let i = 0; i < 3; i++) { v.later(60_000); rewind(); await v.speak("cluster:speaker_2"); await v.speak("cluster:speaker_1"); }
  assert.equal(located("cluster:speaker_2"), 2, "a good portrait: never asked again");
  assert.equal(located("cluster:speaker_1"), 3);
  assert.equal(v.photos.length, 4);
});

test("video vision turned off on the server stops every later request", async () => {
  const v = await videoSitting();
  const original = v.context.fetch;
  let calls = 0;
  v.context.fetch = async (path, options) => {
    if (String(path).startsWith("/live/video/locate")) { calls++; return { ok: false, status: 503, json: async () => ({}) }; }
    return original(path, options);
  };
  await v.speak("cluster:speaker_1");
  v.later(5000);
  await v.speak("cluster:speaker_2");
  assert.equal(calls, 1);
});

// ------------------------------------------------------------------ duplicate faces: one person, one card
// Two synthetic 320x320 "faces" with clearly different colours and shapes; `shift` moves the head sideways and
// `gain` brightens the picture, like two slightly different crops of the same person.
const FACES = {
  host: { bg: [40, 60, 95], skin: [205, 155, 125], hair: [60, 40, 30], cx: 160, cy: 175, rx: 82, ry: 105 },
  journalist: { bg: [190, 175, 70], skin: [110, 75, 55], hair: [230, 220, 210], cx: 150, cy: 190, rx: 70, ry: 90 },
};
function paintFace(name, w, h, { shift = 0, gain = 1 } = {}) {
  const f = FACES[name];
  const data = new Uint8ClampedArray(w * h * 4);
  for (let y = 0; y < h; y++) {
    for (let x = 0; x < w; x++) {
      const px = x - shift;
      const dx = (px - f.cx) / f.rx, dy = (y - f.cy) / f.ry;
      const eye = Math.hypot(px - (f.cx - 30), y - (f.cy - 20)) < 9 || Math.hypot(px - (f.cx + 30), y - (f.cy - 20)) < 9;
      let rgb = dx * dx + dy * dy <= 1 ? (dy < -0.6 ? f.hair : f.skin) : f.bg.map((c) => c + y / 8);
      if (eye) rgb = [20, 20, 20];
      const i = (y * w + x) * 4;
      data[i] = rgb[0] * gain; data[i + 1] = rgb[1] * gain; data[i + 2] = rgb[2] * gain; data[i + 3] = 255;
    }
  }
  return data;
}
// Gives every canvas pixels: the 320x320 portrait crop paints `shown.face`, so the duplicate guard can compare.
function withPixels(v) {
  const shown = { face: "host", shift: 0, gain: 1 };
  const make = v.context.document.createElement;
  v.context.document.createElement = (tag) => {
    const el = make(tag);
    const base = el.getContext.bind(el);
    el.getContext = () => ({ ...base(), getImageData: (x, y, w, h) => ({ data: paintFace(shown.face, w, h, shown) }) });
    return el;
  };
  return shown;
}

test("a slightly different crop of a face already saved for another speaker is never uploaded", async () => {
  const seat = { x: 0.5, y: 0.3, h: 0.2 };
  const v = await videoSitting({
    replies: {
      "cluster:speaker_1": [{ speaking_visible: true, seat, photo_quality: 0.8, chyron: null }],
      "cluster:speaker_2": [{ speaking_visible: true, seat: { x: 0.53, y: 0.31, h: 0.21 }, photo_quality: 0.8, chyron: null }],
    },
  });
  const shown = withPixels(v);
  await v.speak("cluster:speaker_1");
  assert.deepEqual(v.photos.map((p) => p.speaker), ["cluster:speaker_1"]);

  // the podium host again, shifted and a little brighter, for the off-camera journalist's voice cluster
  Object.assign(shown, { face: "host", shift: 6, gain: 1.07 });
  await v.speak("cluster:speaker_2");
  assert.equal(v.locate.filter((r) => r.speaker === "cluster:speaker_2").length, 1);
  assert.deepEqual(v.photos.map((p) => p.speaker), ["cluster:speaker_1"], "the duplicate face is skipped before upload");

  // the journalist really comes on screen later: a genuinely different face is saved
  Object.assign(shown, { face: "journalist", shift: 0, gain: 1 });
  v.later(5000);
  await v.speak("cluster:speaker_2");
  assert.deepEqual(v.photos.map((p) => p.speaker), ["cluster:speaker_1", "cluster:speaker_2"]);
});

test("a different person's portrait at the same spot is uploaded", async () => {
  const seat = { x: 0.5, y: 0.3, h: 0.2 };
  const v = await videoSitting({
    replies: {
      "cluster:speaker_1": [{ speaking_visible: true, seat, photo_quality: 0.8, chyron: null }],
      "cluster:speaker_2": [{ speaking_visible: true, seat, photo_quality: 0.8, chyron: null }],
    },
  });
  const shown = withPixels(v);
  await v.speak("cluster:speaker_1");
  Object.assign(shown, { face: "journalist" });
  await v.speak("cluster:speaker_2");
  assert.deepEqual(v.photos.map((p) => p.speaker), ["cluster:speaker_1", "cluster:speaker_2"]);
});

test("a speaker may still upgrade their own portrait with a shifted, better crop of the same face", async () => {
  const seat = { x: 0.5, y: 0.3, h: 0.2 };
  const v = await videoSitting({
    replies: {
      "cluster:speaker_1": [
        { speaking_visible: true, seat, photo_quality: 0.4, chyron: null },
        { speaking_visible: true, seat: { x: 0.52, y: 0.3, h: 0.2 }, photo_quality: 0.9, chyron: null },
      ],
    },
  });
  const shown = withPixels(v);
  await v.speak("cluster:speaker_1");
  Object.assign(shown, { shift: 5, gain: 1.05 });
  v.later(5000);
  await v.speak("cluster:speaker_1");
  assert.deepEqual(v.photos.map((p) => p.speaker), ["cluster:speaker_1", "cluster:speaker_1"]);
});

test("a session reset forgets the saved faces", async () => {
  const seat = { x: 0.5, y: 0.3, h: 0.2 };
  const v = await videoSitting({
    replies: {
      "cluster:speaker_1": [{ speaking_visible: true, seat, photo_quality: 0.8, chyron: null }],
      "cluster:speaker_2": [{ speaking_visible: true, seat, photo_quality: 0.8, chyron: null }],
    },
  });
  withPixels(v);
  await v.speak("cluster:speaker_1");
  push(v.sources, { type: "session.reset" });
  await flush(5);
  await v.speak("cluster:speaker_2");
  assert.deepEqual(v.photos.map((p) => p.speaker), ["cluster:speaker_1", "cluster:speaker_2"],
    "after a reset the same face may belong to a new speaker");
});

// ------------------------------------------------------------------ PR 5: browser tab audio, file upload, media URL import
const PR5_KEYS = Object.keys(STRINGS.en).filter((key) => /^(tab|upload|url_import|media)\./.test(key)
  || ["setup.country_intl", "mode.live_tab"].includes(key));

test("every new tab, upload and URL import key exists in en, es, ru and zh, with Simplified Chinese punctuation", () => {
  assert.equal(PR5_KEYS.length, 38);
  for (const lang of ["es", "ru", "zh"]) {
    for (const key of PR5_KEYS) {
      assert.equal(typeof STRINGS[lang][key], "string", `${lang} ${key}`);
      assert.ok(STRINGS[lang][key].trim(), `${lang} ${key}`);
      assert.notEqual(STRINGS[lang][key], STRINGS.en[key], `${lang} ${key} is translated`);
      assert.deepEqual(STRINGS[lang][key].match(/\{\w+\}/g), STRINGS.en[key].match(/\{\w+\}/g), `${lang} ${key} placeholders`);
    }
  }
  for (const key of PR5_KEYS) {
    const zh = STRINGS.zh[key];
    assert.doesNotMatch(zh, /[這個與們會議發開論點時間錄證據來結讀聽確實際觀條遞譯語載檔顯標籤頁傳選擇聲網聯絡務]/u, `${key} uses a Traditional character`);
    assert.doesNotMatch(zh, /[,.;:!?"]/u, `${key} uses Western punctuation`);
    assert.match(zh, /\p{Script=Han}/u, key);
  }
  const html = readFileSync(new URL("./index.html", import.meta.url), "utf8");
  for (const key of ["setup.country_intl", "tab.setup_title", "tab.create", "upload.setup_title", "upload.btn",
    "url_import.setup_title", "url_import.btn", "media.fact_sources"]) {
    assert.match(html, new RegExp(`"${key.replace(".", "\\.")}"`), key);
  }
  for (const id of ["tab-title", "tab-lang", "tab-country", "tab-create", "tab-status", "up-file", "up-title", "up-lang",
    "up-country", "up-btn", "up-status", "url-input", "url-title", "url-lang", "url-country", "url-import-btn", "url-job"]) {
    assert.match(html, new RegExp(`id="${id}"`), id);
  }
  assert.equal((html.match(/<option value="intl" data-i18n="setup\.country_intl">/g) || []).length, 4, "intl in every country picker");
  assert.match(html, /id="up-file" accept="video\/\*,audio\/\*,\.mp4,\.webm,\.mkv,\.mov,\.mp3,\.wav,\.m4a,\.ogg,\.opus,\.flac,\.aac"/);
});

const TAB_CFG = sitting({
  id: "2026-12-07-tab-120000", title: "Live browser tab", house: "Browser tab", uk_commons: false, mic: false, tab_audio: true,
  imported: true, video: "/media/", available: true, voice_policy: "open", format: "briefing", layout: "single",
  feed: "voice-only", timezone: "UTC", country: "intl",
});

// A fake browser for screen capture: getDisplayMedia, the Web Audio graph and the /live/audio socket.
function captureBrowser({ audio = true } = {}) {
  const log = { getUserMedia: 0, display: [], sockets: [], nodes: [], modules: [], sources: [], closed: 0 };
  const track = (kind) => {
    const listeners = {};
    return { kind, stopped: false, stop() { this.stopped = true; }, addEventListener: (name, fn) => { listeners[name] = fn; }, fire: (name) => listeners[name]?.() };
  };
  const audioTrack = track("audio"), videoTrack = track("video");
  const stream = {
    getAudioTracks: () => (audio ? [audioTrack] : []), getVideoTracks: () => [videoTrack],
    getTracks: () => (audio ? [audioTrack, videoTrack] : [videoTrack]),
  };
  const connectable = () => ({ connect() {}, gain: {}, fftSize: 0, getByteTimeDomainData() {} });
  class AudioContext {
    constructor() { this.destination = {}; this.audioWorklet = { addModule: async (url) => { log.modules.push(url); } }; }
    createMediaStreamSource(source) { log.sources.push(source); return connectable(); }
    createGain() { return connectable(); }
    createAnalyser() { return connectable(); }
    close() { log.closed++; return Promise.resolve(); }
  }
  class AudioWorkletNode {
    constructor(ac, name, options) { this.name = name; this.options = options; this.port = {}; log.nodes.push(this); }
    connect() {}
  }
  class MediaStream { constructor(tracks) { this.tracks = tracks; } }
  class WebSocket {
    constructor(url) { this.url = url; this.readyState = 1; this.sent = []; log.sockets.push(this); }
    send(data) { this.sent.push(data); }
    close() { this.readyState = 3; }
  }
  const navigator = { mediaDevices: {
    getUserMedia: async () => { log.getUserMedia++; return stream; },
    getDisplayMedia: async (constraints) => { log.display.push(constraints); return stream; },
  } };
  return { log, audioTrack, videoTrack, stream, globals: { navigator, AudioContext, AudioWorkletNode, MediaStream, WebSocket, performance } };
}

test("a tab audio sitting boots without the webcam or a video, and reports a share without sound", async () => {
  const browser = captureBrowser({ audio: false });
  const { getElementById, calls } = loadDashboard({ search: `?session=${TAB_CFG.id}&lang=en`, cfg: TAB_CFG, state: emptyState(), globals: browser.globals });
  await flush(5);
  assert.equal(getElementById("mic").hidden, false);
  assert.equal(getElementById("player").hidden, true);
  assert.equal(getElementById("mic-people").hidden, true);
  assert.equal(getElementById("cam-on").hidden, true);
  assert.equal(getElementById("mic-state").textContent, "Tab audio off");
  assert.equal(getElementById("mic-btn").textContent, "Share a tab");
  assert.equal(getElementById("mic-note").textContent, STRINGS.en["tab.hint"]);
  assert.equal(getElementById("video").src, undefined, "no recording is loaded");
  assert.equal(browser.log.getUserMedia, 0, "never the webcam or the microphone");
  assert.ok(calls.some((c) => c.pathname === "/live/prepare"));
  assert.equal(getElementById("clock").title, STRINGS.en["top.clock_local_tz"].replace("{tz}", "UTC"));

  getElementById("mic-btn").onclick();
  await flush(3);
  assert.equal(JSON.stringify(browser.log.display), JSON.stringify([{ video: true, audio: true }]));
  assert.equal(getElementById("mic-note").textContent, "No sound came with the shared tab. Share it again and turn on Share tab audio.");
  assert.equal(browser.videoTrack.stopped, true, "the silent share is released");
  assert.equal(browser.log.sockets.length, 0);
  assert.equal(browser.log.getUserMedia, 0);
  assert.equal(getElementById("mic-btn").disabled, false);
});

test("a shared tab streams 16 kHz PCM to /live/audio, previews the tab and stops when sharing ends", async () => {
  const browser = captureBrowser();
  const { getElementById } = loadDashboard({ search: `?session=${TAB_CFG.id}&lang=en`, cfg: TAB_CFG, state: emptyState(), globals: browser.globals });
  await flush(5);
  getElementById("mic-btn").onclick();
  await flush(4);
  assert.equal(JSON.stringify(browser.log.display), JSON.stringify([{ video: true, audio: true }]));
  assert.deepEqual(browser.log.modules, ["mic-pcm.js"]);
  const [node] = browser.log.nodes;
  assert.equal(node.name, "mic-pcm");
  assert.equal(JSON.stringify(node.options), JSON.stringify({ channelCount: 1, channelCountMode: "explicit" }));
  assert.deepEqual(browser.log.sources[0].tracks, [browser.audioTrack], "only the tab's audio goes to the worklet");
  assert.equal(getElementById("cam-video").srcObject, browser.stream, "the tab is previewed");
  assert.equal(getElementById("cam-video").muted, true);
  assert.ok(getElementById("cam").classList.contains("live"));
  assert.equal(getElementById("mode-word").textContent, "Connecting");

  const [sock] = browser.log.sockets;
  assert.match(sock.url, /^ws:\/\/[^/]*\/live\/audio$/);
  sock.onopen();
  assert.deepEqual(JSON.parse(sock.sent[0]), { session: TAB_CFG.id, offset: 0 });
  sock.onmessage({ data: JSON.stringify({ type: "ready" }) });
  assert.equal(getElementById("mode-word").textContent, "Live from browser tab");
  assert.equal(getElementById("mic-state").textContent, STRINGS.en["mic.state_live"]);
  assert.equal(getElementById("mic-btn").textContent, STRINGS.en["mic.pause"]);
  assert.equal(getElementById("mic-brief").hidden, false);
  const frame = new Int16Array(1600).buffer;      // one 100 ms frame at 16 kHz from mic-pcm.js
  node.port.onmessage({ data: frame });
  assert.equal(sock.sent[1], frame);
  assert.equal(browser.log.getUserMedia, 0);

  browser.audioTrack.fire("ended");               // "Stop sharing" in the browser bar
  assert.equal(sock.sent.at(-1), "finish");
  assert.equal(browser.audioTrack.stopped && browser.videoTrack.stopped, true);
  assert.equal(browser.log.closed, 1);
  assert.equal(getElementById("cam-video").srcObject, null);
  assert.ok(!getElementById("cam").classList.contains("live"));
  assert.equal(getElementById("mic-btn").textContent, "Share the tab again");
  assert.equal(getElementById("mic-note").textContent, STRINGS.en["tab.ended"]);
  assert.notEqual(getElementById("mode-word").textContent, "Live from browser tab");
  node.port.onmessage({ data: frame });
  assert.equal(sock.sent.at(-1), "finish", "nothing is sent after sharing ends");
});

test("without getDisplayMedia the tab sitting explains which browsers can share a tab", async () => {
  const { getElementById } = loadDashboard({ search: `?session=${TAB_CFG.id}&lang=en`, cfg: TAB_CFG, state: emptyState() });
  await flush(5);
  getElementById("mic-btn").onclick();
  await flush(2);
  assert.equal(getElementById("mic-note").textContent, STRINGS.en["tab.unsupported"]);
});

test("the sittings list only says imported from parliamentlive.tv for parliamentlive imports", async () => {
  for (const [feed, shown] of [["voice-only", false], ["parliamentlive", true]]) {
    const cfg = { ...TAB_CFG, tab_audio: false, feed, imported: true };
    const { getElementById } = loadDashboard({ search: `?session=${cfg.id}&lang=en`, cfg, state: emptyState() });
    await flush(5);
    getElementById("sitting-btn").onclick();
    assert.equal(getElementById("sittings").innerHTML.includes("Imported from parliamentlive.tv"), shown, feed);
  }
});

test("the drawer creates a tab sitting, uploads a file and imports a URL, with fallbacks when a site blocks it", async () => {
  const replies = {
    "/live/tab": { body: { session: "2026-12-07-tab-120000" } },
    "/live/upload": { body: { session: "2026-12-07-upload-clip-120000" } },
    "/live/catalog/import-url": { body: { id: "job-1", state: "downloading", progress: 0 } },
    "/live/catalog/job": { body: { id: "job-1", state: "failed", error_code: "blocked", session: null,
      message: "This site blocked the download from our server.",
      fallback_hint: "Use Listen to a browser tab instead, or Upload an audio or video file." } },
  };
  const respond = (pathname) => replies[pathname] || null;
  const { context, getElementById, calls } = loadDashboard({ search: "?session=s&lang=en", cfg: sitting({}), state: emptyState(),
    respond, globals: { FormData, File } });
  await flush(5);
  const posted = (pathname) => calls.filter((c) => c.pathname === pathname);

  // a browser tab: the language picks its fact-check sources, which can be international
  getElementById("tab-title").value = "Briefing on YouTube";
  getElementById("tab-lang").value = "ru";
  getElementById("tab-lang").onchange();
  assert.equal(getElementById("tab-country").value, "ru");
  getElementById("tab-country").value = "intl";
  await getElementById("tab-create").onclick();
  assert.deepEqual(JSON.parse(posted("/live/tab")[0].body), { title: "Briefing on YouTube", source_language: "ru", country: "intl" });
  assert.equal(posted("/live/tab")[0].method, "POST");
  assert.equal(context.location.search, "?session=2026-12-07-tab-120000");

  // a local file: nothing is sent without one; then multipart form data
  await getElementById("up-btn").onclick();
  assert.equal(getElementById("up-status").textContent, "Choose a file first.");
  assert.equal(posted("/live/upload").length, 0);
  getElementById("up-file").files = [new File(["RIFF...."], "clip.wav", { type: "audio/wav" })];
  getElementById("up-title").value = "Radio clip";
  getElementById("up-lang").value = "zh";
  getElementById("up-lang").onchange();
  assert.equal(getElementById("up-country").value, "cn");
  await getElementById("up-btn").onclick();
  const [upload] = posted("/live/upload");
  assert.equal(upload.method, "POST");
  assert.ok(upload.body instanceof FormData);
  assert.equal(upload.body.get("file").name, "clip.wav");
  assert.deepEqual(["title", "source_language", "country"].map((k) => upload.body.get(k)), ["Radio clip", "zh", "cn"]);
  assert.equal(context.location.search, "?session=2026-12-07-upload-clip-120000");
  replies["/live/upload"] = { status: 413, body: { error: "File is too large." } };
  await getElementById("up-btn").onclick();
  assert.equal(getElementById("up-status").textContent, "The file is too large.");
  assert.equal(getElementById("up-btn").disabled, false);

  // a media URL that the site blocks: its message, the fallback and two quick actions
  await getElementById("url-import-btn").onclick();
  assert.match(getElementById("url-job").innerHTML, /Paste an address first\./);
  assert.equal(posted("/live/catalog/import-url").length, 0);
  getElementById("url-input").value = " https://www.youtube.com/watch?v=abc ";
  getElementById("url-title").value = "Press conference";
  getElementById("url-lang").value = "es";
  getElementById("url-lang").onchange();
  assert.equal(getElementById("url-country").value, "es");
  await getElementById("url-import-btn").onclick();
  await flush(2);
  assert.deepEqual(JSON.parse(posted("/live/catalog/import-url")[0].body),
    { url: "https://www.youtube.com/watch?v=abc", title: "Press conference", source_language: "es", country: "es" });
  assert.equal(posted("/live/catalog/job")[0].params.get("id"), "job-1");
  const box = getElementById("url-job");
  assert.match(box.innerHTML, /class="url-fallback blocked" role="alert"/);
  assert.match(box.innerHTML, /This site blocked the download from our server\./);
  assert.match(box.innerHTML, /Use Listen to a browser tab instead, or Upload an audio or video file\./);
  assert.match(box.innerHTML, /data-fallback="tab">Use browser tab audio</);
  assert.match(box.innerHTML, /data-fallback="upload">Upload a file</);
  assert.equal(getElementById("url-import-btn").disabled, false);
  assert.equal(context.location.search, "?session=2026-12-07-upload-clip-120000", "a failed import opens nothing");

  const focused = [];
  getElementById("tab-title").focus = () => focused.push("tab-title");
  getElementById("up-file").focus = () => focused.push("up-file");
  getElementById("tab-title").value = "";
  const click = (fallback) => box.onclick({ target: { closest: () => ({ dataset: { fallback } }) } });
  click("tab");
  assert.equal(getElementById("tab-title").value, "Press conference", "what was typed carries over");
  assert.deepEqual([getElementById("tab-lang").value, getElementById("tab-country").value], ["es", "es"]);
  click("upload");
  assert.deepEqual(focused, ["tab-title", "up-file"]);

  // another interface language: the server's English hint gives way to the localized fallback
  const zh = loadDashboard({ search: "?session=s&lang=zh", cfg: sitting({}), state: emptyState(), respond });
  await flush(5);
  assert.equal(zh.context.I18N.uiLang, "zh");
  zh.getElementById("url-input").value = "https://www.youtube.com/watch?v=abc";
  await zh.getElementById("url-import-btn").onclick();
  await flush(2);
  const zhBox = zh.getElementById("url-job").innerHTML;
  assert.ok(zhBox.includes(STRINGS.zh["url_import.blocked_fallback"]), zhBox);
  assert.ok(zhBox.includes(STRINGS.zh["url_import.use_tab"]) && zhBox.includes(STRINGS.zh["url_import.use_upload"]));
  assert.ok(!zhBox.includes("Use Listen to a browser tab instead"));
});

// A scroll box like the browser's: scrollTop is clamped to the content, the content grows by `grow` when the
// transcript is rebuilt (so scrollHeight before the rebuild is the old height), and a programmatic move queues a scroll event.
function scrollBox(view, transcript, { height = 1000, client = 200 } = {}) {
  let top = 0, html = "";
  const box = { height, client, grow: 0, moved: false };
  Object.defineProperty(transcript, "innerHTML", {
    get: () => html,
    set: (value) => { html = value; box.height += box.grow; box.grow = 0; },
    configurable: true,
  });
  Object.defineProperty(view, "scrollHeight", { get: () => box.height, configurable: true });
  Object.defineProperty(view, "clientHeight", { get: () => box.client, configurable: true });
  Object.defineProperty(view, "scrollTop", {
    get: () => Math.max(0, Math.min(top, box.height - box.client)),
    set: (value) => { top = Math.max(0, Math.min(Number(value) || 0, box.height - box.client)); box.moved = true; },
    configurable: true,
  });
  box.bottom = () => box.height - box.client;
  box.user = (value) => { view.scrollTop = value; view.dispatch("scroll"); };   // the reader scrolls
  box.settle = () => { if (box.moved) { box.moved = false; view.dispatch("scroll"); } };   // the async event of a programmatic move
  return box;
}

test("live captions never pull a reader who scrolled up back to the bottom, and Follow live resumes at the bottom", async () => {
  const browser = captureBrowser();
  const state = emptyState();
  state.turns = [0, 10, 20, 30].map((t, i) => ({ ...layoutTurn(`t_000${i + 1}`, "unknown", t), session: TAB_CFG.id }));
  const { context, getElementById, sources } = loadDashboard({ search: `?session=${TAB_CFG.id}&lang=en`, cfg: TAB_CFG, state: emptyState(), globals: browser.globals });
  const follow = getElementById("follow");
  follow.checked = true;                         // index.html starts with Follow live on
  await flush(5);
  const send = (ev) => sources.at(-1).onmessage({ data: JSON.stringify({ session: TAB_CFG.id, ...ev }) });
  for (const turn of state.turns) send(turn);

  // live capture is on: the shared tab is streaming and captions keep arriving
  getElementById("mic-btn").onclick();
  await flush(4);
  const [sock] = browser.log.sockets;
  sock.onopen();
  sock.onmessage({ data: JSON.stringify({ type: "ready" }) });
  assert.equal(getElementById("mode-word").textContent, "Live from browser tab");
  context.setTimeout = (fn, ms) => { if (ms === 250) fn(); return 0; };   // refreshViews renders at once
  let n = 0;
  const caption = () => send({ type: "caption", t: 40 + n++, text: `word ${n}`, speaker: "Voice", speaker_key: "cluster:speaker_1", side: "unknown", turn_id: null });

  const view = getElementById("view-transcript");
  const box = scrollBox(view, getElementById("transcript"));
  getElementById("strip").onclick();             // open the transcript
  assert.equal(view.hidden, false);
  assert.equal(view.scrollTop, box.bottom(), "opening the transcript pins it to the bottom");
  box.settle();
  assert.equal(follow.checked, true, "the programmatic move is not read as the reader scrolling up");

  caption();
  assert.equal(view.scrollTop, box.bottom());
  box.grow = 300;                                // the caption row makes the transcript taller
  caption();
  assert.equal(view.scrollTop, box.bottom(), "pinned: follows new rows");
  box.settle();
  assert.equal(follow.checked, true);

  // one upward wheel tick unpins Follow live at once
  box.user(view.scrollTop - 40);
  assert.equal(follow.checked, false);
  const reading = view.scrollTop;
  for (let i = 0; i < 4; i++) {
    box.grow = 120;
    caption();
    box.settle();
    assert.equal(view.scrollTop, reading, "a live caption never yanks the reader back down");
    assert.equal(follow.checked, false);
  }
  box.user(400);                                 // further up, still free
  for (let i = 0; i < 2; i++) { caption(); box.settle(); }
  assert.equal(view.scrollTop, 400);
  assert.equal(follow.checked, false);

  // back at the bottom: Follow live turns itself on and keeps up again
  box.user(box.bottom());
  assert.equal(follow.checked, true);
  box.grow = 150;
  caption();
  assert.equal(view.scrollTop, box.bottom());
  box.settle();
  assert.equal(follow.checked, true);

  // rows shrinking below the reader clamp scrollTop down to the bottom: never an unpin
  box.height -= 100;
  view.dispatch("scroll");
  assert.equal(follow.checked, true);

  // ticking the box back on jumps to the newest line
  box.user(100);
  assert.equal(follow.checked, false);
  follow.checked = true;
  follow.onchange();
  assert.equal(view.scrollTop, box.bottom());
  box.settle();
  assert.equal(follow.checked, true);
  caption();
  assert.equal(view.scrollTop, box.bottom());
});

test("bare / opens the first available recording when the Parliament demo is missing, and ?session= still wins", async () => {
  const pmqs = sitting({ id: "2026-11-18-pmqs", title: "PMQs", available: false, video: "/media/pmqs.mp4" });
  const live = sitting({ id: "2026-12-05-mic", title: "Mic debate", mic: true, available: true });
  const zakharova = { ...ZAKHAROVA_CFG, title: "Zakharova", available: true, video: "/media/z.mp4" };
  const list = [live, pmqs, zakharova];
  const respond = (pathname) => (pathname === "/live/sessions" ? { body: { sessions: list } } : null);

  const bare = loadDashboard({ search: "", cfg: pmqs, state: emptyState(), respond });
  await flush(5);
  assert.equal(bare.getElementById("s-title").textContent, "Zakharova");
  assert.equal(bare.getElementById("video").src, "/media/z.mp4");
  assert.ok(!bare.calls.some((c) => c.params.get("t") === "end"), "no ?t=end forced on another sitting");
  assert.ok(bare.calls.some((c) => c.params.get("session") === zakharova.id));
  assert.ok(!bare.calls.some((c) => c.params.get("session") === pmqs.id));

  const asked = loadDashboard({ search: `?session=${pmqs.id}`, cfg: pmqs, state: emptyState(), respond });
  await flush(5);
  assert.equal(asked.getElementById("s-title").textContent, "PMQs");
  assert.ok(asked.calls.some((c) => c.params.get("session") === pmqs.id));
  assert.ok(!asked.calls.some((c) => c.params.get("session") === zakharova.id));

  const demo = loadDashboard({ search: "", cfg: { ...pmqs, available: true }, state: emptyState(),
    respond: (pathname) => (pathname === "/live/sessions" ? { body: { sessions: [zakharova, { ...pmqs, available: true }] } } : null) });
  await flush(5);
  assert.equal(demo.getElementById("s-title").textContent, "PMQs", "the demo stays the default when it can play");
});

// ------------------------------------------------------------------ recorded player
async function playerSitting(chapters) {
  const cfg = sitting({ id: "2026-12-01-rec", video: "/media/rec.mp4" });
  const respond = (pathname) => (pathname === "/live/chapters" ? { body: { chapters } } : null);
  const loaded = loadDashboard({ search: `?session=${cfg.id}&lang=en`, cfg, state: emptyState(), respond });
  loaded.getElementById("p-next").hidden = false;   // boot must hide it until chapters arrive
  await flush(8);
  assert.equal(loaded.getElementById("screen-note").textContent, "", "boot failed");
  return { ...loaded, video: loaded.getElementById("video"), ptime: loaded.getElementById("ptime") };
}

test("the recorded player shows position and total length, and follows durationchange", async () => {
  const p = await playerSitting([]);
  Object.assign(p.video, { duration: NaN, currentTime: 0 });
  p.video.dispatch("timeupdate");
  assert.equal(p.ptime.textContent, "00:00 / --:--");

  Object.assign(p.video, { duration: 35 * 60 + 18, currentTime: 9 * 60 + 40 });
  p.video.dispatch("durationchange");
  assert.equal(p.ptime.textContent, "09:40 / 35:18");

  p.video.duration = 3600 + 12 * 60 + 5;
  p.video.dispatch("durationchange");
  assert.equal(p.ptime.textContent, "0:09:40 / 1:12:05");
});

test("Next speaker shows only when the chapters list a member", async () => {
  const none = await playerSitting([]);
  assert.equal(none.getElementById("p-next").hidden, true);

  const members = await playerSitting([{ t: 30, kind: "procedure", name: "Prayers" }, { t: 60, kind: "member", name: "A Member", party: "Labour" }]);
  assert.equal(members.getElementById("p-next").hidden, false);
});

test("briefing links open the original Unicode passage and live reattribution withdraws the quote", async () => {
  const cfg = ZAKHAROVA_CFG, state = emptyState();
  const turn = { ...introTurns()[0], text: "📊 Это двенадцать.", source_lang: "ru" };
  state.turns = [turn];
  const valid = { turn_id: turn.id, speaker: turn.speaker, speaker_key: turn.speaker_key,
    quote: "двенадцать.", source_lang: "ru", start: 6, end: 17, t_start: 0 };
  state.briefing = { headline: "Бюджет", until: 10, turns: 1,
    quotes: [valid, { ...valid, quote: "incorrect" }, { ...valid, speaker: "Wrong" }],
    flagged: [{ speaker: "Speaker", claim: "Paraphrase", verdict: "context" }] };
  const { getElementById, sources } = loadDashboard({ search: `?session=${cfg.id}&lang=en`, cfg, state });
  await flush(5);
  const box = getElementById("briefing");
  assert.match(box.innerHTML, /двенадцать/);
  assert.doesNotMatch(box.innerHTML, /incorrect|Wrong|“Paraphrase”/);
  assert.match(box.innerHTML, /Quotes withheld for review · 2/);
  box.onclick({ target: { closest: () => ({ dataset: { quoteIndex: "0" } }) } });
  assert.match(getElementById("transcript").innerHTML, /📊 Это <mark>двенадцать\.<\/mark>/);
  push(sources, { ...turn, session: cfg.id, speaker: "Марина", speaker_key: "new" });
  assert.doesNotMatch(box.innerHTML, /двенадцать/);
  assert.match(box.innerHTML, /Quotes withheld for review · 3/);
});

test("live briefing updates coalesce, keep history and flag a late check without calling the writer", async () => {
  const cfg = ZAKHAROVA_CFG, state = emptyState();
  state.turns = introTurns();
  const previous = "a".repeat(32);
  state.briefing = { headline: "Бюджет", turns: 4, until: 40, version_id: "b".repeat(32),
    pending_checks: 1, stale: false, previous_versions: [previous] };
  const { getElementById, sources, context, calls, requests } = loadDashboard({
    cfg, state, search: `?session=${cfg.id}&lang=en`,
    respond: (path) => path === "/live/briefing/status"
      ? { body: { version_id: state.briefing.version_id, pending_checks: 0, stale: true } } : null,
  });
  await flush(5);
  const box = getElementById("briefing");
  assert.match(box.innerHTML, /Pending checks · 1/);
  assert.ok(box.innerHTML.includes("version=" + previous));
  getElementById("view-briefing").hidden = false;
  const timers = [];
  context.setTimeout = (fn) => timers.push(fn);
  push(sources, { type: "check", claim_id: "c1", final: true, status: "supported" });
  push(sources, { type: "briefing.inputs" });
  for (const fn of timers.splice(0)) fn();
  await flush(5);
  assert.equal(calls.filter((c) => c.pathname === "/live/briefing/status").length, 1);
  assert.match(box.innerHTML, /Outdated briefing/);
  assert.doesNotMatch(box.innerHTML, /Pending checks/);
  assert.deepEqual(requests, []);
});
