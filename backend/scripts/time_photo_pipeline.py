# -*- coding: utf-8 -*-

DESCRIPTION = """Time each step of adding photos to a diary note, against the real
Immich and Joplin.

Runs `sync_note_images` with a day's iPhone and Library Photos from Immich (the
photo picker's path), once per worker count given with --workers, each on a
fresh throwaway note. The default compares one prepare worker (photos
prepared one after another) with the app's pool.

Immich is only read. Nothing real is written to: the run uses a throwaway
SQLite file and a throwaway top-level Joplin notebook (outside the diary
notebook), both deleted at the end along with every Joplin resource the run
created. Those resources hold the shrunk bytes with a marker unique to each
run appended, so their ids never match a resource a diary note has or will
have, and no run creates an id another deleted: deleting a resource and
creating it again before Joplin syncs loses it (ADR 0003).

A day whose photos are already in the diary is fine for the Immich and shrink
timings, but Joplin then finds the resources and skips creating them, which
skews the Joplin timings; the run reports it.

Prints counts and timings only, never filenames or asset ids.

Run inside the backend container:
    docker compose exec backend python scripts/time_photo_pipeline.py 1999-12-31 -n 10 --tz UTC
"""

import argparse
import collections
import functools
import os
import sys
import tempfile
import time
import uuid
from contextlib import contextmanager
from typing import Callable, Dict, List

import pendulum
import requests
from sqlmodel import Session, SQLModel, create_engine

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from mydiary import core, diary_note, image_sync  # noqa: E402
from mydiary.immich_photos import ImmichPhotoSource, day_photos  # noqa: E402
from mydiary.immich_port import HttpImmich, immich_from_env  # noqa: E402
from mydiary.joplin_connector import MyDiaryJoplin  # noqa: E402
from mydiary.joplin_port import HttpJoplin  # noqa: E402

SCRATCH_FOLDER_TITLE = "mydiary-timing-scratch"


class Timings:
    """Per-step samples. Steps on the prepare workers overlap, so their
    totals are thread time and can add up to more than the wall time."""

    def __init__(self) -> None:
        self.samples: Dict[str, List[float]] = collections.defaultdict(list)

    def wrap(self, owner, attr: str, label: str) -> Callable[[], None]:
        """Replace owner.attr with a timed version; return a function that
        puts the original back."""
        original = getattr(owner, attr)

        @functools.wraps(original)
        def timed(*args, **kwargs):
            start = time.perf_counter()
            try:
                return original(*args, **kwargs)
            finally:
                self.samples[label].append(time.perf_counter() - start)

        setattr(owner, attr, timed)
        return lambda: setattr(owner, attr, original)

    def report(self, title: str, wall: float, n_photos: int) -> None:
        print(f"\n== {title}: {n_photos} photos, {wall:.2f}s wall, "
              f"{wall / n_photos:.3f}s per photo")
        print(f"{'step':<28}{'calls':>6}{'total s':>9}{'mean s':>9}{'max s':>8}{'% wall':>8}")
        for label, xs in sorted(self.samples.items(), key=lambda kv: -sum(kv[1])):
            total = sum(xs)
            print(f"{label:<28}{len(xs):>6}{total:>9.2f}{total / len(xs):>9.3f}"
                  f"{max(xs):>8.3f}{100 * total / wall:>7.0f}%")


@contextmanager
def instrumented(timings: Timings, port: HttpJoplin, session: Session):
    undo = [
        timings.wrap(HttpImmich, "get_asset", "immich.get_asset"),
        timings.wrap(HttpImmich, "preview", "immich.preview"),
        # image_sync imported reduce_size_recurse by name; it calls the decode
        # and per-pass helpers through core's globals
        timings.wrap(image_sync, "reduce_size_recurse", "shrink (all passes)"),
        timings.wrap(core, "_decode_for_thumbnail", "shrink: decode"),
        timings.wrap(core, "_encode_thumbnail", "shrink: one pass"),
        timings.wrap(port, "resource_exists", "joplin.resource_exists"),
        timings.wrap(port, "create_resource", "joplin.create_resource"),
        timings.wrap(port, "get_note", "joplin.get_note"),
        timings.wrap(port, "update_note_body", "joplin.update_note_body"),
        timings.wrap(port, "get_note_tags", "joplin.get_note_tags"),
        timings.wrap(diary_note, "refresh_note_mirror", "mirror refresh (nests db)"),
        timings.wrap(session, "exec", "db.exec"),
        timings.wrap(session, "commit", "db.commit"),
    ]
    try:
        yield
    finally:
        for u in reversed(undo):
            u()


class ScratchJoplin(HttpJoplin):
    """Creates resources under ids of their own (the bytes with the current
    run's marker appended), records them so cleanup deletes only those, and
    counts the lookups that found a resource the run didn't create."""

    def __init__(self, client: MyDiaryJoplin) -> None:
        super().__init__(client)
        self.created: List[str] = []
        self.preexisting = 0
        self.new_run()

    def new_run(self) -> None:
        self.marker = f"\nmydiary-timing-{uuid.uuid4()}".encode()

    def create_resource(self, data, title=None, ext="jpg"):
        rid = super().create_resource(data + self.marker, title="timing scratch", ext=ext)
        self.created.append(rid)
        return rid

    def resource_exists(self, resource_id):
        found = super().resource_exists(resource_id)
        if found and resource_id not in self.created:
            self.preexisting += 1
        return found


def joplin_request(client: MyDiaryJoplin, method: str, path: str, **kwargs):
    r = requests.request(method, f"{client.base_url}/{path}",
                         params={"token": client.token, **kwargs.pop("params", {})},
                         **kwargs)
    r.raise_for_status()
    return r


def cleanup(what: str, fn, *args, **kwargs) -> bool:
    """Run one cleanup step; report a failure without its URL, which carries
    the Joplin token, and carry on with the rest."""
    try:
        fn(*args, **kwargs)
        return True
    except requests.HTTPError as e:
        print(f"cleanup: {what} failed with HTTP {e.response.status_code}")
    except Exception as e:
        print(f"cleanup: {what} failed ({type(e).__name__})")
    return False


def delete_resources(client: MyDiaryJoplin, resource_ids: List[str]) -> int:
    """Delete the resources this run created. Their bytes are unique to the
    run, which ADR 0003 requires of anything that deletes a resource."""
    deleted = 0
    for rid in dict.fromkeys(resource_ids):
        r = client.delete_resource(rid, force=True)
        if r.status_code == 200:
            deleted += 1
        elif r.status_code != 404:
            print(f"cleanup: deleting a resource failed with HTTP {r.status_code}")
    return deleted


def main(day: str, n: int, tz: str, worker_counts: List[int]) -> None:
    # the SQLite file holds rows for real assets, so it goes however the run ends
    with tempfile.TemporaryDirectory(prefix="photo-timing-") as tmpdir:
        run(tmpdir, day, n, tz, worker_counts)


def run(tmpdir: str, day: str, n: int, tz: str, worker_counts: List[int]) -> None:
    immich = immich_from_env()
    engine = create_engine(f"sqlite:///{tmpdir}/timing.db",
                           connect_args={"check_same_thread": False})
    SQLModel.metadata.create_all(engine)

    start = pendulum.parse(day, tz=tz).start_of("day")
    owner_id = immich.owner_id()
    with Session(engine) as session:
        photos = day_photos(immich, (start, start.end_of("day")), set(), session, owner_id)
    asset_ids = [p.asset.id for p in photos][:n]
    if not asset_ids:
        sys.exit(f"no photos found in Immich for {day} ({tz})")

    with MyDiaryJoplin(init_config=False) as client:
        port = ScratchJoplin(client)
        folder_id = joplin_request(client, "POST", "folders",
                                   json={"title": SCRATCH_FOLDER_TITLE}).json()["id"]
        note_ids: List[str] = []
        default_workers = image_sync.PREPARE_WORKERS
        try:
            for workers in worker_counts:
                note_ids.append(port.create_note(f"1999-01-{len(note_ids) + 1:02d}", "", folder_id))
                image_sync.PREPARE_WORKERS = workers
                timings = Timings()
                with Session(engine) as session, instrumented(timings, port, session):
                    began = time.perf_counter()
                    result = image_sync.sync_note_images(
                        session, port, ImmichPhotoSource(immich, set(), owner_id),
                        note_ids[-1], asset_ids,
                    )
                    wall = time.perf_counter() - began
                timings.report(f"sync_note_images, {workers} prepare worker(s)", wall, len(asset_ids))
                if result["failed"]:
                    print(f"{len(result['failed'])} photos failed to prepare: "
                          f"{sorted({f['reason'] for f in result['failed']})}")
                # deleted, and the next run makes resources of its own
                cleanup("deleting resources", delete_resources, client, port.created)
                port.created.clear()
                port.new_run()
            if port.preexisting:
                print(f"\nWARNING: {port.preexisting} lookups found a resource this run "
                      "didn't create; Joplin timings are skewed. Pick another day.")
        finally:
            image_sync.PREPARE_WORKERS = default_workers
            leftover = len(dict.fromkeys(port.created))
            cleanup("deleting resources", delete_resources, client, port.created)
            for note_id in note_ids:
                cleanup("deleting a scratch note", joplin_request, client, "DELETE",
                        f"notes/{note_id}", params={"permanent": 1})
            cleanup("deleting the scratch notebook", joplin_request, client, "DELETE",
                    f"folders/{folder_id}", params={"permanent": 1})
            print(f"\ncleaned up: {leftover} leftover resources, {len(note_ids)} notes, "
                  "the scratch notebook, the SQLite file")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=DESCRIPTION,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("day", help="YYYY-MM-DD with iPhone photos in Immich")
    parser.add_argument("-n", type=int, default=10, help="photos to use (default 10)")
    parser.add_argument("--tz", default="UTC", help="the day's timezone (default UTC)")
    parser.add_argument("--workers", type=int, nargs="+",
                        default=[1, image_sync.PREPARE_WORKERS],
                        help="prepare worker counts to run, one note each")
    args = parser.parse_args()
    main(args.day, args.n, args.tz, args.workers)
