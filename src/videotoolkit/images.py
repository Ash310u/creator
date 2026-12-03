"""Find images you may use, from NASA, Wikimedia Commons and Openverse, and keep their credits.

Only public-domain, CC0 and CC BY images are kept: no share-alike, non-commercial
or no-derivatives licences, which don't suit paid or edited videos. Results come
back as one numbered contact sheet; chosen images are downloaded with their
credits written to credits.json next to them.
"""

from __future__ import annotations

import html
import json
import math
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass
from io import BytesIO
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw

from . import frames, paths
from .project import ProjectError

UA = {"User-Agent": "video-toolkit/0.1 (Claude Code video editing plugin)"}
SOURCES = ["nasa", "wikimedia", "openverse"]
LICENCES = ["pd", "cc0", "by"]
TILE = (320, 200)
FULL_WIDTH = 3840  # largest width downloaded
WIKI_WIDTHS = [960, 1280, 1920, 3840]  # Wikimedia serves only standard thumbnail widths


@dataclass
class Candidate:
    source: str
    title: str
    licence: str  # pd | cc0 | by
    licence_name: str
    creator: str
    page: str
    thumb: str
    full: str
    width: int | None
    height: int | None

    def credit(self) -> str:
        by = f" by {self.creator}" if self.creator else ""
        return f"\"{self.title}\"{by}, {self.licence_name}, {self.page}"


def _get(url: str, timeout: float = 20) -> bytes:
    for attempt in range(3):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=timeout) as r:
                return r.read()
        except urllib.error.HTTPError as exc:
            if exc.code in (429, 503) and attempt < 2:  # rate limited: wait and try again
                time.sleep(2 + 3 * attempt)
                continue
            raise
    raise AssertionError("unreachable")


def _get_json(url: str) -> Any:
    return json.loads(_get(url))


def _plain(text: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", "", text or ""))).strip()


def classify(name: str) -> str | None:
    """'pd', 'cc0' or 'by' for licences we accept, else None."""
    n = name.lower().replace("-", " ").replace("_", " ")
    if re.search(r"\b(sa|nc|nd)\b", n) or any(x in n for x in ("share alike", "sharealike", "noncommercial", "no deriv",
                                                                 "gfdl", "fair use", "all rights", "copyrighted")):
        return None
    if "cc0" in n or "cc zero" in n:
        return "cc0"
    if "public domain" in n or re.search(r"\b(pd|pdm)\b", n):
        return "pd"
    if re.search(r"\bcc by\b", n) or n.strip() in ("by", "attribution"):
        return "by"
    return None


def search_nasa(query: str, limit: int) -> list[Candidate]:
    data = _get_json("https://images-api.nasa.gov/search?" + urllib.parse.urlencode({"q": query, "media_type": "image"}))
    out = []
    for item in data["collection"]["items"][:limit]:
        d = item["data"][0]
        links = [link for link in item.get("links", []) if link.get("render") == "image"]
        if not links:
            continue
        links.sort(key=lambda link: link.get("width") or 0)
        thumb = next((link for link in links if (link.get("width") or 0) >= 300), links[-1])
        web = [link for link in links if link["href"].lower().endswith((".jpg", ".jpeg", ".png"))]
        full = (web or links)[-1]  # largest JPEG/PNG; the original is sometimes a huge TIFF
        creator = d.get("photographer") or d.get("secondary_creator") or "NASA"
        out.append(Candidate("nasa", d.get("title", d["nasa_id"]), "pd", "NASA (public domain)", creator,
                             f"https://images.nasa.gov/details/{d['nasa_id']}", thumb["href"], full["href"],
                             full.get("width"), full.get("height")))
    return out


def search_wikimedia(query: str, limit: int) -> list[Candidate]:
    params = {"action": "query", "format": "json", "generator": "search", "gsrsearch": f"{query} filetype:bitmap",
              "gsrnamespace": 6, "gsrlimit": min(50, limit * 3), "prop": "imageinfo",
              "iiprop": "url|extmetadata|size", "iiurlwidth": TILE[0]}
    data = _get_json("https://commons.wikimedia.org/w/api.php?" + urllib.parse.urlencode(params))
    pages = sorted(data.get("query", {}).get("pages", {}).values(), key=lambda p: p.get("index", 0))
    out = []
    for p in pages:
        info = (p.get("imageinfo") or [{}])[0]
        meta = info.get("extmetadata", {})
        name = meta.get("LicenseShortName", {}).get("value", "")
        lic = classify(name)
        if not lic:
            continue
        title = _plain(meta.get("ObjectName", {}).get("value", "")) or p["title"].removeprefix("File:").rsplit(".", 1)[0]
        full, w, h = info.get("url", ""), info.get("width"), info.get("height")
        thumb = info.get("thumburl", full)
        big_or_odd = (w or 0) > FULL_WIDTH or not full.lower().endswith((".jpg", ".jpeg", ".png"))
        if big_or_odd and re.search(r"/(?:lossy-|lossless-)?(?:page\d+-)?\d+px-", thumb):
            # Ask Wikimedia for a JPEG rendition at the largest standard width that fits.
            target = max([x for x in WIKI_WIDTHS if x <= min(FULL_WIDTH, w or FULL_WIDTH)] or [WIKI_WIDTHS[0]])
            full = re.sub(r"/((?:lossy-|lossless-)?(?:page\d+-)?)\d+px-", rf"/\g<1>{target}px-", thumb)
            if w and h:
                w, h = target, round(h * target / w)
        out.append(Candidate("wikimedia", title, lic, name, _plain(meta.get("Artist", {}).get("value", ""))[:120],
                             info.get("descriptionurl", ""), thumb, full, w, h))
        if len(out) >= limit:
            break
    return out


def search_openverse(query: str, limit: int) -> list[Candidate]:
    params = {"q": query, "license": "by,cc0,pdm", "page_size": min(20, limit), "mature": "false"}
    data = _get_json("https://api.openverse.org/v1/images/?" + urllib.parse.urlencode(params))
    out = []
    for r in data.get("results", []):
        lic = {"by": "by", "cc0": "cc0", "pdm": "pd"}.get(r.get("license", ""))
        if not lic:
            continue
        name = {"by": f"CC BY {r.get('license_version', '')}".strip(), "cc0": "CC0", "pd": "Public domain"}[lic]
        out.append(Candidate("openverse", r.get("title") or "untitled", lic, name, r.get("creator") or "",
                             r.get("foreign_landing_url") or r.get("url", ""), r.get("thumbnail") or r["url"], r["url"],
                             r.get("width"), r.get("height")))
    return out


SEARCHERS = {"nasa": search_nasa, "wikimedia": search_wikimedia, "openverse": search_openverse}


def _state_file(dest: Path) -> Path:
    return dest / ".find_images.json"


def search(query: str | list[str], dest: str = "assets/images", sources: list[str] | None = None,
           licences: list[str] | None = None, count: int = 12, min_width: int = 1000) -> tuple[str, Path | None]:
    """Search one query, or several at once (`count` results per query, one numbered sheet)."""
    queries = [query] if isinstance(query, str) else list(query)
    if not queries or len(queries) > 8:
        raise ProjectError("Give 1 to 8 queries.")
    found: list[Candidate] = []
    notes: list[str] = []
    for q in queries:
        got, n = _search_one(q, sources, licences, min(count, max(4, 32 // len(queries))), min_width)
        seen = {_norm_title(c.title) for c in found}
        found += [c for c in got if _norm_title(c.title) not in seen]
        notes += n
    return _present(queries, found, notes, dest, licences or LICENCES)


def _norm_title(title: str) -> str:
    return re.sub(r"[^a-z0-9]", "", title.lower())[:50]


def _search_one(query: str, sources: list[str] | None, licences: list[str] | None, count: int,
                min_width: int) -> tuple[list[Candidate], list[str]]:
    sources = sources or SOURCES
    licences = licences or LICENCES
    if bad := [s for s in sources if s not in SEARCHERS]:
        raise ProjectError(f"Unknown source(s) {bad}. Sources: {', '.join(SOURCES)}")
    if bad := [x for x in licences if x not in LICENCES]:
        raise ProjectError(f"Unknown licence(s) {bad}. Use pd, cc0, by.")
    found: list[Candidate] = []
    notes = []
    per = math.ceil(count * 1.5 / len(sources)) + 2
    with ThreadPoolExecutor(max_workers=len(sources)) as pool:
        futures = {s: pool.submit(SEARCHERS[s], query, per) for s in sources}
        results = {}
        for s, f in futures.items():
            try:
                results[s] = f.result()
            except Exception as exc:  # one source being down shouldn't stop the others
                notes.append(f"{s} unavailable ({type(exc).__name__})")
                results[s] = []
    # Interleave sources so the sheet shows variety.
    for i in range(max((len(v) for v in results.values()), default=0)):
        for s in sources:
            if i < len(results[s]):
                c = results[s][i]
                if c.licence in licences and (c.width is None or c.width >= min_width):
                    found.append(c)
    seen: set[str] = set()
    unique: list[Candidate] = []
    for c in found:  # the same picture is often on several sites
        if _norm_title(c.title) not in seen:
            seen.add(_norm_title(c.title))
            unique.append(c)
    return unique[:count], notes


def _present(queries: list[str], found: list[Candidate], notes: list[str], dest: str,
             licences: list[str]) -> tuple[str, Path | None]:
    found = found[:32]
    folder = paths.resolve(dest)
    folder.mkdir(parents=True, exist_ok=True)
    if not found:
        return "No usable images found" + (f" ({'; '.join(notes)})" if notes else "") + ". Try other words.", None

    def thumb(c: Candidate) -> Image.Image | None:
        try:
            im = Image.open(BytesIO(_get(c.thumb)))
            im.thumbnail(TILE)
            return im.convert("RGB")
        except Exception:
            return None

    with ThreadPoolExecutor(max_workers=6) as pool:
        thumbs = list(pool.map(thumb, found))
    cols = 4
    rows = math.ceil(len(found) / cols)
    sheet = Image.new("RGB", (cols * (TILE[0] + 4), rows * (TILE[1] + 4)), (20, 20, 20))
    draw = ImageDraw.Draw(sheet)
    font = frames._font(18)
    for i, (c, im) in enumerate(zip(found, thumbs, strict=True)):
        x, y = (i % cols) * (TILE[0] + 4), (i // cols) * (TILE[1] + 4)
        if im:
            sheet.paste(im, (x + (TILE[0] - im.width) // 2, y + (TILE[1] - im.height) // 2))
        label = f"{i + 1} {c.licence.upper()}"
        box = draw.textbbox((x + 4, y + 4), label, font=font)
        draw.rectangle((box[0] - 3, box[1] - 2, box[2] + 3, box[3] + 2), fill=(0, 0, 0))
        draw.text((x + 4, y + 4), label, font=font, fill=(255, 235, 0))
    sheet_path = folder / ".find_images_sheet.jpg"
    sheet.save(sheet_path, quality=80)
    _state_file(folder).write_text(json.dumps({"query": queries, "candidates": [asdict(c) for c in found]}, indent=1))

    lines = [f"{len(found)} image(s) for {', '.join(repr(q) for q in queries)} (licences: {', '.join(licences)}). "
             "Pick with action='download'."]
    for i, c in enumerate(found, start=1):
        size = f"{c.width}x{c.height}" if c.width else "size unknown"
        lines.append(f"{i}. {c.title[:70]} - {c.source}, {c.licence_name}, {size}")
    if notes:
        lines.append("Note: " + "; ".join(notes))
    return "\n".join(lines), sheet_path


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_")[:40] or "image"


def download(picks: list[int], names: list[str] | None = None, dest: str = "assets/images") -> str:
    folder = paths.resolve(dest, must_exist=True)
    state = _state_file(folder)
    if not state.exists():
        raise ProjectError("Search first (action='search'), then download by number.")
    cands = [Candidate(**c) for c in json.loads(state.read_text())["candidates"]]
    if names and len(names) != len(picks):
        raise ProjectError("Give one name per pick, or no names.")
    credits_file = folder / "credits.json"
    credits = json.loads(credits_file.read_text()) if credits_file.exists() else {}
    lines: list[str] = []
    failed: list[str] = []
    for k, n in enumerate(picks):
        if not 1 <= n <= len(cands):
            raise ProjectError(f"Pick {n} is not in the last search (1-{len(cands)}).")
        c = cands[n - 1]
        try:
            data = _get(c.full, timeout=90)
        except (OSError, urllib.error.URLError) as exc:  # one failure shouldn't lose the others
            failed.append(f"{n} ({c.title[:40]}): {getattr(exc, 'reason', None) or exc}")
            continue
        ext = Path(urllib.parse.urlparse(c.full).path).suffix.lower() or ".jpg"
        name = _slug(names[k]) if names else _slug(c.title)
        target = folder / f"{name}{ext}"
        i = 2
        while target.exists():
            target = folder / f"{name}_{i}{ext}"
            i += 1
        target.write_bytes(data)
        try:
            with Image.open(target) as im:
                size = f"{im.width}x{im.height}"
        except Exception:
            target.unlink(missing_ok=True)
            raise ProjectError(f"Pick {n} did not download as an image.") from None
        credits[target.stem] = {"title": c.title, "creator": c.creator, "licence": c.licence_name, "page": c.page,
                                "credit": c.credit(), "credit_required": c.licence == "by"}
        lines.append(f"{target.name} ({size}): {c.licence_name}" + (" - credit required" if c.licence == "by" else ""))
    credits_file.write_text(json.dumps(credits, indent=1))
    if failed:
        lines.append("Couldn't download (try again, or pick another): " + "; ".join(failed))
    need = [v["credit"] for v in credits.values() if v["credit_required"]]
    lines.append(f"Credits saved to {credits_file}." + (" Credit lines to show (end card or description):\n- " + "\n- ".join(need) if need else ""))
    return "\n".join(lines)
