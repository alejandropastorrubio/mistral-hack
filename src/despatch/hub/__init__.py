"""Hub de eventos de Despatch (README §2). Versión mínima para conectar los bloques en directo."""

from .app import create_app
from .client import HubClient
from .store import Hub

__all__ = ["Hub", "HubClient", "create_app"]
