"""Citation grammar (plan 1.2): refs come only from the quote or the bounded turn window; notes nominate, the
argument only binds, and `explanation` is never read."""

import inspect
import unittest

from despatch.factcheck import statute
from despatch.factcheck.statute.cite import MAX_REFS, TURN_WINDOW, refs_for_claim

OSA = ("act", "Online Safety Act 2023", 2023, None)
EQA = ("act", "Equality Act 2010", 2010, None)
DPA = ("act", "Data Protection Act 2018", 2018, None)
WTR = ("si", "Working Time Regulations 1998", 1998, None)
LEY12 = ("ley", "Ley 12/2023", 2023, "12/2023")
CP = ("lo", "Ley Orgánica 10/1995", 1995, "10/1995")

# (quote, jurisdiction, expected [(instrument, title, year, number, path, as_passed, range_end)])
GRAMMAR = [
    # UK Act sections
    ("Section 86 of the Online Safety Act 2023 creates a new offence.", "uk", [(*OSA, ("section", "86"), False, None)]),
    ("section 86(1)(e) of the Online Safety Act 2023", "uk", [(*OSA, ("section", "86", "1", "e"), False, None)]),
    ("s. 86 of the Online Safety Act 2023", "uk", [(*OSA, ("section", "86"), False, None)]),
    ("s.86(2) of the Online Safety Act 2023", "uk", [(*OSA, ("section", "86", "2"), False, None)]),
    ("Sections 86 to 88 of the Online Safety Act 2023", "uk", [(*OSA, ("section", "86"), False, "88")]),
    ("the Online Safety Act 2023, section 86", "uk", [(*OSA, ("section", "86"), False, None)]),
    ("section 1 of the Equality Act 2010", "uk", [(*EQA, ("section", "1"), False, None)]),
    ("Section 1, subsection (2) of the Equality Act 2010", "uk", [(*EQA, ("section", "1", "2"), False, None)]),
    ("section 1(2), paragraph (b) of the Equality Act 2010", "uk", [(*EQA, ("section", "1", "2", "b"), False, None)]),
    ("the Employment Rights Act 1996 (c. 18), section 98", "uk",
     [("act", "Employment Rights Act 1996", 1996, "18", ("section", "98"), False, None)]),
    # Schedule paragraphs
    ("Schedule 1, paragraph 1 of the Online Safety Act 2023", "uk",
     [(*OSA, ("schedule", "1", "paragraph", "1"), False, None)]),
    ("Sch. 3, paragraph 2(1) of the Data Protection Act 2018", "uk",
     [(*DPA, ("schedule", "3", "paragraph", "2", "1"), False, None)]),
    ("paragraph 2 of Schedule 3 to the Data Protection Act 2018", "uk",
     [(*DPA, ("schedule", "3", "paragraph", "2"), False, None)]),
    ("Schedule 3 to the Data Protection Act 2018", "uk", [(*DPA, (), False, None)]),  # whole schedule: title only
    # SI regulations, articles, rules and numbers
    ("regulation 13 of the Working Time Regulations 1998", "uk", [(*WTR, ("regulation", "13"), False, None)]),
    ("reg. 13(1) of the Working Time Regulations 1998", "uk", [(*WTR, ("regulation", "13", "1"), False, None)]),
    ("regulation 6 of the Health Protection (Coronavirus, Restrictions) (England) Regulations 2020", "uk",
     [("si", "Health Protection (Coronavirus, Restrictions) (England) Regulations 2020", 2020, None,
       ("regulation", "6"), False, None)]),
    ("article 3 of the Town and Country Planning (Use Classes) Order 1987", "uk",
     [("si", "Town and Country Planning (Use Classes) Order 1987", 1987, None, ("article", "3"), False, None)]),
    ("rule 3.1 of the Civil Procedure Rules 1998", "uk",  # dotted CPR numbering is not a provision path: title only
     [("si", "Civil Procedure Rules 1998", 1998, None, (), False, None)]),
    ("regulation 2 of S.I. 2010/1226", "uk", [("si", "S.I. 2010/1226", 2010, "1226", ("regulation", "2"), False, None)]),
    ("regulation 2 of SI 2010 No. 1226", "uk", [("si", "S.I. 2010/1226", 2010, "1226", ("regulation", "2"), False, None)]),
    # As enacted / as made
    ("section 98 of the Employment Rights Act 1996 as originally enacted", "uk",
     [("act", "Employment Rights Act 1996", 1996, None, ("section", "98"), True, None)]),
    ("section 98 of the Employment Rights Act 1996 as enacted", "uk",
     [("act", "Employment Rights Act 1996", 1996, None, ("section", "98"), True, None)]),
    # Bills
    ("clause 44 of the Renters' Rights Bill", "uk", [("bill", "Renters' Rights Bill", None, None, ("clause", "44"), False, None)]),
    ("new clause 7 of the Planning and Infrastructure Bill", "uk",
     [("bill", "Planning and Infrastructure Bill", None, None, ("new_clause", "7"), False, None)]),
    # Titles only, unbound provisions, numbered titles
    ("The Online Safety Act 2023 is working.", "uk", [(*OSA, (), False, None)]),
    ("Section 86 makes it an offence.", "uk", []),
    ("the Housing (No. 2) Act 1988", "uk", [("act", "Housing (No. 2) Act 1988", 1988, None, (), False, None)]),
    # Spain: articles, apartados, letters
    ("el artículo 18 de la Ley 12/2023", "es", [(*LEY12, ("article", "18"), False, None)]),
    ("art. 18.2 de la Ley 12/2023", "es", [(*LEY12, ("article", "18", "2"), False, None)]),
    ("el artículo 18.2.a) de la Ley 12/2023", "es", [(*LEY12, ("article", "18", "2", "a"), False, None)]),
    ("la Ley Orgánica 3/2018, artículo 6", "es", [("lo", "Ley Orgánica 3/2018", 2018, "3/2018", ("article", "6"), False, None)]),
    # Spain: disposiciones
    ("la disposición adicional tercera de la Ley 12/2023", "es", [(*LEY12, ("disposicion", "adicional", "3"), False, None)]),
    ("DA 3ª de la Ley Orgánica 10/2022", "es",
     [("lo", "Ley Orgánica 10/2022", 2022, "10/2022", ("disposicion", "adicional", "3"), False, None)]),
    ("la disposición transitoria única de la Ley 12/2023", "es",
     [(*LEY12, ("disposicion", "transitoria", "unica"), False, None)]),
    # Spain: rangos
    ("artículo 1 del Real Decreto-ley 5/2023", "es", [("rdl", "Real Decreto-ley 5/2023", 2023, "5/2023", ("article", "1"), False, None)]),
    ("el artículo 2 del Real Decreto 1/2024", "es", [("rd", "Real Decreto 1/2024", 2024, "1/2024", ("article", "2"), False, None)]),
    ("artículo 3 del Real Decreto Legislativo 2/2015", "es",
     [("rdleg", "Real Decreto Legislativo 2/2015", 2015, "2/2015", ("article", "3"), False, None)]),
    # Spain: codes and acronyms
    ("el art. 183 ter del Código Penal", "es", [(*CP, ("article", "183ter"), False, None)]),
    ("el artículo 181 del Código Penal", "es", [(*CP, ("article", "181"), False, None)]),
    ("el artículo 6 de la LOPDGDD", "es", [("lo", "Ley Orgánica 3/2018", 2018, "3/2018", ("article", "6"), False, None)]),
    ("el artículo 21 de la LPAC", "es", [("ley", "Ley 39/2015", 2015, "39/2015", ("article", "21"), False, None)]),
    ("el artículo 34 del Estatuto de los Trabajadores", "es",
     [("rdleg", "Real Decreto Legislativo 2/2015", 2015, "2/2015", ("article", "34"), False, None)]),
    # Spain: original wording, title only, unbound
    ("el artículo 18 de la Ley 12/2023 en su redacción original", "es", [(*LEY12, ("article", "18"), True, None)]),
    ("La Ley 12/2023 de vivienda", "es", [(*LEY12, (), False, None)]),
    ("el artículo 18 dice otra cosa", "es", []),
]


def shape(refs):
    return [(ref.instrument, ref.title, ref.year, ref.number, ref.path, ref.as_passed, ref.range_end) for ref in refs]


class GrammarTests(unittest.TestCase):
    def test_grammar_rows(self):
        self.assertGreaterEqual(len(GRAMMAR), 40)
        for quote, jurisdiction, expected in GRAMMAR:
            with self.subTest(quote=quote):
                refs = refs_for_claim({"quote": quote}, jurisdiction=jurisdiction)
                self.assertEqual(shape(refs), expected)
                for ref in refs:
                    self.assertEqual(ref.origin, "quote")
                    self.assertEqual(ref.jurisdiction, jurisdiction)
                    self.assertIn(" ".join(ref.surface.split()).casefold(), " ".join(quote.split()).casefold())

    def test_jurisdiction_comes_from_the_session_when_not_given(self):
        class Session:
            country = "es"
        refs = refs_for_claim({"quote": "el artículo 18 de la Ley 12/2023"}, Session())
        self.assertEqual(shape(refs), [(*LEY12, ("article", "18"), False, None)])
        self.assertEqual(refs_for_claim({"quote": "el artículo 18 de la Ley 12/2023"}, jurisdiction="fr"), [])

    def test_three_ref_cap(self):
        quote = ("section 3 of the Climate Change Act 2008 and section 1 of the Equality Act 2010 and section 2 of the "
                 "Human Rights Act 1998 and section 4 of the Fraud Act 2006")
        refs = refs_for_claim({"quote": quote}, jurisdiction="uk")
        self.assertEqual(MAX_REFS, 3)
        self.assertEqual([ref.title for ref in refs], ["Climate Change Act 2008", "Equality Act 2010", "Human Rights Act 1998"])

    def test_provision_refs_rank_before_title_only_refs(self):
        quote = "The Equality Act 2010 matters, and section 86 of the Online Safety Act 2023 creates an offence."
        refs = refs_for_claim({"quote": quote}, jurisdiction="uk")
        self.assertEqual(shape(refs), [(*OSA, ("section", "86"), False, None), (*EQA, (), False, None)])


class ProvenanceTests(unittest.TestCase):
    def test_explanation_only_citation_yields_no_ref(self):
        claim = {"quote": "This new law is not working at all.", "argument": "The law is failing.",
                 "context": [{"kind": "law", "term": "the new law",
                              "explanation": "Section 86 of the Online Safety Act 2023 creates the offence."}]}
        self.assertEqual(refs_for_claim(claim, jurisdiction="uk"), [])

    def test_unlocated_note_term_yields_no_ref(self):
        claim = {"quote": "This law is not working at all.",
                 "context": [{"kind": "law", "term": "Online Safety Act 2023", "explanation": ""}]}
        with self.assertLogs("despatch.factcheck.statute", level="INFO") as logs:
            self.assertEqual(refs_for_claim(claim, jurisdiction="uk"), [])
        self.assertTrue(any("note_unlocated" in line for line in logs.output))

    def test_located_note_term_is_only_a_nomination(self):
        claim = {"quote": "The Online Safety Act 2023 is not working.",
                 "context": [{"kind": "law", "term": "Online Safety Act 2023", "explanation": "section 86"}]}
        self.assertEqual(shape(refs_for_claim(claim, jurisdiction="uk")), [(*OSA, (), False, None)])

    def test_argument_only_citation_yields_no_ref(self):
        claim = {"quote": "They promised this and it never happened.",
                 "argument": "Section 86 of the Online Safety Act 2023 was never commenced."}
        self.assertEqual(refs_for_claim(claim, jurisdiction="uk"), [])

    def test_argument_binds_a_located_bare_provision(self):
        claim = {"quote": "Section 86 makes it an offence to send these messages.",
                 "argument": "The Online Safety Act 2023 makes cyberflashing an offence."}
        refs = refs_for_claim(claim, jurisdiction="uk")
        self.assertEqual(shape(refs), [(*OSA, ("section", "86"), False, None)])
        self.assertEqual(refs[0].origin, "quote")

    def test_argument_binds_spanish_bare_article(self):
        claim = {"quote": "El artículo 18 permite declarar zonas tensionadas.", "argument": "Según la Ley 12/2023, ..."}
        self.assertEqual(shape(refs_for_claim(claim, jurisdiction="es")), [(*LEY12, ("article", "18"), False, None)])

    def test_ambiguous_argument_binding_is_dropped(self):
        claim = {"quote": "Section 5 makes it an offence.",
                 "argument": "Both the Online Safety Act 2023 and the Equality Act 2010 apply here."}
        self.assertEqual(refs_for_claim(claim, jurisdiction="uk"), [])

    def test_sitting_bill_binds_a_bare_clause(self):
        claim = {"quote": "Clause 44 abolishes no-fault evictions."}
        bills = [{"title": "Renters' Rights Bill", "bill_id": 3764}]
        refs = refs_for_claim(claim, active_bills=bills, jurisdiction="uk")
        self.assertEqual(shape(refs), [("bill", "Renters' Rights Bill", None, "3764", ("clause", "44"), False, None)])
        self.assertEqual(refs[0].origin, "sitting_bill")

    def test_sitting_bill_binding_needs_one_or_one_current_bill(self):
        claim = {"quote": "Clause 44 abolishes no-fault evictions."}
        two = [{"title": "Renters' Rights Bill"}, {"title": "Planning and Infrastructure Bill"}]
        self.assertEqual(refs_for_claim(claim, active_bills=two, jurisdiction="uk"), [])
        current = [{"title": "Renters' Rights Bill"}, {"title": "Planning and Infrastructure Bill", "current": True}]
        refs = refs_for_claim(claim, active_bills=current, jurisdiction="uk")
        self.assertEqual([ref.title for ref in refs], ["Planning and Infrastructure Bill"])

    def test_sitting_bill_never_binds_spanish_or_schedule_refs(self):
        bills = [{"title": "Renters' Rights Bill"}]
        self.assertEqual(refs_for_claim({"quote": "Schedule 2, paragraph 4 changes this."}, active_bills=bills,
                                        jurisdiction="uk"), [])

    def test_turn_window_supplies_the_title(self):
        turn = ("We legislated last year. Under the Online Safety Act 2023 we went further. "
                "Section 86 makes it an offence to send these images. That is the record.")
        claim = {"quote": "Section 86 makes it an offence to send these images."}
        refs = refs_for_claim(claim, turn=turn, jurisdiction="uk")
        self.assertEqual(shape(refs), [(*OSA, ("section", "86"), False, None)])
        self.assertEqual(refs[0].origin, "turn")
        self.assertEqual(shape(refs_for_claim(claim, turn={"text": turn}, jurisdiction="uk")), shape(refs))

    def test_turn_text_outside_the_window_is_ignored(self):
        far = "Under the Online Safety Act 2023 we went further. " + ("Filler words here. " * 80)
        claim = {"quote": "Section 86 makes it an offence to send these images."}
        turn = far + claim["quote"] + " That is the record."
        self.assertGreater(len(far), TURN_WINDOW)
        self.assertEqual(refs_for_claim(claim, turn=turn, jurisdiction="uk"), [])

    def test_turn_is_ignored_when_the_quote_is_not_in_it(self):
        claim = {"quote": "Section 86 makes it an offence."}
        turn = "Under the Online Safety Act 2023, section 86 applies."
        self.assertEqual(refs_for_claim(claim, turn=turn, jurisdiction="uk"), [])

    def test_refs_for_claim_and_legal_evidence_accept_turn(self):
        self.assertIn("turn", inspect.signature(refs_for_claim).parameters)
        self.assertIn("turn", inspect.signature(statute.legal_evidence).parameters)


class UnrelatedInstrumentTests(unittest.TestCase):
    """A provision explicitly attached to an instrument the grammar cannot resolve never binds to another title."""

    def test_named_instrument_without_a_year_never_borrows_an_earlier_act(self):
        quote = "The Online Safety Act 2023 is clear, and section 3 of the Human Rights Act requires compatibility."
        self.assertEqual(shape(refs_for_claim({"quote": quote}, jurisdiction="uk")), [(*OSA, (), False, None)])
        for quote in ("The Online Safety Act 2023 is clear. Under the Human Rights Act, section 3 requires it.",
                      "The Online Safety Act 2023 is clear, and section 3 of the HRA requires it.",
                      "The Online Safety Act 2023 is clear; Article 8 of the European Convention on Human Rights applies."):
            with self.subTest(quote=quote):
                self.assertTrue(all(not ref.path for ref in refs_for_claim({"quote": quote}, jurisdiction="uk")))

    def test_named_instrument_blocks_the_argument_and_sitting_fallbacks(self):
        bills = [{"title": "Renters' Rights Bill"}]
        for quote in ("Section 3 of the Human Rights Act requires compatibility.",
                      "Under the Human Rights Act, section 3 requires compatibility."):
            with self.subTest(quote=quote):
                claim = {"quote": quote, "argument": "The Online Safety Act 2023 applies here."}
                self.assertEqual(refs_for_claim(claim, active_bills=bills, jurisdiction="uk"), [])

    def test_spanish_constitution_never_borrows_an_earlier_ley(self):
        quote = "La Ley 12/2023 es clara, y el artículo 155 de la Constitución lo permite."
        self.assertEqual(shape(refs_for_claim({"quote": quote}, jurisdiction="es")), [(*LEY12, (), False, None)])
        self.assertTrue(all(not ref.path for ref in refs_for_claim(
            {"quote": "La Ley 12/2023 es clara y el artículo 155 CE también."}, jurisdiction="es")))
        claim = {"quote": "El artículo 155 de la Constitución lo permite.", "argument": "Según la Ley 12/2023, ..."}
        self.assertEqual(refs_for_claim(claim, jurisdiction="es"), [])

    def test_unrelated_wording_keeps_the_ordinary_bindings(self):
        cases = [
            ("The Online Safety Act 2023 is clear: section 86 requires consultation.", "uk", [(*OSA, ("section", "86"), False, None)]),
            ("La Ley 12/2023 es clara: el artículo 18 permite declarar zonas.", "es", [(*LEY12, ("article", "18"), False, None)]),
            ("Section 86 of the Act requires consultation.", "uk", [(*OSA, ("section", "86"), False, None)]),
        ]
        for quote, jurisdiction, expected in cases:
            with self.subTest(quote=quote):
                claim = {"quote": quote, "argument": "Online Safety Act 2023"} if "of the Act" in quote else {"quote": quote}
                self.assertEqual(shape(refs_for_claim(claim, jurisdiction=jurisdiction)), expected)


class OriginalTextLocalityTests(unittest.TestCase):
    """Only an explicit request attached to the cited provision asks for the as-enacted / original text."""

    def test_unrelated_clauses_never_request_the_original(self):
        for quote, jurisdiction in (
                ("As made clear by section 86 of the Online Safety Act 2023, OFCOM must consult.", "uk"),
                ("Section 86 of the Online Safety Act 2023, as made clear by the minister, requires consultation.", "uk"),
                ("The original wording of the Bill was different, but section 86 of the Online Safety Act 2023 applies.", "uk"),
                ("When it was first enacted nobody noticed, but section 86 of the Online Safety Act 2023 applies.", "uk"),
                ("El texto original de la reforma era otro, pero el artículo 18 de la Ley 12/2023 obliga.", "es")):
            with self.subTest(quote=quote):
                refs = refs_for_claim({"quote": quote}, jurisdiction=jurisdiction)
                self.assertEqual(len(refs), 1)
                self.assertFalse(refs[0].as_passed)

    def test_attached_requests_do(self):
        for quote, jurisdiction in (
                ("The original text of section 86 of the Online Safety Act 2023 required it.", "uk"),
                ("Section 86 of the Online Safety Act 2023 as originally enacted required it.", "uk"),
                ("Section 86, as enacted, required it.", "uk"),
                ("el artículo 18 de la Ley 12/2023, en su redacción original, decía otra cosa", "es"),
                ("la redacción original del artículo 18 de la Ley 12/2023 decía otra cosa", "es")):
            with self.subTest(quote=quote):
                claim = {"quote": quote, "argument": "Online Safety Act 2023"}
                refs = refs_for_claim(claim, jurisdiction=jurisdiction)
                self.assertEqual(len(refs), 1)
                self.assertTrue(refs[0].as_passed)

    def test_uncapped_listing_for_the_facade(self):
        quote = ("section 3 of the Climate Change Act 2008 and section 1 of the Equality Act 2010 and section 2 of the "
                 "Human Rights Act 1998 and section 4 of the Fraud Act 2006")
        self.assertEqual(len(refs_for_claim({"quote": quote}, jurisdiction="uk", limit=None)), 4)


if __name__ == "__main__":
    unittest.main()
