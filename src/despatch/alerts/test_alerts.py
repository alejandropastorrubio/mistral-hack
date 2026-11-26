"""Tests for server-side alerts. Offline: the LLM, SMTP and HTTP are faked.

    uv run --no-sync python -m unittest src/despatch/alerts/test_alerts.py -v
"""

from __future__ import annotations

import asyncio
import email
import json
import socket
import tempfile
import unittest
from datetime import date, datetime, timezone
from pathlib import Path

import httpx

from despatch.alerts.calllist import CallListWatcher, early_matches, eta_seconds, pace, parse_stacks, where_now
from despatch.alerts.channels import Channels, Notice, slack_blocks, url_problem, verify_signature
from despatch.alerts.engine import AlertEngine
from despatch.alerts.nl import RuleProposal, propose
from despatch.alerts.preview import replay, sittings_in
from despatch.alerts.rules import Rule, SittingContext, find_term, import_watch_rules, match_event
from despatch.alerts.store import AlertStore, keep_secrets, public_rule

ROOT = Path(__file__).resolve().parents[3]
PMQS = ROOT / "fixtures/alerts_pmqs_2026-11-18.jsonl"
CALLS = ROOT / "fixtures/calllist_commons_2026-11-19.json"
S = "s1"


def run(coro):
    return asyncio.run(coro)


def ctx_with(*events) -> SittingContext:
    ctx = SittingContext(S)
    for e in events:
        ctx.observe(e)
    return ctx


def turn(i, speaker, text, t=10.0):
    return {"type": "turn", "session": S, "id": f"t{i}", "speaker": speaker, "text": text, "t_start": t, "t_end": t + 30}


# -- matching ------------------------------------------------------------------------------------------
class Matching(unittest.TestCase):
    def test_words_match_whole_words_and_plurals(self):
        self.assertEqual(find_term(["NHS"], "money for the NHS's front line"), "NHS")
        self.assertIsNone(find_term(["NHS"], "the NHSX programme"))
        self.assertEqual(find_term(["water company"], "Water companies must pay"), None)   # 'companies' is not 'company'+s
        self.assertEqual(find_term(["water companies"], "the Water-companies"), "water companies")
        self.assertEqual(find_term(["Thames Water"], "THAMES WATER'S debts"), "Thames Water")

    def test_mention_with_and_without_people(self):
        rule = Rule(keywords=["welfare"], triggers=["mention"]).normalise()
        t = turn(1, "Kemi Badenoch", "Will he cut the welfare bill?")
        [m] = match_event(rule, t, ctx_with())
        self.assertEqual((m.kind, m.term, m.t), ("mention", "welfare", 10.0))
        self.assertIn("Kemi Badenoch mentioned “welfare”", m.text)
        only_pm = Rule(keywords=["welfare"], people=["Andy Burnham"], triggers=["mention"]).normalise()
        self.assertEqual(match_event(only_pm, t, ctx_with()), [])
        self.assertEqual(len(match_event(only_pm, turn(2, "Andy Burnham", "Welfare is up"), ctx_with())), 1)

    def test_speaks_by_surname(self):
        rule = Rule(people=["Badenoch"], triggers=["speaks"]).normalise()
        self.assertEqual(len(match_event(rule, turn(1, "Rt Hon Kemi Badenoch MP", "Mr Speaker"), ctx_with())), 1)
        self.assertEqual(match_event(rule, turn(2, "Andy Burnham", "Mr Speaker"), ctx_with()), [])
        on_topic = Rule(people=["Kemi Badenoch"], topics=["Immigration"], triggers=["speaks"]).normalise()
        self.assertEqual(match_event(on_topic, turn(3, "Kemi Badenoch", "Welfare is rising"), ctx_with()), [])
        [m] = match_event(on_topic, turn(4, "Kemi Badenoch", "Immigration is too high"), ctx_with())
        self.assertTrue(m.text.startswith("Kemi Badenoch spoke on Immigration"))
        # broad topics only filter what is said when no specific words are given
        both = Rule(keywords=["water companies"], topics=["Regulation"], triggers=["mention"]).normalise()
        self.assertEqual(match_event(both, turn(5, "A", "Regulation must change"), ctx_with()), [])

    def test_dodge(self):
        q = turn(1, "Kemi Badenoch", "Will the Prime Minister cut welfare this Parliament?")
        a = turn(2, "Andy Burnham", "We are getting young people into work.", 40)
        qa = {"type": "qa", "session": S, "id": "qa1", "question_turn_id": "t1", "answer_turn_id": "t2",
              "asker": "Kemi Badenoch", "answerer": "Andy Burnham", "asked": "Will he cut welfare?",
              "answer_quality": "clear_non_reply", "t": 41, "t_question": 12}
        ctx = ctx_with(q, a)
        any_dodge = Rule(triggers=["dodge"]).normalise()
        [m] = match_event(any_dodge, qa, ctx)
        self.assertEqual((m.kind, m.t, m.speaker), ("dodge", 12, "Andy Burnham"))
        self.assertIn("did not answer Kemi Badenoch", m.text)
        on_housing = Rule(topics=["housing"], triggers=["dodge"]).normalise()
        self.assertEqual(match_event(on_housing, qa, ctx), [])
        on_welfare = Rule(keywords=["welfare"], people=["Burnham"], triggers=["dodge"]).normalise()
        self.assertEqual(match_event(on_welfare, qa, ctx)[0].term, "welfare")
        partial = {**qa, "answer_quality": "ambivalent"}
        self.assertEqual(match_event(any_dodge, partial, ctx), [])
        self.assertEqual(len(match_event(Rule(triggers=["dodge"], include_partial=True).normalise(), partial, ctx)), 1)

    def test_false_claims_only_when_final(self):
        claim = {"type": "claim", "session": S, "id": "c1", "speaker": "Kemi Badenoch", "topic": "Economy",
                 "quote": "Inflation has doubled", "argument": "Says inflation doubled", "t_audio": 99}
        ctx = ctx_with(claim)
        rule = Rule(triggers=["false_claim"], topics=["economy"]).normalise()
        pending = {"type": "check", "session": S, "claim_id": "c1", "status": "misleading", "final": False}
        self.assertEqual(match_event(rule, pending, ctx), [])
        final = {**pending, "final": True}
        [m] = match_event(rule, final, ctx)
        self.assertIn("rated misleading", m.text)
        self.assertEqual(m.t, 99)
        self.assertEqual(match_event(rule, {**final, "status": "supported"}, ctx), [])
        ctx.observe({"type": "claim.retract", "session": S, "id": "c1"})
        self.assertEqual(match_event(rule, final, ctx), [])

    def test_commitments_and_contradictions(self):
        rule = Rule(triggers=["commitment", "contradiction"]).normalise()
        firm = {"type": "commitment", "session": S, "id": "cm1", "speaker": "Andy Burnham",
                "summary": "Publish the plan by March", "firmness": "firm", "t": 5}
        self.assertEqual(match_event(rule, firm, ctx_with())[0].kind, "commitment")
        self.assertEqual(match_event(rule, {**firm, "firmness": "soft"}, ctx_with()), [])
        cons = {"type": "consistency", "session": S, "id": "k1", "speaker": "Jane Doe", "verdict": "contradicts",
                "summary": "Voted against the cap in 2025", "t": 77}
        [m] = match_event(rule, cons, ctx_with())
        self.assertEqual((m.kind, m.t), ("contradiction", 77))
        self.assertEqual(match_event(rule, {**cons, "verdict": "consistent"}, ctx_with()), [])

    def test_urgent_question_from_the_floor_log(self):
        rule = Rule(triggers=["urgent_question"], keywords=["HS2"]).normalise()
        ev = {"type": "floor", "session": S, "kind": "item", "t": 3,
              "label": "Urgent Question: To ask the Secretary of State for Transport on the budget of HS2"}
        [m] = match_event(rule, ev, ctx_with())
        self.assertTrue(m.text.startswith("Urgent question: To ask"))
        self.assertEqual(match_event(Rule(triggers=["urgent_question"], keywords=["NHS"]).normalise(), ev, ctx_with()), [])

    def test_rule_scoped_to_sittings_and_disabled(self):
        rule = Rule(keywords=["welfare"], sessions=["other"]).normalise()
        self.assertEqual(match_event(rule, turn(1, "A", "welfare"), ctx_with()), [])
        rule = Rule(keywords=["welfare"], enabled=False).normalise()
        self.assertEqual(match_event(rule, turn(1, "A", "welfare"), ctx_with()), [])

    def test_import_browser_watch_list(self):
        rules = import_watch_rules({"terms": ["NHS", "housing"], "people": ["Rachel Reeves"],
                                    "falsehood": True, "dodge": True, "promise": False})
        self.assertEqual([r.triggers for r in rules], [["mention"], ["speaks"], ["false_claim", "dodge"]])
        self.assertEqual(rules[0].keywords, ["NHS", "housing"])
        self.assertEqual(rules[2].people, [])     # the old analysis switches were "any"


# -- natural language (F3) ------------------------------------------------------------------------------
class NaturalLanguage(unittest.TestCase):
    def test_mistral_proposal_is_tidied(self):
        seen = {}

        async def fake_llm(system, user, schema):
            seen["user"], seen["schema"] = user, schema
            return RuleProposal(name="Water: dodges", keywords=["water companies", "Rachel Reeves"],
                                organisations=["Thames Water"], people=["Rachel Reeves"], topics=["Water"],
                                triggers=["dodge", "false_claim"], urgency="digest",
                                explanation="Dodged questions and false claims on water.")
        out = run(propose("Tell me when Reeves dodges a question on water companies or Thames Water, as a daily summary",
                          llm=fake_llm))
        self.assertEqual(out["source"], "mistral")
        self.assertIs(seen["schema"], RuleProposal)
        rule = out["rule"]
        self.assertEqual(rule["keywords"], ["water companies"])         # a person's name is not a keyword
        self.assertEqual(rule["people"], ["Rachel Reeves"])
        self.assertEqual(rule["triggers"], ["dodge", "false_claim"])
        self.assertEqual(rule["urgency"], "digest")
        self.assertTrue(rule["sentence"].startswith("Tell me when Reeves"))
        self.assertNotIn("id", rule)                                    # saving a draft creates a rule

    def test_recipients_in_the_sentence(self):
        async def fake_llm(system, user, schema):
            return RuleProposal(name="x", keywords=["welfare", "desk@example.org"], triggers=["dodge"], urgency="digest")
        rule = run(propose("Dodges on welfare, a summary to desk@example.org and ed@example.co.uk", llm=fake_llm))["rule"]
        self.assertEqual(rule["channels"], [{"kind": "email", "to": ["desk@example.org", "ed@example.co.uk"]}])
        self.assertEqual(rule["keywords"], ["welfare"])

    def test_empty_triggers_default_from_filters(self):
        async def fake_llm(system, user, schema):
            return RuleProposal(name="x", keywords=["housing"], people=["Angela Rayner"], triggers=[])
        self.assertEqual(run(propose("housing and Angela Rayner", llm=fake_llm))["rule"]["triggers"], ["mention", "speaks"])

    def test_fallback_when_the_model_fails(self):
        async def broken(system, user, schema):
            raise RuntimeError("503")
        out = run(propose("Alert me if a minister dodges a question about water bills, now", llm=broken))
        self.assertEqual(out["source"], "fallback")
        self.assertIn("dodge", out["rule"]["triggers"])
        self.assertIn("water bills", out["rule"]["keywords"])
        with self.assertRaises(ValueError):
            run(propose("   ", llm=broken))


# -- preview over logged sittings (F3) ----------------------------------------------------------------------
class Preview(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        events = [json.loads(line) for line in PMQS.read_text().splitlines() if line.strip()]
        cls.sittings = sittings_in(events)
        cls.info = staticmethod(lambda s: {"title": "Prime Minister's Questions", "date": "2026-11-18"})

    def test_real_pmqs(self):
        welfare = replay(Rule(keywords=["welfare"]).normalise(), self.sittings, self.info, date(2026, 11, 20))
        self.assertEqual(welfare["checked"], 1)
        self.assertGreaterEqual(welfare["total"], 5)
        self.assertEqual(welfare["total"], welfare["last_week"])
        self.assertIn("in the last 7 days", welfare["sentence"])
        self.assertLessEqual(len(welfare["sittings"][0]["matches"]), 5)
        partial = replay(Rule(triggers=["dodge"], include_partial=True).normalise(), self.sittings, self.info, date(2026, 11, 20))
        self.assertEqual(partial["total"], 10)          # 10 ambivalent answers (13 qa events, re-published), no clear non-reply
        strict = replay(Rule(triggers=["dodge"]).normalise(), self.sittings, self.info, date(2026, 11, 20))
        self.assertEqual(strict["total"], 0)
        false = replay(Rule(triggers=["false_claim"]).normalise(), self.sittings, self.info, date(2026, 11, 20))
        self.assertEqual(false["total"], 2)             # one contradicted, one misleading (final checks)
        promises = replay(Rule(triggers=["commitment"]).normalise(), self.sittings, self.info, date(2026, 11, 20))
        self.assertEqual(promises["total"], 5)          # 5 firm, 2 soft
        later = replay(Rule(keywords=["welfare"]).normalise(), self.sittings, self.info, date(2026, 12, 20))
        self.assertEqual(later["last_week"], 0)

    def test_sittings_restart_after_reset(self):
        evs = [turn(1, "A", "welfare"), {"type": "session.reset", "session": S}, turn(2, "A", "housing")]
        self.assertEqual([e["id"] for e in sittings_in(evs)[S]], ["t2"])

    def test_real_logs_on_disk(self):
        """Every hub log under _local/live (read from copies). Skipped on a machine without them."""
        from despatch.alerts.api import Archive
        logs = ROOT / "_local/live"
        if not any(logs.glob("hub-*.sqlite3")):
            self.skipTest("no local hub logs")
        archive = Archive(lambda: [], extra=str(logs / "hub-*.sqlite3") + "," + str(logs / "hub-*.jsonl"))
        sittings = archive.sittings()
        self.assertGreater(len(sittings), 3)
        res = replay(Rule(triggers=["dodge", "false_claim", "commitment"]).normalise(), sittings,
                     lambda s: {"date": s[:10]}, date(2026, 11, 26))
        self.assertGreater(res["total"], 0)


# -- engine: digests edited in place (F5), deliveries ------------------------------------------------------
class Digests(unittest.TestCase):
    def make(self, smtp=False):
        tmp = tempfile.mkdtemp()
        env = {"DESPATCH_SMTP_HOST": "smtp.example.org", "DESPATCH_SMTP_FROM": "marx@example.org"} if smtp else {}
        channels = Channels(Path(tmp) / "outbox", env=env)
        sent = []
        channels._smtp_send = lambda msg: sent.append(msg)
        store = AlertStore(None)
        clock = [1000.0]
        engine = AlertEngine(store, channels, public_url="https://marx.example", key=b"k",
                             sittings=lambda s: {"title": "PMQs", "clip_start_utc": "2026-11-18T12:00:00Z",
                                                 "parliamentlive_event": "ev1"},
                             clock=lambda: clock[0])
        return engine, store, channels, sent, clock

    def rule(self, store, urgency="now"):
        r = Rule(name="Welfare", keywords=["welfare"], urgency=urgency,
                 channels=[{"kind": "email", "to": ["desk@example.org"]}]).normalise()
        store.save_rule(r)
        return r

    def test_outbox_file_is_edited_in_place(self):
        engine, store, channels, _, _ = self.make()
        self.rule(store)
        for i in range(3):
            run(engine.handle(turn(i, "Kemi Badenoch", f"welfare point {i}", 60 * i)))
        run(engine.handle(turn(1, "Kemi Badenoch", "welfare point 1 again")))     # same moment: no new alert
        files = list(channels.outbox.glob("*.eml"))
        self.assertEqual(len(files), 1)
        msg = email.message_from_bytes(files[0].read_bytes())
        self.assertEqual(msg["X-Marx-Version"], "3")
        self.assertIn("3 alerts", msg.get_body(("plain",)).get_content() if hasattr(msg, "get_body") else files[0].read_text())
        [d] = store.digests()
        self.assertEqual((d["version"], len(d["lines"])), (3, 3))
        self.assertEqual(d["lines"][0]["when"], "12:00")
        self.assertTrue(d["lines"][1]["links"]["clip"].startswith("https://videoplayback.parliamentlive.tv/"))
        self.assertEqual(len(store.matches()), 3)

    def test_smtp_sends_first_then_final_in_one_thread(self):
        engine, store, _, sent, _ = self.make(smtp=True)
        self.rule(store)
        for i in range(3):
            run(engine.handle(turn(i, "A", f"welfare {i}", i)))
        self.assertEqual(len(sent), 1)                 # the first alert, right away
        self.assertEqual(sent[0]["X-Marx-Version"], "1")
        run(engine.handle({"type": "briefing", "session": S, "auto": True}))   # the House rose
        self.assertEqual(len(sent), 2)
        root = sent[0]["Message-ID"]
        self.assertEqual(sent[1]["In-Reply-To"], root)
        self.assertEqual(sent[1]["X-Marx-Version"], "3")
        run(engine.handle({"type": "briefing", "session": S, "auto": True}))
        self.assertEqual(len(sent), 2)                 # closed: nothing new to send

    def test_digest_urgency_waits_for_quiet(self):
        engine, store, _, sent, clock = self.make(smtp=True)
        self.rule(store, urgency="digest")
        run(engine.handle(turn(1, "A", "welfare")))
        self.assertEqual(sent, [])
        clock[0] += 100
        self.assertEqual(run(engine.sweep(idle=600)), 0)
        clock[0] += 600
        self.assertEqual(run(engine.sweep(idle=600)), 1)
        self.assertEqual(len(sent), 1)

    def test_mute_today_and_signed_links(self):
        engine, store, _, sent, _ = self.make(smtp=True)
        r = self.rule(store)
        url = engine.action_url("mute", r.id)
        sig = url.split("sig=")[1]
        self.assertTrue(engine.check_sig("mute", r.id, sig))
        self.assertFalse(engine.check_sig("mute", "r_other", sig))
        engine.mute_today(r.id)
        run(engine.handle(turn(1, "A", "welfare")))
        self.assertEqual(sent, [])
        self.assertEqual(store.deliveries()[0]["status"], "muted")
        self.assertEqual(len(store.matches()), 1)       # still listed in the dashboard

    def test_dashboard_stream_gets_alerts(self):
        engine, store, _, _, _ = self.make()
        self.rule(store)

        async def go():
            q = engine.subscribe()
            await engine.handle(turn(1, "A", "welfare"))
            return [q.get_nowait() for _ in range(q.qsize())]
        kinds = [e["type"] for e in run(go())]
        self.assertEqual(kinds[0], "alert")
        self.assertIn("delivery", kinds)


# -- channels (F6) -----------------------------------------------------------------------------------------
def public_dns(host, port, proto=0):
    return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))]


class Webhooks(unittest.TestCase):
    def notice(self):
        return Notice(kind="alert", rule_id="r1", rule_name="Welfare", session=S, sitting="PMQs", subject="Dodge",
                      lines=[{"text": "Burnham did not answer", "when": "12:07", "kind": "dodge", "id": "m1",
                              "links": {"moment": "https://marx.example/?session=s1&t=12"}}],
                      summary="1 alert · 1 dodge", links={"highlight": "https://marx.example/alerts/act?do=highlight",
                                                          "mute": "https://marx.example/alerts/act?do=mute",
                                                          "clip": "https://videoplayback.parliamentlive.tv/x"})

    def channels(self, responses, seen):
        def handler(request: httpx.Request):
            seen.append(request)
            code = responses.pop(0)
            if isinstance(code, Exception):
                raise code
            return httpx.Response(code)
        sleeps = []

        async def sleep(s):
            sleeps.append(s)
        ch = Channels(Path(tempfile.mkdtemp()), http=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
                      resolver=public_dns, sleep=sleep, retries=4, backoff=1.0)
        return ch, sleeps

    def test_signed_and_retried(self):
        seen = []
        ch, sleeps = self.channels([503, httpx.ConnectError("down"), 200], seen)
        res = run(ch.send({"kind": "webhook", "url": "https://hooks.example.org/marx", "secret": "s3cret"}, self.notice(), "d_1"))
        self.assertEqual((res.status, res.attempts, res.target), ("sent", 3, "hooks.example.org"))
        self.assertEqual(sleeps, [1.0, 4.0])
        req = seen[-1]
        self.assertTrue(verify_signature("s3cret", req.content, req.headers["X-Marx-Signature"]))
        self.assertFalse(verify_signature("wrong", req.content, req.headers["X-Marx-Signature"]))
        self.assertFalse(verify_signature("s3cret", req.content + b" ", req.headers["X-Marx-Signature"]))
        body = json.loads(req.content)
        self.assertEqual((body["type"], body["delivery"], body["rule"]["id"]), ("marx.alert", "d_1", "r1"))
        self.assertEqual(req.headers["X-Marx-Delivery"], "d_1")
        self.assertNotIn("s3cret", req.content.decode())

    def test_client_errors_are_not_retried_and_retries_end(self):
        seen = []
        ch, sleeps = self.channels([404], seen)
        res = run(ch.send({"kind": "webhook", "url": "https://hooks.example.org/x"}, self.notice(), "d"))
        self.assertEqual((res.status, res.attempts, len(seen)), ("failed", 1, 1))
        seen = []
        ch, sleeps = self.channels([500, 500, 500, 500], seen)
        res = run(ch.send({"kind": "webhook", "url": "https://hooks.example.org/x"}, self.notice(), "d"))
        self.assertEqual((res.status, len(seen)), ("failed", 4))
        self.assertEqual(sleeps, [1.0, 4.0, 16.0])
        self.assertIn("gave up after 4 attempts", res.detail)

    def test_urls_are_checked_before_sending(self):
        bad = ["http://hooks.example.org/x", "https://localhost/x", "https://127.0.0.1/x", "https://10.1.2.3/x",
               "https://169.254.169.254/latest", "https://[::1]/x", "https://user:pw@hooks.example.org/x",
               "https://printer.local/x", "https://intranet/x", "ftp://example.org/x", ""]
        for url in bad:
            self.assertIsNotNone(url_problem(url, resolve=False), url)
        self.assertIsNone(url_problem("https://hooks.example.org/x", resolver=public_dns))
        to_private = lambda h, p, proto=0: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("192.168.1.5", p))]
        self.assertIn("private", url_problem("https://rebind.example.org/x", resolver=to_private))
        seen = []
        ch, _ = self.channels([200], seen)
        ch.resolver = to_private
        res = run(ch.send({"kind": "webhook", "url": "https://rebind.example.org/x"}, self.notice(), "d"))
        self.assertEqual((res.status, seen), ("failed", []))

    def test_slack_block_kit_buttons(self):
        payload = slack_blocks(self.notice())
        actions = [b for b in payload["blocks"] if b["type"] == "actions"][0]["elements"]
        self.assertEqual([a["action_id"] for a in actions], ["highlight", "mute_today", "clip"])
        self.assertEqual([a["text"]["text"] for a in actions], ["Highlight", "Mute today", "Clip link"])
        seen = []
        ch, _ = self.channels([200], seen)
        res = run(ch.send({"kind": "slack", "url": "https://hooks.example.org/services/x"}, self.notice(), "d"))
        self.assertEqual((res.status, seen), ("failed", []))   # only hooks.slack.com
        ch.resolver = public_dns
        res = run(ch.send({"kind": "slack", "url": "https://hooks.slack.com/services/T/B/x"}, self.notice(), "d"))
        self.assertEqual(res.status, "sent")
        self.assertEqual(json.loads(seen[-1].content)["blocks"][0]["text"]["text"], "Marx · Welfare")

    def test_secrets_are_masked_and_kept(self):
        rule = Rule(keywords=["x"], channels=[{"kind": "webhook", "url": "https://hooks.example.org/abcdef1234",
                                               "secret": "topsecret"}]).normalise()
        shown = public_rule(rule)["channels"][0]
        self.assertEqual(shown["url"], "https://hooks.example.org/…1234")
        self.assertNotIn("topsecret", json.dumps(shown))
        kept = keep_secrets([shown], rule.channels)[0]
        self.assertEqual((kept["url"], kept["secret"]), ("https://hooks.example.org/abcdef1234", "topsecret"))


# -- call list (F4) --------------------------------------------------------------------------------------------
class CallList(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        data = json.loads(CALLS.read_text())
        cls.event = data["event"]
        cls.items = parse_stacks(data["stacks"])
        cls.log = [tuple(x) for x in data["log"]]

    def log_until(self, utc):
        return [x for x in self.log if x[0] <= utc]

    def test_parse_real_call_list(self):
        q7 = next(i for i in self.items if i.number == "Q7")
        self.assertEqual((q7.kind, q7.member), ("question", "Helen Morgan"))
        self.assertEqual(next(i for i in self.items if i.number == "Q10").member, "David Davis")
        self.assertEqual(next(i for i in self.items if i.number == "Q11").member, "Will Forster")
        self.assertEqual(self.items[0].kind, "heading")

    def test_where_and_pace_from_the_official_log(self):
        log = self.log_until("2026-11-19T09:50:00Z")
        idx, since = where_now(self.items, log)
        self.assertEqual(self.items[idx].number, "Q4")
        self.assertEqual(since, "2026-11-19T09:48:27Z")
        self.assertEqual(round(pace(log)), 175)   # Q1→Q2 82 s, Q2→Q3 600 s, Q3→Q4 175 s: median

    def test_eta(self):
        now = datetime(2026, 11, 19, 9, 50, tzinfo=timezone.utc)
        log = self.log_until("2026-11-19T09:50:00Z")
        q8 = next(i for i in self.items if i.number == "Q8")
        eta = eta_seconds(self.items, q8.index, now, log)
        # Q4 has ~82 s left of its 175, then Q5, Q6, Q7 at 175 s each
        self.assertAlmostEqual(eta, 82 + 3 * 175, delta=2)
        q2 = next(i for i in self.items if i.number == "Q2")
        self.assertIsNone(eta_seconds(self.items, q2.index, now, log))      # passed
        before = datetime(2026, 11, 19, 9, 20, tzinfo=timezone.utc)
        start = datetime(2026, 11, 19, 9, 33, 41, tzinfo=timezone.utc)
        self.assertAlmostEqual(eta_seconds(self.items, q8.index, before, [], start), 13 * 60 + 41 + 7 * 180, delta=1)

    def test_messages(self):
        rule = Rule(people=["Danny Beales", "Helen Morgan", "Paul Davies"], triggers=["call_list"], lead_minutes=10).normalise()
        now = datetime(2026, 11, 19, 9, 50, tzinfo=timezone.utc)
        out = {m.speaker: m for m in early_matches(rule, S, "ev", self.items, self.log_until("2026-11-19T09:50:00Z"), now)}
        self.assertNotIn("Paul Davies", out)                                    # Q1 is over
        self.assertEqual(out["Helen Morgan"].text, "Helen Morgan is up soon: Q7, in about 7 minutes.")
        self.assertTrue(out["Helen Morgan"].key.endswith(":soon"))
        self.assertEqual(out["Danny Beales"].text, "Danny Beales is down for Q8, in about 10 minutes.")

    def test_business_after_questions_counts_in_hours(self):
        rule = Rule(people=["Oliver Ryan"], triggers=["call_list"]).normalise()
        now = datetime(2026, 11, 19, 10, 15, tzinfo=timezone.utc)
        [m] = early_matches(rule, S, "ev", self.items, self.log_until("2026-11-19T10:15:00Z"), now)
        # the adjournment starts at the moment of interruption: Thursday 17:00 (it began at 16:59:39 that day)
        self.assertEqual(m.text, "Oliver Ryan is down for Adjournment: Funding for Lancashire Fire and Rescue Service, in about 7 hours.")

    def test_urgent_question_granted(self):
        stacks = [{"description": "Urgent Question: To ask the Secretary of State for Health on the resident doctors' strike",
                   "iasDisplayAs": "Rt Hon Wes Streeting MP (Ilford North, Labour)", "sortOrder": 1}]
        rule = Rule(triggers=["urgent_question"]).normalise()
        [m] = early_matches(rule, S, "ev", parse_stacks(stacks), [], datetime.now(timezone.utc))
        self.assertEqual(m.text, "An urgent question was just granted (asked by Wes Streeting): To ask the "
                                 "Secretary of State for Health on the resident doctors' strike")

    def test_watcher_raises_each_alert_once(self):
        data = json.loads(CALLS.read_text())
        share = {"event": {**data["event"], "actualEndTime": None}, "stacks": data["stacks"]}
        store = AlertStore(None)
        engine = AlertEngine(store, Channels(Path(tempfile.mkdtemp())), public_url="https://m", key=b"k")
        store.save_rule(Rule(people=["Helen Morgan"], triggers=["call_list"]).normalise())
        now = [datetime(2026, 11, 19, 9, 34, 30, tzinfo=timezone.utc)]

        async def events():
            return [{"id": "ev1", "title": "House of Commons", "started": True}]

        async def get_share(e):
            return share

        async def get_log(e, start):
            return [x for x in self.log if x[0] <= now[0].strftime("%Y-%m-%dT%H:%M:%SZ")]
        w = CallListWatcher(engine, events=events, share=get_share, log=get_log, now=lambda: now[0])
        first = run(w.tick())
        self.assertEqual([a["match"]["text"] for a in first], ["Helen Morgan is down for Q7, in about 18 minutes."])
        self.assertEqual(run(w.tick()), [])
        now[0] = datetime(2026, 11, 19, 9, 50, tzinfo=timezone.utc)
        second = run(w.tick())
        self.assertEqual([a["match"]["text"] for a in second], ["Helen Morgan is up soon: Q7, in about 7 minutes."])
        self.assertEqual(engine.extra_sittings["parliamentlive:ev1"]["title"], "House of Commons")


# -- the HTTP API ---------------------------------------------------------------------------------------------
class Api(unittest.TestCase):
    def test_rules_round_trip(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from despatch.alerts.api import AlertService
        from despatch.hub.store import Hub
        hub = Hub(None)
        hub.publish([turn(1, "Kemi Badenoch", "the welfare bill")])
        svc = AlertService(hub, root=Path(tempfile.mkdtemp()), public_url="https://m")
        app = FastAPI()
        app.include_router(svc.router)
        c = TestClient(app)
        bad = c.post("/alerts/rules", json={"keywords": ["x"], "channels": [{"kind": "slack", "url": "https://example.org/x"}]})
        self.assertEqual(bad.status_code, 400)
        self.assertIn("hooks.slack.com", bad.json()["error"])
        self.assertEqual(c.post("/alerts/rules", json={"triggers": ["speaks"]}).status_code, 400)
        made = c.post("/alerts/rules", json={"keywords": ["welfare"], "channels": [
            {"kind": "webhook", "url": "https://hooks.example.org/secretpath", "secret": "abc123456"}]}).json()
        self.assertEqual(made["channels"][0]["url"], "https://hooks.example.org/…path")
        made["name"] = "Renamed"
        upd = c.put(f"/alerts/rules/{made['id']}", json=made).json()
        self.assertEqual(upd["name"], "Renamed")
        self.assertEqual(svc.store.rule(made["id"]).channels[0]["url"], "https://hooks.example.org/secretpath")
        prev = c.post("/alerts/preview", json={"rule": {"keywords": ["welfare"]}, "today": "2026-11-20"}).json()
        self.assertEqual(prev["total"], 1)
        imp = c.post("/alerts/import", json={"watch": {"terms": ["NHS"], "people": [], "falsehood": True}}).json()
        self.assertEqual(len(imp["imported"]), 2)
        self.assertEqual(len(c.post("/alerts/import", json={"watch": {"terms": ["NHS"], "falsehood": True}}).json()["imported"]), 0)
        self.assertEqual(c.get("/alerts/act", params={"do": "mute", "target": made["id"], "sig": "nope"}).status_code, 403)
        ok = c.get(svc.engine.action_url("mute", made["id"]).replace("https://m", ""))
        self.assertEqual(ok.status_code, 200)
        self.assertIsNotNone(svc.store.rule(made["id"]).muted_until)
        self.assertEqual(c.get("/alerts/channels").json()["email"]["mode"], "outbox")
        self.assertTrue(c.delete(f"/alerts/rules/{made['id']}").json()["deleted"])


if __name__ == "__main__":
    unittest.main()
