// Play, skip, next speaker, and the scrub bar: what has been analysed (covered), who spoke when
// (chapter ticks from the official log) and a tooltip with the time and speaker under the pointer.
import { useRef, useState } from "react";
import { partyColour, ukTime } from "../lib/format";
import { player, usePlayer } from "../lib/player";
import { useLive } from "../lib/store";

export default function PlayerBar() {
  const s = useLive();
  const pv = usePlayer();
  const scrub = useRef<HTMLDivElement>(null);
  const dragging = useRef(false);
  const [tip, setTip] = useState<{ f: number; text: string } | null>(null);
  const d = pv.duration;
  const pct = d ? (pv.t / d) * 100 : 0;

  const fractionAt = (ev: React.PointerEvent) => {
    const r = scrub.current!.getBoundingClientRect();
    return Math.min(1, Math.max(0, (ev.clientX - r.left) / r.width));
  };
  const onMove = (ev: React.PointerEvent) => {
    const f = fractionAt(ev), t = f * d, ch = player.chapterAt(t);
    setTip({ f, text: `${ukTime(t)}${ch ? `  ${ch.name}` : ""}` });
    if (dragging.current) player.seekTo(t);
  };

  return (
    <div className={`player${pv.playing ? " playing" : ""}`} id="player">
      <button className="pbtn" id="p-play" type="button" aria-label={pv.playing ? "Pause" : "Play"} onClick={() => player.togglePlay()}>
        <svg viewBox="0 0 16 16" className="i-play" aria-hidden="true"><path d="M4 2.5v11l9-5.5z" /></svg>
        <svg viewBox="0 0 16 16" className="i-pause" aria-hidden="true"><path d="M4 2.5h3v11H4zM9 2.5h3v11H9z" /></svg>
      </button>
      <button className="pbtn" id="p-back" type="button" aria-label="Back 15 seconds" title="Back 15 s (←)" onClick={() => player.seekTo(player.time() - 15)}>−15</button>
      <button className="pbtn" id="p-fwd" type="button" aria-label="Forward 15 seconds" title="Forward 15 s (→)" onClick={() => player.seekTo(player.time() + 15)}>+15</button>
      <button className="pbtn next" id="p-next" type="button" title="Jump to the next speaker in the official log (N)" onClick={() => player.nextSpeaker()}>Next speaker</button>
      <div className="scrub" id="scrub" ref={scrub} role="slider" tabIndex={0} aria-label="Position in the sitting"
        aria-valuemin={0} aria-valuemax={Math.round(d)} aria-valuenow={Math.round(pv.t)} aria-valuetext={ukTime(pv.t)}
        onPointerDown={(ev) => { dragging.current = true; scrub.current!.setPointerCapture(ev.pointerId); player.seekTo(fractionAt(ev) * d); }}
        onPointerMove={onMove}
        onPointerUp={() => { dragging.current = false; }}
        onPointerLeave={() => setTip(null)}
        onKeyDown={(ev) => {
          if (ev.key === "ArrowLeft") { ev.preventDefault(); player.seekTo(player.time() - 10); }
          if (ev.key === "ArrowRight") { ev.preventDefault(); player.seekTo(player.time() + 10); }
        }}>
        <div className="track">
          <div className="covered" id="covered">
            {d > 0 && s.coverage.map(([a, b]) => (
              <i key={`${a}-${b}`} style={{ left: `${Math.max(0, a / d) * 100}%`, width: `${Math.max(0, (Math.min(b, d) - Math.max(0, a)) / d) * 100}%` }} />
            ))}
          </div>
          <div className="played" id="played" style={{ width: `${pct}%` }} />
        </div>
        <div className="chapters" id="chapters">
          {d > 0 && player.chapters.filter((c) => (c.kind === "member" || c.kind === "procedure") && c.t >= 0 && c.t <= d).map((c) => (
            <i key={`${c.t}-${c.name}`} style={{ left: `${(c.t / d) * 100}%`, "--c": c.kind === "procedure" ? "#7a3e00" : partyColour({ party: c.party }) } as React.CSSProperties} />
          ))}
        </div>
        <div className="thumb" id="thumb" style={{ left: `${pct}%` }} />
        {tip && (
          <div className="tip" id="tip" style={{ left: `${tip.f * 100}%`, transform: `translateX(${tip.f > 0.6 ? -100 : tip.f < 0.4 ? 0 : -50}%)` }}>{tip.text}</div>
        )}
      </div>
      <span className="ptime" id="ptime">{d ? ukTime(pv.t) : ""}</span>
    </div>
  );
}
