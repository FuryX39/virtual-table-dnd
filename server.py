# -*- coding: utf-8 -*-
"""D&D site server: static files, auth, Postgres characters/rooms, spells SQLite."""
from __future__ import annotations

import json
import os
import queue
import sqlite3
import urllib.parse
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import auth
import db_pg
import migrate_files
import room_events
import store

ROOT = Path(__file__).resolve().parent
DB_PATH = ROOT / "data" / "spells.db"
IMG_ROOT = ROOT / "img"
UPLOAD_DIR = IMG_ROOT / "uploads"
HOST = "0.0.0.0"
PORT = int(os.environ.get("PORT") or 8080)

# Character-scoped routing: every tab lives under /<slug>/<tab>.
CHARACTER_PAGES = {
    "lore": "lore.html",
    "sheet": "sheet.html",
    "sheet-legacy": "sheet-legacy.html",
    "spells": "spells.html",
    "md": "md.html",
}
DEFAULT_TAB = "sheet"
LEGACY_PAGES = {f"/{fname}": tab for tab, fname in CHARACTER_PAGES.items()}

CHAR_DOCS = store.CHAR_DOCS
DEFAULT_CHARACTER = "scarlax"  # only used for legacy /*.html redirects
RESERVED_TOP = store.RESERVED_TOP
# Top-level app pages (landing links here); each maps a clean path to an html file.
TOP_PAGES = {"characters": "characters.html", "rooms": "rooms.html", "login": "login.html"}
KNOWLEDGE_PAGES = {"spells": "spells.html", "bestiary": "bestiary.html"}

def load_dotenv(path: Path = ROOT / ".env") -> None:
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, val = line.partition("=")
        key = key.strip()
        val = val.strip().strip('"').strip("'")
        os.environ.setdefault(key, val)


load_dotenv()
ALLOWED_IMAGE_EXT = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".svg"}
MAX_UPLOAD_BYTES = 40 * 1024 * 1024


def normalize_class(name: str) -> str:
    import re
    name = (name or "").strip()
    if not name:
        return ""
    name = re.sub(r"\s*\(TCE\)\s*$", "", name, flags=re.I)
    name = re.sub(r"tce$", "", name, flags=re.I).strip()
    if not name:
        return ""
    return name[:1].upper() + name[1:]


def uniq_classes(names):
    out = []
    seen = set()
    for n in names:
        c = normalize_class(n)
        if c and c not in seen:
            seen.add(c)
            out.append(c)
    return out


def db():
    conn = sqlite3.connect(f"file:{DB_PATH.as_posix()}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def row_to_list_item(row, classes=None):
    return {
        "id": row["id"],
        "title": row["title"],
        "titleEn": row["title_en"],
        "level": row["level"],
        "levelLabel": row["level_label"],
        "school": row["school"],
        "components": row["components"],
        "concentration": bool(row["concentration"]),
        "ritual": bool(row["ritual"]),
        "castBucket": row["cast_bucket"],
        "source": row["source"],
        "classes": classes or [],
    }


def row_to_detail(row, classes, sources):
    return {
        **row_to_list_item(row, classes),
        "link": row["link"],
        "levelSchool": row["level_school"],
        "castingTime": row["casting_time"],
        "range": row["range"],
        "duration": row["duration"],
        "subclasses": row["subclasses"],
        "sources": sources,
        "hasV": bool(row["has_v"]),
        "hasS": bool(row["has_s"]),
        "hasM": bool(row["has_m"]),
        "descriptionHtml": row["description_html"],
    }


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(ROOT), **kwargs)

    def log_message(self, fmt, *args):
        # quieter console
        if str(args[0]).startswith("GET /api/") or str(args[1]).startswith("2"):
            super().log_message(fmt, *args)

    def end_headers(self):
        self.send_header("Cache-Control", "no-cache")
        super().end_headers()

    def _sid(self):
        return auth.parse_sid(self.headers.get("Cookie"))

    def _user(self):
        return auth.user_from_session(self._sid())

    def _require_user(self):
        user = self._user()
        if not user:
            self._json({"error": "Требуется вход"}, 401)
            return None
        return user

    def _set_session_cookie(self, sid: str):
        self.send_header("Set-Cookie", auth.set_cookie_header(sid))

    def _clear_session_cookie(self):
        self.send_header("Set-Cookie", auth.clear_cookie_header())

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        qs = urllib.parse.parse_qs(parsed.query)

        if path == "/api/health":
            return self._json({"ok": True, "db": DB_PATH.exists(), "postgres": True})

        if path == "/api/auth/me":
            return self._json({"user": self._user()})

        if path == "/api/images":
            user = self._require_user()
            if not user:
                return
            return self._api_list_images()

        if path == "/api/meta":
            return self._api_meta()

        if path == "/api/spells":
            return self._api_spells(qs)

        if path.startswith("/api/spells/"):
            spell_id = urllib.parse.unquote(path[len("/api/spells/") :]).strip("/")
            return self._api_spell(spell_id)

        if path == "/api/characters":
            user = self._require_user()
            if not user:
                return
            return self._json({"characters": store.list_characters(user["id"])})

        if path.startswith("/api/characters/"):
            parts = self._char_path_parts(path)
            if len(parts) == 2 and parts[1] == "export":
                return self._api_export_character(parts[0])
            return self._api_get_character(path)

        if path == "/api/rooms":
            user = self._require_user()
            if not user:
                return
            return self._json({"rooms": store.list_rooms(user["id"])})

        if path.startswith("/api/rooms/"):
            return self._api_get_room(path)

        if path == "/api/homebrew":
            user = self._require_user()
            if not user:
                return
            return self._json({"pages": store.list_homebrew(user["id"])})

        if path.startswith("/api/homebrew/"):
            return self._api_get_homebrew(path)

        if path == "/api/maps":
            user = self._require_user()
            if not user:
                return
            return self._json({"maps": store.list_world_maps(user["id"])})

        if path.startswith("/api/maps/"):
            return self._api_get_world_map(path)

        if path.startswith("/api/invites/"):
            return self._api_get_invite(path)

        # Legacy top-level *.html links -> default character routes.
        if path in LEGACY_PAGES:
            return self._redirect(f"/{DEFAULT_CHARACTER}/{LEGACY_PAGES[path]}")

        parts = [urllib.parse.unquote(seg) for seg in path.split("/") if seg]

        # Editor hub + standalone homebrew lore pages and world maps.
        # /editor → hub, /editor/homebrew → lore docs, /editor/maps → map list,
        # /editor/homebrew/<slug> → lore editor, /editor/maps/<slug> → map editor.
        if parts and parts[0] == "editor":
            if not self._user():
                return self._redirect("/login")
            if len(parts) == 1:
                self.path = "/editor.html" + (("?" + parsed.query) if parsed.query else "")
                return super().do_GET()
            if len(parts) == 2 and parts[1] == "homebrew":
                self.path = "/homebrew.html" + (("?" + parsed.query) if parsed.query else "")
                return super().do_GET()
            if len(parts) == 2 and parts[1] == "maps":
                self.path = "/maps.html" + (("?" + parsed.query) if parsed.query else "")
                return super().do_GET()
            if (
                len(parts) == 3
                and parts[1] == "homebrew"
                and self._is_slug_segment(parts[2])
            ):
                self.path = "/lore.html" + (("?" + parsed.query) if parsed.query else "")
                return super().do_GET()
            if (
                len(parts) == 3
                and parts[1] == "maps"
                and self._is_slug_segment(parts[2])
            ):
                self.path = "/map-editor.html" + (("?" + parsed.query) if parsed.query else "")
                return super().do_GET()
            return self._redirect("/editor")

        # Knowledge base — never treat "knowledge" as a character slug.
        if parts and parts[0] == "knowledge":
            if len(parts) == 1:
                self.path = "/knowledge.html" + (("?" + parsed.query) if parsed.query else "")
                return super().do_GET()
            if len(parts) == 2 and parts[1] in KNOWLEDGE_PAGES:
                self.path = "/" + KNOWLEDGE_PAGES[parts[1]] + (("?" + parsed.query) if parsed.query else "")
                return super().do_GET()
            return self._redirect("/knowledge")

        # Top-level app pages: /characters, /rooms, /login
        if len(parts) == 1 and parts[0] in TOP_PAGES:
            if parts[0] != "login" and not self._user():
                return self._redirect("/login")
            self.path = "/" + TOP_PAGES[parts[0]] + (("?" + parsed.query) if parsed.query else "")
            return super().do_GET()

        # /rooms/<slug> -> room detail page.
        if len(parts) == 2 and parts[0] == "rooms":
            if not self._user():
                return self._redirect("/login")
            self.path = "/room.html" + (("?" + parsed.query) if parsed.query else "")
            return super().do_GET()

        # /invite/<token> -> accept invite page.
        if len(parts) == 2 and parts[0] == "invite":
            self.path = "/invite.html" + (("?" + parsed.query) if parsed.query else "")
            return super().do_GET()

        # /<slug>/<tab> -> serve the matching page (URL stays character-scoped).
        if (
            len(parts) == 2
            and parts[1] in CHARACTER_PAGES
            and parts[0] not in RESERVED_TOP
            and self._is_slug_segment(parts[0])
        ):
            if not self._user():
                return self._redirect("/login")
            self.path = "/" + CHARACTER_PAGES[parts[1]] + (("?" + parsed.query) if parsed.query else "")
            return super().do_GET()

        # /<slug> -> character home (default tab).
        if len(parts) == 1 and parts[0] not in RESERVED_TOP and self._is_slug_segment(parts[0]):
            if not self._user():
                return self._redirect("/login")
            return self._redirect(f"/{urllib.parse.quote(parts[0])}/{DEFAULT_TAB}")

        return super().do_GET()

    def _is_slug_segment(self, seg: str) -> bool:
        """A URL segment that names a character, not a real file/dir or reserved word."""
        if not seg or "." in seg or seg in RESERVED_TOP:
            return False
        return not (ROOT / seg).exists()

    def do_PUT(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        if path.startswith("/api/characters/"):
            parts = self._char_path_parts(path)
            # PUT /api/characters/<slug> → rename; PUT /api/characters/<slug>/<doc> → save doc
            if len(parts) == 1:
                return self._api_rename_character(parts[0])
            return self._api_put_doc(path)
        if path.startswith("/api/homebrew/"):
            return self._api_put_homebrew(path)
        if path.startswith("/api/maps/"):
            return self._api_put_world_map(path)
        if path.startswith("/api/rooms/"):
            return self._api_put_room(path)
        self.send_error(404, "Not Found")

    def do_DELETE(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        if path.startswith("/api/characters/"):
            return self._api_delete_character(path)
        if path.startswith("/api/homebrew/"):
            return self._api_delete_homebrew(path)
        if path.startswith("/api/maps/"):
            return self._api_delete_world_map(path)
        if path.startswith("/api/rooms/"):
            return self._api_delete_room(path)
        self.send_error(404, "Not Found")

    def _read_json_body(self):
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        if length <= 0:
            return None
        raw = self.rfile.read(length)
        try:
            return json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return None

    def _char_path_parts(self, path):
        rest = path[len("/api/characters/"):]
        return [urllib.parse.unquote(seg) for seg in rest.split("/") if seg]

    def _api_get_character(self, path):
        user = self._require_user()
        if not user:
            return
        parts = self._char_path_parts(path)
        if not parts:
            return self._json({"characters": store.list_characters(user["id"])})
        slug = parts[0]
        if not store.is_safe_slug(slug):
            return self._json({"error": "bad slug"}, 400)
        if len(parts) == 1:
            meta = store.get_character(user["id"], slug)
            return self._json(meta, 200 if meta else 404)
        doc = parts[1]
        if doc not in CHAR_DOCS:
            return self._json({"error": "unknown doc"}, 404)
        data = store.get_doc(user["id"], slug, doc)
        if data is None:
            return self._json({"error": "not found"}, 404)
        return self._json(data)

    def _api_create_character(self):
        user = self._require_user()
        if not user:
            return
        body = self._read_json_body() or {}
        try:
            meta = store.create_character(user["id"], str(body.get("name") or ""))
        except ValueError as e:
            return self._json({"error": str(e)}, 400)
        return self._json(meta, 201)

    def _api_export_character(self, slug):
        user = self._require_user()
        if not user:
            return
        if not store.is_safe_slug(slug):
            return self._json({"error": "bad slug"}, 400)
        payload = store.export_character(user["id"], slug)
        if not payload:
            return self._json({"error": "not found"}, 404)
        return self._json(payload)

    def _api_import_character(self):
        user = self._require_user()
        if not user:
            return
        body = self._read_json_body()
        if body is None:
            return self._json({"error": "bad json"}, 400)
        try:
            meta = store.import_character(user["id"], body)
        except ValueError as e:
            return self._json({"error": str(e)}, 400)
        except Exception as e:  # noqa: BLE001
            print(f"import_character failed: {e}", flush=True)
            return self._json({"error": "import failed", "detail": str(e)}, 500)
        return self._json(meta, 201)

    def _api_rename_character(self, slug):
        user = self._require_user()
        if not user:
            return
        if not store.is_safe_slug(slug):
            return self._json({"error": "bad slug"}, 400)
        body = self._read_json_body() or {}
        try:
            meta = store.rename_character(user["id"], slug, str(body.get("name") or ""))
        except ValueError as e:
            return self._json({"error": str(e)}, 400)
        if not meta:
            return self._json({"error": "not found"}, 404)
        return self._json(meta)

    def _api_put_doc(self, path):
        user = self._require_user()
        if not user:
            return
        parts = self._char_path_parts(path)
        if len(parts) < 2:
            return self._json({"error": "bad path"}, 400)
        slug, doc = parts[0], parts[1]
        if not store.is_safe_slug(slug) or doc not in CHAR_DOCS:
            return self._json({"error": "bad target", "doc": doc, "allowed": sorted(CHAR_DOCS)}, 400)
        body = self._read_json_body()
        if body is None:
            return self._json({"error": "bad json"}, 400)
        try:
            store.put_doc(user["id"], slug, doc, body)
        except ValueError as e:
            return self._json({"error": str(e)}, 400)
        except Exception as e:  # noqa: BLE001 — surface DB errors to client/logs
            print(f"put_doc failed: {e}", flush=True)
            return self._json({"error": "save failed", "detail": str(e)}, 500)
        return self._json({"ok": True})

    def _api_delete_character(self, path):
        user = self._require_user()
        if not user:
            return
        parts = self._char_path_parts(path)
        if not parts:
            return self._json({"error": "bad path"}, 400)
        slug = parts[0]
        if not store.is_safe_slug(slug):
            return self._json({"error": "bad slug"}, 400)
        store.delete_character(user["id"], slug)
        return self._json({"ok": True})

    def _homebrew_path_parts(self, path):
        rest = path[len("/api/homebrew/"):]
        return [urllib.parse.unquote(seg) for seg in rest.split("/") if seg]

    def _api_get_homebrew(self, path):
        user = self._require_user()
        if not user:
            return
        parts = self._homebrew_path_parts(path)
        if not parts:
            return self._json({"pages": store.list_homebrew(user["id"])})
        slug = parts[0]
        if not store.is_safe_slug(slug):
            return self._json({"error": "bad slug"}, 400)
        meta = store.get_homebrew(user["id"], slug)
        if not meta:
            return self._json({"error": "not found"}, 404)
        if len(parts) == 1:
            return self._json(meta)
        if len(parts) == 2 and parts[1] == "lore":
            data = store.get_homebrew_doc(user["id"], slug)
            if data is None:
                return self._json({"error": "not found"}, 404)
            return self._json(data)
        return self._json({"error": "not found"}, 404)

    def _api_create_homebrew(self):
        user = self._require_user()
        if not user:
            return
        body = self._read_json_body() or {}
        try:
            meta = store.create_homebrew(user["id"], str(body.get("name") or ""))
        except ValueError as e:
            return self._json({"error": str(e)}, 400)
        return self._json(meta, 201)

    def _api_put_homebrew(self, path):
        user = self._require_user()
        if not user:
            return
        parts = self._homebrew_path_parts(path)
        if not parts:
            return self._json({"error": "bad path"}, 400)
        slug = parts[0]
        if not store.is_safe_slug(slug):
            return self._json({"error": "bad slug"}, 400)
        body = self._read_json_body()
        if body is None:
            return self._json({"error": "bad json"}, 400)
        if len(parts) == 1:
            try:
                meta = store.rename_homebrew(user["id"], slug, str(body.get("name") or ""))
            except ValueError as e:
                return self._json({"error": str(e)}, 400)
            if not meta:
                return self._json({"error": "not found"}, 404)
            return self._json(meta)
        if len(parts) == 2 and parts[1] == "lore":
            try:
                store.put_homebrew_doc(user["id"], slug, body)
            except ValueError as e:
                return self._json({"error": str(e)}, 400)
            except Exception as e:  # noqa: BLE001
                print(f"put_homebrew_doc failed: {e}", flush=True)
                return self._json({"error": "save failed", "detail": str(e)}, 500)
            return self._json({"ok": True})
        return self._json({"error": "not found"}, 404)

    def _api_delete_homebrew(self, path):
        user = self._require_user()
        if not user:
            return
        parts = self._homebrew_path_parts(path)
        if not parts:
            return self._json({"error": "bad path"}, 400)
        slug = parts[0]
        if not store.is_safe_slug(slug):
            return self._json({"error": "bad slug"}, 400)
        store.delete_homebrew(user["id"], slug)
        return self._json({"ok": True})

    EMPTY_WORLD_MAP = {
        "v": 1,
        "size": 2048,
        "landPng": "",
        "cities": [],
        "view": None,
    }

    def _world_map_path_parts(self, path):
        rest = path[len("/api/maps/"):]
        return [urllib.parse.unquote(seg) for seg in rest.split("/") if seg]

    def _api_get_world_map(self, path):
        user = self._require_user()
        if not user:
            return
        parts = self._world_map_path_parts(path)
        if not parts:
            return self._json({"maps": store.list_world_maps(user["id"])})
        slug = parts[0]
        if not store.is_safe_slug(slug):
            return self._json({"error": "bad slug"}, 400)
        meta = store.get_world_map(user["id"], slug)
        if not meta:
            return self._json({"error": "not found"}, 404)
        if len(parts) == 1:
            return self._json(meta)
        if len(parts) == 2 and parts[1] == "doc":
            data = store.get_world_map_doc(user["id"], slug)
            if data is None:
                return self._json(dict(self.EMPTY_WORLD_MAP))
            return self._json(data)
        return self._json({"error": "not found"}, 404)

    def _api_create_world_map(self):
        user = self._require_user()
        if not user:
            return
        body = self._read_json_body() or {}
        try:
            meta = store.create_world_map(user["id"], str(body.get("name") or ""))
        except ValueError as e:
            return self._json({"error": str(e)}, 400)
        return self._json(meta, 201)

    def _api_put_world_map(self, path):
        user = self._require_user()
        if not user:
            return
        parts = self._world_map_path_parts(path)
        if not parts:
            return self._json({"error": "bad path"}, 400)
        slug = parts[0]
        if not store.is_safe_slug(slug):
            return self._json({"error": "bad slug"}, 400)
        body = self._read_json_body()
        if body is None:
            return self._json({"error": "bad json"}, 400)
        if len(parts) == 1:
            try:
                meta = store.rename_world_map(user["id"], slug, str(body.get("name") or ""))
            except ValueError as e:
                return self._json({"error": str(e)}, 400)
            if not meta:
                return self._json({"error": "not found"}, 404)
            return self._json(meta)
        if len(parts) == 2 and parts[1] == "doc":
            try:
                store.put_world_map_doc(user["id"], slug, body)
            except ValueError as e:
                return self._json({"error": str(e)}, 400)
            except Exception as e:  # noqa: BLE001
                print(f"put_world_map_doc failed: {e}", flush=True)
                return self._json({"error": "save failed", "detail": str(e)}, 500)
            return self._json({"ok": True})
        return self._json({"error": "not found"}, 404)

    def _api_delete_world_map(self, path):
        user = self._require_user()
        if not user:
            return
        parts = self._world_map_path_parts(path)
        if not parts:
            return self._json({"error": "bad path"}, 400)
        slug = parts[0]
        if not store.is_safe_slug(slug):
            return self._json({"error": "bad slug"}, 400)
        store.delete_world_map(user["id"], slug)
        return self._json({"ok": True})

    def _api_get_room(self, path):
        user = self._require_user()
        if not user:
            return
        rest = path[len("/api/rooms/"):]
        parts = [urllib.parse.unquote(seg) for seg in rest.split("/") if seg]
        if not parts:
            return self._json({"rooms": store.list_rooms(user["id"])})
        slug = parts[0]
        if not store.is_safe_slug(slug):
            return self._json({"error": "bad slug"}, 400)
        if len(parts) == 1:
            meta = store.get_room(user["id"], slug)
            return self._json(meta, 200 if meta else 404)
        if parts[1] == "invites":
            invites = store.list_invites(user["id"], slug)
            if invites is None:
                return self._json({"error": "forbidden"}, 403)
            return self._json({"invites": invites})
        if parts[1] == "events":
            return self._api_room_events(slug)
        return self._json({"error": "not found"}, 404)

    def _api_room_events(self, slug):
        """SSE stream of room events (table dice, …)."""
        user = self._require_user()
        if not user:
            return
        if not store.is_safe_slug(slug):
            return self._json({"error": "bad slug"}, 400)
        if not store.get_member_role(user["id"], slug):
            return self._json({"error": "forbidden"}, 403)

        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache, no-transform")
        self.send_header("Connection", "keep-alive")
        self.send_header("X-Accel-Buffering", "no")
        self.end_headers()

        q = room_events.subscribe(slug)
        try:
            hello = json.dumps({"type": "hello", "login": user["login"]}, ensure_ascii=False)
            self.wfile.write(f"data: {hello}\n\n".encode("utf-8"))
            self.wfile.flush()
            history = room_events.get_chat_history(slug)
            if history:
                hist = json.dumps(
                    {"type": "chat-history", "messages": history},
                    ensure_ascii=False,
                )
                self.wfile.write(f"data: {hist}\n\n".encode("utf-8"))
                self.wfile.flush()
            media = store.get_room_media(user["id"], slug)
            if media is not None:
                media_ev = json.dumps({"type": "media", "media": media}, ensure_ascii=False)
                self.wfile.write(f"data: {media_ev}\n\n".encode("utf-8"))
                self.wfile.flush()
            while True:
                try:
                    ev = q.get(timeout=20)
                except queue.Empty:
                    try:
                        self.wfile.write(b": ping\n\n")
                        self.wfile.flush()
                    except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                        break
                    continue
                try:
                    payload = json.dumps(ev, ensure_ascii=False)
                    self.wfile.write(f"data: {payload}\n\n".encode("utf-8"))
                    self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                    break
        finally:
            room_events.unsubscribe(slug, q)

    def _api_room_dice(self, slug):
        user = self._require_user()
        if not user:
            return
        if not store.is_safe_slug(slug):
            return self._json({"error": "bad slug"}, 400)
        if not store.get_member_role(user["id"], slug):
            return self._json({"error": "forbidden"}, 403)
        body = self._read_json_body() or {}
        try:
            entries = room_events.normalize_dice_entries(body.get("entries"))
            seed = int(body.get("seed"))
            roll_id = str(body.get("id") or "").strip()
            if not roll_id or len(roll_id) > 80:
                raise ValueError("Нужен id броска")
        except (TypeError, ValueError) as e:
            return self._json({"error": str(e)}, 400)
        event = room_events.build_dice_event(
            login=user["login"],
            entries=entries,
            seed=seed,
            roll_id=roll_id,
        )
        room_events.publish(slug, event)
        return self._json({"ok": True, "event": event})

    def _api_room_chat(self, slug):
        user = self._require_user()
        if not user:
            return
        if not store.is_safe_slug(slug):
            return self._json({"error": "bad slug"}, 400)
        if not store.get_member_role(user["id"], slug):
            return self._json({"error": "forbidden"}, 403)
        body = self._read_json_body() or {}
        kind = str(body.get("kind") or "text")
        try:
            msg = room_events.build_chat_message(
                login=user["login"],
                text=str(body.get("text") or ""),
                kind=kind,
                roll_id=str(body.get("rollId") or body.get("roll_id") or "") or None,
            )
        except ValueError as e:
            return self._json({"error": str(e)}, 400)
        stored = room_events.post_chat_message(slug, msg)
        return self._json({"ok": True, "message": stored})

    def _api_room_media(self, slug):
        user = self._require_user()
        if not user:
            return
        if not store.is_safe_slug(slug):
            return self._json({"error": "bad slug"}, 400)
        if not store.get_member_role(user["id"], slug):
            return self._json({"error": "forbidden"}, 403)
        body = self._read_json_body() or {}
        action = str(body.get("action") or "").strip()
        try:
            media = store.apply_media_action(
                user["id"],
                slug,
                user["login"],
                action,
                body,
            )
        except PermissionError as e:
            return self._json({"error": str(e) or "forbidden"}, 403)
        except ValueError as e:
            return self._json({"error": str(e)}, 400)
        except Exception as e:
            print(f"media action failed: {e}", flush=True)
            return self._json({"error": "Ошибка сервера при обновлении плеера"}, 500)
        room_events.publish(slug, {"type": "media", "media": media, "by": user["login"]})
        return self._json({"ok": True, "media": media})

    def _api_get_invite(self, path):
        rest = path[len("/api/invites/"):]
        parts = [urllib.parse.unquote(seg) for seg in rest.split("/") if seg]
        if not parts:
            return self._json({"error": "bad path"}, 400)
        preview = store.peek_invite(parts[0])
        if not preview:
            return self._json({"error": "Приглашение недействительно"}, 404)
        return self._json(preview)

    def _api_put_room(self, path):
        user = self._require_user()
        if not user:
            return
        rest = path[len("/api/rooms/"):]
        parts = [urllib.parse.unquote(seg) for seg in rest.split("/") if seg]
        if len(parts) < 2:
            return self._json({"error": "bad path"}, 400)
        slug, kind = parts[0], parts[1]
        if not store.is_safe_slug(slug):
            return self._json({"error": "bad slug"}, 400)
        body = self._read_json_body()
        if body is None or not isinstance(body, dict):
            return self._json({"error": "bad json"}, 400)
        if kind == "grid":
            grid = store.put_room_grid(user["id"], slug, body)
            if grid is None:
                return self._json({"error": "forbidden"}, 403)
            room_events.publish(
                slug,
                {
                    "type": "map-grid",
                    "grid": grid,
                    "mapId": grid.get("mapId"),
                    "by": user["login"],
                },
            )
            return self._json({"ok": True, "grid": grid})
        if kind == "tokens":
            try:
                updated = store.put_room_tokens(
                    user["id"],
                    slug,
                    body.get("tokens"),
                    map_id=body.get("mapId") or body.get("map_id"),
                )
            except ValueError as e:
                return self._json({"error": str(e)}, 400)
            if updated is None:
                return self._json({"error": "forbidden"}, 403)
            return self._json({"ok": True, "map": updated})
        if kind == "layers":
            try:
                updated = store.put_room_layers(
                    user["id"],
                    slug,
                    body.get("layers"),
                    map_id=body.get("mapId") or body.get("map_id"),
                )
            except ValueError as e:
                return self._json({"error": str(e)}, 400)
            if updated is None:
                return self._json({"error": "forbidden"}, 403)
            room_events.publish(
                slug,
                {
                    "type": "map-layers",
                    "mapId": updated["id"],
                    "layers": updated.get("layers") or [],
                    "by": user["login"],
                },
            )
            return self._json({"ok": True, "map": updated})
        if kind == "view":
            try:
                view = store.put_room_view(user["id"], slug, body)
            except ValueError as e:
                return self._json({"error": str(e)}, 400)
            if view is None:
                return self._json({"error": "not found"}, 404)
            return self._json({"ok": True, "view": view})
        if kind == "maps":
            # PUT /api/rooms/<slug>/maps → set active {mapId} OR rename {mapId, name}
            if body.get("name") is not None and (body.get("mapId") or body.get("map_id")):
                try:
                    renamed = store.rename_room_map(
                        user["id"],
                        slug,
                        str(body.get("mapId") or body.get("map_id") or ""),
                        str(body.get("name") or ""),
                    )
                except ValueError as e:
                    return self._json({"error": str(e)}, 400)
                if renamed is None:
                    return self._json({"error": "forbidden"}, 403)
                room_events.publish(
                    slug,
                    {
                        "type": "map-rename",
                        "mapId": renamed["id"],
                        "name": renamed["name"],
                        "by": user["login"],
                    },
                )
                return self._json({"ok": True, "map": renamed})
            try:
                if body.get("summonPlayers") or body.get("summon_players"):
                    result = store.summon_players_to_map(
                        user["id"], slug, str(body.get("mapId") or body.get("map_id") or "")
                    )
                    if result is None:
                        return self._json({"error": "forbidden"}, 403)
                    room_events.publish(
                        slug,
                        {
                            "type": "map-goto",
                            "mapId": result["mapId"],
                            "activeMap": result["activeMap"],
                            "presence": result["presence"],
                            "logins": result["logins"],
                            "by": user["login"],
                        },
                    )
                    return self._json({"ok": True, **result})
                result = store.set_active_map(
                    user["id"], slug, str(body.get("mapId") or body.get("map_id") or "")
                )
            except ValueError as e:
                return self._json({"error": str(e)}, 400)
            if result is None:
                return self._json({"error": "forbidden"}, 403)
            room_events.publish(
                slug,
                {
                    "type": "map-presence",
                    "presence": result.get("presence") or [],
                    "by": user["login"],
                    "viewerMapId": result["activeMapId"],
                },
            )
            return self._json({"ok": True, **result})
        return self._json({"error": "unknown target"}, 404)

    def _api_create_room(self):
        user = self._require_user()
        if not user:
            return
        body = self._read_json_body() or {}
        try:
            meta = store.create_room(user["id"], str(body.get("name") or ""))
        except ValueError as e:
            return self._json({"error": str(e)}, 400)
        return self._json(meta, 201)

    def _api_create_invite(self, slug):
        user = self._require_user()
        if not user:
            return
        if not store.is_safe_slug(slug):
            return self._json({"error": "bad slug"}, 400)
        invite = store.create_invite(user["id"], slug)
        if invite is None:
            return self._json({"error": "Только мастер может создавать приглашения"}, 403)
        return self._json(invite, 201)

    def _api_accept_invite(self, token):
        user = self._require_user()
        if not user:
            return
        try:
            result = store.accept_invite(user["id"], token)
        except ValueError as e:
            return self._json({"error": str(e)}, 400)
        return self._json(result)

    def _api_delete_room(self, path):
        user = self._require_user()
        if not user:
            return
        rest = path[len("/api/rooms/"):]
        parts = [urllib.parse.unquote(seg) for seg in rest.split("/") if seg]
        if not parts:
            return self._json({"error": "bad path"}, 400)
        slug = parts[0]
        if not store.is_safe_slug(slug):
            return self._json({"error": "bad slug"}, 400)
        if len(parts) >= 2 and parts[1] == "invites":
            if len(parts) < 3:
                return self._json({"error": "bad path"}, 400)
            ok = store.revoke_invite(user["id"], slug, parts[2])
            if not ok:
                return self._json({"error": "forbidden"}, 403)
            return self._json({"ok": True})
        if len(parts) >= 2 and parts[1] == "maps":
            if len(parts) < 3:
                return self._json({"error": "bad path"}, 400)
            try:
                result = store.delete_room_map(user["id"], slug, parts[2])
            except ValueError as e:
                return self._json({"error": str(e)}, 400)
            if result is None:
                return self._json({"error": "forbidden"}, 403)
            room_events.publish(
                slug,
                {
                    "type": "map-presence",
                    "presence": result.get("presence") or [],
                    "by": user["login"],
                },
            )
            displaced = result.get("displacedLogins") or []
            if displaced:
                room_events.publish(
                    slug,
                    {
                        "type": "map-goto",
                        "mapId": result["activeMapId"],
                        "activeMap": result["activeMap"],
                        "presence": result.get("presence") or [],
                        "logins": displaced,
                        "by": user["login"],
                    },
                )
            return self._json({"ok": True, **result})
        if not store.delete_room(user["id"], slug):
            return self._json({"error": "forbidden"}, 403)
        return self._json({"ok": True})

    def _api_register(self):
        body = self._read_json_body() or {}
        login = str(body.get("login") or "")
        password = str(body.get("password") or "")
        first = auth.count_users() == 0
        try:
            user = auth.create_user(login, password)
        except ValueError as e:
            return self._json({"error": str(e)}, 400)
        if first:
            try:
                migrate_files.migrate_files_to_user(user["id"])
            except Exception as e:
                print(f"migrate_files failed: {e}", flush=True)
        sid = auth.create_session(user["id"])
        raw = json.dumps({"user": user, "migrated": first}, ensure_ascii=False).encode("utf-8")
        self.send_response(201)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self._set_session_cookie(sid)
        self.end_headers()
        self.wfile.write(raw)

    def _api_login(self):
        body = self._read_json_body() or {}
        user = auth.authenticate(str(body.get("login") or ""), str(body.get("password") or ""))
        if not user:
            return self._json({"error": "Неверный логин или пароль"}, 401)
        sid = auth.create_session(user["id"])
        raw = json.dumps({"user": user}, ensure_ascii=False).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self._set_session_cookie(sid)
        self.end_headers()
        self.wfile.write(raw)

    def _api_logout(self):
        auth.destroy_session(self._sid())
        raw = json.dumps({"ok": True}, ensure_ascii=False).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self._clear_session_cookie()
        self.end_headers()
        self.wfile.write(raw)

    def _redirect(self, location, status=302):
        self.send_response(status)
        self.send_header("Location", location)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_POST(self):
        parsed = urllib.parse.urlparse(self.path)
        if parsed.path == "/api/auth/register":
            return self._api_register()
        if parsed.path == "/api/auth/login":
            return self._api_login()
        if parsed.path == "/api/auth/logout":
            return self._api_logout()
        if parsed.path == "/api/upload-image":
            user = self._require_user()
            if not user:
                return
            return self._api_upload_image(parsed)
        if parsed.path == "/api/characters":
            return self._api_create_character()
        if parsed.path == "/api/characters/import":
            return self._api_import_character()
        if parsed.path == "/api/rooms":
            return self._api_create_room()
        if parsed.path == "/api/homebrew":
            return self._api_create_homebrew()
        if parsed.path == "/api/maps":
            return self._api_create_world_map()
        # POST /api/rooms/<slug>/maps — create map
        if parsed.path.startswith("/api/rooms/") and parsed.path.endswith("/maps"):
            rest = parsed.path[len("/api/rooms/"):]
            parts = [urllib.parse.unquote(seg) for seg in rest.split("/") if seg]
            if len(parts) == 2 and parts[1] == "maps":
                return self._api_create_room_map(parts[0])
        # POST /api/rooms/<slug>/dice
        if parsed.path.startswith("/api/rooms/") and parsed.path.endswith("/dice"):
            rest = parsed.path[len("/api/rooms/"):]
            parts = [urllib.parse.unquote(seg) for seg in rest.split("/") if seg]
            if len(parts) == 2 and parts[1] == "dice":
                return self._api_room_dice(parts[0])
        # POST /api/rooms/<slug>/chat
        if parsed.path.startswith("/api/rooms/") and parsed.path.endswith("/chat"):
            rest = parsed.path[len("/api/rooms/"):]
            parts = [urllib.parse.unquote(seg) for seg in rest.split("/") if seg]
            if len(parts) == 2 and parts[1] == "chat":
                return self._api_room_chat(parts[0])
        # POST /api/rooms/<slug>/media
        if parsed.path.startswith("/api/rooms/") and parsed.path.endswith("/media"):
            rest = parsed.path[len("/api/rooms/"):]
            parts = [urllib.parse.unquote(seg) for seg in rest.split("/") if seg]
            if len(parts) == 2 and parts[1] == "media":
                return self._api_room_media(parts[0])
        # POST /api/rooms/<slug>/invites
        if parsed.path.startswith("/api/rooms/") and parsed.path.endswith("/invites"):
            rest = parsed.path[len("/api/rooms/"):]
            parts = [urllib.parse.unquote(seg) for seg in rest.split("/") if seg]
            if len(parts) == 2 and parts[1] == "invites":
                return self._api_create_invite(parts[0])
        # POST /api/invites/<token>/accept
        if parsed.path.startswith("/api/invites/") and parsed.path.endswith("/accept"):
            rest = parsed.path[len("/api/invites/"):]
            parts = [urllib.parse.unquote(seg) for seg in rest.split("/") if seg]
            if len(parts) == 2 and parts[1] == "accept":
                return self._api_accept_invite(parts[0])
        self.send_error(404, "Not Found")

    def _api_create_room_map(self, slug):
        user = self._require_user()
        if not user:
            return
        if not store.is_safe_slug(slug):
            return self._json({"error": "bad slug"}, 400)
        body = self._read_json_body() or {}
        try:
            created = store.create_room_map(
                user["id"],
                slug,
                str(body.get("name") or ""),
            )
        except ValueError as e:
            return self._json({"error": str(e)}, 400)
        if created is None:
            return self._json({"error": "forbidden"}, 403)
        return self._json({"ok": True, "map": created}, 201)

    def _safe_image_name(self, name: str) -> str:
        name = Path(name or "image.png").name
        name = name.replace("\x00", "").strip() or "image.png"
        stem = "".join(ch if (ch.isalnum() or ch in "-_. ") else "_" for ch in Path(name).stem)
        stem = stem.strip(" ._")[:80] or "image"
        ext = Path(name).suffix.lower()
        if ext not in ALLOWED_IMAGE_EXT:
            ext = ".png"
        return stem + ext

    def _api_list_images(self):
        files = []
        if IMG_ROOT.exists():
            for p in IMG_ROOT.rglob("*"):
                if not p.is_file():
                    continue
                if p.suffix.lower() not in ALLOWED_IMAGE_EXT:
                    continue
                try:
                    rel = p.relative_to(ROOT).as_posix()
                except ValueError:
                    continue
                files.append(rel)
        files.sort(key=lambda s: s.casefold())
        return self._json({"ok": True, "images": files})

    def _api_upload_image(self, parsed):
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        if length <= 0:
            return self._json({"error": "Пустой файл"}, 400)
        if length > MAX_UPLOAD_BYTES:
            return self._json({"error": f"Файл больше {MAX_UPLOAD_BYTES // (1024 * 1024)} МБ"}, 400)

        qs = urllib.parse.parse_qs(parsed.query)
        raw_name = (qs.get("name") or ["image.png"])[0]
        safe_name = self._safe_image_name(urllib.parse.unquote(raw_name))
        UPLOAD_DIR.mkdir(parents=True, exist_ok=True)

        dest = UPLOAD_DIR / safe_name
        if dest.exists():
            stem = dest.stem
            ext = dest.suffix
            n = 2
            while True:
                cand = UPLOAD_DIR / f"{stem}-{n}{ext}"
                if not cand.exists():
                    dest = cand
                    break
                n += 1

        data = self.rfile.read(length)
        dest.write_bytes(data)
        rel = dest.relative_to(ROOT).as_posix()
        return self._json({"ok": True, "url": rel, "path": rel, "bytes": len(data)})

    def _json(self, payload, status=200):
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _api_meta(self):
        if not DB_PATH.exists():
            return self._json({"error": "База data/spells.db не найдена. Запустите build_spells_db.py"}, 500)
        with db() as conn:
            info = conn.execute("SELECT value FROM meta WHERE key='info'").fetchone()
            filters = conn.execute("SELECT value FROM meta WHERE key='filters'").fetchone()
            count = conn.execute("SELECT COUNT(*) AS n FROM spells").fetchone()["n"]
            # refresh filter lists from DB (authoritative)
            schools = [r[0] for r in conn.execute(
                "SELECT DISTINCT school FROM spells WHERE school != '' ORDER BY school COLLATE NOCASE"
            )]
            classes = uniq_classes(
                r[0] for r in conn.execute("SELECT DISTINCT class_name FROM spell_classes")
            )
            classes.sort(key=lambda s: s.casefold())
            sources = [r[0] for r in conn.execute(
                "SELECT DISTINCT source_name FROM spell_sources ORDER BY source_name COLLATE NOCASE"
            )]
            cast_times = json.loads(filters["value"]).get("castTimes") if filters else []
            meta = json.loads(info["value"]) if info else {}
            meta["count"] = count
            return self._json({
                "meta": meta,
                "filters": {
                    "levels": list(range(0, 10)),
                    "schools": schools,
                    "classes": classes,
                    "sources": sources,
                    "castTimes": cast_times,
                },
            })

    def _api_spells(self, qs):
        if not DB_PATH.exists():
            return self._json({"error": "Нет базы data/spells.db"}, 500)

        q = (qs.get("q") or [""])[0].strip()
        school = (qs.get("school") or [""])[0].strip()
        klass = (qs.get("class") or [""])[0].strip()
        source = (qs.get("source") or [""])[0].strip()
        cast = (qs.get("cast") or [""])[0].strip()
        sort = (qs.get("sort") or ["level"])[0].strip()
        levels = [x for x in (qs.get("level") or [""])[0].split(",") if x != ""]
        conc = (qs.get("conc") or [""])[0]
        ritual = (qs.get("ritual") or [""])[0]
        no_conc = (qs.get("noConc") or [""])[0]
        has_v = (qs.get("hasV") or [""])[0]
        has_s = (qs.get("hasS") or [""])[0]
        has_m = (qs.get("hasM") or [""])[0]

        where = ["1=1"]
        params = []

        if levels:
            placeholders = ",".join("?" for _ in levels)
            where.append(f"s.level IN ({placeholders})")
            params.extend(int(x) for x in levels)

        if school:
            where.append("s.school = ?")
            params.append(school)

        if cast:
            where.append("s.cast_bucket = ?")
            params.append(cast)

        if conc in {"1", "true", "yes"}:
            where.append("s.concentration = 1")
        if no_conc in {"1", "true", "yes"}:
            where.append("s.concentration = 0")
        if ritual in {"1", "true", "yes"}:
            where.append("s.ritual = 1")
        if has_v in {"1", "true", "yes"}:
            where.append("s.has_v = 1")
        if has_s in {"1", "true", "yes"}:
            where.append("s.has_s = 1")
        if has_m in {"1", "true", "yes"}:
            where.append("s.has_m = 1")

        join = ""
        if klass:
            join += " JOIN spell_classes sc ON sc.spell_id = s.id"
            # match both "Колдун" and legacy "Колдун (TCE)" rows in DB
            where.append("(sc.class_name = ? OR sc.class_name = ? OR sc.class_name = ?)")
            params.extend([klass, f"{klass} (TCE)", f"{klass}TCE"])
        if source:
            join += " JOIN spell_sources ss ON ss.spell_id = s.id"
            where.append("ss.source_name = ?")
            params.append(source)

        if q:
            where.append("(s.title LIKE ? OR s.title_en LIKE ? OR s.school LIKE ? OR s.search LIKE ?)")
            like = f"%{q}%"
            params.extend([like, like, like, like])

        order = {
            "name": "s.title COLLATE NOCASE",
            "school": "s.school COLLATE NOCASE, s.level, s.title COLLATE NOCASE",
            "level": "s.level, s.title COLLATE NOCASE",
        }.get(sort, "s.level, s.title COLLATE NOCASE")

        sql = f"""
            SELECT DISTINCT s.id, s.title, s.title_en, s.level, s.level_label, s.school,
                   s.components, s.concentration, s.ritual, s.cast_bucket, s.source
            FROM spells s
            {join}
            WHERE {' AND '.join(where)}
            ORDER BY {order}
        """

        with db() as conn:
            rows = conn.execute(sql, params).fetchall()
            ids = [r["id"] for r in rows]
            class_map = {}
            if ids:
                placeholders = ",".join("?" for _ in ids)
                for r in conn.execute(
                    f"SELECT spell_id, class_name FROM spell_classes WHERE spell_id IN ({placeholders})",
                    ids,
                ):
                    class_map.setdefault(r["spell_id"], []).append(r["class_name"])
                class_map = {k: uniq_classes(v) for k, v in class_map.items()}
                items = [row_to_list_item(r, class_map.get(r["id"], [])) for r in rows]
            total = conn.execute("SELECT COUNT(*) AS n FROM spells").fetchone()["n"]
            return self._json({"total": total, "count": len(items), "spells": items})

    def _api_spell(self, spell_id):
        if not spell_id:
            return self._json({"error": "id required"}, 400)
        with db() as conn:
            row = conn.execute("SELECT * FROM spells WHERE id = ?", (spell_id,)).fetchone()
            if not row:
                return self._json({"error": "not found"}, 404)
            classes = uniq_classes(
                r[0]
                for r in conn.execute(
                    "SELECT class_name FROM spell_classes WHERE spell_id = ? ORDER BY class_name",
                    (spell_id,),
                )
            )
            sources = [
                r[0]
                for r in conn.execute(
                    "SELECT source_name FROM spell_sources WHERE spell_id = ? ORDER BY source_name",
                    (spell_id,),
                )
            ]
            return self._json(row_to_detail(row, classes, sources))


def main():
    if not DB_PATH.exists():
        print(f"Нет {DB_PATH}. Сначала: python build_spells_db.py", flush=True)
        raise SystemExit(1)

    print("  Подключение к PostgreSQL…", flush=True)
    try:
        db_pg.wait_for_db(timeout=60)
        db_pg.ensure_schema()
    except Exception as exc:
        print(f"  PostgreSQL недоступен: {exc}", flush=True)
        print("  Подними БД: docker compose up -d db", flush=True)
        print(f"  DATABASE_URL={db_pg.database_url()}", flush=True)
        raise SystemExit(1) from exc

    # allow_reuse_address=False so a second launch fails cleanly ("порт занят")
    # instead of silently binding on top of an already-running server (Windows lets
    # SO_REUSEADDR steal an active port, which caused stale servers to intercept requests).
    class Server(ThreadingHTTPServer):
        allow_reuse_address = False
        daemon_threads = True

    try:
        server = Server((HOST, PORT), Handler)
    except OSError as exc:
        winerr = getattr(exc, "winerror", None)
        errno = getattr(exc, "errno", None)
        busy = winerr == 10048 or errno in (98, 48) or "address already in use" in str(exc).lower()
        if busy:
            print(flush=True)
            print(f"  Порт {PORT} уже занят — сервер, скорее всего, уже запущен.", flush=True)
            print(f"  Открой: http://127.0.0.1:{PORT}/", flush=True)
            print("  Или закрой старое окно сервера (Ctrl+C) / заверши python server.py", flush=True)
            print(f"  и запусти снова. Ошибка: {exc}", flush=True)
            print(flush=True)
            raise SystemExit(1) from exc
        print(f"Не удалось запустить сервер: {exc}", flush=True)
        raise SystemExit(1) from exc

    print(flush=True)
    print(f"  Главная:     http://127.0.0.1:{PORT}/", flush=True)
    print(f"  Вход:        http://127.0.0.1:{PORT}/login", flush=True)
    print(f"  Персонажи:   http://127.0.0.1:{PORT}/characters", flush=True)
    print(f"  Комнаты:     http://127.0.0.1:{PORT}/rooms", flush=True)
    print("  Остановка: Ctrl+C", flush=True)
    print(flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.", flush=True)


if __name__ == "__main__":
    main()
