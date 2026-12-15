import sqlite3
from pathlib import Path

SCHEMA = Path(__file__).parent / "schema.sql"


def new_db(path=":memory:"):
    """Open a database. A new or in-memory one gets the tables from schema.sql.
    An existing file that already has the tables is opened as it is, with its data kept."""
    conn = sqlite3.connect(path)
    conn.execute("PRAGMA foreign_keys = ON")
    exists = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='customers'").fetchone()
    if not exists:
        conn.executescript(SCHEMA.read_text())
    return conn

