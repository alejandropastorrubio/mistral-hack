"""Where the sitting happens and in what language: the context every analysis prompt receives.

The prompts used to assume the UK House of Commons in English. They now receive a short,
neutral description of the forum (who chairs, how questions work, what ritual looks like) and
the language to write in. Nothing here is about a particular government or sitting: only the
procedure of the kind of forum, picked from the house name.

    ctx = house_context_for(cfg)          # cfg: live.sessions.SessionConfig (duck-typed)
    ctx.language                          # "Spanish"
    ctx.prompt_block()                    # text for the system prompt
"""

from __future__ import annotations

import re
from dataclasses import dataclass

LANGUAGES = {
    "en": "English", "es": "Spanish", "fr": "French", "de": "German", "it": "Italian",
    "pt": "Portuguese", "ca": "Catalan", "eu": "Basque", "gl": "Galician", "nl": "Dutch",
    "cy": "Welsh", "ga": "Irish", "pl": "Polish", "sv": "Swedish", "da": "Danish",
}


def language_name(value: str | None, default: str = "English") -> str:
    """'es' / 'es-ES' / 'Spanish' -> 'Spanish'. Unknown codes fall back to `default`."""
    if not value:
        return default
    v = value.strip()
    code = v.split("-")[0].split("_")[0].lower()
    if code in LANGUAGES:
        return LANGUAGES[code]
    if v.lower() in {n.lower() for n in LANGUAGES.values()}:
        return v[:1].upper() + v[1:].lower()
    return default


# Procedure notes per kind of forum. Neutral and short: what a model needs to tell ritual from
# substance, a question from a speech, and the chair from a participant.
_PROCEDURE = {
    "commons": (
        "UK House of Commons chamber. The Speaker (or a Deputy Speaker) chairs and is neutral; "
        "\"Order\" from the chair is procedure. Members address each other in the third person "
        "(\"the right hon. Member\", \"my hon. Friend\"). At question time a Member asks and a "
        "Minister answers; at Prime Minister's Questions the opening \"If he will list his official "
        "engagements\" is ritual and the real question follows. Topical and supplementary questions "
        "come one after another. In debates a Member may \"give way\" to an intervention. A Member "
        "may raise a point of order with the chair."),
    "lords": (
        "UK House of Lords chamber. The Lord Speaker or a deputy chairs but the House largely "
        "self-regulates. Oral questions are tabled (\"To ask His Majesty's Government ...\"); the "
        "asker then says \"I beg leave to ask the Question standing in my name\", a Minister answers, "
        "and other peers ask supplementary questions, each answered by the Minister. Peers say \"My "
        "Lords\" and refer to \"the noble Lord / noble Baroness\"."),
    "committee": (
        "A parliamentary committee (select committee, public bill committee, grand committee or "
        "Westminster Hall). A chair runs the proceedings; in evidence sessions the chair and members "
        "question witnesses, who answer. In bill committees members move amendments and the Minister "
        "responds, often answering questions put several speeches earlier."),
    "congreso": (
        "Spanish Congreso de los Diputados or Senado. The Presidenta/Presidente chairs; \"Silencio\", "
        "\"Orden\", \"Señorías\" from the chair are procedure. In the control session (sesión de "
        "control) a deputy or senator asks the Government a question and a minister answers, with "
        "reply and rejoinder (réplica, dúplica) under a strict time limit. Speakers may ask for the "
        "floor \"por alusiones\" or raise \"una cuestión de orden\"."),
    "debate": (
        "A moderated political debate (television, radio or a public event), not a parliament. A "
        "moderator asks the questions and keeps time; the candidates answer and may interrupt each "
        "other. The moderator is neutral and takes no position."),
    "other": (
        "A political forum. One person may chair or moderate; others ask, answer and argue."),
}


@dataclass(frozen=True)
class HouseContext:
    house: str            # as configured, e.g. "House of Commons"
    language: str         # language name to write in, e.g. "English"
    kind: str             # commons | lords | committee | congreso | debate | other
    chair: str | None = None
    business: str | None = None   # current agenda item, if known

    @property
    def procedure(self) -> str:
        return _PROCEDURE.get(self.kind, _PROCEDURE["other"])

    def prompt_block(self) -> str:
        lines = [f"Forum: {self.house or 'unspecified'}.", self.procedure]
        if self.chair:
            lines.append(f"Chair or moderator today: {self.chair}.")
        if self.business:
            lines.append(f"Current business: {self.business}.")
        lines.append(f"Write every free-text field in {self.language}. Quotes stay verbatim in the "
                     "language they were spoken.")
        return " ".join(lines)

    def with_business(self, business: str | None) -> "HouseContext":
        return HouseContext(self.house, self.language, self.kind, self.chair, business)


def forum_kind(house: str, *, mic: bool = False) -> str:
    h = (house or "").lower()
    broadcast = re.search(r"\b(debate|televisi[oó]n|tv|radio|hustings|cara a cara)\b", h)
    if mic or (broadcast and not re.search(r"\b(house of|congreso|senado|parliament)\b", h)):
        return "debate"
    if re.search(r"committee|comisi[oó]n|westminster hall|grand committee", h):
        return "committee"
    if "lords" in h:
        return "lords"
    if "commons" in h:
        return "commons"
    if re.search(r"congreso|senado|cortes|diputados|parlament", h):
        return "congreso"
    return "other"


def house_context(house: str, audio_language: str | None = "en", *, chair: str | None = None,
                  mic: bool = False, business: str | None = None) -> HouseContext:
    return HouseContext(house=house or "", language=language_name(audio_language),
                        kind=forum_kind(house, mic=mic), chair=chair or None, business=business)


def house_context_for(cfg) -> HouseContext:
    """From a live SessionConfig (or anything with .house, .audio_language, .chair, .mic)."""
    return house_context(getattr(cfg, "house", ""), getattr(cfg, "audio_language", "en"),
                         chair=getattr(cfg, "chair", None), mic=bool(getattr(cfg, "mic", False)))
