"""Smoke test: Le Chonk via Agents SDK with structured output."""
import asyncio
from dotenv import load_dotenv
from pydantic import BaseModel
from mistralai import agents

load_dotenv()

class Claim(BaseModel):
    speaker: str
    topic: str
    stance: str
    kind: str  # attack | defence | statement
    numbers: list[str]

TEXT = ("Mrs Badenoch: The Prime Minister promised to cut NHS waiting lists, "
        "yet 7.4 million people are still waiting. Why has he failed?")

async def main():
    agent = agents.Agent(model="mistral-large-4",
                         instructions="Extract the political claim from a Commons exchange.")
    res = await agent.run(TEXT, output_type=Claim)
    print(type(res).__name__, getattr(res, "output", None) or getattr(res, "text", res))

asyncio.run(main())
