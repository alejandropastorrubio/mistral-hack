"""Primary sources for the Spanish electoral debate. Thin re-export shim over packs.es."""

from .packs import publication_date
from .packs.es import DOCUMENTS, PUBLISHERS, documents

__all__ = ["DOCUMENTS", "PUBLISHERS", "documents", "publication_date"]
