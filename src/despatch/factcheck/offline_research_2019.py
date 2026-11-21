"""Run Mistral's web-search agent for the selected historical debate."""

import asyncio
import json
from pathlib import Path

from dotenv import load_dotenv
from mistralai.client import Mistral

from .offline_brexit import OUTPUT, ROOT
from .worker import search_results

QUESTIONS = {
    "amendment": "As at 15 January 2019 what did Edward Leigh amendment b propose, and could either side unilaterally terminate the November 2018 Irish backstop? Find Parliament's original amendment and independent legal analysis.",
    "belfast": "What did the original 1998 Belfast Good Friday Agreement say about the principle of consent, British and Irish identities, constitutional status, and the border? Find primary sources.",
    "backstop": "What did the November 2018 draft withdrawal agreement Irish backstop provide for a hard border, termination and alternative future relationships? Distinguish the October 2019 replacement.",
    "rights_energy": "In the November 2018 draft withdrawal agreement, find the actual articles on the transition, citizens rights and the all-island single electricity market and future police security cooperation.",
}


async def main():
    load_dotenv(ROOT / ".env")
    client = Mistral()

    async def investigate(name, query):
        try:
            response = await client.beta.conversations.start_async(model="mistral-medium-latest", inputs=query, tools=[{"type": "web_search"}], completion_args={"temperature": 0.0}, timeout_ms=90000)
            raw = response.model_dump(mode="json", exclude_none=True)
            return name, {"query": query, "candidate_sources": search_results(response), "response": raw}
        except Exception as error:
            return name, {"query": query, "error": type(error).__name__, "candidate_sources": []}

    results = dict(await asyncio.gather(*(investigate(name, query) for name, query in QUESTIONS.items())))
    OUTPUT.mkdir(parents=True, exist_ok=True)
    (OUTPUT / "mistral_search.json").write_text(json.dumps({"model": "mistral-medium-latest", "warning": "Search results are unverified leads, not verdicts.", "topics": results}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print("Mistral search topics:", ", ".join(f"{name}={len(result['candidate_sources'])} candidates" for name, result in results.items()), flush=True)


if __name__ == "__main__":
    asyncio.run(main())
