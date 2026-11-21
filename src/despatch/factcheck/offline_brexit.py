"""Build the 15 January 2019 offline fact-check input from checked-in Hansard."""

import asyncio
import html
import json
from pathlib import Path
import re
import subprocess
from typing import Literal

from dotenv import load_dotenv
from mistralai import agents
from mistralai.client import Mistral
from pydantic import BaseModel
from .worker import response_text

ROOT = Path(__file__).resolve().parents[3]
OUTPUT = Path(__file__).resolve().parent / "demo_2019"
SESSION = "2019-01-15-brexit"
DEBATE = "hansard-uk/brexit-2019-01-15/Commons/2019-01-15/020_European_Union_Withdrawal_Act.json"
ASR = "hansard-uk/viewer-brexit/asr.json"
SOURCE_REF = "origin/ws2-analysis"
HANSARD_URL = "https://hansard.parliament.uk/commons/2019-01-15/debates/2504FA7B-45BE-423D-8971-E451EF0594A9/EuropeanUnion(Withdrawal)Act"
PARTS = [(341, 472.7, 497.0, "Sir Edward Leigh", "Conservative"), (342, 497.0, 547.5, "Theresa May", "Conservative"), (343, 547.5, 559.4, "John Bercow", "Speaker"), (344, 559.4, 650.7, "Theresa May", "Conservative"), (346, 650.7, 678.5, "Nigel Dodds", "DUP"), (347, 678.5, 780.0, "Theresa May", "Conservative")]


class ExtractedClaim(BaseModel):
    turn_id: str
    quote: str
    argument: str
    kind: Literal["empirical", "historical", "legal", "attribution", "forecast", "opinion"]
    checkable: bool
    explanation: str


class ExtractedClaims(BaseModel):
    claims: list[ExtractedClaim]


def git_json(path: str):
    return json.loads(subprocess.check_output(["git", "show", f"{SOURCE_REF}:{path}"], cwd=ROOT))


def clean(value: str) -> str:
    return " ".join(html.unescape(re.sub(r"<[^>]*>", " ", value)).split())


def transcript() -> tuple[list[dict], dict]:
    data = git_json(DEBATE)
    turns = []
    for index, start, end, speaker, party in PARTS:
        item = data["Items"][index]
        content = item["Value"]
        if index == 347:
            content = content.split("The Leader of the Opposition’s speech", 1)[0]
        turns.append({"type": "turn", "id": f"t_2019_{index}", "session": SESSION, "speaker": speaker, "party": party,
                      "member_id": item["MemberId"], "name_source": "reference", "t_start": start, "t_end": end,
                      "text": clean(content), "pass": 2})
    metadata = {"session": SESSION, "window_seconds_in_clip": [472.7, 780.0], "clip_origin_utc": "2019-01-15T18:40:00Z",
                "video_event": "https://parliamentlive.tv/Event/Index/27d512b5-9b1d-43a4-80dd-371b0c5c1a5e", "hansard_url": HANSARD_URL,
                "source_git_commit": subprocess.check_output(["git", "rev-parse", SOURCE_REF], cwd=ROOT, text=True).strip(),
                "source_path": DEBATE, "asr_source_path": ASR,
                "timing_note": "Offsets are approximate ASR segment starts from the existing clip and not independently audio-verified; Hansard timestamps differ. The final turn is intentionally clipped at the end of the backstop exchange.",
                "selection": "Leigh amendment (b), May's response, the Speaker, the Good Friday Agreement and the May-Dodds backstop exchange."}
    return turns, metadata


async def extract(turns: list[dict]) -> ExtractedClaims:
    instructions = (
        "You are an exhaustive, careful parliamentary claims analyst. Work only with the supplied exact turn text. "
        "Enumerate every distinct factual, historical, empirical, legal or attribution proposition that can be checked "
        "against evidence; split independent propositions instead of combining them. Include embedded assertions in questions. "
        "Also list significant forecasts and opinions as checkable=false so coverage can be audited, but never turn them into facts. "
        "For each item provide its turn_id and a concise verbatim quote copied exactly from that turn. "
        "Do not invent propositions or outside facts. Preserve nuance: a proposal, a conditional guarantee, a legal interpretation, "
        "a political objective and an accomplished outcome are different. Include all turns even if only opinions occur."
    )
    client = Mistral()

    async def one(turn):
        result = await client.chat.complete_async(
            model="mistral-small-latest", messages=[{"role": "system", "content": instructions}, {"role": "user", "content": json.dumps(turn, ensure_ascii=False)}],
            response_format={"type": "json_schema", "json_schema": {"name": "claims", "schema": ExtractedClaims.model_json_schema()}},
            temperature=0, top_p=1, max_tokens=2500, timeout_ms=120000,
        )
        return ExtractedClaims.model_validate_json(response_text(result.choices[0].message.content)).claims

    groups = await asyncio.gather(*(one(turn) for turn in turns))
    return ExtractedClaims(claims=[claim for group in groups for claim in group])


def quote_valid(quote: str, turn: dict) -> bool:
    return bool(quote.strip()) and clean(quote) in turn["text"]


async def main():
    load_dotenv(ROOT / ".env")
    turns, metadata = transcript()
    result = await extract(turns)
    by_id = {turn["id"]: turn for turn in turns}
    extracted = []
    for item in result.claims:
        row = item.model_dump()
        row["quote_matches_hansard"] = item.turn_id in by_id and quote_valid(item.quote, by_id[item.turn_id])
        extracted.append(row)
    OUTPUT.mkdir(parents=True, exist_ok=True)
    (OUTPUT / "selection.json").write_text(json.dumps(metadata, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (OUTPUT / "turns.jsonl").write_text("".join(json.dumps(turn, ensure_ascii=False) + "\n" for turn in turns), encoding="utf-8")
    (OUTPUT / "agent_extraction.json").write_text(json.dumps({"model": "mistral-small-latest", "status": "unreviewed_model_output", "claims": extracted}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"Mistral agent: {len(extracted)} propositions, {sum(item['checkable'] for item in extracted)} checkable, {sum(not item['quote_matches_hansard'] for item in extracted)} quotes require review")


if __name__ == "__main__":
    asyncio.run(main())
