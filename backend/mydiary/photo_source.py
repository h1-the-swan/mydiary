# -*- coding: utf-8 -*-
"""Where the photos put in a diary note come from.

`sync_note_images` (image_sync.py) works on photo ids and asks a `PhotoSource`
what each one is: its name, when it was taken, its kind, and how to fetch its
bytes. `NextcloudPhotoSource` (nextcloud_connector.py) implements it over
Nextcloud paths. Tests use `FakePhotoSource` (tests/test_image_sync.py).
"""

from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from typing import Callable, Optional, Protocol, runtime_checkable


class PhotoKind(str, Enum):
    IPHONE = "iphone"
    UPLOAD = "upload"
    LIBRARY = "library"  # any other image in Immich; mydiary only references it


@dataclass(frozen=True)
class ResolvedPhoto:
    """A photo id, with what the note-writing pipeline needs to know about it."""

    id: str
    name: str
    capture_time: Optional[datetime]  # local wall-clock time; None if unknown, and for an Upload
    kind: PhotoKind
    # fetches the bytes to shrink; called only for photos being added
    fetch: Callable[[], bytes] = field(compare=False, repr=False)


@runtime_checkable
class PhotoSource(Protocol):
    def resolve(self, photo_id: str) -> ResolvedPhoto:
        """What `photo_id` is, without fetching its bytes."""
        ...
