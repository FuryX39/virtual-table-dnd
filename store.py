# -*- coding: utf-8 -*-
"""Character and room persistence in PostgreSQL (scoped by user_id)."""
from __future__ import annotations

import re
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

RESERVED_TOP = {"api", "img", "data", "text", "characters", "rooms", "home", "static", "login", "invite", "invites", "join", "knowledge", "bestiary", "js"}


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
    return {"mode": mode, "stroke": stroke, "show": show}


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


def _room_by_membership(conn, user_id: str, slug: str):
    return conn.execute(
        """
        SELECT r.id, r.slug, r.name, r.created_at, r.grid, r.user_id AS owner_id, m.role
        FROM rooms r
        JOIN room_members m ON m.room_id = r.id
        WHERE m.user_id = %s AND r.slug = %s
        ORDER BY m.joined_at DESC
        LIMIT 1
        """,
        (user_id, slug),
    ).fetchone()


def get_member_role(user_id: str, slug: str) -> Optional[str]:
    with db_pg.connect() as conn:
        row = _room_by_membership(conn, user_id, slug)
    return row["role"] if row else None


def get_room(user_id: str, slug: str) -> Optional[dict]:
    """Room meta + shared grid + this account's camera + membership."""
    with db_pg.connect() as conn:
        row = _room_by_membership(conn, user_id, slug)
        if not row:
            return None
        view_row = conn.execute(
            """
            SELECT view FROM room_views
            WHERE room_id = %s AND user_id = %s
            """,
            (row["id"], user_id),
        ).fetchone()
        members = conn.execute(
            """
            SELECT u.login, m.role, m.joined_at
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
    meta = _meta_from_row(row)
    meta["grid"] = _normalize_grid(row.get("grid"))
    meta["view"] = _normalize_view(view_row["view"]) if view_row else None
    meta["role"] = row["role"] if row["role"] in VALID_ROLES else ROLE_PLAYER
    meta["members"] = [
        {
            "login": m["login"],
            "role": m["role"],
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
        # Prefer globally unique slug so /rooms/<slug> is unambiguous for members.
        while conn.execute("SELECT 1 FROM rooms WHERE slug=%s", (slug,)).fetchone():
            slug = f"{base}-{n}"
            n += 1
        row = conn.execute(
            """
            INSERT INTO rooms (user_id, slug, name, grid)
            VALUES (%s, %s, %s, %s)
            RETURNING id, slug, name, created_at, grid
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
        conn.commit()
    meta = _meta_from_row(row)
    meta["grid"] = _normalize_grid(row.get("grid"))
    meta["view"] = None
    meta["role"] = ROLE_MASTER
    meta["members"] = []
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
    """Shared grid — masters only."""
    normalized = _normalize_grid(grid)
    with db_pg.connect() as conn:
        row = _room_by_membership(conn, user_id, slug)
        if not row or row["role"] != ROLE_MASTER:
            return None
        updated = conn.execute(
            """
            UPDATE rooms SET grid = %s
            WHERE id = %s
            RETURNING grid
            """,
            (db_pg.jsonb(normalized), row["id"]),
        ).fetchone()
        conn.commit()
    if not updated:
        return None
    return _normalize_grid(updated["grid"])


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
        conn.execute(
            """
            INSERT INTO room_members (room_id, user_id, role)
            VALUES (%s, %s, %s)
            """,
            (inv["room_id"], user_id, role),
        )
        conn.commit()
    return {"slug": inv["slug"], "name": inv["name"], "role": role, "already": False}
