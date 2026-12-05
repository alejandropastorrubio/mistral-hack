"""Per-session translation glossary built from `SessionConfig`."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from despatch.live.sessions import SessionConfig


@dataclass(frozen=True)
class SessionGlossary:
    """Consistent names, parties, institutions and domain terms for one sitting."""

    session_id: str
    source_language: str
    participants: tuple[dict[str, str], ...] = ()
    parties: tuple[str, ...] = ()
    institutions: tuple[str, ...] = ()
    terms: tuple[str, ...] = ()
    explicit_map: dict[str, str] = field(default_factory=dict)

    def format_for_prompt(self, target_lang: str = "en", *, text: str | None = None) -> str:
        """Render a concise glossary block for the translator prompt."""
        text = text.casefold() if text is not None else None

        def mentioned(term: str) -> bool:
            return bool(term) and (text is None or term.casefold() in text)

        lines: list[str] = []
        participants = [p for p in self.participants
                        if any(mentioned(p.get(k, "")) for k in ("name", "display_name", "surname"))]
        if participants:
            lines.append("Participants (use consistent names/surnames):")
            for p in participants:
                parts = [p["display_name"]]
                if p.get("name") and p["name"] != p["display_name"]:
                    parts.append(f"full: {p['name']}")
                if p.get("surname"):
                    parts.append(f"surname: {p['surname']}")
                if p.get("party"):
                    parts.append(f"party: {p['party']}")
                lines.append("  - " + " | ".join(parts))
        for label, entries in (("Parties / factions", self.parties), ("Institutions / chamber", self.institutions),
                               ("Domain terms / topics", self.terms)):
            present = [term for term in entries if mentioned(term)]
            if present:
                lines.append(label + ": " + ", ".join(present))
        # Preferred names may appear in an abbreviated or inflected form in the text.
        if self.explicit_map:
            lines.append(f"Preferred {target_lang} translations:")
            for src, dst in self.explicit_map.items():
                lines.append(f"  - {src} -> {dst}")
        return "\n".join(lines)


def build_glossary(
    cfg: "SessionConfig | None",
    *,
    explicit_map: dict[str, str] | None = None,
) -> SessionGlossary:
    """Build a deterministic per-session glossary from a `SessionConfig`."""
    if cfg is None:
        return SessionGlossary(
            session_id="",
            source_language="en",
            explicit_map=dict(explicit_map or {}),
        )

    participants: list[dict[str, str]] = []
    seen_names: set[str] = set()
    parties_seen: list[str] = []

    def _add_party(party: str | None) -> None:
        p = str(party or "").strip()
        if p and p not in parties_seen:
            parties_seen.append(p)

    for gp in cfg.government_parties:
        _add_party(gp)

    for p in cfg.participants:
        if not isinstance(p, dict):
            continue
        name = str(p.get("name") or "").strip()
        if not name or name in seen_names:
            continue
        seen_names.add(name)
        display_name = str(p.get("display_name") or name).strip()
        surname = str(p.get("surname") or "").strip()
        party = str(p.get("party") or cfg.participant_parties.get(name) or "").strip()
        _add_party(party)
        entry = {"name": name, "display_name": display_name}
        if surname:
            entry["surname"] = surname
        if party:
            entry["party"] = party
        participants.append(entry)

    for name, party in cfg.participant_parties.items():
        _add_party(party)
        n = str(name).strip()
        if n and n not in seen_names:
            seen_names.add(n)
            entry = {"name": n, "display_name": n}
            if party:
                entry["party"] = str(party).strip()
            participants.append(entry)

    for name in cfg.voice_refs:
        n = str(name).strip()
        if n and n not in seen_names:
            seen_names.add(n)
            participants.append({"name": n, "display_name": n})

    chair = str(cfg.chair or "").strip()
    if chair and chair not in seen_names:
        seen_names.add(chair)
        participants.append({"name": chair, "display_name": chair})

    institutions: list[str] = []
    if cfg.house:
        for part in str(cfg.house).split("·"):
            part = part.strip()
            if part and part not in institutions:
                institutions.append(part)

    # Collect terms from context_bias and topic labels, excluding already-listed names/parties.
    known_lower = {n.lower() for n in seen_names} | {p.lower() for p in parties_seen}
    for p in participants:
        if p.get("surname"):
            known_lower.add(p["surname"].lower())
        if p.get("display_name"):
            known_lower.add(p["display_name"].lower())

    terms: list[str] = []
    terms_lower: set[str] = set()
    for raw in list(cfg.context_bias) + [label for _, label in cfg.topics]:
        t = str(raw or "").strip()
        if not t:
            continue
        tl = t.lower()
        if tl in known_lower or tl in terms_lower:
            continue
        terms_lower.add(tl)
        terms.append(t)

    return SessionGlossary(
        session_id=cfg.id,
        source_language=cfg.source_language,
        participants=tuple(participants),
        parties=tuple(parties_seen),
        institutions=tuple(institutions),
        terms=tuple(terms),
        explicit_map={**cfg.translation_glossary, **(explicit_map or {})},
    )
