// The guided tour: a bar at the foot of the page that walks through the dashboard one part at a time,
// switching views and outlining the part it describes. It plays itself every 9 s unless the reader
// prefers reduced motion or takes a step by hand. `?tour` opens the page on it.
import { useEffect, useLayoutEffect, useRef, useSyncExternalStore } from "react";
import { createPortal } from "react-dom";
import type { Claim } from "../types";
import { config, LABEL } from "../lib/format";
import { urlParams } from "../lib/player";
import { pending, store, useLive } from "../lib/store";
import { guide, useUi, type Ui, type ViewName } from "../lib/ui";
import { cancelRecordStart, closeQuote, commonsExample, maySitting, quoteActive } from "./QuoteGuide";

// -- helpers shared with the quote guide ------------------------------------------------------
/** Where the page was before a guide took it over: the open view and every scroll offset. */
export interface Snapshot { view: ViewName; scroll: number; offsets: [Element, number][] }
export function snapshot(view: ViewName): Snapshot {
  return { view, scroll: window.scrollY, offsets: [...document.querySelectorAll(".view,.side")].map((el) => [el, el.scrollTop]) };
}
/** Run once React has rendered what a showView() asked for. */
export function afterRender(fn: () => void) { requestAnimationFrame(() => requestAnimationFrame(fn)); }
export function restoreSnapshot(ui: Ui, s: Snapshot, focusId: string) {
  ui.showView(s.view);
  afterRender(() => {
    for (const [el, offset] of s.offsets) el.scrollTop = offset;
    window.scrollTo({ top: s.scroll, behavior: "instant" });
    document.getElementById(focusId)?.focus({ preventScroll: true });
  });
}
export const reducedMotion = () => matchMedia("(prefers-reduced-motion: reduce)").matches;

// -- the tour's state, shared by the header button and the panel --------------------------------
interface Step { title: string; target: string; view: ViewName; text: string }
interface Sample { title: string; body: string; link: boolean }
interface TourRun {
  steps: Step[]; step: number; claim: Claim | undefined; auto: boolean; saved: Snapshot;
  timer?: ReturnType<typeof setTimeout>; highlight: Element | null; sample: Sample | null;
}

let run: TourRun | null = null;
let ready = false;
let ui: Ui | null = null;
let version = 0;
let booted = false;
const listeners = new Set<() => void>();
const emit = () => { version++; listeners.forEach((fn) => fn()); };
const subscribe = (fn: () => void) => { listeners.add(fn); return () => { listeners.delete(fn); }; };
const useTour = () => { useSyncExternalStore(subscribe, () => version); return run; };

let sampleEl: HTMLElement | null = null;
function sample(): HTMLElement {
  if (!sampleEl) { sampleEl = document.createElement("article"); sampleEl.className = "tour-sample"; }
  return sampleEl;
}

function tourSteps(): Step[] {
  const q = !!config()?.question;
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
    { title: q ? "See where speakers stand" : "Compare the speakers", target: "#question", view: "timeline",
      text: q ? "The motion anchors the comparison. Speakers are grouped by the position expressed in their remarks, including those whose stance is still unclear." : "The scorecard collects each speaker’s interventions, how directly they answered and their fact-check results." },
    { title: "Check the evidence", target: "#view-checks", view: "checks",
      text: "Compare the claim with the verdict, then open the cited source. A claim can remain unverified when the evidence is insufficient." },
    { title: "Take away the briefing", target: "#view-briefing", view: "briefing",
      text: "Choose Write the briefing to turn the analysed speeches into a report. Once ready, you can copy the key moments and follow-up questions." },
  ];
}

/** The user switched to a view other than the step's: the tour ends where they are. */
const onView = (v: ViewName) => { if (run && v !== run.steps[run.step].view) finishTour(false); };

export function tourActive() { return !!run; }

export function startTour() {
  if (!ui) return;
  cancelRecordStart();
  const fromQuote = quoteActive() ? closeQuote() : null;
  if (run) { finishTour(); return; }
  const checked = [...store.claims.values()].filter((c) => {
    const t = store.turns.get(c.turn_id)?.turn;
    return c.checkable && t && t.side !== "chair";
  });
  const claim = checked.find((c) => {
    const k = store.checks.get(c.id);
    return !pending(k) && k?.sources?.some((s) => s.url && s.quote);
  }) || checked[0];
  const steps = tourSteps();
  if (!config()?.uk_commons) steps[0].title = "Watch the debate";
  const q = document.getElementById("question");
  if (!q || q.hidden) steps.splice(5, 1);
  run = { steps, step: 0, claim, auto: !reducedMotion(), saved: fromQuote || snapshot(ui.view), highlight: null, sample: null };
  guide.active = "tour";
  ui.onViewChange.current = onView;
  if (claim?.quote) ui.setHighlight({ turnId: claim.turn_id, words: claim.quote });
  document.body.classList.add("tour-active");
  showTourStep(0);
  afterRender(() => document.getElementById("tour-next")?.focus({ preventScroll: true }));
}

function showExample(r: TourRun, view: ViewName, target: Element) {
  if (view !== "transcript" && view !== "timeline" && view !== "topics" && view !== "checks") return;
  if (r.claim || ui?.session !== maySitting) return;
  const e = commonsExample;
  const details: Record<typeof view, [string, string]> = {
    transcript: [e.speaker, "“" + e.quote + "”"],
    timeline: [e.speaker, e.argument],
    topics: [e.topic, e.argument],
    checks: [LABEL[e.status], "“" + e.source.quote + "”"],
  };
  const [title, body] = details[view];
  r.sample = { title, body, link: view === "checks" };
  target.prepend(sample());
}

function showTourStep(index: number) {
  const r = run;
  if (!r || !ui) return;
  r.highlight?.classList.remove("tour-highlight");
  r.highlight = null;
  sampleEl?.remove();
  r.sample = null;
  r.step = index;
  const step = r.steps[index];
  ui.showView(step.view);
  emit();
  scheduleTour();
  afterRender(() => {
    if (run !== r || r.step !== index) return;
    const target = document.querySelector<HTMLElement>(step.target);
    if (!target) return;
    r.highlight = target;
    target.classList.add("tour-highlight");
    const isView = target.matches(".view");
    if (isView) { showExample(r, step.view, target); target.scrollTop = 0; }
    emit();
    const c = r.claim;
    let anchor: Element = target;
    if (c && isView) {
      const cid = CSS.escape(c.id), tid = CSS.escape(c.turn_id);
      const byView: Partial<Record<ViewName, string>> = { transcript: `.tr[data-turn="${tid}"]`, timeline: `.card[data-turn="${tid}"]`,
        checks: `.fc-go[data-claim="${cid}"]`, topics: `button[data-topic="${CSS.escape(c.topic_id)}"]` };
      const sel = byView[step.view];
      const item = sel ? target.querySelector(sel) : null;
      if (item) anchor = item.closest(".fc,.topic,.card,.tr") || item;
    }
    anchor.scrollIntoView({ block: "nearest", inline: "nearest" });
    if (matchMedia("(max-width: 1100px)").matches) {
      const top = anchor.getBoundingClientRect().top + window.scrollY - 16;
      window.scrollTo({ top, behavior: reducedMotion() ? "instant" : "smooth" });
    }
  });
}

function scheduleTour() {
  const r = run;
  if (!r) return;
  clearTimeout(r.timer);
  const last = r.step === r.steps.length - 1;
  if (r.auto && !last) r.timer = setTimeout(() => { if (run === r) showTourStep(r.step + 1); }, 9000);
  emit();
}

function manualStep(direction: number) {
  const r = run;
  if (!r) return;
  const next = r.step + direction;
  if (next === r.steps.length) { finishTour(); return; }
  if (next < 0) return;
  r.auto = false;
  showTourStep(next);
}

/** Ends the tour. With `restore`, the page goes back to the view and scroll it had before; returns that. */
export function finishTour(restore = true): Snapshot | null {
  const previous = run;
  if (!previous) return null;
  clearTimeout(previous.timer);
  previous.highlight?.classList.remove("tour-highlight");
  sampleEl?.remove();
  run = null;
  if (guide.active === "tour") guide.active = null;
  document.body.classList.remove("tour-active");
  if (ui) {
    if (ui.onViewChange.current === onView) ui.onViewChange.current = null;
    if (previous.claim?.quote) ui.setHighlight(null);
  }
  emit();
  if (!restore || !ui) return null;
  restoreSnapshot(ui, previous.saved, "tour-start");
  return previous.saved;
}
export const closeTour = finishTour;

// -- components -------------------------------------------------------------------------------
export function TourButton() {
  const r = useTour();
  return (
    <button type="button" id="tour-start" className="tour-start" aria-expanded={!!r} aria-controls="tour-guide" disabled={!ready} onClick={startTour}>Tour</button>
  );
}

export default function Tour() {
  const u = useUi();
  const r = useTour();
  useLive();   // re-check the outlined part when the page re-renders it
  const panel = useRef<HTMLElement>(null);

  useLayoutEffect(() => { ui = u; });

  useEffect(() => {
    ready = true; emit();
    if (!booted) {
      booted = true;
      const t = urlParams.get("tour");
      if (urlParams.has("tour") && t !== "record" && t !== "quote") startTour();
    }
    return () => { ready = false; emit(); };
  }, []);

  // React may replace an outlined element (the speaker card does when the speaker changes)
  useEffect(() => {
    if (!run?.highlight || run.highlight.isConnected) return;
    const el = document.querySelector(run.steps[run.step].target);
    if (el) { el.classList.add("tour-highlight"); run.highlight = el; }
  });

  useEffect(() => {
    const el = panel.current;
    if (!el) return;
    const ro = new ResizeObserver(() => document.body.style.setProperty("--tour-height", el.offsetHeight + "px"));
    ro.observe(el);
    return () => ro.disconnect();
  }, []);

  useEffect(() => {
    const onKey = (ev: KeyboardEvent) => {
      if (!run) return;
      if (ev.key === "Escape") { ev.preventDefault(); ev.stopImmediatePropagation(); finishTour(); return; }
      if ((ev.target as Element | null)?.closest?.("#tour-guide") && (ev.key === "ArrowRight" || ev.key === "ArrowLeft")) {
        ev.preventDefault(); ev.stopImmediatePropagation(); manualStep(ev.key === "ArrowRight" ? 1 : -1);
      }
    };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, []);

  // opening the sittings drawer, or the sitting being reset, ends the tour
  useEffect(() => { if (u.drawer) finishTour(); }, [u.drawer]);
  useEffect(() => store.onEvent((ev) => { if (ev.type === "session.reset") finishTour(); }), []);

  const step = r?.steps[r.step];
  const total = r?.steps.length || 0;
  const last = !!r && r.step === total - 1;
  return (
    <section className="tour-guide" id="tour-guide" aria-label="Guided tour" hidden={!r} ref={panel}>
      <div className="tour-description" aria-live="polite" aria-atomic="true">
        <span id="tour-progress">{r ? "Guided tour  /  " + String(r.step + 1).padStart(2, "0") + " of " + total : ""}</span>
        <h2 id="tour-title">{step?.title}</h2>
        <p id="tour-copy">{step?.text}</p>
      </div>
      <div className="tour-controls">
        <button type="button" id="tour-auto" hidden={last} onClick={() => { if (run) { run.auto = !run.auto; scheduleTour(); } }}>{!r || r.auto ? "Pause tour" : "Play tour"}</button>
        <button type="button" id="tour-back" disabled={!r || r.step === 0} onClick={() => manualStep(-1)}>Back</button>
        <button type="button" id="tour-next" onClick={() => manualStep(1)}>{last ? "Finish" : "Next"}</button>
        <button type="button" id="tour-exit" aria-label="Exit tour" onClick={() => finishTour()}>Exit</button>
      </div>
      <progress id="tour-meter" aria-label="Tour progress" max={total || 1} value={r ? r.step + 1 : 0}></progress>
      {r?.sample && createPortal(
        <>
          <small>Recorded example · 15 January 2019</small><h3>{r.sample.title}</h3><p>{r.sample.body}</p>
          {r.sample.link && <a href={commonsExample.source.url} target="_blank" rel="noopener">{commonsExample.source.label} ↗</a>}
        </>,
        sample(),
      )}
    </section>
  );
}
