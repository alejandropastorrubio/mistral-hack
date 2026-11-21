import argparse
import json
import time
import urllib.request


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("fixture")
    parser.add_argument("--hub", default="http://127.0.0.1:8000")
    parser.add_argument("--speed", type=float, default=1)
    args = parser.parse_args()
    if args.speed <= 0:
        parser.error("--speed must be positive")
    with open(args.fixture, encoding="utf-8") as fixture:
        events = [json.loads(line) for line in fixture if line.strip()]
    start = time.monotonic()
    first = None
    for event in events:
        timestamp = event.get("t_audio", event.get("t_start", 0))
        if first is None:
            first = timestamp
        time.sleep(max(0, start + (timestamp - first) / args.speed - time.monotonic()))
        request = urllib.request.Request(args.hub.rstrip("/") + "/events", json.dumps(event).encode(), {"Content-Type": "application/json"})
        with urllib.request.urlopen(request) as response:
            print(event.get("id", event["type"]), response.status, flush=True)


if __name__ == "__main__":
    main()
