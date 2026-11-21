"""Session taxonomy: the application, not the model, owns topic and subtopic IDs.

A proposal names an existing ID or a new label. New labels are cleaned, checked,
matched against existing labels (so a paraphrase reuses a category) and capped;
the canonical key is always the slug of the first accepted label.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from .models import looks_neutral, slug
from .summarizers import GENERAL_LABEL, OTHER_LABEL

OTHER_TOPICS_LABEL = "Other topics"
_STOP = {"and", "or", "of", "the", "a", "an", "on", "for", "in", "to", "with", "about"}


def _tokens(label: str) -> set[str]:
    return {w for w in slug(label).split("-") if w and w not in _STOP}


def _similar(a: str, b: str) -> bool:
    ta, tb = _tokens(a), _tokens(b)
    return bool(ta and tb) and (ta == tb or len(ta & tb) / len(ta | tb) >= 0.6)


def _clean(label: str | None, max_words: int) -> str | None:
    label = " ".join((label or "").split()).strip(" .:;-")
    if not label or len(label) > 60 or len(label.split()) > max_words or not looks_neutral(label):
        return None
    return label[0].upper() + label[1:]


@dataclass
class Taxonomy:
    max_topics: int = 12
    max_subtopics: int = 8
    topics: dict[str, str] = field(default_factory=dict)                    # key -> label
    subtopics: dict[str, dict[str, str]] = field(default_factory=dict)      # topic key -> {key: label}

    def as_payload(self) -> list[dict]:
        return [{"id": t, "label": label,
                 "subtopics": [{"id": k, "label": v} for k, v in sorted(self.subtopics.get(t, {}).items())]}
                for t, label in sorted(self.topics.items())]

    def topic(self, topic_id: str | None, new_label: str | None) -> tuple[str, str]:
        if topic_id and topic_id in self.topics:
            return topic_id, self.topics[topic_id]
        # An unknown ID is not a label: without a valid new label it goes to "Other topics".
        label = _clean(new_label, 4) or OTHER_TOPICS_LABEL
        key = slug(label)
        if key in self.topics:
            return key, self.topics[key]
        for k, existing in sorted(self.topics.items()):
            if _similar(label, existing):
                return k, existing
        if len([k for k in self.topics if k != slug(OTHER_TOPICS_LABEL)]) >= self.max_topics:
            label, key = OTHER_TOPICS_LABEL, slug(OTHER_TOPICS_LABEL)
        self.topics.setdefault(key, label)
        return key, self.topics[key]

    def subtopic(self, topic_key: str, sub_id: str | None, new_label: str | None) -> tuple[str, str]:
        subs = self.subtopics.setdefault(topic_key, {})
        if sub_id and sub_id in subs:
            return sub_id, subs[sub_id]
        label = _clean(new_label, 8) or GENERAL_LABEL
        key = slug(label)
        if key in subs:
            return key, subs[key]
        for k, existing in sorted(subs.items()):
            if _similar(label, existing):
                return k, existing
        fixed = {slug(GENERAL_LABEL), slug(OTHER_LABEL)}
        if key not in fixed and len([k for k in subs if k not in fixed]) >= self.max_subtopics:
            label, key = OTHER_LABEL, slug(OTHER_LABEL)
        subs.setdefault(key, label)
        return key, subs[key]
