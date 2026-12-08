"""Camera for our own debates (mic mode only): zoom on whoever is speaking, and their profile photo.

Voxtral already says *who* is speaking (voice enrolment, see turns.py). The camera only needs to know
*where* that person sits in the shot, which is a job for a Mistral vision model:

  dashboard webcam ── 3 frames, 0.4 s apart, the first time a participant speaks ──► POST /live/camera/locate
      Mistral vision: who in the shot is talking, and the centre of their face (x, y) + face height
  ◄── their "seat" in the shot (0-1 coordinates)

The browser keeps each participant's seat and zooms there (CSS, instant) every time Voxtral says they are
speaking again; a seat is looked up again after a while in case people move. The crop of the face goes to
POST /live/camera/photo and becomes the photo on their speaker card.

Asking for the centre of the face, after a short description of who is talking, is much more accurate
than asking for bounding boxes (measured on PMQs frames: mistral-medium-latest got the speaker right in
3/3 shots in ~2.5 s; its boxes were offset, and mistral-large-2512 / mistral-small-latest picked the
wrong person more often).

Recorded broadcasts and press conferences (not mic mode) use `locate_video`: the dashboard sends three 640x360
frames of the video it is playing the first time a speaker without a photo talks. The model says whether the
person speaking is actually on screen (not a voiceover, a reaction shot or a slide), where their face is, and
reads any TV lower-third that names them. The browser crops the face on a <canvas>; a confident chyron can
name an anonymous voice cluster (server.Runtime._maybe_publish_chyron).
"""

from __future__ import annotations

import base64
import os
import re
import time

from mistralai.extra.utils.response_format import response_format_from_pydantic_model
from pydantic import BaseModel, Field

MODEL = os.getenv("DESPATCH_VISION_MODEL", "mistral-medium-latest")
DEFAULT_VIDEO_MODEL = "mistral-medium-latest"
CHYRON_MIN_CONFIDENCE = 0.8


def video_model() -> str:
    """The vision model for recorded video, read at call time so DESPATCH_VIDEO_VISION_MODEL can change it."""
    return os.getenv("DESPATCH_VIDEO_VISION_MODEL", DEFAULT_VIDEO_MODEL)

PROMPT = """These are {n} consecutive frames, about 0.4 seconds apart, from a webcam filming a live debate in a room.
One person in the shot is speaking right now{who}.{known}

First describe briefly who appears to be speaking (mouth moving across the frames, open mouth, hand gestures,
others looking at them) and where they are in the picture.
Then give the centre of that person's FACE (between the eyes and the mouth) in the LAST frame as x, y normalised
to 0-1000 (x from the left edge, y from the top edge), and the height of their face (chin to top of the head) in
the same units of image height.
If nobody's face is visible, or you cannot tell who is speaking, set found to false."""


class Speaker(BaseModel):
    x: float = Field(description="centre of the face, 0-1000 from the left edge")
    y: float = Field(description="centre of the face, 0-1000 from the top edge")
    face_height: float = Field(description="chin to top of head, 0-1000 of the image height")
    photo_quality: float = Field(ge=0, le=1, description="how good a profile photo the last frame gives: facing "
                                                          "the camera, eyes open, sharp, not covered")


class Located(BaseModel):
    reasoning: str
    found: bool
    speaker: Speaker


VIDEO_PROMPT = """These are {n} consecutive frames, about 0.4-0.5 seconds apart, from a recorded TV broadcast or press
conference. Someone is speaking right now{who}.{excluded}

During press conferences and Q&As the camera often stays on the host or official, listening silently at a podium,
while an off-camera journalist asks a question. Being on screen, at a podium, lectern or microphone, or in a solo
close-up does NOT make someone the active speaker.

1. Fill matches_excluded and mouth_moving first. matches_excluded is true when the person on screen is the same
   person as ANY excluded reference photo (if any), even with a different expression, head tilt, lighting or crop.
   mouth_moving is true only when that person's mouth visibly opens or moves from frame to frame as they speak; it
   is false when their lips stay closed or still (listening, reading quietly, sitting still during an off-camera
   voice).
   Then decide whether the person CURRENTLY SPEAKING is clearly visible on screen. Set speaking_visible to true ONLY when
   the person visible on screen is ACTIVELY SPEAKING ACROSS THE CONSECUTIVE FRAMES (mouth / lips visibly open and
   moving in speech from frame to frame, NOT silently listening, nodding, reading notes, blinking or waiting at a
   podium) AND is NOT one of the excluded speakers shown in the reference photos (if any). Set speaking_visible to
   false for an off-camera voice (voiceover, an off-camera journalist), a shot of listeners or the audience reacting,
   a host or official listening, a wide room shot where faces are tiny, or slides, graphics and title cards. It must
   be false whenever matches_excluded is true or mouth_moving is false.
2. When speaking_visible is true, pick best_frame: the 1-based index (1 to {n}) of the live video frame where the
   active speaker's face makes the best portrait, LOOKING FORWARD toward the camera or audience with eyes open.
   Strongly prefer a frame where they look up or ahead over one where they look down at notes or papers, are turned
   sideways or in profile, or are mid-blink. Then give the centre of the active speaker's FACE (between the eyes and
   the mouth) in THAT best_frame as x, y normalised to 0-1000 (x from the left edge, y from the top edge), the height
   of their face (chin to top of the head) in the same units of image height, and photo_quality (0-1) for that frame:
   0.8 or more ONLY when they look forward / ahead toward the camera with eyes open, sharp and uncovered; 0.5 or less
   when they look down at notes or papers, are turned sideways or in profile, are blinking, or are partially covered.
   When speaking_visible is false, fill those fields with 0 and set best_frame to 1.
3. Independently, read any clearly legible on-screen TV lower-third / chyron / nameplate that identifies the ACTIVE
   SPEAKER into chyron.name, chyron.role (job title) and chyron.org (organisation, party or outlet), with your
   confidence (0-1) that it names the person speaking now. Never copy news tickers, channel logos, programme titles,
   watermark dates or times, or subtitles/captions of what is being said as a name. If there is no such caption, or
   you are unsure it belongs to the speaker, leave the fields null and the confidence low.

First describe briefly what you see (who is speaking, the shot, any caption), then fill the fields."""

EXCLUDED_NOTE = """
The first images are REFERENCE PHOTOS of excluded speakers: other people from this sitting who are NOT speaking right
now. After them come the {n} live video frames. Compare the face on screen with EVERY reference photo: the same
person may look different (another expression, head tilt, lighting or crop). If the person on screen in the live
frames is one of the excluded speakers, set matches_excluded to true: the active speaker is someone else (off
camera), so set speaking_visible to false."""
MAX_EXCLUDED = 4


class Chyron(BaseModel):
    name: str | None = None
    role: str | None = None
    org: str | None = None
    confidence: float = Field(default=0.0, ge=0, le=1)


class VideoLocated(BaseModel):
    reasoning: str
    matches_excluded: bool = Field(description="true if the person on screen matches ANY excluded reference photo, "
                                   "even with a different expression, head tilt, lighting or crop; false otherwise")
    mouth_moving: bool = Field(description="true if that person's mouth actually opens or moves between the frames as "
                               "they speak; false if their lips stay closed or still (listening, reading quietly, "
                               "sitting still during an off-camera voice)")
    speaking_visible: bool
    speaker: Speaker
    best_frame: int = Field(default=3, ge=1, le=3, description="1-based index of the live video frame (1 to N) where "
                            "the active speaker's face makes the best forward-looking portrait")
    chyron: Chyron = Field(default_factory=Chyron)


# Broadcast badges and placeholders that sit where a name would: never a speaker's name.
_JUNK_NAMES = {
    "live", "live now", "en vivo", "directo", "en directo", "breaking", "breaking news", "news", "latest", "replay",
    "archive", "archived", "exclusive", "urgent", "update", "watch", "today", "now", "video", "photo", "file",
    "última hora", "ultima hora", "noticias", "en vivo ahora", "прямой эфир", "эфир", "срочно", "новости", "повтор",
    "архив", "直播", "现场直播", "现场", "重播", "新闻", "快讯", "突发", "unknown", "unidentified", "speaker", "null",
    "none", "n/a", "na", "tbd", "anonymous",
}
_URLISH = re.compile(r"(https?://|www\.|@|\.(com|org|net|gov|tv|ru|cn|es|uk|io|info)\b)", re.I)


def _clean_field(value, limit: int = 80) -> str | None:
    if not isinstance(value, str):
        return None
    text = " ".join(value.split())
    if not text or len(text) > limit or _URLISH.search(text) or not any(c.isalpha() for c in text):
        return None
    return text


def clean_chyron(chyron: Chyron | dict | None) -> dict | None:
    """A chyron worth showing: {"name", "role", "org", "confidence"}, or None when the name is junk."""
    if chyron is None:
        return None
    if isinstance(chyron, Chyron):
        raw = chyron.model_dump()
    elif isinstance(chyron, dict):
        raw = chyron
    else:
        return None
    name = _clean_field(raw.get("name"))
    if not name or len(name) < 2 or name.strip(" .,:;!-–—|").casefold() in _JUNK_NAMES:
        return None
    try:
        confidence = min(1.0, max(0.0, float(raw.get("confidence") or 0.0)))
    except (TypeError, ValueError):
        confidence = 0.0
    role, org = _clean_field(raw.get("role"), 120), _clean_field(raw.get("org"), 120)
    return {"name": name, "role": role if role and role.casefold() != name.casefold() else None,
            "org": org if org and org.casefold() != name.casefold() else None, "confidence": round(confidence, 2)}


_client = None


def client():
    global _client
    if _client is None:
        from mistralai.client import Mistral
        _client = Mistral(api_key=os.environ["MISTRAL_API_KEY"], timeout_ms=30_000)
    return _client


def _extract_text(content) -> str:
    """The text of a chat message: a plain string, or the text chunks of a list of content chunks (thinking and
    other non-text chunks skipped)."""
    if isinstance(content, str):
        text = content
    elif isinstance(content, list):
        parts = []
        for chunk in content:
            kind = chunk.get("type") if isinstance(chunk, dict) else getattr(chunk, "type", None)
            value = chunk.get("text") if isinstance(chunk, dict) else getattr(chunk, "text", None)
            if kind == "text" and isinstance(value, str):
                parts.append(value)
        text = "".join(parts)
    else:
        text = ""
    if not text.strip():
        raise ValueError("Model returned empty content")
    return text


def as_data_url(frame: str | bytes) -> str:
    if isinstance(frame, bytes):
        return "data:image/jpeg;base64," + base64.b64encode(frame).decode()
    return frame if frame.startswith("data:") else "data:image/jpeg;base64," + frame


async def locate(frames: list[str | bytes], who: str | None = None, others: dict[str, list[float]] | None = None,
                 model: str = MODEL) -> dict:
    """Where the person talking now is. Returns {"seat": {"x", "y", "h"} in 0-1 or None, "photo_quality",
    "reasoning", "model", "seconds"}. `others`: name -> [x, y] (0-1) of people already placed, who are not
    the one talking now; a result on top of one of them is discarded."""
    started = time.perf_counter()
    others = others or {}
    known = ""
    if others:
        spots = "; ".join(f"{name} at ({x * 1000:.0f}, {y * 1000:.0f})" for name, (x, y) in others.items())
        known = f"\nThese people are NOT the one speaking now (face centres, 0-1000): {spots}."
    content = [{"type": "text", "text": PROMPT.format(n=len(frames), who=f" (their name is {who})" if who else "",
                                                       known=known)}]
    content += [{"type": "image_url", "image_url": as_data_url(f)} for f in frames]
    res = await client().chat.complete_async(
        model=model, messages=[{"role": "user", "content": content}],
        response_format=response_format_from_pydantic_model(Located), temperature=0, max_tokens=800)
    out = Located.model_validate_json(_extract_text(res.choices[0].message.content))
    s = out.speaker
    seat = None
    if out.found:
        x, y = min(1.0, max(0.0, s.x / 1000)), min(1.0, max(0.0, s.y / 1000))
        h = min(0.6, max(0.04, s.face_height / 1000))
        clash = any(abs(x - ox) < 0.06 and abs(y - oy) < 0.08 for ox, oy in others.values())
        if not clash:
            seat = {"x": round(x, 4), "y": round(y, 4), "h": round(h, 4)}
    return {"seat": seat, "photo_quality": round(s.photo_quality, 2), "reasoning": out.reasoning, "model": model,
            "seconds": round(time.perf_counter() - started, 2)}


async def locate_video(frames: list[str | bytes], who: str | None = None, model: str | None = None,
                       exclude: list[tuple[str, str | bytes]] | None = None) -> dict:
    """Recorded video: is the person speaking on screen, where is their face, and does a chyron name them?
    `exclude`: (label, photo) of other speakers from this sitting who are not speaking now (up to MAX_EXCLUDED are
    shown before the live frames), so a host listening at the podium is not taken for an off-camera journalist.
    Returns {"speaking_visible", "matches_excluded", "mouth_moving", "seat": {"x", "y", "h"} in 0-1 or None,
    "photo_quality", "best_frame" (0-based index into `frames` of the frame the seat is in, or None), "chyron"
    (clean_chyron), "reasoning", "model", "seconds"}."""
    started = time.perf_counter()
    chosen = model or video_model()
    excluded = list(exclude or [])[:MAX_EXCLUDED]
    prompt = VIDEO_PROMPT.format(n=len(frames), who=f" (the transcript says this may be {who})" if who else "",
                                 excluded=EXCLUDED_NOTE.format(n=len(frames)) if excluded else "")
    content = [{"type": "text", "text": prompt}]
    for label, img in excluded:
        content += [{"type": "text", "text": f"EXCLUDED SPEAKER (NOT speaking right now): {label}"},
                    {"type": "image_url", "image_url": as_data_url(img)}]
    if excluded:
        content.append({"type": "text", "text": f"LIVE VIDEO FRAMES ({len(frames)} consecutive frames, ~0.45s apart):"})
    content += [{"type": "image_url", "image_url": as_data_url(f)} for f in frames]
    res = await client().chat.complete_async(
        model=chosen, messages=[{"role": "user", "content": content}],
        response_format=response_format_from_pydantic_model(VideoLocated), temperature=0, max_tokens=900)
    out = VideoLocated.model_validate_json(_extract_text(res.choices[0].message.content))
    s = out.speaker
    # The model's own flags are enforced here: a listening face or an excluded speaker never yields a photo,
    # and a face under 5% of the frame makes no usable one.
    visible = out.speaking_visible and out.mouth_moving and not out.matches_excluded and s.face_height >= 50
    seat = None
    if visible:
        seat = {"x": round(min(1.0, max(0.0, s.x / 1000)), 4), "y": round(min(1.0, max(0.0, s.y / 1000)), 4),
                "h": round(min(0.65, max(0.04, s.face_height / 1000)), 4)}
    best_idx = max(0, min(len(frames) - 1, out.best_frame - 1))
    return {
        "speaking_visible": visible,
        "matches_excluded": out.matches_excluded,
        "mouth_moving": out.mouth_moving,
        "seat": seat,
        "photo_quality": round(s.photo_quality, 2),
        "best_frame": best_idx if visible else None,
        "chyron": clean_chyron(out.chyron),
        "reasoning": out.reasoning,
        "model": chosen,
        "seconds": round(time.perf_counter() - started, 2),
    }
