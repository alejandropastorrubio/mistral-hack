// Speakers: who spoke, for how long, what they claimed and how it checked out, and how questions went.
import { scoreboard, total, type SpeakerRow } from "../../lib/derive";
import { displayName, mmss, profileFrom } from "../../lib/format";
import { player } from "../../lib/player";
import { useLive } from "../../lib/store";
import { Avatar, Mini } from "../common";

function Qa({ o }: { o: SpeakerRow["asked"] }) {
  const n = total(o);
  if (!n) return <>–</>;
  return <>
    <Mini n={o.clear_reply} cls="v-supported" label="answered" />
    <Mini n={o.ambivalent} cls="v-misleading" label="partly answered" />
    <Mini n={o.clear_non_reply} cls="v-contradicted" label="not answered" />
    <span className="of">of {n}</span>
  </>;
}

export default function Speakers() {
  const s = useLive();
  const rows = scoreboard(s);
  const all = rows.reduce((n, r) => n + r.secs, 0) || 1;

  return <>
    <div className="scoreboard" id="scoreboard">
      {rows.length > 0 && (
        <table className="board">
          <caption>Speaking time and record in this sitting. Unnamed voices are grouped as "Unidentified".</caption>
          <thead>
            <tr>
              <th scope="col">Speaker</th><th scope="col">Time</th><th scope="col" className="num">Speeches</th>
              <th scope="col">Claims</th><th scope="col" title="How they answered the questions put to them">Their answers</th>
              <th scope="col" title="How the questions they asked were answered">Their questions</th><th scope="col" className="num">Promises</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((r) => {
              const p = profileFrom(s.speakers, r.key, r.turn);
              const share = Math.round((r.secs / all) * 100);
              const v = r.verdicts;
              const checked = v.supported + v.contradicted + v.misleading + v.context;
              return (
                <tr key={r.key}>
                  <th scope="row">
                    <button type="button" className="who-btn" data-seek={r.first} onClick={() => player.seekTo(r.first)}>
                      <Avatar p={p} size="sm" />
                      <span><b>{displayName(p, r.key)}</b><small>{p?.party || r.turn.party || ""}</small></span>
                    </button>
                  </th>
                  <td><div className="share" style={{ "--w": `${share}%` } as React.CSSProperties}><span>{mmss(r.secs)}</span><small>{share}%</small></div></td>
                  <td className="num">{r.speeches}</td>
                  <td>{r.claims ? <>
                    <Mini n={v.supported} cls="v-supported" label="true" />
                    <Mini n={v.contradicted} cls="v-contradicted" label="false" />
                    <Mini n={v.misleading} cls="v-misleading" label="misleading" />
                    <Mini n={v.context} cls="v-context" label="need context" />
                    <span className="of">{checked ? `${checked} of ${r.claims} checked` : `${r.claims}, none checked yet`}</span>
                  </> : "–"}</td>
                  <td><Qa o={r.gave} /></td>
                  <td><Qa o={r.asked} /></td>
                  <td className="num">{r.promises || "–"}</td>
                </tr>
              );
            })}
          </tbody>
        </table>
      )}
    </div>
    <p className="empty center" id="speakers-empty" hidden={rows.length > 0}>Who spoke, for how long, what they claimed and how it checked out, and whether they answered what they were asked.</p>
  </>;
}
