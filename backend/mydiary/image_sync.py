# -*- coding: utf-8 -*-

DESCRIPTION = """Two-way sync between a set of photo ids and the images section of a Joplin diary note."""

import hashlib
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from enum import Enum
from datetime import date, datetime
from typing import Callable, Dict, List, Optional, Tuple, Union

import pendulum
from sqlmodel import Session, select

from .core import reduce_size_recurse
from .diary_note import DiaryNote, image_resource_ids_of, resource_ref
from .immich_port import AssetNotFound, ImmichError, MediaNotReady
from .joplin_port import JoplinPort
from .models import MyDiaryImage
from .photo_source import PhotoKind, PhotoSource, ResolvedPhoto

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


def _shown_elsewhere(img: MyDiaryImage, note_id: str) -> bool:
    """Whether a note other than `note_id` links the row's resource."""
    return img.joplin_resource_id is not None and any(
        link.joplin_note_id != note_id for link in img.note_links
    )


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


PREPARE_WORKERS = 4


class PhotoState(str, Enum):
    """Where a photo is in a sync. A photo being added goes
    `queued → fetching → shrinking → adding → ready → done`, a photo being
    removed `removing → done`, and either can end `failed` instead. `ready`
    means in Joplin and waiting for the note write: only once that commits
    is a photo `done`."""

    QUEUED = "queued"
    FETCHING = "fetching"
    SHRINKING = "shrinking"
    ADDING = "adding"
    READY = "ready"
    DONE = "done"
    FAILED = "failed"
    REMOVING = "removing"


# how far along each state is, for a progress bar; a failed photo keeps the
# fraction of the state it failed in
STATE_FRACTION = {
    PhotoState.QUEUED: 0.0,
    PhotoState.FETCHING: 0.4,
    PhotoState.SHRINKING: 0.8,
    PhotoState.ADDING: 0.9,
    PhotoState.READY: 0.95,
    PhotoState.DONE: 1.0,
    PhotoState.REMOVING: 0.0,
}

# called with (asset id, state, fraction, reason); the reason, for the day
# page, is given with `failed` and is None otherwise
ProgressCallback = Callable[[str, PhotoState, float, Optional[str]], None]


class _Progress:
    """Reports each photo's states to an optional callback, and remembers
    them, so a failed batch can fail every photo that hadn't finished."""

    def __init__(self, callback: Optional[ProgressCallback]) -> None:
        self.callback = callback
        self.last: Dict[str, Tuple[PhotoState, float]] = {}

    def __call__(
        self, asset_id: Optional[str], state: PhotoState, reason: Optional[str] = None
    ) -> None:
        if asset_id is None:
            return
        if state is PhotoState.FAILED:
            fraction = self.last.get(asset_id, (state, 0.0))[1]
        else:
            fraction = STATE_FRACTION[state]
        # each photo's states come from one thread at a time: its worker
        # while it's prepared, then the sync's own thread
        self.last[asset_id] = (state, fraction)
        if self.callback is not None:
            self.callback(asset_id, state, fraction, reason)

    def fail_unfinished(self, reason: str) -> None:
        for asset_id, (state, _) in list(self.last.items()):
            if state not in (PhotoState.DONE, PhotoState.FAILED):
                self(asset_id, PhotoState.FAILED, reason)


def _prepare(
    photo_source: PhotoSource, photo_id: str, report: _Progress
) -> Tuple[ResolvedPhoto, ShrunkPhoto]:
    """Look a photo up, fetch it and shrink it. Runs on a worker thread, so
    it touches neither the database session nor Joplin."""
    report(photo_id, PhotoState.FETCHING)
    resolved = photo_source.resolve(photo_id)
    data = resolved.fetch()
    report(photo_id, PhotoState.SHRINKING)
    return resolved, shrink_photo(data)


def _failure_reason(e: Exception) -> str:
    """Why a photo couldn't be prepared, in words for the day page."""
    if isinstance(e, MediaNotReady):
        return "Immich hasn't made its preview yet"
    if isinstance(e, AssetNotFound):
        return "Immich doesn't have it"
    return str(e) or type(e).__name__


def _prepare_all(
    photo_source: PhotoSource, photo_ids: List[str], report: _Progress
) -> Dict[str, Union[Tuple[ResolvedPhoto, ShrunkPhoto], Exception]]:
    """`_prepare` each photo on a pool of `PREPARE_WORKERS` threads, giving
    each photo id its result or the exception that stopped it. Results are
    keyed by id, so the order they finish in doesn't matter."""
    if not photo_ids:
        return {}
    outcomes: Dict[str, Union[Tuple[ResolvedPhoto, ShrunkPhoto], Exception]] = {}
    with ThreadPoolExecutor(
        max_workers=min(PREPARE_WORKERS, len(photo_ids)), thread_name_prefix="prepare"
    ) as pool:
        futures = {
            pool.submit(_prepare, photo_source, pid, report): pid for pid in photo_ids
        }
        for future in as_completed(futures):
            photo_id = futures[future]
            try:
                outcomes[photo_id] = future.result()
            except Exception as e:
                # an Immich error explains itself; anything else may be a bug
                logger.warning(
                    f"couldn't prepare photo {photo_id}: {e!r}",
                    exc_info=not isinstance(e, ImmichError),
                )
                outcomes[photo_id] = e
    return outcomes


def sync_note_images(
    session: Session,
    joplin: JoplinPort,
    photo_source: PhotoSource,
    note_id: str,
    desired_ids: List[str],
    diary_date: Optional[date] = None,
    keep_existing: bool = False,
    progress: Optional[ProgressCallback] = None,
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
      already in the note keep their order. A photo another note already
      shows gets that note's resource, and its row is left as it is.
    - Images in the note but not in desired_ids are removed from the section.
      Their Joplin resources are kept (see ADR 0003), so adding one back reuses
      the resource. iPhone and Library rows are deleted from the database;
      upload rows are kept (with joplin_resource_id nulled) so they remain available
      for re-selection via their diary_date. A row another note still shows
      is left as it is.
    - Resource ids in the note with no MyDiaryImage row (e.g. from the removed Google
      Photos integration) are preserved in place and never touched, and so
      are rows without an `immich_asset_id`, which the remap hasn't reached.

    With `keep_existing`, desired_ids are added to the photos the note
    already shows, and nothing is removed.

    The write goes through `DiaryNote.edit()`, whose mirror refresh rebuilds
    the note's image links from the section it wrote.

    The photos to add are prepared (looked up, fetched and shrunk) on
    `PREPARE_WORKERS` threads; Joplin and the database are only touched from
    the calling thread. A photo that fails to prepare is left out and listed
    in the result's `failed` with a reason, and the rest are written. A
    failure after that, the note write's included, raises, and the edit
    rolls the rows back.

    `progress`, if given, is called with each photo's states (`PhotoState`)
    as they happen, from the worker threads as well as the calling one, and
    with a reason for each `failed`. On a raise, every photo reported so far
    and not yet `done` or `failed` is reported `failed`, with the error as
    its reason.
    """
    report = _Progress(progress)
    try:
        return _sync(session, joplin, photo_source, note_id, desired_ids, diary_date, keep_existing, report)
    except BaseException as e:
        report.fail_unfinished(str(e) or type(e).__name__)
        raise


def _sync(
    session: Session,
    joplin: JoplinPort,
    photo_source: PhotoSource,
    note_id: str,
    desired_ids: List[str],
    diary_date: Optional[date],
    keep_existing: bool,
    report: _Progress,
) -> dict:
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
        # a row without an asset id (one the remap hasn't reached) can't be
        # desired, so like an unknown ref it stays where it is
        to_remove = {
            rid: img
            for rid, img in id_to_image.items()
            if img is not None
            and not keep_existing
            and img.immich_asset_id
            and img.immich_asset_id not in desired
        }
        if not to_add and not to_remove:
            return {
                "note_id": note_id,
                "added": [],
                "removed": [],
                "failed": [],
                "resource_ids": current_ids,
            }

        for photo_id in to_add:
            report(photo_id, PhotoState.QUEUED)
        for img in to_remove.values():
            report(img.immich_asset_id, PhotoState.REMOVING)

        added_images: List[MyDiaryImage] = []
        failed: List[dict] = []
        new_resource_ids: List[str] = []
        new_photos: List[ResolvedPhoto] = []
        prepared = _prepare_all(photo_source, to_add, report)
        for photo_id in to_add:
            outcome = prepared[photo_id]
            if isinstance(outcome, Exception):
                reason = _failure_reason(outcome)
                report(photo_id, PhotoState.FAILED, reason)
                failed.append({"asset_id": photo_id, "reason": reason})
                continue
            resolved, photo = outcome
            new_photos.append(resolved)
            report(photo_id, PhotoState.ADDING)
            # reuse an existing row for this asset if one exists (e.g. a
            # previously removed upload being re-selected, or a photo another
            # day shows) instead of inserting a duplicate
            existing_row = session.exec(
                select(MyDiaryImage).where(MyDiaryImage.immich_asset_id == resolved.id)
            ).first()
            if existing_row is not None and _shown_elsewhere(existing_row, note_id):
                # one row holds one resource id, so this note shows the other
                # note's resource; a fresh one would have a different id
                # whenever its bytes differ, and orphan the other note's ref
                resource_id = existing_row.joplin_resource_id
                added_images.append(existing_row)
                new_resource_ids.append(resource_id)
                report(photo_id, PhotoState.READY)
                continue
            resource_id = edit.add_resource(photo.data, title=resolved.name)
            new_image = photo.image_row(
                resource_id,
                asset_id=resolved.id,
                kind=resolved.kind,
                name=resolved.name,
                created_at=resolved.capture_time,
            )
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
            report(photo_id, PhotoState.READY)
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
            if _shown_elsewhere(img, note_id):
                # another day shows the same photo; deleting the row or
                # clearing its resource id would turn its ref there into an
                # unknown one
                continue
            if _is_upload(img):
                img.joplin_resource_id = None
                session.add(img)
                continue
            # its links go first, as they can't outlive the row
            for link in img.note_links:
                session.delete(link)
            session.delete(img)
        logger.info(f"updating note: {edit.note.title}")

    # the edit has written the note and committed the rows
    for img in added_images + list(to_remove.values()):
        report(img.immich_asset_id, PhotoState.DONE)
    return {
        "note_id": note_id,
        "added": [img.immich_asset_id for img in added_images],
        "removed": [img.immich_asset_id for img in to_remove.values()],
        "failed": failed,
        "resource_ids": final_refs,
    }
