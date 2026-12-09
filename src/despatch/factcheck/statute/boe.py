"""BOE consolidated legislation: norm lookup, block selection and `as_of` version choice (plan 1.3).

Every BOE date is `AAAAMMDD`, parsed with `strptime` before any comparison. Block ids are taken from the norm's
`/texto/indice` by exact title ("Artículo 18" may be `a1-10`), never built from the article number. Only search,
`/metadatos`, `/analisis` and `/texto/indice` are read as JSON; `/texto/bloque/{id}` needs `Accept: application/xml`.
The full `/texto` and the ELI `/con/.../xml` forms are never requested.
"""

from __future__ import annotations

import json
import logging
import re
import unicodedata
from dataclasses import dataclass, field
from datetime import date, datetime
from urllib.parse import quote
from xml.etree.ElementTree import Element

import httpx

from despatch.factcheck.cache import ByteLRU

from . import xmlsafe
from .cite import ES_DISPLAY, CitationRef
from .http import BOE_HOST, CAPS, bounded_get
from .xmlsafe import local

logger = logging.getLogger("despatch.factcheck.statute")

API = f"https://{BOE_HOST}/datosabiertos/api/legislacion-consolidada"
PUBLISHER = "Boletín Oficial del Estado"
# Pinned from the BOE search API (2026-12-09 fixtures): rango@codigo per instrument.
RANGO = {"ley": "1300", "lo": "1290", "rdl": "1320", "rd": "1340", "rdleg": "1310"}
RANGO_TEXT = {"ley": "Ley", "lo": "Ley Orgánica", "rdl": "Real Decreto-ley", "rd": "Real Decreto",
              "rdleg": "Real Decreto Legislativo"}
DAY = 24 * 3600
MAX_AMENDING_CANDIDATES = 4
_ORDINAL_TITLES = {
    1: "primera", 2: "segunda", 3: "tercera", 4: "cuarta", 5: "quinta", 6: "sexta", 7: "séptima", 8: "octava",
    9: "novena", 10: "décima", 11: "undécima", 12: "duodécima", 13: "decimotercera", 14: "decimocuarta",
    15: "decimoquinta", 16: "decimosexta", 17: "decimoséptima", 18: "decimoctava", 19: "decimonovena", 20: "vigésima",
}
_REPEALED_TEXT = re.compile(r"\((?:Suprimid[oa]|Derogad[oa]|Sin contenido)\)", re.IGNORECASE)
_ID = re.compile(r"^BOE-A-(\d{4})-\d{1,6}$")

# Norm identity, metadata, index and analysis never depend on `as_of`: cached by id for a day.
lookups = ByteLRU(max_bytes=2 * 2**20, ttl_s=DAY)


def boe_date(value) -> date | None:
    """`AAAAMMDD` -> date, or None. Raw strings are never compared."""
    try:
        return datetime.strptime(str(value or "").strip()[:8], "%Y%m%d").date()
    except ValueError:
        return None


@dataclass
class BlockOutcome:
    kind: str                      # ok | vacatio | absent | skip
    reason: str = ""
    item: dict | None = None
    flags: dict = field(default_factory=dict)
    norm_id: str | None = None     # the resolved norm, even when no block was admitted


def search_query(instrument: str, number: str) -> str:
    """The search `query` value. `ambito@codigo:1` (Estatal) is always present."""
    parts = [f"numero_oficial:{number}"]
    if instrument in RANGO:
        parts.append(f"rango@codigo:{RANGO[instrument]}")
    parts.append("ambito@codigo:1")
    return json.dumps({"query": {"query_string": {"query": " and ".join(parts)}}}, separators=(",", ":"))


def pick_norm(payload: dict, instrument: str, number: str) -> dict | None:
    """Exactly one Estatal hit of the right rango and number, else None (fail closed)."""
    data = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(data, list):
        return None
    wanted = RANGO_TEXT.get(instrument)
    hits = [item for item in data if isinstance(item, dict)
            and str((item.get("rango") or {}).get("texto") or "") == wanted
            and str((item.get("ambito") or {}).get("codigo") or "") == "1"
            and str(item.get("numero_oficial") or "").replace("\\/", "/") == number
            and _ID.match(str(item.get("identificador") or ""))]
    return hits[0] if len(hits) == 1 else None


def _json_ok(result) -> dict | None:
    if not result.ok or "json" not in result.content_type:
        return None
    try:
        payload = json.loads(result.body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None
    if not isinstance(payload, dict) or str((payload.get("status") or {}).get("code")) != "200":
        return None
    return payload


async def _get_json(client, url: str, cap: str, deadline, params: dict | None = None) -> dict | None:
    result = await bounded_get(client, url, accept="application/json", max_bytes=CAPS[cap], hosts=(BOE_HOST,),
                               params=params, deadline=deadline)
    return _json_ok(result)


async def find_norm(client: httpx.AsyncClient, instrument: str, number: str, *, deadline: float | None = None) -> dict | None:
    key = ("norm", instrument, number)
    if key in lookups:
        return lookups[key]
    payload = await _get_json(client, API, "boe_search", deadline, params={"query": search_query(instrument, number)})
    if payload is None:
        return None
    found = pick_norm(payload, instrument, number)
    lookups[key] = found  # a definite "no unique hit" is cached too
    return found


async def metadatos(client, norm_id: str, *, deadline=None) -> dict | None:
    key = ("meta", norm_id)
    if key in lookups:
        return lookups[key]
    payload = await _get_json(client, f"{API}/id/{quote(norm_id)}/metadatos", "boe_metadatos", deadline)
    data = (payload or {}).get("data")
    found = data[0] if isinstance(data, list) and data and isinstance(data[0], dict) else None
    if found is not None:
        lookups[key] = found
    return found


async def indice(client, norm_id: str, *, deadline=None) -> list[dict] | None:
    key = ("indice", norm_id)
    if key in lookups:
        return lookups[key]
    payload = await _get_json(client, f"{API}/id/{quote(norm_id)}/texto/indice", "boe_indice", deadline)
    data = (payload or {}).get("data")
    blocks = None
    if isinstance(data, list) and data and isinstance(data[0], dict) and isinstance(data[0].get("bloque"), list):
        blocks = [{"id": str(item.get("id")), "titulo": str(item.get("titulo") or "")}
                  for item in data[0]["bloque"] if isinstance(item, dict) and item.get("id")]
    elif isinstance(data, dict) and isinstance(data.get("bloque"), list):
        blocks = [{"id": str(item.get("id")), "titulo": str(item.get("titulo") or "")}
                  for item in data["bloque"] if isinstance(item, dict) and item.get("id")]
    if blocks is not None:
        lookups[key] = blocks
    return blocks


async def posteriores(client, norm_id: str, *, deadline=None) -> list[dict] | None:
    key = ("analisis", norm_id)
    if key in lookups:
        return lookups[key]
    payload = await _get_json(client, f"{API}/id/{quote(norm_id)}/analisis", "boe_analisis", deadline)
    data = (payload or {}).get("data")
    if not isinstance(data, list) or not data or not isinstance(data[0], dict):
        return None
    found: list[dict] = []
    groups = ((data[0].get("referencias") or {}).get("posteriores")) or []
    for group in groups if isinstance(groups, list) else [groups]:
        items = group.get("posterior") if isinstance(group, dict) else None
        for item in items if isinstance(items, list) else []:
            if isinstance(item, dict) and _ID.match(str(item.get("id_norma") or "")):
                found.append({"id_norma": item["id_norma"], "texto": str(item.get("texto") or "")})
    lookups[key] = found
    return found


async def bloque(client, norm_id: str, block_id: str, *, deadline=None) -> Element | None:
    result = await bounded_get(client, f"{API}/id/{quote(norm_id)}/texto/bloque/{quote(block_id)}",
                               accept="application/xml", max_bytes=CAPS["boe_bloque"], hosts=(BOE_HOST,),
                               deadline=deadline)
    if not result.ok or "xml" not in result.content_type or "html" in result.content_type:
        return None
    try:
        root = await xmlsafe.parse_async(result.body, CAPS["boe_bloque"], result.content_type)
    except xmlsafe.UnsafeXML:
        return None
    if local(root.tag) != "response" or (root.findtext("status/code") or "").strip() != "200":
        return None
    return root


# ---------------------------------------------------------------------------------------------------------------
# Block identity


def _fold(value: str) -> str:
    text = unicodedata.normalize("NFKC", str(value or "")).replace(" ", " ")
    return " ".join(text.split()).casefold().rstrip(".")


def block_title(path: tuple[str, ...]) -> str | None:
    if not path:
        return None
    if path[0] == "article" and len(path) >= 2:
        match = re.fullmatch(r"(\d{1,4})(bis|ter|quater|quinquies|sexies)?", path[1])
        if not match:
            return None
        return f"Artículo {int(match.group(1))}" + (f" {match.group(2)}" if match.group(2) else "")
    if path[0] == "disposicion" and len(path) >= 3:
        if path[2] == "unica":
            return f"Disposición {path[1]} única"
        ordinal = _ORDINAL_TITLES.get(int(path[2])) if path[2].isdigit() else None
        return f"Disposición {path[1]} {ordinal}" if ordinal else None
    return None


def block_id_for(blocks: list[dict], path: tuple[str, ...]) -> str | None:
    """The single block whose title is exactly the provision's ("Artículo 18", "Disposición adicional tercera")."""
    wanted = block_title(path)
    if not wanted:
        return None
    matches = [block["id"] for block in blocks if _fold(block["titulo"]) == _fold(wanted)]
    if not matches and path[0] == "disposicion" and path[2] == "unica":
        prefix = _fold(f"Disposición {path[1]}")
        matches = [block["id"] for block in blocks if _fold(block["titulo"]).startswith(prefix)]
    return matches[0] if len(matches) == 1 else None


_APARTADO = re.compile(r"^(\d{1,3})\.\s")
_LETRA = re.compile(r"^([a-zñ])\)\s")


def pinpoint_spans(text: str) -> dict[str, tuple[int, int]]:
    """Where each apartado ("2") and letra ("2/a", or "a" before any apartado) sits in a block's text. Editorial
    `Nota:` lines are never part of a pinpoint."""
    spans: dict[str, tuple[int, int]] = {}
    current: list[str] = []
    apartado: str | None = None
    offset = 0
    for line in text.split("\n"):
        end = offset + len(line)
        if line.startswith("Nota: "):
            current = []
        elif match := _APARTADO.match(line):
            apartado = match.group(1)
            current = [apartado]
        elif match := _LETRA.match(line):
            current = [apartado, f"{apartado}/{match.group(1)}"] if apartado else [match.group(1)]
        for key in current:
            start, _ = spans.get(key, (offset, offset))
            spans[key] = (start, end)
        offset = end + 1
    return spans


def display(path: tuple[str, ...]) -> str:
    if path and path[0] == "article":
        number = re.sub(r"(\d+)(bis|ter|quater|quinquies|sexies)", r"\1 \2", path[1])
        rest = [part for part in path[2:] if part.isdigit()]
        letter = [part for part in path[2:] if not part.isdigit()]
        return "art. " + ".".join([number, *rest]) + (f".{letter[0]})" if letter else "")
    if path and path[0] == "disposicion":
        abbr = {"adicional": "DA", "transitoria": "DT", "final": "DF", "derogatoria": "DD"}.get(path[1], "D")
        return f"{abbr} única" if path[2] == "unica" else f"{abbr} {path[2]}ª"
    return ""


# ---------------------------------------------------------------------------------------------------------------
# Norm gate and version selection


def norm_gate(meta: dict, as_of: date) -> tuple[str, str]:
    """ok | vacatio | repealed | absent | skip, with a reason. Dates parsed from AAAAMMDD first."""
    published = boe_date(meta.get("fecha_publicacion"))
    if published is None:
        return "skip", "date_unparseable"
    if published > as_of:
        return "absent", "published_after_as_of"
    if str(meta.get("estatus_anulacion") or "N") == "S":
        return "skip", "annulled"
    if str(meta.get("estatus_derogacion") or "N") == "S":
        repealed = boe_date(meta.get("fecha_derogacion"))
        if repealed is None:
            return "skip", "derogation_date_unknown"
        if repealed <= as_of:
            return "repealed", "derogated"
    in_force = boe_date(meta.get("fecha_vigencia"))
    if in_force is not None and in_force > as_of:
        return "vacatio", "not_yet_in_force"
    if in_force is None and meta.get("fecha_vigencia"):
        return "skip", "date_unparseable"
    return "ok", ""


def _versions(block: Element) -> list[tuple[date, date, int, Element]] | None:
    found = []
    for index, version in enumerate(child for child in block if local(child.tag) == "version"):
        published, in_force = boe_date(version.get("fecha_publicacion")), boe_date(version.get("fecha_vigencia"))
        if published is None or in_force is None:
            return None  # an unparseable date never lets a version through
        found.append((in_force, published, index, version))
    return found


def original_version(block: Element, norm_id: str, as_of: date) -> tuple[str, Element | None]:
    """The block's wording as the norm itself first enacted it (its own `id_norma`), never a later revision.

    A block the norm did not originally contain (added by a later law) has no original wording: `absent`."""
    versions = _versions(block)
    if versions is None:
        return "skip", None
    own = [item for item in versions if item[3].get("id_norma") == norm_id]
    if not own:
        return "absent", None
    first = min(own, key=lambda item: (item[1], item[0], item[2]))
    if first[1] > as_of:
        return "absent", None
    return ("vacatio" if first[0] > as_of else "ok"), first[3]


def choose_version(block: Element, as_of: date) -> tuple[str, Element | None]:
    """Steps 3-4: versions with both dates <= as_of, max by (vigencia, publicación, doc order)."""
    versions = _versions(block)
    if versions is None:
        return "skip", None
    admitted = [item for item in versions if item[0] <= as_of and item[1] <= as_of]
    if admitted:
        return "ok", max(admitted, key=lambda item: item[:3])[3]
    published = [item for item in versions if item[1] <= as_of]
    if published:
        return "vacatio", max(published, key=lambda item: (item[1], item[2]))[3]
    return "absent", None


def version_text(version: Element) -> tuple[str, bool]:
    """Article text, editorial notes on separate `Nota:` lines, no images; and whether it reads (Suprimido)."""
    lines: list[str] = []
    notes: list[str] = []
    for child in version:
        tag = local(child.tag)
        if tag == "img":
            continue
        if tag == "blockquote":
            for para in child.iter():
                if local(para.tag) == "p":
                    text = " ".join("".join(para.itertext()).split())
                    if text:
                        notes.append("Nota: " + text)
            continue
        text = " ".join("".join(part for part in _text_without_images(child)).split())
        if text:
            lines.append(text)
    body = "\n".join(lines)
    without_heading = "\n".join(lines[1:]) if len(lines) > 1 else body
    repealed = bool(_REPEALED_TEXT.search(without_heading)) and len(without_heading) < 200
    return "\n".join(lines + notes), repealed


def _text_without_images(element: Element):
    if local(element.tag) == "img":
        return
    if element.text:
        yield element.text
    for child in element:
        yield from _text_without_images(child)
        if child.tail:
            yield child.tail


_ARTICLE_LIST = re.compile(r"\barts?\.\s*(.*)", re.IGNORECASE | re.DOTALL)
_SUFFIXES = "bis|ter|quater|quinquies|sexies"


def may_amend(texto: str, path: tuple[str, ...]) -> bool:
    """Whether a `/analisis` posterior entry can concern this provision: it names no article ("determinados
    preceptos"), or its article list names this one (alone or inside an "N a M" range). Unparseable lists count."""
    listed = _ARTICLE_LIST.search(texto or "")
    if not listed:
        return True
    if not path or path[0] != "article" or len(path) < 2:
        return True
    match = re.fullmatch(rf"(\d+)({_SUFFIXES})?", path[1])
    if not match:
        return True
    number, suffix = int(match.group(1)), match.group(2)
    items = listed.group(1)
    for token in re.finditer(rf"(\d+)(?:\s*({_SUFFIXES})\b)?(?:\s+a\s+(\d+))?", items):
        first, extra, last = int(token.group(1)), token.group(2), token.group(3)
        if first == number and extra == suffix:
            return True
        if last and suffix is None and first <= number <= int(last):
            return True
    return False


async def amending_norm(client, norm_id: str, caducidad: date, path: tuple[str, ...] = (), *, deadline=None) -> dict | None:
    """The unique later norm published on `fecha_caducidad` (from /analisis, confirmed by its /metadatos).

    `/analisis` carries no dates, so candidates are the posteriores whose BOE id year is the caducidad year and whose
    description can concern this provision; each is confirmed by its own `fecha_publicacion`."""
    later = await posteriores(client, norm_id, deadline=deadline)
    if later is None:
        return None
    candidates = sorted({item["id_norma"] for item in later
                         if int(_ID.match(item["id_norma"]).group(1)) == caducidad.year and may_amend(item["texto"], path)})
    if not candidates or len(candidates) > MAX_AMENDING_CANDIDATES:
        return None
    matches = []
    for candidate in candidates:
        meta = await metadatos(client, candidate, deadline=deadline)
        if meta is None:
            return None  # a failed lookup never lets an ambiguity through
        if boe_date(meta.get("fecha_publicacion")) == caducidad:
            matches.append(meta)
    return matches[0] if len(matches) == 1 else None


def canonical_url(norm_id: str, block_id: str) -> str:
    return f"https://{BOE_HOST}/buscar/act.php?id={norm_id}#{block_id}"


async def fetch_block(client: httpx.AsyncClient, ref: CitationRef, as_of: str, *, deadline: float | None = None) -> BlockOutcome:
    """Resolve a Spanish provision to the wording in force on `as_of` (steps 1-6), or explain why not."""
    when = date.fromisoformat(as_of)
    if ref.instrument not in RANGO or not ref.number:
        return BlockOutcome("skip", "instrument")
    norm = await find_norm(client, ref.instrument, ref.number, deadline=deadline)
    if norm is None:
        return BlockOutcome("skip", "norm_unresolved")
    norm_id = norm["identificador"]
    outcome = await _fetch_resolved_block(client, ref, norm_id, when, as_of, deadline)
    outcome.norm_id = norm_id
    return outcome


async def _fetch_resolved_block(client, ref: CitationRef, norm_id: str, when: date, as_of: str, deadline) -> BlockOutcome:
    meta = await metadatos(client, norm_id, deadline=deadline)
    if meta is None:
        return BlockOutcome("skip", "metadatos")
    gate, reason = norm_gate(meta, when)
    if gate in {"absent", "skip"}:
        return BlockOutcome(gate, reason)
    blocks = await indice(client, norm_id, deadline=deadline)
    if blocks is None:
        return BlockOutcome("skip", "indice")
    block_id = block_id_for(blocks, ref.path)
    if block_id is None:
        return BlockOutcome("skip", "block_unresolved")
    root = await bloque(client, norm_id, block_id, deadline=deadline)
    block = next((element for element in root.iter() if local(element.tag) == "bloque"), None) if root is not None else None
    if block is None:
        return BlockOutcome("skip", "bloque")
    flags = {"vacatio_gap": False}
    caducidad_raw = block.get("fecha_caducidad")
    if ref.as_passed:
        # The original wording is asked for explicitly: never answer with a later revision (or none at all).
        status, version = original_version(block, norm_id, when)
    elif caducidad_raw:
        caducidad = boe_date(caducidad_raw)
        if caducidad is None:
            return BlockOutcome("skip", "date_unparseable")
        if when >= caducidad:
            # Step 2: the block expired when the amending law was PUBLISHED; its old wording stays in force until
            # that law's entrada en vigor. Keep it only if exactly one amending norm is identified.
            amending = await amending_norm(client, norm_id, caducidad, ref.path, deadline=deadline)
            in_force = boe_date(amending.get("fecha_vigencia")) if amending else None
            if amending is None or in_force is None or when >= in_force:
                return BlockOutcome("absent", "block_expired")
            flags["vacatio_gap"] = True
    if not ref.as_passed:
        status, version = choose_version(block, when)
    if status in {"absent", "skip"} or version is None:
        return BlockOutcome(status if status != "ok" else "skip", "no_version")
    text, repealed_text = version_text(version)
    if len(text) < 20:
        return BlockOutcome("skip", "empty_text")
    legal_status = "in_force"
    if gate == "repealed" or repealed_text:
        legal_status = "repealed"
    elif gate == "vacatio" or status == "vacatio":
        legal_status = "vacatio"
    title = f"{ES_DISPLAY.get(ref.instrument, '')} {ref.number}".strip()
    head = 2 if ref.path[0] == "article" else 3
    spans = pinpoint_spans(text)
    subs = tuple(ref.path[head:])
    depth = 0
    while depth < len(subs) and "/".join(subs[:depth + 1]) in spans:
        depth += 1
    shown = display(ref.path[:head + depth])
    if ref.as_passed:
        label = f"{title}, {shown} (redacción original)"
    else:
        label = f"{title}, {shown} (texto vigente a {as_of})"
    if flags["vacatio_gap"]:
        label = f"{title}, {shown} (texto vigente a {as_of}; modificación publicada pendiente de entrada en vigor)"
    elif legal_status == "vacatio":
        label = f"{title}, {shown} (publicado, aún no en vigor a {as_of})"
    elif legal_status == "repealed":
        label = f"{title}, {shown} (derogado a {as_of})"
    version_from = boe_date(version.get("fecha_vigencia"))
    version_published = boe_date(version.get("fecha_publicacion"))
    legal = {
        "jurisdiction": "es",
        "instrument": ref.instrument,
        "instrument_key": norm_id,
        "provision": shown,
        "ref": block_id,
        "pinpoint": "/".join(subs[:depth]) or None,
        "as_of": as_of,
        "legal_kind": "statute_es",
        "legal_status": legal_status,
        "valid_from": version_from.isoformat() if version_from else None,
        "valid_to": None,
        "published": version_published.isoformat() if version_published else None,
        "version": "original" if ref.as_passed else "point_in_time",
        "unapplied_effects": False,
        "retrospective_effect": False,
        "vacatio_gap": flags["vacatio_gap"],
        "context_only": legal_status == "vacatio",
        "as_passed": bool(ref.as_passed),
        "amending_norm": version.get("id_norma"),
    }
    if depth:
        legal["pinpoint_span"] = list(spans["/".join(subs[:depth])])
    if depth < len(subs):
        legal["pinpoint_unverified"] = "/".join(subs[depth:])
    item = {"url": canonical_url(norm_id, block_id), "label": label[:300], "text": text, "publisher": PUBLISHER,
            "date": legal["published"], "source_type": "official", "legal": legal}
    return BlockOutcome("ok", "", item, flags)
