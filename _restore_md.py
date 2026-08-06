# -*- coding: utf-8 -*-
"""Replay Write/StrReplace ops from agent transcript to restore MD files."""
import json
from pathlib import Path

TRANSCRIPT = Path(r"C:\Users\FurFurFury\.cursor\projects\c-Users-FurFurFury-Documents-DND-Scarlax\agent-transcripts\0fdc7fd8-fe90-44b5-aaee-41e258aa7a86\0fdc7fd8-fe90-44b5-aaee-41e258aa7a86.jsonl")
OUT = Path(r"C:\Users\FurFurFury\Documents\DND\Scarlax")

TARGETS = {
    "Лор_Скарлакс_Клеттиншиаллор.md",
    "Лист_персонажа.md",
    "Промпт_портрет_Скарлакс.md",
}

files: dict[str, str] = {}
ops = 0

for line in TRANSCRIPT.open(encoding="utf-8"):
    try:
        o = json.loads(line)
    except Exception:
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
        if base not in TARGETS:
            continue
        if name == "Write":
            files[base] = inp.get("contents") or ""
            ops += 1
        elif name == "StrReplace":
            if base not in files:
                print("WARN StrReplace before Write:", base)
                continue
            old = inp.get("old_string") or ""
            new = inp.get("new_string") or ""
            replace_all = bool(inp.get("replace_all"))
            cur = files[base]
            if old not in cur:
                print(f"WARN old_string not found in {base} (op {ops})")
                # try continue anyway
                continue
            if replace_all:
                files[base] = cur.replace(old, new)
            else:
                files[base] = cur.replace(old, new, 1)
            ops += 1

for name, content in files.items():
    out = OUT / name
    out.write_text(content, encoding="utf-8")
    print(f"Restored {name}: {len(content)} chars, {content.count(chr(10))+1} lines")

print("Total applied ops:", ops)
