from __future__ import annotations
import os, sqlite3
from pathlib import Path

def default_state_db_path() -> Path:
    from hermes_constants import get_hermes_home
    home = get_hermes_home()
    home.mkdir(parents=True, exist_ok=True)
    return home/'state.db'

def connect(path: str | os.PathLike | None = None) -> sqlite3.Connection:
    p = Path(path) if path else default_state_db_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(p), timeout=30, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute('PRAGMA foreign_keys=ON')
    conn.execute('PRAGMA busy_timeout=30000')
    try: conn.execute('PRAGMA journal_mode=WAL')
    except sqlite3.DatabaseError: pass
    from .state_schema import ensure_ar_schema
    try:
        ensure_ar_schema(conn)
    except Exception:
        conn.close()
        raise
    return conn
