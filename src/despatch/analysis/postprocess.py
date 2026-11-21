"""Post-proceso determinista (sin LLM): cita literal, t_audio y slugs de tema."""

from __future__ import annotations

import re
from difflib import SequenceMatcher

_WORD = re.compile(r"[^\s\-–—]+")  # palabras; los guiones separan ("working-age" = "working age")


def _norm(word: str) -> str:
    return re.sub(r"[^\w£$€%]", "", word.lower())


def locate_quote(text: str, quote: str, min_ratio: float = 0.7) -> tuple[str, int] | None:
    """Devuelve (fragmento literal del turno, offset) para la cita del LLM.

    Si el modelo la copió exacta, se usa tal cual. Si la retocó (mayúsculas,
    puntuación, una palabra cambiada), se busca la ventana de palabras más
    parecida del turno y se devuelve el texto ORIGINAL, para que el dashboard
    pueda resaltarlo. None si no se parece a nada.
    """
    quote = quote.strip().strip('"“”')
    if not quote:
        return None
    i = text.lower().find(quote.lower())
    if i >= 0:
        return text[i:i + len(quote)], i

    words = [(m.start(), m.end()) for m in _WORD.finditer(text)]
    tw = [_norm(text[s:e]) for s, e in words]
    qw = [_norm(m.group()) for m in _WORD.finditer(quote)]
    n = len(qw)
    best_ratio, best = 0.0, None
    for size in sorted({max(1, n - 2), max(1, n - 1), n, n + 1, n + 2}):
        for s in range(0, len(words) - size + 1):
            r = SequenceMatcher(None, qw, tw[s:s + size], autojunk=False).ratio()
            if r > best_ratio:
                best_ratio, best = r, (s, size)
    if best is None or best_ratio < min_ratio:
        return None
    s, size = best
    start, end = words[s][0], words[s + size - 1][1]
    return text[start:end], start


def estimate_t_audio(turn: dict, offset: int) -> float:
    """Interpola el segundo del audio según la posición de la cita en el turno."""
    text_len = max(1, len(turn["text"]))
    t0, t1 = float(turn["t_start"]), float(turn["t_end"])
    return round(t0 + (offset / text_len) * (t1 - t0), 1)


# Verbos que ponen en duda lo dicho. El prompt ya los prohíbe; si aun así salen al
# principio del argument, se cambian por "Asserted", que vale tanto con frase ("…the plan
# failed") como con sustantivo ("…widespread support"); "Admitted to…" se deja, quedaría mal.
_DOUBT_VERB = re.compile(r"^(claimed|alleged|admitted)\b(?!\s+to\b)\s*", re.IGNORECASE)


def neutral_argument(argument: str) -> str:
    """'Claimed the plan failed.' -> 'Asserted the plan failed.'"""
    return _DOUBT_VERB.sub("Asserted ", argument.strip(), count=1)


def slugify(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-") or "other"
