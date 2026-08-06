# -*- coding: utf-8 -*-
"""Download official D&D 5e spells from dnd.su into data/spells.json"""
from __future__ import annotations

import json
import re
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from html import unescape
from pathlib import Path

ROOT = Path(__file__).resolve().parent
OUT = ROOT / "data" / "spells.json"
CACHE = ROOT / "data" / "_spell_cache"
UA = "Mozilla/5.0 (compatible; ScarlaxSpellMirror/1.0)"
INDEX_URL = "https://dnd.su/piece/spells/index-list/"
BASE = "https://dnd.su"


def fetch(url: str, retries: int = 3) -> str:
    last = None
    for i in range(retries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept-Language": "ru,en;q=0.8"})
            with urllib.request.urlopen(req, timeout=45) as resp:
                return resp.read().decode("utf-8", "replace")
        except Exception as e:
            last = e
            time.sleep(0.8 * (i + 1))
    raise RuntimeError(f"Failed {url}: {last}")


def strip_tags(html: str) -> str:
    html = re.sub(r"<br\s*/?>", "\n", html, flags=re.I)
    html = re.sub(r"</p\s*>", "\n\n", html, flags=re.I)
    html = re.sub(r"<li[^>]*>", "• ", html, flags=re.I)
    html = re.sub(r"</li\s*>", "\n", html, flags=re.I)
    html = re.sub(r"<[^>]+>", "", html)
    return unescape(html).replace("\xa0", " ").strip()


def clean_html(html: str) -> str:
    html = re.sub(r"</?(script|style)[^>]*>.*?</\1>", "", html, flags=re.I | re.S)
    allowed = {"p", "strong", "em", "b", "i", "ul", "ol", "li", "br", "table", "tr", "td", "th", "thead", "tbody"}

    def repl(m):
        tag = m.group(1).lower()
        name = re.match(r"/?\s*([a-z0-9]+)", tag, re.I)
        if not name:
            return ""
        t = name.group(1).lower()
        if t not in allowed:
            return ""
        if tag.startswith("/"):
            return f"</{t}>"
        if t == "br":
            return "<br>"
        return f"<{t}>"

    html = re.sub(r"<(/?[^>]+)>", repl, html)
    return unescape(html).strip()


def parse_index(html: str) -> list[dict]:
    m = re.search(r"window\.LIST\s*=\s*(\{.*\})\s*;?\s*</script>", html, re.S)
    if not m:
        raise RuntimeError("LIST not found")
    return json.loads(m.group(1))["cards"]


def normalize_class(name: str) -> str:
    name = name.strip()
    if not name:
        return ""
    # TCE-метки с dnd.su — те же классы, не дублируем
    name = re.sub(r"\s*\(TCE\)\s*$", "", name, flags=re.I)
    name = re.sub(r"tce$", "", name, flags=re.I).strip()
    if not name:
        return ""
    return name[:1].upper() + name[1:]


def parse_spell_page(html: str, meta: dict) -> dict:
    title = meta.get("title") or ""
    title_en = meta.get("title_en") or ""
    m = re.search(r'data-copy="([^"]+)"', html)
    if m:
        raw_title = unescape(m.group(1))
        mm = re.match(r"^(.*?)\s*\[([^\]]+)\]\s*$", raw_title)
        if mm:
            title = mm.group(1).strip() or title
            title_en = mm.group(2).strip() or title_en
        else:
            title = raw_title or title

    sources = []
    for m in re.finditer(r"source-plaque[^>]*title=\"([^\"]+)\"", html):
        src = unescape(m.group(1)).strip()
        if src and src not in sources:
            sources.append(src)

    body_m = re.search(r'itemprop="articleBody">(.*?)<div class="card__footer"', html, re.S)
    body = body_m.group(1) if body_m else ""

    params = {}
    level_school = ""
    for m in re.finditer(r"<li([^>]*)>(.*?)</li>", body, re.S):
        attrs, chunk = m.group(1), m.group(2)
        if "size-type-alignment" in attrs:
            level_school = strip_tags(chunk)
            continue
        if "subsection" in attrs or "subsection" in chunk:
            continue
        km = re.search(r"<strong>(.*?)</strong>\s*:?\s*(.*)", chunk, re.S)
        if not km:
            continue
        key = strip_tags(km.group(1)).rstrip(":")
        val = strip_tags(km.group(2))
        params[key] = val

    desc_html = ""
    m = re.search(r'itemprop="description">(.*?)</div>\s*</li>', body, re.S)
    if not m:
        m = re.search(r'itemprop="description">(.*?)</div>', body, re.S)
    if m:
        desc_html = clean_html(m.group(1))

    classes_raw = params.get("Классы") or ""
    subclasses_raw = params.get("Подклассы") or ""
    classes = []
    for c in re.split(r"[,;]", classes_raw):
        name = normalize_class(c)
        if name and name not in classes:
            classes.append(name)

    casting = params.get("Время накладывания") or params.get("Время наложения") or ""
    duration = params.get("Длительность") or ""
    range_ = params.get("Дистанция") or ""
    components = params.get("Компоненты") or meta.get("item_suffix") or ""
    source = sources[0] if sources else (params.get("Источник") or "")

    conc = "концентрация" in duration.lower()
    ritual = bool(re.search(r"ритуал", level_school, re.I)) or bool(re.search(r"\bритуал\b", casting, re.I))
    if not ritual:
        ritual = bool(re.search(r"P", meta.get("item_suffix") or ""))

    level = meta.get("level")
    try:
        level_n = 0 if str(level).lower() in {"0", "заговор", "cantrip"} else int(level)
    except Exception:
        level_n = 0

    slug = meta.get("link", "").strip("/").split("/")[-1]
    flags = str(meta.get("filter_components") or "").split("|")
    has_v = flags[0] == "1" if len(flags) > 0 and flags[0] != "" else ("В" in components)
    has_s = flags[1] == "1" if len(flags) > 1 and flags[1] != "" else ("С" in components)
    has_m = flags[2] == "1" if len(flags) > 2 and flags[2] != "" else ("М" in components)
    cast_buckets = meta.get("filter_casttime") or []
    cast_bucket = cast_buckets[0] if cast_buckets else ""

    return {
        "id": slug,
        "title": title,
        "titleEn": title_en,
        "link": BASE + meta.get("link", ""),
        "level": level_n,
        "levelLabel": "Заговор" if level_n == 0 else f"{level_n} уровень",
        "school": meta.get("school") or "",
        "levelSchool": level_school,
        "castingTime": casting,
        "range": range_,
        "components": components,
        "duration": duration,
        "classes": classes,
        "subclasses": subclasses_raw,
        "source": source,
        "sources": sources,
        "concentration": conc,
        "ritual": ritual,
        "hasV": has_v,
        "hasS": has_s,
        "hasM": has_m,
        "castBucket": cast_bucket,
        "descriptionHtml": desc_html,
        "descriptionText": strip_tags(desc_html),
        "search": " ".join([
            title, title_en, meta.get("school") or "", classes_raw, subclasses_raw,
            source, " ".join(sources), strip_tags(desc_html)[:800],
        ]).lower(),
    }


def load_or_fetch_page(link: str) -> str:
    CACHE.mkdir(parents=True, exist_ok=True)
    slug = link.strip("/").replace("/", "_")
    path = CACHE / f"{slug}.html"
    if path.exists() and path.stat().st_size > 1000:
        return path.read_text(encoding="utf-8", errors="replace")
    html = fetch(BASE + link)
    path.write_text(html, encoding="utf-8")
    return html


def main():
    print("Fetching index…")
    index_html = fetch(INDEX_URL)
    cards = parse_index(index_html)
    print(f"Found {len(cards)} spells")

    spells = []
    errors = []

    def work(card):
        try:
            html = load_or_fetch_page(card["link"])
            return parse_spell_page(html, card), None
        except Exception as e:
            return None, (card.get("link"), str(e))

    done = 0
    with ThreadPoolExecutor(max_workers=12) as ex:
        futs = [ex.submit(work, c) for c in cards]
        for fut in as_completed(futs):
            spell, err = fut.result()
            done += 1
            if err:
                errors.append(err)
                print(f"[{done}/{len(cards)}] ERROR {err[0]}: {err[1]}")
            else:
                spells.append(spell)
                if done % 50 == 0 or done == len(cards):
                    print(f"[{done}/{len(cards)}] ok")

    spells.sort(key=lambda s: (s["level"], s["title"].lower()))

    schools = sorted({s["school"] for s in spells if s["school"]})
    classes = sorted({c for s in spells for c in s["classes"]})
    sources = sorted({
        src for s in spells
        for src in (s.get("sources") or ([s["source"]] if s.get("source") else []))
        if src
    })
    cast_times = [
        {"id": "action", "label": "Действие"},
        {"id": "bonus_action", "label": "Бонусное действие"},
        {"id": "reaction", "label": "Реакция"},
        {"id": "minute", "label": "Минуты"},
        {"id": "hour", "label": "Часы"},
    ]

    payload = {
        "meta": {
            "source": "https://dnd.su/spells/",
            "count": len(spells),
            "generated": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "note": "Официальные заклинания D&D 5e (зеркало текстов с dnd.su для офлайн-справочника).",
        },
        "filters": {
            "levels": list(range(0, 10)),
            "schools": schools,
            "classes": classes,
            "sources": sources,
            "castTimes": cast_times,
        },
        "spells": spells,
        "errors": errors,
    }

    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
    empty_desc = sum(1 for s in spells if not s["descriptionHtml"])
    empty_src = sum(1 for s in spells if not s["source"])
    print(f"Wrote {OUT} ({len(spells)} spells, {len(errors)} errors, empty desc={empty_desc}, empty src={empty_src})")


if __name__ == "__main__":
    main()
