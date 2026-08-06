# -*- coding: utf-8 -*-
"""One-shot import of characters/ and rooms/ file stores into Postgres."""
from __future__ import annotations

import json
from pathlib import Path

import db_pg

ROOT = Path(__file__).resolve().parent
CHARACTERS_DIR = ROOT / "characters"
ROOMS_DIR = ROOT / "rooms"
META_KEY = "files_migrated"


def already_migrated() -> bool:
    with db_pg.connect() as conn:
        row = conn.execute(
            "SELECT value FROM app_meta WHERE key=%s", (META_KEY,)
        ).fetchone()
        return bool(row and row["value"] == "1")


def mark_migrated() -> None:
    with db_pg.connect() as conn:
        conn.execute(
            """
            INSERT INTO app_meta (key, value) VALUES (%s, '1')
            ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value
            """,
            (META_KEY,),
        )
        conn.commit()


def migrate_files_to_user(user_id: str) -> dict:
    """Import disk characters/rooms for user_id. Idempotent via app_meta flag."""
    if already_migrated():
        return {"ok": True, "skipped": True, "characters": 0, "rooms": 0}

    chars = 0
    rooms = 0
    with db_pg.connect() as conn:
        if CHARACTERS_DIR.exists():
            for d in sorted(CHARACTERS_DIR.iterdir()):
                if not d.is_dir():
                    continue
                meta_path = d / "meta.json"
                if not meta_path.exists():
                    continue
                try:
                    meta = json.loads(meta_path.read_text(encoding="utf-8"))
                except (ValueError, OSError):
                    continue
                slug = meta.get("slug") or d.name
                name = meta.get("name") or slug
                md_file = meta.get("mdFile")
                created = meta.get("created")
                row = conn.execute(
                    """
                    INSERT INTO characters (user_id, slug, name, md_file, created_at)
                    VALUES (%s, %s, %s, %s, COALESCE(%s::timestamptz, now()))
                    ON CONFLICT (user_id, slug) DO UPDATE
                      SET name = EXCLUDED.name,
                          md_file = COALESCE(EXCLUDED.md_file, characters.md_file)
                    RETURNING id
                    """,
                    (user_id, slug, name, md_file, created if created and created != "seed" else None),
                ).fetchone()
                char_id = row["id"]
                chars += 1
                for doc_type in ("lore", "sheet"):
                    doc_path = d / f"{doc_type}.json"
                    if not doc_path.exists():
                        continue
                    try:
                        data = json.loads(doc_path.read_text(encoding="utf-8"))
                    except (ValueError, OSError):
                        continue
                    conn.execute(
                        """
                        INSERT INTO character_docs (character_id, doc_type, data)
                        VALUES (%s, %s, %s)
                        ON CONFLICT (character_id, doc_type) DO UPDATE
                          SET data = EXCLUDED.data, updated_at = now()
                        """,
                        (char_id, doc_type, db_pg.jsonb(data)),
                    )

        if ROOMS_DIR.exists():
            for d in sorted(ROOMS_DIR.iterdir()):
                if not d.is_dir():
                    continue
                meta_path = d / "meta.json"
                if not meta_path.exists():
                    continue
                try:
                    meta = json.loads(meta_path.read_text(encoding="utf-8"))
                except (ValueError, OSError):
                    continue
                slug = meta.get("slug") or d.name
                name = meta.get("name") or slug
                created = meta.get("created")
                conn.execute(
                    """
                    INSERT INTO rooms (user_id, slug, name, created_at)
                    VALUES (%s, %s, %s, COALESCE(%s::timestamptz, now()))
                    ON CONFLICT (user_id, slug) DO UPDATE SET name = EXCLUDED.name
                    """,
                    (user_id, slug, name, created if created else None),
                )
                rooms += 1

        conn.execute(
            """
            INSERT INTO app_meta (key, value) VALUES (%s, '1')
            ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value
            """,
            (META_KEY,),
        )
        conn.commit()

    return {"ok": True, "skipped": False, "characters": chars, "rooms": rooms}
