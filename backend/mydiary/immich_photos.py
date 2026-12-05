# -*- coding: utf-8 -*-
"""A Diary Day's photos in Immich, and how the note-writing pipeline sees them.

- `capture_window`: the instants a Diary Day runs between, in its timezone.
- `classify`: a Photo's kind, from the asset and the known Upload ids.
- `day_photos`: the day's iPhone Photos, oldest first.
- `known_upload_ids`: the asset ids of the Uploads mydiary stored.
- `ImmichPhotoSource`: the `PhotoSource` that `sync_note_images` adds photos
  from, keyed by asset id.
"""

from datetime import datetime
from pathlib import PurePosixPath
from typing import AbstractSet, List, Set, Tuple

import pendulum
from sqlmodel import Session, select

from .core import diary_day_start
from .immich_port import ImmichPort, PhotoAsset
from .models import MyDiaryImage
from .photo_source import PhotoKind, ResolvedPhoto

# where Immich's phone-archive external library mounts the archive folder
# (Nextcloud's `H1phone_sync`); the archive move keeps this container path
ARCHIVE_CONTAINER_ROOT = "/mnt/nextcloud-photos"
UPLOADS_ALBUM = "mydiary uploads"


def capture_window(dt: str, session: Session, tz: str = "infer") -> Tuple[pendulum.DateTime, pendulum.DateTime]:
    """The first and last instant of the Diary Day `dt`, in the day's timezone
    (`get_last_timezone`, so on the day of a change, the timezone after it)."""
    start = diary_day_start(dt, tz, session).start_of("day")
    return start, start.end_of("day")


def day_photos(
    immich: ImmichPort, window: Tuple[datetime, datetime], upload_ids: AbstractSet[str]
) -> List[PhotoAsset]:
    """The iPhone Photos taken in a capture window, oldest first; photos taken
    in the same second go by original filename."""
    assets = [
        a for a in immich.list_assets(*window) if classify(a, upload_ids) is PhotoKind.IPHONE
    ]
    return sorted(assets, key=lambda a: (a.captured_at.replace(microsecond=0), a.original_filename))


def known_upload_ids(session: Session) -> Set[str]:
    return set(
        session.exec(
            select(MyDiaryImage.immich_asset_id)
            .where(MyDiaryImage.kind == PhotoKind.UPLOAD)
            .where(MyDiaryImage.immich_asset_id != None)  # noqa: E711
        ).all()
    )


def classify(asset: PhotoAsset, upload_ids: AbstractSet[str]) -> PhotoKind:
    """An Upload if mydiary stored it; an iPhone Photo if it's in the phone
    archive or its EXIF says an iPhone took it; otherwise a Library Photo.

    The archive clause covers archive files whose EXIF has no make or names
    another camera, which a few percent of them do."""
    if asset.id in upload_ids:
        return PhotoKind.UPLOAD
    in_archive = asset.library_id is not None and asset.original_path.startswith(
        f"{ARCHIVE_CONTAINER_ROOT}/"
    )
    from_an_iphone = asset.exif_make == "Apple" and (asset.exif_model or "").startswith("iPhone")
    if in_archive or from_an_iphone:
        return PhotoKind.IPHONE
    return PhotoKind.LIBRARY


class ImmichPhotoSource:
    """`PhotoSource` over Immich: photo ids are asset ids, and the bytes to
    shrink are the asset's `preview`."""

    def __init__(self, immich: ImmichPort, upload_ids: AbstractSet[str]) -> None:
        self.immich = immich
        self.upload_ids = upload_ids

    def resolve(self, photo_id: str) -> ResolvedPhoto:
        asset = self.immich.get_asset(photo_id)
        kind = classify(asset, self.upload_ids)
        return ResolvedPhoto(
            id=asset.id,
            name=PurePosixPath(asset.original_filename).stem,
            # an Upload has no Capture Time, even if Immich read one from EXIF
            capture_time=None if kind is PhotoKind.UPLOAD else asset.local_capture_time,
            kind=kind,
            fetch=lambda: self.immich.preview(asset.id),
        )
