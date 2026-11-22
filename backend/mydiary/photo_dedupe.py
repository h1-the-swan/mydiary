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
from datetime import datetime, timedelta
from pathlib import PurePosixPath
from typing import Optional, Tuple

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
