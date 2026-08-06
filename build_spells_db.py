# -*- coding: utf-8 -*-
"""Build data/spells.db SQLite from data/spells.json"""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path

ROOT = Path(__file__).resolve().parent
JSON_PATH = ROOT / "data" / "spells.json"
DB_PATH = ROOT / "data" / "spells.db"


def main():
    data = json.loads(JSON_PATH.read_text(encoding="utf-8"))
    spells = data["spells"]
    filters = data.get("filters") or {}

    # Remove only SQLite db files — never touch markdown or other project files.
    for suffix in ("", "-wal", "-shm", "-journal"):
        p = Path(str(DB_PATH) + suffix) if suffix else DB_PATH
        if p.exists() and p.is_file():
            p.unlink()
            print(f"removed {p.name}")

    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.executescript(
        """
        PRAGMA journal_mode=WAL;
        PRAGMA synchronous=NORMAL;

        CREATE TABLE meta (
          key TEXT PRIMARY KEY,
          value TEXT NOT NULL
        );

        CREATE TABLE spells (
          id TEXT PRIMARY KEY,
          title TEXT NOT NULL,
          title_en TEXT,
          link TEXT,
          level INTEGER NOT NULL,
          level_label TEXT,
          school TEXT,
          level_school TEXT,
          casting_time TEXT,
          range TEXT,
          components TEXT,
          duration TEXT,
          subclasses TEXT,
          source TEXT,
          concentration INTEGER NOT NULL DEFAULT 0,
          ritual INTEGER NOT NULL DEFAULT 0,
          has_v INTEGER NOT NULL DEFAULT 0,
          has_s INTEGER NOT NULL DEFAULT 0,
          has_m INTEGER NOT NULL DEFAULT 0,
          cast_bucket TEXT,
          description_html TEXT,
          description_text TEXT,
          search TEXT
        );

        CREATE TABLE spell_classes (
          spell_id TEXT NOT NULL,
          class_name TEXT NOT NULL,
          PRIMARY KEY (spell_id, class_name),
          FOREIGN KEY (spell_id) REFERENCES spells(id)
        );

        CREATE TABLE spell_sources (
          spell_id TEXT NOT NULL,
          source_name TEXT NOT NULL,
          PRIMARY KEY (spell_id, source_name),
          FOREIGN KEY (spell_id) REFERENCES spells(id)
        );

        CREATE INDEX idx_spells_level ON spells(level);
        CREATE INDEX idx_spells_school ON spells(school);
        CREATE INDEX idx_spells_cast ON spells(cast_bucket);
        CREATE INDEX idx_spells_conc ON spells(concentration);
        CREATE INDEX idx_spells_ritual ON spells(ritual);
        CREATE INDEX idx_classes_name ON spell_classes(class_name);
        CREATE INDEX idx_sources_name ON spell_sources(source_name);
        """
    )

    cur.execute(
        "INSERT INTO meta(key, value) VALUES (?, ?)",
        ("info", json.dumps(data.get("meta") or {}, ensure_ascii=False)),
    )
    cur.execute(
        "INSERT INTO meta(key, value) VALUES (?, ?)",
        ("filters", json.dumps(filters, ensure_ascii=False)),
    )

    spell_rows = []
    class_rows = []
    source_rows = []

    for s in spells:
        spell_rows.append(
            (
                s["id"],
                s.get("title") or "",
                s.get("titleEn") or "",
                s.get("link") or "",
                int(s.get("level") or 0),
                s.get("levelLabel") or "",
                s.get("school") or "",
                s.get("levelSchool") or "",
                s.get("castingTime") or "",
                s.get("range") or "",
                s.get("components") or "",
                s.get("duration") or "",
                s.get("subclasses") or "",
                s.get("source") or "",
                1 if s.get("concentration") else 0,
                1 if s.get("ritual") else 0,
                1 if s.get("hasV") else 0,
                1 if s.get("hasS") else 0,
                1 if s.get("hasM") else 0,
                s.get("castBucket") or "",
                s.get("descriptionHtml") or "",
                s.get("descriptionText") or "",
                s.get("search") or "",
            )
        )
        for c in s.get("classes") or []:
            class_rows.append((s["id"], c))
        sources = s.get("sources") or ([] if not s.get("source") else [s["source"]])
        for src in sources:
            if src:
                source_rows.append((s["id"], src))

    cur.executemany(
        """
        INSERT INTO spells (
          id, title, title_en, link, level, level_label, school, level_school,
          casting_time, range, components, duration, subclasses, source,
          concentration, ritual, has_v, has_s, has_m, cast_bucket,
          description_html, description_text, search
        ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
        """,
        spell_rows,
    )
    cur.executemany("INSERT OR IGNORE INTO spell_classes(spell_id, class_name) VALUES (?, ?)", class_rows)
    cur.executemany("INSERT OR IGNORE INTO spell_sources(spell_id, source_name) VALUES (?, ?)", source_rows)

    # FTS for fast search
    cur.executescript(
        """
        CREATE VIRTUAL TABLE spells_fts USING fts5(
          id UNINDEXED,
          title,
          title_en,
          school,
          search,
          content='spells',
          content_rowid='rowid'
        );
        INSERT INTO spells_fts(rowid, id, title, title_en, school, search)
          SELECT rowid, id, title, title_en, school, search FROM spells;
        """
    )

    conn.commit()
    conn.close()
    print(f"Wrote {DB_PATH} with {len(spell_rows)} spells")


if __name__ == "__main__":
    main()
