/* ⌘K / Ctrl K: one box to jump anywhere. Quick actions (the Desk, each way to bring a sitting in, the tour, reset…),
 * every sitting in the archive, and checked claims from the archive search, all fuzzy-matched as you type.
 *
 * ↑ ↓ move, Enter runs, Esc closes; Tab stays inside and focus returns to where it was. #sitting-btn opens it too
 * (wired by app.js). Exposes globalThis.DESPATCH_PALETTE. Loads without a DOM (Node vm) and does nothing then.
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
  const APP = () => globalThis.DESPATCH_APP || null;
  const DESK = () => globalThis.DESPATCH_DESK || null;
  const API = () => globalThis.DESPATCH_API || null;

  const svg = (d) => `<svg viewBox="0 0 16 16" aria-hidden="true">${d}</svg>`;
  const ICONS = {
    desk: svg('<rect x="2" y="2.5" width="5" height="5" rx="1"/><rect x="9" y="2.5" width="5" height="5" rx="1"/><rect x="2" y="9.5" width="5" height="5" rx="1"/><rect x="9" y="9.5" width="5" height="5" rx="1"/>'),
    upload: svg('<path d="M8 10.5V2.5M4.5 6 8 2.5 11.5 6M2.5 10.5v2a1 1 0 0 0 1 1h9a1 1 0 0 0 1-1v-2"/>'),
    url: svg('<path d="M6.5 9.5a3 3 0 0 0 4.2 0l2.3-2.3a3 3 0 0 0-4.2-4.2l-.8.8M9.5 6.5a3 3 0 0 0-4.2 0L3 8.8A3 3 0 0 0 7.2 13l.8-.8"/>'),
    parliament: svg('<path d="M2 13.5h12M3 11.5v-5M6.3 11.5v-5M9.7 11.5v-5M13 11.5v-5M1.8 5 8 2l6.2 3z"/>'),
    tab: svg('<rect x="1.5" y="3" width="13" height="10" rx="1.5"/><path d="M1.5 6h13M5.5 3v3"/>'),
    mic: svg('<rect x="5.5" y="1.5" width="5" height="8" rx="2.5"/><path d="M3 7.5a5 5 0 0 0 10 0M8 12.5v2"/>'),
    import: svg('<path d="M8 2.5v8M4.5 7 8 10.5 11.5 7M2.5 13.5h11"/>'),
    export: svg('<path d="M8 10.5v-8M4.5 6 8 2.5 11.5 6M2.5 13.5h11"/>'),
    briefing: svg('<path d="M4 1.5h5.5L12 4v10.5H4z"/><path d="M6 7h4M6 9.5h4M6 12h2.5"/>'),
    reset: svg('<path d="M2.5 8a5.5 5.5 0 1 0 1.6-3.9M2.5 2.5v3h3"/>'),
    tour: svg('<circle cx="8" cy="8" r="6"/><path d="m10.5 5.5-1.6 3.4-3.4 1.6 1.6-3.4z"/>'),
    language: svg('<circle cx="8" cy="8" r="6"/><path d="M2 8h12M8 2c1.8 2 1.8 10 0 12M8 2c-1.8 2-1.8 10 0 12"/>'),
    brand: svg('<path d="M3 4.5h10M3 8h10M3 11.5h6"/>'),
    sitting: svg('<rect x="1.5" y="3" width="13" height="9" rx="1.5"/><path d="m6.5 5.8 3.5 1.7-3.5 1.7z"/>'),
    live: svg('<circle cx="8" cy="8" r="3" fill="currentColor"/><path d="M3.8 3.8a6 6 0 0 0 0 8.4M12.2 3.8a6 6 0 0 1 0 8.4"/>'),
    claim: svg('<path d="M3 3.5h10v7H7l-3 2.5v-2.5H3z"/>'),
  };

  const state = { open: false, items: [], active: 0, query: "", returnFocus: null, claims: [], claimSeq: 0, claimTimer: null };

  // ------------------------------------------------------------------ what can be run
  function current() {
    try { return APP()?.getLiveInfo?.() || null; } catch { return null; }
  }
  function openSitting(id, t) {
    if (APP()?.openSession) APP().openSession(id, t != null ? { t } : {});
    else location.search = `?session=${encodeURIComponent(id)}${t != null ? `&t=${Math.floor(t)}` : ""}`;
  }
  function download(url) {
    const a = document.createElement("a");
    a.href = url;
    a.download = "";
    document.body.append(a);
    a.click();
    a.remove();
  }
  function actions() {
    const app = APP(), desk = DESK(), here = current();
    const list = [];
    if (here?.live) {
      list.push({ group: "palette.group_live", label: T("palette.action_live"), hint: here.title, icon: "live", live: true,
        run: () => app?.openSession?.(here.id) });
    }
    const add = (key, icon, run, extra = {}) => list.push({ group: "palette.group_actions", label: T(key), icon, run, ...extra });
    add("palette.action_desk", "desk", () => (app?.showDesk ? app.showDesk() : desk?.show?.()));
    if (!app?.readOnly) {
      for (const [mode, key] of [["upload", "palette.action_upload"], ["url", "palette.action_url"], ["parliament", "palette.action_parliament"],
        ["tab", "palette.action_tab"], ["mic", "palette.action_mic"]]) {
        add(key, mode, () => desk?.focusIntake?.(mode));
      }
      add("palette.action_import", "import", () => desk?.pickDossier?.());
    }
    if (here?.id) {
      add("palette.action_briefing", "briefing", () => desk?.openBriefing?.(here.id), { hint: here.title });
      if (API()) add("palette.action_export", "export", () => download(API().exportDossierUrl(here.id, "json")), { hint: here.title });
      if (!app?.readOnly && app?.resetCurrentSession) add("drawer.reset_btn", "reset", () => app.resetCurrentSession(), { hint: here.title });
    }
    if (app?.startGuidedTour) add("palette.action_tour", "tour", () => app.startGuidedTour());
    add("palette.action_language", "language", () => { $("settings-btn")?.click(); });
    if (globalThis.BRAND?.set) add("palette.action_brand", "brand", () => globalThis.BRAND.set(globalThis.BRAND.id === "arco" ? "marx" : "arco"));
    return list;
  }
  function sittings() {
    const desk = DESK();
    const here = current();
    const sessions = (desk?.getSessions?.() || []).slice()
      .sort((a, b) => String(b.date || "").localeCompare(String(a.date || "")) || String(b.id).localeCompare(String(a.id)));
    return sessions.map((s) => {
      const kind = desk?.sourceKind ? desk.sourceKind(s) : "";
      const group = kind === "builtin" || kind === "parliamentlive" ? "parliament" : kind;
      const live = !!(here?.live && here.id === s.id);
      let day = "";
      try { day = s.date ? globalThis.I18N.fmtDate(s.date, { day: "numeric", month: "short", year: "numeric", timeZone: "UTC" }) : ""; } catch { day = s.date || ""; }
      const claims = Number(s.summary?.claims) || 0;
      const hint = [live ? T("palette.live_badge") : here?.id === s.id ? T("palette.current") : "",
        s.house || (group ? T(`archive.source_${group}`) : ""), day, claims ? T("archive.claims", { n: claims }) : ""].filter(Boolean).join(" · ");
      return { group: "palette.group_sittings", label: s.title || s.id, lang: s.source_language, hint, icon: live ? "live" : "sitting", live,
        search: `${s.title} ${s.house || ""} ${s.question || ""}`, run: () => openSitting(s.id) };
    });
  }

  // ------------------------------------------------------------------ fuzzy matching
  const norm = (s) => String(s || "").toLowerCase().normalize("NFD").replace(/[̀-ͯ]/g, "");
  function scoreWord(text, word) {
    const at = text.indexOf(word);
    if (at >= 0) return 1000 - at + (at === 0 || /[\s(·,-]/.test(text[at - 1]) ? 300 : 0);
    let from = 0, total = 0, streak = 0;
    for (const ch of word) {
      const found = text.indexOf(ch, from);
      if (found < 0) return -1;
      streak = found === from ? streak + 1 : 0;
      total += 10 + streak * 6 - Math.min(9, found - from);
      from = found + 1;
    }
    return total;
  }
  function score(item, words) {
    const text = norm(`${item.label} ${item.search || ""} ${item.hint || ""}`);
    let total = 0;
    for (const w of words) {
      const s = scoreWord(text, w);
      if (s < 0) return -1;
      total += s;
    }
    return total + (norm(item.label).startsWith(words[0]) ? 500 : 0);
  }

  function buildItems() {
    const q = state.query.trim();
    const acts = actions();
    const sits = sittings();
    if (!q) {
      const live = acts.filter((a) => a.group === "palette.group_live");
      const rest = acts.filter((a) => a.group !== "palette.group_live");
      return [...live, ...sits.slice(0, 8).map((s) => ({ ...s, group: "palette.group_recent" })), ...rest];
    }
    const words = norm(q).split(/\s+/).filter(Boolean);
    const ranked = [...acts, ...sits].map((item) => ({ item, s: score(item, words) })).filter((x) => x.s >= 0);
    const claims = state.claims.map((item) => ({ item, s: 1 }));
    const groups = new Map();
    for (const { item, s } of [...ranked, ...claims]) {
      if (!groups.has(item.group)) groups.set(item.group, { best: -Infinity, list: [] });
      const g = groups.get(item.group);
      g.best = Math.max(g.best, item.group === "palette.group_claims" ? -1 : s);
      g.list.push({ item, s });
    }
    return [...groups.values()].sort((a, b) => b.best - a.best)
      .flatMap((g) => g.list.sort((a, b) => b.s - a.s).slice(0, 20).map((x) => x.item));
  }

  // ------------------------------------------------------------------ claims from the archive search
  function searchClaims() {
    clearTimeout(state.claimTimer);
    const q = state.query.trim();
    state.claims = [];
    if (q.length < 3 || !API()?.searchArchive) return;
    const seq = ++state.claimSeq;
    state.claimTimer = setTimeout(async () => {
      const res = await API().searchArchive(q).catch(() => null);
      if (seq !== state.claimSeq || !state.open || !res?.ok) return;
      const fmt = (t) => { const s = Math.max(0, Math.floor(t)); const m = Math.floor(s / 60); return `${Math.floor(m / 60) ? `${Math.floor(m / 60)}:${String(m % 60).padStart(2, "0")}` : String(m).padStart(2, "0")}:${String(s % 60).padStart(2, "0")}`; };
      state.claims = (res.data?.claims || []).slice(0, 5).map((c) => ({
        group: "palette.group_claims", label: c.quote || c.argument || c.topic || "", lang: c.lang, icon: "claim",
        hint: [c.speaker, T("archive.search_jump", { time: fmt(Number(c.t_audio) || 0) })].filter(Boolean).join(" · "),
        run: () => openSitting(c.session_id, Number(c.t_audio) || 0),
      }));
      render();
    }, 260);
  }

  // ------------------------------------------------------------------ drawing
  function render() {
    const list = $("palette-list");
    if (!list) return;
    state.items = buildItems();
    if (state.active >= state.items.length) state.active = Math.max(0, state.items.length - 1);
    if (!state.items.length) {
      list.innerHTML = `<li class="palette-empty" role="presentation">${ui("palette.empty")}</li>`;
      $("palette-input")?.removeAttribute("aria-activedescendant");
      return;
    }
    let group = null;
    list.innerHTML = state.items.map((item, i) => {
      const head = item.group !== group ? `<li class="palette-group" role="presentation">${ui(item.group)}</li>` : "";
      group = item.group;
      return `${head}<li class="palette-item" role="option" id="palette-item-${i}" data-index="${i}" aria-selected="${i === state.active}"${item.live ? " data-live" : ""}>
        <span class="pi-icon">${ICONS[item.icon] || ICONS.sitting}</span>
        <span class="pi-label"${item.lang ? ` lang="${esc(item.lang)}"` : ""}>${esc(item.label)}</span>
        ${item.hint ? `<span class="pi-hint">${esc(item.hint)}</span>` : ""}</li>`;
    }).join("");
    setActive(state.active, false);
  }
  function setActive(index, scroll = true) {
    if (!state.items.length) return;
    state.active = (index + state.items.length) % state.items.length;
    const list = $("palette-list");
    list?.querySelectorAll(".palette-item").forEach((el) => el.setAttribute("aria-selected", String(Number(el.dataset.index) === state.active)));
    $("palette-input")?.setAttribute("aria-activedescendant", `palette-item-${state.active}`);
    if (scroll) $(`palette-item-${state.active}`)?.scrollIntoView?.({ block: "nearest" });
  }
  function runActive(index = state.active) {
    const item = state.items[index];
    if (!item) return;
    close();
    try { item.run(); } catch (err) { console.error(err); }
  }

  // ------------------------------------------------------------------ open / close
  function open({ query = "" } = {}) {
    const bd = $("palette-backdrop");
    if (!bd) return;
    if (state.open) { $("palette-input")?.focus(); return; }
    state.open = true;
    state.returnFocus = document.activeElement;
    state.query = query;
    state.active = 0;
    state.claims = [];
    const key = /Mac|iPhone|iPad/.test(navigator.platform || navigator.userAgent || "") ? "⌘K" : "Ctrl K";
    bd.innerHTML = `<div class="palette" role="dialog" aria-modal="true" aria-label="${ui("palette.aria")}">
      <div class="palette-input">${svg('<circle cx="7" cy="7" r="4.5"/><path d="M10.5 10.5 14 14"/>')}
        <input id="palette-input" type="text" role="combobox" aria-expanded="true" aria-controls="palette-list" aria-autocomplete="list"
          autocomplete="off" spellcheck="false" placeholder="${ui("palette.placeholder")}" aria-label="${ui("palette.aria")}" value="${esc(query)}">
        <kbd>${esc(key)}</kbd></div>
      <ul class="palette-list" id="palette-list" role="listbox" aria-label="${ui("palette.aria")}"></ul>
      <div class="palette-foot"><span><kbd>↑</kbd><kbd>↓</kbd> ${ui("palette.hint_navigate")}</span><span><kbd>↵</kbd> ${ui("palette.hint_open")}</span><span><kbd>esc</kbd> ${ui("palette.hint_close")}</span></div>
    </div>`;
    bd.hidden = false;
    document.body.classList.add("palette-open");
    const input = $("palette-input");
    input.addEventListener("input", () => { state.query = input.value; state.active = 0; searchClaims(); render(); });
    const list = $("palette-list");
    list.addEventListener("mousemove", (ev) => {
      const el = ev.target.closest(".palette-item");
      if (el && Number(el.dataset.index) !== state.active) setActive(Number(el.dataset.index), false);
    });
    list.addEventListener("mousedown", (ev) => ev.preventDefault());       // keep focus in the input
    list.addEventListener("click", (ev) => {
      const el = ev.target.closest(".palette-item");
      if (el) runActive(Number(el.dataset.index));
    });
    render();
    input.focus();
    input.select?.();
  }
  function close() {
    const bd = $("palette-backdrop");
    if (!state.open || !bd) return;
    state.open = false;
    clearTimeout(state.claimTimer);
    state.claimSeq++;
    bd.hidden = true;
    bd.innerHTML = "";
    document.body.classList.remove("palette-open");
    const back = state.returnFocus;
    state.returnFocus = null;
    if (back && back !== document.body && document.contains?.(back)) back.focus?.({ preventScroll: true });
  }
  const toggle = () => (state.open ? close() : open());

  // ------------------------------------------------------------------ keys
  function onPaletteKey(ev) {
    ev.stopPropagation();                // the Chamber's own shortcuts never see palette keys
    const k = ev.key;
    if (k === "Escape") { ev.preventDefault(); close(); }
    else if (k === "ArrowDown") { ev.preventDefault(); setActive(state.active + 1); }
    else if (k === "ArrowUp") { ev.preventDefault(); setActive(state.active - 1); }
    else if (k === "PageDown") { ev.preventDefault(); setActive(Math.min(state.items.length - 1, state.active + 6)); }
    else if (k === "PageUp") { ev.preventDefault(); setActive(Math.max(0, state.active - 6)); }
    else if (k === "Enter") { ev.preventDefault(); runActive(); }
    else if (k === "Tab") { ev.preventDefault(); $("palette-input")?.focus(); }
    else if ((ev.metaKey || ev.ctrlKey) && (k === "k" || k === "K")) { ev.preventDefault(); close(); }
  }
  function wire() {
    const bd = $("palette-backdrop");
    if (!bd || bd.dataset.wired) return;
    bd.dataset.wired = "1";
    bd.addEventListener("keydown", onPaletteKey);
    bd.addEventListener("mousedown", (ev) => { if (ev.target === bd) { ev.preventDefault(); close(); } });
    document.addEventListener("keydown", (ev) => {
      if (!(ev.metaKey || ev.ctrlKey) || ev.altKey || (ev.key !== "k" && ev.key !== "K")) return;
      if (state.open) { ev.preventDefault(); close(); return; }
      const typing = ev.target?.closest?.("input, textarea, select, [contenteditable='true'], [contenteditable='']");
      if (typing && typing.id !== "desk-search") return;
      ev.preventDefault();
      open();
    }, true);
  }

  globalThis.DESPATCH_PALETTE = { open, close, toggle, get isOpen() { return state.open; } };

  if (hasDom) {
    if ($("palette-backdrop")) wire();
    else document.addEventListener("DOMContentLoaded", wire);
  }
})();
