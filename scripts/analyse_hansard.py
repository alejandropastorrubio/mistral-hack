"""Analiza los extractos de un visor Hansard y genera un informe navegable."""

import argparse
import asyncio
import json
from collections import defaultdict
from html import escape
from pathlib import Path

from dotenv import load_dotenv

from despatch.analysis import analyse_turns


def load_turns(path):
    transcript = json.loads(path.read_text())
    session = transcript["clipFromUTC"][:10] + "-" + path.parent.name
    turns = []
    for index, item in enumerate(transcript["items"]):
        # Hansard proporciona una marca de inicio, sin duración fiable por turno.
        turns.append({
            "type": "turn", "id": f"t_{index:04d}", "session": session,
            "speaker": item["speaker"], "text": item["text"], "pass": 2,
            "party": None, "member_id": None, "name_source": "unknown",
            "t_start": item["t"], "t_end": item["t"],
        })
    return sorted(turns, key=lambda turn: turn["t_start"])


def write_report(directory, turns, claims):
    directory.mkdir(parents=True, exist_ok=True)
    for name, rows in [("turns", turns), ("claims", claims)]:
        (directory / f"{name}.jsonl").write_text(
            "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows)
        )
    by_turn = defaultdict(list)
    topics = defaultdict(list)
    for claim in claims:
        by_turn[claim["turn_id"]].append(claim)
        topics[claim["topic"]].append(claim)
    title = escape(turns[0]["session"])
    parts = [f"""<!doctype html><html lang="es"><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>{title} · Despatch</title>
<style>body{{max-width:58rem;margin:auto;padding:2rem;font:17px/1.55 system-ui;color:#182b35}}
h1,h2{{line-height:1.2}}article{{border-top:1px solid #aaa;padding:1rem 0}}
blockquote{{border-left:3px solid #327765;margin:.6rem 0;padding-left:1rem}}
a{{color:#165f50}}summary{{cursor:pointer}}section{{padding:.4rem 0}}</style>
<h1>Despatch · {title}</h1><p>{len(turns)} extractos de Hansard · {len(claims)} argumentos de Mistral.
Los tiempos corresponden al inicio del extracto. Las afirmaciones están pendientes de verificación externa.</p>
<h2>Temas</h2>"""]
    for topic, group in topics.items():
        links = [f'<a href="#{c["id"]}">{escape(c["speaker"])}</a>' for c in group]
        parts.append(f'<p><strong>{escape(topic)}</strong> · {" · ".join(links)}</p>')
    for turn in turns:
        t = int(turn["t_start"])
        parts.append(f'<article id="{turn["id"]}"><h2>{t//60}:{t%60:02} · {escape(turn["speaker"])}</h2>'
                     f'<details><summary>Leer extracto de Hansard</summary><p>{escape(turn["text"])}</p></details>')
        for c in by_turn[turn["id"]]:
            parts.append(f'<section id="{c["id"]}"><h3>{escape(c["topic"])} · {escape(c["stance"])}</h3>'
                         f'<p>{escape(c["argument"])}</p>')
            if c["quote"]:
                parts.append(f'<blockquote lang="en">{escape(c["quote"])}</blockquote>')
            for note in c["context"]:
                parts.append(f'<p><b>{escape(note["term"])}</b> · {escape(note["explanation"])}</p>')
            if c["responds_to_turn"]:
                parts.append(f'<a href="#{c["responds_to_turn"]}">Ver turno al que responde</a>')
            parts.append('</section>')
        if not by_turn[turn["id"]]:
            parts.append('<p>Sin argumentos extraídos.</p>')
        parts.append('</article>')
    (directory / "index.html").write_text("\n".join(parts) + "</html>")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("transcript", type=Path)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    load_dotenv(Path.cwd() / ".env")
    turns = load_turns(args.transcript)
    if not turns:
        parser.error("El transcript no contiene intervenciones")
    out = args.out or Path("_local/analysis") / turns[0]["session"]
    claims = asyncio.run(analyse_turns(turns, concurrency=3, lang="Spanish"))
    write_report(out, turns, [claim.model_dump() for claim in claims])
    print(f"{len(turns)} turnos, {len(claims)} argumentos → {out / 'index.html'}")


if __name__ == "__main__":
    main()
