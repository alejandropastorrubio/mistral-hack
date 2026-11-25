/* Marx extras: the views built on the newer analysis events.
 *
 *   qa            question → answer pairs, rated with the CLARITY scheme (Answers)
 *   commitment    undertakings given in the sitting (Promises)
 *   chapter       live chapters (shown in Speakers' context and alerts)
 *   interjection  "Order!", heckles, interventions (Speakers)
 *   + a per-speaker scoreboard computed here from turns, claims and checks (Speakers)
 *   + alerts on what the analysis finds, from a watch list kept in this browser (Alerts)
 *
 * Works with sittings analysed before these events existed: answers fall back to the Reader's
 * per-turn rating, and every view says plainly when it has nothing yet.
 */
(() => {
  "use strict";
  const C = window.MarxCore;
  if (!C) return;
  const { S, esc } = C;
  const $ = (id) => document.getElementById(id);
  const X = { qas: new Map(), commitments: new Map(), chapters: new Map(), interjections: new Map(),
              alerts: [], fired: new Set(), answerFilter: "all", hydrating: false };

  // ------------------------------------------------------------------ vocabulary
  const QUALITY = {
    clear_reply: { label: "Answered", cls: "q-yes" },
    ambivalent: { label: "Partly answered", cls: "q-part" },
    clear_non_reply: { label: "Not answered", cls: "q-no" },
  };
  // CLARITY's nine labels (as the analysis emits them), in plain words
  const EVASION_WORDS = {
    explicit: "Answered directly",
    implicit: "Answered by implication",
    general: "Too general to answer it",
    partial: "Answered only part of it",
    dodging: "Dodged the question",
    deflection: "Turned to another subject",
    declining: "Declined to answer",
    claims_ignorance: "Said they did not know",
    clarification: "Asked what was meant",
  };
  const evasionKey = (t) => String(t || "").toLowerCase().replace(/\/.*$/, "").replace(/ to answer$/, "").trim().replace(/\s+/g, "_");
  const EVASION = new Proxy(EVASION_WORDS, { get: (o, k) => o[evasionKey(k)] });
  const KIND = { write: "Will write", publish: "Will publish", meet: "Will meet", legislate: "Will legislate",
                 fund: "Will fund", review: "Will review", other: "Undertaking" };
  const FROM_READER = { direct: "clear_reply", partial: "ambivalent", not_addressed: "clear_non_reply" };

  const turnOf = (id) => S.turns.get(id)?.turn;
  // clip long speech text on a word boundary and say so with an ellipsis
  const head = (s, n = 260) => (s.length <= n ? s : s.slice(0, n).replace(/\s+\S*$/, "") + "…");
  const tail = (s, n = 260) => (s.length <= n ? s : "…" + s.slice(-n).replace(/^\S*\s+/, ""));
  const nameOf = (t) => (t ? C.displayName(C.profileFor(t.speaker_key, t), t.speaker_key) : "Someone");
  const at = (t) => (t == null ? "" : C.hhmm(t));
  const goBtn = (t, label = "Go to the moment") =>
    t == null ? "" : `<button type="button" class="link-btn" data-seek="${t}">${esc(label)} · ${esc(at(t))}</button>`;

  // ------------------------------------------------------------------ answers (D1)
  function answers() {
    const out = [...X.qas.values()].map((q) => ({
      id: q.id, quality: q.answer_quality, type: q.evasion_type, why: q.evasion_explanation,
      q: q.question_quote, a: q.answer_quote, qt: turnOf(q.question_turn_id), at: turnOf(q.answer_turn_id),
      asker: q.asker, answerer: q.answerer,
    }));
    const covered = new Set([...X.qas.values()].map((q) => q.answer_turn_id));
    for (const [id, e] of S.turns) {          // sittings analysed before `qa` existed
      const ins = e.insight;
      if (!ins || covered.has(id) || !FROM_READER[ins.answer] || !ins.responds_to) continue;
      const qt = turnOf(ins.responds_to);
      if (!qt || qt.side === "chair") continue;
      out.push({ id: `r_${id}`, quality: FROM_READER[ins.answer], type: null, why: ins.answer_note,
                 q: null, a: null, qt, at: e.turn });
    }
    return out.filter((x) => x.at).sort((a, b) => a.at.t_start - b.at.t_start);
  }
  function renderAnswers() {
    const all = answers();
    const counts = { all: all.length, clear_non_reply: 0, ambivalent: 0, clear_reply: 0 };
    all.forEach((x) => { counts[x.quality] = (counts[x.quality] || 0) + 1; });
    $("n-answers").textContent = all.length || "";
    $("n-answers").classList.toggle("warn", counts.clear_non_reply > 0);
    $("n-answers").title = all.length ? `${all.length} questions, ${counts.clear_non_reply} not answered` : "";
    if ($("view-answers").hidden) return;
    $("answers-empty").hidden = all.length > 0;
    const shown = X.answerFilter === "all" ? all : all.filter((x) => x.quality === X.answerFilter);
    const chip = (k, label) => `<button type="button" class="chip" data-afilter="${k}" aria-pressed="${X.answerFilter === k}">${esc(label)} <b>${counts[k] || 0}</b></button>`;
    $("answers").innerHTML = !all.length ? "" :
      `<div class="chips" role="group" aria-label="Show">${chip("all", "All")}${chip("clear_non_reply", "Not answered")}${chip("ambivalent", "Partly")}${chip("clear_reply", "Answered")}</div>` +
      shown.slice().reverse().map((x) => {
        const q = QUALITY[x.quality] || { label: "Not rated", cls: "" };
        const asker = x.asker || nameOf(x.qt), answerer = x.answerer || nameOf(x.at);
        const qText = x.q || (x.qt ? tail(x.qt.text) : "");
        const aText = x.a || (x.at ? head(x.at.text) : "");
        return `<article class="qa ${q.cls}">
          <header><span class="q-badge ${q.cls}">${esc(q.label)}</span>${x.type && EVASION[x.type] ? `<span class="q-type">${esc(EVASION[x.type])}</span>` : ""}<span class="q-when">${esc(at(x.at.t_start))}</span></header>
          <div class="qa-pair">
            <div><h3>${esc(asker)} asked</h3><blockquote>${esc(qText)}</blockquote></div>
            <div><h3>${esc(answerer)} replied</h3><blockquote>${esc(aText)}</blockquote></div>
          </div>
          ${x.why ? `<p class="qa-why">${esc(x.why)}</p>` : ""}
          <footer>${goBtn(x.at.t_start, "Watch the reply")}</footer>
        </article>`;
      }).join("");
  }

  // ------------------------------------------------------------------ scoreboard (D2)
  function scoreboard() {
    const rows = new Map();
    const row = (t) => {
      const k = t.speaker_key || "unknown";
      if (!rows.has(k)) rows.set(k, { key: k, turn: t, secs: 0, turns: 0, longest: 0, claims: 0,
        v: { supported: 0, contradicted: 0, misleading: 0, context: 0 },
        asked: { clear_reply: 0, ambivalent: 0, clear_non_reply: 0 }, gave: { clear_reply: 0, ambivalent: 0, clear_non_reply: 0 }, promises: 0, interrupted: 0, interrupts: 0, first: t.t_start });
      return rows.get(k);
    };
    for (const e of S.turns.values()) {
      const t = e.turn;
      if (!t || t.side === "chair") continue;
      const r = row(t), d = Math.max(0, (t.t_end || t.t_start) - t.t_start);
      r.secs += d; r.longest = Math.max(r.longest, d);
      if (!t.continues) r.turns += 1;
      for (const id of e.claims) {
        const c = S.claims.get(id);
        if (!c) continue;
        r.claims += 1;
        const v = C.verdictOf(c);
        if (v in r.v) r.v[v] += 1;
      }
    }
    for (const x of answers()) {
      if (!(x.quality in QUALITY)) continue;
      if (x.qt && x.qt.side !== "chair") row(x.qt).asked[x.quality] += 1;
      row(x.at).gave[x.quality] += 1;
    }
    for (const c of X.commitments.values()) { const t = turnOf(c.turn_id); if (t) row(t).promises += 1; }
    for (const j of X.interjections.values()) {
      for (const [who, field] of [[j.by, "interrupts"], [j.target, "interrupted"]]) {
        const hit = [...rows.values()].find((r) => r.turn.speaker === who || r.key === who);
        if (hit) hit[field] += 1;
      }
    }
    return [...rows.values()].filter((r) => r.secs > 0 || sum(r.asked) || sum(r.gave)).sort((a, b) => b.secs - a.secs);
  }
  const sum = (o) => Object.values(o).reduce((n, v) => n + v, 0);
  const mmss = (s) => `${Math.floor(s / 60)}:${String(Math.round(s % 60)).padStart(2, "0")}`;
  function renderSpeakers() {
    if ($("view-speakers").hidden) return;
    const rows = scoreboard();
    $("speakers-empty").hidden = rows.length > 0;
    const total = rows.reduce((n, r) => n + r.secs, 0) || 1;
    const v = (n, cls, label) => (n ? `<span class="mini ${cls}" title="${n} ${label}">${n}</span>` : "");
    $("scoreboard").innerHTML = !rows.length ? "" : `<table class="board">
      <caption>Speaking time and record in this sitting. Unnamed voices are grouped as "Unidentified".</caption>
      <thead><tr><th scope="col">Speaker</th><th scope="col">Time</th><th scope="col" class="num">Speeches</th>
        <th scope="col">Claims</th><th scope="col" title="How they answered the questions put to them">Their answers</th>
        <th scope="col" title="How the questions they asked were answered">Their questions</th><th scope="col" class="num">Promises</th></tr></thead>
      <tbody>${rows.map((r) => {
        const p = C.profileFor(r.key, r.turn), share = Math.round((r.secs / total) * 100);
        const qa = (o) => (sum(o)
          ? `${v(o.clear_reply, "v-supported", "answered")}${v(o.ambivalent, "v-misleading", "partly answered")}${v(o.clear_non_reply, "v-contradicted", "not answered")}<span class="of">of ${sum(o)}</span>`
          : "–");
        const checked = r.v.supported + r.v.contradicted + r.v.misleading + r.v.context;
        return `<tr>
          <th scope="row"><button type="button" class="who-btn" data-seek="${r.first}">${C.avatar(p, "sm")}<span><b>${esc(C.displayName(p, r.key))}</b><small>${esc(p?.party || r.turn.party || "")}</small></span></button></th>
          <td><div class="share" style="--w:${share}%"><span>${mmss(r.secs)}</span><small>${share}%</small></div></td>
          <td class="num">${r.turns}</td>
          <td>${r.claims ? `${v(r.v.supported, "v-supported", "true")}${v(r.v.contradicted, "v-contradicted", "false")}${v(r.v.misleading, "v-misleading", "misleading")}${v(r.v.context, "v-context", "need context")}<span class="of">${checked ? `${checked} of ${r.claims} checked` : `${r.claims}, none checked yet`}</span>` : "–"}</td>
          <td>${qa(r.gave)}</td>
          <td>${qa(r.asked)}</td>
          <td class="num">${r.promises || "–"}</td></tr>`;
      }).join("")}</tbody></table>`;
  }

  // ------------------------------------------------------------------ promises (D5)
  function renderPromises() {
    const list = [...X.commitments.values()].sort((a, b) => (a.t || 0) - (b.t || 0));
    $("n-promises").textContent = list.length || "";
    if ($("view-promises").hidden) return;
    $("promises-empty").hidden = list.length > 0;
    $("promises").innerHTML = list.slice().reverse().map((c) => {
      const t = turnOf(c.turn_id);
      const who = c.speaker || nameOf(t);
      return `<article class="promise ${c.firmness === "soft" ? "soft" : "firm"}">
        <header><span class="p-kind">${esc(KIND[c.kind] || KIND.other)}</span>
          <span class="p-firm">${c.firmness === "soft" ? "Soft wording" : "Firm promise"}</span>
          ${c.due ? `<span class="p-due">Due: ${esc(c.due)}</span>` : ""}</header>
        <p class="p-summary"><b>${esc(who)}</b>: ${esc(c.summary || "")}</p>
        ${c.quote ? `<blockquote>${esc(c.quote)}</blockquote>` : ""}
        <footer>${goBtn(c.t ?? t?.t_start)}</footer></article>`;
    }).join("");
  }

  // ------------------------------------------------------------------ alerts (F1, F5)
  const KEY = "marx.watch";
  function loadWatch() {
    try { return JSON.parse(localStorage.getItem(KEY)) || null; } catch { return null; }
  }
  let watch = loadWatch() || { terms: [], people: [], falsehood: true, dodge: true, promise: true };
  function saveWatch() { try { localStorage.setItem(KEY, JSON.stringify(watch)); } catch { /* private mode: keeps for this visit */ } }
  const split = (s) => s.split(",").map((x) => x.trim()).filter(Boolean);
  const rx = (w) => new RegExp(`(^|[^\\p{L}])${w.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")}([^\\p{L}]|$)`, "iu");
  function fillForm() {
    $("watch-terms").value = watch.terms.join(", ");
    $("watch-people").value = watch.people.join(", ");
    $("watch-false").checked = watch.falsehood; $("watch-dodge").checked = watch.dodge; $("watch-promise").checked = watch.promise;
  }
  $("watch-form").addEventListener("submit", (ev) => {
    ev.preventDefault();
    watch = { terms: split($("watch-terms").value), people: split($("watch-people").value),
              falsehood: $("watch-false").checked, dodge: $("watch-dodge").checked, promise: $("watch-promise").checked };
    saveWatch();
    $("watch-saved").textContent = "Saved. Earlier moments were checked too.";
    X.alerts = []; X.fired.clear(); rescan(true);
  });
  function fire(id, t, text) {
    if (X.fired.has(id)) return;
    X.fired.add(id);
    X.alerts.push({ id, t, text });
    if (!X.hydrating) C.toast(`<b>Alert</b> ${esc(text)}`, "warn", () => C.seekTo(t));
    renderAlerts();
  }
  function scanTurn(t) {
    if (!t || !t.text) return;
    for (const w of watch.terms) if (rx(w).test(t.text)) fire(`term:${w}:${t.id}`, t.t_start, `${nameOf(t)} mentioned “${w}”.`);
    for (const p of watch.people) if (t.speaker && rx(p).test(t.speaker)) fire(`person:${p}:${t.id}`, t.t_start, `${t.speaker} spoke.`);
  }
  function scanCheck(k) {
    if (!watch.falsehood || !["contradicted", "misleading"].includes(k.status) || k.final === false) return;
    const c = S.claims.get(k.claim_id);
    if (!c) return;
    fire(`check:${k.claim_id}`, c.t_audio, `${c.speaker || "A speaker"}: a claim was rated ${k.status === "contradicted" ? "false" : "misleading"}. ${C.pointText(c)}`);
  }
  function scanQa(q) {
    if (!watch.dodge || q.answer_quality !== "clear_non_reply") return;
    const t = turnOf(q.answer_turn_id);
    fire(`qa:${q.id}`, t?.t_start, `${q.answerer || nameOf(t)} did not answer ${q.asker || "the question"}${q.evasion_type && EVASION[q.evasion_type] ? ` (${EVASION[q.evasion_type].toLowerCase()})` : ""}.`);
  }
  function scanPromise(c) {
    if (!watch.promise || c.firmness === "soft") return;
    fire(`promise:${c.id}`, c.t, `${c.speaker || "A speaker"} promised: ${c.summary || c.quote || ""}`);
  }
  function rescan(quiet) {
    X.hydrating = quiet;
    for (const e of S.turns.values()) scanTurn(e.turn);
    for (const k of S.checks.values()) scanCheck(k);
    for (const q of X.qas.values()) scanQa(q);
    for (const c of X.commitments.values()) scanPromise(c);
    X.hydrating = false;
    renderAlerts();
  }
  function renderAlerts() {
    $("n-alerts").textContent = X.alerts.length || "";
    if ($("view-alerts").hidden) return;
    $("alerts-empty").hidden = X.alerts.length > 0;
    $("alerts").innerHTML = X.alerts.slice().sort((a, b) => (b.t || 0) - (a.t || 0))
      .map((a) => `<li><span class="a-when">${esc(at(a.t))}</span> ${esc(a.text)} ${goBtn(a.t, "Go")}</li>`).join("");
  }

  // ------------------------------------------------------------------ wiring
  document.addEventListener("click", (ev) => {
    const s = ev.target.closest("[data-seek]");
    if (s && s.closest("#view-answers, #view-speakers, #view-promises, #view-alerts")) { C.seekTo(Number(s.dataset.seek)); return; }
    const f = ev.target.closest("[data-afilter]");
    if (f) { X.answerFilter = f.dataset.afilter; renderAnswers(); }
  });
  const store = { qa: X.qas, commitment: X.commitments, chapter: X.chapters, interjection: X.interjections };
  let pending = null;
  function refresh() { renderAnswers(); renderSpeakers(); renderPromises(); renderAlerts(); C.scorecard?.(); }

  window.MarxExtras = {
    event(ev) {
      if (ev.type === "session.reset") { for (const m of Object.values(store)) m.clear(); X.alerts = []; X.fired.clear(); refresh(); return; }
      const [base, retract] = String(ev.type).split(".");
      const m = store[base];
      if (m && (retract === "retract" || ev.retracted)) { m.delete(ev.id); refresh(); return; }
      if (m && !retract) { m.set(ev.id, ev); if (!pending) pending = setTimeout(() => { pending = null; refresh(); }, 300); }
      if (ev.type === "qa") scanQa(ev);
      else if (ev.type === "commitment") scanPromise(ev);
      else if (ev.type === "check") scanCheck(ev);
      else if (ev.type === "turn") scanTurn(ev);
    },
    hydrate(st) {
      (st.qas || []).forEach((q) => X.qas.set(q.id, q));
      (st.commitments || []).forEach((c) => X.commitments.set(c.id, c));
      (st.chapters_live || []).forEach((c) => X.chapters.set(c.id, c));
      (st.interjections || []).forEach((j) => X.interjections.set(j.id, j));
      rescan(true);
      refresh();
    },
    show(name) {
      if (name === "alerts") fillForm();
      refresh();
    },
    refresh,
    chapters: () => [...X.chapters.values()],
    answers,
  };
  fillForm();
})();
