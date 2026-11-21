#!/usr/bin/env python3
"""Descarga sesiones (sittings) del Hansard del Parlamento del Reino Unido.

Usa la API oficial y gratuita: https://hansard-api.parliament.uk

Ejemplos:
  python3 download_hansard.py --house Commons --from 2026-11-01 --to 2026-11-21 --pdf
  python3 download_hansard.py --house both --year 2026 --month 10
  python3 download_hansard.py --house Lords --from 2026-01-01 --to 2026-01-31 --format xml
"""
import argparse
import base64
import json
import os
import re
import sys
import time
import urllib.parse
import urllib.request

API = "https://hansard-api.parliament.uk"


def get(url, params=None, retries=3):
    if params:
        url = f"{url}?{urllib.parse.urlencode(params)}"
    for attempt in range(retries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "hansard-downloader/1.0"})
            with urllib.request.urlopen(req, timeout=30) as r:
                return r.read()
        except urllib.error.HTTPError as e:
            if e.code < 500 and e.code != 429:
                raise  # 4xx (salvo 429): no tiene sentido reintentar
            if attempt == retries - 1:
                raise
            time.sleep(1.5 * (attempt + 1))
        except Exception:
            if attempt == retries - 1:
                raise
            time.sleep(1.5 * (attempt + 1))
    return None


def get_json(path, params=None):
    return json.loads(get(f"{API}{path}", params).decode("utf-8"))


def slugify(s, maxlen=60):
    s = re.sub(r"[^A-Za-z0-9]+", "_", s or "").strip("_")
    return (s[:maxlen] or "section")


def month_range(y1, m1, y2, m2):
    out, y, m = [], y1, m1
    while (y, m) <= (y2, m2):
        out.append((y, m))
        m += 1
        if m == 13:
            y, m = y + 1, 1
    return out


def sitting_dates(house, months):
    dates = []
    for (y, m) in months:
        cal = get_json("/overview/calendar.json", {"year": y, "month": m, "house": house})
        for item in cal or []:
            d = item["ItemDate"][:10]
            if d not in dates:
                dates.append(d)
    return sorted(dates)


def collect_nodes(tree, path=()):
    """Aplana el árbol de secciones -> [(extId, ruta de títulos)]"""
    nodes = []

    def walk(n, p):
        if isinstance(n, list):
            for c in n:
                walk(c, p)
            return
        ext = n.get("ExternalId")
        title = n.get("Title") or ""
        here = p + ((title,) if title else ())
        if ext:
            nodes.append((ext, here))
        for c in n.get("SectionTreeItems") or []:
            walk(c, here)

    walk(tree, path)
    return nodes


def download_day(house, date, out_root, fmt, want_pdf):
    day_dir = os.path.join(out_root, house, date)
    os.makedirs(day_dir, exist_ok=True)

    sections = get_json("/overview/sectionsforday.json", {"date": date, "house": house}) or []
    index = {"house": house, "date": date, "sections": {}}
    n_files = 0

    for section in sections:
        tree = get_json("/overview/sectiontrees.json", {"section": section, "date": date, "house": house})
        if not tree:
            continue
        nodes = collect_nodes(tree)
        index["sections"][section] = [
            {"extId": ext, "title": " > ".join(path)} for ext, path in nodes
        ]
        for i, (ext, path) in enumerate(nodes):
            fname = f"{i:03d}_{slugify(path[-1] if path else section)}.{fmt}"
            fpath = os.path.join(day_dir, fname)
            if os.path.exists(fpath):
                n_files += 1
                continue
            try:
                raw = get(f"{API}/debates/debate/{ext}.{fmt}")
            except Exception as e:
                print(f"    [aviso] {ext} ({path[-1] if path else section}) omitido: {e}")
                raw = None
            if raw:
                with open(fpath, "wb") as f:
                    f.write(raw)
                n_files += 1
            time.sleep(0.15)

    with open(os.path.join(day_dir, "_index.json"), "w") as f:
        json.dump(index, f, ensure_ascii=False, indent=2)

    if want_pdf:
        pdfs = get_json("/overview/pdfsforday.json", {"date": date, "house": house}) or []
        whole = next((p for p in pdfs if not p.get("IsDebateSectionPdf")), None)
        if whole:
            pdf = get_json("/pdfs/pdf.json", {"date": date, "house": house})
            data = pdf.get("Data")
            if data:
                with open(os.path.join(day_dir, "sesion_completa.pdf"), "wb") as f:
                    f.write(base64.b64decode(data))
    return n_files


def main():
    ap = argparse.ArgumentParser(description="Descarga sesiones del Hansard (UK Parliament)")
    ap.add_argument("--house", choices=["Commons", "Lords", "both"], default="Commons")
    ap.add_argument("--from", dest="date_from", help="fecha inicial YYYY-MM-DD")
    ap.add_argument("--to", dest="date_to", help="fecha final YYYY-MM-DD")
    ap.add_argument("--year", type=int, help="año (atajo junto con --month)")
    ap.add_argument("--month", type=int, help="mes (1-12) con --year")
    ap.add_argument("--format", choices=["json", "xml"], default="json")
    ap.add_argument("--pdf", action="store_true", help="descargar también el PDF oficial del día")
    ap.add_argument("--out", default=os.path.expanduser("~/hansard-uk/data"))
    args = ap.parse_args()

    today = time.strftime("%Y-%m-%d")
    d_from = args.date_from or (f"{args.year}-{args.month:02d}-01" if args.year and args.month else None)
    d_to = args.date_to or today
    if not d_from:
        ap.error("indica --from/--to o --year/--month")

    y1, m1 = int(d_from[:4]), int(d_from[5:7])
    y2, m2 = int(d_to[:4]), int(d_to[5:7])
    months = month_range(y1, m1, y2, m2)

    houses = ["Commons", "Lords"] if args.house == "both" else [args.house]
    total_days, total_files = 0, 0
    for house in houses:
        dates = sitting_dates(house, months)
        dates = [d for d in dates if d_from <= d <= d_to]
        print(f"[{house}] {len(dates)} días de sesión entre {d_from} y {d_to}: {', '.join(dates)}")
        for d in dates:
            n = download_day(house, d, args.out, args.format, args.pdf)
            total_days += 1
            total_files += n
            print(f"  {d}: {n} secciones descargadas -> {os.path.join(args.out, house, d)}")
            time.sleep(0.3)

    print(f"\nListo: {total_days} sesiones, {total_files} archivos en {args.out}")


if __name__ == "__main__":
    sys.exit(main())
