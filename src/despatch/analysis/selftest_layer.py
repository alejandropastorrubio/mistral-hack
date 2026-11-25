"""Offline checks for the analysis layer (no network: every Mistral call is replaced).

    uv run --no-sync python -m despatch.analysis.selftest        # runs these too

Covers parsing, deterministic ids, quote verification, retractions on re-analysis, the rule-based
interjections and the chapter reducer.
"""

from __future__ import annotations

from . import chapters as chapters_mod
from . import commitments as commitments_mod
from . import qa as qa_mod
from .analyst import SessionAnalyst
from .chapters import ChapterTracker
from .commitments import CommitmentTracker, has_commitment_cue
from .house import forum_kind, house_context, language_name
from .interjections import InterjectionDetector
from .models import ChapterSummary, CommitmentAnalysis, CommitmentFinding, QAAnalysis, QAFinding
from .postprocess import check_priority
from .qa import EVASION_TYPES, QATracker, looks_like_question, quality_of

S = "layer-selftest"
CALLS: list[str] = []
REPLIES: dict[type, object] = {}


async def fake_structured(system, user, schema, **kwargs):
    CALLS.append(schema.__name__)
    reply = REPLIES.get(schema)
    if callable(reply):
        return reply(system, user)
    if reply is None:
        raise RuntimeError(f"no fake reply for {schema.__name__}")
    return reply


def T(tid: str, speaker: str, text: str, t0: float, t1: float, party: str | None = "Lab", side: str = "government",
      **extra) -> dict:
    return {"type": "turn", "id": tid, "session": S, "speaker": speaker, "party": party, "member_id": None,
            "t_start": t0, "t_end": t1, "text": text, "pass": 1, "side": side,
            "speaker_key": speaker.lower().replace(" ", ""), **extra}


def chair(tid, text, t0, t1, name="Mr Speaker"):
    return T(tid, name, text, t0, t1, party="Speaker", side="chair")


# -- house / D8 ----------------------------------------------------------------------------------
async def test_house_and_language():
    assert language_name("es") == "Spanish" and language_name("es-ES") == "Spanish"
    assert language_name("Spanish") == "Spanish" and language_name(None) == "English"
    assert forum_kind("House of Commons") == "commons"
    assert forum_kind("House of Lords") == "lords"
    assert forum_kind("Public Bill Committee") == "committee"
    assert forum_kind("Westminster Hall") == "committee"
    assert forum_kind("Congreso de los Diputados") == "congreso"
    assert forum_kind("Academia de Televisión · Electoral debate") == "debate"
    assert forum_kind("House of Commons", mic=True) == "debate"
    block = house_context("Congreso de los Diputados", "es").prompt_block()
    assert "Spanish" in block and "Congreso" in block


async def test_check_priority_orders_types():
    hi = check_priority("number", 0.6, True, ["£180bn"])     # same model score, different types
    mid = check_priority("causal", 0.6, True)
    low = check_priority("promise", 0.6, True)
    opinion = check_priority("other", 0.6, False)
    assert 0 <= opinion < low < mid < hi <= 1, (hi, mid, low, opinion)
    assert check_priority("number", 1.0, False) <= 0.3


# -- D1 ------------------------------------------------------------------------------------------
async def test_clarity_mapping_is_complete():
    assert len(EVASION_TYPES) == 9
    levels = {quality_of(e) for e in EVASION_TYPES}
    assert levels == {"clear_reply", "ambivalent", "clear_non_reply"}
    assert quality_of("Explicit") == "clear_reply" and quality_of("Claims ignorance") == "clear_non_reply"
    assert quality_of("Partial/half-answer") == "ambivalent"


async def test_question_detection_multilingual():
    assert looks_like_question("Will the Prime Minister cut welfare in this Parliament?")
    assert looks_like_question("Señor Sánchez, ¿cuál es el balance que hace usted de la")
    assert looks_like_question("To ask His Majesty’s Government what they expect the framework to deliver.")
    assert looks_like_question("Does the Minister agree that fines should not be a cost of doing business")
    assert not looks_like_question("We will publish our response next month. It is a good plan.")


def pmqs():
    return [T("t_00001000", "Kemi Badenoch", "I add my tribute. Will the Prime Minister cut welfare in this Parliament?",
              1, 10, party="Con", side="opposition"),
            chair("t_00010500", "Order.", 10.5, 11),
            T("t_00011000", "Andy Burnham", "I will do everything I can as quickly as possible to get the welfare bill "
              "down. We received the landmark report yesterday.", 11, 30)]


async def test_qa_candidates_and_walk_back():
    q = QATracker(S)
    for t in pmqs():
        q.observe(t)
    assert [c["id"] for c in q.candidates(pmqs()[2])] == ["t_00001000"]
    assert q.candidates(pmqs()[1]) == []                       # the chair never answers
    # Lords: tabled question, "beg leave" (no question), answer
    lords = [T("t_1", "Lord Roborough", "To ask His Majesty’s Government what they expect the Land Use Framework "
               "to deliver.", 0, 5, party="Con"),
             T("t_2", "Lord Roborough", "My Lords, I beg leave to ask the Question standing in my name.", 5, 8, party="Con"),
             T("t_3", "Baroness Hayman", "My Lords, the land use framework will help to deliver development faster.", 8, 20)]
    q2 = QATracker(S)
    for t in lords:
        q2.observe(t)
    assert [c["id"] for c in q2.candidates(lords[2])] == ["t_1"]
    # the answerer's previous substantial turn closes the window
    long = " ".join(["word"] * 30)
    seq = [T("t_a", "A", "Why did you do it?", 0, 1, side="opposition"),
           T("t_b", "B", long, 1, 2), T("t_c", "A", "And what about this", 2, 3, side="opposition"),
           T("t_d", "B", "Because it is the right thing.", 3, 4)]
    q3 = QATracker(S)
    for t in seq:
        q3.observe(t)
    assert [c["id"] for c in q3.candidates(seq[3])] == ["t_c"]


async def test_qa_events_quotes_ids_and_retract():
    CALLS.clear()
    REPLIES[QAAnalysis] = QAAnalysis(pairs=[
        QAFinding(question_turn_id="t_00001000", asked="Whether welfare will be cut this Parliament",
                  question_quote="will the prime minister cut welfare in this parliament",   # case differs
                  given="Will try to get the bill down, no timeframe",
                  answer_quote="I will do everything I can as quickly as possible", evasion_type="General",
                  evasion_explanation="No timeframe was given."),
        QAFinding(question_turn_id="t_99999999", asked="x", question_quote="x", given="x",
                  answer_quote="x", evasion_type="Explicit", evasion_explanation="not a candidate"),
    ])
    q = QATracker(S)
    turns = pmqs()
    for t in turns:
        q.observe(t)
    events = await q.analyse(turns[2])
    assert [e["id"] for e in events] == ["qa_00001000_00011000"], events
    e = events[0]
    assert e["question_quote"] == "Will the Prime Minister cut welfare in this Parliament"
    assert e["answer_quote"] == "I will do everything I can as quickly as possible"
    assert e["answer_quality"] == "ambivalent" and e["evasion_type"] == "General"
    assert e["asker"] == "Kemi Badenoch" and e["answerer"] == "Andy Burnham"
    assert 11 <= e["t"] <= 30 and 1 <= e["t_question"] <= 10
    # the answer continues in a second turn and the model now finds no pair: re-judged and retracted
    REPLIES[QAAnalysis] = QAAnalysis(pairs=[])
    more = T("t_00031000", "Andy Burnham", "We are making progress immediately.", 31, 35)
    q.observe(more)
    out = await q.analyse(more)
    assert out == [{"type": "qa.retract", "id": "qa_00001000_00011000", "session": S,
                    "answer_turn_id": "t_00011000"}], out


async def test_qa_identical_rejudgement_is_not_republished():
    REPLIES[QAAnalysis] = QAAnalysis(pairs=[QAFinding(
        question_turn_id="t_00001000", asked="a", question_quote="cut welfare", given="g",
        answer_quote="get the welfare bill down", evasion_type="General", evasion_explanation="e")])
    q = QATracker(S)
    for t in pmqs():
        q.observe(t)
    assert len(await q.analyse(pmqs()[2])) == 1
    more = T("t_00031000", "Andy Burnham", "We are making progress immediately on all of it.", 31, 35)
    q.observe(more)
    assert await q.analyse(more) == []             # same judgement after the run grew: nothing new


async def test_qa_review_with_another_model_replaces_same_id():
    REPLIES[QAAnalysis] = QAAnalysis(pairs=[QAFinding(
        question_turn_id="t_00001000", asked="a", question_quote="cut welfare", given="g",
        answer_quote="get the welfare bill down", evasion_type="General", evasion_explanation="e")])
    a = SessionAnalyst(S)
    for t in pmqs():
        a.observe(t)
    first = [e for e in await a.analyse_turn(pmqs()[2]) if e["type"] == "qa"]
    REPLIES[QAAnalysis] = QAAnalysis(pairs=[QAFinding(
        question_turn_id="t_00001000", asked="a", question_quote="cut welfare", given="g",
        answer_quote="get the welfare bill down", evasion_type="Implicit", evasion_explanation="e")])
    CALLS.clear()
    second = [e for e in await a.review_turn(pmqs()[2]) if e["type"] == "qa"]
    assert CALLS == ["QAAnalysis"] and [e["id"] for e in second] == [e["id"] for e in first]
    assert second[0]["evasion_type"] == "Implicit"


async def test_qa_invented_quote_is_not_published():
    REPLIES[QAAnalysis] = QAAnalysis(pairs=[QAFinding(
        question_turn_id="t_00001000", asked="a", question_quote="something she never said at all here",
        given="g", answer_quote="words that are nowhere in the answer at all", evasion_type="Dodging",
        evasion_explanation="e")])
    q = QATracker(S)
    for t in pmqs():
        q.observe(t)
    [e] = await q.analyse(pmqs()[2])
    assert e["answer_quote"] == ""                                   # not verified -> empty
    assert e["question_quote"] == "Will the Prime Minister cut welfare in this Parliament?"  # literal fallback


async def test_qa_same_text_new_name_reuses_judgement():
    REPLIES[QAAnalysis] = QAAnalysis(pairs=[QAFinding(
        question_turn_id="t_00001000", asked="a", question_quote="cut welfare", given="g",
        answer_quote="get the welfare bill down", evasion_type="Implicit", evasion_explanation="e")])
    q = QATracker(S)
    turns = pmqs()
    turns[2] = {**turns[2], "speaker": "Unknown (speaker_2)", "speaker_key": "unknown"}
    for t in turns:
        q.observe(t)
    await q.analyse(turns[2])
    CALLS.clear()
    named = {**turns[2], "speaker": "Andy Burnham", "speaker_key": "andyburnham", "pass": 2}
    [e] = await q.analyse(named)
    assert CALLS == [] and e["answerer"] == "Andy Burnham", (CALLS, e)


async def test_qa_no_candidates_no_call():
    CALLS.clear()
    q = QATracker(S)
    t = T("t_1", "A", "We will publish our plan next week and it will be good.", 0, 5)
    assert await q.analyse(t) == [] and CALLS == []


# -- D5 ------------------------------------------------------------------------------------------
async def test_commitment_cues():
    assert has_commitment_cue("I will arrange for a Minister to meet him.")
    assert has_commitment_cue("I’ll write to the noble Baroness.")
    assert has_commitment_cue("Les vamos a dar avales hasta el 100%.")
    assert has_commitment_cue("el IVA se lo rebajaremos del 10 al 4%")
    assert has_commitment_cue("Nous allons publier le rapport.")
    assert not has_commitment_cue("The previous Government cut youth services and trebled tuition fees.")


async def test_commitments_ids_quotes_and_retract():
    text = ("I thank the hon. Member. I will happily write to the noble Baroness about that specific prison. "
            "We will look at it again next year.")
    turn = T("t_00050000", "Baroness Hyde", text, 50, 80)
    REPLIES[CommitmentAnalysis] = CommitmentAnalysis(commitments=[
        CommitmentFinding(quote="I will happily write to the noble baroness about that specific prison",
                          summary="Will write about the prison", kind="write", due="null", firmness="firm"),
        CommitmentFinding(quote="we will look at it again next year", summary="Will look again", kind="review",
                          due="next year", firmness="soft"),
        CommitmentFinding(quote="we will abolish the monarchy tomorrow morning", summary="invented",
                          kind="legislate", due=None, firmness="firm"),
    ])
    cm = CommitmentTracker(S)
    events = await cm.analyse(turn)
    assert [e["id"] for e in events] == ["cm_00050000_1", "cm_00050000_2"], events
    assert events[0]["quote"] == "I will happily write to the noble Baroness about that specific prison"
    assert events[0]["due"] is None and events[1]["due"] == "next year" and events[1]["firmness"] == "soft"
    assert 50 <= events[0]["t"] <= events[1]["t"] <= 80
    REPLIES[CommitmentAnalysis] = CommitmentAnalysis(commitments=[CommitmentFinding(
        quote="I will happily write to the noble Baroness", summary="Will write", kind="write", due=None,
        firmness="firm")])
    again = await cm.analyse({**turn, "text": text.replace("We will look at it again next year.", "Thank you."),
                              "pass": 2})
    assert [(e["type"], e["id"]) for e in again] == [("commitment", "cm_00050000_1"),
                                                     ("commitment.retract", "cm_00050000_2")], again


async def test_commitments_skip_chair_and_no_cue():
    CALLS.clear()
    cm = CommitmentTracker(S)
    assert await cm.analyse(chair("t_1", "I will now call the Minister to respond to the debate.", 0, 3)) == []
    assert await cm.analyse(T("t_2", "A", "The figures show the previous government failed on housing.", 0, 3)) == []
    assert CALLS == []


# -- D4 ------------------------------------------------------------------------------------------
async def test_interjections_rules():
    d = InterjectionDetector(S)
    out = []
    seq = [T("t_1", "Pedro Sánchez", "Hemos construido un millón de viviendas en estos ocho años.", 0, 10),
           T("t_2", "Alberto Núñez Feijóo", "¿Por qué no lo ha hecho, señor Sánchez?", 10, 12, side="opposition"),
           T("t_3", "Pedro Sánchez", "Le estaba dando la razón, si me permite continuar.", 12, 20),
           chair("t_4", "Por favor, señorías, dejen terminar al señor Sánchez.", 20, 24, name="María Casado"),
           T("t_5", "Alberto Núñez Feijóo", "Una cuestión de orden, señora moderadora: no tengo tiempo.", 24, 30,
             side="opposition")]
    for t in seq:
        out += d.on_turn(t)
    kinds = [(e["kind"], e["by"], e["target"]) for e in out]
    assert ("heckle", "Alberto Núñez Feijóo", "Pedro Sánchez") in kinds, kinds
    assert ("chair_order", "María Casado", "Pedro Sánchez") in kinds, kinds
    assert ("point_of_order", "Alberto Núñez Feijóo", "María Casado") in kinds, kinds
    heckle = next(e for e in out if e["kind"] == "heckle")
    assert heckle["id"] == "ij_2" and heckle["holder"] == "Pedro Sánchez"


async def test_interjections_give_way_and_no_false_heckle():
    d = InterjectionDetector(S)
    long_q = " ".join(["Will the Prime Minister tell the House why the waiting lists are so long in my area"] * 3)
    seq = [T("t_1", "Minister", "That is the plan. I give way to the hon. Gentleman.", 0, 10),
           T("t_2", "Backbencher", "I am grateful. Does the Minister accept the figures are wrong?", 10, 15,
             side="opposition"),
           T("t_3", "Minister", "No, I do not, and I will explain why.", 15, 25),
           chair("t_4", "Jon Pearce.", 25, 26),
           T("t_5", "Jon Pearce", long_q, 26, 40),
           T("t_6", "Minister", "My hon. Friend is right about waiting lists.", 40, 50)]
    out = []
    for t in seq:
        out += d.on_turn(t)
    assert [(e["kind"], e["turn_id"]) for e in out] == [("intervention", "t_2")], out


async def test_interjection_retracted_when_pass2_breaks_pattern():
    d = InterjectionDetector(S)
    seq = [T("t_1", "A", "First part of the speech.", 0, 10), T("t_2", "B", "Rubbish!", 10, 11, side="opposition"),
           T("t_3", "A", "As I was saying.", 11, 20)]
    out = []
    for t in seq:
        out += d.on_turn(t)
    assert [e["kind"] for e in out] == ["heckle"]
    # pass 2: the short turn was really A's own words
    fixed = d.on_turn({**seq[1], "speaker": "A", "speaker_key": "a", "pass": 2})
    assert fixed == [{"type": "interjection.retract", "id": "ij_2", "session": S, "turn_id": "t_2"}], fixed


async def test_point_of_order_from_floor_log():
    d = InterjectionDetector(S)
    assert d.on_floor({"type": "floor", "kind": "procedure", "label": "Point of order", "t": 100.0}) == []
    [e] = d.on_floor({"type": "floor", "kind": "member", "name": "Gideon Amos", "label": "Gideon Amos MP", "t": 103.0})
    assert e["kind"] == "point_of_order" and e["by"] == "Gideon Amos" and e["source"] == "floor_log"
    assert e["id"] == "ij_f00103000"


# -- D7 ------------------------------------------------------------------------------------------
async def test_chapters_from_agenda():
    ch = ChapterTracker(S)
    out = ch.on_event({"type": "floor", "kind": "procedure", "label": "Urgent question", "t": 0.0})
    out += ch.on_event({"type": "floor", "kind": "item", "label": "Rail strikes", "t": 20.0})
    assert out[-1]["title"] == "Urgent question: Rail strikes" and out[-1]["id"] == "ch_00000000"
    out = ch.on_event(T("t_1", "Minister", "Statement text here.", 30, 90))
    out += ch.on_event(T("t_2", "Shadow", "Questions here?", 90, 120, side="opposition"))
    out = ch.on_event({"type": "floor", "kind": "item", "label": "Railways Bill", "t": 600.0})
    closed = next(e for e in out if e["id"] == "ch_00000000")
    assert closed["t_end"] == 600.0 and closed["lead_speakers"] == ["Minister", "Shadow"], closed
    assert out[-1]["id"] == "ch_00600000" and out[-1]["t_end"] is None and out[-1]["source"] == "agenda"
    # with an agenda, topic shifts never cut chapters
    for i in range(8):
        ch.on_event(T(f"t_{10 + i}", "X", "text", 610 + i, 611 + i))
        ch.on_event({"type": "claim", "id": f"c_{i}", "turn_id": f"t_{10 + i}", "topic_id": "a" if i < 4 else "b",
                     "topic": "A" if i < 4 else "B", "t_audio": 610 + i})
    assert len(ch.chapters) == 2


async def test_chapters_from_topic_shift_and_moments():
    ch = ChapterTracker(S, shift_turns=3)
    events = []
    for i in range(9):
        topic = "housing" if i < 4 else "economy"
        events += ch.on_event(T(f"t_{i:02d}", "A" if i % 2 else "B", "text", i * 10, i * 10 + 9))
        events += ch.on_event({"type": "claim", "id": f"c_{i}", "turn_id": f"t_{i:02d}", "topic_id": topic,
                               "topic": topic.title(), "t_audio": i * 10})
    assert [(c.title, c.t_start, c.t_end) for c in ch.chapters] == [("Housing", 0, 40), ("Economy", 40, None)], \
        [(c.title, c.t_start, c.t_end) for c in ch.chapters]
    assert ch.chapters[1].turn_ids[0] == "t_04"
    out = ch.on_event({"type": "qa", "id": "qa_1_2", "t": 55.0, "answer_quality": "clear_non_reply",
                       "answerer": "A", "evasion_type": "Declining to answer", "asked": "When will rates fall"})
    assert out and out[-1]["id"] == "ch_00040000" and out[-1]["key_moments"][0]["t"] == 55.0
    assert ch.on_event({"type": "qa.retract", "id": "qa_1_2"})[-1]["key_moments"] == []


async def test_chapter_summaries_only_when_due():
    REPLIES[ChapterSummary] = ChapterSummary(title="Vivienda", summary="Debatieron la vivienda.")
    ch = ChapterTracker(S, summary_every=2)
    ch.on_event(T("t_1", "A", "uno", 0, 5))
    CALLS.clear()
    assert await ch.summarise() == [] and CALLS == []
    ch.on_event(T("t_2", "B", "dos", 5, 9))
    [ev] = await ch.summarise(house=house_context("debate", "es"))
    assert ev["summary"] == "Debatieron la vivienda." and ev["title"] == "Vivienda"
    assert await ch.summarise() == []                                  # nothing new
    restored = ChapterTracker(S)                                       # restart: summary kept
    restored.on_event(T("t_1", "A", "uno", 0, 5))
    restored.on_event(T("t_2", "B", "dos", 5, 9))
    restored.on_event(ev)
    CALLS.clear()
    assert await restored.summarise() == [] and CALLS == []


# -- facade --------------------------------------------------------------------------------------
async def test_session_analyst_end_to_end():
    REPLIES[QAAnalysis] = QAAnalysis(pairs=[QAFinding(
        question_turn_id="t_00001000", asked="cut welfare?", question_quote="cut welfare in this Parliament",
        given="no timeframe", answer_quote="get the welfare bill down", evasion_type="General",
        evasion_explanation="e")])
    REPLIES[CommitmentAnalysis] = CommitmentAnalysis(commitments=[CommitmentFinding(
        quote="I will do everything I can as quickly as possible to get the welfare bill down",
        summary="s", kind="other", due=None, firmness="soft")])
    a = SessionAnalyst(S, house=house_context("House of Commons", "en"))
    published = []
    for t in pmqs():
        published += a.observe(t)
        published += await a.analyse_turn(t)
    types = [e["type"] for e in published]
    assert "qa" in types and "commitment" in types and "chapter" in types, types
    assert "interjection" in types                                      # the chair's "Order."
    last_chapter = [e for e in published if e["type"] == "chapter"][-1]
    assert len(last_chapter["key_moments"]) == 2, last_chapter
    # restart: replay everything, then a pass 2 with no commitment retracts it
    b = SessionAnalyst(S, house=house_context("House of Commons", "en"))
    b.replay(published)
    REPLIES[CommitmentAnalysis] = CommitmentAnalysis(commitments=[])
    out = await b.analyse_turn({**pmqs()[2], "text": pmqs()[2]["text"] + " Completely different words now.",
                                "pass": 2})
    assert {"type": "commitment.retract", "id": "cm_00011000_1", "session": S, "turn_id": "t_00011000"} in out, out


TESTS = [v for k, v in sorted(globals().items()) if k.startswith("test_")]


def install_fakes():
    qa_mod.structured = fake_structured
    commitments_mod.structured = fake_structured
    chapters_mod.structured = fake_structured
