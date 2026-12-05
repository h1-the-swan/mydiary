# -*- coding: utf-8 -*-

DESCRIPTION = """Two-way sync between a set of photo ids and the images section of a Joplin diary note."""

import hashlib
from dataclasses import dataclass
from datetime import date, datetime
from typing import Dict, List, Optional, Tuple

import pendulum
from sqlmodel import Session, select

from .core import reduce_size_recurse
from .diary_note import DiaryNote, image_resource_ids_of, resource_ref
from .joplin_port import JoplinPort
from .models import MyDiaryImage
from .photo_source import PhotoKind, PhotoSource

import logging

root_logger = logging.getLogger()
logger = root_logger.getChild(__name__)

SECTION_TITLE = "Images"


def place_by_capture_time(
    current: List[Tuple[str, Optional[datetime]]],
    new: List[Tuple[str, Optional[datetime]]],
) -> List[str]:
    """Merge new refs into the section's current refs, both as (ref, capture time).

    Each new photo with a capture time goes directly after the photo in the
    section with the latest capture time before its own, or, if there is none,
    before the first photo that has a capture time. Refs without one (uploads,
    unknown ids) are never used as neighbours and stay where they are; new ones
    go at the end. The current refs keep their relative order, even if it isn't
    chronological.
    """
    placed = list(current)
    for ref, taken in sorted(
        (item for item in new if item[1] is not None), key=lambda item: item[1]
    ):
        earlier = [
            i for i, (_, t) in enumerate(placed) if t is not None and t <= taken
        ]
        if earlier:
            latest = max(earlier, key=lambda i: (placed[i][1], i))
            index = latest + 1
        else:
            timed = [i for i, (_, t) in enumerate(placed) if t is not None]
            index = timed[0] if timed else len(placed)
        placed.insert(index, (ref, taken))
    timeless = [item for item in new if item[1] is None]
    return [ref for ref, _ in placed + timeless]


@dataclass(frozen=True)
class ShrunkPhoto:
    """A photo made small enough to put in a note."""

    data: bytes
    hash: str  # md5 of `data`, which is also its Joplin resource id

    def image_row(
        self,
        resource_id: str,
        asset_id: str,
        kind: PhotoKind,
        name: Optional[str] = None,
        created_at: Optional[datetime] = None,
    ) -> MyDiaryImage:
        """`created_at` is the Capture Time, naive and local; without one (an
        Upload) the row is stamped with the current time in UTC."""
        if created_at is None:
            created_at = pendulum.now(tz="UTC").naive()
        return MyDiaryImage(
            hash=self.hash,
            name=name,
            immich_asset_id=asset_id,
            kind=kind,
            thumbnail_size=len(self.data),
            joplin_resource_id=resource_id,
            created_at=created_at,
        )


def _is_upload(img: MyDiaryImage) -> bool:
    return img.kind is PhotoKind.UPLOAD


def _capture_time(img: Optional[MyDiaryImage]) -> Optional[datetime]:
    """A note photo's Capture Time, from its row. Unknown refs and Uploads
    have none."""
    if img is None or _is_upload(img):
        return None
    return img.created_at


def shrink_photo(
    image_bytes: bytes,
    size: Tuple[int, int] = (512, 512),
    bytes_threshold: int = 60000,
) -> ShrunkPhoto:
    """Scale a photo down until it's under `bytes_threshold` bytes; one
    already under it is left as it is."""
    if len(image_bytes) > bytes_threshold:
        image_bytes = reduce_size_recurse(image_bytes, size, bytes_threshold)
    return ShrunkPhoto(
        data=image_bytes,
        hash=hashlib.md5(image_bytes).hexdigest(),
    )


def sync_note_images(
    session: Session,
    joplin: JoplinPort,
    photo_source: PhotoSource,
    note_id: str,
    desired_ids: List[str],
    diary_date: Optional[date] = None,
    keep_existing: bool = False,
) -> dict:
    """Make the note's images section show exactly the photos in desired_ids.

    Photo ids are Immich asset ids, recorded in `immich_asset_id`.
    `photo_source` tells what each photo being added is (see photo_source.py);
    photos already in the note are judged from their rows alone, so one whose
    asset has gone from Immich can still be kept or removed.

    - Photos in desired_ids but not in the note are fetched, shrunk, uploaded to
      Joplin, and recorded in the database with their kind and Capture Time.
      New iPhone photos are placed among the section's photos by Capture Time,
      and new uploads go at the end (see `place_by_capture_time`). Photos
      already in the note keep their order.
    - Images in the note but not in desired_ids are removed from the section.
      Their Joplin resources are kept (see ADR 0003), so adding one back reuses
      the resource. iPhone and Library rows are deleted from the database;
      upload rows are kept (with joplin_resource_id nulled) so they remain available
      for re-selection via their diary_date.
    - Resource ids in the note with no MyDiaryImage row (e.g. from the removed Google
      Photos integration) are preserved in place and never touched.

    With `keep_existing`, desired_ids are added to the photos the note
    already shows, and nothing is removed.

    The write goes through `DiaryNote.edit()`, whose mirror refresh rebuilds
    the note's image links from the section it wrote.
    """
    diary_note = DiaryNote.get(joplin, note_id)
    with diary_note.edit(session) as edit:
        current_ids = image_resource_ids_of(edit.note.body)

        # resolve existing refs to database rows; unknown ids are left untouched
        id_to_image: Dict[str, Optional[MyDiaryImage]] = {}
        for resource_id in current_ids:
            id_to_image[resource_id] = session.exec(
                select(MyDiaryImage).where(
                    MyDiaryImage.joplin_resource_id == resource_id
                )
            ).first()
        known_asset_to_id = {
            img.immich_asset_id: rid
            for rid, img in id_to_image.items()
            if img is not None and img.immich_asset_id
        }

        if keep_existing:
            desired_ids = list(known_asset_to_id) + list(desired_ids)
        # dedupe desired ids, preserving order
        desired = list(dict.fromkeys(desired_ids))
        to_add = [a for a in desired if a not in known_asset_to_id]
        to_remove = {
            rid: img
            for rid, img in id_to_image.items()
            if img is not None
            and not keep_existing
            and (not img.immich_asset_id or img.immich_asset_id not in desired)
        }
        if not to_add and not to_remove:
            return {
                "note_id": note_id,
                "added": [],
                "removed": [],
                "resource_ids": current_ids,
            }

        added_images: List[MyDiaryImage] = []
        new_resource_ids: List[str] = []
        new_photos = [photo_source.resolve(photo_id) for photo_id in to_add]
        for resolved in new_photos:
            photo = shrink_photo(resolved.fetch())
            resource_id = edit.add_resource(photo.data, title=resolved.name)
            new_image = photo.image_row(
                resource_id,
                asset_id=resolved.id,
                kind=resolved.kind,
                name=resolved.name,
                created_at=resolved.capture_time,
            )
            # reuse an existing row for this asset if one exists (e.g. a
            # previously removed upload being re-selected, or a photo another
            # day shows) instead of inserting a duplicate
            existing_row = session.exec(
                select(MyDiaryImage).where(MyDiaryImage.immich_asset_id == resolved.id)
            ).first()
            if existing_row is not None:
                existing_row.hash = new_image.hash
                existing_row.thumbnail_size = new_image.thumbnail_size
                existing_row.joplin_resource_id = new_image.joplin_resource_id
                existing_row.orig_image_hash = None
                existing_row.kind = resolved.kind
                # an Upload keeps the time it was stored
                if resolved.capture_time is not None:
                    existing_row.created_at = resolved.capture_time
                new_image = existing_row
            if diary_date is not None and resolved.kind is PhotoKind.UPLOAD:
                new_image.diary_date = diary_date
            session.add(new_image)
            added_images.append(new_image)
            new_resource_ids.append(resource_id)
            logger.debug(f"new resource id: {resource_id}")

        # rebuild the section: kept refs in their original order (unknown ids
        # stay in place), with new photos placed among them by capture time
        kept = [
            (rid, _capture_time(id_to_image[rid]))
            for rid in current_ids
            if id_to_image[rid] is None or rid not in to_remove
        ]
        new = [
            (rid, resolved.capture_time)
            for rid, resolved in zip(new_resource_ids, new_photos)
        ]
        final_refs = place_by_capture_time(kept, new)
        # identical image content shares one Joplin resource id, so the same ref
        # can appear twice; keep the first occurrence only
        final_refs = list(dict.fromkeys(final_refs))
        edit.set_section(
            SECTION_TITLE, "\n\n".join(resource_ref(rid) for rid in final_refs)
        )

        # the removed photos' Joplin resources stay (ADR 0003); only the rows
        # change
        for rid, img in to_remove.items():
            if _is_upload(img):
                img.joplin_resource_id = None
                session.add(img)
                continue
            if any(link.joplin_note_id != note_id for link in img.note_links):
                # another day shows the same photo; deleting the row would
                # turn its ref there into an unknown one
                continue
            # its links go first, as they can't outlive the row
            for link in img.note_links:
                session.delete(link)
            session.delete(img)
        logger.info(f"updating note: {edit.note.title}")

    return {
        "note_id": note_id,
        "added": [img.immich_asset_id for img in added_images],
        "removed": [img.immich_asset_id for img in to_remove.values()],
        "resource_ids": final_refs,
    }
