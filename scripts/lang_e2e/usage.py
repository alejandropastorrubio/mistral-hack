"""Measure provider usage without changing prompts, responses, or production code."""

from collections import Counter, defaultdict
from contextlib import contextmanager
from contextvars import ContextVar
from unittest.mock import patch

from mistralai.client.chat import Chat
from mistralai.client.conversations import Conversations

# USD per million tokens, before cache discounts.
RATES = {
    "mistral-small-2603": (0.15, 0.60),
    "mistral-medium-2604": (1.50, 7.50),
    "mistral-medium-latest": (1.50, 7.50),
    "mistral-large-4": (0.70, 2.10),
}
ITEM = ContextVar("translation_item", default=None)


class Usage:
    def __init__(self, limit=4.75):
        self.limit = limit
        self.rows = defaultdict(Counter)
        self.item_cost = defaultdict(float)
        self.cost = 0.0
        self.web_searches = 0
        self.unmetered = 0

    @contextmanager
    def record(self):
        def instrument(method, *, search=False):
            async def call(client, *, model, **kwargs):
                if self.cost >= self.limit:
                    raise RuntimeError("Evaluation model spend limit reached")
                rates = RATES[model]
                result = await method(client, model=model, **kwargs)
                usage = result.usage
                prompt = getattr(usage, "prompt_tokens", 0) or 0
                completion = getattr(usage, "completion_tokens", 0) or 0
                if not usage:
                    self.unmetered += 1
                cost = (prompt * rates[0] + completion * rates[1]) / 1_000_000
                self.rows[model].update(calls=1, prompt_tokens=prompt, completion_tokens=completion)
                self.cost += cost
                if search:
                    self.web_searches += sum(
                        getattr(output, "type", "") == "tool.execution"
                        for output in result.outputs
                    )
                if ITEM.get() is not None:
                    self.item_cost[ITEM.get()] += cost
                return result
            return call

        with patch.object(Chat, "complete_async", instrument(Chat.complete_async)), patch.object(
            Conversations, "start_async", instrument(Conversations.start_async, search=True)
        ):
            yield

    def report(self):
        return {"estimated_model_usd": round(self.cost, 8), "model_usage": dict(self.rows),
                "web_search_executions": self.web_searches, "responses_without_usage": self.unmetered}
