"""Briefing de sesión: hechos del día que el modelo puede no conocer.

Los modelos tienen fecha de corte. Sin esto, el LLM no sabe que Andy Burnham es
PM ni quién es "this Chief Whip", y el contexto que añade puede ser falso.

Un fichero por sesión en `briefings/<session>.md` (texto libre, va tal cual al
prompt). Editadlo antes de cada sesión: gabinete, shadow cabinet y hechos
recientes que puedan salir. También se puede pasar uno con --briefing.
"""

from pathlib import Path

BRIEFINGS_DIR = Path(__file__).parent / "briefings"


def briefing_for(session: str) -> str:
    path = BRIEFINGS_DIR / f"{session}.md"
    return path.read_text().strip() if path.exists() else ""
