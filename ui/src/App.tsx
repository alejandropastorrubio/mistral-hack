// Boot and page layout. Choosing another sitting reloads the page (?session=…), so a page shows one
// sitting from start to finish.
import { useEffect, useState } from "react";
import type { SessionConfig } from "./types";
import * as api from "./lib/api";
import { setConfig } from "./lib/format";
import { player, urlParams } from "./lib/player";
import { store } from "./lib/store";
import { UiProvider } from "./lib/ui";
import Header from "./components/Header";
import Chamber from "./components/Chamber";
import Main from "./components/Main";
import Toasts from "./components/Toasts";
import Keyboard from "./components/Keyboard";
import Drawer from "./components/Drawer";
import Tour from "./components/Tour";
import QuoteGuide from "./components/QuoteGuide";
import SharedBriefing from "./components/SharedBriefing";
import ProfilePage from "./components/Profile";

const DEFAULT_SESSION = "2026-11-18-pmqs";

interface Boot { sessions: SessionConfig[]; session: string; cfg: SessionConfig | null; ready: boolean; error?: string }

export default function App() {
  // ?brief=<session>: the shared briefing on its own page, without the live dashboard
  const brief = urlParams.get("brief");
  if (brief) return <SharedBriefing session={brief} version={urlParams.get("v") || undefined} print={urlParams.has("print")} />;
  // ?profile=<speaker key>: an MP's record across every sitting (G3)
  const profile = urlParams.get("profile");
  if (profile) return <ProfilePage speaker={profile} from={urlParams.get("from") || undefined} />;
  return <Dashboard />;
}

function Dashboard() {
  const [boot, setBoot] = useState<Boot>({ sessions: [], session: "", cfg: null, ready: false });

  useEffect(() => {
    let close: (() => void) | undefined;
    (async () => {
      const { sessions } = await api.getSessions();
      const session = urlParams.get("session") || DEFAULT_SESSION;
      const cfg = sessions.find((s) => s.id === session) || null;
      setConfig(cfg);
      if (!cfg) { setBoot({ sessions, session, cfg: null, ready: true }); return; }
      document.title = `Marx · ${cfg.title}`;
      if (urlParams.has("fresh")) {
        await api.reset(session);
        urlParams.delete("fresh");
        history.replaceState(null, "", `${location.pathname}?${urlParams}`);
      }
      store.hydrate(await api.getState(session));
      setBoot({ sessions, session, cfg, ready: true });
      close = api.listen(session, {
        event: (ev) => {
          store.apply(ev);
          if (ev.type === "status" && ev.listening && ev.source && ev.source !== "browser" && !player.capturing) player.watchServer();
        },
        open: () => player.updateMode(),
        error: () => player.streamLost(),
        poll: (st) => store.hydrate(st),       // A9: the stream is down, the dashboard keeps up by polling
      });
      if (!cfg.mic) api.getChapters(session).then((c) => { player.chapters = c; store.changed(); }).catch(() => {});
      api.prepare(session);
    })().catch((err) => setBoot((b) => ({ ...b, ready: true, error: String(err) })));
    return () => close?.();
  }, []);

  return (
    <UiProvider cfg={boot.cfg} sessions={boot.sessions} session={boot.session}>
      <Header ready={boot.ready} error={boot.error} />
      <div className="app">
        <Chamber ready={boot.ready} />
        <Main />
      </div>
      {boot.ready && boot.cfg && <Tour />}
      {boot.ready && boot.cfg && <QuoteGuide />}
      <Toasts />
      <Drawer ready={boot.ready} />
      <Keyboard />
    </UiProvider>
  );
}
