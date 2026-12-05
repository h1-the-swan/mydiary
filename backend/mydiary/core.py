# -*- coding: utf-8 -*-

DESCRIPTION = """core.py"""

import sys, os, time
from typing import Tuple
import requests
import json
import hashlib
from pathlib import Path
from PIL import Image, ImageOps
from io import BytesIO
import pendulum
from sqlmodel import Session, desc, select

import logging

root_logger = logging.getLogger()
logger = root_logger.getChild(__name__)

# from dotenv import load_dotenv, find_dotenv

# load_dotenv(find_dotenv())

JOPLIN_BASE_URL = os.environ.get("JOPLIN_BASE_URL") or "http://localhost:41184"
JOPLIN_AUTH_TOKEN = os.environ.get("JOPLIN_AUTH_TOKEN")


def _decode_for_thumbnail(data: bytes, size: Tuple[int, int]) -> Tuple[Image.Image, str]:
    """Decode an image, upright, at no less than twice `size` (the margin
    `Image.thumbnail` keeps by default). Returns it with its original format."""
    im = Image.open(BytesIO(data))
    format = im.format
    if format == "JPEG":
        # draft mode decodes at a reduced scale, much faster than a full decode.
        # Either axis may end up as the width after exif_transpose.
        side = 2 * max(size)
        im.draft(None, (side, side))
    # https://stackoverflow.com/questions/63947990/why-are-width-and-height-of-an-image-are-inverted-when-loading-using-pil-versus
    im = ImageOps.exif_transpose(im)
    return im, format


def _encode_thumbnail(im: Image.Image, size: Tuple[int, int], format: str) -> bytes:
    im = im.copy()
    im.thumbnail(size)
    image_bytes = BytesIO()
    im.save(image_bytes, format=format)
    return image_bytes.getvalue()


def reduce_image_size(
    data: bytes,
    size: Tuple[int, int] = (512, 512),
) -> bytes:
    im, format = _decode_for_thumbnail(data, size)
    return _encode_thumbnail(im, size, format)


def reduce_size_recurse(data, size: Tuple[int, int], bytes_threshold: int = 60000):
    """Thumbnail `data` at `size`, shrinking by 10% a pass until the result is
    at most `bytes_threshold` bytes. The image is decoded once for all passes."""
    im, format = _decode_for_thumbnail(data, size)
    while True:
        logger.debug(f"reducing image using size parameter: {size}")
        new_data = _encode_thumbnail(im, size, format)
        if len(new_data) <= bytes_threshold:
            logger.debug(f"reduced image to {len(new_data)} bytes")
            return new_data
        size = (int(size[0] * 0.9), int(size[1] * 0.9))
        logger.debug(
            f"tried to reduce image size but new image ({len(new_data)} bytes) is still over threshold ({bytes_threshold} bytes). trying again with size parameter {size}"
        )


def get_last_timezone(dt_str: str, session: Session) -> str:
    from .models import TimeZoneChange

    if dt_str == "today":
        dt_obj =  pendulum.today()
    elif dt_str == "yesterday":
        dt_obj = pendulum.yesterday()
    else:
        dt_obj = pendulum.parse(dt_str)
    z = session.exec(
        select(TimeZoneChange)
        .where(TimeZoneChange.changed_at < dt_obj.end_of("day"))
        .order_by(desc(TimeZoneChange.changed_at))
    ).first()
    if z is None:
        # take the earliest one instead
        z = session.exec(
            select(TimeZoneChange).order_by(TimeZoneChange.changed_at)
        ).first()
        return z.tz_before
    else:
        return z.tz_after

def diary_day_start(dt: str, tz: str, session: Session) -> pendulum.DateTime:
    """Resolve a day string to a timezone-aware start-of-day.

    Callers default to "infer" (the diary's timezone that day) rather than
    "local": the container runs on UTC, and the day boundary decides what goes
    on a map or into a note's Spotify and calendar sections.
    """
    if tz == "infer":
        try:
            tz = get_last_timezone(dt, session=session)
        except (AttributeError, TypeError):
            # no TimeZoneChange rows recorded yet
            logger.warning("could not infer timezone; falling back to local")
            tz = "local"
    if dt == "today":
        return pendulum.today(tz=tz)
    if dt == "yesterday":
        return pendulum.yesterday(tz=tz)
    return pendulum.parse(dt, tz=tz)


def get_hash_from_txt(txt: str) -> str:
    hash = hashlib.md5()
    hash.update(txt.encode("utf-8"))
    return hash.hexdigest()