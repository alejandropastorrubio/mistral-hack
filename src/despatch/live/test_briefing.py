"""Offline tests for the shareable briefing (H1), the automatic briefing (F7) and the week view (I2).

    uv run --no-sync python -m unittest despatch.live.test_briefing -v
"""

from __future__ import annotations

import asyncio
import tempfile
import unittest
import zipfile
from datetime import date, datetime, timezone
from io import BytesIO
from xml.dom import minidom

from .auto_briefing import AutoBriefer, event_over_at
from .briefing_export import BriefingStore, clip_url, sections, to_docx
from .catalog import group_by_day, parse_search_page, status_of
from .ingest import IngestManager, Source

BRIEF = {
    "type": "briefing", "session": "2026-11-18-pmqs", "headline": "Badenoch & Starmer clash over <tax> rises",
    "summary": "The PM defended the Budget. The Opposition said it broke promises.", "until": 1800.0,
    "title": "Prime Minister's Questions", "house": "House of Commons", "date": "2026-11-18",
    "from_hhmm": "12:00", "until_hhmm": "12:30",
    "what_it_means": "Tax will dominate the week.", "do_first": ["Brief the minister on the fuel duty line"],
    "key_moments": [{"time": "12:01", "speaker": "Kemi Badenoch", "what": "Asks about tax"}],
    "sides": [{"side": "Government", "case": "Investment", "strongest": "Growth", "weakest": "Promises"}],
    "unanswered": [{"asked_by": "Kemi Badenoch", "asked_to": "Keir Starmer", "question": "Will taxes rise?"}],
    "flagged": [{"speaker": "Ed Davey", "claim": "Waiting lists doubled", "verdict": "misleading", "why": "ONS"}],
    "commitments": [{"speaker": "Keir Starmer", "commitment": "No rise in VAT"}],
    "quotes": [{"speaker": "Keir Starmer", "quote": "We will fix the foundations"}],
    "watch_next": ["Treasury statement"],
    "clips": [{"turn_id": "t1", "speaker": "Kemi Badenoch", "why": "The tax question", "time": "12:01",
               "url": clip_url("ev-1", "2026-11-18T12:00:00Z", 60, 120)}],
}


class Docx(unittest.TestCase):
    def test_docx_is_a_zip_with_the_headline(self):
        data = to_docx(BRIEF)
        z = zipfile.ZipFile(BytesIO(data))
        self.assertIsNone(z.testzip())
        names = z.namelist()
        for part in ("[Content_Types].xml", "_rels/.rels", "word/document.xml", "word/styles.xml",
                     "word/_rels/document.xml.rels"):
            self.assertIn(part, names)
        doc = z.read("word/document.xml").decode()
        for part in names:
            if part.endswith((".xml", ".rels")):
                minidom.parseString(z.read(part))          # every part is well-formed XML
        self.assertIn("Badenoch &amp; Starmer clash over &lt;tax&gt; rises", doc)
        for title in ("What happened", "What it means", "What to do first", "Claims that did not hold up",
                      "Questions dodged", "Commitments", "Clips ready"):
            self.assertIn(title, doc)
        rels = z.read("word/_rels/document.xml.rels").decode()
        self.assertIn("videoplayback.parliamentlive.tv/Player/Index/ev-1?in=2026-11-18T12%3A00%3A58%2B00%3A00", rels)

    def test_old_briefings_fill_the_fixed_sections(self):
        old = {k: v for k, v in BRIEF.items() if k not in ("what_it_means", "do_first", "clips")}
        got = {s.title: s for s in sections(old)}
        self.assertEqual([b[0] for b in got["What to do first"].bullets], ["Treasury statement"])
        self.assertEqual(got["Clips ready"].bullets, [])
        self.assertIn("What happened", got)
        zipfile.ZipFile(BytesIO(to_docx(old))).read("word/document.xml")


class Store(unittest.TestCase):
    def test_versions_and_latest(self):
        with tempfile.TemporaryDirectory() as d:
            store = BriefingStore(d)
            a = store.save({**BRIEF, "headline": "one"}, datetime(2026, 11, 18, 13, 0, tzinfo=timezone.utc))
            b = store.save({**BRIEF, "headline": "two", "auto": True}, datetime(2026, 11, 18, 13, 0, tzinfo=timezone.utc))
            self.assertNotEqual(a["version"], b["version"])
            self.assertEqual(store.get(BRIEF["session"])["headline"], "two")
            self.assertEqual(store.get(BRIEF["session"], a["version"])["headline"], "one")
            self.assertEqual(store.latest_auto(BRIEF["session"])["headline"], "two")
            self.assertIsNone(store.get("../etc"))


class Flaky(Source):
    kind = "fake"


def ingest_that_ends(manager: IngestManager, session: str, reach: float, end_reason="end of recording"):
    async def make(position):
        return Flaky()

    async def run(source, position, job):
        source.end_reason = end_reason
        job["position"] = reach
        return reach
    manager.start(session, make, run, 0.0)
    return manager.jobs[session]


class AutoBriefing(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = BriefingStore(self.tmp.name)
        self.written: list[str] = []
        self.end = {"s": 1200.0}

        async def write(session):
            self.written.append(session)
            return self.store.save({"session": session, "until": self.end[session], "auto": True, "headline": "x"})
        self.write = write

    def tearDown(self):
        self.tmp.cleanup()

    def briefer(self, **kw):
        return AutoBriefer(self.write, lambda s: self.end.get(s), self.store.latest_auto, **kw)

    def test_end_of_recording_writes_one_briefing(self):
        async def go():
            auto, manager = self.briefer(), IngestManager()
            job = ingest_that_ends(manager, "s", 1200)
            auto.watch("s", job)
            await job["task"]
            await asyncio.sleep(0)
            await asyncio.gather(*auto.tasks)
            self.assertEqual(job["state"], "finished")
            self.assertEqual(self.written, ["s"])
            job = ingest_that_ends(manager, "s", 1200)        # same coverage end again: no duplicate
            auto.watch("s", job)
            await job["task"]
            await asyncio.sleep(0)
            await asyncio.gather(*auto.tasks)
            self.assertEqual(self.written, ["s"])
            self.end["s"] = 2400.0                              # more of the sitting analysed: a new one
            job = ingest_that_ends(manager, "s", 2400)
            auto.watch("s", job)
            await job["task"]
            await asyncio.sleep(0)
            await asyncio.gather(*auto.tasks)
            self.assertEqual(self.written, ["s", "s"])
        asyncio.run(go())

    def test_a_stop_by_the_user_writes_nothing(self):
        async def go():
            auto, manager = self.briefer(), IngestManager()

            async def make(position):
                return Flaky()

            async def run(source, position, job):
                await asyncio.sleep(30)
                return position
            manager.start("s", make, run, 0.0)
            auto.watch("s", manager.jobs["s"])
            await asyncio.sleep(0.01)
            await manager.stop("s")
            await asyncio.sleep(0)
            await asyncio.gather(*auto.tasks)
            self.assertEqual(self.written, [])
        asyncio.run(go())

    def test_failed_stream_after_the_house_rose(self):
        async def info(event):
            return {"actual_end": "2026-11-18T12:40:00Z"}

        async def go():
            auto = self.briefer(event_info=info)
            loop = asyncio.get_running_loop()
            task = loop.create_future()
            job = {"state": "failed", "task": task}
            auto.watch("s", job, "ev", "2026-11-18T12:00:00Z")
            task.set_result(None)
            await asyncio.sleep(0)
            await asyncio.gather(*auto.tasks)
            self.assertEqual(self.written, ["s"])
        asyncio.run(go())

    def test_live_poll_writes_when_the_house_rises(self):
        state = {"actual_end": None}

        async def info(event):
            return dict(state)

        async def go():
            auto = self.briefer(event_info=info, poll_s=0.01)
            task = asyncio.get_running_loop().create_future()
            job = {"state": "running", "task": task, "position": 2390.0}
            auto.watch("s", job, "ev", "2026-11-18T12:00:00Z", live=True)
            await asyncio.sleep(0.05)
            self.assertEqual(self.written, [])                 # still sitting
            state["actual_end"] = "2026-11-18T12:39:50Z"       # 2390 s: the House rose, the audio is there
            await asyncio.sleep(0.05)
            self.assertEqual(self.written, ["s"])
            task.set_result(None)
            job["state"] = "finished"
            await asyncio.sleep(0)
            await asyncio.gather(*auto.tasks)
            self.assertEqual(self.written, ["s"])              # the end of the stream does not repeat it
        asyncio.run(go())

    def test_event_over_at(self):
        self.assertIsNone(event_over_at({"actual_end": None}, "2026-11-18T12:00:00Z"))
        self.assertEqual(event_over_at({"actual_end": "2026-11-18T12:01:00Z"}, "2026-11-18T12:00:00Z"), 60.0)


PAGE = """<div id="searchResultsContainer">
<div class="col-md-12 search-item"><div class="row"><a href="https://parliamentlive.tv/Event/Index/efcd6896-edbb-4150-b5f9-a2a1f1bd2235">x</a>
<h5><strong>Start Time:</strong> Friday 27 November 2026 9.30am</h5><h5><span><strong>End Time:</strong> 4.00pm</span></h5>
<p><strong>House of Commons</strong></p></div><hr /></div>
<div class="col-md-12 search-item"><div class="row"><a href="https://parliamentlive.tv/Event/Index/140fde88-4275-44dc-b399-f1165c185f07">Play event from start</a>
<h5><strong>Start Time:</strong> Wednesday 25 November 2026 11.33am</h5><h5><span><strong>End Time:</strong> 8.00pm</span></h5>
<p><strong>House of Commons</strong></p><div class="row moments"><span>11:33:43</span> Oral questions: Northern Ireland <a>Play item</a></div></div><hr /></div>
<div class="col-md-12 search-item"><div class="row"><a href="https://parliamentlive.tv/Event/Index/08be0878-04c7-4198-801b-19d2310217e6">Play event from start</a>
<h5><strong>Start Time:</strong> Wednesday 25 November 2026 9.29am</h5><h5><span><strong>End Time:</strong> 11.00am</span></h5>
<p><strong>Westminster Hall</strong></p></div><hr /></div>
<div class="col-md-12 search-item"><div class="row"><a href="https://parliamentlive.tv/Event/Index/837a749e-6eed-40ce-8e66-95c38042344e">Play event from start</a>
<h5><strong>Start Time:</strong> Tuesday 24 November 2026 2.34pm</h5><h5><span><strong>End Time:</strong> 10.00pm</span></h5>
<p><strong>House of Lords</strong></p></div><hr /></div>
</div>"""


class Week(unittest.TestCase):
    def test_parse_status_and_group(self):
        events = parse_search_page(PAGE)
        self.assertEqual(len(events), 4)
        pmq = events[1]
        self.assertEqual((pmq["channel"], pmq["start_local"], pmq["start"], pmq["started"]),
                         ("House of Commons", "11:33", "2026-11-25T11:33:00Z", True))
        self.assertEqual(pmq["title"], "Oral questions: Northern Ireland")
        self.assertEqual(events[3]["house"], "Lords")
        now = datetime(2026, 11, 25, 17, 0, tzinfo=timezone.utc)
        live = {"140fde88-4275-44dc-b399-f1165c185f07"}
        labels = [status_of(e, now, live)["label"] for e in events]
        self.assertEqual(labels, ["Starts 09:30", "Live now", "Replay", "Replay"])
        days = group_by_day(events, date(2026, 11, 25))
        self.assertEqual([d["label"] for d in days], ["Yesterday", "Today", "Friday 27 November"])
        self.assertEqual([e["channel"] for e in days[1]["events"]], ["Westminster Hall", "House of Commons"])

    def test_summer_time_start_is_converted_to_utc(self):
        page = PAGE.replace("Wednesday 25 November 2026 11.33am", "Wednesday 17 June 2026 11.33am")
        self.assertEqual(parse_search_page(page)[1]["start"], "2026-06-17T10:33:00Z")


if __name__ == "__main__":
    unittest.main()
