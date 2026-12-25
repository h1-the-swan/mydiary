# -*- coding: utf-8 -*-

DESCRIPTION = """Give every image row its Immich asset id and kind (see mydiary/immich_remap.py).

Matches iPhone Photos to the phone-archive library by path, and uploads the
Upload originals from Nextcloud into Immich's "mydiary uploads" album, then
sets each iPhone row's created_at to Immich's local Capture Time. Safe to
re-run: rows that already have an asset id are skipped. With --dry-run it only
reports; either way it writes nothing if any row is unmatched, and exits
non-zero. A real run first backs the database up into db_backup/.

Run it inside the backend container, where IMMICH_URL reaches Immich over its
Docker network. A worktree stack's key is read-only, so a real run there stops
at the first upload."""

import sqlite3
import sys
from pathlib import Path

import pendulum
from sqlmodel import Session

from mydiary.db import backup_dir, engine, sqlite_file_name
from mydiary.immich_port import immich_from_env
from mydiary.immich_remap import run
from mydiary.nextcloud_connector import MyDiaryNextcloud


class NextcloudOriginals:
    def __init__(self) -> None:
        self.nextcloud = MyDiaryNextcloud()

    def fetch(self, nextcloud_path: str) -> bytes:
        return self.nextcloud.get_image(nextcloud_path)


def backup_database() -> Path:
    """A consistent copy, even with the backend running."""
    Path(backup_dir).mkdir(exist_ok=True)
    dest = Path(backup_dir) / f"database_backup_pre_immich_remap_{pendulum.now().strftime('%Y%m%dT%H%M%S')}.db"
    src, dst = sqlite3.connect(sqlite_file_name), sqlite3.connect(dest)
    with dst:
        src.backup(dst)
    src.close()
    dst.close()
    return dest


def main(args) -> int:
    if not args.dry_run:
        print(f"Backed up the database to {backup_database()}")
    with Session(engine) as session:
        return run(session, immich_from_env(), NextcloudOriginals(), args.dry_run, sys.stdout)


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description=DESCRIPTION)
    parser.add_argument("--dry-run", action="store_true", help="report only; write and upload nothing")
    sys.exit(main(parser.parse_args()))
