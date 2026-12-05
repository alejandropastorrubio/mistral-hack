"""Script-safe text helpers for English, Spanish, Russian and Chinese (Simplified/Traditional).

All functions are deterministic and offline. They keep existing ASCII/English behaviour
unchanged while avoiding silent failures on Cyrillic and unspaced CJK text.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
import math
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


# ------------------------------------------------------------------------------------ numeric parsing & verification

@dataclass(frozen=True)
class ParsedNumber:
    """A number extracted from text with its normalized magnitude and kind."""
    value: float
    kind: str  # "pct" | "pp" | "num" | "ordinal"
    raw: str


@dataclass(frozen=True)
class NumericVerification:
    """Result of checking that every source number appears with the same magnitude in a translation."""
    ok: bool
    source_numbers: tuple[ParsedNumber, ...]
    translation_numbers: tuple[ParsedNumber, ...]
    missing: tuple[ParsedNumber, ...]
    unexpected: tuple[ParsedNumber, ...] = ()


_ZH_DIGITS = {
    "零": 0, "〇": 0, "一": 1, "二": 2, "两": 2, "兩": 2, "三": 3, "四": 4,
    "五": 5, "六": 6, "七": 7, "八": 8, "九": 9,
}
_ZH_SMALL_UNIT = {"十": 10, "百": 100, "千": 1000}

_SCALE_UNITS: list[tuple[str, float]] = [
    # Chinese (compound scales before simple scales)
    ("万亿", 1e12), ("萬億", 1e12), ("兆", 1e12),
    ("千亿", 1e11), ("千億", 1e11),
    ("千万", 1e7), ("千萬", 1e7),
    ("百万", 1e6), ("百萬", 1e6),
    ("十万", 1e5), ("十萬", 1e5),
    ("亿", 1e8), ("億", 1e8),
    ("万", 1e4), ("萬", 1e4),
    ("千", 1e3),
    # Spanish compound
    ("mil millones", 1e9),
    # English & Spanish
    ("trillions", 1e12), ("trillion", 1e12), ("tn", 1e12),
    ("billones", 1e12), ("billón", 1e12),
    ("billions", 1e9), ("billion", 1e9), ("bn", 1e9),
    ("millions", 1e6), ("million", 1e6), ("mn", 1e6),
    ("millones", 1e6), ("millón", 1e6),
    ("thousands", 1e3), ("thousand", 1e3), ("k", 1e3),
    # Russian
    ("трлн", 1e12), ("млрд", 1e9), ("млн", 1e6), ("тыс", 1e3),
]

_RU_SCALE_PREFIXES = (
    ("триллион", 1e12),
    ("миллиард", 1e9),
    ("миллион", 1e6),
    ("тысяч", 1e3),
)

_UNIT_PP_RE = (
    r"个?百分点|個?百分點"
    r"|percentage\s+points?"
    r"|процентн[а-яё]*\s+пункт[а-яё]*"
    r"|puntos?\s+porcentuales?"
    r"|п\.?\s?п\.(?![а-яёa-z])"
    r"|pp(?![a-z])"
)
_UNIT_PCT_RE = (
    r"%"
    r"|per\s?cent(?![a-z])"
    r"|процент(?:а|ов|у|ом|е|ы|ам|ами|ах)?(?![а-яё])"
    r"|por\s+ciento(?![a-z])"
)
_ZH_SCALE_RE = r"万亿|萬億|兆|千亿|千億|千万|千萬|百万|百萬|十万|十萬|亿|億|万|萬|千"
_UNIT_SCALE_RE = _ZH_SCALE_RE + (
    r"|mil\s+millones(?![a-z])"
    r"|trillions?(?![a-z])|tn(?![a-z])"
    r"|billones?(?![a-z])|billón(?![a-z])"
    r"|billions?(?![a-z])|bn(?![a-z])"
    r"|millions?(?![a-z])|mn(?![a-z])"
    r"|millones?(?![a-z])|millón(?![a-z])"
    r"|thousands?(?![a-z])|k(?![a-z])"
    r"|трлн\.?(?![а-яё])|триллион[а-яё]*(?![а-яё])"
    r"|млрд\.?(?![а-яё])|миллиард[а-яё]*(?![а-яё])"
    r"|млн\.?(?![а-яё])|миллион[а-яё]*(?![а-яё])"
    r"|тыс\.?(?![а-яё])|тысяч[а-яё]*(?![а-яё])"
)

_CYRILLIC_UNIT_RE = re.compile(r"[а-яё]", re.IGNORECASE)
_ZH_NUMERAL_CHARS = "零〇一二两兩三四五六七八九十百千"
_ZH_NUMERAL_RE = rf"[{_ZH_NUMERAL_CHARS}]+(?:[点點][零〇一二三四五六七八九]+)?"
# A hyphen after a letter, digit or numeral is a range or a name (5-6, G-20, Ту-154), not a sign.
_SIGN_RE = r"(?P<sign>(?<![\w])[-−])?"

# Combined Arabic number + optional currency + optional unit/scale.
# Order of value alternatives matters: multi-group forms before plain decimals/integers.
_ARABIC_NUM_RE = re.compile(
    rf"(?P<cur>[£$€¥₽])?\s*{_SIGN_RE}"
    r"(?P<val>"
    r"(?<!\d)\d{1,3}(?: \d{3})+(?:[.,]\d+)?(?!\d)"          # Russian/ISO space-grouped thousands: 1 000 000, 1 234,56
    r"|(?<!\d)\d{1,3}(?:,\d{3}){2,}(?:\.\d+)?(?!\d)"         # English multi-comma thousands: 1,000,000.5
    r"|(?<!\d)\d{1,3},\d{3}\.\d+(?!\d)"                      # English comma+dot: 1,234.56
    r"|(?<!\d)\d{1,3}(?:\.\d{3}){2,}(?:,\d+)?(?!\d)"         # European multi-dot thousands: 1.000.000,50
    r"|(?<!\d)\d+(?:[.,]\d+)?(?!\d)"                         # Plain integer, decimal dot, decimal comma, or 1,000
    r")"
    r"(?:\s*(?P<unit>"
    + _UNIT_PP_RE + r"|" + _UNIT_PCT_RE + r"|" + _UNIT_SCALE_RE
    + r")|\s*(?P<tight_m>m)(?![a-z]))?",
    re.IGNORECASE,
)

# Chinese prefix percentage: 百分之4 / 百分之3.5 / 百分之三十
_ZH_PREFIX_PCT_RE = re.compile(
    rf"百分之\s*{_SIGN_RE}(?P<num>\d+(?:\.\d+)?|{_ZH_NUMERAL_RE})"
)

_URL_RE = re.compile(
    r"""(?:\b[a-z][a-z0-9+.-]*://|\bwww\.|\b(?:[a-z0-9-]+\.)+[a-z]{2,}/)"""
    r"""(?:[^\s()<>"'「」『』，。；、！？【】（）《》]|\([^()\s]*\))+""",
    re.IGNORECASE,
)
_ORDINAL_RE = re.compile(
    r"第\s*(?P<zh>\d+|[零〇一二两兩三四五六七八九十百千]+)"
    r"|(?<!\w)(?P<digit>\d+)[-‑](?:й|я|е|ю|м|го|му|ой|ую|ых|ми|ом|ым)(?!\w)",
    re.IGNORECASE,
)


def strip_urls(text: str) -> str:
    """Remove URL tokens before comparing numeric content."""
    return _URL_RE.sub(" ", text)


# Chinese numerals need an explicit scale or a scaled right endpoint, as in 五至六万亿元.
_ZH_NUMBER_RE = re.compile(
    rf"{_SIGN_RE}(?P<num>{_ZH_NUMERAL_RE})"
    rf"(?:(?P<unit>{_ZH_SCALE_RE})|(?=\s*[至到]\s*(?:{_ZH_NUMERAL_RE}|\d+(?:[.,]\d+)?)\s*(?:{_ZH_SCALE_RE})))"
)

_RANGE_CONNECTOR_RE = re.compile(r"^\s*(?:[-−–—~～至到]|(?:to|до)\s*)$", re.IGNORECASE)
_YUAN_SUFFIX_RE = re.compile(r"\s*(?:元|yuan\b)", re.IGNORECASE)


def _parse_zh_numeral(token: str) -> float | None:
    """Parse a Chinese-character numeral like '三十五', '十', '一点五', '六' into a float."""
    if not token:
        return None
    if token[0].isdigit():
        try:
            return float(token)
        except ValueError:
            return None
    int_part = token
    frac_part = ""
    for dot in ("点", "點"):
        if dot in token:
            int_part, frac_part = token.split(dot, 1)
            break
    total = 0
    current = 0
    has_digit = False
    for ch in int_part:
        if ch in _ZH_DIGITS:
            current = _ZH_DIGITS[ch]
            has_digit = True
        elif ch in _ZH_SMALL_UNIT:
            unit = _ZH_SMALL_UNIT[ch]
            if not has_digit and current == 0:
                current = 1
            total += current * unit
            current = 0
            has_digit = False
        else:
            return None
    total += current
    if not frac_part:
        return float(total)
    frac_digits = []
    for ch in frac_part:
        if ch not in _ZH_DIGITS:
            return None
        frac_digits.append(str(_ZH_DIGITS[ch]))
    return float(f"{total}.{''.join(frac_digits)}")


def _parse_arabic_value(raw_val: str, unit: str) -> float | None:
    """Convert an Arabic numeric token into float, distinguishing grouping from decimal commas."""
    if " " in raw_val:
        cleaned = raw_val.replace(" ", "")
        if "," in cleaned and "." not in cleaned:
            cleaned = cleaned.replace(",", ".")
        try:
            return float(cleaned)
        except ValueError:
            return None

    comma_count = raw_val.count(",")
    dot_count = raw_val.count(".")

    if comma_count >= 2:
        cleaned = raw_val.replace(",", "")
    elif dot_count >= 2:
        cleaned = raw_val.replace(".", "").replace(",", ".")
    elif comma_count == 1 and dot_count == 1:
        # Whichever appears last is the decimal separator (1,234.56 vs 1.234,56)
        if raw_val.rfind(".") > raw_val.rfind(","):
            cleaned = raw_val.replace(",", "")
        else:
            cleaned = raw_val.replace(".", "").replace(",", ".")
    elif comma_count == 1:
        left, right = raw_val.split(",")
        if left == "0" or len(right) != 3 or unit == "%" or _CYRILLIC_UNIT_RE.search(unit):
            # Decimal comma: 0,5 / 9,52 / 1,250% / 1,250 млрд
            cleaned = f"{left}.{right}"
        else:
            # English thousand grouping: 60,000 / 22,440 / 1,000
            cleaned = f"{left}{right}"
    else:
        cleaned = raw_val

    try:
        return float(cleaned)
    except ValueError:
        return None


def _unit_kind_and_scale(unit: str) -> tuple[str, float]:
    """Return (kind, scale) for a matched unit string."""
    if not unit:
        return "num", 1.0
    low = re.sub(r"\s+", " ", unit.strip().lower()).rstrip(".")
    if re.fullmatch(_UNIT_PP_RE, unit.strip(), re.IGNORECASE):
        return "pp", 1.0
    if re.fullmatch(_UNIT_PCT_RE, unit.strip(), re.IGNORECASE):
        return "pct", 1.0
    for key, mult in _SCALE_UNITS:
        if low == key.lower():
            return "num", mult
    for prefix, mult in _RU_SCALE_PREFIXES:
        if low.startswith(prefix):
            return "num", mult
    return "num", 1.0


def _scale_value(val: float, scale: float) -> float:
    """Multiply `val` by an integer power-of-10 `scale` without IEEE-754 decimal drift."""
    if scale == 1.0:
        return val
    try:
        return float(Decimal(str(val)) * Decimal(int(scale)))
    except (InvalidOperation, ValueError, OverflowError):
        return val * scale


def parse_numbers(text: str | None, *, bare_m_as_million: bool = False) -> list[ParsedNumber]:
    """Parse numbers and magnitudes across English, Russian, Chinese and Spanish text.

    Handles:
    - Chinese scales: 万, 亿, 万亿, 千亿, 千 (including Traditional forms) and 百分之;
    - Russian scales: тыс., млн, млрд, трлн (and inflected forms) plus space-grouped thousands
      (ASCII space, NBSP, narrow NBSP) and decimal commas;
    - English scales: k/thousand, m/million, bn/billion, tn/trillion and comma grouping;
    - Percentages (`%`, `percent`, `процент*`, `por ciento`, `百分之`) and percentage points (`pp`, `п.п.`, `个百分点`).

    Set `bare_m_as_million=True` to treat standalone `m` without a currency prefix (e.g. `100m`,
    `100 m`) as millions; by default only currency-prefixed `m` (`£180m`, `$5 m`) is scaled so
    distances like `50m` are not mistaken for millions.
    """
    if not text:
        return []
    # NFKC turns NBSP (\u00a0), narrow NBSP (\u202f), thin space (\u2009), fullwidth digits and ％ into ASCII.
    norm = strip_urls(unicodedata.normalize("NFKC", strip_urls(text)))
    # Collapse any remaining Unicode horizontal space separators (e.g. U+2007 figure space) to ASCII space.
    norm = re.sub(r"[\u00a0\u2007\u2009\u202f]", " ", norm)

    found: list[tuple[int, int, ParsedNumber, float | None]] = []  # (start, end, parsed, explicit unit scale)
    occupied: list[tuple[int, int]] = []

    def _overlaps(start: int, end: int) -> bool:
        return any(not (end <= s or start >= e) for s, e in occupied)

    for m in _ORDINAL_RE.finditer(norm):
        val = _parse_zh_numeral(m.group("zh") or m.group("digit"))
        if val is not None:
            found.append((m.start(), m.end(), ParsedNumber(val, "ordinal", m.group(0)), 1.0))
            occupied.append((m.start(), m.end()))

    # Chinese prefix percentages (百分之4, 百分之3.5, 百分之三十)
    for m in _ZH_PREFIX_PCT_RE.finditer(norm):
        val = _parse_zh_numeral(m.group("num"))
        if val is not None:
            signed = -val if m.group("sign") else val
            found.append((m.start(), m.end(), ParsedNumber(signed, "pct", m.group(0)), 1.0))
            occupied.append((m.start(), m.end()))

    # Arabic numbers with optional currency and unit/scale
    for m in _ARABIC_NUM_RE.finditer(norm):
        if _overlaps(m.start(), m.end()):
            continue
        raw_val = m.group("val")
        unit = m.group("unit") or ""
        tight_m = m.group("tight_m") or ""
        cur = m.group("cur") or ""
        val = _parse_arabic_value(raw_val, unit)
        if val is None:
            continue
        if m.group("sign"):
            val = -val
        if unit:
            kind, scale = _unit_kind_and_scale(unit)
        elif tight_m and (cur or bare_m_as_million):
            # Currency-prefixed 'm' (£180m, $5 m) or bare 'm' when requested -> million
            kind, scale = "num", 1e6
        else:
            kind, scale = "num", None
            # Skip Chinese calendar month names like "9月" ("September") or "12月" ("December"),
            # while keeping durations like "6个月" ("6 months").
            if not cur and val == int(val) and 1 <= val <= 12 and norm[m.end():m.end() + 1] == "月":
                continue
        yuan_suffix = _YUAN_SUFFIX_RE.match(norm, m.end()) if kind == "num" else None
        end = yuan_suffix.end() if yuan_suffix else m.end()
        number = ParsedNumber(_scale_value(val, scale or 1.0), kind, norm[m.start():end].strip())
        found.append((m.start(), end, number, scale))
        occupied.append((m.start(), m.end()))

    # Chinese character numerals with a scale of their own or shared with the right endpoint.
    for m in _ZH_NUMBER_RE.finditer(norm):
        if _overlaps(m.start(), m.end()):
            continue
        val = _parse_zh_numeral(m.group("num"))
        if val is not None:
            if m.group("sign"):
                val = -val
            unit = m.group("unit")
            kind, scale = _unit_kind_and_scale(unit)
            yuan_suffix = _YUAN_SUFFIX_RE.match(norm, m.end())
            end = yuan_suffix.end() if yuan_suffix else m.end()
            number = ParsedNumber(_scale_value(val, scale), kind, norm[m.start():end])
            found.append((m.start(), end, number, scale if unit else None))
            occupied.append((m.start(), m.end()))

    found.sort(key=lambda item: item[0])

    # Propagate trailing unit/scale across tight ranges like "13–22%", "5-6万亿元", "10 to 20 million".
    out: list[ParsedNumber] = []
    for i, (_, end, num, scale) in enumerate(found):
        if scale is None and i + 1 < len(found):
            next_start, _, next_num, next_scale = found[i + 1]
            between = norm[end:next_start]
            if next_scale is not None and _RANGE_CONNECTOR_RE.match(between):
                is_word_connector = any(ch.isalpha() for ch in between)
                if not is_word_connector or num.value < 1900:
                    if next_num.kind in ("pct", "pp"):
                        num = ParsedNumber(num.value, next_num.kind, num.raw)
                    elif next_num.kind == "num" and next_scale >= 1e3 and abs(num.value) < 1e3:
                        num = ParsedNumber(_scale_value(num.value, next_scale), "num", num.raw)
        out.append(num)

    return out


def verify_numbers(
    source: str | None,
    translation: str | None,
    *,
    rel_tol: float = 1e-4,
    abs_tol: float = 1e-9,
) -> NumericVerification:
    """Check magnitudes, allowing ordinals to be rendered as words or Roman numerals.

    Signs are compared by magnitude only: a minus can legitimately become a word
    ("минус 0,5%" -> "-0.5%", "负增长0.5%" -> "-0.5% growth", "-3,5%" -> "fell 3.5%").
    """
    src_nums = tuple(parse_numbers(source))
    tx_nums = tuple(parse_numbers(translation))

    def matches(number, candidates):
        return any(
            other.kind == number.kind
            and math.isclose(abs(number.value), abs(other.value), rel_tol=rel_tol, abs_tol=abs_tol)
            for other in candidates
        )

    missing = tuple(s for s in src_nums if s.kind != "ordinal" and not matches(s, tx_nums))
    # Budget figures in 万亿 can imply yuan even when 元 is omitted.
    unexpected = ()
    if any(s.raw.endswith(("元", "万亿", "萬億")) for s in src_nums):
        unexpected = tuple(t for t in tx_nums if t.raw.casefold().endswith(("元", "yuan")) and not matches(t, src_nums))
    return NumericVerification(
        ok=not missing and not unexpected,
        source_numbers=src_nums,
        translation_numbers=tx_nums,
        missing=missing,
        unexpected=unexpected,
    )
