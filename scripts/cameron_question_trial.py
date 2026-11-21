"""Exercise question discovery on selected windows of the Cameron recording at normal speed."""
import argparse
import asyncio
import json

import httpx

from despatch.hub.push_audio import push
from despatch.hub.sessions import EUROPEAN_COUNCIL


async def run(url: str):
    session = EUROPEAN_COUNCIL.id
    async with httpx.AsyncClient(base_url=url, timeout=30) as client:
        async def state():
            response = await client.get("/hub/state", params={"session": session})
            response.raise_for_status()
            return response.json()

        initial = await state()
        if initial["turns"] or initial["question"] or (initial["status"] or {}).get("listening"):
            raise SystemExit("Use a fresh local server for this trial.")
        for start, end in ((0, 96), (688, 748), (2179.5, 2236.4), (2405.5, 2426)):
            await push(url, session, start, end, 1)
        for _ in range(90):
            snapshot = await state()
            read = {item["turn_id"] for item in snapshot["insights"] if "position" in item}
            needed = {t["id"] for t in snapshot["turns"] if t["side"] != "chair"}
            analysed = {i["turn_id"] for i in snapshot["insights"] if i.get("analysis") in {"done", "failed"}}
            if snapshot["question"] and needed <= read and needed <= analysed:
                break
            await asyncio.sleep(1)
        else:
            raise SystemExit("The reader did not finish all sampled turns.")
        by_id = {i["turn_id"]: i for i in snapshot["insights"]}
        for speaker, expected in (("Sir William Cash", "against"), ("Boris Johnson", "not_stated")):
            readings = [by_id[t["id"]] for t in snapshot["turns"] if t["speaker"] == speaker]
            if not any(i.get("position") == expected for i in readings):
                raise SystemExit(f"Unexpected reading for {speaker}: {readings}")
        path = EUROPEAN_COUNCIL.video_path.with_name(f"{session}-trial.json")
        path.write_text(json.dumps(snapshot, ensure_ascii=False))
        print(f"{url}/?session={session}&trial=1")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="http://127.0.0.1:8080")
    asyncio.run(run(parser.parse_args().url))
