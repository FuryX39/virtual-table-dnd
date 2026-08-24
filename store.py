# -*- coding: utf-8 -*-
"""Character and room persistence in PostgreSQL (scoped by user_id)."""
from __future__ import annotations

import json
import re
import time
import uuid
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from typing import Optional

import db_pg

CHAR_DOCS = {"lore", "sheet", "sheet_dnd"}

_TRANSLIT = {
    "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "e", "ж": "zh",
    "з": "z", "и": "i", "й": "y", "к": "k", "л": "l", "м": "m", "н": "n", "о": "o",
    "п": "p", "р": "r", "с": "s", "т": "t", "у": "u", "ф": "f", "х": "h", "ц": "ts",
    "ч": "ch", "ш": "sh", "щ": "sch", "ъ": "", "ы": "y", "ь": "", "э": "e", "ю": "yu",
    "я": "ya",
}

RESERVED_TOP = {"api", "img", "data", "text", "characters", "rooms", "home", "static", "login", "invite", "invites", "join", "knowledge", "bestiary", "js", "editor", "homebrew", "maps"}


def slugify(name: str) -> str:
    src = (name or "").strip().lower()
    out = []
    for ch in src:
        if ch in _TRANSLIT:
            out.append(_TRANSLIT[ch])
        elif ch.isalnum() and ch.isascii():
            out.append(ch)
        else:
            out.append("-")
    slug = re.sub(r"-+", "-", "".join(out)).strip("-")
    return slug[:48] or "hero"


def is_safe_slug(slug: str) -> bool:
    return bool(slug) and slug not in RESERVED_TOP and re.fullmatch(r"[a-z0-9][a-z0-9-]*", slug) is not None


def _meta_from_row(row: dict) -> dict:
    created = row.get("created_at")
    meta = {
        "slug": row["slug"],
        "name": row["name"],
        "created": created.isoformat(timespec="seconds") if isinstance(created, datetime) else (created or None),
    }
    if row.get("md_file"):
        meta["mdFile"] = row["md_file"]
    return meta


def list_characters(user_id: str) -> list:
    with db_pg.connect() as conn:
        rows = conn.execute(
            """
            SELECT slug, name, md_file, created_at
            FROM characters
            WHERE user_id = %s
            ORDER BY created_at, lower(name)
            """,
            (user_id,),
        ).fetchall()
    return [_meta_from_row(r) for r in rows]


def get_character(user_id: str, slug: str) -> Optional[dict]:
    with db_pg.connect() as conn:
        row = conn.execute(
            """
            SELECT slug, name, md_file, created_at
            FROM characters
            WHERE user_id = %s AND slug = %s
            """,
            (user_id, slug),
        ).fetchone()
    return _meta_from_row(row) if row else None


def create_character(user_id: str, name: str) -> dict:
    name = (name or "").strip()
    if not name:
        raise ValueError("Нужно имя персонажа")
    slug = slugify(name)
    if not is_safe_slug(slug):
        raise ValueError("Некорректное имя")
    with db_pg.connect() as conn:
        base = slug
        n = 2
        while conn.execute(
            "SELECT 1 FROM characters WHERE user_id=%s AND slug=%s",
            (user_id, slug),
        ).fetchone():
            slug = f"{base}-{n}"
            n += 1
        row = conn.execute(
            """
            INSERT INTO characters (user_id, slug, name)
            VALUES (%s, %s, %s)
            RETURNING slug, name, md_file, created_at
            """,
            (user_id, slug, name),
        ).fetchone()
        conn.commit()
    return _meta_from_row(row)


def delete_character(user_id: str, slug: str) -> bool:
    with db_pg.connect() as conn:
        cur = conn.execute(
            "DELETE FROM characters WHERE user_id=%s AND slug=%s",
            (user_id, slug),
        )
        conn.commit()
        return cur.rowcount > 0


EXPORT_FORMAT = "virtual-table-dnd-character"
EXPORT_VERSION = 1


def export_character(user_id: str, slug: str) -> Optional[dict]:
    """Pack character meta + all docs into a portable JSON object."""
    meta = get_character(user_id, slug)
    if not meta:
        return None
    docs = {}
    for doc_type in sorted(CHAR_DOCS):
        data = get_doc(user_id, slug, doc_type)
        if data is not None:
            docs[doc_type] = data
    payload = {
        "format": EXPORT_FORMAT,
        "version": EXPORT_VERSION,
        "exportedAt": datetime.now().isoformat(timespec="seconds"),
        "name": meta.get("name") or slug,
        "slug": meta.get("slug") or slug,
        "docs": docs,
    }
    if meta.get("mdFile"):
        payload["mdFile"] = meta["mdFile"]
    return payload


def import_character(user_id: str, payload) -> dict:
    """Create a character from an export payload. Slug is reassigned if taken."""
    if not isinstance(payload, dict):
        raise ValueError("Ожидался JSON-объект")
    fmt = payload.get("format")
    if fmt and fmt != EXPORT_FORMAT:
        raise ValueError("Неизвестный формат файла персонажа")
    version = payload.get("version")
    if version is not None:
        try:
            version = int(version)
        except (TypeError, ValueError) as e:
            raise ValueError("Некорректная версия формата") from e
        if version > EXPORT_VERSION:
            raise ValueError("Файл новее, чем поддерживает сервер")

    docs_raw = payload.get("docs")
    if docs_raw is None and any(k in payload for k in CHAR_DOCS):
        # Allow a bare docs dump or flattened sheet_dnd root.
        docs_raw = {k: payload[k] for k in CHAR_DOCS if k in payload}
    if docs_raw is not None and not isinstance(docs_raw, dict):
        raise ValueError("Поле docs должно быть объектом")

    name = (payload.get("name") or "").strip()
    if not name:
        # Prefer display name from new sheet, then legacy sheet.
        for key in ("sheet_dnd", "sheet"):
            doc = (docs_raw or {}).get(key)
            if isinstance(doc, dict) and str(doc.get("name") or "").strip():
                name = str(doc.get("name")).strip()
                break
    if not name:
        name = (payload.get("slug") or "").strip() or "Герой"
    if len(name) > 80:
        raise ValueError("Слишком длинное имя")

    meta = create_character(user_id, name)

    # Optional preferred slug from file — only if create used a different name path
    # and the hint slug is free; otherwise keep create_character's unique slug.
    hint = (payload.get("slug") or "").strip().lower()
    if hint and is_safe_slug(hint) and hint != meta["slug"]:
        with db_pg.connect() as conn:
            taken = conn.execute(
                "SELECT 1 FROM characters WHERE user_id=%s AND slug=%s",
                (user_id, hint),
            ).fetchone()
            if not taken:
                row = conn.execute(
                    """
                    UPDATE characters SET slug = %s
                    WHERE user_id = %s AND slug = %s
                    RETURNING slug, name, md_file, created_at
                    """,
                    (hint, user_id, meta["slug"]),
                ).fetchone()
                conn.commit()
                if row:
                    meta = _meta_from_row(row)

    md_file = payload.get("mdFile")
    if isinstance(md_file, str) and md_file.strip():
        with db_pg.connect() as conn:
            conn.execute(
                """
                UPDATE characters SET md_file = %s
                WHERE user_id = %s AND slug = %s
                """,
                (md_file.strip()[:200], user_id, meta["slug"]),
            )
            conn.commit()
        meta["mdFile"] = md_file.strip()[:200]

    if isinstance(docs_raw, dict):
        for doc_type, data in docs_raw.items():
            if doc_type not in CHAR_DOCS:
                continue
            if data is None:
                continue
            if not isinstance(data, (dict, list)):
                raise ValueError(f"Документ {doc_type} должен быть JSON-объектом")
            put_doc(user_id, meta["slug"], doc_type, data)

    return meta


def rename_character(user_id: str, slug: str, name: str) -> Optional[dict]:
    """Update display name only; slug stays the same."""
    name = (name or "").strip()
    if not name:
        raise ValueError("Нужно имя персонажа")
    if len(name) > 80:
        raise ValueError("Слишком длинное имя")
    if not is_safe_slug(slug):
        raise ValueError("bad slug")
    with db_pg.connect() as conn:
        row = conn.execute(
            """
            UPDATE characters
            SET name = %s
            WHERE user_id = %s AND slug = %s
            RETURNING slug, name, md_file, created_at
            """,
            (name, user_id, slug),
        ).fetchone()
        conn.commit()
    return _meta_from_row(row) if row else None


def get_doc(user_id: str, slug: str, doc_type: str):
    if doc_type not in CHAR_DOCS:
        return None
    with db_pg.connect() as conn:
        row = conn.execute(
            """
            SELECT d.data
            FROM character_docs d
            JOIN characters c ON c.id = d.character_id
            WHERE c.user_id = %s AND c.slug = %s AND d.doc_type = %s
            """,
            (user_id, slug, doc_type),
        ).fetchone()
    return row["data"] if row else None


def put_doc(user_id: str, slug: str, doc_type: str, data) -> None:
    if doc_type not in CHAR_DOCS:
        raise ValueError("unknown doc")
    if not is_safe_slug(slug):
        raise ValueError("bad slug")
    with db_pg.connect() as conn:
        row = conn.execute(
            "SELECT id FROM characters WHERE user_id=%s AND slug=%s",
            (user_id, slug),
        ).fetchone()
        if not row:
            # Auto-create meta if a doc is saved for a new slug (legacy sheet/lore boot).
            row = conn.execute(
                """
                INSERT INTO characters (user_id, slug, name)
                VALUES (%s, %s, %s)
                RETURNING id
                """,
                (user_id, slug, slug),
            ).fetchone()
        conn.execute(
            """
            INSERT INTO character_docs (character_id, doc_type, data)
            VALUES (%s, %s, %s)
            ON CONFLICT (character_id, doc_type) DO UPDATE
              SET data = EXCLUDED.data, updated_at = now()
            """,
            (row["id"], doc_type, db_pg.jsonb(data)),
        )
        conn.commit()


def _homebrew_meta(row: dict) -> dict:
    created = row.get("created_at")
    updated = row.get("updated_at")
    return {
        "slug": row["slug"],
        "name": row["name"],
        "kind": row.get("kind") or "lore",
        "created": created.isoformat(timespec="seconds") if isinstance(created, datetime) else (created or None),
        "updated": updated.isoformat(timespec="seconds") if isinstance(updated, datetime) else (updated or None),
    }


def list_homebrew(user_id: str) -> list:
    with db_pg.connect() as conn:
        rows = conn.execute(
            """
            SELECT slug, name, kind, created_at, updated_at
            FROM homebrew_pages
            WHERE user_id = %s
            ORDER BY updated_at DESC, lower(name)
            """,
            (user_id,),
        ).fetchall()
    return [_homebrew_meta(r) for r in rows]


def get_homebrew(user_id: str, slug: str) -> Optional[dict]:
    with db_pg.connect() as conn:
        row = conn.execute(
            """
            SELECT slug, name, kind, created_at, updated_at
            FROM homebrew_pages
            WHERE user_id = %s AND slug = %s
            """,
            (user_id, slug),
        ).fetchone()
    return _homebrew_meta(row) if row else None


def create_homebrew(user_id: str, name: str, kind: str = "lore") -> dict:
    name = (name or "").strip()
    if not name:
        raise ValueError("Нужно название страницы")
    kind = (kind or "lore").strip() or "lore"
    slug = slugify(name)
    if not is_safe_slug(slug):
        raise ValueError("Некорректное название")
    with db_pg.connect() as conn:
        base = slug
        n = 2
        while conn.execute(
            "SELECT 1 FROM homebrew_pages WHERE user_id=%s AND slug=%s",
            (user_id, slug),
        ).fetchone():
            slug = f"{base}-{n}"
            n += 1
        row = conn.execute(
            """
            INSERT INTO homebrew_pages (user_id, slug, name, kind)
            VALUES (%s, %s, %s, %s)
            RETURNING slug, name, kind, created_at, updated_at
            """,
            (user_id, slug, name, kind),
        ).fetchone()
        conn.commit()
    return _homebrew_meta(row)


def rename_homebrew(user_id: str, slug: str, name: str) -> Optional[dict]:
    name = (name or "").strip()
    if not name:
        raise ValueError("Нужно название страницы")
    with db_pg.connect() as conn:
        row = conn.execute(
            """
            UPDATE homebrew_pages
            SET name = %s, updated_at = now()
            WHERE user_id = %s AND slug = %s
            RETURNING slug, name, kind, created_at, updated_at
            """,
            (name, user_id, slug),
        ).fetchone()
        conn.commit()
    return _homebrew_meta(row) if row else None


def delete_homebrew(user_id: str, slug: str) -> bool:
    with db_pg.connect() as conn:
        cur = conn.execute(
            "DELETE FROM homebrew_pages WHERE user_id=%s AND slug=%s",
            (user_id, slug),
        )
        conn.commit()
        return cur.rowcount > 0


def get_homebrew_doc(user_id: str, slug: str):
    with db_pg.connect() as conn:
        row = conn.execute(
            """
            SELECT data
            FROM homebrew_pages
            WHERE user_id = %s AND slug = %s
            """,
            (user_id, slug),
        ).fetchone()
    if not row:
        return None
    data = row.get("data")
    if not data or data == {}:
        return None
    return data


def put_homebrew_doc(user_id: str, slug: str, data) -> None:
    if not is_safe_slug(slug):
        raise ValueError("bad slug")
    with db_pg.connect() as conn:
        cur = conn.execute(
            """
            UPDATE homebrew_pages
            SET data = %s, updated_at = now()
            WHERE user_id = %s AND slug = %s
            """,
            (db_pg.jsonb(data), user_id, slug),
        )
        if cur.rowcount == 0:
            raise ValueError("not found")
        conn.commit()


def _world_map_meta(row: dict) -> dict:
    created = row.get("created_at")
    updated = row.get("updated_at")
    return {
        "slug": row["slug"],
        "name": row["name"],
        "created": created.isoformat(timespec="seconds") if isinstance(created, datetime) else (created or None),
        "updated": updated.isoformat(timespec="seconds") if isinstance(updated, datetime) else (updated or None),
    }


def list_world_maps(user_id: str) -> list:
    with db_pg.connect() as conn:
        rows = conn.execute(
            """
            SELECT slug, name, created_at, updated_at
            FROM world_maps
            WHERE user_id = %s
            ORDER BY updated_at DESC, lower(name)
            """,
            (user_id,),
        ).fetchall()
    return [_world_map_meta(r) for r in rows]


def get_world_map(user_id: str, slug: str) -> Optional[dict]:
    with db_pg.connect() as conn:
        row = conn.execute(
            """
            SELECT slug, name, created_at, updated_at
            FROM world_maps
            WHERE user_id = %s AND slug = %s
            """,
            (user_id, slug),
        ).fetchone()
    return _world_map_meta(row) if row else None


def create_world_map(user_id: str, name: str) -> dict:
    name = (name or "").strip()
    if not name:
        raise ValueError("Нужно название карты")
    slug = slugify(name)
    if not is_safe_slug(slug):
        raise ValueError("Некорректное название")
    with db_pg.connect() as conn:
        base = slug
        n = 2
        while conn.execute(
            "SELECT 1 FROM world_maps WHERE user_id=%s AND slug=%s",
            (user_id, slug),
        ).fetchone():
            slug = f"{base}-{n}"
            n += 1
        row = conn.execute(
            """
            INSERT INTO world_maps (user_id, slug, name)
            VALUES (%s, %s, %s)
            RETURNING slug, name, created_at, updated_at
            """,
            (user_id, slug, name),
        ).fetchone()
        conn.commit()
    return _world_map_meta(row)


def rename_world_map(user_id: str, slug: str, name: str) -> Optional[dict]:
    name = (name or "").strip()
    if not name:
        raise ValueError("Нужно название карты")
    with db_pg.connect() as conn:
        row = conn.execute(
            """
            UPDATE world_maps
            SET name = %s, updated_at = now()
            WHERE user_id = %s AND slug = %s
            RETURNING slug, name, created_at, updated_at
            """,
            (name, user_id, slug),
        ).fetchone()
        conn.commit()
    return _world_map_meta(row) if row else None


def delete_world_map(user_id: str, slug: str) -> bool:
    with db_pg.connect() as conn:
        cur = conn.execute(
            "DELETE FROM world_maps WHERE user_id=%s AND slug=%s",
            (user_id, slug),
        )
        conn.commit()
        return cur.rowcount > 0


def get_world_map_doc(user_id: str, slug: str):
    with db_pg.connect() as conn:
        row = conn.execute(
            """
            SELECT data
            FROM world_maps
            WHERE user_id = %s AND slug = %s
            """,
            (user_id, slug),
        ).fetchone()
    if not row:
        return None
    data = row.get("data")
    if not data or data == {}:
        return None
    return data


def put_world_map_doc(user_id: str, slug: str, data) -> None:
    if not is_safe_slug(slug):
        raise ValueError("bad slug")
    with db_pg.connect() as conn:
        cur = conn.execute(
            """
            UPDATE world_maps
            SET data = %s, updated_at = now()
            WHERE user_id = %s AND slug = %s
            """,
            (db_pg.jsonb(data), user_id, slug),
        )
        if cur.rowcount == 0:
            raise ValueError("not found")
        conn.commit()


ROLE_MASTER = "master"
ROLE_PLAYER = "player"
VALID_ROLES = {ROLE_MASTER, ROLE_PLAYER}


def list_rooms(user_id: str) -> list:
    """Rooms where the user is a member (any role)."""
    with db_pg.connect() as conn:
        rows = conn.execute(
            """
            SELECT r.slug, r.name, r.created_at, m.role
            FROM rooms r
            JOIN room_members m ON m.room_id = r.id
            WHERE m.user_id = %s
            ORDER BY r.created_at, lower(r.name)
            """,
            (user_id,),
        ).fetchall()
    out = []
    for r in rows:
        meta = _meta_from_row(r)
        meta["role"] = r["role"] if r["role"] in VALID_ROLES else ROLE_PLAYER
        out.append(meta)
    return out


DEFAULT_GRID = {"mode": "square", "stroke": 3.5, "show": True}
DEFAULT_MAP_IMAGE = ""
DEFAULT_BOARD = {"width": 2048, "height": 1440}
MAX_MAP_TOKENS = 200
MAX_MAP_LAYERS = 40


def _normalize_grid(raw) -> dict:
    data = raw if isinstance(raw, dict) else {}
    mode = data.get("mode") if data.get("mode") in ("square", "hex") else "square"
    try:
        stroke = float(data.get("stroke", 3.5))
    except (TypeError, ValueError):
        stroke = 3.5
    stroke = min(10.0, max(1.0, stroke))
    show = data.get("show")
    if not isinstance(show, bool):
        show = True
    try:
        z = int(data.get("z", 999))
    except (TypeError, ValueError):
        z = 999
    z = max(0, min(999, z))

    def _coord(key, default, lo, hi):
        try:
            v = float(data.get(key, default))
        except (TypeError, ValueError):
            v = float(default)
        return max(lo, min(hi, v))

    x = _coord("x", 0, -5000, 20000)
    y = _coord("y", 0, -5000, 20000)
    w = _coord("w", 2048, 64, 20000)
    h = _coord("h", 1440, 64, 20000)
    return {
        "mode": mode,
        "stroke": stroke,
        "show": show,
        "z": z,
        "x": x,
        "y": y,
        "w": w,
        "h": h,
    }


def _normalize_view(raw) -> Optional[dict]:
    if not isinstance(raw, dict):
        return None
    try:
        x = float(raw["x"])
        y = float(raw["y"])
        zoom = float(raw["zoom"])
    except (KeyError, TypeError, ValueError):
        return None
    if not all(n == n and abs(n) != float("inf") for n in (x, y, zoom)):
        return None
    zoom = min(4.0, max(0.25, zoom))
    return {"x": x, "y": y, "zoom": zoom}


def _normalize_image_url(url: str, *, allow_empty: bool = False) -> str:
    raw = (url or "").strip().replace("\\", "/")
    if not raw:
        if allow_empty:
            return ""
        raise ValueError("Нужен путь к изображению")
    if not raw.startswith("/"):
        raw = "/" + raw
    if not raw.startswith("/img/"):
        raise ValueError("Изображение должно быть из /img/")
    if ".." in raw or "//" in raw[1:]:
        raise ValueError("Некорректный путь к изображению")
    if len(raw) > 300:
        raise ValueError("Слишком длинный путь")
    return raw


def _normalize_tokens(raw) -> list:
    if not isinstance(raw, list):
        return []
    out = []
    for item in raw[:MAX_MAP_TOKENS]:
        if not isinstance(item, dict):
            continue
        try:
            col = int(item.get("col", 0))
            row = int(item.get("row", 0))
            gw = int(item.get("gw", 1))
            gh = int(item.get("gh", 1))
        except (TypeError, ValueError):
            continue
        color = str(item.get("color") or "#c45c3e")[:32]
        tid = str(item.get("id") or "").strip()[:40]
        if not tid:
            tid = f"t{len(out) + 1}"
        gw = max(1, min(40, gw))
        gh = max(1, min(40, gh))
        col = max(0, min(500, col))
        row = max(0, min(500, row))
        out.append({"id": tid, "color": color, "col": col, "row": row, "gw": gw, "gh": gh})
    return out


def _normalize_layers(raw, *, legacy_url: str = "") -> list:
    layers_in = raw if isinstance(raw, list) else []
    out = []
    for item in layers_in[:MAX_MAP_LAYERS]:
        if not isinstance(item, dict):
            continue
        try:
            url = _normalize_image_url(str(item.get("url") or ""), allow_empty=False)
        except ValueError:
            continue
        try:
            x = float(item.get("x", 0))
            y = float(item.get("y", 0))
            w = float(item.get("w", 0))
            h = float(item.get("h", 0))
            z = int(item.get("z", len(out)))
        except (TypeError, ValueError):
            continue
        lid = str(item.get("id") or "").strip()[:40] or f"L{len(out) + 1}"
        name = str(item.get("name") or "Изображение").strip()[:80] or "Изображение"
        out.append({
            "id": lid,
            "url": url,
            "x": max(-5000, min(20000, x)),
            "y": max(-5000, min(20000, y)),
            "w": max(0, min(20000, w)),
            "h": max(0, min(20000, h)),
            "z": max(0, min(999, z)),
            "name": name,
        })
    if not out:
        try:
            legacy = _normalize_image_url(legacy_url, allow_empty=True)
        except ValueError:
            legacy = ""
        if legacy:
            out.append({
                "id": "legacy",
                "url": legacy,
                "x": 0,
                "y": 0,
                "w": 0,
                "h": 0,
                "z": 0,
                "name": "Фон",
            })
    out.sort(key=lambda L: (L["z"], L["id"]))
    # Keep z gaps so the grid layer can sit between image layers.
    return out


def _map_row_public(row: dict, *, include_state: bool = True) -> dict:
    layers = _normalize_layers(row.get("layers"), legacy_url=str(row.get("image_url") or ""))
    thumb = layers[0]["url"] if layers else ""
    data = {
        "id": str(row["id"]),
        "name": row["name"],
        "imageUrl": thumb or str(row.get("image_url") or ""),
        "sortOrder": int(row["sort_order"] or 0),
    }
    if include_state:
        data["grid"] = _normalize_grid(row.get("grid"))
        data["tokens"] = _normalize_tokens(row.get("tokens"))
        data["layers"] = layers
        data["board"] = dict(DEFAULT_BOARD)
    return data


def _room_by_membership(conn, user_id: str, slug: str):
    return conn.execute(
        """
        SELECT r.id, r.slug, r.name, r.created_at, r.grid, r.active_map_id, r.media,
               r.user_id AS owner_id, m.role, m.viewing_map_id
        FROM rooms r
        JOIN room_members m ON m.room_id = r.id
        WHERE m.user_id = %s AND r.slug = %s
        ORDER BY m.joined_at DESC
        LIMIT 1
        """,
        (user_id, slug),
    ).fetchone()


def _list_map_presence(conn, room_id, *, fallback_map_id=None) -> list:
    rows = conn.execute(
        """
        SELECT u.login, m.role, m.viewing_map_id
        FROM room_members m
        JOIN users u ON u.id = m.user_id
        WHERE m.room_id = %s
        ORDER BY
          CASE m.role WHEN 'master' THEN 0 ELSE 1 END,
          m.joined_at,
          lower(u.login)
        """,
        (room_id,),
    ).fetchall()
    fb = str(fallback_map_id) if fallback_map_id else None
    out = []
    for m in rows:
        mid = m["viewing_map_id"]
        out.append({
            "login": m["login"],
            "role": m["role"],
            "mapId": str(mid) if mid else fb,
        })
    return out


def _set_member_viewing_map(conn, room_id, user_id, map_id) -> None:
    conn.execute(
        """
        UPDATE room_members
        SET viewing_map_id = %s
        WHERE room_id = %s AND user_id = %s
        """,
        (map_id, room_id, user_id),
    )


def _resolve_map_row(maps: list, map_id, fallback) -> dict:
    if map_id:
        for m in maps:
            if str(m["id"]) == str(map_id):
                return m
    return fallback


def get_map_presence(user_id: str, slug: str) -> Optional[list]:
    with db_pg.connect() as conn:
        row = _room_by_membership(conn, user_id, slug)
        if not row:
            return None
        maps, active = _ensure_room_maps(conn, row)
        conn.commit()
        return _list_map_presence(conn, row["id"], fallback_map_id=active["id"])


def summon_players_to_map(user_id: str, slug: str, map_id: str) -> Optional[dict]:
    """Master moves all players to map_id. Master view unchanged."""
    with db_pg.connect() as conn:
        row = _room_by_membership(conn, user_id, slug)
        if not row or row["role"] != ROLE_MASTER:
            return None
        maps, active = _ensure_room_maps(conn, row)
        target = next((m for m in maps if str(m["id"]) == str(map_id)), None)
        if not target:
            raise ValueError("Карта не найдена")
        moved = conn.execute(
            """
            UPDATE room_members
            SET viewing_map_id = %s
            WHERE room_id = %s AND role = %s
            RETURNING user_id
            """,
            (target["id"], row["id"], ROLE_PLAYER),
        ).fetchall()
        presence = _list_map_presence(conn, row["id"], fallback_map_id=active["id"])
        logins = conn.execute(
            """
            SELECT u.login
            FROM room_members m
            JOIN users u ON u.id = m.user_id
            WHERE m.room_id = %s AND m.role = %s
            """,
            (row["id"], ROLE_PLAYER),
        ).fetchall()
        conn.commit()
    return {
        "mapId": str(target["id"]),
        "activeMap": _map_row_public(target, include_state=True),
        "presence": presence,
        "logins": [r["login"] for r in logins],
        "moved": len(moved),
    }


def _ensure_room_maps(conn, room_row: dict) -> tuple[list, Optional[dict]]:
    """Ensure room has ≥1 map and a valid active_map_id. Returns (maps, active_row)."""
    room_id = room_row["id"]
    maps = conn.execute(
        """
        SELECT id, name, image_url, sort_order, grid, tokens, layers, created_at
        FROM room_maps
        WHERE room_id = %s
        ORDER BY sort_order, created_at
        """,
        (room_id,),
    ).fetchall()
    if not maps:
        legacy_grid = _normalize_grid(room_row.get("grid"))
        created = conn.execute(
            """
            INSERT INTO room_maps (room_id, name, image_url, sort_order, grid, tokens, layers)
            VALUES (%s, %s, %s, 0, %s, %s, %s)
            RETURNING id, name, image_url, sort_order, grid, tokens, layers, created_at
            """,
            (
                room_id,
                "Карта 1",
                DEFAULT_MAP_IMAGE,
                db_pg.jsonb(legacy_grid),
                db_pg.jsonb([]),
                db_pg.jsonb([]),
            ),
        ).fetchone()
        conn.execute(
            "UPDATE rooms SET active_map_id = %s WHERE id = %s",
            (created["id"], room_id),
        )
        maps = [created]

    active_id = room_row.get("active_map_id")
    active = None
    for m in maps:
        if active_id and str(m["id"]) == str(active_id):
            active = m
            break
    if active is None:
        active = maps[0]
        conn.execute(
            "UPDATE rooms SET active_map_id = %s WHERE id = %s",
            (active["id"], room_id),
        )
    return maps, active


def get_member_role(user_id: str, slug: str) -> Optional[str]:
    with db_pg.connect() as conn:
        row = _room_by_membership(conn, user_id, slug)
    return row["role"] if row else None


def get_room(user_id: str, slug: str) -> Optional[dict]:
    """Room meta + this member's viewing map + camera + membership/presence."""
    with db_pg.connect() as conn:
        row = _room_by_membership(conn, user_id, slug)
        if not row:
            return None
        maps, active = _ensure_room_maps(conn, row)
        viewing = _resolve_map_row(maps, row.get("viewing_map_id"), active)
        if not row.get("viewing_map_id") or str(row.get("viewing_map_id")) != str(viewing["id"]):
            _set_member_viewing_map(conn, row["id"], user_id, viewing["id"])
        conn.commit()
        view_row = conn.execute(
            """
            SELECT view FROM room_views
            WHERE room_id = %s AND user_id = %s
            """,
            (row["id"], user_id),
        ).fetchone()
        members = conn.execute(
            """
            SELECT u.login, m.role, m.joined_at, m.viewing_map_id
            FROM room_members m
            JOIN users u ON u.id = m.user_id
            WHERE m.room_id = %s
            ORDER BY
              CASE m.role WHEN 'master' THEN 0 ELSE 1 END,
              m.joined_at,
              lower(u.login)
            """,
            (row["id"],),
        ).fetchall()
        presence = _list_map_presence(conn, row["id"], fallback_map_id=active["id"])
    viewing_pub = _map_row_public(viewing, include_state=True)
    meta = _meta_from_row(row)
    meta["grid"] = viewing_pub["grid"]
    meta["tokens"] = viewing_pub["tokens"]
    meta["layers"] = viewing_pub.get("layers") or []
    meta["board"] = viewing_pub.get("board") or dict(DEFAULT_BOARD)
    meta["activeMapId"] = viewing_pub["id"]
    meta["activeMap"] = viewing_pub
    meta["roomActiveMapId"] = str(active["id"])
    meta["maps"] = [_map_row_public(m, include_state=False) for m in maps]
    meta["view"] = _normalize_view(view_row["view"]) if view_row else None
    meta["role"] = row["role"] if row["role"] in VALID_ROLES else ROLE_PLAYER
    meta["presence"] = presence
    meta["media"] = _normalize_media(row.get("media"))
    meta["members"] = [
        {
            "login": m["login"],
            "role": m["role"],
            "mapId": str(m["viewing_map_id"]) if m["viewing_map_id"] else str(active["id"]),
            "joined": m["joined_at"].isoformat(timespec="seconds") if m["joined_at"] else None,
        }
        for m in members
    ]
    return meta


def create_room(user_id: str, name: str) -> dict:
    name = (name or "").strip()
    if not name:
        raise ValueError("Нужно название комнаты")
    slug = slugify(name)
    if not is_safe_slug(slug):
        raise ValueError("Некорректное название")
    with db_pg.connect() as conn:
        base = slug
        n = 2
        while conn.execute("SELECT 1 FROM rooms WHERE slug=%s", (slug,)).fetchone():
            slug = f"{base}-{n}"
            n += 1
        row = conn.execute(
            """
            INSERT INTO rooms (user_id, slug, name, grid)
            VALUES (%s, %s, %s, %s)
            RETURNING id, slug, name, created_at, grid, active_map_id
            """,
            (user_id, slug, name, db_pg.jsonb(DEFAULT_GRID)),
        ).fetchone()
        conn.execute(
            """
            INSERT INTO room_members (room_id, user_id, role)
            VALUES (%s, %s, %s)
            """,
            (row["id"], user_id, ROLE_MASTER),
        )
        maps, active = _ensure_room_maps(conn, row)
        _set_member_viewing_map(conn, row["id"], user_id, active["id"])
        conn.commit()
    active_pub = _map_row_public(active, include_state=True)
    meta = _meta_from_row(row)
    meta["grid"] = active_pub["grid"]
    meta["tokens"] = active_pub["tokens"]
    meta["layers"] = active_pub.get("layers") or []
    meta["board"] = active_pub.get("board") or dict(DEFAULT_BOARD)
    meta["activeMapId"] = active_pub["id"]
    meta["activeMap"] = active_pub
    meta["maps"] = [_map_row_public(m, include_state=False) for m in maps]
    meta["view"] = None
    meta["role"] = ROLE_MASTER
    meta["members"] = []
    meta["presence"] = [{"login": "", "role": ROLE_MASTER, "mapId": active_pub["id"]}]
    return meta


def delete_room(user_id: str, slug: str) -> bool:
    """Only a master of the room may delete it."""
    with db_pg.connect() as conn:
        row = _room_by_membership(conn, user_id, slug)
        if not row or row["role"] != ROLE_MASTER:
            return False
        cur = conn.execute("DELETE FROM rooms WHERE id=%s", (row["id"],))
        conn.commit()
        return cur.rowcount > 0


def put_room_grid(user_id: str, slug: str, grid: dict) -> Optional[dict]:
    """Grid for the master's viewing map (or mapId) — masters only."""
    normalized = _normalize_grid(grid)
    map_id = grid.get("mapId") or grid.get("map_id") if isinstance(grid, dict) else None
    with db_pg.connect() as conn:
        row = _room_by_membership(conn, user_id, slug)
        if not row or row["role"] != ROLE_MASTER:
            return None
        maps, active = _ensure_room_maps(conn, row)
        target = _resolve_map_row(maps, map_id or row.get("viewing_map_id"), active)
        updated = conn.execute(
            """
            UPDATE room_maps SET grid = %s
            WHERE id = %s
            RETURNING id, grid
            """,
            (db_pg.jsonb(normalized), target["id"]),
        ).fetchone()
        # Keep legacy rooms.grid in sync when editing the room default map.
        if str(active["id"]) == str(target["id"]):
            conn.execute(
                "UPDATE rooms SET grid = %s WHERE id = %s",
                (db_pg.jsonb(normalized), row["id"]),
            )
        conn.commit()
    if not updated:
        return None
    out = _normalize_grid(updated["grid"])
    out["mapId"] = str(updated["id"])
    return out


def put_room_tokens(user_id: str, slug: str, tokens, map_id: Optional[str] = None) -> Optional[dict]:
    """Persist tokens for a map (default: member viewing map). Any member."""
    normalized = _normalize_tokens(tokens)
    with db_pg.connect() as conn:
        row = _room_by_membership(conn, user_id, slug)
        if not row:
            return None
        maps, active = _ensure_room_maps(conn, row)
        target = _resolve_map_row(maps, map_id or row.get("viewing_map_id"), active)
        if map_id and str(target["id"]) != str(map_id):
            raise ValueError("Карта не найдена")
        updated = conn.execute(
            """
            UPDATE room_maps SET tokens = %s
            WHERE id = %s
            RETURNING id, name, image_url, sort_order, grid, tokens, layers, created_at
            """,
            (db_pg.jsonb(normalized), target["id"]),
        ).fetchone()
        conn.commit()
    if not updated:
        return None
    return _map_row_public(updated, include_state=True)


def put_room_layers(user_id: str, slug: str, layers, map_id: Optional[str] = None) -> Optional[dict]:
    """Persist image layers for a map — masters only."""
    normalized = _normalize_layers(layers)
    thumb = normalized[0]["url"] if normalized else ""
    with db_pg.connect() as conn:
        row = _room_by_membership(conn, user_id, slug)
        if not row or row["role"] != ROLE_MASTER:
            return None
        maps, active = _ensure_room_maps(conn, row)
        target = _resolve_map_row(maps, map_id or row.get("viewing_map_id"), active)
        if map_id and str(target["id"]) != str(map_id):
            raise ValueError("Карта не найдена")
        updated = conn.execute(
            """
            UPDATE room_maps SET layers = %s, image_url = %s
            WHERE id = %s
            RETURNING id, name, image_url, sort_order, grid, tokens, layers, created_at
            """,
            (db_pg.jsonb(normalized), thumb, target["id"]),
        ).fetchone()
        conn.commit()
    if not updated:
        return None
    return _map_row_public(updated, include_state=True)


def create_room_map(user_id: str, slug: str, name: str = "") -> Optional[dict]:
    """Add an empty map — masters only. Does not auto-switch."""
    name = (name or "").strip() or "Карта"
    if len(name) > 80:
        raise ValueError("Слишком длинное имя карты")
    with db_pg.connect() as conn:
        row = _room_by_membership(conn, user_id, slug)
        if not row or row["role"] != ROLE_MASTER:
            return None
        maps, _active = _ensure_room_maps(conn, row)
        sort_order = (maps[-1]["sort_order"] if maps else -1) + 1
        if name == "Карта":
            name = f"Карта {len(maps) + 1}"
        created = conn.execute(
            """
            INSERT INTO room_maps (room_id, name, image_url, sort_order, grid, tokens, layers)
            VALUES (%s, %s, %s, %s, %s, %s, %s)
            RETURNING id, name, image_url, sort_order, grid, tokens, layers, created_at
            """,
            (
                row["id"],
                name,
                DEFAULT_MAP_IMAGE,
                sort_order,
                db_pg.jsonb(DEFAULT_GRID),
                db_pg.jsonb([]),
                db_pg.jsonb([]),
            ),
        ).fetchone()
        conn.commit()
    return _map_row_public(created, include_state=True)


def rename_room_map(user_id: str, slug: str, map_id: str, name: str) -> Optional[dict]:
    """Rename a map — masters only."""
    name = (name or "").strip()
    if not name:
        raise ValueError("Нужно имя карты")
    if len(name) > 80:
        raise ValueError("Слишком длинное имя карты")
    with db_pg.connect() as conn:
        row = _room_by_membership(conn, user_id, slug)
        if not row or row["role"] != ROLE_MASTER:
            return None
        maps, _ = _ensure_room_maps(conn, row)
        target = next((m for m in maps if str(m["id"]) == str(map_id)), None)
        if not target:
            raise ValueError("Карта не найдена")
        updated = conn.execute(
            """
            UPDATE room_maps SET name = %s
            WHERE id = %s
            RETURNING id, name, image_url, sort_order, grid, tokens, layers, created_at
            """,
            (name, target["id"]),
        ).fetchone()
        conn.commit()
    if not updated:
        return None
    return _map_row_public(updated, include_state=True)


def set_active_map(user_id: str, slug: str, map_id: str) -> Optional[dict]:
    """Switch master's own viewing map (+ room default). Does not move players."""
    with db_pg.connect() as conn:
        row = _room_by_membership(conn, user_id, slug)
        if not row or row["role"] != ROLE_MASTER:
            return None
        maps, _ = _ensure_room_maps(conn, row)
        target = next((m for m in maps if str(m["id"]) == str(map_id)), None)
        if not target:
            raise ValueError("Карта не найдена")
        conn.execute(
            "UPDATE rooms SET active_map_id = %s, grid = %s WHERE id = %s",
            (target["id"], db_pg.jsonb(_normalize_grid(target.get("grid"))), row["id"]),
        )
        _set_member_viewing_map(conn, row["id"], user_id, target["id"])
        presence = _list_map_presence(conn, row["id"], fallback_map_id=target["id"])
        conn.commit()
        fresh = conn.execute(
            """
            SELECT id, name, image_url, sort_order, grid, tokens, layers, created_at
            FROM room_maps WHERE id = %s
            """,
            (target["id"],),
        ).fetchone()
    return {
        "activeMapId": str(fresh["id"]),
        "activeMap": _map_row_public(fresh, include_state=True),
        "maps": [_map_row_public(m, include_state=False) for m in maps],
        "grid": _normalize_grid(fresh.get("grid")),
        "tokens": _normalize_tokens(fresh.get("tokens")),
        "layers": _normalize_layers(fresh.get("layers"), legacy_url=str(fresh.get("image_url") or "")),
        "presence": presence,
    }


def delete_room_map(user_id: str, slug: str, map_id: str) -> Optional[dict]:
    """Delete a map — masters only. Keeps at least one map."""
    with db_pg.connect() as conn:
        row = _room_by_membership(conn, user_id, slug)
        if not row or row["role"] != ROLE_MASTER:
            return None
        maps, active = _ensure_room_maps(conn, row)
        if len(maps) <= 1:
            raise ValueError("Нельзя удалить единственную карту")
        target = next((m for m in maps if str(m["id"]) == str(map_id)), None)
        if not target:
            raise ValueError("Карта не найдена")
        was_active = str(active["id"]) == str(target["id"])
        # Who was viewing the deleted map (before FK nulls / delete).
        displaced = conn.execute(
            """
            SELECT u.login, m.role
            FROM room_members m
            JOIN users u ON u.id = m.user_id
            WHERE m.room_id = %s AND m.viewing_map_id = %s
            """,
            (row["id"], target["id"]),
        ).fetchall()
        conn.execute("UPDATE rooms SET active_map_id = NULL WHERE id = %s", (row["id"],))
        conn.execute(
            "UPDATE room_members SET viewing_map_id = NULL WHERE room_id = %s AND viewing_map_id = %s",
            (row["id"], target["id"]),
        )
        conn.execute("DELETE FROM room_maps WHERE id = %s", (target["id"],))
        remaining = conn.execute(
            """
            SELECT id, name, image_url, sort_order, grid, tokens, layers, created_at
            FROM room_maps WHERE room_id = %s
            ORDER BY sort_order, created_at
            """,
            (row["id"],),
        ).fetchall()
        new_active = remaining[0]
        if not was_active:
            new_active = next(
                (m for m in remaining if str(m["id"]) == str(active["id"])),
                remaining[0],
            )
        conn.execute(
            "UPDATE rooms SET active_map_id = %s, grid = %s WHERE id = %s",
            (new_active["id"], db_pg.jsonb(_normalize_grid(new_active.get("grid"))), row["id"]),
        )
        # Reassign anyone whose viewing map was cleared.
        conn.execute(
            """
            UPDATE room_members
            SET viewing_map_id = %s
            WHERE room_id = %s AND viewing_map_id IS NULL
            """,
            (new_active["id"], row["id"]),
        )
        presence = _list_map_presence(conn, row["id"], fallback_map_id=new_active["id"])
        conn.commit()
    return {
        "activeMapId": str(new_active["id"]),
        "activeMap": _map_row_public(new_active, include_state=True),
        "maps": [_map_row_public(m, include_state=False) for m in remaining],
        "grid": _normalize_grid(new_active.get("grid")),
        "tokens": _normalize_tokens(new_active.get("tokens")),
        "layers": _normalize_layers(new_active.get("layers"), legacy_url=str(new_active.get("image_url") or "")),
        "switched": was_active,
        "presence": presence,
        "displacedLogins": [d["login"] for d in displaced],
    }


def put_room_view(user_id: str, slug: str, view: dict) -> Optional[dict]:
    """Save this account's camera — any member."""
    normalized = _normalize_view(view)
    if not normalized:
        raise ValueError("Некорректный вид")
    with db_pg.connect() as conn:
        room = _room_by_membership(conn, user_id, slug)
        if not room:
            return None
        conn.execute(
            """
            INSERT INTO room_views (room_id, user_id, view, updated_at)
            VALUES (%s, %s, %s, now())
            ON CONFLICT (room_id, user_id) DO UPDATE
              SET view = EXCLUDED.view, updated_at = now()
            """,
            (room["id"], user_id, db_pg.jsonb(normalized)),
        )
        conn.commit()
    return normalized


def create_invite(user_id: str, slug: str, role: str = ROLE_PLAYER) -> Optional[dict]:
    """Create an invite link token. Masters only. Invitees default to player."""
    import secrets

    role = ROLE_PLAYER if role not in VALID_ROLES else role
    # Invites always add as player for now (creator is master); keep param for future.
    role = ROLE_PLAYER
    with db_pg.connect() as conn:
        room = _room_by_membership(conn, user_id, slug)
        if not room or room["role"] != ROLE_MASTER:
            return None
        token = secrets.token_urlsafe(24)
        conn.execute(
            """
            INSERT INTO room_invites (token, room_id, created_by, role)
            VALUES (%s, %s, %s, %s)
            """,
            (token, room["id"], user_id, role),
        )
        conn.commit()
    return {"token": token, "role": role, "url": f"/invite/{token}"}


def list_invites(user_id: str, slug: str) -> Optional[list]:
    with db_pg.connect() as conn:
        room = _room_by_membership(conn, user_id, slug)
        if not room or room["role"] != ROLE_MASTER:
            return None
        rows = conn.execute(
            """
            SELECT token, role, created_at
            FROM room_invites
            WHERE room_id = %s AND revoked_at IS NULL
            ORDER BY created_at DESC
            """,
            (room["id"],),
        ).fetchall()
    return [
        {
            "token": r["token"],
            "role": r["role"],
            "url": f"/invite/{r['token']}",
            "created": r["created_at"].isoformat(timespec="seconds") if r["created_at"] else None,
        }
        for r in rows
    ]


def revoke_invite(user_id: str, slug: str, token: str) -> bool:
    with db_pg.connect() as conn:
        room = _room_by_membership(conn, user_id, slug)
        if not room or room["role"] != ROLE_MASTER:
            return False
        cur = conn.execute(
            """
            UPDATE room_invites
            SET revoked_at = now()
            WHERE token = %s AND room_id = %s AND revoked_at IS NULL
            """,
            (token, room["id"]),
        )
        conn.commit()
        return cur.rowcount > 0


def peek_invite(token: str) -> Optional[dict]:
    """Public preview of an invite (no join yet)."""
    with db_pg.connect() as conn:
        row = conn.execute(
            """
            SELECT i.token, i.role, i.revoked_at, r.slug, r.name
            FROM room_invites i
            JOIN rooms r ON r.id = i.room_id
            WHERE i.token = %s
            """,
            (token,),
        ).fetchone()
    if not row or row["revoked_at"] is not None:
        return None
    return {
        "token": row["token"],
        "role": row["role"],
        "roomSlug": row["slug"],
        "roomName": row["name"],
    }


def accept_invite(user_id: str, token: str) -> dict:
    """Join room via invite link. Returns room meta; raises ValueError on failure."""
    with db_pg.connect() as conn:
        inv = conn.execute(
            """
            SELECT i.token, i.role, i.revoked_at, i.room_id, r.slug, r.name
            FROM room_invites i
            JOIN rooms r ON r.id = i.room_id
            WHERE i.token = %s
            """,
            (token,),
        ).fetchone()
        if not inv or inv["revoked_at"] is not None:
            raise ValueError("Приглашение недействительно")
        role = inv["role"] if inv["role"] in VALID_ROLES else ROLE_PLAYER
        existing = conn.execute(
            """
            SELECT role FROM room_members
            WHERE room_id = %s AND user_id = %s
            """,
            (inv["room_id"], user_id),
        ).fetchone()
        if existing:
            # Already a member — just open the room, keep existing role.
            conn.commit()
            return {"slug": inv["slug"], "name": inv["name"], "role": existing["role"], "already": True}
        room_row = conn.execute(
            "SELECT id, active_map_id FROM rooms WHERE id = %s",
            (inv["room_id"],),
        ).fetchone()
        conn.execute(
            """
            INSERT INTO room_members (room_id, user_id, role, viewing_map_id)
            VALUES (%s, %s, %s, %s)
            """,
            (inv["room_id"], user_id, role, room_row["active_map_id"] if room_row else None),
        )
        conn.commit()
    return {"slug": inv["slug"], "name": inv["name"], "role": role, "already": False}


# --- Room media (YouTube playlist / synced playback) ---

DEFAULT_MEDIA = {
    "controlMode": "master",
    "playlist": [],
    "currentId": None,
    "status": "stopped",
    "position": 0.0,
    "updatedAt": 0.0,
    "revision": 0,
}
MAX_MEDIA_PLAYLIST = 80
YT_VIDEO_ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")


def _normalize_media(raw) -> dict:
    data = raw if isinstance(raw, dict) else {}
    mode = data.get("controlMode")
    if mode not in ("master", "everyone"):
        mode = "master"
    status = data.get("status")
    if status not in ("playing", "paused", "stopped"):
        status = "stopped"
    playlist = []
    seen = set()
    for item in data.get("playlist") or []:
        if not isinstance(item, dict):
            continue
        vid = str(item.get("videoId") or "").strip()
        if not YT_VIDEO_ID_RE.fullmatch(vid):
            continue
        tid = str(item.get("id") or "").strip() or str(uuid.uuid4())
        if tid in seen:
            continue
        seen.add(tid)
        title = " ".join(str(item.get("title") or vid).split())[:200] or vid
        added_by = str(item.get("addedBy") or "")[:64]
        playlist.append({
            "id": tid[:80],
            "videoId": vid,
            "title": title,
            "addedBy": added_by,
        })
        if len(playlist) >= MAX_MEDIA_PLAYLIST:
            break
    current_id = data.get("currentId")
    current_id = str(current_id) if current_id else None
    if current_id and not any(p["id"] == current_id for p in playlist):
        current_id = playlist[0]["id"] if playlist else None
    try:
        position = float(data.get("position", 0) or 0)
    except (TypeError, ValueError):
        position = 0.0
    position = max(0.0, min(position, 12 * 3600))
    try:
        updated_at = float(data.get("updatedAt", 0) or 0)
    except (TypeError, ValueError):
        updated_at = 0.0
    try:
        revision = int(data.get("revision", 0) or 0)
    except (TypeError, ValueError):
        revision = 0
    revision = max(0, revision)
    if status == "stopped":
        position = 0.0
    return {
        "controlMode": mode,
        "playlist": playlist,
        "currentId": current_id,
        "status": status,
        "position": position,
        "updatedAt": updated_at,
        "revision": revision,
    }


def parse_youtube_video_id(url_or_id: str) -> str:
    raw = (url_or_id or "").strip()
    if not raw:
        raise ValueError("Вставь ссылку на YouTube")
    if YT_VIDEO_ID_RE.fullmatch(raw):
        return raw
    if "://" not in raw:
        raw = "https://" + raw
    try:
        parsed = urllib.parse.urlparse(raw)
    except ValueError as e:
        raise ValueError("Некорректная ссылка") from e
    host = (parsed.hostname or "").lower()
    path = parsed.path or ""
    qs = urllib.parse.parse_qs(parsed.query or "")

    if host in ("youtu.be", "www.youtu.be"):
        cand = path.strip("/").split("/")[0]
        if YT_VIDEO_ID_RE.fullmatch(cand):
            return cand
    if "youtube.com" in host or "youtube-nocookie.com" in host:
        if "v" in qs and qs["v"]:
            cand = qs["v"][0]
            if YT_VIDEO_ID_RE.fullmatch(cand):
                return cand
        parts = [p for p in path.split("/") if p]
        if len(parts) >= 2 and parts[0] in ("embed", "shorts", "live", "v"):
            cand = parts[1]
            if YT_VIDEO_ID_RE.fullmatch(cand):
                return cand
        if len(parts) >= 1 and YT_VIDEO_ID_RE.fullmatch(parts[-1]):
            return parts[-1]
    raise ValueError("Не удалось распознать YouTube-ссылку")


def fetch_youtube_title(video_id: str) -> str:
    watch = "https://www.youtube.com/watch?v=" + video_id
    endpoints = [
        "https://www.youtube.com/oembed?format=json&url=" + urllib.parse.quote(watch, safe=""),
        "https://noembed.com/embed?url=" + urllib.parse.quote(watch, safe=""),
    ]
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/122.0.0.0 Safari/537.36"
        ),
        "Accept": "application/json",
    }
    for url in endpoints:
        try:
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=5) as resp:
                payload = json.loads(resp.read().decode("utf-8", errors="replace"))
            title = " ".join(str(payload.get("title") or "").split())
            if title:
                return title[:200]
        except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, json.JSONDecodeError, ValueError, OSError):
            continue
    return video_id


def get_room_media(user_id: str, slug: str) -> Optional[dict]:
    with db_pg.connect() as conn:
        row = _room_by_membership(conn, user_id, slug)
        if not row:
            return None
        return _normalize_media(row.get("media"))


def _media_index(playlist: list, track_id: Optional[str]) -> int:
    if not track_id:
        return -1
    for i, item in enumerate(playlist):
        if item["id"] == track_id:
            return i
    return -1


def _media_wall_position(media: dict) -> float:
    try:
        base = float(media.get("position") or 0)
    except (TypeError, ValueError):
        base = 0.0
    if media.get("status") != "playing":
        return max(0.0, base)
    try:
        updated = float(media.get("updatedAt") or 0)
    except (TypeError, ValueError):
        updated = 0.0
    if not updated:
        return max(0.0, base)
    return max(0.0, base + (time.time() - updated))


_MEDIA_UNSET = object()


def _bump_media(media: dict, *, status=None, position=None, current_id=_MEDIA_UNSET) -> dict:
    out = dict(media)
    # Keep the playback clock continuous when we only touch playlist/meta.
    if position is None and out.get("status") == "playing" and (status is None or status == "playing"):
        out["position"] = _media_wall_position(out)
    if status is not None:
        out["status"] = status
    if position is not None:
        out["position"] = max(0.0, float(position))
    if current_id is not _MEDIA_UNSET:
        out["currentId"] = current_id
    if out["status"] == "stopped":
        out["position"] = 0.0
    out["updatedAt"] = time.time()
    out["revision"] = int(out.get("revision") or 0) + 1
    return _normalize_media(out)


def apply_media_action(user_id: str, slug: str, login: str, action: str, body: Optional[dict] = None) -> dict:
    """Apply a media control action. Raises ValueError / PermissionError."""
    body = body if isinstance(body, dict) else {}
    action = str(action or "").strip()
    with db_pg.connect() as conn:
        row = _room_by_membership(conn, user_id, slug)
        if not row:
            raise PermissionError("forbidden")
        media = _normalize_media(row.get("media"))
        role = row["role"] if row["role"] in VALID_ROLES else ROLE_PLAYER

        if action == "setControlMode":
            if role != ROLE_MASTER:
                raise PermissionError("Только мастер может менять режим управления")
            mode = str(body.get("controlMode") or body.get("mode") or "").strip()
            if mode not in ("master", "everyone"):
                raise ValueError("controlMode: master или everyone")
            media = _bump_media({**media, "controlMode": mode})
        else:
            if media["controlMode"] == "master" and role != ROLE_MASTER:
                raise PermissionError("Управление плеером только у мастера")
            playlist = list(media["playlist"])
            current_id = media["currentId"]
            idx = _media_index(playlist, current_id)

            if action == "add":
                video_id = parse_youtube_video_id(str(body.get("url") or body.get("videoId") or ""))
                if len(playlist) >= MAX_MEDIA_PLAYLIST:
                    raise ValueError(f"Плейлист полон (макс. {MAX_MEDIA_PLAYLIST})")
                title = fetch_youtube_title(video_id)
                track = {
                    "id": str(uuid.uuid4()),
                    "videoId": video_id,
                    "title": title,
                    "addedBy": str(login or "")[:64],
                }
                playlist.append(track)
                media = {**media, "playlist": playlist}
                if not current_id:
                    media = _bump_media(media, current_id=track["id"], status="paused", position=0.0)
                else:
                    media = _bump_media(media)
            elif action == "remove":
                tid = str(body.get("id") or "").strip()
                if not tid:
                    raise ValueError("Нужен id трека")
                playlist = [p for p in playlist if p["id"] != tid]
                media = {**media, "playlist": playlist}
                if current_id == tid:
                    new_cur = playlist[min(max(idx, 0), len(playlist) - 1)]["id"] if playlist else None
                    media = _bump_media(
                        media,
                        current_id=new_cur,
                        status="paused" if new_cur else "stopped",
                        position=0.0,
                    )
                else:
                    media = _bump_media(media)
            elif action == "move":
                tid = str(body.get("id") or "").strip()
                try:
                    to_index = int(body.get("toIndex"))
                except (TypeError, ValueError) as e:
                    raise ValueError("Нужен toIndex") from e
                from_i = _media_index(playlist, tid)
                if from_i < 0:
                    raise ValueError("Трек не найден")
                to_index = max(0, min(to_index, len(playlist) - 1))
                item = playlist.pop(from_i)
                playlist.insert(to_index, item)
                media = _bump_media({**media, "playlist": playlist})
            elif action == "select":
                tid = str(body.get("id") or "").strip()
                if _media_index(playlist, tid) < 0:
                    raise ValueError("Трек не найден")
                play = bool(body.get("play", True))
                media = _bump_media(
                    media,
                    current_id=tid,
                    status="playing" if play else "paused",
                    position=0.0,
                )
            elif action == "play":
                if not playlist:
                    raise ValueError("Плейлист пуст")
                if not current_id:
                    current_id = playlist[0]["id"]
                pos = body.get("position", media["position"])
                try:
                    pos = float(pos)
                except (TypeError, ValueError):
                    pos = media["position"]
                media = _bump_media(media, current_id=current_id, status="playing", position=pos)
            elif action == "pause":
                pos = body.get("position", media["position"])
                try:
                    pos = float(pos)
                except (TypeError, ValueError):
                    pos = media["position"]
                media = _bump_media(media, status="paused", position=pos)
            elif action == "stop":
                media = _bump_media(media, status="stopped", position=0.0)
            elif action == "seek":
                try:
                    pos = float(body.get("position"))
                except (TypeError, ValueError) as e:
                    raise ValueError("Нужна position") from e
                st = media["status"] if media["status"] != "stopped" else "paused"
                media = _bump_media(media, status=st, position=pos)
            elif action == "next":
                if not playlist:
                    raise ValueError("Плейлист пуст")
                if idx < 0:
                    nxt = playlist[0]
                else:
                    nxt = playlist[(idx + 1) % len(playlist)]
                media = _bump_media(media, current_id=nxt["id"], status="playing", position=0.0)
            elif action == "prev":
                if not playlist:
                    raise ValueError("Плейлист пуст")
                if idx < 0:
                    nxt = playlist[0]
                else:
                    nxt = playlist[(idx - 1) % len(playlist)]
                media = _bump_media(media, current_id=nxt["id"], status="playing", position=0.0)
            else:
                raise ValueError("Неизвестное действие")

        media = _normalize_media(media)
        conn.execute(
            "UPDATE rooms SET media = %s WHERE id = %s",
            (db_pg.jsonb(media), row["id"]),
        )
        conn.commit()
        return media

