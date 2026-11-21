"""Offline self-test (no network, no API key):  uv run python -m despatch.graph.selftest

The summarizers below are test doubles with synthetic behaviour. Claims prefixed
"Synthetic:" are invented test inputs, not real parliamentary statements.
"""
from __future__ import annotations

import ast
import asyncio
import copy
import inspect
import json
from pathlib import Path

from . import chunks as chunks_mod
from . import engine as engine_mod
from . import extraction as extraction_mod
from . import summarizers as summarizers_mod
from . import taxonomy as taxonomy_mod
from .extraction import ExtractRequest, Proposal
from .engine import LiveGraph
from .hub import SSEParser, unwrap
from .models import Bullet
from .reducer import apply_patch, as_sorted, empty
from .render import cytoscape_elements
from .summarizers import PlaceRequest, PlaceResult, SummaryRequest

ROOT = Path(__file__).resolve().parents[3]
CLAIMS = ROOT / "fixtures" / "claims_example.jsonl"
CHECKS = ROOT / "fixtures" / "checks_example.jsonl"
TURNS = ROOT / "fixtures" / "turns_pmqs_2026-11-18.jsonl"
SESSION = "2026-11-18-pmqs"
ALLOWED_NODE_KINDS = {"topic", "subtopic", "mp"}
ALLOWED_EDGE_KINDS = {"subtopic_of", "spoke_on"}
HIDDEN_FIELDS = ('"stance"', '"check"', "check_status", '"checkable"', "responds_to")


def quiet(_msg: str) -> None:
    pass


def load(path: Path) -> list[dict]:
    return [json.loads(l) for l in path.read_text().splitlines() if l.strip()]


class Fake:
    """Test double. Places claims by a fixed map; bullets echo the statements."""

    name = "fake"

    def __init__(self, places: dict[str, str] | None = None, bad: str | None = None,
                 gate: asyncio.Event | None = None):
        self.places, self.bad, self.gate = places or {}, bad, gate
        self.place_calls = self.summary_calls = 0
        self.requests: list[str] = []

    def _bullets(self, statements):
        out = [Bullet(f"Said {s.argument[0].lower()}{s.argument[1:]}", [s.claim_id]) for s in statements][:4]
        if self.bad:
            out.insert(0, Bullet(self.bad, [statements[-1].claim_id]))
        return out

    async def place(self, req: PlaceRequest) -> PlaceResult:
        self.place_calls += 1
        self.requests.append(json.dumps(req, default=lambda o: o.__dict__))
        if self.gate:
            await self.gate.wait()
        label = self.places.get(req.new_statement.claim_id, "General discussion")
        existing = {s["label"]: s["id"] for s in req.existing_subtopics}
        sts = [*req.statements_by_subtopic.get(existing.get(label, "?"), []), req.new_statement]
        if label in existing:
            return PlaceResult(existing[label], None, self._bullets(sts))
        return PlaceResult(None, label, self._bullets(sts))

    async def summarize(self, req: SummaryRequest) -> list[Bullet]:
        self.summary_calls += 1
        self.requests.append(json.dumps(req, default=lambda o: o.__dict__))
        return self._bullets(req.statements)


class Broken:
    name = "broken"

    def __init__(self, slow: bool):
        self.slow = slow

    async def place(self, req):
        if self.slow:
            await asyncio.sleep(5)
        raise RuntimeError("synthetic failure")

    async def summarize(self, req):
        return await self.place(req)


class Run:
    """Feeds events and records every patch in emission order (pull mode)."""

    def __init__(self, g: LiveGraph):
        self.g, self.patches = g, []

    async def feed(self, *events: dict, drain: bool = True):
        for e in events:
            self.patches += self.g.take_patches()
            self.patches += await self.g.ingest(copy.deepcopy(e))
        if drain:
            await self.settle()

    async def settle(self):
        await self.g.drain(timeout=10)
        self.patches += self.g.take_patches()

    def snap(self, session=SESSION):
        return self.g.snapshot(session)

    def mps(self, session=SESSION):
        return {n["id"]: n for n in self.snap(session)["nodes"] if n["kind"] == "mp"}

    def check(self):
        for p in self.patches:
            assert p["type"] == "graph.patch" and p["mode"] == "live", p
            text = json.dumps(p)
            for f in HIDDEN_FIELDS:
                assert f not in text, f"hidden field {f} leaked into a live patch"
            for n in p["add_nodes"] + p["update_nodes"]:
                assert n["kind"] in ALLOWED_NODE_KINDS, n
                if n["kind"] == "mp":
                    assert 1 <= len(n["bullets"]) <= 4, n
                    assert all(b["source_claim_ids"] for b in n["bullets"]), n
                    assert n["audio"] == {"status": "not_generated", "url": None, "content_version": None}
            for e in p["add_edges"]:
                assert e["kind"] in ALLOWED_EDGE_KINDS, e
        for sid in self.g.sessions():
            snap = self.g.snapshot(sid)
            ids = {n["id"] for n in snap["nodes"]}
            assert all(e["source"] in ids and e["target"] in ids for e in snap["edges"])
            for n in snap["nodes"]:
                if n["kind"] == "mp":
                    assert set(n["source_claim_ids"]) >= {i for b in n["bullets"] for i in b["source_claim_ids"]}
            g = empty()
            for p in self.patches:
                if p["session"] == sid:
                    apply_patch(g, p)
            replay = as_sorted(g)
            assert replay["nodes"] == snap["nodes"], f"replay != snapshot (nodes) in {sid}"
            assert replay["edges"] == snap["edges"], f"replay != snapshot (edges) in {sid}"


def synthetic(cid, member_id=1001, speaker="Example MP", argument="Synthetic: point", t=100.0, **kw):
    c = {"type": "claim", "id": cid, "turn_id": f"t_{cid}", "session": "demo", "speaker": speaker,
         "member_id": member_id, "party": "Example Party", "topic": "Housing", "topic_id": "housing",
         "argument": argument, "quote": None, "stance": "statement", "numbers": [], "t_audio": t}
    return c | kw


# --------------------------------------------------------------------------- tests

async def test_01_fixture_fallback_hierarchy():
    r = Run(LiveGraph(log=quiet))
    await r.feed(*load(CLAIMS), *load(CHECKS))
    snap = r.snap()
    assert [n["id"] for n in snap["nodes"]] == [
        "mp:welfare/general-discussion/1427", "mp:welfare/general-discussion/4597",
        "subtopic:welfare/general-discussion", "topic:welfare"]
    burnham = r.mps()["mp:welfare/general-discussion/1427"]
    assert burnham["party"] == "Labour (Co-op)" and burnham["photo"].endswith("/1427/Thumbnail")
    assert burnham["speaker_id"] == "speaker:1427" and burnham["statement_count"] == 2
    assert [b["source_claim_ids"] for b in burnham["bullets"]] == [["c_0002"], ["c_0004"]]
    assert burnham["summary_source"] == "fallback" and burnham["summary_status"] == "partial"
    assert snap["nodes"][2]["grouping"] == "general"
    assert {e["kind"] for e in snap["edges"]} == ALLOWED_EDGE_KINDS and len(snap["edges"]) == 3
    assert snap["active_claims"] == 4
    r.check()


async def test_02_new_intervention_updates_existing_card():
    fake = Fake({"c_0001": "Welfare spending", "c_0003": "Welfare spending"})
    r = Run(LiveGraph(fake, log=quiet))
    claims = load(CLAIMS)
    await r.feed(claims[0])
    await r.feed(claims[2])
    cards = [n for n in r.mps().values() if n["speaker_id"] == "speaker:4597"]
    assert len(cards) == 1, cards
    card = cards[0]
    assert card["id"] == "mp:welfare/welfare-spending/4597"
    assert card["source_claim_ids"] == ["c_0001", "c_0003"] and card["statement_count"] == 2
    assert card["summary_source"] == "model" and len(card["bullets"]) == 2
    assert fake.place_calls == 2
    r.check()


async def test_03_same_mp_two_subtopics_one_identity():
    fake = Fake({"c_0001": "Welfare spending", "c_0002": "Youth work placements",
                 "c_0003": "Welfare spending", "c_0004": "Welfare spending"})
    r = Run(LiveGraph(fake, log=quiet))
    await r.feed(*load(CLAIMS))
    burnham = [n for n in r.mps().values() if n["speaker_id"] == "speaker:1427"]
    assert sorted(n["subtopic_id"] for n in burnham) == ["welfare-spending", "youth-work-placements"]
    texts = [tuple(b["text"] for b in n["bullets"]) for n in burnham]
    assert texts[0] != texts[1]
    r.check()


async def test_04_bullet_counts_sparse_and_rich():
    r = Run(LiveGraph(log=quiet))
    await r.feed(synthetic("s1", argument="Synthetic: asked about funding"))
    one = next(iter(r.mps("demo").values()))
    assert len(one["bullets"]) == 1 and one["summary_status"] == "partial"
    more = [synthetic(f"s{i}", argument=f"Synthetic: distinct point {i}", t=100.0 + i) for i in range(2, 7)]
    more.append(synthetic("s7", argument="Synthetic: distinct point 6", t=200.0))  # repeated point
    await r.feed(*more)
    card = next(iter(r.mps("demo").values()))
    assert 3 <= len(card["bullets"]) <= 4 and card["summary_status"] == "ready"
    assert ["s6", "s7"] in [b["source_claim_ids"] for b in card["bullets"]], "repeat merged"
    assert card["statement_count"] == 7
    r.check()


async def test_05_duplicates_and_hidden_fields_do_nothing():
    fake = Fake()
    r = Run(LiveGraph(fake, log=quiet))
    claims = load(CLAIMS)
    await r.feed(*claims)
    n_patches, calls = len(r.patches), (fake.place_calls, fake.summary_calls)
    changed = copy.deepcopy(claims[2]) | {"stance": "statement", "checkable": False,
                                          "responds_to_turn": None}
    await r.feed(claims[0], changed, *load(CHECKS))
    assert len(r.patches) == n_patches, "no visible change for duplicates/hidden fields"
    assert (fake.place_calls, fake.summary_calls) == calls, "no model job"
    assert r.g.pending_jobs() == 0 and r.snap()["active_claims"] == 4
    r.check()


async def test_06_unknown_speakers_and_identity_resolution():
    for summarizer in (None, Fake({"c_u1": "Rural bus routes", "c_u2": "Rural bus routes"})):
        r = Run(LiveGraph(summarizer, log=quiet))
        base = load(CLAIMS)[0]
        u1 = base | {"id": "c_u1", "turn_id": "t_0001", "speaker": "Unknown (speaker_4)",
                     "member_id": None, "party": None, "t_audio": 146.0, "argument": "Synthetic: buses"}
        u2 = u1 | {"id": "c_u2", "turn_id": "t_0003", "t_audio": 180.0, "argument": "Synthetic: trains"}
        await r.feed(u1, u2)
        cards = list(r.mps().values())
        assert len(cards) == 2 and all(c["label"] == "Unknown speaker" and c["party"] is None
                                       and c["photo"] is None for c in cards)
        place_calls = getattr(summarizer, "place_calls", 0)
        await r.feed(u1 | {"speaker": "Example Resolved MP", "member_id": 1002,
                           "party": "Example Party"})
        ids = sorted(r.mps())
        sub = "rural-bus-routes" if summarizer else "general-discussion"
        assert ids == [f"mp:welfare/{sub}/1002", f"mp:welfare/{sub}/unknown-turn-t_0003"], ids
        if summarizer:
            assert summarizer.place_calls == place_calls, "identity fix keeps the accepted subtopic"
            assert r.mps()[f"mp:welfare/{sub}/1002"]["summary_source"] == "model"
        r.check()


async def test_07_corrections_refresh_both_scopes():
    fake = Fake({"c_0001": "Welfare spending", "c_0003": "Welfare spending"})
    r = Run(LiveGraph(fake, log=quiet))
    claims = load(CLAIMS)
    await r.feed(claims[0], claims[2])
    fake.places["c_0003"] = "Health waiting lists"
    moved = claims[2] | {"topic": "NHS", "topic_id": "nhs", "argument": "Synthetic: waiting lists"}
    await r.feed(moved)
    mps = r.mps()
    assert set(mps) == {"mp:welfare/welfare-spending/4597", "mp:nhs/health-waiting-lists/4597"}, set(mps)
    left = mps["mp:welfare/welfare-spending/4597"]
    assert left["source_claim_ids"] == ["c_0001"]
    assert all(b["source_claim_ids"] == ["c_0001"] for b in left["bullets"]), "stale point removed"
    assert left["summary_source"] == "model" and fake.summary_calls >= 1, "old scope refreshed"
    # Topic correction back removes the emptied NHS branch.
    await r.feed(claims[2])
    assert not any(n["id"].startswith(("topic:nhs", "subtopic:nhs")) for n in r.snap()["nodes"])
    r.check()


async def test_08_sessions_isolated():
    r = Run(LiveGraph(log=quiet))
    claims = load(CLAIMS)
    await r.feed(*claims, *[c | {"session": "demo-other"} for c in claims[:1]])
    assert r.snap("demo-other")["active_claims"] == 1 and r.snap()["active_claims"] == 4
    assert len(r.mps("demo-other")) == 1
    r.check()


async def test_09_failures_and_stale_results():
    for slow in (False, True):
        r = Run(LiveGraph(Broken(slow), timeout=0.2, log=quiet))
        await r.feed(*load(CLAIMS))
        assert all(n["summary_source"] == "fallback" and n["summary_status"] != "pending"
                   for n in r.mps().values())
        assert len(r.snap()["nodes"]) == 4
        r.check()
    # A delayed result computed for old content must not overwrite the correction.
    gate = asyncio.Event()
    fake = Fake({"c_0001": "Welfare spending"}, gate=gate)
    r = Run(LiveGraph(fake, log=quiet))
    c1 = load(CLAIMS)[0]
    await r.feed(c1, drain=False)
    await asyncio.sleep(0)                      # the worker is now waiting inside place()
    fixed = c1 | {"argument": "Synthetic: corrected wording"}
    await r.feed(fixed, drain=False)
    gate.set()
    await r.settle()
    card = next(iter(r.mps().values()))
    assert card["bullets"] == [{"text": "Said synthetic: corrected wording", "source_claim_ids": ["c_0001"]}], card
    r.check()


async def test_10_no_political_pipeline_in_live_path():
    fake = Fake({"c_0001": "Welfare spending"})
    r = Run(LiveGraph(fake, log=quiet))
    await r.feed(*load(CLAIMS), *load(CHECKS))
    for req in fake.requests:
        for f in ("stance", "check", "responds_to", "attack", "defence"):
            assert f not in req, f"summarizer request carried {f!r}"
    hidden = {"stance", "check", "checkable", "responds_to_turn"}
    for mod in (engine_mod, summarizers_mod, chunks_mod, extraction_mod, taxonomy_mod):
        tree = ast.parse(inspect.getsource(mod))
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute):
                assert node.attr not in hidden, f"{mod.__name__} reads .{node.attr}"
            # ("check" as a string only appears to route `check` events into storage.)
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                assert node.value not in hidden - {"check"}, f"{mod.__name__} looks up {node.value!r}"
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                names = [getattr(node, "module", None) or ""] + [a.name for a in node.names]
                assert not any("analysis" in n or "factcheck" in n for n in names), names
    assert not [m for m in dir(LiveGraph) if "analy" in m.lower() or "relation" in m.lower()]
    r.check()


async def test_11_non_neutral_generation_falls_back_without_losing_sources():
    fake = Fake({"c_0001": "Welfare spending"}, bad="Attacked the Prime Minister and rebutted him")
    r = Run(LiveGraph(fake, log=quiet))
    await r.feed(load(CLAIMS)[0])
    card = next(iter(r.mps().values()))
    assert card["summary_source"] == "fallback"
    assert card["bullets"][0]["source_claim_ids"] == ["c_0001"]
    assert "Attacked" not in json.dumps(card)
    r.check()


async def test_12_pending_cards_show_source_text():
    gate = asyncio.Event()
    r = Run(LiveGraph(Fake({"c_0001": "Welfare spending"}, gate=gate), log=quiet))
    await r.feed(load(CLAIMS)[0], drain=False)
    card = next(iter(r.mps().values()))
    assert card["summary_status"] == "pending" and card["subtopic_id"] == "general-discussion"
    assert card["bullets"] and card["summary_source"] == "fallback"
    gate.set()
    await r.settle()
    card = next(iter(r.mps().values()))
    assert card["subtopic_id"] == "welfare-spending" and card["summary_status"] == "partial"
    r.check()


async def test_13_narration_versions():
    r = Run(LiveGraph(log=quiet))
    claims = load(CLAIMS)
    await r.feed(*claims)
    node = "mp:welfare/general-discussion/4597"
    n1 = r.g.narration(SESSION, node)
    assert n1["text"].startswith("Kemi Badenoch, Conservative, on General discussion: ")
    assert n1["audio"] == {"status": "not_generated", "url": None, "content_version": None}
    await r.feed(*load(CHECKS), claims[0] | {"stance": "statement"})
    assert r.g.narration(SESSION, node)["content_version"] == n1["content_version"]
    await r.feed(claims[0] | {"argument": "Synthetic: reworded question"})
    assert r.g.narration(SESSION, node)["content_version"] != n1["content_version"]
    t = r.g.narration(SESSION, "topic:welfare")
    assert t["text"].startswith("Welfare, so far in the debate. On General discussion: Kemi Badenoch")
    r.check()


async def test_14_ids_cannot_collide():
    r = Run(LiveGraph(log=quiet))
    await r.feed(synthetic("x1", topic_id="a/b", topic="A slash B"),
                 synthetic("x2", topic_id="a", topic="A"),
                 synthetic("x3", member_id=None, speaker="Unknown (speaker_1)", turn_id="t/1"),
                 synthetic("x4", member_id=None, speaker="Mr Speaker", party="Speaker"))
    ids = {n["id"] for n in r.snap("demo")["nodes"]}
    assert "topic:a%2Fb" in ids and "topic:a" in ids
    assert "mp:housing/general-discussion/unknown-turn-t%2F1" in ids
    assert "mp:housing/general-discussion/name-mr-speaker" in ids
    r.check()


async def test_15_sse_parser_and_renderer_mapping():
    p = SSEParser()
    lines = [": keep-alive", "event: claim", 'data: {"type": "claim",', 'data:  "id": "c_1"}', "",
             'data: {"data": {"type": "graph.patch"}}', ""]
    events = [e for e in (p.feed(l) for l in lines) if e]
    assert [unwrap(e["data"])["type"] for e in events] == ["claim", "graph.patch"]
    assert events[0]["event"] == "claim"
    r = Run(LiveGraph(log=quiet))
    await r.feed(*load(CLAIMS))
    els = cytoscape_elements(r.snap())
    assert all("parent" not in e["data"] for e in els)
    assert {e["classes"] for e in els if e["group"] == "edges"} == {"membership"}


# --------------------------------------------------------------------------- chunk input

class FakeExtractor:
    """Test double: returns fixed proposals per chunk ID (synthetic points)."""

    name = "fake-extractor"

    def __init__(self, by_chunk: dict[str, list[Proposal]], gate: asyncio.Event | None = None,
                 fail: bool = False):
        self.by_chunk, self.gate, self.fail = by_chunk, gate, fail
        self.calls: list[ExtractRequest] = []

    async def extract(self, req: ExtractRequest) -> list[Proposal]:
        self.calls.append(req)
        if self.gate:
            await self.gate.wait()
        if self.fail:
            raise RuntimeError("synthetic extraction failure")
        key = next((k for k in self.by_chunk if k in req.text), None)
        return [copy.deepcopy(p) for p in self.by_chunk.get(key, [])]


def chunk(cid, text, member_id=1001, speaker="Example MP", t=(100.0, 110.0), **kw):
    c = {"type": "turn", "id": cid, "session": "demo", "speaker": speaker, "party": "Example Party",
         "member_id": member_id, "name_source": "reference", "t_start": t[0], "t_end": t[1],
         "text": text, "pass": 1}
    return c | kw


MULTI = ("Mr Speaker, rents in my constituency have risen by a third since 2022. "
         "And waiting times at our hospital now exceed eighteen weeks for most patients. "
         "Will the Prime Minister act on both?")
P_RENT = Proposal(None, "Housing", None, "Private rents", "Said rents in the constituency have risen by a third since 2022.",
                  "rents in my constituency have risen by a third since 2022")
P_NHS = Proposal(None, "NHS", None, "Hospital waiting times",
                 "Said hospital waiting times exceed eighteen weeks for most patients.",
                 "waiting times at our hospital now exceed eighteen weeks")


async def test_17_chunk_split_into_topics_with_evidence():
    ex = FakeExtractor({"rents in my": [P_RENT, P_NHS]})
    r = Run(LiveGraph(Fake(), extractor=ex, log=quiet))
    await r.feed(chunk("t_1", MULTI))
    snap = r.snap("demo")
    mps = {n["id"]: n for n in snap["nodes"] if n["kind"] == "mp"}
    assert set(mps) == {"mp:housing/private-rents/1001", "mp:nhs/hospital-waiting-times/1001"}, set(mps)
    for n in mps.values():
        assert n["turn_ids"] == ["t_1"] and len(n["bullets"]) == 1 and n["summary_source"] == "model"
        assert MULTI not in json.dumps(n), "whole chunk must not be copied into a card"
    ids = list(snap["contributions"])
    assert all(i.startswith("t_1@") for i in ids) and len(ids) == 2
    assert {c["evidence"] for c in snap["contributions"].values()} == {P_RENT.evidence, P_NHS.evidence}
    r.check()


async def test_18_evidence_validation_and_neutral_points():
    bad_evidence = Proposal(None, "Housing", None, "Private rents", "Said something.", "words that were never spoken here")
    loaded = Proposal(None, "NHS", None, "Hospital waiting times", "Attacked the government over waits",
                      "waiting times at our hospital now exceed eighteen weeks")
    r = Run(LiveGraph(Fake(), extractor=FakeExtractor({"rents in my": [bad_evidence, loaded]}), log=quiet))
    await r.feed(chunk("t_1", MULTI))
    mps = r.mps("demo")
    assert list(mps) == ["mp:nhs/hospital-waiting-times/1001"], "unsupported evidence dropped"
    b = mps["mp:nhs/hospital-waiting-times/1001"]["bullets"][0]
    assert b["text"] == 'Said: "waiting times at our hospital now exceed eighteen weeks"', b
    r.check()


async def test_19_taxonomy_reconciles_paraphrases_and_owns_ids():
    first = Proposal(None, "Housing", None, "Private rents", "Said rents rose.", "rents in my constituency have risen")
    para = Proposal(None, "housing", None, "Rents, private", "Said rents keep rising.", "rents keep rising in every town")
    made_up = Proposal("topic:injected/../x", None, "../../evil", None, "Said rents keep rising.",
                       "rents keep rising in every town")
    ex = FakeExtractor({"rents in my": [first], "every town": [para, made_up]})
    r = Run(LiveGraph(Fake(), extractor=ex, log=quiet))
    await r.feed(chunk("t_1", MULTI), chunk("t_2", "Mr Speaker, rents keep rising in every town I visit.",
                                            member_id=1002, speaker="Second Example MP", t=(120.0, 130.0)))
    topics = [n for n in r.snap("demo")["nodes"] if n["kind"] == "topic"]
    subs = [n for n in r.snap("demo")["nodes"] if n["kind"] == "subtopic"]
    assert [t["id"] for t in topics if t["label"] == "Housing"] == ["topic:housing"]
    assert "subtopic:housing/private-rents" in {s["id"] for s in subs}
    ids = {n["id"] for n in r.snap("demo")["nodes"]}
    assert all("/../" not in i and "evil" not in i and "injected" not in i for i in ids), ids
    assert "mp:other-topics/general-discussion/1002" in ids, "unknown IDs are not trusted"
    assert ex.calls[1].taxonomy[0]["id"] == "housing", "existing taxonomy is given to the model"
    assert ex.calls[1].context["speaker"] == "Example MP", "read-only previous-chunk context"
    r.check()


async def test_20_chunk_correction_replaces_contributions():
    fake = Fake()
    ex = FakeExtractor({"rents in my": [P_RENT, P_NHS],
                        "rents in this town": [Proposal(None, "Housing", None, "Private rents",
                                                        "Said rents in the town have doubled.",
                                                        "rents in this town have doubled")]})
    r = Run(LiveGraph(fake, extractor=ex, log=quiet))
    await r.feed(chunk("t_1", MULTI))
    old_ids = set(r.snap("demo")["contributions"])
    await r.feed(chunk("t_1", "Mr Speaker, rents in this town have doubled.", **{"pass": 2}))
    snap = r.snap("demo")
    assert not (set(snap["contributions"]) & old_ids), "obsolete contributions replaced"
    mps = {n["id"]: n for n in snap["nodes"] if n["kind"] == "mp"}
    assert set(mps) == {"mp:housing/private-rents/1001"}, "emptied NHS branch removed"
    assert mps["mp:housing/private-rents/1001"]["bullets"][0]["text"] == "Said rents in the town have doubled."
    r.check()


async def test_21_metadata_only_correction_moves_without_extraction():
    ex = FakeExtractor({"rents in my": [P_RENT]})
    r = Run(LiveGraph(Fake(), extractor=ex, log=quiet))
    unknown = chunk("t_1", MULTI, member_id=None, speaker="Unknown (speaker_4)", party=None, name_source="unknown")
    await r.feed(unknown)
    assert list(r.mps("demo")) == ["mp:housing/private-rents/unknown-turn-t_1"]
    await r.feed(unknown | {"speaker": "Example MP", "member_id": 1001, "party": "Example Party",
                            "name_source": "speaker_call"})
    assert list(r.mps("demo")) == ["mp:housing/private-rents/1001"]
    assert len(ex.calls) == 1, "no re-extraction for a speaker-only correction"
    await r.feed(unknown | {"speaker": "Example MP", "member_id": 1001, "party": "Example Party",
                            "name_source": "speaker_call"})
    assert len(ex.calls) == 1, "duplicate chunk: no work"
    r.check()


async def test_22_same_card_updates_and_refreshes():
    fake = Fake()
    second = Proposal(None, "Housing", None, "Private rents", "Asked when rent controls would be introduced.",
                      "when will rent controls be introduced")
    ex = FakeExtractor({"rents in my": [P_RENT], "rent controls": [second]})
    r = Run(LiveGraph(fake, extractor=ex, log=quiet))
    await r.feed(chunk("t_1", MULTI), chunk("t_2", "Mr Speaker, when will rent controls be introduced?", t=(200.0, 205.0)))
    mps = r.mps("demo")
    assert list(mps) == ["mp:housing/private-rents/1001"]
    card = mps["mp:housing/private-rents/1001"]
    assert card["statement_count"] == 2 and card["turn_ids"] == ["t_1", "t_2"]
    assert fake.summary_calls >= 1 and card["summary_source"] == "model" and len(card["bullets"]) == 2
    r.check()


async def test_23_extraction_failure_and_stale_result():
    r = Run(LiveGraph(Fake(), extractor=FakeExtractor({}, fail=True), log=quiet))
    await r.feed(chunk("t_1", MULTI))
    card = next(iter(r.mps("demo").values()))
    assert card["topic_id"] == "unsorted-speech" and card["bullets"][0]["text"].startswith('Said: "')
    r.check()
    gate = asyncio.Event()
    ex = FakeExtractor({"rents in my": [P_RENT], "rents in this town": [
        Proposal(None, "Housing", None, "Private rents", "Said rents doubled.", "rents in this town have doubled")]},
        gate=gate)
    r = Run(LiveGraph(Fake(), extractor=ex, log=quiet))
    await r.feed(chunk("t_1", MULTI), drain=False)
    await asyncio.sleep(0)
    await r.feed(chunk("t_1", "Mr Speaker, rents in this town have doubled.", **{"pass": 2}), drain=False)
    gate.set()
    await r.settle()
    texts = [b["text"] for n in r.mps("demo").values() for b in n["bullets"]]
    assert texts == ["Said rents doubled."], texts
    r.check()


async def test_24_real_turn_fixture_fallback():
    r = Run(LiveGraph(log=quiet))
    turns = load(TURNS)
    await r.feed(*turns)
    snap = r.snap()
    assert snap["active_chunks"] == len(turns) == 83
    assert not any(n.get("speaker_id") == "speaker:name-mr-speaker" for n in snap["nodes"]), "chair skipped"
    for n in snap["nodes"]:
        if n["kind"] == "mp":
            assert all(not b["text"].startswith('Said: "Thank you') for b in n["bullets"])
    r.check()


README_PATCH_KEYS = {"type", "session", "t_audio", "add_nodes", "add_edges", "update_nodes", "remove_nodes"}


async def test_16_contracts_unchanged():
    """Block 2's `claim` is consumed as-is; Block 4 gets the README `graph.patch` envelope."""
    claims, checks = load(CLAIMS), load(CHECKS)
    originals = copy.deepcopy(claims + checks)
    g = LiveGraph(log=quiet)
    r = Run(g)
    for e in claims + checks:
        r.patches += await g.ingest(e)          # pass the caller's dicts directly
    assert claims + checks == originals, "ingest must not mutate the input events"
    # README §3 claim, every documented field, with nulls where Block 2 may send them.
    readme_claim = {"type": "claim", "id": "c_x", "turn_id": "t_x", "session": "demo", "speaker": None,
                    "member_id": None, "party": None, "topic": "Welfare", "topic_id": "welfare",
                    "argument": "Synthetic: argument", "quote": None, "stance": "statement",
                    "numbers": [], "checkable": False, "responds_to_turn": None, "t_audio": 1}
    r.patches += await g.ingest(readme_claim)
    for p in r.patches:
        assert README_PATCH_KEYS <= set(p) and set(p) - README_PATCH_KEYS <= {"mode"}, set(p)
        assert p["type"] == "graph.patch" and isinstance(p["t_audio"], (int, float))
        assert all(isinstance(p[k], list) for k in ("add_nodes", "add_edges", "update_nodes", "remove_nodes"))
        for n in p["add_nodes"] + p["update_nodes"]:
            assert all(isinstance(n.get(k), str) and n[k] for k in ("id", "kind", "label")), n
        for e in p["add_edges"]:
            assert set(e) == {"source", "target", "kind"}, e
        assert all(isinstance(i, str) for i in p["remove_nodes"])
    nodes = {n["id"]: n for n in r.snap()["nodes"]}
    assert "topic:welfare" in nodes                              # README `topic:<slug>`
    assert nodes["mp:welfare/general-discussion/4597"]["speaker_id"] == "speaker:4597"  # README speaker ID
    assert nodes["mp:welfare/general-discussion/4597"]["photo"] == \
        "https://members-api.parliament.uk/api/Members/4597/Thumbnail"
    r.check()


async def main() -> int:
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    failed = 0
    for t in tests:
        try:
            await t()
            print(f"PASS {t.__name__}")
        except Exception as exc:
            failed += 1
            print(f"FAIL {t.__name__}: {type(exc).__name__}: {exc}")
    print(f"{len(tests) - failed}/{len(tests)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
