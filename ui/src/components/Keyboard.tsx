// Shortcuts: space plays or pauses, ← → skip 10 s, N jumps to the next speaker, 1–5 open the main
// views, / or ⌘K searches all sittings. The guided tours take the keyboard while they run (see `guide` in lib/ui).
import { useEffect } from "react";
import { config } from "../lib/format";
import { player } from "../lib/player";
import { guide, useUi, type ViewName } from "../lib/ui";
import { micNext, micToggle } from "./Mic";

const VIEW_KEYS: Record<string, ViewName> = { 1: "timeline", 2: "topics", 3: "checks", 4: "transcript", 5: "briefing" };

export default function Keyboard() {
  const { drawer, setDrawer, showView } = useUi();
  useEffect(() => {
    const onKey = (ev: KeyboardEvent) => {
      if (guide.active) return;
      const target = ev.target as HTMLElement;
      if (target.closest?.("input, textarea, select")) return;
      if (drawer) { if (ev.key === "Escape") setDrawer(false); return; }
      if (ev.key === " " && !target.closest("button, [role=slider]")) { ev.preventDefault(); if (config()?.mic) micToggle(); else player.togglePlay(); }
      if (target.closest("[role=slider], button")) return;
      if (ev.key === "ArrowLeft") { ev.preventDefault(); player.seekTo(player.time() - 10); }
      if (ev.key === "ArrowRight") { ev.preventDefault(); player.seekTo(player.time() + 10); }
      if (ev.key === "n" || ev.key === "N") { if (config()?.mic) micNext(); else player.nextSpeaker(); }
      if (VIEW_KEYS[ev.key]) showView(VIEW_KEYS[ev.key]);
      if (ev.key === "/" || ((ev.metaKey || ev.ctrlKey) && ev.key === "k")) { ev.preventDefault(); showView("memory"); }   // search all sittings
    };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [drawer, setDrawer, showView]);
  return null;
}
