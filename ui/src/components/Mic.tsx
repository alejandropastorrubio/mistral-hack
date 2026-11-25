// Our own debate, live from the microphone: the camera that zooms on whoever is speaking, the
// participants, and the controls. The audio goes to /live/audio as 16 kHz PCM from the /mic-pcm.js
// AudioWorklet; Voxtral says who is speaking and the camera follows.
//
// The panel's imperative state (the microphone graph, the socket, the camera's shots) lives in module
// scope so the keyboard shortcuts (micToggle on space, micNext on N) can act on the mounted panel.
import { useEffect, useRef, useSyncExternalStore, type CSSProperties } from "react";
import * as api from "../lib/api";
import { config, keyOf } from "../lib/format";
import { player } from "../lib/player";
import { store } from "../lib/store";
import { useUi } from "../lib/ui";
import type { Caption } from "../types";

// -- the microphone ------------------------------------------------------------------------------
export interface MicGraph { stream: MediaStream; ac: AudioContext; node: AudioWorkletNode; analyser: AnalyserNode }

export async function micGraph(): Promise<MicGraph> {
  const stream = await navigator.mediaDevices.getUserMedia({ audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true, autoGainControl: true } });
  const ac = new AudioContext();                      // the device's own rate; the worklet makes it 16 kHz
  await ac.audioWorklet.addModule("/mic-pcm.js");
  const src = ac.createMediaStreamSource(stream);
  const node = new AudioWorkletNode(ac, "mic-pcm", { channelCount: 1, channelCountMode: "explicit" });
  const mute = ac.createGain(); mute.gain.value = 0;
  const analyser = ac.createAnalyser(); analyser.fftSize = 1024;
  src.connect(node); src.connect(analyser); node.connect(mute); mute.connect(ac.destination);
  return { stream, ac, node, analyser };
}

const sideColour = (side?: string) => (side === "for" ? "#2160a8" : side === "against" ? "#c0531c" : "#646d76");
const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms));

// -- what React shows, kept in module scope -------------------------------------------------------
interface PanelView {
  on: boolean; state: string; btn: string; btnDisabled: boolean; brief: boolean; note: string;
  talking: string | null; camLive: boolean; camOn: string;
}
const INITIAL: PanelView = {
  on: false, state: "Microphone off", btn: "Start the debate", btnDisabled: false, brief: false, note: "",
  talking: null, camLive: false, camOn: "Turn on the camera",
};
let view: PanelView = INITIAL;
const subs = new Set<() => void>();
function patch(p: Partial<PanelView>) { view = { ...view, ...p }; subs.forEach((fn) => fn()); }
const subscribe = (fn: () => void) => { subs.add(fn); return () => { subs.delete(fn); }; };
const getView = () => view;

// -- the panel's imperative state --------------------------------------------------------------------
interface Els {
  cam: HTMLDivElement | null; video: HTMLVideoElement | null; label: HTMLSpanElement | null; wave: HTMLCanvasElement | null;
  time: HTMLTimeElement | null; lt: HTMLDivElement | null; ltName: HTMLElement | null; ltSide: HTMLSpanElement | null;
}
interface Seat { x: number; y: number; h: number; name: string; at: number }
interface Cam {
  on: boolean; starting: boolean; stream: MediaStream | null; shot: number; seats: Map<string, Seat>; busy: Set<string>;
  photos: Set<string>; tries: Map<string, number>; current: string | null; idle: ReturnType<typeof setTimeout> | null;
}
const newCam = (): Cam => ({ on: false, starting: false, stream: null, shot: 0, seats: new Map(), busy: new Set(), photos: new Set(), tries: new Map(), current: null, idle: null });

const M = {
  mounted: false,
  gen: 0,                       // goes up on unmount, so late async work knows it is stale
  session: "",
  mic: null as MicGraph | null,
  base: 0,
  since: 0,
  scriptPos: -1,
  lowerKey: "",
  els: { cam: null, video: null, label: null, wave: null, time: null, lt: null, ltName: null, ltSide: null } as Els,
  cam: newCam(),
};

const micElapsed = () => M.base + (player.capturing && M.since ? (performance.now() - M.since) / 1000 : 0);

function lowerThird(key: string) {
  const cfg = config();
  const p = (cfg?.participants || []).find((x) => keyOf(x.name) === key);
  const { lt, ltName, ltSide } = M.els;
  if (!p || !cfg || !lt) return;
  const side = p.side === "for" ? cfg.stance_labels[0] : p.side === "against" ? cfg.stance_labels[1] : "Moderator";
  if (M.lowerKey === key) return;
  M.lowerKey = key; lt.dataset.key = key; lt.hidden = false; lt.style.setProperty("--c", sideColour(p.side));
  trackScript(key);
  if (ltName) ltName.textContent = p.name;
  if (ltSide) ltSide.textContent = side;
  lt.style.animation = "none"; void lt.offsetWidth; lt.style.animation = "";
}

function forceSpeaker(name: string) {
  const ws = player.ws;
  if (ws?.readyState === 1 && player.capturing) ws.send(JSON.stringify({ speaker: name }));
  lowerThird(keyOf(name));
  patch({ talking: keyOf(name) });
}

function trackScript(key: string) {
  const script = config()?.script || [];
  const i = script.findIndex((n, j) => j >= Math.max(0, M.scriptPos) && keyOf(n) === key);
  if (i >= 0) M.scriptPos = i;
}
function nextInScript() {
  const script = config()?.script || [];
  if (!script.length) return;
  forceSpeaker(script[Math.min(script.length - 1, M.scriptPos + 1)]);
}

async function micStart() {
  patch({ btnDisabled: true, note: "" });
  camStart();
  const gen = M.gen;
  let g: MicGraph;
  try { g = await micGraph(); } catch { patch({ note: "The browser did not allow the microphone. Allow it and try again.", btnDisabled: false }); return; }
  if (gen !== M.gen) { g.stream.getTracks().forEach((t) => t.stop()); g.ac.close(); return; }   // unmounted meanwhile
  M.mic = g;
  player.connecting = true; player.updateMode();
  const sock = new WebSocket(`${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/live/audio`);
  player.ws = sock; sock.binaryType = "arraybuffer";
  sock.onopen = () => sock.send(JSON.stringify({ session: M.session, offset: M.base }));
  sock.onmessage = (m) => {
    const msg = JSON.parse(m.data);
    if (msg.type === "ready" && player.ws === sock) {
      player.connecting = false; player.capturing = true; M.since = performance.now();
      if (M.mic) M.mic.node.port.onmessage = (e) => { if (player.capturing && sock.readyState === 1) sock.send(e.data); };
      patch({ on: true, state: "Live", btn: "Pause", btnDisabled: false, brief: true });
      player.updateMode();
    } else if (msg.type === "error") patch({ note: msg.message });
  };
  sock.onclose = () => {
    if (player.ws === sock) { player.ws = null; if (player.capturing) micStop(); player.connecting = false; player.updateMode(); }
  };
}

function micStop(final = false) {
  M.base = micElapsed(); player.capturing = false; M.since = 0;
  const ws = player.ws;
  if (ws?.readyState === 1) ws.send(final ? "ended" : "finish");   // "ended" closes the last speech now
  player.ws = null;
  if (M.mic) { M.mic.stream.getTracks().forEach((t) => t.stop()); M.mic.ac.close(); M.mic = null; }
  patch({ on: false, state: "Paused", btn: "Resume", btnDisabled: false });
  store.handOff();
  store.changed();
  player.updateMode();
}

/** Space: start or pause the debate, as the button would. */
export function micToggle() {
  if (!M.mounted || view.btnDisabled) return;
  if (player.capturing) micStop(); else micStart();
}
/** N: the next speaker in the rehearsed order. */
export function micNext() {
  if (M.mounted) nextInScript();
}

function drawWave() {
  const cv = M.els.wave, g = cv?.getContext("2d");
  if (cv && g) {
    const w = cv.width, h = cv.height;
    g.clearRect(0, 0, w, h);
    if (M.mic && player.capturing) {
      const data = new Uint8Array(M.mic.analyser.fftSize);
      M.mic.analyser.getByteTimeDomainData(data);
      g.strokeStyle = "#ff6b5e"; g.lineWidth = 3; g.beginPath();
      data.forEach((v2, i) => { const x = (i / data.length) * w, y = (v2 / 255) * h; if (i) g.lineTo(x, y); else g.moveTo(x, y); });
      g.stroke();
    } else {
      g.strokeStyle = "#3a434a"; g.lineWidth = 2; g.beginPath(); g.moveTo(0, h / 2); g.lineTo(w, h / 2); g.stroke();
    }
  }
  const t = micElapsed();
  if (M.els.time) M.els.time.textContent = `${Math.floor(t / 60)}:${String(Math.floor(t % 60)).padStart(2, "0")}`;
  player.setTime(Math.floor(t));        // the header clock shows whole seconds
}

// -- camera: zoom on whoever is speaking -------------------------------------------------------------
// Voxtral says who is speaking (caption.speaker_key). The first time someone speaks, three frames go to
// /live/camera/locate, where a Mistral vision model finds the centre of their face: that is their seat.
// From then on the zoom is instant (a CSS transform); seats are looked up again after a while, and the
// crop of the face becomes their photo.
const SEAT_TTL = 60000, FACES_IN_SHOT = 2.6, MAX_ZOOM = 4.5, PUSH_IN = 1.08;   // shot height in faces; slow push-in

async function camStart() {
  const CAM = M.cam, v = M.els.video;
  if (CAM.on || CAM.starting || !v) return;
  CAM.starting = true;
  const gen = M.gen;
  try {
    const stream = await navigator.mediaDevices.getUserMedia({ video: { width: { ideal: 1920 }, height: { ideal: 1080 } }, audio: false });
    if (gen !== M.gen) { stream.getTracks().forEach((t) => t.stop()); return; }   // unmounted meanwhile
    CAM.stream = stream;
    v.srcObject = stream;
    await v.play();
    if (v.videoWidth && M.els.cam) M.els.cam.style.aspectRatio = `${v.videoWidth} / ${v.videoHeight}`;
    CAM.on = true; patch({ camLive: true });
    const c = store.caption;
    if (c.key && Date.now() - c.at < 4000) camSpeaking(c.key, c.name);
  } catch { if (gen === M.gen) patch({ camOn: "Camera blocked: allow it and click again" }); }
  finally { CAM.starting = false; }
}

function grab(width = 1024) {
  const v = M.els.video as HTMLVideoElement;
  const c = document.createElement("canvas");
  c.width = width; c.height = Math.round(width * v.videoHeight / v.videoWidth);
  c.getContext("2d")?.drawImage(v, 0, 0, c.width, c.height);
  return c;
}

function camLabel(name: string | null, k?: string, finding = false) {
  const el = M.els.label;
  if (!el) return;
  if (!name) { el.hidden = true; return; }
  const side = (config()?.participants || []).find((p) => keyOf(p.name) === k)?.side;
  el.style.setProperty("--c", sideColour(side));
  el.textContent = finding ? `Finding ${name}…` : name;
  el.classList.toggle("finding", finding); el.hidden = false;
}

function frame(seat: { x: number; y: number }, s: number) {
  const clamp = (v: number) => Math.min(0, Math.max(1 - s, v));
  const a = clamp(0.5 - s * seat.x), b = clamp(0.4 - s * seat.y);       // face a bit above the centre
  return `translate(${a * 100}%, ${b * 100}%) scale(${s})`;
}

function camWide() {
  const v = M.els.video;
  M.cam.shot++;
  if (!v) return;
  v.style.transition = "transform 1.1s cubic-bezier(.3, .7, .2, 1)";
  v.style.transform = "";
}

function camZoom(seat: Seat) {
  const v = M.els.video;
  if (!v) return;
  // a close-up like a camera operator would frame it: head and shoulders, then a slow push-in on the face
  const s = Math.min(MAX_ZOOM, Math.max(1.6, 1 / (FACES_IN_SHOT * seat.h)));
  const shot = ++M.cam.shot;
  v.style.transition = "transform .9s cubic-bezier(.3, .7, .2, 1)";
  v.style.transform = frame(seat, s);
  v.addEventListener("transitionend", () => {
    if (shot !== M.cam.shot) return;               // another shot started meanwhile
    v.style.transition = "transform 12s linear";
    v.style.transform = frame(seat, Math.min(MAX_ZOOM * PUSH_IN, s * PUSH_IN));
  }, { once: true });
}

function camSpeaking(k: string | null, name: string) {
  const CAM = M.cam;
  if (!CAM.on || !k || k === "unknown") return;
  if (CAM.idle) clearTimeout(CAM.idle);
  CAM.idle = setTimeout(() => { CAM.current = null; camWide(); camLabel(null); }, 6000);   // silence: wide shot
  if (CAM.current === k) return;
  CAM.current = k;
  const seat = CAM.seats.get(k);
  if (seat) { camZoom(seat); camLabel(name, k); }
  else { camWide(); camLabel(name, k, true); }
  if (!seat || Date.now() - seat.at > SEAT_TTL) camLocate(k, name);
}

async function camLocate(k: string, name: string) {
  const CAM = M.cam;
  if (CAM.busy.has(k)) return;
  CAM.busy.add(k);
  try {
    const frames: string[] = [];
    let last: HTMLCanvasElement | null = null;
    for (let i = 0; i < 3; i++) {
      if (i) await sleep(400);
      if (CAM.current !== k || CAM !== M.cam) return;   // they stopped talking: these frames would mislead
      last = grab(); frames.push(last.toDataURL("image/jpeg", 0.8));
    }
    const others: Record<string, [number, number]> = {};
    for (const [ok, s] of CAM.seats) if (ok !== k) others[s.name] = [s.x, s.y];
    let r: Awaited<ReturnType<typeof api.locateFace>>;
    try { r = await api.locateFace({ session: M.session, speaker: k, name, frames, others }); } catch { r = {}; }
    if (!r.seat) { if (CAM.current === k) camLabel(name, k); return; }
    const seat: Seat = { ...r.seat, name, at: Date.now() };
    CAM.seats.set(k, seat);
    if (CAM.current === k) { camZoom(seat); camLabel(name, k); }
    const hasPhoto = CAM.photos.has(k) || store.speakers.get(k)?.photo_source === "camera";
    const tries = (CAM.tries.get(k) || 0) + 1; CAM.tries.set(k, tries);
    if (!hasPhoto && last && ((r.photo_quality ?? 0) >= 0.4 || tries >= 3)) camPhoto(k, last, seat);
    else if (!hasPhoto) seat.at = 0;               // poor photo: look again next time they speak
  } catch { /* the zoom is a nicety: never break the debate */ }
  finally { CAM.busy.delete(k); }
}

async function camPhoto(k: string, shot: HTMLCanvasElement, seat: Seat) {
  const CAM = M.cam;
  const side = Math.min(shot.width, shot.height, seat.h * shot.height * 2.1);
  const sx = Math.min(shot.width - side, Math.max(0, seat.x * shot.width - side / 2));
  const sy = Math.min(shot.height - side, Math.max(0, seat.y * shot.height - side * 0.55));
  const c = document.createElement("canvas"); c.width = c.height = 320;
  c.getContext("2d")?.drawImage(shot, sx, sy, side, side, 0, 0, 320, 320);
  try { if (await api.savePhoto({ session: M.session, speaker: k, jpeg: c.toDataURL("image/jpeg", 0.85) })) CAM.photos.add(k); }
  catch { /* try again next time */ }
}

// In mic mode the speaker comes from the voice: what the old onCaption did for a caption.
function onCaption(ev: Caption) {
  if (ev.speaker_key !== "unknown" && store.holder?.key !== ev.speaker_key) {
    store.setHolder({ key: ev.speaker_key, name: ev.speaker, kind: "member", t: ev.t });
  }
  patch({ talking: ev.speaker_key });
  camSpeaking(ev.speaker_key, ev.speaker);
  lowerThird(ev.speaker_key);
}

// -- the panel -----------------------------------------------------------------------------------
export default function MicPanel() {
  const { cfg, session, showView } = useUi();
  const v = useSyncExternalStore(subscribe, getView);
  const els = useRef(M.els);
  const briefTimer = useRef<ReturnType<typeof setTimeout> | null>(null);

  // setupMic
  useEffect(() => {
    M.mounted = true;
    M.session = session;
    M.cam = newCam();
    M.scriptPos = -1;
    M.lowerKey = "";
    M.since = 0;
    M.base = Math.max(0, ...(store.coverage || []).map(([, b]) => b - 2));
    view = { ...INITIAL };
    if (config()?.script?.length) view.note = "Speakers follow the rehearsed order. If one is missed, press N or click a name.";
    if (M.base > 0) { view.btn = "Resume the debate"; view.brief = true; }
    subs.forEach((fn) => fn());
    camStart();
    let raf = 0;
    const loop = () => { drawWave(); raf = requestAnimationFrame(loop); };
    raf = requestAnimationFrame(loop);
    const off = store.onEvent((ev) => { if (ev.type === "caption") onCaption(ev as Caption); });
    return () => {
      M.mounted = false;
      M.gen++;
      cancelAnimationFrame(raf);
      off();
      if (player.capturing || M.mic) micStop();
      else if (player.ws) { const s = player.ws; player.ws = null; player.connecting = false; try { s.close(); } catch { /* closed */ } player.updateMode(); }
      const CAM = M.cam;
      if (CAM.idle) clearTimeout(CAM.idle);
      CAM.stream?.getTracks().forEach((t) => t.stop());
      if (M.els.video) M.els.video.srcObject = null;
      M.cam = newCam();
      if (briefTimer.current) clearTimeout(briefTimer.current);
    };
  }, [session]);

  const restart = async () => {
    if (!confirm("Restart the debate? Everything analysed so far is cleared. Your recorded voices are kept.")) return;
    if (player.capturing) micStop();
    await api.reset(session);
    api.goToSession(session);    // clean screen, camera back on
  };
  const brief = () => {
    if (player.capturing) micStop(true);
    showView("briefing");
    // let the last speech be analysed first
    briefTimer.current = setTimeout(() => { api.writeBriefing(session).catch(() => { /* the Briefing tab offers to try again */ }); }, 9000);
  };

  return (
    <div className={`mic${v.on ? " on" : ""}`} id="mic">
      <div className={`cam${v.camLive ? " live" : ""}`} id="cam" ref={(el) => { els.current.cam = el; }}>
        <video id="cam-video" muted playsInline autoPlay ref={(el) => { els.current.video = el; }} />
        <span className="cam-label" id="cam-label" hidden ref={(el) => { els.current.label = el; }} />
        <button type="button" className="cam-on" id="cam-on" onClick={() => camStart()}>{v.camOn}</button>
        <canvas id="mic-wave" width={792} height={120} aria-hidden="true" ref={(el) => { els.current.wave = el; }} />
        <div className="cam-top"><span className="mic-dot" id="mic-dot" /><b id="mic-state">{v.state}</b><time id="mic-time" ref={(el) => { els.current.time = el; }}>0:00</time></div>
        <div className="lower-third" id="lower-third" hidden ref={(el) => { els.current.lt = el; }}>
          <b id="lt-name" ref={(el) => { els.current.ltName = el; }} /><span id="lt-side" ref={(el) => { els.current.ltSide = el; }} />
        </div>
      </div>
      <div className="mic-people" id="mic-people">
        {(cfg?.participants || []).map((p) => {
          const k = keyOf(p.name);
          return (
            <span key={k + p.name} data-key={k} data-name={p.name} className={v.talking === k ? "talking" : undefined}
              style={{ "--c": sideColour(p.side) } as CSSProperties} title={`Click when ${p.name} starts speaking`}
              onClick={() => forceSpeaker(p.name)}><i />{p.name}</span>
          );
        })}
      </div>
      <div className="mic-actions">
        <button type="button" className="primary" id="mic-btn" disabled={v.btnDisabled} onClick={() => (player.capturing ? micStop() : micStart())}>{v.btn}</button>
        <button type="button" id="mic-brief" hidden={!v.brief} onClick={brief}>End and write the briefing</button>
        <button type="button" id="mic-restart" className="restart" onClick={restart}>Restart the debate</button>
      </div>
      <p className="hint" id="mic-note">{v.note}</p>
    </div>
  );
}
