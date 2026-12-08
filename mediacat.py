#!/usr/bin/env python3
"""mediacat — CLI for the media catalog.

    python mediacat.py scan            # scan every drive-xray-indexed drive
    python mediacat.py scan 8Tb.db …   # scan specific drive-xray db files
    python mediacat.py summary         # show catalog counts

Reads drive-xray's central registry to find indexed drives (no re-scan of the
filesystem — the catalog is derived from the existing index).
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from media_catalog import catalog as C
from media_catalog import discover as D

DX_REGISTRY = Path.home() / ".config" / "drive-xray" / "registry.json"


def _registry_drives() -> list[tuple[Path, str]]:
    # local registry + every .db in drive-xray's synced db folder, so
    # indexes created on another machine are scanned without a manual import
    return D.registered_dbs()


def _db_label(db: Path) -> str:
    import sqlite3
    try:
        conn = sqlite3.connect(db)
        row = conn.execute("SELECT label FROM drive LIMIT 1").fetchone()
        conn.close()
        return row[0] if row and row[0] else db.stem
    except Exception:
        return db.stem


def cmd_scan(args) -> None:
    if args.dbs:
        drives = [(Path(p), _db_label(Path(p))) for p in args.dbs]
    else:
        drives = _registry_drives()
    if not drives:
        sys.exit("no drives to scan (pass db files, or index some in drive-xray)")

    conn = C.open_catalog(Path(args.catalog))
    total = 0
    for db, label in drives:
        n = 0
        for work in D.scan_index(db, label):
            C.upsert_work(conn, work)
            n += 1
        C.set_scan_time(conn, label)
        conn.commit()
        print(f"  {label:<16} {n:>6} works  ({db.name})", file=sys.stderr)
        total += n

    print(f"\ncatalogued {total} works into {args.catalog}", file=sys.stderr)
    _print_summary(conn)


def cmd_summary(args) -> None:
    conn = C.open_catalog(Path(args.catalog))
    _print_summary(conn)


def cmd_id3(args) -> None:
    from media_catalog.enrich import id3
    roots = D.drive_roots()
    if not roots:
        sys.exit("no drive-xray drives mounted right now — plug one in and retry")
    print("mounted drives: " + ", ".join(f"{k} ({v})" for k, v in roots.items()),
          file=sys.stderr)
    conn = C.open_catalog(Path(args.catalog))
    res = id3.enrich_id3(conn, roots, force=args.force)
    print(f"\nID3: {res['updated']} albums updated · {res['covers']} embedded "
          f"covers · {res['skipped_offline']} offline / {res['total']} total",
          file=sys.stderr)


def cmd_tags(args) -> None:
    from media_catalog.enrich import container
    roots = D.drive_roots()
    if not roots:
        sys.exit("no drive-xray drives mounted right now — plug one in and retry")
    print("mounted drives: " + ", ".join(f"{k} ({v})" for k, v in roots.items()),
          file=sys.stderr)
    conn = C.open_catalog(Path(args.catalog))
    res = container.enrich_container(conn, roots, force=args.force)
    print(f"\ntags: {res['updated']} works updated · {res['tagged']} files "
          f"carried tags · {res['no_tags']} had none · "
          f"{res['skipped_offline']} offline / {res['total']} total",
          file=sys.stderr)
    if res["kind_mismatch"]:
        # Never applied automatically: moving a work between galleries is the
        # user's call, so it is surfaced and left alone.
        print(f"  note: {res['kind_mismatch']} work(s) carry a tag disagreeing "
              f"with how they were classified (movie vs series)", file=sys.stderr)


def cmd_nfo(args) -> None:
    from media_catalog import config
    from media_catalog.enrich import nfo
    if not config.has_tmdb():
        sys.exit("nfo matching needs a TMDB api key (see README)")
    roots = D.drive_roots()
    if not roots:
        sys.exit("no drive-xray drives mounted right now — plug one in and retry")
    print("mounted drives: " + ", ".join(roots), file=sys.stderr)
    conn = C.open_catalog(Path(args.catalog))
    res = nfo.enrich_nfo(conn, roots, config.get("tmdb_api_key"), force=args.force)
    print(f"\nNFO: {res['matched']} movies matched via IMDb · {res['no_id']} "
          f".nfo without id · {res['skipped_offline']} offline / {res['total']} total",
          file=sys.stderr)


def cmd_gamelist(args) -> None:
    from media_catalog.enrich import gamelist
    roots = D.drive_roots()
    if not roots:
        sys.exit("no drive-xray drives mounted right now — plug one in and retry")
    print("mounted drives: " + ", ".join(roots), file=sys.stderr)
    conn = C.open_catalog(Path(args.catalog))
    res = gamelist.enrich_gamelist(conn, roots, force=args.force)
    print(f"\ngamelist: {res['updated']} games updated · {res['covers']} covers "
          f"· {res['no_list']} not in any gamelist · "
          f"{res['skipped_offline']} offline / {res['total']} total",
          file=sys.stderr)


def cmd_export_patch(args) -> None:
    conn = C.open_catalog(Path(args.catalog))
    data = C.export_overrides(conn)
    Path(args.out).write_text(json.dumps(data, ensure_ascii=False, indent=2),
                              encoding="utf-8")
    print(f"exported {data['count']} overrides -> {args.out}", file=sys.stderr)


def cmd_import_patch(args) -> None:
    conn = C.open_catalog(Path(args.catalog))
    data = json.loads(Path(args.file).read_text(encoding="utf-8"))
    res = C.import_overrides(conn, data)
    print(f"applied {res['applied']} / {res['total']} overrides"
          f" ({res['missing']} not in catalog)", file=sys.stderr)


def cmd_export_bundle(args) -> None:
    conn = C.open_catalog(Path(args.catalog))
    res = C.export_bundle(conn, Path(args.out))
    mb = res["bytes"] / 1048576
    print(f"exported {res['works']} titles + {res['covers']} covers "
          f"-> {res['path']}  ({mb:.1f} MB)", file=sys.stderr)
    print("  copy it to another machine and run: "
          "python mediacat.py import-bundle <file>", file=sys.stderr)


def cmd_export_html(args) -> None:
    from media_catalog import html_export
    conn = C.open_catalog(Path(args.catalog))
    res = html_export.export_html(conn, Path(args.out).expanduser(),
                                  include_hidden=args.hidden)
    print(f"exported {res['titles']} titles + {res['covers']} covers "
          f"({res['bytes'] / 1048576:.0f} MB) -> {res['path']}", file=sys.stderr)
    if res["missing_covers"]:
        print(f"  {res['missing_covers']} cover(s) not found on this machine",
              file=sys.stderr)


def cmd_import_bundle(args) -> None:
    conn = C.open_catalog(Path(args.catalog))
    res = C.import_bundle(conn, Path(args.file))
    print(f"imported {res['created']} new + {res['updated']} updated titles, "
          f"{res['covers']} covers ({res['total']} in the bundle)",
          file=sys.stderr)
    if res["skipped_manual"]:
        print(f"  {res['skipped_manual']} left alone — corrected by hand here",
              file=sys.stderr)


def _print_summary(conn) -> None:
    by_type = C.counts_by_type(conn)
    print("\n  by type:")
    for t, n in sorted(by_type.items(), key=lambda kv: -kv[1]):
        print(f"    {t:<8} {n:>6}")
    plats = C.counts_by_platform(conn)
    if plats:
        print("\n  games by platform:")
        for plat, n, size in plats:
            gb = size / 1073741824 if size else 0
            print(f"    {str(plat):<10} {n:>5}   {gb:8.1f} GB")


def cmd_covers_migrate(args) -> None:
    """Fold the existing `<type>_<id>.jpg` covers into the content store.

    Run once per catalogue. Copies rather than moves, and is idempotent, so an
    interrupted run can simply be run again.
    """
    from media_catalog import covers
    conn = C.open_catalog(Path(args.catalog))
    stats = covers.migrate_legacy(conn)
    conn.close()
    print(f"  scanned      : {stats['scanned']}")
    print(f"  stored       : {stats['stored']}")
    print(f"  rows updated : {stats['rows_updated']}")
    if stats["freed_files"]:
        print(f"  duplicates collapsed: {stats['freed_files']} "
              f"(same image, previously one file per work)")
    else:
        print("  no duplicate covers found")


def main() -> None:
    p = argparse.ArgumentParser(prog="mediacat")
    p.add_argument("--catalog", default=str(C.DEFAULT_CATALOG),
                   help="catalog .db path")
    sub = p.add_subparsers(dest="cmd", required=True)

    ps = sub.add_parser("scan", help="scan drive-xray indexes into the catalog")
    ps.add_argument("dbs", nargs="*", help="drive-xray db files (default: all registered)")

    sub.add_parser("summary", help="show catalog counts")

    pi = sub.add_parser("id3", help="read ID3 tags off mounted MP3 drives")
    pi.add_argument("--force", action="store_true",
                    help="overwrite artist/album/year/genre even when already set")

    pt = sub.add_parser("tags", help="read embedded tags off mounted video drives")
    pt.add_argument("--force", action="store_true",
                    help="overwrite title/year even when already set")

    pn = sub.add_parser("nfo", help="match movies via IMDb id in .nfo sidecars")
    pn.add_argument("--force", action="store_true",
                    help="also re-match movies already corrected by hand (manual=1)")

    pg = sub.add_parser("gamelist",
                        help="game titles + box art from EmulationStation "
                             "gamelist.xml on mounted drives")
    pg.add_argument("--force", action="store_true",
                    help="also retitle games already matched online")

    pe = sub.add_parser("export-patch", help="save manual overrides to a JSON patch")
    pe.add_argument("out", nargs="?", default="overrides.json",
                    help="output file (default: overrides.json)")

    pm = sub.add_parser("import-patch", help="re-apply a JSON patch of overrides")
    pm.add_argument("file", help="patch file from export-patch")

    pb = sub.add_parser("export-bundle",
                        help="pack covers + metadata into a portable .zip")
    pb.add_argument("out", nargs="?", default="media-catalog-bundle.zip",
                    help="output .zip (default: media-catalog-bundle.zip)")

    ph = sub.add_parser("export-html",
                        help="static HTML site (index.html + covers/), "
                             "works offline")
    ph.add_argument("out", nargs="?", default="~/Downloads/media-catalog-html",
                    help="output folder (default: ~/Downloads/media-catalog-html)")
    ph.add_argument("--hidden", action="store_true",
                    help="also include titles hidden as junk")

    pib = sub.add_parser("import-bundle",
                         help="apply a bundle — no API keys needed")
    pib.add_argument("file", help="bundle .zip from export-bundle")

    sub.add_parser("covers-migrate",
                   help="fold existing covers into the shared content store "
                        "(collapses duplicates of the same album across drives)")

    args = p.parse_args()
    # first run with a shared/synced data dir: migrate legacy catalog+covers
    from media_catalog import config as _config
    msg = _config.ensure_data_dir()
    if msg:
        print(f"  {msg}", file=sys.stderr)
    handlers = {
        "scan": cmd_scan, "summary": cmd_summary, "id3": cmd_id3,
        "tags": cmd_tags, "nfo": cmd_nfo, "gamelist": cmd_gamelist, "export-patch": cmd_export_patch,
        "import-patch": cmd_import_patch, "export-bundle": cmd_export_bundle,
        "import-bundle": cmd_import_bundle,
        "export-html": cmd_export_html,
        "covers-migrate": cmd_covers_migrate,
    }

    # Long writes go to a local copy first when the catalogue lives in a synced
    # folder, and the finished file is moved back at the end -- one upload
    # instead of minutes of churn. Done here rather than in each command so a
    # command added later cannot be the one that forgets; the read-only ones
    # are listed explicitly because copying the file to read it would be pure
    # waste.
    from media_catalog import staging as _staging
    READERS = {"summary", "export-patch", "export-bundle", "export-html"}
    if args.cmd in READERS:
        handlers[args.cmd](args)
    else:
        with _staging.staged_catalog(Path(args.catalog)) as _target:
            args.catalog = str(_target)
            handlers[args.cmd](args)


if __name__ == "__main__":
    main()
