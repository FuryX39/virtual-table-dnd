# -*- coding: utf-8 -*-
"""In-memory pub/sub for room realtime events (dice, chat, etc.)."""
from __future__ import annotations

import queue
import threading
import time
import uuid
from collections import defaultdict
from typing import Any, Optional

_lock = threading.Lock()
_subs: dict[str, list[queue.Queue]] = defaultdict(list)
_chat: dict[str, list[dict]] = defaultdict(list)

ALLOWED_SIDES = {4, 6, 8, 10, 12, 20, 100}
MAX_DICE_ENTRIES = 16
MAX_CHAT_MESSAGES = 250
MAX_CHAT_TEXT = 1000


def subscribe(slug: str) -> queue.Queue:
    q: queue.Queue = queue.Queue(maxsize=64)
    with _lock:
        _subs[slug].append(q)
    return q


def unsubscribe(slug: str, q: queue.Queue) -> None:
    with _lock:
        lst = _subs.get(slug)
        if not lst:
            return
        try:
            lst.remove(q)
        except ValueError:
            pass
        if not lst:
            _subs.pop(slug, None)


def publish(slug: str, event: dict) -> int:
    """Push event to all subscribers. Returns how many queues accepted it."""
    with _lock:
        targets = list(_subs.get(slug, []))
    sent = 0
    for q in targets:
        try:
            q.put_nowait(event)
            sent += 1
        except queue.Full:
            try:
                q.get_nowait()
            except queue.Empty:
                pass
            try:
                q.put_nowait(event)
                sent += 1
            except queue.Full:
                pass
    return sent


def normalize_dice_entries(raw: Any) -> list[dict]:
    if not isinstance(raw, list) or not raw:
        raise ValueError("Нужен список кубов")
    if len(raw) > MAX_DICE_ENTRIES:
        raise ValueError(f"Не больше {MAX_DICE_ENTRIES} кубов за раз")
    out = []
    for item in raw:
        if not isinstance(item, dict):
            raise ValueError("Некорректный куб")
        try:
            sides = int(item.get("sides"))
        except (TypeError, ValueError) as e:
            raise ValueError("Некорректные грани куба") from e
        if sides not in ALLOWED_SIDES:
            raise ValueError(f"Неподдерживаемый куб d{sides}")
        out.append({"sides": sides})
    return out


def build_dice_event(*, login: str, entries: list[dict], seed: int, roll_id: str) -> dict:
    return {
        "type": "dice",
        "scope": "table",
        "by": login,
        "id": roll_id,
        "seed": int(seed) & 0xFFFFFFFF,
        "entries": entries,
    }


def _trim_chat(slug: str) -> None:
    buf = _chat[slug]
    if len(buf) > MAX_CHAT_MESSAGES:
        del buf[: len(buf) - MAX_CHAT_MESSAGES]


def get_chat_history(slug: str) -> list[dict]:
    with _lock:
        return list(_chat.get(slug, []))


def build_chat_message(
    *,
    login: str,
    text: str,
    kind: str = "text",
    roll_id: Optional[str] = None,
) -> dict:
    kind = kind if kind in ("text", "dice") else "text"
    clean = " ".join(str(text or "").split())
    if not clean:
        raise ValueError("Пустое сообщение")
    if len(clean) > MAX_CHAT_TEXT:
        raise ValueError(f"Слишком длинное сообщение (макс. {MAX_CHAT_TEXT})")
    msg = {
        "id": str(uuid.uuid4()),
        "kind": kind,
        "login": str(login or "")[:64],
        "text": clean,
        "ts": time.time(),
    }
    if roll_id:
        msg["rollId"] = str(roll_id)[:80]
    return msg


def post_chat_message(slug: str, message: dict) -> dict:
    """Store and broadcast a chat message. Dedupes dice by rollId."""
    with _lock:
        buf = _chat[slug]
        roll_id = message.get("rollId")
        if message.get("kind") == "dice" and roll_id:
            for existing in reversed(buf):
                if existing.get("kind") == "dice" and existing.get("rollId") == roll_id:
                    return existing
        buf.append(message)
        _trim_chat(slug)
    publish(slug, {"type": "chat", "message": message})
    return message
