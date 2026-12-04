"""Script-safe text helpers for English, Spanish, Russian and Chinese (Simplified/Traditional).

All functions are deterministic and offline. They keep existing ASCII/English behaviour
unchanged while avoiding silent failures on Cyrillic and unspaced CJK text.
"""

from __future__ import annotations

import re
import unicodedata
from functools import lru_cache

# Han ideographs (BMP + Extension A + Compatibility + Extensions B-F) and Japanese Kana.
# Korean Hangul uses word spaces and is handled by standard Unicode word splitting.
_CJK_CLASS = r"[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\U00020000-\U0002ebef]"
_CJK_CHAR = re.compile(_CJK_CLASS)

# Tokens for CJK-aware counting/truncation: either one CJK char or a non-CJK whitespace-delimited run.
_COUNT_RUN = re.compile(rf"({_CJK_CLASS})|((?:(?!{_CJK_CLASS})\S)+)")

# Tokens for retrieval/matching: contiguous CJK runs (converted to character bigrams) or
# contiguous non-CJK Unicode alphanumeric words.
_TOKEN_RUN = re.compile(rf"({_CJK_CLASS}+)|((?:(?!{_CJK_CLASS})[^\W_])+)")

# UK parliamentary honorifics stripped by name_key (case-sensitive, matching live/feeds.py).
_HONORIFIC = re.compile(r"\b(Rt|Hon|Sir|Dame|Dr|Mr|Mrs|Ms|Miss|MP|KC|QC|Lord|Baroness)\b\.?")

# Sentence boundaries:
# - ASCII .?! require following whitespace (so "3.14" and "gov.uk" do not split);
# - CJK 。？！ and ellipsis … split with or without whitespace, keeping repeated punctuation
#   like "……" or "？！" together.
SENTENCE_ENDS = (".", "?", "!", "。", "？", "！", "…")
_TRAILING_QUOTES = "\"'”»」』"
SENTENCE_SPLIT_RE = re.compile(r"(?<=[.?!])\s+|(?<=[。？！…])(?![。？！…])\s*")

_TRUNCATE_STRIP = " ,;:，；：、"


@lru_cache(maxsize=1)
def _t2s():
    from opencc import OpenCC
    return OpenCC("t2s")


def is_cjk(text: str | None) -> bool:
    """True if `text` contains any CJK ideograph or Kana character."""
    return bool(text and _CJK_CHAR.search(text))


def cjk_char_count(text: str | None) -> int:
    """Number of CJK ideograph / Kana characters in `text`."""
    return len(_CJK_CHAR.findall(text)) if text else 0


def to_simplified(text: str | None) -> str:
    """Normalise Traditional Chinese characters/phrases to Simplified Chinese (OpenCC t2s).

    Non-CJK text is returned unchanged without invoking the converter.
    """
    if not text:
        return ""
    if not is_cjk(text):
        return text
    return _t2s().convert(text)


def name_key(name: str | None) -> str:
    """Comparable key for a person's name across Latin, Cyrillic and CJK scripts.

    Applies NFKC normalisation, strips UK parliamentary honorifics, normalises Traditional
    Chinese to Simplified, lowercases, and retains Unicode letters (\\p{L}).
    ASCII names produce the exact same key as the legacy `feeds.key` helper
    (e.g. 'Rt Hon Sir Edward Leigh MP' -> 'edwardleigh', 'Mr Speaker' -> 'speaker').
    """
    if not name:
        return ""
    s = unicodedata.normalize("NFKC", name)
    s = _HONORIFIC.sub(" ", s)
    s = to_simplified(s).lower()
    return "".join(ch for ch in s if ch.isalpha())


def legacy_name_key(name: str | None) -> str:
    """The pre-Phase-1 ASCII-only key. Only used to find files saved under old keys."""
    if not name:
        return ""
    return re.sub(r"[^a-z]", "", _HONORIFIC.sub(" ", name).lower())


def token_count(text: str | None) -> int:
    """Script-aware word/token count.

    - Non-CJK text (English, Spanish, Russian): exact `len(text.split())`.
    - Text containing CJK: 1 per CJK character (documented 1:1 Han-char-to-token ratio,
      so unspaced Chinese turns and short CJK phrases satisfy word-count thresholds) plus
      1 per non-CJK run containing at least one alphanumeric character (e.g. 'GDP', '5%').
    """
    if not text:
        return 0
    if not is_cjk(text):
        return len(text.split())
    count = 0
    for m in _COUNT_RUN.finditer(text):
        if m.group(1) is not None:
            count += 1
        elif any(ch.isalnum() for ch in m.group(2)):
            count += 1
    return count


def tokens(text: str | None) -> list[str]:
    """Lowercased Unicode words plus overlapping CJK character bigrams (1-char CJK kept as-is).

    Applies NFKC and Traditional->Simplified normalisation so Traditional and Simplified
    Chinese produce identical token streams.
    """
    if not text:
        return []
    norm = to_simplified(unicodedata.normalize("NFKC", text)).lower()
    out: list[str] = []
    for m in _TOKEN_RUN.finditer(norm):
        cjk_run = m.group(1)
        if cjk_run is not None:
            if len(cjk_run) == 1:
                out.append(cjk_run)
            else:
                out.extend(cjk_run[i:i + 2] for i in range(len(cjk_run) - 1))
        else:
            out.append(m.group(2))
    return out


def ends_sentence(text: str | None) -> bool:
    """True if `text` ends with sentence-ending punctuation (`.?!。？！…`), ignoring trailing quotes."""
    if not text:
        return False
    stripped = text.rstrip().rstrip(_TRAILING_QUOTES)
    return stripped.endswith(SENTENCE_ENDS)


def sentences(text: str | None) -> list[str]:
    """Split `text` into non-empty sentences on `.?!。？！…`."""
    if not text:
        return []
    stripped = text.strip()
    if not stripped:
        return []
    return [s.strip() for s in SENTENCE_SPLIT_RE.split(stripped) if s.strip()]


def truncate(
    text: str | None,
    max_chars: int | None = None,
    *,
    max_words: int | None = None,
    ellipsis: str = "…",
) -> str:
    """CJK-safe truncation by token budget (`max_words`) and/or character length (`max_chars`).

    - Non-CJK text truncates on word boundaries (preserving existing English behaviour).
    - CJK text truncates on CJK character / non-CJK word boundaries so unspaced Chinese
      is actually bounded and never collapsed back to an early space.
    """
    if not text:
        return ""
    out = text

    if max_words is not None and max_words >= 0:
        if not is_cjk(out):
            parts = out.split()
            if len(parts) > max_words:
                out = " ".join(parts[:max_words]).rstrip(",;:") + ellipsis
            else:
                out = " ".join(parts)
        else:
            cut_pos = None
            total = 0
            for m in _COUNT_RUN.finditer(out):
                is_tok = m.group(1) is not None or any(ch.isalnum() for ch in m.group(2))
                if not is_tok:
                    continue
                total += 1
                if total == max_words:
                    cut_pos = m.end()
                elif total > max_words:
                    break
            if total > max_words:
                prefix = out[:cut_pos] if cut_pos is not None else ""
                out = prefix.rstrip(_TRUNCATE_STRIP) + ellipsis
            else:
                out = out.strip()

    if max_chars is not None and len(out) > max_chars:
        if max_chars <= 0:
            return ellipsis
        cut = out[:max_chars]
        if not is_cjk(out):
            if " " in cut:
                cut = cut.rsplit(" ", 1)[0]
            out = cut + ellipsis
        else:
            # Avoid splitting a non-CJK word or number (e.g. "2026") across the boundary.
            if (
                max_chars < len(out)
                and not is_cjk(out[max_chars - 1])
                and not is_cjk(out[max_chars])
                and out[max_chars - 1].isalnum()
                and out[max_chars].isalnum()
            ):
                i = max_chars
                while i > 0 and not is_cjk(out[i - 1]) and out[i - 1].isalnum():
                    i -= 1
                if i > 0:
                    cut = out[:i]
            out = cut.rstrip(_TRUNCATE_STRIP) + ellipsis

    return out
