// Shapes of what the live server sends: /live/sessions, /live/state and the /live/stream events.
// Kept loose where the server is (optional fields), strict where the UI depends on a field.

export type Side = "government" | "opposition" | "chair" | "unknown" | (string & {});
export type Verdict = "supported" | "contradicted" | "misleading" | "context" | "unverified";
export type VerdictShown = Verdict | "checking";

export interface Participant { name: string; side: "for" | "against" | "neutral" | string }

export interface SessionConfig {
  id: string;
  title: string;
  house: string;
  date: string;
  clip_start_utc: string;
  video: string | null;
  chair?: string;
  government_parties: string[];
  question: string | null;
  stance_labels: [string, string] | string[];
  uk_commons: boolean;
  start_at: number;
  imported: boolean;
  available: boolean;
  live: boolean;
  parliamentlive_event: string | null;
  mic: boolean;
  participants: Participant[];
  script: string[];
  feed?: string;
}

export interface Candidate { name: string; p?: number }

export interface Turn {
  type: "turn";
  id: string;
  session?: string;
  speaker: string;
  speaker_key: string;
  party?: string | null;
  member_id?: number | null;
  role?: string | null;
  constituency?: string | null;
  side: Side;
  t_start: number;
  t_end: number;
  text: string;
  continues?: boolean;
  closed_by?: string;
  speaker_status?: "confirmed" | "probable" | "unconfirmed" | string;
  speaker_confidence?: number;
  speaker_reason?: string;
  speaker_candidates?: Candidate[];
  // B4/C1: set by the Hansard correction pass once the official record is out
  record?: "official" | string;
  official_text?: string;
  official_url?: string;
  /** word-level edits between our text and Hansard's */
  differences?: number;
  speaker_source?: "hansard" | string;
  previous_speaker?: string | null;
  official_speakers?: { name: string; share: number }[];
}

/** The sitting's transcript after the Hansard pass: "Official Hansard text · N differences". */
export interface HansardRecord {
  type?: "hansard";
  record: "official" | string;
  differences: number;
  turns_aligned: number;
  turns: number;
  speakers_changed: number;
  speakers_confirmed?: number;
  words_reattributed?: number;
  url?: string | null;
  applied_at?: string;
}

export interface ContextNote { term: string; explanation: string }

export interface Claim {
  type: "claim";
  id: string;
  turn_id: string;
  speaker: string;
  speaker_key: string;
  party?: string;
  side?: Side;
  topic: string;
  topic_id: string;
  argument: string;
  quote?: string;
  stance?: string;
  checkable?: boolean;
  prechecked?: boolean;
  t_audio: number;
  context?: ContextNote[];
  claim_type?: string;
  priority?: number;
}

export interface Source { url: string; label?: string; publisher?: string; date?: string; quote?: string }

export interface Check {
  type: "check";
  claim_id: string;
  status: Verdict | string;
  final?: boolean;
  summary?: string;
  conclusion?: string;
  sources?: Source[];
  /** 0..1: how far to trust the verdict (two checkers agreeing, quotes found in the sources). */
  confidence?: number;
  /** Set when the two independent checkers disagreed and a judge decided. */
  disagreement?: { a: Verdict | string; b: Verdict | string; judge_reason?: string } | null;
  /** E3: earlier fact-checks of the same claim (ClaimReview, Full Fact). */
  already_checked?: PriorCheck[];
  /** E8: a person confirmed or overrode the verdict. */
  review?: Review | null;
  /** D8: how check-worthy the claim is (0..1) and why; under load the highest is checked first. */
  priority?: number;
  priority_reasons?: string[];
  /** Earlier final verdicts this one replaced, oldest first. `at` is an ISO time. */
  history?: { status: Verdict | string; conclusion?: string; at: string; reason?: string }[];
}

export interface PriorCheck { source?: string; publisher: string; url: string; date?: string | null; rating?: string; claim?: string; similarity?: number; corrected?: boolean }

export interface Review { claim_id?: string; current?: boolean; decision: "confirm" | "override" | string; status?: Verdict | string; note?: string; reviewer?: string; at?: string; original_status?: string }

export interface Point { point: string; kind?: string }

export interface Insight {
  type?: "insight";
  turn_id: string;
  speaker_key?: string;
  headline?: string;
  kind?: string;
  responds_to?: string | null;
  answer?: "direct" | "partial" | "not_addressed" | "not_applicable" | string;
  answer_note?: string;
  position?: string;
  position_reason?: string;
  position_quote?: string;
  now?: string;
  analysis?: "done" | "failed" | string;
  claims?: number;
}

export interface Election { title?: string; result?: string; majority?: number; majority_pct?: number }
export interface Vote { date: string; title: string; vote: "Aye" | "No" | string }

export interface Speaker {
  type?: "speaker";
  id: string;
  name: string;
  kind?: "member" | "chair" | string;
  role?: string | null;
  constituency?: string | null;
  party?: string | null;
  party_abbr?: string;
  party_colour?: string;
  member_id?: number;
  mp_since?: string;
  committees?: string[];
  photo?: string;
  photo_source?: string;
  election?: Election;
  recent_votes?: Vote[];
  posts?: { name: string }[];
  holder?: string;
}

export interface TopicSide { speaker: string; stance: string; says: string }
export interface Topic {
  type?: "topic";
  id: string;
  label?: string;
  title?: string;
  what_it_is?: string;
  the_argument?: string;
  sides?: TopicSide[];
  where_it_stands?: string;
}

export interface FloorEntry {
  type: "floor";
  t: number;
  kind: "item" | "business" | "member" | "chair" | "procedure" | string;
  label?: string;
  name?: string | null;
  role?: string | null;
  constituency?: string | null;
  party?: string | null;
}

export interface Division {
  type: "division";
  id: string;
  status: "voting" | "result";
  t: number;
  title?: string;
  ayes?: number;
  noes?: number;
  number?: number;
  votes?: Record<string, string>;
  source?: string;
}

export interface Qa {
  type: "qa";
  id: string;
  question_turn_id: string;
  answer_turn_id: string;
  asker?: string;
  answerer?: string;
  question_quote?: string;
  answer_quote?: string;
  answer_quality: "clear_reply" | "ambivalent" | "clear_non_reply" | string;
  evasion_type?: string | null;
  evasion_explanation?: string;
  t?: number;
}

export interface Commitment {
  type: "commitment";
  id: string;
  turn_id: string;
  speaker?: string;
  quote?: string;
  summary?: string;
  kind?: string;
  due?: string | null;
  firmness?: "firm" | "soft" | string;
  t?: number;
}

export interface LiveChapter {
  type: "chapter";
  id: string;
  title: string;
  t_start: number;
  t_end?: number | null;
  summary?: string;
  lead_speakers?: string[];
}

export interface Interjection { type: "interjection"; id: string; by?: string; target?: string; kind?: string; t?: number }

export interface Caption { type: "caption"; t: number; text: string; speaker: string; speaker_key: string; side: Side; turn_id: string | null }

export interface Status {
  type?: "status";
  listening?: boolean;
  source?: string;
  coverage?: [number, number][];
  asr_lag?: number | null;
  analysis_s?: number | null;
}

export interface Briefing {
  type?: "briefing";
  headline: string;
  summary: string;
  until: number;
  seconds: number;
  turns: number;
  key_moments: { time: string; speaker: string; what: string }[];
  sides: { side: string; case: string; strongest: string; weakest: string }[];
  unanswered: { asked_by: string; asked_to: string; question: string }[];
  flagged: { speaker: string; verdict: string; claim: string; why: string }[];
  commitments: { speaker: string; commitment: string }[];
  quotes: { speaker: string; quote: string }[];
  watch_next: string[];
  // H1 fields: briefings written before them do not have them
  what_it_means?: string;
  do_first?: string[];
  clips?: BriefingClip[];
  /** stored copy (GET /live/briefing/<session>): its version, when and how it was written */
  version?: string;
  versions?: string[];
  written_at?: string;
  auto?: boolean;
  /** the sitting, so a shared briefing reads on its own */
  session?: string;
  title?: string;
  house?: string;
  date?: string;
  event?: string | null;
  clip_start_utc?: string;
  from?: number;
  from_hhmm?: string;
  until_hhmm?: string;
}

/** A speech picked for sharing: its official parliamentlive.tv clip. */
export interface BriefingClip { turn_id: string; speaker: string; why: string; time?: string; t_start?: number; t_end?: number; url?: string | null }

/** A chapter of the official log (/live/chapters): who held the floor from `t`. */
export interface LogChapter { t: number; kind: string; name: string; party?: string; role?: string }

export interface LiveState {
  turns: Turn[];
  claims: Claim[];
  checks: Check[];
  speakers: Speaker[];
  insights: Insight[];
  points?: Record<string, Record<string, Point>>;
  topics?: Topic[];
  floor: FloorEntry[];
  divisions: Division[];
  briefing?: Briefing | null;
  hansard?: HansardRecord | null;
  qas?: Qa[];
  commitments?: Commitment[];
  chapters_live?: LiveChapter[];
  interjections?: Interjection[];
  coverage?: [number, number][];
  status?: Status | null;
}

export type LiveEvent =
  | ({ type: "session.reset" })
  | Caption
  | (Status & { type: "status" })
  | FloorEntry
  | (Speaker & { type: "speaker" })
  | Turn
  | (Omit<Partial<Turn>, "type"> & { type: "turn.update"; id: string })
  | (HansardRecord & { type: "hansard" })
  | Claim
  | { type: "claim.retract"; id: string }
  | Check
  | (Briefing & { type: "briefing" })
  | ({ type: "check.review" } & Review & { claim_id: string })
  | { type: "points"; turn_id: string; points: Record<string, Point> }
  | (Topic & { type: "topic" })
  | (Insight & { type: "insight" })
  | Division
  | Qa
  | Commitment
  | LiveChapter
  | Interjection
  | { type: "qa.retract" | "commitment.retract" | "chapter.retract" | "interjection.retract"; id: string };
