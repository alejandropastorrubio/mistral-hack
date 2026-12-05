"""Input model (README §3 `claim`), identities and small helpers for the live graph.

ID encoding (collision-safe): every free-form component (`topic_id`, `turn_id`,
claim ID) is percent-encoded with `urllib.parse.quote(value, safe="")`, so it can
never contain `/` or `:`. Subtopic keys and name keys are slugs (`[a-z0-9-]`).
Fixed prefixes keep the speaker key namespaces apart:

    speaker key   <member_id>            digits only, known member
                  unknown-turn-<turn>    one provisional identity per intervention
                  unknown-claim-<claim>  provisional, when no turn_id was supplied
                  name-<slug>            named non-member speaker, e.g. name-mr-speaker
    topic         topic:<topic>
    subtopic      subtopic:<topic>/<subtopic key>
    MP card       mp:<topic>/<subtopic key>/<speaker key>
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import unicodedata
from dataclasses import dataclass, field
from urllib.parse import quote

from pydantic import BaseModel, ConfigDict, Field

PHOTO_URL = "https://members-api.parliament.uk/api/Members/{member_id}/Thumbnail"
MAX_BULLETS = 4

# Broad policy areas suggested to the extractor as NEW topic labels (department-sized, so
# narrower subjects become subtopics and the topic cap is not filled by near-duplicates).
# Suggestions only: no topic exists until a contribution creates it.
SUGGESTED_TOPICS = ("Economy", "Work and welfare", "Health", "Social care", "Education", "Housing",
                    "Transport", "Energy", "Environment", "Agriculture", "Defence", "Foreign affairs",
                    "Trade", "Policing and crime", "Justice", "Immigration", "Science and technology",
                    "Culture and sport", "Local government", "Devolution")


def q(value: str) -> str:
    return quote(str(value), safe="")


def slug(text: str) -> str:
    """ASCII slug. Accents are folded ("Santé" -> "sante"); a label with no ASCII letters
    gets a stable hash-based key instead of colliding with every other such label."""
    folded = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    s = re.sub(r"[^a-z0-9]+", "-", folded.lower()).strip("-")
    if s:
        return s
    raw = " ".join(text.lower().split())
    return f"u-{fingerprint(raw)[:10]}" if raw else "untitled"


def redact(message: str) -> str:
    """Remove the API key from a log line if an error message ever echoes it."""
    key = os.getenv("MISTRAL_API_KEY") or ""
    return message.replace(key, "***") if len(key) >= 8 else message


def fingerprint(value) -> str:
    raw = json.dumps(value, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha1(raw.encode()).hexdigest()[:12]


def topic_node_id(topic_id: str) -> str:
    return f"topic:{q(topic_id)}"


def subtopic_node_id(topic_id: str, sub_key: str) -> str:
    return f"subtopic:{q(topic_id)}/{sub_key}"


def mp_node_id(topic_id: str, sub_key: str, speaker_key: str) -> str:
    return f"mp:{q(topic_id)}/{sub_key}/{speaker_key}"


class Claim(BaseModel):
    """A `claim` event as defined in README §3. Extra keys are kept but ignored.

    The live view uses the claim only as source material for neutral summaries.
    `stance`, `check`, `checkable` and `responds_to_turn` are stored for compatibility
    and never used for grouping, summaries, styling or badges.
    """

    model_config = ConfigDict(extra="allow")

    type: str = "claim"
    id: str = Field(min_length=1)
    session: str = Field(min_length=1)
    turn_id: str | None = None
    speaker: str | None = None
    member_id: int | None = None
    party: str | None = None
    topic: str = Field(min_length=1)
    topic_id: str = Field(min_length=1)
    argument: str = Field(min_length=1)
    quote: str | None = None
    stance: str | None = None
    numbers: list[str] = Field(default_factory=list)
    t_audio: float
    argument_en: str | None = None
    topic_en: str | None = None

    def project_english(self) -> "Claim":
        """For non-English claims carrying an English graph projection, use `argument_en` and
        `topic_en` while keeping `topic_id` and verbatim `quote` untouched."""
        updates: dict[str, str] = {}
        arg_en = (self.argument_en or "").strip()
        topic_en = (self.topic_en or "").strip()
        if arg_en and arg_en != self.argument:
            updates["argument"] = arg_en
        if topic_en and topic_en != self.topic:
            updates["topic"] = topic_en
        return self.model_copy(update=updates) if updates else self

    def content_key(self) -> str:
        """What was said and where it belongs: a change means the claim is placed again."""
        return fingerprint([self.topic_id, self.argument, self.quote, self.numbers])

    def live_key(self) -> str:
        """Every field the live view depends on (content plus attribution and timing).

        Deliberately excludes `stance`, `check`, `checkable`, `responds_to_turn`: a change
        to those alone produces no live patch and no model job.
        """
        return fingerprint([self.content_key(), self.turn_id, self.speaker, self.member_id,
                            self.party, self.topic, self.t_audio])


@dataclass(frozen=True)
class Speaker:
    key: str
    label: str
    party: str | None
    member_id: int | None

    @property
    def speaker_id(self) -> str:
        return f"speaker:{self.key}"

    @property
    def photo(self) -> str | None:
        return PHOTO_URL.format(member_id=self.member_id) if self.member_id is not None else None


def speaker_of(claim: Claim) -> Speaker:
    """Canonical speaker identity for a claim (see module docstring for the key forms).

    Diarization labels such as `Unknown (speaker_4)` are not stable across backbench
    MPs (TECH.md §2), so each unknown intervention is its own provisional identity and
    its party is shown as unknown (null) rather than inferred.
    """
    if claim.member_id is not None:
        return Speaker(str(claim.member_id), claim.speaker or f"Member {claim.member_id}",
                       claim.party, claim.member_id)
    name = (claim.speaker or "").strip()
    if not name or name.lower().startswith(("unknown", "unidentified")) or re.fullmatch(r"speaker_\d+", name, re.I):
        key = (f"unknown-turn-{q(claim.turn_id)}" if claim.turn_id
               else f"unknown-claim-{q(claim.id)}")
        return Speaker(key, "Unknown speaker", None, None)
    return Speaker(f"name-{slug(name)}", name, claim.party, None)


@dataclass
class Statement:
    """One claim as a summarizer sees it. Contains no stance, check or relation data."""
    claim_id: str
    argument: str
    quote: str | None
    t_audio: float

    @classmethod
    def of(cls, claim: Claim) -> "Statement":
        return cls(claim.id, claim.argument, claim.quote, claim.t_audio)

    def as_dict(self) -> dict:
        return {"claim_id": self.claim_id, "argument": self.argument,
                "quote": self.quote, "t_audio": self.t_audio}


@dataclass
class Bullet:
    text: str
    source_claim_ids: list[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        return {"text": self.text, "source_claim_ids": list(self.source_claim_ids)}


# Heuristic check on *generated* text only. Structural exclusion (no stance fields,
# no relation edges, no political pipeline) is the real guarantee; this list only
# catches common slips in model output, which then falls back to source-based
# bullets. It is never applied to censor an original quotation.
_NON_NEUTRAL = re.compile(
    r"\b(attack(s|ed|ing)?|rebut\w*|refut\w*|contradict\w*|counter(ed|s|ing)|"
    r"defend(s|ed|ing)?|slam(s|med|ming)?|hits? back|disagree\w*|"
    r"oppos(e|es|ed|ing)|in favou?r of|voted (for|against)|lied|lying|misleading)\b",
    re.IGNORECASE,
)


def looks_neutral(text: str) -> bool:
    return _NON_NEUTRAL.search(text) is None
