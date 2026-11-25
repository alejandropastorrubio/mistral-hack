// The left column: the recording (or our own debate's camera), the player and the rhythm strip, the live words, who is
// speaking and the scorecard (or, when the sitting debates a motion, where each speaker stands).
import { useEffect, useRef } from "react";
import * as api from "../lib/api";
import { config } from "../lib/format";
import { player, urlParams, usePlayer } from "../lib/player";
import { store, useLive } from "../lib/store";
import { useUi } from "../lib/ui";
import PlayerBar from "./PlayerBar";
import RhythmStrip from "./RhythmStrip";
import Holder from "./Holder";
import Question from "./Question";
import MicPanel from "./Mic";
import { QuoteExcerpt } from "./QuoteGuide";

function Screen({ ready }: { ready: boolean }) {
  const { cfg, session, toast, showView } = useUi();
  const pv = usePlayer();
  const video = useRef<HTMLVideoElement>(null);
  const followed = !!cfg && !cfg.video && !!cfg.parliamentlive_event;   // streamed by the server: just follow

  useEffect(() => {
    const v = video.current;
    if (!ready || !cfg || cfg.mic || !v) return;
    player.attach(v);
    if (followed) { player.observer = true; }
    else if (!cfg.available) player.note("This sitting's video is not downloaded yet. Choose another one from the sittings menu.");
    if (cfg.video) v.src = cfg.video;
    // ?t=end opens where the analysis stopped: pressing play carries on live from there
    const fromUrl = urlParams.get("t");
    const start = fromUrl === "end" || (!urlParams.has("session") && !urlParams.has("t"))
      ? Math.max(cfg.start_at, ...(store.coverage || []).map(([, b]) => b + 0.5))
      : fromUrl != null ? Number(fromUrl) : cfg.start_at;
    const seek = () => { if (v.readyState >= 1) { v.currentTime = start; player.updateMode(); } };
    v.addEventListener("loadedmetadata", seek, { once: true });
    if (player.observer) { v.muted = true; player.wantLive = true; }
    // the end of the recording: write the briefing for whoever was watching
    const ended = () => {
      if (player.observer) return;
      setTimeout(async () => {
        toast(<><b>Writing the end-of-sitting briefing</b><span>Open the Briefing tab in a few seconds.</span></>, "info");
        try {
          const b = await api.writeBriefing(session);
          toast(<><b>Briefing ready</b><span>{b.headline}</span></>, "info", () => showView("briefing"));
        } catch { /* the Briefing tab offers to try again */ }
      }, 6000);
    };
    v.addEventListener("ended", ended);
    player.updateMode();
    return () => v.removeEventListener("ended", ended);
  }, [ready, cfg, followed, session, toast, showView]);

  return (
    <div className="screen" hidden={!!cfg?.mic}>
      <video id="video" ref={video} playsInline preload="auto" onClick={() => player.togglePlay()} />
      <QuoteExcerpt />
      {pv.bigPlay && !followed && <button className="bigplay" id="bigplay" type="button" onClick={() => player.togglePlay()}>{pv.bigPlay}</button>}
      {followed ? (
        <p className="screen-note" id="screen-note">
          The server is following this sitting from parliamentlive.tv.{" "}
          <a href={`https://parliamentlive.tv/Event/Index/${cfg?.parliamentlive_event}`} target="_blank" rel="noopener">Watch it on parliamentlive.tv</a>.
        </p>
      ) : pv.note ? <p className="screen-note" id="screen-note">{pv.note}</p> : null}
    </div>
  );
}

function Strip() {
  const s = useLive();
  const { showView } = useUi();
  const words = s.caption.words.length ? s.caption.words.join(" ") : "Words appear here as they are spoken.";
  return (
    <button className="strip" id="strip" type="button" aria-controls="view-transcript" onClick={() => showView("transcript")}>
      <span className="strip-label">Transcript</span>
      <span className="strip-words" id="strip-words"><bdi>{words}</bdi></span>
      <span className="strip-open">Open</span>
    </button>
  );
}

export default function Chamber({ ready }: { ready: boolean }) {
  const cfg = config();
  return (
    <aside className="side" aria-label="The chamber">
      <Screen ready={ready} />
      {ready && cfg?.mic && <MicPanel />}
      {!cfg?.mic && <PlayerBar />}
      {!cfg?.mic && <RhythmStrip />}
      <Strip />
      <Holder />
      <Question />
    </aside>
  );
}
