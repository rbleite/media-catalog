"""Discover media *works* by reading a drive-xray index (no re-scan).

Classifies index entries into games / movies / albums and extracts a raw title
+ identifier for later enrichment. The rules are intentionally data-driven
(GAME_ROOTS, extension sets, title-id regexes) so new layouts/platforms are a
config change, not a code change.
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
import sys
from pathlib import Path
from typing import Iterator

DX_REGISTRY = Path.home() / ".config" / "drive-xray" / "registry.json"


def _dx_module():
    """drive-xray's Python engine, when importable or checked out next to this
    project (~/tools/drive-xray, or $DRIVE_XRAY_HOME). Borrowed for its
    `resolve_root` — the content-fingerprint mount resolution that finds a
    drive indexed on another OS at its CURRENT mount point (e.g. indexed on
    macOS at /Volumes/X, plugged into Windows as E:\\). media-catalog stays
    fully usable without it; mounted-drive detection just falls back to the
    literal stored path, as before."""
    try:
        import drive_xray
        return drive_xray
    except ImportError:
        pass
    env = os.environ.get("DRIVE_XRAY_HOME")
    cands = [Path(env)] if env else []
    cands += [Path(__file__).resolve().parent.parent.parent / "drive-xray",
              Path.home() / "tools" / "drive-xray"]
    for cand in cands:
        if (cand / "drive_xray.py").is_file():
            sys.path.insert(0, str(cand))
            try:
                import drive_xray
                return drive_xray
            except Exception:
                return None
    return None

# --- extensions -----------------------------------------------------------
# NB: no bare "ts" — on a dev machine that's overwhelmingly TypeScript, not
# MPEG transport-stream video. Keep m2ts (unambiguous).
VIDEO_EXT = {
    "mkv", "mp4", "avi", "m4v", "mov", "wmv", "mpg", "mpeg",
    "m2ts", "vob", "divx", "flv", "webm", "mpe",
}
AUDIO_EXT = {
    "mp3", "flac", "wav", "m4a", "aac", "ogg", "wma", "opus",
    "aiff", "ape", "alac", "wv",
}
# subtitle sidecars — detected straight from the index (no file read) to flag
# movies that ship subtitles.
SUB_EXT = {"srt", "sub", "ass", "ssa", "vtt", "idx", "smi"}
# rom / disc-image containers that stand for a whole game
GAME_FILE_EXT = {
    "iso", "nsp", "xci", "nsz", "xcz", "wbfs", "rvz", "wad", "cso", "chd",
    "pkg", "gb", "gba", "gbc", "nds", "3ds", "z64", "n64", "v64", "nes",
    "sfc", "smc", "gcm", "rpx", "wux",
    # ROMs are frequently stored compressed under the console folders
    "zip", "7z", "rar",
}

# --- title-id → platform --------------------------------------------------
# PS3 serials: 4 letters + 5 digits (BCES01175, BLUS31550, NPEB…). PS4: CUSA.
_TITLEID_RE = re.compile(r"^([A-Z]{4})(\d{4,5})")
_PS3_PREFIXES = {"BCES", "BCUS", "BCJS", "BCAS", "BLES", "BLUS", "BLJM",
                 "BLJS", "BLAS", "BLKS", "NPEB", "NPUB", "NPJB", "NPEA",
                 "NPUA", "NPHB", "NPHA", "NPGB", "MRTC"}


def platform_from_titleid(name: str) -> str | None:
    m = _TITLEID_RE.match(name)
    if not m:
        return None
    prefix = m.group(1)
    if prefix == "CUSA":
        return "PS4"
    if prefix in _PS3_PREFIXES:
        return "PS3"
    return None


def titleid_and_name(folder_name: str) -> tuple[str | None, str]:
    """Split 'BCES01175-[Uncharted 3 Drakes Deception]' -> (id, clean name).
    Tolerates the mangled variants seen in the wild (missing bracket etc.)."""
    m = _TITLEID_RE.match(folder_name)
    tid = folder_name[: m.end()] if m else None
    rest = folder_name[m.end():] if m else folder_name
    rest = rest.lstrip(" -_")
    rest = rest.strip("[]").strip()
    return tid, rest


# Switch/3DS title-id: 16 hex in brackets, e.g. [010099C022B96000]
_ROM_ID_RE = re.compile(r"\[([0-9A-Fa-f]{16})\]")
# common site/scene prefixes in ROM filenames
_SITE_RE = re.compile(r"^\s*\[[^\]]*(?:\.com|nsw|romsns|ziperto)[^\]]*\]\s*", re.I)


def clean_rom_name(filename: str) -> tuple[str, str | None]:
    """ROM filename -> (clean title, title-id or None). Handles the
    'Name [0100…][v0][US](site).nsp' scene layout: title is the text before the
    first [ or (, the 16-hex id is extracted, version/region/site tags dropped."""
    stem = filename.rsplit(".", 1)[0]
    stem = _SITE_RE.sub("", stem)                    # drop a leading [site] tag
    mid = _ROM_ID_RE.search(stem)
    tid = mid.group(1).upper() if mid else None
    title = re.split(r"[\[\(]", stem)[0]             # cut at first [ or (
    title = re.sub(r"\s*-?\s*v\d+(?:\.\d+)*\s*$", "", title)  # trailing version
    title = re.sub(r"[._]+", " ", title)
    title = re.sub(r"\s+", " ", title).strip(" -")
    return (title or stem), tid


# --- games layout ---------------------------------------------------------
# (path prefix, platform, unit): 'folder' = each direct sub-dir is one game;
# 'file' = each direct file is one game. Matches the 8Tb layout; extend freely.
GAME_ROOTS: list[tuple[str, str, str]] = [
    ("M2/FuncionaisISO", "PS3", "folder"),
    ("PS4", "PS4", "folder"),
    ("Consolas/ROMS/Switch", "Switch", "file"),
    ("Switch", "Switch", "file"),          # 6Tb top-level Switch collection
    ("M2/Switch", "Switch", "file"),       # 8Tb
    ("Users/rleit/Desktop/Switch", "Switch", "file"),  # Criativo (Windows)
    ("Consolas/ROMS/Wii", "Wii", "file"),
    ("Consolas/ROMS/WiiU", "WiiU", "file"),
    ("Consolas/ROMS/PS2", "PS2", "file"),
    ("Consolas/ROMS/PS1", "PS1", "file"),
    ("Consolas/ROMS/GameCube", "GameCube", "file"),
    ("Consolas/ROMS/3DS", "3DS", "file"),
    ("Consolas/ROMS/DS", "DS", "file"),
]

# --- emulator front-end layouts (EmulationStation / Batocera / RetroArch) --
# A card or drive set up for a front-end has one folder per system, named by
# its short code (snes, gba, mame, cps2…), with the ROMs straight inside —
# arcade ones zipped. GAME_ROOTS above are fixed paths of other drives, so a
# card laid out like this came out as zero games.
_ARC = frozenset({"zip", "7z", "chd"})
# disc images: the descriptor counts as the game, its track files do not
_DISC_MAIN = frozenset({"cue", "m3u", "gdi", "ccd", "chd", "iso", "pbp",
                        "cso", "cdi", "mds", "rvz", "wbfs", "gcm", "ciso",
                        "wia", "wux", "wua", "rpx", "nsp", "xci"})
_DISC_TRACK = frozenset({"bin", "img", "sub", "raw", "wav", "mdf"})


def _sys(platform: str, *exts: str, disc: bool = False):
    return platform, frozenset(exts) | (_DISC_MAIN if disc else frozenset()), disc


SYSTEM_FOLDERS: dict[str, tuple[str, frozenset, bool]] = {
    # arcade — one zip per game, named by the MAME short name
    **{k: _sys("Arcade", *_ARC) for k in (
        "mame", "fbneo", "fba", "arcade", "varcade", "cps1", "cps2", "cps3",
        "neogeo", "naomi", "naomi2", "atomiswave", "mame2003",
        "mame2003-plus", "mame2010", "daphne", "model2", "model3")},
    "nes": _sys("NES", "nes", "fds", "unf", "unif", "zip", "7z"),
    "fds": _sys("NES", "fds", "zip"),
    "snes": _sys("SNES", "smc", "sfc", "fig", "swc", "bs", "zip", "7z"),
    "sfc": _sys("SNES", "smc", "sfc", "zip", "7z"),
    "gb": _sys("Game Boy", "gb", "zip", "7z"),
    "gbc": _sys("Game Boy Color", "gbc", "gb", "zip", "7z"),
    "gba": _sys("GBA", "gba", "zip", "7z"),
    "n64": _sys("N64", "n64", "z64", "v64", "zip", "7z"),
    "nds": _sys("DS", "nds", "zip", "7z"),
    "3ds": _sys("3DS", "3ds", "cia", "cci", "cxi", "3dsx"),
    "gc": _sys("GameCube", disc=True), "ngc": _sys("GameCube", disc=True),
    "gamecube": _sys("GameCube", disc=True),
    "wii": _sys("Wii", disc=True), "wii&ngc": _sys("Wii", disc=True),
    "wiiu": _sys("WiiU", disc=True),
    "switch": _sys("Switch", "nsp", "xci", "nsz", "xcz"),
    "megadrive": _sys("Mega Drive", "md", "gen", "bin", "smd", "68k", "sgd",
                      "zip", "7z"),
    "genesis": _sys("Mega Drive", "md", "gen", "bin", "smd", "zip", "7z"),
    "mastersystem": _sys("Master System", "sms", "zip", "7z"),
    "gamegear": _sys("Game Gear", "gg", "zip", "7z"),
    "sega32x": _sys("32X", "32x", "zip", "7z"),
    "segacd": _sys("Mega CD", disc=True),
    "saturn": _sys("Saturn", disc=True), "ss": _sys("Saturn", disc=True),
    "dreamcast": _sys("Dreamcast", disc=True),
    "psx": _sys("PS1", disc=True), "ps1": _sys("PS1", disc=True),
    "ps2": _sys("PS2", disc=True),
    "psp": _sys("PSP", disc=True),
    "pcengine": _sys("PC Engine", "pce", "zip", "7z"),
    "pcenginecd": _sys("PC Engine CD", disc=True),
    "tg16": _sys("PC Engine", "pce", "zip", "7z"),
    "msx": _sys("MSX", "rom", "mx1", "mx2", "dsk", "cas", "zip"),
    "msx1": _sys("MSX", "rom", "mx1", "dsk", "cas", "zip"),
    "msx2": _sys("MSX2", "rom", "mx2", "dsk", "cas", "zip"),
    "msx2+": _sys("MSX2+", "rom", "mx2", "dsk", "cas", "zip"),
    "wswan": _sys("WonderSwan", "ws", "zip"),
    "wswanc": _sys("WonderSwan Color", "wsc", "zip"),
    "ngp": _sys("Neo Geo Pocket", "ngp", "zip"),
    "ngpc": _sys("Neo Geo Pocket Color", "ngc", "ngpc", "zip"),
    "atari2600": _sys("Atari 2600", "a26", "bin", "zip"),
    "atari7800": _sys("Atari 7800", "a78", "zip"),
    "lynx": _sys("Lynx", "lnx", "zip"),
    "pico8": _sys("PICO-8", "p8"),          # carts are .p8 or .p8.png
    "openbor": _sys("OpenBOR", "pak"),
}
# front-end media / emulator data living inside a system folder
_FRONTEND_SKIP_DIRS = {"images", "image", "video", "videos", "media", "manuals",
                       "snap", "snaps", "boxart", "wheel", "marquees",
                       "screenshots", "titles", "thumbnails", "downloaded_images",
                       "cfg", "saves", "states", "hi", "nvram", "diff"}
# a system-named folder under one of these is emulator files, bios or saves
_NOT_ROM_PARENTS = {"emulators", "emulator", "cores", "bios", "system",
                    "saves", "states", "config", "configs", "plugins"}
# the user's own ordering ("001 Donkey Kong Country 2") — stripped from titles
_LIST_NUMBER_RE = re.compile(r"^\d{1,3}\s+(?=\S)")
# zero-padded ("049 Aero Star") is a list number even in a mostly-unnumbered
# folder; 007 is the one title that really starts that way
_PADDED_NUMBER_RE = re.compile(r"^(?!007\b)0\d{1,2}\s+(?=\S)")
_DISC_TAG_RE = re.compile(r"\s*[\(\[](?:disc|disk|cd|track)\s*\d+[^\)\]]*[\)\]]", re.I)


def _rom_ext(base: str) -> str:
    low = base.lower()
    return "p8" if low.endswith(".p8.png") else _ext(base)


def _ancestor_in(rel: str, dirs) -> str | None:
    """The nearest ancestor folder of `rel` (or rel itself) that is in dirs.
    Walks the path instead of testing every folder, so it stays cheap on
    indexes with millions of rows."""
    while rel:
        if rel in dirs:
            return rel
        cut = rel.rfind("/")
        if cut < 0:
            return None
        rel = rel[:cut]
    return None


def frontend_systems(rows) -> dict[str, tuple[str, frozenset, bool]]:
    """rel_path of each folder laid out for an emulator front-end -> system.

    A folder counts when its name is a known system code AND it looks like a
    front-end layout: it holds a gamelist.xml, or it sits next to at least two
    other system folders. A folder called `gb` or `ss` somewhere in lab data
    -- even both side by side -- is not a console collection."""
    dirs = {rel for rel, is_dir, _s, _m in rows if is_dir}
    files = {rel for rel, is_dir, _s, _m in rows if not is_dir}
    cand = {rel: SYSTEM_FOLDERS[_basename(rel).lower()] for rel in dirs
            if _basename(rel).lower() in SYSTEM_FOLDERS
            # emustation/emulators/mame holds the emulator, not games
            and not ("/" in rel and _basename(rel.rsplit("/", 1)[0]).lower()
                     in _NOT_ROM_PARENTS)}
    siblings: dict[str, int]
    # emulator data folders inside a system folder (cps1/mame2003/cfg…) are
    # not systems of their own
    cand = {rel: spec for rel, spec in cand.items()
            if "/" not in rel or _ancestor_in(rel.rsplit("/", 1)[0], cand) is None}
    siblings = {}
    for rel in cand:
        parent = rel.rsplit("/", 1)[0] if "/" in rel else ""
        siblings[parent] = siblings.get(parent, 0) + 1
    return {rel: spec for rel, spec in cand.items()
            if f"{rel}/gamelist.xml" in files
            or siblings[rel.rsplit("/", 1)[0] if "/" in rel else ""] >= 3}


def frontend_games(rows, label: str) -> tuple[list[dict], set[str]]:
    """Games inside front-end system folders, and the folders they claimed.

    Each ROM straight inside a system folder is one game; for disc systems
    the descriptor (.cue/.chd/.iso…) is the game and its .bin tracks are not,
    and a sub-folder holding a disc is one game. Numbered lists
    ("001 Donkey Kong Country 2") lose the number when most of the folder is
    numbered, so `1942.zip` keeps its name."""
    systems = frontend_systems(rows)
    if not systems:
        return [], set()
    by_dir: dict[str, list] = {}
    for row in rows:
        rel = row[0]
        if "/" in rel:
            by_dir.setdefault(rel.rsplit("/", 1)[0], []).append(row)

    # files below each direct sub-folder of a disc system, gathered in one
    # pass over the index
    disc_subs = {rel for rel, is_dir, _s, _m in rows if is_dir and "/" in rel
                 and rel.rsplit("/", 1)[0] in systems
                 and systems[rel.rsplit("/", 1)[0]][2]}
    under_sub: dict[str, list] = {}
    if disc_subs:
        for row in rows:
            if row[1] or _basename(row[0]).startswith("._"):
                continue
            anc = _ancestor_in(row[0].rsplit("/", 1)[0] if "/" in row[0] else "",
                               disc_subs)
            if anc:
                under_sub.setdefault(anc, []).append(row)

    games: list[dict] = []
    for sysdir, (platform, exts, disc) in systems.items():
        kids = by_dir.get(sysdir, [])
        roms = [r for r in kids if not r[1]
                and not _basename(r[0]).startswith("._")
                and _rom_ext(_basename(r[0])) in exts]
        numbered = sum(bool(_LIST_NUMBER_RE.match(_basename(r[0]))) for r in roms)
        strip = numbered >= 3 and numbered * 2 > len(roms)

        def title_of(name: str) -> str:
            if name.lower().endswith(".p8.png"):
                name = name[:-4]
            t, _tid = clean_rom_name(name) if "." in name else (name, None)
            t = _DISC_TAG_RE.sub("", t).strip()
            t = _LIST_NUMBER_RE.sub("", t) if strip else _PADDED_NUMBER_RE.sub("", t)
            return t or name

        seen: dict[str, dict] = {}
        for rel, _d, size, mtime in roms:
            base = _basename(rel)
            stem = _DISC_TAG_RE.sub("", base.rsplit(".", 1)[0]).strip().lower()
            if stem in seen:                     # Disc 2 of the same game
                seen[stem]["size_bytes"] += size or 0
                continue
            seen[stem] = {
                "type": "game", "platform": platform, "title": title_of(base),
                "title_raw": base, "identifier": None, "rel_path": rel,
                "drive_label": label, "size_bytes": size or 0,
                "mtime": mtime or 0.0}
        if disc:
            # loose track files whose stem has no descriptor: a bare .bin game
            for rel, _d, size, mtime in kids:
                base = _basename(rel)
                if _d or base.startswith("._") or _ext(base) not in _DISC_TRACK:
                    continue
                stem = _DISC_TAG_RE.sub("", base.rsplit(".", 1)[0]).strip().lower()
                stem = re.sub(r"\s*\(track\s*\d+\)", "", stem)
                if any(k == stem or k.startswith(stem) or stem.startswith(k)
                       for k in seen):
                    continue
                if _ext(base) == "bin" and not any(
                        _ext(_basename(o[0])) in ("cue", "ccd") for o in kids):
                    seen[stem] = {
                        "type": "game", "platform": platform,
                        "title": title_of(base), "title_raw": base,
                        "identifier": None, "rel_path": rel,
                        "drive_label": label, "size_bytes": size or 0,
                        "mtime": mtime or 0.0}
            # one sub-folder per game
            for rel, is_dir, _s, mtime in kids:
                base = _basename(rel)
                if not is_dir or base.lower() in _FRONTEND_SKIP_DIRS \
                        or base.lower().startswith("mame20"):
                    continue
                inner = under_sub.get(rel, [])
                if not any(_rom_ext(_basename(r[0])) in exts | _DISC_TRACK
                           for r in inner):
                    continue
                seen[rel] = {
                    "type": "game", "platform": platform,
                    "title": title_of(base), "title_raw": base,
                    "identifier": None, "rel_path": rel, "drive_label": label,
                    "size_bytes": sum(r[2] or 0 for r in inner),
                    "mtime": max([r[3] or 0 for r in inner] + [mtime or 0])}
        games.extend(seen.values())
    return games, set(systems)

# Movies and music are scoped to collection roots — a video/audio file loose
# in Downloads, node_modules or a game folder is NOT a catalogued title.
# These match the 6Tb layout (discovered from the drive-xray index); roots only
# match on drives where the path exists, so a global list scopes naturally.
MOVIE_ROOTS: list[str] = [
    "Ricardo/HD Movies",
    "Ricardo/Divx",
    "Ricardo/Disney.Home.Collection.PORTUGUESE.DVDRip.Fox-dh",
    "Air2/Movies",
    # NB: the nested drive backups (Ricardo/2Tb, Passport1G, WD500) are
    # deliberately NOT movie roots — they're full-drive backups full of home
    # videos / work files, which polluted the movie catalog (19% TMDB match vs
    # 59% on the curated folders). They ARE kept in MUSIC_ROOTS below, where the
    # MP3/Artist/Album structure is clean.
]
MUSIC_ROOTS: list[str] = [
    "MP3",
    "Ricardo/2Tb",
    "Ricardo/Passport1G",
    "Ricardo/WD500",
]

_SKIP_NAMES = {".ds_store", "._.ds_store"}


def _under_prefixes(rel: str, prefixes: list[str]) -> bool:
    return any(rel == p or rel.startswith(p + "/") for p in prefixes)


def _ext(name: str) -> str:
    d = name.rfind(".")
    return name[d + 1:].lower() if d >= 0 else ""


def _basename(rel: str) -> str:
    s = rel.rfind("/")
    return rel[s + 1:] if s >= 0 else rel


_YEAR_RE = re.compile(r"(?:19|20)\d{2}")
# release / quality / source tags — everything from the first one on is junk
_TAG_RE = re.compile(
    r"\b(?:1080p|720p|480p|2160p|4k|uhd|bluray|blu-ray|brrip|bdrip|dvdrip|"
    r"dvdscr|hdrip|webrip|web-dl|webdl|hdtv|hdts|x264|x265|h264|h265|hevc|"
    r"xvid|divx|ac3|aac|dts|cam|ts|r5|line|remux|proper|repack|internal|"
    r"limited|unrated|extended|remastered|multi|dual|dublado|legendado)\b",
    re.I,
)


def _clean_movie_title(name: str) -> tuple[str, int | None]:
    """Parse a release name into (title, year). Uses the LAST plausible year
    so a title containing a number ('2001 A Space Odyssey 1968 720p') keeps the
    number and picks 1968. Everything from the first release/quality tag on is
    dropped. Good enough for a TMDB search to disambiguate."""
    stem = name
    for ext in (".mkv", ".mp4", ".avi", ".m4v", ".mov", ".wmv"):
        if stem.lower().endswith(ext):
            stem = stem[: -len(ext)]
            break
    spaced = re.sub(r"[._]+", " ", stem)
    years = list(_YEAR_RE.finditer(spaced))
    if years:
        last = years[-1]
        year = int(last.group(0))
        title = spaced[: last.start()]
    else:
        year, title = None, spaced
        tag = _TAG_RE.search(title)      # no year → still cut at first tag
        if tag:
            title = title[: tag.start()]
    title = re.sub(r"\s+", " ", title).strip(" -[]()")
    return (title or spaced), year


# --- TV series layout -----------------------------------------------------
# Folders holding TV episodes; a video under one of these is an episode, not a
# movie. Matched on any drive where the path exists (like MOVIE_ROOTS).
SERIES_ROOTS: list[str] = ["Series", "TV", "TV Shows", "TVShows", "Séries"]

# scene release-group / site suffixes to strip off a show name
_RELGRP_RE = re.compile(
    r"[-\s]+(?:lol|fqm|2hd|ngpr|fov|dimension|asap|killers|crimson|"
    r"crewsade|immerse|excellence|river|bajskorv|tla|notv|bia|evolve|"
    r"legendasdivx|www\.[^\s]*).*$", re.I)


def _clean_show(raw: str) -> str:
    s = re.sub(r"[._]+", " ", raw)
    s = _RELGRP_RE.sub("", s)                 # drop trailing release group / site
    s = _TAG_RE.sub("", s)                    # drop quality/source tags
    s = re.sub(r"\bcomplete\b", "", s, flags=re.I)
    s = re.sub(r"\s+", " ", s).strip(" -._[](){}")
    if s and s == s.lower():                  # title-case only all-lowercase names
        s = s.title()
    return s


def _norm_show(show: str) -> str:
    return re.sub(r"[^a-z0-9]", "", show.lower())


# release / quality / source tags that follow an episode marker
_SOURCE_TAGS = (r"(?:hdtv|hdrip|web|webrip|web-dl|720p|480p|1080p|2160p|"
                r"x264|x265|h264|hevc|xvid|divx|dvdrip|bluray|pdtv|repack|"
                r"proper|internal)")


def parse_tv(name: str, strong: bool = False) -> tuple[str, int, int | None] | None:
    """Parse a TV release name → (show, season, episode|None), or None.

    `strong=True` accepts ONLY the self-identifying patterns — explicit SxxEyy or
    the literal word "Season N" — which virtually never false-match. Use it when
    scanning outside a dedicated Series/ root, so lab/scientific names (`5Mm 63X`,
    `18Dpf …`) aren't mistaken for episodes. `strong=False` also trusts the weaker
    bare-Sxx and compact `401`/`2301` forms, safe only inside a Series/ root.

      Bones.S07E01…              → ('Bones', 7, 1)
      Californication Season 5…  → ('Californication', 5, None)  season pack
      Homeland.S01               → ('Homeland', 1, None)          weak
      the.simpsons.2301.hdtv     → ('The Simpsons', 23, 1)        weak
    """
    stem = name
    for ext in (".mkv", ".mp4", ".avi", ".m4v", ".mov", ".wmv", ".ts"):
        if stem.lower().endswith(ext):
            stem = stem[: -len(ext)]
            break
    s = re.sub(r"[._]+", " ", stem)

    m = re.search(r"(.+?)\s[Ss](\d{1,2})[Ee](\d{1,3})", s)          # SxxEyy
    if m:
        return _clean_show(m.group(1)), int(m.group(2)), int(m.group(3))
    m = re.search(r"(.+?)\s(?:complete\s)?[Ss]eason\s(\d{1,2})", s, re.I)  # Season N
    if m:
        return _clean_show(m.group(1)), int(m.group(2)), None
    if strong:                                    # weaker forms below aren't safe
        return None                               # outside a Series/ root
    m = re.search(r"(.+?)\s[Ss](\d{1,2})(?:\s|$)", s)              # Sxx pack
    if m:
        return _clean_show(m.group(1)), int(m.group(2)), None
    # '1x01' / '2x05' — common on older and European releases, and currently
    # invisible to the catalogue. Weak by design, since print and canvas sizes
    # share the shape ('photo 4x6 print', 'IMG 20x30 canvas'), so it must both
    # stay inside a Series/ root AND sit where an episode marker sits: at the
    # end, before a source tag, or joined to a second marker ('6x17-6x18').
    # The leading \s also keeps it off resolutions — in '1920x1080' no 1-2
    # digit run begins right after whitespace.
    m = re.search(rf"(.+?)\s(\d{{1,2}})[xX](\d{{1,3}})"
                  rf"(?:\s+{_SOURCE_TAGS}|[-–]\s*\d|\s*$)", s, re.I)
    if m:
        return _clean_show(m.group(1)), int(m.group(2)), int(m.group(3))
    # compact NNN / NNNN right before a source tag, e.g. '401 hdtv', '2301 hdtv'.
    # Guard against years: a 4-digit 19xx/20xx is a year, not SxxEyy.
    m = re.search(rf"(.+?)\s(\d{{3,4}})\s{_SOURCE_TAGS}", s, re.I)
    if m:
        num = m.group(2)
        if not (len(num) == 4 and 1900 <= int(num) <= 2099):
            season, episode = int(num[:-2]), int(num[-2:])
            if season >= 1:
                return _clean_show(m.group(1)), season, episode
    return None


def scan_index(db_path: Path, label: str,
               movie_roots: list[str] | None = None,
               music_roots: list[str] | None = None,
               series_roots: list[str] | None = None) -> Iterator[dict]:
    """Yield work dicts discovered in one drive-xray db (latest snapshot).

    Games are found by GAME_ROOTS + title-id patterns (folder- or file-unit).
    Movies/albums/series are only catalogued under `movie_roots`/`music_roots`/
    `series_roots` (defaults = module constants) so scattered clips, camera
    footage and node_modules never masquerade as titles."""
    movie_roots = MOVIE_ROOTS if movie_roots is None else movie_roots
    music_roots = MUSIC_ROOTS if music_roots is None else music_roots
    series_roots = SERIES_ROOTS if series_roots is None else series_roots

    conn = sqlite3.connect(db_path)
    try:
        sid = conn.execute("SELECT MAX(id) FROM snapshots").fetchone()[0]
        if sid is None:
            return
        rows = conn.execute(
            "SELECT rel_path, is_dir, size, mtime FROM entries"
            " WHERE snapshot_id=? AND error IS NULL", (sid,),
        ).fetchall()
    finally:
        conn.close()

    # Windows-indexed drives use backslash separators — normalise to '/' so the
    # root/prefix and basename logic (all '/'-based) works uniformly.
    rows = [(rel.replace("\\", "/"), is_dir, size, mtime)
            for rel, is_dir, size, mtime in rows]

    game_roots = sorted(GAME_ROOTS, key=lambda r: -len(r[0]))  # longest first

    def under_game_root(rel: str):
        for prefix, platform, unit in game_roots:
            if rel == prefix or rel.startswith(prefix + "/"):
                return prefix, platform, unit
        return None

    # --- pass 1: identify games ---------------------------------------------
    folder_games: dict[str, dict] = {}   # rel_path -> work (size filled below)
    file_games: list[dict] = []
    # emulator front-end folders (snes/, mame/, cps2/…) unless a fixed
    # GAME_ROOT already covers that path
    fe_games, fe_dirs = frontend_games(
        [r for r in rows if not under_game_root(r[0])], label)
    file_games.extend(fe_games)

    def in_frontend(rel: str) -> bool:
        return _ancestor_in(rel, fe_dirs) is not None

    for rel, is_dir, size, mtime in rows:
        base = _basename(rel)
        if base.lower() in _SKIP_NAMES or base.startswith("._"):
            continue  # macOS AppleDouble sidecars (._foo) are not titles
        if fe_dirs and in_frontend(rel):
            continue
        hit = under_game_root(rel)
        if hit:
            prefix, platform, unit = hit
            # direct child of the root: non-empty sub-path with no further "/".
            # (excludes the root folder itself and anything deeper.)
            sub = rel[len(prefix):].strip("/")
            is_direct = bool(sub) and "/" not in sub
            if unit == "folder" and is_dir and is_direct:
                tid, name = titleid_and_name(base)
                folder_games[rel] = {
                    "type": "game", "platform": platform,
                    "title": name or base, "title_raw": base,
                    "identifier": tid, "rel_path": rel,
                    "drive_label": label, "size_bytes": 0,
                    "mtime": mtime or 0.0,
                }
            elif unit == "file" and not is_dir and is_direct:
                if _ext(base) not in GAME_FILE_EXT:
                    continue  # skip .rar/.zip/sigpatches/etc under a rom root
                title, tid = clean_rom_name(base)
                file_games.append({
                    "type": "game", "platform": platform,
                    "title": title, "title_raw": base,
                    "identifier": tid, "rel_path": rel,
                    "drive_label": label, "size_bytes": size,
                    "mtime": mtime or 0.0,
                })
            continue
        if is_dir:  # title-id folder anywhere (fallback outside known roots)
            plat = platform_from_titleid(base)
            if plat:
                tid, name = titleid_and_name(base)
                folder_games[rel] = {
                    "type": "game", "platform": plat,
                    "title": name or base, "title_raw": base,
                    "identifier": tid, "rel_path": rel,
                    "drive_label": label, "size_bytes": 0,
                    "mtime": mtime or 0.0,
                }

    # --- aggregate descendant sizes for folder-unit games (games don't nest,
    #     so each file belongs to at most one game folder) --------------------
    if folder_games:
        for rel, is_dir, size, mtime in rows:
            if is_dir or not size:
                continue
            parts = rel.split("/")
            for k in range(len(parts) - 1, 0, -1):
                anc = "/".join(parts[:k])
                if anc in folder_games:
                    folder_games[anc]["size_bytes"] += size
                    if (mtime or 0) > (folder_games[anc].get("mtime") or 0):
                        folder_games[anc]["mtime"] = mtime
                    break

    yield from folder_games.values()
    yield from file_games

    # --- pass 2: movies / albums, scoped to collection roots ----------------
    if not (movie_roots or music_roots):
        return

    def _parent(rel: str) -> str:
        s = rel.rfind("/")
        return rel[:s] if s >= 0 else "."

    # Movies: one work per *release folder* (the video's parent). A video
    # sitting directly in a root becomes a per-file movie. Grouping by folder
    # collapses CD1/CD2/sample files and uses the tidy release-folder name, and
    # works at any depth inside the nested drive backups.
    movie_folders: dict[str, dict] = {}   # folder -> work
    movie_folder_size: dict[str, int] = {}
    movie_folder_mtime: dict[str, float] = {}
    movie_dir_has_sub: set = set()        # folders holding a subtitle sidecar
    # Albums: one work per folder that directly contains audio; artist = the
    # folder above it (Artist/Album/tracks), when that is not the root.
    album_folders: dict[str, dict] = {}
    album_folder_size: dict[str, int] = {}
    album_folder_mtime: dict[str, float] = {}

    for rel, is_dir, size, mtime in rows:
        if is_dir:
            continue
        _b = _basename(rel)
        if _under_prefixes(rel, series_roots) or parse_tv(_b, strong=True):
            continue                         # a TV item — handled by pass 3
        ext = _ext(_b)
        if ext in SUB_EXT and _under_prefixes(rel, movie_roots):
            movie_dir_has_sub.add(_parent(rel))
            continue
        if ext in VIDEO_EXT and _under_prefixes(rel, movie_roots):
            folder = _parent(rel)
            if _under_prefixes(folder, movie_roots) and folder not in (movie_roots):
                key, name = folder, _basename(folder)
            else:                       # video directly in a root
                key, name = rel, _basename(rel)
            movie_folder_size[key] = movie_folder_size.get(key, 0) + (size or 0)
            if (mtime or 0) > movie_folder_mtime.get(key, 0):
                movie_folder_mtime[key] = mtime or 0.0
            if key not in movie_folders:
                title, year = _clean_movie_title(name)
                movie_folders[key] = {
                    "type": "movie", "platform": None, "title": title,
                    "title_raw": name, "year": year, "identifier": None,
                    "rel_path": key, "drive_label": label,
                }
        elif ext in AUDIO_EXT and _under_prefixes(rel, music_roots):
            folder = _parent(rel)
            album_folder_size[folder] = album_folder_size.get(folder, 0) + (size or 0)
            if (mtime or 0) > album_folder_mtime.get(folder, 0):
                album_folder_mtime[folder] = mtime or 0.0
            if folder not in album_folders:
                # artist = the folder above the album, unless that IS a root
                # (Artist/Album/tracks -> artist; Root/Album/tracks -> none)
                parent = _parent(folder)
                artist = (_basename(parent)
                          if parent not in music_roots and parent != "."
                          else None)
                album_folders[folder] = {
                    "type": "album", "platform": None,
                    "title": _basename(folder), "title_raw": _basename(folder),
                    "artist": artist, "identifier": None,
                    "rel_path": folder, "drive_label": label,
                }

    for key, w in movie_folders.items():
        w["size_bytes"] = movie_folder_size.get(key)
        w["mtime"] = movie_folder_mtime.get(key, 0.0)
        # a subtitle sitting in the release folder (or, for a root-direct movie,
        # in the same dir) marks the film as subtitled — read straight from the
        # index, no file access.
        w["has_subtitles"] = int(key in movie_dir_has_sub
                                 or _parent(key) in movie_dir_has_sub)
        yield w
    for folder, w in album_folders.items():
        w["size_bytes"] = album_folder_size.get(folder)
        w["mtime"] = album_folder_mtime.get(folder, 0.0)
        yield w

    # --- pass 3: TV series, scoped to series roots --------------------------
    # The layout is flat (Series/Show.S01E01…, Series/Show.Season 2…), so each
    # *direct child* of a series root is one episode/season unit. Parse its name,
    # group by show, and aggregate sizes + which seasons/episodes are present.
    def _under_series_root(rel: str) -> bool:
        return any(rel == r or rel.startswith(r + "/") for r in series_roots)

    def _is_junk(base: str) -> bool:
        lb = base.lower()
        return (base.startswith("._") or _ext(base) in SUB_EXT
                or lb.startswith("sample")          # release preview clips
                or "www." in lb or "legendas" in lb or base in _SKIP_NAMES)

    # Find TV "nodes" = entries whose name identifies an episode/season/show.
    # Inside a Series/ root the full parser is trusted (weak 401/2301 forms);
    # everywhere else only the strong SxxEyy / "Season N" signal is, so scientific
    # names (63X magnifications, sample ids) are never mistaken for TV.
    tv_node: dict[str, tuple[str, int, int | None]] = {}   # rel -> (show,season,ep)
    tv_dirs: set[str] = set()          # which of those nodes are folders
    for rel, is_dir, size, mtime in rows:
        base = _basename(rel)
        if _is_junk(base):
            continue
        # What a file IS beats what it is called: a .jpg is never an episode,
        # whatever its name looks like. The movie pass has always required a
        # video extension; this one did not, which is how 'photo 4x6 print.jpg'
        # could reach the parser at all. Directories are exempt — a show or
        # season node is a folder ('Breaking Bad/Season 1') with no extension.
        if not is_dir and _ext(base) not in VIDEO_EXT:
            continue
        parsed = parse_tv(base, strong=not _under_series_root(rel))
        if parsed and len(parsed[0]) >= 3:
            tv_node[rel] = parsed
            if is_dir:
                tv_dirs.add(rel)

    if tv_node:
        series_shows: dict[str, dict] = {}    # norm(show) -> work

        def _show_work(show: str) -> dict:
            skey = _norm_show(show)
            w = series_shows.get(skey)
            if w is None:
                w = {"type": "series", "platform": None, "title": show,
                     "title_raw": show, "identifier": None,
                     "rel_path": f"series/{skey}", "drive_label": label,
                     "size_bytes": 0, "mtime": 0.0,
                     "_seasons": set(), "_eps": set()}
                series_shows[skey] = w
            return w

        # Attribute every file's size to the show of its nearest TV-node ancestor
        # (or itself) — handles both flat episodes and Show/Season N/ nesting.
        for rel, is_dir, size, mtime in rows:
            if is_dir:
                continue
            parts = rel.split("/")
            for k in range(len(parts), 0, -1):
                anc = "/".join(parts[:k])
                node = tv_node.get(anc)
                if node:
                    w = _show_work(node[0])
                    if size:
                        w["size_bytes"] += size
                    if (mtime or 0) > w["mtime"]:
                        w["mtime"] = mtime or 0.0
                    break
        # Record which seasons/episodes are present, from every TV node.
        for rel, (show, season, episode) in tv_node.items():
            if not _norm_show(show):
                continue
            w = _show_work(show)
            w["_seasons"].add(season)
            if episode is not None:
                w["_eps"].add((season, episode))
            # Keep one real episode path. A series work's rel_path is a synthetic
            # key ('series/<slug>'), so without this there is no file on disk to
            # go back to — which the container-tag enrichment needs to read the
            # embedded season/episode. Prefer a node with an episode number: a
            # season folder tells the tags nothing.
            if rel not in tv_dirs:
                w.setdefault("_sample_ep" if episode is not None
                             else "_sample_any", rel)
        for skey, w in series_shows.items():
            seasons = sorted(w.pop("_seasons"))
            eps = w.pop("_eps")
            sample = w.pop("_sample_ep", None) or w.pop("_sample_any", None)
            w.pop("_sample_ep", None); w.pop("_sample_any", None)
            payload = {"have_seasons": seasons, "have_episodes": len(eps)}
            if sample:
                payload["sample_path"] = sample
            w["extra_json"] = json.dumps(payload)
            yield w


_SF_DATALESS = 0x40000000          # macOS: file content is only in the cloud


def cloud_only(path) -> bool:
    """True for a OneDrive/iCloud placeholder whose bytes are not on this
    Mac. Opening one makes the sync client download it first — for a
    1 GB index that froze the app's page for minutes on every rerun."""
    try:
        return bool(getattr(os.stat(path), "st_flags", 0) & _SF_DATALESS)
    except OSError:
        return False


def registered_dbs() -> list:
    """Every drive-xray .db this machine can see, as [(db_path, label)]:
    the machine-local registry PLUS every valid *.db in drive-xray's
    configured db folder (usually the OneDrive/GDrive/Dropbox share).
    Indexes created on ANOTHER machine live in that synced folder but are
    absent from the local registry until manually imported — without this
    union, a re-scan silently only saw the current computer's drives."""
    out: dict = {}
    if DX_REGISTRY.exists():
        try:
            data = json.loads(DX_REGISTRY.read_text(encoding="utf-8"))
            for key, meta in data.get("drives", {}).items():
                db = Path(meta.get("db", key))
                if db.exists():
                    out[db.resolve()] = meta.get("label", db.stem)
        except Exception:
            pass
    from media_catalog.config import _dx_db_dir
    dxdir = _dx_db_dir()
    if dxdir and dxdir.is_dir():
        for db in sorted(dxdir.glob("*.db")):
            rp = db.resolve()
            if rp in out:
                continue
            if cloud_only(rp):             # don't download it just for a label
                out[rp] = db.stem
                continue
            try:
                conn = sqlite3.connect(db)
                row = conn.execute(
                    "SELECT label FROM drive LIMIT 1").fetchone()
                conn.close()
            except Exception:
                continue           # not a drive-xray db (corrupt, other app)
            if row is not None:
                out[rp] = row[0] or db.stem
    return sorted(out.items(), key=lambda kv: kv[1].lower())


def drive_roots() -> dict:
    """Map drive_label -> absolute root_path for every visible drive-xray db
    whose root is mounted *right now*. Used by the opportunistic ID3/NFO passes
    to reach the real files (media-catalog is otherwise index-only).

    The stored root_path is as it was at index time (/Volumes/X on macOS,
    E:\\ on Windows); when drive-xray's engine is available its resolve_root
    maps it to wherever the volume is mounted on THIS machine, so drives
    indexed on the other OS are found too."""
    out: dict = {}
    dx = _dx_module()
    for db, label in registered_dbs():
        if cloud_only(db):
            # only in the cloud: this Mac has not used that index lately, so
            # its drive is very unlikely to be the one plugged in
            continue
        try:
            conn = sqlite3.connect(db)
            row = conn.execute("SELECT root_path FROM drive LIMIT 1").fetchone()
            root = row[0] if row and row[0] else None
            if root and dx is not None:
                try:
                    root = str(dx.resolve_root(conn, root))
                except Exception:
                    pass  # fall back to the stored path
            conn.close()
        except Exception:
            continue
        if root and os.path.isdir(root):
            out[label] = root
    return out
