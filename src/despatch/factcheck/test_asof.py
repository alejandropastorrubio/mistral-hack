import dataclasses
import json
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch

from despatch.factcheck import exa
from despatch.factcheck.asof import AsOf, cache_date, coerce_as_of, effective_as_of, iso_date
from despatch.factcheck.packs import ES, UK
from despatch.live import sessions
from despatch.live.sessions import SessionConfig

TODAY = date.today().isoformat()


def _cfg(**overrides) -> SessionConfig:
    base = dict(id="2026-12-08-upload-x", title="Upload", house="Commons", date=TODAY,
                clip_start_utc=f"{TODAY}T00:00:00Z", video="", parliamentlive_event=None, chair="Speaker",
                government_parties=(), briefing="", imported=True)
    return SessionConfig(**{**base, **overrides})


class EffectiveAsOfTests(unittest.TestCase):
    def test_priority_as_of_then_date_then_session_id_then_none(self):
        claim = {"session": "2016-02-22-cameron"}
        self.assertEqual(effective_as_of(claim, _cfg(as_of="2019-01-15", date="2020-01-01")),
                         AsOf("2019-01-15", False, "as_of"))
        self.assertEqual(effective_as_of(claim, _cfg(date="2020-01-01")), AsOf("2020-01-01", False, "date"))
        self.assertEqual(effective_as_of(claim, None), AsOf("2016-02-22", False, "session_id"))
        self.assertEqual(effective_as_of(claim), AsOf("2016-02-22", False, "session_id"))
        self.assertEqual(effective_as_of({"session": "s"}, None), AsOf(None, False, "none"))
        self.assertEqual(effective_as_of({}, None), AsOf(None, False, "none"))
        self.assertEqual(effective_as_of(None, None), AsOf(None, False, "none"))

    def test_dossier_import_uses_the_original_date_not_the_new_id_prefix(self):
        imported = _cfg(id=f"{TODAY}-dossier-2019-brexit", date="2019-01-15")
        found = effective_as_of({"session": imported.id}, imported)
        self.assertEqual((found.date, found.source), ("2019-01-15", "date"))

    def test_upload_dated_today_is_a_replay_not_live(self):
        upload = _cfg()
        found = effective_as_of({"session": upload.id}, upload)
        self.assertEqual(found.date, TODAY)
        self.assertFalse(found.live)
        self.assertEqual(cache_date(found), TODAY)
        corrected = dataclasses.replace(upload, as_of="2019-01-15")
        self.assertEqual(effective_as_of({"session": upload.id}, corrected), AsOf("2019-01-15", False, "as_of"))

    def test_live_comes_only_from_capture_flags(self):
        for flag in ("live", "mic", "tab_audio"):
            with self.subTest(flag=flag):
                found = effective_as_of({}, _cfg(date="2019-01-15", **{flag: True}))
                self.assertTrue(found.live)
                self.assertEqual(found.date, "2019-01-15")
                self.assertIsNone(cache_date(found))
        self.assertFalse(effective_as_of({}, _cfg()).live)

    def test_invalid_as_of_is_normalised_and_falls_back(self):
        for bad in ("15/01/2019", "2019-13-01", "2019-01-15T10:00:00Z", "", "yesterday", 20190115, ["2019-01-15"]):
            with self.subTest(bad=bad):
                cfg = _cfg(as_of=bad, date="2020-02-02")
                self.assertIsNone(cfg.as_of)
                self.assertEqual(effective_as_of({}, cfg), AsOf("2020-02-02", False, "date"))
        self.assertEqual(_cfg(as_of=" 2019-01-15 ").as_of, "2019-01-15")
        self.assertEqual(_cfg(as_of="2019-01-15").public()["as_of"], "2019-01-15")
        self.assertIsNone(_cfg().public()["as_of"])

    def test_load_imported_keeps_a_session_with_a_malformed_as_of(self):
        with tempfile.TemporaryDirectory() as folder:
            imported = Path(folder)
            good = dataclasses.asdict(_cfg(id="2026-12-01-es-good", country="es", source_language="es", as_of="2026-11-19"))
            bad = dataclasses.asdict(_cfg(id="2026-12-01-es-bad", country="es", source_language="es"))
            bad["as_of"] = "not a date"
            other = dataclasses.asdict(_cfg(id="2026-12-01-es-list", country="es", source_language="es"))
            other["as_of"] = ["2026-11-19"]
            for data in (good, bad, other):
                (imported / f"{data['id']}.json").write_text(json.dumps(data))
            with patch.object(sessions, "IMPORTED", imported):
                loaded = sessions.load_imported()
        self.assertEqual(loaded["2026-12-01-es-good"].as_of, "2026-11-19")
        for sid in ("2026-12-01-es-bad", "2026-12-01-es-list"):
            self.assertIsNone(loaded[sid].as_of)
            self.assertEqual(loaded[sid].country, "es")  # never silently falls back to the UK pack

    def test_saved_session_round_trips_as_of(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(sessions, "IMPORTED", Path(folder)):
            _cfg(id="2026-12-01-round-trip", as_of="2019-01-15").save()
            self.assertEqual(sessions.load_imported()["2026-12-01-round-trip"].as_of, "2019-01-15")

    def test_helpers(self):
        self.assertEqual(iso_date("2019-01-15"), "2019-01-15")
        self.assertIsNone(iso_date("2019-01-15-pmqs"))
        self.assertEqual(iso_date("2019-01-15-pmqs", prefix=True), "2019-01-15")
        self.assertEqual(iso_date(date(2019, 1, 15)), "2019-01-15")
        self.assertIsNone(iso_date(None))
        # A bare legacy date keeps the historical rule (undated items allowed); None derives from the claim.
        self.assertEqual(coerce_as_of("2019-01-15"), AsOf("2019-01-15", True, "date"))
        self.assertEqual(coerce_as_of(None, {"session": "2019-01-15-x"}), AsOf("2019-01-15", False, "session_id"))
        found = AsOf("2019-01-15", False, "as_of")
        self.assertIs(coerce_as_of(found), found)


class PackCutoffTests(unittest.TestCase):
    def test_cutoff_for_delegates_to_effective_as_of(self):
        claim = {"session": "2026-12-08-upload"}
        self.assertEqual(UK.cutoff_for(claim, _cfg(as_of="2019-01-15")), "2019-01-15")
        self.assertEqual(UK.cutoff_for(claim, _cfg(date="2020-01-01")), "2020-01-01")
        self.assertEqual(UK.cutoff_for(claim), "2026-12-08")
        self.assertIsNone(UK.cutoff_for({"session": "s"}))
        self.assertEqual(ES.cutoff_for({"session": "s"}), ES.default_cutoff)
        self.assertEqual(ES.cutoff_for({"session": "s"}, _cfg(as_of="2023-07-01")), "2023-07-01")

    def test_exa_allows_un_org(self):
        self.assertIn("un.org", exa.DOMAINS)


class ExaCutoffTests(unittest.IsolatedAsyncioTestCase):
    async def test_exa_deep_search_uses_the_cutoff_and_replay_rule(self):
        calls = []

        async def fake_search(client, query, as_of, limit=5, **kwargs):
            calls.append((as_of, kwargs.get("require_date")))
            return []

        with patch.object(exa, "search", side_effect=fake_search):
            await exa.deep_search(None, {"argument": "x", "session": "2026-12-08-x"}, as_of=AsOf("2019-01-15", False, "as_of"))
            await exa.deep_search(None, {"argument": "x"}, as_of=AsOf("2026-12-08", True, "date"))
            await exa.deep_search(None, {"argument": "x", "session": "2016-02-22-x"})
        self.assertEqual(calls, [("2019-01-15", True)] * 3 + [("2026-12-08", False)] * 3 + [("2016-02-22", True)] * 3)


if __name__ == "__main__":
    unittest.main()
