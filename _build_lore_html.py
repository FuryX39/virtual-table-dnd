# -*- coding: utf-8 -*-
"""One-time seed: MD -> default blocks embedded in lore.html. No runtime MD binding."""
from __future__ import annotations

import json
import re
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parent
MD_PATH = ROOT / "Лор_Скарлакс_Клеттиншиаллор.md"
OUT_PATH = ROOT / "lore.html"
TEMPLATE_PATH = ROOT / "_lore_template.html"


def uid() -> str:
    return "b-" + uuid.uuid4().hex[:10]


def inline_md_to_html(text: str) -> str:
    text = text.strip()
    text = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", text)
    text = re.sub(r"(?<!\*)\*(?!\*)(.+?)(?<!\*)\*(?!\*)", r"<em>\1</em>", text)
    text = re.sub(r"`([^`]+)`", r"<code>\1</code>", text)
    return text


def md_to_blocks(md: str) -> list[dict]:
    lines = md.replace("\r\n", "\n").split("\n")
    blocks: list[dict] = []
    i = 0
    para: list[str] = []
    list_items: list[str] = []
    table_lines: list[str] = []

    def flush_para():
        nonlocal para
        if not para:
            return
        html = "<p>" + inline_md_to_html(" ".join(para)) + "</p>"
        blocks.append({"id": uid(), "type": "text", "html": html})
        para = []

    def flush_list():
        nonlocal list_items
        if not list_items:
            return
        items = "".join(f"<li>{inline_md_to_html(x)}</li>" for x in list_items)
        blocks.append({"id": uid(), "type": "list", "html": f"<ul>{items}</ul>"})
        list_items = []

    def flush_table():
        nonlocal table_lines
        if not table_lines:
            return
        rows = []
        for li, row in enumerate(table_lines):
            if re.match(r"^\s*\|?\s*-+", row):
                continue
            cells = [c.strip() for c in row.strip().strip("|").split("|")]
            tag = "th" if li == 0 else "td"
            rows.append(
                "<tr>"
                + "".join(f"<{tag}>{inline_md_to_html(c)}</{tag}>" for c in cells)
                + "</tr>"
            )
        blocks.append({"id": uid(), "type": "table", "html": "<table>" + "".join(rows) + "</table>"})
        table_lines = []

    while i < len(lines):
        line = lines[i]
        stripped = line.strip()

        if stripped.startswith("|") and "|" in stripped[1:]:
            flush_para()
            flush_list()
            table_lines.append(stripped)
            i += 1
            continue
        if table_lines:
            flush_table()

        if stripped in ("---", "***"):
            flush_para()
            flush_list()
            blocks.append({"id": uid(), "type": "hr"})
            i += 1
            continue

        m = re.match(r"^(#{1,3})\s+(.+)$", stripped)
        if m:
            flush_para()
            flush_list()
            blocks.append({
                "id": uid(),
                "type": "heading",
                "level": len(m.group(1)),
                "html": inline_md_to_html(m.group(2)),
            })
            i += 1
            continue

        if stripped.startswith("> "):
            flush_para()
            flush_list()
            quote_lines = [stripped[2:]]
            i += 1
            while i < len(lines) and lines[i].strip().startswith(">"):
                q = lines[i].strip()
                quote_lines.append(q[2:] if q.startswith("> ") else q[1:])
                i += 1
            blocks.append({
                "id": uid(),
                "type": "quote",
                "html": inline_md_to_html(" ".join(quote_lines)),
            })
            continue

        if re.match(r"^[-*]\s+", stripped):
            flush_para()
            list_items.append(re.sub(r"^[-*]\s+", "", stripped))
            i += 1
            continue
        if list_items:
            flush_list()

        if not stripped:
            flush_para()
            i += 1
            continue

        para.append(stripped)
        i += 1

    flush_table()
    flush_list()
    flush_para()
    return blocks


def main() -> None:
    if not TEMPLATE_PATH.exists():
        raise SystemExit(f"Missing template: {TEMPLATE_PATH}")
    if not MD_PATH.exists():
        raise SystemExit(f"Missing MD seed: {MD_PATH}")

    blocks = md_to_blocks(MD_PATH.read_text(encoding="utf-8"))
    blocks_json = json.dumps(blocks, ensure_ascii=False)
    html = TEMPLATE_PATH.read_text(encoding="utf-8").replace(
        "__DEFAULT_BLOCKS_JSON__",
        blocks_json,
    )
    if "__DEFAULT_BLOCKS_JSON__" in html:
        raise SystemExit("Placeholder not replaced")
    OUT_PATH.write_text(html, encoding="utf-8")
    print(f"Wrote {OUT_PATH.name} with {len(blocks)} blocks")


if __name__ == "__main__":
    main()
