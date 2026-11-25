/* Marx dashboard.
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
  let observer = params.has("watch");   // also set when the server itself is listening (server ingest)
  const UK = new Intl.DateTimeFormat("en-GB", { timeZone: "Europe/London", hour: "2-digit", minute: "2-digit", second: "2-digit", hourCycle: "h23" });

  const ICON = {
    supported: '<path d="M2.5 6.5l2.3 2.3L9.5 3.8"/>',
    contradicted: '<path d="M3 3l6 6M9 3l-6 6"/>',
    misleading: '<path d="M6 2.2v4.6M6 9.2v.4"/>',
    context: '<path d="M6 5.4v4M6 2.6v.4"/>',
    unverified: '<path d="M4.3 4.3a1.8 1.8 0 113 1.4c-.8.5-1.3.9-1.3 1.8M6 9.4v.3"/>',
    checking: '<path d="M6 1.5a4.5 4.5 0 104.5 4.5"/>',
  };
  const LABEL = { supported: "True", contradicted: "False", misleading: "Misleading", context: "Needs context", unverified: "Can't verify", checking: "Checking" };
  const MEANING = {
    supported: "Official sources back this up.",
    contradicted: "Official sources say otherwise.",
    misleading: "Partly true, but leaves a false impression.",
    context: "True as far as it goes, but the full picture is different.",
    unverified: "No official source found that settles it yet.",
  };
  const ORDER = ["contradicted", "misleading", "supported", "context", "unverified", "checking"];

  // ------------------------------------------------------------------ state
  let CFG = null, SESSION = null, SESSIONS = [];
  const S = {};
  let tour = null;
  function blank() {
    Object.assign(S, {
      speakers: new Map(), turns: new Map(), claims: new Map(), checks: new Map(), points: new Map(),
      topics: new Map(), divisions: new Map(), holder: null, coverage: [], status: null, positions: new Map(),
      caption: { key: null, name: "", side: null, turn: null, words: [], all: [], started: 0, t: 0, at: 0 },
      open: new Set(), more: new Set(), speech: new Set(), topic: null, checkFilter: null, nowTurn: -1, voting: false,
      seenAt: new Map(), took: new Map(), briefing: null, handoffs: new Map(),
    });
  }
  blank();
  let CHAPTERS = [];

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
    if (!p?.party || p.party === "Speaker") return "";
    if (p.party.length > 18 && p.party_abbr) return p.party_abbr;
    return p.party.replace(" (Co-op)", "");
  }
  function roleOf(p, turn) {
    if (CFG?.uk_commons === false && (p?.role || turn?.role)) return p?.role || turn.role;
    if (p?.kind === "chair" || turn?.side === "chair") return p?.holder ? `Speaker of the House, ${p.holder}` : "Speaker of the House";
    const feedRole = (p?.role || turn?.role || "").replace(/^The /, "");
    if (feedRole) return feedRole;
    const lead = (p?.posts || [])[0];
    if (lead) return lead.name.split(",")[0];
    return p?.member_id ? "Backbench MP" : "";
  }
  function roleLine(p, turn) {
    const role = roleOf(p, turn), party = shortParty(p);
    if (!party || role.includes(party) || (p?.party_abbr && role.includes(p.party_abbr))) return role;
    return role ? `${party}, ${role}` : party;
  }
  function profileFor(key, fallback) {
    return S.speakers.get(key) || (fallback ? { name: fallback.speaker || fallback.name, party: fallback.party, role: fallback.role,
      constituency: fallback.constituency, kind: fallback.side === "chair" ? "chair" : "member" } : null);
  }
  const displayName = (p, key) => (key === "unknown" ? "Unidentified member" : p?.name || "Unknown");
  const surname = (n) => (n || "").replace(/^(Sir|Dame|Dr|Mr|Mrs|Ms|Lord)\s+/, "").split(/\s+/).pop();
  function initials(name) { if (!name || /^Unidentified|^Unknown/.test(name)) return "?"; return name.replace(/^(Sir|Dame|Dr|Mr|Mrs|Ms) /, "").split(/\s+/).map((w) => w[0]).slice(0, 2).join(""); }
  function avatar(p, size = "") {
    const img = p?.photo ? `<img src="${esc(p.photo)}" alt="" loading="lazy">` : `<span class="ini">${esc(initials(p?.name))}</span>`;
    return `<span class="ava ${size}" style="--ring:${partyColour(p)}">${img}</span>`;
  }
  function ukTime(t) {
    if (!CFG) return "--:--:--";
    if (!CFG.uk_commons) return new Date(Math.max(0, t) * 1000).toISOString().slice(11, 19);
    return UK.format(new Date(Date.parse(CFG.clip_start_utc) + Math.max(0, t) * 1000));
  }
  const hhmm = (t) => CFG?.uk_commons === false ? ukTime(t).replace(/^00:/, "") : ukTime(t).slice(0, 5);
  const trim = (s, n) => { s = (s || "").trim(); return s.length > n ? s.slice(0, n - 1).replace(/\s+\S*$/, "") + "…" : s; };
  const ATTRIB = /^(stated|said|asked|argued|claimed|noted|described|warned|announced|cited|expressed|highlighted|suggested|emphasi[sz]ed|referred to|acknowledged|thanked|called|urged|asserted|confirmed|criticised|criticized|questioned|pointed out|insisted|explained|reiterated|committed|accused|praised|welcomed|rejected|defended|mentioned|added|observed|recalled|indicated)\s+(that\s+|whether\s+|if\s+|for\s+)?/i;
  function pointText(c) {
    const p = S.points.get(c.id)?.point;
    if (p) return p;
    const s = (c.argument || "").replace(ATTRIB, "");
    return s ? s[0].toUpperCase() + s.slice(1) : c.argument;
  }
  function pending(k) {
    if (!k) return true;
    if (k.final === false) return true;
    if (k.final === true) return false;
    return /^Checking sources\.?$/.test(k.summary || "") || /in progress/i.test(k.summary || "");
  }
  const checkable = (c) => c.checkable || c.prechecked;
  function verdictOf(c) {
    if (!checkable(c)) return null;
    const k = S.checks.get(c.id);
    return pending(k) ? "checking" : (LABEL[k.status] ? k.status : "unverified");
  }
  function badge(status, label = LABEL[status]) {
    if (!status) return "";
    const cls = status === "checking" ? "checking" : `v-${status}`;
    return `<span class="verdict ${cls}"><svg viewBox="0 0 12 12" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round">${ICON[status]}</svg>${esc(label)}</span>`;
  }
  function stance(pos) {
    const [f, a] = CFG?.stance_labels || ["For", "Against"];
    switch (pos) {
      case "for": return { group: "for", label: f, lean: false };
      case "against": return { group: "against", label: a, lean: false };
      case "lean_for": return { group: "for", label: `${f} (leaning)`, lean: true };
      case "lean_against": return { group: "against", label: `${a} (leaning)`, lean: true };
      case "undecided": return { group: "unclear", label: "Undecided", lean: false };
      default: return null;
    }
  }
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
  const lane = (side) => (side === "government" ? "gov" : "opp");
  function whenBtn(t) { return `<button class="when" type="button" data-seek="${t}" title="Play from here">${hhmm(t)}</button>`; }
  function whoHtml(p, key, turn) {
    return `<div class="who">${avatar(p)}<div class="who-text"><span class="who-name">${esc(displayName(p, key))}${idBadge(turn)}</span><span class="who-role">${esc(roleLine(p, turn))}</span></div></div>`;
  }
  // how sure we are of the name (B3): only shown when it is not confirmed, so the norm stays quiet
  function idBadge(turn) {
    const st = turn?.speaker_status;
    if (!st || st === "confirmed") return "";
    const pct = turn.speaker_confidence != null ? ` ${Math.round(turn.speaker_confidence * 100)}%` : "";
    const why = turn.speaker_reason ? `: ${turn.speaker_reason}` : "";
    const alt = (turn.speaker_candidates || []).slice(0, 3).map((c) => `${c.name} ${Math.round((c.p || 0) * 100)}%`).join(", ");
    const label = st === "probable" ? `Probably${pct}` : "Name not confirmed";
    const tip = `${label}${why}${alt ? `. Candidates: ${alt}` : ""}`;
    return ` <span class="id-badge id-${esc(st)}" title="${esc(tip)}" aria-label="${esc(tip)}">${esc(label)}</span>`;
  }
  const WORKING = `<p class="status" role="status" aria-label="Working out what they said"><span class="dots"><i></i><i></i><i></i></span></p><div class="shimmer"></div><div class="shimmer short"></div>`;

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
      row.innerHTML = `<p class="note"><b>${hhmm(turn.t_start)} ${esc(turn.speaker)}</b>“${esc(trim(turn.text, 150))}”</p>`;
    } else {
      const card = document.createElement("article");
      card.className = `card ${lane(turn.side)}${waited ? "" : " enter"}`;
      card.dataset.turn = turn.id;
      if (!waited) card.addEventListener("animationend", () => card.classList.remove("enter"), { once: true });
      if (turn.side === "government") { row.append(card); row.insertAdjacentHTML("beforeend", whenBtn(turn.t_start) + "<span></span>"); }
      else { row.insertAdjacentHTML("beforeend", "<span></span>" + whenBtn(turn.t_start)); row.append(card); }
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
      ? `<div class="who">${avatar(p, "sm")}<div class="who-text"><span class="who-name">${esc(displayName(p, t.speaker_key))}</span><span class="who-role">continues</span></div></div>`
      : whoHtml(p, t.speaker_key, t);
    if (ins.headline) html += `<p class="headline">${esc(ins.headline)}</p>`;
    const reply = ins.responds_to && S.turns.get(ins.responds_to);
    if (reply?.turn && reply.turn.side !== "chair") {
      const who = esc(surname(reply.turn.speaker));
      if (ins.answer === "direct") html += `<p class="context-line">Answering ${who}: <span class="ans direct">answered the question.</span></p>`;
      else if (ins.answer === "partial") html += `<p class="context-line">Answering ${who}: <span class="ans partial">partly answered.</span> ${esc(ins.answer_note)}</p>`;
      else if (ins.answer === "not_addressed") html += `<p class="context-line">Answering ${who}: <span class="ans none">did not answer.</span> ${esc(ins.answer_note)}</p>`;
      else html += `<p class="context-line">Replying to ${who}.</p>`;
    }
    const st = stance(ins.position);
    if (st && CFG?.question) html += `<p class="context-line"><span class="stance ${st.group}${st.lean ? " lean" : ""}">${esc(st.label)}</span> ${esc(ins.position_reason || "")}</p>`;

    const claims = e.claims.map((c) => S.claims.get(c)).filter(Boolean);
    let foot = "";
    if (claims.length) {
      const all = S.more.has(id) || S.topic || claims.length <= 4;
      const keep = all ? new Set(claims.map((c) => c.id))
        : new Set([...claims].sort((a, b) => (checkable(b) - checkable(a)) || 0).slice(0, 4).map((c) => c.id));
      html += `<ul class="points">${claims.filter((c) => keep.has(c.id) || S.open.has(c.id)).map(pointHtml).join("")}</ul>`;
      const hidden = claims.length - keep.size;
      if (hidden > 0) foot += `<button class="more" type="button" data-more>Show ${hidden} more point${hidden > 1 ? "s" : ""}</button>`;
      else if (S.more.has(id) && claims.length > 4) foot += `<button class="more" type="button" data-more>Show fewer</button>`;
    } else if (ins.analysis === "done" || ins.analysis === "failed") {
      if (!ins.headline) html += `<p class="status">${ins.analysis === "failed" ? "Could not analyse this speech." : "Nothing to note (a tribute or procedure)."}</p>`;
    } else {
      html += WORKING;
    }
    foot += `<button class="speech-toggle" type="button" data-speech>${S.speech.has(id) ? "Hide the full speech" : "Read the full speech"}</button>`;
    if (CFG?.parliamentlive_event) foot += `<button class="speech-toggle" type="button" data-clip>Copy official clip link</button>`;
    html += `<div class="card-foot">${foot}</div>`;
    if (S.speech.has(id)) html += `<p class="speech">${esc(t.text)}</p>`;
    e.card.classList.toggle("quiet", !claims.length && !ins.headline && ins.analysis === "done");
    e.card.innerHTML = html;
    applyFilter(e);
    scheduleLinks();
  }

  // H1: the official parliamentlive.tv player, cut to this speech (no video leaves Parliament's site)
  function clipUrl(t) {
    const base = Date.parse(CFG.clip_start_utc);
    const iso = (s) => new Date(base + Math.max(0, s) * 1000).toISOString().replace(/\.\d{3}Z$/, "+00:00");
    return `https://videoplayback.parliamentlive.tv/Player/Index/${CFG.parliamentlive_event}?in=${encodeURIComponent(iso(t.t_start - 2))}&out=${encodeURIComponent(iso(t.t_end + 2))}`;
  }
  async function copyClip(id, btn) {
    const t = S.turns.get(id)?.turn;
    if (!t) return;
    const url = clipUrl(t);
    try { await navigator.clipboard.writeText(url); btn.textContent = "Clip link copied"; }
    catch { window.prompt("Copy the clip link", url); }
    setTimeout(() => { btn.textContent = "Copy official clip link"; }, 2500);
  }

  function pointHtml(c) {
    const open = S.open.has(c.id);
    const v = verdictOf(c);
    let proof = "";
    if (open) {
      const k = S.checks.get(c.id);
      proof += `<div class="proof v-${v && v !== "checking" ? v : "none"}">`;
      if (v && v !== "checking") {
        proof += `<p class="concl">${LABEL[v]}. ${esc(k.conclusion || MEANING[v])}</p>`;
        if (S.took.has(c.id)) proof += `<p class="took">Checked live in ${S.took.get(c.id)} s, against ${k.sources?.length || 0} official source${k.sources?.length === 1 ? "" : "s"}.</p>`;
        if (k.summary && k.summary !== k.conclusion) proof += `<p class="summ">${esc(k.summary)}</p>`;
        if (k.sources?.length) {
          proof += `<h4>Source</h4>` + k.sources.slice(0, 2).map((s) => `<p class="src"><a href="${esc(s.url)}" target="_blank" rel="noopener">${esc(s.label || s.url)}</a>${s.publisher ? `, ${esc(s.publisher)}` : ""}${s.date ? ` (${esc(s.date)})` : ""}</p>${s.quote ? `<blockquote>“${esc(s.quote)}”</blockquote>` : ""}`).join("");
        }
      } else if (v === "checking") {
        proof += `<p class="concl">Checking against official sources…</p><p class="summ">Official documents and statistics are searched as soon as the point is made. The verdict appears here.</p>`;
      } else {
        proof += `<p class="summ">An opinion, question or commitment, not a factual claim, so it is not fact-checked.</p>`;
      }
      if (c.quote) proof += `<h4>What they said</h4><blockquote>“${esc(c.quote)}”</blockquote>`;
      if (c.context?.length) proof += `<h4>Explained</h4><dl>${c.context.map((n) => `<dt>${esc(n.term)}:</dt> <dd>${esc(n.explanation)}</dd>`).join("")}</dl>`;
      proof += `<h4>Topic</h4><p class="src">${esc(c.topic)}</p></div>`;
    }
    return `<li class="pt${open ? " open" : ""}" data-claim="${esc(c.id)}" data-topic="${esc(c.topic_id)}">
      <button class="pt-row" type="button" aria-expanded="${open}"><span class="pt-text">${esc(pointText(c))}</span>${badge(v)}</button>${proof}</li>`;
  }

  floor.addEventListener("click", (ev) => {
    const seek = ev.target.closest("[data-seek]");
    if (seek) { seekTo(Number(seek.dataset.seek)); return; }
    const card = ev.target.closest(".card[data-turn]");
    if (!card) return;
    const id = card.dataset.turn;
    if (ev.target.closest("[data-more]")) { S.more.has(id) ? S.more.delete(id) : S.more.add(id); renderCard(id); return; }
    if (ev.target.closest("[data-speech]")) { S.speech.has(id) ? S.speech.delete(id) : S.speech.add(id); renderCard(id); return; }
    if (ev.target.closest("[data-clip]")) { copyClip(id, ev.target.closest("[data-clip]")); return; }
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
    const t = topicId && (S.topics.get(topicId)?.title || [...S.claims.values()].find((c) => c.topic_id === topicId)?.topic);
    $("filter").hidden = !topicId;
    $("filter-name").textContent = t || "";
    for (const id of S.turns.keys()) renderCard(id);
  }
  $("filter-clear").onclick = () => setTopicFilter(null);

  // live "speaking now" card on the floor
  let liveTimer = null;
  function renderLiveRow() {
    const c = S.caption;
    if (!c.key || c.side === "chair") { liveRow.hidden = true; return; }
    const p = profileFor(c.key, { speaker: c.name, side: c.side });
    const secs = Math.max(0, Math.round(c.t - c.started));
    const clock = `${Math.floor(secs / 60)}:${String(secs % 60).padStart(2, "0")}`;
    const sig = `${c.key}|${c.side}|${p?.photo || ""}|${p?.name || ""}|${roleLine(p, { side: c.side })}`;
    if (liveRow.dataset.sig !== sig) {
      const card = `<article class="card ${lane(c.side)} speaking" style="--ring:${partyColour(p)}">
        ${whoHtml(p, c.key, { side: c.side })}
        <p class="status"><span class="wave"><i></i><i></i><i></i><i></i></span><span>Speaking for <span class="live-clock">${clock}</span>. Their points appear as soon as they finish.</span></p></article>`;
      liveRow.innerHTML = c.side === "government" ? card + `<span class="when">now</span><span></span>` : `<span></span><span class="when">now</span>` + card;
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
      const card = `<article class="card ${lane(c.side)}" style="--ring:${partyColour(p)}">${whoHtml(p, c.key, { side: c.side })}${WORKING}</article>`;
      const row = document.createElement("div");
      row.className = "row";
      row.innerHTML = c.side === "government" ? card + whenBtn(c.started) + "<span></span>" : "<span></span>" + whenBtn(c.started) + card;
      insertRow(row, c.started);
      // a paused stream closes the turn after 45 s; past two minutes the turn is not coming: give up
      S.handoffs.set(id, { row, timer: setTimeout(() => dropHandoff(id), 120000) });
    }
    liveRow.hidden = true;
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
    const box = floor.getBoundingClientRect(), mid = box.width / 2, paths = [];
    links.setAttribute("viewBox", `0 0 ${box.width} ${floor.scrollHeight}`);
    for (const e of S.turns.values()) {
      const target = e.insight?.responds_to && S.turns.get(e.insight.responds_to);
      if (!e.card || !target?.card || e.card.classList.contains("dim")) continue;
      const a = e.card.getBoundingClientRect(), b = target.card.getBoundingClientRect();
      if (!a.height || !b.height) continue;
      const ax = e.card.classList.contains("gov") ? a.right - box.left : a.left - box.left;
      const bx = target.card.classList.contains("gov") ? b.right - box.left : b.left - box.left;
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
    const words = turns.reduce((n, e) => n + (e.turn.text || "").split(/\s+/).length, 0);
    // questions left unanswered, rated the same way as the Answers tab
    const dodged = window.MarxExtras
      ? window.MarxExtras.answers().filter((x) => x.at.speaker_key === key && x.quality === "clear_non_reply").length
      : turns.filter((e) => e.insight?.answer === "not_addressed").length;
    const topics = [...new Set(claims.map((c) => c.topic))].slice(0, 3);
    return { speeches: turns.filter((e) => !e.turn.continues).length, points: claims.length, verdicts, last, words, dodged, topics };
  }
  function renderHolder() {
    const h = S.holder;
    if (!h) return;
    const p = profileFor(h.key, { speaker: h.name, side: h.kind === "chair" ? "chair" : null, role: h.role, party: h.party, constituency: h.constituency });
    const chair = h.kind === "chair";
    const pos = S.positions.get(h.key);
    const st = pos && stance(pos.position);
    const years = p?.mp_since ? `MP since ${p.mp_since.slice(0, 4)}` : "";
    const meta = CFG?.mic ? "Recognised by voice" : [shortParty(p) || (p?.party !== "Speaker" ? p?.party : ""), p?.constituency, years].filter(Boolean).join(" · ");
    const rows = [];
    const e = p?.election;
    if (e && !chair) rows.push(["Seat", `${esc(e.result || "")}${e.title ? `, ${esc(e.title.replace(" General Election", ""))}` : ""}. Majority ${Number(e.majority).toLocaleString("en-GB")}${e.majority_pct ? ` (${e.majority_pct}%)` : ""}${e.majority_pct && e.majority_pct < 10 ? ' <span class="tag">marginal</span>' : ""}`]);
    const s2 = speakerStats(h.key);
    if (!chair && s2.speeches) {
      const v = s2.verdicts;
      const vv = ["supported", "contradicted", "misleading", "context"].filter((k) => v[k]).map((k) => `<span class="mini v-${k}">${v[k]} ${LABEL[k].toLowerCase()}</span>`).join(" ");
      rows.push(["Today", `${s2.speeches} speech${s2.speeches > 1 ? "es" : ""}, ${s2.points} point${s2.points === 1 ? "" : "s"}${s2.dodged ? `, ${s2.dodged} question${s2.dodged > 1 ? "s" : ""} not answered` : ""}${vv ? `<br>${vv}` : ""}`]);
    }
    if (st && CFG?.question) rows.push(["Position", `<span class="stance ${st.group}${st.lean ? " lean" : ""}">${esc(st.label)}</span> ${esc(pos.reason || "")}`]);
    if (s2.last) rows.push(["Latest", esc(s2.last.insight.headline)]);
    const hasVotes = (p?.recent_votes || []).length > 0;
    if (s2.topics.length && rows.length < 4) rows.push(["On", esc(s2.topics.join(", "))]);
    const extraPosts = (p?.posts || []).slice(1, 3).map((x) => x.name.split(",")[0]);
    if (extraPosts.length && !chair && !hasVotes && rows.length < 5) rows.push(["Also", esc(extraPosts.join("; "))]);
    if (p?.committees?.length && !chair && !hasVotes && rows.length < 5) rows.push(["Committees", esc(p.committees.slice(0, 2).join("; "))]);
    const votes = (p?.recent_votes || []).slice(0, rows.length > 3 ? 0 : rows.length > 2 ? 2 : 3).map((v) => `<li><span class="d">${new Date(v.date).toLocaleDateString("en-GB", { day: "numeric", month: "short" })}</span><span class="t" title="${esc(v.title)}">${esc(cleanTitle(v.title))}</span><span class="vote ${v.vote === "Aye" ? "aye" : "no"}">${v.vote === "Aye" ? "Voted aye" : "Voted no"}</span></li>`).join("");
    const html = `
      <div class="ns-top">${avatar(p, "lg")}
        <div class="ns-id"><span class="ns-label">Speaking since ${hhmm(h.t)}</span>
          <span class="ns-name">${esc(p?.name || h.name)}</span>
          <span class="ns-role">${esc(roleOf(p, { role: h.role, side: chair ? "chair" : null }))}</span>
          <span class="ns-meta"><span class="dot" style="--c:${partyColour(p)}"></span>${esc(meta)}</span></div></div>
      ${rows.length ? `<dl class="ns-facts">${rows.map(([k, v]) => `<dt>${k}</dt><dd>${v}</dd>`).join("")}</dl>` : ""}
      ${votes ? `<p class="ns-sub">Recent votes on this subject</p><ul class="ns-votes">${votes}</ul>` : ""}`;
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
      if (ins.position && !["unclear", "not_stated"].includes(ins.position)) {
        out.set(e.turn.speaker_key, { position: ins.position, reason: ins.position_reason || "", quote: ins.position_quote || "" });
      }
    }
    return out;
  }
  function renderScorecard() {
    // sittings without a motion (PMQs, statements): who spoke, who answered, whose facts held up
    const by = new Map();
    for (const e of S.turns.values()) {
      const t = e.turn;
      if (!t || t.side === "chair" || t.speaker_key === "unknown") continue;
      const r = by.get(t.speaker_key) || { key: t.speaker_key, turn: t, speeches: 0, words: 0, ans: {}, v: {} };
      if (!t.continues) r.speeches++;   // a speech resumed after an interruption is the same speech
      r.words += (t.text || "").split(/\s+/).length;
      if (!window.MarxExtras && ["direct", "partial", "not_addressed"].includes(e.insight?.answer)) r.ans[e.insight.answer] = (r.ans[e.insight.answer] || 0) + 1;
      e.claims.map((c) => S.claims.get(c)).filter(Boolean).forEach((c) => { const v = verdictOf(c); if (v && v !== "checking" && v !== "unverified") r.v[v] = (r.v[v] || 0) + 1; });
      by.set(t.speaker_key, r);
    }
    // same ratings as the Answers tab (CLARITY pairs, or the Reader's rating for older sittings)
    const AS = { clear_reply: "direct", ambivalent: "partial", clear_non_reply: "not_addressed" };
    for (const x of window.MarxExtras?.answers() || []) {
      const r = by.get(x.at.speaker_key);
      if (r && AS[x.quality]) r.ans[AS[x.quality]] = (r.ans[AS[x.quality]] || 0) + 1;
    }
    const rows = [...by.values()].sort((a, b) => b.words - a.words).slice(0, 6);
    $("q-text").textContent = "Scorecard";
    $("groups").innerHTML = rows.length ? `<ul class="score">${rows.map((r) => {
      const p = profileFor(r.key, r.turn);
      const ans = r.ans.direct || r.ans.partial || r.ans.not_addressed
        ? `<span>Answers: <b class="ok">${r.ans.direct || 0} direct</b>, <b class="part">${r.ans.partial || 0} partial</b>, <b class="no">${r.ans.not_addressed || 0} not answered</b></span>` : "";
      const vs = ["supported", "contradicted", "misleading", "context"].filter((k) => r.v[k]).map((k) => `<span class="mini v-${k}">${r.v[k]} ${LABEL[k].toLowerCase()}</span>`).join(" ");
      return `<li>${avatar(p, "sm")}<div><b>${esc(p?.name || r.turn.speaker)}</b> <span class="muted">${r.speeches} speech${r.speeches > 1 ? "es" : ""}</span>${ans}${vs ? `<span>Fact-checks: ${vs}</span>` : ""}</div></li>`;
    }).join("")}</ul>`
      : '<p class="q-note">Who spoke, how they answered and whose facts held up appears here as the sitting goes on.</p>';
  }
  function renderQuestion() {
    S.positions = positions();
    if (!CFG?.question) { $("question").hidden = false; renderScorecard(); return; }
    $("question").hidden = false;
    $("q-text").textContent = CFG.question;
    const speakers = new Map();
    for (const e of S.turns.values()) {
      const t = e.turn;
      if (t && t.side !== "chair" && t.speaker_key !== "unknown") speakers.set(t.speaker_key, t);
    }
    const groups = { for: [], against: [], unclear: [] };
    for (const [k, t] of speakers) {
      const pos = S.positions.get(k), st = pos && stance(pos.position);
      groups[st ? st.group : "unclear"].push({ k, t, pos, st });
    }
    const [fl, al] = CFG.stance_labels || ["For", "Against"];
    const face = ({ k, t, pos, st }) => {
      const p = profileFor(k, t);
      const tip = pos ? `${pos.reason}${pos.quote ? ` “${pos.quote}”` : ""}` : "Has not said enough to tell yet";
      return `<span class="face${st?.lean ? " lean" : ""}" title="${esc(tip)}">${avatar(p, "sm")}${esc(surname(p?.name || t.speaker))}${st?.lean ? " <em>leaning</em>" : ""}</span>`;
    };
    const block = (cls, label, list) => `<div class="group ${cls}"><span class="g-label">${esc(label)}</span><div class="faces">${list.length ? list.map(face).join("") : '<span class="none">Nobody yet</span>'}</div></div>`;
    $("groups").innerHTML = block("for", fl, groups.for) + block("against", al, groups.against) +
      (groups.unclear.length ? block("unclear", "Not clear yet", groups.unclear) : "") +
      `<p class="q-note">Worked out live from what each speaker says, not from their party. Hover a name to see why.</p>`;
    const results = [...S.divisions.values()].filter((d) => d.status === "result");
    const main = results.filter((d) => /main motion/i.test(d.title || "")).pop() || (results.length === 1 ? results[0] : null);
    if (main) renderResult(main);
  }
  function renderResult(d) {
    const total = (d.ayes || 0) + (d.noes || 0) || 1;
    let matched = 0, compared = 0;
    const rows = Object.entries(d.votes || {}).filter(([k]) => S.positions.has(k)).map(([k, vote]) => {
      const pos = S.positions.get(k).position;
      const expected = pos.endsWith("for") ? "Aye" : pos.endsWith("against") ? "No" : null;
      const counted = expected && vote !== "Did not vote";
      if (counted) { compared++; if (expected === vote) matched++; }
      const p = profileFor(k);
      return `<li>${avatar(p, "sm")}<span>${esc(p?.name || k)}</span><span class="vote ${vote === "Aye" ? "aye" : vote === "No" ? "no" : "dnv"}">${esc(vote)}</span>${counted ? (expected === vote ? '<span class="ok">as read live</span>' : '<span class="miss">not as read</span>') : ""}</li>`;
    }).join("");
    $("result").hidden = false;
    $("result").innerHTML = `
      <p class="r-head">${d.ayes > d.noes ? "Approved" : "Rejected"} by ${Math.abs(d.ayes - d.noes)} votes</p>
      <div class="r-bar"><i class="ay" style="width:${(d.ayes / total) * 100}%"></i><i class="no" style="width:${(d.noes / total) * 100}%"></i></div>
      <p class="r-nums"><span>Ayes ${d.ayes}</span><span>Noes ${d.noes}</span></p>
      ${compared ? `<p class="r-match">The live reading matched ${matched} of ${compared} speakers' votes.</p><ul class="r-list">${rows}</ul>` : ""}
      <p class="r-src"><a href="${esc(d.source)}" target="_blank" rel="noopener">Division ${esc(d.number)} on Commons Votes</a></p>`;
  }

  // ------------------------------------------------------------------ right now
  function setNow(text, kind = "") {
    const el = $("now-text");
    if (!text || el.textContent === text) return;
    el.classList.remove("swap"); void el.offsetWidth; el.classList.add("swap");
    el.textContent = text;
    $("rightnow").dataset.kind = kind;
  }

  // ------------------------------------------------------------------ topics view
  function renderTopics() {
    const byTopic = new Map();
    for (const c of S.claims.values()) {
      const t = byTopic.get(c.topic_id) || { id: c.topic_id, label: c.topic, claims: [] };
      t.claims.push(c);
      byTopic.set(c.topic_id, t);
    }
    const list = [...byTopic.values()].sort((a, b) => b.claims.length - a.claims.length);
    $("n-topics").textContent = list.length || "";
    $("topics-empty").hidden = list.length > 0;
    $("topics").innerHTML = list.map((t) => {
      const brief = S.topics.get(t.id);
      const flagged = t.claims.filter((c) => ["contradicted", "misleading"].includes(verdictOf(c))).length;
      const foot = `<footer><span>${t.claims.length} point${t.claims.length > 1 ? "s" : ""}${flagged ? `, ${flagged} flagged by the fact-check` : ""}</span><button type="button" data-topic="${esc(t.id)}">Show in timeline</button></footer>`;
      if (brief) {
        const sides = (brief.sides || []).map((s) => {
          const key = [...S.speakers.values()].find((p) => surname(p.name) === surname(s.speaker))?.id;
          const p = key ? S.speakers.get(key) : { name: s.speaker };
          const label = s.stance === "for" ? CFG?.stance_labels?.[0] : s.stance === "against" ? CFG?.stance_labels?.[1] : s.stance === "asking" ? "Asking" : "";
          return `<li>${avatar(p, "sm")}<div><span class="nm">${esc(s.speaker)}${label ? ` <span class="stance ${s.stance === "for" ? "for" : s.stance === "against" ? "against" : "undecided"}">${esc(label)}</span>` : ""}</span><p>${esc(s.says)}</p></div></li>`;
        }).join("");
        return `<article class="topic"><h3>${esc(brief.title || t.label)}</h3><p class="what">${esc(brief.what_it_is)}</p>
          <p class="arg">${esc(brief.the_argument)}</p><ul class="sides">${sides}</ul>
          ${brief.where_it_stands ? `<p class="stand"><b>Where it stands:</b> ${esc(brief.where_it_stands)}</p>` : ""}${foot}</article>`;
      }
      const bySpeaker = new Map();
      for (const c of t.claims) { const l = bySpeaker.get(c.speaker) || []; l.push(c); bySpeaker.set(c.speaker, l); }
      const sides = [...bySpeaker].map(([name, cs]) => {
        const p = S.speakers.get(cs[0].speaker_key) || { name };
        return `<li>${avatar(p, "sm")}<div><span class="nm">${esc(name)}</span><p>${esc(pointText(cs[cs.length - 1]))}</p></div></li>`;
      }).join("");
      return `<article class="topic pending"><h3>${esc(t.label)}</h3><p class="what">The summary of this topic is written once a second point is made on it.</p><ul class="sides">${sides}</ul>${foot}</article>`;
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
      `<button type="button" data-filter="${s}" aria-pressed="${S.checkFilter === s}" class="v-${s}"><i></i>${counts[s]} ${LABEL[s]}</button>`).join("") : "";
    const shown = items.filter((i) => !S.checkFilter || i.v === S.checkFilter)
      .sort((a, b) => ORDER.indexOf(a.v) - ORDER.indexOf(b.v) || b.c.t_audio - a.c.t_audio);
    $("checks").innerHTML = shown.map(({ c, v }) => {
      const k = S.checks.get(c.id);
      const src = v !== "checking" && k?.sources?.length ? k.sources.slice(0, 2).map((s) => `<div class="fc-src">Source: <a href="${esc(s.url)}" target="_blank" rel="noopener">${esc(s.label || s.url)}</a>${s.quote ? `<blockquote>“${esc(s.quote)}”</blockquote>` : ""}</div>`).join("") : "";
      const concl = v === "checking" ? "Searching official sources…" : (k?.conclusion || MEANING[v]) + (k?.summary && k.summary !== k.conclusion ? ` ${k.summary}` : "");
      return `<article class="fc">${badge(v)}<div><p class="fc-who">${esc(c.speaker)}, ${hhmm(c.t_audio)}</p>
        <p class="fc-claim">${esc(pointText(c))}</p><p class="fc-concl">${esc(concl)}</p>
        ${c.quote ? `<p class="fc-said">“${esc(trim(c.quote, 220))}”</p>` : ""}${src}
        <button class="fc-go" type="button" data-claim="${esc(c.id)}">See it in the timeline</button></div></article>`;
    }).join("");
  }
  $("check-summary").addEventListener("click", (ev) => {
    const b = ev.target.closest("[data-filter]");
    if (!b) return;
    S.checkFilter = S.checkFilter === b.dataset.filter ? null : b.dataset.filter;
    renderChecks();
  });
  $("checks").addEventListener("click", (ev) => {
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
  function renderTranscript() {
    const view = $("view-transcript");
    const atBottom = view.scrollHeight - view.scrollTop - view.clientHeight < 80;
    const rows = [...S.turns.values()].filter((e) => e.turn).sort((a, b) => a.turn.t_start - b.turn.t_start).map((e) => {
      const t = e.turn, p = profileFor(t.speaker_key, t);
      let words = esc(t.text);
      const quote = quoteRun?.c?.turn_id === t.id ? quoteRun.words : tour?.claim?.quote;
      const at = quote ? t.text.toLowerCase().indexOf(quote.toLowerCase()) : -1;
      if (at >= 0) {
        words = esc(t.text.slice(0, at)) + "<mark>" + esc(t.text.slice(at, at + quote.length)) + "</mark>" + esc(t.text.slice(at + quote.length));
      }
      return `<div class="tr" data-turn="${esc(t.id)}"><button class="when" type="button" data-seek="${t.t_start}" title="Play from here">${hhmm(t.t_start)}</button>
        <div><p class="tr-who">${esc(displayName(p, t.speaker_key))} <span>${esc(roleLine(p, t))}</span></p><p class="tr-text">${words}</p></div></div>`;
    });
    const c = S.caption;
    if (c.key && c.all.length && Date.now() - c.at < 8000) {
      const p = profileFor(c.key, { speaker: c.name, side: c.side });
      rows.push(`<div class="tr live"><span class="when">now</span><div><p class="tr-who">${esc(displayName(p, c.key))}</p><p class="tr-text">${esc(c.all.join(" "))}</p></div></div>`);
    }
    $("transcript").innerHTML = rows.join("") || '<p class="empty center">The transcript builds up here as people speak.</p>';
    if (!tour && $("follow").checked && (atBottom || capturing)) view.scrollTop = view.scrollHeight;
  }
  $("transcript").addEventListener("click", (ev) => { const s = ev.target.closest("[data-seek]"); if (s) seekTo(Number(s.dataset.seek)); });

  // ------------------------------------------------------------------ briefing
  async function writeBriefing(auto = false) {
    const btn = $("brief-btn"), status = $("brief-status");
    if (btn) btn.disabled = true;
    if (status) status.textContent = "Writing the briefing from everything analysed so far…";
    if (auto) toast(`<b>Writing the end-of-sitting briefing</b><span>Open the Briefing tab in a few seconds.</span>`, "info");
    try {
      const res = await fetch(`/live/briefing?session=${encodeURIComponent(SESSION)}`, { method: "POST" });
      const data = await res.json();
      if (!res.ok) throw new Error(data.error || res.statusText);
      S.briefing = data; renderBriefing();
      if (auto) toast(`<b>Briefing ready</b><span>${esc(data.headline)}</span>`, "info", () => showView("briefing"));
    } catch (err) {
      if (status) status.textContent = err.message;
      if (btn) btn.disabled = false;
    }
  }
  function briefingText(b) {
    const L = [`# ${CFG.title}, ${CFG.date}`, "", b.headline, "", b.summary, "", "## Key moments"];
    b.key_moments.forEach((m) => L.push(`- ${m.time} ${m.speaker}: ${m.what}`));
    L.push("", "## Each side's case");
    b.sides.forEach((x) => L.push(`- ${x.side}: ${x.case} Strongest: ${x.strongest} Weakest: ${x.weakest}`));
    if (b.unanswered.length) { L.push("", "## Questions not answered"); b.unanswered.forEach((u) => L.push(`- ${u.asked_by} to ${u.asked_to}: ${u.question}`)); }
    if (b.flagged.length) { L.push("", "## Claims that did not stand up"); b.flagged.forEach((f) => L.push(`- ${f.speaker} (${f.verdict}): ${f.claim} ${f.why}`)); }
    if (b.commitments.length) { L.push("", "## Commitments"); b.commitments.forEach((c) => L.push(`- ${c.speaker}: ${c.commitment}`)); }
    if (b.quotes.length) { L.push("", "## Lines to quote"); b.quotes.forEach((q) => L.push(`- ${q.speaker}: "${q.quote}"`)); }
    if (b.watch_next.length) { L.push("", "## Follow up"); b.watch_next.forEach((w) => L.push(`- ${w}`)); }
    return L.join("\n");
  }
  function renderBriefing() {
    const box = $("briefing");
    const b = S.briefing;
    if (!b) {
      box.innerHTML = `<div class="b-empty"><h2>The briefing</h2>
        <p>One page for the team: what happened, each side's case, the facts that did not hold up and the lines worth quoting.</p>
        <button type="button" class="primary" id="brief-btn">Write the briefing</button><p class="hint" id="brief-status"></p></div>`;
      $("brief-btn").onclick = () => writeBriefing();
      return;
    }
    // fact tally per side, straight from the live checks
    const tally = {};
    for (const c of S.claims.values()) {
      const v = verdictOf(c);
      if (!v || v === "checking" || v === "unverified") continue;
      const side = c.side === "government" ? "gov" : "opp";
      tally[side] = tally[side] || {}; tally[side][v] = (tally[side][v] || 0) + 1;
    }
    const sideName = (k) => CFG.mic ? (k === "gov" ? CFG.stance_labels[0] : CFG.stance_labels[1]) : (k === "gov" ? "Government" : "Opposition");
    const tallyHtml = ["gov", "opp"].filter((k) => tally[k]).map((k) => `<div class="b-tally"><span>${esc(sideName(k))}</span>${
      ["supported", "contradicted", "misleading", "context"].filter((v) => tally[k][v]).map((v) => `<b class="v-${v}">${tally[k][v]} ${LABEL[v].toLowerCase()}</b>`).join("")}</div>`).join("");
    const colour = (i) => (i === 0 ? "var(--for)" : i === 1 ? "var(--against)" : "var(--muted)");
    box.innerHTML = `
      <article class="b-page">
        <p class="b-kicker">${esc(CFG.title)}, ${hhmm(Math.min(...[...S.turns.values()].map((e) => e.turn?.t_start ?? Infinity), b.until))}–${hhmm(b.until)}</p>
        <h2>${esc(b.headline)}</h2>
        <p class="b-sum">${esc(b.summary)}</p>
        ${tallyHtml ? `<div class="b-tallies">${tallyHtml}</div>` : ""}
        <div class="b-sides">${b.sides.slice(0, 2).map((x, i) => `<section style="--c:${colour(i)}"><h3>${esc(x.side)}</h3><p>${esc(x.case)}</p>
          <p class="b-sw"><span>Best moment</span>${esc(x.strongest)}</p><p class="b-sw"><span>Weak spot</span>${esc(x.weakest)}</p></section>`).join("")}</div>
        ${b.flagged.length ? `<h3 class="b-h">Facts that did not hold up</h3><ul class="b-facts">${b.flagged.map((f) => `<li><span class="verdict v-${/false|contradict/i.test(f.verdict) ? "contradicted" : /mislead/i.test(f.verdict) ? "misleading" : "context"}">${esc(/false|contradict/i.test(f.verdict) ? "False" : /mislead/i.test(f.verdict) ? "Misleading" : "Needs context")}</span><div><b>${esc(f.speaker)}</b> “${esc(f.claim)}”<span>${esc(f.why)}</span></div></li>`).join("")}</ul>` : ""}
        ${b.quotes.length ? `<h3 class="b-h">Lines of the day</h3><div class="b-quotes">${b.quotes.slice(0, 3).map((q) => `<blockquote>“${esc(q.quote)}”<cite>${esc(q.speaker)}</cite></blockquote>`).join("")}</div>` : ""}
        <details class="b-more"><summary>More detail: key moments, questions dodged, commitments, follow-ups</summary>
          <ol class="b-moments">${b.key_moments.map((m) => `<li><span class="b-time">${esc(m.time)}</span><b>${esc(m.speaker)}</b> ${esc(m.what)}</li>`).join("")}</ol>
          ${b.unanswered.length ? `<p class="b-h2">Questions not answered</p><ul>${b.unanswered.map((u) => `<li>${esc(u.asked_by)} to ${esc(u.asked_to)}: ${esc(u.question)}</li>`).join("")}</ul>` : ""}
          ${b.commitments.length ? `<p class="b-h2">Commitments</p><ul>${b.commitments.map((c) => `<li>${esc(c.speaker)}: ${esc(c.commitment)}</li>`).join("")}</ul>` : ""}
          ${b.watch_next.length ? `<p class="b-h2">Follow up</p><ul>${b.watch_next.map((w) => `<li>${esc(w)}</li>`).join("")}</ul>` : ""}
        </details>
        <div class="b-actions"><button type="button" id="brief-copy">Copy as text</button><button type="button" id="brief-again">Write it again</button><span class="hint" id="brief-status">Written live in ${b.seconds} s from ${b.turns} speeches.</span></div>
      </article>`;
    $("brief-again").onclick = () => writeBriefing();
    $("brief-copy").onclick = async () => {
      try { await navigator.clipboard.writeText(briefingText(b)); $("brief-status").textContent = "Copied."; }
      catch { $("brief-status").textContent = "Copy is blocked here; select the text instead."; }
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
    for (const v of VIEWS) {
      $(`view-${v}`).hidden = v !== name;
      $(`tab-${v}`).setAttribute("aria-selected", String(v === name));
    }
    if (name === "topics") renderTopics();
    if (name === "checks") renderChecks();
    if (name === "transcript") { renderTranscript(); $("view-transcript").scrollTop = tour ? 0 : $("view-transcript").scrollHeight; }
    if (name === "timeline") scheduleLinks();
    window.MarxExtras?.show(name);
  }
  const VIEWS = ["timeline", "topics", "checks", "answers", "speakers", "promises", "alerts", "transcript", "briefing"];
  document.querySelector(".tabs").addEventListener("click", (ev) => { const t = ev.target.closest("[role=tab]"); if (t) showView(t.dataset.view); });
  $("strip").onclick = () => showView("transcript");
  let rerender = null;
  function refreshViews() {   // the side views are rebuilt at most a few times a second
    if (rerender) return;
    rerender = setTimeout(() => {
      rerender = null;
      if (!$("view-topics").hidden) renderTopics(); else $("n-topics").textContent = new Set([...S.claims.values()].map((c) => c.topic_id)).size || "";
      if (!$("view-checks").hidden) renderChecks(); else renderCheckCount();
      if (!$("view-transcript").hidden) renderTranscript();
      window.MarxExtras?.refresh();
    }, 250);
  }
  function renderCheckCount() {
    const items = [...S.claims.values()].filter(checkable);
    const done = items.filter((c) => verdictOf(c) !== "checking").length;
    $("n-checks").textContent = items.length ? `${done}/${items.length}` : "";
    const running = items.length - done;
    setStage("checks", running ? "busy" : done ? "ok" : "", running ? `${running} running` : done ? `${done} done` : "");
  }

  // ------------------------------------------------------------------ pipeline status
  function setStage(stage, state, text) {
    const li = $("pipe").querySelector(`[data-stage="${stage}"]`);
    li.dataset.state = state || "";
    li.querySelector("b").textContent = text || "";
  }
  function watchServer(why) {
    if (observer) return;
    observer = true;
    if (ws) { const sock = ws; ws = null; capturing = false; connecting = false; try { sock.close(); } catch {} }
    video.muted = true; wantLive = true;
    note(why || "The server is listening to this sitting. This screen follows it live.");
    updateMode();
  }
  function onStatus(st) {
    S.status = st;
    if (st.listening && st.source && st.source !== "browser" && !capturing) watchServer();
    if (st.coverage) { S.coverage = st.coverage; drawCoverage(); }
    setStage("asr", st.listening ? "ok" : "", st.listening && st.asr_lag != null ? `${st.asr_lag.toFixed(1)} s behind` : "");
    setStage("analysis", st.analysis_s != null ? "ok" : "", st.analysis_s != null ? `${st.analysis_s} s` : "");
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
    const words = ev.text.trim().split(/\s+/).filter(Boolean);
    c.words.push(...words); c.all.push(...words);
    if (c.words.length > 40) c.words.splice(0, c.words.length - 40);
    $("strip-words").innerHTML = `<bdi>${esc(c.words.join(" "))}</bdi>`;
    renderLiveRow();
    if (CFG?.mic && ev.speaker_key !== "unknown" && S.holder?.key !== ev.speaker_key) {
      S.holder = { key: ev.speaker_key, name: ev.speaker, kind: "member", t: ev.t };
      renderHolder();
    }
    if (CFG?.mic) {
      document.querySelectorAll("#mic-people span").forEach((el) => el.classList.toggle("talking", el.dataset.key === ev.speaker_key));
      camSpeaking(ev.speaker_key, ev.speaker);
      lowerThird(ev.speaker_key, ev.speaker);
    }
    clearTimeout(liveTimer);
    liveTimer = setTimeout(handOff, 7000);
    if (!$("view-transcript").hidden) refreshViews();
  }
  function onFloor(ev) {
    if (ev.kind === "item" || ev.kind === "business") {
      $("s-business").textContent = (ev.label || "").replace(/^Debate - /, "");
      return;
    }
    if (ev.kind === "member" || ev.kind === "chair") {
      S.holder = { key: keyOf(ev.name), name: ev.name, kind: ev.kind, role: ev.role, party: ev.party, constituency: ev.constituency, t: ev.t };
      renderHolder();
    }
  }
  function keyOf(name) {
    return (name || "").replace(/\b(Rt|Hon|Sir|Dame|Dr|Mr|Mrs|Ms|Miss|MP|KC|QC|Lord|Baroness)\b\.?/g, " ").toLowerCase().replace(/[^a-z]/g, "");
  }
  function onSpeaker(ev) {
    S.speakers.set(ev.id, { ...(S.speakers.get(ev.id) || {}), ...ev });
    if (S.holder?.key === ev.id) renderHolder();
    for (const [id, e] of S.turns) if (e.turn?.speaker_key === ev.id) renderCard(id);
    if (S.caption.key === ev.id) renderLiveRow();
    renderQuestion();
  }
  function onInsight(ev) {
    const e = S.turns.get(ev.turn_id) || { claims: [], insight: null };
    e.insight = { ...(e.insight || {}), ...ev };
    S.turns.set(ev.turn_id, e);
    if (ev.now && !S.voting && turnIndex(ev.turn_id) >= S.nowTurn) { S.nowTurn = turnIndex(ev.turn_id); setNow(ev.now); }
    if (ev.position) renderQuestion();
    renderHolder();

    if (e.card) renderCard(ev.turn_id);
    refreshViews();
  }
  function onDivision(d) {
    S.divisions.set(d.id, { ...(S.divisions.get(d.id) || {}), ...d });
    const rowId = `${d.id}-${d.status}`;
    if (!floor.querySelector(`[data-division="${rowId}"]`)) {
      const row = document.createElement("div");
      row.className = "row";
      row.dataset.division = rowId;
      row.innerHTML = d.status === "voting"
        ? `<p class="note division">${hhmm(d.t)} Division: the House is voting</p>`
        : `<p class="note division result">${hhmm(d.t)} Result: ${esc(trim(cleanTitle(d.title), 90))}. Ayes ${d.ayes}, Noes ${d.noes}</p>`;
      insertRow(row, d.t + 0.01);
    }
    if (d.status === "voting") {
      S.voting = true;
      setNow("The House is dividing: MPs are walking through the voting lobbies. The result follows when the tellers report.", "division");
    } else {
      S.voting = false;
      setNow(`Result: ${cleanTitle(d.title)}. Ayes ${d.ayes}, Noes ${d.noes}. ${d.ayes > d.noes ? "Approved" : "Rejected"}.`, "result");
      renderQuestion();
    }
  }
  function handle(ev) {
    window.MarxExtras?.event(ev);
    switch (ev.type) {
      case "session.reset": return resetUi();
      case "caption": return onCaption(ev);
      case "status": return onStatus(ev);
      case "floor": return onFloor(ev);
      case "speaker": return onSpeaker(ev);
      case "turn": {
        ensureTurn(ev);
        if (ev.side !== "chair") renderCard(ev.id);
        if (S.caption.key === ev.speaker_key) S.caption.all = [];
        if (ev.id === S.caption.turn && ev.closed_by !== "passage") handOff();   // their speech is over: the card takes over
        renderQuestion(); refreshViews();
        return;
      }
      case "claim": {
        S.claims.set(ev.id, ev);
        quoteAvailability();
        const e = S.turns.get(ev.turn_id) || { claims: [], insight: null };
        if (!e.claims.includes(ev.id)) e.claims.push(ev.id);
        S.turns.set(ev.turn_id, e);
        if (e.card) renderCard(ev.turn_id);
        if (!hydrating) S.seenAt.set(ev.id, Date.now());
        refreshViews(); renderCheckCount(); renderHolder();
        return;
      }
      case "claim.retract": {
        const c = S.claims.get(ev.id);
        S.claims.delete(ev.id);
        if (quoteRun?.c?.id === ev.id) closeQuote();
        quoteAvailability();
        const e = c && S.turns.get(c.turn_id);
        if (e) { e.claims = e.claims.filter((x) => x !== ev.id); renderCard(c.turn_id); }
        refreshViews(); renderCheckCount();
        return;
      }
      case "check": {
        const before = S.checks.get(ev.claim_id);
        S.checks.set(ev.claim_id, ev);
        quoteAvailability();
        if (quoteRun?.c?.id === ev.claim_id && quoteRun.step >= 3) {
          focusQuote(false);
          if (quoteRun.step === 3 && quoteRun.auto && pending(before) && !pending(ev)) scheduleQuote();
        }
        const c = S.claims.get(ev.claim_id);
        if (c) {
          if (pending(before) && !pending(ev) && S.seenAt.has(c.id)) S.took.set(c.id, Math.round((Date.now() - S.seenAt.get(c.id)) / 1000));
          renderCard(c.turn_id);
        }
        refreshViews(); renderCheckCount(); renderHolder();
        if (!CFG?.question) renderScorecard();
        return;
      }
      case "briefing": S.briefing = ev; renderBriefing(); return;
      case "points": {
        for (const [cid, p] of Object.entries(ev.points || {})) S.points.set(cid, p);
        renderCard(ev.turn_id); refreshViews();
        return;
      }
      case "topic": S.topics.set(ev.id, { ...(S.topics.get(ev.id) || {}), ...ev }); refreshViews(); return;
      case "insight": return onInsight(ev);
      case "division": return onDivision(ev);
    }
  }

  function resetUi() {
    if (quoteRun) closeQuote();
    if (tour) finishTour();
    S.handoffs.forEach((h) => clearTimeout(h.timer));
    blank();
    quoteAvailability();
    floor.querySelectorAll(":scope > .row:not(.live-row)").forEach((r) => r.remove());
    liveRow.hidden = true; links.innerHTML = "";
    $("holder").innerHTML = '<p class="empty">The person speaking appears here, from Parliament\'s official speaker log.</p>';
    $("holder").dataset.html = "";
    renderBriefing();
    $("strip-words").innerHTML = "<bdi>Words appear here as they are spoken.</bdi>";
    $("floor-empty").hidden = false;
    $("result").hidden = true;
    $("now-text").innerHTML = "Press <b>Start live analysis</b>. Speakers, arguments and fact-checks are worked out live from the audio.";
    setTopicFilter(null);
    renderQuestion(); refreshViews(); renderCheckCount(); drawCoverage(); updateMode();
  }

  let hydrating = false;
  async function hydrate() {
    hydrating = true;
    const st = await (await fetch(`/live/state?session=${encodeURIComponent(SESSION)}`)).json();
    if (st.briefing) S.briefing = st.briefing;
    st.speakers.forEach((s) => S.speakers.set(s.id, s));
    st.turns.forEach((t) => ensureTurn(t));
    st.claims.forEach((c) => { S.claims.set(c.id, c); const e = S.turns.get(c.turn_id); if (e && !e.claims.includes(c.id)) e.claims.push(c.id); });
    st.checks.forEach((k) => S.checks.set(k.claim_id, k));
    Object.values(st.points || {}).forEach((pts) => Object.entries(pts).forEach(([cid, p]) => S.points.set(cid, p)));
    (st.topics || []).forEach((t) => S.topics.set(t.id, t));
    st.insights.sort((a, b) => turnIndex(a.turn_id) - turnIndex(b.turn_id)).forEach((i) => {
      const e = S.turns.get(i.turn_id) || { claims: [], insight: null };
      e.insight = { ...(e.insight || {}), ...i };
      S.turns.set(i.turn_id, e);
      if (i.now) { S.nowTurn = turnIndex(i.turn_id); setNow(i.now); }
    });
    st.floor.forEach((f) => onFloor(f));
    st.divisions.forEach((d) => onDivision(d));
    S.coverage = st.coverage || [];
    if (st.status) onStatus({ ...st.status, coverage: S.coverage });
    for (const id of S.turns.keys()) renderCard(id);
    if (S.turns.size) $("floor-empty").hidden = true;
    window.MarxExtras?.hydrate(st);
    renderQuestion(); renderHolder(); renderCheckCount(); refreshViews(); drawCoverage(); renderBriefing();
    hydrating = false;
  }

  function listen() {
    const es = new EventSource(`/live/stream?session=${encodeURIComponent(SESSION)}`);
    es.onmessage = (m) => { try { handle(JSON.parse(m.data)); } catch (err) { console.error(err); } };
    es.onerror = () => { if (!capturing) setMode("idle", "Reconnecting"); };
    es.onopen = () => updateMode();
  }

  // ------------------------------------------------------------------ player
  const video = $("video");
  const scrub = $("scrub");
  function duration() { return Number.isFinite(video.duration) ? video.duration : 0; }
  function drawPlayhead() {
    const d = duration(), t = video.currentTime || 0;
    const pct = d ? (t / d) * 100 : 0;
    $("played").style.width = `${pct}%`;
    $("thumb").style.left = `${pct}%`;
    $("ptime").textContent = d ? ukTime(t) : "";
    $("clock").textContent = ukTime(t);
    scrub.setAttribute("aria-valuemax", String(Math.round(d)));
    scrub.setAttribute("aria-valuenow", String(Math.round(t)));
    scrub.setAttribute("aria-valuetext", ukTime(t));
    $("player").classList.toggle("playing", !video.paused);
    $("p-play").setAttribute("aria-label", video.paused ? "Play" : "Pause");
  }
  function drawCoverage() {
    const d = duration();
    if (!d) return;
    $("covered").innerHTML = (S.coverage || []).map(([a, b]) => `<i style="left:${Math.max(0, a / d) * 100}%;width:${Math.max(0, (Math.min(b, d) - Math.max(0, a)) / d) * 100}%"></i>`).join("");
  }
  function drawChapters() {
    const d = duration();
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
  scrub.addEventListener("pointerdown", (ev) => { dragging = true; scrub.setPointerCapture(ev.pointerId); seekTo(fractionAt(ev) * duration()); });
  scrub.addEventListener("pointermove", (ev) => {
    const t = fractionAt(ev) * duration();
    const tip = $("tip"), ch = chapterAt(t);
    tip.textContent = `${ukTime(t)}${ch ? `  ${ch.name}` : ""}`;
    const f = fractionAt(ev);
    tip.style.left = `${f * 100}%`;
    tip.style.transform = `translateX(${f > 0.6 ? -100 : f < 0.4 ? 0 : -50}%)`;
    tip.hidden = false;
    if (dragging) seekTo(t);
  });
  scrub.addEventListener("pointerup", () => { dragging = false; });
  scrub.addEventListener("pointerleave", () => { $("tip").hidden = true; });
  scrub.addEventListener("keydown", (ev) => {
    if (ev.key === "ArrowLeft") { ev.preventDefault(); seekTo(video.currentTime - 10); }
    if (ev.key === "ArrowRight") { ev.preventDefault(); seekTo(video.currentTime + 10); }
  });
  function seekTo(t) {
    const d = duration();
    video.currentTime = Math.max(0, d ? Math.min(t, d - 0.5) : t);
    drawPlayhead();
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
  video.addEventListener("loadedmetadata", () => { drawPlayhead(); drawCoverage(); drawChapters(); });
  video.addEventListener("play", () => { drawPlayhead(); tick(); });
  video.addEventListener("pause", () => { drawPlayhead(); if (capturing) stop(); updateMode(); });
  video.addEventListener("seeking", () => { if (capturing) stop(); });
  video.addEventListener("ended", () => { stop(); updateMode(); if (!observer) setTimeout(() => writeBriefing(true), 6000); });
  video.addEventListener("ratechange", () => { if (capturing && video.playbackRate !== 1) video.playbackRate = 1; });

  async function togglePlay() {
    if (CFG?.mic) { $("mic-btn").click(); return; }
    if (!wantLive) {
      wantLive = true;
      $("bigplay").hidden = true;
      if (!observer) {
        try { await ensureAudio(); } catch { note("Live analysis needs Chrome on this computer (localhost)."); }
      }
    }
    if (video.paused) { try { await video.play(); } catch { /* the stream start plays it */ } }
    else video.pause();
  }

  // ------------------------------------------------------------------ live vs replay
  let ctx = null, ws = null, capturing = false, connecting = false, wantLive = false, nextCovered = null, failedAt = 0;
  function inCoverage(t) { return (S.coverage || []).some(([a, b]) => a <= t + 0.5 && t < b - 1.5); }
  function tick() {
    if (observer || !wantLive || video.paused || video.seeking) { updateMode(); return; }
    const t = video.currentTime;
    if (capturing) {
      if (nextCovered != null && t >= nextCovered - 0.3) stop();       // reached a part already analysed
    } else if (!connecting && !inCoverage(t) && ctx && Date.now() - failedAt > 5000) {
      connect();
    }
    updateMode();
  }
  function setMode(mode, word) { $("mode").dataset.mode = mode; $("mode-word").textContent = word; }
  function updateMode() {
    if (CFG?.mic) {
      if (connecting) setMode("connecting", "Connecting");
      else if (capturing) setMode("live", "Live from the microphone");
      else setMode("idle", S.turns.size ? "Paused" : "Ready");
      return;
    }
    if (connecting) setMode("connecting", "Connecting");
    else if (capturing) setMode("live", "Live analysis");
    else if (!video.paused && wantLive) setMode("replay", observer ? "Watching" : "Replaying analysed part");
    else setMode("idle", observer ? "Watching" : video.currentTime > 0 && wantLive ? "Paused" : "Ready");
    $("bigplay").textContent = inCoverage(video.currentTime || 0) ? "Play" : "Start live analysis";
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
        const ahead = (S.coverage || []).map(([a]) => a).filter((a) => a > start + 1);
        nextCovered = ahead.length ? Math.min(...ahead) : null;
        note("");
        try { await video.play(); } catch { stop(); }
        updateMode();
      } else if (msg.type === "server-ingest") watchServer(msg.message);
      else if (msg.type === "error") note(msg.message);
    };
    sock.onclose = () => { if (ws === sock) { ws = null; capturing = false; connecting = false; updateMode(); } };
    sock.onerror = () => { if (ws === sock) { connecting = false; failedAt = Date.now(); note("Can't reach the live server. Is `python -m despatch.live` running?"); updateMode(); } };
  }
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
  window.MarxCore = { S, esc, ukTime, seekTo: (t) => seekTo(t), verdictOf, toast: (...a) => toast(...a), showView,
    scorecard: () => { if (!CFG?.question) renderScorecard(); },
    profileFor, displayName, avatar, badge, surname, hhmm, pointText, session: () => SESSION, config: () => CFG };
  function note(text) { const n = $("screen-note"); n.textContent = text; n.hidden = !text; }
  setInterval(tick, 700);

  document.addEventListener("keydown", (ev) => {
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
    if (ev.key === "Escape" && !$("drawer").hidden) { closeDrawer(); return; }
    if (!$("drawer").hidden) return;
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

  function tourSteps() {
    return [
      { title: "Watch the Commons floor", target: ".screen", view: "timeline",
        text: "Play the recording here. As you listen, the dashboard transcribes the debate and builds a record of each intervention." },
      { title: "Meet the speaker", target: "#holder", view: "timeline",
        text: "Follow the handover as the speaker changes. Their profile brings together their role, party and contributions to this sitting." },
      { title: "Hear it in their own words", target: "#view-transcript", view: "transcript",
        text: "Read each turn in order. Select its timestamp to hear the original words in the recording." },
      { title: "Trace an argument", target: "#view-timeline", view: "timeline",
        text: "When a turn ends, its card breaks the speech into points. Open a point to inspect its wording and supporting detail." },
      { title: "Follow a topic across speakers", target: "#view-topics", view: "topics",
        text: "See how different speakers address the same issue. Choose Show in timeline to follow that topic through the debate." },
      { title: CFG.question ? "See where speakers stand" : "Compare the speakers", target: "#question", view: "timeline",
        text: CFG.question ? "The motion anchors the comparison. Speakers are grouped by the position expressed in their remarks, including those whose stance is still unclear." : "The scorecard collects each speaker’s interventions, how directly they answered and their fact-check results." },
      { title: "Check the evidence", target: "#view-checks", view: "checks",
        text: "Compare the claim with the verdict, then open the cited source. A claim can remain unverified when the evidence is insufficient." },
      { title: "Take away the briefing", target: "#view-briefing", view: "briefing",
        text: "Choose Write the briefing to turn the analysed speeches into a report. Once ready, you can copy the key moments and follow-up questions." }
    ];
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
    if (!CFG.uk_commons) steps[0].title = "Watch the debate";
    if ($("question").hidden) steps.splice(5, 1);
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
    const details = {
      transcript: [e.speaker, "“" + e.quote + "”"],
      timeline: [e.speaker, e.argument],
      topics: [e.topic, e.argument],
      checks: [LABEL[e.status], "“" + e.source.quote + "”"]
    };
    const [title, body] = details[view];
    sample.innerHTML = `<small>Recorded example · 15 January 2019</small><h3>${esc(title)}</h3><p>${esc(body)}</p>`;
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
    $("tour-title").textContent = step.title;
    $("tour-copy").textContent = step.text;
    const total = tour.steps.length;
    $("tour-progress").textContent = "Guided tour  /  " + String(index + 1).padStart(2, "0") + " of " + total;
    $("tour-meter").max = total;
    $("tour-meter").value = index + 1;
    $("tour-back").disabled = index === 0;
    $("tour-next").textContent = index === total - 1 ? "Finish" : "Next";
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

  function scheduleTour() {
    clearTimeout(tour.timer);
    const last = tour.step === tour.steps.length - 1;
    $("tour-auto").hidden = last;
    $("tour-auto").textContent = tour.auto ? "Pause tour" : "Play tour";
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
  const quoteSteps = [
    ["Voice", "timeline", "Listen to the original exchange.", 7000],
    ["Words", "transcript", "Read the words in the speaker’s own voice.", 6000],
    ["Argument", "timeline", "See the factual point extracted from the speech.", 7000],
    ["Verdict", "checks", "See what the available evidence establishes.", 6000],
    ["Source", "checks", "Compare the words with the passage used to check them.", 0],
  ];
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
    button.title = button.disabled ? "Available once a checkable quote is extracted" : "Follow a quote from speech to source";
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
      argument: saved ? "The draft Withdrawal Agreement provides for an implementation period." : pointText(c),
      start: saved ? 743 : t.t_start, end: saved ? 749.64 : t.t_end };
    video.pause();
    if (capturing || connecting) stop();
    document.body.classList.add("quote-mode");
    document.body.classList.toggle("quote-record", record);
    $("quote-start").setAttribute("aria-expanded", "true");
    quotePanel.hidden = false;
    excerpt.src = CFG.video + "#t=" + run.start + "," + run.end;
    $("quote-steps").innerHTML = quoteSteps.map(([label], i) => `<li><button type="button" data-index="${i}">${label}</button></li>`).join("");
    showQuoteStep(0);
    if (!record) $("quote-next").focus({preventScroll:true});
  }

  function quoteEvidence() {
    if (quoteRun.saved) return {status:"supported", sources:[commonsExample.source], final:true};
    return S.checks.get(quoteRun.c.id);
  }

  function quoteSource(check) {
    return check?.sources?.find(s => s.quote && /^https?:\/\//.test(s.url));
  }

  function quoteMarkup(words) {
    const safe = esc(words);
    return quoteRun.saved ? safe.replace(/implementation period/i, "<mark>$&</mark>") : safe;
  }

  function quoteCard() {
    const r = quoteRun, check = quoteEvidence(), source = quoteSource(check);
    const tag = r.saved ? "Recorded example · 15 Jan 2019" : "From this session";
    const heading = `<small>${esc(tag)}</small>`;
    const verdict = badge(pending(check) ? "checking" : check.status, r.saved ? "Supported" : undefined);
    const words = `<blockquote>${quoteMarkup(r.words)}</blockquote>`;
    if (r.step === 1) return heading + `<h3>${esc(r.speaker)}</h3>` + words;
    if (r.step === 2) return heading + `<h3>${esc(r.argument)}</h3><p>${esc(r.speaker)}</p>`;
    if (r.step === 3) return heading + verdict + `<h3>${esc(r.argument)}</h3><p>${esc(r.saved ? "Article 126 provides for a transition period. Business certainty is May’s assessment of its effect." : check?.summary || "Searching for a source for this claim.")}</p>`;
    return heading + `<h3>${esc(r.speaker)}</h3>` + words +
      (source && !pending(check) ? verdict + `<h3>${r.saved ? "Withdrawal Agreement · Article 126" : esc(source.publisher || source.label)}</h3><blockquote>${quoteMarkup(source.quote)}</blockquote><a href="${esc(source.url)}${r.saved ? "#page=197" : ""}" target="_blank" rel="noopener">${r.saved ? "Read Article 126 · page 197" : "Read the original document"} ↗</a>` :
      "<p>A source passage is not available for this claim yet.</p>");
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
    target.dataset.quoteStage = (r.step + 1) + " · " + quoteSteps[r.step][0];
    if (scroll) {
      target.scrollIntoView({block:"nearest"});
      if (matchMedia("(max-width: 1100px)").matches) window.scrollTo({top:window.scrollY + target.getBoundingClientRect().top - 12, behavior:"instant"});
    }
  }

  function showQuoteStep(index) {
    const r = quoteRun;
    clearTimeout(r.timer);
    r.step = index;
    const [name, view, copy] = quoteSteps[index];
    excerpt.pause();
    $("quote-caption").hidden = true;
    showView(view);
    $("quote-label").textContent = r.saved ? "Recorded example · 15 Jan 2019" : "From this session";
    $("quote-title").textContent = ["Hear " + r.speaker, "Find the exact words", "Isolate the claim", "Read the verdict", "Read the evidence"][index];
    $("quote-copy").textContent = index === 4 && r.saved ? "Article 126 establishes the period. The expectation of business certainty is May’s political judgment." : copy;
    [...$("quote-steps").querySelectorAll("button")].forEach((b,i) => {
      if (i === index) b.setAttribute("aria-current","step"); else b.removeAttribute("aria-current");
    });
    $("quote-back").disabled = index === 0;
    $("quote-next").textContent = index === 4 ? "Finish" : "Next";
    $("quote-brief").hidden = index !== 4;
    $("quote-restart").hidden = true;
    $("quote-play").hidden = index !== 0 || !CFG.available;
    focusQuote(true);
    if (index === 0 && CFG.available && r.auto) playQuote();
    else scheduleQuote();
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
    $("quote-pause").textContent = r.auto ? "Pause" : "Play tour";
    $("quote-pause").hidden = r.step === 4;
    if (!r.auto || r.step === 4) return;
    if (r.step === 3 && pending(quoteEvidence())) {
      r.timer = setTimeout(() => {
        if (!pending(quoteEvidence())) { showQuoteStep(4); return; }
        r.auto = false; scheduleQuote();
        $("quote-copy").textContent = "The check is still running. Continue to see its current evidence or return later.";
        $("quote-restart").hidden = SESSION !== maySitting || r.saved;
      }, 10000);
      return;
    }
    if (r.step !== 0 || !CFG.available) r.timer = setTimeout(() => showQuoteStep(r.step + 1), quoteSteps[r.step][3]);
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
  excerpt.addEventListener("error", () => { if (quoteRun?.step === 0) { $("quote-copy").textContent = "Audio unavailable. Choose Next to read the quote."; $("quote-play").hidden = true; } });
  $("quote-next").onclick = () => moveQuote(quoteRun.step + 1);
  $("quote-back").onclick = () => moveQuote(quoteRun.step - 1);
  $("quote-exit").onclick = () => closeQuote();
  $("quote-pause").onclick = toggleQuote;
  $("quote-steps").onclick = ev => { const b = ev.target.closest("button"); if (b) moveQuote(Number(b.dataset.index)); };
  $("quote-brief").onclick = () => { closeQuote(false); showView("briefing"); };
  $("quote-restart").onclick = () => startQuote(false,true);

  // ------------------------------------------------------------------ sittings drawer
  function openDrawer() { clearTimeout(recordStartTimer); if (quoteRun) closeQuote(); if (tour) finishTour(); $("drawer").hidden = false; renderSittings(); $("drawer-close").focus(); }
  function closeDrawer() { $("drawer").hidden = true; $("sitting-btn").focus(); }
  $("sitting-btn").onclick = openDrawer;
  $("drawer-close").onclick = closeDrawer;
  $("drawer").addEventListener("click", (ev) => { if (ev.target === $("drawer")) closeDrawer(); });
  function renderSittings() {
    $("sittings").innerHTML = SESSIONS.map((s) => `<li><button type="button" data-session="${esc(s.id)}" ${s.id === SESSION ? 'aria-current="true"' : ""} ${s.available ? "" : "disabled"}>
      <b>${esc(s.title)}</b><span>${esc(s.house)}, ${new Date(s.date).toLocaleDateString("en-GB", { day: "numeric", month: "long", year: "numeric" })}${s.available ? "" : ". Video not downloaded yet"}${s.imported ? ". Imported from parliamentlive.tv" : ""}</span></button></li>`).join("");
  }
  $("sittings").addEventListener("click", (ev) => {
    const b = ev.target.closest("[data-session]");
    if (b && !b.disabled) location.search = `?session=${encodeURIComponent(b.dataset.session)}`;
  });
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
      const at = (t) => UK.format(new Date(startMs + t * 1000)).slice(0, 5);
      const minsOf = (i) => Math.max(1, Math.round(((i.end_t ?? i.t + 1200) - i.t) / 60));
      agenda.innerHTML = `<h4>${esc(b.dataset.title)}: order of business</h4><ul>${data.items.map((i, n) => `<li><b>${esc(i.label.replace(/^Debate - /, ""))}</b>
          <p>${at(i.t)}, about ${minsOf(i)} min, ${i.speakers.length} speaker${i.speakers.length > 1 ? "s" : ""}: ${esc(i.speakers.slice(0, 5).join(", "))}${i.speakers.length > 5 ? "…" : ""}</p>
          <button type="button" data-item="${n}">Analyse ${Math.min(20, minsOf(i))} minutes from here</button>
          <button type="button" data-follow="${n}" title="The server streams it straight from parliamentlive.tv: nothing is downloaded, and it keeps going until the sitting ends">Follow from here, no download</button><div class="job" id="job-${n}"></div></li>`).join("")}</ul>`;
      agenda.scrollIntoView({ block: "start", behavior: "smooth" });
      agenda.onclick = (e2) => {
        const fol = e2.target.closest("[data-follow]");
        if (fol) { followEvent(b.dataset.event, data.items[Number(fol.dataset.follow)], b.dataset.house, fol, $(`job-${fol.dataset.follow}`)); return; }
        const btn = e2.target.closest("[data-item]");
        if (!btn) return;
        const item = data.items[Number(btn.dataset.item)];
        startImport({ event: b.dataset.event, title: item.label.replace(/^Debate - /, ""), house: b.dataset.house === "Lords" ? "House of Lords" : "House of Commons",
          video_start: data.video_start, from_t: Math.max(0, item.t - 5), minutes: Math.min(20, minsOf(item)) }, btn, $(`job-${btn.dataset.item}`));
      };
    } catch (err) { agenda.innerHTML = `<p class="hint">Could not read that sitting: ${esc(err.message)}</p>`; }
  });
  async function followEvent(event, item, house, btn, box) {
    btn.disabled = true;
    box.innerHTML = '<p class="hint">Connecting the server to parliamentlive.tv…</p>';
    try {
      const res = await fetch("/live/follow", { method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ event, title: item.label.replace(/^Debate - /, ""), house: house === "Lords" ? "House of Lords" : "House of Commons", from_t: Math.max(0, item.t - 5) }) });
      const data = await res.json();
      if (!res.ok) throw new Error(data.error || res.statusText);
      location.search = `?session=${encodeURIComponent(data.session.id)}`;
    } catch (err) { box.innerHTML = `<p class="hint">Could not follow it: ${esc(err.message)}</p>`; btn.disabled = false; }
  }
  async function startImport(body, btn, box) {
    btn.disabled = true;
    box.innerHTML = '<div class="progress"><i style="width:2%"></i></div><p class="hint">Downloading the video…</p>';
    try {
      const res = await fetch("/live/catalog/import", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
      const job = await res.json();
      if (!res.ok) throw new Error(job.error || res.statusText);
      const poll = async () => {
        const j = await (await fetch(`/live/catalog/job?id=${encodeURIComponent(job.id)}`)).json();
        box.innerHTML = `<div class="progress"><i style="width:${Math.max(2, (j.progress || 0) * 100)}%"></i></div><p class="hint">${esc(j.message || "")}</p>`;
        if (j.state === "ready") { box.innerHTML = '<p class="hint">Ready. Opening it…</p>'; location.search = `?session=${encodeURIComponent(j.session)}`; return; }
        if (j.state === "failed") { btn.disabled = false; return; }
        setTimeout(poll, 1500);
      };
      poll();
    } catch (err) { box.innerHTML = `<p class="hint">Could not import: ${esc(err.message)}</p>`; btn.disabled = false; }
  }
  $("reset-btn").onclick = async () => {
    if (!confirm("Start this sitting from scratch? Everything analysed so far is cleared.")) return;
    stop();
    await fetch(`/live/reset?session=${encodeURIComponent(SESSION)}`, { method: "POST" });
    closeDrawer();
  };


  // ------------------------------------------------------------------ our own debate, from the microphone
  const people = $("m-people");
  function addPerson(name = "", side = "for") {
    const li = document.createElement("li");
    li.innerHTML = `<input placeholder="Name" value="${esc(name)}" aria-label="Name">
      <select aria-label="Side"><option value="for">${esc($("m-for").value || "For")}</option><option value="against">${esc($("m-against").value || "Against")}</option><option value="neutral">Moderator</option></select>
      <button type="button" class="voice">Record voice</button><button type="button" class="x" aria-label="Remove">×</button>`;
    li.querySelector("select").value = side;
    li.querySelector(".x").onclick = () => li.remove();
    li.querySelector(".voice").onclick = async (ev) => {
      const b = ev.currentTarget;
      b.classList.add("rec"); b.textContent = "Speak now… 12";
      try {
        li.dataset.wav = await recordSample(12, (left) => { b.textContent = `Speak now… ${left}`; });
        b.classList.remove("rec"); b.classList.add("done"); b.textContent = "Voice recorded";
      } catch (err) { b.classList.remove("rec"); b.textContent = "Microphone blocked"; }
    };
    people.append(li);
  }
  $("m-add").onclick = () => addPerson("", people.children.length % 2 ? "against" : "for");
  $("m-preset").onclick = () => {
    $("m-question").value = "Should taxes go up to pay for public services?";
    $("m-for").value = "Raise taxes"; $("m-against").value = "Don't raise taxes";
    people.innerHTML = "";
    [["Alex", "for"], ["Rodrigo", "against"], ["Bernardo", "against"]].forEach(([n, side]) => addPerson(n, side));
    $("m-script").value = "Alex, Rodrigo, Alex, Bernardo, Alex, Rodrigo, Alex, Bernardo, Alex, Rodrigo";
    $("m-status").textContent = "Loaded. Now each person presses Record voice and talks for 12 seconds, then Create the debate.";
  };
  addPerson("", "for"); addPerson("", "against");
  $("m-create").onclick = async () => {
    const participants = [...people.children].map((li) => ({ name: li.querySelector("input").value, side: li.querySelector("select").value, wav: li.dataset.wav || null }));
    $("m-status").textContent = "Creating the debate…";
    const res = await fetch("/live/mic", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ question: $("m-question").value, for_label: $("m-for").value, against_label: $("m-against").value, participants,
        script: $("m-script").value.split(",").map((x) => x.trim()).filter(Boolean) }) });
    const data = await res.json();
    if (!res.ok) { $("m-status").textContent = data.error || "Could not create it."; return; }
    location.search = `?session=${encodeURIComponent(data.session)}`;
  };

  async function micGraph() {
    const stream = await navigator.mediaDevices.getUserMedia({ audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true, autoGainControl: true } });
    const ac = new AudioContext();                      // the device's own rate; the worklet makes it 16 kHz
    await ac.audioWorklet.addModule("mic-pcm.js");
    const src = ac.createMediaStreamSource(stream);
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
  function drawWave() {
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
    const p = (CFG.participants || []).find((x) => keyOf(x.name) === key);
    if (!p) return;
    const side = p.side === "for" ? CFG.stance_labels[0] : p.side === "against" ? CFG.stance_labels[1] : "Moderator";
    const c = p.side === "for" ? "#2160a8" : p.side === "against" ? "#c0531c" : "#646d76";
    const lt = $("lower-third");
    if (lt.dataset.key === key) return;
    lt.dataset.key = key; lt.hidden = false; lt.style.setProperty("--c", c);
    trackScript(key);
    $("lt-name").textContent = p.name; $("lt-side").textContent = side;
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
    $("mic-btn").disabled = true; $("mic-note").textContent = "";
    camStart();
    try { mic = await micGraph(); } catch { $("mic-note").textContent = "The browser did not allow the microphone. Allow it and try again."; $("mic-btn").disabled = false; return; }
    connecting = true; updateMode();
    const sock = new WebSocket(`${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/live/audio`);
    ws = sock; sock.binaryType = "arraybuffer";
    sock.onopen = () => sock.send(JSON.stringify({ session: SESSION, offset: micBase }));
    sock.onmessage = (m) => {
      const msg = JSON.parse(m.data);
      if (msg.type === "ready" && ws === sock) {
        connecting = false; capturing = true; micSince = performance.now();
        mic.node.port.onmessage = (e) => { if (capturing && sock.readyState === 1) sock.send(e.data); };
        $("mic").classList.add("on"); $("mic-state").textContent = "Live";
        $("mic-btn").textContent = "Pause"; $("mic-btn").disabled = false; $("mic-brief").hidden = false;
        updateMode();
      } else if (msg.type === "error") $("mic-note").textContent = msg.message;
    };
    sock.onclose = () => { if (ws === sock) { ws = null; if (capturing) micStop(); connecting = false; updateMode(); } };
  }
  function micStop(final = false) {
    micBase = micElapsed(); capturing = false; micSince = 0;
    if (ws?.readyState === 1) ws.send(final ? "ended" : "finish");   // "ended" closes the last speech now
    ws = null;
    if (mic) { mic.stream.getTracks().forEach((t) => t.stop()); mic.ac.close(); mic = null; }
    $("mic").classList.remove("on"); $("mic-state").textContent = "Paused";
    $("mic-btn").textContent = "Resume"; $("mic-btn").disabled = false;
    handOff();
    updateMode();
  }
  $("mic-btn").onclick = () => (capturing ? micStop() : micStart());
  $("mic-restart").onclick = async () => {
    if (!confirm("Restart the debate? Everything analysed so far is cleared. Your recorded voices are kept.")) return;
    if (capturing) micStop();
    await fetch(`/live/reset?session=${encodeURIComponent(SESSION)}`, { method: "POST" });
    location.search = `?session=${encodeURIComponent(SESSION)}`;    // clean screen, camera back on
  };
  $("mic-brief").onclick = () => {
    if (capturing) micStop(true);
    $("brief-status") && ($("brief-status").textContent = "Closing the last speech, then writing…");
    showView("briefing");
    setTimeout(() => writeBriefing(false), 9000);    // let the last speech be analysed first
  };
  function setupMic() {
    $("mic").hidden = false;
    document.querySelector(".screen").hidden = true;
    $("player").hidden = true;
    $("mic-people").innerHTML = (CFG.participants || []).map((p) => {
      const c = p.side === "for" ? "#2160a8" : p.side === "against" ? "#c0531c" : "#646d76";
      return `<span data-key="${esc(keyOf(p.name))}" data-name="${esc(p.name)}" style="--c:${c}" title="Click when ${esc(p.name)} starts speaking"><i></i>${esc(p.name)}</span>`;
    }).join("");
    $("mic-people").onclick = (ev) => { const el = ev.target.closest("[data-name]"); if (el) forceSpeaker(el.dataset.name); };
    if (CFG.script?.length) $("mic-note").textContent = "Speakers follow the rehearsed order. If one is missed, press N or click a name.";
    camStart();
    micBase = Math.max(0, ...(S.coverage || []).map(([, b]) => b - 2));
    if (micBase > 0) { $("mic-btn").textContent = "Resume the debate"; $("mic-brief").hidden = false; }
    $("cam").hidden = false;
    requestAnimationFrame(drawWave);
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
    if (CAM.on || CAM.starting) return;
    CAM.starting = true;
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ video: { width: { ideal: 1920 }, height: { ideal: 1080 } }, audio: false });
      camVideo.srcObject = stream;
      await camVideo.play();
      if (camVideo.videoWidth) $("cam").style.aspectRatio = `${camVideo.videoWidth} / ${camVideo.videoHeight}`;
      CAM.on = true; $("cam").classList.add("live");
      if (S.caption.key && Date.now() - S.caption.at < 4000) camSpeaking(S.caption.key, S.caption.name);
    } catch { $("cam-on").textContent = "Camera blocked: allow it and click again"; }
    finally { CAM.starting = false; }
  }
  $("cam-on").onclick = camStart;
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
    el.textContent = finding ? `Finding ${name}…` : name;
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
    if (!CAM.on || !k || k === "unknown") return;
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

  // ------------------------------------------------------------------ boot
  async function boot() {
    const res = await (await fetch("/live/sessions")).json();
    SESSIONS = res.sessions;
    SESSION = params.get("session") || "2026-11-18-pmqs";
    if (!params.has("session") && !params.has("t")) params.set("t", "end");
    CFG = SESSIONS.find((s) => s.id === SESSION);
    if (!CFG) { $("s-title").textContent = "Choose a sitting"; openDrawer(); return; }
    $("s-title").textContent = CFG.title;
    const debates = SESSIONS.filter((x) => x.mic).sort((a, b) => (a.id < b.id ? 1 : -1));
    const jump = $("jump");
    if (CFG.mic) { jump.textContent = "Back to Parliament"; jump.onclick = async () => {
      // back to the prepared Parliament demo: same timeline, same minute, every time
      jump.disabled = true;
      try { await fetch("/live/restore?session=2026-11-18-pmqs", { method: "POST" }); } catch { /* still go back */ }
      location.search = "?session=2026-11-18-pmqs&t=end";
    }; jump.hidden = false; }
    else if (debates.length) { jump.textContent = "Our live debate"; jump.onclick = () => { location.search = `?session=${encodeURIComponent(debates[0].id)}&fresh`; }; jump.hidden = false; }
    $("s-sub").textContent = new Date(CFG.date).toLocaleDateString("en-GB", { weekday: "short", day: "numeric", month: "short", year: "numeric" });
    document.title = `Marx · ${CFG.title}`;
    if (params.has("fresh")) {
      await fetch(`/live/reset?session=${encodeURIComponent(SESSION)}`, { method: "POST" });
      params.delete("fresh");
      history.replaceState(null, "", `${location.pathname}?${params}`);
    }
    if (CFG.mic) {
      $("holder").innerHTML = '<p class="empty">Whoever is speaking appears here, recognised by their voice.</p>';
      $("s-sub").textContent = `Live debate, ${new Date(CFG.date).toLocaleDateString("en-GB", { day: "numeric", month: "short", year: "numeric" })}`;
      $("s-business").textContent = CFG.question || "";
      renderQuestion();
      await hydrate();
      setupMic();
      listen();
      fetch(`/live/prepare?session=${encodeURIComponent(SESSION)}`, { method: "POST" }).catch(() => {});
      updateMode();
      return;
    }
    if (!CFG.video && CFG.parliamentlive_event) {     // streamed by the server: nothing to play here, just follow
      observer = true;
      $("bigplay").hidden = true;
      note("");
      $("screen-note").innerHTML = `The server is following this sitting from parliamentlive.tv. <a href="https://parliamentlive.tv/Event/Index/${esc(CFG.parliamentlive_event)}" target="_blank" rel="noopener">Watch it on parliamentlive.tv</a>.`;
      $("screen-note").hidden = false;
    } else if (!CFG.available) note("This sitting's video is not downloaded yet. Choose another one from the sittings menu.");
    if (!CFG.uk_commons) {   // other parliaments: name the governing side from the sitting's config
      const gov = (CFG.government_parties || []).join(" / ");
      document.querySelector(".benches").children[0].textContent = gov ? `Government (${gov})` : "Government";
      document.querySelector(".benches").children[1].textContent = "Opposition";
      $("clock").title = "Elapsed video time";
      $("holder").textContent = "The current speaker appears here as the debate plays.";
      $("now-text").textContent = "Press Start live analysis to transcribe the debate and follow the arguments.";
    }
    if (CFG.video) video.src = CFG.video;
    // ?t=end opens where the analysis stopped: pressing play carries on live from there
    let start = params.get("t") === "end" ? null : params.has("t") ? Number(params.get("t")) : CFG.start_at;
    const seekStart = () => { if (start != null && video.readyState >= 1) { video.currentTime = start; drawPlayhead(); updateMode(); } };
    video.addEventListener("loadedmetadata", seekStart, { once: true });
    if (observer) { video.muted = true; wantLive = true; $("bigplay").hidden = true; }
    renderQuestion();
    await hydrate();
    if (start == null) { start = Math.max(CFG.start_at, ...(S.coverage || []).map(([, b]) => b + 0.5)); seekStart(); }
    $("tour-start").disabled = false;
    quoteAvailability();
    if (params.get("tour") === "record") recordStartTimer = setTimeout(() => startQuote(true), 1500);
    else if (params.get("tour") === "quote") startQuote();
    else if (params.has("tour")) startTour();
    listen();
    fetch(`/live/chapters?session=${encodeURIComponent(SESSION)}`).then((r) => r.json()).then((d) => { CHAPTERS = d.chapters || []; drawChapters(); }).catch(() => {});
    fetch(`/live/prepare?session=${encodeURIComponent(SESSION)}`, { method: "POST" }).catch(() => {});
    updateMode();
  }
  boot().catch((err) => { $("s-title").textContent = "Could not load"; note(String(err)); });
})();
