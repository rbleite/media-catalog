"""Static HTML export: a page that opens anywhere, with the covers copied."""
from __future__ import annotations

import json
import re
from pathlib import Path

from media_catalog import catalog as C
from media_catalog import config
from media_catalog import html_export as H


def _cat(tmp_path, monkeypatch):
    store = tmp_path / "store"
    store.mkdir()
    monkeypatch.setattr(config, "COVERS_DIR", store)
    (store / "a.jpg").write_bytes(b"\xff\xd8" + b"x" * 600)
    conn = C.open_catalog(tmp_path / "catalog.db")
    rows = [  # type, title, year, platform, drive, rel, cover, hidden
        ("movie", "Alien", 1979, None, "8Tb", "Movies/Alien", "a.jpg", 0),
        ("movie", "Alien", 1979, None, "6Tb", "Filmes/Alien (1979)", None, 0),
        ("game", "Street Fighter </script> II", None, "Arcade", "Card", "mame/sf2.zip", None, 0),
        ("game", "Lixo", None, "SNES", "Card", "snes/junk.smc", None, 1),
    ]
    for typ, title, year, plat, drive, rel, cover, hidden in rows:
        conn.execute(
            "INSERT INTO works (type, title, year, platform, drive_label,"
            " rel_path, size_bytes, cover_path, hidden) VALUES (?,?,?,?,?,?,?,?,?)",
            (typ, title, year, plat, drive, rel, 1000, cover, hidden))
    conn.commit()
    return conn


def _data(out: Path) -> dict:
    html = (out / "index.html").read_text(encoding="utf-8")
    m = re.search(r'<script id="data" type="application/json">(.*?)</script>',
                  html, re.S)
    return json.loads(m.group(1).replace("<\\/", "</"))


def test_copies_merge_and_covers_are_copied(tmp_path, monkeypatch):
    conn = _cat(tmp_path, monkeypatch)
    out = tmp_path / "site"
    res = H.export_html(conn, out)
    d = _data(out)
    titles = sorted(i["title"] for i in d["items"])
    assert titles == ["Alien", "Street Fighter </script> II"]   # hidden left out
    alien = next(i for i in d["items"] if i["title"] == "Alien")
    assert len(alien["copies"]) == 2 and alien["cover"] == "covers/a.jpg"
    assert (out / "covers" / "a.jpg").read_bytes()[:2] == b"\xff\xd8"
    assert res["covers"] == 1 and res["missing_covers"] == 0


def test_a_title_cannot_break_out_of_the_data_block(tmp_path, monkeypatch):
    conn = _cat(tmp_path, monkeypatch)
    H.export_html(conn, tmp_path / "site")
    html = (tmp_path / "site" / "index.html").read_text(encoding="utf-8")
    assert html.count("</script>") == 2          # the data block + the code


def test_hidden_on_request_and_stale_covers_removed(tmp_path, monkeypatch):
    conn = _cat(tmp_path, monkeypatch)
    out = tmp_path / "site"
    (out / "covers").mkdir(parents=True)
    (out / "covers" / "old.jpg").write_bytes(b"x")
    H.export_html(conn, out, include_hidden=True)
    assert "Lixo" in {i["title"] for i in _data(out)["items"]}
    assert not (out / "covers" / "old.jpg").exists()
