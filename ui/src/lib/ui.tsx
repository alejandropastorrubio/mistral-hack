// Page-wide UI state that is not about the sitting itself: which tab is open, the topic filter, what is
// expanded on the timeline, toasts, and the drawer. Guided tours drive the page through the same calls.
import { createContext, useCallback, useContext, useMemo, useRef, useState, type ReactNode } from "react";
import type { SessionConfig } from "../types";

export const VIEWS = ["timeline", "topics", "checks", "answers", "speakers", "promises", "alerts", "transcript", "briefing", "memory"] as const;
export type ViewName = (typeof VIEWS)[number];

export interface Toast { id: number; kind: "info" | "alert" | string; content: ReactNode; onClick?: () => void; out?: boolean }

export interface Ui {
  cfg: SessionConfig | null;
  sessions: SessionConfig[];
  session: string;
  view: ViewName;
  showView: (v: ViewName) => void;
  /** called before the view changes (the guided tours close themselves when the user leaves their step) */
  onViewChange: React.MutableRefObject<((v: ViewName) => void) | null>;
  topic: string | null;
  setTopic: (id: string | null) => void;
  /** points opened on the timeline, cards showing every point, cards showing the full speech */
  open: Set<string>;
  more: Set<string>;
  speech: Set<string>;
  toggle: (which: "open" | "more" | "speech", id: string) => void;
  /** open a point on the timeline and scroll its card into view */
  revealClaim: (claimId: string, turnId: string) => void;
  toast: (content: ReactNode, kind?: Toast["kind"], onClick?: () => void) => void;
  dismiss: (id: number) => void;
  toasts: Toast[];
  drawer: boolean;
  setDrawer: (open: boolean) => void;
  /** words to highlight in the transcript (a guided tour's quote) */
  highlight: { turnId?: string; words: string } | null;
  setHighlight: (h: { turnId?: string; words: string } | null) => void;
}

const Ctx = createContext<Ui | null>(null);

/** Set by the guided tours while they run: they take the keyboard (arrows, Escape) for themselves. */
export const guide: { active: null | "tour" | "quote" } = { active: null };

export function useUi(): Ui {
  const ui = useContext(Ctx);
  if (!ui) throw new Error("useUi outside <UiProvider>");
  return ui;
}

export function UiProvider({ cfg, sessions, session, children }: { cfg: SessionConfig | null; sessions: SessionConfig[]; session: string; children: ReactNode }) {
  const [view, setView] = useState<ViewName>("timeline");
  const [topic, setTopic] = useState<string | null>(null);
  const [sets, setSets] = useState({ open: new Set<string>(), more: new Set<string>(), speech: new Set<string>() });
  const [toasts, setToasts] = useState<Toast[]>([]);
  const [drawer, setDrawer] = useState(false);
  const [highlight, setHighlight] = useState<Ui["highlight"]>(null);
  const onViewChange = useRef<((v: ViewName) => void) | null>(null);
  const nextToast = useRef(1);

  const showView = useCallback((v: ViewName) => { onViewChange.current?.(v); setView(v); }, []);
  const toggle = useCallback((which: "open" | "more" | "speech", id: string) => {
    setSets((s) => {
      const next = new Set(s[which]);
      if (next.has(id)) next.delete(id); else next.add(id);
      return { ...s, [which]: next };
    });
  }, []);
  const revealClaim = useCallback((claimId: string, turnId: string) => {
    setSets((s) => ({ ...s, open: new Set(s.open).add(claimId) }));
    setTopic(null);
    showView("timeline");
    requestAnimationFrame(() => requestAnimationFrame(() => {
      document.querySelector(`.card[data-turn="${CSS.escape(turnId)}"]`)?.scrollIntoView({ block: "center", behavior: "smooth" });
    }));
  }, [showView]);
  const toast = useCallback((content: ReactNode, kind: Toast["kind"] = "info", onClick?: () => void) => {
    const id = nextToast.current++;
    const life = kind === "info" ? 6000 : 9000;
    setToasts((t) => [{ id, kind, content, onClick }, ...t].slice(0, 3));
    setTimeout(() => setToasts((t) => t.map((x) => (x.id === id ? { ...x, out: true } : x))), life);
    setTimeout(() => setToasts((t) => t.filter((x) => x.id !== id)), life + 600);
  }, []);

  const dismiss = useCallback((id: number) => setToasts((t) => t.filter((x) => x.id !== id)), []);

  const value = useMemo<Ui>(() => ({
    cfg, sessions, session, view, showView, onViewChange, topic, setTopic, ...sets, toggle, revealClaim,
    toast, dismiss, toasts, drawer, setDrawer, highlight, setHighlight,
  }), [cfg, sessions, session, view, showView, topic, sets, toggle, revealClaim, toast, dismiss, toasts, drawer, highlight]);
  return <Ctx.Provider value={value}>{children}</Ctx.Provider>;
}
