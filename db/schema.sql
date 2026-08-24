-- D&D site schema: accounts own characters and rooms.

CREATE EXTENSION IF NOT EXISTS pgcrypto;

CREATE TABLE IF NOT EXISTS users (
  id            UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  login         TEXT NOT NULL UNIQUE,
  password_hash TEXT NOT NULL,
  created_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS sessions (
  id         TEXT PRIMARY KEY,
  user_id    UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  expires_at TIMESTAMPTZ NOT NULL,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS sessions_user_id_idx ON sessions(user_id);
CREATE INDEX IF NOT EXISTS sessions_expires_at_idx ON sessions(expires_at);

CREATE TABLE IF NOT EXISTS characters (
  id         UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  user_id    UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  slug       TEXT NOT NULL,
  name       TEXT NOT NULL,
  md_file    TEXT,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  UNIQUE (user_id, slug)
);

CREATE INDEX IF NOT EXISTS characters_user_id_idx ON characters(user_id);

CREATE TABLE IF NOT EXISTS character_docs (
  character_id UUID NOT NULL REFERENCES characters(id) ON DELETE CASCADE,
  doc_type     TEXT NOT NULL CHECK (doc_type IN ('lore', 'sheet', 'sheet_dnd')),
  data         JSONB NOT NULL DEFAULT '{}'::jsonb,
  updated_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
  PRIMARY KEY (character_id, doc_type)
);

CREATE TABLE IF NOT EXISTS rooms (
  id         UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  user_id    UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  slug       TEXT NOT NULL,
  name       TEXT NOT NULL,
  -- Shared map grid settings for everyone in the room.
  grid       JSONB NOT NULL DEFAULT '{"mode":"square","stroke":3.5,"show":true}'::jsonb,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  UNIQUE (user_id, slug)
);

CREATE INDEX IF NOT EXISTS rooms_user_id_idx ON rooms(user_id);

-- Per-account camera (zoom/pan) for each room.
CREATE TABLE IF NOT EXISTS room_views (
  room_id    UUID NOT NULL REFERENCES rooms(id) ON DELETE CASCADE,
  user_id    UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  view       JSONB NOT NULL DEFAULT '{}'::jsonb,
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  PRIMARY KEY (room_id, user_id)
);

CREATE INDEX IF NOT EXISTS room_views_user_id_idx ON room_views(user_id);

-- Membership & roles (master / player).
CREATE TABLE IF NOT EXISTS room_members (
  room_id   UUID NOT NULL REFERENCES rooms(id) ON DELETE CASCADE,
  user_id   UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  role      TEXT NOT NULL CHECK (role IN ('master', 'player')),
  joined_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  PRIMARY KEY (room_id, user_id)
);

CREATE INDEX IF NOT EXISTS room_members_user_id_idx ON room_members(user_id);

ALTER TABLE room_members ADD COLUMN IF NOT EXISTS viewing_map_id UUID;

-- Invite links (token in URL). Default role for invitees: player.
CREATE TABLE IF NOT EXISTS room_invites (
  token      TEXT PRIMARY KEY,
  room_id    UUID NOT NULL REFERENCES rooms(id) ON DELETE CASCADE,
  created_by UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  role       TEXT NOT NULL DEFAULT 'player' CHECK (role IN ('master', 'player')),
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  revoked_at TIMESTAMPTZ
);

CREATE INDEX IF NOT EXISTS room_invites_room_id_idx ON room_invites(room_id);

-- Maps inside a room: each has its own grid + tokens + image layers.
CREATE TABLE IF NOT EXISTS room_maps (
  id         UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  room_id    UUID NOT NULL REFERENCES rooms(id) ON DELETE CASCADE,
  name       TEXT NOT NULL,
  image_url  TEXT NOT NULL DEFAULT '',
  sort_order INT NOT NULL DEFAULT 0,
  grid       JSONB NOT NULL DEFAULT '{"mode":"square","stroke":3.5,"show":true}'::jsonb,
  tokens     JSONB NOT NULL DEFAULT '[]'::jsonb,
  layers     JSONB NOT NULL DEFAULT '[]'::jsonb,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS room_maps_room_id_idx ON room_maps(room_id);

ALTER TABLE rooms ADD COLUMN IF NOT EXISTS active_map_id UUID;
ALTER TABLE room_maps ADD COLUMN IF NOT EXISTS layers JSONB NOT NULL DEFAULT '[]'::jsonb;
ALTER TABLE room_maps ALTER COLUMN image_url SET DEFAULT '';

-- Backfill one default map per room (keeps legacy rooms.grid).
INSERT INTO room_maps (room_id, name, image_url, sort_order, grid)
SELECT r.id, 'Карта 1', '/img/Map.png', 0,
       COALESCE(r.grid, '{"mode":"square","stroke":3.5,"show":true}'::jsonb)
FROM rooms r
WHERE NOT EXISTS (SELECT 1 FROM room_maps m WHERE m.room_id = r.id);

-- Legacy single image_url → one background layer (if layers still empty).
UPDATE room_maps
SET layers = jsonb_build_array(
  jsonb_build_object(
    'id', 'legacy',
    'url', image_url,
    'x', 0,
    'y', 0,
    'w', 0,
    'h', 0,
    'z', 0,
    'name', 'Фон'
  )
)
WHERE coalesce(image_url, '') <> ''
  AND (layers IS NULL OR layers = '[]'::jsonb);

UPDATE rooms r
SET active_map_id = sub.id
FROM (
  SELECT DISTINCT ON (room_id) id, room_id
  FROM room_maps
  ORDER BY room_id, sort_order, created_at
) sub
WHERE r.id = sub.room_id AND r.active_map_id IS NULL;

ALTER TABLE rooms DROP CONSTRAINT IF EXISTS rooms_active_map_id_fkey;
ALTER TABLE rooms
  ADD CONSTRAINT rooms_active_map_id_fkey
  FOREIGN KEY (active_map_id) REFERENCES room_maps(id) ON DELETE SET NULL;

-- Per-member map view (players stay put when master switches).
ALTER TABLE room_members DROP CONSTRAINT IF EXISTS room_members_viewing_map_id_fkey;
ALTER TABLE room_members
  ADD CONSTRAINT room_members_viewing_map_id_fkey
  FOREIGN KEY (viewing_map_id) REFERENCES room_maps(id) ON DELETE SET NULL;

UPDATE room_members m
SET viewing_map_id = r.active_map_id
FROM rooms r
WHERE m.room_id = r.id AND m.viewing_map_id IS NULL AND r.active_map_id IS NOT NULL;

-- App-level flags (e.g. files_migrated).
CREATE TABLE IF NOT EXISTS app_meta (
  key   TEXT PRIMARY KEY,
  value TEXT NOT NULL
);

-- Upgrades for DBs created before grid / room_views existed.
ALTER TABLE rooms ADD COLUMN IF NOT EXISTS grid JSONB NOT NULL DEFAULT '{"mode":"square","stroke":3.5,"show":true}'::jsonb;

-- Shared YouTube playlist / playback state for the room table.
ALTER TABLE rooms ADD COLUMN IF NOT EXISTS media JSONB NOT NULL DEFAULT '{}'::jsonb;

-- Standalone homebrew lore pages (editor hub), not tied to a character.
CREATE TABLE IF NOT EXISTS homebrew_pages (
  id         UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  user_id    UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  slug       TEXT NOT NULL,
  name       TEXT NOT NULL,
  kind       TEXT NOT NULL DEFAULT 'lore',
  data       JSONB NOT NULL DEFAULT '{}'::jsonb,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  UNIQUE (user_id, slug)
);

CREATE INDEX IF NOT EXISTS homebrew_pages_user_id_idx ON homebrew_pages(user_id);

-- Standalone world maps (editor hub), not tied to a room table.
CREATE TABLE IF NOT EXISTS world_maps (
  id         UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  user_id    UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  slug       TEXT NOT NULL,
  name       TEXT NOT NULL,
  data       JSONB NOT NULL DEFAULT '{}'::jsonb,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  UNIQUE (user_id, slug)
);

CREATE INDEX IF NOT EXISTS world_maps_user_id_idx ON world_maps(user_id);

-- Backfill: room owners become masters if not already members.
INSERT INTO room_members (room_id, user_id, role)
SELECT r.id, r.user_id, 'master'
FROM rooms r
WHERE NOT EXISTS (
  SELECT 1 FROM room_members m WHERE m.room_id = r.id AND m.user_id = r.user_id
);
