# -*- coding: utf-8 -*-
"""Login/password auth with HttpOnly session cookies."""
from __future__ import annotations

import os
import re
import secrets
from datetime import datetime, timedelta, timezone
from http.cookies import SimpleCookie
from typing import Optional

import bcrypt

import db_pg

SESSION_COOKIE = "sid"
SESSION_DAYS = 30
LOGIN_RE = re.compile(r"^[a-zA-Z0-9_]{3,32}$")


def session_secret() -> str:
    return (os.environ.get("SESSION_SECRET") or "dev-insecure-secret").strip()


def https_cookies() -> bool:
    return (os.environ.get("HTTPS") or "0").strip() in ("1", "true", "yes")


def hash_password(password: str) -> str:
    return bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt()).decode("ascii")


def verify_password(password: str, password_hash: str) -> bool:
    try:
        return bcrypt.checkpw(password.encode("utf-8"), password_hash.encode("ascii"))
    except (ValueError, TypeError):
        return False


def validate_login(login: str) -> Optional[str]:
    login = (login or "").strip()
    if not LOGIN_RE.fullmatch(login):
        return "Логин: 3–32 символа, латиница, цифры и _"
    return None


def validate_password(password: str) -> Optional[str]:
    if not password or len(password) < 6:
        return "Пароль не короче 6 символов"
    if len(password) > 200:
        return "Пароль слишком длинный"
    return None


def create_user(login: str, password: str) -> dict:
    err = validate_login(login) or validate_password(password)
    if err:
        raise ValueError(err)
    login = login.strip()
    with db_pg.connect() as conn:
        existing = conn.execute(
            "SELECT 1 FROM users WHERE lower(login)=lower(%s)", (login,)
        ).fetchone()
        if existing:
            raise ValueError("Такой логин уже занят")
        row = conn.execute(
            """
            INSERT INTO users (login, password_hash)
            VALUES (%s, %s)
            RETURNING id, login, created_at
            """,
            (login, hash_password(password)),
        ).fetchone()
        conn.commit()
        return _user_public(row)


def authenticate(login: str, password: str) -> Optional[dict]:
    with db_pg.connect() as conn:
        row = conn.execute(
            "SELECT id, login, password_hash, created_at FROM users WHERE lower(login)=lower(%s)",
            ((login or "").strip(),),
        ).fetchone()
    if not row or not verify_password(password, row["password_hash"]):
        return None
    return _user_public(row)


def create_session(user_id) -> str:
    sid = secrets.token_urlsafe(32)
    expires = datetime.now(timezone.utc) + timedelta(days=SESSION_DAYS)
    with db_pg.connect() as conn:
        conn.execute(
            "INSERT INTO sessions (id, user_id, expires_at) VALUES (%s, %s, %s)",
            (sid, user_id, expires),
        )
        conn.commit()
    return sid


def destroy_session(sid: Optional[str]) -> None:
    if not sid:
        return
    with db_pg.connect() as conn:
        conn.execute("DELETE FROM sessions WHERE id=%s", (sid,))
        conn.commit()


def user_from_session(sid: Optional[str]) -> Optional[dict]:
    if not sid:
        return None
    with db_pg.connect() as conn:
        row = conn.execute(
            """
            SELECT u.id, u.login, u.created_at, s.expires_at
            FROM sessions s
            JOIN users u ON u.id = s.user_id
            WHERE s.id = %s
            """,
            (sid,),
        ).fetchone()
        if not row:
            return None
        expires = row["expires_at"]
        if expires.tzinfo is None:
            expires = expires.replace(tzinfo=timezone.utc)
        if expires < datetime.now(timezone.utc):
            conn.execute("DELETE FROM sessions WHERE id=%s", (sid,))
            conn.commit()
            return None
    return _user_public(row)


def parse_sid(cookie_header: Optional[str]) -> Optional[str]:
    if not cookie_header:
        return None
    jar = SimpleCookie()
    try:
        jar.load(cookie_header)
    except Exception:
        return None
    morsel = jar.get(SESSION_COOKIE)
    return morsel.value if morsel else None


def set_cookie_header(sid: str) -> str:
    parts = [
        f"{SESSION_COOKIE}={sid}",
        "Path=/",
        "HttpOnly",
        "SameSite=Lax",
        f"Max-Age={SESSION_DAYS * 24 * 3600}",
    ]
    if https_cookies():
        parts.append("Secure")
    return "; ".join(parts)


def clear_cookie_header() -> str:
    parts = [
        f"{SESSION_COOKIE}=",
        "Path=/",
        "HttpOnly",
        "SameSite=Lax",
        "Max-Age=0",
    ]
    if https_cookies():
        parts.append("Secure")
    return "; ".join(parts)


def count_users() -> int:
    with db_pg.connect() as conn:
        row = conn.execute("SELECT COUNT(*) AS n FROM users").fetchone()
        return int(row["n"])


def _user_public(row: dict) -> dict:
    created = row.get("created_at")
    return {
        "id": str(row["id"]),
        "login": row["login"],
        "created": created.isoformat(timespec="seconds") if created else None,
    }
