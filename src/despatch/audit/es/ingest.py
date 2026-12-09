"""Stage 1: deterministic ingestion (§3.2).

Commands (``python -m despatch.audit.es.ingest <cmd>``; ``main(argv)`` is the dispatcher entry point):

* ``list``      R1 pagination of S1, upsert ``norma``, histograms (drift vs. the 2026-12-08 reference is logged), and
                a ``snapshot`` row with ``corpus_count`` and ``list_sha256``.
* ``sweep``     S2 + S3 for every norm (25,012 calls at ≤ 5 req/s on the full corpus, R12); failures are recorded in
                ``ingest_error`` and the sweep continues; R4 mime errors and allowlist violations stop the run.
* ``texts``     S4 + S5 (+ S10 metadata) for the flagship statutes (§4.1); writes ``bloque``/``version``/FTS and the
                snapshot's ``flagship_blocks``/``flagship_expired_blocks``.
* ``sync``      R2 incremental: list with ``from``/``to`` (on ``fecha_actualizacion``), then re-pull S2–S5 for the
                changed norms (S4/S5 only for norms whose text is held or that are flagship).
* ``aeat``      S17/S18 manuals into ``external_doc`` (Lane B).
* ``relations`` the S8 relation-code dictionary (fails if a detector code is missing, R9).
* ``fixtures``  the whole Stage 1 over the recorded offline corpus (``load_fixture_corpus``).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import sys
from collections import Counter
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from . import config
from .boe_client import BoeClient, BoeError, HttpCache, HttpFetcher, MimeNotSupportedError, ymd
from .relations import RelationDictionary, iter_materias, load_relation_dictionary, normalise_references
from .store import Store, now_iso
from .xmltext import parse_diario_xml, parse_texto

log = logging.getLogger(__name__)

__all__ = [
    "ListReport", "SweepReport", "SyncReport", "TextsReport", "ingest_aeat", "ingest_list", "ingest_norma_analysis",
    "ingest_relation_dictionary", "ingest_sweep", "ingest_sync", "ingest_texto", "ingest_texts", "list_sha256",
    "load_fixture_corpus", "main", "new_run_id",
]


def new_run_id(prefix: str = "es") -> str:
    return f"{prefix}-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}"


def today_ymd() -> str:
    return date.today().strftime("%Y%m%d")


def list_sha256(rows: Iterable[dict]) -> str:
    """Order-independent hash of the list payload (canonical JSON of rows sorted by identificador)."""
    canon = sorted(json.dumps(r, ensure_ascii=False, sort_keys=True, separators=(",", ":")) for r in rows)
    return hashlib.sha256("\n".join(canon).encode("utf-8")).hexdigest()


def _texto(value: Any) -> str | None:
    if isinstance(value, dict):
        return value.get("texto")
    return value


# --------------------------------------------------------------------------------------------------------------
# list (S1)
# --------------------------------------------------------------------------------------------------------------
@dataclass
class ListReport:
    run_id: str
    rows: int
    page_lengths: list[int]
    list_sha256: str
    estado_consolidacion: dict[str, int]
    vigencia_agotada: dict[str, int]
    drift: list[str] = field(default_factory=list)


def _drift(name: str, measured: dict[str, int] | int, reference: dict[str, int] | int) -> list[str]:
    if isinstance(measured, int) or isinstance(reference, int):
        return [] if measured == reference else [f"{name}: measured {measured}, reference {reference}"]
    return [f"{name}[{k}]: measured {measured.get(k, 0)}, reference {v}" for k, v in reference.items()
            if measured.get(k, 0) != v]


def ingest_list(client: BoeClient, store: Store, *, page_size: int = config.LIST_PAGE_SIZE,
                run_id: str | None = None, started_at: str | None = None, reference_check: bool = True,
                from_: str | None = None, to: str | None = None, write_snapshot: bool = True) -> ListReport:
    run_id = run_id or new_run_id()
    started_at = started_at or now_iso()
    rows, lengths = client.list_all(page_size, from_=from_, to=to)
    store.upsert_norma_list_rows(rows)
    estado = Counter(_texto(r.get("estado_consolidacion")) or "?" for r in rows)
    vigencia = Counter(str(r.get("vigencia_agotada") or "?") for r in rows)
    digest = list_sha256(rows)
    report = ListReport(run_id=run_id, rows=len(rows), page_lengths=lengths, list_sha256=digest,
                        estado_consolidacion=dict(estado), vigencia_agotada=dict(vigencia))
    if reference_check and from_ is None and to is None:
        report.drift = (_drift("corpus_count", len(rows), config.REFERENCE_CORPUS_COUNT)
                        + _drift("estado_consolidacion", report.estado_consolidacion,
                                 config.REFERENCE_ESTADO_CONSOLIDACION)
                        + _drift("vigencia_agotada", report.vigencia_agotada, config.REFERENCE_VIGENCIA_AGOTADA))
        for line in report.drift:
            log.info("list drift (logged, not an error): %s", line)
    if write_snapshot:
        store.write_snapshot(run_id, started_at=started_at, corpus_count=len(rows), list_sha256=digest)
    return report


# --------------------------------------------------------------------------------------------------------------
# sweep (S2 + S3)
# --------------------------------------------------------------------------------------------------------------
@dataclass
class SweepReport:
    done: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    failed: dict[str, str] = field(default_factory=dict)


def ingest_norma_analysis(client: BoeClient, store: Store, identificador: str) -> None:
    """S2 (estatus_*) and S3 (relations with scope/por_resolucion, materias) for one norm."""
    store.set_metadatos(identificador, client.metadatos(identificador))
    analisis = client.analisis(identificador)
    store.replace_analisis(identificador, analisis, normalise_references(analisis), list(iter_materias(analisis)))


def _swept_ids(store: Store) -> set[str]:
    rows = store.conn.execute(
        "SELECT n.identificador FROM norma n JOIN norma_analisis a USING (identificador) "
        "WHERE n.metadatos_json IS NOT NULL")
    return {r[0] for r in rows}


def _is_fatal(exc: BaseException) -> bool:
    return isinstance(exc, (MimeNotSupportedError, config.HostNotAllowedError))


def ingest_sweep(client: BoeClient, store: Store, ids: Sequence[str] | None = None, *, only_missing: bool = False,
                 limit: int | None = None, run_id: str | None = None, strict: bool = False,
                 progress: Callable[[int, int, str], None] | None = None) -> SweepReport:
    ids = list(ids) if ids is not None else store.norma_ids()
    done_before = _swept_ids(store) if only_missing else set()
    report = SweepReport()
    todo = [i for i in ids if i not in done_before]
    report.skipped = [i for i in ids if i in done_before]
    if limit is not None:
        todo = todo[:limit]
    for n, identificador in enumerate(todo, 1):
        try:
            ingest_norma_analysis(client, store, identificador)
        except (BoeError, ValueError) as exc:
            if strict or _is_fatal(exc):
                raise
            report.failed[identificador] = str(exc)
            store.record_error("sweep", identificador, str(exc), run_id)
            log.warning("sweep failed for %s: %s", identificador, exc)
        else:
            report.done.append(identificador)
        if progress is not None:
            progress(n, len(todo), identificador)
    return report


# --------------------------------------------------------------------------------------------------------------
# texts (S4 + S5 + S10)
# --------------------------------------------------------------------------------------------------------------
@dataclass
class TextsReport:
    run_id: str
    on: str
    norms: list[str] = field(default_factory=list)
    blocks: int = 0
    versions: int = 0
    expired_blocks: int = 0
    indice_only: dict[str, list[str]] = field(default_factory=dict)
    xml_only: dict[str, list[str]] = field(default_factory=dict)
    failed: dict[str, str] = field(default_factory=dict)
    snapshot_blocks: int = 0
    snapshot_expired_blocks: int = 0


def ingest_texto(client: BoeClient, store: Store, identificador: str, *, with_diario: bool = True
                 ) -> tuple[int, int, list[str], list[str]]:
    """Ingest S4 + S5 (and S10) for one norm. Block IDs are copied from ``/texto/indice``, never synthesised (R6).

    Returns ``(blocks, versions, indice_only, xml_only)``.
    """
    indice = client.texto_indice(identificador)
    parsed = parse_texto(client.texto_xml(identificador))
    by_id: dict[str, Any] = {}
    for pb in parsed:
        if pb.id_bloque in by_id:
            raise ValueError(f"{identificador}: duplicate <bloque id={pb.id_bloque!r}> in /texto")
        by_id[pb.id_bloque] = pb
    bloques: list[dict[str, Any]] = []
    seen: set[str] = set()
    for entry in indice:
        id_bloque = entry.get("id")
        if not id_bloque or id_bloque in seen:
            raise ValueError(f"{identificador}: missing or duplicate block id in /texto/indice: {id_bloque!r}")
        seen.add(id_bloque)
        pb = by_id.get(id_bloque)
        bloques.append({
            "id_bloque": id_bloque, "ordinal": len(bloques), "titulo": entry.get("titulo"),
            "parent_heading": pb.parent_heading if pb else None,
            "fecha_actualizacion": entry.get("fecha_actualizacion"),          # YYYYMMDD in S4 (R5), raw
            "fecha_caducidad": pb.fecha_caducidad if pb else None,            # only in /texto XML (R7)
            "url": entry.get("url"),
        })
    indice_only = [b["id_bloque"] for b in bloques if b["id_bloque"] not in by_id]
    xml_only = [pb.id_bloque for pb in parsed if pb.id_bloque not in seen]
    for id_bloque in xml_only:          # kept (never dropped silently) but reported
        pb = by_id[id_bloque]
        bloques.append({"id_bloque": id_bloque, "ordinal": len(bloques), "titulo": pb.titulo,
                        "parent_heading": pb.parent_heading, "fecha_actualizacion": None,
                        "fecha_caducidad": pb.fecha_caducidad, "url": None})
    versions = [{"id_bloque": pb.id_bloque, "seq": v.seq, "id_norma": v.id_norma,
                 "fecha_publicacion": v.fecha_publicacion, "fecha_vigencia": v.fecha_vigencia, "tipo": pb.tipo,
                 "raw_xml": v.raw_xml, "text": v.text, "notas": v.notas or None, "text_sha256": v.text_sha256}
                for pb in parsed for v in pb.versions]
    store.replace_texto(identificador, bloques, versions)
    if with_diario:
        store.set_diario(identificador, parse_diario_xml(client.diario_xml(identificador)))
    if indice_only or xml_only:
        log.warning("%s: %d blocks only in /texto/indice, %d only in /texto", identificador, len(indice_only),
                    len(xml_only))
    return len(bloques), len(versions), indice_only, xml_only


def _snapshot_block_counts(store: Store, ids: Sequence[str], on: str) -> tuple[int, int]:
    marks = ",".join("?" * len(ids))
    if not ids:
        return 0, 0
    total = store.conn.execute(f"SELECT COUNT(*) FROM bloque WHERE identificador IN ({marks})", ids).fetchone()[0]
    expired = store.conn.execute(
        f"SELECT COUNT(*) FROM bloque WHERE identificador IN ({marks}) "
        "AND fecha_caducidad IS NOT NULL AND fecha_caducidad <= ?", (*ids, on)).fetchone()[0]
    return int(total), int(expired)


def ingest_texts(client: BoeClient, store: Store, ids: Sequence[str] = config.FLAGSHIP_IDS, *,
                 run_id: str | None = None, on: str | None = None, with_diario: bool = True,
                 strict: bool = False) -> TextsReport:
    on = on or today_ymd()
    if run_id is None:
        latest = store.latest_snapshot()
        run_id = latest["run_id"] if latest is not None else new_run_id()
    report = TextsReport(run_id=run_id, on=on)
    for identificador in ids:
        try:
            blocks, versions, indice_only, xml_only = ingest_texto(client, store, identificador,
                                                                   with_diario=with_diario)
        except (BoeError, ValueError) as exc:
            if strict or _is_fatal(exc):
                raise
            report.failed[identificador] = str(exc)
            store.record_error("texts", identificador, str(exc), run_id)
            log.warning("texts failed for %s: %s", identificador, exc)
            continue
        report.norms.append(identificador)
        report.blocks += blocks
        report.versions += versions
        if indice_only:
            report.indice_only[identificador] = indice_only
        if xml_only:
            report.xml_only[identificador] = xml_only
    report.expired_blocks = _snapshot_block_counts(store, report.norms, on)[1]
    total, expired = _snapshot_block_counts(store, list(ids), on)
    report.snapshot_blocks, report.snapshot_expired_blocks = total, expired
    store.set_snapshot_blocks(run_id, total, expired)
    if list(ids) == list(config.FLAGSHIP_IDS):
        for line in (_drift("flagship_blocks", total, config.REFERENCE_FLAGSHIP_BLOCKS)
                     + _drift("flagship_expired_blocks", expired, config.REFERENCE_FLAGSHIP_EXPIRED_BLOCKS)):
            log.info("texts drift (logged, not an error): %s", line)
    return report


# --------------------------------------------------------------------------------------------------------------
# sync (R2)
# --------------------------------------------------------------------------------------------------------------
@dataclass
class SyncReport:
    from_: str
    to: str
    changed: list[str] = field(default_factory=list)
    sweep: SweepReport | None = None
    texts: TextsReport | None = None


def ingest_sync(client: BoeClient, store: Store, from_: str, to: str, *, page_size: int = config.LIST_PAGE_SIZE,
                run_id: str | None = None, on: str | None = None) -> SyncReport:
    """List norms whose ``fecha_actualizacion`` falls in ``[from_, to]`` and re-pull S2–S5 for them."""
    with_text = {r[0] for r in store.conn.execute("SELECT DISTINCT identificador FROM bloque")}
    rows, _lengths = client.list_all(page_size, from_=from_, to=to)
    store.upsert_norma_list_rows(rows)
    changed = [r["identificador"] for r in rows]
    report = SyncReport(from_=from_, to=to, changed=changed)
    report.sweep = ingest_sweep(client, store, changed, run_id=run_id)
    text_ids = [i for i in changed if i in with_text or i in config.FLAGSHIP_IDS]
    if text_ids:
        report.texts = ingest_texts(client, store, text_ids, run_id=run_id, on=on)
    return report


# --------------------------------------------------------------------------------------------------------------
# S8 and AEAT
# --------------------------------------------------------------------------------------------------------------
def ingest_relation_dictionary(client: BoeClient, store: Store, *, require: bool = True) -> RelationDictionary:
    from .relations import DETECTOR_RELATION_CODES
    return load_relation_dictionary(client, store, required=DETECTOR_RELATION_CODES if require else None)


def ingest_aeat(client: BoeClient, store: Store, manuals: Sequence[str] = ("renta2025", "iva2026"), *,
                refresh: bool = False) -> dict[str, int]:
    from .sources import aeat
    return {key: len(aeat.ingest_manual(client.fetcher, store, key, refresh=refresh)) for key in manuals}


# --------------------------------------------------------------------------------------------------------------
# Offline fixture corpus: one stable entry point for every stage's tests
# --------------------------------------------------------------------------------------------------------------
def fixture_manifest(fixtures_dir: Path | str | None = None) -> dict[str, Any]:
    directory = Path(fixtures_dir or config.FIXTURE_CORPUS_DIR)
    return json.loads((directory / "manifest.json").read_text("utf-8"))


def load_fixture_corpus(store: Store | None = None, *, fixtures_dir: Path | str | None = None,
                        client: BoeClient | None = None) -> Store:
    """Run the whole Stage 1 over the recorded offline corpus (no network) and return the populated store.

    Uses the same client, parser and store code as a live run; ``FixtureTransport`` emulates R4 and fails loudly on
    any URL that is not in the manifest. Defaults to an in-memory store. Pass ``client`` (built with
    ``BoeClient.from_fixtures``) to inspect its HTTP log afterwards; it is then left open.
    """
    directory = Path(fixtures_dir or config.FIXTURE_CORPUS_DIR)
    params = fixture_manifest(directory)["ingest"]
    store = store if store is not None else Store(":memory:")
    own_client = client is None
    client = client if client is not None else BoeClient.from_fixtures(directory)
    try:
        ingest_relation_dictionary(client, store)
        ingest_list(client, store, page_size=params["page_size"], run_id=params["run_id"],
                    started_at=params["started_at"], reference_check=False)
        ingest_sweep(client, store, run_id=params["run_id"], strict=True)
        ingest_texts(client, store, params["texts"], run_id=params["run_id"], on=params["as_of"], strict=True)
        ingest_aeat(client, store, params["aeat"])
    finally:
        if own_client:
            client.close()
    return store


# --------------------------------------------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------------------------------------------
def _live_client(args: argparse.Namespace) -> BoeClient:
    fetcher = HttpFetcher(hosts=config.allowed_hosts(args.phase), cache=HttpCache(config.HTTP_CACHE_DIR),
                          log_path=config.HTTP_LOG_PATH)
    return BoeClient(fetcher, use_cache=args.cache)


def _print(obj: Any) -> None:
    def default(o: Any) -> Any:
        return o.__dict__ if hasattr(o, "__dict__") else str(o)
    print(json.dumps(obj, ensure_ascii=False, indent=2, default=default))


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="python -m despatch.audit.es.ingest", description=__doc__.split("\n\n")[0])
    p.add_argument("--db", default=str(config.DB_PATH), help="SQLite path (default: %(default)s)")
    p.add_argument("--phase", default="mvp", choices=sorted(config.PHASE_HOSTS), help="host allowlist phase")
    p.add_argument("--cache", action="store_true", help="read/write the disk cache for BOE payloads")
    p.add_argument("-v", "--verbose", action="store_true")
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("list")
    s.add_argument("--page-size", type=int, default=config.LIST_PAGE_SIZE)
    s.add_argument("--run-id")
    s = sub.add_parser("sweep")
    s.add_argument("--ids", nargs="*")
    s.add_argument("--only-missing", action="store_true")
    s.add_argument("--limit", type=int)
    s.add_argument("--run-id")
    s = sub.add_parser("texts")
    s.add_argument("--flagship", action="store_true", help="the 20 flagship statutes (default)")
    s.add_argument("--ids", nargs="*")
    s.add_argument("--on", help="in-force date for the expired-block count (YYYYMMDD, default today)")
    s.add_argument("--run-id")
    s = sub.add_parser("sync")
    yesterday = (date.today() - timedelta(days=1)).strftime("%Y%m%d")
    s.add_argument("--from", dest="from_", default=yesterday)
    s.add_argument("--to", default=yesterday)
    s.add_argument("--run-id")
    s = sub.add_parser("aeat")
    s.add_argument("--manual", nargs="*", default=["renta2025", "iva2026"])
    s.add_argument("--refresh", action="store_true", help="ignore cached manual pages")
    sub.add_parser("relations")
    s = sub.add_parser("fixtures")
    s.add_argument("--fixtures-dir", default=str(config.FIXTURE_CORPUS_DIR))
    return p


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    logging.basicConfig(level=logging.INFO if args.verbose else logging.WARNING, format="%(levelname)s %(message)s")
    store = Store(args.db)
    try:
        if args.cmd == "fixtures":
            load_fixture_corpus(store, fixtures_dir=args.fixtures_dir)
            _print({t: store.count(t) for t in ("norma", "relacion", "bloque", "version", "external_doc")})
            return 0
        client = _live_client(args)
        try:
            if args.cmd == "list":
                _print(ingest_list(client, store, page_size=args.page_size, run_id=args.run_id))
            elif args.cmd == "sweep":
                report = ingest_sweep(client, store, args.ids, only_missing=args.only_missing, limit=args.limit,
                                      run_id=args.run_id,
                                      progress=lambda n, t, i: n % 500 == 0 and log.warning("sweep %d/%d", n, t))
                _print({"done": len(report.done), "skipped": len(report.skipped), "failed": report.failed})
            elif args.cmd == "texts":
                ids = args.ids if args.ids else config.FLAGSHIP_IDS
                _print(ingest_texts(client, store, ids, run_id=args.run_id, on=args.on))
            elif args.cmd == "sync":
                client.use_cache = False       # R2: a sync must see today's payloads
                for name, value in (("--from", args.from_), ("--to", args.to)):
                    if ymd(value) != value:
                        raise SystemExit(f"{name} must be aaaammdd")
                _print(ingest_sync(client, store, args.from_, args.to, run_id=args.run_id))
            elif args.cmd == "aeat":
                _print(ingest_aeat(client, store, args.manual, refresh=args.refresh))
            elif args.cmd == "relations":
                d = ingest_relation_dictionary(client, store)
                _print({"anterior": len(d.anterior), "posterior": len(d.posterior)})
        finally:
            client.close()
    finally:
        store.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
