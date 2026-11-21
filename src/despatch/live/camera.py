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
"""

from __future__ import annotations

import base64
import os
import time

from mistralai.extra.utils.response_format import response_format_from_pydantic_model
from pydantic import BaseModel, Field

MODEL = os.getenv("DESPATCH_VISION_MODEL", "mistral-medium-latest")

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


_client = None


def client():
    global _client
    if _client is None:
        from mistralai.client import Mistral
        _client = Mistral(api_key=os.environ["MISTRAL_API_KEY"], timeout_ms=30_000)
    return _client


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
    out = Located.model_validate_json(res.choices[0].message.content)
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
