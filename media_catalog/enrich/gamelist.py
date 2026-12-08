"""Titles and box art from EmulationStation / Batocera `gamelist.xml` files.

An emulator front-end keeps, in each system folder, a gamelist.xml mapping a
ROM file to its real name (`./sf2.zip` -> "Street Fighter II: The World
Warrior") and usually to a local image. Arcade ROMs are named by MAME short
names, so without this they show up as `sf2`, `mk2`, `88games`.

Like the ID3/NFO passes this reads real files, so it only works for drives
mounted right now. Rows corrected by hand (manual=1) are never touched; rows
already matched online (enriched=1) keep their title unless force=True.
"""
from __future__ import annotations

import datetime
import re
import xml.etree.ElementTree as ET
from pathlib import Path

from media_catalog import covers
from media_catalog.discover import _LIST_NUMBER_RE

_FIELDS = ("name", "image", "thumbnail", "releasedate", "developer",
           "publisher", "genre")


def _key(path: str) -> str:
    """`./Sub/Game.cue` -> `sub/game.cue`: how gamelist paths are compared."""
    p = path.strip().replace("\\", "/")
    while p.startswith("./"):
        p = p[2:]
    return p.strip("/").lower()


def read_gamelist(path: Path) -> dict[str, dict]:
    """{normalised rom path: {name, image, year, developer, genre}}.

    Hand-edited gamelists are often not well-formed XML (stray `&`, a missing
    close tag), so a failed parse falls back to reading each <game> block
    with a regex rather than losing the whole folder."""
    raw = path.read_bytes().decode("utf-8", "replace")
    games: list[dict] = []
    try:
        root = ET.fromstring(raw)
        for g in root.iter("game"):
            games.append({f: (g.findtext(f) or "").strip()
                          for f in ("path",) + _FIELDS})
    except ET.ParseError:
        for block in re.findall(r"<game\b.*?</game>", raw, re.S | re.I):
            d = {}
            for f in ("path",) + _FIELDS:
                m = re.search(rf"<{f}>(.*?)</{f}>", block, re.S | re.I)
                d[f] = (m.group(1).strip() if m else "")
            games.append(d)
    out: dict[str, dict] = {}
    for g in games:
        if not g.get("path"):
            continue
        year = None
        m = re.match(r"(\d{4})", g.get("releasedate") or "")
        # 1970 is the front-end default for "no date" (Unix epoch), not a year
        if m and 1970 < int(m.group(1)) <= 2100:
            year = int(m.group(1))
        name = _LIST_NUMBER_RE.sub("", g.get("name") or "").strip()
        out[_key(g["path"])] = {
            "name": name or None, "year": year,
            "image": g.get("image") or g.get("thumbnail") or None,
            "developer": g.get("developer") or None,
            "genre": g.get("genre") or None,
        }
    return out


def enrich_gamelist(conn, roots_by_label: dict, force: bool = False,
                    progress=None) -> dict:
    rows = conn.execute(
        "SELECT id, rel_path, drive_label, title, year, genre, cover_path,"
        " COALESCE(manual,0), COALESCE(enriched,0) FROM works"
        " WHERE type='game'").fetchall()
    now = datetime.datetime.now().isoformat(timespec="seconds")
    lists: dict[Path, dict | None] = {}
    updated = n_covers = skipped_offline = no_list = 0
    total = len(rows)
    for i, (wid, rel, label, title, year, genre, cover, manual,
            enriched) in enumerate(rows):
        root = roots_by_label.get(label)
        if not root:
            skipped_offline += 1
            continue
        if manual:
            continue
        rel = rel.replace("\\", "/")
        parts = rel.split("/")
        # the gamelist lives in the system folder: the ROM's own folder, or
        # one up for a game kept in a sub-folder (psx/Fighting Force/…)
        entry = sysdir = None
        for depth in (1, 2):
            if len(parts) <= depth:
                break
            d = Path(root, *parts[:-depth])
            gl = d / "gamelist.xml"
            if d not in lists:
                try:
                    lists[d] = read_gamelist(gl) if gl.is_file() else None
                except OSError:
                    lists[d] = None
            gl_map = lists[d]
            if gl_map:
                entry = gl_map.get(_key("/".join(parts[-depth:])))
                if entry:
                    sysdir = d
                    break
        if not entry:
            no_list += 1
            continue

        sets, vals = [], []
        if entry["name"] and (force or not enriched) and entry["name"] != title:
            sets.append("title=?"); vals.append(entry["name"])
        if entry["year"] and (force or not year):
            sets.append("year=?"); vals.append(entry["year"])
        if entry["genre"] and (force or not genre):
            sets.append("genre=?"); vals.append(entry["genre"])
        if not cover and entry["image"]:
            img = sysdir / entry["image"].replace("\\", "/").lstrip("./")
            if entry["image"].startswith("./"):
                img = sysdir / entry["image"][2:]
            try:
                stored = covers.store(img.read_bytes()) if img.is_file() else None
            except OSError:
                stored = None
            if stored:
                sets.append("cover_path=?"); vals.append(stored)
                n_covers += 1
        if sets:
            sets.append("provider=COALESCE(provider,'gamelist')")
            sets.append("updated_at=?"); vals.append(now)
            vals.append(wid)
            conn.execute(f"UPDATE works SET {', '.join(sets)} WHERE id=?", vals)
            updated += 1
        if i % 50 == 0:
            conn.commit()
            if progress:
                progress(i + 1, total, updated, n_covers)
    conn.commit()
    if progress:
        progress(total, total, updated, n_covers)
    return {"updated": updated, "covers": n_covers, "no_list": no_list,
            "skipped_offline": skipped_offline, "total": total}
