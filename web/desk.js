/* The Desk: the home screen for bringing in, tracking and finding sittings.
 *
 *   intake     one omnibox with five ways in (upload, link, UK Parliament, browser tab, microphone) and shared
 *              analysis settings (layout, batch or live, a brief for the analyst)
 *   jobs       what the server is downloading or analysing right now (/live/jobs + its event stream)
 *   archive    every sitting as a card or a table row, with filters, briefing preview and per-sitting actions
 *   search     claims, sittings and speakers across the whole archive (/live/search)
 *
 * The Chamber (app.js) owns navigation: the Desk asks DESPATCH_APP to open a sitting, and app.js tells the Desk
 * which sittings exist (setSessions) and whether one is still live (setLiveSession). The microphone form's own
 * controls (#m-*) stay wired by app.js, which records the voices.
 *
 * Every dynamic string goes through esc(); every URL that reaches an attribute goes through safeUrl().
 * Exposes globalThis.DESPATCH_DESK. Loads without a DOM (Node vm) and does nothing until mounted.
 */
(() => {
  "use strict";

  const hasDom = typeof document !== "undefined" && typeof document.getElementById === "function";
  const $ = (id) => (hasDom ? document.getElementById(id) : null);
  const T = (key, vars, lang) => {
    try { return globalThis.I18N ? globalThis.I18N.t(key, vars, lang) : key; } catch { return key; }
  };
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const ui = (key, vars) => esc(T(key, vars));
  const API = () => globalThis.DESPATCH_API || null;
  const APP = () => globalThis.DESPATCH_APP || null;
  const readOnly = () => APP()?.readOnly === true;
  const enc = encodeURIComponent;

  const LANG_COUNTRY = { en: "uk", es: "es", ru: "ru", zh: "cn" };
  const MODES = ["upload", "url", "parliament", "tab", "mic"];
  const MEDIA_EXT = /\.(mp4|webm|mkv|mov|m4v|mp3|wav|m4a|ogg|oga|opus|flac|aac)$/i;
  const PARL_EVENT = /parliamentlive\.tv\/Event\/Index\/([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})/i;
  const ACTIVE_JOB = new Set(["queued", "running", "downloading"]);
  // [server status, search tag, ribbon class, colour, label key]
  const VERDICTS = [
    ["supported", "true", "v-true", "var(--true)", "archive.verdict_true"],
    ["contradicted", "false", "v-false", "var(--false)", "archive.verdict_false"],
    ["misleading", "misleading", "v-mislead", "var(--mislead)", "archive.verdict_misleading"],
    ["context", "context", "v-context", "var(--context)", "archive.verdict_context"],
    ["unverified", "unverified", "v-unverified", "var(--unverified)", "archive.verdict_unverified"],
  ];
  const verdictInfo = (code) => VERDICTS.find((v) => v[0] === code || v[1] === code) || VERDICTS[4];
  // A job's journey. Batch analysis reports extracting_audio … briefing (batch.py); imports only download.
  const JOB_STEPS = [
    { key: "jobs.stage_queued", stages: ["queued"] },
    { key: "jobs.stage_convert", stages: ["running", "preparing", "extracting_audio", "uploading", "converting", "downloading", "download"] },
    { key: "jobs.stage_transcribe", stages: ["transcribing"] },
    { key: "jobs.stage_analyse", stages: ["analysing"] },
    { key: "jobs.stage_factcheck", stages: ["portraits", "factchecking"] },
    { key: "jobs.stage_briefing", stages: ["briefing"] },
    { key: "jobs.stage_done", stages: ["ready", "done"] },
  ];
  const IMPORT_STEPS = [
    { key: "jobs.stage_queued", stages: ["queued"] },
    { key: "jobs.stage_download", stages: ["running", "preparing", "downloading", "download", "converting", "extracting_audio"] },
    { key: "jobs.stage_done", stages: ["ready", "done"] },
  ];
  const BATCH_STAGES = new Set(["extracting_audio", "transcribing", "analysing", "portraits", "factchecking", "briefing"]);

  const state = {
    mounted: false, open: false, loaded: false,
    sessions: [], activeId: null, live: null,
    mode: "upload", layout: "single", processing: "batch",
    file: null, upload: null, refDocs: [],
    jobs: new Map(), dismissed: new Set(), jobsSub: null, refreshTimer: null,
    filters: { status: "all", source: "any", lang: "any", flagged: false, sort: "newest" },
    view: "grid",
    query: "", searchTimer: null, searchSeq: 0, lastSearch: null,
    parl: { selected: null, agendaSeq: 0 },
    urlParl: { event: null, data: null, selected: null, seq: 0, timer: null },
    menu: null, sheetReturn: null, liveTimer: null,
  };

  // ------------------------------------------------------------------ small helpers
  function safeUrl(value) {
    const s = String(value ?? "").trim();
    if (!s) return "";
    if (/^\/(?![\\/])[^\s<>]*$/.test(s) || /^https?:\/\/[^\s<>]+$/i.test(s)) return s;
    if (/^data:image\/(png|jpe?g|webp|gif);base64,[a-z0-9+/=\s]+$/i.test(s)) return s;
    return "";
  }
  function fmtClock(sec) {
    const s = Math.max(0, Math.floor(Number(sec) || 0));
    const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60), r = s % 60;
    const two = (n) => String(n).padStart(2, "0");
    return h ? `${h}:${two(m)}:${two(r)}` : `${two(m)}:${two(r)}`;
  }
  function fmtBytes(n) {
    const units = ["B", "KB", "MB", "GB"];
    let v = Number(n) || 0, i = 0;
    while (v >= 1024 && i < units.length - 1) { v /= 1024; i++; }
    return `${v >= 10 || i === 0 ? Math.round(v) : v.toFixed(1)} ${units[i]}`;
  }
  function fmtNum(n) {
    try { return globalThis.I18N?.fmtNumber ? globalThis.I18N.fmtNumber(n) : String(n); } catch { return String(n); }
  }
  const eventDay = (s) => "event_date" in s ? s.event_date : s.date;
  const dayLabel = (s) => eventDay(s) ? fmtDay(eventDay(s)) : T("desk.unknown");
  function fmtDay(date) {
    if (!date) return "";
    try { return globalThis.I18N.fmtDate(date, { day: "numeric", month: "short", year: "numeric", timeZone: "UTC" }); }
    catch { return String(date); }
  }
  function langName(code) {
    try { return globalThis.I18N.langName(code); } catch { return code; }
  }
  function setI18n(el, key) {
    if (!el) return;
    el.dataset.i18n = key;
    el.textContent = T(key);
  }
  function setStatus(id, text, tone) {
    const el = $(id);
    if (!el) return;
    delete el.dataset.i18n;
    el.textContent = text || "";
    if (tone) el.dataset.tone = tone; else delete el.dataset.tone;
  }
  const errorText = (res, fallbackKey) => (res?.data && (res.data.error || res.data.message)) || T(fallbackKey);
  function toast(text, kind = "info") {
    const box = $("toasts");
    if (!box) return;
    const el = document.createElement("div");
    el.className = `toast toast-${kind}`;
    el.innerHTML = `<span>${esc(text)}</span>`;
    box.prepend(el);
    while (box.children.length > 3) box.lastChild.remove();
    setTimeout(() => el.classList.add("out"), 6000);
    setTimeout(() => el.remove(), 6600);
  }
  function initials(name) {
    const parts = String(name || "").replace(/^(Sir|Dame|Dr|Mr|Mrs|Ms|Lord|Baroness)\s+/i, "").split(/\s+/).filter(Boolean);
    return ((parts[0]?.[0] || "") + (parts.length > 1 ? parts[parts.length - 1][0] : "")).toUpperCase() || "?";
  }
  const sessionById = (id) => state.sessions.find((s) => s.id === id) || null;
  const isMac = () => typeof navigator !== "undefined" && /Mac|iPhone|iPad/.test(navigator.platform || navigator.userAgent || "");
  const shortcutKey = () => (isMac() ? "⌘K" : "Ctrl K");

  function openSitting(id, t) {
    if (!id || showPendingRefs(id)) return;
    const opts = t != null && Number.isFinite(Number(t)) ? { t: Math.max(0, Math.floor(Number(t))) } : {};
    if (APP()?.openSession) APP().openSession(id, opts);
    else location.search = `?session=${enc(id)}${opts.t != null ? `&t=${opts.t}` : ""}`;
  }
  function sittingHref(id, t) {
    return `?session=${enc(id)}${t != null && Number.isFinite(Number(t)) ? `&t=${Math.max(0, Math.floor(Number(t)))}` : ""}`;
  }

  // ------------------------------------------------------------------ what a sitting is
  function sourceKind(s) {
    if (s.source_kind) return s.source_kind;
    if (s.mic) return "mic";
    if (s.tab_audio) return "tab";
    if (!s.imported) return "builtin";
    if (s.feed === "parliamentlive") return "parliamentlive";
    return /-url-/.test(s.id) ? "url" : "upload";
  }
  const sourceGroup = (kind) => (kind === "builtin" || kind === "parliamentlive" ? "parliament" : kind);
  const sourceLabel = (kind) => T(`archive.source_${sourceGroup(kind)}`);
  function activeJobFor(id) {
    for (const j of state.jobs.values()) if (j.session === id && ACTIVE_JOB.has(j.state)) return j;
    return null;
  }
  function lastJobFor(id) {
    let last = null;
    for (const j of state.jobs.values()) {
      if (j.session !== id) continue;
      if (!last || String(j.updated_at || "") > String(last.updated_at || "")) last = j;
    }
    return last;
  }
  function statusOf(s) {
    if (state.live?.live && state.live.id === s.id) return "live";
    if (activeJobFor(s.id) || s.summary?.status === "analysing" || s.summary?.active_job_id) return "processing";
    if (lastJobFor(s.id)?.state === "failed") return "failed";
    if (!s.available) return "novideo";
    const st = s.summary?.status;
    if (st === "empty") return "draft";
    return st === "partial" ? "partial" : "ready";
  }
  function statusLabel(st) {
    if (st === "novideo") return T("drawer.no_video").replace(/^[\s.,。，]+/, "");
    if (st === "partial") return T("desk.partial");
    if (st === "draft") return T("archive.status_draft");
    return T(`archive.status_${st}`);
  }
  const verdictCounts = (s) => s.summary?.verdicts || {};
  const flaggedCount = (s) => (Number(verdictCounts(s).contradicted) || 0) + (Number(verdictCounts(s).misleading) || 0);

  // ------------------------------------------------------------------ archive
  function filteredSessions() {
    const f = state.filters;
    const list = state.sessions.filter((s) => {
      const st = statusOf(s);
      if (f.status === "live" && st !== "live") return false;
      if (f.status === "processing" && st !== "processing") return false;
      if (["ready", "partial"].includes(f.status) && st !== f.status) return false;
      if (f.status === "draft" && st !== "draft" && st !== "novideo") return false;
      if (f.source !== "any" && sourceGroup(sourceKind(s)) !== f.source) return false;
      if (f.lang !== "any" && (s.source_language || "en") !== f.lang) return false;
      if (f.flagged && !flaggedCount(s)) return false;
      return true;
    });
    const byDate = (a, b) => String(eventDay(a) || a.date || "").localeCompare(String(eventDay(b) || b.date || "")) || String(a.id).localeCompare(String(b.id));
    const sorters = {
      newest: (a, b) => byDate(b, a),
      oldest: byDate,
      title: (a, b) => String(a.title || "").localeCompare(String(b.title || "")),
      claims: (a, b) => (Number(b.summary?.claims) || 0) - (Number(a.summary?.claims) || 0) || byDate(b, a),
    };
    return list.sort(sorters[f.sort] || sorters.newest);
  }

  function verdictBlock(s, withLegend = true) {
    const counts = verdictCounts(s);
    const parts = VERDICTS.map(([code, , cls, colour, key]) => ({ n: Number(counts[code]) || 0, cls, colour, label: T(key) })).filter((p) => p.n > 0);
    const total = parts.reduce((a, p) => a + p.n, 0);
    if (!total) return "";
    const summary = parts.map((p) => `${p.label} ${fmtNum(p.n)}`).join(", ");
    const ribbon = `<div class="verdict-ribbon" role="img" aria-label="${ui("archive.verdicts_aria", { summary })}">${parts.map((p) => `<i class="${p.cls}" style="flex:${p.n}"></i>`).join("")}</div>`;
    if (!withLegend) return ribbon;
    return `${ribbon}<div class="verdict-legend" aria-hidden="true">${parts.map((p) => `<span style="--c:${p.colour}">${esc(p.label)} ${esc(fmtNum(p.n))}</span>`).join("")}</div>`;
  }

  function avatarsHtml(s) {
    const speakers = Array.isArray(s.summary?.speakers) ? s.summary.speakers : [];
    if (!speakers.length) return "";
    const shown = speakers.slice(0, 4).map((p) => {
      const photo = safeUrl(p.photo);
      return photo ? `<img src="${esc(photo)}" alt="" title="${esc(p.name)}" loading="lazy">`
        : `<span title="${esc(p.name)}" aria-hidden="true">${esc(initials(p.name))}</span>`;
    }).join("");
    const extra = speakers.length > 4 ? `<span class="more" title="${ui("archive.more_speakers", { n: speakers.length - 4 })}">+${speakers.length - 4}</span>` : "";
    return `<div class="avatars" aria-label="${ui("archive.speakers", { n: speakers.length })}">${shown}${extra}</div>`;
  }

  function openButton(s, cls = "desk-btn primary") {
    const sum = s.summary || {};
    const resume = Number(sum.next_gap ?? sum.resume_at) || 0;
    const media = !s.mic && !s.tab_audio;
    if (media && sum.status === "partial" && resume > 5 && (!sum.duration_s || resume < sum.duration_s)) {
      return `<a class="${cls}" href="${esc(sittingHref(s.id, resume))}" data-open="${esc(s.id)}" data-t="${Math.floor(resume)}">${ui("archive.search_jump", { time: fmtClock(resume) })}</a>`;
    }
    return `<a class="${cls}" href="${esc(sittingHref(s.id))}" data-open="${esc(s.id)}">${ui("archive.open")}</a>`;
  }

  function highlightsButton(s, ready = false) {
    if (!s || s.mic || s.tab_audio || !s.video || !s.available || !(ready || s.summary?.turns || s.summary?.claims)) return "";
    return `<button type="button" class="desk-btn" data-highlights="${esc(s.id)}">${ui("desk.highlights")}</button>`;
  }

  function coverageRibbon(sum, dur, pct) {
    const ranges = dur && Array.isArray(sum.coverage) ? sum.coverage.map(([a, b]) =>
      `<i style="left:${100 * a / dur}%;width:${100 * (b - a) / dur}%"></i>`).join("")
      : pct ? `<i style="left:0;width:${pct}%"></i>` : "";
    return ranges ? `<span class="coverage-ribbon" title="${ui("archive.coverage", { pct })}">${ranges}</span>` : "";
  }

  function progressInfo(sum) {
    const parts = [];
    if (sum.coverage_s > 0) {
      parts.push(T("desk.processed", { time: fmtClock(sum.coverage_s) }));
      if (sum.speech_s != null) parts.push(T("desk.speech", { time: fmtClock(sum.speech_s) }));
    }
    if (sum.checks_total) parts.push(T("desk.final_checks", { n: `${sum.checks_done}/${sum.checks_total}` }));
    if (sum.checks_pending) parts.push(T("desk.brief_pending", { n: sum.checks_pending }));
    if (sum.checks_provisional) parts.push(T("desk.provisional", { n: sum.checks_provisional }));
    if (sum.checks_deferred) parts.push(T("desk.deferred", { n: sum.checks_deferred }));
    const failures = Object.entries(sum.failed_phases || {});
    if (sum.checks_failed) failures.push(["checks", sum.checks_failed]);
    if (failures.length) {
      const failed = failures.reduce((n, [, count]) => n + count, 0);
      const phases = failures.map(([phase, n]) => T(`desk.failed_${phase}`, { n }));
      parts.push(`${T("desk.failed_steps", { n: failed })} (${phases.join(", ")})`);
    }
    return parts.length ? `<div class="dossier-progress">${esc(parts.join(" · "))}</div>` : "";
  }

  function card(s) {
    const sum = s.summary || {};
    const st = statusOf(s);
    const lang = s.source_language || "en";
    const thumb = safeUrl(sum.thumbnail);
    const dur = Number(sum.duration_s) || 0;
    const pct = Math.min(100, Math.max(0, Number(sum.coverage_pct) || 0));
    const kind = sourceKind(s);
    const topics = (Array.isArray(sum.topics) ? sum.topics : []).slice(0, 3);
    const current = s.evidence_mode === "current" && T("desk.saved_cutoff", { date: fmtDay(s.evidence_cutoff) });
    const meta = [s.house || sourceLabel(kind), dayLabel(s), current, langName(lang)].filter(Boolean);
    return `<article class="dossier-card" data-session="${esc(s.id)}">
      <div class="dossier-thumb">
        ${thumb ? `<img src="${esc(thumb)}" alt="" loading="lazy">` : `<span class="thumb-fallback">${esc(sourceLabel(kind))}</span>`}
        <span class="dossier-badge" data-state="${esc(st)}">${esc(statusLabel(st))}</span>
        ${dur ? `<span class="dossier-duration" title="${ui("archive.duration", { time: fmtClock(dur) })}">${esc(fmtClock(dur))}</span>` : ""}
        ${coverageRibbon(sum, dur, pct)}
      </div>
      <div class="dossier-body">
        <h3><a href="${esc(sittingHref(s.id))}" data-open="${esc(s.id)}" lang="${esc(lang)}">${esc(s.title || s.id)}</a></h3>
        <div class="dossier-meta">${meta.map((m) => `<span>${esc(m)}</span>`).join("")}</div>
        ${sum.headline ? `<p class="dossier-headline" lang="${esc(lang)}">${esc(sum.headline)}</p>` : ""}
        ${progressInfo(sum)}
        ${verdictBlock(s)}
        ${avatarsHtml(s)}
        ${topics.length ? `<div class="topic-pills">${topics.map((x) => `<span lang="${esc(lang)}" title="${esc(x)}">${esc(x)}</span>`).join("")}</div>` : ""}
      </div>
      <div class="dossier-foot">
        ${openButton(s)}
        ${highlightsButton(s)}
        ${s.available || sum.has_briefing ? `<button type="button" class="desk-btn" data-briefing="${esc(s.id)}">${ui("archive.briefing")}</button>` : ""}
        <span class="spacer"></span>
        <button type="button" class="overflow-btn" data-menu="${esc(s.id)}" aria-haspopup="menu" aria-expanded="false" aria-label="${ui("archive.more_actions", { title: s.title || s.id })}">···</button>
      </div>
    </article>`;
  }

  function tableRow(s) {
    const sum = s.summary || {};
    const st = statusOf(s);
    const lang = s.source_language || "en";
    const dur = Number(sum.duration_s) || 0;
    return `<tr data-session="${esc(s.id)}">
      <td class="title"><a href="${esc(sittingHref(s.id))}" data-open="${esc(s.id)}" lang="${esc(lang)}" title="${esc(s.title)}">${esc(s.title || s.id)}</a></td>
      <td>${esc(dayLabel(s))}</td>
      <td>${esc(sourceLabel(sourceKind(s)))}</td>
      <td class="num">${dur ? esc(fmtClock(dur)) : "–"}</td>
      <td class="num">${esc(fmtNum(Number(sum.claims) || 0))}</td>
      <td>${verdictBlock(s, false)}</td>
      <td><span class="dossier-badge" data-state="${esc(st)}">${esc(statusLabel(st))}</span>${progressInfo(sum)}</td>
      <td class="actions">${openButton(s, "desk-btn")} ${highlightsButton(s)} <button type="button" class="overflow-btn" data-menu="${esc(s.id)}" aria-haspopup="menu" aria-expanded="false" aria-label="${ui("archive.more_actions", { title: s.title || s.id })}">···</button></td>
    </tr>`;
  }

  function renderArchive() {
    const box = $("archive-content");
    if (!box) return;
    closeMenu();
    const count = $("archive-count");
    if (count) count.textContent = state.loaded ? fmtNum(state.sessions.length) : "";
    if (!state.loaded) { box.innerHTML = `<p class="status-line">${ui("archive.loading")}</p>`; return; }
    if (!state.sessions.length) {
      box.innerHTML = `<div class="archive-empty"><b>${ui("archive.empty_title")}</b>${ui("archive.empty_body")}</div>`;
      return;
    }
    const list = filteredSessions();
    if (!list.length) {
      box.innerHTML = `<div class="archive-empty"><b>${ui("archive.no_match")}</b><button type="button" class="desk-btn" data-action="clear-filters">${ui("archive.clear_filters")}</button></div>`;
      return;
    }
    if (state.view === "table") {
      const sort = state.filters.sort;
      const aria = (col) => (col === "title" && sort === "title" ? "ascending" : col === "date" && sort === "newest" ? "descending"
        : col === "date" && sort === "oldest" ? "ascending" : col === "claims" && sort === "claims" ? "descending" : "none");
      box.innerHTML = `<div class="archive-table-wrap"><table class="archive-table"><thead><tr>
        <th aria-sort="${aria("title")}"><button type="button" data-sort="title">${ui("archive.table_title")}</button></th>
        <th aria-sort="${aria("date")}"><button type="button" data-sort="date">${ui("archive.table_date")}</button></th>
        <th>${ui("archive.table_source")}</th>
        <th class="num">${ui("archive.table_duration")}</th>
        <th class="num" aria-sort="${aria("claims")}"><button type="button" data-sort="claims">${ui("archive.table_claims")}</button></th>
        <th>${ui("archive.table_verdicts")}</th><th>${ui("archive.table_status")}</th><th>${ui("archive.table_actions")}</th>
      </tr></thead><tbody>${list.map(tableRow).join("")}</tbody></table></div>`;
      return;
    }
    box.innerHTML = `<div class="archive-grid">${list.map(card).join("")}</div>`;
  }

  function renderLangFilter() {
    const sel = $("archive-lang");
    if (!sel) return;
    const langs = [...new Set(state.sessions.map((s) => s.source_language || "en"))].sort();
    if (state.filters.lang !== "any" && !langs.includes(state.filters.lang)) state.filters.lang = "any";
    sel.innerHTML = `<option value="any" data-i18n="archive.search_any_language">${ui("archive.search_any_language")}</option>`
      + langs.map((code) => `<option value="${esc(code)}">${esc(langName(code))}</option>`).join("");
    sel.value = state.filters.lang;
  }

  function syncFilterControls() {
    document.querySelectorAll("#archive-filters [data-status]").forEach((b) => b.setAttribute("aria-pressed", String(b.dataset.status === state.filters.status)));
    $("archive-flagged")?.setAttribute("aria-pressed", String(state.filters.flagged));
    if ($("archive-source")) $("archive-source").value = state.filters.source;
    if ($("archive-sort")) $("archive-sort").value = state.filters.sort;
    if ($("archive-lang")) $("archive-lang").value = state.filters.lang;
    document.querySelectorAll("#archive-view [data-value]").forEach((b) => b.setAttribute("aria-pressed", String(b.dataset.value === state.view)));
  }

  // ------------------------------------------------------------------ per-sitting menu
  function closeMenu() {
    if (!state.menu) return;
    state.menu.menu.remove();
    state.menu.button.setAttribute("aria-expanded", "false");
    state.menu = null;
  }
  function openMenu(button, id) {
    const same = state.menu?.button === button;
    closeMenu();
    if (same) return;
    const s = sessionById(id);
    if (!s) return;
    const api = API();
    const lang = s.source_language || "en";
    const canAnalyse = !readOnly() && s.available && !s.mic && !s.tab_audio;
    const items = readOnly() ? [] : [`<li role="none"><button type="button" role="menuitem" data-action="edit" data-id="${esc(id)}">${ui("archive.action_edit")}</button></li>`];
    if (canAnalyse && Object.keys(s.summary?.retryable_phases || {}).length && !activeJobFor(id)) {
      items.push(`<li role="none"><button type="button" role="menuitem" data-action="retry" data-id="${esc(id)}">${ui("desk.retry_steps")}</button></li>`);
    }
    if (canAnalyse) items.push(`<li role="none"><button type="button" role="menuitem" data-action="analyse" data-id="${esc(id)}">${ui("archive.action_analyse")}</button></li>`);
    if (api) {
      if (items.length) items.push('<li role="none"><hr></li>');
      items.push(`<li role="none"><a role="menuitem" href="${esc(api.exportBriefingUrl(id, "docx"))}" download>${ui("brief.docx_btn")}</a></li>`);
      items.push(`<li role="none"><a role="menuitem" href="${esc(api.exportBriefingUrl(id, "html"))}" target="_blank" rel="noopener">${ui("brief.memo_btn")}</a></li>`);
      for (const fmt of ["json", "md", "html"]) {
        items.push(`<li role="none"><a role="menuitem" href="${esc(api.exportDossierUrl(id, fmt))}" download>${ui("archive.action_export_dossier")} (.${fmt})</a></li>`);
      }
      for (const [fmt, key] of [["txt", "archive.export_txt"], ["md", "archive.export_md"], ["srt", "archive.export_srt"]]) {
        items.push(`<li role="none"><a role="menuitem" href="${esc(api.exportTranscriptUrl(id, fmt, "original", lang))}" download>${ui(key)}</a></li>`);
      }
    }
    if (!readOnly()) {
      items.push('<li role="none"><hr></li>');
      items.push(`<li role="none"><button type="button" role="menuitem" class="danger" data-action="reset" data-id="${esc(id)}">${ui("archive.action_reset")}</button></li>`);
      if (s.imported) items.push(`<li role="none"><button type="button" role="menuitem" class="danger" data-action="delete" data-id="${esc(id)}">${ui("archive.action_delete")}</button></li>`);
    }
    const menu = document.createElement("ul");
    menu.className = "overflow-menu";
    menu.setAttribute("role", "menu");
    menu.innerHTML = items.join("");
    (button.closest(".dossier-card, td") || button.parentElement).append(menu);
    button.setAttribute("aria-expanded", "true");
    state.menu = { menu, button };
    menu.querySelector("[role=menuitem]")?.focus();
    menu.addEventListener("keydown", (ev) => {
      const entries = [...menu.querySelectorAll("[role=menuitem]")];
      const i = entries.indexOf(document.activeElement);
      if (ev.key === "Escape") { ev.preventDefault(); ev.stopPropagation(); closeMenu(); button.focus(); }
      else if (ev.key === "ArrowDown") { ev.preventDefault(); entries[(i + 1) % entries.length]?.focus(); }
      else if (ev.key === "ArrowUp") { ev.preventDefault(); entries[(i - 1 + entries.length) % entries.length]?.focus(); }
      else if (ev.key === "Tab") closeMenu();
    });
  }

  async function sessionAction(action, id) {
    closeMenu();
    const s = sessionById(id);
    const api = API();
    if (!s || !api) return;
    const title = s.title || id;
    if (action === "edit") { openEdit(id); return; }
    if (action === "analyse" || action === "retry") {
      if (showPendingRefs(id)) return;
      const opts = action === "retry" ? { retry_failed: true } : {};
      if (s.pending_references) {
        if (!confirm(T("desk.ref_reopen", { title }))) return;
        opts.continue_without_references = true;
      }
      let res = await api.startBatchAnalysis(id, opts).catch(() => null);
      if (action === "analyse" && res?.status === 409 && res.data?.code === "analysis_exists") {
        if (!confirm(T("archive.reanalyse_confirm", { title }))) return;
        res = await api.startBatchAnalysis(id, { ...opts, replace: true }).catch(() => null);
      }
      const j = res?.data?.job || res?.data;
      if (res?.ok) { if (j?.id) upsertJob(j); toast(T("archive.reanalyse_started", { title })); refreshJobs(); scheduleRefresh(400); }
      else toast(T("desk.start_failed", { error: errorText(res, "upload.failed") }), "alert");
      return;
    }
    if (action === "reset") {
      if (!confirm(T("archive.reset_confirm", { title }))) return;
      if (APP()?.getLiveInfo?.()?.id === id && APP().resetCurrentSession) { await APP().resetCurrentSession({ confirmed: true }); }
      else await api.resetSession(id).catch(() => null);
      scheduleRefresh(200);
      return;
    }
    if (action === "delete") {
      const preview = await api.previewSessionRemoval?.(id)?.catch(() => null);
      const scope = preview?.ok ? preview.data : null;
      const count = scope?.listed_reference_documents;
      const recording = scope?.recording === "none" ? "" :
        T(scope?.recording === "shared" ? "archive.delete_shared" : "archive.delete_recording");
      const notice = [
        T("archive.delete_title"),
        [T("archive.delete_body", { title }), recording].filter(Boolean).join(" "),
        T("archive.delete_retained"),
        [count > 0 ? T("archive.delete_count", { n: count }) : "",
          T("archive.delete_docs", { edit: T("archive.action_edit") })].filter(Boolean).join("\n"),
      ];
      if (!confirm(notice.join("\n\n"))) return;
      const res = await api.deleteSession(id).catch(() => null);
      if (res?.ok) {
        toast(T("archive.deleted", { title }));
        closeSheet();
        if (APP()?.getLiveInfo?.()?.id === id) APP().showDesk?.({ forget: true });
        refresh();
      } else toast(T("archive.delete_failed"), "alert");
    }
  }

  // ------------------------------------------------------------------ sheets: briefing preview and edit
  function sheetFrame({ title, sub, body, foot, modal = false, label = "sheet-title" }) {
    return `<div class="sheet${modal ? " modal" : ""}" role="dialog" aria-modal="true" aria-labelledby="${label}">
      <header class="sheet-head"><div style="flex:1;min-width:0"><h2 id="${label}">${title}</h2>${sub ? `<p>${sub}</p>` : ""}</div>
        <button type="button" class="sheet-close" data-sheet-close aria-label="${ui("archive.close")}">×</button></header>
      <div class="sheet-body" id="sheet-body">${body}</div>
      <footer class="sheet-foot">${foot}</footer>
    </div>`;
  }
  function openSheet(html) {
    const bd = $("sheet-backdrop");
    if (!bd) return null;
    closeMenu();
    if (bd.hidden) state.sheetReturn = document.activeElement;
    bd.innerHTML = html;
    bd.hidden = false;
    (bd.querySelector("[autofocus]") || bd.querySelector("[data-sheet-close]"))?.focus();
    return bd.firstElementChild;
  }
  function closeSheet() {
    const bd = $("sheet-backdrop");
    if (!bd || bd.hidden) return;
    bd.querySelector("video")?.pause();
    bd.hidden = true;
    bd.innerHTML = "";
    const back = state.sheetReturn;
    state.sheetReturn = null;
    if (back && document.contains?.(back)) back.focus?.();
  }
  function trapFocus(ev, root) {
    if (ev.key !== "Tab" || !root) return;
    const nodes = [...root.querySelectorAll("a[href], button:not([disabled]), input:not([disabled]), select, textarea, summary, [tabindex]:not([tabindex='-1'])")]
      .filter((el) => !el.hidden && el.offsetParent !== null);
    if (!nodes.length) return;
    const first = nodes[0], last = nodes[nodes.length - 1];
    if (ev.shiftKey && document.activeElement === first) { ev.preventDefault(); last.focus(); }
    else if (!ev.shiftKey && document.activeElement === last) { ev.preventDefault(); first.focus(); }
  }

  function briefLang(s) {
    const offered = Array.isArray(s.output_languages) && s.output_languages.length ? s.output_languages : ["en", s.source_language || "en"];
    const I = globalThis.I18N;
    for (const lang of [I?.uiLang, I?.lang, s.source_language, "en"]) if (lang && offered.includes(lang)) return lang;
    return offered[0] || "en";
  }
  function briefingHtml(b, s) {
    const lang = s.source_language || "en";
    const text = (path) => {
      try { return globalThis.I18N.tx(b, path); } catch { /* fall through */ }
      const keys = Array.isArray(path) ? path : [path];
      return { text: keys.reduce((o, k) => (o == null ? o : o[k]), b) ?? "", lang };
    };
    const span = (path) => { const r = text(path); return `<span lang="${esc(r.lang || lang)}">${esc(r.text)}</span>`; };
    const list = (field, label, row) => (Array.isArray(b[field]) && b[field].length
      ? `<p class="b-h2">${ui(label)}</p><ul>${b[field].map((item, i) => `<li>${row(item, i)}</li>`).join("")}</ul>` : "");
    const notice = globalThis.I18N.briefingNotice(b);
    const FLAG = { contradicted: "contradicted", misleading: "misleading", context: "context" };
    return `<article class="b-page">
      <p class="b-kicker"><span lang="${esc(lang)}">${esc(s.title)}</span>, ${esc(dayLabel(s))}</p>
      ${notice ? `<p class="b-notice" role="status">${esc(notice)}</p>` : ""}
      <h2>${span("headline")}</h2>
      <p class="b-sum">${span("summary")}</p>
      ${Array.isArray(b.sides) && b.sides.length ? `<div class="b-sides">${b.sides.slice(0, 2).map((_, i) => `<section style="--c:${i ? "var(--against)" : "var(--for)"}"><h3>${span(["sides", i, "side"])}</h3><p>${span(["sides", i, "case"])}</p></section>`).join("")}</div>` : ""}
      ${Array.isArray(b.flagged) && b.flagged.length ? `<h3 class="b-h">${ui("brief.flagged_h")}</h3><ul class="b-facts">${b.flagged.map((f, i) => {
        const v = FLAG[f.verdict] || "context";
        return `<li><span class="verdict v-${v}">${esc(T(`verdict.${v}`))}</span><div><b lang="${esc(lang)}">${esc(f.speaker)}</b> ${span(["flagged", i, "claim"])}<span class="b-why">${span(["flagged", i, "why"])}</span></div></li>`;
      }).join("")}</ul>` : ""}
      ${Array.isArray(b.quotes) && b.quotes.length ? `<h3 class="b-h">${ui("brief.quotes_h")}</h3><div class="b-quotes">${b.quotes.slice(0, 3).map((q) => `<blockquote><span lang="${esc(q.source_lang || lang)}">${esc(q.quote)}</span><cite lang="${esc(lang)}">${esc(q.speaker)}</cite>${Number.isFinite(q.t_start) ? ` <a href="${esc(sittingHref(s.id, q.t_start))}">${esc(fmtClock(q.t_start))}</a>` : ""}</blockquote>`).join("")}</div>` : ""}
      ${b.quotes_for_review ? `<p class="hint">${ui("desk.quote_review", { n: b.quotes_for_review })}</p>` : ""}
      ${list("key_moments", "brief.md_moments", (m, i) => `<span class="b-time">${esc(m.time)}</span> <b lang="${esc(lang)}">${esc(m.speaker)}</b> ${span(["key_moments", i, "what"])}`)}
      ${list("watch_next", "brief.follow_up_h", (_, i) => span(["watch_next", i]))}
      ${b.previous_versions?.length ? `<details class="b-history"><summary>${ui("desk.brief_history")}</summary>${b.previous_versions.map((version, i) =>
        `<a href="${esc(API().exportBriefingUrl(s.id, "html", { version }))}" target="_blank" rel="noopener">${ui("desk.brief_version", { n: i + 1 })}</a>`).join("")}</details>` : ""}
    </article>`;
  }
  function briefingPlain(b, s) {
    const get = (path) => { try { return globalThis.I18N.tx(b, path).text; } catch { return ""; } };
    const L = [`${s.title}${eventDay(s) ? `, ${eventDay(s)}` : ""}`, "", get("headline"), "", get("summary")];
    const notice = globalThis.I18N.briefingNotice(b);
    if (notice) L.unshift(notice, "");
    if (b.flagged?.length) { L.push("", T("brief.md_flagged")); b.flagged.forEach((f, i) => L.push(`- ${f.speaker}: ${get(["flagged", i, "claim"])} ${get(["flagged", i, "why"])}`)); }
    if (b.watch_next?.length) { L.push("", T("brief.follow_up_h")); b.watch_next.forEach((_, i) => L.push(`- ${get(["watch_next", i])}`)); }
    return L.join("\n");
  }

  async function openHighlights(id) {
    const s = sessionById(id);
    if (!s || !safeUrl(s.video)) return;
    $("video")?.pause();
    const sheet = openSheet(sheetFrame({title:ui("desk.highlights"), sub:esc(s.title),
      body:`<p role="status">${ui("archive.loading")}</p>`, foot:""}));
    if (!sheet) return;
    const body = $("sheet-body");
    const res = await API().highlights(id).catch(() => null);
    if (!sheet.isConnected) return;
    const moments = res?.data?.moments || [];
    if (!res?.ok || !moments.length) {
      body.textContent = T(res?.ok ? "desk.highlight_empty" : "desk.highlight_error");
      return;
    }
    const kind = m => m.kind === "position" ? T("desk.highlight_position") : m.kind === "promise"
      ? T("desk.highlight_promise") : T(`verdict.${m.kind}`);
    const who = m => {
      const number = /^Speaker (\d+)$/.exec(m.speaker || "");
      if (number) return T("desk.voice_number", {n:number[1]});
      if (s.review_recorded_speakers && ["voice_reference", "voice_paired"].includes(m.name_source)) return T("speaker.unidentified_speaker");
      return m.speaker || T("speaker.unidentified_speaker");
    };
    body.innerHTML = `<div class="highlight-current" id="highlight-current"></div>
      <ol class="highlight-list">${moments.map((m, i) => `<li><button type="button" data-moment="${i}">
        <time>${esc(fmtClock(m.start))}</time><span><small>${esc(kind(m))}</small>
        <strong lang="${esc(s.source_language)}">${esc(m.title)}</strong></span></button></li>`).join("")}</ol>`;
    const buttons = [...body.querySelectorAll("[data-moment]")];
    function select(index, play) {
      const m = moments[index], current = $("highlight-current");
      current.querySelector("video")?.pause();
      buttons.forEach((b, i) => b.setAttribute("aria-pressed", String(i === index)));
      const sources = m.sources.map(src => {
        const local = API()?.referenceUrl?.(s.id, src);
        const href = local || safeUrl(src.url);
        let link = !!local;
        if (!local) {
          try {
            const url = new URL(href);
            link = ["http:", "https:"].includes(url.protocol) && url.hostname !== "docs.arco.local";
          } catch { /* A source without a usable public URL still has its label and passage. */ }
        }
        return `<li>${link ? `<a href="${esc(href)}" target="_blank" rel="noopener noreferrer">${esc(src.label || href)}</a>`
          : esc(src.label || src.url)}${src.quote ? `<blockquote>${esc(src.quote)}</blockquote>` : ""}</li>`;
      }).join("");
      current.innerHTML = `<video playsinline controls preload="metadata" src="${esc(s.video)}#t=${m.start},${m.end}"></video>
        <div class="highlight-meta"><span>${esc(kind(m))}</span> · ${esc(who(m))} · ${esc(fmtClock(m.start))}–${esc(fmtClock(m.end))}</div>
        <h3 lang="${esc(s.source_language)}">${esc(m.title)}</h3><blockquote lang="${esc(s.source_language)}">${esc(m.quote)}</blockquote>
        ${m.explanation ? `<p>${esc(m.explanation)}</p>` : m.kind === "unverified" ? `<p>${ui("desk.highlight_unchecked")}</p>` : ""}
        ${sources ? `<details><summary>${ui("desk.highlight_sources")} (${m.sources.length})</summary><ul>${sources}</ul></details>` : ""}
        <a data-open="${esc(s.id)}" data-sheet-open data-t="${m.start}" href="${esc(sittingHref(s.id,m.start))}">${ui("desk.highlight_full")}</a>`;
      const video = current.querySelector("video");
      video.onplay = () => { if (video.currentTime < m.start || video.currentTime >= m.end) video.currentTime = m.start; };
      video.onseeked = () => {
        if (video.currentTime < m.start) video.currentTime = m.start;
        if (video.currentTime > m.end) { video.pause(); video.currentTime = m.end; }
      };
      video.ontimeupdate = () => { if (!video.paused && video.currentTime >= m.end) video.pause(); };
      if (play) video.play().catch(() => {}); // native controls also work when autoplay is disabled
    }
    buttons.forEach((b, i) => { b.onclick = () => select(i, true); });
    select(0, false);
  }

  async function openBriefing(id) {
    const s = sessionById(id);
    const api = API();
    if (!s || !api) return;
    const lang = briefLang(s);
    const sheet = openSheet(sheetFrame({
      title: ui("archive.briefing_title"),
      sub: `<span lang="${esc(s.source_language || "en")}">${esc(s.title)}</span>`,
      body: `<p class="status-line">${ui("archive.briefing_loading")}</p>`,
      foot: `<p class="status-line" id="sheet-status" aria-live="polite"></p>
        <a class="desk-btn" id="sheet-docx" href="${esc(api.exportBriefingUrl(id, "docx"))}" download hidden>${ui("brief.docx_btn")}</a>
        <a class="desk-btn" id="sheet-memo" href="${esc(api.exportBriefingUrl(id, "html"))}" target="_blank" rel="noopener" hidden>${ui("brief.memo_btn")}</a>
        <button type="button" class="desk-btn" id="sheet-copy" hidden>${ui("brief.copy_btn")}</button>
        <button type="button" class="desk-btn" id="sheet-again" hidden>${ui("archive.briefing_regenerate")}</button>
        <a class="desk-btn primary" href="${esc(sittingHref(id))}" data-open="${esc(id)}" data-sheet-open>${ui("archive.briefing_open")}</a>`,
    }));
    if (!sheet) return;
    const body = $("sheet-body");
    let current = null;
    const show = (b) => {
      current = b;
      body.innerHTML = briefingHtml(b, s);
      $("sheet-docx").hidden = false;
      $("sheet-memo").hidden = false;
      $("sheet-copy").hidden = false;
      $("sheet-again").hidden = readOnly();
    };
    const load = async (opts) => {
      if (readOnly()) {
        const saved = await api.fetchState(id, lang).catch(() => null);
        if ($("sheet-body") !== body) return;
        if (saved?.data?.briefing) show(saved.data.briefing);
        else body.textContent = T(saved?.ok ? "archive.briefing_none" : "archive.briefing_failed");
        return;
      }
      const res = await api.generateBriefing(id, lang, opts).catch(() => null);
      if (!$("sheet-body") || $("sheet-body") !== body) return;          // closed meanwhile
      if (res?.ok && res.data) { show(res.data); setStatus("sheet-status", ""); return; }
      if (res?.ok || res?.status === 204) {
        body.innerHTML = `<div class="archive-empty"><b>${ui("archive.briefing_none")}</b><button type="button" class="desk-btn primary" id="sheet-generate">${ui("archive.briefing_generate")}</button></div>`;
        $("sheet-generate").onclick = () => { body.innerHTML = `<p class="status-line">${ui("archive.briefing_loading")}</p>`; load({}); };
        return;
      }
      if (current) show(current);
      else body.innerHTML = "";
      setStatus("sheet-status", T(res?.status === 400 ? "brief.not_enough" : "archive.briefing_failed"), "error");
    };
    $("sheet-again").onclick = () => {
      $("sheet-again").hidden = true;
      body.innerHTML = `<p class="status-line">${ui("archive.briefing_loading")}</p>`;
      load({ force: true });
    };
    $("sheet-copy").onclick = async () => {
      if (!current) return;
      const saved = current;
      if (saved.version_id) {
        const status = await api.briefingStatus(id).catch(() => null);
        if (current !== saved || $("sheet-body") !== body) return;
        if (status?.data?.version_id !== saved.version_id || status.data.stale) {
          await load({ existingOnly: true });
          setStatus("sheet-status", T("desk.brief_stale"), "error");
          return;
        }
      }
      try { await navigator.clipboard.writeText(briefingPlain(current, s)); setStatus("sheet-status", T("brief.copied"), "ok"); }
      catch { setStatus("sheet-status", T("brief.copy_blocked"), "error"); }
    };
    load({ existingOnly: true });
  }

  function identityPanel(s) {
    const recording = s.review_recorded_speakers;
    if ((!recording && s.country !== "uk") || !s.video || s.mic || s.tab_audio) return "";
    return `<details id="identity-panel"><summary>${ui(recording ? "desk.voice_review" : "desk.id_review")}</summary>
      <label class="field"><span>${ui("desk.id_turn")}</span><select id="identity-turn"></select></label>
      <div id="identity-preview" class="identity-media"></div>
      ${recording ? `<div id="identity-recording">
        <div id="identity-hints"></div>
        <button type="button" class="desk-btn" id="identity-caption">${ui("desk.voice_read")}</button>
        <label class="field"><span>${ui("desk.voice_name")}</span><input id="identity-manual" maxlength="100"></label>
        <button type="button" class="desk-btn" id="identity-save">${ui("desk.id_confirm")}</button>
        <button type="button" class="desk-btn" id="identity-keep">${ui("desk.voice_keep")}</button>
      </div>` : ""}
      ${s.country === "uk" ? `<details id="identity-parliament"><summary>${ui("desk.id_lookup")}</summary>
        <p class="seg-hint">${ui("desk.id_hint")}</p>
        <label class="field"><span>${ui("desk.id_date")}</span><input type="date" id="identity-date" value="${esc(s.as_of || (s.source_kind === "parliamentlive" || s.source_kind === "builtin" ? s.date : "") || "")}"></label>
        <label class="field"><span>${ui("desk.id_house")}</span><select id="identity-house">
        <option value="">—</option><option value="Commons">House of Commons</option><option value="Lords">House of Lords</option></select></label>
        <label class="field"><span>${ui("desk.id_member")}</span><input id="identity-name" maxlength="100"></label>
        <button type="button" class="desk-btn" id="identity-lookup">${ui("desk.id_lookup")}</button></details>` : ""}
      <div id="identity-result" aria-live="polite"></div></details>`;
  }

  function wireIdentity(s, api) {
    const panel = $("identity-panel");
    if (!panel) return;
    const turn = $("identity-turn"), day = $("identity-date"), house = $("identity-house");
    const result = $("identity-result"), search = $("identity-lookup"), manual = $("identity-manual");
    const preview = $("identity-preview");
    let turns = [], generation = 0;
    const selected = () => turns.find(t => t.id === turn.value);
    const active = request => panel.isConnected && request === generation;
    const ask = (t, data) => api.reviewIdentity(s.id, t.id, data).catch(() => null);
    const legacyVoice = t => s.review_recorded_speakers && ["voice_reference", "voice_paired"].includes(t?.name_source);
    const label = t => {
      if (legacyVoice(t)) return T("speaker.unidentified_speaker");
      const n = /^Speaker (\d+)$/.exec(t.speaker || "");
      return n ? T("desk.voice_number", {n: n[1]}) : t.speaker || T("speaker.unidentified_speaker");
    };
    function invalidate() {
      generation++;
      if (manual) $("identity-caption").disabled = !selected() || selected().t_end <= selected().t_start;
      result.textContent = "";
      if (search) search.disabled = !selected() || !!selected().identity_review_id || !day.value || !house.value;
    }
    function renderHints(t) {
      if (!manual) return;
      const hints = [...(t?.identity_suggestions || [])];
      if (legacyVoice(t) && t.speaker) hints.push({name:t.speaker, source:"voice_reference"});
      $("identity-hints").innerHTML = hints.map((h, i) => {
        const evidence = h.source === "chyron" ? [fmtClock(h.at), h.role, h.org].filter(Boolean).join(" · ") : h.quote || "";
        return `<p><button type="button" class="desk-btn" data-hint="${i}">${esc(T("desk.voice_possible", {name:h.name}))}</button>
          <small>${ui("desk.voice_" + h.source)} ${esc(evidence)}</small></p>`;
      }).join("");
      for (const button of $("identity-hints").querySelectorAll("[data-hint]")) {
        button.onclick = () => {
          const h = hints[Number(button.dataset.hint)];
          manual.value = h.name;
          $("identity-save").disabled = false;
          if (Number.isFinite(h.at) && $("identity-video")) $("identity-video").currentTime = h.at;
        };
      }
    }
    function render() {
      invalidate();
      const t = selected();
      const reviewed = !!t?.identity_review_id;
      if (manual) {
        $("identity-recording").hidden = !t || reviewed;
        manual.value = "";
        $("identity-save").disabled = true;
        $("identity-keep").disabled = !t;
        $("identity-caption").disabled = !t || t.t_end <= t.t_start;
        renderHints(t);
      }
      if ($("identity-parliament")) $("identity-parliament").hidden = !t || reviewed;
      preview.innerHTML = t ? `<div><video id="identity-video" controls preload="metadata"
        src="${esc(s.video)}#t=${Number(t.t_start)},${Number(t.t_end)}"></video>
        <p>${esc(label(t))} · ${esc(fmtClock(t.t_start))}–${esc(fmtClock(t.t_end))}</p><blockquote>${esc(t.text)}</blockquote></div>` : "";
      if (!reviewed) return;
      result.innerHTML = `<p>${esc(t.identity_evidence?.name === null ? T("desk.voice_kept") : t.speaker)}</p>
        <button type="button" class="desk-btn" id="identity-undo">${ui("desk.id_undo")}</button>`;
      $("identity-undo").onclick = async () => {
        const req = ++generation;
        const res = await ask(t, {action:"undo", token:t.identity_review_id});
        if (!active(req)) return;
        if (!res?.ok) { result.textContent = T("desk.id_error"); return; }
        delete t.identity_review_id; delete t.identity_evidence;
        Object.assign(t, res.data.turn || t.identity_previous || {});
        render();
      };
    }
    turn.onchange = render;
    if (day) {
      day.onchange = house.onchange = invalidate;
      $("identity-name").oninput = invalidate;
    }
    async function load() {
      const req = ++generation, last = turn.value;
      const response = await api.fetchState(s.id, "").catch(() => null);
      if (!active(req)) return;
      if (!response?.ok) { result.textContent = T("desk.id_error"); return; }
      const named = new Set((response.data.speakers || []).filter(p => p.name && !["self_intro", "chyron"].includes(p.source)).map(p => p.id));
      turns = (response.data.turns || []).filter(t => t.identity_review_id ||
        (s.review_recorded_speakers && ["voice_reference", "voice_paired"].includes(t.name_source)) ||
        ((!t.speaker_key || t.speaker_key === "unknown" || t.speaker_key.startsWith("cluster:")) && !t.member_id && !named.has(t.speaker_key)));
      turn.innerHTML = turns.map(t => `<option value="${esc(t.id)}">${esc(fmtClock(t.t_start))} · ${esc(t.text.slice(0,90))}</option>`).join("");
      turn.value = turns.some(t => t.id === last) ? last : turns[0]?.id || "";
      render();
      if (!turns.length) result.textContent = T("desk.id_no_turns");
    }
    panel.ontoggle = () => panel.open ? load() : undefined;
    if (manual) {
      manual.oninput = () => { invalidate(); $("identity-save").disabled = !manual.value.trim(); };
      const decide = async name => {
        const t = selected();
        if (!t) return;
        const req = ++generation;
        const expected = Object.fromEntries(["speaker_key", "text", "t_start", "t_end", "revision"].map(k => [k, t[k] ?? null]));
        const res = await ask(t, {action:"recording", name, expected});
        if (!active(req)) return;
        if (!res?.ok) { await load(); result.textContent = T("desk.id_error"); return; }
        Object.assign(t, res.data.turn);
        render();
      };
      $("identity-save").onclick = () => manual.value.trim() && decide(manual.value.trim());
      $("identity-keep").onclick = () => decide(null);
      $("identity-caption").onclick = async ev => {
        const t = selected(); if (!t) return;
        const req = ++generation, button = ev.currentTarget;
        button.disabled = true;
        const pos = $("identity-video")?.currentTime;
        const at = pos >= t.t_start && pos < t.t_end ? pos : t.t_start;
        const res = await ask(t, {action:"read_caption", at});
        if (!active(req)) return;
        button.disabled = false;
        if (!res?.ok) { result.textContent = T("desk.id_error"); return; }
        if (res.data.turn) Object.assign(t, res.data.turn);
        renderHints(t);
        result.textContent = res.data.suggestion ? "" : T("desk.voice_no_caption");
      };
    }
    if (search) search.onclick = async () => {
      const t = selected(); if (!t) return;
      const req = ++generation;
      search.disabled = true; result.textContent = T("desk.id_searching");
      const res = await ask(t, {action:"lookup", date:day.value, house:house.value, name:$("identity-name").value.trim()});
      if (!active(req)) return;
      search.disabled = false;
      const c = res?.data?.candidate;
      if (!c) { result.textContent = T(res?.ok ? "desk.id_none" : "desk.id_error"); return; }
      result.innerHTML = `<p><b>${esc(c.name)}</b> · <a target="_blank" rel="noopener" href="${esc(c.source)}">${c.quotes.length ? "Hansard" : "UK Parliament"}</a></p>
        <div class="identity-media"><a target="_blank" rel="noopener" href="${esc(c.profile)}"><img src="${esc(c.portrait)}" alt="${esc(c.name)}"><span>UK Parliament · ${ui("desk.id_credit")}</span></a></div>
        ${c.quotes.length ? `<p lang="en">${c.quotes.map(q => esc(q)).join(" · ")}</p>` : ""}
        <button class="desk-btn" type="button" id="identity-confirm">${ui("desk.id_confirm")}</button>`;
      $("identity-confirm").onclick = async ev => {
        ev.currentTarget.disabled = true;
        const confirmed = await ask(t, {action:"confirm", token:res.data.token});
        if (!active(req)) return;
        if (!confirmed?.ok) { result.textContent = T("desk.id_error"); return; }
        Object.assign(t, confirmed.data.turn || {speaker:confirmed.data.confirmed, identity_review_id:res.data.token});
        render();
      };
    };
    render();
  }

  function dateOptions(prefix, saved) {
    const day = $(`${prefix}-date`)?.value || null;
    const mode = $(`${prefix}-mode`)?.value;
    if (saved && day === (saved.as_of || null)) {
      if (mode === "keep" || (mode !== "current" && saved.evidence_mode !== "current")) return {};
    }
    if (!saved && !day && mode !== "current") return {};
    return { as_of: day, evidence_mode: mode === "current" ? "current" : day ? "historical" : "unknown" };
  }
  function editDates(s) {
    if (!["upload", "url"].includes(sourceKind(s))) return "";
    const cutoff = s.evidence_cutoff ? esc(T("desk.saved_cutoff", { date: fmtDay(s.evidence_cutoff) })) : "";
    return `<div class="intake-row">
      <label class="field"><span>${ui("desk.event_date")}</span><input id="edit-date" type="date" value="${esc(s.as_of || "")}"></label>
      <label class="field"><span>${ui("desk.evidence")}</span><select id="edit-mode">
        ${s.evidence_mode === "current" ? `<option value="keep" selected>${cutoff}</option>` : ""}
        <option value="auto">${ui("desk.at_event")}</option><option value="current">${ui("desk.today")}</option>
      </select></label>
    </div><small class="seg-hint">${cutoff} · ${ui("desk.date_hint")} ${ui("desk.cutoff_hint")}</small>`;
  }

  function openEdit(id) {
    const s = sessionById(id);
    const api = API();
    if (!s || !api) return;
    let layout = s.layout === "split" ? "split" : "single";
    const terms = Array.isArray(s.context_bias) ? s.context_bias.join("\n") : "";
    const seg = () => ["single", "split"].map((v) => `<button type="button" role="radio" data-value="${v}" aria-checked="${v === layout}">${ui(`desk.layout_${v}`)}</button>`).join("");
    openSheet(sheetFrame({
      modal: true,
      title: ui("archive.edit_title"),
      sub: `<span lang="${esc(s.source_language || "en")}">${esc(s.title)}</span>`,
      body: `<label class="field"><span>${ui("archive.edit_name")}</span><input id="edit-title" maxlength="80" value="${esc(s.title)}" autofocus></label>
        ${editDates(s)}
        <div class="field"><span id="edit-layout-label">${ui("archive.edit_layout")}</span><div class="seg" id="edit-layout" role="radiogroup" aria-labelledby="edit-layout-label">${seg()}</div></div>
        <label class="field"><span>${ui("desk.brief_hint")}</span><textarea id="edit-briefing" rows="3">${esc(s.briefing || "")}</textarea></label>
        <label class="field"><span>${ui("setup.question")}</span><input id="edit-question" value="${esc(s.question || "")}"></label>
        <label class="field"><span>${ui("desk.brief_speakers")}</span><textarea id="edit-terms" rows="3" placeholder="${ui("desk.brief_speakers_placeholder")}">${esc(terms)}</textarea></label>
        <div class="field">
          <span>${ui("desk.ref_docs_title")}</span>
          <small class="seg-hint">${ui("desk.ref_docs_hint")}</small>
          ${billFieldsHtml("edit-ref-docs")}
          <div class="ref-docs-bar">
            <label class="desk-btn" for="edit-ref-docs-file">${ui("desk.ref_docs_add")}</label>
            <input type="file" id="edit-ref-docs-file" multiple accept=".pdf,.txt,.md,.markdown,.html,.htm" hidden>
          </div>
          <ul class="ref-docs-list" id="edit-ref-docs-list"></ul>
        </div>
        ${identityPanel(s)}
        <div class="danger-zone"><p><b>${ui("archive.danger_zone")}</b></p>
          <button type="button" class="desk-btn danger" data-action="reset" data-id="${esc(id)}">${ui("archive.action_reset")}</button>
          ${s.imported ? `<button type="button" class="desk-btn danger" data-action="delete" data-id="${esc(id)}">${ui("archive.action_delete")}</button>` : ""}</div>`,
      foot: `<p class="status-line" id="sheet-status" aria-live="polite"></p>
        <button type="button" class="desk-btn" data-sheet-close>${ui("archive.cancel")}</button>
        <button type="button" class="desk-btn primary" id="edit-save">${ui("archive.edit_save")}</button>`,
    }));
    wireIdentity(s, api);
    const segBox = $("edit-layout");
    segBox.onclick = (ev) => {
      const b = ev.target.closest("[data-value]");
      if (!b) return;
      layout = b.dataset.value;
      segBox.innerHTML = seg();
    };
    const renderEditDocs = (docs) => {
      const list = $("edit-ref-docs-list");
      if (!list) return;
      if (!docs?.length) {
        list.innerHTML = `<li class="seg-hint">${ui("desk.ref_docs_empty")}</li>`;
        return;
      }
      list.innerHTML = docs.map((d) => {
        const bill = d.kind === "bill" && d.bill ? d.bill : null;
        const size = bill ? ui("desk.ref_docs_bill_clauses", { n: fmtNum(bill.clauses || 0) }) : `${fmtNum(d.chars || 0)} chars`;
        const href = api.referenceUrl?.(id, { doc_id: d.id });
        const title = esc(d.label || d.filename || d.id);
        const version = href ? ui("desk.ref_version", { id: d.id.slice(4, 14) }) : "";
        const text = [d.superseded ? ui("desk.ref_previous") : "", version, esc(d.date || ""), size].filter(Boolean).join(" · ");
        return `<li${bill ? ' data-bill="1"' : ""}><span class="ref-doc-meta">${bill ? billBadge() : ""}
          <b>${href ? `<a href="${esc(href)}" target="_blank" rel="noopener noreferrer">${title}</a>` : title}</b>
          <span>${text}</span></span><button type="button" data-del-doc="${esc(d.id)}" aria-label="${ui("desk.ref_docs_remove")}">×</button></li>`;
      }).join("");
    };
    const docsList = $("edit-ref-docs-list");
    const loadEditDocs = async () => {
      const res = await api.listReferenceDocs?.(id)?.catch?.(() => null);
      if ($("edit-ref-docs-list") !== docsList) return;
      if (!res?.ok || !Array.isArray(res.data?.docs)) {
        docsList.innerHTML = `<li role="alert">${ui("desk.ref_docs_load_failed")}</li>`;
        return;
      }
      renderEditDocs([...res.data.docs, ...(res.data.history || [])]);
    };
    loadEditDocs();
    loadBillChoices("edit-ref-docs", id);
    $("edit-ref-docs-bill")?.addEventListener("change", () => syncBillToggle("edit-ref-docs"));
    $("edit-ref-docs-bill-pub")?.addEventListener("change", () => fillFromChoice("edit-ref-docs"));
    $("edit-ref-docs-file")?.addEventListener("change", async (ev) => {
      let files = [...(ev.target.files || [])];
      try { ev.target.value = ""; } catch { /* ignore */ }
      if (!files.length) return;
      const bill = readBillMeta("edit-ref-docs");
      if (bill?.problem) {
        setStatus("sheet-status", bill.problem, "error");
        return;
      }
      if (bill) files = files.slice(0, 1);   // one print per Bill upload
      setStatus("sheet-status", T("desk.ref_docs_uploading"));
      let failed = false;
      for (const file of files) {
        const res = await api.uploadReferenceDoc?.(id, file, bill ? bill.meta : null)?.catch?.(() => null);
        if (!res?.ok) {
          failed = true;
          setStatus("sheet-status", uploadError(file, res), "error");
        }
      }
      if (bill && !failed) resetBillForm("edit-ref-docs");
      if ($("edit-ref-docs-list")) {
        if (!failed) setStatus("sheet-status", "");
        await loadEditDocs();
        if (bill) await loadBillChoices("edit-ref-docs", id);
      }
    });
    docsList?.addEventListener("click", async (ev) => {
      const btn = ev.target.closest("[data-del-doc]");
      if (!btn) return;
      btn.disabled = true;
      const res = await api.deleteReferenceDoc?.(id, btn.dataset.delDoc)?.catch?.(() => null);
      if ($("edit-ref-docs-list") !== docsList) return;
      if (!res?.ok) {
        btn.disabled = false;
        setStatus("sheet-status", T("desk.ref_docs_remove_failed"), "error");
        return;
      }
      setStatus("sheet-status", "");
      await loadEditDocs();
    });
    if ($("edit-date")) $("edit-date").onchange = () => {
      if ($("edit-mode").value === "keep") $("edit-mode").value = "auto";
    };
    $("edit-save").onclick = async () => {
      if ($("edit-date")?.reportValidity?.() === false) return;
      const btn = $("edit-save");
      btn.disabled = true;
      setStatus("sheet-status", T("archive.edit_saving"));
      const patch = {
        title: $("edit-title").value.trim() || s.title,
        ...($("edit-date") ? dateOptions("edit", s) : {}),
        layout,
        briefing: $("edit-briefing").value.trim(),
        question: $("edit-question").value.trim(),
        context_bias: $("edit-terms").value.split(/\n|,/).map((x) => x.trim()).filter(Boolean),
      };
      const res = await api.patchSession(id, patch).catch(() => null);
      if (!$("edit-save")) return;
      btn.disabled = false;
      if (!res?.ok) { setStatus("sheet-status", errorText(res, "archive.edit_failed"), "error"); return; }
      setStatus("sheet-status", T("archive.edit_saved"), "ok");
      refresh();
      setTimeout(() => { if ($("edit-save")) closeSheet(); }, 600);
    };
  }

  // ------------------------------------------------------------------ jobs
  function stepsFor(job) {
    const batch = /analy|batch/i.test(job.kind || "") || BATCH_STAGES.has(job.stage) || BATCH_STAGES.has(job.lastStage);
    return batch ? JOB_STEPS : IMPORT_STEPS;
  }
  function stepIndex(steps, stage) {
    const i = steps.findIndex((step) => step.stages.includes(stage));
    return i < 0 ? 0 : i;
  }
  function jobVisible(job) {
    if (state.dismissed.has(job.id)) return false;
    if (ACTIVE_JOB.has(job.state)) return true;
    const age = Date.now() - (Date.parse(job.updated_at || "") || job.seenAt || 0);
    return age < (job.state === "failed" ? 60 : 15) * 60 * 1000;
  }
  function jobCard(job) {
    const steps = stepsFor(job);
    const active = ACTIVE_JOB.has(job.state);
    const stage = ["failed", "cancelled"].includes(job.stage) ? job.lastStage : job.stage;
    const cur = job.state === "ready" ? steps.length - 1 : stepIndex(steps, stage);
    const pct = Math.round(Math.min(1, Math.max(0, Number(job.progress) || 0)) * 100);
    const partial = job.state === "partial";
    const cardState = partial ? "partial" : job.state === "failed" ? "failed" : job.state === "ready" ? "done" : job.state === "cancelled" ? "failed" : "busy";
    const pills = steps.map((step, i) => {
      let st = "";
      if (job.state === "ready" || i < cur) st = "done";
      else if (i === cur) st = job.state === "failed" || job.state === "cancelled" ? "failed" : "busy";
      const label = job.state === "cancelled" && i === cur ? T("jobs.stage_cancelled") : job.state === "failed" && i === cur ? T("jobs.stage_failed") : T(step.key);
      return `<li data-state="${st}">${esc(label)}</li>`;
    }).join("");
    const head = partial ? T("desk.partial") : active ? (job.state === "queued" ? T("jobs.stage_queued") : T("jobs.progress", { pct })) : job.state === "ready" ? T("jobs.stage_done") : "";
    const started = job.created_at ? (() => { try { return T("jobs.started", { time: globalThis.I18N.fmtTime(job.created_at, Intl.DateTimeFormat().resolvedOptions().timeZone).slice(0, 5) }); } catch { return ""; } })() : "";
    const buttons = [];
    if (job.session && (active || partial || job.state === "ready")) buttons.push(`<a class="desk-btn${job.state === "ready" ? " primary" : ""}" href="${esc(sittingHref(job.session))}" data-open="${esc(job.session)}">${ui("jobs.open")}</a>`);
    if (job.state === "ready" && steps === JOB_STEPS) buttons.push(highlightsButton(sessionById(job.session), true));
    if (active && !readOnly()) buttons.push(`<button type="button" class="desk-btn" data-job-cancel="${esc(job.id)}">${ui("jobs.cancel")}</button>`);
    else if (!active) buttons.push(`<button type="button" class="desk-btn ghost" data-job-dismiss="${esc(job.id)}">${ui("jobs.dismiss")}</button>`);
    return `<article class="job-card" role="listitem" data-state="${cardState}">
      <div class="job-head"><b>${esc(job.title || job.session || job.id)}</b><span>${esc(head)}</span></div>
      ${partial ? "" : `<ol class="job-stages">${pills}</ol>`}
      ${active ? (job.state === "queued" ? "<progress></progress>" : `<progress max="100" value="${pct}"></progress>`) : ""}
      ${job.state === "failed" ? `<p class="job-error">${ui("jobs.failed_reason", { error: job.message || job.error_code || "" })}</p>` : ""}
      <div class="job-foot"><span>${esc(job.state === "failed" ? "" : job.message || started)}</span>${buttons.join("")}</div>
    </article>`;
  }
  function renderJobs() {
    const strip = $("jobs-strip"), section = $("jobs-section");
    const jobs = [...state.jobs.values()].filter(jobVisible)
      .sort((a, b) => (ACTIVE_JOB.has(b.state) - ACTIVE_JOB.has(a.state)) || String(b.updated_at || "").localeCompare(String(a.updated_at || "")))
      .slice(0, 8);
    const running = [...state.jobs.values()].filter((j) => ACTIVE_JOB.has(j.state)).length;
    if (section) section.hidden = !jobs.length;
    if (strip) strip.innerHTML = jobs.map(jobCard).join("");
    if ($("jobs-count")) $("jobs-count").textContent = running ? T("jobs.count", { n: running }) : "";
    const badge = $("desk-job-badge");
    if (badge) {
      const failed = jobs.some((j) => j.state === "failed");
      badge.hidden = !running && !failed;
      badge.textContent = running ? String(running) : "";
      badge.dataset.state = running ? "busy" : failed ? "failed" : "";
    }
  }
  function upsertJob(job) {
    if (!job || !job.id) return;
    const prev = state.jobs.get(job.id);
    const next = { ...prev, ...job, seenAt: prev?.seenAt || Date.now() };
    if (!["failed", "cancelled", "ready", "partial", "done"].includes(job.stage)) next.lastStage = job.stage;
    state.jobs.set(job.id, next);
    if (prev && ACTIVE_JOB.has(prev.state) && !ACTIVE_JOB.has(next.state)) scheduleRefresh(300);
    renderJobs();
    if (state.open && prev?.state !== next.state) renderArchive();
  }
  async function refreshJobs() {
    const api = API();
    if (!api) return;
    const res = await api.listJobs().catch(() => null);
    if (!res?.ok) return;
    const list = Array.isArray(res.data) ? res.data : Array.isArray(res.data?.jobs) ? res.data.jobs : [];
    list.forEach(upsertJob);
    renderJobs();
  }
  function subscribeJobs() {
    const api = API();
    if (!api || state.jobsSub) return;
    state.jobsSub = api.subscribeJobs((event) => {
      if ($("jobs-note")) $("jobs-note").hidden = true;
      const job = event?.job || event;
      if (event?.type === "jobs" && Array.isArray(event.jobs)) event.jobs.forEach(upsertJob);
      else upsertJob(job);
    }, () => {
      const note = $("jobs-note");
      if (note && [...state.jobs.values()].some((j) => ACTIVE_JOB.has(j.state))) { setI18n(note, "jobs.stream_lost"); note.hidden = false; }
    });
  }
  async function cancelJob(id) {
    const job = state.jobs.get(id);
    if (!job || !confirm(T("jobs.cancel_confirm", { title: job.title || id }))) return;
    const res = await API()?.cancelJob(id).catch(() => null);
    const j = res?.data?.job || res?.data;
    if (res?.ok && j?.id) upsertJob(j);
    else refreshJobs();
  }

  // ------------------------------------------------------------------ sessions in, from app.js or the API
  function setSessions(sessions, activeId) {
    state.sessions = Array.isArray(sessions) ? sessions.slice() : [];
    if (activeId !== undefined) state.activeId = activeId;
    state.loaded = true;
    renderLangFilter();
    syncFilterControls();
    renderArchive();
    renderJobs();
  }
  async function refresh() {
    clearTimeout(state.refreshTimer);
    try {
      if (APP()?.refreshSessions) await APP().refreshSessions();
      else if (API()) setSessions((await API().listSessions()).sessions);
    } catch { if (!state.loaded) { state.loaded = true; const box = $("archive-content"); if (box) box.innerHTML = `<p class="status-line" data-tone="error">${ui("archive.load_failed")}</p>`; } }
  }
  function scheduleRefresh(ms = 600) {
    clearTimeout(state.refreshTimer);
    state.refreshTimer = setTimeout(refresh, ms);
  }

  // ------------------------------------------------------------------ live dock
  function renderDock() {
    const dock = $("live-dock");
    if (!dock) return;
    const info = state.live;
    const show = state.open && !!info?.live;
    dock.hidden = !show;
    if (!show) return;
    $("live-dock-title").textContent = info.title || info.id;
    $("live-dock-title").lang = info.lang || "";
    dock.setAttribute("aria-label", T("desk.live_dock_aria", { title: info.title || info.id }));
    const time = $("live-dock-time");
    time.textContent = Number.isFinite(info.elapsed) ? T("desk.live_elapsed", { time: fmtClock(info.elapsed) }) : "";
  }
  function setLiveSession(info) {
    const was = state.live?.live ? state.live.id : null;
    state.live = info || null;
    renderDock();
    const now = state.live?.live ? state.live.id : null;
    if (was !== now && state.open) renderArchive();
  }
  function pollLive() {
    clearInterval(state.liveTimer);
    state.liveTimer = setInterval(() => {
      if (!state.open) { clearInterval(state.liveTimer); return; }
      if (APP()?.getLiveInfo) setLiveSession(APP().getLiveInfo());
    }, 1000);
  }

  // ------------------------------------------------------------------ show / hide (app.js routes; these only paint)
  function show() {
    if (!mount()) return;
    state.open = true;
    $("desk").hidden = false;
    document.body.classList.add("desk-open");
    $("desk-btn")?.setAttribute("aria-pressed", "true");
    if (APP()?.getLiveInfo) setLiveSession(APP().getLiveInfo());
    renderDock();
    renderArchive();
    pollLive();
    refreshJobs();
  }
  function hide() {
    if (!hasDom || !$("desk")) return;
    state.open = false;
    closeMenu();
    closeSheet();
    $("desk").hidden = true;
    document.body.classList.remove("desk-open");
    $("desk-btn")?.setAttribute("aria-pressed", "false");
    clearInterval(state.liveTimer);
    renderDock();
  }
  function goDesk() {
    if (APP()?.showDesk) APP().showDesk();
    else show();
  }

  // ------------------------------------------------------------------ intake: tabs and shared settings
  function setMode(mode, { focus = false } = {}) {
    if (!MODES.includes(mode)) return;
    state.mode = mode;
    document.querySelectorAll("[data-intake-tab]").forEach((tab) => {
      const on = tab.dataset.intakeTab === mode;
      tab.setAttribute("aria-selected", String(on));
      tab.tabIndex = on ? 0 : -1;
    });
    document.querySelectorAll("[data-intake-panel]").forEach((panel) => { panel.hidden = panel.dataset.intakePanel !== mode; });
    const shared = $("intake-shared");
    const panel = $(`intake-panel-${mode}`);
    const slot = panel?.querySelector("[data-settings-slot]");
    if (shared) {
      shared.hidden = !slot;
      if (slot && shared.parentElement !== slot) slot.append(shared);
    }
    const refs = $("ref-docs-box");
    const refSlot = mode === "parliament" ? $("parl-references") : shared;
    if (refs && refSlot && refs.parentElement !== refSlot) refSlot.append(refs);
    const processing = $("processing-field");
    if (processing) processing.hidden = !(mode === "upload" || mode === "url");
    syncRecordingDates();
    if (mode === "tab") checkTabSupport();
    if (focus) {
      const target = { upload: "up-file", url: "url-input", parliament: "find-day", tab: "tab-title", mic: "m-question" }[mode];
      (mode === "upload" && state.file ? $("up-btn") : $(target))?.focus?.();
    }
  }
  function setSeg(id, value) {
    document.querySelectorAll(`#${id} [data-value]`).forEach((b) => {
      const on = b.dataset.value === value;
      b.setAttribute("aria-checked", String(on));
      b.tabIndex = on ? 0 : -1;
    });
  }
  function setLayout(value) {
    state.layout = value === "split" ? "split" : "single";
    setSeg("seg-layout", state.layout);
    setI18n($("layout-hint"), `desk.layout_${state.layout}_hint`);
  }
  function setProcessing(value) {
    state.processing = value === "live" ? "live" : "batch";
    setSeg("seg-processing", state.processing);
    setI18n($("processing-hint"), `desk.processing_${state.processing}_hint`);
    setI18n($("up-btn"), state.processing === "batch" ? "desk.submit_upload" : "upload.btn");
    setI18n($("url-import-btn"), state.processing === "batch" ? "desk.submit_url" : "url_import.btn");
  }
  function analysisOptions() {
    const terms = ($("brief-terms")?.value || "").split(/\n|,/).map((x) => x.trim()).filter(Boolean);
    return {
      layout: state.layout,
      briefing: ($("brief-notes")?.value || "").trim(),
      question: ($("brief-question")?.value || "").trim(),
      context_bias: terms,
    };
  }
  function syncLanguage(source) {
    const lang = source.value;
    document.querySelectorAll("[data-intake-lang]").forEach((sel) => { if (sel !== source) sel.value = lang; });
    const country = LANG_COUNTRY[lang];
    if (country) document.querySelectorAll("[data-intake-country]").forEach((sel) => { sel.value = country; });
  }
  function syncCountry(source) {
    document.querySelectorAll("[data-intake-country]").forEach((sel) => { if (sel !== source) sel.value = source.value; });
  }
  function checkTabSupport() {
    const ok = typeof navigator !== "undefined" && !!navigator.mediaDevices?.getDisplayMedia;
    const warn = $("tab-browser-warn");
    if (warn) warn.hidden = ok;
    const btn = $("tab-create");
    if (btn) btn.disabled = !ok;
    return ok;
  }

  // ------------------------------------------------------------------ upload
  const isDossier = (file) => /\.json$/i.test(file?.name || "") || file?.type === "application/json";
  const isMedia = (file) => /^(audio|video)\//.test(file?.type || "") || MEDIA_EXT.test(file?.name || "");
  function cleanTitle(name) {
    const base = String(name || "").replace(/\.[^.]+$/, "").replace(/[_.\-]+/g, " ").replace(/\s+/g, " ").trim();
    return (base.charAt(0).toUpperCase() + base.slice(1)).slice(0, 80);
  }
  function probeDuration(file) {
    return new Promise((resolve) => {
      if (typeof URL === "undefined" || !URL.createObjectURL) { resolve(null); return; }
      let url = null, done = false;
      const el = document.createElement(/^audio\//.test(file.type) ? "audio" : "video");
      const finish = (value) => {
        if (done) return;
        done = true;
        clearTimeout(timer);
        el.removeAttribute("src");
        try { el.load(); } catch { /* nothing to unload */ }
        if (url) URL.revokeObjectURL(url);
        resolve(Number.isFinite(value) && value > 0 ? value : null);
      };
      const timer = setTimeout(() => finish(null), 8000);
      el.preload = "metadata";
      el.muted = true;
      el.onloadedmetadata = () => finish(el.duration);
      el.onerror = () => finish(null);
      try { url = URL.createObjectURL(file); el.src = url; } catch { finish(null); }
    });
  }
  function renderPreview(meta) {
    const box = $("up-preview");
    if (!box) return;
    const file = state.file;
    box.hidden = !file;
    if (!file) { box.innerHTML = ""; return; }
    const ext = (file.name.match(/\.([^.]+)$/)?.[1] || "").slice(0, 4);
    const details = [fmtBytes(file.size), meta?.duration ? fmtClock(meta.duration) : ""].filter(Boolean).join(" · ");
    box.innerHTML = `<span class="file-icon" aria-hidden="true">${esc(ext || "file")}</span>
      <span class="file-meta"><b title="${esc(file.name)}">${esc(file.name)}</b><span>${esc(details)}</span></span>
      <button type="button" id="up-remove" aria-label="${ui("desk.file_remove")}" title="${ui("desk.file_remove")}">×</button>`;
    $("up-remove").onclick = () => { clearFile(); $("up-file")?.focus(); };
  }
  function clearFile() {
    state.file = null;
    const input = $("up-file");
    if (input) { try { input.value = ""; } catch { /* some browsers refuse */ } }
    const title = $("up-title");
    if (title?.dataset.auto && title.value === title.dataset.auto) { title.value = ""; delete title.dataset.auto; }
    renderPreview();
  }
  async function setFile(file) {
    if (!file) { clearFile(); return; }
    if (isDossier(file)) { importDossierFile(file); return; }
    if (!isMedia(file)) { setStatus("up-status", T("desk.drop_unsupported"), "error"); return; }
    state.file = file;
    setStatus("up-status", "");
    const input = $("up-file");
    if (input && input.files?.[0] !== file && typeof DataTransfer === "function") {
      try { const dt = new DataTransfer(); dt.items.add(file); input.files = dt.files; } catch { /* state.file is enough */ }
    }
    const title = $("up-title");
    if (title && (!title.value || title.value === title.dataset.auto)) {
      title.value = cleanTitle(file.name);
      title.dataset.auto = title.value;
    }
    renderPreview();
    const duration = await probeDuration(file);
    if (state.file === file) renderPreview({ duration });
  }
  function showProgress(on, { label = "", pct = null } = {}) {
    const box = $("up-progress");
    if (!box) return;
    box.hidden = !on;
    if (!on) return;
    $("up-progress-label").textContent = label;
    $("up-progress-pct").textContent = pct == null ? "" : `${pct}%`;
    const bar = $("up-progress-bar");
    if (pct == null) bar.removeAttribute("value"); else bar.value = pct;
  }
  async function submitUpload() {
    const api = API();
    const file = state.file || $("up-file")?.files?.[0];
    if (!file) { setStatus("up-status", T("desk.need_file"), "error"); $("up-file")?.focus(); return; }
    if (!api || state.upload || $("recording-date")?.reportValidity?.() === false) return;
    const title = ($("up-title")?.value || "").trim();
    const op = beginIntake(state.processing, title || file.name, "up-status");
    const opts = op.options;
    const form = new FormData();
    form.append("file", file, file.name);
    form.append("title", title);
    form.append("source_language", $("up-lang")?.value || "en");
    form.append("country", $("up-country")?.value || "");
    form.append("layout", opts.layout);
    form.append("briefing", opts.briefing);
    form.append("question", opts.question);
    form.append("context_bias", JSON.stringify(opts.context_bias));
    for (const [key, value] of Object.entries({ ...recordingMode(op), ...op.dates })) form.append(key, value || "");
    const ctl = typeof AbortController === "function" ? new AbortController() : null;
    state.upload = ctl || {};
    const btn = $("up-btn"), cancel = $("up-cancel");
    btn.disabled = true;
    if (cancel) { cancel.hidden = !ctl; cancel.onclick = () => ctl?.abort(); }
    setStatus("up-status", "");
    const label = T("desk.uploading", { name: file.name });
    showProgress(true, { label, pct: 0 });
    let res;
    try {
      res = await api.uploadMedia(form, {
        signal: ctl?.signal,
        onProgress: ({ pct, total }) => showProgress(true, {
          label: total ? `${label} · ${T("desk.upload_progress", { pct: pct ?? 0, total: fmtBytes(total) })}` : label, pct,
        }),
      });
    } catch (err) {
      res = { aborted: err?.name === "AbortError", error: err };
    } finally {
      state.upload = null;
      btn.disabled = false;
      if (cancel) cancel.hidden = true;
      showProgress(false);
    }
    if (res.aborted || !res.ok || !res.data?.session) unassigned(op);
    if (res.aborted) { setStatus("up-status", T("desk.upload_cancelled")); return; }
    if (res.status === 413) { setStatus("up-status", T("upload.too_large"), "error"); return; }
    if (!res.ok || !res.data?.session) {
      setStatus("up-status", T("desk.upload_failed", { error: res.data?.error || res.error?.message || T("upload.failed") }), "error");
      return;
    }
    setStatus("up-status", T("desk.upload_done"), "ok");
    if (state.file === file) {
      clearFile();
      if ($("up-title").value.trim() === title) $("up-title").value = "";
    }
    await afterCreated(op, res.data);
  }

  // ------------------------------------------------------------------ Bill prints in the reference documents panel
  // One panel, one upload: a document marked as a Bill print carries its metadata and the server indexes its clauses.
  const DOC_ACCEPT = ".pdf,.txt,.md,.markdown,.html,.htm";
  const BILL_ACCEPT = ".xml,.pdf,.txt,.html,.htm";
  function billBadge() {
    return `<em class="ref-doc-badge">${ui("desk.ref_docs_bill_badge")}</em>`;
  }
  function billFieldsHtml(prefix) {
    return `<label class="ref-bill-toggle"><input type="checkbox" id="${prefix}-bill"> <span>${ui("desk.ref_docs_is_bill")}</span></label>
          <div class="ref-bill-fields" id="${prefix}-bill-fields" hidden>
            <label class="field"><span>${ui("desk.ref_docs_bill_title")}</span> <input id="${prefix}-bill-title" maxlength="200"></label>
            <label class="field"><span>${ui("desk.ref_docs_bill_id")}</span> <input id="${prefix}-bill-id" maxlength="12" inputmode="numeric"></label>
            <label class="field"><span>${ui("desk.ref_docs_bill_print")}</span> <input id="${prefix}-bill-print" maxlength="120"></label>
            <label class="field"><span>${ui("desk.ref_docs_bill_date")}</span> <input type="date" id="${prefix}-bill-date"></label>
            <label class="field"><span>${ui("desk.ref_docs_bill_url")}</span> <input type="url" id="${prefix}-bill-url" maxlength="500"></label>
            <label class="field" id="${prefix}-bill-pub-row" hidden><span>${ui("desk.ref_docs_bill_pub")}</span> <select id="${prefix}-bill-pub"><option value="">${ui("desk.ref_docs_bill_pub_none")}</option></select></label>
            <small class="seg-hint">${ui("desk.ref_docs_bill_hint")}</small>
          </div>`;
  }
  function syncBillToggle(prefix) {
    const on = !!$(`${prefix}-bill`)?.checked;
    const fields = $(`${prefix}-bill-fields`);
    if (fields) fields.hidden = !on;
    const input = $(`${prefix}-file`);
    if (input) {
      input.setAttribute("accept", on ? BILL_ACCEPT : DOC_ACCEPT);
      if (on) input.removeAttribute("multiple");
      else input.setAttribute("multiple", "");
    }
  }
  // null when the upload is not marked as a Bill; else {meta} or {problem} (the same rules the server enforces).
  function readBillMeta(prefix) {
    if (!$(`${prefix}-bill`)?.checked) return null;
    const value = (key) => String($(`${prefix}-bill-${key}`)?.value || "").trim();
    const meta = { title: value("title"), bill_id: value("id"), print_label: value("print"),
      published_on: value("date"), canonical_url: value("url") };
    const choice = (billChoices.get(prefix) || [])[Number($(`${prefix}-bill-pub`)?.value)];
    if ($(`${prefix}-bill-pub`)?.value !== "" && choice) {
      // An explicit binding to one observed publication of this Bill (the server checks it is one, for this sitting).
      Object.assign(meta, { publication_id: choice.publication_id, house: choice.house || "", bill_id: meta.bill_id || choice.bill_id || "" });
    }
    const ok = (meta.title || meta.bill_id) && /^\d{4}-\d{2}-\d{2}$/.test(meta.published_on)
      && /^https:\/\/[^\s/]+\.[^\s]+$/i.test(meta.canonical_url);
    return ok ? { meta } : { problem: T("desk.ref_docs_bill_missing") };
  }
  function resetBillForm(prefix) {
    const box = $(`${prefix}-bill`);
    if (box) box.checked = false;
    for (const key of ["title", "id", "print", "date", "url", "pub"]) {
      const input = $(`${prefix}-bill-${key}`);
      if (input) input.value = "";
    }
    syncBillToggle(prefix);
  }
  // The publications this sitting still needs a print for (`GET /live/sessions/{id}/bills`), offered in the same panel:
  // choosing one binds the upload to it explicitly (date, house and URL prefilled). With exactly one, it is preselected,
  // so the simple path is deterministic; with none chosen, the server binds by exact URL or print number, or not at all.
  const billChoices = new Map();   // prefix -> [{bill_id, title, publication_id, house, display_date, url, print}]
  async function loadBillChoices(prefix, sessionId) {
    const res = await API()?.sessionBills?.(sessionId)?.catch?.(() => null);
    const bills = res?.ok ? res.data?.bills || {} : {};
    const cutoff = bills.as_of || "";
    const choices = [];
    for (const item of bills.needs_upload || []) {
      for (const pub of item.choices || []) {
        choices.push({ bill_id: item.bill_id ? String(item.bill_id) : "", title: item.title || "", publication_id: String(pub.publication_id || ""),
          house: pub.house || item.house || "", url: pub.url || "", print: pub.title || "",
          // A later listing date can't establish when the operator's copy was published.
          display_date: cutoff && pub.display_date > cutoff ? "" : (pub.display_date || "") });
      }
    }
    const usable = choices.filter((c) => c.publication_id && c.bill_id);
    billChoices.set(prefix, usable);
    const pick = $(`${prefix}-bill-pub`), row = $(`${prefix}-bill-pub-row`);
    if (!pick || !row) return usable;
    pick.innerHTML = `<option value="">${ui("desk.ref_docs_bill_pub_none")}</option>` + usable.map((c, idx) =>
      `<option value="${idx}">${esc([c.title, c.print, c.house, c.display_date].filter(Boolean).join(" · "))}</option>`).join("");
    row.hidden = !usable.length;
    if (usable.length === 1) { pick.value = "0"; fillFromChoice(prefix); }
    return usable;
  }
  function fillFromChoice(prefix) {
    const choice = (billChoices.get(prefix) || [])[Number($(`${prefix}-bill-pub`)?.value)];
    if (!choice || $(`${prefix}-bill-pub`)?.value === "") return;
    const fill = { title: choice.title, id: choice.bill_id, print: choice.print, date: choice.display_date, url: choice.url };
    for (const [key, value] of Object.entries(fill)) {
      const input = $(`${prefix}-bill-${key}`);
      if (input) input.value = value;
    }
  }
  function uploadError(file, res) {
    const reason = res?.data?.error ? ` ${res.data.error}` : "";
    return `${T("desk.ref_docs_failed", { name: file.name })}${reason}`;
  }

  // ------------------------------------------------------------------ staged reference documents (BYO ground truth)
  function renderStagedRefDocs() {
    const list = $("ref-docs-list");
    const count = $("ref-docs-count");
    if (count) {
      count.hidden = !state.refDocs.length;
      count.textContent = state.refDocs.length ? String(state.refDocs.length) : "";
    }
    if (!list) return;
    if (!state.refDocs.length) {
      list.innerHTML = "";
      return;
    }
    list.innerHTML = state.refDocs.map(({ file: f, bill }, idx) => {
      return `<li${bill ? ' data-bill="1"' : ""}><span class="ref-doc-meta">${bill ? billBadge() : ""}<b>${esc(f.name)}</b><span>${fmtBytes(f.size || 0)}</span></span><button type="button" class="ref-doc-kind" data-bill-ref="${idx}">${ui(bill ? "desk.ref_docs_unmark_bill" : "desk.ref_docs_mark_bill")}</button><button type="button" data-remove-ref="${idx}" aria-label="${ui("desk.ref_docs_remove")}">×</button></li>`;
    }).join("");
  }
  // Reclassify a queued document: a Bill print takes the metadata in the Bill fields (kept with the file until it is
  // uploaded); a Bill marked by mistake goes back to being a plain reference document.
  function toggleStagedBill(idx) {
    const entry = state.refDocs[idx];
    if (!entry) return;
    const { file } = entry;
    if (entry.bill) {
      entry.bill = null;
      renderStagedRefDocs();
      return;
    }
    if (!/\.(xml|pdf|txt|html?)$/i.test(file.name || "")) {
      setStatus("ref-docs-status", T("desk.ref_docs_bill_type"), "error");
      return;
    }
    const bill = readBillMeta("ref-docs");
    if (!bill) {
      const box = $("ref-docs-bill");
      if (box) box.checked = true;
      syncBillToggle("ref-docs");
      setStatus("ref-docs-status", T("desk.ref_docs_mark_hint"));
      $("ref-docs-bill-title")?.focus?.();
      return;
    }
    if (bill.problem) {
      setStatus("ref-docs-status", bill.problem, "error");
      return;
    }
    entry.bill = bill.meta;
    setStatus("ref-docs-status", "");
    resetBillForm("ref-docs");
    renderStagedRefDocs();
  }
  function addStagedRefDocs(files, bill = null) {
    for (const file of [...(files || [])]) {
      if (!file) continue;
      if (!state.refDocs.some((item) => item.file === file)) state.refDocs.push({ file, bill });
    }
    renderStagedRefDocs();
  }
  // Ownership moves at submit, before the first await. Later form edits belong to the next sitting.
  const refOperations = new Map();
  let intakeSequence = 0;
  function beginIntake(mode, title, statusId) {
    const docs = state.refDocs;
    state.refDocs = [];
    const op = { id: String(++intakeSequence), title, mode, statusId, options: analysisOptions(),
      dates: dateOptions("recording"), docs, ids: [], session: null, phase: "waiting" };
    if (docs.length) {
      refOperations.set(op.id, op);
      renderStagedRefDocs();
      renderRefOperations();
    }
    return op;
  }
  function recordingMode(op) {
    return op.mode === "batch" && op.docs.length
      ? { mode: "live", pending_references: op.docs.length } : { mode: op.mode };
  }
  function renderRefOperations() {
    const box = $("ref-operations");
    if (!box) return;
    box.hidden = !refOperations.size;
    box.innerHTML = [...refOperations.values()].map((op) => {
      const unassigned = op.phase === "unassigned";
      const blocked = op.phase === "blocked";
      const message = unassigned ? T("desk.ref_unassigned") : blocked ? T("desk.ref_paused")
        : op.phase === "waiting" ? T("desk.ref_reserved") : T("desk.ref_docs_uploading");
      const label = op.session ? `${op.title} · ${op.session}` : op.title;
      const files = op.docs.map(({ file, error }) => `<li>${esc(error || file.name)}</li>`).join("");
      return `<article class="ref-operation" data-ref-operation="${op.id}">
        <b>${esc(label)}</b><p>${esc(message)}</p>${files ? `<ul>${files}</ul>` : ""}
        ${op.error ? `<p data-tone="error">${esc(op.error)}</p>` : ""}
        ${blocked ? `<button type="button" class="desk-btn primary" data-ref-retry>${ui("desk.ref_retry")}</button>
          ${op.docs.length || op.missing ? `<button type="button" class="desk-btn" data-ref-skip>${ui("desk.ref_skip")}</button>` : ""}` : ""}
        ${unassigned ? `<button type="button" class="desk-btn" data-ref-restore>${ui("desk.ref_restore")}</button>
          <button type="button" class="desk-btn ghost" data-ref-dismiss>${ui("jobs.dismiss")}</button>` : ""}
      </article>`;
    }).join("");
  }
  function unassigned(op) {
    if (!op.docs.length) return;
    op.phase = "unassigned";
    renderRefOperations();
  }
  function forgetIntake(op) {
    refOperations.delete(op.id);
    renderRefOperations();
  }
  function showPendingRefs(session) {
    if (![...refOperations.values()].some((op) => op.session === session)) return false;
    $("ref-operations")?.scrollIntoView?.({ block: "nearest" });
    return true;
  }
  function handleRefAction(ev) {
    const button = ev.target.closest("button");
    const op = refOperations.get(button?.closest("[data-ref-operation]")?.dataset.refOperation);
    if (!op) return;
    if (op.phase === "unassigned") {
      if (button.hasAttribute("data-ref-restore")) {
        state.refDocs.push(...op.docs);
        renderStagedRefDocs();
        $("ref-docs-box").open = true;
      }
      forgetIntake(op);
    } else if (op.phase === "blocked") {
      resolveReferences(op, button.hasAttribute("data-ref-skip"));
    }
  }
  async function afterCreated(op, data) {
    if (!data?.session) { unassigned(op); return; }
    op.session = data.session;
    if ((op.statusId === "up-status" || op.statusId === "url-status") && op.id === String(intakeSequence)
        && JSON.stringify(dateOptions("recording")) === JSON.stringify(op.dates)) {
      $("recording-date").value = "";
      $("recording-mode").value = "auto";
    }
    op.started = !!(data.job || data.job_id || data.batch_job_id || data.analysis_job);
    await resolveReferences(op);
  }
  async function resolveReferences(op, skip = false) {
    if (op.phase !== "waiting" && op.phase !== "blocked") return;
    op.phase = "uploading";
    op.error = "";
    renderRefOperations();
    const api = API();
    if (!skip) {
      const failed = [];
      for (const doc of op.docs) {
        let res;
        try { res = await api.uploadReferenceDoc(op.session, doc.file, doc.bill); }
        catch { res = null; }
        const id = res?.data?.doc?.id;
        if (res?.ok && res.data?.ok !== false && id) op.ids.push(id);
        else failed.push({ ...doc, error: uploadError(doc.file, res) });
      }
      op.docs = failed;
      if (failed.length) {
        op.phase = "blocked";
        renderRefOperations();
        return;
      }
    }
    if (op.mode !== "batch") {
      forgetIntake(op);
      openSitting(op.session);
      return;
    }
    if (!op.started && activeJobFor(op.session)?.kind !== "batch_analyse") {
      const options = { ...op.options };
      if (skip) options.continue_without_references = true;
      else if (op.ids.length) options.reference_ids = op.ids;
      const res = await api.startBatchAnalysis(op.session, options).catch(() => null);
      const job = res?.data?.job || res?.data;
      if (res?.ok) {
        if (job?.id) upsertJob(job);
      } else if (!(res?.status === 409 && res.data?.job_id)) {
        if (!refOperations.has(op.id)) {
          if (!res || res.status === 404 || res.status === 405) openSitting(op.session);
          else setStatus(op.statusId, T("desk.start_failed", { error: errorText(res, "upload.failed") }), "error");
          return;
        }
        op.phase = "blocked";
        op.missing = res?.data?.code === "references_pending";
        op.error = T("desk.start_failed", { error: errorText(res, "upload.failed") });
        renderRefOperations();
        return;
      }
    }
    forgetIntake(op);
    await refreshJobs();
    refresh();
    $("jobs-section")?.scrollIntoView?.({ block: "nearest", behavior: "smooth" });
  }

  // ------------------------------------------------------------------ a link (and parliamentlive.tv links)
  const progressHtml = (progress, message) => `<div class="progress"><i style="width:${Math.max(2, Math.min(100, (Number(progress) || 0) * 100))}%"></i></div>${message ? `<p class="hint">${esc(message)}</p>` : ""}`;
  function pollCatalogJob(id, box, btn, op, onFailed) {
    const api = API();
    let failures = 0;
    const tick = async () => {
      const res = await api.catalogJob(id).catch(() => null);
      if (!res?.ok) {
        // A transient polling failure is not a failed import. Keep the files with the same job.
        if (op.docs.length && (!res?.status || res.status >= 500) && ++failures <= 2) {
          setTimeout(tick, 1500 * failures);
          return;
        }
        unassigned(op);
        box.innerHTML = `<p class="hint">${ui("url_import.lost")}</p>`;
        if (btn) btn.disabled = false;
        return;
      }
      failures = 0;
      const j = res.data || {};
      if (j.id) upsertJob({ ...j, kind: j.kind || "import" });
      if (j.state === "ready") { box.innerHTML = `<p class="hint">${ui("url_import.ready")}</p>`; if (btn) btn.disabled = false; await afterCreated(op, j); return; }
      if (j.state === "cancelled") { unassigned(op); box.textContent = T("jobs.stage_cancelled"); if (btn) btn.disabled = false; return; }
      if (j.state === "failed") { unassigned(op); if (btn) btn.disabled = false; onFailed(j); return; }
      box.innerHTML = j.state === "queued" ? `<p class="hint">${ui("jobs.stage_queued")}</p>` : progressHtml(j.progress, j.message);
      setTimeout(tick, 1500);
    };
    return tick();
  }
  function renderUrlFailure(j, box) {
    const hint = globalThis.I18N?.uiLang === "en" && j.fallback_hint ? j.fallback_hint : T("url_import.blocked_fallback");
    box.innerHTML = `<div class="url-fallback${j.error_code === "blocked" ? " blocked" : ""}" role="alert">
      <p class="url-error">${esc(j.message || T("url_import.failed"))}</p><p class="hint">${esc(hint)}</p>
      <div class="fallback-actions"><button type="button" data-fallback="tab">${ui("url_import.use_tab")}</button><button type="button" data-fallback="upload">${ui("url_import.use_upload")}</button></div></div>`;
  }
  // Blocked: carry what was typed over to the two ways that never download on the server.
  function urlFallback(target) {
    const prefix = target === "tab" ? "tab" : "up";
    const title = $(`${prefix}-title`);
    if (title && !title.value) title.value = $("url-title")?.value || "";
    setMode(target === "tab" ? "tab" : "upload");
    $(target === "tab" ? "tab-title" : "up-file")?.focus();
  }
  function parlItemsHtml(data, selected) {
    const items = Array.isArray(data?.items) ? data.items : [];
    const startMs = Date.parse(data?.video_start || "");
    const at = (t) => {
      if (!Number.isFinite(startMs)) return fmtClock(t);
      try { return globalThis.I18N.fmtTime(startMs + t * 1000, data.timezone).slice(0, 5); } catch { return fmtClock(t); }
    };
    const len = (i) => Math.max(60, (i.end_t ?? i.t + 1200) - i.t);
    const total = items.reduce((m, i) => Math.max(m, i.end_t ?? i.t + 1200), 0);
    const row = (key, title, time, sub, pressed) => `<li><button type="button" data-parl-item="${esc(key)}" aria-pressed="${pressed}"><b>${title}</b><time>${esc(time)}</time><span>${sub}</span></button></li>`;
    return row("all", ui("desk.parl_whole"), total ? fmtClock(total) : "", ui("archive.speakers", { n: new Set(items.flatMap((i) => i.speakers || [])).size }), selected === "all")
      + items.map((i, n) => row(String(n), esc(i.display_label ?? i.label), `${at(i.t)} · ${fmtClock(len(i))}`,
        `<span class="parl-speakers">${esc((i.speakers || []).slice(0, 5).join(", "))}${(i.speakers || []).length > 5 ? "…" : ""}</span>`, selected === String(n))).join("");
  }
  function parlSelection(event, data, key, title, house) {
    const items = Array.isArray(data?.items) ? data.items : [];
    if (key === "all") {
      const total = items.reduce((m, i) => Math.max(m, i.end_t ?? i.t + 1200), 0) || 3600;
      return { event, title, house, video_start: data.video_start, from_t: 0, minutes: Math.min(60, Math.ceil(total / 60)) };
    }
    const item = items[Number(key)];
    if (!item) return null;
    const minutes = Math.min(60, Math.max(1, Math.ceil(((item.end_t ?? item.t + 1200) - item.t) / 60)));
    return { event, title: item.display_label ?? item.label ?? title, house, video_start: data.video_start, from_t: Math.max(0, item.t - 5), minutes };
  }
  function syncRecordingDates() {
    const row = $("recording-dates");
    if (row) row.hidden = state.mode !== "upload" && (state.mode !== "url" || !!state.urlParl.data?.items?.length);
  }
  function onUrlInput() {
    const u = state.urlParl;
    clearTimeout(u.timer);
    u.timer = setTimeout(async () => {
      const match = ($("url-input")?.value || "").match(PARL_EVENT);
      const box = $("url-parl");
      if (!match) { u.seq++; u.event = u.data = u.selected = null; syncRecordingDates(); if (box) box.hidden = true; return; }
      if (u.event === match[1]) return;
      u.event = match[1]; u.data = null; u.selected = "all";
      syncRecordingDates();
      const seq = ++u.seq;
      box.hidden = false;
      $("url-parl-agenda").innerHTML = "";
      setStatus("url-parl-status", T("desk.parl_loading"));
      const res = await API()?.catalogAgenda(match[1]).catch(() => null);
      if (seq !== u.seq) return;
      if (!res?.ok) { setStatus("url-parl-status", T("desk.parl_failed"), "error"); u.event = null; return; }
      u.data = res.data || {};
      syncRecordingDates();
      if (!u.data.items?.length) { setStatus("url-parl-status", T("desk.parl_agenda_empty")); return; }
      setStatus("url-parl-status", "");
      $("url-parl-agenda").innerHTML = parlItemsHtml(u.data, u.selected);
    }, 350);
  }
  // How much of a linked recording to download: the server caps every choice (DESPATCH_MAX_IMPORT_MINUTES).
  function urlSpan() {
    const span = $("url-span")?.value || "30";
    if (span === "all") return { minutes: "all" };
    if (span === "range") {
      const from = Math.max(0, Number($("url-from")?.value) || 0), length = Math.max(1, Number($("url-for")?.value) || 60);
      return { minutes: length, start_minute: from };
    }
    return { minutes: Number(span) || 30 };
  }
  function syncUrlSpan() {
    const range = $("url-span")?.value === "range";
    document.querySelectorAll("[data-url-range]").forEach((el) => { el.hidden = !range; });
  }

  async function submitUrl() {
    const api = API();
    const btn = $("url-import-btn"), box = $("url-job");
    const url = ($("url-input")?.value || "").trim();
    if (!url) { box.innerHTML = `<p class="hint">${ui("desk.need_url")}</p>`; $("url-input")?.focus(); return; }
    if (!api || btn.disabled) return;
    const u = state.urlParl;
    const official = u.data?.items?.length && u.selected;
    if (!official && $("recording-date")?.reportValidity?.() === false) return;
    const title = ($("url-title")?.value || "").trim();
    const op = beginIntake(state.processing, title || u.data?.title || T("desk.mode_url"), "url-status");
    btn.disabled = true;
    box.innerHTML = progressHtml(0, T("url_import.starting"));
    let request;
    if (official) {
      const pick = parlSelection(u.event, u.data, u.selected, title || u.data.title || T("desk.mode_parliament"),
        /lords/i.test(u.data.house || "") ? "House of Lords" : "House of Commons");
      if (op.mode === "batch" && op.docs.length) pick.pending_references = op.docs.length;
      request = api.catalogImport(pick);
    } else {
      request = api.importUrl({
        url, title, source_language: $("url-lang")?.value || "en", country: $("url-country")?.value || "",
        ...urlSpan(), ...op.options, ...op.dates, ...recordingMode(op),
      });
    }
    const res = await request.catch(() => null);
    if (!res?.ok || !res.data?.id) {
      unassigned(op);
      box.innerHTML = `<p class="hint">${esc(errorText(res, "url_import.failed"))}</p>`;
      btn.disabled = false;
      return;
    }
    await pollCatalogJob(res.data.id, box, btn, op, (j) => {
      if (official) box.innerHTML = `<p class="hint">${esc(j.message || T("url_import.failed"))}</p>`;
      else renderUrlFailure(j, box);
    });
  }

  // ------------------------------------------------------------------ UK Parliament finder
  async function findEvents(kind) {
    const api = API();
    const list = $("events"), agenda = $("agenda");
    if (!api || !list) return;
    let res;
    if (kind === "day") {
      const day = $("find-day")?.value;
      if (!day) { setStatus("find-status", T("desk.parl_hint")); $("find-day")?.focus(); return; }
      setStatus("find-status", T("desk.parl_loading"));
      res = await api.catalogSearch(day).catch(() => null);
    } else {
      setStatus("find-status", T("desk.parl_loading"));
      res = await api.catalogRecent().catch(() => null);
    }
    list.innerHTML = ""; list.hidden = true;
    agenda.hidden = true; agenda.innerHTML = "";
    state.parl.selected = null; $("parl-import-btn").disabled = true;
    if (!res?.ok) { setStatus("find-status", T("desk.parl_failed"), "error"); return; }
    const events = (res.data?.events || []).filter((e) => !/^BSL/.test(e.title || ""));
    if (!events.length) { setStatus("find-status", T("desk.parl_empty")); return; }
    setStatus("find-status", "");
    list.hidden = false;
    list.innerHTML = events.map((e) => {
      const lords = /lords/i.test(e.house || "");
      return `<li><button type="button" data-event="${esc(e.id)}" data-title="${esc(e.title)}" data-house="${lords ? "House of Lords" : "House of Commons"}" aria-pressed="false"${e.upcoming ? " disabled" : ""}>
        <b>${esc(e.title)}</b><time>${esc(e.when || "")}</time><span>${ui(lords ? "desk.parl_lords" : "desk.parl_commons")}</span></button></li>`;
    }).join("");
  }
  async function showAgenda(button) {
    const api = API();
    const agenda = $("agenda");
    document.querySelectorAll("#events [data-event]").forEach((b) => b.setAttribute("aria-pressed", String(b === button)));
    const seq = ++state.parl.agendaSeq;
    state.parl.selected = null; $("parl-import-btn").disabled = true;
    agenda.hidden = false;
    agenda.innerHTML = `<p class="status-line">${ui("desk.parl_loading")}</p>`;
    const res = await api.catalogAgenda(button.dataset.event).catch(() => null);
    if (seq !== state.parl.agendaSeq) return;
    if (!res?.ok) { agenda.innerHTML = `<p class="status-line" data-tone="error">${ui("desk.parl_failed")}</p>`; return; }
    const data = res.data || {};
    if (!data.items?.length) { agenda.innerHTML = `<p class="status-line">${ui("desk.parl_agenda_empty")}</p>`; return; }
    state.parl.context = { event: button.dataset.event, title: button.dataset.title, house: button.dataset.house, data };
    agenda.innerHTML = `<h3 class="desk-subhead">${ui("desk.parl_agenda")}</h3><ul class="parl-list">${parlItemsHtml(data, null)}</ul>`;
    agenda.scrollIntoView?.({ block: "nearest", behavior: "smooth" });
  }
  function pickAgendaItem(button, listRoot, onPick) {
    listRoot.querySelectorAll("[data-parl-item]").forEach((b) => b.setAttribute("aria-pressed", String(b === button)));
    onPick(button.dataset.parlItem);
  }
  async function submitParliament() {
    const api = API();
    const pick = state.parl.selected;
    const btn = $("parl-import-btn"), box = $("parl-job");
    if (!api || !pick || btn.disabled) return;
    const op = beginIntake("live", pick.title, "parl-status");
    btn.disabled = true;
    box.innerHTML = progressHtml(0, T("url_import.starting"));
    const res = await api.catalogImport(pick).catch(() => null);
    if (!res?.ok || !res.data?.id) {
      unassigned(op);
      box.innerHTML = `<p class="hint">${esc(errorText(res, "url_import.failed"))}</p>`;
      btn.disabled = false;
      return;
    }
    await pollCatalogJob(res.data.id, box, btn, op, (j) => {
      box.innerHTML = `<p class="hint">${esc(j.message || T("url_import.failed"))}</p>`;
    });
  }

  // ------------------------------------------------------------------ browser tab
  async function submitTab() {
    const api = API();
    const btn = $("tab-create");
    if (!api || btn.disabled || !checkTabSupport()) return;
    const op = beginIntake("live", $("tab-title").value.trim() || T("desk.mode_tab"), "tab-status");
    btn.disabled = true;
    setStatus("tab-status", T("tab.creating"));
    const res = await api.createTab({
      title: ($("tab-title")?.value || "").trim(), source_language: $("tab-lang")?.value || "en", country: $("tab-country")?.value || "",
      ...op.options,
    }).catch(() => null);
    btn.disabled = false;
    if (!res?.ok || !res.data?.session) { unassigned(op); setStatus("tab-status", `${T("tab.create_failed")}${res?.data?.error ? ` ${res.data.error}` : ""}`, "error"); return; }
    setStatus("tab-status", "");
    await afterCreated(op, res.data);
  }

  // ------------------------------------------------------------------ dossiers
  async function importDossierFile(file) {
    const api = API();
    if (!api || !file) return;
    setStatus("dossier-status", T("desk.import_dossier_busy"));
    const res = await api.importDossier(file).catch(() => null);
    const input = $("dossier-file");
    if (input) { try { input.value = ""; } catch { /* ignore */ } }
    if (!res?.ok) {
      const text = `${T("desk.import_dossier_failed")}${res?.data?.error ? ` ${res.data.error}` : ""}`;
      setStatus("dossier-status", text, "error");
      toast(text, "alert");
      return;
    }
    const d = res.data || {};
    const title = d.title || d.session?.title || sessionById(d.session || d.id)?.title || file.name;
    setStatus("dossier-status", T("desk.import_dossier_done", { title }), "ok");
    toast(T("desk.import_dossier_done", { title }));
    await refresh();
    $("archive-section")?.scrollIntoView?.({ block: "start", behavior: "smooth" });
  }
  function pickDossier() {
    goDesk();
    $("dossier-file")?.click();
  }

  // ------------------------------------------------------------------ search
  function highlight(text, q) {
    const words = String(q || "").split(/\s+/).filter((w) => w.length > 1).map((w) => w.replace(/[.*+?^${}()|[\]\\]/g, "\\$&"));
    const raw = String(text ?? "");
    if (!words.length) return esc(raw);
    return raw.split(new RegExp(`(${words.join("|")})`, "gi")).map((part, i) => (i % 2 ? `<mark>${esc(part)}</mark>` : esc(part))).join("");
  }
  function quoteWrap(text, lang) {
    try { return T("quote.wrap", { text }, lang); } catch { return `“${text}”`; }
  }
  function renderSearch(q, data, failed) {
    const box = $("search-results");
    if (!box) return;
    const sittings = data?.sittings || [], claims = data?.claims || [], speakers = data?.speakers || [];
    const group = (key, n, items) => (n ? `<div class="search-group"><h3>${ui(key)} <b>${esc(fmtNum(n))}</b></h3><ol>${items}</ol></div>` : "");
    const sittingHtml = sittings.map((s) => {
      const sid = s.session_id || s.id;
      const meta = [s.house, dayLabel(s), s.source_kind ? sourceLabel(s.source_kind) : ""].filter(Boolean).join(" · ");
      return `<li><a class="search-hit" href="${esc(sittingHref(sid))}" data-open="${esc(sid)}"><span class="hit-main"><span class="hit-title" lang="${esc(s.source_language || "")}">${highlight(s.title, q)}</span><span class="hit-meta">${esc(meta)}</span></span></a></li>`;
    }).join("");
    const claimHtml = claims.map((c) => {
      const v = verdictInfo(c.verdict || "unverified");
      const t = Number(c.t_audio) || 0;
      const text = c.quote || c.argument || "";
      return `<li><a class="search-hit" href="${esc(sittingHref(c.session_id, t))}" data-open="${esc(c.session_id)}" data-t="${Math.floor(t)}">
        <span class="hit-main"><span class="verdict-tag" data-verdict="${v[1]}">${esc(T(v[4]))}</span>
          <blockquote lang="${esc(c.lang || "")}" style="--c:${v[3]}">${highlight(c.quote ? quoteWrap(text, c.lang) : text, q)}</blockquote>
          <span class="hit-meta">${esc([c.speaker, c.session_title].filter(Boolean).join(" · "))}</span></span>
        <span class="jump">${ui("archive.search_jump", { time: fmtClock(t) })}</span></a></li>`;
    }).join("");
    const speakerHtml = speakers.map((p) => {
      const first = p.sittings?.[0]?.session_id;
      const photo = safeUrl(p.photo);
      const meta = [T("archive.speaker_sittings", { n: p.sittings?.length || 0 }), T("archive.speaker_claims", { n: p.claims_count || 0 })].join(" · ");
      return `<li><a class="search-hit speaker-hit" href="${first ? esc(sittingHref(first)) : "#"}"${first ? ` data-open="${esc(first)}"` : ""}>
        ${photo ? `<img src="${esc(photo)}" alt="" loading="lazy">` : `<span class="initials" aria-hidden="true">${esc(initials(p.name))}</span>`}
        <span class="hit-main"><span class="hit-title">${highlight(p.name, q)}${p.party ? ` <span class="hit-meta">${esc(p.party)}</span>` : ""}</span><span class="hit-meta">${esc(meta)}</span></span></a></li>`;
    }).join("");
    const note = failed ? `<p class="status-line" data-tone="error">${ui("archive.search_failed")}</p>` : "";
    const groups = group("archive.search_claims", claims.length, claimHtml) + group("archive.search_sittings", sittings.length, sittingHtml)
      + group("archive.search_speakers", speakers.length, speakerHtml);
    box.innerHTML = note + (groups || `<p class="status-line">${ui("archive.search_empty", { q })}</p>`);
  }
  async function runSearch() {
    const q = state.query.trim();
    const section = $("search-section");
    if (!q) { if (section) section.hidden = true; state.lastSearch = null; return; }
    const seq = ++state.searchSeq;
    section.hidden = false;
    $("search-title").textContent = T("archive.search_title", { q });
    if (!state.lastSearch) $("search-results").innerHTML = `<p class="status-line">${ui("archive.search_loading")}</p>`;
    const res = await API()?.searchArchive(q).catch(() => null);
    if (seq !== state.searchSeq) return;
    if (res?.ok && res.data) { state.lastSearch = { q, data: res.data, failed: false }; }
    else {
      // the archive search is unavailable: at least match the sittings we already know
      const low = q.toLowerCase();
      const sittings = state.sessions.filter((s) => `${s.title} ${s.house || ""} ${s.question || ""}`.toLowerCase().includes(low))
        .map((s) => ({ session_id: s.id, title: s.title, date: eventDay(s), house: s.house, source_kind: sourceKind(s), source_language: s.source_language }));
      state.lastSearch = { q, data: { sittings, claims: [], speakers: [] }, failed: true };
    }
    renderSearch(q, state.lastSearch.data, state.lastSearch.failed);
  }
  function setQuery(value) {
    const input = $("desk-search");
    if (input && input.value !== value) input.value = value;
    state.query = value;
    $("desk-search-clear").hidden = !value;
    clearTimeout(state.searchTimer);
    if (!value.trim()) { runSearch(); return; }
    state.searchTimer = setTimeout(runSearch, 220);
  }

  // ------------------------------------------------------------------ the whole page drops files
  function wireDrop() {
    const veil = $("drop-veil");
    let depth = 0;
    const hasFiles = (ev) => [...(ev.dataTransfer?.types || [])].includes("Files");
    window.addEventListener("dragenter", (ev) => {
      if (!hasFiles(ev)) return;
      ev.preventDefault();
      if (readOnly()) return;
      depth++;
      if (veil) veil.hidden = false;
      $("up-dropzone")?.classList.add("over");
    });
    window.addEventListener("dragover", (ev) => {
      if (!hasFiles(ev)) return;
      ev.preventDefault();
      if (readOnly()) return;
      ev.dataTransfer.dropEffect = "copy";
    });
    const reset = () => { depth = 0; if (veil) veil.hidden = true; $("up-dropzone")?.classList.remove("over"); };
    window.addEventListener("dragleave", (ev) => {
      if (!hasFiles(ev)) return;
      depth = Math.max(0, depth - 1);
      if (!depth || ev.relatedTarget === null && ev.clientX <= 0 && ev.clientY <= 0) reset();
    });
    window.addEventListener("drop", (ev) => {
      if (!hasFiles(ev)) return;
      ev.preventDefault();
      if (readOnly()) return;
      reset();
      const file = ev.dataTransfer.files?.[0];
      if (!file) return;
      if (isDossier(file)) { goDesk(); importDossierFile(file); return; }
      goDesk();
      setMode("upload");
      if (!isMedia(file)) { setStatus("up-status", T("desk.drop_unsupported"), "error"); return; }
      setFile(file);
      $("intake")?.scrollIntoView?.({ block: "nearest", behavior: "smooth" });
      $("up-btn")?.focus({ preventScroll: true });
    });
  }

  // ------------------------------------------------------------------ language changes
  function renderLocale() {
    const hint = $("desk-shortcut");
    if (hint) hint.textContent = T("desk.shortcut_hint", { key: shortcutKey() });
    const kbd = $("desk-search-kbd");
    if (kbd) kbd.textContent = shortcutKey();
    setLayout(state.layout);
    setProcessing(state.processing);
    renderRefOperations();
    renderLangFilter();
    renderArchive();
    renderJobs();
    renderDock();
    if (state.lastSearch) { $("search-title").textContent = T("archive.search_title", { q: state.lastSearch.q }); renderSearch(state.lastSearch.q, state.lastSearch.data, state.lastSearch.failed); }
    if (state.urlParl.data?.items?.length) $("url-parl-agenda").innerHTML = parlItemsHtml(state.urlParl.data, state.urlParl.selected);
  }

  // ------------------------------------------------------------------ wiring
  function mount() {
    if (state.mounted) return true;
    if (!hasDom || !$("desk")) return false;
    state.mounted = true;
    try { if (localStorage.getItem("desk.view") === "table") state.view = "table"; } catch { /* storage blocked */ }

    // top bar
    $("brand-home")?.addEventListener("click", goDesk);
    $("desk-btn")?.addEventListener("click", () => {
      if (state.open && APP()?.getLiveInfo?.()?.id) APP().openSession(APP().getLiveInfo().id);
      else goDesk();
    });
    $("live-dock-btn")?.addEventListener("click", () => { if (state.live?.id) openSitting(state.live.id); });

    // intake tabs
    const tabs = document.querySelector("#intake .intake-tabs");
    tabs?.addEventListener("click", (ev) => {
      const tab = ev.target.closest("[data-intake-tab]");
      if (tab) setMode(tab.dataset.intakeTab);
    });
    tabs?.addEventListener("keydown", (ev) => {
      if (!["ArrowLeft", "ArrowRight", "Home", "End"].includes(ev.key)) return;
      ev.preventDefault();
      const i = MODES.indexOf(state.mode);
      const next = ev.key === "Home" ? 0 : ev.key === "End" ? MODES.length - 1 : (i + (ev.key === "ArrowRight" ? 1 : -1) + MODES.length) % MODES.length;
      setMode(MODES[next]);
      $(`intake-tab-${MODES[next]}`)?.focus();
    });
    for (const [id, set] of [["seg-layout", setLayout], ["seg-processing", setProcessing]]) {
      const seg = $(id);
      seg?.addEventListener("click", (ev) => { const b = ev.target.closest("[data-value]"); if (b) set(b.dataset.value); });
      seg?.addEventListener("keydown", (ev) => {
        if (!["ArrowLeft", "ArrowRight", "ArrowUp", "ArrowDown"].includes(ev.key)) return;
        ev.preventDefault();
        const buttons = [...seg.querySelectorAll("[data-value]")];
        const i = buttons.findIndex((b) => b.getAttribute("aria-checked") === "true");
        const next = buttons[(i + (ev.key === "ArrowRight" || ev.key === "ArrowDown" ? 1 : -1) + buttons.length) % buttons.length];
        set(next.dataset.value);
        next.focus();
      });
    }
    document.querySelectorAll("[data-intake-lang]").forEach((sel) => sel.addEventListener("change", () => syncLanguage(sel)));
    document.querySelectorAll("[data-intake-country]").forEach((sel) => sel.addEventListener("change", () => syncCountry(sel)));

    // upload
    $("up-file")?.addEventListener("change", (ev) => setFile(ev.target.files?.[0] || null));
    $("up-title")?.addEventListener("input", (ev) => { delete ev.target.dataset.auto; });
    if ($("up-btn")) $("up-btn").onclick = submitUpload;

    // link
    $("url-input")?.addEventListener("input", onUrlInput);
    $("url-input")?.addEventListener("keydown", (ev) => { if (ev.key === "Enter") { ev.preventDefault(); submitUrl(); } });
    if ($("url-import-btn")) $("url-import-btn").onclick = submitUrl;
    $("url-span")?.addEventListener("change", syncUrlSpan);
    $("url-job")?.addEventListener("click", (ev) => { const b = ev.target.closest?.("[data-fallback]"); if (b) urlFallback(b.dataset.fallback); });
    $("url-parl-agenda")?.addEventListener("click", (ev) => {
      const b = ev.target.closest("[data-parl-item]");
      if (b) pickAgendaItem(b, $("url-parl-agenda"), (key) => { state.urlParl.selected = key; });
    });

    // UK Parliament
    if ($("find-latest")) $("find-latest").onclick = () => findEvents("recent");
    if ($("find-day-go")) $("find-day-go").onclick = () => findEvents("day");
    $("find-day")?.addEventListener("keydown", (ev) => { if (ev.key === "Enter") { ev.preventDefault(); findEvents("day"); } });
    $("events")?.addEventListener("click", (ev) => { const b = ev.target.closest("[data-event]"); if (b && !b.disabled) showAgenda(b); });
    $("agenda")?.addEventListener("click", (ev) => {
      const b = ev.target.closest("[data-parl-item]");
      const ctx = state.parl.context;
      if (!b || !ctx) return;
      pickAgendaItem(b, $("agenda"), (key) => {
        state.parl.selected = parlSelection(ctx.event, ctx.data, key, ctx.title, ctx.house);
        $("parl-import-btn").disabled = !state.parl.selected;
      });
    });
    if ($("parl-import-btn")) $("parl-import-btn").onclick = submitParliament;

    // browser tab
    if ($("tab-create")) $("tab-create").onclick = submitTab;

    // reference documents (BYO ground truth)
    $("ref-operations")?.addEventListener("click", handleRefAction);
    $("ref-docs-bill")?.addEventListener("change", () => syncBillToggle("ref-docs"));
    $("ref-docs-file")?.addEventListener("change", (ev) => {
      const files = [...(ev.target.files || [])];
      try { ev.target.value = ""; } catch { /* ignore */ }
      const bill = readBillMeta("ref-docs");
      if (bill?.problem) {
        setStatus("ref-docs-status", bill.problem, "error");
        return;
      }
      setStatus("ref-docs-status", "");
      if (bill && files[0]) {
        addStagedRefDocs([files[0]], bill.meta);
        resetBillForm("ref-docs");
        return;
      }
      addStagedRefDocs(files);
    });
    $("ref-docs-list")?.addEventListener("click", (ev) => {
      const kind = ev.target.closest("[data-bill-ref]");
      if (kind) { toggleStagedBill(Number(kind.dataset.billRef)); return; }
      const btn = ev.target.closest("[data-remove-ref]");
      if (!btn) return;
      const idx = Number(btn.dataset.removeRef);
      if (Number.isInteger(idx) && idx >= 0) {
        state.refDocs.splice(idx, 1);
        renderStagedRefDocs();
      }
    });
    renderStagedRefDocs();

    // jobs
    $("jobs-strip")?.addEventListener("click", (ev) => {
      const cancel = ev.target.closest("[data-job-cancel]");
      const dismiss = ev.target.closest("[data-job-dismiss]");
      if (cancel) cancelJob(cancel.dataset.jobCancel);
      else if (dismiss) { state.dismissed.add(dismiss.dataset.jobDismiss); renderJobs(); }
    });

    // search
    $("desk-search")?.addEventListener("input", (ev) => setQuery(ev.target.value));
    $("desk-search")?.addEventListener("keydown", (ev) => { if (ev.key === "Escape" && ev.target.value) { ev.preventDefault(); ev.stopPropagation(); setQuery(""); } });
    $("desk-search-clear")?.addEventListener("click", () => { setQuery(""); $("desk-search")?.focus(); });
    $("search-clear")?.addEventListener("click", () => { setQuery(""); $("desk-search")?.focus(); });

    // archive controls
    $("archive-filters")?.addEventListener("click", (ev) => {
      const chip = ev.target.closest("[data-status]");
      if (chip) state.filters.status = chip.dataset.status;
      else if (ev.target.closest("#archive-flagged")) state.filters.flagged = !state.filters.flagged;
      else return;
      syncFilterControls();
      renderArchive();
    });
    for (const [id, key] of [["archive-source", "source"], ["archive-lang", "lang"], ["archive-sort", "sort"]]) {
      $(id)?.addEventListener("change", (ev) => { state.filters[key] = ev.target.value; renderArchive(); });
    }
    $("archive-view")?.addEventListener("click", (ev) => {
      const b = ev.target.closest("[data-value]");
      if (!b) return;
      state.view = b.dataset.value === "table" ? "table" : "grid";
      try { localStorage.setItem("desk.view", state.view); } catch { /* per page only */ }
      syncFilterControls();
      renderArchive();
    });

    // one click handler for everything that opens, previews or acts on a sitting
    const onSittingClick = (ev) => {
      if (ev.target.closest(".overflow-menu a[download]")) { setTimeout(closeMenu, 0); return; }
      const open = ev.target.closest("[data-open]");
      if (open) {
        if (ev.button > 0 || ev.metaKey || ev.ctrlKey || ev.shiftKey || ev.altKey) return;   // a new tab keeps the link
        ev.preventDefault();
        if (open.hasAttribute("data-sheet-open")) closeSheet();
        openSitting(open.dataset.open, open.dataset.t);
        return;
      }
      const highlights = ev.target.closest("[data-highlights]");
      if (highlights) { openHighlights(highlights.dataset.highlights); return; }
      const brief = ev.target.closest("[data-briefing]");
      if (brief) { openBriefing(brief.dataset.briefing); return; }
      const menu = ev.target.closest("[data-menu]");
      if (menu) { ev.stopPropagation(); openMenu(menu, menu.dataset.menu); return; }
      const sort = ev.target.closest("[data-sort]");
      if (sort) {
        const col = sort.dataset.sort;
        state.filters.sort = col === "date" ? (state.filters.sort === "newest" ? "oldest" : "newest") : col;
        syncFilterControls();
        renderArchive();
        return;
      }
      const act = ev.target.closest("[data-action]");
      if (!act) return;
      if (act.dataset.action === "clear-filters") {
        Object.assign(state.filters, { status: "all", source: "any", lang: "any", flagged: false });
        syncFilterControls();
        renderArchive();
        return;
      }
      sessionAction(act.dataset.action, act.dataset.id);
    };
    for (const id of ["archive-content", "search-results", "jobs-strip", "sheet-backdrop"]) $(id)?.addEventListener("click", onSittingClick);
    document.addEventListener("click", (ev) => { if (state.menu && !state.menu.menu.contains(ev.target)) closeMenu(); });

    // sheets
    const bd = $("sheet-backdrop");
    bd?.addEventListener("click", (ev) => { if (ev.target === bd || ev.target.closest("[data-sheet-close]")) closeSheet(); });
    bd?.addEventListener("keydown", (ev) => {
      if (ev.key === "Escape") { ev.preventDefault(); ev.stopPropagation(); closeSheet(); return; }
      trapFocus(ev, bd.firstElementChild);
      ev.stopPropagation();          // keys typed in a sheet never reach the Chamber's shortcuts
    });

    // footer
    if ($("desk-tour-dash")) $("desk-tour-dash").onclick = () => APP()?.startGuidedTour?.();
    if ($("desk-tour-quote")) $("desk-tour-quote").onclick = () => APP()?.startQuoteTour?.();
    $("dossier-file")?.addEventListener("change", (ev) => { const f = ev.target.files?.[0]; if (f) importDossierFile(f); });

    wireDrop();
    globalThis.I18N?.onChange?.(() => renderLocale());
    setMode("upload");
    renderLocale();
    syncFilterControls();
    subscribeJobs();
    refreshJobs();
    return true;
  }

  function focusIntake(mode = "upload") {
    goDesk();
    if (!mount()) return;
    setMode(mode, { focus: true });
    $("intake")?.scrollIntoView?.({ block: "nearest", behavior: "smooth" });
  }

  const api = {
    mount, show, hide,
    get isOpen() { return state.open; },
    setSessions,
    getSessions: () => state.sessions.slice(),
    refresh, refreshJobs, setLiveSession, focusIntake, setMode,
    openBriefing, openHighlights, openEdit, pickDossier, importDossierFile, handleFile: setFile,
    statusOf, sourceKind, safeUrl, esc,
  };
  globalThis.DESPATCH_DESK = api;

  // Scripts load at the end of <body>, so the Desk's markup is already there.
  if (hasDom) {
    if ($("desk")) mount();
    else document.addEventListener("DOMContentLoaded", mount);
  }
})();
