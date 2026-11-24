"""Session taxonomy: the application, not the model, owns topic and subtopic IDs.

Policy
- A proposal names an existing ID or a new label. Existing IDs are only trusted
  if they exist (subtopic IDs only within the chosen topic: one parent, no cycles).
- New labels are cleaned and rejected if they are catch-alls ("Government policy"),
  name a party/person/position, or fail the neutrality heuristic. A missing or
  rejected topic goes to the honest holding group "Unsorted speech" (unclassified),
  never to a substantive category.
- A new label matching an existing label or alias within the same parent reuses that
  entry and is recorded as an alias. Matching compares the DISTINCTIVE words (the
  referent: "Warm Homes", "affordable homes") and the GENERIC words (the aspect:
  "funding", "delivery") separately, so "Affordable homes programme funding" and
  "Social homes programme funding" never merge on their shared generic words.
- A subtopic label made only of generic words ("Funding") is prefixed with the
  referent the speaker named ("Warm Homes Plan funding"), so two programmes cannot
  share one generic subtopic. Without a named referent it stays generic.
- Caps: beyond `max_topics` new subjects go to "Other topics"; beyond `max_subtopics`
  per topic to "Other discussion". Caps never drop source content.
- Canonical key = slug of the first accepted label. Keys never change and are
  never deleted, so a later relabel cannot move IDs.
- Commits are synchronous (no await), so concurrent extraction results are
  reconciled against the current registry, not against their stale snapshot.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from .embeddings import LabelEmbedder, best_match
from .salience import procedural_slug
from .models import SUGGESTED_TOPICS, looks_neutral, slug
from .summarizers import GENERAL_LABEL, OTHER_LABEL

_SUGGESTED = {t.lower(): t for t in SUGGESTED_TOPICS}

UNSORTED_LABEL = "Unsorted speech"
OTHER_TOPICS_LABEL = "Other topics"
UNSORTED, OTHER_TOPICS = slug(UNSORTED_LABEL), slug(OTHER_TOPICS_LABEL)
GENERAL, OTHER_SUB = slug(GENERAL_LABEL), slug(OTHER_LABEL)
_STOP = {"and", "or", "of", "the", "a", "an", "on", "for", "in", "to", "with", "about"}
GENERIC = {"funding", "fund", "funds", "cost", "costs", "spending", "spend", "budget", "budgets",
           "plan", "plans", "policy", "policies", "programme", "programmes", "program", "scheme",
           "schemes", "project", "projects", "delivery", "timeline", "timetable", "timing",
           "question", "questions", "issue", "issues", "proposal", "proposals", "reform", "reforms",
           "review", "update", "progress", "investment", "money", "finance", "financing", "target",
           "targets", "impact", "implementation", "rollout", "strategy", "measures", "plan"}
_BROAD = {"government policy", "government", "policy", "politics", "general", "general discussion",
          "other", "misc", "miscellaneous", "various", "debate", "questions", "pmqs",
          "prime minister's questions", "prime ministers questions", "parliament", "house of commons"}
# Political sides in a GENERATED label (never applied to source text or speaker fields).
# Precise on purpose: "labour market", "welfare reform", "green belt" and "independent review"
# are subjects, and were wrongly rejected by the bare-word list this replaces.
_SIDE = re.compile(
    r"\b(?:(?<!child )(?<!forced )(?<!bonded )labour(?!\s+(?:markets?|force|shortages?|supply|costs?|"
    r"exploitation|mobility|productivity|rights)\b)|conservatives?|tory|tories|lib ?dems?|"
    r"liberal democrats?|snp|scottish national|reform uk|green party|greens|plaid(?: cymru)?|dup|"
    r"sinn f[eé]in|opposition|independents)(?:\s+part(?:y|ies))?(?:['’]s)?\b", re.IGNORECASE)
_EDGE = {"to", "on", "of", "the", "and", "for", "about", "position", "positions", "view", "views"}
_TITLES = {"mr", "mrs", "ms", "miss", "dr", "sir", "dame", "lord", "lady", "rt", "hon", "the",
           "unknown", "speaker", "madam", "deputy", "minister", "prime", "secretary"}


def _tokens(label: str) -> set[str]:
    return {w for w in slug(label).split("-") if w and w not in _STOP}


def _jaccard(x: set[str], y: set[str]) -> float:
    return len(x & y) / len(x | y) if x | y else 1.0


def _similar(a: str, b: str) -> bool:
    """Same subject: distinctive words overlap >= 0.6 AND generic (aspect) words >= 0.5."""
    ta, tb = _tokens(a), _tokens(b)
    if not ta or not tb:
        return False
    da, db = ta - GENERIC, tb - GENERIC
    if not da and not db:
        return ta == tb                       # both purely generic: only an exact match
    if not da or not db:
        return False
    return _jaccard(da, db) >= 0.6 and _jaccard(ta & GENERIC, tb & GENERIC) >= 0.5


def is_generic(label: str) -> bool:
    toks = _tokens(label)
    return bool(toks) and toks <= GENERIC


def subject_of(label: str | None) -> str | None:
    """The subject of a generated label with any political side removed, so the point is
    filed by what it is about rather than dropped: "Opposition to welfare cuts" -> "welfare
    cuts", "Conservative Party position on EU trade deal" -> "EU trade deal". None when only
    the side was specific ("Labour plans"). A label naming no side is returned unchanged."""
    text = " ".join((label or "").split()).strip(" .:;-")
    if not _SIDE.search(text):
        return text or None
    words = _SIDE.sub(" ", text).split()
    while words and words[0].lower() in _EDGE:
        words.pop(0)
    while words and words[-1].lower() in _EDGE:
        words.pop()
    rest = " ".join(words).strip(" .:;-,")
    return rest[0].upper() + rest[1:] if rest and not is_generic(rest) else None


_SLUG_ID = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+){0,5}")


def id_as_label(candidate: str | None) -> str | None:
    """An unknown ID that is a clean slug ("health", "gp-appointments") is read as a proposed
    label; anything else ("topic:injected/../x") is not trusted at all."""
    if candidate and _SLUG_ID.fullmatch(candidate):
        # Two-letter words in a slug are almost always acronyms (gp, uk, eu).
        return " ".join(w.upper() if len(w) == 2 else w for w in candidate.split("-"))
    return None


def name_tokens(*names: str | None) -> set[str]:
    """Words of the speaker's name that must not appear in a category label."""
    return {w for n in names if n for w in slug(n).split("-") if len(w) >= 3 and w not in _TITLES}


@dataclass
class Taxonomy:
    max_topics: int = 20
    max_subtopics: int = 12
    topics: dict[str, str] = field(default_factory=dict)                    # key -> label
    subtopics: dict[str, dict[str, str]] = field(default_factory=dict)      # topic -> {key: label}
    aliases: dict[tuple[str, str], str] = field(default_factory=dict)       # (topic or "", alias slug) -> key
    examples: dict[tuple[str, str], list[str]] = field(default_factory=dict)  # (topic, sub) -> evidence
    # Optional second matcher for subtopic names (embeddings.py); vectors are prefetched.
    embedder: LabelEmbedder | None = None
    embed_merges: list[dict] = field(default_factory=list)   # diagnostics: merges only embeddings found

    # ------------------------------------------------------------------ for the model

    def as_payload(self, in_use: set[tuple[str, str]] | None = None) -> list[dict]:
        """Candidate categories with representative excerpts (only those with active content).
        Holding groups ("Unsorted speech", "Other topics", "General discussion", "Other
        discussion") are never offered: offered, the model filed new subjects into them by ID
        (as placement did before 21 Nov), which skipped the paraphrase and cap logic."""
        out = []
        for t, label in sorted(self.topics.items()):
            if t in (UNSORTED, OTHER_TOPICS):
                continue
            active = [(k, v) for k, v in sorted(self.subtopics.get(t, {}).items())
                      if in_use is None or (t, k) in in_use]
            if active:
                out.append({"id": t, "label": label,
                            "subtopics": [{"id": k, "label": v, "examples": self.examples.get((t, k), [])[:2]}
                                          for k, v in active if k not in (GENERAL, OTHER_SUB)]})
        return out

    def note_example(self, topic: str, sub: str, evidence: str) -> None:
        ex = self.examples.setdefault((topic, sub), [])
        if evidence not in ex and len(ex) < 2:
            ex.append(evidence[:200])

    # ------------------------------------------------------------------ reconciliation

    def _clean(self, label: str | None, max_words: int, forbidden: set[str]) -> str | None:
        label = subject_of(label) or ""
        if not label or len(label) > 60 or len(label.split()) > max_words:
            return None
        if label.lower() in _BROAD or not looks_neutral(label):
            return None
        if procedural_slug(label):
            return None  # never a "Thanks" / "Procedure" / "Questions" branch for routine speech
        if forbidden & set(slug(label).split("-")):
            return None  # names the speaker: labels describe subject matter, not people
        return label[0].upper() + label[1:]

    def topic(self, topic_id: str | None, new_label: str | None,
              forbidden: set[str] = frozenset()) -> tuple[str, str]:
        if topic_id and topic_id in self.topics:
            return topic_id, self.topics[topic_id]
        # A suggested area name sent as an ID (the model treated the suggestion as an
        # existing topic) is read as that label; any other unknown ID stays untrusted.
        label = (self._clean(new_label, 4, forbidden)
                 or self._clean(_SUGGESTED.get(" ".join((topic_id or "").split()).lower()), 4, forbidden)
                 or self._clean(id_as_label(topic_id), 4, forbidden))
        if label is None:  # missing, malformed ID only, catch-all or not neutral
            self.topics.setdefault(UNSORTED, UNSORTED_LABEL)
            return UNSORTED, UNSORTED_LABEL
        key = slug(label)
        if key in self.topics:
            return key, self.topics[key]
        if ("", key) in self.aliases:
            k = self.aliases[("", key)]
            return k, self.topics[k]
        for k, existing in sorted(self.topics.items()):
            if k not in (UNSORTED, OTHER_TOPICS) and _similar(label, existing):
                self.aliases[("", key)] = k
                return k, existing
        substantive = [k for k in self.topics if k not in (UNSORTED, OTHER_TOPICS)]
        if len(substantive) >= self.max_topics:
            self.topics.setdefault(OTHER_TOPICS, OTHER_TOPICS_LABEL)
            return OTHER_TOPICS, OTHER_TOPICS_LABEL
        self.topics[key] = label
        return key, label

    def subtopic(self, topic_key: str, sub_id: str | None, new_label: str | None,
                 forbidden: set[str] = frozenset(), referent: str | None = None) -> tuple[str, str]:
        subs = self.subtopics.setdefault(topic_key, {})
        if sub_id and sub_id in subs:   # only IDs under this parent are valid
            return sub_id, subs[sub_id]
        label = self._clean(new_label, 8, forbidden) or self._clean(id_as_label(sub_id), 8, forbidden)
        ref = self._clean(referent, 6, forbidden) if referent else None
        if label and ref and is_generic(label):
            label = self._clean(f"{ref} {label.lower()}", 10, forbidden) or label
        if label is None or topic_key == UNSORTED:
            subs.setdefault(GENERAL, GENERAL_LABEL)
            return GENERAL, subs[GENERAL]
        key = slug(label)
        if key in subs:
            return key, subs[key]
        if (topic_key, key) in self.aliases:
            k = self.aliases[(topic_key, key)]
            return k, subs[k]
        for k, existing in sorted(subs.items()):
            if k not in (GENERAL, OTHER_SUB) and _similar(label, existing):
                self.aliases[(topic_key, key)] = k
                return k, existing
        # Paraphrases the word rule misses ("Farm funding" / "Farm support"); before the cap,
        # so a paraphrase never overflows into "Other discussion".
        match = best_match(self.embedder, label, {k: v for k, v in subs.items() if k not in (GENERAL, OTHER_SUB)})
        if match is not None:
            k, sim = match
            self.aliases[(topic_key, key)] = k
            self.embed_merges.append({"topic": topic_key, "label": label, "into": subs[k], "similarity": round(sim, 3)})
            return k, subs[k]
        if len([k for k in subs if k not in (GENERAL, OTHER_SUB)]) >= self.max_subtopics:
            subs.setdefault(OTHER_SUB, OTHER_LABEL)
            return OTHER_SUB, subs[OTHER_SUB]
        subs[key] = label
        return key, label
