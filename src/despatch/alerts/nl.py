"""Alerts in natural language (F3): one sentence -> a rule draft the user can edit.

    "Tell me if a minister dodges a question on water companies, straight away"
      -> keywords [water companies], organisations [], people [], topics [water],
         triggers [dodge], urgency now

Mistral (mistral-medium-latest, structured output) proposes the draft; `llm` can be swapped for
tests. When the call fails, a small rule-based reading of the sentence is returned instead, marked
`source: "fallback"`, so the editor always opens with something.
"""

from __future__ import annotations

import logging
import re
from typing import Awaitable, Callable, Literal

from pydantic import BaseModel, Field

from .rules import TRIGGERS, Rule

log = logging.getLogger("despatch.alerts")
MODEL = "mistral-medium-latest"

Trigger = Literal["mention", "speaks", "dodge", "false_claim", "commitment", "contradiction",
                  "call_list", "urgent_question"]


class RuleProposal(BaseModel):
    name: str = Field(description="A short name for the alert, 2 to 6 words")
    keywords: list[str] = Field(default_factory=list, description="Words or phrases to look for in what is said")
    organisations: list[str] = Field(default_factory=list, description="Companies, bodies, departments, charities named")
    people: list[str] = Field(default_factory=list, description="Full names of MPs, peers or ministers named")
    topics: list[str] = Field(default_factory=list, description="Broad policy topics (e.g. Housing, NHS, Welfare)")
    triggers: list[Trigger] = Field(default_factory=list)
    include_partial: bool = Field(False, description="For dodge: also count answers that only partly reply")
    urgency: Literal["now", "digest"] = "now"
    explanation: str = Field("", description="One sentence: what this alert will do, in plain English")


SYSTEM = """You turn one sentence from a public-affairs or newsroom user into an alert rule for Marx,
a tool that follows UK Parliament sittings live (speaker turns, questions and answers, fact checks,
commitments, the call list of who is down to speak).

Fill the fields:
- keywords: words or short phrases that should appear in what is said. Include obvious variants
  (e.g. "water companies", "water bills") but no more than 6. Do not put people's names here.
- organisations: named organisations (Thames Water, NHS England, Ofwat, BBC).
- people: named MPs/peers/ministers, full names as usually written ("Rachel Reeves"). A role with no
  name ("the Chancellor", "a minister") is NOT a person: leave people empty.
- topics: broad policy areas the sentence is about (one or two words each).
- triggers, one or more of:
  mention: something is said about the keywords/organisations
  speaks: one of the people speaks
  dodge: a question goes unanswered (the user says dodged, evaded, didn't answer, ducked)
  false_claim: a claim is found false or misleading by the fact-checker
  commitment: someone makes a firm promise or commitment
  contradiction: someone contradicts their own voting record or past statements
  call_list: one of the people is down to speak (early warning before they are called)
  urgent_question: an urgent question is granted
  If the sentence only names things to watch, use mention (and speaks for people).
- include_partial: true only if the user wants half-answers counted as dodges.
- urgency: "digest" if the user asks for a summary, roundup, daily or end-of-day email; else "now".
- name: short and specific ("Water: dodged questions").
- explanation: one plain sentence describing what will trigger the alert.
Return only what the sentence supports; never invent people or organisations."""


Llm = Callable[[str, str, type], Awaitable[BaseModel]]


async def _mistral(system: str, user: str, schema: type) -> BaseModel:
    from despatch.analysis.llm import structured
    return await structured(system, user, schema, model=MODEL, temperature=0.1, max_tokens=800, retries=1)


CUES = (
    ("dodge", r"\b(dodg\w*|evad\w*|evasi\w*|duck\w*|didn'?t answer|does not answer|doesn'?t answer|unanswered|non-?answer)"),
    ("false_claim", r"\b(false|misleading|untrue|lie|lies|wrong figures?|fact[- ]?check\w*)\b"),
    ("commitment", r"\b(promis\w*|commit\w*|pledg\w*|undertak\w*)"),
    ("contradiction", r"\b(contradict\w*|u-?turn\w*|flip[- ]?flop\w*|own vote|voting record|inconsisten\w*)"),
    ("urgent_question", r"\burgent questions?\b|\bUQ\b"),
    ("call_list", r"\b(down to speak|call list|before (?:she|he|they) (?:is|are) called|is called|about to speak|in the queue)\b"),
)
STOP = {"Tell", "Let", "Alert", "Notify", "Send", "Me", "I", "If", "When", "Whenever", "Any", "Anyone", "A", "An",
        "The", "Marx", "Please", "MP", "MPs", "Commons", "Lords", "House", "Parliament", "Minister", "Ministers",
        "Prime", "PMQs", "Slack", "Email", "Every", "Each", "Daily", "Straight", "Today", "Monday", "Tuesday",
        "Wednesday", "Thursday", "Friday", "Question", "Questions"}


def fallback(sentence: str) -> RuleProposal:
    """A crude reading without the model: cue words for triggers, capitalised phrases as names."""
    triggers = [t for t, rx in CUES if re.search(rx, sentence, re.I)]
    caps = [c.strip() for c in re.findall(r"(?:\b[A-Z][\w'&-]+(?:\s+(?:of|and|for|the)?\s*[A-Z][\w'&-]+)*)", sentence)]
    caps = [c for c in caps if c.split()[0] not in STOP and len(c) > 2]
    quoted = re.findall(r"[\"“']([^\"”']{3,60})[\"”']", sentence)
    about = re.findall(r"\b(?:on|about|regarding|mentions?|mentioning)\s+([a-z][a-z\s-]{2,40}?)(?=[,.;!?]|\s+(?:and|or|straight|now|in|by|from|at|please)\b|$)",
                       sentence, re.I)
    keywords = list(dict.fromkeys([q.strip() for q in quoted] + [a.strip() for a in about if a.strip().lower() not in ("it", "this", "that")]))
    people = [c for c in caps if len(c.split()) >= 2 and c not in keywords]
    orgs = [c for c in caps if len(c.split()) == 1 and c not in keywords]
    if not triggers:
        triggers = (["mention"] if keywords or orgs else []) + (["speaks"] if people else [])
    urgency = "digest" if re.search(r"\b(digest|summary|round-?up|daily|end of (?:the )?day|once a day)\b", sentence, re.I) else "now"
    name = (", ".join((people + orgs + keywords)[:2]) or "Alert")[:60]
    return RuleProposal(name=name, keywords=keywords[:6], organisations=orgs[:6], people=people[:6], topics=[],
                        triggers=triggers or ["mention"], urgency=urgency,
                        explanation="Read without the model: check the words and triggers before saving.")


def tidy(p: RuleProposal, sentence: str) -> Rule:
    triggers = [t for t in p.triggers if t in TRIGGERS]
    if not triggers:
        triggers = (["mention"] if (p.keywords or p.organisations or p.topics) else []) + (["speaks"] if p.people else [])
    # a word that is also a person's name belongs to people only
    names = {x.lower() for x in p.people}
    keywords = [k for k in p.keywords if k.lower() not in names]
    # recipients named in the sentence ("... to desk@example.org") become an email channel
    emails = list(dict.fromkeys(re.findall(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+", sentence)))
    channels = [{"kind": "email", "to": emails}] if emails else []
    keywords = [k for k in keywords if k not in emails]
    rule = Rule(name=p.name, sentence=sentence, keywords=keywords, organisations=p.organisations, people=p.people,
                topics=p.topics, triggers=triggers or ["mention"], include_partial=p.include_partial, urgency=p.urgency,
                channels=channels)
    return rule.normalise()


async def propose(sentence: str, llm: Llm | None = None) -> dict:
    """{rule: draft (not saved), explanation, source: mistral | fallback}"""
    sentence = re.sub(r"\s+", " ", sentence or "").strip()[:500]
    if not sentence:
        raise ValueError("write a sentence first")
    source = "mistral"
    try:
        proposal = await (llm or _mistral)(SYSTEM, f"Sentence: {sentence}", RuleProposal)
        if not isinstance(proposal, RuleProposal):
            proposal = RuleProposal.model_validate(proposal if isinstance(proposal, dict) else proposal.model_dump())
    except Exception as error:  # noqa: BLE001  the editor still opens, with a cruder draft
        log.warning("alerts: could not read the sentence with Mistral: %s", type(error).__name__)
        proposal, source = fallback(sentence), "fallback"
    rule = tidy(proposal, sentence)
    draft = rule.to_dict()
    for k in ("id", "created_at", "updated_at", "muted_until"):
        draft.pop(k, None)          # a draft is not a rule yet: saving it creates one
    return {"rule": draft, "explanation": proposal.explanation, "source": source}
