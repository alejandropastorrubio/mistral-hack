"""Spanish cross-reference grammar and resolver (§3.2): unit tests plus the golden precision/coverage gate.

Runs offline on stdlib only (no ``audit`` group needed). All corpora here are SYNTHETIC fixtures (see each
file's ``_provenance``): they reproduce the R6/R7 anomalies documented in the plan, not BOE text.
"""

from __future__ import annotations

import copy
import hashlib
import html
import json
import os
import re
import sqlite3
import unittest
from pathlib import Path

from despatch.audit.es import xrefs
from despatch.audit.es.xrefs import Resolver, block_key_from_title, ordinal_value, parse, scope_from_texto

FIXTURES = Path(__file__).resolve().parent / "fixtures"
SCHEMA = FIXTURES / "xrefs" / "schema_3_1.sql"
BOE_API = "https://www.boe.es/datosabiertos/api/legislacion-consolidada"

# ------------------------------------------------------------------------------------------------
# Fixture corpus loader (shared with test_detectors.py)

_ALPHABET = "abcdefghijklmnñopqrstuvwxyz"


def _letters(spec: str) -> list[str]:
    if "-" in spec:
        lo, hi = spec.split("-")
        return list(_ALPHABET[_ALPHABET.index(lo):_ALPHABET.index(hi) + 1])
    return [spec]


def structure_text(titulo: str, structure: list[str]) -> str:
    """Synthetic placeholder text with the given apartado/letter skeleton (``["1", "2:a-e", ":y"]``)."""
    lines = [f"{titulo.strip()}. Contenido sintético."]
    if not structure:
        lines.append("Contenido sintético sin apartados numerados.")
    for item in structure:
        ap, _, lets = item.partition(":")
        if ap:
            lines.append(f"{ap}. Contenido sintético del apartado" + (":" if lets else "."))
        if lets:
            for le in _letters(lets):
                lines.append(f"{le}) Contenido sintético de la letra.")
    return "\n".join(lines)


def norm_hash(text: str) -> str:
    return hashlib.sha256(re.sub(r"\s+", " ", text).strip().encode("utf-8")).hexdigest()


def _raw_xml(text: str, v: dict, notas: str | None) -> str:
    attrs = (f'id_norma="{v.get("id_norma") or ""}" fecha_publicacion="{v.get("fp") or ""}" '
             f'fecha_vigencia="{v.get("fv") or ""}"')
    body = "".join(f'<p class="parrafo">{html.escape(line, quote=False)}</p>' for line in text.split("\n"))
    if v.get("raw_extra"):
        body += v["raw_extra"]
    if notas:
        body += f'<blockquote><p class="nota_pie">{html.escape(notas, quote=False)}</p></blockquote>'
    return f"<version {attrs}>{body}</version>"


def _insert(conn: sqlite3.Connection, table: str, row: dict) -> None:
    cols = ", ".join(row)
    conn.execute(f"INSERT INTO {table} ({cols}) VALUES ({', '.join('?' * len(row))})", tuple(row.values()))


def _exec_schema(conn: sqlite3.Connection) -> None:
    sql = SCHEMA.read_text(encoding="utf-8")
    try:
        conn.executescript(sql)
    except sqlite3.OperationalError:  # FTS5 not compiled in: drop the virtual table, keep the rest
        conn.executescript(re.sub(r"CREATE VIRTUAL TABLE.*?;", "", sql, flags=re.S))
    # Stage 1's raw S3 store (store.py, not in the §3.1 DDL): registry evidence for GRAPH packages reads it.
    conn.execute("CREATE TABLE IF NOT EXISTS norma_analisis ("
                 "identificador TEXT PRIMARY KEY, analisis_json TEXT NOT NULL, fetched_at TEXT NOT NULL)")


def metadatos_record(row: dict) -> dict:
    """The S2 ``data[0]`` record a fixture norm's columns were normalised from (same values, official paths)."""
    rec = {k: row[k] for k in ("identificador", "titulo", "fecha_disposicion", "fecha_publicacion", "fecha_vigencia",
                               "vigencia_agotada", "estatus_derogacion", "estatus_anulacion", "fecha_actualizacion")
           if row.get(k) is not None}
    rec["rango"] = {"texto": row["rango_texto"]}
    rec["estado_consolidacion"] = {"texto": row["estado_consolidacion_texto"]}
    return rec


def analisis_record(relations: list[dict]) -> dict:
    """The S3 ``data[0]`` record holding a norm's own ``relacion`` rows (R8 shape: lists under each direction)."""
    refs: dict = {}
    for r in relations:
        entry = {"id_norma": r["id_norma"], "relacion": {"codigo": str(r["codigo"]), "texto": r.get("relacion_texto")},
                 "texto": r.get("texto", "")}
        plural = "anteriores" if r["direction"] == "anterior" else "posteriores"
        refs.setdefault(plural, {}).setdefault(r["direction"], []).append(entry)
    return {"referencias": refs}


def build_db(corpus: dict, conn: sqlite3.Connection | None = None) -> sqlite3.Connection:
    """Load a compact fixture corpus into the §3.1 tables (in memory unless ``conn`` is given)."""
    conn = conn or sqlite3.connect(":memory:")
    _exec_schema(conn)
    for n in corpus.get("norms", []):
        ident = n["identificador"]
        fd = n.get("fecha_disposicion")
        fp = n.get("fecha_publicacion", fd)
        fv = n.get("fecha_vigencia", fp)
        ambito = n.get("ambito", "1")
        upd = n.get("fecha_actualizacion_ymd", "20261201")
        row = {
            "identificador": ident, "fecha_actualizacion": upd + "T000000Z", "fecha_actualizacion_ymd": upd,
            "fecha_disposicion": fd, "fecha_publicacion": fp, "fecha_vigencia": fv,
            "numero_oficial": n.get("numero_oficial"), "titulo": n.get("titulo", ident),
            "diario": "Boletín Oficial del Estado", "ambito_codigo": ambito,
            "ambito_texto": "Estatal" if ambito == "1" else "Autonómico", "departamento_texto": n.get("departamento"),
            "rango_texto": n.get("rango", "Ley"), "vigencia_agotada": n.get("vigencia_agotada", "N"),
            "estado_consolidacion_texto": n.get("estado_consolidacion", "Finalizado"),
            "estatus_derogacion": n.get("estatus_derogacion", "N"),
            "estatus_anulacion": n.get("estatus_anulacion", "N"),
            "list_json": "{}", "fetched_at": "fixture",
        }
        row["metadatos_json"] = json.dumps(metadatos_record(row), ensure_ascii=False)
        _insert(conn, "norma", row)
        for ordinal, b in enumerate(n.get("blocks", [])):
            _insert(conn, "bloque", {
                "identificador": ident, "id_bloque": b["id"], "ordinal": ordinal, "titulo": b["titulo"],
                "titulo_norm": b["titulo"].strip().casefold(), "parent_heading": b.get("parent"),
                "fecha_actualizacion": "20261201", "fecha_caducidad": b.get("caducidad"),
                "url": f"{BOE_API}/id/{ident}/texto/bloque/{b['id']}",
            })
            versions = b.get("versions") or [{
                "fv": b.get("fv", fv), "fp": b.get("fp", fp), "id_norma": b.get("id_norma", ident),
                **{k: b[k] for k in ("text", "structure", "notas", "raw_extra") if k in b},
            }]
            for seq, v in enumerate(versions):
                text = v["text"] if "text" in v else structure_text(b["titulo"], v.get("structure", []))
                _insert(conn, "version", {
                    "identificador": ident, "id_bloque": b["id"], "seq": seq, "id_norma": v.get("id_norma", ident),
                    "fecha_publicacion": v.get("fp"), "fecha_vigencia": v.get("fv") or None, "tipo": "precepto",
                    "raw_xml": _raw_xml(text, v, v.get("notas")), "text": text, "notas": v.get("notas"),
                    "text_sha256": norm_hash(text),
                })
    # every fixture norm was swept, so each has an S3 record (empty ``referencias`` when it has no relations)
    owners: dict[str, list[dict]] = {n["identificador"]: [] for n in corpus.get("norms", [])}
    for r in corpus.get("relations", []):
        owners.setdefault(r["identificador"], []).append(r)
    for owner, rels in owners.items():
        _insert(conn, "norma_analisis", {"identificador": owner, "fetched_at": "fixture",
                                         "analisis_json": json.dumps(analisis_record(rels), ensure_ascii=False)})
    for r in corpus.get("relations", []):
        _insert(conn, "relacion", {
            "identificador": r["identificador"], "direction": r["direction"], "id_norma": r["id_norma"],
            "relacion_codigo": r["codigo"], "relacion_texto": r.get("relacion_texto"), "texto": r.get("texto", ""),
            "scope_json": json.dumps(r["scope"]) if "scope" in r else None, "por_resolucion": r.get("por_resolucion"),
        })
    for d in corpus.get("external_docs", []):
        _insert(conn, "external_doc", {
            "doc_id": d["doc_id"], "lane": d.get("lane", "B"), "source": d["source"],
            "url": d.get("url", "https://sede.agenciatributaria.gob.es/fixture.html"), "lang": "es",
            "fetched_at": "fixture", "segment_id": d.get("segment_id", d["doc_id"]), "text": d["text"],
            "attribution": "AEAT", "escape_depth": 0,
        })
    conn.commit()
    return conn


def merge_corpora(*parts: dict) -> dict:
    """Merge fixture fragments; a later norm with the same identificador extends or overrides the earlier one."""
    out: dict = {"norms": [], "relations": [], "external_docs": []}
    by_id: dict[str, dict] = {}
    for part in parts:
        for n in part.get("norms", []):
            n = copy.deepcopy(n)
            if n["identificador"] in by_id:
                cur = by_id[n["identificador"]]
                blocks = {b["id"]: b for b in cur.get("blocks", [])}
                for b in n.pop("blocks", []):
                    blocks[b["id"]] = b
                cur.update(n)
                cur["blocks"] = list(blocks.values())
            else:
                by_id[n["identificador"]] = n
                out["norms"].append(n)
        out["relations"] += copy.deepcopy(part.get("relations", []))
        out["external_docs"] += copy.deepcopy(part.get("external_docs", []))
    return out


def load_json(*parts: str) -> dict:
    return json.loads((FIXTURES.joinpath(*parts)).read_text(encoding="utf-8"))


# ------------------------------------------------------------------------------------------------
# Golden evaluation


def _anchor_span(text: str, anchor: str, nth: int = 1) -> tuple[int, int]:
    pos = -1
    for _ in range(nth):
        pos = text.find(anchor, pos + 1)
        if pos < 0:
            raise AssertionError(f"anchor {anchor!r} not found in {text!r}")
    return pos, pos + len(anchor)


def evaluate_goldens(conn: sqlite3.Connection, goldens: list[dict], as_of: str) -> dict:
    """Score the resolver against hand labels. Abstentions (predicted ``ambiguous`` on a resolvable label)
    are excluded from precision and counted against coverage; spurious answered predictions count as wrong."""
    resolver = Resolver(conn, as_of)
    stats = {"expected": 0, "predicted": 0, "correct": 0, "wrong": 0, "abstained": 0, "missed": 0,
             "spurious": 0, "spurious_ambiguous": 0, "flag_pred": 0, "flag_correct": 0, "failures": []}
    for g in goldens:
        text = g["text"]
        refs = parse(text)
        res = resolver.resolve_all(refs, g["src"], g["bloque"])
        preds = list(zip(refs, res))
        stats["predicted"] += len(preds)
        used: set[int] = set()
        for exp in g["refs"]:
            stats["expected"] += 1
            a0, a1 = _anchor_span(text, exp["anchor"], exp.get("nth", 1))
            match = next((i for i, (r, _) in enumerate(preds)
                          if i not in used and r.char_start < a1 and a0 < r.char_end), None)
            if match is None:
                stats["missed"] += 1
                stats["failures"].append((g["id"], "missed", exp["anchor"], exp["resolution"], None))
                continue
            used.add(match)
            ref, got = preds[match]
            want = (exp["resolution"], exp["tgt"], exp["bloque"], exp["apartado"])
            have = (got.resolution, got.tgt_identificador, got.tgt_bloque, got.tgt_apartado)
            is_flag = got.resolution in ("null", "derogado", "caducado")
            stats["flag_pred"] += is_flag
            ok = (have[0] == want[0] == "ambiguous") or have == want or (
                want[0] == "external" and have[0] == "external" and want[1] is None)
            if ok:
                stats["correct"] += 1
                stats["flag_correct"] += is_flag
            elif got.resolution == "ambiguous":
                stats["abstained"] += 1
                stats["failures"].append((g["id"], "abstained", exp["anchor"], want, got.reason))
            else:
                stats["wrong"] += 1
                stats["failures"].append((g["id"], "wrong", exp["anchor"], want, (have, got.reason)))
        for i, (ref, got) in enumerate(preds):
            if i in used:
                continue
            if got.resolution == "ambiguous":
                stats["spurious_ambiguous"] += 1
            else:
                stats["spurious"] += 1
                stats["flag_pred"] += got.resolution in ("null", "derogado", "caducado")
                stats["failures"].append((g["id"], "spurious", ref.span, None, got.resolution))
    answered = stats["correct"] + stats["wrong"] + stats["spurious"]
    stats["precision"] = stats["correct"] / answered if answered else 1.0
    stats["coverage"] = stats["correct"] / stats["expected"] if stats["expected"] else 1.0
    stats["flag_precision"] = stats["flag_correct"] / stats["flag_pred"] if stats["flag_pred"] else 1.0
    return stats


def format_report(stats: dict) -> str:
    lines = [
        f"xref goldens: expected={stats['expected']} predicted={stats['predicted']} correct={stats['correct']} "
        f"wrong={stats['wrong']} spurious={stats['spurious']} abstained={stats['abstained']} missed={stats['missed']}",
        f"precision={stats['precision']:.3f} coverage={stats['coverage']:.3f} "
        f"flag_precision={stats['flag_precision']:.3f} (flags predicted={stats['flag_pred']})",
    ]
    lines += [f"  {f}" for f in stats["failures"]]
    return "\n".join(lines)


class GoldenGateTests(unittest.TestCase):
    """G3-style gate on the 100+ synthetic goldens (precision ≥ 98 % before any detector runs)."""

    @classmethod
    def setUpClass(cls):
        cls.corpus = load_json("xrefs", "corpus.json")
        cls.golden_doc = load_json("xrefs", "goldens.json")
        cls.conn = build_db(cls.corpus)
        cls.stats = evaluate_goldens(cls.conn, cls.golden_doc["goldens"], cls.golden_doc["as_of"])
        if os.environ.get("XREF_GOLDEN_REPORT"):
            print("\n" + format_report(cls.stats))

    def test_at_least_100_hand_labelled_references(self):
        self.assertGreaterEqual(self.stats["expected"], 100)
        self.assertGreaterEqual(len(self.golden_doc["goldens"]), 100)

    def test_goldens_cover_every_r6_anomaly(self):
        tags = {t for g in self.golden_doc["goldens"] for t in g["tags"]}
        for needed in ("cc_a1_art2", "lau_a4_5", "lau_a2_2", "lau_da_2", "lgss_a2_5", "cc_primera_primera2",
                       "grouped_block", "alias_no_numero", "numero_collision", "expired_block", "null_fecha_vigencia",
                       "same_fecha_vigencia_versions", "negative", "liva_composite", "ordinal_absent",
                       "quoted_replacement"):
            self.assertIn(needed, tags)

    def test_quoted_replacement_wording_never_resolves_against_the_amending_norm(self):
        resolver = Resolver(self.conn, self.golden_doc["as_of"])
        seen = 0
        for g in self.golden_doc["goldens"]:
            refs = parse(g["text"])
            for ref, res in zip(refs, resolver.resolve_all(refs, g["src"], g["bloque"])):
                if ref.context == "quoted" and ref.kind != "norma" and ref.qualifier != "external":
                    seen += 1
                    self.assertEqual(res.resolution, "ambiguous", (g["id"], ref.span))
        self.assertGreater(seen, 0)

    def test_precision_meets_g3_bar(self):
        self.assertGreaterEqual(self.stats["precision"], 0.98, format_report(self.stats))

    def test_flagging_resolutions_are_precise(self):
        # null/derogado/caducado are what REF-NULL/REF-DER/GUIA-REF fire on: a wrong one is a false positive.
        self.assertGreaterEqual(self.stats["flag_precision"], 0.98, format_report(self.stats))

    def test_coverage_floor(self):
        # Honest floor, not a target: abstentions and misses are listed in the report.
        self.assertGreaterEqual(self.stats["coverage"], 0.85, format_report(self.stats))

    def test_anchors_are_well_formed(self):
        for g in self.golden_doc["goldens"]:
            for exp in g["refs"]:
                _anchor_span(g["text"], exp["anchor"], exp.get("nth", 1))
                self.assertIn(exp["resolution"], xrefs.RESOLUTIONS)


# ------------------------------------------------------------------------------------------------
# Unit tests


class GrammarTests(unittest.TestCase):
    def test_ordinals(self):
        cases = {"primera": 1, "unica": 1, "decima": 10, "undecima": 11, "duodecima": 12, "decimotercera": 13,
                 "decima tercera": 13, "vigesima": 20, "vigesima tercera": 23, "vigesimotercera": 23,
                 "cuadragesima segunda": 42, "centesima": 100, "3.ª": 3, "12": 12}
        for word, value in cases.items():
            self.assertEqual(ordinal_value(word), value, word)

    def test_block_keys_never_come_from_ids(self):
        self.assertEqual(block_key_from_title("Artículo 249 quater "), ("art", 249, "quater"))
        self.assertEqual(block_key_from_title("Artículo 44"), ("art", 44, ""))
        self.assertEqual(block_key_from_title("Artículos 127 a 130"), ("art-range", 127, "", 130, ""))
        self.assertEqual(block_key_from_title("Disposición adicional duodécima"), ("da", 12, ""))
        self.assertEqual(block_key_from_title("Disposición derogatoria única"), ("dd", 1, ""))
        self.assertEqual(block_key_from_title("Primera", "Disposiciones transitorias"), ("dt", 1, ""))
        self.assertEqual(block_key_from_title("Primera", "Disposiciones adicionales"), ("da", 1, ""))
        self.assertIsNone(block_key_from_title("Primera"))
        self.assertIsNone(block_key_from_title("Título preliminar"))

    def test_spans_point_into_original_text(self):
        text = "según el artículo 19.2 f) de la Ley del IRPF y la disposición adicional vigésima tercera"
        for ref in parse(text):
            self.assertEqual(text[ref.char_start:ref.char_end], ref.span)

    def test_thousands_separator_is_an_article_number(self):
        (ref,) = parse("el artículo 1.902 del Código Civil")
        self.assertEqual(ref.key, ("art", 1902, ""))
        self.assertIsNone(ref.apartado)
        (ref,) = parse("el artículo 12.3 de esta ley")
        self.assertEqual((ref.key, ref.apartado), (("art", 12, ""), "3"))

    def test_disposition_list_stops_at_masculine_ordinal(self):
        refs = parse("las disposiciones adicionales primera y segunda, segundo párrafo")
        self.assertEqual([r.key for r in refs], [("da", 1, ""), ("da", 2, "")])

    def test_amounts_and_dates_are_not_articles(self):
        refs = parse("conforme al artículo 5 y 1.000 euros, antes del 1 de enero de 2027")
        self.assertEqual([r.key for r in refs], [("art", 5, "")])

    def test_scope_from_texto(self):
        self.assertEqual(scope_from_texto(""), [])
        self.assertEqual(scope_from_texto(None), [])
        self.assertEqual(scope_from_texto(", por Resolución de 26 de noviembre de 2026"), [])
        self.assertIn("art:12.3", scope_from_texto("art. 12.3"))
        self.assertTrue(scope_from_texto("el anexo I"))
        self.assertTrue(scope_from_texto("el título II"))
        labels = set(scope_from_texto("los arts. 5 y 6 y la disposición adicional 2"))
        self.assertLessEqual({"art:5", "art:6", "da:2"}, labels)
        self.assertIs(xrefs.relation_scope, scope_from_texto)

    def test_liva_composite_references(self):
        cases = {
            "el artículo 20.Uno.16.º de la Ley 37/1992": ("art:20.Uno.16.º", ("art", 20, ""), "Uno", ("16.º",)),
            "el artículo 91.uno.1.6.º": ("art:91.Uno.1.6.º", ("art", 91, ""), "Uno", ("1", "6.º")),
            "el artículo 91.Dos.1.1.º": ("art:91.Dos.1.1.º", ("art", 91, ""), "Dos", ("1", "1.º")),
            "el artículo 69.3.2.º": ("art:69.3.2.º", ("art", 69, ""), "3", ("2.º",)),
            "el artículo 7.Dos": ("art:7.Dos", ("art", 7, ""), "Dos", ()),
        }
        for text, (label, key, apartado, sub) in cases.items():
            with self.subTest(text=text):
                (ref,) = parse(text)
                self.assertEqual((ref.label, ref.key, ref.apartado, ref.subdivision), (label, key, apartado, sub))
                self.assertEqual(text[ref.char_start:ref.char_end], ref.span)
        refs = parse("los artículos 20.Uno.16.º y 91.Uno.1.6.º de la Ley 37/1992, de 28 de diciembre")
        self.assertEqual([r.label for r in refs], ["art:20.Uno.16.º", "art:91.Uno.1.6.º"])
        self.assertEqual({r.qualifier for r in refs}, {"external"})
        (ref,) = parse("el artículo 91.Uno.1.6.º, letra b)")
        self.assertEqual(ref.label, "art:91.Uno.1.6.º.b)")

    def test_replacement_wording_is_marked_and_masked(self):
        text = ("Uno. El artículo 9 de la Ley 4/2005 queda redactado como sigue:\n«Artículo 9.\n1. Conforme al "
                "artículo 12 de esta ley, el Gobierno aprobará el plan.\n» 2. Sigue el mismo texto citado.»\n"
                "Dos. Se publicará en el «Boletín Oficial del Estado» según el artículo 4.")
        kinds = [k for k, _, _ in xrefs.replacement_spans(text)]
        self.assertEqual(kinds, ["lead_in", "quoted"])  # the «Boletín Oficial del Estado» quote is ordinary
        contexts = {r.span: r.context for r in parse(text)}
        self.assertEqual(contexts["artículo 9"], "lead_in")
        self.assertEqual(contexts["artículo 12"], "quoted")
        self.assertEqual(contexts["artículo 4"], "")
        masked = xrefs.mask_replacement_text(text)
        self.assertEqual(len(masked), len(text))
        self.assertEqual(masked.count("\n"), text.count("\n"))
        self.assertNotIn("Gobierno aprobará", masked)
        self.assertNotIn("Sigue el mismo", masked)  # a line-opening » continues the quote, it does not close it
        self.assertIn("«Boletín Oficial del Estado»", masked)
        self.assertEqual(xrefs.mask_replacement_text("Sin comillas."), "Sin comillas.")

    def test_scope_never_reads_partial_wording_as_whole_norm(self):
        from despatch.audit.es import relations

        partial = ["lo indicado", "DEROGA lo indicado", "la DA 3ª", "la D.A. 3.ª", "la disp. adic. tercera",
                   "en la forma indicada", "los preceptos indicados", "con la salvedad indicada",
                   "lo indicado, por Resolución de 2 de marzo de 2026", "parcialmente"]
        for texto in partial:
            with self.subTest(texto=texto):
                self.assertTrue(scope_from_texto(texto))
                self.assertEqual(relations.extract_scope(texto), scope_from_texto(texto))
        self.assertIn("da:3", scope_from_texto("la DA 3ª"))
        self.assertIn("da:3", scope_from_texto("la D.A. 3.ª"))
        for texto in ("", "DEROGA", ", por Resolución de 26 de noviembre de 2026"):
            self.assertEqual(scope_from_texto(texto), [], texto)
        self.assertEqual(scope_from_texto("la DA del registro"), [])  # folded "da" alone is no disposition

    def test_por_resolucion(self):
        self.assertTrue(xrefs.por_resolucion(", por Resolución de 26 de noviembre de 2026"))
        self.assertFalse(xrefs.por_resolucion("art. 5"))
        self.assertFalse(xrefs.por_resolucion(None))

    def test_repeal_marker_only(self):
        self.assertEqual(xrefs.is_repeal_marker_only(None, "Artículos 127 a 130.\n(Derogados)"), "(Derogados)")
        self.assertEqual(xrefs.is_repeal_marker_only(None, "Artículo 12. Objeto.\n(Derogado)"), "(Derogado)")
        self.assertEqual(xrefs.is_repeal_marker_only(None, "Primera.\n(Sin contenido)"), "(Sin contenido)")
        self.assertIsNone(xrefs.is_repeal_marker_only(None, "Artículo 30.\n1. Texto.\n3. (Suprimido)\n4. Texto."))
        raw = ('<version><p class="articulo">Artículo 9.</p><p class="parrafo">(Derogado)</p>'
               '<blockquote><p class="nota_pie">Se deroga por la Ley 2/2011. Texto extenso de la nota.</p>'
               '</blockquote></version>')
        self.assertEqual(xrefs.is_repeal_marker_only(raw), "(Derogado)")


class ResolverDbTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.conn = build_db(load_json("xrefs", "corpus.json"))

    def test_in_force_version_r7_ties_and_null_vigencia(self):
        v = xrefs.in_force_version(self.conn, "BOE-A-2006-20764", "a24", "20261208")
        self.assertEqual(v["seq"], 1)
        v = xrefs.in_force_version(self.conn, "BOE-A-2006-20764", "a24", "20270101")
        self.assertEqual(v["seq"], 3)  # same fecha_vigencia: later fecha_publicacion wins, then seq
        v = xrefs.in_force_version(self.conn, "BOE-A-1889-4763", "art56", "20261208")
        self.assertEqual(v["seq"], 0)  # the NULL-vigencia version is never in force

    def test_in_force_versions_excludes_expired_blocks(self):
        ids = {(v["identificador"], v["id_bloque"]) for v in xrefs.in_force_versions(self.conn, "20261208")}
        self.assertNotIn(("BOE-A-1889-4763", "sprimera"), ids)
        self.assertIn(("BOE-A-1889-4763", "primera"), ids)
        ids = {(v["identificador"], v["id_bloque"])
               for v in xrefs.in_force_versions(self.conn, "20261208", include_expired=True)}
        self.assertIn(("BOE-A-1889-4763", "sprimera"), ids)

    def test_extract_skips_headings_and_persists(self):
        rows = xrefs.extract(self.conn, "20261208")
        # every block heading ("Artículo 7. Contenido sintético.") would be a self-reference if not skipped
        self.assertFalse([r for r in rows if r.char_start == 0])
        n = xrefs.persist(self.conn, rows)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM xref").fetchone()[0], n)

    def test_ambiguous_never_derived_from_block_ids(self):
        resolver = Resolver(self.conn, "20261208")
        (ref,) = parse("el artículo 45")
        res = resolver.resolve(ref, "BOE-A-1994-26003", "a4")
        self.assertEqual(res.resolution, "null")  # 'a4-5' is Artículo 44: an ID never stands in for a number

    def test_schema_matches_store_when_available(self):
        try:
            from despatch.audit.es import store
        except Exception as exc:  # pragma: no cover - store is another module's responsibility
            self.skipTest(f"store unavailable: {exc}")
        conn = sqlite3.connect(":memory:")
        conn.executescript(store.SCHEMA_SQL)
        for table in ("norma", "relacion", "bloque", "version", "xref", "external_doc", "flag", "stage_event"):
            mine = [r[1] for r in self.conn.execute(f"PRAGMA table_info({table})")]
            theirs = [r[1] for r in conn.execute(f"PRAGMA table_info({table})")]
            self.assertEqual(mine, theirs, table)


if __name__ == "__main__":
    unittest.main()
