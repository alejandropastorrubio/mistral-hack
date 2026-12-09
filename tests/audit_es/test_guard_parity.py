"""Behaviour pin (§7.7): the Stage 5 quote guard and the fact-checker's ``guard_verdict()`` agree.

Every case runs through both. ``guard_verdict`` logs its drop reason ("Dropped citation (<reason>)"), so the test
compares reasons, not only survival, plus the quote text that would be published (the 600-character trim). If the
fact-checker's guard changes, this fails and someone has to decide explicitly whether the audit follows.
"""

from __future__ import annotations

import logging
import unittest

from despatch.audit.es.verify import evidence_backed, guard_quote
from despatch.factcheck import worker
from despatch.factcheck.worker import MAX_QUOTE_CHARS, MIN_QUOTE_CHARS, Source, Verdict, guard_verdict

URL = "https://www.boe.es/datosabiertos/api/legislacion-consolidada/id/BOE-A-2099-7001/texto/bloque/a5"
TEXT = ("Artículo 5. Plazos.\n1. Los plazos se computarán conforme a lo previsto en el artículo 12 de la Ley "
        "91/2099, de 2 de enero — salvo «disposición» en contrario.\n2. El plazo de presentación será de dos meses.")
LONG_WORDS = " ".join(["palabra"] * 120)                         # 959 chars with spaces: a faithful prefix exists
LONG_TOKEN = "x" * 700                                           # no word boundary in the second half of 600 chars

CASES = [
    # (name, url, quote, source text)
    ("exact", URL, "Los plazos se computarán conforme a lo previsto", TEXT),
    ("curly_vs_straight", URL, 'salvo "disposición" en contrario', TEXT),
    ("straight_apostrophe_curly_source", URL, "la Ley 'nueva' del artículo", "Según la Ley ‘nueva’ del artículo 3"),
    ("en_dash_vs_hyphen", URL, "de 2 de enero - salvo «disposición»", TEXT),
    ("extra_whitespace", URL, "Los   plazos\n se computarán   conforme", TEXT),
    ("ellipsis", URL, "Los plazos se computarán [...] artículo 12", TEXT),
    ("too_short_19", URL, "a" * 19, "a" * 40),
    ("long_enough_20", URL, "a" * 20, "a" * 40),
    ("unknown_url", URL + "x", "Los plazos se computarán conforme a lo previsto", TEXT),
    ("no_match", URL, "Los plazos se computarán en días naturales", TEXT),
    ("case_sensitive", URL, "los plazos se computarán conforme a lo previsto", TEXT),
    ("html_in_quote", URL, "Los <strong>plazos</strong> se computarán conforme", TEXT),
    ("long_trimmed_to_prefix", URL, LONG_WORDS, LONG_WORDS + " fin"),
    ("long_without_boundary", URL, LONG_TOKEN, LONG_TOKEN),
    # Other ellipsis spellings are ordinary text: published when verbatim in the source, an omission otherwise.
    ("unicode_bracket_ellipsis_verbatim", URL, "Los plazos se computarán […] artículo 12",
     "Los plazos se computarán […] artículo 12 de la Ley"),
    ("paren_ellipsis_verbatim", URL, "Los plazos se computarán (...) artículo 12",
     "Los plazos se computarán (...) artículo 12 de la Ley"),
    ("paren_unicode_ellipsis_verbatim", URL, "Los plazos se computarán (…) artículo 12",
     "Los plazos se computarán (…) artículo 12 de la Ley"),
    ("unicode_bracket_ellipsis_omission", URL, "Los plazos se computarán […] artículo 12", TEXT),
    ("paren_ellipsis_omission", URL, "Los plazos se computarán (...) artículo 12", TEXT),
    ("literal_ellipsis_verbatim_in_source", URL, "Los plazos se computarán [...] artículo 12",
     "Los plazos se computarán [...] artículo 12 de la Ley"),
]


def worker_result(url: str, quote: str, text: str) -> tuple[str | None, str | None]:
    """(drop reason or None, published quote or None) from the fact-checker's own guard."""
    verdict = Verdict(status="supported", summary="s", sources=[Source(label="l", url=url, quote=quote)])
    evidence = [{"url": URL, "label": "BOE", "text": text}]
    logger = logging.getLogger("despatch.factcheck")
    with unittest.TestCase().assertLogs(logger, level="INFO") as logs:
        logger.info("probe")
        checked = guard_verdict(verdict, evidence)
    dropped = [line for line in logs.output if "Dropped citation (" in line]
    if dropped:
        return dropped[0].split("Dropped citation (", 1)[1].split(")", 1)[0], None
    return None, checked.sources[0].quote


class GuardParityTest(unittest.TestCase):
    def test_constants_are_the_fact_checkers(self):
        self.assertEqual(MIN_QUOTE_CHARS, 20)
        self.assertEqual(MAX_QUOTE_CHARS, 600)

    def test_table_matches_guard_verdict(self):
        for name, url, quote, text in CASES:
            with self.subTest(name):
                expected_reason, expected_quote = worker_result(url, quote, text)
                reason, published = guard_quote(url, quote, {URL: text})
                self.assertEqual(reason, expected_reason)
                if expected_reason is None:
                    self.assertEqual(published, expected_quote)

    def test_expected_reasons(self):
        reasons = {name: guard_quote(url, quote, {URL: text})[0] for name, url, quote, text in CASES}
        self.assertEqual(reasons["ellipsis"], "ellipsis")
        self.assertEqual(reasons["too_short_19"], "too_short")
        self.assertIsNone(reasons["long_enough_20"])
        self.assertEqual(reasons["unknown_url"], "unknown_url")
        self.assertEqual(reasons["no_match"], "no_match")
        self.assertEqual(reasons["case_sensitive"], "no_match")
        self.assertIsNone(reasons["curly_vs_straight"])
        self.assertIsNone(reasons["en_dash_vs_hyphen"])
        self.assertIsNone(reasons["extra_whitespace"])
        self.assertEqual(reasons["long_without_boundary"], "too_long")
        reason, published = guard_quote(URL, LONG_WORDS, {URL: LONG_WORDS + " fin"})
        self.assertIsNone(reason)
        self.assertLessEqual(len(published), MAX_QUOTE_CHARS)
        self.assertTrue(LONG_WORDS.startswith(published) and published.endswith("palabra"))

    def test_ellipsis_rules_match_guard_verdict(self):
        reasons = {name: guard_quote(url, quote, {URL: text})[0] for name, url, quote, text in CASES}
        for name in ("unicode_bracket_ellipsis_verbatim", "paren_ellipsis_verbatim", "paren_unicode_ellipsis_verbatim"):
            self.assertIsNone(reasons[name], name)                         # verbatim source text is publishable
        self.assertEqual(reasons["unicode_bracket_ellipsis_omission"], "no_match")   # an omission never matches
        self.assertEqual(reasons["paren_ellipsis_omission"], "no_match")
        self.assertEqual(reasons["literal_ellipsis_verbatim_in_source"], "ellipsis")  # [...] is always refused
        self.assertTrue(evidence_backed("Los plazos se computarán (…) artículo 12", "Los plazos se computarán (…) "
                                        "artículo 12 de la Ley"))
        self.assertFalse(evidence_backed("Los plazos se computarán (…) artículo 12", TEXT))

    def test_helpers_are_imported_not_copied(self):
        from despatch.audit.es import verify
        self.assertIs(verify._quote_matches, worker._quote_matches)
        self.assertIs(verify._quote_long_enough, worker._quote_long_enough)
        self.assertIs(verify._trim_quote, worker._trim_quote)

    def test_trap_evidence_uses_the_same_matching(self):
        self.assertTrue(evidence_backed("salvo \"disposición\" en contrario", TEXT))
        self.assertFalse(evidence_backed("salvo [...] en contrario", TEXT))
        self.assertFalse(evidence_backed("SALVO «DISPOSICIÓN» EN CONTRARIO", TEXT))
        self.assertFalse(evidence_backed("Plazos.", TEXT, min_chars=12))


if __name__ == "__main__":
    unittest.main()
