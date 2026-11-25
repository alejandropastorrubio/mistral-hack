// F7: when the server writes the briefing by itself (the sitting ended), say so with a toast that
// opens the Briefing tab. The tab already shows store.briefing; briefings asked for by hand have
// their own toast (Chamber).
import { useEffect } from "react";
import type { Briefing } from "../types";
import { store } from "../lib/store";
import { useUi } from "../lib/ui";

export default function BriefingNotifier() {
  const { toast, showView } = useUi();
  useEffect(() => store.onEvent((ev) => {
    if (ev.type !== "briefing" || !(ev as Briefing).auto) return;
    toast(<><b>The sitting has ended: briefing ready</b><span>{(ev as Briefing).headline}</span></>, "info", () => showView("briefing"));
  }), [toast, showView]);
  return null;
}
