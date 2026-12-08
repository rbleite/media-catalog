"""TMDB enrichment for movies — search by title(+year), attach poster, year,
overview, genres, rating. Responses are cached in enrich_cache; posters are
downloaded once into COVERS_DIR. stdlib-only (urllib) to avoid a hard dep.
"""
from __future__ import annotations

import datetime
import json
import re
import sqlite3
import time
import unicodedata
import urllib.parse
import urllib.request
from pathlib import Path

from media_catalog import covers
from media_catalog import config

_API = "https://api.themoviedb.org/3"
_UA = {"User-Agent": "media-catalog/0.1 (+personal)"}
_genre_map: dict[int, str] | None = None


def _http_json(url: str) -> dict | None:
    try:
        req = urllib.request.Request(url, headers=_UA)
        with urllib.request.urlopen(req, timeout=20) as r:
            return json.loads(r.read().decode("utf-8"))
    except Exception:
        return None


def _cache_get(conn: sqlite3.Connection, key: str) -> dict | None:
    row = conn.execute(
        "SELECT response FROM enrich_cache WHERE provider='tmdb' AND key=?",
        (key,),
    ).fetchone()
    if row and row[0]:
        try:
            return json.loads(row[0])
        except Exception:
            return None
    return None


def _cache_put(conn: sqlite3.Connection, key: str, payload: dict) -> None:
    now = datetime.datetime.now().isoformat(timespec="seconds")
    conn.execute(
        "INSERT OR REPLACE INTO enrich_cache (provider, key, response, fetched_at)"
        " VALUES ('tmdb', ?, ?, ?)",
        (key, json.dumps(payload), now),
    )


def _genres(api_key: str) -> dict[int, str]:
    global _genre_map
    if _genre_map is None:
        data = _http_json(f"{_API}/genre/movie/list?api_key={api_key}&language=en-US")
        _genre_map = {g["id"]: g["name"] for g in (data or {}).get("genres", [])}
    return _genre_map


def search_movie(conn: sqlite3.Connection, title: str, year: int | None,
                 api_key: str) -> dict | None:
    """Return the best TMDB match (cached). None if nothing found."""
    key = f"search|{title.lower()}|{year or ''}"
    cached = _cache_get(conn, key)
    if cached is not None:
        return cached or None  # {} cached = known-miss
    q = urllib.parse.quote(title)
    url = f"{_API}/search/movie?api_key={api_key}&query={q}"
    if year:
        url += f"&year={year}"
    data = _http_json(url)
    results = (data or {}).get("results") or []
    best = results[0] if results else {}
    _cache_put(conn, key, best)
    conn.commit()
    return best or None


def _norm(s: str) -> str:
    """Lowercase, accents folded, only letters and digits: 'À Procura' and
    'A Procura' compare equal (file names often drop the accents)."""
    s = unicodedata.normalize("NFKD", s or "")
    s = "".join(ch for ch in s if not unicodedata.combining(ch))
    return re.sub(r"[^a-z0-9]", "", s.lower())


# Dubbing / edition / release words a file name carries after the title
# ("A Fuga das Galinhas PORTUGUESE", "Mulan 2-Falado PT-PT by X",
# "Aladdin Special Edition Audio PT-PT"). Everything from the first one on is
# cut before searching — never at the very start of the name.
_JUNK_RE = re.compile(
    r"(?:\b(?:portuguese|portugu[eê]s|pt-pt|pt-br|pt-portugal|brazilian|"
    r"audio\s+pt|falado|dublado|legendado|special\s+edition|"
    r"(?:a\s+)?edi[cç][aã]o\s+(?:especial|platina|mais\s+procurada)|"
    r"dvd\s+screener|screener|r5|unrated|disneydvdrip|divx|xvid)\b"
    r"|\s+by\s+|[\[(])", re.I)
_LEADING_DATE_RE = re.compile(r"^\d{2} \d{2} \d{2} ")   # '05 18 08 V for Vendetta'
# names that are pieces of a release, not a film: never searched
_NOT_A_TITLE_RE = re.compile(
    r"^(?:sample|cd\s*\d+|disc\s*\d+|episode\s*\d+|original media|\d+)$", re.I)


def search_title(title: str) -> str:
    """The part of a catalogue title worth sending to TMDB."""
    t = _LEADING_DATE_RE.sub("", (title or "").strip())
    m = _JUNK_RE.search(t)
    if m and m.start() > 0:
        t = t[: m.start()]
    t = re.sub(r"\s+SE$", "", t.strip(" -_.[]()"))       # 'The Lion King SE'
    return re.sub(r"\s+", " ", t).strip(" -_.") or (title or "").strip()


_ARTICLES = re.compile(r"^(?:the|a|o|as|os|um|uma|le|la|el)\s+", re.I)


def _forms(name: str | None) -> set[str]:
    """A title with and without its leading article ('À Procura de Nemo' is
    filed as 'A Procura De Nemo' or 'Procura de Nemo')."""
    if not name:
        return set()
    return {n for n in (_norm(name), _norm(_ARTICLES.sub("", name))) if n}


def _title_matches(query: str, cand: dict) -> tuple[int, str | None]:
    """(score, the candidate title the file name spells). 2 = the whole
    Portuguese, English or original title; 1 = only the part before a
    subtitle ('A Idade do Gelo 2: Descongelados' filed as 'Idade do Gelo 2');
    0 = no match. A whole-title match beats a subtitle one, so 'Madagascar'
    is the 2005 film, not 'Madagascar: Escape 2 Africa'."""
    q = _forms(query)
    if not q:
        return 0, None
    keys = ("title_pt", "title", "original_title")
    for key in keys:
        if q & _forms(cand.get(key)):
            return 2, cand.get(key)
    for key in keys:
        parts = re.split(r"\s*[:–—]\s*|\s+-\s+", cand.get(key) or "")
        if len(parts) > 1 and q & (_forms(parts[0]) | _forms(parts[-1])):
            return 1, cand.get(key)
    return 0, None


def _search_cached(conn, q: str, year: int | None, lang: str,
                   api_key: str) -> list[dict]:
    key = f"s2|{lang}|{q.lower()}|{year or ''}"
    cached = _cache_get(conn, key)
    if cached is not None:
        return cached.get("results", [])
    url = (f"{_API}/search/movie?api_key={api_key}"
           f"&query={urllib.parse.quote(q)}&language={lang}")
    if year:
        url += f"&year={year}"
    data = _http_json(url)
    if data is None:                       # network error: don't cache a miss
        return []
    keep = ("id", "title", "original_title", "release_date", "poster_path",
            "overview", "vote_average", "vote_count", "genre_ids")
    res = [{k: r.get(k) for k in keep} for r in (data.get("results") or [])[:8]]
    _cache_put(conn, key, {"results": res})
    conn.commit()
    return res


def _year_of(c: dict) -> int | None:
    rel = c.get("release_date") or ""
    return int(rel[:4]) if rel[:4].isdigit() else None


def find_movie(conn, title: str, year: int | None,
               api_key: str) -> dict | None:
    """Best TMDB film for a catalogue title, searched in English and in
    European Portuguese so 'A Espada Era A Lei' finds The Sword in the Stone.

    With a year: the best-named result released within ±1 year (none →
    no match: 'The Adventures Of Tintin 1991' is the TV series, not the
    2011 film). Without one: only a result whose English, Portuguese or original title the file name
    spells, the most voted if several do. The returned dict carries `show`:
    the Portuguese title when that is what the file is named after."""
    q = search_title(title)
    if _NOT_A_TITLE_RE.match(q) or not _norm(q):
        return None
    cands: dict[int, dict] = {}
    order: list[int] = []

    def gather(y):
        for lang in ("en-US", "pt-PT"):
            for r in _search_cached(conn, q, y, lang, api_key):
                c = cands.setdefault(r["id"], dict(r))
                if lang == "pt-PT":
                    c["title_pt"] = r.get("title")
                    c["poster_pt"] = r.get("poster_path")
                    c["overview_pt"] = r.get("overview")
                if r["id"] not in order:
                    order.append(r["id"])

    best = None
    if year:
        # TMDB's year filter is exact; the ±1 tolerance needs a plain search
        for y in (year, None):
            gather(y)
            ok = [cands[i] for i in order
                  if _year_of(cands[i]) and abs(_year_of(cands[i]) - year) <= 1]
            if ok:
                break
        if ok:
            best = max(ok, key=lambda c: (_title_matches(q, c)[0],
                                          -ok.index(c)))
    elif len(_norm(q)) >= 4:
        gather(None)
        named = [(s, c) for c in cands.values()
                 for s in [_title_matches(q, c)[0]] if s]
        if named:
            votes = lambda c: c.get("vote_count") or 0
            best = max(named, key=lambda sc: (sc[0], votes(sc[1])))[1]
            # an obscure exact namesake loses to a far better-known film
            # filed under its subtitle ('New Moon' 1940 vs Twilight: New Moon)
            alt = max((c for s, c in named if s == 1), key=votes, default=None)
            if alt is not None and votes(alt) > 20 * max(votes(best), 1):
                best = alt
    if best is None:
        return None
    _, spelled = _title_matches(q, best)
    pt = bool(spelled) and spelled == best.get("title_pt") \
        and _norm(spelled) != _norm(best.get("title"))
    out = dict(best)
    out["show"] = best.get("title_pt") if pt else (best.get("title") or q)
    out["poster"] = (best.get("poster_pt") if pt else None) or best.get("poster_path")
    out["about"] = (best.get("overview_pt") if pt else None) or best.get("overview")
    return out


def _acceptable(best: dict, title: str, year: int | None) -> bool:
    """Reject TMDB false positives. Year is the strong signal: when the folder
    has a year, require the release year within ±1. Year-less folders (often
    home videos) must match the title exactly once normalised — this culls the
    'Ricardo'/'Marta' junk that otherwise matches obscure films."""
    rel = best.get("release_date") or ""
    by = int(rel[:4]) if rel[:4].isdigit() else None
    if year:
        return by is not None and abs(by - year) <= 1
    return _norm(best.get("title")) == _norm(title) and len(_norm(title)) >= 4


_IMDB_RE = re.compile(r"tt\d{6,}")


def imdb_id_for(conn: sqlite3.Connection, tmdb_id: str | int,
                api_key: str) -> str | None:
    """The IMDb id (tt…) for a TMDB movie, fetched on demand and cached."""
    key = f"imdb|{tmdb_id}"
    cached = _cache_get(conn, key)
    if cached is not None:
        return (cached or {}).get("imdb_id")
    data = _http_json(f"{_API}/movie/{tmdb_id}/external_ids?api_key={api_key}") or {}
    _cache_put(conn, key, data)
    conn.commit()
    return data.get("imdb_id")


def find_by_imdb(imdb: str, api_key: str) -> dict | None:
    """Resolve an IMDb id or URL (tt…) to the matching TMDB movie."""
    m = _IMDB_RE.search(imdb or "")
    if not m:
        return None
    data = _http_json(f"{_API}/find/{m.group(0)}?api_key={api_key}"
                      "&external_source=imdb_id")
    res = (data or {}).get("movie_results") or []
    return res[0] if res else None


def search_candidates(title: str, year: int | None, api_key: str,
                      lang: str = "en-US") -> list:
    """Top TMDB matches for the manual picker (uncached — interactive)."""
    url = (f"{_API}/search/movie?api_key={api_key}"
           f"&query={urllib.parse.quote(title)}&language={lang}")
    if year:
        url += f"&year={year}"
    return ((_http_json(url) or {}).get("results") or [])[:6]


def apply_candidate(conn: sqlite3.Connection, work_id: int, best: dict,
                    api_key: str) -> None:
    """Apply a user-picked TMDB result to a work (download cover, mark manual)."""
    poster = best.get("poster_path")
    cover = _download_cover(conn, poster) if poster else None
    genres = _genres(api_key)
    gnames = ", ".join(genres.get(g, "") for g in (best.get("genre_ids") or [])).strip(", ")
    rel = best.get("release_date") or ""
    now = datetime.datetime.now().isoformat(timespec="seconds")
    conn.execute(
        "UPDATE works SET title=?, year=?, genre=?, cover_path=COALESCE(?, cover_path),"
        " identifier=?, provider='tmdb', enriched=1, manual=1, extra_json=?,"
        " updated_at=? WHERE id=?",
        (best.get("title"), int(rel[:4]) if rel[:4].isdigit() else None,
         gnames or None, cover, f"tmdb:{best['id']}",
         json.dumps({"overview": best.get("overview"),
                     "vote_average": best.get("vote_average"),
                     "poster_path": poster}), now, work_id))
    conn.commit()


# ── TV series ───────────────────────────────────────────────────────────────
_genre_map_tv: dict[int, str] | None = None


def _genres_tv(api_key: str) -> dict[int, str]:
    global _genre_map_tv
    if _genre_map_tv is None:
        data = _http_json(f"{_API}/genre/tv/list?api_key={api_key}&language=en-US")
        _genre_map_tv = {g["id"]: g["name"] for g in (data or {}).get("genres", [])}
    return _genre_map_tv


def search_tv(conn: sqlite3.Connection, title: str, api_key: str) -> dict | None:
    key = f"tv|{title.lower()}"
    cached = _cache_get(conn, key)
    if cached is not None:
        return cached or None
    url = f"{_API}/search/tv?api_key={api_key}&query={urllib.parse.quote(title)}"
    results = (_http_json(url) or {}).get("results") or []
    best = results[0] if results else {}
    _cache_put(conn, key, best)
    conn.commit()
    return best or None


def search_candidates_tv(title: str, api_key: str, lang: str = "en-US") -> list:
    url = (f"{_API}/search/tv?api_key={api_key}"
           f"&query={urllib.parse.quote(title)}&language={lang}")
    return ((_http_json(url) or {}).get("results") or [])[:6]


def _tv_acceptable(best: dict, title: str) -> bool:
    """Guard TV matches. Names are distinctive, so accept exact/substring/long
    common-prefix and reject the rest (better a miss than a wrong pin)."""
    nt = _norm(title)
    nb = _norm(best.get("name") or best.get("original_name"))
    if not nt or not nb:
        return False
    if nt == nb or nt in nb or nb in nt:
        return True
    i = 0
    while i < len(nt) and i < len(nb) and nt[i] == nb[i]:
        i += 1
    return i >= 5



def _download_cover_tv(conn, poster_path: str) -> str | None:
    """This never checked what it had downloaded — a 404 body was written out
    as a .jpg and rendered as a broken image. covers.store() reads the magic
    number and refuses anything that is not an image."""
    def _get():
        try:
            req = urllib.request.Request(config.TMDB_IMG + poster_path,
                                         headers=_UA)
            with urllib.request.urlopen(req, timeout=30) as r:
                return r.read()
        except Exception:
            return None

    return covers.store_from_source(conn, f"tmdb:{poster_path}", _get)


def _tv_payload(best: dict, have_json: str | None) -> str:
    """Merge the discovery-time 'have_*' summary with the TMDB payload so the
    'seasons you own' info survives enrichment."""
    base: dict = {}
    if have_json:
        try:
            base = json.loads(have_json)
        except Exception:
            base = {}
    base.update({
        "overview": best.get("overview"),
        "vote_average": best.get("vote_average"),
        "poster_path": best.get("poster_path"),
        "tmdb_seasons": best.get("number_of_seasons"),
    })
    return json.dumps(base)


def apply_candidate_tv(conn: sqlite3.Connection, work_id: int, best: dict,
                       api_key: str) -> None:
    """Apply a user-picked TMDB TV result to a series work (manual pin)."""
    poster = best.get("poster_path")
    cover = _download_cover_tv(conn, poster) if poster else None
    gnames = ", ".join(_genres_tv(api_key).get(g, "")
                       for g in (best.get("genre_ids") or [])).strip(", ")
    fad = best.get("first_air_date") or ""
    have = conn.execute("SELECT extra_json FROM works WHERE id=?",
                        (work_id,)).fetchone()
    now = datetime.datetime.now().isoformat(timespec="seconds")
    conn.execute(
        "UPDATE works SET title=?, year=?, genre=?, cover_path=COALESCE(?, cover_path),"
        " identifier=?, provider='tmdb', enriched=1, manual=1, extra_json=?,"
        " updated_at=? WHERE id=?",
        (best.get("name") or best.get("original_name"),
         int(fad[:4]) if fad[:4].isdigit() else None, gnames or None, cover,
         f"tmdbtv:{best['id']}", _tv_payload(best, have[0] if have else None),
         now, work_id))
    conn.commit()


def enrich_series(conn: sqlite3.Connection, api_key: str,
                  limit: int | None = None, sleep: float = 0.05,
                  progress=None) -> dict:
    """Enrich un-enriched series works via the TMDB TV endpoint."""
    rows = conn.execute(
        "SELECT id, title, extra_json FROM works"
        " WHERE type='series' AND enriched=0"
        + (f" LIMIT {int(limit)}" if limit else "")).fetchall()
    genres = _genres_tv(api_key)
    matched = missed = 0
    now = datetime.datetime.now().isoformat(timespec="seconds")
    for i, (wid, title, have) in enumerate(rows):
        best = search_tv(conn, title, api_key)
        if best and best.get("id") and _tv_acceptable(best, title):
            poster = best.get("poster_path")
            cover = _download_cover_tv(conn, poster) if poster else None
            gnames = ", ".join(genres.get(g, "")
                               for g in (best.get("genre_ids") or [])).strip(", ")
            fad = best.get("first_air_date") or ""
            conn.execute(
                "UPDATE works SET title=?, year=?, genre=?, cover_path=?,"
                " identifier=?, provider='tmdb', enriched=1, extra_json=?,"
                " updated_at=? WHERE id=?",
                (best.get("name") or title,
                 int(fad[:4]) if fad[:4].isdigit() else None, gnames or None,
                 cover, f"tmdbtv:{best['id']}", _tv_payload(best, have), now, wid))
            matched += 1
        else:
            conn.execute(
                "UPDATE works SET enriched=1, provider='tmdb-miss', updated_at=?"
                " WHERE id=?", (now, wid))
            missed += 1
        if i % 20 == 0:
            conn.commit()
            if progress:
                progress(i + 1, len(rows), matched, missed)
        if sleep:
            time.sleep(sleep)
    conn.commit()
    if progress:
        progress(len(rows), len(rows), matched, missed)
    return {"matched": matched, "missed": missed, "total": len(rows)}



def _download_cover(conn, poster_path: str) -> str | None:
    def _get():
        try:
            req = urllib.request.Request(config.TMDB_IMG + poster_path,
                                         headers=_UA)
            with urllib.request.urlopen(req, timeout=30) as r:
                return r.read()
        except Exception:
            return None

    return covers.store_from_source(conn, f"tmdb:{poster_path}", _get)


def reset_movie_misses(conn: sqlite3.Connection) -> int:
    """Queue films with no cover for another TMDB pass: earlier misses and
    matches that came without a poster. Hand-fixed rows stay as they are."""
    from media_catalog.discover import _clean_movie_title
    rows = conn.execute(
        "SELECT id, rel_path FROM works WHERE type='movie'"
        " AND COALESCE(manual,0)=0 AND cover_path IS NULL"
        " AND provider IN ('tmdb-miss','tmdb')").fetchall()
    for wid, rel in rows:
        # the year again from the file name: a poster-less match had put
        # the wrong film's year there
        year = _clean_movie_title(rel.replace("\\", "/").rsplit("/", 1)[-1])[1]
        conn.execute("UPDATE works SET enriched=0, year=? WHERE id=?", (year, wid))
    conn.commit()
    return len(rows)


def retry_movies(conn: sqlite3.Connection, api_key: str, progress=None) -> dict:
    """Search TMDB again for every film still without a cover."""
    reset_movie_misses(conn)
    return enrich_movies(conn, api_key, progress=progress)


def enrich_movies(conn: sqlite3.Connection, api_key: str,
                  limit: int | None = None, sleep: float = 0.05,
                  progress=None) -> dict:
    """Enrich un-enriched movie works. Returns {matched, missed, total}."""
    rows = conn.execute(
        "SELECT id, title, year FROM works"
        " WHERE type='movie' AND enriched=0"
        + (f" LIMIT {int(limit)}" if limit else "")
    ).fetchall()
    genres = _genres(api_key)
    matched = missed = 0
    now = datetime.datetime.now().isoformat(timespec="seconds")
    for i, (wid, title, year) in enumerate(rows):
        best = find_movie(conn, title, year, api_key)
        if best and best.get("id"):
            poster = best.get("poster")
            cover = _download_cover(conn, poster) if poster else None
            gnames = ", ".join(
                genres.get(g, "") for g in (best.get("genre_ids") or [])
            ).strip(", ")
            byear = _year_of(best) or year
            conn.execute(
                "UPDATE works SET title=?, year=?, genre=?, cover_path=?,"
                " identifier=?, provider='tmdb', enriched=1, extra_json=?,"
                " updated_at=? WHERE id=?",
                (best["show"], byear, gnames or None, cover,
                 f"tmdb:{best['id']}", json.dumps({
                     "overview": best.get("about"),
                     "vote_average": best.get("vote_average"),
                     "poster_path": poster,
                 }), now, wid),
            )
            matched += 1
        else:
            # keep the name, minus the 'PORTUGUESE'/'PT-PT' tail
            conn.execute(
                "UPDATE works SET title=?, enriched=1, provider='tmdb-miss',"
                " updated_at=? WHERE id=?", (search_title(title), now, wid))
            missed += 1
        if i % 20 == 0:
            conn.commit()
            if progress:
                progress(i + 1, len(rows), matched, missed)
        if sleep:
            time.sleep(sleep)
    conn.commit()
    if progress:
        progress(len(rows), len(rows), matched, missed)
    return {"matched": matched, "missed": missed, "total": len(rows)}
