// The right column: "Right now", the tabs and the open view. The timeline stays mounted (its scroll
// position and reply links survive a tab switch); the other views render only while open.
import { useEffect, useRef, type ReactNode } from "react";
import { answers, checkable, verdictOf } from "../lib/derive";
import { config } from "../lib/format";
import { useLive } from "../lib/store";
import { useUi, VIEWS, type ViewName } from "../lib/ui";
import Timeline from "./views/Timeline";
import Topics from "./views/Topics";
import Checks from "./views/Checks";
import Answers from "./views/Answers";
import Speakers from "./views/Speakers";
import Promises from "./views/Promises";
import Alerts, { AlertsCount, AlertWatcher } from "./views/Alerts";
import Transcript from "./views/Transcript";
import Briefing from "./views/Briefing";
import Memory from "./views/Memory";

const TITLES: Record<ViewName, string> = {
  timeline: "Timeline", topics: "Topics", checks: "Fact-checks", answers: "Answers", speakers: "Speakers",
  promises: "Promises", alerts: "Alerts", transcript: "Transcript", briefing: "Briefing", memory: "Search all sittings",
};

function RightNow() {
  const s = useLive();
  const cfg = config();
  const el = useRef<HTMLParagraphElement>(null);
  const text = s.now.text;
  useEffect(() => {   // a short fade each time the line changes
    const p = el.current;
    if (!p || !text) return;
    p.classList.remove("swap"); void p.offsetWidth; p.classList.add("swap");
  }, [text]);
  const idle = cfg && !cfg.uk_commons
    ? <>Press Start live analysis to transcribe the debate and follow the arguments.</>
    : <>Press <b>Start live analysis</b>. Speakers, arguments and fact-checks are worked out live from the audio.</>;
  return (
    <section className="rightnow" id="rightnow" data-kind={s.now.kind}>
      <span className="rn-label">Right now</span>
      <p id="now-text" ref={el}>{text || idle}</p>
    </section>
  );
}

function Tabs() {
  const s = useLive();
  const { view, showView, topic, setTopic } = useUi();
  const checks = [...s.claims.values()].filter(checkable);
  const checked = checks.filter((c) => verdictOf(s, c) !== "checking").length;
  const all = answers(s);
  const unanswered = all.filter((x) => x.quality === "clear_non_reply").length;
  const topics = new Set([...s.claims.values()].map((c) => c.topic_id)).size;
  const topicName = topic && (s.topics.get(topic)?.title || [...s.claims.values()].find((c) => c.topic_id === topic)?.topic);
  const count: Partial<Record<ViewName, ReactNode>> = {
    topics: topics ? <span className="count" id="n-topics">{topics}</span> : null,
    checks: checks.length ? <span className="count" id="n-checks">{checked}/{checks.length}</span> : null,
    answers: all.length ? (
      <span className={`count${unanswered ? " warn" : ""}`} id="n-answers" title={`${all.length} questions, ${unanswered} not answered`}>{all.length}</span>
    ) : null,
    promises: s.commitments.size ? <span className="count" id="n-promises">{s.commitments.size}</span> : null,
    alerts: <AlertsCount />,
  };
  return (
    <nav className="tabs" role="tablist" aria-label="Views">
      {VIEWS.map((v) => (
        <button key={v} role="tab" id={`tab-${v}`} aria-selected={view === v} aria-controls={`view-${v}`} data-view={v} onClick={() => showView(v)}>
          {TITLES[v]}{count[v] && <> {count[v]}</>}
        </button>
      ))}
      {topic && (
        <span className="filter" id="filter">Topic: <b id="filter-name">{topicName}</b> <button type="button" id="filter-clear" onClick={() => setTopic(null)}>Show all</button></span>
      )}
    </nav>
  );
}

function View({ name, children }: { name: ViewName; children: ReactNode }) {
  const { view } = useUi();
  return <section className="view" id={`view-${name}`} role="tabpanel" aria-labelledby={`tab-${name}`} hidden={view !== name}>{view === name && children}</section>;
}

export default function Main() {
  const { view } = useUi();
  return (
    <main className="main">
      <RightNow />
      <Tabs />
      <section className="view" id="view-timeline" role="tabpanel" aria-labelledby="tab-timeline" hidden={view !== "timeline"}>
        <Timeline />
      </section>
      <View name="topics"><Topics /></View>
      <View name="checks"><Checks /></View>
      <View name="answers"><Answers /></View>
      <View name="speakers"><Speakers /></View>
      <View name="promises"><Promises /></View>
      <View name="alerts"><Alerts /></View>
      <View name="briefing"><Briefing /></View>
      <View name="transcript"><Transcript /></View>
      <View name="memory"><Memory /></View>
      <AlertWatcher />
    </main>
  );
}
