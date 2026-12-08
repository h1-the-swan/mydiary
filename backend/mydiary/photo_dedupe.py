# -*- coding: utf-8 -*-
"""When two Immich assets are the same photo.

While the phone backs up through both the Nextcloud app and the Immich app,
most photos reach Immich twice: as a JPEG in the phone-archive external
library, named `YY-MM-DD HH-MM-SS NNNN.jpg`, and as the HEIC original the
Immich app uploads, named `IMG_NNNN.HEIC`. The two share their Capture Time
(Immich's `localDateTime`, read from EXIF) and their camera image number. The
counter alone isn't enough, because it wraps at 9999.
"""

import re
from collections import defaultdict
from datetime import datetime, timedelta
from pathlib import PurePosixPath
from typing import AbstractSet, Dict, List, Optional, Sequence, Tuple

from .immich_port import PhotoAsset

DedupeKey = Tuple[datetime, str]

# long enough for a file Nextcloud uploaded days late, far short of the
# counter wrapping
LOOSE_WINDOW = timedelta(days=7)

# Apple's counter is always exactly four digits; shorter or longer numbers
# belong to saved or downloaded files
_ARCHIVE_NAME = re.compile(r"\d{2}-\d{2}-\d{2} \d{2}-\d{2}-\d{2} (\d{4})")
# `IMG_E0007` is iOS's name for an edited `IMG_0007`
_PHONE_NAME = re.compile(r"IMG_E?(\d{4})", re.IGNORECASE)


def img_number(filename: str) -> Optional[str]:
    """The camera image number in an archive name or an `IMG_NNNN` name."""
    stem = PurePosixPath(filename).stem
    m = _ARCHIVE_NAME.fullmatch(stem) or _PHONE_NAME.fullmatch(stem)
    return m[1] if m else None


def camera_roll_name(filename: str) -> bool:
    """Whether a file has the name an iPhone's camera roll gives it
    (`IMG_NNNN`, or `IMG_ENNNN` for an edit), as the Immich app uploads it."""
    return _PHONE_NAME.fullmatch(PurePosixPath(filename).stem) is not None


def same_photo(a: PhotoAsset, b: PhotoAsset) -> bool:
    """The dedupe key, or failing that the same camera image number with
    capture instants within `LOOSE_WINDOW` of each other.

    The looser rule is for images without an EXIF date, such as saved images
    and screenshots. Immich then dates the archive copy by when Nextcloud wrote
    the file, and the Immich app's upload by the phone's creation time read as
    UTC, so their Capture Times differ by hours. The counter only repeats after
    9,999 photos, which takes far longer than the window."""
    key = dedupe_key(a)
    if key is not None and key == dedupe_key(b):
        return True
    number = img_number(a.original_filename)
    return (
        number is not None
        and number == img_number(b.original_filename)
        and a.captured_at is not None
        and b.captured_at is not None
        and abs(a.captured_at - b.captured_at) <= LOOSE_WINDOW
    )


def dedupe_key(asset: PhotoAsset) -> Optional[DedupeKey]:
    """Capture Time to the second, and the camera image number. None when
    either is missing: such an asset can't be matched to another."""
    number = img_number(asset.original_filename)
    if number is None or asset.local_capture_time is None:
        return None
    return asset.local_capture_time.replace(microsecond=0), number


def dedupe(assets: Sequence[PhotoAsset], in_note: AbstractSet[str]) -> List[PhotoAsset]:
    """One asset for each photo among `assets`, in the order each photo first
    appears. Copies of one photo are an external library's file (the phone
    archive) and a direct upload (the phone's), with `same_photo` true of
    them; two direct uploads are never one photo, which keeps an AirDropped
    photo apart from one of the diarist's that shares its number. Of the copies of one photo, the one a note references (its id is
    in `in_note`) wins; otherwise the one in the phone's upload library (a
    direct upload rather than an external library's file)."""
    photos: List[List[PhotoAsset]] = []
    # same_photo needs equal image numbers, so only compare within a number
    by_number: Dict[str, List[List[PhotoAsset]]] = defaultdict(list)
    for asset in assets:
        number = img_number(asset.original_filename)
        copies = None
        if number is not None:
            copies = next(
                (p for p in by_number[number] if any(_copies(asset, c) for c in p)), None
            )
        if copies is None:
            copies = []
            photos.append(copies)
            if number is not None:
                by_number[number].append(copies)
        copies.append(asset)
    return [
        min(copies, key=lambda a: (a.id not in in_note, a.library_id is not None))
        for copies in photos
    ]


def _copies(a: PhotoAsset, b: PhotoAsset) -> bool:
    return (a.library_id is None) != (b.library_id is None) and same_photo(a, b)
