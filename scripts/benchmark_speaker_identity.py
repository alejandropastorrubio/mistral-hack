"""Compare Hansard-only and portrait-assisted attribution on labelled, cleared UK clips.

Run with: uv run python scripts/benchmark_speaker_identity.py cases.json
Add --compare-portraits to send selected frames and reference images to the configured vision model.
Each JSON array entry represents one turn in a clip and has id, date, house, transcript,
expected_member_id (null for someone outside the gallery), video, start, end and portraits
(a mapping of official member IDs to cleared local JPEG paths). Paths are relative to the manifest.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import math
import tempfile
from datetime import date
from pathlib import Path
from typing import Literal

import httpx
from mistralai.extra.utils.response_format import response_format_from_pydantic_model
from pydantic import BaseModel

from despatch.live import camera, hansard_identity
from despatch.live.batch import _frame


class Comparison(BaseModel):
    result: Literal["same_active_speaker", "different", "off_camera", "uncertain"]


async def compare_window(portrait: bytes, frames: list[bytes]) -> str:
    prompt = ("The first picture is a reference portrait. The remaining three are consecutive frames "
              "from a speaking turn. Does the same person appear to be talking across those frames? "
              "Use uncertain for a distant, obscured, static or ambiguous face. Use off_camera for a "
              "reaction shot or voice-over. Do not infer a match from captions, setting or attire.")
    content = [{"type": "text", "text": prompt},
               *({"type": "image_url", "image_url": camera.as_data_url(img)} for img in [portrait, *frames])]
    response = await camera.client().chat.complete_async(
        model=camera.video_model(), messages=[{"role": "user", "content": content}],
        response_format=response_format_from_pydantic_model(Comparison), temperature=0, max_tokens=100)
    return Comparison.model_validate_json(camera._extract_text(response.choices[0].message.content)).result


async def visual_result(case: dict, mid: int, root: Path) -> str:
    portrait = case.get("portraits", {}).get(str(mid))
    if not portrait:
        return "missing_reference"
    start, end = float(case["start"]), float(case["end"])
    if not math.isfinite(start) or not math.isfinite(end) or start < 0 or end - start < 3:
        return "insufficient_frames"
    image = (root / portrait).read_bytes()
    if not image.startswith(b"\xff\xd8"):
        raise ValueError("Reference portrait must be JPEG")
    with tempfile.TemporaryDirectory() as tmp:
        for fraction in (0.25, 0.75):
            middle = start + (end - start) * fraction
            frames = [await _frame(root / case["video"], middle + d, Path(tmp) / f"{i}.jpg")
                      for i, d in enumerate((-0.45, 0, 0.45))]
            if not all(frames):
                return "insufficient_frames"
            result = await compare_window(image, frames)
            if result != "same_active_speaker":
                return result
    return "same_active_speaker"


def metrics(rows: list[dict], method: str) -> dict:
    named = [r for r in rows if r[method] is not None]
    correct = sum(r[method] == r["expected_member_id"] for r in named)
    return {"turns": len(rows), "named_correctly": correct, "named_incorrectly": len(named) - correct,
            "unidentified": len(rows) - len(named), "precision": correct / len(named) if named else None,
            "coverage": len(named) / len(rows) if rows else None}


async def run(manifest: Path, compare: bool) -> dict:
    cases = json.loads(manifest.read_text())
    rows = []
    async with httpx.AsyncClient() as client:
        for case in cases:
            found = await hansard_identity.candidate(client, case["transcript"], date.fromisoformat(case["date"]),
                                                      case["house"])
            mid = found["member_id"] if found else None
            row = {"id": case["id"], "expected_member_id": case["expected_member_id"], "context": mid}
            if compare:
                decision = await visual_result(case, mid, manifest.parent) if mid else "no_candidate"
                row.update(visual=decision, combined=mid if decision == "same_active_speaker" else None)
            rows.append(row)
    return {"cases": rows, "context": metrics(rows, "context"),
            "combined": metrics(rows, "combined") if compare else None}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("--compare-portraits", action="store_true",
                        help="Use local images cleared for model comparison")
    args = parser.parse_args()
    print(json.dumps(asyncio.run(run(args.manifest, args.compare_portraits)), indent=2))
