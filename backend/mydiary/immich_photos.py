# -*- coding: utf-8 -*-
"""A Diary Day's photos in Immich, and how the note-writing pipeline sees them.

- `capture_window`: the instants a Diary Day runs between, in its timezone.
- `classify`: a Photo's kind, from the asset and the known Upload ids.
- `day_photos`: the day's iPhone and Library Photos, each photo once, oldest
  first.
- `known_upload_ids`: the asset ids of the Uploads mydiary stored.
- `store_upload`: keep a file from the browser in Immich as an Upload.
- `ImmichPhotoSource`: the `PhotoSource` that `sync_note_images` adds photos
  from, keyed by asset id.
"""

import time
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import PurePosixPath
from typing import AbstractSet, List, Optional, Set, Tuple

import pendulum
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from .core import diary_day_start
from .immich_port import ImmichPort, MediaNotReady, PhotoAsset
from .models import JoplinNoteImageLink, MyDiaryImage
from .photo_dedupe import camera_roll_name, dedupe
from .photo_source import PhotoKind, ResolvedPhoto

# where Immich's phone-archive external library mounts the archive folder
# (Nextcloud's `H1phone_sync`); the archive move keeps this container path
ARCHIVE_CONTAINER_ROOT = "/mnt/nextcloud-photos"
UPLOADS_ALBUM = "mydiary uploads"
# seconds to wait between asks for a new Upload's preview, which Immich makes
# a few seconds after the file is stored
UPLOAD_PREVIEW_WAITS = (1, 2, 3, 5, 9)


def capture_window(dt: str, session: Session, tz: str = "infer") -> Tuple[pendulum.DateTime, pendulum.DateTime]:
    """The first and last instant of the Diary Day `dt`, in the day's timezone
    (`get_last_timezone`, so on the day of a change, the timezone after it)."""
    start = diary_day_start(dt, tz, session).start_of("day")
    return start, start.end_of("day")


@dataclass(frozen=True)
class DayPhoto:
    asset: PhotoAsset
    kind: PhotoKind  # IPHONE or LIBRARY


def day_photos(
    immich: ImmichPort,
    window: Tuple[datetime, datetime],
    upload_ids: AbstractSet[str],
    session: Session,
    owner_id: Optional[str] = None,
) -> List[DayPhoto]:
    """The iPhone and Library Photos taken in a capture window, each photo
    once, oldest first; photos taken in the same second go by original
    filename. Uploads are left out: the Uploads tab lists them by Diary Day.

    Of a photo backed up twice (`photo_dedupe.dedupe`), the copy a note
    references is listed, otherwise the phone's upload."""
    listed = immich.list_assets(*window)
    kinds = {a.id: classify(a, upload_ids, owner_id) for a in listed}
    assets = [a for a in listed if kinds[a.id] is not PhotoKind.UPLOAD]
    kept = dedupe(assets, in_note=ids_in_a_note(session, [a.id for a in assets]))
    kept.sort(key=lambda a: (a.captured_at.replace(microsecond=0), a.original_filename))
    return [DayPhoto(a, kinds[a.id]) for a in kept]


def ids_in_a_note(session: Session, asset_ids: List[str]) -> Set[str]:
    """Those of `asset_ids` whose row some note links."""
    return set(
        session.exec(
            select(MyDiaryImage.immich_asset_id)
            .join(JoplinNoteImageLink)
            .where(MyDiaryImage.immich_asset_id.in_(asset_ids))  # type: ignore[union-attr]
        ).all()
    )


def known_upload_ids(session: Session) -> Set[str]:
    return set(
        session.exec(
            select(MyDiaryImage.immich_asset_id)
            .where(MyDiaryImage.kind == PhotoKind.UPLOAD)
            .where(MyDiaryImage.immich_asset_id != None)  # noqa: E711
        ).all()
    )


class StoredAsAnotherKind(Exception):
    """The file is already in Immich as a Photo of another kind."""

    def __init__(self, asset_id: str, kind: Optional[PhotoKind]) -> None:
        self.asset_id = asset_id
        self.kind = kind
        super().__init__(f"Immich already has this file as asset {asset_id} ({kind.value if kind else 'unknown kind'})")


def store_upload(
    session: Session,
    immich: ImmichPort,
    data: bytes,
    filename: str,
    diary_date: date,
    file_time: Optional[datetime] = None,
) -> MyDiaryImage:
    """Store a file in Immich as an Upload of `diary_date`, and return its row.

    The row (kind `upload`, the Diary Day, no resource yet) is committed
    before the asset goes into `UPLOADS_ALBUM`, so a file Immich has stored
    always has a row that lists it in the Uploads tab. `file_time` (aware) is
    the file's own modification time, for Immich's file dates.

    Immich gives back the asset it already has for bytes it holds. If that's
    an Upload, its row comes back as it is, still tied to its first Diary Day.
    If a row has it as another kind of Photo, `StoredAsAnotherKind` is raised.
    An asset Immich holds that no row knows of becomes an Upload."""
    asset = immich.upload(data, filename, file_time=file_time)
    row = _row_for(session, asset.id)
    if row is None:
        row = MyDiaryImage(
            name=PurePosixPath(filename).stem,
            immich_asset_id=asset.id,
            kind=PhotoKind.UPLOAD,
            diary_date=diary_date,
            # an Upload has no Capture Time; like a row written by sync, it's
            # stamped with when it was stored, in UTC
            created_at=pendulum.now(tz="UTC").naive(),
        )
        session.add(row)
        try:
            session.commit()
        except IntegrityError:
            # the same bytes in another request of the batch wrote the row
            # first (untested: the race is hard to stage through the API)
            session.rollback()
            row = _row_for(session, asset.id)
            if row is None:
                raise
        else:
            session.refresh(row)
    if row.kind is not PhotoKind.UPLOAD:
        raise StoredAsAnotherKind(asset.id, row.kind)
    # also files an earlier Upload whose album step failed
    immich.add_to_album(UPLOADS_ALBUM, [asset.id])
    return row


def _row_for(session: Session, asset_id: str) -> Optional[MyDiaryImage]:
    return session.exec(
        select(MyDiaryImage).where(MyDiaryImage.immich_asset_id == asset_id)
    ).first()


def classify(
    asset: PhotoAsset, upload_ids: AbstractSet[str], owner_id: Optional[str] = None
) -> PhotoKind:
    """An Upload if mydiary stored it. An iPhone Photo if it belongs to
    `owner_id` (the diarist; None skips the check) and is in the phone archive,
    its EXIF says an iPhone took it, or it has no EXIF make and the camera
    roll's `IMG_NNNN` name (a screenshot or saved image). Otherwise a Library
    Photo.

    The archive clause covers archive files whose EXIF has no make or names
    another camera, which a few percent of them do. Other cameras also name
    files `IMG_NNNN`, but they write their make. Any iPhone counts: mydiary
    can't tell the diarist's from another, so a photo AirDropped into the
    diarist's library from someone else's iPhone is an iPhone Photo too."""
    if asset.id in upload_ids:
        return PhotoKind.UPLOAD
    if owner_id is not None and asset.owner_id != owner_id:
        return PhotoKind.LIBRARY
    in_archive = asset.library_id is not None and asset.original_path.startswith(
        f"{ARCHIVE_CONTAINER_ROOT}/"
    )
    from_an_iphone = (asset.exif_make == "Apple" and (asset.exif_model or "").startswith("iPhone")) or (
        # screenshots and saved images: no EXIF make, but a camera roll name
        not asset.exif_make and camera_roll_name(asset.original_filename)
    )
    if in_archive or from_an_iphone:
        return PhotoKind.IPHONE
    return PhotoKind.LIBRARY


class ImmichPhotoSource:
    """`PhotoSource` over Immich: photo ids are asset ids, and the bytes to
    shrink are the asset's `preview`."""

    def __init__(
        self, immich: ImmichPort, upload_ids: AbstractSet[str], owner_id: Optional[str] = None
    ) -> None:
        self.immich = immich
        self.upload_ids = upload_ids
        self.owner_id = owner_id

    def resolve(self, photo_id: str) -> ResolvedPhoto:
        asset = self.immich.get_asset(photo_id)
        kind = classify(asset, self.upload_ids, self.owner_id)
        return ResolvedPhoto(
            id=asset.id,
            name=PurePosixPath(asset.original_filename).stem,
            # an Upload has no Capture Time, even if Immich read one from EXIF
            capture_time=None if kind is PhotoKind.UPLOAD else asset.local_capture_time,
            kind=kind,
            fetch=(
                (lambda: _preview_once_made(self.immich, asset.id))
                if kind is PhotoKind.UPLOAD
                else (lambda: self.immich.preview(asset.id))
            ),
        )


def _preview_once_made(immich: ImmichPort, asset_id: str) -> bytes:
    """An Upload's preview, waiting through `UPLOAD_PREVIEW_WAITS` while
    Immich makes it. Other kinds don't wait: a backed-up photo whose preview
    is missing can stay that way for hours."""
    for wait in UPLOAD_PREVIEW_WAITS:
        try:
            return immich.preview(asset_id)
        except MediaNotReady:
            time.sleep(wait)
    return immich.preview(asset_id)
