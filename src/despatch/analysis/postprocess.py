"""Post-proceso determinista (sin LLM): cita literal, t_audio y slugs de tema."""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from difflib import SequenceMatcher

from despatch.text import is_cjk, to_simplified

_QUOTE_MARKS = '"“”«»「」『』'
_KEEP_SYMBOLS = "£$€%₽¥￥"
_WORD = re.compile(r"[^\s\-–—]+")  # palabras; los guiones separan ("working-age" = "working age")


def _norm(word: str) -> str:
    return re.sub(r"[^\w£$€%₽¥￥]", "", word.lower())


def _simplified_index_map(text: str) -> tuple[str, list[int]]:
    simp = to_simplified(text)
    if len(simp) == len(text):
        return simp, list(range(len(text)))
    out_chars: list[str] = []
    idx_map: list[int] = []
    for orig_i, ch in enumerate(text):
        conv = to_simplified(ch)
        out_chars.append(conv)
        idx_map.extend([orig_i] * len(conv))
    return "".join(out_chars), idx_map


def _locate_cjk(text: str, quote: str, min_ratio: float) -> tuple[str, int] | None:
    simp_text, idx_map = _simplified_index_map(text)
    simp_quote = to_simplified(quote)

    i = simp_text.lower().find(simp_quote.lower())
    if i >= 0 and i + len(simp_quote) <= len(idx_map):
        start = idx_map[i]
        end = idx_map[i + len(simp_quote) - 1] + 1
        return text[start:end], start

    norm_chars: list[str] = []
    orig_indices: list[int] = []
    for k, ch in enumerate(simp_text):
        if ch.isalnum() or ch in _KEEP_SYMBOLS:
            norm_chars.append(ch.lower())
            orig_indices.append(idx_map[k])
    q_chars = [ch.lower() for ch in simp_quote if ch.isalnum() or ch in _KEEP_SYMBOLS]
    if not q_chars or not norm_chars:
        return None

    norm_str = "".join(norm_chars)
    q_str = "".join(q_chars)
    pos = norm_str.find(q_str)
    if pos >= 0:
        start = orig_indices[pos]
        end = orig_indices[pos + len(q_str) - 1] + 1
        return text[start:end], start

    m = len(q_str)
    best_ratio, best = 0.0, None
    sm = SequenceMatcher(None, q_str, "", autojunk=False)
    for size in sorted({max(1, m - 2), max(1, m - 1), m, m + 1, m + 2}):
        if size > len(norm_str):
            continue
        for s in range(0, len(norm_str) - size + 1):
            sm.set_seq2(norm_str[s:s + size])
            if sm.real_quick_ratio() <= best_ratio or sm.quick_ratio() <= best_ratio:
                continue
            r = sm.ratio()
            if r > best_ratio:
                best_ratio, best = r, (s, size)
    if best is None or best_ratio < min_ratio:
        return None
    s, size = best
    start = orig_indices[s]
    end = orig_indices[s + size - 1] + 1
    return text[start:end], start


def locate_quote(text: str, quote: str, min_ratio: float = 0.7) -> tuple[str, int] | None:
    """Devuelve (fragmento literal del turno, offset) para la cita del LLM.

    Si el modelo la copió exacta, se usa tal cual. Si la retocó (mayúsculas,
    puntuación, una palabra cambiada, o variante Tradicional/Simplificado en chino),
    se busca la ventana más parecida del turno y se devuelve siempre el texto ORIGINAL
    de `text`, para que el dashboard pueda resaltarlo. None si no se parece a nada.
    """
    quote = quote.strip().strip(_QUOTE_MARKS).strip()
    if not quote:
        return None
    i = text.lower().find(quote.lower())
    if i >= 0:
        return text[i:i + len(quote)], i

    if is_cjk(text) or is_cjk(quote):
        found = _locate_cjk(text, quote, min_ratio)
        if found is not None:
            return found

    words = [(m.start(), m.end()) for m in _WORD.finditer(text)]
    tw = [_norm(text[s:e]) for s, e in words]
    qw = [_norm(m.group()) for m in _WORD.finditer(quote)]
    n = len(qw)
    if not n or not words:
        return None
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
    """Stable ASCII slug matching graph/models.py:44-52.

    Accents fold to ASCII ('Santé' -> 'sante'); non-Latin labels (Russian, Chinese, etc.)
    get a deterministic hash-based slug instead of colliding on 'other'.
    """
    folded = unicodedata.normalize("NFKD", value).encode("ascii", "ignore").decode()
    s = re.sub(r"[^a-z0-9]+", "-", folded.lower()).strip("-")
    if s:
        return s
    raw = " ".join(to_simplified(value).lower().split())
    if not raw:
        return "other"
    digest = hashlib.sha1(json.dumps(raw, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:10]
    return f"u-{digest}"
