/* Despatch live dashboard.
 *
 * Nothing here is precomputed. The page plays the sitting, streams its audio to the live
 * server (/live/audio) and draws whatever the pipeline publishes on the hub (/hub/stream):
 *   floor     who holds the floor (official Annunciator feed)
 *   speaker   who they are on that day (Members API, Commons Votes)
 *   caption   words as Voxtral hears them
 *   turn      a finished intervention
 *   claim     its arguments (block 2), check: their verdicts (fact-checker)
 *   insight   headline, answer status, stated position, "right now" summary
 *   graph.patch  topic map (block 3), division: results (Commons Votes)
 */
(() => {
  "use strict";

  const $ = (id) => document.getElementById(id);
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const cap = (s) => (s ? s[0].toUpperCase() + s.slice(1) : s);
  const params = new URLSearchParams(location.search);
  const observer = params.has("watch");
  const trial = params.has("trial");

  const VERDICT = {
    supported: { label: "Supported", icon: '<path d="M2.5 6.5l2.3 2.3L9.5 3.8"/>' },
    contradicted: { label: "Contradicted", icon: '<path d="M3 3l6 6M9 3l-6 6"/>' },
    misleading: { label: "Misleading", icon: '<path d="M6 2.2v4.6M6 9.2v.4"/>' },
    context: { label: "Needs context", icon: '<path d="M6 5.4v4M6 2.6v.4"/>' },
    unverified: { label: "Unverified", icon: '<path d="M4.3 4.3a1.8 1.8 0 113 1.4c-.8.5-1.3.9-1.3 1.8M6 9.4v.3"/>' },
    checking: { label: "Checking", icon: '<path d="M6 1.5a4.5 4.5 0 104.5 4.5"/>' },
  };
  const ANSWER = {
    direct: { label: "Answered the question", cls: "a-direct" },
    partial: { label: "Partly answered", cls: "a-partial" },
    not_addressed: { label: "Did not address the question", cls: "a-none" },
  };

  // ---------------------------------------------------------------- state
  let CFG = null, SESSION = null;
  const S = {};
  function blank() {
    Object.assign(S, {
      speakers: new Map(), turns: new Map(), claims: new Map(), checks: new Map(),
      question: null, positions: new Map(), nodes: new Map(), divisions: new Map(), holder: null,
      caption: { key: null, name: "", side: null, words: [], t: 0, at: 0 },
      expanded: new Set(), more: new Set(), topic: null, status: null, now: null,
    });
  }
  blank();

  // ---------------------------------------------------------------- helpers
  const PARTY_FALLBACK = { conservative: "#0063ba", labour: "#d50032", "liberal democrat": "#faa61a", "scottish national party": "#e8c400",
    "democratic unionist party": "#d46a4c", "plaid cymru": "#005b54", green: "#6ab023", independent: "#909090", speaker: "#2d3a33" };
  function partyColour(p) {
    if (p?.party_colour) return p.party_colour;
    const name = (p?.party || "").toLowerCase();
    if (CFG?.uk_commons === false && name === "psoe") return "#da2330";
    if (CFG?.uk_commons === false && name === "pp") return "#1970aa";
    for (const [k, v] of Object.entries(PARTY_FALLBACK)) if (name.includes(k)) return v;
    return "#9aa59f";
  }
  function partyPrefix(p, role) {
    const sp = shortParty(p);
    return sp && !(role || "").includes(sp) && !(role || "").includes(p?.party_abbr || "~") ? `${sp}, ` : "";
  }
  function shortParty(p) {
    if (!p?.party) return "";
    if (p.party.length > 16 && p.party_abbr) return p.party_abbr;
    return p.party.replace(" (Co-op)", "");
  }
  function roleOf(p, turn) {
    if (!p && !turn) return "";
    if (CFG?.uk_commons === false && p?.role) return p.role;
    if (p?.kind === "chair" || turn?.side === "chair") return p?.holder ? `Speaker of the House (${p.holder})` : "Speaker of the House";
    const feedRole = (p?.role || turn?.role || "").replace(/^The /, "");
    if (feedRole) return feedRole;
    const posts = p?.posts || [];
    const lead = posts.find((x) => /Leader|Prime Minister|Speaker|Chair/.test(x.name)) || posts[0];
    if (lead) return lead.name.split(",")[0];
    return p?.member_id ? "Backbench MP" : "";   // only say "backbench" once the profile has loaded
  }
  function profileFor(key, turn) {
    const p = S.speakers.get(key);
    if (p) return p;
    return turn ? { name: turn.speaker, party: turn.party, role: turn.role, constituency: turn.constituency, kind: turn.side === "chair" ? "chair" : "member" } : null;
  }
  function initials(name) {
    return (name || "?").replace(/^(Sir|Dame|Dr|Mr|Mrs|Ms) /, "").split(/\s+/).map((w) => w[0]).slice(0, 2).join("");
  }
  function avatar(p, size = "") {
    const ring = partyColour(p);
    const img = p?.photo ? `<img src="${esc(p.photo)}" alt="" loading="lazy">` : `<span class="ini">${esc(initials(p?.name))}</span>`;
    return `<span class="ava ${size}" style="--ring:${ring}">${img}</span>`;
  }
  function clockAt(t) {
    if (!CFG) return "--:--:--";
    if (CFG.uk_commons === false) return new Date(Math.max(0,t)*1000).toISOString().slice(11,19);
    const d = new Date(Date.parse(CFG.clip_start_utc) + Math.max(0, t) * 1000);
    return d.toISOString().slice(11, 19);
  }
  const hhmm = (t) => CFG?.uk_commons === false ? clockAt(t).replace(/^00:/, "") : clockAt(t).slice(0, 5);
  function shortTitle(title) {
    return (title || "").replace(/\(Section 13\(1\)\(b\) of the European Union \(Withdrawal\) Act 2018\)/, "").replace(/\s+/g, " ").trim();
  }
  function pending(check) {
    return !check || /^Checking sources\.?$/.test(check.summary || "") || /in progress/i.test(check.summary || "");
  }
  function stanceLabel(pos) {
    const [f, a] = S.question ? [S.question.first, S.question.second] : CFG?.stance_labels || ["For", "Against"];
    return pos === "for" ? f : pos === "against" ? a : pos === "undecided" ? "Undecided" : "";
  }

  // ---------------------------------------------------------------- floor rows
  const floor = $("floor"), links = $("links"), liveRow = $("live-row"), scroller = $("floor-scroll");
  function insertRow(row, t) {
    row.dataset.t = t;
    const rows = [...floor.querySelectorAll(":scope > .row:not(.live-row)")];
    const after = rows.find((r) => Number(r.dataset.t) < t);
    floor.insertBefore(row, after || null);
    $("floor-empty").hidden = true;
  }
  function sideClass(side) { return side === "government" ? "gov" : "opp"; }

  function ensureCard(turn) {
    let entry = S.turns.get(turn.id);
    if (entry?.row) { entry.turn = turn; return entry; }
    entry = entry || { claims: [], insight: null };
    entry.turn = turn;
    const row = document.createElement("div");
    row.className = "row";
    row.dataset.turn = turn.id;
    if (turn.side === "chair") {
      row.innerHTML = `<p class="note chair-note"><span>${hhmm(turn.t_start)}</span> ${esc(turn.speaker)}: “${esc(trimText(turn.text, 160))}”</p>`;
    } else {
      const card = document.createElement("article");
      card.className = `card ${sideClass(turn.side)} enter${turn.continues ? " cont" : ""}`;
      const time = `<span class="stamp-time">${hhmm(turn.t_start)}</span>`;
      if (turn.side === "government") { row.append(card); row.insertAdjacentHTML("beforeend", time + "<span></span>"); }
      else { row.insertAdjacentHTML("beforeend", "<span></span>" + time); row.append(card); }
      card.addEventListener("animationend", () => card.classList.remove("enter"), { once: true });
      entry.card = card;
    }
    entry.row = row;
    S.turns.set(turn.id, entry);
    insertRow(row, turn.t_start);
    if (scroller.scrollTop < 160) scroller.scrollTop = 0;
    return entry;
  }
  function playEvidence(time) {
    video.currentTime = time;
    video.play().catch(() => note("Press play to hear this passage."));
  }

  function trimText(s, n) { s = (s || "").trim(); return s.length > n ? s.slice(0, n - 1).replace(/\s+\S*$/, "") + "…" : s; }

  function renderCard(id) {
    const e = S.turns.get(id);
    if (!e?.card) return;
    const t = e.turn, ins = e.insight || {}, p = profileFor(t.speaker_key, t);
    const name = t.speaker === "Unidentified member" ? "Unidentified member" : (p?.name || t.speaker);
    const head = t.continues
      ? `<div class="who small">${avatar(p, "xs")}<span class="who-name">${esc(name)}</span><span class="who-meta">continued</span></div>`
      : `<div class="who">${avatar(p)}<div class="who-text"><span class="who-name">${esc(name)}</span>
           <span class="who-meta"><span class="pdot" style="--c:${partyColour(p)}"></span>${esc(partyPrefix(p, roleOf(p, t)))}${esc(roleOf(p, t))}</span></div></div>`;
    let body = "";
    const reply = ins.responds_to && S.turns.get(ins.responds_to);
    if (ins.headline) body += `<p class="headline">${esc(ins.headline)}</p>`;
    const chips = [];
    if (reply && reply.turn.side !== "chair") chips.push(`<span class="chip reply">Replying to ${esc(reply.turn.speaker)}</span>`);
    if (ins.answer && ANSWER[ins.answer]) chips.push(`<span class="chip ${ANSWER[ins.answer].cls}" title="${esc(ins.answer_note || "")}">${ANSWER[ins.answer].label}</span>`);
    if (["for", "against", "undecided"].includes(ins.position)) chips.push(`<span class="chip pos-${ins.position}">${esc(stanceLabel(ins.position))}</span>`);
    if (CFG?.uk_commons === false && t.text) body += `<details><summary>Turn transcript · Spanish</summary><p>${esc(t.text)}</p></details>`;
    if (chips.length) body += `<div class="chips">${chips.join("")}</div>`;
    if (CFG.discover_question && ins.position_quote && ins.position !== "not_stated")
      body += `<p class="answer-note">“${esc(ins.position_quote)}”</p>`;
    if (CFG.discover_question && ins.position === "not_stated")
      body += '<p class="answer-note">No position established in this turn.</p>';
    if (trial) body += `<button class="more" type="button" data-replay>Play turn · ${clockAt(t.t_start)}</button>`;
    if (ins.answer_note && ins.answer !== "direct") body += `<p class="answer-note">${esc(ins.answer_note)}</p>`;
    const claims = e.claims.map((cid) => S.claims.get(cid)).filter(Boolean);
    if (claims.length) {
      const showAll = S.more.has(id) || S.topic || claims.length <= 3;
      // keep the spoken order, but if we must hide some, keep the checkable ones
      const keep = showAll ? new Set(claims.map((c) => c.id))
        : new Set([...claims].sort((a, b) => (b.checkable - a.checkable) || (b.numbers?.length || 0) - (a.numbers?.length || 0)).slice(0, 3).map((c) => c.id));
      const hidden = claims.length - keep.size;
      body += `<ul class="claims">${claims.filter((c) => keep.has(c.id) || S.expanded.has(c.id)).map(claimHtml).join("")}</ul>`;
      if (hidden > 0) body += `<button class="more" type="button" data-more>${hidden} more argument${hidden > 1 ? "s" : ""}</button>`;
      else if (S.more.has(id) && claims.length > 3) body += `<button class="more" type="button" data-more>Show fewer</button>`;
    } else if (ins.analysis === "done" || ins.analysis === "failed") {
      if (!ins.headline) body += `<p class="status">${ins.analysis === "failed" ? "Analysis unavailable for this speech." : "No arguments to check."}</p>`;
    } else {
      body += `<p class="status">Finding the arguments</p><div class="shimmer"></div><div class="shimmer short"></div>`;
    }
    e.card.style.setProperty("--party", partyColour(p));
    e.card.classList.toggle("quiet", ins.analysis === "done" && !claims.length && !ins.headline);
    e.card.innerHTML = head + `<div class="body">${body}</div>`;
    e.card.querySelector("[data-replay]")?.addEventListener("click", () => playEvidence(t.t_start));
    e.card.querySelector("[data-more]")?.addEventListener("click", () => {
      S.more.has(id) ? S.more.delete(id) : S.more.add(id);
      renderCard(id);
    });
    e.card.querySelectorAll(".claim-row").forEach((btn) => {
      btn.onclick = () => {
        const cid = btn.closest(".claim").dataset.claim;
        S.expanded.has(cid) ? S.expanded.delete(cid) : S.expanded.add(cid);
        renderCard(id);
      };
    });
    applyFilter(e);
    scheduleLinks();
  }

  function verdictPill(c) {
    if (!c.checkable || CFG?.uk_commons === false) return "";
    const k = S.checks.get(c.id);
    const status = pending(k) ? "checking" : k.status;
    const v = VERDICT[status] || VERDICT.unverified;
    const cls = status === "checking" ? "checking" : `v-${status}`;
    return `<span class="verdict ${cls}"><svg viewBox="0 0 12 12" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">${v.icon}</svg>${trial && status === "checking" ? "Pending at capture" : v.label}</span>`;
  }
  function claimHtml(c) {
    const open = S.expanded.has(c.id);
    const k = S.checks.get(c.id);
    let detail = "";
    if (open) {
      if (c.quote) detail += `<blockquote class="quote">“${esc(c.quote)}”</blockquote>`;
      if (c.checkable && CFG?.uk_commons === false) detail += '<p class="finding">Fact-checking for Spanish sources is not configured.</p>';
      else if (c.checkable) {
        if (pending(k)) detail += `<p class="finding">${trial ? "This check was pending when the run was captured." : "Checking against official sources…"} </p>`;
        else {
          const v = VERDICT[k.status] || VERDICT.unverified;
          detail += `<p class="finding v-${esc(k.status)}"><strong>${v.label}.</strong> ${esc(k.summary)}</p>`;
          if (k.sources?.length) detail += `<ul class="sources">${k.sources.map((s) => `<li><a href="${esc(s.url)}" target="_blank" rel="noopener">${esc(s.label || s.url)}</a></li>`).join("")}</ul>`;
        }
      } else detail += `<p class="finding">Opinion, question or procedure: nothing to check.</p>`;
      if (c.context?.length) detail += `<dl class="notes">${c.context.map((n) => `<dt>${esc(n.term)}</dt><dd>${esc(n.explanation)}${n.confidence !== "high" ? ' <em>(unconfirmed)</em>' : ""}</dd>`).join("")}</dl>`;
    }
    const ctx = c.context?.length ? `<span class="ctx" title="Explained terms">${c.context.length} explained</span>` : "";
    return `<li class="claim${c.checkable ? "" : " opinion"}${open ? " open" : ""}" data-claim="${esc(c.id)}" data-topic="${esc(c.topic_id)}">
      <button class="claim-row" type="button" aria-expanded="${open}"><span class="claim-text">${esc(c.argument)}<span class="claim-topic">${esc(cap(c.topic))}</span>${ctx}</span>${verdictPill(c)}</button>
      ${open ? `<div class="detail">${detail}</div>` : ""}</li>`;
  }

  // ---------------------------------------------------------------- live row + caption
  let liveTimer = null;
  function onCaption(ev) {
    const c = S.caption;
    if (c.key !== ev.speaker_key) { c.key = ev.speaker_key; c.words = []; c.started = ev.t; }
    c.name = ev.speaker; c.side = ev.side; c.t = ev.t; c.at = performance.now();
    c.words.push(...ev.text.trim().split(/\s+/));
    if (c.words.length > 80) c.words.splice(0, c.words.length - 80);
    const p = profileFor(ev.speaker_key, { speaker: ev.speaker, side: ev.side });
    $("cap-who").textContent = ev.speaker_key === "unknown" ? "Unidentified voice" : (p?.name || ev.speaker);
    $("cap-tick").style.background = partyColour(p);
    $("cap-words").textContent = c.words.slice(-36).join(" ");
    renderLiveRow();
    clearTimeout(liveTimer);
    liveTimer = setTimeout(() => { liveRow.hidden = true; }, 7000);
  }
  function renderLiveRow() {
    const c = S.caption;
    if (!c.key || c.side === "chair") { liveRow.hidden = true; return; }
    const p = profileFor(c.key, { speaker: c.name, side: c.side });
    const secs = Math.max(0, Math.round(c.t - (c.started ?? c.t)));
    const card = `<article class="card ${sideClass(c.side)} speaking" style="--party:${partyColour(p)}">
      <div class="who">${avatar(p)}<div class="who-text"><span class="who-name">${esc(p?.name || c.name)}</span>
      <span class="who-meta"><span class="pdot" style="--c:${partyColour(p)}"></span>${esc(partyPrefix(p, roleOf(p, { side: c.side })))}${esc(roleOf(p, { side: c.side }))}</span></div></div>
      <p class="status"><span class="wave"><i></i><i></i><i></i><i></i></span>Speaking now, ${Math.floor(secs / 60)}:${String(secs % 60).padStart(2, "0")}. Analysed as soon as they finish.</p></article>`;
    liveRow.innerHTML = c.side === "government" ? card + `<span class="stamp-time">now</span><span></span>` : `<span></span><span class="stamp-time">now</span>` + card;
    liveRow.hidden = false;
    $("floor-empty").hidden = true;
  }

  // ---------------------------------------------------------------- floor holder
  function renderHolder() {
    const h = S.holder;
    if (!h) return;
    const p = profileFor(h.key, { speaker: h.name, side: h.kind === "chair" ? "chair" : null, role: h.role, party: h.party, constituency: h.constituency });
    const pos = S.positions.get(h.key);
    const gov = CFG?.government_parties?.includes(p?.party);
    const votes = (p?.recent_votes || []).map((v) => `<li><span class="vdate">${new Date(v.date).toLocaleDateString("en-GB", { day: "numeric", month: "short" })}</span><span class="vtitle">${esc(trimText(shortTitle(v.title), 70))}</span><span class="vote ${v.vote === "Aye" ? "aye" : "no"}">${v.vote}</span></li>`).join("");
    const since = p?.mp_since ? `MP since ${p.mp_since.slice(0, 4)}` : "";
    const where = [p?.constituency, since].filter(Boolean).join(", ");
    $("holder").innerHTML = `
      <div class="h-top">${avatar(p, "lg")}
        <div class="h-id"><span class="h-label">On the floor since ${hhmm(h.t)}</span>
          <span class="h-name">${esc(p?.name || h.name)}</span>
          <span class="h-role">${esc(roleOf(p, { role: h.role, side: h.kind === "chair" ? "chair" : null }))}</span>
          <span class="h-meta"><span class="pdot" style="--c:${partyColour(p)}"></span>${esc(p?.party || "")}${where ? `. ${esc(where)}` : ""}</span>
        </div></div>
      ${pos && (CFG?.question || S.question) ? `<p class="h-pos">Today: <span class="chip pos-${pos.position}">${esc(stanceLabel(pos.position))}</span>${gov && CFG?.motion && pos.position === "against" ? '<span class="chip rebel">Breaks with own government</span>' : ""}${pos.quote ? ` <q>${esc(trimText(pos.quote, 110))}</q>` : ""}</p>` : ""}
      ${votes ? `<div class="h-votes"><span class="h-sub">Recent votes on this subject</span><ul>${votes}</ul></div>` : ""}
      <p class="prov">${CFG?.uk_commons === false ? (h.source === "broadcast_cue" ? "Speaker handover marked from the broadcast" : "Speaker identified from audio") : "Annunciator feed, Members API"}${votes ? ", Commons Votes" : ""}</p>`;
  }

  // ---------------------------------------------------------------- question + now
  function renderQuestion() {
    if (CFG?.discover_question && !S.question) {
      $("question").hidden = false;
      $("sides").hidden = true;
      $("q-text").textContent = "Listening for the debate question";
      $("q-note").textContent = "The opening statement will establish the choice.";
      return;
    }
    if (!CFG?.question && !S.question) { $("question").hidden = true; return; }
    $("question").hidden = false;
    $("q-text").textContent = S.question?.question || CFG.question;
    $("sides").hidden = false;
    if (S.question) {
      const q = S.question;
      $("q-note").textContent = q.agenda + " · " + q.speaker + " · " + clockAt(q.t_start) + " · Live transcript: “" + q.quote + "”";
    }
    for (const pos of ["for", "against"]) {
      const faces = [...S.positions.entries()].filter(([, v]) => v.position === pos);
      $("sides").querySelector(`[data-pos="${pos}"]`).innerHTML = faces.length
        ? faces.map(([k]) => { const p = profileFor(k); return `<span class="face" title="${esc(p?.name || k)}">${avatar(p, "sm")}<span>${esc(surname(p?.name || k))}</span></span>`; }).join("")
        : `<span class="none">None yet</span>`;
    }
    const labels = S.question ? [S.question.first, S.question.second] : CFG.stance_labels || ["For", "Against"];
    document.querySelector(".side.for .side-label").textContent = labels[0];
    document.querySelector(".side.against .side-label").textContent = labels[1];
    const main = [...S.divisions.values()].filter((d) => d.status === "result" && /main Motion|Motion/i.test(d.title || "")).pop();
    if (main) renderResult(main);
  }
  const surname = (n) => (n || "").split(/\s+/).pop();
  function renderResult(d) {
    const total = (d.ayes || 0) + (d.noes || 0);
    const passed = d.ayes > d.noes;
    let matched = 0, compared = 0;
    const rows = Object.entries(d.votes || {}).filter(([k]) => S.positions.has(k)).map(([k, vote]) => {
      const pos = S.positions.get(k).position;
      const expected = pos === "for" ? "Aye" : pos === "against" ? "No" : null;
      if (expected && vote !== "Did not vote") { compared++; if (expected === vote) matched++; }
      const p = profileFor(k);
      return `<li>${avatar(p, "xs")}<span>${esc(p?.name || k)}</span><span class="vote ${vote === "Aye" ? "aye" : "no"}">${vote}</span>${expected && vote !== "Did not vote" ? (expected === vote ? '<span class="match">as read</span>' : '<span class="miss">not as read</span>') : ""}</li>`;
    }).join("");
    $("result").hidden = false;
    $("q-note").hidden = true;
    $("result").innerHTML = `
      <p class="r-head"><b>${passed ? "Approved" : "Rejected"}</b> by ${Math.abs(d.ayes - d.noes)} votes</p>
      <div class="r-bar"><i class="ay" style="width:${(d.ayes / total) * 100}%"></i><i class="no" style="width:${(d.noes / total) * 100}%"></i></div>
      <p class="r-nums"><span>Ayes ${d.ayes}</span><span>Noes ${d.noes}</span></p>
      ${compared ? `<p class="r-match">Our live read matched ${matched} of ${compared} speakers' votes.</p><ul class="r-list">${rows}</ul>` : ""}
      <p class="prov"><a href="${esc(d.source)}" target="_blank" rel="noopener">Division ${esc(d.number)}, Commons Votes</a></p>`;
  }
  function setNow(text, kind = "") {
    const el = $("now-text");
    if (el.textContent === text) return;
    el.classList.remove("swap"); void el.offsetWidth; el.classList.add("swap");
    el.textContent = text;
    $("now").dataset.kind = kind;
  }

  // ---------------------------------------------------------------- topics
  function renderTopics() {
    const agg = new Map();
    let latest = null;
    for (const c of S.claims.values()) {
      const a = agg.get(c.topic_id) || { id: c.topic_id, label: c.topic, gov: 0, opp: 0, flags: 0 };
      if (c.side === "government") a.gov++; else a.opp++;
      const k = S.checks.get(c.id);
      if (k && !pending(k) && (k.status === "contradicted" || k.status === "misleading")) a.flags++;
      agg.set(c.topic_id, a);
      if (!latest || c.t_audio > latest.t_audio) latest = c;
    }
    const list = [...agg.values()].sort((a, b) => b.gov + b.opp - (a.gov + a.opp)).slice(0, 8);
    $("topics-empty").hidden = list.length > 0;
    const max = Math.max(1, ...list.map((a) => Math.max(a.gov, a.opp)));
    $("topics").classList.toggle("filtering", !!S.topic);
    $("topics").innerHTML = list.map((a) => `
      <li class="topic${latest?.topic_id === a.id ? " now" : ""}" data-topic="${esc(a.id)}">
        <button type="button" class="topic-row" aria-pressed="${S.topic === a.id}">
          <span class="topic-name"><b>${esc(cap(a.label))}</b>${a.flags ? `<span class="flags">${a.flags} flagged</span>` : ""}</span>
          <span class="split" title="${a.gov} government, ${a.opp} opposition"><i class="g" style="width:${(a.gov / max) * 100}%"></i><i class="o" style="width:${(a.opp / max) * 100}%"></i></span>
          <span class="topic-count">${a.gov + a.opp}</span>
        </button>
        ${S.topic === a.id ? topicDetail(a.id) : ""}
      </li>`).join("");
  }
  function topicDetail(topicId) {
    // Block 3: subtopics and one card per MP, if the live graph has placed them.
    const subs = [...S.nodes.values()].filter((n) => n.kind === "subtopic" && n.topic_id === topicId);
    if (subs.length) {
      return `<div class="subtopics">${subs.map((s) => {
        const mps = [...S.nodes.values()].filter((n) => n.kind === "mp" && n.parent === s.id);
        return `<div class="sub"><span class="sub-label">${esc(s.label)}</span>${mps.map((m) => `<p class="sub-mp"><b>${esc(surname(m.label))}</b> ${esc((m.bullets || []).map((b) => b.text).join(" "))}</p>`).join("")}</div>`;
      }).join("")}<p class="prov">Topic map: live graph (block 3)</p></div>`;
    }
    return "";
  }
  $("topics").addEventListener("click", (e) => {
    const li = e.target.closest(".topic");
    if (!li) return;
    S.topic = S.topic === li.dataset.topic ? null : li.dataset.topic;
    renderTopics();
    for (const entry of S.turns.values()) applyFilter(entry);
    scheduleLinks();
  });
  function applyFilter(entry) {
    if (!entry.card) return;
    let visible = 0;
    entry.card.querySelectorAll(".claim").forEach((li) => {
      const on = !S.topic || li.dataset.topic === S.topic;
      li.classList.toggle("off", !on);
      visible += on;
    });
    entry.card.classList.toggle("dim", !!S.topic && visible === 0);
  }

  // ---------------------------------------------------------------- tally + pipeline
  function renderTally() {
    let args = 0, checking = 0, done = 0, flagged = 0;
    for (const c of S.claims.values()) {
      args++;
      if (!c.checkable || CFG?.uk_commons === false) continue;
      const k = S.checks.get(c.id);
      if (pending(k)) checking++; else { done++; if (k.status === "contradicted" || k.status === "misleading") flagged++; }
    }
    $("tally").innerHTML = args ? `<span><b>${args}</b> arguments</span><span><b>${done}</b> checked</span>${checking ? `<span><b>${checking}</b> checking</span>` : ""}<span><b>${flagged}</b> flagged</span>` : "";
    setStage("checks", checking ? "busy" : done ? "ok" : "", checking ? `${checking} running` : done ? `${done} done` : "");
  }
  function setStage(stage, state, text) {
    const li = $("pipe").querySelector(`[data-stage="${stage}"]`);
    li.dataset.state = state;
    li.querySelector("b").textContent = text || "";
  }
  function renderStatus(st) {
    S.status = st;
    setStage("asr", st.listening ? "ok" : "", st.listening && st.asr_lag != null ? `${st.asr_lag.toFixed(1)} s behind` : "");
    setStage("analysis", st.analysis_s != null ? "ok" : "", st.analysis_s != null ? `${st.analysis_s} s` : "");
    setStage("insight", st.insight_s != null ? "ok" : "", st.insight_s != null ? `${st.insight_s} s` : "");
  }

  // ---------------------------------------------------------------- reply links
  let linksQueued = false;
  function scheduleLinks() { if (!linksQueued) { linksQueued = true; requestAnimationFrame(() => { linksQueued = false; drawLinks(); }); } }
  function drawLinks() {
    const box = floor.getBoundingClientRect();
    const mid = box.width / 2;
    links.setAttribute("viewBox", `0 0 ${box.width} ${floor.scrollHeight}`);
    const paths = [];
    for (const e of S.turns.values()) {
      const target = e.insight?.responds_to && S.turns.get(e.insight.responds_to);
      if (!e.card || !target?.card || e.card.classList.contains("dim")) continue;
      const a = e.card.getBoundingClientRect(), b = target.card.getBoundingClientRect();
      if (!a.height || !b.height) continue;
      const ax = e.card.classList.contains("gov") ? a.right - box.left : a.left - box.left;
      const bx = target.card.classList.contains("gov") ? b.right - box.left : b.left - box.left;
      const ay = a.top - box.top + 28, by = b.top - box.top + 28;
      paths.push(`<path d="M${ax},${ay} C${mid},${ay} ${mid},${by} ${bx},${by}"/>`);
    }
    links.innerHTML = paths.join("");
  }
  window.addEventListener("resize", scheduleLinks);

  // ---------------------------------------------------------------- events
  function handle(ev) {
    switch (ev.type) {
      case "debate.question": S.question = ev; renderQuestion(); return;
      case "reset": return resetUi();
      case "caption": return onCaption(ev);
      case "status": return renderStatus(ev);
      case "floor": return onFloor(ev);
      case "speaker": return onSpeaker(ev);
      case "turn": {
        const entry = ensureCard(ev);
        if (ev.side !== "chair") renderCard(ev.id);
        if (S.caption.key === ev.speaker_key && ev.side !== "chair") { /* the live card keeps showing the next words */ }
        return entry;
      }
      case "claim": {
        S.claims.set(ev.id, ev);
        const e = S.turns.get(ev.turn_id) || { claims: [], insight: null };
        if (!e.claims.includes(ev.id)) e.claims.push(ev.id);
        S.turns.set(ev.turn_id, e);
        if (e.card) renderCard(ev.turn_id);
        renderTopics(); renderTally();
        return;
      }
      case "claim.retract": {
        const c = S.claims.get(ev.id);
        S.claims.delete(ev.id);
        const e = c && S.turns.get(c.turn_id);
        if (e) { e.claims = e.claims.filter((x) => x !== ev.id); renderCard(c.turn_id); }
        renderTopics(); renderTally();
        return;
      }
      case "check": {
        S.checks.set(ev.claim_id, ev);
        const c = S.claims.get(ev.claim_id);
        if (c) renderCard(c.turn_id);
        renderTally(); renderTopics();
        return;
      }
      case "insight": return onInsight(ev);
      case "graph.patch": return onPatch(ev);
      case "division": return onDivision(ev);
    }
  }

  function onFloor(ev) {
    if (ev.kind === "item" || ev.kind === "business") {
      const b = $("s-business");
      b.textContent = trimText(ev.label.replace(/^Debate - /, ""), 90);
      b.title = ev.source === "parliament-now" ? "Annunciator screens (Parliament Now)" : "parliamentlive.tv order of business";
      b.hidden = false;
      return;
    }
    if (ev.kind === "member" || ev.kind === "chair") {
      S.holder = { source: ev.source, key: keyOf(ev.name), name: ev.name, kind: ev.kind, role: ev.role, party: ev.party, constituency: ev.constituency, t: ev.t };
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
    renderQuestion();
    if (S.caption.key === ev.id) renderLiveRow();
  }
  function onInsight(ev) {
    const e = S.turns.get(ev.turn_id) || { claims: [], insight: null };
    e.insight = { ...(e.insight || {}), ...ev };
    S.turns.set(ev.turn_id, e);
    if (["for", "against", "undecided"].includes(ev.position) && ev.speaker_key) {
      S.positions.set(ev.speaker_key, { position: ev.position, quote: ev.position_quote, turn: ev.turn_id });
      renderQuestion();
      if (S.holder?.key === ev.speaker_key) renderHolder();
    }
    if (ev.now && !S.voting) setNow(ev.now);
    if (e.card) renderCard(ev.turn_id);
  }
  function onPatch(p) {
    for (const n of p.remove_nodes || []) S.nodes.delete(typeof n === "string" ? n : n.id);
    for (const n of p.add_nodes || []) S.nodes.set(n.id, { ...(S.nodes.get(n.id) || {}), ...n });
    for (const n of p.update_nodes || []) S.nodes.set(n.id, { ...(S.nodes.get(n.id) || {}), ...n });
    if (S.topic) renderTopics();
  }
  function onDivision(d) {
    S.divisions.set(d.id, { ...(S.divisions.get(d.id) || {}), ...d });
    const rowId = `${d.id}-${d.status}`;
    if (floor.querySelector(`[data-division="${rowId}"]`)) return;
    const row = document.createElement("div");
    row.dataset.division = rowId;
    row.className = "row";
    if (d.status === "voting") {
      S.voting = true;
      row.innerHTML = `<p class="note division-note"><span>${hhmm(d.t)}</span> Division: the House is voting</p>`;
      setNow("The House is dividing: MPs are walking through the voting lobbies. The result follows when the tellers report.", "division");
    } else {
      S.voting = false;
      row.innerHTML = `<p class="note division-note result"><span>${hhmm(d.t)}</span> ${esc(trimText(d.title, 80))}: Ayes ${d.ayes}, Noes ${d.noes}</p>`;
      setNow(`Result: ${shortTitle(d.title)}. Ayes ${d.ayes}, Noes ${d.noes}. The motion was ${d.ayes > d.noes ? "approved" : "rejected"}.`, "result");
      renderQuestion();
    }
    insertRow(row, d.t + 0.01);
  }

  function resetUi() {
    blank();
    floor.querySelectorAll(":scope > .row:not(.live-row)").forEach((r) => r.remove());
    liveRow.hidden = true; links.innerHTML = "";
    $("holder").innerHTML = `<p class="empty">Who has the floor appears here, from Parliament's official Annunciator feed.</p>`;
    $("cap-words").innerHTML = `<span class="hint">The words appear here as they are spoken.</span>`;
    $("cap-who").textContent = "Live transcript";
    $("floor-empty").hidden = false;
    $("result").hidden = true; $("q-note").hidden = false;
    setNow("Press Start live analysis. Every speaker, argument and check is worked out live from the audio.");
    renderTopics(); renderTally(); renderQuestion();
  }

  async function hydrate() {
    const url = trial ? `/media/${encodeURIComponent(SESSION)}-trial.json` : `/hub/state?session=${encodeURIComponent(SESSION)}`;
    const response = await fetch(url);
    if (!response.ok) throw new Error("This run is unavailable.");
    const st = await response.json();
    S.question = st.question || null;
    renderQuestion();
    st.speakers.forEach((s) => S.speakers.set(s.id, s));
    st.turns.sort((a, b) => a.t_start - b.t_start).forEach((t) => ensureCard(t));
    st.claims.forEach((c) => { S.claims.set(c.id, c); const e = S.turns.get(c.turn_id); if (e && !e.claims.includes(c.id)) e.claims.push(c.id); });
    st.checks.forEach((k) => S.checks.set(k.claim_id, k));
    st.insights.sort((a, b) => (a.turn_id > b.turn_id ? 1 : -1)).forEach((i) => onInsight(i));
    st.graph.nodes.forEach((n) => S.nodes.set(n.id, n));
    st.floor.forEach((f) => onFloor(f));
    st.divisions.forEach((d) => onDivision(d));
    if (st.status) renderStatus(st.status);
    for (const id of S.turns.keys()) renderCard(id);
    renderTopics(); renderTally(); renderQuestion();
  }

  function listen() {
    const es = new EventSource(`/hub/stream?session=${encodeURIComponent(SESSION)}`);
    es.onmessage = (m) => { try { handle(JSON.parse(m.data)); } catch (err) { console.error(err); } };
    es.onerror = () => { $("live-word").textContent = "Reconnecting"; };
    es.onopen = () => { if (!capturing) $("live-word").textContent = observer ? "Watching" : "Ready"; };
  }

  // ---------------------------------------------------------------- audio to the live server
  const video = $("video");
  let ctx = null, worklet = null, ws = null, capturing = false, connecting = false, wantLive = false;

  async function ensureAudio() {
    if (ctx) { await ctx.resume(); return; }
    ctx = new AudioContext({ sampleRate: 16000 });
    const source = ctx.createMediaElementSource(video);
    source.connect(ctx.destination);
    await ctx.audioWorklet.addModule("pcm.js");
    worklet = new AudioWorkletNode(ctx, "pcm", { channelCount: 1, channelCountMode: "explicit" });
    source.connect(worklet);
    worklet.connect(ctx.destination);
    worklet.port.onmessage = (e) => {
      if (capturing && ws?.readyState === 1 && !video.paused && !video.seeking) ws.send(e.data);
    };
    await ctx.resume();
  }
  function setLive(state, word) { $("live").dataset.state = state; $("live-word").textContent = word; }

  function connect() {
    if (connecting || capturing) return;
    connecting = true;
    setLive("connecting", "Connecting");
    const sock = new WebSocket(`${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/live/audio`);
    ws = sock;
    sock.binaryType = "arraybuffer";
    sock.onopen = () => sock.send(JSON.stringify({ session: SESSION, offset: video.currentTime }));
    sock.onmessage = async (m) => {
      const msg = JSON.parse(m.data);
      if (msg.type === "ready") {
        connecting = false; capturing = true; setLive("on", "Live");
        try { await video.play(); } catch { stop(); }
      } else if (msg.type === "error") {
        note(msg.message);
      }
    };
    sock.onclose = () => {
      if (ws === sock) { ws = null; capturing = false; connecting = false; setLive("idle", wantLive ? "Paused" : "Ready"); }
    };
    sock.onerror = () => note("Could not reach the live server. Is despatch.hub.live running?");
  }
  function stop() {
    if (!ws) return;
    capturing = false;
    const sock = ws;
    if (sock.readyState === 1) sock.send(video.ended ? "ended" : "finish");
    else sock.close();
  }
  function note(text) { const n = $("screen-note"); n.textContent = text; n.hidden = !text; }

  $("start").onclick = async () => {
    $("start").hidden = true; note("");
    wantLive = true;
    try { await ensureAudio(); } catch (err) { note("Audio capture needs Chrome on localhost."); return; }
    video.pause();
    connect();
  };
  video.addEventListener("play", () => {
    if (observer || !wantLive || capturing) return;
    video.pause();
    connect();
  });
  video.addEventListener("pause", () => { if (capturing) stop(); });
  video.addEventListener("seeking", () => { if (capturing) stop(); });
  video.addEventListener("seeked", () => {
    // jumping to another moment: reconnect from there (the audio clock restarts at the new offset)
    if (observer || !wantLive || capturing || connecting || video.paused) return;
    video.pause();
    connect();
  });
  video.addEventListener("ended", () => stop());
  video.addEventListener("ratechange", () => { if (capturing && video.playbackRate !== 1) video.playbackRate = 1; });
  video.addEventListener("timeupdate", () => { $("clock").textContent = clockAt(video.currentTime); });
  video.addEventListener("click", () => { if (wantLive && !video.controls) (video.paused ? video.play() : video.pause()); });

  document.addEventListener("keydown", (e) => {
    if (trial || e.target.closest("input, textarea, video")) return;
    if (e.key === " " && !e.target.closest("button")) { e.preventDefault(); if (wantLive) (video.paused ? video.play() : video.pause()); }
    if (e.key === "R" && e.shiftKey && confirm("Start this sitting from scratch? Everything on screen is cleared.")) {
      stop(); fetch(`/live/reset?session=${encodeURIComponent(SESSION)}`, { method: "POST" });
    }
  });

  // ---------------------------------------------------------------- boot
  async function boot() {
    const res = await (await fetch("/live/sessions")).json();
    SESSION = params.get("session") || res.default;
    CFG = res.sessions.find((s) => s.id === SESSION);
    if (!CFG) { $("s-title").textContent = "Unknown sitting"; return; }
    $("s-title").textContent = CFG.title;
    const pick = $("s-pick");
    pick.innerHTML = res.sessions.map((x) => `<option value="${esc(x.id)}"${x.id === SESSION ? " selected" : ""}>${esc(x.title)}, ${esc(x.date)}</option>`).join("");
    pick.onchange = () => { location.search = `?session=${encodeURIComponent(pick.value)}`; };
    $("s-sub").textContent = `${CFG.house}, ${new Date(CFG.date).toLocaleDateString("en-GB", { weekday: "long", day: "numeric", month: "long", year: "numeric" })}`;
    document.title = `Despatch: ${CFG.title}`;
    if (CFG.uk_commons === false) {
      document.querySelector(".axis").hidden = true;
      document.querySelector(".bench").textContent = "PSOE";
      document.querySelector(".bench.opp").textContent = "PP";
      document.querySelector('[data-stage="checks"]').hidden = true;
      $("holder").textContent = "Speaker identification uses reference voices from this broadcast.";
    }
    video.controls = (CFG.discover_question || CFG.uk_commons === false) && !observer;
    video.src = CFG.video;
    const start = params.has("t") ? Number(params.get("t")) : CFG.start_at;
    video.addEventListener("loadedmetadata", () => { video.currentTime = start; $("clock").textContent = clockAt(start); }, { once: true });
    if (observer) { $("start").hidden = true; video.muted = true; }
    renderQuestion();
    await hydrate();
    if (trial) {
      $("start").hidden = true;
      $("trial-nav").hidden = false;
      $("trial-live").href = `?session=${encodeURIComponent(SESSION)}`;
      const turns = $("trial-turn");
      for (const [id, entry] of S.turns) {
        if (!entry.card || !entry.insight?.headline) continue;
        const label = CFG.uk_commons === false ? clockAt(entry.turn.t_start) : stanceLabel(entry.insight.position) || "No position established";
        turns.add(new Option(entry.turn.speaker + " · " + label, id));
      }
      turns.onchange = () => {
        const entry = S.turns.get(turns.value);
        if (!entry) return;
        entry.row.scrollIntoView({ block: "nearest" });
        playEvidence(entry.turn.t_start);
      };
      $("trial-opening").hidden = !S.question;
      $("trial-opening").onclick = () => playEvidence(S.question?.t_start ?? 0);
      $("live-word").textContent = "Recorded run";
      const focus = S.turns.get(params.get("turn"));
      if (focus?.row) focus.row.scrollIntoView({block: "nearest"});
      return;
    }
    listen();
    fetch(`/live/prepare?session=${encodeURIComponent(SESSION)}`, { method: "POST" });
  }
  boot().catch((err) => { $("s-title").textContent = "Could not load"; note(String(err)); });
})();
