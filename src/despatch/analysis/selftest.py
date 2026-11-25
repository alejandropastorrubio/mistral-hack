"""Comprobaciones offline del bloque 2 (sin API: la llamada a Mistral se sustituye).

    uv run python -m despatch.analysis.selftest

Cubre las pasadas de un mismo turno: ids deterministas, claim.retract cuando una
corrección trae menos ideas, turnos que dejan de tener contenido, fallos del LLM y
dos pasadas que llegan a la vez.
"""

from __future__ import annotations

import asyncio
import sys

from . import analyzer as analyzer_mod
from . import selftest_layer
from .analyzer import TurnAnalyzer, analyse_turns
from .models import Claim, ClaimRetract, IdeaChunk, TurnAnalysis

SESSION = "selftest"


def turn(text: str, pass_: int = 1, tid: str = "t_0007", speaker: str = "Jane Doe (synthetic)") -> dict:
    return {"type": "turn", "id": tid, "session": SESSION, "speaker": speaker, "party": "Labour",
            "member_id": 1, "t_start": 100.0, "t_end": 160.0, "text": text, "pass": pass_}


def sentences(n: int, topic: str = "housing") -> str:
    return " ".join(f"Point number {i} is that we need {i * 1000} more homes in every region now."
                    for i in range(1, n + 1))


CALLS = [0]


async def fake_extract(system, user, **kwargs) -> TurnAnalysis:
    """Una idea por frase 'Point number N…' de la intervención."""
    CALLS[0] += 1
    if "FAIL" in user:
        raise RuntimeError("simulated Mistral failure")
    text = user.split("INTERVENTION TO ANALYSE", 1)[1]
    ideas = [s.strip() + "." for s in text.split(".") if "Point number" in s]
    return TurnAnalysis(responds_to_previous=False, claims=[
        IdeaChunk(argument=f"Said {s[:40]}", quote=s, topic="Housing", topic_id="housing",
                  stance="statement", numbers=[], checkable=True, claim_type="number",
                  checkworthiness=0.8, context=[]) for s in ideas])


def kinds(events) -> list[str]:
    return [f"{'C' if isinstance(e, Claim) else 'R'}:{e.id}" for e in events]


async def test_pass2_with_fewer_ideas_retracts_leftovers():
    a = TurnAnalyzer(session=SESSION, briefing="")
    first = await a.analyse(turn(sentences(3)))
    assert kinds(first) == ["C:c_0007_1", "C:c_0007_2", "C:c_0007_3"], kinds(first)
    second = await a.analyse(turn(sentences(1) + " Thank you.", pass_=2))
    assert kinds(second) == ["C:c_0007_1", "R:c_0007_2", "R:c_0007_3"], kinds(second)
    r = second[1]
    assert r.model_dump() == {"type": "claim.retract", "id": "c_0007_2", "session": SESSION,
                              "turn_id": "t_0007"}, r.model_dump()


async def test_nearly_identical_pass_publishes_nothing():
    a = TurnAnalyzer(session=SESSION, briefing="")
    await a.analyse(turn(sentences(3)))
    again = await a.analyse(turn(sentences(3).replace("region", "regions"), pass_=2))
    assert again == [], kinds(again)


async def test_more_ideas_replace_and_add_without_retract():
    a = TurnAnalyzer(session=SESSION, briefing="")
    await a.analyse(turn(sentences(1)))
    more = await a.analyse(turn(sentences(3), pass_=2))
    assert kinds(more) == ["C:c_0007_1", "C:c_0007_2", "C:c_0007_3"], kinds(more)


async def test_turn_without_content_retracts_everything():
    a = TurnAnalyzer(session=SESSION, briefing="")
    await a.analyse(turn(sentences(2)))
    # pass:2 descubre que era la presidencia: ya no se analiza, se retira todo
    chair = await a.analyse(turn(sentences(2), pass_=2, speaker="Mr Speaker") | {"party": "Speaker"})
    assert kinds(chair) == ["R:c_0007_1", "R:c_0007_2"], kinds(chair)
    # pass:3 vuelve a ser un MP con el mismo texto: se republica el análisis, sin LLM
    calls = CALLS[0]
    back = await a.analyse(turn(sentences(2), pass_=3))
    assert kinds(back) == ["C:c_0007_1", "C:c_0007_2"] and CALLS[0] == calls, kinds(back)


async def test_chair_first_then_mp_gets_analysed():
    a = TurnAnalyzer(session=SESSION, briefing="")
    chair = turn(sentences(2), speaker="Mr Speaker") | {"party": "Speaker"}
    assert await a.analyse(chair) == []
    mp = await a.analyse(turn(sentences(2), pass_=2))  # mismo texto, pero era un MP
    assert kinds(mp) == ["C:c_0007_1", "C:c_0007_2"], kinds(mp)


async def test_speaker_resolved_republishes_without_llm():
    a = TurnAnalyzer(session=SESSION, briefing="")
    unknown = turn(sentences(2), speaker="Unknown (speaker_4)") | {"member_id": None, "party": None}
    await a.analyse(unknown)
    calls = CALLS[0]
    named = await a.analyse(turn(sentences(2), pass_=2))  # mismo texto, orador ya identificado
    assert CALLS[0] == calls, "no debería llamar al LLM"
    assert kinds(named) == ["C:c_0007_1", "C:c_0007_2"], kinds(named)
    assert {(c.speaker, c.member_id, c.party) for c in named} == {("Jane Doe (synthetic)", 1, "Labour")}
    assert await a.analyse(turn(sentences(2), pass_=3)) == []  # y repetir no publica nada


async def test_llm_failure_keeps_state_and_allows_retry():
    a = TurnAnalyzer(session=SESSION, briefing="")
    await a.analyse(turn(sentences(2)))
    try:
        await a.analyse(turn(sentences(1) + " FAIL", pass_=2))
        raise AssertionError("expected the simulated failure")
    except RuntimeError:
        pass
    # el reenvío se analiza (no se marcó como hecho) y retira lo que sobra
    retry = await a.analyse(turn(sentences(1) + " FAIL".replace("FAIL", "Fine"), pass_=2))
    assert kinds(retry) == ["C:c_0007_1", "R:c_0007_2"], kinds(retry)


async def test_two_passes_at_once_are_serialised():
    events = await analyse_turns([turn(sentences(3)), turn(sentences(1), pass_=2)],
                                 session=SESSION, concurrency=4, briefing="")
    assert kinds(events) == ["C:c_0007_1", "C:c_0007_2", "C:c_0007_3",
                             "C:c_0007_1", "R:c_0007_2", "R:c_0007_3"], kinds(events)


async def test_turns_do_not_retract_each_other():
    a = TurnAnalyzer(session=SESSION, briefing="")
    await a.analyse(turn(sentences(2), tid="t_0007"))
    other = await a.analyse(turn(sentences(1), tid="t_0008"))
    assert kinds(other) == ["C:c_0008_1"], kinds(other)
    assert all(not isinstance(e, ClaimRetract) for e in other)


TESTS = [v for k, v in sorted(globals().items()) if k.startswith("test_")] + selftest_layer.TESTS


async def run() -> int:
    analyzer_mod.extract = fake_extract
    selftest_layer.install_fakes()
    failed = 0
    for test in TESTS:
        try:
            await test()
            print(f"PASS {test.__name__}")
        except Exception as exc:  # noqa: BLE001
            failed += 1
            print(f"FAIL {test.__name__}: {type(exc).__name__}: {exc}")
    print(f"{len(TESTS) - failed}/{len(TESTS)} passed")
    return failed


if __name__ == "__main__":
    sys.exit(1 if asyncio.run(run()) else 0)
