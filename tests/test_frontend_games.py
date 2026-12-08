"""Emulator front-end layouts (EmulationStation / Batocera / RetroArch).

A memory card of arcade and console ROMs, one folder per system (snes/,
mame/, cps2/…), came out as zero games: games were only looked for under the
fixed GAME_ROOTS of other drives. These pin what such a layout yields — and
that a lone folder called `gb` in lab data does not become a console.
"""
from __future__ import annotations

from pathlib import Path

from media_catalog.discover import frontend_games
from media_catalog.enrich.gamelist import read_gamelist


def _rows(files: list[str]) -> list[tuple]:
    """Index rows (rel_path, is_dir, size, mtime) with every parent folder."""
    dirs = set()
    for f in files:
        parts = f.split("/")
        for k in range(1, len(parts)):
            dirs.add("/".join(parts[:k]))
    return ([(d, 1, 0, 0.0) for d in sorted(dirs)]
            + [(f, 0, 1000, 1.0) for f in files])


CARD = [
    "mame/sf2.zip", "mame/mk2.zip", "mame/gamelist.xml", "mame/images/sf2.jpg",
    "mame/mame2003/cfg/sf2.cfg",
    "cps2/1944.zip", "cps2/gamelist.xml",
    "varcade/1942.zip", "varcade/video/1942.mp4", "varcade/image/1942.png",
    "snes/001 Donkey Kong Country 2.sfc", "snes/002 Ninja Gaiden.smc",
    "snes/Iron Commando.smc", "snes/._Iron Commando.smc", "snes/gamelist.xml",
    "gb/049 Aero Star.gb", "gb/Kirby (USA).gb", "gb/Tetris.gb",
    "psx/Crash Bash.cue", "psx/Crash Bash.bin",
    "psx/Final Fantasy VII (Disc 1).cue", "psx/Final Fantasy VII (Disc 1).bin",
    "psx/Final Fantasy VII (Disc 2).cue", "psx/Final Fantasy VII (Disc 2).bin",
    "psx/Fighting Force/Fighting Force.ccd", "psx/Fighting Force/Fighting Force.img",
    "psx/images/Crash Bash.jpg",
    "pico8/grippy.p8.png",
    "n64/007 GoldenEye.z64",
    "Music/song.mp3",
]


def _by_title(games):
    return {g["title"]: g for g in games}


def test_a_front_end_card_is_found():
    games, dirs = frontend_games(_rows(CARD), "Card")
    t = _by_title(games)
    assert {"mame", "cps2", "varcade", "snes", "gb", "psx", "pico8", "n64"} <= dirs
    assert t["sf2"]["platform"] == "Arcade"
    assert t["1942"]["platform"] == "Arcade"      # a number, not a list index
    assert t["Donkey Kong Country 2"]["platform"] == "SNES"
    assert t["Iron Commando"]["rel_path"] == "snes/Iron Commando.smc"
    assert "Aero Star" in t and "Kirby" in t      # padded number dropped
    assert "GoldenEye" not in t and "007 GoldenEye" in t
    assert "grippy" in t


def test_media_and_emulator_data_are_not_games():
    games, _ = frontend_games(_rows(CARD), "Card")
    paths = {g["rel_path"] for g in games}
    assert not any(p.endswith((".jpg", ".png", ".mp4", ".cfg", ".xml"))
                   and not p.endswith(".p8.png") for p in paths)
    assert not any("/._" in p for p in paths)
    assert "Music/song.mp3" not in paths


def test_a_disc_game_counts_once():
    games, _ = frontend_games(_rows(CARD), "Card")
    psx = sorted(g["title"] for g in games if g["platform"] == "PS1")
    assert psx == ["Crash Bash", "Fighting Force", "Final Fantasy VII"]


def test_a_lone_system_named_folder_is_not_a_console():
    rows = _rows(["Lab/gb/sample.gb", "Lab/ss/scan.iso", "Lab/notes.txt"])
    assert frontend_games(rows, "Lab") == ([], set())


def test_a_lone_folder_with_a_gamelist_is_a_console():
    rows = _rows(["Retro/snes/Mario.sfc", "Retro/snes/gamelist.xml"])
    games, _ = frontend_games(rows, "X")
    assert [g["title"] for g in games] == ["Mario"]


def test_gamelist_names_and_tolerates_broken_xml(tmp_path: Path):
    gl = tmp_path / "gamelist.xml"
    gl.write_text("""<?xml version="1.0"?>
<gameList>
  <game><path>./sf2.zip</path><name>01 Street Fighter II: The World Warrior</name>
        <image>./images/sf2.jpg</image><releasedate>19910101T000000</releasedate></game>
  <game><path>./Sub/Game.cue</path><name>Tom & Jerry</name></game>
</gameList>""", encoding="utf-8")                   # the bare & is invalid XML
    got = read_gamelist(gl)
    assert got["sf2.zip"]["name"] == "Street Fighter II: The World Warrior"
    assert got["sf2.zip"]["year"] == 1991
    assert got["sf2.zip"]["image"] == "./images/sf2.jpg"
    assert got["sub/game.cue"]["name"] == "Tom & Jerry"


def test_emulator_folders_are_not_game_folders():
    rows = _rows([f"emustation/emulators/{s}/bios.zip" for s in ("mame", "psx", "gba")]
                 + [f"emustation/Roms/{s}/game.{e}" for s, e in
                    (("GBA", "gba"), ("NES", "nes"), ("PS1", "cue"))])
    games, dirs = frontend_games(rows, "X")
    assert all("/Roms/" in d for d in dirs)
    assert len(games) == 3


def test_the_epoch_placeholder_is_not_a_year(tmp_path: Path):
    gl = tmp_path / "gamelist.xml"
    gl.write_text("<gameList><game><path>./x.zip</path><name>X</name>"
                  "<releasedate>19700101T000000</releasedate></game></gameList>")
    assert read_gamelist(gl)["x.zip"]["year"] is None

