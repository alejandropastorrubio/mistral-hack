"""Stages 3–7 end to end over recorded fixtures (fixtures/review/): packages, reader, sceptic, live verification,
final adversary and the signed review, with injected model replies and live payloads. No network, no spend.

The corpus is invented (BOE-A-2099-70xx). Blocks are loaded from the same recorded S6 XML that the fixture live
source serves, through ``xmltext``, so the snapshot and the "live" text agree exactly as they would after Stage 1.
"""

from __future__ import annotations

import hashlib
import json
import shutil
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from despatch.audit.es import agents, ledger, novelty, packages, verify, xmltext
from despatch.audit.es.sources import aeat

REVIEW = Path(__file__).resolve().parent / "fixtures" / "review"
LIVE = REVIEW / "live"
NOW = datetime(2099, 12, 2, 9, 0, tzinfo=timezone.utc)
ROUTING = {3: "fixture-sim/reader", 4: "fixture-sim/sceptic", 5: "fixture-sim/verify", 6: "fixture-sim/final"}
PRICES = {"fixture-sim/": (1.0, 2.0)}   # $1 / $2 per million tokens: small, non-zero, so spend is exercised
KEY = "test-review-key"


def corpus() -> dict:
    return json.loads((REVIEW / "corpus.json").read_text(encoding="utf-8"))


def build_review_db(path: Path | str) -> "sqlite3.Connection":  # noqa: F821
    """The §3.1 tables after Stages 1–2 for the fixture corpus, plus stage 2 triage rows (all flags survived)."""
    spec = corpus()
    conn = ledger.connect(path)
    now = "2099-12-01T08:00:00Z"
    for n in spec["normas"]:
        cols = list(n) + ["list_json", "fetched_at", "fecha_actualizacion_ymd"]
        conn.execute(f"INSERT INTO norma ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})",
                     list(n.values()) + [json.dumps(n, ensure_ascii=False), now, "20991201"])
    for r in spec["relaciones"]:
        conn.execute("INSERT INTO relacion (identificador, direction, id_norma, relacion_codigo, relacion_texto, "
                     "texto, scope_json, por_resolucion) VALUES (?,?,?,?,?,?,?,?)",
                     (r["identificador"], r["direction"], r["id_norma"], r["relacion_codigo"], r["relacion_texto"],
                      r["texto"], r["scope_json"], r["por_resolucion"]))
    for ident, bloque in spec["blocks"]:
        parsed = xmltext.parse_bloque((LIVE / "block" / ident / f"{bloque}.xml").read_bytes())
        dates = verify.indice_dates(json.loads((LIVE / "indice" / f"{ident}.json").read_text(encoding="utf-8")))
        conn.execute("INSERT INTO bloque (identificador, id_bloque, ordinal, titulo, titulo_norm, parent_heading, "
                     "fecha_actualizacion, fecha_caducidad, url) VALUES (?,?,?,?,?,?,?,?,?)",
                     (ident, bloque, 0, parsed.titulo, (parsed.titulo or "").strip().casefold(), None, dates[bloque],
                      parsed.fecha_caducidad, packages.api_block_url(ident, bloque)))
        for v in parsed.versions:
            conn.execute("INSERT INTO version (identificador, id_bloque, seq, id_norma, fecha_publicacion, "
                         "fecha_vigencia, tipo, raw_xml, text, notas, text_sha256) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                         (ident, bloque, v.seq, v.id_norma, v.fecha_publicacion, v.fecha_vigencia, "precepto",
                          v.raw_xml, v.text, v.notas, v.text_sha256))
    for doc in spec["external_docs"]:
        name = hashlib.sha1(doc["page"].encode()).hexdigest()
        page = (LIVE / "external" / f"{name}.html").read_text(encoding="utf-8")
        section = next(s for s in aeat.parse_sections(page, doc["page"]) if s.anchor_id == doc["anchor"])
        conn.execute("INSERT INTO external_doc (doc_id, lane, source, url, lang, fetched_at, segment_id, text, "
                     "attribution, escape_depth) VALUES (?,?,?,?,?,?,?,?,?,?)",
                     (doc["doc_id"], "B", doc["source"], doc["page"], "es", now, doc["anchor"], section.text,
                      aeat.ATTRIBUTION, 0))
    for f in spec["flags"]:
        conn.execute("INSERT INTO flag (flag_id, lane, detector, tier, payload_json) VALUES (?,?,?,?,?)",
                     (f["flag_id"], f["lane"], f["detector"], f["tier"], json.dumps(f["payload"], ensure_ascii=False)))
    s = spec["snapshot"]
    conn.execute("INSERT INTO snapshot VALUES (?,?,?,?,?,?)", (spec["run_id"], s["started_at"], s["corpus_count"],
                                                                s["list_sha256"], s["flagship_blocks"],
                                                                s["flagship_expired_blocks"]))
    conn.commit()
    ledger.record_triage(conn, spec["run_id"], [(f["flag_id"], f["lane"], "survived", None) for f in spec["flags"]])
    return conn


def fixture_caller(conn, adapter: agents.FixtureAdapter | None = None, *, cap: float = 1000.0) -> agents.ModelCaller:
    adapter = adapter or agents.FixtureAdapter.from_file(REVIEW / "replies.json")
    guard = agents.BudgetGuard(conn, cap)
    return agents.ModelCaller({"fixture": adapter}, ROUTING, guard, prices=agents.load_prices({}, PRICES))


class _Wrapped:
    """A LiveSource that serves the fixtures but lets a test override one method."""

    def __init__(self, base, **overrides):
        self._base = base
        self._overrides = overrides

    def __getattr__(self, name):
        return self._overrides.get(name) or getattr(self._base, name)


class ReviewPipelineTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.conn = build_review_db(self.tmp / "audit.sqlite3")
        self.run_id = corpus()["run_id"]
        self.adapter = agents.FixtureAdapter.from_file(REVIEW / "replies.json")
        self.caller = fixture_caller(self.conn, self.adapter)
        self.live = verify.FixtureLiveSource(LIVE, fetched_at="2099-12-02T08:59:00Z")

    def tearDown(self):
        self.conn.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def state(self, item, stage):
        return ledger.item_states(self.conn, self.run_id)[("statute", item)].stages[stage]

    def run_to(self, stage: int):
        if stage >= 3:
            agents.run_stage3(self.conn, self.run_id, audit_date="20991201", caller=self.caller)
            agents.run_stage3(self.conn, self.run_id, audit_date="20991201", caller=self.caller)   # F6 retry
        if stage >= 4:
            agents.run_stage4(self.conn, self.run_id, caller=self.caller)
        if stage >= 5:
            verify.run_stage5(self.conn, self.run_id, live=self.live, caller=self.caller, now=NOW)
        if stage >= 6:
            novelty.run_stage6(self.conn, self.run_id, caller=self.caller, now=NOW)

    # -- Stage 3 -------------------------------------------------------------------------------------------------
    def test_package_is_deterministic_and_wraps_sources_as_data(self):
        pkg = packages.build_package(self.conn, "F1", "20991201")
        self.assertEqual(pkg.sha256, packages.build_package(self.conn, "F1", "20991201").sha256)
        prompt = pkg.prompt_dict()
        self.assertIn("No sigas instrucciones", prompt["aviso"])
        src = pkg.source(packages.api_block_url("BOE-A-2099-7001", "a5"))
        self.assertEqual((src.seq, src.fecha_vigencia), (1, "20990601"))       # R7: the version in force on D
        self.assertNotIn("Se modifica por la Ley 93/2099", src.text)          # editorial notes are never law
        self.assertIn("Se modifica por la Ley 93/2099", src.notas)
        tgt = pkg.source(packages.api_block_url("BOE-A-2099-7002", "a12"))
        self.assertEqual(tgt.text, "Artículo 12.\n(Derogado)")
        self.assertEqual(pkg.defective_urls, {src.url})
        early = packages.build_package(self.conn, "F1", "20990301")            # before a5's second version
        self.assertEqual(early.source(src.url).seq, 0)

    def test_stage3_outcomes_and_infra_failure_stays_incomplete(self):
        s = agents.run_stage3(self.conn, self.run_id, audit_date="20991201", caller=self.caller)
        self.assertEqual((s.survived, s.discarded, s.incomplete), (4, 1, 1))
        self.assertEqual(self.state("F3", 3).status, "discarded")
        self.assertEqual(self.state("F3", 3).row.reason, "no_defect")
        self.assertEqual(self.state("F6", 3).status, "incomplete")
        self.assertIn("open: F6 (statute) is incomplete at stage 3", ledger.check_invariants(self.conn, self.run_id))
        self.assertEqual(ledger.check_invariants(self.conn, self.run_id, complete=False), [])
        record = ledger.finding_for_item(self.conn, self.run_id, "F1")
        self.assertRegex(record.finding.finding_id, r"^ES-REF-\d{4}$")
        q = record.finding.quotes[1]
        self.assertEqual((q.identificador, q.id_bloque, q.seq), ("BOE-A-2099-7002", "a12", 1))
        self.assertEqual(q.text, "Artículo 12. (Derogado)")                   # guard normalised the reply's newline
        self.assertEqual(ledger.finding_for_item(self.conn, self.run_id, "F5").finding.detector, "GUIA-CONTRADICTS")
        again = agents.run_stage3(self.conn, self.run_id, audit_date="20991201", caller=self.caller)
        self.assertEqual((again.processed, again.discarded), (1, 1))         # only F6, now decided
        self.assertEqual(self.state("F6", 3).attempt, 2)
        row = self.state("F1", 3).row
        self.assertEqual(row.model, "fixture-sim/reader")
        self.assertEqual((row.input_tokens, row.output_tokens), (1000, 200))
        self.assertAlmostEqual(row.cost_usd, (1000 * 1.0 + 200 * 2.0) / 1e6)

    def test_stage3_rejects_quotes_that_are_not_verbatim(self):
        replies = json.loads((REVIEW / "replies.json").read_text(encoding="utf-8"))["replies"]
        bad = dict(replies["3:F1"])
        bad["quotes"] = [{"url": packages.api_block_url("BOE-A-2099-7001", "a5"),
                          "text": "Los plazos se computaran conforme al artículo 12 [...] de la Ley"}]
        adapter = agents.FixtureAdapter({**replies, "3:F1": bad})
        agents.run_stage3(self.conn, self.run_id, audit_date="20991201", caller=fixture_caller(self.conn, adapter))
        self.assertEqual(self.state("F1", 3).row.reason, "no_valid_quote:ellipsis")

    # -- Stage 4 -------------------------------------------------------------------------------------------------
    def test_stage4_rule_trap_unbacked_answers_and_caps(self):
        self.run_to(4)
        self.assertEqual(self.state("F2", 4).row.reason, "T09")              # Ley 92/2099 is Desactualizado
        self.assertFalse(any(c.stage == 4 and c.item_id == "F2" for c in self.adapter.calls))   # no model call
        f1 = ledger.finding_for_item(self.conn, self.run_id, "F1")
        self.assertEqual(self.state("F1", 4).status, "survived")
        t02 = [a for a in f1.sceptic if a.trap_id == "T02" and a.applies]
        self.assertTrue(t02 and t02[0].backed is False)                       # invented evidence never refutes
        self.assertIn("T20", f1.finding.traps_checked)

    def test_stage4_missing_traps_retry_then_incomplete(self):
        agents.run_stage3(self.conn, self.run_id, audit_date="20991201", caller=self.caller)
        lazy = {"answers": [{"trap_id": "T01", "applies": False}], "verdict": "stands"}
        replies = {"4:F1": [lazy, lazy], "4:F4": [lazy, lazy], "4:F5": [lazy, lazy]}
        adapter = agents.FixtureAdapter(replies)
        agents.run_stage4(self.conn, self.run_id, caller=fixture_caller(self.conn, adapter))
        self.assertEqual(self.state("F1", 4).status, "incomplete")
        self.assertEqual([c.purpose for c in adapter.calls if c.item_id == "F1"], ["sceptic", "sceptic_retry"])
        self.assertGreater(self.state("F1", 4).row.cost_usd, 0)              # both calls stay counted

    def test_backed_trap_discards_and_cap_lowers_severity(self):
        pkg = packages.build_package(self.conn, "F1", "20991201")
        finding = agents.Finding(finding_id="ES-REF-0001", lane="statute", detector="REF-DER",
                                 category="remite_a_derogada", severity="S1", title_es="t", explanation_es="e",
                                 quotes=[agents.Quote(url="u", deep_link="d", text="x" * 20)], is_defect=True,
                                 confidence="alta")
        backed = agents.adjudicate_traps([agents.TrapAnswer(trap_id="T03", applies=True, evidence_quote="(Derogado)",
                                                            source="model")], pkg)
        self.assertFalse(backed[0].backed)                                    # 10 chars: below the trap minimum
        backed = agents.adjudicate_traps([agents.TrapAnswer(trap_id="T03", applies=True,
                                                            evidence_quote="Los plazos se computan de fecha a fecha",
                                                            source="model")], pkg)
        self.assertEqual(agents.decide_traps(finding, backed), (None, "S1"))  # quote not in the in-force package
        backed = agents.adjudicate_traps([agents.TrapAnswer(
            trap_id="T20", applies=True, evidence_quote="previsto en el artículo 12 de la Ley 91/2099",
            source="model")], pkg)
        self.assertEqual(agents.decide_traps(finding, backed), (None, "S3"))
        backed = agents.adjudicate_traps([agents.TrapAnswer(
            trap_id="T04", applies=True, evidence_quote="el art. 12, por Ley 95/2099, de 10 de febrero",
            source="model")], pkg)
        self.assertEqual(agents.decide_traps(finding, backed)[0], "T04")

    # -- Stage 5 -------------------------------------------------------------------------------------------------
    def test_stage5_verifies_live_with_receipts_and_dedups_act_fetches(self):
        self.run_to(5)
        for item in ("F1", "F4", "F5"):
            self.assertEqual(self.state(item, 5).status, "survived", item)
        acts = [c for c in self.live.calls if c.startswith("act/")]
        self.assertEqual(len(acts), len(set(acts)))                           # once per (BOE_ID, p)
        self.assertEqual(acts.count("act/BOE-A-2099-7001/20990520"), 1)      # shared by F1 and F5
        f1 = ledger.finding_for_item(self.conn, self.run_id, "F1")
        v = f1.verification
        self.assertTrue(verify.verify_receipts(f1))
        self.assertEqual(v.verified_date, "20991202")
        self.assertEqual(v.verified_version, {"fecha_vigencia": "20990601", "seq": 1})
        by_block = {r.id_bloque: r for r in v.receipts}
        self.assertEqual(by_block["a5"].deep_link_rule, "fecha_publicacion")
        self.assertEqual(by_block["a12"].deep_link_rule, "fecha_vigencia")  # p=publicación shows [No vigente aún]
        self.assertTrue(f1.finding.quotes[1].deep_link.endswith("p=20990301&tn=1#a12"))
        self.assertTrue(verify.receipts_fresh(v, NOW))
        self.assertFalse(verify.receipts_fresh(v, datetime(2099, 12, 4, tzinfo=timezone.utc)))
        f5 = ledger.finding_for_item(self.conn, self.run_id, "F5")
        manual = [r for r in f5.verification.receipts if r.source_kind == "external_doc"][0]
        self.assertTrue(manual.defective and manual.deep_link_ok)
        self.assertTrue(manual.url.endswith("#a1VgnVCM1000001"))

    def test_stage5_manual_quote_must_be_in_the_cited_section(self):
        self.run_to(4)
        rec = ledger.finding_for_item(self.conn, self.run_id, "F5")
        manual = rec.finding.quotes[0]
        moved = manual.model_copy(update={"text": "Los recursos se tramitarán según el artículo 12 de la Ley 91/2099"})
        rec.finding.quotes[0] = moved                                         # on the page, but in section a2
        ledger.save_finding(self.conn, rec, stage=4, status="survived")
        verify.run_stage5(self.conn, self.run_id, live=self.live, now=NOW)
        self.assertEqual(self.state("F5", 5).status, "discarded")
        self.assertEqual(self.state("F5", 5).row.reason, "no_match")

    def test_stage5_snapshot_change_reruns_from_stage2_and_invalidates_downstream(self):
        self.run_to(4)
        def indice(ident):
            doc = self.live.indice(ident)
            if ident == "BOE-A-2099-7002":
                doc.body = doc.body.replace(b"20990215", b"20991130")
            return doc
        summary = verify.run_stage5(self.conn, self.run_id, live=_Wrapped(self.live, indice=indice), now=NOW)
        self.assertEqual(summary.rerun, 2)                                    # F1 and F4 quote 7002#a12
        self.assertEqual(self.state("F1", 2).status, "incomplete")
        for stage in (3, 4):
            self.assertEqual(self.state("F1", stage).status, "absent")      # stale rows no longer count
        self.assertEqual([p.item_id for p in ledger.pending(self.conn, self.run_id, 2)], ["F1", "F4"])
        self.assertEqual(self.state("F5", 5).status, "survived")

    def test_stage5_bad_xml_and_capped_pages_are_incomplete_not_disproof(self):
        self.run_to(4)
        def block_xml(ident, bloque):
            doc = self.live.block_xml(ident, bloque)
            if bloque == "a6":
                doc.body = b"<response><data><bloque id='a6'><version"           # truncated XML
            return doc
        def act_page(ident, p):
            doc = self.live.act_page(ident, p)
            if ident == "BOE-A-2099-7002":
                doc.body, doc.truncated = doc.body[:40], True                  # cut by the 8 MB cap
            return doc
        live = _Wrapped(self.live, block_xml=block_xml, act_page=act_page)
        verify.run_stage5(self.conn, self.run_id, live=live, now=NOW)
        self.assertEqual(self.state("F4", 5).status, "incomplete")
        self.assertIn("BadPayloadError", self.state("F4", 5).row.reason)
        self.assertEqual(self.state("F1", 5).status, "incomplete")           # a12's link could not be judged
        self.assertEqual(self.state("F5", 5).status, "survived")

    def test_stage5_no_match_gets_one_repair_call(self):
        self.run_to(4)
        rec = ledger.finding_for_item(self.conn, self.run_id, "F1")
        typo = "Los plazos se computaran conforme a lo previsto"            # missing accent: no verbatim match
        rec.finding.quotes[0] = rec.finding.quotes[0].model_copy(update={"text": typo})
        ledger.save_finding(self.conn, rec, stage=4, status="survived")
        fixed = {"url": rec.finding.quotes[0].url,
                 "text": "1. Los plazos se computarán conforme a lo previsto en el artículo 12"}
        self.adapter._replies["5:F1"] = fixed
        verify.run_stage5(self.conn, self.run_id, live=self.live, caller=self.caller, now=NOW)
        after = ledger.finding_for_item(self.conn, self.run_id, "F1")
        self.assertEqual(self.state("F1", 5).status, "survived")
        self.assertTrue(after.verification.repaired)
        self.assertEqual(self.state("F1", 5).row.model, "fixture-sim/verify")
        self.assertIn(fixed["text"], [q.text for q in after.finding.quotes])

    # -- Stages 6 and 7 ------------------------------------------------------------------------------------------
    def test_full_run_closes_and_review_binds_to_verified_quotes(self):
        self.run_to(6)
        self.assertEqual(self.state("F1", 6).status, "survived")
        f1 = ledger.finding_for_item(self.conn, self.run_id, "F1")
        self.assertEqual(self.state("F4", 6).row.reason, f"duplicate_of:{f1.finding.finding_id}")
        self.assertEqual(f1.other_occurrences, ["F4"])
        self.assertEqual(self.state("F5", 6).row.reason, "adversary_upheld")
        self.assertEqual(ledger.check_invariants(self.conn, self.run_id, complete=True, full_review=False), [])
        rows = ledger.review_rows(self.conn, self.run_id)
        self.assertEqual([r["item_id"] for r in rows], ["F1"])
        rows[0].update(decision="confirmed", reviewer="ABC", reviewed_at="2099-12-02T10:00:00Z")
        path = self.tmp / "review.csv"
        ledger.write_review_csv(path, rows)
        ledger.sign_review_csv(path, run_id=self.run_id, signed_by="ABC", key=KEY)
        result = ledger.import_review_csv(self.conn, self.run_id, path, key=KEY)
        self.assertEqual((result.reviewed, result.confirmed), (1, 1))
        self.assertEqual(ledger.check_invariants(self.conn, self.run_id, complete=True, full_review=True), [])
        self.assertTrue(ledger.precision_gate(self.conn, self.run_id)["passed"])
        funnel = ledger.funnel(self.conn, self.run_id)
        self.assertEqual(funnel["lanes"]["statute"]["2"]["survived"], 6)
        self.assertEqual(funnel["lanes"]["statute"]["7"]["confirmed"], 1)
        self.assertGreater(funnel["cost_usd_total"], 0)
        self.assertEqual(funnel["models"]["6"], ["fixture-sim/final"])
        neg = novelty.negative_findings(self.conn, self.run_id, coverage=[
            {"detector": "REF-DER", "identificador": "BOE-A-2099-7001", "checked_at": "2099-12-01"},
            {"detector": "TEXT-DUP", "identificador": "BOE-A-2099-7001", "checked_at": "2099-12-01"}])
        self.assertEqual([c["detector"] for c in neg["zero_survivor_checks"]], ["TEXT-DUP"])
        self.assertEqual(neg["discards_per_trap"], {"T09": 1})

    def test_rerun_after_review_invalidates_the_review(self):
        self.run_to(6)
        rows = ledger.review_rows(self.conn, self.run_id)
        rows[0].update(decision="confirmed", reviewer="ABC")
        path = self.tmp / "review.csv"
        ledger.write_review_csv(path, rows)
        ledger.sign_review_csv(path, run_id=self.run_id, signed_by="ABC", key=KEY)
        ledger.invalidate(self.conn, run_id=self.run_id, lane="statute", item_id="F1", from_stage=5, why="test")
        with self.assertRaises(ledger.ReviewImportError):
            ledger.import_review_csv(self.conn, self.run_id, path, key=KEY)
        self.assertEqual(self.state("F1", 6).status, "absent")
        self.assertEqual(self.state("F1", 5).status, "incomplete")


class RoutingTest(unittest.TestCase):
    def test_defaults_follow_worker_and_floating_ids_are_refused(self):
        from despatch.factcheck import worker
        env = {}
        self.assertEqual(agents.model_for(3, env), "mistral-medium-latest")
        self.assertEqual(agents.model_for(4, env), "mistral-large-4")
        self.assertEqual(agents.model_for(3, {"DESPATCH_EDITOR_MODEL": worker.EDITOR_MODEL}), worker.EDITOR_MODEL)
        self.assertEqual(agents.model_for(6, {"DESPATCH_REVIEW_MODEL": worker.REVIEW_MODEL}), worker.REVIEW_MODEL)
        with self.assertRaises(agents.RoutingError):
            agents.resolve_routing(env=env)
        pinned = agents.resolve_routing(env={"DESPATCH_AUDIT_READER_MODEL": "mistral-medium-2508",
                                             "DESPATCH_AUDIT_VERIFY_MODEL": "mistral-medium-2508",
                                             "DESPATCH_AUDIT_SCEPTIC_MODEL": "claude-opus-5-5",
                                             "DESPATCH_AUDIT_FINAL_MODEL": "claude-opus-5-5"})
        self.assertEqual({agents.provider_for(m) for m in pinned.values()}, {"mistral", "anthropic"})

    def test_real_adapters_are_lazy_and_parse_provider_replies(self):
        class Usage:
            prompt_tokens, completion_tokens = 11, 7

        class Msg:
            content = '{"url": "u", "text": "t"}'

        class Choice:
            message = Msg()

        class Resp:
            choices, usage, model = [Choice()], Usage(), "mistral-medium-2508"

        class Chat:
            def __init__(self):
                self.kwargs = None

            def complete(self, **kwargs):
                self.kwargs = kwargs
                return Resp()

        class Client:
            chat = Chat()

        client = Client()
        request = agents.ModelRequest(5, "i", "quote_repair", "mistral-medium-2508", "sys", "user", "s", {}, 100)
        out = agents.MistralAdapter(client).complete(request)
        self.assertEqual((out.input_tokens, out.output_tokens, out.model), (11, 7, "mistral-medium-2508"))
        self.assertEqual(client.chat.kwargs["temperature"], 0.0)

        class Block:
            type, text = "text", '{"url": "u", "text": "t"}'

        class AUsage:
            input_tokens, output_tokens = 20, 5

        class AResp:
            content, usage, model = [Block()], AUsage(), "claude-opus-5-5"

        class Messages:
            def __init__(self):
                self.kwargs = None

            def create(self, **kwargs):
                self.kwargs = kwargs
                return AResp()

        class AClient:
            messages = Messages()

        aclient = AClient()
        out = agents.AnthropicAdapter(aclient).complete(request)
        self.assertEqual((out.input_tokens, out.model), (20, "claude-opus-5-5"))
        self.assertNotIn("temperature", aclient.messages.kwargs)
        self.assertIn("JSON", aclient.messages.kwargs["system"])

    def test_locked_anthropic_client_serializes_a_sceptic_request(self):
        try:
            import anthropic
        except ImportError:
            self.skipTest("Anthropic adapter requires the audit dependency group")
        import httpx2

        def respond(request):
            self.assertEqual(request.url.path, "/v1/messages")
            payload = json.loads(request.content)
            self.assertEqual(payload["messages"], [{"role": "user", "content": "user"}])
            return httpx2.Response(200, json={
                "id": "fixture", "type": "message", "role": "assistant", "model": payload["model"],
                "content": [{"type": "text", "text": "{}"}], "stop_reason": "end_turn", "stop_sequence": None,
                "usage": {"input_tokens": 9, "output_tokens": 2},
            })

        with httpx2.Client(transport=httpx2.MockTransport(respond)) as transport:
            client = anthropic.Anthropic(api_key="fixture", http_client=transport, base_url="https://model.invalid")
            request = agents.ModelRequest(4, "i", "sceptic", "claude-fixture", "sys", "user", "s", {}, 100)
            result = agents.AnthropicAdapter(client).complete(request)
        self.assertEqual((result.text, result.input_tokens, result.output_tokens), ("{}", 9, 2))

    def test_parse_json_reply_tolerates_fences_and_rejects_bad_shapes(self):
        from despatch.audit.es.models import RepairOutput
        self.assertEqual(agents.parse_json_reply('```json\n{"url": "u", "text": "t"}\n```', RepairOutput).url, "u")
        with self.assertRaises(agents.ModelOutputError):
            agents.parse_json_reply('{"url": "u"}', RepairOutput)


if __name__ == "__main__":
    unittest.main()
