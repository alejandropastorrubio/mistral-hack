"""<bloque>/<version> parsing, safe XML, the in-force rule (R7) and its SQL twin in the store (§3.1)."""

from __future__ import annotations

import unittest
from pathlib import Path

from despatch.audit.es import xmltext
from despatch.audit.es.store import Store
from despatch.audit.es.xmltext import (
    UnsafeXMLError,
    extract_text,
    parse_bloque,
    parse_diario_xml,
    parse_texto,
    parse_xml,
    text_sha256,
    version_at,
)

CORPUS = Path(__file__).resolve().parent / "fixtures" / "corpus"
LIRPF, CC, LGSS, LAU = "BOE-A-2006-20764", "BOE-A-1889-4763", "BOE-A-2015-11724", "BOE-A-1994-26003"


def _texto(identificador: str) -> bytes:
    return (CORPUS / "boe" / "texto" / f"{identificador}.xml").read_bytes()


def _blocks(identificador: str) -> dict[str, xmltext.ParsedBloque]:
    return {b.id_bloque: b for b in parse_texto(_texto(identificador))}


class VersionParsingTest(unittest.TestCase):
    def test_seq_is_document_order_and_same_fecha_vigencia_is_kept(self):
        a24 = _blocks(LIRPF)["a24"]
        self.assertEqual([v.seq for v in a24.versions], [0, 1, 2, 3])
        self.assertEqual([v.fecha_vigencia for v in a24.versions], ["20070101", "20261002", "20270101", "20270101"])
        self.assertEqual(a24.versions[2].id_norma, "BOE-A-2026-20266")
        self.assertEqual(a24.versions[3].id_norma, "BOE-A-2026-20823")
        self.assertEqual(a24.tipo, "precepto")

    def test_raw_xml_is_the_verbatim_byte_slice(self):
        data = _texto(LIRPF)
        for v in _blocks(LIRPF)["a24"].versions:
            self.assertTrue(v.raw_xml.startswith("<version "))
            self.assertTrue(v.raw_xml.endswith("</version>"))
            self.assertIn(v.raw_xml.encode("utf-8"), data)

    def test_empty_fecha_vigencia_is_none(self):
        art56 = _blocks(CC)["art56"]
        self.assertIsNone(art56.versions[1].fecha_vigencia)
        self.assertEqual(art56.versions[1].id_norma, "BOE-A-2015-7391")

    def test_fecha_caducidad_read_from_bloque(self):
        blocks = _blocks(CC)
        self.assertEqual(blocks["sprimera"].fecha_caducidad, "19810708")
        self.assertEqual(blocks["a127"].fecha_caducidad, "19810708")
        self.assertIsNone(blocks["a1"].fecha_caducidad)

    def test_block_ids_are_copied_verbatim(self):
        self.assertIn("art2", _blocks(CC))
        self.assertIn("a1", _blocks(CC))
        self.assertEqual(set(_blocks(LAU)), {"a10", "a2-2", "a4-5", "da", "da-2"})
        self.assertEqual(_blocks(LGSS)["a2-5"].titulo, "Artículo 249 quater ")

    def test_parent_heading_separates_repeated_ordinals(self):
        blocks = _blocks(CC)
        self.assertEqual(blocks["primera"].titulo, blocks["primera-2"].titulo)
        self.assertEqual(blocks["primera"].parent_heading, "Disposiciones transitorias")
        self.assertEqual(blocks["primera-2"].parent_heading, "Disposiciones adicionales")

    def test_bloque_endpoint_matches_texto(self):
        single = parse_bloque((CORPUS / "boe" / "bloque" / f"{LIRPF}_a24.xml").read_bytes())
        full = _blocks(LIRPF)["a24"]
        self.assertEqual(single.id_bloque, "a24")
        self.assertEqual([v.text_sha256 for v in single.versions], [v.text_sha256 for v in full.versions])

    def test_parse_bloque_requires_exactly_one(self):
        with self.assertRaises(ValueError):
            parse_bloque(_texto(LIRPF))


class TextExtractionTest(unittest.TestCase):
    def test_notes_are_kept_apart(self):
        a99 = _blocks(LIRPF)["a99"].versions[0]
        self.assertNotIn("Se modifica el apartado 2", a99.text)
        self.assertNotIn("Redacción anterior", a99.text)
        self.assertIn("Se modifica el apartado 2", a99.notas)
        self.assertIn("Redacción anterior", a99.notas)          # nota_pie_2
        self.assertIn("artículo 24 de esta Ley", a99.text)     # inline link text kept
        self.assertEqual(a99.text.split("\n")[0],
                         "Artículo 99. Obligación de practicar retenciones e ingresos a cuenta.")

    def test_strong_inciso_stays_in_text_and_raw_xml(self):
        a9 = _blocks(CC)["a9"].versions[0]
        self.assertIn("<strong>, y en su defecto la del marido</strong>", a9.raw_xml)
        self.assertIn("nacionalidad, y en su defecto la del marido, conforme", a9.text)
        self.assertIn("inconstitucional y nulo", a9.notas)
        self.assertNotIn("inconstitucional", a9.text)

    def test_no_desde_blockquote_is_editorial(self):
        a9 = _blocks(CC)["a9"].versions[0]
        self.assertNotIn("Texto conservado solo a efectos informativos", a9.text)
        self.assertIn("Texto conservado solo a efectos informativos", a9.notas)

    def test_repeal_markers_survive(self):
        derogados = _blocks(LGSS)["as127a130"].versions[1]
        self.assertIn("(Derogados)", derogados.raw_xml)
        self.assertEqual(derogados.text.split("\n")[-1], "(Derogados)")
        self.assertIn("(Sin contenido)", _blocks(LGSS)["a3"].versions[1].text)

    def test_consolidation_artefact_is_not_cleaned(self):
        self.assertTrue(_blocks(LIRPF)["a24"].versions[3].text.endswith('obtenidos."'))

    def test_structure_aware_paragraphs(self):
        el = parse_xml('<version><p class="parrafo">Uno <em>dos</em>\n   tres</p><p>cuatro<br/>cinco</p>'
                       '<table><tr><td>a</td><td>b</td></tr></table><span class="foo nota_x">nota</span>'
                       'cola</version>')
        text, notas = extract_text(el)
        self.assertEqual(text, "Uno dos tres\ncuatro\ncinco\na b\ncola")
        self.assertEqual(notas, "nota")

    def test_hash_ignores_whitespace_only(self):
        self.assertEqual(text_sha256("a  b\n c d"), text_sha256(" a b c d "))
        self.assertNotEqual(text_sha256("a b c"), text_sha256("a b d"))
        hashes = [v.text_sha256 for v in _blocks(LIRPF)["a24"].versions]
        self.assertEqual(len(set(hashes)), 4)


class VersionAtTest(unittest.TestCase):
    def test_lirpf_a24(self):
        versions = _blocks(LIRPF)["a24"].versions
        self.assertEqual(version_at(versions, "20261208").seq, 1)
        self.assertEqual(version_at(versions, "20261001").seq, 0)
        self.assertEqual(version_at(versions, "20270101").seq, 3)   # same fecha_vigencia: later publicación wins
        self.assertIsNone(version_at(versions, "20061231"))

    def test_empty_fecha_vigencia_is_never_in_force(self):
        art56 = _blocks(CC)["art56"].versions
        for day in ("20150704", "20200101", "20210902"):
            self.assertEqual(version_at(art56, day).seq, 0, day)
        self.assertEqual(version_at(art56, "20210903").seq, 2)
        lau_a10 = _blocks(LAU)["a10"].versions
        self.assertEqual(version_at(lau_a10, "20261110").seq, 0)
        self.assertEqual(version_at(lau_a10, "20261208").seq, 2)

    def test_document_order_is_not_chronological(self):
        a25 = _blocks(LGSS)["a2-5"].versions
        self.assertEqual(version_at(a25, "20231231").seq, 1)
        self.assertEqual(version_at(a25, "20240101").seq, 0)

    def test_expired_block_has_no_version_in_force(self):
        sprimera = _blocks(CC)["sprimera"]
        self.assertIsNone(version_at(sprimera.versions, "20261208", sprimera.fecha_caducidad))
        self.assertEqual(version_at(sprimera.versions, "19810707", sprimera.fecha_caducidad), None)
        self.assertIsNotNone(version_at(sprimera.versions, "19810708"))   # without the block's expiry
        self.assertFalse(xmltext.block_in_force("19810708", "19810708"))
        self.assertTrue(xmltext.block_in_force("19810708", "19810707"))

    def test_seq_breaks_remaining_ties(self):
        v = xmltext.ParsedVersion
        versions = [v(0, None, "20260101", "20260101", "", "a", "", ""),
                    v(1, None, "20260101", "20260101", "", "b", "", "")]
        self.assertEqual(version_at(versions, "20260102").seq, 1)


class SafeXmlTest(unittest.TestCase):
    def test_doctype_and_entities_are_rejected(self):
        payloads = [
            b'<?xml version="1.0"?><!DOCTYPE r [<!ENTITY a "aaaa">]><r>&a;</r>',
            b'<?xml version="1.0"?><!DOCTYPE r [<!ENTITY x SYSTEM "file:///etc/passwd">]><r>&x;</r>',
            b'<!DOCTYPE r SYSTEM "http://www.boe.es/evil.dtd"><r/>',
            (b'<!DOCTYPE l [<!ENTITY a "lol"><!ENTITY b "&a;&a;&a;&a;&a;&a;&a;&a;&a;&a;">'
             b'<!ENTITY c "&b;&b;&b;&b;&b;&b;&b;&b;&b;&b;">]><l>&c;</l>'),
        ]
        for data in payloads:
            with self.assertRaises(UnsafeXMLError):
                parse_xml(data)
            with self.assertRaises(UnsafeXMLError):
                parse_texto(data)

    def test_size_cap(self):
        with self.assertRaises(UnsafeXMLError):
            parse_xml(b"<r>" + b"x" * 100 + b"</r>", max_bytes=50)

    def test_malformed(self):
        with self.assertRaises(ValueError):
            parse_texto(b"<response><bloque id='a1'><version></bloque>")

    def test_bloque_without_id(self):
        with self.assertRaises(ValueError):
            parse_texto(b"<texto><bloque><version/></bloque></texto>")

    def test_self_closing_version_slice(self):
        [b] = parse_texto(b'<texto><bloque id="a1"><version fecha_vigencia="" a=">"/></bloque></texto>')
        self.assertEqual(b.versions[0].raw_xml, '<version fecha_vigencia="" a=">"/>')
        self.assertIsNone(b.versions[0].fecha_vigencia)


class DiarioXmlTest(unittest.TestCase):
    def test_fields(self):
        lau = parse_diario_xml((CORPUS / "boe" / "diario" / f"{LAU}.xml").read_bytes())
        self.assertEqual(lau["identificador"], LAU)
        self.assertEqual(lau["estatus_legislativo"], "Vigente")
        self.assertEqual(lau["judicialmente_anulada"], "N")
        self.assertTrue(lau["url_pdf_catalan"].startswith("/boe_catalan/"))   # relative (R11)
        self.assertIsNone(lau["url_pdf_euskera"])
        self.assertIsNone(lau["fecha_derogacion"])


class StoreInForceParityTest(unittest.TestCase):
    """The SQL in-force query and xmltext.version_at must agree on every block and date (R7)."""

    @classmethod
    def setUpClass(cls):
        cls.store = Store(":memory:")
        cls.parsed: dict[str, list[xmltext.ParsedBloque]] = {}
        for ident in (LIRPF, CC, LGSS, LAU):
            parsed = parse_texto(_texto(ident))
            cls.parsed[ident] = parsed
            cls.store.replace_texto(
                ident,
                [{"id_bloque": b.id_bloque, "ordinal": i, "titulo": b.titulo, "parent_heading": b.parent_heading,
                  "fecha_caducidad": b.fecha_caducidad} for i, b in enumerate(parsed)],
                [{"id_bloque": b.id_bloque, "seq": v.seq, "id_norma": v.id_norma,
                  "fecha_publicacion": v.fecha_publicacion, "fecha_vigencia": v.fecha_vigencia, "tipo": b.tipo,
                  "raw_xml": v.raw_xml, "text": v.text, "notas": v.notas, "text_sha256": v.text_sha256}
                 for b in parsed for v in b.versions])

    @classmethod
    def tearDownClass(cls):
        cls.store.close()

    def test_parity(self):
        days = ("18890516", "19810707", "19810708", "20150704", "20210903", "20230101", "20231231", "20240101",
                "20261002", "20261110", "20261208", "20270101", "20991231")
        checked = 0
        for ident, blocks in self.parsed.items():
            for b in blocks:
                for day in days:
                    expected = version_at(b.versions, day, b.fecha_caducidad)
                    row = self.store.version_in_force(ident, b.id_bloque, day)
                    self.assertEqual(None if row is None else row["seq"], None if expected is None else expected.seq,
                                     f"{ident} {b.id_bloque} {day}")
                    checked += 1
        self.assertGreater(checked, 300)

    def test_one_row_per_block_and_expired_excluded(self):
        rows = self.store.versions_in_force("20261208", CC)
        ids = [r["id_bloque"] for r in rows]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertNotIn("sprimera", ids)
        self.assertNotIn("a127", ids)

    def test_spec_view_is_queryable(self):
        rows = self.store.conn.execute("SELECT identificador, id_bloque, seq FROM version_en_vigor_hoy").fetchall()
        self.assertTrue(rows)

    def test_titulo_norm(self):
        row = self.store.conn.execute("SELECT titulo, titulo_norm FROM bloque WHERE identificador=? AND id_bloque=?",
                                      (LGSS, "a2-5")).fetchone()
        self.assertEqual(row["titulo"], "Artículo 249 quater ")
        self.assertEqual(row["titulo_norm"], "artículo 249 quater")

    def test_full_text_search(self):
        hits = self.store.search_text("rendimientos integros")    # diacritics removed by the FTS tokenizer
        if self.store.fts:
            self.assertTrue(any(h["id_bloque"] == "a24" for h in hits))
        self.assertEqual(self.store.search_text(""), [])


if __name__ == "__main__":
    unittest.main()
