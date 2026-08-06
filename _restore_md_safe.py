# -*- coding: utf-8 -*-
"""Restore Scarlax MD files safely. Never deletes anything except overwriting the target MD with a better version."""
from __future__ import annotations

import json
import shutil
from pathlib import Path

ROOT = Path(r"C:\Users\FurFurFury\Documents\DND\Scarlax")
HIST = Path(r"C:\Users\FurFurFury\AppData\Roaming\Cursor\User\History\-4e582b4c")
TRANSCRIPT = Path(
    r"C:\Users\FurFurFury\.cursor\projects\c-Users-FurFurFury-Documents-DND-Scarlax"
    r"\agent-transcripts\0fdc7fd8-fe90-44b5-aaee-41e258aa7a86\0fdc7fd8-fe90-44b5-aaee-41e258aa7a86.jsonl"
)
BACKUP_DIR = ROOT / "data" / "_md_backup_restore"
LORE = ROOT / "Лор_Скарлакс_Клеттиншиаллор.md"
SHEET = ROOT / "Лист_персонажа.md"
PROMPT = ROOT / "Промпт_портрет_Скарлакс.md"


def backup_if_exists(path: Path) -> None:
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    if path.exists():
        dest = BACKUP_DIR / path.name
        shutil.copy2(path, dest)
        print(f"backup -> {dest} ({dest.stat().st_size} bytes)")


def best_lore_from_history() -> str:
    entries = json.loads((HIST / "entries.json").read_text(encoding="utf-8"))["entries"]
    best = None
    best_score = (-1, -1, -1)
    for e in entries:
        p = HIST / e["id"]
        if not p.exists():
            continue
        t = p.read_text(encoding="utf-8", errors="replace")
        score = (
            1 if "От лица клинка" in t else 0,
            1 if "### Договор" in t else 0,
            1 if "Вельфорд" in t else 0,
            1 if "Истворф" in t else 0,
            len(t),
            e.get("timestamp", 0),
        )
        if score > best_score:
            best_score = score
            best = t
    if best is None:
        raise RuntimeError("No lore history found")
    print(f"history lore chosen score={best_score}")
    return best


def extract_kara_aatrox_from_transcript() -> str | None:
    last = None
    with TRANSCRIPT.open(encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                o = json.loads(line)
            except json.JSONDecodeError:
                continue
            msg = o.get("message") or o
            content = msg.get("content")
            if not isinstance(content, list):
                continue
            for c in content:
                if not isinstance(c, dict) or c.get("type") != "tool_use":
                    continue
                inp = c.get("input") or {}
                path = inp.get("path") or ""
                if "Лор_Скарлакс" not in path:
                    continue
                blob = inp.get("new_string") or inp.get("contents") or ""
                if "пустота в стали" in blob and "### От лица клинка" in blob:
                    last = blob
                elif "пустота в стали" in blob and blob.strip().startswith("Тьма"):
                    last = blob
    return last


def apply_kara_section(lore: str, kara_block: str) -> str:
    """Replace ### От лица клинка ... until ### Договор with kara_block."""
    start = lore.find("### От лица клинка")
    end = lore.find("### Договор")
    if start < 0 or end < 0 or end <= start:
        print("WARN: could not locate Kara section anchors; appending block")
        return lore.rstrip() + "\n\n" + kara_block.strip() + "\n"
    block = kara_block.strip()
    if not block.startswith("###"):
        block = "### От лица клинка\n\n" + block
    # ensure block doesn't already include ### Договор
    if "### Договор" in block:
        block = block.split("### Договор")[0].rstrip()
    return lore[:start] + block + "\n\n" + lore[end:]


def replay_sheet_and_prompt() -> None:
    """Replay transcript writes for sheet/prompt only."""
    files: dict[str, str] = {}
    targets = {SHEET.name, PROMPT.name}
    with TRANSCRIPT.open(encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                o = json.loads(line)
            except json.JSONDecodeError:
                continue
            msg = o.get("message") or o
            content = msg.get("content")
            if not isinstance(content, list):
                continue
            for c in content:
                if not isinstance(c, dict) or c.get("type") != "tool_use":
                    continue
                name = c.get("name")
                inp = c.get("input") or {}
                path = inp.get("path") or ""
                base = Path(path).name
                if base not in targets:
                    continue
                if name == "Write":
                    files[base] = inp.get("contents") or ""
                elif name == "StrReplace" and base in files:
                    old = inp.get("old_string") or ""
                    new = inp.get("new_string") or ""
                    cur = files[base]
                    if old not in cur:
                        continue
                    if inp.get("replace_all"):
                        files[base] = cur.replace(old, new)
                    else:
                        files[base] = cur.replace(old, new, 1)

    for base, text in files.items():
        path = ROOT / base
        backup_if_exists(path)
        path.write_text(text, encoding="utf-8")
        print(f"restored {base}: {len(text)} chars")


def main() -> None:
    print("=== Restore MD (safe) ===")
    backup_if_exists(LORE)
    backup_if_exists(SHEET)
    backup_if_exists(PROMPT)

    lore = best_lore_from_history()
    kara = extract_kara_aatrox_from_transcript()
    if kara:
        print(f"found Aatrox Kara block ({len(kara)} chars)")
        lore = apply_kara_section(lore, kara)
    else:
        print("WARN: Aatrox Kara block not found in transcript")

    LORE.write_text(lore, encoding="utf-8")
    print(f"wrote {LORE.name}: {LORE.stat().st_size} bytes")
    print("markers:", {
        "kara": "От лица клинка" in lore,
        "steel": "пустота в стали" in lore,
        "tma": "Тьма" in lore,
        "dogovor": "### Договор" in lore,
        "veldford": "Вельфорд" in lore,
    })

    replay_sheet_and_prompt()
    print("done")


if __name__ == "__main__":
    main()
