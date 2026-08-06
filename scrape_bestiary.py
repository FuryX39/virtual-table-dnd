# -*- coding: utf-8 -*-
"""Download D&D 5e bestiary from dnd.su into static JSON + local images."""
from __future__ import annotations

import json
import re
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from html import unescape
from pathlib import Path

ROOT = Path(__file__).resolve().parent
OUT_JSON = ROOT / "data" / "bestiary.json"
INDEX_PATH = ROOT / "data" / "bestiary-index.json"
DETAILS_DIR = ROOT / "data" / "beast-details"
IMG_DIR = ROOT / "img" / "bestiary"
CACHE = ROOT / "data" / "_bestiary_cache"
UA = "Mozilla/5.0 (compatible; ScarlaxBestiaryMirror/1.0)"
INDEX_URL = "https://dnd.su/piece/bestiary/index-list/"
BASE = "https://dnd.su"
PLACEHOLDER_THUMB = "thumbnail.jpg"

SIZE_WORDS = (
    "Крошечный",
    "Маленький",
    "Небольшой",
    "Средний",
    "Большой",
    "Огромный",
    "Громадный",
    "Гигантский",
)


def fetch(url: str, retries: int = 3) -> bytes:
    last = None
    for i in range(retries):
        try:
            req = urllib.request.Request(
                url,
                headers={"User-Agent": UA, "Accept-Language": "ru,en;q=0.8", "Accept": "*/*"},
            )
            with urllib.request.urlopen(req, timeout=45) as resp:
                return resp.read()
        except Exception as e:
            last = e
            time.sleep(0.6 * (i + 1))
    raise RuntimeError(f"Failed {url}: {last}")


def fetch_text(url: str) -> str:
    return fetch(url).decode("utf-8", "replace")


def strip_tags(html: str) -> str:
    html = re.sub(r"<br\s*/?>", "\n", html, flags=re.I)
    html = re.sub(r"</p\s*>", "\n\n", html, flags=re.I)
    html = re.sub(r"<li[^>]*>", "• ", html, flags=re.I)
    html = re.sub(r"</li\s*>", "\n", html, flags=re.I)
    html = re.sub(r"<[^>]+>", "", html)
    return unescape(html).replace("\xa0", " ").strip()


def clean_html(html: str) -> str:
    html = re.sub(r"</?(script|style)[^>]*>.*?</\1>", "", html, flags=re.I | re.S)
    allowed = {
        "p", "strong", "em", "b", "i", "ul", "ol", "li", "br",
        "table", "tr", "td", "th", "thead", "tbody", "h3", "h4", "div",
    }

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


def cr_to_float(cr: str) -> float:
    cr = (cr or "").strip().replace(",", ".")
    if not cr:
        return -1.0
    if "/" in cr:
        try:
            a, b = cr.split("/", 1)
            return float(a) / float(b)
        except Exception:
            return -1.0
    try:
        return float(cr)
    except Exception:
        return -1.0


def parse_index(html: str) -> list[dict]:
    items = []
    for m in re.finditer(
        r"<div class='col list-item__beast for_filter'\s+"
        r"data-search='([^']*)'\s+data-id='(\d+)'[^>]*>\s*"
        r"<a href='(/bestiary/[^']+/)'[^>]*>\s*"
        r"<span class='list-mark__danger'>\[<span>([^<]*)</span>\]</span>\s*"
        r"<div class='list-item-title'>([^<]*)</div>"
        r"(.*?)</a>",
        html,
        re.S,
    ):
        search, did, link, cr, title, rest = m.groups()
        parts = [p.strip() for p in search.split(",") if p.strip()]
        title_en = parts[1] if len(parts) > 1 else ""
        items.append(
            {
                "id": did,
                "link": link,
                "cr": cr.strip(),
                "crValue": cr_to_float(cr),
                "title": unescape(title).strip(),
                "titleEn": unescape(title_en).strip(),
                "npc": "list-icon__npc" in rest,
            }
        )
    return items


def parse_size_type_alignment(raw: str) -> tuple[str, str, str]:
    text = re.sub(r"\s+", " ", raw or "").strip()
    text = re.sub(r"\?\s*", "", text)
    size = ""
    for w in SIZE_WORDS:
        if text.lower().startswith(w.lower()):
            size = w
            text = text[len(w) :].strip(" ,")
            break
    alignment = ""
    if "," in text:
        typ, alignment = text.split(",", 1)
        typ = typ.strip()
        alignment = alignment.strip()
    else:
        typ = text.strip()
    return size, typ, alignment


def prefer_full_image(url: str) -> str:
    if not url:
        return ""
    if url.endswith("_s.jpg"):
        return url[:-6] + ".jpg"
    if url.endswith("_s.jpeg"):
        return url[:-7] + ".jpeg"
    if url.endswith("_s.png"):
        return url[:-6] + ".png"
    return url


def extract_image_url(html: str) -> str:
    m = re.search(r'og:image"\s+content="([^"]+)"', html)
    if not m:
        m = re.search(r"(https://dnd\.su/gallery/bestiary/[^\"'\s]+)", html)
    if not m:
        return ""
    url = m.group(1)
    if PLACEHOLDER_THUMB in url or "/img/thumbnail" in url:
        return ""
    if "gallery/bestiary" not in url:
        return ""
    return prefer_full_image(url)


def parse_beast_page(html: str, meta: dict) -> dict:
    title = meta.get("title") or ""
    title_en = meta.get("titleEn") or ""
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
    for sm in re.finditer(r'source-plaque[^>]*title="([^"]+)"', html):
        src = unescape(sm.group(1)).strip()
        if src and src not in sources:
            sources.append(src)

    body_m = re.search(r'itemprop="articleBody">(.*?)<div class="card__footer"', html, re.S)
    body = body_m.group(1) if body_m else ""

    params: dict[str, str] = {}
    size_type_alignment = ""
    sections: list[dict] = []

    for lm in re.finditer(r"<li([^>]*)>(.*?)</li>", body, re.S):
        attrs, chunk = lm.group(1), lm.group(2)
        if "size-type-alignment" in attrs:
            size_type_alignment = strip_tags(chunk)
            continue
        if "subsection" in attrs or "subsection" in chunk or "additionalInfo" in chunk:
            title_m = re.search(
                r'<(?:h3|strong)[^>]*>(.*?)</(?:h3|strong)>',
                chunk,
                re.S | re.I,
            )
            sec_title = strip_tags(title_m.group(1)) if title_m else ""
            # drop leading title from body if present
            content = chunk
            if title_m:
                content = chunk[title_m.end() :]
            content_html = clean_html(content)
            if content_html or sec_title:
                sections.append({"title": sec_title, "html": content_html})
            continue
        km = re.search(r"<strong>(.*?)</strong>\s*:?\s*(.*)", chunk, re.S)
        if not km:
            # unlabeled param lines like "Класс Доспеха 12"
            text = strip_tags(chunk)
            if text:
                # try split first words as key
                mm = re.match(
                    r"^(Класс Доспеха|Хиты|Скорость|Спасброски|Навыки|Чувства|Языки|Опасность|Иммунитет|Сопротивление|Уязвимость|Бонус мастерства)\s+(.*)$",
                    text,
                    re.I,
                )
                if mm:
                    params[mm.group(1)] = mm.group(2).strip()
                else:
                    params.setdefault("_raw", [])
                    if isinstance(params["_raw"], list):
                        params["_raw"].append(text)
            continue
        key = strip_tags(km.group(1)).rstrip(":")
        val = strip_tags(km.group(2))
        params[key] = val

    # Normalize raw list into string notes if any
    if isinstance(params.get("_raw"), list):
        params["Прочее"] = "\n".join(params.pop("_raw"))

    size, typ, alignment = parse_size_type_alignment(size_type_alignment)

    cr = meta.get("cr") or ""
    if not cr:
        danger = params.get("Опасность") or ""
        cm = re.match(r"([0-9]+(?:/[0-9]+)?)", danger.strip())
        if cm:
            cr = cm.group(1)

    image_url = extract_image_url(html)

    search = " ".join(
        [
            title,
            title_en,
            size,
            typ,
            alignment,
            cr,
            " ".join(sources),
            " ".join(f"{k} {v}" for k, v in params.items()),
            "npc" if meta.get("npc") else "",
        ]
    ).lower()

    return {
        "id": str(meta["id"]),
        "slug": meta.get("link", "").strip("/").split("/")[-1],
        "link": meta.get("link") or "",
        "title": title,
        "titleEn": title_en,
        "cr": cr,
        "crValue": cr_to_float(cr),
        "size": size,
        "type": typ,
        "alignment": alignment,
        "sizeTypeAlignment": size_type_alignment,
        "npc": bool(meta.get("npc")),
        "sources": sources,
        "source": sources[0] if sources else "",
        "params": {k: v for k, v in params.items() if k != "_raw"},
        "sections": sections,
        "imageUrl": image_url,
        "image": None,  # filled after download
        "search": search,
    }


def load_or_fetch_page(link: str) -> str:
    CACHE.mkdir(parents=True, exist_ok=True)
    slug = link.strip("/").replace("/", "_")
    path = CACHE / f"{slug}.html"
    if path.exists() and path.stat().st_size > 500:
        return path.read_text(encoding="utf-8")
    html = fetch_text(BASE + link)
    path.write_text(html, encoding="utf-8")
    return html


def download_image(beast_id: str, url: str) -> str | None:
    if not url:
        return None
    IMG_DIR.mkdir(parents=True, exist_ok=True)
    ext = ".jpg"
    low = url.lower()
    if low.endswith(".png"):
        ext = ".png"
    elif low.endswith(".webp"):
        ext = ".webp"
    elif low.endswith(".jpeg"):
        ext = ".jpeg"
    dest = IMG_DIR / f"{beast_id}{ext}"
    if dest.exists() and dest.stat().st_size > 200:
        return f"/img/bestiary/{beast_id}{ext}"
    try:
        data = fetch(url)
        if len(data) < 200:
            return None
        dest.write_bytes(data)
        return f"/img/bestiary/{beast_id}{ext}"
    except Exception:
        # fallback to thumbnail variant if full failed
        if not url.endswith("_s.jpg") and url.endswith(".jpg"):
            try:
                thumb = url[:-4] + "_s.jpg"
                data = fetch(thumb)
                if len(data) >= 200:
                    dest.write_bytes(data)
                    return f"/img/bestiary/{beast_id}{ext}"
            except Exception:
                return None
        return None


def write_static(beasts: list[dict], meta: dict) -> None:
    DETAILS_DIR.mkdir(parents=True, exist_ok=True)
    sizes = sorted({b["size"] for b in beasts if b.get("size")})
    types = sorted({b["type"] for b in beasts if b.get("type")}, key=lambda s: s.casefold())
    alignments = sorted({b["alignment"] for b in beasts if b.get("alignment")}, key=lambda s: s.casefold())
    sources = sorted(
        {src for b in beasts for src in (b.get("sources") or []) if src},
        key=lambda s: s.casefold(),
    )
    crs = sorted({b["cr"] for b in beasts if b.get("cr")}, key=lambda c: (cr_to_float(c), c))

    filters = {
        "crs": crs,
        "sizes": sizes,
        "types": types,
        "alignments": alignments,
        "sources": sources,
    }

    index_items = []
    for b in beasts:
        detail = {
            "id": b["id"],
            "title": b["title"],
            "titleEn": b["titleEn"],
            "cr": b["cr"],
            "crValue": b["crValue"],
            "size": b["size"],
            "type": b["type"],
            "alignment": b["alignment"],
            "sizeTypeAlignment": b.get("sizeTypeAlignment") or "",
            "npc": b["npc"],
            "sources": b.get("sources") or [],
            "source": b.get("source") or "",
            "params": b.get("params") or {},
            "sections": b.get("sections") or [],
            "image": b.get("image"),
            "link": ("https://dnd.su" + b["link"]) if b.get("link") else "",
        }
        (DETAILS_DIR / f"{b['id']}.json").write_text(
            json.dumps(detail, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        index_items.append(
            {
                "id": b["id"],
                "title": b["title"],
                "titleEn": b["titleEn"],
                "cr": b["cr"],
                "crValue": b["crValue"],
                "size": b["size"],
                "type": b["type"],
                "alignment": b["alignment"],
                "npc": b["npc"],
                "sources": b.get("sources") or [],
                "source": b.get("source") or "",
                "image": b.get("image"),
                "search": b.get("search") or "",
            }
        )

    INDEX_PATH.parent.mkdir(parents=True, exist_ok=True)
    INDEX_PATH.write_text(
        json.dumps(
            {"meta": meta, "filters": filters, "beasts": index_items},
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )


def main() -> None:
    print("Fetching bestiary index…", flush=True)
    index_html = fetch_text(INDEX_URL)
    cards = parse_index(index_html)
    print(f"Found {len(cards)} creatures", flush=True)

    beasts: list[dict] = []
    errors: list = []

    def work(card):
        try:
            html = load_or_fetch_page(card["link"])
            beast = parse_beast_page(html, card)
            beast["image"] = download_image(beast["id"], beast.get("imageUrl") or "")
            return beast, None
        except Exception as e:
            return None, (card.get("link"), str(e))

    done = 0
    with ThreadPoolExecutor(max_workers=10) as ex:
        futs = [ex.submit(work, c) for c in cards]
        for fut in as_completed(futs):
            beast, err = fut.result()
            done += 1
            if err:
                errors.append(err)
                print(f"[{done}/{len(cards)}] ERROR {err[0]}: {err[1]}", flush=True)
            else:
                beasts.append(beast)
                if done % 50 == 0 or done == len(cards):
                    with_img = sum(1 for b in beasts if b.get("image"))
                    print(f"[{done}/{len(cards)}] ok (images {with_img})", flush=True)

    beasts.sort(key=lambda b: (b.get("crValue", -1), b.get("title", "").casefold()))

    meta = {
        "source": "dnd.su/bestiary",
        "count": len(beasts),
        "withImages": sum(1 for b in beasts if b.get("image")),
        "errors": len(errors),
    }

    OUT_JSON.parent.mkdir(parents=True, exist_ok=True)
    OUT_JSON.write_text(
        json.dumps({"meta": meta, "beasts": beasts, "errors": errors}, ensure_ascii=False),
        encoding="utf-8",
    )
    write_static(beasts, meta)
    print(f"Wrote {OUT_JSON} ({len(beasts)} beasts, {meta['withImages']} images)")
    print(f"Wrote {INDEX_PATH} and {DETAILS_DIR}/")


if __name__ == "__main__":
    main()
