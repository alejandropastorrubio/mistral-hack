// Transcript: every speech in order, the live caption at the end while words keep coming.
import { useEffect, useLayoutEffect, useReducer, useRef, useState } from "react";
import { displayName, hhmm, profileFrom, roleLine } from "../../lib/format";
import { player } from "../../lib/player";
import { useLive } from "../../lib/store";
import { useUi } from "../../lib/ui";

const FRESH_MS = 8000;
const tourActive = () => document.body.classList.contains("tour-active");

/** The text with the first occurrence of `words` (any case) marked. */
function marked(text: string, words: string | undefined) {
  const at = words ? text.toLowerCase().indexOf(words.toLowerCase()) : -1;
  if (!words || at < 0) return text;
  return <>{text.slice(0, at)}<mark>{text.slice(at, at + words.length)}</mark>{text.slice(at + words.length)}</>;
}

export default function Transcript() {
  const s = useLive();
  const { highlight } = useUi();
  const [follow, setFollow] = useState(true);
  const [, redraw] = useReducer((n: number) => n + 1, 0);
  const box = useRef<HTMLDivElement>(null);
  const atBottom = useRef(true);

  // where the reader is, measured before new rows arrive
  useEffect(() => {
    const view = box.current?.closest(".view");
    if (!view) return;
    const onScroll = () => { atBottom.current = view.scrollHeight - view.scrollTop - view.clientHeight < 80; };
    view.addEventListener("scroll", onScroll, { passive: true });
    return () => view.removeEventListener("scroll", onScroll);
  }, []);

  // on opening the tab: the latest words, or the top while a guided tour points at something
  useLayoutEffect(() => {
    const view = box.current?.closest(".view");
    if (!view) return;
    view.scrollTop = tourActive() ? 0 : view.scrollHeight;
    atBottom.current = !tourActive();
  }, []);

  const c = s.caption;
  const live = !!c.key && c.all.length > 0 && Date.now() - c.at < FRESH_MS;
  // the caption row goes once the words stop: redraw when it turns stale
  useEffect(() => {
    if (!live) return;
    const id = setTimeout(redraw, Math.max(0, FRESH_MS - (Date.now() - c.at)) + 50);
    return () => clearTimeout(id);
  }, [live, c.at]);

  const rows = s.orderedTurns();
  useLayoutEffect(() => {
    const view = box.current?.closest(".view");
    if (!view || tourActive() || !follow) return;
    if (atBottom.current || player.capturing) { view.scrollTop = view.scrollHeight; atBottom.current = true; }
  });

  const lp = live ? profileFrom(s.speakers, c.key, { speaker: c.name, side: c.side }) : null;
  return <>
    <label className="follow"><input type="checkbox" id="follow" checked={follow} onChange={(e) => setFollow(e.target.checked)} /> Follow live</label>
    <div className="transcript" id="transcript" ref={box}>
      {rows.map(({ turn: t }) => {
        const p = profileFrom(s.speakers, t.speaker_key, t);
        const words = highlight && (!highlight.turnId || highlight.turnId === t.id) ? highlight.words : undefined;
        return (
          <div className="tr" data-turn={t.id} key={t.id}>
            <button className="when" type="button" data-seek={t.t_start} title="Play from here" onClick={() => player.seekTo(t.t_start)}>{hhmm(t.t_start)}</button>
            <div>
              <p className="tr-who">{displayName(p, t.speaker_key)} <span>{roleLine(p, t)}</span></p>
              <p className="tr-text">{marked(t.text, words)}</p>
            </div>
          </div>
        );
      })}
      {live && (
        <div className="tr live">
          <span className="when">now</span>
          <div><p className="tr-who">{displayName(lp, c.key)}</p><p className="tr-text">{c.all.join(" ")}</p></div>
        </div>
      )}
      {!rows.length && !live && <p className="empty center">The transcript builds up here as people speak.</p>}
    </div>
  </>;
}
