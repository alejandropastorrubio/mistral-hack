// "Follow a quote": one checkable quote, followed from the speaker's voice to the source used to check
// it, in five steps (Voice, Words, Argument, Verdict, Source). It uses a quote from this sitting when one
// has been extracted, or Theresa May's recorded quote on the 2019 meaningful-vote sitting.
// `?tour=quote` opens the page on it; `?tour=record` starts it after 1.5 s with the controls hidden.
import { useEffect, useLayoutEffect, useRef, useSyncExternalStore, type ReactNode } from "react";
import { createPortal } from "react-dom";
import type { Check, Claim, Source, VerdictShown } from "../types";
import { config, pointText } from "../lib/format";
import { player, urlParams } from "../lib/player";
import { pending, store, useLive } from "../lib/store";
import { guide, useUi, type Ui, type ViewName } from "../lib/ui";
import { Verdict } from "./common";
import { afterRender, finishTour, reducedMotion, restoreSnapshot, snapshot, tourActive, type Snapshot } from "./Tour";

// The recorded example comes from factcheck/demo_2019, claim c_2019_020.
export const commonsExample = {"speaker": "Theresa May", "quote": "Let us remember what the withdrawal agreement delivers for the people of Northern Ireland: an implementation period—certainty for businesses;", "topic": "Northern Ireland backstop", "argument": "The withdrawal agreement delivers an implementation period, which provides certainty for businesses.", "status": "supported" as const, "source": {"label": "November 2018 draft Withdrawal Agreement", "url": "https://assets.publishing.service.gov.uk/government/uploads/system/uploads/attachment_data/file/759019/25_November_Agreement_on_the_withdrawal_of_the_United_Kingdom_of_Great_Britain_and_Northern_Ireland_from_the_European_Union_and_the_European_Atomic_Energy_Community.pdf", "quote": "ARTICLE 126 Transition period There shall be a transition or implementation period, which shall start on the date of entry into force of this Agreement and end on 31 December 2020."}};

// Word offsets in viewer-brexit/asr.json place "An implementation period" at 747.2s.
export const maySitting = "2019-01-15-meaningful-vote";
const quoteSteps: [string, ViewName, string, number][] = [
  ["Voice", "timeline", "Listen to the original exchange.", 7000],
  ["Words", "transcript", "Read the words in the speaker’s own voice.", 6000],
  ["Argument", "timeline", "See the factual point extracted from the speech.", 7000],
  ["Verdict", "checks", "See what the available evidence establishes.", 6000],
  ["Source", "checks", "Compare the words with the passage used to check them.", 0],
];
const TITLES = (speaker: string) => ["Hear " + speaker, "Find the exact words", "Isolate the claim", "Read the verdict", "Read the evidence"];

interface QuoteRun {
  c: Claim | null; saved: boolean; record: boolean; step: number; prev: Snapshot; resume: boolean; auto: boolean;
  speaker: string; words: string; argument: string; start: number; end: number;
  timer?: ReturnType<typeof setTimeout>; anchor: HTMLElement | null; wasPending: boolean;
  /** what the panel shows */
  copy: string; pauseLabel: string; playHidden: boolean; captionHidden: boolean; restartHidden: boolean;
}

let run: QuoteRun | null = null;
let ui: Ui | null = null;
let excerpt: HTMLVideoElement | null = null;
let recordStartTimer: ReturnType<typeof setTimeout> | undefined;
let booted = false;
let version = 0;
const listeners = new Set<() => void>();
const emit = () => { version++; listeners.forEach((fn) => fn()); };
const subscribe = (fn: () => void) => { listeners.add(fn); return () => { listeners.delete(fn); }; };
const useQuote = () => { useSyncExternalStore(subscribe, () => version); return run; };

let featureEl: HTMLElement | null = null;
function feature(): HTMLElement {
  if (!featureEl) { featureEl = document.createElement("article"); featureEl.className = "quote-feature"; }
  return featureEl;
}

const sourced = (s: Source) => !!s.quote && /^https?:\/\//.test(s.url);

/** A checkable quote from this sitting: the first one whose check found a source, else one still being checked. */
function liveQuote(sourcedOnly = false): Claim | null {
  let waiting: Claim | null = null;
  for (const c of store.claims.values()) {
    if (!c.checkable || !c.quote || !store.turns.get(c.turn_id)?.turn) continue;
    const k = store.checks.get(c.id);
    if (!pending(k) && k?.sources?.some(sourced)) return c;
    if (pending(k)) waiting ??= c;
  }
  return sourcedOnly ? null : waiting;
}

export function quoteActive() { return !!run; }
export function cancelRecordStart() { clearTimeout(recordStartTimer); }

/** The user switched to a view other than the step's: the guide closes where they are. */
const onView = (v: ViewName) => { if (run && v !== quoteSteps[run.step][1]) closeQuote(false); };

export function startQuote(record = false, recorded = false) {
  if (!ui) return;
  const cfg = config();
  if (!cfg) return;
  clearTimeout(recordStartTimer);
  const before = (run ? closeQuote() : null) || (tourActive() ? finishTour() : null);
  const session = ui.session;
  const c = recorded || (record && session === maySitting) ? null : liveQuote();
  if (!c && session !== maySitting) return;
  const t = c ? store.turns.get(c.turn_id)?.turn : undefined;
  const saved = !c;
  const v = player.video;
  const r: QuoteRun = run = {
    c, saved, record, step: 0, prev: before || snapshot(ui.view),
    resume: (!!v && !v.paused) || player.connecting, auto: !reducedMotion(),
    speaker: saved ? commonsExample.speaker : (c as Claim).speaker,
    words: saved ? "an implementation period—certainty for businesses" : (c as Claim).quote || "",
    argument: saved ? "The draft Withdrawal Agreement provides for an implementation period." : pointText(c as Claim, store.points),
    start: saved ? 743 : t?.t_start || 0, end: saved ? 749.64 : t?.t_end || 0,
    anchor: null, wasPending: c ? pending(store.checks.get(c.id)) : false,
    copy: "", pauseLabel: "Pause", playHidden: true, captionHidden: true, restartHidden: true,
  };
  v?.pause();
  if (player.capturing || player.connecting) player.stop();
  guide.active = "quote";
  ui.onViewChange.current = onView;
  if (c?.quote) ui.setHighlight({ turnId: c.turn_id, words: c.quote });
  document.body.classList.add("quote-mode");
  document.body.classList.toggle("quote-record", record);
  if (excerpt && cfg.video) excerpt.src = cfg.video + "#t=" + r.start + "," + r.end;
  showQuoteStep(0);
  if (!record) afterRender(() => document.getElementById("quote-next")?.focus({ preventScroll: true }));
}

function quoteEvidence(r: QuoteRun): Check | undefined {
  if (r.saved) return { type: "check", claim_id: "", status: "supported", sources: [commonsExample.source], final: true };
  return r.c ? store.checks.get(r.c.id) : undefined;
}
function quoteSource(check: Check | undefined) { return check?.sources?.find(sourced); }

function quoteMarkup(r: QuoteRun, words: string): ReactNode {
  if (!r.saved) return words;
  const m = /implementation period/i.exec(words);
  if (!m) return words;
  return <>{words.slice(0, m.index)}<mark>{m[0]}</mark>{words.slice(m.index + m[0].length)}</>;
}

/** The feature card shown at the top of the step's view when the page has no element of its own for the quote. */
function QuoteCard({ r }: { r: QuoteRun }) {
  const check = quoteEvidence(r), source = quoteSource(check);
  const heading = <small>{r.saved ? "Recorded example · 15 Jan 2019" : "From this session"}</small>;
  const verdict = <Verdict status={(pending(check) ? "checking" : check?.status) as VerdictShown} label={r.saved ? "Supported" : undefined} />;
  const words = <blockquote>{quoteMarkup(r, r.words)}</blockquote>;
  if (r.step === 1) return <>{heading}<h3>{r.speaker}</h3>{words}</>;
  if (r.step === 2) return <>{heading}<h3>{r.argument}</h3><p>{r.speaker}</p></>;
  if (r.step === 3) {
    return <>{heading}{verdict}<h3>{r.argument}</h3><p>{r.saved ? "Article 126 provides for a transition period. Business certainty is May’s assessment of its effect." : check?.summary || "Searching for a source for this claim."}</p></>;
  }
  return (
    <>
      {heading}<h3>{r.speaker}</h3>{words}
      {source && !pending(check) ? (
        <>
          {verdict}<h3>{r.saved ? "Withdrawal Agreement · Article 126" : source.publisher || source.label}</h3>
          <blockquote>{quoteMarkup(r, source.quote || "")}</blockquote>
          <a href={source.url + (r.saved ? "#page=197" : "")} target="_blank" rel="noopener">{r.saved ? "Read Article 126 · page 197" : "Read the original document"} ↗</a>
        </>
      ) : <p>A source passage is not available for this claim yet.</p>}
    </>
  );
}

function liveQuoteAnchor(r: QuoteRun, view: HTMLElement): HTMLElement | null {
  if (!r.c || r.step === 4) return null;
  const cid = CSS.escape(r.c.id), tid = CSS.escape(r.c.turn_id);
  if (r.step === 1) return view.querySelector<HTMLElement>(`.tr[data-turn="${tid}"] .tr-text`);
  if (r.step === 2) return view.querySelector<HTMLElement>(`.pt[data-claim="${cid}"]`);
  return view.querySelector(`.fc-go[data-claim="${cid}"]`)?.closest<HTMLElement>(".fc") || null;
}

/** Outline what the step is about: the page's own element for the quote, else the feature card. */
function focusQuote(scroll: boolean) {
  const r = run;
  if (!r) return;
  const view = document.getElementById("view-" + quoteSteps[r.step][1]);
  if (!view || view.hidden) return;   // not rendered yet: the observer calls again when it is
  const card = feature();
  let target = r.step === 0 ? excerpt?.parentElement || null : liveQuoteAnchor(r, view);
  if (!target) {
    if (card.parentElement !== view) view.prepend(card);
    target = card;
  } else if (card.isConnected) card.remove();
  if (target !== r.anchor) {
    if (r.anchor) { r.anchor.classList.remove("quote-highlight"); delete r.anchor.dataset.quoteStage; }
    r.anchor = target;
    target.classList.add("quote-highlight");
  }
  const stage = (r.step + 1) + " · " + quoteSteps[r.step][0];
  if (target.dataset.quoteStage !== stage) target.dataset.quoteStage = stage;
  if (scroll) {
    target.scrollIntoView({ block: "nearest" });
    if (matchMedia("(max-width: 1100px)").matches) window.scrollTo({ top: window.scrollY + target.getBoundingClientRect().top - 12, behavior: "instant" });
  }
}

function showQuoteStep(index: number) {
  const r = run;
  if (!r || !ui) return;
  const available = !!config()?.available;
  clearTimeout(r.timer);
  r.step = index;
  const [, view, copy] = quoteSteps[index];
  excerpt?.pause();
  r.captionHidden = true;
  ui.showView(view);
  r.copy = index === 4 && r.saved ? "Article 126 establishes the period. The expectation of business certainty is May’s political judgment." : copy;
  r.restartHidden = true;
  r.playHidden = index !== 0 || !available;
  emit();
  focusQuote(false);
  afterRender(() => { if (run === r && r.step === index) focusQuote(true); });
  if (index === 0 && available && r.auto) playQuote();
  else scheduleQuote();
}

function playQuote() {
  const r = run;
  if (!r || r.step !== 0 || !excerpt) return;
  const x = excerpt;
  if (x.readyState && (x.currentTime < r.start || x.currentTime >= r.end - 0.2)) x.currentTime = r.start;
  x.play().then(() => {
    if (r !== run || r.step !== 0) return;
    r.playHidden = true;
    scheduleQuote();
  }).catch(() => {
    if (r !== run || r.step !== 0) return;
    r.playHidden = false;
    clearTimeout(r.timer);
    emit();
  });
}

function scheduleQuote() {
  const r = run;
  if (!r) return;
  clearTimeout(r.timer);
  r.pauseLabel = r.auto ? "Pause" : "Play tour";
  emit();
  if (!r.auto || r.step === 4) return;
  if (r.step === 3 && pending(quoteEvidence(r))) {
    r.timer = setTimeout(() => {
      if (run !== r) return;
      if (!pending(quoteEvidence(r))) { showQuoteStep(4); return; }
      r.auto = false; scheduleQuote();
      r.copy = "The check is still running. Continue to see its current evidence or return later.";
      r.restartHidden = ui?.session !== maySitting || r.saved;
      emit();
    }, 10000);
    return;
  }
  // Voice advances on the media clock so buffering cannot cut off the words.
  if (r.step !== 0 || !config()?.available) r.timer = setTimeout(() => { if (run === r) showQuoteStep(r.step + 1); }, quoteSteps[r.step][3]);
}

function quoteClipEnded() {
  const r = run;
  if (!r || r.step !== 0 || !excerpt) return;
  const t = excerpt.currentTime;
  const hide = !r.saved || t < 747.2 || t >= 749.64;
  if (hide !== r.captionHidden) { r.captionHidden = hide; emit(); }
  if (excerpt.ended || t >= r.end - 0.05) {
    excerpt.pause();
    if (r.auto) showQuoteStep(1);
    else { r.playHidden = false; emit(); }
  }
}

function toggleQuote() {
  const r = run;
  if (!r || r.step === 4) return;
  r.auto = !r.auto;
  if (r.step === 0 && r.auto && config()?.available) playQuote();
  else {
    if (!r.auto && r.step === 0) { excerpt?.pause(); r.playHidden = false; }
    scheduleQuote();
  }
}

function moveQuote(index: number) {
  if (!run || index < 0) return;
  if (index >= quoteSteps.length) { closeQuote(); return; }
  run.auto = false;
  showQuoteStep(index);
}

/** Closes the guide. With `restore`, the page goes back to the view and scroll it had before; returns that. */
export function closeQuote(restore = true): Snapshot | null {
  const r = run;
  if (!r) return null;
  run = null;
  clearTimeout(r.timer);
  if (excerpt) { excerpt.pause(); excerpt.removeAttribute("src"); excerpt.load(); }
  if (r.anchor) { r.anchor.classList.remove("quote-highlight"); delete r.anchor.dataset.quoteStage; }
  featureEl?.remove();
  document.body.classList.remove("quote-mode", "quote-record");
  if (guide.active === "quote") guide.active = null;
  if (ui) {
    if (ui.onViewChange.current === onView) ui.onViewChange.current = null;
    if (r.c?.quote) ui.setHighlight(null);
  }
  emit();
  if (restore && ui) restoreSnapshot(ui, r.prev, "quote-start");
  const v = player.video;
  if (r.resume && v?.paused) v.play().catch(() => {});
  return restore ? r.prev : null;
}

// -- components -------------------------------------------------------------------------------
export function QuoteButton() {
  const r = useQuote();
  const { cfg, session } = useUi();
  useLive();
  const live = liveQuote(true);
  const disabled = !cfg || !(live || session === maySitting || liveQuote());
  return (
    <button type="button" id="quote-start" className={`tour-start${live ? " quote-ready" : ""}`} aria-controls="quote-guide" aria-expanded={!!r} disabled={disabled}
      title={disabled ? "Available once a checkable quote is extracted" : "Follow a quote from speech to source"}
      onClick={() => { if (run) closeQuote(); else startQuote(); }}>
      <span aria-hidden="true">“</span> Follow a quote
    </button>
  );
}

/** The excerpt that replaces the recording on the screen during the Voice step. */
export function QuoteExcerpt() {
  const r = useQuote();
  return (
    <>
      <video id="quote-video" ref={(el) => { excerpt = el; }} playsInline preload="metadata" aria-label="Tour speech excerpt"
        onTimeUpdate={quoteClipEnded} onPause={quoteClipEnded} onEnded={quoteClipEnded}
        onError={() => {
          if (run?.step === 0) { run.copy = "Audio unavailable. Choose Next to read the quote."; run.playHidden = true; emit(); }
        }} />
      <p id="quote-caption" hidden={!r || r.captionHidden}>“An <mark>implementation period</mark>—certainty for businesses.”</p>
      <button id="quote-play" type="button" hidden={!r || r.playHidden} onClick={playQuote}>Play excerpt</button>
    </>
  );
}

export default function QuoteGuide() {
  const u = useUi();
  const r = useQuote();
  useLive();   // the feature card follows its check
  const panel = useRef<HTMLElement>(null);

  useLayoutEffect(() => { ui = u; });

  useEffect(() => {
    if (booted) return;
    booted = true;
    if (urlParams.get("tour") === "record") recordStartTimer = setTimeout(() => startQuote(true), 1500);
    else if (urlParams.get("tour") === "quote") startQuote();
  }, []);

  useEffect(() => {
    const el = panel.current;
    if (!el) return;
    const ro = new ResizeObserver(() => document.body.style.setProperty("--quote-guide-height", el.offsetHeight + "px"));
    ro.observe(el);
    return () => ro.disconnect();
  }, []);

  // Ordinary live updates may rebuild the selected transcript row or fact-check card.
  useEffect(() => {
    const main = document.querySelector(".main");
    if (!main) return;
    const mo = new MutationObserver(() => { if (run) focusQuote(false); });
    mo.observe(main, { subtree: true, childList: true });
    return () => mo.disconnect();
  }, []);

  useEffect(() => store.onEvent((ev) => {
    if (ev.type === "session.reset") { closeQuote(); return; }
    const q = run;
    if (!q?.c) return;
    if (ev.type === "claim.retract" && ev.id === q.c.id) closeQuote();
    else if (ev.type === "check" && ev.claim_id === q.c.id) {
      const was = q.wasPending;
      q.wasPending = pending(ev);
      if (q.step >= 3) {
        focusQuote(false);
        if (q.step === 3 && q.auto && was && !q.wasPending) scheduleQuote();
      }
    }
  }), []);

  useEffect(() => {
    const onKey = (ev: KeyboardEvent) => {
      const q = run;
      if (!q) return;
      if (ev.altKey || ev.ctrlKey || ev.metaKey || (ev.target as Element | null)?.closest?.("input, textarea, select")) return;
      if (ev.key === "Escape") closeQuote();
      else if (ev.key === "ArrowRight") moveQuote(q.step + 1);
      else if (ev.key === "ArrowLeft") moveQuote(q.step - 1);
      else if (ev.key.toLowerCase() === "p") toggleQuote();
      else return;
      ev.preventDefault();
      ev.stopImmediatePropagation();   // the guide may have just closed: the page's own shortcuts must not see this key
    };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, []);

  // opening the sittings drawer cancels a pending start and closes the guide
  useEffect(() => { if (u.drawer) { clearTimeout(recordStartTimer); closeQuote(); } }, [u.drawer]);

  return (
    <section id="quote-guide" aria-label="Follow a quote" hidden={!r} ref={panel}>
      <div className="quote-head">
        <span id="quote-label">{r ? (r.saved ? "Recorded example · 15 Jan 2019" : "From this session") : ""}</span>
        <button id="quote-exit" type="button" aria-label="Close quote tour" onClick={() => closeQuote()}>×</button>
      </div>
      <ol id="quote-steps" aria-label="Quote tour steps">
        {r && quoteSteps.map(([label], i) => (
          <li key={label}><button type="button" data-index={i} aria-current={i === r.step ? "step" : undefined} onClick={() => moveQuote(i)}>{label}</button></li>
        ))}
      </ol>
      <div aria-live="polite"><h2 id="quote-title">{r ? TITLES(r.speaker)[r.step] : ""}</h2><p id="quote-copy">{r?.copy}</p></div>
      <div className="quote-controls">
        <button id="quote-brief" type="button" hidden={!r || r.step !== 4} onClick={() => { closeQuote(false); u.showView("briefing"); }}>Open briefing</button>
        <button id="quote-restart" type="button" hidden={!r || r.restartHidden} onClick={() => startQuote(false, true)}>Restart with May’s recorded quote</button>
        <button id="quote-pause" type="button" hidden={!!r && r.step === 4} onClick={toggleQuote}>{r?.pauseLabel || "Pause"}</button>
        <button id="quote-back" type="button" disabled={!!r && r.step === 0} onClick={() => { if (run) moveQuote(run.step - 1); }}>Back</button>
        <button id="quote-next" type="button" onClick={() => { if (run) moveQuote(run.step + 1); }}>{r?.step === 4 ? "Finish" : "Next"}</button>
      </div>
      {r && createPortal(<QuoteCard r={r} />, feature())}
    </section>
  );
}
