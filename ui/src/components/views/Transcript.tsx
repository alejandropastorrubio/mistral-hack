// Transcript: every speech in order, the live caption at the end while words keep coming.
//
// Each sentence plays from its moment when clicked (its time is estimated: see lib/citation.ts), the
// sentence being played is highlighted, and selected text can be cited, linked or played. The text is the
// automatic transcript, never the official record, and says so.
import { memo, useCallback, useEffect, useLayoutEffect, useReducer, useRef, useState, useSyncExternalStore } from "react";
import type { Turn } from "../../types";
import { citation, locate, markRange, RECORD, sentencesOf, timeAtChar, type RecordStatus, type Sentence } from "../../lib/citation";
import { clipUrl, config, displayName, hhmm, profileFrom, roleLine, shortParty, trim } from "../../lib/format";
import { player } from "../../lib/player";
import { store, useLive } from "../../lib/store";
import { useUi } from "../../lib/ui";
import { hansardLabel, OfficialText } from "../OfficialText";
import "../transcript.css";

const FRESH_MS = 8000;
const tourActive = () => document.body.classList.contains("tour-active");

/** The sentence, with its part of the highlighted words (a guided tour's quote) marked. */
function body(x: Sentence, m: [number, number] | null) {
  if (!m || m[1] <= x.start || m[0] >= x.end) return x.text;
  const a = Math.max(m[0], x.start) - x.start, b = Math.min(m[1], x.end) - x.start;
  return <>{x.text.slice(0, a)}<mark>{x.text.slice(a, b)}</mark>{x.text.slice(b)}</>;
}

interface RowProps { t: Turn; who: string; role: string; words?: string; cur: number; status: RecordStatus; onCite: (t: Turn) => void }

const TurnRow = memo(function TurnRow({ t, who, role, words, cur, status, onCite }: RowProps) {
  const m = markRange(t.text, words);
  return (
    <div className="tr" data-turn={t.id} data-record={status}>
      <button className="when" type="button" data-seek={t.t_start} title="Play from here" onClick={() => player.seekTo(t.t_start)}>{hhmm(t.t_start)}</button>
      <div>
        <p className="tr-who">
          {who} <span>{role}</span>
          <button className="tr-cite" type="button" onClick={() => onCite(t)} aria-label={`Copy a citation of ${who}'s speech at ${hhmm(t.t_start)}`}>Cite</button>
        </p>
        <p className="tr-text">
          {sentencesOf(t).map((x, i) => (
            <span key={x.start} className={i === cur ? "sent now" : "sent"} data-t={x.t0.toFixed(1)}>{body(x, m)}</span>
          ))}
        </p>
        <OfficialText t={t} />
      </div>
    </div>
  );
});

/** The turn and sentence at the playhead ("id|sentence|playing"), redrawn only when that changes. */
function useCurrent(turns: Turn[], engaged: boolean): string {
  return useSyncExternalStore(player.subscribe, () => {
    const v = player.getView();
    if (!(v.duration > 0) || !(v.playing || player.wantLive || engaged)) return "";
    const hit = locate(turns, v.t);
    return hit ? `${hit.id}|${hit.i}|${v.playing ? 1 : 0}` : "";
  });
}

interface Pick { turn: Turn; start: number; quote: string; x: number; y: number }

/** The selected text inside one speech of the transcript, or null. */
function readSelection(box: HTMLElement | null): Pick | null {
  const sel = getSelection();
  if (!box || !sel || sel.isCollapsed || !sel.rangeCount) return null;
  const r = sel.getRangeAt(0);
  const textOf = (n: Node) => (n.nodeType === 1 ? (n as Element) : n.parentElement)?.closest<HTMLElement>(".tr-text") || null;
  const el = textOf(r.startContainer);
  const id = el?.closest<HTMLElement>(".tr[data-turn]")?.dataset.turn;
  const turn = id ? store.turnOf(id) : undefined;
  if (!el || !turn || !box.contains(el)) return null;
  const pre = document.createRange();
  pre.selectNodeContents(el);
  pre.setEnd(r.startContainer, r.startOffset);
  const start = pre.toString().length;
  // a selection running on into the next speech is cut at the end of this one
  const quote = (textOf(r.endContainer) === el ? r.toString() : turn.text.slice(start)).trim();
  if (!quote) return null;
  const rect = r.getClientRects()[0] || r.getBoundingClientRect();
  return { turn, start: start + (r.toString().length - r.toString().trimStart().length), quote, x: rect.left + rect.width / 2, y: rect.top };
}

export default function Transcript() {
  const s = useLive();
  const { highlight, toast } = useUi();
  const [follow, setFollow] = useState(true);
  const [engaged, setEngaged] = useState(false);
  const [pick, setPick] = useState<Pick | null>(null);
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
  const cur = useCurrent(rows.map((r) => r.turn), engaged);
  const [curTurn, curIdx, curPlaying] = cur ? cur.split("|") : ["", "-1", "0"];
  const replaying = curPlaying === "1" && !player.capturing;

  // live: keep the newest words in view (not while replaying an earlier part, or while text is selected)
  useLayoutEffect(() => {
    const view = box.current?.closest(".view");
    if (!view || tourActive() || !follow || replaying || pick) return;
    if (atBottom.current || player.capturing) { view.scrollTop = view.scrollHeight; atBottom.current = true; }
  });
  // replaying: keep the sentence being played in view
  useEffect(() => {
    const view = box.current?.closest(".view");
    if (!view || !follow || !replaying || tourActive() || pick) return;
    const el = box.current?.querySelector(`.tr[data-turn="${CSS.escape(curTurn)}"] .sent.now`);
    if (!el) return;
    const vr = view.getBoundingClientRect(), er = el.getBoundingClientRect();
    if (er.top < vr.top + 48 || er.bottom > vr.bottom - 24) view.scrollTop += er.top - vr.top - vr.height / 3;
  }, [cur, follow, replaying, curTurn, pick]);

  // the toolbar for selected text follows the selection, and goes with it
  useEffect(() => {
    const view = box.current?.closest(".view");
    const update = () => setPick(readSelection(box.current));
    const esc = (ev: KeyboardEvent) => { if (ev.key === "Escape" && readSelection(box.current)) getSelection()?.removeAllRanges(); };
    document.addEventListener("selectionchange", update);
    document.addEventListener("keydown", esc);
    view?.addEventListener("scroll", update, { passive: true });
    return () => {
      document.removeEventListener("selectionchange", update);
      document.removeEventListener("keydown", esc);
      view?.removeEventListener("scroll", update);
    };
  }, []);

  const copy = useCallback(async (text: string, what: string) => {
    try {
      await navigator.clipboard.writeText(text);
      toast(<><b>{what}</b><span>{trim(text, 200)}</span></>, "info");
    } catch {
      toast(<><b>Could not copy to the clipboard</b><span>{text}</span></>, "warn");
    }
  }, [toast]);
  const citeAt = useCallback((t: Turn, quote: string, at: number) => {
    const p = profileFrom(store.speakers, t.speaker_key, t);
    return citation({ cfg: config(), speaker: displayName(p, t.speaker_key), party: shortParty(p) || null, time: hhmm(at), quote });
  }, []);
  const onCite = useCallback((t: Turn) => { void copy(citeAt(t, t.text, t.t_start), "Citation copied"); }, [copy, citeAt]);

  const playAt = (t: number) => { setEngaged(true); player.seekTo(t); };
  const lp = live ? profileFrom(s.speakers, c.key, { speaker: c.name, side: c.side }) : null;
  const pickClip = pick ? clipUrl(pick.turn) : null;
  return <>
    <label className="follow"><input type="checkbox" id="follow" checked={follow} onChange={(e) => setFollow(e.target.checked)} /> Follow live</label>
    {s.hansard ? (
      <p className="tr-record official" id="tr-record">
        <span className="tr-badge">{hansardLabel(s.hansard)}</span> Our transcript, checked against {s.hansard.url
          ? <a href={s.hansard.url} target="_blank" rel="noreferrer">Hansard</a> : "Hansard"}: {s.hansard.turns_aligned} of {s.hansard.turns} speeches
        matched{s.hansard.speakers_changed ? `, ${s.hansard.speakers_changed} speaker${s.hansard.speakers_changed === 1 ? "" : "s"} corrected` : ""}.
        Open "Official text" under a speech to read the record.
      </p>
    ) : (
      <p className="tr-record" id="tr-record">
        <span className="tr-badge">Provisional</span> {RECORD.automatic}. Times are estimated from each speech.
        <span className="tr-key"><span className="tr-prov">Grey text</span> is provisional: still being spoken.</span>
      </p>
    )}
    <div className="transcript" id="transcript" ref={box} aria-describedby="tr-record"
      onClick={(ev) => {
        const target = ev.target as HTMLElement;
        if (target.closest(".when[data-seek]")) setEngaged(true);
        const el = target.closest<HTMLElement>(".sent[data-t]");
        if (el && getSelection()?.isCollapsed !== false) playAt(Number(el.dataset.t));
      }}>
      {rows.map(({ turn: t }) => {
        const p = profileFrom(s.speakers, t.speaker_key, t);
        const words = highlight && (!highlight.turnId || highlight.turnId === t.id) ? highlight.words : undefined;
        return <TurnRow key={t.id} t={t} who={displayName(p, t.speaker_key)} role={roleLine(p, t)} words={words}
          cur={curTurn === t.id ? Number(curIdx) : -1} status={t.official_text ? "official" : "automatic"} onCite={onCite} />;
      })}
      {live && (
        <div className="tr live" data-record="provisional">
          <span className="when">now</span>
          <div>
            <p className="tr-who">{displayName(lp, c.key)} <span className="tr-badge prov">Provisional</span></p>
            <p className="tr-text">{c.all.join(" ")}</p>
          </div>
        </div>
      )}
      {!rows.length && !live && <p className="empty center">The transcript builds up here as people speak.</p>}
    </div>
    {pick && (
      <div className="tr-pick" role="toolbar" aria-label="Selected text" style={{ left: pick.x, top: pick.y }}
        onMouseDown={(ev) => ev.preventDefault()}>
        <button type="button" onClick={() => void copy(citeAt(pick.turn, pick.quote, timeAtChar(pick.turn, pick.start)), "Citation copied")}>Copy citation</button>
        {pickClip && <button type="button" onClick={() => void copy(pickClip, "Clip link copied")}>Copy clip link</button>}
        <button type="button" onClick={() => playAt(timeAtChar(pick.turn, pick.start))}>Play from here</button>
      </div>
    )}
  </>;
}
