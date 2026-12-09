"""Arco outreach packs: one saved sitting -> per target firm, the client briefing exports plus an email draft.

Offline and local only: nothing is sent and nothing is fetched. Per firm it writes the same Word brief,
print HTML memo and flash note that `GET /live/sessions/{id}/export` serves (`despatch.live.briefing_export`,
unchanged, prepared for that firm) and a plain-text email DRAFT in the cluster's language, built only from
facts in the sitting: confirmed speaker names, counts, verdicts and quotes copied from the speaker's own
transcript turn. Everything lands under the git-ignored `_local/outreach/<sitting>-<cluster>/`; review it before
any use. A sitting with private uploaded reference documents (BYO ground truth) is refused: nothing is built.

    uv run --no-sync python scripts/trojan_brief.py 2026-11-19-sanchez-feijoo --cluster madrid
    uv run --no-sync python scripts/trojan_brief.py demo/analysis/2019-01-15-meaningful-vote-dashboard.json \
        --cluster london
    uv run --no-sync python scripts/trojan_brief.py _local/live/hub-8080.jsonl --session 2026-11-18-pmqs \
        --prepared-for "Acme PA"

A sitting ID is read from the newest local hub log that has it (_local/live/*.jsonl, _local/hub/*.jsonl),
else from the saved demo snapshots (demo/analysis/<id>-{dashboard,verified,trial}.json). Its config comes from
the built-in and imported (_local/sessions/) sittings. An existing pack is only replaced with --force.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import secrets
import shutil
import sys
import tempfile
import unicodedata
from dataclasses import fields
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from despatch.contracts import has_valid_source_url  # noqa: E402
from despatch.factcheck.grounding import DOCS_DIR  # noqa: E402
from despatch.hub.store import SessionState  # noqa: E402
from despatch.live.briefing_export import (  # noqa: E402
    render_briefing_docx,
    render_briefing_email,
    render_briefing_html,
)
from despatch.live.sessions import SessionConfig, all_sessions  # noqa: E402
from despatch.live.storage import safe_session_slug  # noqa: E402
from despatch.live.turns import is_unknown_speaker_key  # noqa: E402

DEFAULT_OUT_ROOT = ROOT / "_local" / "outreach"
HUB_LOG_DIRS = (ROOT / "_local" / "live", ROOT / "_local" / "hub")
SNAPSHOT_DIR = ROOT / "demo" / "analysis"
SNAPSHOT_SUFFIXES = ("dashboard", "verified", "trial")
PREPARED_BY = "Arco Intelligence"
VERDICTS = ("supported", "contradicted", "misleading", "context")  # a check that reached a verdict
PRIVATE_DOC_HOST = "docs.arco.local"  # grounding.add_document's URL for an uploaded file with no public URL

# Named accounts per cluster from the Arco GTM sales kit (docs/arco-gtm/sales-kit.md, section 2). Madrid is the
# five accounts asked for (kit 1-5, not Atrevia). Kit entry "Must & Partners / Alber & Geiger" names two
# separate firms; each gets its own pack.
CLUSTERS = {
    "madrid": ("es", ("Harmon", "Vinces", "Acento Public Affairs", "Kreab España", "Political Intelligence Spain")),
    "london": ("en", ("Flint Global", "Hanbury Strategy", "Blakeney", "SEC Newgate UK", "Cavendish")),
    "brussels": ("en", ("Rud Pedersen Public Affairs", "Must & Partners", "Alber & Geiger", "Penta Group (Brussels)")),
    "geopolitical": ("en", ("Control Risks", "Dragonfly", "S-RM", "Eurasia Group", "Oxford Analytica")),
}


class BriefError(Exception):
    """A problem the operator must fix (bad input, unsafe output path, existing pack)."""


def slugify(text: str, *, max_len: int = 60) -> str:
    """ASCII, lowercase, hyphenated; never empty, never a path."""
    norm = unicodedata.normalize("NFKD", str(text or "")).encode("ascii", "ignore").decode("ascii")
    return re.sub(r"[^a-z0-9]+", "-", norm.lower()).strip("-")[:max_len].strip("-") or "brief"


# --------------------------------------------------------------------------------------------- loading
def is_private_source(source) -> bool:
    """A check source that is one of the sitting's uploaded reference documents (never public)."""
    if not isinstance(source, dict):
        return False
    if str(source.get("source_type") or "").strip().casefold() == "reference":
        return True
    try:
        host = (urlsplit(str(source.get("url") or "").strip()).hostname or "").rstrip(".")
    except ValueError:
        return False
    return host == PRIVATE_DOC_HOST or host.endswith("." + PRIVATE_DOC_HOST)


class Sitting(SessionState):
    """The hub's fold plus the dashboard's speaker records (`speaker` events merged by id, as in live/server.py)
    and whether any check, even a superseded or retracted one, cited a private uploaded reference."""

    def __init__(self, session: str):
        super().__init__(session)
        self.speakers: dict[str, dict] = {}
        self.private_references = False

    def apply(self, event: dict) -> None:
        kind = event["type"]
        if kind == "check":
            sources = event.get("sources")
            if isinstance(sources, list) and any(is_private_source(s) for s in sources):
                self.private_references = True  # never cleared, not even by a reset: fail closed
        if kind == "session.reset":
            self.speakers.clear()
        elif kind == "speaker" and isinstance(event.get("id"), str) and event["id"]:
            self.speakers[event["id"]] = {**self.speakers.get(event["id"], {}), **event}
        super().apply(event)


def _fold(session_id: str, events) -> Sitting:
    """The hub's own fold: resets, revisions, retracts, and unsourced decisive verdicts downgraded."""
    state = Sitting(session_id)
    for ev in events:
        if isinstance(ev, dict) and ev.get("session") == session_id and isinstance(ev.get("type"), str):
            try:
                state.apply(ev)
            except (KeyError, TypeError, ValueError, AttributeError):
                continue  # one malformed event never sinks the sitting
    return state


def _read_jsonl(path: Path) -> list[dict]:
    events = []
    try:
        with path.open(encoding="utf-8") as fh:
            for line in fh:
                try:
                    ev = json.loads(line)
                except ValueError:
                    continue
                if isinstance(ev, dict):
                    events.append(ev)
    except OSError as exc:
        raise BriefError(f"cannot read {path}: {exc}") from exc
    return events


def _load_jsonl(path: Path, session_id: str | None) -> tuple[Sitting, None]:
    events = _read_jsonl(path)
    if session_id is None:
        sessions = sorted({e["session"] for e in events if isinstance(e.get("session"), str) and e["session"]})
        if len(sessions) != 1:
            raise BriefError(f"{path.name} holds {len(sessions)} sittings; pick one with --session "
                             f"({', '.join(sessions[:8])})")
        session_id = sessions[0]
    return _fold(session_id, events), None


def _load_json(path: Path, session_hint: str | None) -> tuple[Sitting, dict | None]:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise BriefError(f"cannot read snapshot {path}: {exc}") from exc
    if not isinstance(raw, dict):
        raise BriefError(f"{path.name} is not a sitting snapshot")
    embedded = None
    if isinstance(raw.get("state"), dict) and isinstance(raw.get("session"), dict):  # dossier export
        embedded, state = raw["session"], raw["state"]
        session_id = str(embedded.get("id") or "")
    elif isinstance(raw.get("turns"), list):  # dashboard snapshot
        state, session_id = raw, str(raw.get("session") or "")
    else:
        raise BriefError(f"{path.name} is neither a dashboard snapshot nor a dossier export")
    if session_hint and session_id and session_hint != session_id:
        raise BriefError(f"--session {session_hint!r} does not match the snapshot's sitting {session_id!r}")
    session_id = session_id or session_hint or ""
    if not session_id:
        raise BriefError(f"{path.name} does not say which sitting it is; pass --session")
    if isinstance(raw.get("events"), list) and raw["events"]:  # a dossier carries its raw hub events
        return _fold(session_id, raw["events"]), embedded
    events = []
    for kind in ("speaker", "turn", "claim", "check"):
        items = state.get(f"{kind}s") or []
        for item in items.values() if isinstance(items, dict) else items:
            if isinstance(item, dict):
                events.append({**item, "type": kind, "session": session_id})
    if isinstance(state.get("briefing"), dict):
        events.append({**state["briefing"], "type": "briefing", "session": session_id})
    return _fold(session_id, events), embedded


def load_sitting(path: Path, session_hint: str | None = None) -> tuple[Sitting, dict | None]:
    """(folded sitting, the dossier's embedded sitting config or None)."""
    loader = _load_jsonl if path.suffix == ".jsonl" else _load_json
    state, embedded = loader(path, session_hint)
    if not state.turns:
        raise BriefError(f"{path.name} has no transcript for sitting {state.session!r}")
    return state, embedded


def _logs_with(session_id: str) -> list[Path]:
    """Local hub logs that mention the sitting, newest first."""
    needle = json.dumps(session_id)
    logs = sorted({p for folder in HUB_LOG_DIRS for p in folder.glob("*.jsonl") if p.is_file()},
                  key=lambda p: p.stat().st_mtime, reverse=True)
    out = []
    for log in logs:
        try:
            with log.open(encoding="utf-8", errors="replace") as fh:
                if any(needle in line for line in fh):
                    out.append(log)
        except OSError:
            continue
    return out


def resolve_sitting(sitting: str, session_hint: str | None = None) -> tuple[Path, Sitting, dict | None]:
    """A file as given, or a sitting ID looked up in the local hub logs, then the saved demo snapshots."""
    path = Path(sitting).expanduser()
    if path.is_file():
        return (path.resolve(), *load_sitting(path.resolve(), session_hint))
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,120}", sitting or ""):
        raise BriefError(f"not a file and not a sitting ID: {sitting!r}")
    if session_hint and session_hint != sitting:
        raise BriefError(f"--session {session_hint!r} contradicts the sitting ID {sitting!r}")
    candidates = _logs_with(sitting) + [SNAPSHOT_DIR / f"{sitting}-{s}.json" for s in SNAPSHOT_SUFFIXES]
    for candidate in candidates:
        if not candidate.is_file():
            continue
        state, embedded = (_load_jsonl(candidate, sitting) if candidate.suffix == ".jsonl"
                           else _load_json(candidate, sitting))
        if state.turns:
            return candidate.resolve(), state, embedded
    raise BriefError(f"no saved transcript for sitting {sitting!r} in the local hub logs or "
                     f"{SNAPSHOT_DIR.relative_to(ROOT)}")


def session_config(session_id: str, embedded: dict | None) -> SessionConfig:
    known = all_sessions().get(session_id)  # built-in, plus imported sittings saved under _local/sessions/
    if known is not None:
        return known
    if embedded:
        names = {f.name for f in fields(SessionConfig)}
        data = {k: v for k, v in embedded.items() if k in names}
        for key, value in list(data.items()):
            if isinstance(value, list) and key != "participants":
                data[key] = tuple(tuple(v) if isinstance(v, list) else v for v in value)
        try:
            return SessionConfig(**data)
        except (TypeError, ValueError) as exc:
            raise BriefError(f"the dossier's sitting config is unusable: {exc}") from exc
    raise BriefError(f"unknown sitting {session_id!r}: not built in, not imported, and the snapshot has no config")


# ------------------------------------------------------------------------------------------ the report
def _hms(seconds) -> str:
    try:
        s = max(0, int(float(seconds or 0)))
    except (TypeError, ValueError):
        s = 0
    return f"{s // 3600}:{s // 60 % 60:02d}:{s % 60:02d}"


def _verdict(check: dict | None) -> str | None:
    if not check or check.get("final") is False:
        return None
    return str(check.get("status") or "") or None


def _ordered_claims(state: Sitting) -> list[dict]:
    return sorted(state.claims.values(),
                  key=lambda c: ((state.turns.get(c.get("turn_id")) or {}).get("t_start") or 0, str(c.get("id"))))


def _checks_by_claim(state: Sitting) -> dict:
    return {k.get("claim_id") or k.get("id"): k for k in state.checks.values()}  # as live/server.py `_report`


def speaker_name(item: dict, speakers: dict[str, dict]) -> str:
    """The name the dashboard and the server's exports show (`who` in live/server.py `_report`): the recorded
    speaker, or the name an anonymous voice cluster was later given by its speaker record."""
    name = str(item.get("speaker") or "")
    key = item.get("speaker_key") or ""
    named = speakers.get(key) if is_unknown_speaker_key(key) else None
    if named and named.get("name"):
        name = str(named["name"])
    return name or "Unidentified speaker"


def confirmed_speaker(item: dict, speakers: dict[str, dict]) -> str | None:
    """A name the sitting actually attributes, or None (unidentified voices are never named in an email).

    Identified: a speaker_key that is not an unknown key (`is_unknown_speaker_key`), with its recorded name.
    An unknown key (anonymous voice cluster) counts only once its speaker record carries a name.
    No speaker_key at all is no attribution.
    """
    key = item.get("speaker_key")
    if not isinstance(key, str) or not key.strip():
        return None
    if is_unknown_speaker_key(key):
        name = (speakers.get(key) or {}).get("name")
    else:
        name = item.get("speaker")
    name = re.sub(r"\s+", " ", str(name or "")).strip()
    return name or None


def export_report(state: Sitting, cfg: SessionConfig) -> dict:
    """The report the server's briefing exports render (`_report` in live/server.py), from the folded sitting.

    Nothing is synthesised: the briefing is the one recorded for the sitting, or none.
    """
    try:
        start = datetime.fromisoformat(cfg.clip_start_utc.replace("Z", "+00:00"))
    except (AttributeError, ValueError):
        start = None
    try:
        from zoneinfo import ZoneInfo
        tz = ZoneInfo(cfg.timezone)
    except Exception:  # noqa: BLE001 - a bad timezone only loses the wall clock
        tz = timezone.utc

    def stamp(t) -> str:
        clock = _hms(t)
        if start is not None:
            try:
                return f"{clock} ({(start + timedelta(seconds=float(t or 0))).astimezone(tz):%H:%M})"
            except (TypeError, ValueError, OverflowError):
                pass
        return clock

    checks = _checks_by_claim(state)
    verdicts: dict[str, int] = {}
    claims = []
    for c in _ordered_claims(state):
        k = checks.get(c.get("id"))
        status = _verdict(k)
        if status:
            verdicts[status] = verdicts.get(status, 0) + 1
        turn = state.turns.get(c.get("turn_id")) or {}
        sources = [{"label": str(s.get("label") or s.get("publisher") or s.get("url") or "Source"),
                    "url": str(s["url"]).strip() if has_valid_source_url(s) else None}
                   for s in (k or {}).get("sources") or [] if isinstance(s, dict)]
        claims.append({"speaker": (speaker_name({**turn, **c}, state.speakers) if (c.get("speaker") or turn)
                                   else "Unidentified speaker"),
                       "when": stamp(turn.get("t_start")) if turn else "",
                       "quote": str(c.get("quote") or ""), "argument": str(c.get("argument") or ""),
                       "topic": str(c.get("topic") or ""), "verdict": status,
                       "conclusion": str((k or {}).get("conclusion") or (k or {}).get("summary") or ""),
                       "sources": sources})
    briefing = state.briefing or None
    return {"briefing": briefing, "claims": claims, "verdicts": verdicts,
            "headline": str((briefing or {}).get("headline") or "")}


# --------------------------------------------------------------------------------------- email drafts
# Transcript tokens: numbers keep their decimal/thousands separators ("1.5" is not "15"), signs, percent and
# currency are tokens of their own, CJK characters one each; other punctuation and spacing only separate.
_SIGNS = "+-±−–"
_UNITS = "%‰€$£¥₽"
_CJK = r"[\u3040-\u30ff\u3400-\u9fff\uf900-\ufaff]"
_TOKEN = re.compile(r"\d+(?:[.,]\d+)*|" + _CJK + r"|[^\W\d_]+|[" + re.escape(_SIGNS + _UNITS) + "]")


def _tokens(text: str) -> list[tuple[str, int, int]]:
    """(normalised token, start, end) over `text` exactly as given (offsets index the original)."""
    out = []
    for m in _TOKEN.finditer(str(text or "")):
        tok = unicodedata.normalize("NFKC", m.group()).casefold()
        out.append(("-" if tok in "−–" else tok, m.start(), m.end()))
    return out


def transcript_span(quote: str, turn_text: str) -> str | None:
    """The stretch of `turn_text` that says `quote` word for word (case, spacing and plain punctuation aside),
    copied from the transcript itself; None when it is not there or would cut a number, sign or currency."""
    quote = str(quote or "")
    if "..." in quote or "…" in quote:
        return None  # an elided quote is not what was said
    q = [t for t, _, _ in _tokens(quote)]
    if len(" ".join(q)) < 20:
        return None
    text = str(turn_text or "")
    toks = _tokens(text)
    numeric = re.compile(r"\d")
    n = len(q)
    for i in range(len(toks) - n + 1):
        if [t for t, _, _ in toks[i:i + n]] != q:
            continue
        first, last = toks[i], toks[i + n - 1]
        before = toks[i - 1] if i else None
        after = toks[i + n] if i + n < len(toks) else None
        if before and not text[before[2]:first[1]].strip() and (
                before[0] in _SIGNS + _UNITS or (numeric.match(before[0]) and numeric.match(first[0]))):
            continue  # would drop a sign, a currency or the front of a number
        if after and not text[last[2]:after[1]].strip() and (
                after[0] in _UNITS + _SIGNS or (numeric.match(after[0]) and numeric.match(last[0]))):
            continue  # would drop a percent, a currency or the rest of a number
        return text[first[1]:last[2]]
    return None


def in_transcript(quote: str, turn_text: str) -> bool:
    return transcript_span(quote, turn_text) is not None


def _email_verdict(check: dict | None) -> str | None:
    """A final verdict the email may count: a VERDICTS status backed by at least one http(s) source."""
    v = _verdict(check)
    if v not in VERDICTS or not any(has_valid_source_url(s) for s in (check or {}).get("sources") or []):
        return None
    return v


def email_facts(state: Sitting, cfg: SessionConfig) -> dict:
    """Everything an email draft may say, taken from the sitting as recorded."""
    checks = _checks_by_claim(state)
    claims = _ordered_claims(state)
    speakers = state.speakers
    verdicts: dict[str, int] = {}
    for c in claims:
        v = _email_verdict(checks.get(c.get("id")))
        if v:
            verdicts[v] = verdicts.get(v, 0) + 1

    def turn_of(c: dict) -> dict:
        return state.turns.get(c.get("turn_id")) or {}

    def floor_name(c: dict) -> str | None:
        """The claim's confirmed speaker, if it is a participant (never the chair, never unidentified)."""
        turn = turn_of(c)
        item = {**turn, **c}
        name = confirmed_speaker(item, speakers)
        record = speakers.get(item.get("speaker_key") or "") or {}
        if not name or turn.get("side") == "chair" or c.get("side") == "chair" or record.get("kind") == "chair":
            return None
        if name == cfg.chair or c.get("speaker_unknown"):
            return None
        return name

    counts: dict[str, int] = {}
    parties: dict[str, str] = {}
    for c in claims:
        name = floor_name(c)
        if name:
            counts[name] = counts.get(name, 0) + 1
            item = {**turn_of(c), **c}
            record = speakers.get(item.get("speaker_key") or "") or {}
            party = str(c.get("party") or turn_of(c).get("party") or record.get("party") or
                        cfg.participant_parties.get(name) or "")
            parties.setdefault(name, "" if party in ("Speaker", name) else party)
    top = sorted(counts, key=lambda n: -counts[n])[:3]

    ranked = sorted(claims, key=lambda c: (_email_verdict(checks.get(c.get("id"))) is None, not c.get("checkable")))
    quotes, used = [], set()
    for c in ranked:
        name, turn = floor_name(c), turn_of(c)
        if not name or name in used or confirmed_speaker(turn, speakers) != name:
            continue  # the quote must come from this speaker's own turn
        if c.get("speaker_key") and c["speaker_key"] != turn.get("speaker_key"):
            continue
        span = transcript_span(c.get("quote"), turn.get("text"))
        if not span or len(span) > 240:
            continue
        used.add(name)
        quotes.append({"speaker": name, "quote": re.sub(r"\s+", " ", span).strip(),
                       "verdict": _email_verdict(checks.get(c.get("id")))})
        if len(quotes) == 2:
            break
    return {"turns": len(state.turns), "claims": len(claims), "verdicts": verdicts,
            "speakers": [(n, parties.get(n, "")) for n in top], "quotes": quotes}


_MONTHS = {
    "es": ("enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto", "septiembre", "octubre",
           "noviembre", "diciembre"),
    "en": ("January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
           "November", "December"),
}
_VERDICT_WORDS = {  # (singular, plural)
    "es": {"supported": ("respaldada", "respaldadas"), "contradicted": ("contradicha", "contradichas"),
           "misleading": ("engañosa", "engañosas"), "context": ("requiere contexto", "requieren contexto")},
    "en": {"supported": ("supported", "supported"), "contradicted": ("contradicted", "contradicted"),
           "misleading": ("misleading", "misleading"), "context": ("needs context", "need context")},
}


def _long_date(iso: str, lang: str) -> str:
    try:
        d = date.fromisoformat(iso)
    except (TypeError, ValueError):
        return str(iso or "")
    month = _MONTHS[lang][d.month - 1]
    return f"{d.day} de {month} de {d.year}" if lang == "es" else f"{d.day} {month} {d.year}"


def _join(items: list[str], lang: str) -> str:
    items = [i for i in items if i]
    if len(items) <= 1:
        return "".join(items)
    return ", ".join(items[:-1]) + (" y " if lang == "es" else " and ") + items[-1]


def _verdict_breakdown(verdicts: dict[str, int], lang: str) -> str:
    words = _VERDICT_WORDS[lang]
    return _join([f"{n} {words[v][0 if n == 1 else 1]}"
                  for v, n in sorted(verdicts.items(), key=lambda kv: (-kv[1], kv[0]))], lang)


# Operator notes above the draft (never part of the email body), and the sign-off every email carries: who is
# sending, a postal address and a one-line opt-out (sales kit, section 3, "Channel rules" and Templates A/B).
PERMISSION_NOTE = {
    "es": "SOLO CON PERMISO PREVIO Y EXPRESO: envíalo únicamente a quien ya te haya pedido o autorizado "
          "expresamente esta nota (LSSI-CE art. 21.1; no hay excepción para direcciones de empresa). Sin ese sí, "
          "no lo envíes: pide antes permiso por llamada, evento o LinkedIn. Comprueba la lista de exclusión.",
    "en": "CHANNEL RULES FIRST: send only where the recipient's rules allow it (UK: PECR, with a recorded "
          "legitimate-interest assessment; Brussels and elsewhere: national ePrivacy rules, check per country) "
          "and the person is not on the suppression list.",
}
SIGN_OFF = {
    "es": "[Nombre] · Arco · [dirección postal] · Si prefieres no recibir más correos, respóndeme \"baja\".",
    "en": "[Your Name] · Arco · [postal address] · Reply \"no thanks\" and I won't email again.",
}


def email_draft(firm: str, cfg: SessionConfig, facts: dict, lang: str, attachments: list[str]) -> str:
    """A draft for a person to review and send by hand. Only sitting facts, nothing translated or invented."""
    when = _long_date(cfg.date, lang)
    who = _join([f"{n} ({p})" if p else n for n, p in facts["speakers"]], lang)
    names = _join([n for n, _ in facts["speakers"]], lang)
    checked = sum(facts["verdicts"].values())
    unchecked = facts["claims"] - checked
    original = "" if cfg.source_language == lang else f" ({cfg.source_language.upper()})"
    quote_lines = []
    for q in facts["quotes"]:
        label = "veredicto" if lang == "es" else "verdict"
        tag = f" ({label}: {_VERDICT_WORDS[lang][q['verdict']][0]})" if q["verdict"] else ""
        quote_lines.append(f"- {q['speaker']}: «{q['quote']}»{tag}" if lang == "es"
                           else f"- {q['speaker']}: \"{q['quote']}\"{tag}")

    if lang == "es":
        lines = [
            "BORRADOR — NO ENVIADO. Antes de usarlo: comprueba las citas con la grabación, lee el informe adjunto "
            "entero (sus apartados están en inglés) y escribe tú el envío.",
            PERMISSION_NOTE["es"],
            f"Asunto: Debate del {when}" + (f" ({names})" if names else "") + f": nota de Arco para {firm}",
            f"Para: [contacto en {firm}]",
            f"Adjuntos: {', '.join(attachments)}",
            "",
            "Hola, [nombre]:",
            "",
            f"Como quedamos, te paso la nota que hemos preparado con Arco para el equipo de {firm} sobre el debate "
            f"del {when}" + (f" con {who}" if who else "") + ".",
            "",
            "Lo que recoge:",
            f"- {facts['turns']} intervenciones transcritas automáticamente y {facts['claims']} afirmaciones "
            "extraídas.",
        ]
        if checked:
            lines.append(f"- {checked} con veredicto de verificación ({_verdict_breakdown(facts['verdicts'], lang)}); "
                         f"{unchecked} sin veredicto.")
        else:
            lines.append("- Ninguna afirmación tiene aún veredicto de verificación.")
        if quote_lines:
            lines += ["", f"Citas tal como aparecen en la transcripción automática{original}:", *quote_lines]
        lines += [
            "",
            "¿Te encajaría una llamada de 15 minutos para ver si algo así os sirve en vuestro seguimiento "
            "parlamentario?",
            "",
            "Un saludo,",
            SIGN_OFF["es"],
        ]
    else:
        lines = [
            "DRAFT — NOT SENT. Before using it: check the quotes against the recording, read the attached brief in "
            "full and send it yourself.",
            PERMISSION_NOTE["en"],
            f"Subject: {cfg.title} ({when}): Arco note for {firm}",
            f"To: [contact at {firm}]",
            f"Attachments: {', '.join(attachments)}",
            "",
            "Hi [First Name],",
            "",
            f"I'm writing from Arco. We analysed the sitting \"{cfg.title}\""
            + (f" ({cfg.house}, {when})" if cfg.house else f" ({when})")
            + (f" with {who}" if who else "") + f" and put together a note for the {firm} team.",
            "",
            "What it covers:",
            f"- {facts['turns']} contributions transcribed automatically and {facts['claims']} claims extracted.",
        ]
        if checked:
            lines.append(f"- {checked} with a fact-check verdict ({_verdict_breakdown(facts['verdicts'], lang)}); "
                         f"{unchecked} without a verdict.")
        else:
            lines.append("- No claim has a fact-check verdict yet.")
        if quote_lines:
            lines += ["", f"Quotes as they appear in the automatic transcript{original}:", *quote_lines]
        lines += [
            "",
            "Would a 15-minute call be useful to see whether this fits your political monitoring?",
            "",
            "Best,",
            SIGN_OFF["en"],
        ]
    return "\n".join(lines) + "\n"


# ------------------------------------------------------------------------------------- safe output
def _inside(path: Path, parent: Path) -> bool:
    return path == parent or parent in path.parents


def out_dir(out_root: Path, slug: str) -> Path:
    """`out_root/slug`, never inside tracked repository files (only under the git-ignored _local/)."""
    if slug != slugify(slug, max_len=200):
        raise BriefError(f"unsafe slug {slug!r}")
    root = Path(out_root).expanduser().resolve()
    if _inside(root, ROOT.resolve()) and not _inside(root, (ROOT / "_local").resolve()):
        raise BriefError(f"refusing to write inside the repository outside _local/ (git-ignored): {root}")
    return root / slug


def _check_target(target: Path, *, force: bool) -> None:
    if target.is_symlink():
        raise BriefError(f"refusing to write through a symlink: {target}")
    if target.exists():
        if not target.is_dir():
            raise BriefError(f"{target} exists and is not a directory")
        if not force:
            raise BriefError(f"{target} already has a pack; pass --force to replace it")


def _write_file(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("xb") as fh:  # the staging tree is new: every file is created, never followed
        fh.write(data)


def write_pack(target: Path, files: dict[str, bytes], *, force: bool) -> None:
    """Write the whole pack to a private staging folder, then swap it in: a pack is complete or absent.

    A replaced pack (with --force) is moved aside, never written into, and deleted only once the new one
    is in place; symlinks it holds are removed, not followed.
    """
    target.parent.mkdir(parents=True, exist_ok=True)
    _check_target(target, force=force)
    staging = Path(tempfile.mkdtemp(prefix=f".{target.name}.", dir=target.parent))
    old = None
    try:
        for rel, data in files.items():
            _write_file(staging / rel, data)
        _check_target(target, force=force)
        if target.exists():
            old = target.with_name(f".{target.name}.old-{secrets.token_hex(4)}")
            os.rename(target, old)
        os.rename(staging, target)
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        if old is not None and not target.exists():
            os.rename(old, target)
        raise
    if old is not None:
        shutil.rmtree(old, ignore_errors=True)


def private_reference_reason(state: Sitting) -> str | None:
    """Why the sitting holds private uploaded references (BYO ground truth), or None.

    Fails closed: any entry under the sitting's `_local/docs/` folder (even an unreadable one), or any check
    that ever cited a `reference` source or a docs.arco.local URL. The reason names no document.
    """
    folder = Path(DOCS_DIR) / safe_session_slug(state.session)
    try:
        if folder.is_symlink() or (folder.exists() and (not folder.is_dir() or any(folder.iterdir()))):
            return "reference documents were uploaded for it"
    except OSError:
        return "its uploaded reference documents could not be read"
    if state.private_references:
        return "its fact-checks cite uploaded reference documents"
    return None


# --------------------------------------------------------------------------------------------- main
def build_pack(sitting: str, *, cluster: str | None = None, prepared_for: str | None = None,
               session: str | None = None, out_root: Path = DEFAULT_OUT_ROOT, force: bool = False,
               dry_run: bool = False) -> dict:
    """Render the pack and return its manifest (also written as manifest.json unless dry_run)."""
    if bool(cluster) == bool(prepared_for):
        raise BriefError("pass exactly one of --cluster or --prepared-for")
    if cluster and cluster not in CLUSTERS:
        raise BriefError(f"unknown cluster {cluster!r}; use {', '.join(CLUSTERS)}")
    source, state, embedded = resolve_sitting(sitting, session)
    cfg = session_config(state.session, embedded)
    reason = private_reference_reason(state)
    if reason:
        raise BriefError(f"sitting {state.session!r} is private: {reason}. Outreach packs are never built from "
                         "private reference material; nothing was written")
    if cluster:
        lang, firms = CLUSTERS[cluster][0], list(CLUSTERS[cluster][1])
    else:
        firms = [re.sub(r"\s+", " ", prepared_for).strip()[:120]]
        if not firms[0]:
            raise BriefError("--prepared-for is empty")
        lang = "es" if cfg.source_language == "es" else "en"
    target = out_dir(out_root, f"{slugify(cfg.id, max_len=80)}-{cluster or slugify(firms[0])}")
    _check_target(target, force=force)

    report = export_report(state, cfg)
    facts = email_facts(state, cfg)
    files: dict[str, bytes] = {}
    targets = []
    for firm in firms:
        d = slugify(firm)
        names = {"docx": f"{d}/arco-briefing.docx", "html": f"{d}/arco-briefing.html",
                 "txt": f"{d}/flash-note.txt", "email": f"{d}/email-draft.txt"}
        if any(n in files for n in names.values()):
            raise BriefError(f"two firms share the folder {d!r}")
        files[names["docx"]] = render_briefing_docx(report, cfg, prepared_for=firm, prepared_by=PREPARED_BY)
        files[names["html"]] = render_briefing_html(report, cfg, prepared_for=firm,
                                                    prepared_by=PREPARED_BY).encode("utf-8")
        files[names["txt"]] = render_briefing_email(report, cfg, prepared_for=firm,
                                                    prepared_by=PREPARED_BY).encode("utf-8")
        attachments = [Path(names["docx"]).name, Path(names["html"]).name]
        files[names["email"]] = email_draft(firm, cfg, facts, lang, attachments).encode("utf-8")
        digests = {kind: {"path": path, "sha256": hashlib.sha256(files[path]).hexdigest()}
                   for kind, path in names.items()}
        targets.append({"firm": firm, "dir": d, "files": digests})

    manifest = {
        "generator": "scripts/trojan_brief.py",
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "sitting": cfg.id, "title": cfg.title, "house": cfg.house, "date": cfg.date,
        "source": str(source.relative_to(ROOT)) if _inside(source, ROOT) else source.name,
        "source_sha256": hashlib.sha256(source.read_bytes()).hexdigest(),
        "cluster": cluster, "email_language": lang, "out_dir": str(target),
        "send_rule": ("explicit prior permission only (LSSI-CE art. 21.1)" if lang == "es"
                      else "check PECR / national ePrivacy rules and the suppression list"),
        "stats": {"turns": facts["turns"], "claims": facts["claims"], "verdicts": facts["verdicts"]},
        "briefing": "recorded" if report["briefing"] else "none recorded",
        "sent": False, "targets": targets,
    }
    if not dry_run:
        files["manifest.json"] = (json.dumps(manifest, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
        write_pack(target, files, force=force)
    return manifest


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0],
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("sitting", help="sitting ID, or a file: .json dashboard snapshot/dossier, .jsonl hub log")
    who = ap.add_mutually_exclusive_group(required=True)
    who.add_argument("--cluster", choices=sorted(CLUSTERS), help="target-firm cluster from the sales kit")
    who.add_argument("--prepared-for", help="one named firm instead of a cluster")
    ap.add_argument("--session", help="sitting ID inside a multi-sitting .jsonl hub log")
    ap.add_argument("--out-root", type=Path, default=DEFAULT_OUT_ROOT, help="default: _local/outreach (git-ignored)")
    ap.add_argument("--force", action="store_true", help="replace an existing pack")
    ap.add_argument("--dry-run", action="store_true", help="print the plan, write nothing")
    args = ap.parse_args(argv)
    try:
        manifest = build_pack(args.sitting, cluster=args.cluster, prepared_for=args.prepared_for,
                              session=args.session, out_root=args.out_root, force=args.force, dry_run=args.dry_run)
    except BriefError as exc:
        print(f"trojan_brief: {exc}", file=sys.stderr)
        return 2
    print(f"{'would write' if args.dry_run else 'wrote'} {manifest['out_dir']} "
          f"(email {manifest['email_language'].upper()}, {len(manifest['targets'])} firm(s), "
          f"briefing {manifest['briefing']})")
    for t in manifest["targets"]:
        print(f"  {t['firm']}: " + ", ".join(Path(f["path"]).name for f in t["files"].values()))
    print("  drafts only: nothing was sent; review every file before use")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
