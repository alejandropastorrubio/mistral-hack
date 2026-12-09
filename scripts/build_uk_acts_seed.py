"""Build the bundled UK Act/SI seed table (`src/despatch/factcheck/statute/uk_acts.json`) from legislation.gov.uk.

Every title in `scripts/data/uk_acts_titles.txt` is resolved through the confirmed title feed
(`/{type}/{year}/data.feed?title=`), accepting only an exact, unique normalised title match. Unresolved titles are
printed and left out: the table never contains a guessed number. Requests use the statute connector's own UA,
byte caps and redirect rules, a small concurrency and a pause between requests.

Acts before 1963 are cited by regnal year on legislation.gov.uk (`/ukpga/Geo5/1-2/13`), which the connector's
`/{type}/{year}/{number}` paths cannot address, so they are not listed.

Usage (network; maintainers only, never in CI):
    uv run --no-sync python scripts/build_uk_acts_seed.py [--limit N] [--only-missing]

`--only-missing` keeps the current table and resolves only the listed titles it lacks (after a transient failure).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import sys
from datetime import date
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from despatch.factcheck.statute import http as statute_http  # noqa: E402
from despatch.factcheck.statute.uk_legislation import find_by_title  # noqa: E402

TITLES = ROOT / "scripts/data/uk_acts_titles.txt"
OUT = ROOT / "src/despatch/factcheck/statute/uk_acts.json"
MAX_BYTES = 40 * 1024
# General interpretation sections verified against the 2024-06-01 CLML headings.
# The connector checks the heading again on the date requested by each claim.
INTERPRETATION = {"ukpga/1998/42": "21", "ukpga/2000/36": "84", "ukpga/2010/15": "212"}
# The section on commencement of each Act (HRA 1998 s. 22 "Short title, commencement, application and extent",
# FOIA 2000 s. 87 "Commencement", Equality Act 2010 s. 216 "Commencement"). The second reader reads one only as
# neighbouring context, and only when its heading on the sitting date still names commencement.
COMMENCEMENT = {"ukpga/1998/42": "22", "ukpga/2000/36": "87", "ukpga/2010/15": "216"}


def parse_titles(path: Path) -> list[tuple[str, str, int]]:
    found = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        match = re.search(r"\b(Act|Regulations|Order|Rules)\s+(\d{4})$", line)
        if not match:
            print(f"skip (no year/kind): {line}", file=sys.stderr)
            continue
        found.append((line, "ukpga" if match.group(1) == "Act" else "uksi", int(match.group(2))))
    return found


async def resolve(client: httpx.AsyncClient, slots: asyncio.Semaphore, title: str, doc_type: str, year: int):
    async with slots:
        hit = None
        for attempt in range(3):
            # A maintainer run is not the claim path: a transient failure must not leave the shared breaker open
            # and silently drop every later title.
            statute_http.BREAKERS.clear()
            try:
                hit = await find_by_title(client, doc_type, year, title, timeout=25.0)
            except Exception as error:  # noqa: BLE001 - report and continue
                print(f"error {type(error).__name__}: {title}", file=sys.stderr)
            if hit is not None:
                break
            await asyncio.sleep(2 * (attempt + 1))
        await asyncio.sleep(0.4)
        return title, doc_type, year, hit


def current_entries() -> list[list]:
    try:
        return json.loads(OUT.read_text(encoding="utf-8"))["entries"]
    except (OSError, ValueError, KeyError):
        return []


async def main(limit: int | None, only_missing: bool = False) -> int:
    titles = parse_titles(TITLES)[:limit]
    listed = {title for title, _, _ in titles}
    kept = [row for row in current_entries() if row[0] in listed] if only_missing else []
    have = {row[0] for row in kept}
    titles = [item for item in titles if item[0] not in have]
    slots = asyncio.Semaphore(2)
    async with httpx.AsyncClient() as client:
        results = await asyncio.gather(*(resolve(client, slots, *item) for item in titles))
    entries, missing = list(kept), []
    for title, doc_type, year, hit in results:
        if hit is None:
            missing.append(title)
            continue
        entries.append([title, hit.doc_type, hit.year, hit.number])
    entries.sort(key=lambda row: (row[0].casefold(), row[2]))
    included = {f"{kind}/{year}/{number}" for _, kind, year, number in entries}
    payload = {"version": date.today().isoformat(), "source": "legislation.gov.uk title feed, exact unique match",
               "interpretation": {key: section for key, section in INTERPRETATION.items() if key in included},
               "commencement": {key: section for key, section in COMMENCEMENT.items() if key in included},
               "fields": ["title", "type", "year", "number"], "entries": entries}
    text = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).replace("],[", "],\n[")
    if len(text.encode("utf-8")) > MAX_BYTES:
        print("seed table exceeds 40 KB", file=sys.stderr)
        return 1
    OUT.write_text(text + "\n", encoding="utf-8")
    print(f"resolved {len(entries) - len(kept)}/{len(titles)} (table {len(entries)}); unresolved: {len(missing)}")
    for title in missing:
        print(f"  unresolved: {title}")
    return 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--limit", type=int, default=None)
    parser.add_argument("--only-missing", action="store_true")
    arguments = parser.parse_args()
    raise SystemExit(asyncio.run(main(arguments.limit, arguments.only_missing)))
