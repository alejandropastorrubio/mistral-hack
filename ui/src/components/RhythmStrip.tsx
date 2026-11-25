// The rhythm strip under the video (D3): three thin lanes across the sitting, on the scrub bar's time
// scale. Who held the floor, what they talked about, and marks for the moments worth going back to.
// Hover shows what is there; a click (or Enter on a mark) plays from that moment.
import { memo, useRef, useState, useSyncExternalStore } from "react";
import { hhmm, plural } from "../lib/format";
import { player } from "../lib/player";
import { MARK, rhythmOf, segmentAt, viewRange, type Marker, type Range, type Segment } from "../lib/rhythm";
import { useLive } from "../lib/store";
import "./rhythm.css";

const pct = (t: number, r: Range) => ((t - r.from) / (r.to - r.from)) * 100;
const markTip = (m: Marker) => `${hhmm(m.t)} · ${m.who} · ${m.what}`;
const markLabel = (m: Marker) => `${m.name}, ${hhmm(m.t)}, ${m.who}${m.what !== m.name ? `: ${m.what}` : ""}`;

/** Only the duration: the strip does not redraw on every tick of the playhead. */
const useDuration = () => useSyncExternalStore(player.subscribe, () => player.getView().duration);

const Lane = memo(function Lane({ segs, range }: { segs: Segment[]; range: Range }) {
  return <>
    {segs.map((x) => {
      if (x.t1 <= range.from || x.t0 >= range.to) return null;
      const a = Math.max(x.t0, range.from), b = Math.min(x.t1, range.to);
      return <i key={`${x.key}-${x.t0}`} style={{ left: `${pct(a, range)}%`, width: `${pct(b, range) - pct(a, range)}%`, background: x.colour }} />;
    })}
  </>;
});

function Playhead({ range }: { range: Range }) {
  const t = useSyncExternalStore(player.subscribe, () => player.getView().t);
  if (t < range.from || t > range.to) return null;
  return <div className="rh-head-line" style={{ left: `${pct(t, range)}%` }} aria-hidden="true" />;
}

export default function RhythmStrip() {
  const s = useLive();
  const r = rhythmOf(s);
  const duration = useDuration();
  const [whole, setWhole] = useState(false);
  const [tip, setTip] = useState<{ f: number; text: string } | null>(null);
  const [focus, setFocus] = useState(0);
  const lanes = useRef<HTMLDivElement>(null);
  const marks = useRef<HTMLDivElement>(null);

  if (!r.speakers.length) return null;
  const range = viewRange(r.span, duration, whole);
  const shown = r.markers.filter((m) => m.t >= range.from && m.t <= range.to);
  const active = Math.min(focus, Math.max(0, shown.length - 1));
  // marks at nearly the same moment step to the right so each can be seen and pointed at
  const stack = shown.map(() => 0);
  for (let i = 1; i < shown.length; i++) {
    if (pct(shown[i].t, range) - pct(shown[i - 1].t, range) < 1.5) stack[i] = Math.min(stack[i - 1] + 1, 3);
  }

  const at = (ev: React.PointerEvent | React.MouseEvent) => {
    const box = lanes.current!.getBoundingClientRect();
    const f = Math.min(1, Math.max(0, (ev.clientX - box.left) / box.width));
    return { f, t: range.from + f * (range.to - range.from) };
  };
  const hover = (ev: React.PointerEvent) => {
    if ((ev.target as HTMLElement).closest(".rh-mark")) return;
    const { f, t } = at(ev);
    const who = segmentAt(r.speakers, t), topic = segmentAt(r.topics, t);
    setTip({ f, text: [hhmm(t), who?.label, topic?.label].filter(Boolean).join(" · ") });
  };
  const showMark = (m: Marker) => setTip({ f: pct(m.t, range) / 100, text: markTip(m) });
  const move = (ev: React.KeyboardEvent) => {
    const keys: Record<string, number> = { ArrowRight: active + 1, ArrowLeft: active - 1, Home: 0, End: shown.length - 1 };
    if (!(ev.key in keys)) return;
    ev.preventDefault();
    const i = Math.min(shown.length - 1, Math.max(0, keys[ev.key]));
    setFocus(i);
    marks.current?.querySelectorAll<HTMLButtonElement>(".rh-mark")[i]?.focus();
  };

  return (
    <section className="rhythm" aria-label="Rhythm of the sitting">
      <div className="rh-top">
        <span className="rh-title">{range.zoomed ? `Analysed part, ${hhmm(range.from)}–${hhmm(range.to)}` : "Whole sitting"}</span>
        {range.canZoom && (
          <button type="button" className="rh-zoom" aria-pressed={whole} onClick={() => setWhole((w) => !w)}
            title={whole ? "Show only the part analysed so far" : "Show the whole recording, on the scrub bar's scale"}>Whole sitting</button>
        )}
      </div>
      <div className="rh-grid">
        <span className="rh-label" aria-hidden="true">Speakers</span>
        <span className="rh-label" aria-hidden="true">Topics</span>
        <span className="rh-label" aria-hidden="true">Marks</span>
        <div className="rh-lanes" ref={lanes} onPointerMove={hover} onPointerLeave={() => setTip(null)}
          onClick={(ev) => { if (!(ev.target as HTMLElement).closest(".rh-mark")) player.seekTo(at(ev).t); }}>
          <div className="rh-lane rh-who" role="img"
            aria-label={`Speakers lane: ${plural(new Set(r.speakers.map((x) => x.key)).size, "speaker")} held the floor`}>
            <Lane segs={r.speakers} range={range} />
          </div>
          <div className="rh-lane rh-topic" role="img"
            aria-label={`Topics lane: ${[...new Set(r.topics.map((x) => x.label))].join(", ") || "no topics yet"}`}>
            <Lane segs={r.topics} range={range} />
          </div>
          <div className="rh-lane rh-marks" ref={marks} role="toolbar"
            aria-label={shown.length ? `Marks lane: ${plural(shown.length, "mark")}. Arrow keys move between them, Enter plays from one.` : "Marks lane: none yet"}
            onKeyDown={move}>
            {shown.map((m, i) => (
              <button key={m.id} type="button" className={`rh-mark k-${m.kind}`} style={{ left: `calc(${pct(m.t, range)}% + ${stack[i] * 9}px)` }}
                tabIndex={i === active ? 0 : -1} aria-label={markLabel(m)}
                onClick={() => player.seekTo(Math.max(0, m.t - 2))}
                onPointerEnter={() => showMark(m)} onFocus={() => { setFocus(i); showMark(m); }} onBlur={() => setTip(null)}>
                <span aria-hidden="true">{MARK[m.kind].glyph}</span>
              </button>
            ))}
          </div>
          <Playhead range={range} />
          {tip && (
            <div className="rh-tip" aria-hidden="true" style={{ left: `${tip.f * 100}%`, transform: `translateX(${tip.f > 0.6 ? -100 : tip.f < 0.4 ? 0 : -50}%)` }}>{tip.text}</div>
          )}
        </div>
      </div>
    </section>
  );
}
