# -*- coding: utf-8 -*-
"""The id remap: give each image row its Immich asset id and its kind.

This is the data step of moving photo identity from Nextcloud paths to Immich
asset ids. For each `MyDiaryImage` row without an asset id:

- an iPhone Photo (`nextcloud_path` under `H1phone_sync/`) is matched to the
  asset of the phone-archive external library at the same file. The library
  mounts that folder at `ARCHIVE_CONTAINER_ROOT`, so the Nextcloud path,
  decoded, maps straight onto the asset's original path.
- an Upload (under `mydiary_uploads/`) has its original fetched from Nextcloud,
  uploaded to Immich and added to the `UPLOADS_ALBUM` album.

Anything that can't be matched is reported, and then no row is written.
Unmatched rows found before the uploads also stop the uploads. One found after
them (an Upload whose bytes Immich already holds for another row) leaves those
uploads in Immich, outside the album. Rows that already have an asset id are
left alone, so the remap can be run again; Immich hands back the existing
asset for bytes it already holds, so a rerun repeats such uploads harmlessly.

After a remap, `refresh_capture_times` sets each iPhone row's `created_at` to
Immich's local Capture Time, which is what the note-writing pipeline places
photos by. A change bigger than `MAX_TIMEZONE_SHIFT` is reported and not made.

`scripts/remap_photos_to_immich.py` runs both against the app's database.
"""

from dataclasses import dataclass, field
from datetime import timedelta
from typing import Dict, List, Optional, Protocol, TextIO
from urllib.parse import unquote

from sqlmodel import Session, select

from .immich_photos import ARCHIVE_CONTAINER_ROOT, UPLOADS_ALBUM
from .immich_port import ImmichError, ImmichPort, PermissionDenied
from .models import MyDiaryImage
from .nextcloud_connector import UPLOADS_BASEDIR
from .photo_source import PhotoKind

ARCHIVE_BASEDIR = "H1phone_sync"

# The most a row's Capture Time may move in `refresh_capture_times`. A
# photo's filename time and Immich's local time differ by the timezone it
# was taken in; a bigger gap means Immich has no EXIF date for it and dated
# the archive file by when Nextcloud wrote it, which can be days later.
MAX_TIMEZONE_SHIFT = timedelta(hours=15)


class UploadOriginals(Protocol):
    def fetch(self, nextcloud_path: str) -> bytes:
        """The original bytes of an Upload stored in Nextcloud."""
        ...


@dataclass(frozen=True)
class Matched:
    row_id: int
    nextcloud_path: str
    kind: PhotoKind
    asset_id: Optional[str]  # None for an Upload in a dry run, which uploads nothing


@dataclass(frozen=True)
class Unmatched:
    row_id: int
    nextcloud_path: Optional[str]
    reason: str


@dataclass
class RemapReport:
    dry_run: bool
    iphone: List[Matched] = field(default_factory=list)
    # pending in a dry run or a stopped run, uploaded once `written`
    uploads: List[Matched] = field(default_factory=list)
    unmatched: List[Unmatched] = field(default_factory=list)
    already_done: int = 0
    written: bool = False

    @property
    def ok(self) -> bool:
        return not self.unmatched


def archive_container_path(nextcloud_path: str) -> str:
    """Where Immich sees an `H1phone_sync/...` file (percent-encoded, as stored)."""
    relative = nextcloud_path.removeprefix(f"{ARCHIVE_BASEDIR}/")
    return f"{ARCHIVE_CONTAINER_ROOT}/{unquote(relative)}"


def remap(
    session: Session, immich: ImmichPort, originals: UploadOriginals, dry_run: bool
) -> RemapReport:
    report = RemapReport(dry_run=dry_run)
    all_rows = session.exec(select(MyDiaryImage).order_by(MyDiaryImage.id)).all()
    taken: Dict[str, int] = {r.immich_asset_id: r.id for r in all_rows if r.immich_asset_id}
    pending = [r for r in all_rows if r.immich_asset_id is None]
    report.already_done = len(all_rows) - len(pending)

    iphone_rows, upload_rows = [], []
    for row in pending:
        path = row.nextcloud_path or ""
        if path.startswith(f"{ARCHIVE_BASEDIR}/"):
            iphone_rows.append(row)
        elif path.startswith(f"{UPLOADS_BASEDIR}/"):
            upload_rows.append(row)
        else:
            report.unmatched.append(
                Unmatched(row.id, row.nextcloud_path, "not under an iPhone or Uploads folder")
            )

    def claim(row: MyDiaryImage, asset_id: str) -> bool:
        owner = taken.setdefault(asset_id, row.id)
        if owner != row.id:
            report.unmatched.append(
                Unmatched(row.id, row.nextcloud_path, f"its asset already belongs to row {owner}")
            )
            return False
        return True

    if iphone_rows:
        # only the external library's assets live under its mount
        by_path = {a.original_path: a for a in immich.list_assets() if a.library_id is not None}
        for row in iphone_rows:
            asset = by_path.get(archive_container_path(row.nextcloud_path))
            if asset is None:
                report.unmatched.append(Unmatched(row.id, row.nextcloud_path, "no Immich asset at its path"))
            elif claim(row, asset.id):
                report.iphone.append(Matched(row.id, row.nextcloud_path, PhotoKind.IPHONE, asset.id))

    upload_data: Dict[int, bytes] = {}
    for row in upload_rows:
        try:
            upload_data[row.id] = originals.fetch(row.nextcloud_path)
        except Exception as e:
            report.unmatched.append(
                Unmatched(row.id, row.nextcloud_path, f"original not readable ({type(e).__name__})")
            )

    if dry_run or not report.ok:
        report.uploads = [
            Matched(r.id, r.nextcloud_path, PhotoKind.UPLOAD, None) for r in upload_rows if r.id in upload_data
        ]
        return report

    for row in upload_rows:
        filename = unquote(row.nextcloud_path.rsplit("/", 1)[1])
        asset = immich.upload(upload_data[row.id], filename)
        if claim(row, asset.id):
            report.uploads.append(Matched(row.id, row.nextcloud_path, PhotoKind.UPLOAD, asset.id))
    if not report.ok:
        return report
    if report.uploads:
        immich.add_to_album(UPLOADS_ALBUM, [m.asset_id for m in report.uploads])

    if not (report.iphone or report.uploads):
        return report
    rows_by_id = {r.id: r for r in pending}
    for m in report.iphone + report.uploads:
        row = rows_by_id[m.row_id]
        row.immich_asset_id = m.asset_id
        row.kind = m.kind
        session.add(row)
    session.commit()
    report.written = True
    return report


@dataclass
class CaptureTimeReport:
    changed: int = 0
    # iPhone rows whose asset Immich no longer has; their created_at is left
    missing: List[Unmatched] = field(default_factory=list)
    # iPhone rows that would move by more than MAX_TIMEZONE_SHIFT; left too
    too_far: List[Unmatched] = field(default_factory=list)


def refresh_capture_times(session: Session, immich: ImmichPort, dry_run: bool) -> CaptureTimeReport:
    """Set each iPhone row's `created_at` to its asset's Capture Time
    (Immich's localDateTime), the time the note-writing pipeline places
    photos by.

    Rows written from Nextcloud hold the time in the archive filename, which
    is the phone's home time even when the photo was taken elsewhere, and
    some older rows hold it in UTC. Uploads have no Capture Time and are left
    alone. A row that would move by more than `MAX_TIMEZONE_SHIFT` keeps its
    time and is reported in `too_far`. Safe to re-run."""
    report = CaptureTimeReport()
    iphone_rows = session.exec(
        select(MyDiaryImage)
        .where(MyDiaryImage.kind == PhotoKind.IPHONE)
        .where(MyDiaryImage.immich_asset_id != None)  # noqa: E711
        .order_by(MyDiaryImage.id)
    ).all()
    if not iphone_rows:
        return report
    local_times = {a.id: a.local_capture_time for a in immich.list_assets()}
    for row in iphone_rows:
        if row.immich_asset_id not in local_times:
            report.missing.append(Unmatched(row.id, row.nextcloud_path, "Immich no longer has its asset"))
            continue
        taken = local_times[row.immich_asset_id]
        if taken is None or taken == row.created_at:
            continue
        if row.created_at is not None and abs(taken - row.created_at) > MAX_TIMEZONE_SHIFT:
            report.too_far.append(
                Unmatched(row.id, row.nextcloud_path, f"Immich has {taken}, kept {row.created_at}")
            )
            continue
        report.changed += 1
        if not dry_run:
            row.created_at = taken
            session.add(row)
    if not dry_run:
        session.commit()
    return report


def run(
    session: Session,
    immich: ImmichPort,
    originals: UploadOriginals,
    dry_run: bool,
    out: TextIO,
) -> int:
    """Remap and print the report. The exit status is non-zero if anything was
    left unmatched or Immich refused a request."""
    try:
        report = remap(session, immich, originals, dry_run)
    except PermissionDenied as e:
        session.rollback()
        print(f"Immich refused a request for lack of permission: {e}", file=out)
        print("Uploads need a key with asset.upload, album.read, album.create and albumAsset.create.", file=out)
        return 2
    except ImmichError as e:
        session.rollback()
        print(f"Immich request failed: {e}", file=out)
        return 2

    mode = "dry run" if dry_run else "run"
    print(f"Immich id remap ({mode})", file=out)
    print(f"  already remapped: {report.already_done}", file=out)
    print(f"  iPhone Photos matched: {len(report.iphone)}", file=out)
    verb = "uploaded" if report.written else "to upload"
    print(f"  Uploads {verb}: {len(report.uploads)}", file=out)
    print(f"  unmatched: {len(report.unmatched)}", file=out)
    for u in report.unmatched:
        print(f"    row {u.row_id}: {u.nextcloud_path} -- {u.reason}", file=out)
    if not report.ok:
        print("Nothing was written.", file=out)
        return 1
    if report.written:
        print("Rows updated.", file=out)
    elif dry_run:
        print("Nothing was written (dry run).", file=out)
    else:
        print("Nothing to do: every row already has its asset id.", file=out)

    # a dry run sees only rows remapped by an earlier run
    try:
        times = refresh_capture_times(session, immich, dry_run)
    except ImmichError as e:
        session.rollback()
        print(f"Immich request failed while reading Capture Times: {e}", file=out)
        return 2
    verb = "to update" if dry_run else "updated"
    print(f"  Capture Times {verb}: {times.changed}", file=out)
    print(f"  iPhone rows whose asset is gone (left as they are): {len(times.missing)}", file=out)
    for m in times.missing:
        print(f"    row {m.row_id}: {m.nextcloud_path}", file=out)
    print(
        f"  iPhone rows more than a timezone shift away (left as they are): {len(times.too_far)}",
        file=out,
    )
    for m in times.too_far:
        print(f"    row {m.row_id}: {m.nextcloud_path} -- {m.reason}", file=out)
    return 0
