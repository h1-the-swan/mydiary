# -*- coding: utf-8 -*-
"""The side-by-side phone run's check: did the Immich app back up every photo
the Nextcloud app did?

For each day, the Nextcloud app's photos are the files in Nextcloud's
phone-upload folder. Each is looked up, by path, among the assets of Immich's
phone-archive external library, which indexes that folder, and matched to the
assets the Immich app uploaded by `same_photo` (photo_dedupe.py). Capture
times come from Immich on both sides, because a Nextcloud filename's time can
be off by the phone's time-zone changes. A file the library hasn't indexed
(its filesystem watch can lag, and after the archive move the folder Nextcloud
recreates isn't in the library at all) is matched by its filename's camera
number and time instead, within the same leeway as `same_photo`'s looser rule.

`scripts/compare_phone_backup.py` runs it for a date range.
"""

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import PurePosixPath
from typing import Dict, Iterable, List, Mapping, Optional, Tuple

import pendulum

from .immich_port import PhotoAsset
from .immich_remap import archive_container_path
from .photo_dedupe import LOOSE_WINDOW, img_number, same_photo


@dataclass
class DayReport:
    """One day of the comparison. The lists hold filenames."""

    day: date
    nextcloud: int  # images in Nextcloud's phone-upload folder
    # in Nextcloud, but not indexed by Immich's archive library, so matched by
    # filename instead (and also counted below)
    not_indexed: List[str] = field(default_factory=list)
    # in Nextcloud, with no matching Immich app upload
    missing: List[str] = field(default_factory=list)
    # uploaded by the Immich app, with no matching archive file
    immich_only: List[str] = field(default_factory=list)
    # without a camera image number or a Capture Time, so they can't be matched
    no_key: List[str] = field(default_factory=list)


def capture_window(first: date, last: date) -> Tuple[datetime, datetime]:
    """The capture instants to ask Immich for, so that every photo taken on
    those days in local time is included, whatever the time zone (UTC-12 to
    UTC+14)."""
    start = pendulum.datetime(first.year, first.month, first.day, tz="UTC").subtract(hours=14)
    end = pendulum.datetime(last.year, last.month, last.day, tz="UTC").end_of("day").add(hours=12)
    return start, end


def compare(nextcloud_paths: Mapping[date, List[str]], assets: Iterable[PhotoAsset]) -> List[DayReport]:
    """`nextcloud_paths`: each day's files in the phone-upload folder, as the
    Nextcloud listing gives them. `assets`: Immich's images around those days,
    from both the archive library and the Immich app's uploads."""
    assets = list(assets)
    archive = [a for a in assets if a.library_id is not None]
    uploads = [a for a in assets if a.library_id is None]
    archive_by_path = {a.original_path: a for a in archive}
    archive_by_number = _by_number(archive)
    uploads_by_number = _by_number(uploads)

    # each day's files, as the archive library's asset or, if it hasn't indexed
    # the file, just the filename
    resolved = {
        day: [archive_by_path.get(archive_container_path(p)) or PurePosixPath(archive_container_path(p)).name for p in paths]
        for day, paths in nextcloud_paths.items()
    }
    unindexed_by_number: Dict[str, List[str]] = defaultdict(list)
    for files in resolved.values():
        for f in files:
            if isinstance(f, str) and img_number(f) is not None:
                unindexed_by_number[img_number(f)].append(f)

    def has_match_in(asset: PhotoAsset, others: Dict[str, List[PhotoAsset]]) -> bool:
        return any(_same_photo_or_name(asset, o) for o in others.get(img_number(asset.original_filename), []))

    def has_name_match(upload: PhotoAsset) -> bool:
        return any(_name_matches(n, upload) for n in unindexed_by_number.get(img_number(upload.original_filename), []))

    reports = []
    for day, files in sorted(resolved.items()):
        report = DayReport(day=day, nextcloud=len(files))
        for upload in uploads:
            if _capture_day(upload) != day:
                continue
            if not _matchable(upload):
                report.no_key.append(upload.original_filename)
            elif not (has_match_in(upload, archive_by_number) or has_name_match(upload)):
                report.immich_only.append(upload.original_filename)
        for f in files:
            if isinstance(f, str):
                report.not_indexed.append(f)
                if _name_time(f) is None:
                    report.no_key.append(f)
                elif not any(_name_matches(f, u) for u in uploads_by_number.get(img_number(f), [])):
                    report.missing.append(f)
            elif not _matchable(f):
                report.no_key.append(f.original_filename)
            elif not has_match_in(f, uploads_by_number):
                report.missing.append(f.original_filename)
        reports.append(report)
    return reports


def _same_photo_or_name(a: PhotoAsset, b: PhotoAsset) -> bool:
    """`same_photo`, or failing that `_name_matches` on whichever of the two
    has an archive name. An archive copy without an EXIF date is dated by when
    Nextcloud wrote the file, which can be weeks after the photo was taken;
    the time in its name is the phone's creation time."""
    if same_photo(a, b):
        return True
    for archive, upload in ((a, b), (b, a)):
        if _name_time(archive.original_filename) is not None and _name_matches(archive.original_filename, upload):
            return True
    return False


def _name_time(filename: str) -> Optional[datetime]:
    """The capture time in an archive filename, if it has a camera number too."""
    if img_number(filename) is None:
        return None
    try:
        return datetime.strptime(PurePosixPath(filename).stem[:17], "%y-%m-%d %H-%M-%S")
    except ValueError:  # an `IMG_NNNN` name, say
        return None


def _name_matches(filename: str, upload: PhotoAsset) -> bool:
    """An unindexed archive file and an upload are the same photo if they share
    the camera number and their times are within `LOOSE_WINDOW`. The name's time
    is local wall-clock time, and can be hours off by the phone's time zone."""
    taken = upload.local_capture_time or (upload.captured_at and upload.captured_at.replace(tzinfo=None))
    return (
        taken is not None
        and img_number(filename) == img_number(upload.original_filename)
        and abs(taken - _name_time(filename)) <= LOOSE_WINDOW
    )


def _capture_day(asset: PhotoAsset) -> Optional[date]:
    """The local day it was taken, or failing that the instant's UTC day."""
    if asset.local_capture_time is not None:
        return asset.local_capture_time.date()
    return asset.captured_at.date() if asset.captured_at is not None else None


def _matchable(asset: PhotoAsset) -> bool:
    return img_number(asset.original_filename) is not None and (
        asset.local_capture_time is not None or asset.captured_at is not None
    )


def _by_number(assets: List[PhotoAsset]) -> Dict[str, List[PhotoAsset]]:
    by_number: Dict[str, List[PhotoAsset]] = defaultdict(list)
    for a in assets:
        number = img_number(a.original_filename)
        if number is not None:
            by_number[number].append(a)
    return by_number
