# -*- coding: utf-8 -*-
"""Migrate character_docs doc_type='sheet' (legacy) -> 'sheet_dnd' (new A4 sheet)."""
from __future__ import annotations

import argparse
import json
import re
from typing import Any

import db_pg
import store

SKILL_KEY_MAP = {
    "acrobatics": "acrobatics",
    "investigation": "investigation",
    "athletics": "athletics",
    "perception": "perception",
    "performance": "performance",
    "survival": "survival",
    "intimidation": "intimidation",
    "history": "history",
    "sleight": "sleightOfHand",
    "sleightOfHand": "sleightOfHand",
    "arcana": "arcana",
    "medicine": "medicine",
    "deception": "deception",
    "nature": "nature",
    "insight": "insight",
    "religion": "religion",
    "stealth": "stealth",
    "persuasion": "persuasion",
    "animal": "animalHandling",
    "animalHandling": "animalHandling",
}

ABIL_KEYS = ("str", "dex", "con", "int", "wis", "cha")


def _as_dict(data: Any) -> dict:
    if data is None:
        return {}
    if isinstance(data, dict):
        return data
    if isinstance(data, (bytes, str)):
        return json.loads(data)
    # psycopg may already return dict/Json
    try:
        return dict(data)
    except Exception:
        return {}


def _txt(v: Any, default: str = "") -> str:
    if v is None:
        return default
    return str(v)


def _num(v: Any, default: float | int = 0):
    try:
        if v is None or v == "":
            return default
        n = float(v)
        if n == int(n):
            return int(n)
        return n
    except (TypeError, ValueError):
        return default


def _parse_level(class_level: str, fallback: int = 1) -> int:
    m = re.search(r"(\d{1,2})\s*$", (class_level or "").strip())
    if m:
        return max(1, min(20, int(m.group(1))))
    m = re.search(r"\b(\d{1,2})\b", class_level or "")
    if m:
        return max(1, min(20, int(m.group(1))))
    return fallback


def _spell_block_level(block: dict) -> int | None:
    bid = str(block.get("id") or "")
    title = str(block.get("title") or "")
    m = re.match(r"sb-(\d+)$", bid)
    if m:
        return int(m.group(1))
    if "cantrip" in bid.lower() or "заговор" in title.lower() or title.strip().startswith("0"):
        return 0
    m = re.search(r"(\d+)", title)
    if m:
        return int(m.group(1))
    return None


def migrate_legacy_to_dnd(legacy: dict) -> dict:
    """Convert legacy canvas sheet JSON into sheet_dnd shape."""
    legacy = _as_dict(legacy)
    abilities = {k: _num(legacy.get(k), 10) for k in ABIL_KEYS}
    # also accept nested abilities
    if isinstance(legacy.get("abilities"), dict):
        for k in ABIL_KEYS:
            if k in legacy["abilities"]:
                abilities[k] = _num(legacy["abilities"][k], abilities[k])

    saves = {k: False for k in ABIL_KEYS}
    save_prof = legacy.get("saveProf") or legacy.get("saves") or {}
    if isinstance(save_prof, dict):
        for k in ABIL_KEYS:
            if k in save_prof:
                saves[k] = bool(save_prof[k])

    skills = {
        "acrobatics": False,
        "investigation": False,
        "athletics": False,
        "perception": False,
        "survival": False,
        "performance": False,
        "intimidation": False,
        "history": False,
        "sleightOfHand": False,
        "arcana": False,
        "medicine": False,
        "deception": False,
        "nature": False,
        "insight": False,
        "religion": False,
        "stealth": False,
        "persuasion": False,
        "animalHandling": False,
    }
    skill_prof = legacy.get("skillProf") or legacy.get("skills") or {}
    if isinstance(skill_prof, dict):
        for old_k, val in skill_prof.items():
            new_k = SKILL_KEY_MAP.get(old_k)
            if new_k:
                skills[new_k] = bool(val)

    attacks_out = []
    raw_attacks = legacy.get("attacks") if isinstance(legacy.get("attacks"), list) else []
    for a in raw_attacks[:10]:
        if not isinstance(a, dict):
            continue
        attacks_out.append(
            {
                "name": _txt(a.get("name")),
                "bonus": _txt(a.get("atk") if a.get("atk") is not None else a.get("bonus")),
                "damage": _txt(a.get("dmg") if a.get("dmg") is not None else a.get("damage")),
                "notes": _txt(a.get("notes")),
            }
        )
    note = _txt(legacy.get("attacksNote")).strip()
    if note:
        if attacks_out:
            if not attacks_out[0]["notes"]:
                attacks_out[0]["notes"] = note
            else:
                attacks_out[0]["notes"] = (attacks_out[0]["notes"] + " · " + note).strip(" ·")
        else:
            attacks_out.append({"name": "", "bonus": "", "damage": "", "notes": note})
    while len(attacks_out) < 10:
        attacks_out.append({"name": "", "bonus": "", "damage": "", "notes": ""})

    feature_parts = []
    for key in ("features", "pact", "pactDebt", "currentDebts"):
        t = _txt(legacy.get(key)).strip()
        if t:
            feature_parts.append(t)
    kara_bits = []
    for label, key in (
        ("Тип", "karaType"),
        ("Мировоззрение", "karaAlign"),
        ("Вид", "karaLook"),
        ("Страх", "karaFear"),
        ("Пакт", "karaPact"),
    ):
        t = _txt(legacy.get(key)).strip()
        if t:
            kara_bits.append(f"{label}: {t}")
    if kara_bits:
        feature_parts.append("Кара\n" + "\n".join(kara_bits))

    equip_parts = []
    for key in ("equipment", "equipShort"):
        t = _txt(legacy.get(key)).strip()
        if t and t not in equip_parts:
            equip_parts.append(t)

    spell_slots = {str(lvl): {"total": "", "used": ""} for lvl in range(1, 10)}
    # JSON keys as int-like strings are fine; store.py/json will keep them
    spell_slots_out = {lvl: {"total": "", "used": ""} for lvl in range(1, 10)}
    spells_by_level = {lvl: "" for lvl in range(0, 10)}
    spell_bindings = {lvl: [] for lvl in range(0, 10)}

    blocks = legacy.get("spellBlocks")
    if isinstance(blocks, list):
        for block in blocks:
            if not isinstance(block, dict):
                continue
            lvl = _spell_block_level(block)
            if lvl is None or lvl < 0 or lvl > 9:
                continue
            spells = []
            for s in block.get("spells") or []:
                if isinstance(s, dict) and s.get("id"):
                    spells.append({"id": str(s["id"]), "prepared": s.get("prepared") is not False})
                elif isinstance(s, str) and s:
                    spells.append({"id": s, "prepared": True})
            spell_bindings[lvl] = spells
            notes = _txt(block.get("notes")).strip()
            if notes:
                spells_by_level[lvl] = notes
            if lvl >= 1:
                slots = block.get("slots") if isinstance(block.get("slots"), list) else []
                total = len(slots)
                # true = available remaining (legacy default true)
                used = sum(1 for x in slots if not x)
                spell_slots_out[lvl] = {
                    "total": str(total) if total else "",
                    "used": str(used) if total else "",
                }

    # flat legacy cantrip/slot leftovers if no blocks notes
    if not spells_by_level[0]:
        bits = []
        for i in (1, 2):
            n = _txt(legacy.get(f"cantrip{i}Name")).strip()
            d = _txt(legacy.get(f"cantrip{i}Desc")).strip()
            if n or d:
                bits.append(" — ".join(x for x in (n, d) if x))
        if bits:
            spells_by_level[0] = "\n".join(bits)

    class_level = _txt(legacy.get("classLevel"))
    level = _num(legacy.get("level"), _parse_level(class_level, 1))

    out = {
        "name": _txt(legacy.get("name")),
        "classLevel": class_level,
        "subclass": _txt(legacy.get("subclass")),
        "level": int(level) if level else 1,
        "background": _txt(legacy.get("background")),
        "race": _txt(legacy.get("race")),
        "alignment": _txt(legacy.get("alignment")),
        "playerName": _txt(legacy.get("player") or legacy.get("playerName")),
        "xp": _num(legacy.get("xp"), 0),
        "inspiration": bool(legacy.get("inspiration")),
        "proficiencyBonus": _num(legacy.get("profBonus") or legacy.get("proficiencyBonus"), 2),
        "abilities": abilities,
        "saves": saves,
        "skills": skills,
        "ac": _num(legacy.get("ac"), 10),
        "initiative": _txt(legacy.get("initiative")),
        "speed": _txt(legacy.get("speed")),
        "hpMax": _num(legacy.get("hpMax"), 0),
        "hpCurrent": _num(legacy.get("hp") if legacy.get("hp") is not None else legacy.get("hpCurrent"), 0),
        "hpTemp": _num(legacy.get("hpTemp"), 0),
        "hitDiceTotal": _txt(legacy.get("hitDice") or legacy.get("hitDiceTotal")),
        "hitDiceCurrent": _txt(
            legacy.get("hitDiceCurrent")
            if legacy.get("hitDiceCurrent") is not None
            else legacy.get("hitDiceCount")
        ),
        "deathSuccess": [
            bool(legacy.get("deathS1") or (isinstance(legacy.get("deathSuccess"), list) and legacy.get("deathSuccess")[0])),
            bool(legacy.get("deathS2") or (isinstance(legacy.get("deathSuccess"), list) and len(legacy.get("deathSuccess")) > 1 and legacy.get("deathSuccess")[1])),
            bool(legacy.get("deathS3") or (isinstance(legacy.get("deathSuccess"), list) and len(legacy.get("deathSuccess")) > 2 and legacy.get("deathSuccess")[2])),
        ],
        "deathFail": [
            bool(legacy.get("deathF1") or (isinstance(legacy.get("deathFail"), list) and legacy.get("deathFail")[0])),
            bool(legacy.get("deathF2") or (isinstance(legacy.get("deathFail"), list) and len(legacy.get("deathFail")) > 1 and legacy.get("deathFail")[1])),
            bool(legacy.get("deathF3") or (isinstance(legacy.get("deathFail"), list) and len(legacy.get("deathFail")) > 2 and legacy.get("deathFail")[2])),
        ],
        "attacks": attacks_out,
        "equipment": "\n\n".join(equip_parts),
        "passivePerception": _num(legacy.get("passivePerception"), 10),
        "passiveInsight": _num(legacy.get("passiveInsight"), 10),
        "conditions": _txt(legacy.get("conditions")),
        "features": "\n\n".join(feature_parts),
        "otherProficiencies": _txt(legacy.get("otherProfs") or legacy.get("otherProficiencies")),
        "personalityTraits": _txt(legacy.get("traits") or legacy.get("personalityTraits")),
        "ideals": _txt(legacy.get("ideals")),
        "bonds": _txt(legacy.get("bonds")),
        "flaws": _txt(legacy.get("flaws")),
        "age": _txt(legacy.get("age")),
        "height": _txt(legacy.get("height")),
        "weight": _txt(legacy.get("weight")),
        "eyes": _txt(legacy.get("eyes")),
        "skin": _txt(legacy.get("skin")),
        "hair": _txt(legacy.get("hair")),
        "portrait": _txt(legacy.get("portrait")),
        "appearance": _txt(legacy.get("appearance")),
        "backstory": _txt(legacy.get("backstory")),
        "allies": _txt(legacy.get("allies")),
        "additionalFeatures": _txt(legacy.get("extraFeatures") or legacy.get("additionalFeatures")),
        "coinCp": _txt(legacy.get("cp") if legacy.get("cp") is not None else legacy.get("coinCp")),
        "coinSp": _txt(legacy.get("sp") if legacy.get("sp") is not None else legacy.get("coinSp")),
        "coinEp": _txt(legacy.get("ep") if legacy.get("ep") is not None else legacy.get("coinEp")),
        "coinGp": _txt(legacy.get("gp") if legacy.get("gp") is not None else legacy.get("coinGp")),
        "coinPp": _txt(legacy.get("pp") if legacy.get("pp") is not None else legacy.get("coinPp")),
        "treasure": _txt(legacy.get("treasureNote") or legacy.get("treasure")),
        "spellClass": _txt(legacy.get("spellClass")),
        "spellAbility": _txt(legacy.get("spellAbility")),
        "spellSaveDc": _txt(legacy.get("spellDC") or legacy.get("spellSaveDc")),
        "spellAttackBonus": _txt(legacy.get("spellAttack") or legacy.get("spellAttackBonus")),
        "cantrips": spells_by_level[0],
        "spellSlots": spell_slots_out,
        "spellsByLevel": spells_by_level,
        "spellBindings": spell_bindings,
        "migratedFrom": "sheet",
    }

    # auto passive perception if still default and we have wisdom/perception
    if out["passivePerception"] == 10:
        wis = abilities.get("wis", 10)
        mod = (int(wis) - 10) // 2
        prof = int(out["proficiencyBonus"] or 0) if skills.get("perception") else 0
        out["passivePerception"] = 10 + mod + prof

    return out


def _is_empty_dnd(doc: Any) -> bool:
    data = _as_dict(doc)
    if not data:
        return True
    # probe / tiny docs
    if len(json.dumps(data, ensure_ascii=False)) < 80:
        return True
    name = (data.get("name") or "").strip()
    has_abil = isinstance(data.get("abilities"), dict) and any(
        _num(data["abilities"].get(k), 10) != 10 for k in ABIL_KEYS
    )
    has_content = bool(name or data.get("features") or data.get("classLevel") or has_abil)
    return not has_content


def migrate_all(force: bool = False) -> None:
    db_pg.wait_for_db(10)
    with db_pg.connect() as conn:
        rows = conn.execute(
            """
            SELECT c.user_id, c.slug, c.name
            FROM characters c
            ORDER BY c.slug
            """
        ).fetchall()

    print(f"characters: {len(rows)}")
    for row in rows:
        user_id = str(row["user_id"])
        slug = row["slug"]
        legacy = store.get_doc(user_id, slug, "sheet")
        if not legacy:
            print(f"  skip {slug}: no legacy sheet")
            continue
        current = store.get_doc(user_id, slug, "sheet_dnd")
        if current and not force and not _is_empty_dnd(current):
            print(f"  skip {slug}: sheet_dnd already has data (use --force)")
            continue
        dnd = migrate_legacy_to_dnd(legacy)
        store.put_doc(user_id, slug, "sheet_dnd", dnd)
        print(f"  ok   {slug}: migrated -> sheet_dnd (name={dnd.get('name')!r})")


def main():
    ap = argparse.ArgumentParser(description="Migrate legacy sheet docs to sheet_dnd")
    ap.add_argument("--force", action="store_true", help="Overwrite existing sheet_dnd")
    args = ap.parse_args()
    migrate_all(force=args.force)


if __name__ == "__main__":
    main()
