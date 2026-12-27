#!/usr/bin/env python3
"""Read-only probe of Outlook for Mac's local cache. Runs INSIDE the container:

    ./run-docker.sh probe-outlook > outlook-schema.txt

Prints STRUCTURE ONLY: database files and sizes, table names, column names, row counts.
It prints no email, subject, address or calendar content.

The Outlook folder is mounted read-only at /outlook, so nothing here can write to it.
SQLite is opened with mode=ro directly on the mount; no copy is made anywhere.
"""
import os
import sqlite3
import sys
from pathlib import Path

BASE = Path(os.environ.get("REPO_HUB_OUTLOOK_DIR", "/outlook"))
INTERESTING = ("mail", "message", "calendar", "event", "folder", "account", "category", "task")


def main():
    if not BASE.exists():
        print(f"Not mounted: {BASE}")
        return 1
    try:
        profiles = sorted(p.name for p in BASE.iterdir())
    except PermissionError:
        print("Permission denied reading the Outlook mount. Give Docker Desktop Full Disk Access "
              "(System Settings > Privacy & Security > Full Disk Access > Docker), restart Docker, rerun.")
        return 2
    print("profiles:", profiles)
    for db in sorted(BASE.glob("*/Data/*.sqlite")):
        side = {s: (db.with_name(db.name + s).stat().st_size if db.with_name(db.name + s).exists() else None)
                for s in ("-wal", "-shm")}
        print(f"\n=== {db.relative_to(BASE)}  main {db.stat().st_size / 1e6:.1f} MB, "
              f"wal {side['-wal'] and round(side['-wal'] / 1e6, 1)} MB, shm {'yes' if side['-shm'] else 'no'}")
        try:
            con = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=5)
            mode = con.execute("pragma journal_mode").fetchone()[0]
            tables = [r[0] for r in con.execute("select name from sqlite_master where type='table' order by name")]
            print(f"journal_mode {mode}, tables {len(tables)} (direct read-only open: ok)")
            for t in tables:
                if len(tables) > 40 and not any(k in t.lower() for k in INTERESTING):
                    continue
                cols = [r[1] for r in con.execute(f'pragma table_info("{t}")')]
                n = con.execute(f'select count(*) from "{t}"').fetchone()[0]
                print(f"- {t} ({n} rows): {', '.join(cols)}")
            con.close()
        except sqlite3.Error as e:
            print(f"direct read-only open failed: {e}")
    for name in ("Message Sources", "Event Sources"):
        for h in list(BASE.glob(f"*/Data/{name}"))[:2]:
            n = sum(1 for _ in h.rglob("*") if _.is_file())
            print(f"\nfolder {h.relative_to(BASE)}: {n} files")
    return 0


if __name__ == "__main__":
    sys.exit(main())
