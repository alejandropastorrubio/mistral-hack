"""Research the selected debate against retrieved historical source documents."""

import asyncio
import json
from pathlib import Path
import re

import httpx
from dotenv import load_dotenv
from mistralai.client import Mistral
from pydantic import BaseModel

from .offline_brexit import DEBATE, HANSARD_URL, OUTPUT, ROOT, clean, git_json
from .worker import fetch_source, response_text

SOURCES = {
    "draft": ("November 2018 draft Withdrawal Agreement", "https://assets.publishing.service.gov.uk/government/uploads/system/uploads/attachment_data/file/759019/25_November_Agreement_on_the_withdrawal_of_the_United_Kingdom_of_Great_Britain_and_Northern_Ireland_from_the_European_Union_and_the_European_Atomic_Energy_Community.pdf"),
    "explainer": ("UK Government explainer, 14 November 2018", "https://assets.publishing.service.gov.uk/media/5bfa866840f0b637d4ff1c24/14_November_Explainer_for_the_agreement_on_the_withdrawal_of_the_United_Kingdom_of_Great_Britain_and_Northern_Ireland_from_the_European_Union.pdf"),
    "belfast": ("Belfast Agreement, 10 April 1998", "https://assets.publishing.service.gov.uk/media/619500728fa8f5037d67b678/The_Belfast_Agreement_An_Agreement_Reached_at_the_Multi-Party_Talks_on_Northern_Ireland.pdf"),
    "belfast_summary": ("UK Government summary of the Belfast Agreement (retrospective)", "https://www.gov.uk/government/publications/the-belfast-agreement"),
    "statement": ("Theresa May statement, 14 January 2019", "https://www.gov.uk/government/speeches/pm-statement-in-the-house-of-commons-14-january-2018"),
    "police": ("Police Service of Northern Ireland: written evidence, 2018", "https://committees.parliament.uk/writtenevidence/90624/html"),
}
ANCHORS = {
    "draft": ["ARTICLE 1 Objectives and relationship", "ARTICLE 2 Subsequent agreement", "ARTICLE 6 Single customs territory", "ARTICLE 11 Single electricity market", "ARTICLE 20 Review", "ARTICLE 126 Transition period", "ARTICLE 13 Residence rights", "ARTICLE 10 Personal scope"],
    "explainer": ["SINGLE ELECTRICITY MARKET (Article 11)", "The Protocol on Ireland", "citizens’ rights", "police and judicial"],
    "belfast": ["recognise the birthright", "principle of consent", "majority of the people of Northern Ireland"],
    "belfast_summary": ["principle of consent", "birthright"],
    "statement": ["With permission, Mr Speaker", "rejecting the backstop altogether means no deal", "the EU will not want this backstop"],
    "police": ["cross-border cooperation", "European Arrest Warrant", "essential"],
}


class Citation(BaseModel):
    url: str
    label: str
    quote: str


class ResearchResult(BaseModel):
    index: int
    status: str
    summary: str
    limitations: str
    sources: list[Citation]


class ResearchBatch(BaseModel):
    checks: list[ResearchResult]


def passages(text: str, anchors: list[str]) -> str:
    pieces = []
    for anchor in anchors:
        position = text.lower().find(anchor.lower())
        if position >= 0:
            pieces.append(text[max(0, position - 100):position + 1800])
    return "\n\n[separate passage]\n\n".join(pieces)


async def main():
    load_dotenv(ROOT / ".env")
    extracted = json.loads((OUTPUT / "agent_extraction.json").read_text(encoding="utf-8"))["claims"]
    debate = git_json(DEBATE)
    hansard = " ".join(clean(debate["Items"][index]["Value"]) for index in (217, 341, 342, 343, 344, 346, 347))
    async with httpx.AsyncClient(headers={"User-Agent": "DespatchFactCheck/0.1"}) as client:
        fetched = await asyncio.gather(*(fetch_source(client, {"label": label, "url": url}) for label, url in SOURCES.values()))
    corpus = [{"url": HANSARD_URL, "label": "Hansard, Commons debate 15 January 2019", "text": hansard}]
    for (key, (label, url)), source in zip(SOURCES.items(), fetched):
        if source:
            excerpt = passages(source["text"], ANCHORS[key])
            if excerpt:
                corpus.append({"url": url, "label": label, "text": excerpt})
    (OUTPUT / "source_passages.json").write_text(json.dumps(corpus, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    candidates = [{"index": index, **item} for index, item in enumerate(extracted, 1) if item["checkable"]]
    batches = [candidates[index:index + 2] for index in range(0, len(candidates), 2)]
    semaphore = asyncio.Semaphore(3)
    mistral = Mistral()

    async def check_batch(batch):
        async with semaphore:
            try:
                response = await mistral.chat.complete_async(
                    model="mistral-large-4",
                    messages=[{"role": "system", "content": (
                        "You are a meticulous UK parliamentary fact-checking research agent reviewing claims made on 15 January 2019. "
                        "Check EVERY provided index. Use only the supplied primary sources and exact source URLs. "
                        "For each claim return status supported, contradicted, misleading, context, or unverified; a brief evidence-based summary, "
                        "limitations, and sources with exact verbatim quotes copied from their supplied text. "
                        "A quote from the speaker proves only what they said, not the underlying factual claim. "
                        "Separate legal obligations in a rejected DRAFT agreement from promises, forecasts and actual outcomes. "
                        "Not finding something in a source does not prove it is false. Explicitly acknowledge competing interpretations, "
                        "conditionality, date and scope; do not invent facts, quotes, URLs or assertions about all people's intentions. "
                        "Use context or unverified if a proposition is political opinion, predictive, subjective or only partly evidenced. "
                        "The 2018 draft Irish backstop is not the 2019 revised protocol. Do not assume it ever took effect. "
                        "Return concise summaries with at most two sources per claim."
                    )}, {"role": "user", "content": json.dumps({"claims": batch, "source_passages": corpus}, ensure_ascii=False)}],
                    response_format={"type": "json_schema", "json_schema": {"name": "research_batch", "schema": ResearchBatch.model_json_schema()}},
                    temperature=0, top_p=1, max_tokens=24000, timeout_ms=420000,
                )
                choice = response.choices[0]
                if choice.finish_reason != "stop":
                    print("Research batch finish_reason", [item["index"] for item in batch], choice.finish_reason, response.usage, flush=True)
                return ResearchBatch.model_validate_json(response_text(choice.message.content)).checks
            except Exception as error:
                print("Research batch failed", [item["index"] for item in batch], type(error).__name__, str(error)[:500], flush=True)
                return []

    groups = await asyncio.gather(*(check_batch(batch) for batch in batches))
    results = []
    for row in (item.model_dump() for group in groups for item in group):
        row["sources"] = [source for source in row["sources"] if len(source["quote"].strip()) >= 20 and any(source["url"] == doc["url"] and " ".join(source["quote"].split()) in " ".join(doc["text"].split()) for doc in corpus)]
        if row["status"] not in {"supported", "contradicted", "misleading", "context", "unverified"} or (row["status"] in {"supported", "contradicted", "misleading"} and not row["sources"]):
            row.update(status="unverified", summary="The agent's proposed verdict lacked a verified source quotation.")
        results.append(row)
    for item in candidates:
        if not any(result["index"] == item["index"] for result in results):
            results.append({"index": item["index"], "status": "unverified", "summary": "The research batch did not produce a usable result.", "limitations": "Requires investigation.", "sources": []})
    results.sort(key=lambda result: result["index"])
    (OUTPUT / "agent_research_draft.json").write_text(json.dumps({"model": "mistral-large-4", "status": "unreviewed_model_output", "checks": results}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"Mistral research: {len(results)} claims; statuses " + json.dumps({status: sum(row["status"] == status for row in results) for status in ("supported", "contradicted", "misleading", "context", "unverified")}), flush=True)


if __name__ == "__main__":
    asyncio.run(main())
