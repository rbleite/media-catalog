"""Films filed under their Portuguese title ('A Espada Era A Lei',
'A Fuga das Galinhas PORTUGUESE') never got a cover: the dubbing tag went
into the TMDB query, and a year-less name was only accepted when it equalled
the ENGLISH title. These pin the search title and the matching rules with
canned TMDB answers (no network)."""
from __future__ import annotations

import sqlite3

import pytest

from media_catalog.enrich import tmdb


@pytest.mark.parametrize("raw, want", [
    ("A Fuga das Galinhas PORTUGUESE", "A Fuga das Galinhas"),
    ("A Bela E O Monstro O Natal Encantado PT-PT", "A Bela E O Monstro O Natal Encantado"),
    ("A Dama E O Vagabundo - Edição Especial", "A Dama E O Vagabundo"),
    ("Mulan 2-Falado PT-PT by PIRATINHA", "Mulan 2"),
    ("O Livro Da Selva 2-PT-Portugal-AJMS", "O Livro Da Selva 2"),
    ("Lilo & Stitch PT-PT by [Drag", "Lilo & Stitch"),
    ("Aladdin Special Edition Audio PT-PT", "Aladdin"),
    ("O Planeta do Tesouro (falado PT-PT) by AJMS", "O Planeta do Tesouro"),
    ("The Lion King SE", "The Lion King"),
    ("05 18 08 V for Vendetta", "V for Vendetta"),
    ("Bee Movie DVD SCREENER", "Bee Movie"),
    ("Dumbo", "Dumbo"),
])
def test_search_title(raw, want):
    assert tmdb.search_title(raw) == want


def _conn():
    c = sqlite3.connect(":memory:")
    c.execute("CREATE TABLE enrich_cache (provider TEXT, key TEXT, response TEXT,"
              " fetched_at TEXT, PRIMARY KEY (provider, key))")
    return c


def _film(i, en, pt, year, votes=100, original=None):
    return {"id": i, "title": en, "original_title": original or en,
            "release_date": f"{year}-01-01", "poster_path": f"/{i}.jpg",
            "overview": "en", "vote_count": votes, "genre_ids": []}, pt


def _fake(monkeypatch, films):
    """films: list of (en_result, pt_title); every search returns all."""
    def search(conn, q, year, lang, key):
        out = []
        for r, pt in films:
            if year and r["release_date"][:4] != str(year):
                continue
            r = dict(r)
            if lang == "pt-PT":
                r["title"] = pt
                r["poster_path"] = f"/{r['id']}-pt.jpg"
            out.append(r)
        return out
    monkeypatch.setattr(tmdb, "_search_cached", search)


def test_a_portuguese_name_finds_the_film_and_keeps_the_portuguese_title(monkeypatch):
    _fake(monkeypatch, [_film(1, "The Sword in the Stone", "A Espada Era a Lei", 1963)])
    got = tmdb.find_movie(_conn(), "A Espada Era A Lei", None, "k")
    assert got["id"] == 1
    assert got["show"] == "A Espada Era a Lei"
    assert got["poster"] == "/1-pt.jpg"


def test_an_english_name_keeps_the_english_title(monkeypatch):
    _fake(monkeypatch, [_film(2, "Chicken Run", "A Fuga das Galinhas", 2000)])
    got = tmdb.find_movie(_conn(), "Chicken Run", None, "k")
    assert got["show"] == "Chicken Run" and got["poster"] == "/2.jpg"


def test_accents_and_a_leading_article_do_not_matter(monkeypatch):
    _fake(monkeypatch, [_film(3, "Finding Nemo", "À Procura de Nemo", 2003)])
    assert tmdb.find_movie(_conn(), "A Procura De Nemo PORTUGUESE", None, "k")["id"] == 3
    _fake(monkeypatch, [_film(4, "Ice Age: The Meltdown",
                              "A Idade do Gelo 2: Descongelados", 2006)])
    assert tmdb.find_movie(_conn(), "Idade do Gelo 2 PORTUGUESE", None, "k")["id"] == 4


def test_the_better_known_namesake_wins(monkeypatch):
    _fake(monkeypatch, [_film(5, "A Bela Adormecida", "A Bela Adormecida", 2011, votes=3),
                        _film(6, "Sleeping Beauty", "A Bela Adormecida", 1959, votes=6000)])
    assert tmdb.find_movie(_conn(), "A Bela Adormecida", None, "k")["id"] == 6
    _fake(monkeypatch, [_film(7, "New Moon", "New Moon", 1940, votes=5),
                        _film(8, "The Twilight Saga: New Moon", "Lua Nova", 2009,
                              votes=9000)])
    assert tmdb.find_movie(_conn(), "New Moon", None, "k")["id"] == 8


def test_a_year_in_the_name_is_binding(monkeypatch):
    # the 1991 cartoon series is not the 2011 film of the same name
    _fake(monkeypatch, [_film(9, "The Adventures of Tintin", "As Aventuras de Tintin", 2011)])
    assert tmdb.find_movie(_conn(), "The Adventures Of Tintin", 1991, "k") is None
    # …but a year off by one still matches (TMDB's own year filter is exact)
    _fake(monkeypatch, [_film(10, "Once Upon a Time", "Era uma Vez...", 2008)])
    assert tmdb.find_movie(_conn(), "Era uma Vez", 2009, "k")["id"] == 10


def test_an_unrelated_name_is_not_matched(monkeypatch):
    _fake(monkeypatch, [_film(11, "Chicken Run", "A Fuga das Galinhas", 2000)])
    assert tmdb.find_movie(_conn(), "Tom e Jerry em Busca do Tesouro", None, "k") is None
    assert tmdb.find_movie(_conn(), "Sample", None, "k") is None
