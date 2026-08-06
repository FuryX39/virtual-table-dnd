# -*- coding: utf-8 -*-
"""PostgreSQL helpers for the D&D site."""
from __future__ import annotations

import os
import time
from contextlib import contextmanager
from pathlib import Path

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

ROOT = Path(__file__).resolve().parent
SCHEMA_PATH = ROOT / "db" / "schema.sql"

_DEFAULT_URL = "postgresql://dnd:dnd_dev_password@127.0.0.1:5432/dnd"


def database_url() -> str:
    return (os.environ.get("DATABASE_URL") or _DEFAULT_URL).strip()


def wait_for_db(timeout: float = 60.0) -> None:
    """Block until Postgres accepts connections (compose startup)."""
    url = database_url()
    deadline = time.time() + timeout
    last_err = None
    while time.time() < deadline:
        try:
            with psycopg.connect(url, connect_timeout=3) as conn:
                conn.execute("SELECT 1")
            return
        except Exception as e:  # noqa: BLE001 — wait loop
            last_err = e
            time.sleep(1.0)
    raise RuntimeError(f"PostgreSQL недоступен ({url}): {last_err}")


def ensure_schema() -> None:
    """Apply schema.sql if tables are missing (safe to re-run)."""
    sql = SCHEMA_PATH.read_text(encoding="utf-8")
    # psycopg executes one statement at a time.
    statements = []
    buf = []
    for line in sql.splitlines():
        stripped = line.strip()
        if stripped.startswith("--"):
            continue
        buf.append(line)
        if stripped.endswith(";"):
            stmt = "\n".join(buf).strip()
            if stmt:
                statements.append(stmt)
            buf = []
    tail = "\n".join(buf).strip()
    if tail:
        statements.append(tail)

    with connect() as conn:
        for stmt in statements:
            conn.execute(stmt)
        # Existing DBs keep the old CHECK; widen it for sheet_dnd without wiping rows.
        conn.execute(
            "ALTER TABLE character_docs DROP CONSTRAINT IF EXISTS character_docs_doc_type_check"
        )
        conn.execute(
            """
            DO $$
            BEGIN
              IF NOT EXISTS (
                SELECT 1 FROM pg_constraint
                WHERE conname = 'character_docs_doc_type_check'
              ) THEN
                ALTER TABLE character_docs
                  ADD CONSTRAINT character_docs_doc_type_check
                  CHECK (doc_type IN ('lore', 'sheet', 'sheet_dnd'));
              END IF;
            END $$;
            """
        )
        conn.commit()


@contextmanager
def connect():
    conn = psycopg.connect(database_url(), row_factory=dict_row)
    try:
        yield conn
    finally:
        conn.close()


def jsonb(value):
    return Jsonb(value)
