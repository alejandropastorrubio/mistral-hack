"""Memory across sittings (G1–G5, D6): search, chat with citations, MP profiles, consistency with
a speaker's own record, and evasion rates over time.

    events in the hub log ──records.py──► documents (turn, claim, Q→A, commitment) per sitting
                          ──index.py────► SQLite FTS5 (+ mistral-embed vectors cached on disk)
    search / chat / profile / record / evasion read the index (api.py mounts them under /live/)

Events are read only through the hub store's public API (`sources.HubSource`), so the index works
whichever backend keeps the event log. The index itself sits behind `index.Backend`: SQLite FTS5
now, Postgres (tsvector + pgvector) later without touching the callers.
"""

from .index import Filters, SqliteIndex
from .records import Doc, sitting_docs

__all__ = ["Doc", "Filters", "SqliteIndex", "sitting_docs"]
