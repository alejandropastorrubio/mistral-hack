"""A Postgres for tests: `DESPATCH_TEST_DATABASE_URL` if set, else an embedded Postgres 16 (`pgserver`,
`uv sync --group pgtest`), else None (the Postgres tests are skipped and say why).

Each call to `fresh_database()` returns the URL of a new, empty database on that server.
"""

from __future__ import annotations

import atexit
import os
import tempfile
import uuid

_server = None
_base: str | None = None
WHY_NOT = ""


def server_url() -> str | None:
    global _server, _base, WHY_NOT
    if _base:
        return _base
    if os.getenv("DESPATCH_TEST_DATABASE_URL"):
        _base = os.environ["DESPATCH_TEST_DATABASE_URL"]
        return _base
    try:
        import pgserver
        import psycopg  # noqa: F401
    except ImportError:
        WHY_NOT = "no DESPATCH_TEST_DATABASE_URL and pgserver/psycopg not installed (uv sync --group pgtest)"
        return None
    folder = tempfile.mkdtemp(prefix="despatch-pg-")
    _server = pgserver.get_server(folder, cleanup_mode="delete")
    atexit.register(_server.cleanup)
    _base = _server.get_uri()
    return _base


def fresh_database() -> str | None:
    base = server_url()
    if not base:
        return None
    import psycopg
    from psycopg.conninfo import conninfo_to_dict, make_conninfo
    name = "t_" + uuid.uuid4().hex[:12]
    with psycopg.connect(base, autocommit=True) as conn:
        conn.execute(f"CREATE DATABASE {name}")
    return make_conninfo(**{**conninfo_to_dict(base), "dbname": name})
