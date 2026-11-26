// Small pieces used across views: the speaker's photo ring, the verdict badge, "who said it".
import type { Speaker, Turn, VerdictShown } from "../types";
import { displayName, hhmm, initials, LABEL, partyColour, roleLine, type Profile } from "../lib/format";
import { player } from "../lib/player";
import { profileHref } from "../lib/memory";

export function Avatar({ p, size = "" }: { p: Partial<Speaker> | Profile | null | undefined; size?: "" | "sm" | "lg" }) {
  return (
    <span className={`ava ${size}`} style={{ "--ring": partyColour(p) } as React.CSSProperties}>
      {p?.photo ? <img src={p.photo} alt="" loading="lazy" /> : <span className="ini">{initials(p?.name)}</span>}
    </span>
  );
}

const ICON: Record<VerdictShown, string> = {
  supported: "M2.5 6.5l2.3 2.3L9.5 3.8",
  contradicted: "M3 3l6 6M9 3l-6 6",
  misleading: "M6 2.2v4.6M6 9.2v.4",
  context: "M6 5.4v4M6 2.6v.4",
  unverified: "M4.3 4.3a1.8 1.8 0 113 1.4c-.8.5-1.3.9-1.3 1.8M6 9.4v.3",
  checking: "M6 1.5a4.5 4.5 0 104.5 4.5",
};

export function Verdict({ status, label }: { status: VerdictShown | null | undefined; label?: string }) {
  if (!status) return null;
  return (
    <span className={`verdict ${status === "checking" ? "checking" : `v-${status}`}`}>
      <svg viewBox="0 0 12 12" fill="none" stroke="currentColor" strokeWidth="1.9" strokeLinecap="round" strokeLinejoin="round">
        <path d={ICON[status]} />
      </svg>
      {label ?? LABEL[status]}
    </span>
  );
}

/** How sure we are of the name: shown only when it is not confirmed, so the norm stays quiet. */
export function IdBadge({ turn }: { turn?: Turn }) {
  const st = turn?.speaker_status;
  if (!turn || !st || st === "confirmed") return null;
  const pct = turn.speaker_confidence != null ? ` ${Math.round(turn.speaker_confidence * 100)}%` : "";
  const why = turn.speaker_reason ? `: ${turn.speaker_reason}` : "";
  const alt = (turn.speaker_candidates || []).slice(0, 3).map((c) => `${c.name} ${Math.round((c.p || 0) * 100)}%`).join(", ");
  const label = st === "probable" ? `Probably${pct}` : "Name not confirmed";
  const tip = `${label}${why}${alt ? `. Candidates: ${alt}` : ""}`;
  return <> <span className={`id-badge id-${st}`} title={tip} aria-label={tip}>{label}</span></>;
}

export function Who({ p, speakerKey, turn, sub, size = "" }: { p: Profile | null; speakerKey: string | null; turn?: Partial<Turn>; sub?: string; size?: "" | "sm" }) {
  return (
    <div className="who">
      <Avatar p={p} size={size} />
      <div className="who-text">
        <span className="who-name">
          {speakerKey && speakerKey !== "unknown" && turn?.side !== "chair"
            ? <a className="who-link" href={profileHref(speakerKey, new URLSearchParams(location.search).get("session") || undefined)} target="_blank" rel="noopener"
                title="Their profile across every sitting">{displayName(p, speakerKey)}</a>
            : displayName(p, speakerKey)}
          {turn && <IdBadge turn={turn as Turn} />}
        </span>
        <span className="who-role">{sub ?? roleLine(p, turn)}</span>
      </div>
    </div>
  );
}

/** A time that plays the recording from there. */
export function When({ t, as = "button" }: { t: number; as?: "button" | "span" }) {
  if (as === "span") return <span className="when">{hhmm(t)}</span>;
  return <button className="when" type="button" title="Play from here" onClick={() => player.seekTo(t)}>{hhmm(t)}</button>;
}

/** "Go to the moment · 12:04" */
export function GoTo({ t, label = "Go to the moment" }: { t: number | null | undefined; label?: string }) {
  if (t == null) return null;
  return <button type="button" className="link-btn" onClick={() => player.seekTo(t)}>{label} · {hhmm(t)}</button>;
}

/** Small coloured counts: verdicts on claims, or answered / partly / not answered. */
export function Mini({ n, cls, label }: { n: number; cls: string; label: string }) {
  if (!n) return null;
  return <span className={`mini ${cls}`} title={`${n} ${label}`}>{n}</span>;
}
