"""Offline tests for scripts/trojan_brief.py: Arco outreach packs (no network, nothing sent)."""

from __future__ import annotations

import hashlib
import importlib.util
import io
import json
import socket
import sys
import tempfile
import unittest
import zipfile
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("trojan_brief", ROOT / "scripts" / "trojan_brief.py")
tb = importlib.util.module_from_spec(_spec)
sys.modules.setdefault("trojan_brief", tb)
_spec.loader.exec_module(tb)

from despatch.live import sessions, turns  # noqa: E402  (importable once trojan_brief put src/ on the path)
from despatch.live.briefing_export import (  # noqa: E402
    render_briefing_docx,
    render_briefing_email,
    render_briefing_html,
)

MADRID_SNAPSHOT = ROOT / "demo" / "analysis" / "2026-11-19-sanchez-feijoo-dashboard.json"
COMMONS_SNAPSHOT = ROOT / "demo" / "analysis" / "2019-01-15-meaningful-vote-dashboard.json"
SID = "2026-12-01-test-sitting"
# Generated (model/English) text in the fixture that a Spanish email must never carry.
ENGLISH_SOURCE_TEXT = ("Housing debate", "Said rents", "Rents rose", "Gil attacks", "Is the housing law working",
                       "Congress test")


def _session(sid: str = SID, lang: str = "es") -> dict:
    return {
        "id": sid, "title": "Housing debate", "house": "Congress test", "date": "2026-12-01",
        "clip_start_utc": "2026-12-01T09:00:00Z", "video": "", "parliamentlive_event": None, "chair": "Presidencia",
        "government_parties": ["PSOE"], "briefing": "Control session.", "source_language": lang,
        "country": "es" if lang == "es" else "uk", "timezone": "Europe/Madrid", "uk_commons": False,
        "participant_parties": {"Ana Ruiz": "PSOE", "Luis Gil": "PP"}, "imported": True,
    }


def _state(briefing: dict | None = None) -> dict:
    return {
        "speakers": [{"type": "speaker", "id": "presidencia", "name": "Presidencia", "kind": "chair"}],
        "turns": [
            {"id": "t_1", "speaker": "Presidencia", "speaker_key": "presidencia", "side": "chair", "t_start": 5.0,
             "text": "Orden. Silencio, señorías, que empieza el debate de hoy."},
            {"id": "t_2", "speaker": "Luis Gil", "speaker_key": "luisgil", "party": "PP", "side": "opposition",
             "t_start": 30.0,
             "text": "Señora ministra, los alquileres han subido un cuarenta por ciento desde 2020."},
            {"id": "t_3", "speaker": "Ana Ruiz", "speaker_key": "anaruiz", "party": "PSOE", "side": "government",
             "t_start": 90.0,
             "text": "La ley de vivienda limita los alquileres en zonas tensionadas, y el paro está en mínimos."},
        ],
        "claims": [
            {"id": "c_0", "turn_id": "t_1", "speaker": "Presidencia", "checkable": True,
             "argument": "Opened.", "quote": "Silencio, señorías, que empieza el debate de hoy"},
            {"id": "c_1", "turn_id": "t_2", "speaker": "Luis Gil", "party": "PP", "checkable": True,
             "argument": "Said rents rose 40% since 2020.",
             "quote": "los alquileres han subido un cuarenta por ciento"},
            {"id": "c_2", "turn_id": "t_3", "speaker": "Ana Ruiz", "party": "PSOE", "checkable": True,
             "argument": "Said the housing law caps rents.",
             "quote": "la ley de vivienda limita los alquileres en todo el país"},
            {"id": "c_3", "turn_id": "t_3", "speaker": "Ana Ruiz", "party": "PSOE", "checkable": True,
             "argument": "Said unemployment is at a record low.", "quote": "el paro está en mínimos"},
        ],
        "checks": [
            {"id": "k_1", "claim_id": "c_1", "status": "misleading", "final": True,
             "conclusion": "Rents rose, but by less than 40% nationally.",
             "sources": [{"label": "INE <índice>", "url": "https://www.ine.es/alquiler"},
                         {"label": "Bad", "url": "javascript:alert(1)"}]},
            {"id": "k_2", "claim_id": "c_2", "status": "supported", "final": True, "conclusion": "Ley 12/2023 art. 17.",
             "sources": [{"label": "BOE", "url": "https://www.boe.es/eli/es/l/2023/05/24/12"}]},
            {"id": "k_3", "claim_id": "c_3", "status": "supported", "final": True, "conclusion": "No source.",
             "sources": []},
        ],
        "insights": [{"turn_id": "t_2", "headline": "Gil attacks housing record"}],
        "topics": [{"id": "housing", "title": "Housing", "the_argument": "Is the housing law working?"}],
        "briefing": briefing,
    }


class _Workspace(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name).resolve()
        self.out = self.tmp / "outreach"
        no_logs = patch.object(tb, "HUB_LOG_DIRS", ())  # never read this machine's real hub logs
        no_logs.start()
        self.addCleanup(no_logs.stop)
        self.docs = self.tmp / "docs"  # nor this machine's real uploaded reference documents
        no_docs = patch.object(tb, "DOCS_DIR", self.docs)
        no_docs.start()
        self.addCleanup(no_docs.stop)

    def dossier(self, *, lang: str = "es", briefing: dict | None = None, sid: str = SID, edit=None) -> Path:
        path = self.tmp / f"{sid}.json"
        state = _state(briefing)
        if edit:
            edit(state)
        path.write_text(json.dumps({"schema": "despatch.dossier.v1", "session": _session(sid, lang),
                                    "state": state}, ensure_ascii=False), encoding="utf-8")
        return path

    def pack_files(self, manifest: dict, firm_dir: str) -> dict[str, Path]:
        base = Path(manifest["out_dir"])
        target = next(t for t in manifest["targets"] if t["dir"] == firm_dir)
        return {kind: base / f["path"] for kind, f in target["files"].items()}


class ClusterPackTests(_Workspace):
    def test_madrid_email_is_spanish_and_built_only_from_sitting_facts(self):
        manifest = tb.build_pack(str(self.dossier()), cluster="madrid", out_root=self.out)
        base = Path(manifest["out_dir"])
        self.assertEqual(base, self.out / f"{SID}-madrid")
        self.assertEqual([t["firm"] for t in manifest["targets"]],
                         ["Harmon", "Vinces", "Acento Public Affairs", "Kreab España", "Political Intelligence Spain"])
        self.assertEqual(manifest["email_language"], "es")
        self.assertFalse(manifest["sent"])
        self.assertEqual(json.loads((base / "manifest.json").read_text(encoding="utf-8"))["targets"],
                         manifest["targets"])
        for target in manifest["targets"]:
            for f in target["files"].values():
                self.assertEqual(hashlib.sha256((base / f["path"]).read_bytes()).hexdigest(), f["sha256"])

        email = self.pack_files(manifest, "kreab-espana")["email"].read_text(encoding="utf-8")
        self.assertTrue(email.startswith("BORRADOR — NO ENVIADO."))
        self.assertIn("Asunto: Debate del 1 de diciembre de 2026 (Ana Ruiz y Luis Gil): nota de Arco para Kreab España",
                      email)
        self.assertIn("Para: [contacto en Kreab España]", email)
        self.assertIn("Adjuntos: arco-briefing.docx, arco-briefing.html", email)
        self.assertIn("con Ana Ruiz (PSOE) y Luis Gil (PP)", email)
        self.assertIn("3 intervenciones transcritas automáticamente y 4 afirmaciones extraídas.", email)
        # c_3's "supported" has no source URL: the hub fold downgrades it, so it is not counted as a verdict.
        self.assertIn("2 con veredicto de verificación (1 engañosa y 1 respaldada); 2 sin veredicto.", email)
        self.assertIn("- Luis Gil: «los alquileres han subido un cuarenta por ciento» (veredicto: engañosa)", email)
        self.assertIn("- Ana Ruiz: «el paro está en mínimos»", email)
        for text in ENGLISH_SOURCE_TEXT:
            self.assertNotIn(text, email)
        self.assertNotIn("Presidencia", email)  # the chair is not a participant
        self.assertNotRegex(email, r"[\w.+-]+@[\w-]+\.[\w.]+")
        for overclaim in ("literal", "verbatim", "reenviar", "fuentes oficiales", "fuentes primarias"):
            self.assertNotIn(overclaim, email.lower())

    def test_quotes_not_found_in_the_transcript_stay_out_of_the_email(self):
        manifest = tb.build_pack(str(self.dossier()), cluster="madrid", out_root=self.out, dry_run=True)
        self.assertEqual(manifest["stats"]["claims"], 4)
        state, _ = tb.load_sitting(self.dossier())
        cfg = tb.session_config(SID, _session())
        quotes = [q["quote"] for q in tb.email_facts(state, cfg)["quotes"]]
        self.assertNotIn("la ley de vivienda limita los alquileres en todo el país", quotes)  # not what was said
        said = "los alquileres han subido un cuarenta por ciento"
        self.assertTrue(tb.in_transcript("LOS ALQUILERES han subido, un cuarenta", said))
        self.assertFalse(tb.in_transcript("los alquileres ... un cuarenta por ciento", said))

    def test_exports_are_the_canonical_renderings_with_no_synthesised_briefing(self):
        path = self.dossier()
        manifest = tb.build_pack(str(path), cluster="madrid", out_root=self.out)
        state, embedded = tb.load_sitting(path)
        cfg = tb.session_config(SID, embedded)
        report = tb.export_report(state, cfg)
        self.assertIsNone(report["briefing"])
        self.assertEqual(manifest["briefing"], "none recorded")
        files = self.pack_files(manifest, "harmon")
        self.assertEqual(files["docx"].read_bytes(),
                         render_briefing_docx(report, cfg, prepared_for="Harmon", prepared_by=tb.PREPARED_BY))
        self.assertEqual(files["html"].read_text(encoding="utf-8"),
                         render_briefing_html(report, cfg, prepared_for="Harmon", prepared_by=tb.PREPARED_BY))
        note = files["txt"].read_text(encoding="utf-8")
        self.assertEqual(note, render_briefing_email(report, cfg, prepared_for="Harmon", prepared_by=tb.PREPARED_BY))
        self.assertIn("Said rents rose 40% since 2020.", note)  # source text kept as recorded, not rewritten
        self.assertIn("los alquileres han subido un cuarenta por ciento", note)
        for invented in ("KEY POSITIONS", "Strongest point", "VERBATIM QUOTES", "WHAT TO WATCH"):
            self.assertNotIn(invented, note)
        html = files["html"].read_text(encoding="utf-8")
        self.assertNotIn("javascript:", html.lower())
        self.assertIn("INE &lt;índice&gt;", html)
        with zipfile.ZipFile(files["docx"]) as zf:
            rels = zf.read("word/_rels/document.xml.rels").decode("utf-8")
        self.assertIn("https://www.ine.es/alquiler", rels)
        self.assertNotIn("javascript:", rels.lower())

    def test_recorded_briefing_is_passed_through(self):
        briefing = {"headline": "Recorded headline from the sitting", "summary": "Recorded summary.",
                    "watch_next": ["The vote on Thursday"]}
        manifest = tb.build_pack(str(self.dossier(lang="en", briefing=briefing)), prepared_for="Acme PA",
                                 out_root=self.out)
        self.assertEqual(manifest["briefing"], "recorded")
        self.assertEqual(manifest["email_language"], "en")
        note = self.pack_files(manifest, "acme-pa")["txt"].read_text(encoding="utf-8")
        self.assertIn("Recorded headline from the sitting", note)
        self.assertIn("The vote on Thursday", note)

    def test_london_email_is_english_and_personalised(self):
        manifest = tb.build_pack(str(self.dossier(lang="en")), cluster="london", out_root=self.out)
        self.assertEqual([t["dir"] for t in manifest["targets"]],
                         ["flint-global", "hanbury-strategy", "blakeney", "sec-newgate-uk", "cavendish"])
        email = self.pack_files(manifest, "hanbury-strategy")["email"].read_text(encoding="utf-8")
        self.assertTrue(email.startswith("DRAFT — NOT SENT."))
        self.assertIn("Subject: Housing debate (1 December 2026): Arco note for Hanbury Strategy", email)
        self.assertIn("note for the Hanbury Strategy team", email)
        self.assertIn("2 with a fact-check verdict (1 misleading and 1 supported); 2 without a verdict.", email)
        self.assertIn('- Luis Gil: "los alquileres han subido un cuarenta por ciento" (verdict: misleading)', email)
        self.assertNotIn("forward", email.lower())
        self.assertNotIn("verbatim", email.lower())

    def test_spanish_sitting_quoted_in_an_english_email_is_labelled_with_its_language(self):
        manifest = tb.build_pack(str(self.dossier(lang="es")), cluster="brussels", out_root=self.out)
        email = self.pack_files(manifest, "rud-pedersen-public-affairs")["email"].read_text(encoding="utf-8")
        self.assertIn("Quotes as they appear in the automatic transcript (ES):", email)

    def test_brussels_and_geopolitical_accounts_follow_the_sales_kit(self):
        self.assertEqual(tb.CLUSTERS["brussels"][1],
                         ("Rud Pedersen Public Affairs", "Must & Partners", "Alber & Geiger", "Penta Group (Brussels)"))
        self.assertEqual(tb.CLUSTERS["geopolitical"][1],
                         ("Control Risks", "Dragonfly", "S-RM", "Eurasia Group", "Oxford Analytica"))
        manifest = tb.build_pack(str(self.dossier(lang="en")), cluster="geopolitical", out_root=self.out, dry_run=True)
        self.assertEqual([t["dir"] for t in manifest["targets"]],
                         ["control-risks", "dragonfly", "s-rm", "eurasia-group", "oxford-analytica"])


class LookupTests(_Workspace):
    def _log(self, events: list[dict], name: str = "hub-8080.jsonl") -> Path:
        path = self.tmp / "_local" / "live" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("".join(json.dumps(e, ensure_ascii=False) + "\n" for e in events) + "not json\n",
                        encoding="utf-8")
        return path

    def _events(self, sid: str) -> list[dict]:
        return [
            {"type": "turn", "session": "other", "id": "t_x", "speaker": "X", "t_start": 1, "text": "x"},
            {"type": "turn", "session": sid, "id": "t_0", "speaker": "Old", "t_start": 1, "text": "stale"},
            {"type": "session.reset", "session": sid},
            {"type": "turn", "session": sid, "id": "t_1", "speaker": "Theresa May", "t_start": 10,
             "text": "I believe this deal protects jobs and security for the whole country."},
            {"type": "claim", "session": sid, "id": "c_1", "turn_id": "t_1", "speaker": "Theresa May",
             "argument": "Said the deal protects jobs.", "quote": "this deal protects jobs and security"},
        ]

    def test_sitting_id_found_in_a_local_hub_log(self):
        sid = "2019-01-15-meaningful-vote"  # a built-in sitting config
        log = self._log(self._events(sid))
        with patch.object(tb, "HUB_LOG_DIRS", (log.parent,)):
            manifest = tb.build_pack(sid, cluster="london", out_root=self.out, dry_run=True)
        self.assertEqual(manifest["source"], log.name)
        self.assertEqual(manifest["stats"]["turns"], 1)  # everything before the reset is gone
        self.assertEqual(manifest["stats"]["claims"], 1)

    def test_imported_local_sitting_with_its_hub_log(self):
        sid = "2026-12-03-imported-sitting"
        saved = self.tmp / "sessions"
        saved.mkdir()
        (saved / f"{sid}.json").write_text(json.dumps({**_session(sid, "en"), "title": "Imported hearing"}),
                                           encoding="utf-8")
        log = self._log(self._events(sid), name="pitch-snapshot-8080.jsonl")
        with patch.object(tb, "HUB_LOG_DIRS", (log.parent,)), patch.object(sessions, "IMPORTED", saved):
            manifest = tb.build_pack(sid, prepared_for="Acme", out_root=self.out, dry_run=True)
        self.assertEqual(manifest["title"], "Imported hearing")

    def test_multi_sitting_log_needs_session(self):
        sid = "2019-01-15-meaningful-vote"
        log = self._log(self._events(sid))
        with self.assertRaisesRegex(tb.BriefError, "--session"):
            tb.build_pack(str(log), cluster="london", out_root=self.out, dry_run=True)
        manifest = tb.build_pack(str(log), session=sid, cluster="london", out_root=self.out, dry_run=True)
        self.assertEqual(manifest["sitting"], sid)

    def test_unknown_ids_and_bad_inputs_fail_cleanly(self):
        for bad in ("no-such-sitting-9999", "../../etc/passwd-ish id"):
            with self.assertRaises(tb.BriefError):
                tb.resolve_sitting(bad)
        wrong = self.tmp / "bad.json"
        wrong.write_text("[1, 2, 3]", encoding="utf-8")
        with self.assertRaises(tb.BriefError):
            tb.build_pack(str(wrong), cluster="madrid", out_root=self.out)
        with self.assertRaises(tb.BriefError):
            tb.build_pack(str(self.dossier()), out_root=self.out)
        with self.assertRaises(tb.BriefError):
            tb.build_pack(str(self.dossier()), cluster="madrid", prepared_for="X", out_root=self.out)
        with self.assertRaises(tb.BriefError):
            tb.build_pack(str(self.dossier()), cluster="tokyo", out_root=self.out)


class OutputSafetyTests(_Workspace):
    def test_prepared_for_names_are_slugged_and_cannot_traverse(self):
        manifest = tb.build_pack(str(self.dossier(lang="en")), prepared_for="../../Évil / Co", out_root=self.out)
        base = Path(manifest["out_dir"])
        self.assertEqual(base, self.out / f"{SID}-evil-co")
        for path in base.rglob("*"):
            self.assertTrue(path.resolve().is_relative_to(self.out))

    def test_refuses_tracked_repo_paths_and_a_symlinked_pack(self):
        src = str(self.dossier())
        with self.assertRaisesRegex(tb.BriefError, "_local"):
            tb.build_pack(src, cluster="madrid", out_root=ROOT / "scripts")
        elsewhere = self.tmp / "elsewhere"
        elsewhere.mkdir()
        self.out.mkdir()
        (self.out / f"{SID}-madrid").symlink_to(elsewhere, target_is_directory=True)
        with self.assertRaisesRegex(tb.BriefError, "symlink"):
            tb.build_pack(src, cluster="madrid", out_root=self.out, force=True)
        self.assertEqual(list(elsewhere.iterdir()), [])

    def test_existing_pack_needs_force_and_is_replaced_whole_without_following_links(self):
        src = str(self.dossier())
        manifest = tb.build_pack(src, cluster="madrid", out_root=self.out)
        base = Path(manifest["out_dir"])
        with self.assertRaisesRegex(tb.BriefError, "--force"):
            tb.build_pack(src, cluster="madrid", out_root=self.out)
        # A stale firm folder swapped for a symlink to somewhere else must not be written through or emptied.
        elsewhere = self.tmp / "elsewhere"
        elsewhere.mkdir()
        (elsewhere / "keep.txt").write_text("mine", encoding="utf-8")
        for f in (base / "harmon").iterdir():
            f.unlink()
        (base / "harmon").rmdir()
        (base / "harmon").symlink_to(elsewhere, target_is_directory=True)
        (base / "stale-firm").mkdir()
        tb.build_pack(src, cluster="madrid", out_root=self.out, force=True)
        self.assertEqual([p.name for p in elsewhere.iterdir()], ["keep.txt"])
        self.assertFalse((base / "harmon").is_symlink())
        self.assertTrue((base / "harmon" / "email-draft.txt").is_file())
        self.assertFalse((base / "stale-firm").exists())
        self.assertEqual(sorted(p.name for p in self.out.iterdir()), [base.name])  # no staging or backup left

    def test_a_failed_write_leaves_the_previous_pack_untouched(self):
        src = str(self.dossier())
        manifest = tb.build_pack(src, cluster="madrid", out_root=self.out)
        before = {p: p.read_bytes() for p in Path(manifest["out_dir"]).rglob("*") if p.is_file()}
        calls = []

        def flaky(path, data):
            calls.append(path)
            if len(calls) == 3:
                raise OSError("disk full")
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)

        with patch.object(tb, "_write_file", flaky), self.assertRaises(OSError):
            tb.build_pack(src, cluster="madrid", out_root=self.out, force=True)
        after = {p: p.read_bytes() for p in Path(manifest["out_dir"]).rglob("*") if p.is_file()}
        self.assertEqual(after, before)
        self.assertEqual(sorted(p.name for p in self.out.iterdir()), [Path(manifest["out_dir"]).name])

        fresh = self.tmp / "fresh"
        with patch.object(tb, "_write_file", side_effect=OSError("disk full")), self.assertRaises(OSError):
            tb.build_pack(src, cluster="madrid", out_root=fresh)
        self.assertEqual(list(fresh.iterdir()), [])  # no half-written pack

    def test_dry_run_writes_nothing_and_nothing_touches_the_network(self):
        manifest = tb.build_pack(str(self.dossier()), cluster="madrid", out_root=self.out, dry_run=True)
        self.assertEqual(len(manifest["targets"]), 5)
        self.assertFalse(self.out.exists())

        def refuse(*_a, **_k):
            raise AssertionError("trojan_brief tried to open a network connection")

        with patch.object(socket, "socket", side_effect=refuse), \
                patch.object(socket, "create_connection", side_effect=refuse), \
                patch.object(socket, "getaddrinfo", side_effect=refuse):
            manifest = tb.build_pack(str(self.dossier()), cluster="madrid", out_root=self.out)
        self.assertEqual(len(list(Path(manifest["out_dir"]).rglob("*.docx"))), 5)

    def test_cli_reports_errors_and_success(self):
        err, out = io.StringIO(), io.StringIO()
        args = [str(self.dossier()), "--cluster", "madrid", "--out-root", str(self.out)]
        with redirect_stderr(err), redirect_stdout(out):
            self.assertEqual(tb.main(args), 0)
            self.assertEqual(tb.main(args), 2)
        self.assertIn("nothing was sent", out.getvalue())
        self.assertIn("--force", err.getvalue())


class PrivateReferenceTests(_Workspace):
    """Sittings with private uploaded reference documents are refused whole: nothing is built or leaked."""

    SECRET = "Borrador confidencial del cliente"

    def assert_refused(self, src: str, **kwargs):
        for dry_run in (True, False):
            with self.assertRaisesRegex(tb.BriefError, "private") as ctx:
                tb.build_pack(src, cluster="madrid", out_root=self.out, dry_run=dry_run, **kwargs)
            for secret in (self.SECRET, "Conclusión privada", "Resumen privado"):
                self.assertNotIn(secret, str(ctx.exception))
        self.assertFalse(self.out.exists())

    def private_check(self, state: dict, source: dict) -> None:
        state["checks"][0] = {**state["checks"][0], "conclusion": "Conclusión privada",
                              "sources": [{"label": self.SECRET, **source}]}
        state["briefing"] = {"headline": "Resumen privado", "summary": "Resumen privado"}

    def test_uploaded_documents_for_the_sitting_refuse_the_pack(self):
        folder = self.docs / tb.safe_session_slug(SID)
        folder.mkdir(parents=True)
        (folder / "index.json").write_text(json.dumps([{"id": "doc_1", "label": self.SECRET}]), encoding="utf-8")
        self.assert_refused(str(self.dossier()))
        (folder / "index.json").write_text("not json", encoding="utf-8")  # unreadable index: still private
        self.assert_refused(str(self.dossier()))
        (folder / "index.json").unlink()
        (folder / "doc_1.txt").write_text("texto", encoding="utf-8")  # a stray document with no index
        self.assert_refused(str(self.dossier()))

    def test_checks_citing_reference_documents_refuse_the_pack(self):
        for source in ({"url": "https://docs.arco.local/2026-12-01-test-sitting/doc_1"},
                       {"url": "https://example.org/bill.pdf", "source_type": "reference"},
                       {"url": "https://DOCS.ARCO.LOCAL./x/doc_2", "source_type": "official"}):
            with self.subTest(source=source):
                self.assert_refused(str(self.dossier(edit=lambda s, src=source: self.private_check(s, src))))

    def test_a_retracted_or_superseded_private_check_still_refuses(self):
        log = self.tmp / "hub.jsonl"
        sid = SID
        events = [{"type": "turn", "session": sid, "id": "t_1", "speaker": "Luis Gil", "speaker_key": "luisgil",
                   "t_start": 1, "text": "Los alquileres han subido un cuarenta por ciento desde 2020."},
                  {"type": "claim", "session": sid, "id": "c_1", "turn_id": "t_1", "speaker": "Luis Gil",
                   "quote": "los alquileres han subido un cuarenta por ciento"},
                  {"type": "check", "session": sid, "claim_id": "c_1", "status": "supported", "revision": 1,
                   "sources": [{"label": self.SECRET, "url": "https://docs.arco.local/x/doc_1"}]},
                  {"type": "check", "session": sid, "claim_id": "c_1", "status": "supported", "revision": 2,
                   "sources": [{"label": "INE", "url": "https://www.ine.es/x"}]},
                  {"type": "claim.retract", "session": sid, "id": "c_1"}]
        log.write_text("".join(json.dumps(e) + "\n" for e in events), encoding="utf-8")
        cfg = sessions.SessionConfig(**{k: v for k, v in _session(sid).items()
                                        if k in {f.name for f in tb.fields(sessions.SessionConfig)}})
        with patch.object(tb, "all_sessions", return_value={sid: cfg}):
            self.assert_refused(str(log))

    def test_public_and_imported_sittings_without_references_still_build(self):
        manifest = tb.build_pack(str(self.dossier()), cluster="madrid", out_root=self.out, dry_run=True)
        self.assertEqual(len(manifest["targets"]), 5)  # the fixture is an imported sitting
        (self.docs / tb.safe_session_slug("another-sitting")).mkdir(parents=True)
        (self.docs / tb.safe_session_slug("another-sitting") / "index.json").write_text("[]", encoding="utf-8")
        self.assertIsNone(tb.private_reference_reason(tb.load_sitting(self.dossier())[0]))


class SpeakerAttributionTests(_Workspace):
    """Names in an email come only from confirmed attributions, as the dashboard and the exports resolve them."""

    def add_voice(self, state: dict, *, named: bool, key: str = "cluster:7") -> None:
        state["turns"].append({"id": "t_4", "speaker": "speaker_3", "speaker_key": key, "side": "unknown",
                               "t_start": 120.0, "text": "Los precios de la vivienda han bajado un 3% este año, "
                                                         "según el registro."})
        state["claims"].append({"id": "c_4", "turn_id": "t_4", "speaker": "speaker_3", "checkable": True,
                                "argument": "Said prices fell 3%.",
                                "quote": "los precios de la vivienda han bajado un 3% este año"})
        if named:
            state["speakers"].append({"type": "speaker", "id": key, "name": "Marta Vidal", "kind": "member",
                                      "source": "self_intro", "party": "Sumar"})

    def facts(self, path: Path) -> dict:
        state, embedded = tb.load_sitting(path)
        return tb.email_facts(state, tb.session_config(SID, embedded))

    def test_unidentified_voices_are_never_named(self):
        path = self.dossier(edit=lambda s: self.add_voice(s, named=False))
        facts = self.facts(path)
        self.assertNotIn("speaker_3", [n for n, _ in facts["speakers"]])
        self.assertNotIn("speaker_3", [q["speaker"] for q in facts["quotes"]])
        self.assertEqual(facts["claims"], 5)  # still counted, just not named
        manifest = tb.build_pack(str(path), cluster="madrid", out_root=self.out)
        email = self.pack_files(manifest, "harmon")["email"].read_text(encoding="utf-8")
        self.assertNotIn("speaker_3", email)
        self.assertNotIn("han bajado", email)
        # The exports show what the server's report shows for an unnamed voice: its recorded label.
        state, embedded = tb.load_sitting(path)
        speakers = [c["speaker"] for c in tb.export_report(state, tb.session_config(SID, embedded))["claims"]]
        self.assertIn("speaker_3", speakers)

    def test_a_voice_named_by_its_speaker_record_is_confirmed(self):
        path = self.dossier(edit=lambda s: self.add_voice(s, named=True))
        facts = self.facts(path)
        self.assertIn(("Marta Vidal", "Sumar"), facts["speakers"])
        state, embedded = tb.load_sitting(path)
        report = tb.export_report(state, tb.session_config(SID, embedded))
        self.assertEqual(report["claims"][-1]["speaker"], "Marta Vidal")  # live/server.py `_report.who`

    def test_turns_without_a_speaker_key_are_not_attributed(self):
        def strip(state):
            for t in state["turns"]:
                t.pop("speaker_key", None)
        facts = self.facts(self.dossier(edit=strip))
        self.assertEqual(facts["speakers"], [])
        self.assertEqual(facts["quotes"], [])

    def test_unknown_key_helper_is_the_live_one(self):
        self.assertIs(tb.is_unknown_speaker_key, turns.is_unknown_speaker_key)
        for key in (None, "", "unknown", "cluster:3"):
            self.assertIsNone(tb.confirmed_speaker({"speaker": "Someone", "speaker_key": key}, {}))
        self.assertEqual(tb.confirmed_speaker({"speaker": "Luis  Gil", "speaker_key": "luisgil"}, {}), "Luis Gil")

    def test_a_quote_from_someone_elses_turn_is_dropped(self):
        def misattribute(state):  # Ana Ruiz credited with words from Luis Gil's turn
            state["claims"][1] = {**state["claims"][1], "speaker": "Ana Ruiz", "speaker_key": "anaruiz"}
        facts = self.facts(self.dossier(edit=misattribute))
        self.assertNotIn("los alquileres han subido un cuarenta por ciento", [q["quote"] for q in facts["quotes"]])


class TranscriptSpanTests(unittest.TestCase):
    TURN = "Señorías, el IPC subió un 1,5% en 2023; la deuda bajó -3,2 puntos y costó 4.000 € al año."

    def test_the_displayed_quote_is_the_transcripts_own_text(self):
        span = tb.transcript_span("EL IPC SUBIÓ UN 1,5 % EN 2023", self.TURN)
        self.assertEqual(span, "el IPC subió un 1,5% en 2023")
        self.assertIn(span, self.TURN)

    def test_numbers_signs_and_currency_must_match(self):
        for wrong in ("el IPC subió un 15% en 2023", "el IPC subió un 1.5% en 2023", "el IPC subió un 1,5 en 2023",
                      "la deuda bajó 3,2 puntos y costó", "y costó 4.000 al año el", "costó 4.000 $ al año",
                      "la deuda bajó +3,2 puntos y costó", "subió un 1,5% en 2023; la deuda bajó -3"):
            with self.subTest(quote=wrong):
                self.assertIsNone(tb.transcript_span(wrong, self.TURN))
        self.assertEqual(tb.transcript_span("la deuda bajó -3,2 puntos y costó 4.000 € al año", self.TURN),
                         "la deuda bajó -3,2 puntos y costó 4.000 € al año")

    def test_cut_numbers_elisions_and_short_quotes_are_skipped(self):
        self.assertIsNone(tb.transcript_span("el IPC subió un 1", "el IPC subió un 1,5% en 2023 y más cosas"))
        self.assertIsNone(tb.transcript_span("el IPC subió … en 2023", self.TURN))
        self.assertIsNone(tb.transcript_span("en 2023", self.TURN))
        self.assertIsNone(tb.transcript_span("subió un 1,5% en 2024 según el INE", self.TURN))


class TemplateTests(_Workspace):
    def test_spanish_draft_carries_the_permission_rule_outside_the_body_and_the_kit_sign_off(self):
        manifest = tb.build_pack(str(self.dossier()), cluster="madrid", out_root=self.out)
        self.assertIn("LSSI-CE", manifest["send_rule"])
        email = self.pack_files(manifest, "harmon")["email"].read_text(encoding="utf-8")
        header, body = email.split("\nHola, [nombre]:\n", 1)
        self.assertIn("PERMISO PREVIO Y EXPRESO", header)
        self.assertIn("LSSI-CE art. 21.1", header)
        self.assertNotIn("LSSI", body)
        self.assertLess(header.index("PERMISO PREVIO"), header.index("Asunto:"))
        self.assertIn("Como quedamos", body)
        self.assertTrue(body.rstrip().endswith(
            '[Nombre] · Arco · [dirección postal] · Si prefieres no recibir más correos, respóndeme "baja".'))

    def test_english_draft_has_postal_address_and_one_line_opt_out(self):
        manifest = tb.build_pack(str(self.dossier(lang="en")), cluster="london", out_root=self.out)
        email = self.pack_files(manifest, "flint-global")["email"].read_text(encoding="utf-8")
        header, body = email.split("\nHi [First Name],\n", 1)
        self.assertIn("PECR", header)
        self.assertNotIn("PECR", body)
        last = body.rstrip().splitlines()[-1]
        self.assertEqual(last, '[Your Name] · Arco · [postal address] · Reply "no thanks" and I won\'t email again.')

    def test_madrid_keeps_the_requested_firms(self):
        firms = tb.CLUSTERS["madrid"][1]
        self.assertIn("Political Intelligence Spain", firms)
        self.assertNotIn("Atrevia", firms)
        self.assertEqual(len(firms), 5)


@unittest.skipUnless(MADRID_SNAPSHOT.is_file() and COMMONS_SNAPSHOT.is_file(), "repo demo snapshots not present")
class RealSnapshotTests(_Workspace):
    def test_madrid_sanchez_feijoo_by_sitting_id(self):
        manifest = tb.build_pack("2026-11-19-sanchez-feijoo", cluster="madrid", out_root=self.out)
        self.assertEqual(manifest["source"], "demo/analysis/2026-11-19-sanchez-feijoo-dashboard.json")
        self.assertEqual(manifest["stats"]["verdicts"], {"context": 1, "supported": 1})
        files = self.pack_files(manifest, "harmon")
        email = files["email"].read_text(encoding="utf-8")
        self.assertIn("Asunto: Debate del 19 de noviembre de 2026", email)
        self.assertIn("Pedro Sánchez (PSOE)", email)
        self.assertIn("Alberto Núñez Feijóo (PP)", email)
        self.assertIn("«no hemos logrado aún resolver el problema de la vivienda» (veredicto: requiere contexto)",
                      email)
        for english in ("Electoral debate", "Pedro Sánchez and Alberto", "Said ", "Subject"):
            self.assertNotIn(english, email)
        with zipfile.ZipFile(files["docx"]) as zf:
            self.assertIn("https://www.boe.es/", zf.read("word/_rels/document.xml.rels").decode("utf-8"))

    def test_house_of_commons_meaningful_vote(self):
        manifest = tb.build_pack(str(COMMONS_SNAPSHOT), cluster="london", out_root=self.out)
        self.assertEqual(manifest["house"], "House of Commons")
        files = self.pack_files(manifest, "flint-global")
        note = files["txt"].read_text(encoding="utf-8")
        self.assertIn("[Misleading / omits context]", note)
        self.assertIn("publications.parliament.uk", note)
        email = files["email"].read_text(encoding="utf-8")
        self.assertIn("Sir Edward Leigh", email)
        self.assertIn("(verdict: misleading)", email)


if __name__ == "__main__":
    unittest.main()
