"""Bloque 2 · Análisis: cada intervención (`turn`) -> ideas (`claim`) con contexto, y la capa de
análisis por sesión: pregunta -> respuesta (D1), compromisos (D5), interrupciones (D4), capítulos (D7)."""

from .analyst import SessionAnalyst
from .analyzer import TurnAnalyzer, analyse_turns, should_analyse
from .chapters import ChapterTracker
from .commitments import CommitmentTracker
from .house import HouseContext, house_context, house_context_for, language_name
from .interjections import InterjectionDetector
from .models import Claim, ClaimRetract, ContextNote, Event
from .qa import QATracker, quality_of

__all__ = ["TurnAnalyzer", "analyse_turns", "should_analyse", "Claim", "ClaimRetract", "ContextNote", "Event",
           "SessionAnalyst", "QATracker", "quality_of", "CommitmentTracker", "InterjectionDetector",
           "ChapterTracker", "HouseContext", "house_context", "house_context_for", "language_name"]
