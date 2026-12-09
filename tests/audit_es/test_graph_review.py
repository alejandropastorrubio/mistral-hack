"""GRAPH detectors as Stage 3 sees them: registry packages and GRAPH-TC's BOE-T semantics.

Uses the SYNTHETIC controls in ``fixtures/detectors/graph.json`` (the shared fixture loader stores each norm's S2
record and S3 record next to its columns). A registry flag whose stored record is missing or disagrees with the
detector's evidence must fail loudly at packaging (``PackageError``): no test here tolerates that silently.
"""

from __future__ import annotations

import json
import unittest

from audit_es.test_detectors import _case_db, _run_case
from audit_es.test_xrefs import load_json
from despatch.audit.es import detectors, packages
from despatch.audit.es.detectors import Context

GRAPH = load_json("detectors", "graph.json")
CASES = {c["id"]: c for c in GRAPH["cases"]}
AS_OF = GRAPH["as_of"]


def _flags(case_id: str):
    conn, flags = _run_case(GRAPH, CASES[case_id])
    detectors.persist_flags(conn, flags)
    return conn, flags


class RegistryPackageTests(unittest.TestCase):
    REGISTRY_CASES = ("derog-pos-anterior", "derog-pos-posterior", "derog-pos-por-resolucion", "state-pos-posterior",
                      "state-pos-several", "rdl-pos-a-unconvalidated", "rdl-pos-b-status")

    def test_registry_flags_package_only_registry_records_with_holding_claims(self) -> None:
        for case_id in self.REGISTRY_CASES:
            with self.subTest(case=case_id):
                conn, flags = _flags(case_id)
                self.assertTrue(flags)
                for f in flags:
                    pkg = packages.build_package(conn, f.flag_id, AS_OF)
                    self.assertTrue(pkg.sources)
                    self.assertEqual({s.kind for s in pkg.sources}, {packages.REGISTRY_KIND}, f.flag_id)
                    self.assertTrue(pkg.defective_urls, f.flag_id)
                    for s in pkg.sources:
                        self.assertIn(s.registry["endpoint"], ("metadatos", "analisis"))
                        self.assertTrue(s.url.startswith(s.registry["record_url"]))
                        stored = (packages.stored_metadatos(conn, s.registry["identificador"])
                                  if s.registry["endpoint"] == "metadatos"
                                  else packages.stored_analisis(conn, s.registry["identificador"]))
                        self.assertIsNotNone(stored, s.url)
                        self.assertEqual(packages.check_claims(stored[0], s.registry["claims"]), [], s.url)
                        self.assertEqual(packages.live_registry_text(s.registry, stored[0]), s.text)

    def test_block_backed_graph_flags_quote_the_block(self) -> None:
        for case_id in ("tc-pos-single", "tc-pos-boe-t-ruling", "rdl-pos-c-block-still-keyed"):
            with self.subTest(case=case_id):
                conn, flags = _flags(case_id)
                for f in flags:
                    pkg = packages.build_package(conn, f.flag_id, AS_OF)
                    self.assertIn("boe_block", {s.kind for s in pkg.sources if s.defective}, f.flag_id)

    def test_registry_disagreeing_with_evidence_is_reported(self) -> None:
        conn, (flag,) = _flags("derog-pos-anterior")
        target = flag.targets[0]["identificador"]
        (raw,) = conn.execute("SELECT metadatos_json FROM norma WHERE identificador = ?", (target,)).fetchone()
        record = json.loads(raw)
        record["estatus_derogacion"] = "S"
        conn.execute("UPDATE norma SET metadatos_json = ? WHERE identificador = ?", (json.dumps(record), target))
        with self.assertRaises(packages.PackageError) as cm:
            packages.build_package(conn, flag.flag_id, AS_OF)
        self.assertEqual(cm.exception.reason, "registry_mismatch")

    def test_missing_registry_record_is_reported(self) -> None:
        conn, (flag,) = _flags("derog-pos-anterior")
        conn.execute("DELETE FROM norma_analisis")
        with self.assertRaises(packages.PackageError) as cm:
            packages.build_package(conn, flag.flag_id, AS_OF)
        self.assertEqual(cm.exception.reason, "no_registry_record")


class GraphTcBoeTTests(unittest.TestCase):
    """A ``BOE-T-…`` judgment is never in ``norma``. As the ruling it is only an ID to look for; as the affected
    norm, or when the affected statute's text is not loaded, there is nothing to inspect and nothing is claimed."""

    def _inspected(self, case_id: str) -> tuple[list, set]:
        conn = _case_db(GRAPH, CASES[case_id])
        ctx = Context(conn, AS_OF)
        flags = detectors.run(conn, AS_OF, codes=["GRAPH-TC"], context=ctx)
        return flags, ctx.inspected.get("GRAPH-TC", set())

    def test_boe_t_ruling_on_an_inventoried_statute_is_checked(self) -> None:
        flags, inspected = self._inspected("tc-pos-boe-t-ruling")
        (flag,) = flags
        self.assertEqual(flag.evidence["ruling"], "BOE-T-2019-90201")
        self.assertEqual(flag.source, {"identificador": "BOE-A-2015-10565", "id_bloque": "a10"})
        self.assertEqual(inspected, {"BOE-A-2015-10565"})
        self.assertEqual(flag.rank_date, "")  # the ruling has no norma row to date it

    def test_boe_t_affected_norm_is_skipped_not_inspected(self) -> None:
        flags, inspected = self._inspected("tc-neg-boe-t-affected-external")
        self.assertEqual(flags, [])
        self.assertFalse(any(i.startswith("BOE-T-") for i in inspected))

    def test_unloaded_affected_statute_is_not_claimed_as_inspected(self) -> None:
        flags, inspected = self._inspected("tc-neg-boe-t-target-not-ingested")
        self.assertEqual(flags, [])
        self.assertNotIn("BOE-A-2020-90100", inspected)

    def test_same_ruling_recorded_from_both_sides_flags_once(self) -> None:
        # same act recorded from both sides: one flag (dedup by ruling, statute, block)
        case = {**CASES["tc-pos-boe-t-ruling"]}
        rel = case["corpus"]["relations"][0]
        mirrored = {"identificador": rel["id_norma"], "direction": "anterior", "id_norma": rel["identificador"],
                    "codigo": "470", "texto": rel["texto"]}
        case = {**case, "corpus": {**case["corpus"], "relations": [rel, mirrored]}}
        _, flags = _run_case(GRAPH, case)
        self.assertEqual(len(flags), 1)


if __name__ == "__main__":
    unittest.main()
