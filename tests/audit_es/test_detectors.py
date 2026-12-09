"""Stage 2 detectors (§3.3), tiers and triage (§4), and Negative Findings coverage (§3.7).

Every case in ``fixtures/detectors/*.json`` is a SYNTHETIC positive or negative control (see each file's
``_provenance``). A case is loaded on its own into an in-memory §3.1 database, one detector runs, and the test
checks the exact number of flags plus selected payload fields. Runs on stdlib only.
"""

from __future__ import annotations

import sqlite3
import unittest

from audit_es.test_xrefs import build_db, load_json, merge_corpora
from despatch.audit.es import detectors
from despatch.audit.es.detectors import (
    ACTIVE_CODES, COVERAGE_DETECTORS, REGISTRY, DetectorError, DetectorSpec, Flag, triage,
)

FAMILIES = ("ref", "graph", "mand", "text", "guia")
CONTRACT_KEYS = {"detector", "family", "lane", "tier", "source", "targets", "defective", "spans", "evidence"}
LIRPF = "BOE-A-2006-20764"  # flagship
NON_FLAGSHIP = "BOE-A-2010-90010"  # synthetic
CE = "BOE-A-1978-31229"  # flagship, metadata only in the coverage fixture
# Detectors whose flags may name only a norm (relation/metadata sweeps): no block text to quote or package.
METADATA_ONLY = {"GRAPH-DEROG", "GRAPH-STATE", "GRAPH-RDL"}


def _cases():
    for family in FAMILIES:
        data = load_json("detectors", f"{family}.json")
        for case in data["cases"]:
            yield family, data, case


def _case_db(data: dict, case: dict) -> sqlite3.Connection:
    frags = [data["fragments"][name] for name in case.get("with", [])]
    return build_db(merge_corpora(data.get("base", {}), *frags, case.get("corpus", {})))


def _run_case(data: dict, case: dict, **kw) -> tuple[sqlite3.Connection, list[Flag]]:
    conn = _case_db(data, case)
    options = {**data.get("options", {}), **case.get("options", {})}
    return conn, detectors.run(conn, case.get("as_of", data["as_of"]), codes=[case["detector"]], options=options, **kw)


def _get(obj, path: str):
    for part in path.split("."):
        if isinstance(obj, list):
            obj = obj[int(part)]
        elif isinstance(obj, dict):
            obj = obj[part]
        else:
            raise KeyError(path)
    return obj


def _matches(payload: dict, expected: dict) -> bool:
    for path, want in expected.items():
        try:
            got = _get(payload, path)
        except (KeyError, IndexError, ValueError):
            return False
        if got != want and str(got) != str(want):
            return False
    return True


class FixtureCaseTests(unittest.TestCase):
    def test_every_case(self) -> None:
        for family, data, case in _cases():
            with self.subTest(family=family, case=case["id"]):
                _, flags = _run_case(data, case)
                got = [f.payload() for f in flags]
                self.assertEqual(len(flags), case["expect"], f"{case['id']}: {case.get('why', '')}\n{got}")
                for f in flags:
                    self.assertEqual(f.detector, case["detector"])
                if case.get("match"):
                    self.assertTrue(any(_matches(p, case["match"]) for p in got),
                                    f"{case['id']}: no flag matches {case['match']}\n{got}")

    def test_positive_and_negative_controls_per_detector(self) -> None:
        pos: dict[str, int] = {}
        neg: dict[str, int] = {}
        ids = set()
        for family, _, case in _cases():
            key = (family, case["id"])
            self.assertNotIn(key, ids, f"duplicate case id {key}")
            ids.add(key)
            (pos if case["expect"] > 0 else neg)[case["detector"]] = (pos if case["expect"] > 0 else neg).get(
                case["detector"], 0) + 1
        for code in ACTIVE_CODES:
            with self.subTest(code=code):
                self.assertGreaterEqual(pos.get(code, 0), 3, f"{code} needs >=3 positive controls")
                self.assertGreaterEqual(neg.get(code, 0), 3, f"{code} needs >=3 negative controls")

    def test_payload_contract_and_registry_metadata(self) -> None:
        for family, data, case in _cases():
            if case["expect"] == 0:
                continue
            with self.subTest(case=case["id"]):
                _, flags = _run_case(data, case)
                spec = REGISTRY[case["detector"]]
                for f in flags:
                    p = f.payload()
                    self.assertLessEqual(CONTRACT_KEYS, set(p))
                    self.assertEqual((p["family"], p["lane"], p["tier"]), (spec.family, spec.lane, spec.tier))
                    self.assertIn(p["defective"], {"source", "targets", "external"})
                    if p["defective"] == "external":
                        self.assertIn("doc_id", p["external"])
                    if p["defective"] == "source":
                        self.assertTrue(p["source"] and p["source"].get("identificador"))
                        if f.detector not in METADATA_ONLY:
                            self.assertTrue(p["source"].get("id_bloque"), f.flag_id)
                    self.assertIsInstance(p["evidence"], dict)
                    self.assertTrue(p["evidence"])
                    for span in p["spans"]:
                        self.assertLessEqual(span["char_start"], span["char_end"])
                    self.assertTrue(f.flag_id.startswith(f.detector + "-"))
                    self.assertEqual(len(f.row()), 5)

    def test_flag_ids_are_stable_across_runs(self) -> None:
        for family, data, case in _cases():
            if case["expect"] == 0:
                continue
            with self.subTest(case=case["id"]):
                _, a = _run_case(data, case)
                _, b = _run_case(data, case)
                self.assertEqual([f.flag_id for f in a], [f.flag_id for f in b])
                self.assertEqual(len({f.flag_id for f in a}), len(a))

    def test_packages_build_for_text_backed_flags(self) -> None:
        try:
            from despatch.audit.es import packages
        except ImportError as exc:  # pragma: no cover - sibling module owned elsewhere
            self.skipTest(f"packages unavailable: {exc}")
        for family, data, case in _cases():
            if case["expect"] == 0:
                continue
            with self.subTest(case=case["id"]):
                conn, flags = _run_case(data, case)
                detectors.persist_flags(conn, flags)
                for f in flags:
                    try:
                        packages.build_package(conn, f.flag_id, data["as_of"])
                    except packages.PackageError as exc:
                        # Known limitation: relation/metadata-only flags carry no block text to package.
                        self.assertIn(f.detector, METADATA_ONLY, f"{f.flag_id}: {exc}")


class RunEntryPointTests(unittest.TestCase):
    def test_inactive_or_unknown_codes_are_rejected(self) -> None:
        conn = build_db({})
        for code in ("REF-AMEND", "LANG-NUM", "NOPE"):
            with self.assertRaises(DetectorError):
                detectors.run(conn, "20261208", codes=[code])

    def test_eighteen_active_detectors(self) -> None:
        self.assertEqual(len(ACTIVE_CODES), 18)
        self.assertTrue(all(REGISTRY[c].active for c in ACTIVE_CODES))
        self.assertFalse(REGISTRY["REF-AMEND"].active)

    def test_all_detectors_run_on_an_empty_database(self) -> None:
        self.assertEqual(detectors.run(build_db({}), "20261208"), [])


# ------------------------------------------------------------------------------------------------ triage


def _flag(detector: str, tier: str, lane: str, n: int, *, ident: str = NON_FLAGSHIP, date: str = "20200101",
          dedup: tuple = ()) -> Flag:
    return Flag(detector, detector.split("-")[0], lane, tier, {"identificador": ident, "id_bloque": f"a{n}"},
                evidence={"n": n}, identity=(ident, n), dedup=dedup, rank_identificador=ident, rank_date=date)


def _outcomes(flags, **kw) -> dict[str, tuple[str, str | None]]:
    return {t.flag_id: (t.outcome, t.reason) for t in triage(flags, **kw)}


class TriageTests(unittest.TestCase):
    def test_p1_always_survives(self) -> None:
        flags = [_flag("REF-NULL", "P1", "statute", i) for i in range(20)]
        out = _outcomes(flags, p2_cap=0, lane_capacity={"statute": 0})
        self.assertEqual(set(out.values()), {("survived", None)})

    def test_p2_cap_ranks_flagship_then_recency(self) -> None:
        flags = [_flag("TEXT-PTA", "P2", "statute", i, date=f"20{10 + i}0101") for i in range(5)]
        flagship_old = _flag("TEXT-PTA", "P2", "statute", 99, ident=LIRPF, date="19900101")
        flags.append(flagship_old)
        out = _outcomes(flags, p2_cap=3)
        survived = [f for f in flags if out[f.flag_id][0] == "survived"]
        self.assertEqual([f.evidence["n"] for f in survived], [3, 4, 99])
        self.assertEqual(out[flagship_old.flag_id], ("survived", None))
        self.assertEqual(out[flags[0].flag_id], ("discarded", "tier_cap"))

    def test_p2_cap_is_per_detector(self) -> None:
        flags = [_flag("TEXT-PTA", "P2", "statute", i) for i in range(3)] + [
            _flag("REF-EXT", "P2", "statute", i) for i in range(3)]
        out = _outcomes(flags, p2_cap=2)
        self.assertEqual(sum(1 for o in out.values() if o[0] == "survived"), 4)

    def test_p3_uses_remaining_lane_capacity(self) -> None:
        p1 = [_flag("REF-NULL", "P1", "statute", i) for i in range(2)]
        p3 = [_flag("TEXT-DUP", "P3", "statute", 10 + i) for i in range(3)]
        other_lane = [_flag("MAND-REGL", "P3", "detector", 20 + i) for i in range(2)]
        out = _outcomes(p3 + p1 + other_lane, lane_capacity={"statute": 3, "detector": 5})
        self.assertEqual(sum(1 for f in p3 if out[f.flag_id][0] == "survived"), 1)
        self.assertTrue(all(out[f.flag_id] == ("survived", None) for f in p1 + other_lane))
        self.assertEqual(sorted(out[f.flag_id] for f in p3)[0], ("discarded", "tier_cap"))

    def test_duplicates_are_discarded_with_reason(self) -> None:
        key = ("GRAPH-DEROG", "BOE-A-2000-90001", "BOE-A-1990-90002")
        a = _flag("GRAPH-DEROG", "P2", "detector", 1, dedup=key)
        b = _flag("GRAPH-DEROG", "P2", "detector", 2, dedup=key)
        out = _outcomes([a, b])
        self.assertEqual(sorted(out.values(), key=str), [("discarded", "duplicate"), ("survived", None)])

    def test_in_equals_survived_plus_discarded(self) -> None:
        flags = ([_flag("REF-NULL", "P1", "statute", i) for i in range(4)]
                 + [_flag("REF-EXT", "P2", "statute", i) for i in range(7)]
                 + [_flag("GRAPH-TC", "P3", "detector", i) for i in range(9)])
        res = detectors.Stage2Result(flags, triage(flags, p2_cap=5, lane_capacity={"statute": 6, "detector": 4}))
        self.assertEqual(len(res.triage), len(flags))
        for lane, c in res.counts().items():
            self.assertEqual(c["in"], c["survived"] + c["discarded"], lane)
        self.assertEqual(res.counts()["statute"], {"in": 11, "survived": 9, "discarded": 2})
        self.assertEqual(res.counts()["detector"], {"in": 9, "survived": 4, "discarded": 5})


class Stage2PersistTests(unittest.TestCase):
    def test_run_stage2_writes_flags_and_stage_events(self) -> None:
        try:
            from despatch.audit.es import ledger  # noqa: F401
        except ImportError as exc:  # pragma: no cover
            self.skipTest(f"ledger unavailable: {exc}")
        data = load_json("detectors", "text.json")
        case = next(c for c in data["cases"] if c["detector"] == "TEXT-NUM" and c["expect"] > 0)
        conn = _case_db(data, case)
        res = detectors.run_stage2(conn, data["as_of"], "run-test", codes=["TEXT-NUM"],
                                   checked_at="2026-12-08T00:00:00Z")
        self.assertEqual(len(res.flags), case["expect"])
        rows = conn.execute("SELECT flag_id, lane, detector, tier FROM flag").fetchall()
        self.assertEqual(sorted(r[0] for r in rows), sorted(f.flag_id for f in res.flags))
        events = conn.execute("SELECT item_id, lane, outcome FROM stage_event WHERE run_id = ? AND stage = 2",
                              ("run-test",)).fetchall()
        self.assertEqual(sorted(e[0] for e in events), sorted(f.flag_id for f in res.flags))
        self.assertTrue(all(e[2] in ("survived", "discarded") for e in events))


# ------------------------------------------------------------------------------------------------ coverage

COVERAGE_CORPUS = {
    "norms": [
        {"identificador": LIRPF, "rango": "Ley", "numero_oficial": "35/2006", "fecha_disposicion": "20061128",
         "blocks": [{"id": "a1", "titulo": "Artículo 1", "structure": ["1", "2"]},
                    {"id": "da1", "titulo": "Disposición adicional primera", "structure": ["1"]}]},
        {"identificador": NON_FLAGSHIP, "rango": "Ley", "numero_oficial": "9/2010", "fecha_disposicion": "20100601",
         "ambito": "8", "blocks": [{"id": "a1", "titulo": "Artículo 1", "structure": ["1"]}]},
        {"identificador": CE, "rango": "Constitución", "fecha_disposicion": "19781227"},
    ],
}


def _coverage(conn: sqlite3.Connection, run_id: str = "r1") -> set[tuple[str, str]]:
    return {(d, i) for d, i in conn.execute("SELECT detector, identificador FROM coverage WHERE run_id = ?", (run_id,))}


def _has_coverage_table(conn: sqlite3.Connection) -> bool:
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='coverage'").fetchone() is not None


class CoverageTests(unittest.TestCase):
    def test_rows_only_for_completed_text_detectors_on_ingested_flagship_texts(self) -> None:
        conn = build_db(COVERAGE_CORPUS)
        flags = detectors.run(conn, "20261208", run_id="r1", checked_at="2026-12-08T10:00:00Z")
        self.assertEqual(flags, [])
        rows = _coverage(conn)
        expected = {(code, LIRPF) for code in COVERAGE_DETECTORS if code != "TEXT-ORG"}
        self.assertEqual(rows, expected)
        self.assertNotIn(NON_FLAGSHIP, {i for _, i in rows})
        self.assertNotIn(CE, {i for _, i in rows})  # metadata-only: never inspected as text
        self.assertFalse({d for d, _ in rows} & {"GRAPH-DEROG", "GRAPH-TC", "GRAPH-STATE", "GRAPH-RDL", "GUIA-NUM"})
        at = {r[0] for r in conn.execute("SELECT checked_at FROM coverage WHERE run_id = 'r1'")}
        self.assertEqual(at, {"2026-12-08T10:00:00Z"})

    def test_text_org_covers_only_with_a_dictionary(self) -> None:
        conn = build_db(COVERAGE_CORPUS)
        detectors.run(conn, "20261208", codes=["TEXT-ORG"], run_id="r1",
                      options={"extra_defunct_bodies": ["Ministerio de Economía y Hacienda"]})
        self.assertEqual(_coverage(conn), {("TEXT-ORG", LIRPF)})

    def test_coverage_scope_option_can_widen_to_explicit_texts(self) -> None:
        conn = build_db(COVERAGE_CORPUS)
        detectors.run(conn, "20261208", codes=["TEXT-DUP"], run_id="r1",
                      options={"coverage_scope": [LIRPF, NON_FLAGSHIP, CE]})
        self.assertEqual(_coverage(conn), {("TEXT-DUP", LIRPF), ("TEXT-DUP", NON_FLAGSHIP)})

    def test_no_rows_without_run_id(self) -> None:
        conn = build_db(COVERAGE_CORPUS)
        detectors.run(conn, "20261208", codes=["TEXT-DUP"])
        self.assertFalse(_has_coverage_table(conn))

    def test_no_rows_when_a_detector_fails(self) -> None:
        conn = build_db(COVERAGE_CORPUS)

        def boom(ctx):
            ctx.mark("BOOM", {LIRPF})
            raise RuntimeError("detector crashed")
            yield  # pragma: no cover

        REGISTRY["BOOM"] = DetectorSpec("BOOM", "TEXT", "statute", "P3", "mvp", boom)
        try:
            with self.assertRaises(RuntimeError):
                detectors.run(conn, "20261208", codes=["TEXT-DUP", "BOOM"], run_id="r1")
        finally:
            del REGISTRY["BOOM"]
        self.assertTrue(not _has_coverage_table(conn) or _coverage(conn) == set())

    def test_rerun_is_idempotent_per_run(self) -> None:
        conn = build_db(COVERAGE_CORPUS)
        for _ in range(2):
            detectors.run(conn, "20261208", codes=["TEXT-NUM"], run_id="r1")
        detectors.run(conn, "20261208", codes=["TEXT-NUM"], run_id="r2")
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM coverage").fetchone()[0], 2)


if __name__ == "__main__":
    unittest.main()
