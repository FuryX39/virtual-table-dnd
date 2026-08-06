# -*- coding: utf-8 -*-
"""Export static JSON index + per-spell detail files from spells.db (no deletions of unrelated files)."""
from __future__ import annotations

import json
import re
import sqlite3
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DB_PATH = ROOT / "data" / "spells.db"
INDEX_PATH = ROOT / "data" / "spells-index.json"
DETAILS_DIR = ROOT / "data" / "spell-details"


def normalize_class(name: str) -> str:
    name = (name or "").strip()
    if not name:
        return ""
    name = re.sub(r"\s*\(TCE\)\s*$", "", name, flags=re.I)
    name = re.sub(r"tce$", "", name, flags=re.I).strip()
    if not name:
        return ""
    return name[:1].upper() + name[1:]


def uniq_classes(names) -> list[str]:
    out = []
    seen = set()
    for n in names:
        c = normalize_class(n)
        if c and c not in seen:
            seen.add(c)
            out.append(c)
    return out


def main() -> None:
    if not DB_PATH.exists():
        raise SystemExit(f"No DB at {DB_PATH}. Run build_spells_db.py first.")

    conn = sqlite3.connect(f"file:{DB_PATH.as_posix()}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row

    info = conn.execute("SELECT value FROM meta WHERE key='info'").fetchone()
    filters_row = conn.execute("SELECT value FROM meta WHERE key='filters'").fetchone()
    meta = json.loads(info["value"]) if info else {}
    filters = json.loads(filters_row["value"]) if filters_row else {}

    schools = [r[0] for r in conn.execute(
        "SELECT DISTINCT school FROM spells WHERE school != '' ORDER BY school COLLATE NOCASE"
    )]
    classes = uniq_classes(
        r[0]
        for r in conn.execute("SELECT DISTINCT class_name FROM spell_classes")
    )
    classes.sort(key=lambda s: s.casefold())
    sources = [r[0] for r in conn.execute(
        "SELECT DISTINCT source_name FROM spell_sources ORDER BY source_name COLLATE NOCASE"
    )]
    filters = {
        "levels": list(range(0, 10)),
        "schools": schools,
        "classes": classes,
        "sources": sources,
        "castTimes": filters.get("castTimes")
        or [
            {"id": "action", "label": "Действие"},
            {"id": "bonus_action", "label": "Бонусное действие"},
            {"id": "reaction", "label": "Реакция"},
            {"id": "minute", "label": "Минуты"},
            {"id": "hour", "label": "Часы"},
        ],
    }

    class_map: dict[str, list[str]] = {}
    for r in conn.execute("SELECT spell_id, class_name FROM spell_classes"):
        class_map.setdefault(r["spell_id"], []).append(r["class_name"])
    class_map = {sid: uniq_classes(names) for sid, names in class_map.items()}

    source_map: dict[str, list[str]] = {}
    for r in conn.execute("SELECT spell_id, source_name FROM spell_sources"):
        source_map.setdefault(r["spell_id"], []).append(r["source_name"])

    DETAILS_DIR.mkdir(parents=True, exist_ok=True)

    index_spells = []
    rows = conn.execute(
        """
        SELECT id, title, title_en, link, level, level_label, school, level_school,
               casting_time, range, components, duration, subclasses, source,
               concentration, ritual, has_v, has_s, has_m, cast_bucket,
               description_html, search
        FROM spells
        ORDER BY level, title COLLATE NOCASE
        """
    ).fetchall()

    for row in rows:
        classes_list = class_map.get(row["id"], [])
        sources_list = source_map.get(row["id"], [])
        item = {
            "id": row["id"],
            "title": row["title"],
            "titleEn": row["title_en"],
            "level": row["level"],
            "levelLabel": row["level_label"],
            "school": row["school"],
            "components": row["components"],
            "concentration": bool(row["concentration"]),
            "ritual": bool(row["ritual"]),
            "castBucket": row["cast_bucket"] or "",
            "source": row["source"] or "",
            "sources": sources_list,
            "classes": classes_list,
            "hasV": bool(row["has_v"]),
            "hasS": bool(row["has_s"]),
            "hasM": bool(row["has_m"]),
            "search": " ".join(
                [
                    row["title"] or "",
                    row["title_en"] or "",
                    row["school"] or "",
                    " ".join(classes_list),
                    " ".join(sources_list),
                ]
            ).lower(),
        }
        index_spells.append(item)

        detail = {
            **item,
            "link": row["link"],
            "levelSchool": row["level_school"],
            "castingTime": row["casting_time"],
            "range": row["range"],
            "duration": row["duration"],
            "subclasses": row["subclasses"],
            "descriptionHtml": row["description_html"],
        }
        # drop heavy search from detail file
        detail.pop("search", None)
        (DETAILS_DIR / f"{row['id']}.json").write_text(
            json.dumps(detail, ensure_ascii=False, separators=(",", ":")),
            encoding="utf-8",
        )

    meta["count"] = len(index_spells)
    payload = {"meta": meta, "filters": filters, "spells": index_spells}
    INDEX_PATH.write_text(json.dumps(payload, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    conn.close()
    print(f"Wrote {INDEX_PATH} ({INDEX_PATH.stat().st_size} bytes, {len(index_spells)} spells)")
    print(f"Wrote details -> {DETAILS_DIR} ({len(index_spells)} files)")


if __name__ == "__main__":
    main()
