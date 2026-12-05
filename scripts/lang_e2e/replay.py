"""Stream a built-in demo through the live WebSocket, hub workers, and English SSE view.

Run one language per process: `uv run --no-sync python -m scripts.lang_e2e.replay ru`.
"""

import argparse
import asyncio
import json
import logging
import math
import os
import random
import socket
import statistics
import subprocess
import time
from collections import Counter
from contextlib import ExitStack, closing
from itertools import groupby
from pathlib import Path
from unittest.mock import patch

import httpx
import uvicorn
import websockets

from despatch.hub.store import Hub
from despatch.factcheck.messages import check_message
from despatch.live.sessions import DUMA, NPC
from despatch.translate import content_id, has_translatable_content, translation_matches
from despatch.translate.schema import numeric_field_pairs
from despatch.translate.service import SUBSCRIBE_TYPES, verify_translation_numbers

from .usage import ITEM, Usage

RESULTS = Path(__file__).with_name("results")
SESSIONS = {"ru": DUMA, "zh": NPC}
# Phase 0 switched from the 2-second lazy wait to eager prewarm. Budget an item
# five seconds from native publish and a tenth of a cent, including numeric retries.
P95_MAX_S = 5.0
MAX_USD_PER_ITEM = 0.001
RATE = 16000


def identity(event):
    return (event.get("target_type", event["type"]), content_id(event) if event["type"] != "translation"
            else event["id"], event.get("revision"), event.get("source_hash"))


def latency_stats(samples):
    if not samples:
        return {"p50_s": None, "p95_s": None}
    return {"p50_s": statistics.median(samples), "p95_s": sorted(samples)[math.ceil(len(samples) * 0.95) - 1]}


async def until(predicate, timeout):
    async with asyncio.timeout(timeout):
        while not predicate():
            await asyncio.sleep(0.2)


async def audio(port, session, pcm):
    async with websockets.connect(f"ws://127.0.0.1:{port}/live/audio") as ws:
        await ws.send(json.dumps({"session": session, "offset": 0}))
        ready = json.loads(await ws.recv())
        if ready["type"] != "ready":
            raise RuntimeError(f"Live WebSocket did not get ready ({ready['type']})")

        async def send():
            start = time.monotonic()
            step = RATE * 2 // 10
            for offset in range(0, len(pcm), step):
                await asyncio.sleep(max(0, start + offset / (RATE * 2) - time.monotonic()))
                await ws.send(pcm[offset:offset + step])
            await ws.send("ended")

        async def finish():
            end = json.loads(await ws.recv())
            if end["type"] != "done":
                raise RuntimeError(end.get("message", f"Unexpected WebSocket message: {end['type']}"))

        async with asyncio.timeout(len(pcm) / (RATE * 2) + 90), asyncio.TaskGroup() as tasks:
            tasks.create_task(send())
            tasks.create_task(finish())


def native_items(state, points):
    items = {}
    for kind, key in (("claim", "claims"), ("check", "checks"), ("topic", "topics"), ("insight", "insights")):
        items.update({(kind, content_id(ev)): ev for ev in state[key].values() if has_translatable_content(ev)})
    items.update({("points", key): ev for key, ev in points.items() if has_translatable_content(ev)})
    return items


def stale_replay(events, fold):
    """Check applied translations under each prefix and 500 deterministic shuffles.

    Also inject a same-revision, wrong-hash variant for each translation to cover
    a corrupted or replayed translation even when the model never races in this run.
    """
    def stale(order):
        state, points, _ = fold(order)
        items = native_items(state, points)
        return sum(not translation_matches(items.get((kind, item_id)), tx, lang)
                   for kind, by_id in state["translations"].items()
                   for item_id, by_lang in by_id.items() for lang, tx in by_lang.items())

    observed = sum(stale(events[:i]) for i in range(1, len(events) + 1))
    augmented = [*events, *({**event, "source_hash": "test-wrong-hash"} for event in events
                            if event["type"] == "translation")]
    rng = random.Random(42)
    shuffled = 0
    for _ in range(500):
        rng.shuffle(augmented)
        shuffled += stale(augmented)
    return {"live_prefixes": observed, "shuffled_replays": shuffled, "shuffle_trials": 500}


def quote_slots(event):
    if event.get("quote"):
        yield "quote", event["quote"], event
    if event.get("position_quote"):
        yield "position_quote", event["position_quote"], event
    for source in event.get("sources", []):
        if source.get("quote"):
            yield "quote", source["quote"], source


def glossary_mentions(events, cfg):
    """Compare translated participant names wherever the native fields mention them."""
    names = {name for p in cfg.participants for name in (p["name"], p.get("surname")) if name}
    glossary = {name: preferred for name, preferred in cfg.translation_glossary.items() if name in names}
    originals = {identity(ev): ev for ev in events if ev["type"] != "translation"}
    mentions = []
    for tx in events:
        if tx["type"] != "translation" or tx.get("status") == "failed" or identity(tx) not in originals:
            continue
        for field, native, english in numeric_field_pairs(originals[identity(tx)], tx["fields"]):
            for name, preferred in glossary.items():
                if name.casefold() in native.casefold():
                    mentions.append({"type": tx["target_type"], "id": tx["id"], "field": field, "name": name,
                                     "preferred": preferred, "english_present": bool(english.strip()),
                                     "matches": preferred.casefold() in english.casefold()})
    return mentions


def waiting_quotes(active_items, pending):
    return [[kind, eid, field] for kind, eid in pending for field, _, _ in quote_slots(active_items[kind, eid])]


def spot_check(events, native, translated):
    source = {identity(ev): ev for ev in events if ev["type"] != "translation"}
    samples, numeric_failures, missing, overwritten = [], [], [], []
    companions, preserved = 0, 0
    for event in events:
        if event["type"] != "translation" or event.get("status") == "failed" or identity(event) not in source:
            continue
        item = source[identity(event)]
        fields = event["fields"]
        numeric_failures.extend([event["id"], path] for path, _ in verify_translation_numbers(item, fields, "en"))
        for key, quote, container in quote_slots(item):
            target = fields
            label = f"{key}_en_is_translation"
            if container is not item:
                target = next((entry for entry in fields.get("sources", []) if entry["url"] == container["url"]), {})
                label = "quote_is_translation"
            if key in target:
                overwritten.append([event["id"], key])
            else:
                preserved += 1
            if target.get(f"{key}_en") and target.get(label) is True:
                companions += 1
            else:
                missing.append([event["id"], key, quote])
        if item["type"] == "claim" and fields.get("argument") and len(samples) < 5:
            samples.append({"id": item["id"], "native": item["argument"], "english": fields["argument"],
                            "quote": item["quote"], "quote_en": fields.get("quote_en")})
    for key in ("claims", "checks", "insights"):
        visible = {content_id(item): item for item in translated[key]}
        for item in native[key]:
            english = visible[content_id(item)]
            if [(field, value) for field, value, _ in quote_slots(item)] != [
                (field, value) for field, value, _ in quote_slots(english)
            ]:
                overwritten.append([content_id(item), "dashboard snapshot"])
    return {"quotes_preserved": preserved, "quotes_overwritten": overwritten, "labelled_companions": companions,
            "missing_companions": missing, "numeric_failures": numeric_failures, "samples": samples}


def summarize(cfg, live, native, english, routes, latencies, model_attempts, usage):
    from despatch.factcheck.packs import pack_for

    events = list(live.hub.events)
    turns = {turn["id"]: turn for turn in native["turns"]}
    expected_speakers = {name for _, _, name in cfg.speaker_cues}
    cue_errors = []
    for turn in turns.values():
        midpoint = (turn["t_start"] + turn["t_end"]) / 2
        expected = next((name for start, end, name in cfg.speaker_cues if start <= midpoint < end), None)
        if expected and turn["speaker"] != expected:
            cue_errors.append({"turn": turn["id"], "speaker": turn["speaker"], "expected": expected})
    speakers = Counter(turn["speaker"] for turn in turns.values())
    claims = native["claims"]
    topics = {c["topic_id"]: c["topic"] for c in claims}
    missing_quotes = [c["id"] for c in claims if not c["quote"] or c["quote"] not in turns[c["turn_id"]]["text"]]
    checkable = {c["id"] for c in claims if c["checkable"]}
    checks = [c for c in native["checks"] if c["final"]]
    pack = pack_for(cfg.country)
    state_sources = [{"check": c["id"], "revision": c["revision"], "final": c["final"],
                      "url": s["url"], "source_type": s.get("source_type")}
                     for c in events if c["type"] == "check" for s in c.get("sources", [])
                     if pack.source_type_for(s["url"]) == "state"]
    final_state = [s for s in state_sources if s["final"]]
    untagged = [s for s in state_sources if s["source_type"] != "state"]
    stale = stale_replay(events, live._fold_with_meta)
    folded, points, _ = live._fold_with_meta(events)
    active_items = native_items(folded, points)
    applied = {(kind, eid): txes["en"] for kind, ids in folded["translations"].items()
               for eid, txes in ids.items() if "en" in txes}
    pending = [list(key) for key in sorted(active_items.keys() - applied.keys())]
    failed = [list(key) for key, tx in sorted(applied.items()) if tx.get("status") == "failed"]
    tx_count = sum(ev["type"] == "translation" and ev.get("status") != "failed" for ev in events)
    stats = latency_stats(list(latencies.values()))
    p95 = stats["p95_s"]
    cost_per_item = sum(usage.item_cost.values()) / tx_count if tx_count else None
    spot = spot_check(events, native, english)
    spot["glossary_mentions"] = glossary_mentions(events, cfg)
    spot["quotes_waiting_for_translation"] = waiting_quotes(active_items, pending)
    spot["quotes_with_failed_translation"] = waiting_quotes(active_items, failed)
    provider_latencies = [duration for key, duration in latencies.items() if key in model_attempts]
    profile = {
        "local_items": tx_count - len(provider_latencies),
        "model_translation_latency": latency_stats(provider_latencies),
        "items_retried": sum(len(attempts) > 1 for attempts in model_attempts.values()),
        "first_model_queue": latency_stats([attempts[0]["queue_s"] for attempts in model_attempts.values()]),
        "first_model_call": latency_stats([attempts[0]["call_s"] for attempts in model_attempts.values()]),
        "retry_model_call": latency_stats([attempt["call_s"] for attempts in model_attempts.values() for attempt in attempts[1:]]),
        "median_system_prompt_chars": statistics.median(attempts[0]["system_chars"] for attempts in model_attempts.values())
                                      if model_attempts else None,
    }
    return {
        "session": cfg.id, "speakers": dict(speakers), "cue_errors": cue_errors, "turns": len(turns),
        "topics": topics, "quotes": {"exact": len(claims) - len(missing_quotes), "total": len(claims),
                                      "failed_claim_ids": missing_quotes},
        "checks": {"checkable": len(checkable), "final": len(checks), "packs": routes,
                   "status": dict(Counter(c["status"] for c in checks)), "state_sources": state_sources,
                   "worker_failures": [c["id"] for c in checks
                                       if c["summary"] == check_message("unavailable", cfg.source_language)]},
        "translations": {"published_items": tx_count, "timed_items": len(latencies), **stats,
                         "p95_budget_s": P95_MAX_S, "usd_per_item": cost_per_item,
                         "usd_budget_per_item": MAX_USD_PER_ITEM, "pending": pending, "failed": failed,
                         "failed_events": sum(ev["type"] == "translation" and ev.get("status") == "failed" for ev in events),
                         "stale_applied": stale, "profile": profile},
        "spot_check": spot,
        "thresholds": {
            "distinct_speakers": len(expected_speakers) >= 2 and set(speakers) == expected_speakers and not cue_errors,
            "separate_topics": len(topics) >= 2, "quote_matches": bool(claims) and not missing_quotes,
            "translation_latency": p95 is not None and len(latencies) == tx_count and p95 <= P95_MAX_S,
            "translation_cost": cost_per_item is not None and cost_per_item <= MAX_USD_PER_ITEM,
            "translation_coverage": bool(applied) and not pending,
            "no_stale_translations": not any(stale[key] for key in ("live_prefixes", "shuffled_replays")),
            "pack_routing": bool(checks) and checkable == {c["claim_id"] for c in checks} == routes.keys()
                            and set(routes.values()) == {cfg.country},
            "state_sources_tagged": bool(final_state) and not untagged,
            "quote_companions": spot["labelled_companions"] > 0 and not spot["missing_companions"]
                                and not spot["quotes_overwritten"] and not spot["quotes_waiting_for_translation"]
                                and not spot["quotes_with_failed_translation"],
            "numbers_verified": bool(tx_count) and not spot["numeric_failures"],
        },
        "events": events,
    }


async def replay(cfg, meter, recorded=None):
    if recorded is None:
        pcm = subprocess.check_output(["ffmpeg", "-v", "error", "-i", str(cfg.video_path),
                                       "-vn", "-ac", "1", "-ar", str(RATE), "-f", "s16le", "-"])
        if not pcm:
            raise RuntimeError("The clip contains no PCM audio")
    quiet_gap = 6.0
    with closing(socket.socket()) as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
        os.environ.update(DESPATCH_PORT=str(port), DESPATCH_HUB=f"http://127.0.0.1:{port}/hub",
                          DESPATCH_TRANSLATE="1", DESPATCH_FACTCHECK="1" if recorded is None else "0", DESPATCH_GRAPH="0",
                          DESPATCH_ASR_DELAY="1.1", DESPATCH_PRECHECKED_FILE="")
        from despatch.live import server as live
        from despatch.factcheck import worker

        routes = {} if recorded is None else recorded["checks"]["packs"]
        published, latencies, model_attempts = {}, {}, {}
        subscribed_types = set(SUBSCRIBE_TYPES.split(","))
        check = worker.check_pack_claim
        translate = live.translator.translate_event
        call_model = live.translator._call_model
        publish = Hub.publish

        async def record_pack(client, mistral, claim, turn, report_sources, *, pack, session=None):
            routes[claim["id"]] = pack.code
            return await check(client, mistral, claim, turn, report_sources, pack=pack, session=session)

        async def record_translation(event, *args, **kwargs):
            item = ITEM.set(identity(event))
            try:
                return await translate(event, *args, **kwargs)
            finally:
                ITEM.reset(item)

        async def record_model(model, schema, system, payload, retry_hint=None):
            key = ITEM.get()
            start = time.monotonic()
            try:
                return await call_model(model, schema, system, payload, retry_hint)
            finally:
                model_attempts.setdefault(key, []).append({
                    "queue_s": start - published.get(key, start),
                    "call_s": time.monotonic() - start,
                    "system_chars": len(system),
                })

        def record_publish(hub, events):
            seqs = publish(hub, events)
            now = time.monotonic()
            for event in events:
                key = identity(event)
                if event["type"] == "translation":
                    if key in published and event.get("status") != "failed":
                        latencies[key] = now - published[key]
                elif event.get("source_hash"):
                    published[key] = now
            return seqs

        async def wait_for_translation():
            last_content_seq = max((seq for seq, event in enumerate(live.hub.events, 1)
                                    if event["type"] in subscribed_types), default=0)
            async with asyncio.timeout(150):
                await live.translator.drain(through_seq=last_content_seq)

        runner = uvicorn.Server(uvicorn.Config(live.api, log_level="warning", timeout_graceful_shutdown=3))
        with ExitStack() as patches:
            patches.enter_context(patch.object(Hub, "publish", record_publish))
            patches.enter_context(patch.object(worker, "check_pack_claim", record_pack))
            patches.enter_context(patch.object(live.translator, "translate_event", record_translation))
            patches.enter_context(patch.object(live.translator, "_call_model", record_model))
            running = asyncio.create_task(runner.serve(sockets=[listener]))
            try:
                await until(lambda: runner.started, 10)
                async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}") as client:
                    params = {"session": cfg.id}
                    sessions = (await client.get("/live/sessions")).raise_for_status().json()["sessions"]
                    if recorded is None and not any(s["id"] == cfg.id and s["available"] for s in sessions):
                        raise RuntimeError("Live server does not list the demo as available")
                    async with client.stream("GET", "/live/stream", params={**params, "lang": "en"}, timeout=None) as stream:
                        stream.raise_for_status()
                        subscribers = 3 if recorded is None else 2
                        await until(lambda: live.translator.viewer_count(cfg.id, "en") == 1
                                    and len(live.hub._subs) >= subscribers, 15)
                        # Keep draining the viewer's stream while the server publishes.
                        async def drain():
                            async for _ in stream.aiter_lines():
                                pass

                        viewer = asyncio.create_task(drain())
                        try:
                            if recorded is None:
                                await audio(port, cfg.id, pcm)
                                runtime = live.runtimes[cfg.id]
                                await until(lambda: not runtime.jobs, 150)
                                checkable = {c["id"] for c in live.fold(live.hub.events)["claims"].values() if c["checkable"]}
                                await until(lambda: checkable <= {e["claim_id"] for e in live.hub.events
                                                                    if e["type"] == "check" and e["final"]}, 150)
                                await wait_for_translation()
                            else:
                                # Preserve the native event order and burst boundaries. The capture has no wall-clock times.
                                batches = [list(group) for native, group in groupby(recorded["events"], lambda e: e["type"] != "translation")
                                           if native]
                                for index, batch in enumerate(batches):
                                    if index == len(batches) - 1:
                                        await asyncio.sleep(quiet_gap)
                                    (await client.post("/hub/events", json=batch)).raise_for_status()
                                    await wait_for_translation()
                            if viewer.done():
                                viewer.result()
                                raise RuntimeError("English SSE stream closed before the translator drained")
                            if not live.translator.viewer_count(cfg.id, "en"):
                                raise RuntimeError("English viewer disconnected before the translator drained")
                            native = (await client.get("/live/state", params=params)).raise_for_status().json()
                            english = (await client.get("/live/state", params={**params, "lang": "en"})).raise_for_status().json()
                            report = summarize(cfg, live, native, english, routes, latencies, model_attempts, meter)
                            if recorded is None:
                                report["audio_seconds"] = len(pcm) / (RATE * 2)
                            else:
                                report["quiet_gap_before_final_batch_s"] = quiet_gap
                                report["native_events_replayed"] = sum(map(len, batches))
                                report["events"] = [e for e in report["events"] if e["type"] == "translation"]
                            return report
                        finally:
                            viewer.cancel()
                            await asyncio.gather(viewer, return_exceptions=True)
            finally:
                for task in live.background:
                    task.cancel()
                await asyncio.gather(*live.background, return_exceptions=True)
                runner.should_exit = True
                await running
                if live.hub._log:
                    live.hub._log.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("language", choices=SESSIONS)
    parser.add_argument("--recorded-events", action="store_true",
                        help="Replay the saved native events through the hub, translator and viewer, without ASR or searches")
    args = parser.parse_args()
    cfg = SESSIONS[args.language]
    output = RESULTS / f"replay_{args.language}.json"
    recorded = json.loads(output.read_text()) if args.recorded_events else None
    if recorded is not None and not recorded.get("events"):
        parser.exit(2, f"No native events in {output}. Run a full audio replay first.\n")
    if recorded is None and not cfg.video_path.is_file():
        parser.exit(2, f"Missing {cfg.video_path}. Run scripts/lang_spike/fetch_clips.sh {args.language}.\n")
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    meter = Usage(limit=0.08 if recorded is not None else 2.0)
    try:
        with meter.record():
            report = asyncio.run(replay(cfg, meter, recorded))
    except Exception as error:
        logging.getLogger(__name__).exception("Replay stopped before completion")
        report = {"session": cfg.id, "error": type(error).__name__, "thresholds": {"replay_completed": False}}
    report["spend"] = meter.report()
    RESULTS.mkdir(exist_ok=True)
    if recorded is not None:
        recorded["recorded_events_replay"] = report
    output.write_text(json.dumps(recorded if recorded is not None else report, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps({k: v for k, v in report.items() if k != "events"}, ensure_ascii=False, indent=2))
    return 0 if all(report["thresholds"].values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
