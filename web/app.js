/* Arco dashboard.
 *
 * Plays a sitting and shows what the live pipeline works out, as it happens:
 *   /live/stream  every event of the sitting (turns, points, checks, speakers, topics...) + captions/status
 *   /live/state   the same, as a snapshot, on load
 *   /live/audio   the page streams the audio of the parts that are not analysed yet
 * Parts already analysed replay instantly: you can move freely through the recording.
 */
(() => {
  "use strict";

  const $ = (id) => document.getElementById(id);
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const params = new URLSearchParams(location.search);
  let access = null, readOnly = false, observer = params.has("watch");
  const { t, tx, quoteParts, trim, tokenCount, joinCaptions, fmtDate, fmtTime, fmtNumber, translationMatches, attachTranslation } = I18N;
  const ui = (key, vars) => esc(t(key, vars));
  // The Desk (desk.js) and the ⌘K palette (palette.js) are optional: without them this page is the dashboard alone.
  const DESK = () => globalThis.DESPATCH_DESK || null;
  const PALETTE = () => globalThis.DESPATCH_PALETTE || null;
  const canRoute = () => typeof history !== "undefined" && typeof history.pushState === "function";
  function setLabel(id, key) {
    const el = $(id);
    if (key) el.dataset.i18n = key;
    else delete el.dataset.i18n;
    el.textContent = key ? t(key) : "";
  }
  const verdictLabel = (code, lower = false) => t(`verdict.${code}${lower ? "_lower" : ""}`);
  const langOf = (item) => I18N.supportedLang(item?.source_lang) || I18N.sourceLang;
  const native = (text, lang = I18N.sourceLang) => `<span class="content-text" lang="${lang}">${esc(text)}</span>`;
  const translationMark = ({ pending, failed }) => pending || failed
    ? ` <small class="translation-status" lang="${I18N.uiLang}">${ui(failed ? "tx.failed" : "tx.pending")}</small>`
    : "";
  function content(obj, field) {
    const value = tx(obj, field);
    return value.text ? native(value.text, value.lang) + translationMark(value) : "";
  }
  const quoteText = (text, lang) => t("quote.wrap", { text }, lang);
  const displayedClaim = (c) => c.quote_verified === false ? { ...c, quote: "" } : c;
  function quotation(obj, field = "quote", limit = Infinity) {
    const { original, companion } = quoteParts(obj, field);
    if (!original.text) return "";
    const wrapped = (value) => quoteText(limit === Infinity ? value.text : trim(value.text, limit), value.lang);
    return native(wrapped(original), original.lang)
      + (companion.text ? `<span class="translation-note" lang="${I18N.uiLang}">${ui("quote.translation")}: ${native(wrapped(companion), companion.lang)}</span>`
        : original.lang !== I18N.lang ? translationMark({ pending: obj.translation_pending, failed: obj.translation_failed }) : "");
  }
  const FLAGGED_VERDICT = { contradicted: "contradicted", misleading: "misleading", context: "context" };
  const LANG_COUNTRY = { en: "uk", es: "es", ru: "ru", zh: "cn" };
  function voteCode(v) {
    const s = String(v || "").toLowerCase();
    if (s === "aye") return "aye";
    if (s === "no") return "no";
    return "absent";
  }
  // "split": two sides either side of an aisle. "single": one column, for a briefing or a lone speaker.
  function effectiveLayout(cfg) {
    if (cfg?.layout === "single" || cfg?.layout === "split") return cfg.layout;
    if (cfg?.uk_commons || cfg?.mic) return "split";
    if (["briefing", "monologue", "panel"].includes(cfg?.format)) return "single";
    return "split";
  }
  function benchLabels(cfg) {
    if (!cfg) return [t("benches.gov"), t("benches.opp")];
    if (Array.isArray(cfg?.lane_labels) && cfg.lane_labels.length === 2) return [cfg.lane_labels[0], cfg.lane_labels[1]];
    if (cfg.mic) {
      return stanceLabels();
    }
    if (cfg.uk_commons) return [t("benches.gov"), t("benches.opp")];
    const govParties = (cfg.government_parties || []).filter(Boolean);
    const govSet = new Set(govParties);
    const otherParties = [...new Set([
      ...Object.values(cfg.participant_parties || {}),
      ...(cfg.participants || []).map((p) => p?.party),
    ].filter((p) => p && !govSet.has(p)))];
    const [forLabel, againstLabel] = stanceLabels();
    const left = govParties.length ? govParties.join(" / ") : forLabel;
    const right = otherParties.length ? otherParties.join(" / ") : (govParties.length ? t("benches.opposition") : againstLabel);
    return [left, right];
  }

  const ICON = {
    supported: '<path d="M2.5 6.5l2.3 2.3L9.5 3.8"/>',
    contradicted: '<path d="M3 3l6 6M9 3l-6 6"/>',
    misleading: '<path d="M6 2.2v4.6M6 9.2v.4"/>',
    context: '<path d="M6 5.4v4M6 2.6v.4"/>',
    unverified: '<path d="M4.3 4.3a1.8 1.8 0 113 1.4c-.8.5-1.3.9-1.3 1.8M6 9.4v.3"/>',
    checking: '<path d="M6 1.5a4.5 4.5 0 104.5 4.5"/>',
  };
  const ORDER = ["contradicted", "misleading", "supported", "context", "unverified", "checking"];

  // ------------------------------------------------------------------ state
  let CFG = null, SESSION = null, SESSIONS = [];
  const S = {};
  let tour = null;
  // side-by-side transcript translation: off by default, so nothing is translated until someone asks
  let trSideBySide = false, trTargetLang = null, trRequest = 0, trDownloading = false;
  const trUnavailable = new Set();
  // where the transcript was last left, so a scroll event can tell the reader moving up from new rows arriving
  let trLastScrollTop = 0;
  function blank() {
    Object.assign(S, {
      speakers: new Map(), turns: new Map(), claims: new Map(), checks: new Map(), points: new Map(), pointIds: new Map(),
      topics: new Map(), divisions: new Map(), holder: null, coverage: [], status: null, positions: new Map(),
      caption: { key: null, name: "", side: null, turn: null, words: [], all: [], started: 0, t: 0, at: 0 },
      open: new Set(), more: new Set(), speech: new Set(), topic: null, checkFilter: null, nowTurn: -1, voting: false,
      seenAt: new Map(), took: new Map(), briefing: null, highlightedQuote: null, handoffs: new Map(), nowDivision: null, nowInsight: null, business: null,
      retracted: new Map(), turnTranslations: new Map(),   // turn id -> Map(lang -> translation event)
    });
  }
  blank();
  let CHAPTERS = [];
  // recorded video: speakers whose face was looked for (see videoSpeaking)
  const VID = { busy: new Set(), done: new Set(), tries: new Map(), lastTry: new Map(), quality: new Map(), fingerprints: new Map(), disabled: false };

  // ------------------------------------------------------------------ helpers
  const PARTY = { conservative: "#0063ba", labour: "#d50032", "liberal democrat": "#faa61a", "scottish national": "#e8c400",
    "democratic unionist": "#d46a4c", "plaid cymru": "#005b54", green: "#6ab023", "uk independence": "#70147a",
    "social democratic": "#2aa82c", independent: "#909090", speaker: "#384049" };
  function partyColour(p) {
    if (p?.party_colour && p.party_colour !== "#000000") return p.party_colour;
    const name = (p?.party || "").toLowerCase();
    if (name === "psoe") return "#da2330";
    if (name === "pp") return "#1970aa";
    for (const [k, v] of Object.entries(PARTY)) if (name.includes(k)) return v;
    return "#9aa3ab";
  }
  function shortParty(p) {
    const party = p?.party || p?.org;
    if (!party || party === "Speaker") return "";
    if (party.length > 18 && p.party_abbr) return p.party_abbr;
    return party.replace(" (Co-op)", "");
  }
  function roleOf(p, turn) {
    const side = CFG?.mic ? p?.participantSide : null;
    if (side) {
      if (side === "neutral") return t("mic.moderator");
      return t("mic.arguing", { label: stanceLabels()[side === "for" ? 0 : 1] });
    }
    if (CFG?.uk_commons === false) {
      const raw = p?.role || turn?.role;
      if (raw) {
        const code = String(raw).toLowerCase();
        if (code === "candidate") return t("role.candidate");
        if (code === "moderator") return t("role.moderator");
        return raw;
      }
      return p?.kind === "chair" || turn?.side === "chair" ? t("role.moderator") : "";
    }
    if (p?.kind === "chair" || turn?.side === "chair") return t(p?.holder ? "speaker.chair_named" : "speaker.chair", { holder: p?.holder });
    const feedRole = (p?.role || turn?.role || "").replace(/^The /, "");
    if (feedRole) return feedRole;
    const lead = (p?.posts || [])[0];
    if (lead) return lead.name.split(",")[0];
    return p?.member_id ? t("speaker.backbench") : "";
  }
  function roleLine(p, turn) {
    const role = roleOf(p, turn), party = shortParty(p);
    const name = p?.display_name || p?.name;
    if (party && name && party.toLowerCase() === String(name).toLowerCase()) return role;   // an outlet introducing itself
    if (!party || role.includes(party) || (p?.party_abbr && role.includes(p.party_abbr))) return role;
    return role ? `${party}, ${role}` : party;
  }
  function participantFor(key, name) {
    return CFG?.participants?.find((p) => (key && (p.id === key || keyOf(p.name) === key)) || (name && keyOf(p.display_name) === keyOf(name)));
  }
  function profileFor(key, fallback) {
    const stored = S.speakers.get(key);
    const base = fallback ? { name: fallback.speaker || fallback.name, party: fallback.party, role: fallback.role,
      constituency: fallback.constituency, kind: fallback.side === "chair" ? "chair" : "member" } : null;
    if (CFG?.review_recorded_speakers && isUnknownKey(key)) {
      return { ...base, photo: stored?.photo };
    }
    // a stored profile wins field by field: a photo-only profile keeps the turn's name and party
    const p = stored ? (base ? { ...base, ...stored } : stored) : base;
    const participant = participantFor(key, p?.name);
    return participant ? { ...p, display_name: participant.display_name, surname: participant.surname, participantSide: participant.side,
      role: p?.role ?? participant.role } : p;
  }
  // unidentified speakers: "unknown", or an anonymous voice cluster ("cluster:speaker_2") in open sittings
  const isUnknownKey = (k) => !k || k === "unknown" || String(k).startsWith("cluster:");
  // an anonymous voice that introduced itself (or was called on by name) shows that name; it stays unidentified
  // for the scorecard, the stance groups and the briefing tallies (isUnknownKey)
  function introducedName(p, key) {
    if (!String(key).startsWith("cluster:")) return "";
    if (CFG?.review_recorded_speakers) {
      const label = /^Speaker (\d+)$/.exec(p?.name || "");
      return label ? t("desk.voice_number", {n: label[1]}) : "";
    }
    const stored = S.speakers.get(key);
    return stored?.display_name || stored?.name || (p?.source === "self_intro" ? p.display_name || p.name : "") || "";
  }
  const displayName = (p, key) => isUnknownKey(key)
    ? introducedName(p, key) || t(CFG?.uk_commons === false ? "speaker.unidentified_speaker" : "speaker.unidentified")
    : p?.display_name || p?.name || t("speaker.unknown");
  const surname = (p) => p?.surname || (p?.display_name || p?.name || "").replace(/^(Sir|Dame|Dr|Mr|Mrs|Ms|Lord)\s+/, "").split(/\s+/).pop();
  function initials(p) {
    const name = p?.display_name || p?.name || "?";
    if (I18N.sourceLang === "zh" && I18N.isCjk(name)) return p?.surname || Array.from(name)[0];
    return name.replace(/^(Sir|Dame|Dr|Mr|Mrs|Ms) /, "").split(/\s+/).slice(0, 2).map((w) => Array.from(w)[0]).join("");
  }
  const safeHref = (u) => {
    const s = String(u || "").trim();
    return /^https?:\/\/[^\s<>]+$/i.test(s) ? s : "";
  };
  const sourceHref = (s) => globalThis.DESPATCH_API?.referenceUrl?.(SESSION, s) || safeHref(s.url);
  const safeMediaSrc = (u) => {
    const s = String(u || "").trim();
    return /^(?:https?:\/\/|\/(?![\\/]))[^\s<>]+$/i.test(s) ? s : "";
  };
  function avatar(p, size = "") {
    const photo = safeMediaSrc(p?.photo);
    const img = photo ? `<img src="${esc(photo)}" alt="" loading="lazy">` : `<span class="ini">${esc(initials(p))}</span>`;
    return `<span class="ava ${size}" style="--ring:${partyColour(p)}">${img}</span>`;
  }
  function ukTime(t) {
    if (!CFG) return "--:--:--";
    if (!CFG.uk_commons && !CFG.mic && !CFG.tab_audio) return new Date(Math.max(0, t) * 1000).toISOString().slice(11, 19);
    return fmtTime(Date.parse(CFG.clip_start_utc) + Math.max(0, t) * 1000);
  }
  // Recording length on the player: MM:SS, or H:MM:SS once the recording reaches an hour.
  function fmtDuration(sec, total = sec) {
    const whole = Math.max(0, Math.floor(sec || 0));
    const h = Math.floor(whole / 3600), m = Math.floor((whole % 3600) / 60), s = whole % 60;
    const mmss = String(m).padStart(2, "0") + ":" + String(s).padStart(2, "0");
    return total >= 3600 || h > 0 ? `${h}:${mmss}` : mmss;
  }
  const hhmm = (t) => CFG && !CFG.uk_commons && !CFG.mic && !CFG.tab_audio ? ukTime(t).replace(/^00:/, "") : ukTime(t).slice(0, 5);
  function pointText(c) {
    const point = S.points.get(c.id);
    const short = tx(point, "point");
    const argument = tx(c, "argument");
    // A translated argument is available before its short point in some revisions.
    return short.text && (short.lang === I18N.lang || argument.lang !== I18N.lang)
      ? content(point, "point") : content(c, "argument");
  }
  const pending = (check) => !check?.status || check.status === "checking" || check.final === false;
  const checkable = (c) => c.checkable || c.prechecked;
  function verdictOf(c) {
    if (!checkable(c)) return null;
    const k = S.checks.get(c.id);
    return pending(k) ? "checking" : (ORDER.includes(k.status) ? k.status : "unverified");
  }
  function badge(status, label = verdictLabel(status)) {
    if (!status) return "";
    const cls = status === "checking" ? "checking" : `v-${status}`;
    return `<span class="verdict ${cls}"><svg viewBox="0 0 12 12" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round">${ICON[status]}</svg>${esc(label)}</span>`;
  }
  function sourceBadge(s) {
    let out = "";
    if (s?.source_type === "reference") out += ` <span class="source-badge source-reference">${ui("source.reference")}</span>`;
    if (s?.source_type === "state") out += ` <span class="source-badge source-state">${ui("source.state")}</span>`;
    if (s?.snippet_only) out += ` <span class="source-badge source-snippet">${ui("source.snippet")}</span>`;
    return out;
  }
  function stanceLabels() {
    const [f, a] = CFG?.stance_labels || [];
    return [f && f !== "For" ? f : t("benches.for"), a && a !== "Against" ? a : t("benches.against")];
  }
  // The language of each label: the sitting's own wording is in its source language, the fallbacks in the interface's.
  function stanceLangs() {
    const [f, a] = CFG?.stance_labels || [];
    return [f && f !== "For" ? I18N.sourceLang : null, a && a !== "Against" ? I18N.sourceLang : null];
  }
  function stance(pos) {
    const [f, a] = stanceLabels(), [fLang, aLang] = stanceLangs();
    switch (pos) {
      case "for": return { group: "for", label: f, lang: fLang, lean: false };
      case "against": return { group: "against", label: a, lang: aLang, lean: false };
      case "lean_for": return { group: "for", label: t("stance.leaning_label", { label: f }), lean: true };
      case "lean_against": return { group: "against", label: t("stance.leaning_label", { label: a }), lean: true };
      case "undecided": return { group: "unclear", label: t("stance.undecided"), lean: false };
      default: return null;
    }
  }
  const stanceTag = (st) => `<span class="stance ${st.group}${st.lean ? " lean" : ""}"${st.lang ? ` lang="${esc(st.lang)}"` : ""}>${esc(st.label)}</span>`;
  const turnIndex = (id) => Number(String(id).split("_").pop()) || 0;

  // ------------------------------------------------------------------ timeline
  const floor = $("floor"), links = $("links"), liveRow = $("live-row"), timelineView = $("view-timeline");
  function insertRow(row, t) {
    row.dataset.t = t;
    const rows = [...floor.querySelectorAll(":scope > .row:not(.live-row)")];
    const after = rows.find((r) => Number(r.dataset.t) < t);
    floor.insertBefore(row, after || null);
    $("floor-empty").hidden = true;
  }
  const lane = (side) => (side === "government" ? "gov" : side === "opposition" ? "opp" : "neutral");
  // What goes before and after a card in its row: one column in the single layout; in split, either side of the
  // aisle, with unidentified voices centred across it.
  function rowParts(side, when) {
    if (effectiveLayout(CFG) === "single") return { neutral: false, before: when, after: "" };
    const l = lane(side);
    if (l === "gov") return { neutral: false, before: "", after: when + "<span></span>" };
    if (l === "opp") return { neutral: false, before: "<span></span>" + when, after: "" };
    return { neutral: true, before: when, after: "" };
  }
  function whenBtn(t) { return `<button class="when" type="button" data-seek="${t}" title="${ui("timeline.play_from_here")}">${hhmm(t)}</button>`; }
  function whoHtml(p, key, turn) {
    return `<div class="who">${avatar(p)}<div class="who-text"><span class="who-name">${native(displayName(p, key))}</span><span class="who-role">${esc(roleLine(p, turn))}</span></div></div>`;
  }
  const working = () => `<p class="status" role="status" aria-label="${ui("timeline.working_aria")}"><span class="dots"><i></i><i></i><i></i></span></p><div class="shimmer"></div><div class="shimmer short"></div>`;

  function ensureTurn(turn) {
    let e = S.turns.get(turn.id);
    if (!e) { e = { claims: [], insight: null }; S.turns.set(turn.id, e); }
    e.turn = turn;
    if (e.row) return e;
    // the speaker's card has been waiting on the floor since they stopped: swap it in place, no entrance
    const waited = S.handoffs.has(turn.id);
    dropHandoff(turn.id);
    const row = document.createElement("div");
    row.className = "row";
    row.dataset.turn = turn.id;
    if (turn.side === "chair") {
      row.innerHTML = `<p class="note"><b>${hhmm(turn.t_start)} ${esc(turn.speaker)}</b>${quotation({ quote: turn.text, source_lang: turn.source_lang }, "quote", 150)}</p>`;
    } else {
      const card = document.createElement("article");
      card.className = `card ${lane(turn.side)}${waited ? "" : " enter"}`;
      card.dataset.turn = turn.id;
      if (!waited) card.addEventListener("animationend", () => card.classList.remove("enter"), { once: true });
      const parts = rowParts(turn.side, whenBtn(turn.t_start));
      if (parts.neutral) row.className = "row neutral-row";
      if (parts.before) row.insertAdjacentHTML("beforeend", parts.before);
      row.append(card);
      if (parts.after) row.insertAdjacentHTML("beforeend", parts.after);
      e.card = card;
    }
    e.row = row;
    insertRow(row, turn.t_start);
    if (timelineView.scrollTop < 140) timelineView.scrollTop = 0;
    return e;
  }

  function renderCard(id) {
    const e = S.turns.get(id);
    if (!e?.card) return;
    const t = e.turn, ins = e.insight || {}, p = profileFor(t.speaker_key, t);
    e.card.style.setProperty("--ring", partyColour(p));
    let html = t.continues
      ? `<div class="who">${avatar(p, "sm")}<div class="who-text"><span class="who-name">${native(displayName(p, t.speaker_key))}</span><span class="who-role">${ui("card.continues")}</span></div></div>`
      : whoHtml(p, t.speaker_key, t);
    if (ins.headline) html += `<p class="headline">${content(ins, "headline")}</p>`;
    const reply = ins.responds_to && S.turns.get(ins.responds_to);
    if (reply?.turn && reply.turn.side !== "chair") {
      const who = surname(profileFor(reply.turn.speaker_key, reply.turn));
      if (ins.answer === "direct") html += `<p class="context-line">${ui("card.answering", { who })} <span class="ans direct">${ui("card.ans_direct")}</span></p>`;
      else if (ins.answer === "partial") html += `<p class="context-line">${ui("card.answering", { who })} <span class="ans partial">${ui("card.ans_partial")}</span> ${content(ins, "answer_note")}</p>`;
      else if (ins.answer === "not_addressed") html += `<p class="context-line">${ui("card.answering", { who })} <span class="ans none">${ui("card.ans_none")}</span> ${content(ins, "answer_note")}</p>`;
      else html += `<p class="context-line">${ui("card.replying", { who })}</p>`;
    }
    const st = stance(ins.position);
    if (st && CFG?.question) html += `<p class="context-line">${stanceTag(st)} ${content(ins, "position_reason")}</p>`;

    if (st && CFG?.question && quoteParts(ins, "position_quote").companion.text) {
      html += `<div class="context-line">${quotation(ins, "position_quote")}</div>`;
    }

    const claims = e.claims.map((c) => S.claims.get(c)).filter(Boolean);
    let foot = "";
    if (claims.length) {
      const all = S.more.has(id) || S.topic || claims.length <= 4;
      const keep = all ? new Set(claims.map((c) => c.id))
        : new Set([...claims].sort((a, b) => (checkable(b) - checkable(a)) || 0).slice(0, 4).map((c) => c.id));
      html += `<ul class="points">${claims.filter((c) => keep.has(c.id) || S.open.has(c.id)).map(pointHtml).join("")}</ul>`;
      const hidden = claims.length - keep.size;
      if (hidden > 0) foot += `<button class="more" type="button" data-more>${ui("card.more_points", { n: hidden })}</button>`;
      else if (S.more.has(id) && claims.length > 4) foot += `<button class="more" type="button" data-more>${ui("card.show_fewer")}</button>`;
    } else if (ins.analysis === "done" || ins.analysis === "failed") {
      if (!ins.headline) html += `<p class="status">${ui(ins.analysis === "failed" ? "card.failed" : "card.quiet")}</p>`;
    } else {
      html += working();
    }
    foot += `<button class="speech-toggle" type="button" data-speech>${ui(S.speech.has(id) ? "card.hide_speech" : "card.read_speech")}</button>`;
    html += `<div class="card-foot">${foot}</div>`;
    if (S.speech.has(id)) html += `<p class="speech">${native(t.text, langOf(t))}</p>`;
    e.card.classList.toggle("quiet", !claims.length && !ins.headline && ins.analysis === "done");
    e.card.innerHTML = html;
    applyFilter(e);
    scheduleLinks();
  }

  function pointHtml(c) {
    const open = S.open.has(c.id);
    const v = verdictOf(c);
    let proof = "";
    if (open) {
      const k = S.checks.get(c.id);
      proof += `<div class="proof v-${v && v !== "checking" ? v : "none"}">`;
      if (v && v !== "checking") {
        proof += `<p class="concl">${esc(verdictLabel(v))}. ${content(k, "conclusion") || ui(`meaning.${v}`)}</p>`;
        if (S.took.has(c.id)) proof += `<p class="took">${ui("proof.took", { s: S.took.get(c.id), n: k.sources?.length || 0 })}</p>`;
        if (k.summary && k.summary !== k.conclusion) proof += `<p class="summ">${content(k, "summary")}</p>`;
      } else if (v === "checking") {
        proof += `<p class="concl">${ui("proof.checking_head")}</p><p class="summ">${ui("proof.checking_body")}</p>`;
      } else {
        proof += `<p class="summ">${ui("proof.not_checkable")}</p>`;
      }
      if (k?.sources?.length) {
        proof += `<h4>${ui("proof.source")}</h4>` + k.sources.slice(0, 2).map((s, i) => {
          const href = sourceHref(s);
          const label = esc(s.label || s.url || "");
          const link = href ? `<a href="${esc(href)}" target="_blank" rel="noopener">${label}</a>` : label;
          return `<p class="src">${link}${s.publisher ? `, ${esc(s.publisher)}` : ""}${s.date ? ` (${esc(s.date)})` : ""}${sourceBadge(s)}</p>${s.quote ? `<blockquote>${quotation(k, ["sources", i, "quote"])}</blockquote>` : ""}`;
        }).join("");
      }
      if (c.quote) proof += `<h4>${ui("proof.what_said")}</h4><blockquote>${quotation(c)}</blockquote>`;
      if (c.context?.length) proof += `<h4>${ui("proof.explained")}</h4><dl>${c.context.map((n, i) => `<dt>${native(n.term, langOf(c))}:</dt> <dd>${content(c, ["context", i, "explanation"])}</dd>`).join("")}</dl>`;
      proof += `<h4>${ui("proof.topic")}</h4><p class="src">${content(c, "topic")}</p></div>`;
    }
    return `<li class="pt${open ? " open" : ""}" data-claim="${esc(c.id)}" data-topic="${esc(c.topic_id)}">
      <button class="pt-row" type="button" aria-expanded="${open}"><span class="pt-text">${pointText(c)}</span>${badge(v)}</button>${proof}</li>`;
  }

  floor.addEventListener("click", (ev) => {
    const seek = ev.target.closest("[data-seek]");
    if (seek) { playFrom(Number(seek.dataset.seek)); return; }
    const card = ev.target.closest(".card[data-turn]");
    if (!card) return;
    const id = card.dataset.turn;
    if (ev.target.closest("[data-more]")) { S.more.has(id) ? S.more.delete(id) : S.more.add(id); renderCard(id); return; }
    if (ev.target.closest("[data-speech]")) { S.speech.has(id) ? S.speech.delete(id) : S.speech.add(id); renderCard(id); return; }
    const pt = ev.target.closest(".pt-row");
    if (pt) {
      const cid = pt.closest(".pt").dataset.claim;
      S.open.has(cid) ? S.open.delete(cid) : S.open.add(cid);
      renderCard(id);
    }
  });

  function applyFilter(e) {
    if (!e.card) return;
    let visible = 0;
    e.card.querySelectorAll(".pt").forEach((li) => {
      const on = !S.topic || li.dataset.topic === S.topic;
      li.classList.toggle("off", !on);
      visible += on;
    });
    e.card.classList.toggle("dim", !!S.topic && visible === 0);
  }
  function setTopicFilter(topicId) {
    S.topic = topicId;
    renderTopicFilter();
    for (const id of S.turns.keys()) renderCard(id);
  }
  function renderTopicFilter() {
    const topicId = S.topic;
    const name = topicId && (content(S.topics.get(topicId), "title") || content([...S.claims.values()].find((c) => c.topic_id === topicId), "topic"));
    $("filter").hidden = !topicId;
    $("filter-name").innerHTML = name || "";
  }
  $("filter-clear").onclick = () => setTopicFilter(null);

  // live "speaking now" card on the floor
  let liveTimer = null;
  function renderLiveRow() {
    const c = S.caption;
    if (!c.key || c.side === "chair") { liveRow.hidden = true; liveRow.classList.toggle("neutral-row", false); return; }
    const p = profileFor(c.key, { speaker: c.name, side: c.side });
    const secs = Math.max(0, Math.round(c.t - c.started));
    const clock = `${Math.floor(secs / 60)}:${String(secs % 60).padStart(2, "0")}`;
    const sig = `${c.key}|${c.side}|${p?.photo || ""}|${displayName(p, c.key)}|${roleLine(p, { side: c.side })}|${I18N.lang}|${I18N.uiLang}|${effectiveLayout(CFG)}`;
    if (liveRow.dataset.sig !== sig) {
      const card = `<article class="card ${lane(c.side)} speaking" style="--ring:${partyColour(p)}">
        ${whoHtml(p, c.key, { side: c.side })}
        <p class="status"><span class="wave"><i></i><i></i><i></i><i></i></span><span>${ui("timeline.speaking_for", { clock: "{clock}" }).replace("{clock}", `<span class="live-clock">${clock}</span>`)}</span></p></article>`;
      const parts = rowParts(c.side, `<span class="when">${ui("timeline.now")}</span>`);
      liveRow.innerHTML = parts.before + card + parts.after;
      liveRow.classList.toggle("neutral-row", parts.neutral);
      liveRow.dataset.sig = sig;
    } else {
      const el = liveRow.querySelector(".live-clock");
      if (el) el.textContent = clock;
    }
    liveRow.hidden = false;
    $("floor-empty").hidden = true;
  }

  // When the speaker hands over, falls silent or the audio stops, their live card does not vanish: it stays on
  // the floor, "working out what they said", until the server closes their turn and the real card takes its place.
  // Only for a turn the server has opened (captions carry its id), so a two-word diarization slip leaves no ghost.
  function handOff() {
    clearTimeout(liveTimer);
    const c = S.caption, id = c.turn;
    if (!liveRow.hidden && id && c.side !== "chair" && !S.turns.get(id)?.row && !S.handoffs.has(id)) {
      const p = profileFor(c.key, { speaker: c.name, side: c.side });
      const card = `<article class="card ${lane(c.side)}" style="--ring:${partyColour(p)}">${whoHtml(p, c.key, { side: c.side })}${working()}</article>`;
      const row = document.createElement("div");
      const parts = rowParts(c.side, whenBtn(c.started));
      row.className = parts.neutral ? "row neutral-row" : "row";
      row.innerHTML = parts.before + card + parts.after;
      insertRow(row, c.started);
      // a paused stream closes the turn after 45 s; past two minutes the turn is not coming: give up
      S.handoffs.set(id, { row, timer: setTimeout(() => dropHandoff(id), 120000) });
    }
    liveRow.hidden = true;
    liveRow.classList.toggle("neutral-row", false);
  }
  function dropHandoff(id) {
    const h = S.handoffs.get(id);
    if (!h) return;
    clearTimeout(h.timer);
    h.row.remove();
    S.handoffs.delete(id);
  }

  // reply links across the aisle
  let linksQueued = false;
  function scheduleLinks() { if (!linksQueued) { linksQueued = true; requestAnimationFrame(() => { linksQueued = false; drawLinks(); }); } }
  function drawLinks() {
    if (timelineView.hidden) return;
    if (effectiveLayout(CFG) === "single") { links.innerHTML = ""; return; }
    const box = floor.getBoundingClientRect(), mid = box.width / 2, paths = [];
    links.setAttribute("viewBox", `0 0 ${box.width} ${floor.scrollHeight}`);
    for (const e of S.turns.values()) {
      const target = e.insight?.responds_to && S.turns.get(e.insight.responds_to);
      if (!e.card || !target?.card || e.card.classList.contains("dim")) continue;
      const a = e.card.getBoundingClientRect(), b = target.card.getBoundingClientRect();
      if (!a.height || !b.height) continue;
      const anchor = (card, r) => (card.classList.contains("gov") ? r.right : card.classList.contains("opp") ? r.left : (r.left + r.right) / 2) - box.left;
      const ax = anchor(e.card, a), bx = anchor(target.card, b);
      const ay = a.top - box.top + 26, by = b.top - box.top + 26;
      paths.push(`<path d="M${ax},${ay} C${mid},${ay} ${mid},${by} ${bx},${by}"/>`);
    }
    links.innerHTML = paths.join("");
  }
  window.addEventListener("resize", scheduleLinks);

  // ------------------------------------------------------------------ sidebar: who is speaking
  function speakerStats(key) {
    const turns = [...S.turns.values()].filter((e) => e.turn?.speaker_key === key);
    const claims = turns.flatMap((e) => e.claims.map((c) => S.claims.get(c)).filter(Boolean));
    const verdicts = {};
    claims.forEach((c) => { const v = verdictOf(c); if (v) verdicts[v] = (verdicts[v] || 0) + 1; });
    const last = turns.filter((e) => e.insight?.headline).sort((a, b) => b.turn.t_start - a.turn.t_start)[0];
    const dodged = turns.filter((e) => ["partial", "not_addressed"].includes(e.insight?.answer)).length;
    const byTopic = new Map();
    for (const claim of claims) {
      const id = claim.topic_id || claim.topic;
      if (!byTopic.has(id)) byTopic.set(id, claim);
    }
    const topics = [...byTopic.values()].slice(0, 3);
    return { speeches: turns.length, points: claims.length, verdicts, last, dodged, topics };
  }
  function renderHolder() {
    const h = S.holder;
    if (!h) {
      const key = CFG?.mic ? "speaker.empty_mic" : CFG?.uk_commons === false ? "speaker.empty_video" : "speaker.empty_commons";
      $("holder").innerHTML = CFG?.uk_commons === false && !CFG.mic ? ui(key) : `<p class="empty">${ui(key)}</p>`;
      $("holder").dataset.html = "";
      return;
    }
    const p = profileFor(h.key, { speaker: h.name, side: h.kind === "chair" ? "chair" : null, role: h.role, party: h.party, constituency: h.constituency });
    const chair = h.kind === "chair";
    const pos = S.positions.get(h.key);
    const st = pos && stance(pos.position);
    const years = p?.mp_since ? t("speaker.mp_since", { year: p.mp_since.slice(0, 4) }) : "";
    const meta = CFG?.mic ? t("speaker.recognised_voice") : [shortParty(p) || (p?.party !== "Speaker" ? p?.party : ""), p?.constituency, years].filter(Boolean).join(" · ");
    const rows = [];
    const e = p?.election;
    if (e && !chair) rows.push([t("speaker.dt_seat"), `${esc(e.result || "")}${e.title ? `, ${esc(e.title.replace(" General Election", ""))}` : ""}. ${ui("speaker.majority", { n: Number(e.majority) })}${e.majority_pct ? ` (${e.majority_pct}%)` : ""}${e.majority_pct && e.majority_pct < 10 ? ` <span class="tag">${ui("speaker.marginal")}</span>` : ""}`]);
    const s2 = speakerStats(h.key);
    if (!chair && s2.speeches) {
      const v = s2.verdicts;
      const vv = ["supported", "contradicted", "misleading", "context"].filter((k) => v[k]).map((k) => `<span class="mini v-${k}">${fmtNumber(v[k])} ${esc(verdictLabel(k, true))}</span>`).join(" ");
      rows.push([t("speaker.dt_today"), `${ui("count.speeches", { n: s2.speeches })}, ${ui("count.points", { n: s2.points })}${s2.dodged ? `, ${ui("count.dodged", { n: s2.dodged })}` : ""}${vv ? `<br>${vv}` : ""}`]);
    }
    if (st && CFG?.question) rows.push([t("speaker.dt_position"), `${stanceTag(st)} ${content(pos, "position_reason")}`]);
    if (s2.last) rows.push([t("speaker.dt_latest"), content(s2.last.insight, "headline")]);
    const hasVotes = (p?.recent_votes || []).length > 0;
    if (s2.topics.length && rows.length < 4) rows.push([t("speaker.dt_on"), s2.topics.map((c) => content(c, "topic")).join(", ")]);
    const extraPosts = (p?.posts || []).slice(1, 3).map((x) => x.name.split(",")[0]);
    if (extraPosts.length && !chair && !hasVotes && rows.length < 5) rows.push([t("speaker.dt_also"), esc(extraPosts.join("; "))]);
    if (p?.committees?.length && !chair && !hasVotes && rows.length < 5) rows.push([t("speaker.dt_committees"), esc(p.committees.slice(0, 2).join("; "))]);
    const votes = (p?.recent_votes || []).slice(0, rows.length > 3 ? 0 : rows.length > 2 ? 2 : 3).map((v) => {
      const code = voteCode(v.vote);
      const cls = code === "aye" ? "aye" : code === "no" ? "no" : "dnv";
      return `<li><span class="d">${fmtDate(v.date, { day: "numeric", month: "short", timeZone: "UTC" })}</span><span class="t" title="${esc(v.title)}">${esc(cleanTitle(v.title))}</span><span class="vote ${cls}">${ui(`recent_vote.${code}`)}</span></li>`;
    }).join("");
    const html = `
      <div class="ns-top">${avatar(p, "lg")}
        <div class="ns-id"><span class="ns-label">${ui("speaker.since", { time: hhmm(h.t) })}</span>
          <span class="ns-name">${native(displayName(p, h.key))}</span>
          <span class="ns-role">${esc(roleOf(p, { role: h.role, side: chair ? "chair" : null }))}</span>
          <span class="ns-meta"><span class="dot" style="--c:${partyColour(p)}"></span>${esc(meta)}</span></div></div>
      ${rows.length ? `<dl class="ns-facts">${rows.map(([k, v]) => `<dt>${esc(k)}</dt><dd>${v}</dd>`).join("")}</dl>` : ""}
      ${votes ? `<p class="ns-sub">${ui("speaker.recent_votes")}</p><ul class="ns-votes">${votes}</ul>` : ""}`;
    if ($("holder").dataset.html === html) return;      // unchanged: keep the photo still
    $("holder").dataset.html = html;
    $("holder").innerHTML = html;
  }
  function cleanTitle(t) {
    return (t || "").replace(/\(Section 13\(1\)\(b\) of the European Union \(Withdrawal\) Act 2018\)/, "").replace(/\s+/g, " ").trim();
  }

  // the question before the House: every speaker, classified live
  function positions() {
    const out = new Map();
    const ordered = [...S.turns.values()].filter((e) => e.insight && e.turn).sort((a, b) => turnIndex(a.turn.id) - turnIndex(b.turn.id));
    for (const e of ordered) {
      const ins = e.insight;
      if (isUnknownKey(e.turn.speaker_key)) continue;
      if (ins.position && !["unclear", "not_stated"].includes(ins.position)) {
        out.set(e.turn.speaker_key, ins);
      }
    }
    return out;
  }
  function renderScorecard() {
    // sittings without a motion (PMQs, statements): who spoke, who answered, whose facts held up
    const by = new Map();
    for (const e of S.turns.values()) {
      const t = e.turn;
      if (!t || t.side === "chair" || isUnknownKey(t.speaker_key)) continue;
      const r = by.get(t.speaker_key) || { key: t.speaker_key, turn: t, speeches: 0, words: 0, ans: {}, v: {} };
      r.speeches++; r.words += tokenCount(t.text);
      if (["direct", "partial", "not_addressed"].includes(e.insight?.answer)) r.ans[e.insight.answer] = (r.ans[e.insight.answer] || 0) + 1;
      e.claims.map((c) => S.claims.get(c)).filter(Boolean).forEach((c) => { const v = verdictOf(c); if (v && v !== "checking" && v !== "unverified") r.v[v] = (r.v[v] || 0) + 1; });
      by.set(t.speaker_key, r);
    }
    const rows = [...by.values()].sort((a, b) => b.words - a.words).slice(0, 6);
    $("q-text").textContent = t("scorecard.title");
    $("q-text").removeAttribute("lang");
    $("groups").innerHTML = rows.length ? `<ul class="score">${rows.map((r) => {
      const p = profileFor(r.key, r.turn);
      const ans = r.ans.direct || r.ans.partial || r.ans.not_addressed
        ? `<span>${ui("scorecard.answers")} <b class="ok">${ui("scorecard.direct", { n: r.ans.direct || 0 })}</b>, <b class="part">${ui("scorecard.partial", { n: r.ans.partial || 0 })}</b>, <b class="no">${ui("scorecard.dodged", { n: r.ans.not_addressed || 0 })}</b></span>` : "";
      const vs = ["supported", "contradicted", "misleading", "context"].filter((k) => r.v[k]).map((k) => `<span class="mini v-${k}">${fmtNumber(r.v[k])} ${esc(verdictLabel(k, true))}</span>`).join(" ");
      return `<li>${avatar(p, "sm")}<div><b>${native(displayName(p, r.key))}</b> <span class="muted">${ui("count.speeches", { n: r.speeches })}</span>${ans}${vs ? `<span>${ui("scorecard.checks")} ${vs}</span>` : ""}</div></li>`;
    }).join("")}</ul>`
      : `<p class="q-note">${ui("scorecard.empty")}</p>`;
  }
  function renderQuestion() {
    S.positions = positions();
    if (!CFG?.question) { $("question").hidden = false; renderScorecard(); return; }
    $("question").hidden = false;
    $("q-text").textContent = CFG.question;
    $("q-text").lang = I18N.sourceLang;
    const speakers = new Map();
    for (const e of S.turns.values()) {
      const t = e.turn;
      if (t && t.side !== "chair" && !isUnknownKey(t.speaker_key)) speakers.set(t.speaker_key, t);
    }
    const groups = { for: [], against: [], unclear: [] };
    for (const [k, t] of speakers) {
      const pos = S.positions.get(k), st = pos && stance(pos.position);
      groups[st ? st.group : "unclear"].push({ k, t, pos, st });
    }
    const [fl, al] = stanceLabels();
    const face = ({ k, t, pos, st }) => {
      const p = profileFor(k, t);
      const tip = pos ? tx(pos, "position_reason").text + (pos.position_quote ? ` ${quoteText(pos.position_quote, langOf(pos))}` : "") : I18N.t("stance.tip_empty");
      return `<span class="face${st?.lean ? " lean" : ""}" title="${esc(tip)}">${avatar(p, "sm")}${native(surname(p))}${st?.lean ? ` <em>${ui("stance.leaning_tag")}</em>` : ""}</span>`;
    };
    const [fLang, aLang] = stanceLangs();
    const block = (cls, label, list, lang) => `<div class="group ${cls}"><span class="g-label"${lang ? ` lang="${esc(lang)}"` : ""}>${esc(label)}</span><div class="faces">${list.length ? list.map(face).join("") : `<span class="none">${ui("stance.nobody")}</span>`}</div></div>`;
    $("groups").innerHTML = block("for", fl, groups.for, fLang) + block("against", al, groups.against, aLang) +
      (groups.unclear.length ? block("unclear", t("stance.unclear"), groups.unclear) : "") +
      `<p class="q-note">${ui("stance.note")}</p>`;
    const results = [...S.divisions.values()].filter((d) => d.status === "result");
    const main = results.filter((d) => d.is_main).pop() || (results.length === 1 ? results[0] : null);
    if (main) renderResult(main);
  }
  function renderResult(d) {
    const total = (d.ayes || 0) + (d.noes || 0) || 1;
    let matched = 0, compared = 0;
    const rows = Object.entries(d.votes || {}).filter(([k]) => S.positions.has(k)).map(([k, rawVote]) => {
      const vote = voteCode(rawVote);
      const pos = S.positions.get(k).position;
      const expected = pos.endsWith("for") ? "aye" : pos.endsWith("against") ? "no" : null;
      const counted = expected && vote !== "absent";
      if (counted) { compared++; if (expected === vote) matched++; }
      const p = profileFor(k);
      const cls = vote === "aye" ? "aye" : vote === "no" ? "no" : "dnv";
      return `<li>${avatar(p, "sm")}<span>${native(displayName(p || { name: k }, k))}</span><span class="vote ${cls}">${ui(`vote.${vote}`)}</span>${counted ? (expected === vote ? `<span class="ok">${ui("result.as_read")}</span>` : `<span class="miss">${ui("result.not_as_read")}</span>`) : ""}</li>`;
    }).join("");
    $("result").hidden = false;
    $("result").innerHTML = `
      <p class="r-head">${ui(d.ayes > d.noes ? "result.approved_by" : "result.rejected_by", { n: Math.abs(d.ayes - d.noes) })}</p>
      <div class="r-bar"><i class="ay" style="width:${(d.ayes / total) * 100}%"></i><i class="no" style="width:${(d.noes / total) * 100}%"></i></div>
      <p class="r-nums"><span>${ui("result.ayes", { n: d.ayes })}</span><span>${ui("result.noes", { n: d.noes })}</span></p>
      ${compared ? `<p class="r-match">${ui("result.matched", { matched, compared })}</p><ul class="r-list">${rows}</ul>` : ""}
      ${safeHref(d.source) ? `<p class="r-src"><a href="${esc(safeHref(d.source))}" target="_blank" rel="noopener">${ui("result.division_link", { n: d.number })}</a></p>` : ""}`;
  }

  // ------------------------------------------------------------------ right now
  function renderNow() {
    const el = $("now-text");
    const division = S.nowDivision;
    const ins = S.turns.get(S.nowInsight)?.insight;
    let html = CFG && !CFG.mic && !CFG.uk_commons ? ui("rightnow.idle_non_commons") : t("rightnow.idle_html");
    let kind = "";
    if (division?.status === "voting") {
      html = ui("rightnow.division_voting");
      kind = "division";
    } else if (division) {
      html = ui("rightnow.division_result", { title: cleanTitle(division.title), ayes: division.ayes, noes: division.noes,
        outcome: t(division.ayes > division.noes ? "result.approved" : "result.rejected") });
      kind = "result";
    } else if (ins?.now) {
      html = content(ins, "now");
    }
    if (el.innerHTML === html) return;
    el.classList.remove("swap"); void el.offsetWidth; el.classList.add("swap");
    el.innerHTML = html;
    $("rightnow").dataset.kind = kind;
  }

  // ------------------------------------------------------------------ topics view
  function renderTopics() {
    const byTopic = new Map();
    for (const c of S.claims.values()) {
      const t = byTopic.get(c.topic_id) || { id: c.topic_id, claims: [] };
      t.claims.push(c);
      byTopic.set(c.topic_id, t);
    }
    const list = [...byTopic.values()].sort((a, b) => b.claims.length - a.claims.length);
    $("n-topics").textContent = list.length ? fmtNumber(list.length) : "";
    $("topics-empty").hidden = list.length > 0;
    $("topics").innerHTML = list.map((t) => {
      const brief = S.topics.get(t.id);
      const flagged = t.claims.filter((c) => ["contradicted", "misleading"].includes(verdictOf(c))).length;
      const foot = `<footer><span>${ui("count.points", { n: t.claims.length })}${flagged ? ui("topics.flagged_suffix", { n: flagged }) : ""}</span><button type="button" data-topic="${esc(t.id)}">${ui("topics.show_timeline")}</button></footer>`;
      if (brief) {
        const [forLabel, againstLabel] = stanceLabels();
        const sides = (brief.sides || []).map((s, i) => {
          const id = s.speaker_id || s.speaker_key;
          const key = S.speakers.has(id) ? id : keyOf(s.speaker);
          const p = profileFor(key, { speaker: s.speaker });
          const label = s.stance === "for" ? forLabel : s.stance === "against" ? againstLabel : s.stance === "asking" ? I18N.t("stance.asking") : "";
          return `<li>${avatar(p, "sm")}<div><span class="nm">${native(displayName(p, key))}${label ? ` <span class="stance ${s.stance === "for" ? "for" : s.stance === "against" ? "against" : "undecided"}">${esc(label)}</span>` : ""}</span><p>${content(brief, ["sides", i, "says"])}</p></div></li>`;
        }).join("");
        return `<article class="topic"><h3>${content(brief, "title") || content(brief, "label") || content(t.claims[0], "topic")}</h3><p class="what">${content(brief, "what_it_is")}</p>
          <p class="arg">${content(brief, "the_argument")}</p><ul class="sides">${sides}</ul>
          ${brief.where_it_stands ? `<p class="stand"><b>${ui("topics.where_stands")}</b> ${content(brief, "where_it_stands")}</p>` : ""}${foot}</article>`;
      }
      const bySpeaker = new Map();
      for (const c of t.claims) bySpeaker.set(c.speaker_key || keyOf(c.speaker), c);
      const sides = [...bySpeaker].map(([key, c]) => {
        const p = profileFor(key, c);
        return `<li>${avatar(p, "sm")}<div><span class="nm">${native(displayName(p, key))}</span><p>${pointText(c)}</p></div></li>`;
      }).join("");
      return `<article class="topic pending"><h3>${content(t.claims[0], "topic")}</h3><p class="what">${ui("topics.pending")}</p><ul class="sides">${sides}</ul>${foot}</article>`;
    }).join("");
  }
  $("topics").addEventListener("click", (ev) => {
    const b = ev.target.closest("[data-topic]");
    if (!b) return;
    setTopicFilter(b.dataset.topic);
    showView("timeline");
  });

  // ------------------------------------------------------------------ fact-checks view
  function renderChecks() {
    const items = [...S.claims.values()].filter(checkable).map((c) => ({ c, v: verdictOf(c) }));
    const counts = Object.fromEntries(ORDER.map((s) => [s, 0]));
    items.forEach((i) => counts[i.v]++);
    renderCheckCount();
    $("checks-empty").hidden = items.length > 0;
    $("check-summary").innerHTML = items.length ? ORDER.filter((s) => counts[s]).map((s) =>
      `<button type="button" data-filter="${s}" aria-pressed="${S.checkFilter === s}" class="v-${s}"><i></i>${fmtNumber(counts[s])} ${esc(verdictLabel(s))}</button>`).join("") : "";
    const shown = items.filter((i) => !S.checkFilter || i.v === S.checkFilter)
      .sort((a, b) => ORDER.indexOf(a.v) - ORDER.indexOf(b.v) || b.c.t_audio - a.c.t_audio);
    $("checks").innerHTML = shown.map(({ c, v }) => {
      const k = S.checks.get(c.id);
      const src = k?.sources?.length ? k.sources.slice(0, 2).map((s, i) => {
        const href = sourceHref(s);
        const label = esc(s.label || s.url || "");
        const link = href ? `<a href="${esc(href)}" target="_blank" rel="noopener">${label}</a>` : label;
        return `<div class="fc-src">${ui("checks.source_prefix")} ${link}${sourceBadge(s)}${s.quote ? `<blockquote>${quotation(k, ["sources", i, "quote"])}</blockquote>` : ""}</div>`;
      }).join("") : "";
      const concl = v === "checking" ? ui("checks.searching") : (content(k, "conclusion") || ui(`meaning.${v}`)) +
        (k?.summary && k.summary !== k.conclusion ? ` ${content(k, "summary")}` : "");
      const canVerify = v === "unverified" || k?.on_demand_ready || k?.budget_capped;
      const verifyBtn = !readOnly && canVerify
        ? `<button class="fc-verify" type="button" data-verify-claim="${esc(c.id)}">${ui("checks.verify_now")}</button>`
        : "";
      return `<article class="fc">${badge(v)}<div><p class="fc-who">${native(displayName(profileFor(c.speaker_key, c), c.speaker_key))}, ${hhmm(c.t_audio)}</p>
        <p class="fc-claim">${pointText(c)}</p><p class="fc-concl">${concl}</p>
        ${c.quote ? `<p class="fc-said">${quotation(c, "quote", 220)}</p>` : ""}${src}
        <div class="fc-actions">${verifyBtn}<button class="fc-go" type="button" data-claim="${esc(c.id)}">${ui("checks.see_timeline")}</button></div></div></article>`;
    }).join("");
  }
  $("check-summary").addEventListener("click", (ev) => {
    const b = ev.target.closest("[data-filter]");
    if (!b) return;
    S.checkFilter = S.checkFilter === b.dataset.filter ? null : b.dataset.filter;
    renderChecks();
  });
  $("checks").addEventListener("click", async (ev) => {
    const vBtn = ev.target.closest("[data-verify-claim]");
    if (vBtn) {
      const cid = vBtn.dataset.verifyClaim;
      vBtn.disabled = true;
      vBtn.textContent = t("checks.verify_queued");
      const api = globalThis.DESPATCH_API;
      const res = api?.verifyClaim
        ? await api.verifyClaim(SESSION, cid).catch(() => null)
        : await fetch(`/live/claims/${encodeURIComponent(cid)}/verify?session=${encodeURIComponent(SESSION)}`, { method: "POST" }).then((r) => ({ ok: r.ok })).catch(() => null);
      if (!res?.ok) {
        vBtn.disabled = false;
        vBtn.textContent = t("checks.verify_now");
        toast(ui("checks.verify_failed"), "alert");
      }
      return;
    }
    const b = ev.target.closest("[data-claim]");
    if (!b) return;
    const c = S.claims.get(b.dataset.claim);
    if (!c) return;
    S.open.add(c.id);
    setTopicFilter(null);
    showView("timeline");
    renderCard(c.turn_id);
    S.turns.get(c.turn_id)?.card?.scrollIntoView({ block: "center", behavior: "smooth" });
  });

  // ------------------------------------------------------------------ transcript view
  const trLangs = () => I18N.SUPPORTED.filter((code) => code !== I18N.sourceLang);
  function renderTranscriptControls() {
    const select = $("tr-lang");
    if (!select || !CFG) return;
    const langs = trLangs();
    if (!langs.includes(trTargetLang)) {
      trTargetLang = I18N.uiLang !== I18N.sourceLang ? I18N.uiLang : (I18N.sourceLang === "en" ? "es" : "en");
      if (!langs.includes(trTargetLang)) trTargetLang = langs[0];
    }
    select.innerHTML = langs.map((code) => `<option value="${code}"${code === trTargetLang ? " selected" : ""}>${esc(I18N.langName(code))}</option>`).join("");
    select.value = trTargetLang;
    const toggle = $("tr-side-by-side");
    if (toggle) toggle.checked = trSideBySide;
    syncExportButton();
  }
  function syncExportButton() {
    const btn = $("tr-export-btn");
    if (btn) btn.disabled = trDownloading || ![...S.turns.values()].some((e) => e.turn);
  }
  function setTrStatus(text) {
    const el = $("tr-status");
    if (el) el.textContent = text || "";
  }
  // Exact (revision, source_hash) match; turns from older logs carry no stamp and match by id.
  function turnTxMatches(turn, ev, lang) {
    if (!turn || !ev || I18N.normalizeLang(ev.lang, "") !== I18N.normalizeLang(lang, "")) return false;
    if (turn.revision != null && turn.source_hash) return translationMatches(turn, ev, lang);
    return ev.id === turn.id;
  }
  function storeTurnTranslation(ev) {
    const lang = I18N.normalizeLang(ev?.lang, "");
    if (!ev?.id || !lang) return false;
    const turn = S.turns.get(ev.id)?.turn;
    if (turn && !turnTxMatches(turn, ev, lang)) return false;
    let byLang = S.turnTranslations.get(ev.id);
    if (!byLang) S.turnTranslations.set(ev.id, byLang = new Map());
    if (byLang.get(lang)?.revision > ev.revision) return false;
    byLang.set(lang, ev);
    return true;
  }
  function turnTranslation(turn, lang) {
    const ev = S.turnTranslations.get(turn.id)?.get(lang);
    return turnTxMatches(turn, ev, lang) ? ev : null;
  }
  const needsTurnTranslation = (turn, lang) => Boolean(String(turn?.text || "").trim()) && langOf(turn) !== lang;
  function translatedCell(turn) {
    const lang = trTargetLang;
    if (!needsTurnTranslation(turn, lang)) return `<p class="tr-text tr-translation content-text" lang="${langOf(turn)}">${esc(turn.text)}</p>`;
    const ev = turnTranslation(turn, lang);
    const text = ev?.status !== "failed" && ev?.fields?.text;
    if (text) return `<p class="tr-text tr-translation content-text" lang="${lang}">${esc(text)}</p>`;
    const key = ev?.status === "failed" || trUnavailable.has(lang) ? "tx.failed" : "tx.pending";
    return `<p class="tr-text tr-muted" lang="${I18N.uiLang}">${ui(key)}</p>`;
  }
  function renderTranscript() {
    const view = $("view-transcript");
    const savedTop = view.scrollTop || 0;
    const atBottom = Math.max(0, (view.scrollHeight || 0) - (view.clientHeight || 0)) - savedTop <= 80;
    const sideBySide = trSideBySide && trTargetLang && trTargetLang !== I18N.sourceLang;
    const rows = [...S.turns.values()].filter((e) => e.turn).sort((a, b) => a.turn.t_start - b.turn.t_start).map((e) => {
      const t = e.turn, p = profileFor(t.speaker_key, t);
      let words = esc(t.text);
      const quote = quoteRun?.c?.turn_id === t.id ? quoteRun.words : tour?.claim?.quote;
      const at = quote ? t.text.toLowerCase().indexOf(quote.toLowerCase()) : -1;
      if (at >= 0) {
        words = esc(t.text.slice(0, at)) + "<mark>" + esc(t.text.slice(at, at + quote.length)) + "</mark>" + esc(t.text.slice(at + quote.length));
      }
      const selected = S.highlightedQuote;
      if (!quote && selected?.turn_id === t.id && matchesTurn(selected)) {
        const chars = Array.from(t.text);
        words = esc(chars.slice(0, selected.start).join("")) + "<mark>" + esc(selected.quote)
          + "</mark>" + esc(chars.slice(selected.end).join(""));
      }
      const original = `<p class="tr-text content-text" lang="${langOf(t)}">${words}</p>`;
      return `<div class="tr" data-turn="${esc(t.id)}"><button class="when" type="button" data-seek="${t.t_start}" title="${ui("timeline.play_from_here")}">${hhmm(t.t_start)}</button>
        <div><p class="tr-who">${native(displayName(p, t.speaker_key))} <span class="tr-role">${esc(roleLine(p, t))}</span></p>${
          sideBySide ? `<div class="tr-cols">${original}${translatedCell(t)}</div>` : original}</div></div>`;
    });
    const c = S.caption;
    if (c.key && c.all.length && Date.now() - c.at < 8000) {
      const p = profileFor(c.key, { speaker: c.name, side: c.side });
      // the open turn is never translated word by word: its translation arrives when the turn closes
      const words = `<p class="tr-text">${native(joinCaptions(c.all))}</p>`;
      rows.push(`<div class="tr live"><span class="when">${ui("timeline.now")}</span><div><p class="tr-who">${native(displayName(p, c.key))}</p>${
        sideBySide ? `<div class="tr-cols">${words}<p class="tr-text tr-muted" lang="${I18N.uiLang}">${ui("transcript.wait_turn")}</p></div>` : words}</div></div>`);
    }
    if (sideBySide && rows.length) {
      rows.unshift(`<div class="tr tr-head" aria-hidden="true"><span></span><div class="tr-cols"><p class="tr-col-head">${esc(I18N.langName(I18N.sourceLang))}</p><p class="tr-col-head">${esc(I18N.langName(trTargetLang))}</p></div></div>`);
    }
    const box = $("transcript");
    box.classList?.toggle("side-by-side", Boolean(sideBySide));
    box.innerHTML = rows.join("") || `<p class="empty center">${ui("transcript.empty")}</p>`;
    syncExportButton();
    // live captions never pull a reader back down: only a pinned view at the bottom follows new rows
    if (!tour && $("follow").checked && atBottom) { view.scrollTop = view.scrollHeight; trLastScrollTop = view.scrollTop || 0; }
    else if (!tour) { view.scrollTop = savedTop; trLastScrollTop = view.scrollTop || 0; }
  }
  // the first upward scroll unpins "Follow live"; scrolling back to the bottom pins it again.
  // Rows added or removed below never count as the reader moving up: they leave scrollTop where it was,
  // or clamp it down to the very bottom (dist 0), and every programmatic move records trLastScrollTop first.
  $("view-transcript").addEventListener("scroll", () => {
    const view = $("view-transcript");
    if (view.hidden || tour) return;
    const top = view.scrollTop || 0;
    const dist = Math.max(0, (view.scrollHeight || 0) - top - (view.clientHeight || 0));
    if (top < trLastScrollTop - 2 && dist > 8) $("follow").checked = false;
    else if (top > trLastScrollTop + 2 && dist <= 16) $("follow").checked = true;
    trLastScrollTop = top;
  }, { passive: true });
  $("follow").onchange = () => {
    if (!$("follow").checked) return;
    const view = $("view-transcript");
    view.scrollTop = view.scrollHeight;
    trLastScrollTop = view.scrollTop || 0;
  };
  $("transcript").addEventListener("click", (ev) => { const s = ev.target.closest("[data-seek]"); if (s) playFrom(Number(s.dataset.seek)); });

  const transcriptUrl = (endpoint, lang) => `/live/transcript/${endpoint}?${new URLSearchParams({ session: SESSION, lang })}`;
  // Fetch (or produce) translations for every closed turn that lacks one. Cached turns cost nothing.
  async function ensureTurnTranslations(lang = trTargetLang) {
    if (!SESSION || !lang || lang === I18N.sourceLang) return true;
    const missing = [...S.turns.values()].map((e) => e.turn)
      .filter((turn) => needsTurnTranslation(turn, lang) && !turnTranslation(turn, lang));
    if (!missing.length) return true;
    const request = ++trRequest;
    const current = () => request === trRequest && lang === trTargetLang;
    setTrStatus(t("transcript.translating"));
    let ok = false;
    try {
      const res = readOnly ? await fetch(transcriptUrl("translations", lang)) : await fetch(transcriptUrl("translate", lang), {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ turn_ids: missing.map((turn) => turn.id) }),
      });
      let data = await res.json();
      if (res.status === 503) {
        trUnavailable.add(lang);
        // what is already cached still shows
        const cached = await fetch(transcriptUrl("translations", lang));
        data = cached.ok ? await cached.json() : {};
      } else if (res.ok) {
        trUnavailable.delete(lang);
        ok = !data.missing?.length;
      }
      for (const ev of Object.values(data?.translations || {})) storeTurnTranslation(ev);
      if (current()) {
        setTrStatus(res.status === 503 || (readOnly && data.missing?.length) ? t("transcript.unavailable")
          : !res.ok ? t("tx.failed") : data.failed?.length ? t("transcript.some_failed") : "");
      }
    } catch {
      if (current()) setTrStatus(t("tx.failed"));
    }
    if (current() && trSideBySide) renderTranscript();
    return ok;
  }
  function setSideBySide(on) {
    trSideBySide = Boolean(on);
    if (!trSideBySide) { trRequest++; setTrStatus(""); }
    if (!CFG) return;
    listen();      // with turn_lang the server translates each new turn as it closes; without, it stops
    if (trSideBySide) ensureTurnTranslations(trTargetLang);
    renderTranscript();
  }
  $("tr-side-by-side").onchange = () => setSideBySide($("tr-side-by-side").checked);
  $("tr-lang").onchange = () => {
    trTargetLang = $("tr-lang").value;
    if (trSideBySide) setSideBySide(true);
  };
  async function downloadTranscript() {
    if (!SESSION || trDownloading) return;
    const mode = $("tr-export-mode").value || "original", format = $("tr-export-format").value || "txt";
    const lang = trTargetLang || I18N.sourceLang;
    trDownloading = true;
    syncExportButton();
    setTrStatus(t("transcript.downloading"));
    try {
      if (mode !== "original" && lang !== I18N.sourceLang) await ensureTurnTranslations(lang);
      const res = await fetch(`/live/transcript/export?${new URLSearchParams({ session: SESSION, format, mode, lang })}`);
      if (!res.ok) throw new Error(res.status === 503 ? "unavailable" : String(res.status));
      const blob = await res.blob();
      const disposition = res.headers?.get?.("Content-Disposition") || "";
      const name = /filename="?([^";]+)"?/i.exec(disposition)?.[1] || `${SESSION}-transcript.${format}`;
      const href = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = href;
      a.download = name;
      a.hidden = true;
      document.body.append(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(href), 1000);
      setTrStatus("");
    } catch (err) {
      setTrStatus(t(err?.message === "unavailable" ? "transcript.unavailable" : "transcript.download_failed"));
    } finally {
      trDownloading = false;
      syncExportButton();
    }
  }
  $("tr-export-btn").onclick = () => downloadTranscript();

  // ------------------------------------------------------------------ briefing
  let briefingRequest = 0, statusTimer = null;
  // Coalesce updates while a briefing is visible. Checking its status never invokes a model.
  async function refreshBriefingStatus() {
    const saved = S.briefing;
    if (!saved?.version_id) return true;
    const response = await fetch(liveUrl("briefing/status"), { cache: "no-store" }).catch(() => null);
    const status = response?.ok && response.status !== 204 ? await response.json().catch(() => null) : null;
    if (S.briefing !== saved) return false;
    const current = status?.version_id === saved.version_id ? status : { stale: true };
    if (saved.stale !== current.stale || saved.pending_checks !== current.pending_checks) {
      S.briefing = { ...saved, ...current };
      renderBriefing();
    }
    return !current.stale;
  }
  function scheduleBriefingStatus() {
    if (!S.briefing?.version_id || $("view-briefing").hidden || statusTimer !== null) return;
    statusTimer = setTimeout(() => {
      statusTimer = null;
      if (!$("view-briefing").hidden) refreshBriefingStatus();
    }, 600);
  }
  async function writeBriefing({ auto = false, force = false, background = false } = {}) {
    if (readOnly) return;
    const request = ++briefingRequest;
    const lang = I18N.lang;
    const btn = $("brief-btn") || $("brief-again");
    if (!background) {
      if (btn) btn.disabled = true;
      if ($("brief-status")) $("brief-status").textContent = t("brief.writing");
    }
    if (auto) toast(`<b>${ui("brief.toast_writing_h")}</b><span>${ui("brief.toast_writing_p")}</span>`, "info");
    try {
      const option = background ? "&existing_only=true" : force ? "&force=true" : "";
      const res = await fetch(liveUrl("briefing") + option, { method: "POST" });
      if (res.status === 204) return;
      const data = await res.json();
      if (request !== briefingRequest || lang !== I18N.lang) return;
      if (!res.ok) {
        if (!background && $("brief-status")) $("brief-status").textContent = t(res.status === 400 ? "brief.not_enough" : "brief.failed");
        return;
      }
      if (S.briefing?.revision > data.revision) return;
      putBriefing(data);
      if (auto) toast(`<b>${ui("brief.toast_ready_h")}</b><span>${content(data, "headline")}</span>`, "info", () => showView("briefing"));
    } catch {
      if (!background && request === briefingRequest && $("brief-status")) $("brief-status").textContent = t("brief.failed");
    } finally {
      if (btn && request === briefingRequest) btn.disabled = false;
    }
  }

  const eventDay = (s) => "event_date" in s ? s.event_date : s.date;
  // A live correction may arrive while the briefing is open. Offsets count Unicode code points.
  function matchesTurn(q) {
    const turn = S.turns.get(q.turn_id)?.turn;
    if (!turn || (turn.speaker_key ?? null) !== q.speaker_key || langOf(turn) !== q.source_lang) return false;
    const name = isUnknownKey(q.speaker_key) && !CFG.review_recorded_speakers
      ? S.speakers.get(q.speaker_key)?.name || turn.speaker : turn.speaker;
    const chars = Array.from(turn.text || "");
    return name === q.speaker && Number.isInteger(q.start) && Number.isInteger(q.end) && q.start >= 0
      && q.end > q.start && q.end <= chars.length && chars.slice(q.start, q.end).join("") === q.quote;
  }
  function briefingText(b) {
    const words = (field) => {
      const { text, pending, failed } = tx(b, field);
      return text + (pending || failed ? ` (${t(failed ? "tx.failed" : "tx.pending")})` : "");
    };
    const L = [`# ${CFG.title}, ${eventDay(CFG) || t("desk.unknown")}`, "", words("headline"), "", words("summary"), "", `## ${t("brief.md_moments")}`];
    const notice = I18N.briefingNotice(b);
    if (notice) L.unshift(notice, "");
    const bullets = (field, heading, line) => {
      if (!b[field]?.length) return;
      if (heading) L.push("", `## ${t(heading)}`);
      b[field].forEach((entry, i) => L.push(`- ${line(entry, (key) => words([field, i, key]))}`));
    };
    bullets("key_moments", null, (m, w) => `${m.time} ${m.speaker}: ${w("what")}`);
    L.push("", `## ${t("brief.md_sides")}`);
    bullets("sides", null, (_, w) => `${w("side")}: ${w("case")} ${t("brief.md_strongest")} ${w("strongest")} ${t("brief.md_weakest")} ${w("weakest")}`);
    bullets("unanswered", "brief.unanswered_h", (u, w) => t("brief.unanswered_line", { ...u, question: w("question") }));
    bullets("flagged", "brief.md_flagged", (f, w) => `${f.speaker} (${verdictLabel(FLAGGED_VERDICT[f.verdict] || "context")}): ${w("claim")} ${w("why")}`);
    bullets("commitments", "brief.commitments_h", (c, w) => `${c.speaker}: ${w("commitment")}`);
    if (b.quotes?.length) {
      L.push("", `## ${t("brief.md_quotes")}`);
      for (const q of b.quotes) {
        L.push(`- ${q.speaker} (${hhmm(q.t_start)}): ${quoteText(q.quote, q.source_lang)}`);
      }
    }
    if (b.quotes_for_review) L.push("", t("desk.quote_review", { n: b.quotes_for_review }));
    if (b.watch_next?.length) {
      L.push("", `## ${t("brief.follow_up_h")}`);
      b.watch_next.forEach((_, i) => L.push(`- ${words(["watch_next", i])}`));
    }
    return L.join("\n");
  }
  $("brief-highlights").onclick = () => DESK()?.openHighlights(SESSION);
  function renderBriefing() {
    $("brief-highlights").hidden = !(DESK() && CFG?.available && CFG.video && !CFG.mic && !CFG.tab_audio);
    const box = $("briefing");
    if (!S.briefing) {
      box.onclick = null;
      box.innerHTML = `<div class="b-empty"><h2>${ui("brief.empty_h")}</h2>
        <p>${ui("brief.empty_p")}</p>
        <button type="button" class="primary" id="brief-btn">${ui("brief.write_btn")}</button><p class="hint" id="brief-status"></p></div>`;
      $("brief-btn").onclick = () => writeBriefing();
      return;
    }
    const originalQuotes = S.briefing.quotes || [];
    const quotes = originalQuotes.filter(matchesTurn);
    const b = { ...S.briefing, quotes, quotes_for_review: (S.briefing.quotes_for_review || 0) + originalQuotes.length - quotes.length };
    const notice = I18N.briefingNotice(b);
    const detailsOpen = box.querySelector("details")?.open;
    const tally = {};
    for (const c of S.claims.values()) {
      const v = verdictOf(c);
      if (!v || v === "checking" || v === "unverified") continue;
      // only identified speakers on a bench count: chair and unidentified voices stay out of the tally
      if ((c.side !== "government" && c.side !== "opposition") || isUnknownKey(c.speaker_key)) continue;
      const side = c.side === "government" ? "gov" : "opp";
      tally[side] = tally[side] || {}; tally[side][v] = (tally[side][v] || 0) + 1;
    }
    const [leftBench, rightBench] = benchLabels(CFG);
    const sideName = (k) => CFG.uk_commons && !CFG.mic
      ? t(k === "gov" ? "benches.government" : "benches.opposition") : (k === "gov" ? leftBench : rightBench);
    const tallyHtml = ["gov", "opp"].filter((k) => tally[k]).map((k) => `<div class="b-tally"><span>${esc(sideName(k))}</span>${
      ["supported", "contradicted", "misleading", "context"].filter((v) => tally[k][v]).map((v) => `<b class="v-${v}">${fmtNumber(tally[k][v])} ${esc(verdictLabel(v, true))}</b>`).join("")}</div>`).join("");
    const colour = (i) => (i === 0 ? "var(--for)" : i === 1 ? "var(--against)" : "var(--muted)");
    const html = (field, i, key) => content(b, key == null ? [field, i] : [field, i, key]);
    const list = (field, label, row) => b[field]?.length
      ? `<p class="b-h2">${ui(label)}</p><ul>${b[field].map((item, i) => `<li>${row(item, i)}</li>`).join("")}</ul>` : "";
    box.innerHTML = `
      <article class="b-page">
        <p class="b-kicker">${native(CFG.title)}, ${hhmm(Math.min(...[...S.turns.values()].map((e) => e.turn?.t_start ?? Infinity), b.until))}–${hhmm(b.until)}</p>
        ${notice ? `<p class="b-notice" role="status">${esc(notice)}</p>` : ""}
        <h2>${content(b, "headline")}</h2>
        <p class="b-sum">${content(b, "summary")}</p>
        ${tallyHtml ? `<div class="b-tallies">${tallyHtml}</div>` : ""}
        <div class="b-sides">${(b.sides || []).slice(0, 2).map((_, i) => `<section style="--c:${colour(i)}"><h3>${html("sides", i, "side")}</h3><p>${html("sides", i, "case")}</p>
          <p class="b-sw"><span>${ui("brief.best_moment")}</span>${html("sides", i, "strongest")}</p><p class="b-sw"><span>${ui("brief.weak_spot")}</span>${html("sides", i, "weakest")}</p></section>`).join("")}</div>
        ${b.flagged?.length ? `<h3 class="b-h">${ui("brief.flagged_h")}</h3><ul class="b-facts">${b.flagged.map((f, i) => {
          const v = FLAGGED_VERDICT[f.verdict] || "context";
          const claim = tx(b, ["flagged", i, "claim"]);
          return `<li><span class="verdict v-${v}">${esc(verdictLabel(v))}</span><div><b>${native(f.speaker)}</b> ${native(claim.text, claim.lang)}${translationMark(claim)}<span class="b-why">${html("flagged", i, "why")}</span></div></li>`;
        }).join("")}</ul>` : ""}
        ${b.quotes?.length ? `<h3 class="b-h">${ui("brief.quotes_h")}</h3><div class="b-quotes">${b.quotes.slice(0, 3).map((q, i) => `<blockquote>${native(quoteText(q.quote, q.source_lang), langOf(q))}<cite>${native(q.speaker)} <button type="button" class="when" data-quote-index="${i}">${hhmm(q.t_start)}</button></cite></blockquote>`).join("")}</div>` : ""}
        ${b.quotes_for_review ? `<p class="hint">${ui("desk.quote_review", { n: b.quotes_for_review })}</p>` : ""}
        <details class="b-more"${detailsOpen ? " open" : ""}><summary>${ui("brief.more_summary")}</summary>
          <ol class="b-moments">${(b.key_moments || []).map((m, i) => `<li><span class="b-time">${esc(m.time)}</span><b>${native(m.speaker)}</b> ${html("key_moments", i, "what")}</li>`).join("")}</ol>
          ${list("unanswered", "brief.unanswered_h", (u, i) => t("brief.unanswered_line", { asked_by: native(u.asked_by), asked_to: native(u.asked_to), question: html("unanswered", i, "question") }))}
          ${list("commitments", "brief.commitments_h", (c, i) => `${native(c.speaker)}: ${html("commitments", i, "commitment")}`)}
          ${list("watch_next", "brief.follow_up_h", (_, i) => html("watch_next", i))}
        </details>
        ${b.previous_versions?.length ? `<details class="b-history"><summary>${ui("desk.brief_history")}</summary>${b.previous_versions.map((version, i) =>
          `<a href="/live/briefing/export?session=${encodeURIComponent(SESSION)}&amp;format=html&amp;version=${encodeURIComponent(version)}" target="_blank" rel="noopener">${ui("desk.brief_version", { n: i + 1 })}</a>`).join("")}</details>` : ""}
        <div class="b-actions"><button type="button" id="brief-docx">${ui("brief.docx_btn")}</button><button type="button" id="brief-memo">${ui("brief.memo_btn")}</button><button type="button" id="brief-copy">${ui("brief.copy_btn")}</button><button type="button" id="brief-again">${ui("brief.again_btn")}</button><span class="hint" id="brief-status">${ui("brief.written_meta", { s: b.seconds, n: b.turns })}</span></div>
      </article>`;
    box.onclick = (ev) => {
      const button = ev.target.closest("[data-quote-index]");
      if (!button) return;
      const q = quotes[Number(button.dataset.quoteIndex)];
      if (!q || !matchesTurn(q)) return;
      S.highlightedQuote = q;
      showView("transcript");
      $("transcript").querySelector(`.tr[data-turn="${CSS.escape(q.turn_id)}"] mark`)?.scrollIntoView({ block: "center" });
    };
    $("brief-docx").onclick = () => {
      const url = `/live/briefing/export?session=${encodeURIComponent(SESSION)}&format=docx`;
      const a = document.createElement("a");
      a.href = url;
      a.download = "";
      document.body.appendChild(a);
      a.click();
      a.remove();
    };
    $("brief-memo").onclick = () => {
      const url = `/live/briefing/export?session=${encodeURIComponent(SESSION)}&format=html`;
      window.open(url, "_blank", "noopener,noreferrer");
    };
    $("brief-again").onclick = () => writeBriefing({ force: true });
    $("brief-copy").onclick = async () => {
      if (b.version_id && (!await refreshBriefingStatus() || b.version_id !== S.briefing?.version_id)) return;
      try { await navigator.clipboard.writeText(briefingText(b)); $("brief-status").textContent = t("brief.copied"); }
      catch { $("brief-status").textContent = t("brief.copy_blocked"); }
    };
  }

  // ------------------------------------------------------------------ verdict alerts
  function toast(html, kind = "info", onClick = null) {
    const el = document.createElement("div");
    el.className = `toast toast-${kind}`;
    el.innerHTML = html;
    if (onClick) { el.classList.add("clickable"); el.onclick = () => { onClick(); el.remove(); }; }
    $("toasts").prepend(el);
    while ($("toasts").children.length > 3) $("toasts").lastChild.remove();
    setTimeout(() => el.classList.add("out"), kind === "info" ? 6000 : 9000);
    setTimeout(() => el.remove(), kind === "info" ? 6600 : 9600);
  }

  // ------------------------------------------------------------------ views
  function showView(name) {
    if (quoteRun && name !== quoteSteps[quoteRun.step][1]) closeQuote(false);
    if (tour && name !== tour.steps[tour.step].view) finishTour(false);
    for (const v of ["timeline", "topics", "checks", "transcript", "briefing"]) {
      $(`view-${v}`).hidden = v !== name;
      $(`tab-${v}`).setAttribute("aria-selected", String(v === name));
    }
    if (name === "briefing") refreshBriefingStatus();
    if (name === "topics") renderTopics();
    if (name === "checks") renderChecks();
    if (name === "transcript") {
      renderTranscript();
      const view = $("view-transcript");
      view.scrollTop = tour ? 0 : ($("follow").checked ? view.scrollHeight : (view.scrollTop || 0));
      trLastScrollTop = view.scrollTop || 0;
    }
    if (name === "timeline") scheduleLinks();
  }
  document.querySelector(".tabs").addEventListener("click", (ev) => { const t = ev.target.closest("[role=tab]"); if (t) showView(t.dataset.view); });
  $("strip").onclick = () => showView("transcript");
  let rerender = null;
  function refreshViews() {   // the side views are rebuilt at most a few times a second
    if (rerender) return;
    rerender = setTimeout(() => {
      rerender = null;
      if (!$("view-topics").hidden) renderTopics(); else {
        const count = new Set([...S.claims.values()].map((c) => c.topic_id)).size;
        $("n-topics").textContent = count ? fmtNumber(count) : "";
      }
      if (!$("view-checks").hidden) renderChecks(); else renderCheckCount();
      if (!$("view-transcript").hidden) renderTranscript();
    }, 250);
  }
  function renderCheckCount() {
    const items = [...S.claims.values()].filter(checkable);
    const active = items.filter((c) => {
      const k = S.checks.get(c.id);
      return !k?.on_demand_ready && !k?.budget_capped && !k?.check_failed;
    });
    const done = active.filter((c) => !pending(S.checks.get(c.id))).length;
    $("n-checks").textContent = items.length ? `${fmtNumber(done)}/${fmtNumber(items.length)}` : "";
    const running = active.length - done;
    setStage("checks", running ? "busy" : done ? "ok" : "", running ? t("pipe.checks_running", { n: running }) : done ? t("pipe.checks_done", { n: done }) : "");
  }

  // ------------------------------------------------------------------ pipeline status
  function setStage(stage, state, text) {
    const li = $("pipe").querySelector(`[data-stage="${stage}"]`);
    li.dataset.state = state || "";
    li.querySelector("b").textContent = text || "";
  }
  function onStatus(st) {
    S.status = st;
    if (st.coverage) { S.coverage = st.coverage; drawCoverage(); }
    setStage("asr", st.listening ? "ok" : "", st.listening && st.asr_lag != null ? t("pipe.asr_behind", { s: fmtNumber(st.asr_lag, { minimumFractionDigits: 1, maximumFractionDigits: 1 }) }) : "");
    setStage("analysis", st.analysis_s != null ? "ok" : "", st.analysis_s != null ? t("pipe.analysis_s", { s: st.analysis_s }) : "");
  }

  // ------------------------------------------------------------------ events
  function onCaption(ev) {
    const c = S.caption;
    if (c.key !== ev.speaker_key) {
      if (c.key) handOff();      // the previous speaker's card stays on the floor while their speech is analysed
      c.key = ev.speaker_key; c.turn = null; c.words = []; c.all = []; c.started = ev.t;
    }
    if (ev.turn_id) { c.turn = ev.turn_id; dropHandoff(ev.turn_id); }   // their turn is still open: back to the live card
    c.name = ev.speaker; c.side = ev.side; c.t = ev.t; c.at = Date.now();
    const words = I18N.sourceLang === "zh" ? Array.from(ev.text.trim()) : ev.text.trim().split(/\s+/).filter(Boolean);
    c.words.push(...words); c.all.push(...words);
    if (c.words.length > 40) c.words.splice(0, c.words.length - 40);
    renderStrip();
    renderLiveRow();
    if (CFG?.mic && !isUnknownKey(ev.speaker_key) && S.holder?.key !== ev.speaker_key) {
      S.holder = { key: ev.speaker_key, name: ev.speaker, kind: "member", t: ev.t };
      renderHolder();
    }
    if (CFG?.mic) {
      document.querySelectorAll("#mic-people span").forEach((el) => el.classList.toggle("talking", el.dataset.key === ev.speaker_key));
      camSpeaking(ev.speaker_key, ev.speaker);
      lowerThird(ev.speaker_key, ev.speaker);
    } else if (CFG && CFG.available && !observer) {
      videoSpeaking(ev.speaker_key, ev.speaker);
    }
    clearTimeout(liveTimer);
    liveTimer = setTimeout(handOff, 7000);
    if (!$("view-transcript").hidden) refreshViews();
  }
  function renderStrip() {
    const words = S.caption.words;
    $("strip-words").innerHTML = words.length
      ? `<bdi lang="${I18N.sourceLang}">${esc(joinCaptions(words))}</bdi>`
      : `<bdi>${ui("strip.empty")}</bdi>`;
  }
  function onFloor(ev) {
    if (ev.kind === "item" || ev.kind === "business") {
      S.business = ev.display_label ?? ev.label ?? "";
      $("s-business").textContent = S.business;
      return;
    }
    if (ev.kind === "member" || ev.kind === "chair") {
      S.holder = { key: keyOf(ev.name), name: ev.name, kind: ev.kind, role: ev.role, party: ev.party, constituency: ev.constituency, t: ev.t };
      renderHolder();
    }
  }
  function keyOf(name) {
    // Mirrors despatch.text.name_key (NFKC, honorifics, Unicode letters); Traditional->Simplified is server-side only.
    return (name || "").normalize("NFKC").replace(/\b(Rt|Hon|Sir|Dame|Dr|Mr|Mrs|Ms|Miss|MP|KC|QC|Lord|Baroness)\b\.?/g, " ").toLowerCase().replace(/[^\p{L}]/gu, "");
  }
  function onSpeaker(ev) {
    S.speakers.set(ev.id, { ...(S.speakers.get(ev.id) || {}), ...ev });
    if (S.holder?.key === ev.id) renderHolder();
    for (const [id, e] of S.turns) {
      const replyTo = e.insight?.responds_to && S.turns.get(e.insight.responds_to)?.turn;
      if (e.turn?.speaker_key === ev.id || replyTo?.speaker_key === ev.id) renderCard(id);
    }
    if (S.caption.key === ev.id) renderLiveRow();
    if (S.briefing?.quotes?.some((q) => q.speaker_key === ev.id)) renderBriefing();
    renderQuestion();
    // the open view updates in place now (refreshViews waits)
    if (!$("view-transcript").hidden) renderTranscript();
    if (!$("view-topics").hidden) renderTopics();
    if (!$("view-checks").hidden) renderChecks();
  }
  function onInsight(ev) {
    const id = ev.turn_id || ev.id;
    const e = S.turns.get(id) || { claims: [], insight: null };
    if (e.insight?.revision > ev.revision) return;
    if (e.insight?.revision != null && ev.revision == null) {
      // The analysis completion event carries no new reading or translation.
      e.insight.analysis = ev.analysis ?? e.insight.analysis;
    } else {
      e.insight = { ...e.insight, ...ev };
    }
    S.turns.set(id, e);
    if (ev.now && !S.voting && turnIndex(id) >= S.nowTurn) {
      S.nowTurn = turnIndex(id);
      S.nowInsight = id;
      S.nowDivision = null;
      renderNow();
    }
    if (ev.position) renderQuestion();
    renderHolder();
    if (e.card) renderCard(id);
    refreshViews();
  }
  function divisionRow(d) {
    const rowId = `${d.id}-${d.status}`;
    const row = [...floor.children].find((el) => el.dataset.division === rowId) || document.createElement("div");
    row.className = "row";
    row.dataset.division = rowId;
    row.innerHTML = d.status === "voting"
      ? `<p class="note division">${ui("timeline.division_voting", { time: hhmm(d.t) })}</p>`
      : `<p class="note division result">${ui("timeline.division_result", { time: hhmm(d.t), title: trim(cleanTitle(d.title), 90), ayes: d.ayes, noes: d.noes })}</p>`;
    if (!row.parentNode) insertRow(row, d.t + 0.01);
  }
  function onDivision(d) {
    S.divisions.set(d.id, { ...S.divisions.get(d.id), ...d });
    divisionRow(d);
    S.nowDivision = d;
    S.voting = d.status === "voting";
    renderNow();
    if (!S.voting) renderQuestion();
  }

  function putBriefing(ev) {
    const before = S.briefing;
    if (before?.revision > ev.revision) return;
    if (ev.translation_pending && translationMatches(ev, before?.translation, I18N.lang)) {
      ev = { ...ev, translation: before.translation, translation_pending: false };
    }
    S.briefing = ev;
    renderBriefing();
  }

  function pointCompanion(event, id) {
    if (event?.status === "failed") return event;
    const fields = event?.fields?.points?.[id];
    if (!fields) return null;
    return { ...event, fields: typeof fields === "string" ? { point: fields } : fields };
  }
  function onPoints(ev) {
    const turn = ev.turn_id || ev.id;
    const previous = S.pointIds.get(turn) || new Set();
    const first = S.points.get(previous.values().next().value);
    if (first?.revision > ev.revision) return;
    const ids = new Set([...previous, ...Object.keys(ev.points || {})]);
    S.pointIds.set(turn, ids);
    for (const id of ids) {
      const point = ev.points?.[id] || S.points.get(id);
      if (!point) continue;
      const translation = translationMatches(ev, ev.translation) ? pointCompanion(ev.translation, id) : null;
      S.points.set(id, {
        ...point, revision: ev.revision, source_hash: ev.source_hash, source_lang: ev.source_lang,
        translation, translation_failed: ev.translation_failed,
        translation_pending: !translation && !ev.translation_failed && langOf(ev) !== I18N.lang && Boolean(point.point),
      });
    }
    renderCard(turn);
    refreshViews();
  }

  function onTranslation(ev) {
    const id = ev.id;
    if (ev.target_type === "turn") {
      if (storeTurnTranslation(ev) && trSideBySide && !$("view-transcript").hidden) renderTranscript();
      return;
    }
    if (ev.target_type === "points") {
      let changed = false;
      for (const cid of S.pointIds.get(id) || []) {
        const translation = pointCompanion(ev, cid);
        changed = attachTranslation(S.points.get(cid), translation, I18N.lang) || changed;
      }
      if (changed) { renderCard(id); refreshViews(); }
      return;
    }
    const target = {
      claim: () => S.claims.get(id),
      check: () => S.checks.get(id) || [...S.checks.values()].find((check) => check.id === id),
      topic: () => S.topics.get(id),
      insight: () => S.turns.get(id)?.insight || [...S.turns.values()].find((e) => e.insight?.id === id)?.insight,
      briefing: () => S.briefing && (S.briefing.id || "briefing") === id ? S.briefing : null,
    };
    if (!Object.hasOwn(target, ev.target_type)) return;
    const item = target[ev.target_type]();
    if (!attachTranslation(item, ev, I18N.lang)) return;

    if (ev.target_type === "briefing") { renderBriefing(); return; }
    if (item.turn_id) renderCard(item.turn_id);
    if (ev.target_type === "check") renderCard(S.claims.get(item.claim_id)?.turn_id);
    if (ev.target_type === "insight") { renderNow(); renderQuestion(); }
    if (S.topic && (ev.target_type === "claim" || ev.target_type === "topic")) renderTopicFilter();
    renderHolder();
    refreshViews();
  }

  const briefingInputs = new Set(["turn", "speaker", "claim", "claim.retract", "points", "insight", "check", "division", "briefing.inputs"]);
  function handle(ev) {
    if (briefingInputs.has(ev.type)) scheduleBriefingStatus();
    switch (ev.type) {
      case "session.reset": return resetUi();
      case "translation": return onTranslation(ev);
      case "caption": return onCaption(ev);
      case "status": return onStatus(ev);
      case "floor": return onFloor(ev);
      case "speaker": return onSpeaker(ev);
      case "turn": {
        ensureTurn(ev);
        if (S.briefing?.quotes?.some((q) => q.turn_id === ev.id)) renderBriefing();
        if (ev.side !== "chair") renderCard(ev.id);
        if (S.caption.key === ev.speaker_key) S.caption.all = [];
        if (ev.id === S.caption.turn && ev.closed_by !== "passage") handOff();   // their speech is over: the card takes over
        renderQuestion(); refreshViews(); syncExportButton();
        return;
      }
      case "claim": {
        const prev = S.claims.get(ev.id);
        if (prev?.revision > ev.revision || S.retracted.get(ev.id) >= ev.revision) return;
        const check = S.checks.get(ev.id);
        const orphanMismatch = !prev && check && ev.evidence_fp && (check.evidence_fp || check.claim_fp) !== ev.evidence_fp;
        if (orphanMismatch || (prev && prev.evidence_fp !== ev.evidence_fp)) {
          S.checks.delete(ev.id);
          S.took.delete(ev.id);
          S.points.delete(ev.id);
          S.pointIds.get(prev?.turn_id)?.delete(ev.id);
          if (quoteRun?.c?.id === ev.id) closeQuote();
        }
        S.claims.set(ev.id, displayedClaim(ev));
        quoteAvailability();
        const e = S.turns.get(ev.turn_id) || { claims: [], insight: null };
        if (!e.claims.includes(ev.id)) e.claims.push(ev.id);
        S.turns.set(ev.turn_id, e);
        if (e.card) renderCard(ev.turn_id);
        S.seenAt.set(ev.id, Date.now());
        refreshViews(); renderCheckCount(); renderHolder();
        if (prev && !CFG?.question) renderScorecard();
        return;
      }
      case "claim.retract": {
        const c = S.claims.get(ev.id);
        if (c?.revision > ev.revision) return;
        if (ev.revision != null) S.retracted.set(ev.id, ev.revision);
        S.claims.delete(ev.id);
        S.checks.delete(ev.id);
        S.points.delete(ev.id);
        if (c) S.pointIds.get(c.turn_id)?.delete(ev.id);
        if (quoteRun?.c?.id === ev.id) closeQuote();
        quoteAvailability();
        const e = c && S.turns.get(c.turn_id);
        if (e) { e.claims = e.claims.filter((x) => x !== ev.id); renderCard(c.turn_id); }
        refreshViews(); renderCheckCount();
        return;
      }
      case "evidence.cutoff": {
        Object.assign(CFG, { event_date: ev.event_date, evidence_cutoff: ev.evidence_cutoff, evidence_mode: ev.evidence_mode });
        S.checks.clear();
        S.took.clear();
        ++briefingRequest;
        S.briefing = null;
        if (quoteRun) closeQuote();
        for (const [id, entry] of S.turns) if (entry.card) renderCard(id);
        renderSession(); renderBriefing(); refreshViews(); renderCheckCount(); renderHolder(); quoteAvailability();
        if (!CFG.question) renderScorecard();
        return;
      }
      case "check": {
        const c = S.claims.get(ev.claim_id);
        if (ev.evidence_cutoff && CFG.evidence_cutoff && ev.evidence_cutoff !== CFG.evidence_cutoff) return;
        const fp = ev.evidence_fp || ev.claim_fp;
        if (c?.evidence_fp && c.evidence_fp !== fp) return;
        const before = S.checks.get(ev.claim_id);
        if (before?.revision > ev.revision) return;
        S.checks.set(ev.claim_id, ev);
        quoteAvailability();
        if (quoteRun?.c?.id === ev.claim_id && quoteRun.step >= 3) {
          focusQuote(false);
          if (quoteRun.step === 3 && quoteRun.auto && pending(before) && !pending(ev)) scheduleQuote();
        }
        if (c) {
          if (pending(before) && !pending(ev) && S.seenAt.has(c.id)) S.took.set(c.id, Math.round((Date.now() - S.seenAt.get(c.id)) / 1000));
          renderCard(c.turn_id);
        }
        refreshViews(); renderCheckCount(); renderHolder();
        if (!CFG?.question) renderScorecard();
        return;
      }
      case "briefing": return putBriefing(ev);
      case "points": return onPoints(ev);
      case "topic": {
        const before = S.topics.get(ev.id);
        if (before?.revision > ev.revision) return;
        S.topics.set(ev.id, { ...before, ...ev });
        renderTopicFilter();
        refreshViews();
        return;
      }
      case "insight": return onInsight(ev);
      case "division": return onDivision(ev);
    }
  }

  function resetUi() {
    if (quoteRun) closeQuote();
    if (tour) finishTour();
    S.handoffs.forEach((h) => clearTimeout(h.timer));
    briefingRequest++;
    blank();
    VID.busy.clear(); VID.done.clear(); VID.tries.clear(); VID.lastTry.clear(); VID.quality.clear(); VID.fingerprints.clear(); VID.disabled = false;
    floor.querySelectorAll(":scope > .row:not(.live-row)").forEach((r) => r.remove());
    liveRow.hidden = true;
    links.innerHTML = "";
    $("floor-empty").hidden = false;
    $("result").hidden = true;
    renderSession();
    renderStrip();
    renderNow();
    renderTopicFilter();
    renderQuestion();
    renderHolder();
    renderBriefing();
    quoteAvailability();
    refreshViews();
    renderCheckCount();
    drawCoverage();
    updateMode();
  }

  let stream, generation = 0, cursor = null;
  const liveUrl = (endpoint) => `/live/${endpoint}?${new URLSearchParams({ session: SESSION, lang: I18N.lang })}`;
  async function hydrate() {
    const version = ++generation;
    stream?.close();
    const res = await fetch(liveUrl("state"));
    if (version !== generation) return false;
    if (!res.ok) throw new Error(res.statusText);
    const st = await res.json();
    if (version !== generation) return false;
    cursor = st.seq;

    const scroll = timelineView.scrollTop;
    const handoffRows = new Set([...S.handoffs.values()].map((handoff) => handoff.row));
    floor.querySelectorAll(":scope > .row:not(.live-row)").forEach((row) => {
      if (!handoffRows.has(row)) row.remove();
    });
    S.turns.clear();
    S.divisions.clear();
    S.retracted.clear();
    S.holder = S.nowInsight = S.nowDivision = S.business = null;
    S.nowTurn = -1;
    S.voting = false;
    S.speakers = new Map(st.speakers.map((s) => [s.id, s]));
    S.claims = new Map(st.claims.map((c) => [c.id, displayedClaim(c)]));
    S.checks = new Map(st.checks.map((k) => [k.claim_id, k]));
    S.topics = new Map(st.topics.map((topic) => [topic.id, topic]));
    S.points.clear();
    S.pointIds.clear();
    S.briefing = st.briefing;
    st.turns.forEach(ensureTurn);
    st.claims.forEach((c) => {
      const e = S.turns.get(c.turn_id) || { claims: [], insight: null };
      e.claims.push(c.id);
      S.turns.set(c.turn_id, e);
    });
    for (const [id, points] of Object.entries(st.points || {})) {
      S.pointIds.set(id, new Set(Object.keys(points)));
      for (const [cid, point] of Object.entries(points)) S.points.set(cid, point);
    }
    st.insights.sort((a, b) => turnIndex(a.turn_id || a.id) - turnIndex(b.turn_id || b.id)).forEach((i) => {
      const id = i.turn_id || i.id;
      const e = S.turns.get(id) || { claims: [], insight: null };
      e.insight = i;
      S.turns.set(id, e);
      if (i.now) { S.nowTurn = turnIndex(id); S.nowInsight = id; }
    });
    st.floor.forEach(onFloor);
    if (CFG.mic && !isUnknownKey(S.caption.key)) {
      S.holder = { key: S.caption.key, name: S.caption.name, kind: "member", t: S.caption.t };
    }
    st.divisions.forEach(onDivision);
    S.coverage = st.coverage || [];
    S.status = st.status;
    $("floor-empty").hidden = st.turns.length > 0 || st.divisions.length > 0 || !liveRow.hidden || S.handoffs.size > 0;
    $("result").hidden = true;
    renderLocale();
    timelineView.scrollTop = scroll;
    drawCoverage();
    quoteAvailability();
    listen();
    return true;
  }

  function listen() {
    stream?.close();
    const turnLang = trSideBySide && trTargetLang && trTargetLang !== I18N.sourceLang
      ? `&turn_lang=${encodeURIComponent(trTargetLang)}` : "";
    const es = new EventSource(`${liveUrl("stream")}${turnLang}${cursor == null ? "" : `&since=${cursor}`}`);
    stream = es;
    es.onmessage = (m) => {
      if (es !== stream) return;
      if (m.lastEventId) cursor = Number(m.lastEventId);
      try { handle(JSON.parse(m.data)); } catch (err) { console.error(err); }
    };
    es.onerror = () => { if (es === stream && !capturing) setMode("idle", t("mode.reconnecting")); };
    es.onopen = () => { if (es === stream) updateMode(); };
  }

  // ------------------------------------------------------------------ player
  const video = $("video");
  const scrub = $("scrub");
  function duration() { return Number.isFinite(video.duration) ? video.duration : 0; }
  function drawPlayhead() {
    const d = duration(), position = video.currentTime || 0;
    const pct = d ? (position / d) * 100 : 0;
    $("played").style.width = `${pct}%`;
    $("thumb").style.left = `${pct}%`;
    $("ptime").textContent = d ? `${fmtDuration(position, d)} / ${fmtDuration(d, d)}` : `${fmtDuration(position, 0)} / --:--`;
    $("clock").textContent = ukTime(position);
    scrub.setAttribute("aria-valuemax", String(Math.round(d)));
    scrub.setAttribute("aria-valuenow", String(Math.round(position)));
    scrub.setAttribute("aria-valuetext", ukTime(position));
    $("player").classList.toggle("playing", !video.paused);
    $("p-play").setAttribute("aria-label", t(video.paused ? "player.play" : "player.pause"));
  }
  function drawCoverage() {
    const d = duration();
    if (!d) return;
    $("covered").innerHTML = (S.coverage || []).map(([a, b]) => `<i style="left:${Math.max(0, a / d) * 100}%;width:${Math.max(0, (Math.min(b, d) - Math.max(0, a)) / d) * 100}%"></i>`).join("");
  }
  function drawChapters() {
    const d = duration();
    $("p-next").hidden = !CHAPTERS.some((c) => c.kind === "member");
    if (!d) return;
    $("chapters").innerHTML = CHAPTERS.filter((c) => (c.kind === "member" || c.kind === "procedure") && c.t >= 0 && c.t <= d)
      .map((c) => `<i style="left:${(c.t / d) * 100}%;--c:${c.kind === "procedure" ? "#7a3e00" : partyColour({ party: c.party })}"></i>`).join("");
  }
  function chapterAt(t) {
    let found = null;
    for (const c of CHAPTERS) { if (c.t > t) break; if (c.kind === "member" || c.kind === "chair" || c.kind === "procedure") found = c; }
    return found;
  }
  function fractionAt(ev) {
    const r = scrub.getBoundingClientRect();
    return Math.min(1, Math.max(0, (ev.clientX - r.left) / r.width));
  }
  let dragging = false;
  scrub.addEventListener("pointerdown", (ev) => { dragging = true; scrub.classList.toggle("dragging", true); scrub.setPointerCapture(ev.pointerId); seekTo(fractionAt(ev) * duration()); });
  scrub.addEventListener("pointermove", (ev) => {
    const t = fractionAt(ev) * duration();
    const tip = $("tip"), ch = chapterAt(t);
    tip.textContent = `${CFG?.uk_commons ? ukTime(t) : fmtDuration(t, duration())}${ch ? `  ${ch.name}` : ""}`;
    const f = fractionAt(ev);
    tip.style.left = `${f * 100}%`;
    tip.style.transform = `translateX(${f > 0.6 ? -100 : f < 0.4 ? 0 : -50}%)`;
    tip.hidden = false;
    if (dragging) seekTo(t);
  });
  const endDrag = () => { dragging = false; scrub.classList.toggle("dragging", false); };
  scrub.addEventListener("pointerup", endDrag);
  scrub.addEventListener("pointercancel", endDrag);
  scrub.addEventListener("pointerleave", () => { $("tip").hidden = true; });
  scrub.addEventListener("keydown", (ev) => {
    if (ev.key === "ArrowLeft") { ev.preventDefault(); seekTo(video.currentTime - 10); }
    if (ev.key === "ArrowRight") { ev.preventDefault(); seekTo(video.currentTime + 10); }
    if (ev.key === "Home") { ev.preventDefault(); seekTo(0); }
    if (ev.key === "End") { ev.preventDefault(); if (duration()) seekTo(duration()); }
  });
  function seekTo(t) {
    const d = duration();
    video.currentTime = Math.max(0, d ? Math.min(t, d - 0.5) : t);
    drawPlayhead();
  }
  function playFrom(t) {
    seekTo(t);
    if (video.paused && !CFG?.mic) togglePlay();
  }
  $("p-back").onclick = () => seekTo(video.currentTime - 15);
  $("p-fwd").onclick = () => seekTo(video.currentTime + 15);
  function nextSpeaker() {
    const t = video.currentTime, here = chapterAt(t + 1);
    const next = CHAPTERS.find((c) => c.kind === "member" && c.t > t + 3 && c.t < duration() - 5 && (!here || c.name !== here.name));
    if (next) seekTo(Math.max(0, next.t - 4));   // a few seconds early: the Speaker's call
  }
  $("p-next").onclick = nextSpeaker;
  $("p-play").onclick = () => togglePlay();
  $("bigplay").onclick = () => togglePlay();
  video.addEventListener("click", () => togglePlay());
  video.addEventListener("timeupdate", () => { drawPlayhead(); tick(); markHere(); });
  for (const name of ["loadedmetadata", "durationchange"]) video.addEventListener(name, () => { drawPlayhead(); drawCoverage(); drawChapters(); });
  video.addEventListener("play", () => { drawPlayhead(); tick(); });
  video.addEventListener("pause", () => { drawPlayhead(); if (capturing) stop(); updateMode(); });
  video.addEventListener("seeking", () => { if (capturing) stop(); });
  video.addEventListener("ended", () => { stop(); updateMode(); if (!observer) setTimeout(() => writeBriefing({ auto: true }), 6000); });
  video.addEventListener("ratechange", () => { if (capturing && video.playbackRate !== 1) video.playbackRate = 1; });

  async function togglePlay() {
    if (CFG?.mic || CFG?.tab_audio) { if (!readOnly) $("mic-btn").click(); return; }
    if (!CFG?.available) return;
    if (!wantLive) {
      wantLive = true;
      $("bigplay").hidden = true;
      if (!observer) {
        try { await ensureAudio(); } catch { note(null, "player.note_chrome"); }
      }
    }
    if (video.paused) { halted = false; try { await video.play(); } catch { /* the stream start plays it */ } }
    else video.pause();
  }

  // ------------------------------------------------------------------ live vs replay
  // halted: the stream failed and the page waits for the user to press play before connecting again
  let ctx = null, ws = null, capturing = false, connecting = false, wantLive = false, nextCovered = null, failedAt = 0, halted = false;
  function inCoverage(t) { return (S.coverage || []).some(([a, b]) => a <= t && t < b); }
  function tick() {
    if (observer || !wantLive || video.paused || video.seeking) { updateMode(); return; }
    const t = video.currentTime;
    if (capturing) {
      if (nextCovered != null && t >= nextCovered) stop();       // reached a part already analysed
    } else if (!connecting && !halted && !inCoverage(t) && ctx && Date.now() - failedAt > 5000) {
      connect();
    }
    updateMode();
  }
  function setMode(mode, word) { $("mode").dataset.mode = mode; $("mode-word").textContent = word; }
  function updateMode() {
    if (CFG?.mic || CFG?.tab_audio) {
      if (connecting) setMode("connecting", t("mode.connecting"));
      else if (capturing) setMode("live", t(CFG.tab_audio ? "mode.live_tab" : "mode.live_mic"));
      else setMode("idle", S.turns.size ? t("mode.paused") : t("mode.ready"));
      return;
    }
    if (connecting) setMode("connecting", t("mode.connecting"));
    else if (capturing) setMode("live", t("mode.live"));
    else if (!video.paused && wantLive) setMode("replay", observer ? t("mode.watching") : t("mode.replaying"));
    else setMode("idle", observer ? t("mode.watching") : video.currentTime > 0 && wantLive ? t("mode.paused") : t("mode.ready"));
    $("bigplay").textContent = t(readOnly || inCoverage(video.currentTime || 0) ? "player.play" : "player.start_live");
  }
  function syncHolder() {
    if (capturing || !wantLive) return;
    const c = chapterAt(video.currentTime);
    if (!c || (c.kind !== "member" && c.kind !== "chair")) return;
    const k = keyOf(c.name);
    if (S.holder?.key === k) return;
    S.holder = { key: k, name: c.name, kind: c.kind, role: c.role, party: c.party, constituency: null, t: c.t };
    renderHolder();
  }
  function markHere() {
    syncHolder();
    if (capturing || video.paused) { floor.querySelectorAll(".card.here").forEach((c) => c.classList.remove("here")); return; }
    const t = video.currentTime;
    let here = null;
    for (const e of S.turns.values()) if (e.card && e.turn.t_start <= t && t <= e.turn.t_end + 1) here = e;
    floor.querySelectorAll(".card.here").forEach((c) => { if (c !== here?.card) c.classList.remove("here"); });
    if (here && !here.card.classList.contains("here")) {
      here.card.classList.add("here");
      if (!timelineView.hidden) here.card.scrollIntoView({ block: "nearest", behavior: "smooth" });
    }
  }

  async function ensureAudio() {
    if (ctx) { await ctx.resume(); return; }
    ctx = new AudioContext({ sampleRate: 16000 });
    const source = ctx.createMediaElementSource(video);
    source.connect(ctx.destination);
    await ctx.audioWorklet.addModule("pcm.js");
    const worklet = new AudioWorkletNode(ctx, "pcm", { channelCount: 1, channelCountMode: "explicit" });
    source.connect(worklet);
    worklet.connect(ctx.destination);
    worklet.port.onmessage = (e) => { if (capturing && ws?.readyState === 1 && !video.paused && !video.seeking) ws.send(e.data); };
    await ctx.resume();
  }
  function connect() {
    if (connecting || capturing || observer) return;
    connecting = true;
    video.pause();
    updateMode();
    const sock = new WebSocket(`${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/live/audio`);
    ws = sock;
    sock.binaryType = "arraybuffer";
    sock.onopen = () => sock.send(JSON.stringify({ session: SESSION, offset: video.currentTime }));
    sock.onmessage = async (m) => {
      const msg = JSON.parse(m.data);
      if (msg.type === "ready" && ws === sock) {
        connecting = false; capturing = true;
        const start = video.currentTime;
        const ahead = (S.coverage || []).map(([a]) => a).filter((a) => a > start);
        nextCovered = ahead.length ? Math.min(...ahead) : null;
        note("");
        try { await video.play(); } catch { stop(); }
        updateMode();
      } else if (msg.type === "error" && ws === sock) {
        halted = true; failedAt = Date.now();
        note(null, streamErrorKey(msg));
        video.pause();
      }
    };
    sock.onclose = () => { if (ws === sock) { ws = null; capturing = false; connecting = false; updateMode(); } };
    sock.onerror = () => { if (ws === sock) { connecting = false; failedAt = Date.now(); note(null, "player.note_unreachable"); updateMode(); } };
  }
  function streamErrorKey(msg, mic = false) { return msg.code === "auth" ? "player.note_rejected" : mic ? "mic.note_stopped" : "player.note_stopped"; }
  function stop() {
    handOff();
    if (!ws) return;
    capturing = false; connecting = false;
    const sock = ws;
    ws = null;
    if (sock.readyState === 1) sock.send(video.ended ? "ended" : "finish");
    else sock.close();
    updateMode();
  }
  function note(text, key) {
    setLabel("screen-note", key);
    if (text) $("screen-note").textContent = text;
    $("screen-note").hidden = !text && !key;
  }
  setInterval(tick, 700);

  document.addEventListener("keydown", (ev) => {
    if ($("drawer") && !$("drawer").hidden) {
      if (ev.key === "Escape") { ev.preventDefault(); closeDrawer(); }
      return;
    }
    if (document.body.classList.contains("desk-open")) return;
    if (quoteRun) {
      if (ev.altKey || ev.ctrlKey || ev.metaKey || ev.target.closest?.("input, textarea, select")) return;
      if (ev.key === "Escape") closeQuote();
      else if (ev.key === "ArrowRight") moveQuote(quoteRun.step + 1);
      else if (ev.key === "ArrowLeft") moveQuote(quoteRun.step - 1);
      else if (ev.key.toLowerCase() === "p") toggleQuote();
      else return;
      ev.preventDefault();
      return;
    }
    if (tour) {
      if (ev.key === "Escape") { ev.preventDefault(); finishTour(); return; }
      if (ev.target.closest("#tour-guide") && ["ArrowRight", "ArrowLeft"].includes(ev.key)) {
        ev.preventDefault(); manualStep(ev.key === "ArrowRight" ? 1 : -1);
      }
      return;
    }
    if (ev.target.closest("input, textarea, select")) return;
    if (ev.key === " " && !ev.target.closest("button, [role=slider]")) { ev.preventDefault(); togglePlay(); }
    if (ev.target === scrub || ev.target.closest("button")) return;
    if (ev.key === "ArrowLeft") { ev.preventDefault(); seekTo(video.currentTime - 10); }
    if (ev.key === "ArrowRight") { ev.preventDefault(); seekTo(video.currentTime + 10); }
    if (ev.key === "n" || ev.key === "N") { if (CFG?.mic) nextInScript(); else nextSpeaker(); }
    const views = { 1: "timeline", 2: "topics", 3: "checks", 4: "transcript", 5: "briefing" };
    if (views[ev.key]) showView(views[ev.key]);
  });

  // The recorded example comes from factcheck/demo_2019, claim c_2019_020.
  const commonsExample = {"speaker": "Theresa May", "quote": "Let us remember what the withdrawal agreement delivers for the people of Northern Ireland: an implementation period—certainty for businesses;", "topic": "Northern Ireland backstop", "argument": "The withdrawal agreement delivers an implementation period, which provides certainty for businesses.", "status": "supported", "source": {"label": "November 2018 draft Withdrawal Agreement", "url": "https://assets.publishing.service.gov.uk/government/uploads/system/uploads/attachment_data/file/759019/25_November_Agreement_on_the_withdrawal_of_the_United_Kingdom_of_Great_Britain_and_Northern_Ireland_from_the_European_Union_and_the_European_Atomic_Energy_Community.pdf", "quote": "ARTICLE 126 Transition period There shall be a transition or implementation period, which shall start on the date of entry into force of this Agreement and end on 31 December 2020."}};
  const guide = $("tour-guide");
  const sample = document.createElement("article");
  sample.className = "tour-sample";

  // Each step names its copy in I18N STRINGS ("tour.<key>_title" / "tour.<key>_text").
  function tourSteps() {
    const steps = [
      { title: CFG.uk_commons ? "watch_commons" : "watch_debate", text: "watch", target: ".screen", view: "timeline" },
      { title: "speaker", text: "speaker", target: "#holder", view: "timeline" },
      { title: "transcript", text: "transcript", target: "#view-transcript", view: "transcript" },
      { title: "argument", text: "argument", target: "#view-timeline", view: "timeline" },
      { title: "topics", text: "topics", target: "#view-topics", view: "topics" },
      { title: CFG.question ? "stand" : "compare", text: CFG.question ? "stand" : "compare", target: "#question", view: "timeline" },
      { title: "checks", text: "checks", target: "#view-checks", view: "checks" },
      { title: "briefing", text: "briefing", target: "#view-briefing", view: "briefing" },
    ];
    if ($("question").hidden) steps.splice(5, 1);
    return steps;
  }

  function startTour() {
    clearTimeout(recordStartTimer);
    if (quoteRun) closeQuote();
    if (tour) { finishTour(); return; }
    const checked = [...S.claims.values()].filter(c => c.checkable && S.turns.get(c.turn_id)?.card);
    const claim = checked.find(c => {
      const k = S.checks.get(c.id);
      return !pending(k) && k.sources?.some(s => s.url && s.quote);
    }) || checked[0];
    const steps = tourSteps();
    tour = { steps, step: 0, claim, auto: !matchMedia("(prefers-reduced-motion: reduce)").matches,
      previousView: document.querySelector(".tabs [aria-selected=true]").dataset.view,
      pageY: window.scrollY, offsets: [...document.querySelectorAll(".view,.side")].map(el => [el, el.scrollTop]) };
    document.body.classList.add("tour-active");
    guide.hidden = false;
    $("tour-start").setAttribute("aria-expanded", "true");
    showTourStep(0);
    $("tour-next").focus({ preventScroll: true });
  }

  function showExample(view, target) {
    if (!["transcript", "timeline", "topics", "checks"].includes(view)) return;
    if (tour.claim || SESSION !== "2019-01-15-meaningful-vote") return;
    const e = commonsExample;
    // The recorded example is English content: only its labels follow the interface language.
    const en = (text) => `<span lang="en">${esc(text)}</span>`;
    const details = {
      transcript: [en(e.speaker), en("“" + e.quote + "”")],
      timeline: [en(e.speaker), en(e.argument)],
      topics: [en(e.topic), en(e.argument)],
      checks: [ui(`verdict.${e.status}`), en("“" + e.source.quote + "”")]
    };
    const [title, body] = details[view];
    sample.innerHTML = `<small>${ui("tour.example_tag")}</small><h3>${title}</h3><p>${body}</p>`;
    if (view === "checks") sample.innerHTML += `<a href="${esc(e.source.url)}" target="_blank" rel="noopener">${esc(e.source.label)} ↗</a>`;
    target.prepend(sample);
  }

  function showTourStep(index) {
    tour.highlight?.classList.remove("tour-highlight");
    sample.remove();
    tour.step = index;
    const step = tour.steps[index];
    showView(step.view);
    const target = document.querySelector(step.target);
    tour.highlight = target;
    target.classList.add("tour-highlight");
    renderTourText();
    const total = tour.steps.length;
    $("tour-meter").max = total;
    $("tour-meter").value = index + 1;
    $("tour-back").disabled = index === 0;
    if (target.matches(".view")) showExample(step.view, target);
    if (target.matches(".view")) target.scrollTop = 0;
    const c = tour.claim;
    let anchor = target;
    if (c && target.matches(".view")) {
      const cid = CSS.escape(c.id), tid = CSS.escape(c.turn_id);
      const byView = { transcript: `.tr[data-turn="${tid}"]`, timeline: `.card[data-turn="${tid}"]`,
        checks: `.fc-go[data-claim="${cid}"]`, topics: `button[data-topic="${CSS.escape(c.topic_id)}"]` };
      const item = byView[step.view] && target.querySelector(byView[step.view]);
      if (item) anchor = item.closest(".fc,.topic,.card,.tr") || item;
    }
    anchor.scrollIntoView({ block: "nearest", inline: "nearest" });
    if (matchMedia("(max-width: 1100px)").matches) {
      const top = anchor.getBoundingClientRect().top + window.scrollY - 16;
      window.scrollTo({ top, behavior: matchMedia("(prefers-reduced-motion: reduce)").matches ? "instant" : "smooth" });
    }
    scheduleTour();
  }

  // Everything the tour shows in words, so a language change can redraw the open step in place.
  function renderTourText() {
    const step = tour.steps[tour.step];
    const total = tour.steps.length;
    $("tour-title").textContent = t(`tour.${step.title}_title`);
    $("tour-copy").textContent = t(`tour.${step.text}_text`);
    $("tour-progress").textContent = t("tour.progress", { n: String(tour.step + 1).padStart(2, "0"), total });
    $("tour-next").textContent = t(tour.step === total - 1 ? "tour.finish" : "tour.next");
    $("tour-auto").textContent = t(tour.auto ? "tour.pause" : "tour.play");
    if (sample.isConnected) showExample(step.view, sample.parentElement);
  }

  function scheduleTour() {
    clearTimeout(tour.timer);
    const last = tour.step === tour.steps.length - 1;
    $("tour-auto").hidden = last;
    $("tour-auto").textContent = t(tour.auto ? "tour.pause" : "tour.play");
    if (tour.auto && !last) tour.timer = setTimeout(() => showTourStep(tour.step + 1), 9000);
  }

  function manualStep(direction) {
    const next = tour.step + direction;
    if (next === tour.steps.length) { finishTour(); return; }
    if (next < 0) return;
    tour.auto = false;
    showTourStep(next);
  }

  function finishTour(restore = true) {
    const previous = tour;
    clearTimeout(previous.timer);
    previous.highlight?.classList.remove("tour-highlight");
    sample.remove();
    tour = null;
    guide.hidden = true;
    document.body.classList.remove("tour-active");
    $("tour-start").setAttribute("aria-expanded", "false");
    if (restore) {
      showView(previous.previousView);
      for (const [el, offset] of previous.offsets) el.scrollTop = offset;
      window.scrollTo({ top: previous.pageY, behavior: "instant" });
      $("tour-start").focus({ preventScroll: true });
    }
  }

  $("tour-start").onclick = startTour;
  $("tour-exit").onclick = () => finishTour();
  $("tour-back").onclick = () => manualStep(-1);
  $("tour-next").onclick = () => manualStep(1);
  $("tour-auto").onclick = () => { tour.auto = !tour.auto; scheduleTour(); };
  new ResizeObserver(() => {
    document.body.style.setProperty("--tour-height", guide.offsetHeight + "px");
  }).observe(guide);

  // Word offsets in viewer-brexit/asr.json place "An implementation period" at 747.2s.
  const maySitting = "2019-01-15-meaningful-vote";
  // [copy key, view, ms on screen]: labels come from "qtour.step_<key>", "qtour.title_<key>" and "qtour.copy_<key>".
  const quoteSteps = [
    ["voice", "timeline", 7000],
    ["words", "transcript", 6000],
    ["argument", "timeline", 7000],
    ["verdict", "checks", 6000],
    ["source", "checks", 0],
  ];
  const quoteStepLabel = (index) => t(`qtour.step_${quoteSteps[index][0]}`);
  const quotePanel = $("quote-guide"), excerpt = $("quote-video");
  new ResizeObserver(() => document.body.style.setProperty("--quote-guide-height", quotePanel.offsetHeight + "px")).observe(quotePanel);
  const feature = document.createElement("article");
  feature.className = "quote-feature";
  let quoteRun = null, recordStartTimer;

  function liveQuote(sourcedOnly = false) {
    let waiting;
    for (const c of S.claims.values()) {
      if (!c.checkable || !c.quote || !S.turns.get(c.turn_id)?.turn) continue;
      const k = S.checks.get(c.id);
      if (!pending(k) && k.sources?.some(s => s.quote && /^https?:\/\//.test(s.url))) return c;
      if (pending(k)) waiting ??= c;
    }
    return sourcedOnly ? null : waiting;
  }

  function quoteAvailability() {
    const button = $("quote-start");
    const live = liveQuote(true);
    button.classList.toggle("quote-ready", !!live);
    button.disabled = !CFG || !(live || SESSION === maySitting || liveQuote());
    button.title = t(button.disabled ? "qtour.unavailable_title" : "qtour.start_title");
  }

  function startQuote(record = false, recorded = false) {
    clearTimeout(recordStartTimer);
    if (quoteRun) closeQuote();
    if (tour) finishTour();
    const c = recorded || (record && SESSION === maySitting) ? null : liveQuote();
    if (!c && SESSION !== maySitting) return;
    const t = c && S.turns.get(c.turn_id).turn;
    const saved = !c;
    const prevView = document.querySelector(".tabs [aria-selected=true]").dataset.view;
    const run = quoteRun = { c, saved, record, step: 0, prevView, scroll: window.scrollY,
      offsets: [...document.querySelectorAll(".view,.side")].map(el => [el, el.scrollTop]),
      resume: !video.paused || connecting, auto: !matchMedia("(prefers-reduced-motion: reduce)").matches,
      speaker: saved ? commonsExample.speaker : c.speaker,
      words: saved ? "an implementation period—certainty for businesses" : c.quote,
      wordsLang: saved ? "en" : langOf(c),
      start: saved ? 743 : t.t_start, end: saved ? 749.64 : t.t_end };
    video.pause();
    if (capturing || connecting) stop();
    document.body.classList.add("quote-mode");
    document.body.classList.toggle("quote-record", record);
    $("quote-start").setAttribute("aria-expanded", "true");
    quotePanel.hidden = false;
    excerpt.src = CFG.video + "#t=" + run.start + "," + run.end;
    $("quote-steps").innerHTML = quoteSteps.map((_, i) => `<li><button type="button" data-index="${i}"></button></li>`).join("");
    showQuoteStep(0);
    if (!record) $("quote-next").focus({preventScroll:true});
  }

  function quoteEvidence() {
    if (quoteRun.saved) return {status:"supported", sources:[commonsExample.source], final:true};
    return S.checks.get(quoteRun.c.id);
  }

  function quoteSource(check) {
    return check?.sources?.find(s => s.quote && sourceHref(s));
  }

  function quoteMarkup(words) {
    const safe = esc(words);
    return quoteRun.saved ? safe.replace(/implementation period/i, "<mark>$&</mark>") : safe;
  }

  // Labels and the recorded example's narration follow the interface; quoted words and model output keep their own lang.
  function quoteCard() {
    const r = quoteRun, check = quoteEvidence(), source = quoteSource(check);
    const tagged = ({ text, lang }) => `<span lang="${lang}">${esc(text)}</span>`;
    const heading = `<small>${ui(r.saved ? "qtour.saved_tag" : "qtour.live_tag")}</small>`;
    const verdict = badge(pending(check) ? "checking" : check.status, r.saved ? t("qtour.saved_verdict") : verdictLabel(pending(check) ? "checking" : check.status));
    const words = `<blockquote lang="${r.wordsLang}">${quoteMarkup(r.words)}</blockquote>`;
    const point = !r.saved && S.points.get(r.c.id);
    const argument = r.saved ? ui("qtour.saved_argument") : tagged(point?.point ? tx(point, "point") : tx(r.c, "argument"));
    const summary = r.saved ? ui("qtour.saved_summary") : check?.summary ? tagged(tx(check, "summary")) : ui("qtour.searching");
    if (r.step === 1) return heading + `<h3>${esc(r.speaker)}</h3>` + words;
    if (r.step === 2) return heading + `<h3>${argument}</h3><p>${esc(r.speaker)}</p>`;
    if (r.step === 3) return heading + verdict + `<h3>${argument}</h3><p>${summary}</p>`;
    const sourceLang = r.saved || !source ? "en" : tx(check, ["sources", check.sources.indexOf(source), "quote"]).lang;
    const qhref = source && !pending(check) ? sourceHref(source) : "";
    return heading + `<h3>${esc(r.speaker)}</h3>` + words +
      (qhref ? verdict + `<h3>${r.saved ? ui("qtour.saved_source_title") : esc(source.publisher || source.label)}</h3><blockquote lang="${sourceLang}">${quoteMarkup(source.quote)}</blockquote><a href="${esc(qhref)}${r.saved ? "#page=197" : ""}" target="_blank" rel="noopener">${ui(r.saved ? "qtour.saved_source_link" : "qtour.source_link")} ↗</a>` :
      `<p>${ui("qtour.no_source")}</p>`);
  }

  function liveQuoteAnchor(view) {
    const r = quoteRun;
    if (!r.c || r.step === 4) return null;
    const cid = CSS.escape(r.c.id), tid = CSS.escape(r.c.turn_id);
    if (r.step === 1) return view.querySelector(`.tr[data-turn="${tid}"] .tr-text`);
    if (r.step === 2) return view.querySelector(`.pt[data-claim="${cid}"]`);
    return view.querySelector(`.fc-go[data-claim="${cid}"]`)?.closest(".fc");
  }

  function focusQuote(scroll) {
    const r = quoteRun;
    if (!r) return;
    const view = $("view-" + quoteSteps[r.step][1]);
    let target = r.step === 0 ? excerpt.parentElement : liveQuoteAnchor(view);
    if (!target) {
      if (feature.parentElement !== view) view.prepend(feature);
      const html = quoteCard();
      if (html !== r.lastHtml) { feature.innerHTML = html; r.lastHtml = html; }
      target = feature;
    } else if (feature.isConnected) feature.remove();
    if (target !== r.anchor) {
      r.anchor?.classList.remove("quote-highlight");
      r.anchor = target;
      target.classList.add("quote-highlight");
    }
    target.dataset.quoteStage = (r.step + 1) + " · " + quoteStepLabel(r.step);
    if (scroll) {
      target.scrollIntoView({block:"nearest"});
      if (matchMedia("(max-width: 1100px)").matches) window.scrollTo({top:window.scrollY + target.getBoundingClientRect().top - 12, behavior:"instant"});
    }
  }

  function showQuoteStep(index) {
    const r = quoteRun;
    clearTimeout(r.timer);
    r.step = index;
    const view = quoteSteps[index][1];
    excerpt.pause();
    $("quote-caption").hidden = true;
    showView(view);
    r.note = null;
    renderQuoteText();
    [...$("quote-steps").querySelectorAll("button")].forEach((b,i) => {
      if (i === index) b.setAttribute("aria-current","step"); else b.removeAttribute("aria-current");
    });
    $("quote-back").disabled = index === 0;
    $("quote-brief").hidden = index !== 4;
    $("quote-restart").hidden = true;
    $("quote-play").hidden = index !== 0 || !CFG.available;
    focusQuote(true);
    if (index === 0 && CFG.available && r.auto) playQuote();
    else scheduleQuote();
  }

  // Everything the quote tour shows in words, so a language change can redraw the open step in place.
  function renderQuoteText() {
    const r = quoteRun, index = r.step, key = quoteSteps[index][0];
    $("quote-label").textContent = t(r.saved ? "qtour.saved_tag" : "qtour.live_tag");
    $("quote-title").textContent = t(`qtour.title_${key}`, { speaker: r.speaker });
    $("quote-copy").textContent = t(r.note || (index === 4 && r.saved ? "qtour.saved_source_copy" : `qtour.copy_${key}`));
    [...$("quote-steps").querySelectorAll("button")].forEach((b, i) => { b.textContent = quoteStepLabel(i); });
    $("quote-next").textContent = t(index === 4 ? "qtour.finish" : "qtour.next");
    $("quote-pause").textContent = t(r.auto ? "qtour.pause" : "qtour.play");
  }

  function playQuote() {
    const r = quoteRun;
    if (!r || r.step !== 0) return;
    if (excerpt.readyState && (excerpt.currentTime < r.start || excerpt.currentTime >= r.end - .2)) excerpt.currentTime = r.start;
    excerpt.play().then(() => {
      if (r !== quoteRun || r.step !== 0) return;
      $("quote-play").hidden = true;
      scheduleQuote();
    }).catch(() => {
      if (r !== quoteRun || r.step !== 0) return;
      $("quote-play").hidden = false;
      clearTimeout(r.timer);
    });
  }

  function scheduleQuote() {
    const r = quoteRun;
    clearTimeout(r.timer);
    $("quote-pause").textContent = t(r.auto ? "qtour.pause" : "qtour.play");
    $("quote-pause").hidden = r.step === 4;
    if (!r.auto || r.step === 4) return;
    if (r.step === 3 && pending(quoteEvidence())) {
      r.timer = setTimeout(() => {
        if (!pending(quoteEvidence())) { showQuoteStep(4); return; }
        r.auto = false; scheduleQuote();
        r.note = "qtour.still_checking";
        $("quote-copy").textContent = t(r.note);
        $("quote-restart").hidden = SESSION !== maySitting || r.saved;
      }, 10000);
      return;
    }
    if (r.step !== 0 || !CFG.available) r.timer = setTimeout(() => showQuoteStep(r.step + 1), quoteSteps[r.step][2]);
    // Voice advances on the media clock so buffering cannot cut off the words.
  }

  function quoteClipEnded() {
    const r = quoteRun;
    if (!r || r.step !== 0) return;
    $("quote-caption").hidden = !r.saved || excerpt.currentTime < 747.2 || excerpt.currentTime >= 749.64;
    if (excerpt.ended || excerpt.currentTime >= r.end - .05) {
      excerpt.pause();
      if (r.auto) showQuoteStep(1); else $("quote-play").hidden = false;
    }
  }

  function toggleQuote() {
    const r = quoteRun;
    if (r.step === 4) return;
    r.auto = !r.auto;
    if (r.step === 0 && r.auto && CFG.available) playQuote();
    else {
      if (!r.auto && r.step === 0) { excerpt.pause(); $("quote-play").hidden = false; }
      scheduleQuote();
    }
  }

  function moveQuote(index) {
    if (index < 0) return;
    if (index >= quoteSteps.length) { closeQuote(); return; }
    quoteRun.auto = false;
    showQuoteStep(index);
  }

  function closeQuote(restore = true) {
    const r = quoteRun;
    if (!r) return;
    quoteRun = null;
    clearTimeout(r.timer);
    excerpt.pause(); excerpt.removeAttribute("src"); excerpt.load();
    r.anchor?.classList.remove("quote-highlight");
    $("quote-caption").hidden = true;
    feature.remove(); quotePanel.hidden = true;
    document.body.classList.remove("quote-mode","quote-record");
    $("quote-start").setAttribute("aria-expanded","false");
    if (restore) {
      showView(r.prevView);
      for (const [el, y] of r.offsets) el.scrollTop = y;
      window.scrollTo({top:r.scroll,behavior:"instant"});
      $("quote-start").focus({preventScroll:true});
    }
    if (r.resume && video.paused) video.play().catch(() => {});
  }

  // Ordinary live updates may rebuild the selected transcript row or fact-check card.
  new MutationObserver(() => { if (quoteRun) focusQuote(false); }).observe(document.querySelector(".main"), {subtree:true,childList:true});
  excerpt.addEventListener("timeupdate",quoteClipEnded);
  excerpt.addEventListener("pause",quoteClipEnded);
  excerpt.addEventListener("ended",quoteClipEnded);
  $("quote-start").onclick = () => { if (quoteRun) closeQuote(); else startQuote(); };
  $("quote-play").onclick = playQuote;
  excerpt.addEventListener("error", () => { if (quoteRun?.step === 0) { quoteRun.note = "qtour.audio_unavailable"; $("quote-copy").textContent = t(quoteRun.note); $("quote-play").hidden = true; } });
  $("quote-next").onclick = () => moveQuote(quoteRun.step + 1);
  $("quote-back").onclick = () => moveQuote(quoteRun.step - 1);
  $("quote-exit").onclick = () => closeQuote();
  $("quote-pause").onclick = toggleQuote;
  $("quote-steps").onclick = ev => { const b = ev.target.closest("button"); if (b) moveQuote(Number(b.dataset.index)); };
  $("quote-brief").onclick = () => { closeQuote(false); showView("briefing"); };
  $("quote-restart").onclick = () => startQuote(false,true);

  // ------------------------------------------------------------------ switching sitting: the ⌘K palette
  // The sitting button opens the palette (palette.js). Without it, the older sittings drawer is used when the page
  // has one. The drawer is modal: everything behind it is inert, so Tab and screen readers stay inside it.
  const behindDrawer = () => [...document.body.children].filter((el) => el.id !== "drawer" && el.id !== "toasts");
  function openDrawer() {
    clearTimeout(recordStartTimer); if (quoteRun) closeQuote(); if (tour) finishTour();
    const drawer = $("drawer");
    if (!drawer) { renderSittings(); return; }
    drawer.hidden = false; behindDrawer().forEach((el) => { el.inert = true; });
    renderSittings(); $("drawer-close")?.focus();
  }
  function closeDrawer() {
    const drawer = $("drawer");
    if (!drawer || drawer.hidden) return;
    drawer.hidden = true; behindDrawer().forEach((el) => { el.inert = false; }); $("sitting-btn").focus();
  }
  $("sitting-btn").onclick = () => (PALETTE() ? PALETTE().open() : openDrawer());
  if ($("drawer-close")) $("drawer-close").onclick = closeDrawer;
  $("drawer")?.addEventListener("click", (ev) => { if (ev.target === $("drawer")) closeDrawer(); });
  function renderSittings() {
    if (!$("sittings")) return;
    $("sittings").innerHTML = SESSIONS.map((s) => `<li><button type="button" data-session="${esc(s.id)}" ${s.id === SESSION ? 'aria-current="true"' : ""}>
      <b lang="${esc(s.source_language)}">${esc(s.title)}</b><span><span lang="${esc(s.source_language)}">${esc(s.house)}</span>, ${eventDay(s) ? fmtDate(eventDay(s), { day: "numeric", month: "long", year: "numeric", timeZone: "UTC" }) : ui("desk.unknown")}${s.available ? "" : ui("drawer.no_video")}${s.imported && s.feed === "parliamentlive" ? ui("drawer.imported") : ""}</span></button></li>`).join("");
  }
  $("sittings")?.addEventListener("click", (ev) => {
    const b = ev.target.closest("[data-session]");
    if (b) { closeDrawer(); go(b.dataset.session); }
  });
  // The parliamentlive.tv finder of pages without the Desk (desk.js has its own, localized one).
  function wireLegacyFinder() {
    async function findEvents(url, label) {
      $("find-status").textContent = `Looking up ${label}…`;
      $("events").innerHTML = ""; $("agenda").hidden = true;
      try {
        const res = await fetch(url);
        const data = await res.json();
        if (!res.ok) throw new Error(data.error || res.statusText);
        const events = data.events.filter((e) => !/^BSL/.test(e.title));
        $("find-status").textContent = events.length ? "Choose a sitting to see its order of business." : "No sittings found.";
        $("events").innerHTML = events.map((e) => `<li><button type="button" data-event="${esc(e.id)}" data-title="${esc(e.title)}" data-house="${esc(e.house)}" ${e.upcoming ? "disabled" : ""}><b>${esc(e.title)}</b><span>${esc(e.when || "")}${e.house ? `, ${esc(e.house)}` : ""}${e.upcoming ? ". Not started yet" : ""}</span></button></li>`).join("");
      } catch (err) { $("find-status").textContent = `Could not reach parliamentlive.tv: ${err.message}`; }
    }
    $("find-latest").onclick = () => findEvents("/live/catalog/recent", "the latest sittings");
    $("find-day-go").onclick = () => {
      const d = $("find-day").value;
      if (!d) { $("find-status").textContent = "Pick a day first."; return; }
      findEvents(`/live/catalog/search?day=${d}`, `sittings on ${d}`);
    };
    $("events").addEventListener("click", async (ev) => {
      const b = ev.target.closest("[data-event]");
      if (!b) return;
      const agenda = $("agenda");
      agenda.hidden = false;
      agenda.innerHTML = `<p class="hint">Reading the official log of “${esc(b.dataset.title)}”…</p>`;
      agenda.scrollIntoView({ block: "start", behavior: "smooth" });
      try {
        const res = await fetch(`/live/catalog/agenda?event=${b.dataset.event}`);
        const data = await res.json();
        if (!res.ok) throw new Error(data.error || res.statusText);
        if (!data.items.length) { agenda.innerHTML = '<p class="hint">Nobody spoke in this event\'s log, so there is nothing to analyse.</p>'; return; }
        const startMs = Date.parse(data.video_start);
        const at = (t) => fmtTime(startMs + t * 1000, data.timezone || CFG?.timezone, "en").slice(0, 5);
        const minsOf = (i) => Math.max(1, Math.round(((i.end_t ?? i.t + 1200) - i.t) / 60));
        agenda.innerHTML = `<h4>${esc(b.dataset.title)}: order of business</h4><ul>${data.items.map((i, n) => `<li><b>${esc(i.display_label ?? i.label)}</b>
            <p>${at(i.t)}, about ${minsOf(i)} min, ${i.speakers.length} speaker${i.speakers.length > 1 ? "s" : ""}: ${esc(i.speakers.slice(0, 5).join(", "))}${i.speakers.length > 5 ? "…" : ""}</p>
            <button type="button" data-item="${n}">Analyse ${Math.min(20, minsOf(i))} minutes from here</button><div class="job" id="job-${n}"></div></li>`).join("")}</ul>`;
        agenda.scrollIntoView({ block: "start", behavior: "smooth" });
        agenda.onclick = (e2) => {
          const btn = e2.target.closest("[data-item]");
          if (!btn) return;
          const item = data.items[Number(btn.dataset.item)];
          startImport({ event: b.dataset.event, title: item.display_label ?? item.label, house: b.dataset.house === "Lords" ? "House of Lords" : "House of Commons",
            video_start: data.video_start, from_t: Math.max(0, item.t - 5), minutes: Math.min(20, minsOf(item)) }, btn, $(`job-${btn.dataset.item}`));
        };
      } catch (err) { agenda.innerHTML = `<p class="hint">Could not read that sitting: ${esc(err.message)}</p>`; }
    });
    async function startImport(body, btn, box) {
      btn.disabled = true;
      box.innerHTML = '<div class="progress"><i style="width:2%"></i></div><p class="hint">Downloading the video…</p>';
      try {
        const res = await fetch("/live/catalog/import", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
        const job = await res.json();
        if (!res.ok) throw new Error(job.error || res.statusText);
        const poll = async () => {
          let j;
          try {
            const r = await fetch(`/live/catalog/job?id=${encodeURIComponent(job.id)}`);
            j = await r.json().catch(() => ({}));
            if (r.status === 404) { box.innerHTML = '<p class="hint">The server no longer has this import, perhaps after a restart. Start it again.</p>'; btn.disabled = false; return; }
            if (!r.ok) throw new Error(j.error || r.statusText);
          } catch (err) {
            box.innerHTML = `<p class="hint">Lost contact with the import (${esc(err.message)}). It may still be running.</p><button type="button" class="retry">Check again</button>`;
            box.querySelector(".retry").onclick = () => { box.innerHTML = '<p class="hint">Checking…</p>'; poll(); };
            return;
          }
          box.innerHTML = `<div class="progress"><i style="width:${Math.max(2, (j.progress || 0) * 100)}%"></i></div><p class="hint">${esc(j.message || "")}</p>`;
          if (j.state === "ready") { box.innerHTML = '<p class="hint">Ready. Opening it…</p>'; location.search = `?session=${encodeURIComponent(j.session)}`; return; }
          if (j.state === "failed" || j.state === "cancelled") { btn.disabled = false; return; }
          setTimeout(poll, 1500);
        };
        poll();
      } catch (err) { box.innerHTML = `<p class="hint">Could not import: ${esc(err.message)}</p>`; btn.disabled = false; }
    }
  }
  if (!DESK()) wireLegacyFinder();

  // Start the open sitting from scratch. The stream answers with "session.reset", which clears the page.
  async function resetCurrentSession({ confirmed = false } = {}) {
    if (readOnly || !SESSION || !CFG) return false;
    if (!confirmed && !confirm(t("drawer.reset_confirm"))) return false;
    if (CFG.tab_audio && (capturing || connecting)) tabStop();
    else if (CFG.mic && (capturing || connecting)) micStop();
    else stop();
    await fetch(`/live/reset?session=${encodeURIComponent(SESSION)}`, { method: "POST" });
    closeDrawer();
    return true;
  }
  if ($("reset-btn")) $("reset-btn").onclick = () => resetCurrentSession();


  // ------------------------------------------------------------------ our own debate, from the microphone
  const people = $("m-people");
  function renderMicSetup() {
    for (const [id, key] of [["m-for", "benches.for"], ["m-against", "benches.against"]]) {
      const input = $(id);
      if (input.value === (input.dataset.default || input.defaultValue)) input.value = t(key);
      input.dataset.default = t(key);
    }
    for (const li of people.children) {
      const options = li.querySelector("select").options;
      options[0].textContent = $("m-for").value || t("benches.for");
      options[1].textContent = $("m-against").value || t("benches.against");
    }
  }
  $("m-for").oninput = $("m-against").oninput = renderMicSetup;
  function addPerson(name = "", side = "for") {
    const li = document.createElement("li");
    li.innerHTML = `<input placeholder="${ui("setup.name_placeholder")}" data-i18n-placeholder="setup.name_placeholder" value="${esc(name)}" aria-label="${ui("setup.name_placeholder")}" data-i18n-aria="setup.name_placeholder">
      <select aria-label="${ui("setup.side_aria")}" data-i18n-aria="setup.side_aria"><option value="for">${esc($("m-for").value || t("benches.for"))}</option><option value="against">${esc($("m-against").value || t("benches.against"))}</option><option value="neutral" data-i18n="mic.moderator">${ui("mic.moderator")}</option></select>
      <button type="button" class="voice" data-i18n="setup.record_voice">${ui("setup.record_voice")}</button><button type="button" class="x" aria-label="${ui("setup.remove")}" data-i18n-aria="setup.remove">×</button>`;
    li.querySelector("select").value = side;
    li.querySelector(".x").onclick = () => li.remove();
    li.querySelector(".voice").onclick = async (ev) => {
      const b = ev.currentTarget;
      b.classList.add("rec"); delete b.dataset.i18n; b.textContent = t("setup.speak_now", { left: 12 });
      try {
        li.dataset.wav = await recordSample(12, (left) => { b.textContent = t("setup.speak_now", { left }); });
        b.classList.remove("rec"); b.classList.add("done"); b.dataset.i18n = "setup.voice_recorded"; b.textContent = t(b.dataset.i18n);
      } catch (err) { b.classList.remove("rec"); b.dataset.i18n = "setup.mic_blocked"; b.textContent = t(b.dataset.i18n); }
    };
    people.append(li);
  }
  let micPreset = null;
  $("m-lang").onchange = () => {
    micPreset = null;
    const mapped = LANG_COUNTRY[$("m-lang").value];
    if (mapped) $("m-country").value = mapped;
  };
  $("m-country").onchange = () => { micPreset = null; };
  $("m-question").oninput = () => { micPreset = null; };
  $("m-add").onclick = () => addPerson("", people.children.length % 2 ? "against" : "for");
  $("m-preset").onclick = () => {
    $("m-question").value = "Should taxes go up to pay for public services?";
    $("m-for").value = "Raise taxes"; $("m-against").value = "Don't raise taxes";
    $("m-lang").value = "en"; $("m-country").value = "uk";
    micPreset = "uk-tax";
    people.innerHTML = "";
    [["Alex", "for"], ["Rodrigo", "against"], ["Bernardo", "against"]].forEach(([n, side]) => addPerson(n, side));
    $("m-script").value = "Alex, Rodrigo, Alex, Bernardo, Alex, Rodrigo, Alex, Bernardo, Alex, Rodrigo";
    setLabel("m-status", "setup.preset_loaded");
  };
  addPerson("", "for"); addPerson("", "against");
  $("m-create").onclick = async () => {
    const participants = [...people.children].map((li) => ({ name: li.querySelector("input").value, side: li.querySelector("select").value, wav: li.dataset.wav || null }));
    if (!participants.some((p) => p.name.trim())) { setLabel("m-status", "setup.add_required"); return; }
    setLabel("m-status", "setup.creating");
    try {
      const res = await fetch("/live/mic", { method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ question: $("m-question").value, for_label: $("m-for").value, against_label: $("m-against").value,
          source_language: $("m-lang").value, country: $("m-country").value, preset: micPreset, participants,
          script: $("m-script").value.split(",").map((x) => x.trim()).filter(Boolean) }) });
      if (!res.ok) throw new Error();
      const data = await res.json();
      go(data.session);
    } catch { setLabel("m-status", "setup.create_failed"); }
  };

  // ------------------------------------------------------------------ a browser tab, a local file or a media URL
  // Tab, upload and URL forms of pages without the Desk (desk.js drives the same fields when it is loaded).
  function wireLegacyIntake() {
    function recordingDates() {
      const day = $("recording-date")?.value;
      return { ...(day ? { as_of: day } : {}), ...($("recording-mode")?.value === "current" ? { evidence_mode: "current" } : {}) };
    }
    function failNote(id, key, detail) {
      setLabel(id, key);
      if (detail) $(id).textContent += ` ${detail}`;
    }
    const jsonOf = (res) => res.json().catch(() => ({}));
    for (const prefix of ["tab", "up", "url"]) {
      const lang = $(`${prefix}-lang`), country = $(`${prefix}-country`);
      if (lang && country) lang.onchange = () => { const mapped = LANG_COUNTRY[lang.value]; if (mapped) country.value = mapped; };
    }
    $("tab-create").onclick = async () => {
      const btn = $("tab-create");
      btn.disabled = true; setLabel("tab-status", "tab.creating");
      try {
        const res = await fetch("/live/tab", { method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ title: $("tab-title").value || "", source_language: $("tab-lang").value, country: $("tab-country").value }) });
        const data = await jsonOf(res);
        if (!res.ok || !data.session) throw new Error(data.error || "");
        location.search = `?session=${encodeURIComponent(data.session)}`;
      } catch (err) { failNote("tab-status", "tab.create_failed", err.message); btn.disabled = false; }
    };
    $("up-btn").onclick = async () => {
      const btn = $("up-btn"), file = $("up-file").files?.[0];
      if (!file) { setLabel("up-status", "upload.no_file"); return; }
      const form = new FormData();
      form.append("file", file, file.name);
      form.append("title", $("up-title").value || "");
      form.append("source_language", $("up-lang").value);
      form.append("country", $("up-country").value);
      for (const [key, value] of Object.entries(recordingDates())) form.append(key, value);
      btn.disabled = true; setLabel("up-status", "upload.uploading");
      try {
        const res = await fetch("/live/upload", { method: "POST", body: form });   // the browser sets the multipart boundary
        const data = await jsonOf(res);
        if (res.status === 413) { setLabel("up-status", "upload.too_large"); btn.disabled = false; return; }
        if (!res.ok || !data.session) throw new Error(data.error || "");
        location.search = `?session=${encodeURIComponent(data.session)}`;
      } catch (err) { failNote("up-status", "upload.failed", err.message); btn.disabled = false; }
    };
    // A site that refuses server downloads (bot checks, datacenter IPs): say so, and offer the two ways that never
    // download on the server, carrying over what was already filled in.
    function urlFallback(target) {
      const tab = target === "tab", prefix = tab ? "tab" : "up";
      if (!$(`${prefix}-title`).value) $(`${prefix}-title`).value = $("url-title").value || "";
      $(`${prefix}-lang`).value = $("url-lang").value;
      $(`${prefix}-country`).value = $("url-country").value;
      $(tab ? "tab-setup" : "upload-setup").scrollIntoView?.({ block: "start", behavior: "smooth" });
      $(tab ? "tab-title" : "up-file").focus();
    }
    function renderUrlFailure(j, box) {
      const hint = I18N.uiLang === "en" && j.fallback_hint ? j.fallback_hint : t("url_import.blocked_fallback");
      box.innerHTML = `<div class="url-fallback${j.error_code === "blocked" ? " blocked" : ""}" role="alert">
        <p class="url-error">${esc(j.message || t("url_import.failed"))}</p><p class="hint">${esc(hint)}</p>
        <div class="fallback-actions"><button type="button" data-fallback="tab">${ui("url_import.use_tab")}</button><button type="button" data-fallback="upload">${ui("url_import.use_upload")}</button></div></div>`;
      box.onclick = (ev) => { const b = ev.target.closest?.("[data-fallback]"); if (b) urlFallback(b.dataset.fallback); };
    }
    async function pollUrlJob(id, btn, box) {
      let j;
      try {
        const r = await fetch(`/live/catalog/job?id=${encodeURIComponent(id)}`);
        j = await jsonOf(r);
        if (!r.ok) throw new Error(j.error || r.statusText);
      } catch { box.innerHTML = `<p class="hint">${ui("url_import.lost")}</p>`; btn.disabled = false; return; }
      if (j.state === "ready") { box.innerHTML = `<p class="hint">${ui("url_import.ready")}</p>`; location.search = `?session=${encodeURIComponent(j.session)}`; return; }
      if (j.state === "cancelled") { box.textContent = t("jobs.stage_cancelled"); btn.disabled = false; return; }
      if (j.state === "failed") { renderUrlFailure(j, box); btn.disabled = false; return; }
      box.innerHTML = `<div class="progress"><i style="width:${Math.max(2, (j.progress || 0) * 100)}%"></i></div><p class="hint">${esc(j.message || "")}</p>`;
      setTimeout(() => pollUrlJob(id, btn, box), 1500);
    }
    $("url-import-btn").onclick = async () => {
      const btn = $("url-import-btn"), box = $("url-job"), url = ($("url-input").value || "").trim();
      if (!url) { box.innerHTML = `<p class="hint">${ui("url_import.no_url")}</p>`; return; }
      btn.disabled = true;
      box.innerHTML = `<div class="progress"><i style="width:2%"></i></div><p class="hint">${ui("url_import.starting")}</p>`;
      try {
        const res = await fetch("/live/catalog/import-url", { method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ url, title: $("url-title").value || "", source_language: $("url-lang").value, country: $("url-country").value, ...recordingDates() }) });
        const job = await jsonOf(res);
        if (!res.ok || !job.id) throw new Error(job.error || "");
        await pollUrlJob(job.id, btn, box);
      } catch (err) { box.innerHTML = `<p class="hint">${ui("url_import.failed")}${err.message ? ` ${esc(err.message)}` : ""}</p>`; btn.disabled = false; }
    };
  }
  if (!DESK()) wireLegacyIntake();

  async function micGraph() {
    const stream = await navigator.mediaDevices.getUserMedia({ audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true, autoGainControl: true } });
    return pcmGraph(stream, stream);
  }
  // `source` (audio only) -> 16 kHz mono PCM frames on node.port, plus an analyser for the waveform.
  // `stream` is what gets stopped afterwards: the whole capture, video included for a shared tab.
  async function pcmGraph(stream, source) {
    const ac = new AudioContext();                      // the device's own rate; the worklet makes it 16 kHz
    try {
      await ac.audioWorklet.addModule("mic-pcm.js");
    } catch (err) { ac.close(); throw err; }
    const src = ac.createMediaStreamSource(source);
    const node = new AudioWorkletNode(ac, "mic-pcm", { channelCount: 1, channelCountMode: "explicit" });
    const mute = ac.createGain(); mute.gain.value = 0;
    const analyser = ac.createAnalyser(); analyser.fftSize = 1024;
    src.connect(node); src.connect(analyser); node.connect(mute); mute.connect(ac.destination);
    return { stream, ac, node, analyser };
  }
  async function recordSample(seconds, onTick) {
    const g = await micGraph();
    const parts = [];
    g.node.port.onmessage = (e) => parts.push(new Int16Array(e.data));
    for (let left = seconds; left > 0; left--) { onTick(left); await new Promise((r) => setTimeout(r, 1000)); }
    g.stream.getTracks().forEach((t) => t.stop()); await g.ac.close();
    const n = parts.reduce((a, p) => a + p.length, 0), pcm = new Int16Array(n);
    let o = 0; for (const p of parts) { pcm.set(p, o); o += p.length; }
    const buf = new ArrayBuffer(44 + pcm.byteLength), v = new DataView(buf);
    const w = (off, str) => [...str].forEach((c, i) => v.setUint8(off + i, c.charCodeAt(0)));
    w(0, "RIFF"); v.setUint32(4, 36 + pcm.byteLength, true); w(8, "WAVEfmt "); v.setUint32(16, 16, true); v.setUint16(20, 1, true);
    v.setUint16(22, 1, true); v.setUint32(24, 16000, true); v.setUint32(28, 32000, true); v.setUint16(32, 2, true); v.setUint16(34, 16, true);
    w(36, "data"); v.setUint32(40, pcm.byteLength, true); new Int16Array(buf, 44).set(pcm);
    let bin = ""; const bytes = new Uint8Array(buf);
    for (let i = 0; i < bytes.length; i += 0x8000) bin += String.fromCharCode(...bytes.subarray(i, i + 0x8000));
    return btoa(bin);
  }

  let mic = null, micBase = 0, micSince = 0;
  const micElapsed = () => micBase + (capturing && micSince ? (performance.now() - micSince) / 1000 : 0);
  let waveRunning = false;
  function startWave() {
    if (waveRunning) return;
    waveRunning = true;
    requestAnimationFrame(drawWave);
  }
  function drawWave() {
    if (!(CFG?.mic || CFG?.tab_audio)) { waveRunning = false; return; }
    const cv = $("mic-wave"), g = cv.getContext("2d"), w = cv.width, h = cv.height;
    g.clearRect(0, 0, w, h);
    if (mic && capturing) {
      const data = new Uint8Array(mic.analyser.fftSize);
      mic.analyser.getByteTimeDomainData(data);
      g.strokeStyle = "#ff6b5e"; g.lineWidth = 3; g.beginPath();
      data.forEach((v2, i) => { const x = (i / data.length) * w, y = (v2 / 255) * h; i ? g.lineTo(x, y) : g.moveTo(x, y); });
      g.stroke();
    } else {
      g.strokeStyle = "#3a434a"; g.lineWidth = 2; g.beginPath(); g.moveTo(0, h / 2); g.lineTo(w, h / 2); g.stroke();
    }
    const t = micElapsed();
    $("mic-time").textContent = `${Math.floor(t / 60)}:${String(Math.floor(t % 60)).padStart(2, "0")}`;
    $("clock").textContent = ukTime(t);
    requestAnimationFrame(drawWave);
  }
  function lowerThird(key, name) {
    const p = participantFor(key, name);
    if (!p) return;
    const [forLabel, againstLabel] = stanceLabels();
    const side = p.side === "for" ? forLabel : p.side === "against" ? againstLabel : t("mic.moderator");
    const c = p.side === "for" ? "#2160a8" : p.side === "against" ? "#c0531c" : "#646d76";
    const lt = $("lower-third");
    $("lt-side").textContent = side;
    if (lt.dataset.key === key) return;
    lt.dataset.key = key; lt.hidden = false; lt.style.setProperty("--c", c);
    trackScript(key);
    $("lt-name").textContent = displayName(p, key);
    lt.style.animation = "none"; void lt.offsetWidth; lt.style.animation = "";
  }
  function forceSpeaker(name) {
    if (ws?.readyState === 1 && capturing) ws.send(JSON.stringify({ speaker: name }));
    lowerThird(keyOf(name), name);
    document.querySelectorAll("#mic-people span").forEach((el) => el.classList.toggle("talking", el.dataset.key === keyOf(name)));
  }
  let scriptPos = -1;
  function trackScript(key) {
    const script = CFG.script || [];
    const i = script.findIndex((n, j) => j >= Math.max(0, scriptPos) && keyOf(n) === key);
    if (i >= 0) scriptPos = i;
  }
  function nextInScript() {
    const script = CFG.script || [];
    if (!script.length) return;
    forceSpeaker(script[Math.min(script.length - 1, scriptPos + 1)]);
  }
  async function micStart() {
    $("mic-btn").disabled = true; setLabel("mic-note");
    camStart();
    try { mic = await micGraph(); } catch { setLabel("mic-note", "mic.blocked"); $("mic-btn").disabled = false; return; }
    connecting = true; updateMode();
    const sock = new WebSocket(`${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/live/audio`);
    ws = sock; sock.binaryType = "arraybuffer";
    sock.onopen = () => sock.send(JSON.stringify({ session: SESSION, offset: micBase }));
    sock.onmessage = (m) => {
      const msg = JSON.parse(m.data);
      if (msg.type === "ready" && ws === sock) {
        connecting = false; capturing = true; micSince = performance.now();
        mic.node.port.onmessage = (e) => { if (capturing && sock.readyState === 1) sock.send(e.data); };
        $("mic").classList.add("on"); setLabel("mic-state", "mic.state_live");
        setLabel("mic-btn", "mic.pause"); $("mic-btn").disabled = false; $("mic-brief").hidden = false;
        updateMode();
      } else if (msg.type === "error") setLabel("mic-note", streamErrorKey(msg, true));
    };
    sock.onclose = () => { if (ws === sock) { ws = null; if (capturing) micStop(); connecting = false; updateMode(); } };
  }
  function micStop(final = false) {
    micBase = micElapsed(); capturing = false; micSince = 0;
    if (ws?.readyState === 1) ws.send(final ? "ended" : "finish");   // "ended" closes the last speech now
    ws = null;
    if (mic) { mic.stream.getTracks().forEach((t) => t.stop()); mic.ac.close(); mic = null; }
    $("mic").classList.remove("on"); setLabel("mic-state", "mic.state_paused");
    setLabel("mic-btn", "mic.resume"); $("mic-btn").disabled = false;
    handOff();
    updateMode();
  }
  $("mic-btn").onclick = () => (CFG?.tab_audio ? (capturing ? tabStop() : tabStart()) : capturing ? micStop() : micStart());
  $("mic-restart").onclick = async () => {
    if (!confirm(t("mic.restart_confirm"))) return;
    if (capturing) micStop();
    await fetch(`/live/reset?session=${encodeURIComponent(SESSION)}`, { method: "POST" });
    const lang = new URLSearchParams(location.search).get("lang");
    location.search = `?session=${encodeURIComponent(SESSION)}${lang ? `&lang=${encodeURIComponent(lang)}` : ""}`;
  };
  $("mic-brief").onclick = () => {
    if (capturing) (CFG?.tab_audio ? tabStop(true) : micStop(true));
    if ($("brief-status")) setLabel("brief-status", "brief.closing");
    showView("briefing");
    setTimeout(() => writeBriefing(), 9000);    // let the last speech be analysed first
  };
  function renderMicPeople() {
    $("mic-people").innerHTML = (CFG.participants || []).map((p) => {
      const key = keyOf(p.name);
      const name = displayName(p, key);
      const c = p.side === "for" ? "#2160a8" : p.side === "against" ? "#c0531c" : "#646d76";
      return `<span data-key="${esc(key)}" data-name="${esc(p.name)}" class="${key === S.caption.key ? "talking" : ""}" style="--c:${c}" title="${ui("mic.click_speaking", { name })}"><i></i>${native(name)}</span>`;
    }).join("");
    if ($("lower-third").dataset.key) lowerThird($("lower-third").dataset.key);
  }
  function setupMic() {
    setLabel("mic-state", "mic.state_off");
    setLabel("mic-btn", "mic.start");
    $("mic").hidden = false;
    document.querySelector(".screen").hidden = true;
    $("player").hidden = true;
    renderMicPeople();
    $("mic-people").onclick = (ev) => { const el = ev.target.closest("[data-name]"); if (el) forceSpeaker(el.dataset.name); };
    if (CFG.script?.length) setLabel("mic-note", "mic.script_hint");
    camStart();
    micBase = Math.max(0, ...(S.coverage || []).map(([, b]) => b));
    if (micBase > 0) { setLabel("mic-btn", "mic.resume_debate"); $("mic-brief").hidden = false; }
    $("cam").hidden = false;
    startWave();
  }

  // ------------------------------------------------------------------ a browser tab's sound, live
  // getDisplayMedia shares a tab (YouTube, a stream, a call) with its audio. The audio goes through the same
  // worklet as the microphone (16 kHz PCM to /live/audio); the tab's picture is only previewed here. Nothing is
  // downloaded on the server, and nobody is enrolled: every voice stays open-set.
  function setupTabAudio() {
    $("mic").hidden = false;
    document.querySelector(".screen").hidden = true;
    $("player").hidden = true;
    $("mic-people").hidden = true;
    $("cam-on").hidden = true;
    $("mic-restart").hidden = true;          // its copy is about enrolled voices; the drawer resets a tab sitting
    setLabel("mic-state", "tab.state_off");
    setLabel("mic-btn", "tab.start");
    setLabel("mic-note", "tab.hint");
    $("mic-note").hidden = false;
    micBase = Math.max(0, ...(S.coverage || []).map(([, b]) => b));
    if (micBase > 0) { setLabel("mic-btn", "tab.resume"); $("mic-brief").hidden = false; }
    $("cam").hidden = false;
    startWave();
  }
  function stopTracks(stream) { stream?.getTracks?.().forEach((track) => track.stop()); }
  async function tabStart() {
    const devices = typeof navigator === "undefined" ? null : navigator.mediaDevices;
    if (!devices?.getDisplayMedia) { setLabel("mic-note", "tab.unsupported"); return; }
    $("mic-btn").disabled = true; setLabel("mic-note");
    let stream;
    try { stream = await devices.getDisplayMedia({ video: true, audio: true }); }
    catch { setLabel("mic-note", "tab.blocked"); $("mic-btn").disabled = false; return; }
    const audioTracks = stream.getAudioTracks();
    if (!audioTracks.length) {                // a window or screen, or "Share tab audio" left off
      stopTracks(stream);
      setLabel("mic-note", "tab.no_audio"); $("mic-btn").disabled = false;
      return;
    }
    let graph;
    try { graph = await pcmGraph(stream, new MediaStream(audioTracks)); }
    catch { stopTracks(stream); setLabel("mic-note", "tab.unsupported"); $("mic-btn").disabled = false; return; }
    mic = graph;
    if (stream.getVideoTracks().length) {     // a muted preview of the shared tab where the webcam would be
      camVideo.muted = true;
      camVideo.srcObject = stream;
      Promise.resolve(camVideo.play?.()).catch(() => {});
      $("cam").classList.add("live");
    }
    audioTracks[0].addEventListener("ended", () => {     // "Stop sharing" in the browser, or the tab closed
      if (mic !== graph) return;
      tabStop();
      setLabel("mic-note", "tab.ended");
    });
    connecting = true; updateMode();
    const sock = new WebSocket(`${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/live/audio`);
    ws = sock; sock.binaryType = "arraybuffer";
    sock.onopen = () => sock.send(JSON.stringify({ session: SESSION, offset: micBase }));
    sock.onmessage = (m) => {
      const msg = JSON.parse(m.data);
      if (msg.type === "ready" && ws === sock) {
        connecting = false; capturing = true; micSince = performance.now();
        graph.node.port.onmessage = (e) => { if (capturing && sock.readyState === 1) sock.send(e.data); };
        $("mic").classList.add("on"); setLabel("mic-state", "mic.state_live");
        setLabel("mic-btn", "mic.pause"); $("mic-btn").disabled = false; $("mic-brief").hidden = false;
        updateMode();
      } else if (msg.type === "error") setLabel("mic-note", streamErrorKey(msg, true));
    };
    sock.onclose = () => { if (ws === sock) { ws = null; tabStop(); } };
  }
  function tabStop(final = false) {
    micBase = micElapsed(); capturing = false; connecting = false; micSince = 0;
    const sock = ws;
    ws = null;
    if (sock?.readyState === 1) sock.send(final ? "ended" : "finish");   // "ended" closes the last speech now
    else if (sock) sock.close();
    if (mic) { stopTracks(mic.stream); mic.ac.close(); mic = null; }
    if (camVideo.srcObject) camVideo.srcObject = null;
    $("cam").classList.remove("live");
    $("mic").classList.remove("on"); setLabel("mic-state", "mic.state_paused");
    setLabel("mic-btn", "tab.resume"); $("mic-btn").disabled = false;
    handOff();
    updateMode();
  }

  // ------------------------------------------------------------------ camera: zoom on whoever is speaking
  // Voxtral says who is speaking (caption.speaker_key). The first time someone speaks, three frames go to
  // /live/camera/locate, where a Mistral vision model finds the centre of their face: that is their seat.
  // From then on the zoom is instant (a CSS transform); seats are looked up again after a while, and the
  // crop of the face becomes their photo.
  const CAM = { on: false, shot: 0, seats: new Map(), busy: new Set(), photos: new Set(), tries: new Map(), current: null, idle: null };
  const SEAT_TTL = 60000, FACES_IN_SHOT = 2.6, MAX_ZOOM = 4.5, PUSH_IN = 1.08;   // shot height in faces; slow push-in
  const camVideo = $("cam-video");
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  async function camStart() {
    if (readOnly || CAM.on || CAM.starting) return;
    CAM.starting = true;
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ video: { width: { ideal: 1920 }, height: { ideal: 1080 } }, audio: false });
      camVideo.srcObject = stream;
      await camVideo.play();
      if (camVideo.videoWidth) $("cam").style.aspectRatio = `${camVideo.videoWidth} / ${camVideo.videoHeight}`;
      CAM.on = true; $("cam").classList.add("live");
      if (S.caption.key && Date.now() - S.caption.at < 4000) camSpeaking(S.caption.key, S.caption.name);
    } catch { setLabel("cam-on", "mic.cam_blocked"); }
    finally { CAM.starting = false; }
  }
  $("cam-on").onclick = camStart;
  function camStop() {
    clearTimeout(CAM.idle);
    camVideo.srcObject?.getTracks?.().forEach((track) => track.stop());
    camVideo.srcObject = null;
    Object.assign(CAM, { on: false, starting: false, current: null, idle: null });
    CAM.shot++;
    for (const key of ["seats", "busy", "photos", "tries"]) CAM[key].clear();
    camVideo.style.transition = camVideo.style.transform = "";
    $("cam").classList.remove("live");
    $("cam-label").hidden = true;
  }
  function grab(width = 1024) {
    const c = document.createElement("canvas");
    c.width = width; c.height = Math.round(width * camVideo.videoHeight / camVideo.videoWidth);
    c.getContext("2d").drawImage(camVideo, 0, 0, c.width, c.height);
    return c;
  }
  function camLabel(name, k, finding = false) {
    const el = $("cam-label");
    if (!name) { el.hidden = true; return; }
    const side = (CFG.participants || []).find((p) => keyOf(p.name) === k)?.side;
    el.style.setProperty("--c", side === "for" ? "#2160a8" : side === "against" ? "#c0531c" : "#646d76");
    el.textContent = finding ? t("mic.cam_finding", { name }) : name;
    el.classList.toggle("finding", finding); el.hidden = false;
  }
  function frame(seat, s) {
    const clamp = (v) => Math.min(0, Math.max(1 - s, v));
    const a = clamp(0.5 - s * seat.x), b = clamp(0.4 - s * seat.y);       // face a bit above the centre
    return `translate(${a * 100}%, ${b * 100}%) scale(${s})`;
  }
  function camWide() {
    CAM.shot++;
    camVideo.style.transition = "transform 1.1s cubic-bezier(.3, .7, .2, 1)";
    camVideo.style.transform = "";
  }
  function camZoom(seat) {
    // a close-up like a camera operator would frame it: head and shoulders, then a slow push-in on the face
    const s = Math.min(MAX_ZOOM, Math.max(1.6, 1 / (FACES_IN_SHOT * seat.h)));
    const shot = ++CAM.shot;
    camVideo.style.transition = "transform .9s cubic-bezier(.3, .7, .2, 1)";
    camVideo.style.transform = frame(seat, s);
    camVideo.addEventListener("transitionend", () => {
      if (shot !== CAM.shot) return;               // another shot started meanwhile
      camVideo.style.transition = "transform 12s linear";
      camVideo.style.transform = frame(seat, Math.min(MAX_ZOOM * PUSH_IN, s * PUSH_IN));
    }, { once: true });
  }
  function camSpeaking(k, name) {
    if (!CAM.on || isUnknownKey(k)) return;
    clearTimeout(CAM.idle);
    CAM.idle = setTimeout(() => { CAM.current = null; camWide(); camLabel(null); }, 6000);   // silence: wide shot
    if (CAM.current === k) return;
    CAM.current = k;
    const seat = CAM.seats.get(k);
    if (seat) { camZoom(seat); camLabel(name, k); }
    else { camWide(); camLabel(name, k, true); }
    if (!seat || Date.now() - seat.at > SEAT_TTL) camLocate(k, name);
  }
  async function camLocate(k, name) {
    if (CAM.busy.has(k)) return;
    CAM.busy.add(k);
    try {
      const frames = [];
      let last = null;
      for (let i = 0; i < 3; i++) {
        if (i) await sleep(400);
        if (CAM.current !== k) return;              // they stopped talking: these frames would mislead
        last = grab(); frames.push(last.toDataURL("image/jpeg", 0.8));
      }
      const others = {};
      for (const [ok, s] of CAM.seats) if (ok !== k) others[s.name] = [s.x, s.y];
      const res = await fetch("/live/camera/locate", { method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ session: SESSION, speaker: k, name, frames, others }) });
      const r = await res.json();
      if (!res.ok || !r.seat) { if (CAM.current === k) camLabel(name, k); return; }
      const seat = { ...r.seat, name, at: Date.now() };
      CAM.seats.set(k, seat);
      if (CAM.current === k) { camZoom(seat); camLabel(name, k); }
      const hasPhoto = CAM.photos.has(k) || S.speakers.get(k)?.photo_source === "camera";
      const tries = (CAM.tries.get(k) || 0) + 1; CAM.tries.set(k, tries);
      if (!hasPhoto && (r.photo_quality >= 0.4 || tries >= 3)) camPhoto(k, last, seat);
      else if (!hasPhoto) seat.at = 0;               // poor photo: look again next time they speak
    } catch { /* the zoom is a nicety: never break the debate */ }
    finally { CAM.busy.delete(k); }
  }
  async function camPhoto(k, frame, seat) {
    const side = Math.min(frame.width, frame.height, seat.h * frame.height * 2.1);
    const sx = Math.min(frame.width - side, Math.max(0, seat.x * frame.width - side / 2));
    const sy = Math.min(frame.height - side, Math.max(0, seat.y * frame.height - side * 0.55));
    const c = document.createElement("canvas"); c.width = c.height = 320;
    c.getContext("2d").drawImage(frame, sx, sy, side, side, 0, 0, 320, 320);
    const res = await fetch("/live/camera/photo", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ session: SESSION, speaker: k, jpeg: c.toDataURL("image/jpeg", 0.85) }) });
    if (res.ok) CAM.photos.add(k);
  }
  window.despatchCam = { speaking: camSpeaking, seats: CAM.seats };   // for debugging from the console

  // ------------------------------------------------------------------ recorded video: a face for every card
  // The first time someone without a photo speaks, three frames of the video go to /live/video/locate: a Mistral
  // vision model says whether the speaker is on screen (not a voiceover or a reaction shot), where their face is,
  // and reads any TV chyron naming them. The face is cropped here, on a canvas, and becomes their photo.
  // Off screen: tried again when the camera may have cut back to them, at most VID_MAX_TRIES times in all.
  // The model picks the frame where the speaker looks forward. A crop below VID_GOOD_QUALITY (looking down at notes,
  // in profile) still fills the card, and a later try may replace it with a clearly better one.
  const VID_MAX_TRIES = 3, VID_RETRY_COOLDOWN_MS = 4000, VID_FRAME_DELAY_MS = 450, VID_GOOD_QUALITY = 0.75;
  function grabVideoFrame(maxW = 640, maxH = 360) {
    const vw = video.videoWidth, vh = video.videoHeight;
    if (!(vw > 0) || !(vh > 0) || !(video.readyState >= 2)) return null;
    try {
      const scale = Math.min(maxW / vw, maxH / vh, 1);
      const w = Math.max(1, Math.round(vw * scale)), h = Math.max(1, Math.round(vh * scale));
      const canvas = document.createElement("canvas");
      canvas.width = w; canvas.height = h;
      canvas.getContext("2d").drawImage(video, 0, 0, w, h);
      return { canvas, dataUrl: canvas.toDataURL("image/jpeg", 0.8) };
    } catch { return null; }     // e.g. a cross-origin video taints the canvas
  }
  // A coarse fingerprint of a 320x320 portrait: a 16x16 RGB grid (0-1) and a 4x4x4 colour histogram (sums to 1).
  // Null when the canvas gives no pixels (tainted, or a test mock): the duplicate guard then stays out of the way.
  const FP_GRID = 16;
  function faceFingerprint(canvas) {
    let data;
    try { data = canvas.getContext("2d").getImageData?.(0, 0, canvas.width, canvas.height)?.data; } catch { return null; }
    const w = canvas.width, h = canvas.height;
    if (!data || !data.length || data.length < w * h * 4) return null;
    const vec = new Float32Array(FP_GRID * FP_GRID * 3), hist = new Float32Array(64);
    for (let gy = 0; gy < FP_GRID; gy++) {
      for (let gx = 0; gx < FP_GRID; gx++) {
        const x0 = Math.floor(gx * w / FP_GRID), x1 = Math.max(x0 + 1, Math.floor((gx + 1) * w / FP_GRID));
        const y0 = Math.floor(gy * h / FP_GRID), y1 = Math.max(y0 + 1, Math.floor((gy + 1) * h / FP_GRID));
        let r = 0, g = 0, b = 0, n = 0;
        for (let y = y0; y < y1; y++) {
          for (let x = x0; x < x1; x++) {
            const i = (y * w + x) * 4;
            r += data[i]; g += data[i + 1]; b += data[i + 2]; n++;
            hist[(data[i] >> 6) * 16 + (data[i + 1] >> 6) * 4 + (data[i + 2] >> 6)]++;
          }
        }
        const o = (gy * FP_GRID + gx) * 3;
        vec[o] = r / n / 255; vec[o + 1] = g / n / 255; vec[o + 2] = b / n / 255;
      }
    }
    const total = hist.reduce((a, v) => a + v, 0) || 1;
    for (let i = 0; i < hist.length; i++) hist[i] /= total;
    return { vec, hist };
  }
  // Does this crop show a face already saved for ANOTHER speaker (the podium host photographed again for an
  // off-camera voice)? The same speaker's own key is skipped, so their portrait can still be upgraded.
  function sameFaceAsOther(key, fp, seat) {
    if (!fp) return false;
    for (const [otherKey, other] of VID.fingerprints) {
      if (otherKey === key) continue;
      let diff = 0, histInter = 0;
      for (let i = 0; i < fp.vec.length; i++) diff += Math.abs(fp.vec[i] - other.vec[i]);
      for (let i = 0; i < fp.hist.length; i++) histInter += Math.min(fp.hist[i], other.hist[i]);
      const mad = diff / fp.vec.length;
      const sameSpot = Boolean(seat && other.seat && Math.abs(seat.x - other.seat.x) < 0.14
        && Math.abs(seat.y - other.seat.y) < 0.14);
      if (mad <= 0.10 || (histInter >= 0.78 && mad <= 0.16) || (sameSpot && histInter >= 0.72 && mad <= 0.18)) return true;
    }
    return false;
  }
  async function videoPhoto(key, frame, seat) {
    const w = frame.width, h = frame.height;
    const side = Math.min(w, h, seat.h * h * 2.1);
    const sx = Math.min(w - side, Math.max(0, seat.x * w - side / 2));
    const sy = Math.min(h - side, Math.max(0, seat.y * h - side * 0.55));
    const c = document.createElement("canvas"); c.width = c.height = 320;
    c.getContext("2d").drawImage(frame, sx, sy, side, side, 0, 0, 320, 320);
    const fp = faceFingerprint(c);
    if (sameFaceAsOther(key, fp, seat)) return false;    // someone else's face: never a second card's photo
    const res = await fetch("/live/camera/photo", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ session: SESSION, speaker: key, jpeg: c.toDataURL("image/jpeg", 0.85) }) });
    if (res.ok && fp) VID.fingerprints.set(key, { ...fp, seat });
    return res.ok;
  }
  const videoPlaying = () => !video.paused && video.readyState >= 2 && video.videoWidth > 0 && video.videoHeight > 0;
  async function videoSpeaking(key, name) {
    if (!CFG || CFG.mic || CFG.tab_audio || !CFG.available || observer || VID.disabled) return;
    if (!key || key === "unknown" || !videoPlaying()) return;
    // one request at a time: speaker 2 waits until speaker 1's face is identified and saved, so the next
    // request can show the model that photo as someone who is NOT speaking
    // a photo from elsewhere (official, hydrated) is never replaced; a poor crop saved here may be upgraded
    const prevQ = VID.quality.get(key);
    const upgrading = prevQ != null && prevQ < VID_GOOD_QUALITY;
    if (VID.done.has(key) || VID.busy.size > 0 || (S.speakers.get(key)?.photo && !upgrading)) return;
    if ((VID.tries.get(key) || 0) >= VID_MAX_TRIES || Date.now() - (VID.lastTry.get(key) || 0) < VID_RETRY_COOLDOWN_MS) return;
    VID.busy.add(key);
    try {
      const shots = [];
      for (let i = 0; i < 3; i++) {
        if (i) await sleep(VID_FRAME_DELAY_MS);
        // they stopped talking or the video stopped: these frames would mislead, and no try is spent
        if (S.caption.key !== key || !CFG || CFG.mic || !videoPlaying()) return;
        const shot = grabVideoFrame();
        if (!shot) return;
        shots.push(shot);
      }
      VID.tries.set(key, (VID.tries.get(key) || 0) + 1);
      VID.lastTry.set(key, Date.now());
      const res = await fetch("/live/video/locate", { method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ session: SESSION, speaker: key, name: isUnknownKey(key) ? null : name,
          frames: shots.map((s) => s.dataUrl) }) });
      if (res.status === 503) { VID.disabled = true; return; }
      if (!res.ok) return;
      const r = await res.json();
      if (r.speaking_visible && r.seat) {
        const q = typeof r.photo_quality === "number" ? r.photo_quality : 1;
        const idx = Number.isInteger(r.best_frame) && r.best_frame >= 0 && r.best_frame < shots.length
          ? r.best_frame : shots.length - 1;
        // the first crop always fills the card; after that only a clearly better one replaces it
        if (prevQ == null || q >= VID_GOOD_QUALITY || q > prevQ + 0.05) {
          const ok = await videoPhoto(key, shots[idx].canvas, r.seat);
          if (ok) {
            VID.quality.set(key, q);
            if (q >= VID_GOOD_QUALITY) VID.done.add(key);     // a forward-looking portrait: never asked again
          }
        }
      }
    } catch { /* a photo is a nicety: never break the dashboard */ }
    finally { VID.busy.delete(key); }
  }

  // ------------------------------------------------------------------ boot and locale changes
  function renderSession() {
    $("pipe").querySelectorAll("[data-stage]").forEach((item) => {
      item.firstChild.nodeValue = t(`pipe.${item.dataset.stage}`);
    });
    const [leftBench, rightBench] = benchLabels(CFG);
    const benches = document.querySelector(".benches");
    benches.children[0].textContent = leftBench;
    benches.children[1].textContent = rightBench;
    const single = effectiveLayout(CFG) === "single";
    floor.classList.toggle("single", single);
    benches.hidden = single;   // .hidden, not a class: the benches are a plain element
    if (!CFG) return;

    const date = eventDay(CFG) ? fmtDate(eventDay(CFG), {
      ...(CFG.mic ? {} : { weekday: "short" }), day: "numeric", month: "short", year: "numeric", timeZone: "UTC",
    }) : t("desk.unknown");
    const cutoff = CFG.evidence_mode === "current" ? t("desk.saved_cutoff", { date: CFG.evidence_cutoff }) : "";
    $("s-sub").textContent = CFG.mic ? t("top.live_debate_date", { date }) : [date, cutoff].filter(Boolean).join(" · ");
    $("s-business").textContent = S.business ?? (CFG.mic || CFG.tab_audio ? CFG.question || "" : "");
    $("s-business").lang = I18N.sourceLang;
    const tz = CFG.timezone || "UTC";
    $("clock").title = t(CFG.mic || CFG.tab_audio ? "top.clock_local_tz" : !CFG.uk_commons ? "top.clock_elapsed"
      : CFG.country === "uk" ? "top.clock_uk" : "top.clock_chamber_tz", { tz });
  }

  function renderLocale() {
    renderSession();
    document.querySelectorAll("[data-seek]").forEach((b) => { b.title = t("timeline.play_from_here"); });
    if (CFG?.mic || video.readyState >= 1) drawPlayhead();
    renderNow();
    renderStrip();
    for (const id of S.turns.keys()) renderCard(id);
    renderQuestion();
    renderHolder();
    renderTopicFilter();
    renderBriefing();
    renderTopics();
    renderChecks();
    renderTranscriptControls();
    renderTranscript();
    if (!liveRow.hidden) renderLiveRow();
    if (S.status) onStatus(S.status);
    if (CFG?.mic) renderMicPeople();
    updateMode();
  }

  I18N.onChange(async (lang, changed = { ui: true, content: true }) => {
    renderMicSetup();
    if (!CFG) return;
    renderLocale();
    if ($("drawer") && !$("drawer").hidden) renderSittings();
    if (tour) renderTourText();
    if (quoteRun) { renderQuoteText(); focusQuote(false); }
    quoteAvailability();
    if (!changed.content) return;
    try {
      if (await hydrate() && S.briefing) writeBriefing({ background: true });
    } catch (err) {
      if (lang !== I18N.lang) return;
      listen();
      console.error(err);
    }
  });

  // ------------------------------------------------------------------ the Desk and the Chamber
  // A bare / opens the Desk (when desk.js is loaded); ?session= opens that sitting in the Chamber. Moving between
  // them keeps the page: going to the Desk leaves a running sitting (video, microphone or tab) going, and opening
  // another sitting stops the current one first. The address bar follows, and Back/Forward work.
  const DEMO = "2026-11-18-pmqs";
  let booted = false, loadSeq = 0;
  const brandName = () => (window.BRAND ? window.BRAND.name : "Marx");

  async function refreshSessions() {
    const response = await fetch("/live/sessions");
    if (response.status === 401) { location.reload(); return []; }
    const res = await response.json();
    access = res.access || null;
    readOnly = access?.role === "viewer";
    observer = readOnly || params.has("watch");
    document.body.classList.toggle("read-only", readOnly);
    if ($("intake-section")) $("intake-section").hidden = readOnly;
    if ($("desk-subtitle")) setLabel("desk-subtitle", readOnly ? "settings.viewer" : "desk.subtitle");
    if (access) I18N.renderSettings();
    SESSIONS = res.sessions || [];
    const fresh = CFG && SESSIONS.find((s) => s.id === SESSION);
    if (fresh && booted) {
      // details edited on the Desk: the title and the brief, never the media the page is already playing
      CFG = { ...CFG, title: fresh.title, question: fresh.question, briefing: fresh.briefing, context_bias: fresh.context_bias, summary: fresh.summary };
      CFG.event_date = eventDay(fresh);
      CFG.evidence_mode = fresh.evidence_mode;
      CFG.evidence_cutoff = fresh.evidence_cutoff;
      renderSession();
      $("s-title").textContent = CFG.title;
      if (!document.body.classList.contains("desk-open")) document.title = `${brandName()} · ${CFG.title}`;
    }
    DESK()?.setSessions(SESSIONS, booted ? SESSION : null);
    return SESSIONS;
  }

  function navigate(query, { push = true, replace = false } = {}) {
    if (!canRoute()) return;
    const current = new URLSearchParams(location.search);
    const next = new URLSearchParams(query);
    for (const key of ["lang", "brand", "watch"]) if (current.has(key) && !next.has(key)) next.set(key, current.get(key));
    const qs = next.toString();
    const url = `${location.pathname}${qs ? `?${qs}` : ""}`;
    if (replace) history.replaceState(null, "", url);
    else if (push && url !== `${location.pathname}${location.search}`) history.pushState(null, "", url);
  }

  // What the Desk's live dock and the palette need to know about the open sitting.
  function getLiveInfo() {
    if (!CFG || !booted) return null;
    const capture = !!(CFG.mic || CFG.tab_audio);
    return {
      id: SESSION, title: CFG.title, lang: I18N.sourceLang, kind: CFG.mic ? "mic" : CFG.tab_audio ? "tab" : "video",
      live: capturing || connecting || (!capture && wantLive && !video.paused),
      elapsed: capture ? micElapsed() : video.currentTime || 0,
    };
  }

  function showDesk({ push = true, replace = false, forget = false } = {}) {
    const desk = DESK();
    if (!desk) return;
    clearTimeout(recordStartTimer);
    if (quoteRun) closeQuote(false);
    if (tour) finishTour(false);
    closeDrawer();
    if (forget && booted) { teardown(); booted = false; CFG = null; }   // the open sitting was deleted
    desk.setSessions(SESSIONS, booted ? SESSION : null);
    desk.show();
    desk.setLiveSession(getLiveInfo());
    navigate("", { push, replace });
    document.title = `${brandName()} · ${t("desk.title")}`;
  }

  async function openSession(sessionId, { t: at = null, fresh = false, tour: tourParam = null, push = true, replace = false } = {}) {
    if (!sessionId) return;
    if (!canRoute()) {        // no History API: a plain page load
      location.search = `?session=${encodeURIComponent(sessionId)}${at != null ? `&t=${encodeURIComponent(at)}` : ""}${fresh ? "&fresh" : ""}`;
      return;
    }
    const query = new URLSearchParams({ session: sessionId });
    if (at != null && at !== "") query.set("t", String(at));
    navigate(query.toString(), { push, replace });
    DESK()?.hide();
    if (booted && sessionId === SESSION && CFG && !fresh && tourParam == null) {
      document.title = `${brandName()} · ${CFG.title}`;
      if (at != null && at !== "end" && !CFG.mic && !CFG.tab_audio && Number.isFinite(Number(at))) seekTo(Number(at));
      return;
    }
    await loadSitting(sessionId, { t: at, fresh, tour: tourParam });
  }

  // Opens a sitting: in place when the Desk routes, otherwise with a page load (the older dashboard).
  function go(sessionId, opts = {}) {
    if (DESK() && canRoute()) { openSession(sessionId, opts); return; }
    location.search = `?session=${encodeURIComponent(sessionId)}${opts.t != null ? `&t=${encodeURIComponent(opts.t)}` : ""}${opts.fresh ? "&fresh" : ""}`;
  }

  // Everything the open sitting holds: its capture, its stream, its media and the parts of the page it switched.
  function teardown() {
    clearTimeout(recordStartTimer);
    if (quoteRun) closeQuote(false);
    if (tour) finishTour(false);
    if (CFG?.tab_audio && (capturing || connecting || mic || ws)) tabStop();
    else if (CFG?.mic && (capturing || connecting || mic || ws)) micStop();
    else stop();
    if (ws) { try { ws.close(); } catch { /* already closed */ } ws = null; }
    capturing = connecting = wantLive = halted = false;
    nextCovered = null; failedAt = 0; micBase = 0; micSince = 0; scriptPos = -1;
    generation++;
    stream?.close(); stream = null; cursor = null;
    video.pause();
    video.removeAttribute("src");
    video.load();
    camStop();
    CHAPTERS = [];
    for (const [id, hidden] of [["mic", true], ["player", false], ["mic-people", false], ["cam-on", false], ["mic-restart", false],
      ["mic-brief", true], ["bigplay", false], ["p-next", true], ["jump", true], ["lower-third", true]]) $(id).hidden = hidden;
    document.querySelector(".screen").hidden = false;
    for (const id of ["p-play", "p-back", "p-fwd", "p-next", "mic-btn"]) $(id).disabled = false;
    delete $("lower-third").dataset.key;
    $("mic").classList.remove("on");
    $("tour-start").disabled = true;
    note("");
  }

  async function loadSitting(id, { t: at = null, fresh = false, tour: tourParam = null, fromUrl = false } = {}) {
    const seq = ++loadSeq;
    const again = booted;
    if (again) teardown();
    if (!SESSIONS.some((s) => s.id === id)) {
      try { await refreshSessions(); } catch { /* the list below says what is known */ }
      if (seq !== loadSeq) return;
    }
    SESSION = id;
    CFG = SESSIONS.find((s) => s.id === id) || null;
    if (!CFG) {
      booted = false;
      setLabel("s-title", "top.choose_sitting");
      renderSession();
      renderMicSetup();
      if (DESK()) showDesk({ replace: true });
      else openDrawer();
      return;
    }
    booted = true;
    I18N.setSession(CFG);
    renderMicSetup();
    if (again) resetUi();
    delete $("s-title").dataset.i18n;
    $("s-title").textContent = CFG.title;
    $("s-title").lang = I18N.sourceLang;
    setLabel("cam-on", "mic.cam_on");
    renderSession();
    DESK()?.setSessions(SESSIONS, SESSION);
    const debates = SESSIONS.filter((x) => x.mic).sort((a, b) => (a.id < b.id ? 1 : -1));
    const jump = $("jump");
    if (readOnly) jump.hidden = true;
    else if (CFG.mic) { setLabel("jump", "top.jump_parliament"); jump.onclick = async () => {
      // back to the prepared Parliament demo: same timeline, same minute, every time
      jump.disabled = true;
      try { await fetch(`/live/restore?session=${DEMO}`, { method: "POST" }); } catch { /* still go back */ }
      jump.disabled = false;
      go(DEMO, { t: "end" });
    }; jump.hidden = false; }
    else if (debates.length) { setLabel("jump", "top.jump_live_debate"); jump.onclick = () => go(debates[0].id, { fresh: true }); jump.hidden = false; }
    document.title = `${brandName()} · ${CFG.title}`;
    if (fresh && !readOnly) {
      await fetch(`/live/reset?session=${encodeURIComponent(SESSION)}`, { method: "POST" });
      if (seq !== loadSeq) return;
      if (fromUrl) {
        params.delete("fresh");
        history.replaceState(null, "", `${location.pathname}?${params}`);
      }
    }
    if (CFG.mic || CFG.tab_audio) {
      // live capture: the microphone, or a browser tab's sound. Never a recording to play.
      renderQuestion();
      await hydrate();
      if (seq !== loadSeq) return;
      if (readOnly) {
        document.querySelector(".screen").hidden = true;
        $("player").hidden = true;
        $("mic").hidden = false;
        $("cam").hidden = true;
        setLabel("mic-note", "settings.viewer");
      } else {
        if (CFG.tab_audio) setupTabAudio();
        else setupMic();
        fetch(`/live/prepare?session=${encodeURIComponent(SESSION)}`, { method: "POST" }).catch(() => {});
      }
      updateMode();
      return;
    }
    $("p-next").hidden = true;   // shown once /live/chapters lists a member to jump to
    if (CFG.available) video.src = CFG.video;
    else {
      note(null, "player.note_no_video");
      $("bigplay").hidden = true;
      for (const btn of ["p-play", "p-back", "p-fwd", "p-next"]) $(btn).disabled = true;
    }
    // t=end resumes at the first gap after the configured start.
    let start = at === "end" ? null : at != null && at !== "" ? Number(at) : CFG.start_at;
    const seekStart = () => {
      if (seq !== loadSeq) return;
      if (start != null && video.readyState >= 1) { video.currentTime = start; drawPlayhead(); updateMode(); }
    };
    video.addEventListener("loadedmetadata", seekStart, { once: true });
    if (params.has("watch")) { video.muted = true; wantLive = true; $("bigplay").hidden = true; }
    renderQuestion();
    await hydrate();
    if (seq !== loadSeq) return;
    if (start == null) {
      start = CFG.start_at || 0;
      for (const [a, b] of S.coverage || []) {
        if (a > start) break;
        start = Math.max(start, b);
      }
      seekStart();
    }
    $("tour-start").disabled = false;
    quoteAvailability();
    if (tourParam === "record") recordStartTimer = setTimeout(() => startQuote(true), 1500);
    else if (tourParam === "quote") startQuote();
    else if (tourParam != null) startTour();
    fetch(`/live/chapters?session=${encodeURIComponent(SESSION)}`).then((r) => r.json()).then((d) => {
      if (seq !== loadSeq) return;
      CHAPTERS = d.chapters || []; drawChapters();
    }).catch(() => {});
    if (!readOnly) fetch(`/live/prepare?session=${encodeURIComponent(SESSION)}`, { method: "POST" }).catch(() => {});
    updateMode();
  }

  // The guided tours start from the Desk too: on the open recording, or on the prepared demo.
  function startGuidedTour() {
    const playable = (s) => s && s.available && !s.mic && !s.tab_audio;
    if (booted && playable(CFG)) {
      openSession(SESSION);
      if (!tour) startTour();
      return;
    }
    const demo = SESSIONS.find((s) => s.id === DEMO && playable(s)) || SESSIONS.find(playable);
    if (demo) openSession(demo.id, { tour: "" });
  }
  function startQuoteTour() {
    if (booted && CFG && !CFG.mic && !CFG.tab_audio && (SESSION === maySitting || liveQuote())) {
      openSession(SESSION);
      if (!quoteRun) startQuote();
      return;
    }
    const may = SESSIONS.find((s) => s.id === maySitting && s.available);
    if (may) openSession(may.id, { tour: "quote" });
    else startGuidedTour();
  }

  window.addEventListener("popstate", () => {
    const p = new URLSearchParams(location.search);
    if (p.has("session")) openSession(p.get("session"), { t: p.get("t"), push: false });
    else if (DESK()) showDesk({ push: false });
  });

  globalThis.DESPATCH_APP = {
    get access() { return access; },
    get readOnly() { return readOnly; },
    openSession, showDesk, refreshSessions, resetCurrentSession, getLiveInfo, startGuidedTour, startQuoteTour,
  };

  async function boot() {
    await refreshSessions();
    if (DESK() && !params.has("session") && !params.has("tour")) { showDesk({ replace: true }); return; }
    let id = params.get("session") || DEMO;
    const cfg = SESSIONS.find((s) => s.id === id);
    if (!params.has("session") && !cfg?.available) {
      // a bare / without the Parliament demo opens the first recorded sitting that can play
      const fallback = SESSIONS.find((s) => s.available && !s.mic && !s.tab_audio) || SESSIONS.find((s) => s.available);
      if (fallback) id = fallback.id;
    }
    if (!params.has("session") && !params.has("t") && id === DEMO) params.set("t", "end");
    await loadSitting(id, {
      t: params.has("t") ? params.get("t") : null, fresh: params.has("fresh"),
      tour: params.has("tour") ? params.get("tour") : null, fromUrl: true,
    });
  }
  boot().catch((err) => {
    setLabel("s-title", "top.could_not_load");
    note(String(err));
    if (DESK() && !booted) DESK().refresh();
  });
})();
