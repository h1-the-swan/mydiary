# -*- coding: utf-8 -*-

DESCRIPTION = """Nextcloud API"""

import sys, os, time, json, re
import httpx
import requests
from requests.auth import HTTPBasicAuth
from lxml import etree
from pathlib import Path
from datetime import date, datetime
from time import sleep
import pendulum
from timeit import default_timer as timer
from typing import Any, Collection, Dict, List, Optional, Tuple, Union
from PIL import Image
from io import BytesIO

from .core import reduce_image_size, reduce_size_recurse
from .photo_source import PhotoKind, ResolvedPhoto
import logging

root_logger = logging.getLogger()
logger = root_logger.getChild(__name__)

# from dotenv import load_dotenv, find_dotenv

# load_dotenv(find_dotenv())

NEXTCLOUD_URL = os.environ.get("NEXTCLOUD_URL")
NEXTCLOUD_USERNAME = os.environ.get("NEXTCLOUD_USERNAME") or "admin"
NEXTCLOUD_PASSWORD = os.environ.get("NEXTCLOUD_PASSWORD")

UPLOADS_BASEDIR = "mydiary_uploads"


_async_client: Optional[httpx.AsyncClient] = None


def get_async_client() -> httpx.AsyncClient:
    """Shared AsyncClient for Nextcloud requests (connection reuse across requests)."""
    global _async_client
    if _async_client is None or _async_client.is_closed:
        _async_client = httpx.AsyncClient(
            auth=(NEXTCLOUD_USERNAME, NEXTCLOUD_PASSWORD or ""),
            timeout=30,
            limits=httpx.Limits(max_connections=10, max_keepalive_connections=5),
        )
    return _async_client


async def close_async_client() -> None:
    global _async_client
    if _async_client is not None and not _async_client.is_closed:
        await _async_client.aclose()
    _async_client = None


class MyDiaryNextcloud:
    def __init__(self, url=NEXTCLOUD_URL) -> None:
        self.url = url
        self.auth = HTTPBasicAuth(NEXTCLOUD_USERNAME, NEXTCLOUD_PASSWORD)

    def get_image_thumbnail_url(self, path_to_file: str, w=512, h=512) -> str:
        # will automatically scale aspect ratio (because of the query param a=1)
        return f"{self.url}/index.php/core/preview.png?file={path_to_file}&x={h}pxW&y={w}pxH&a=1&mode=cover&forceIcon=0"

    def get_image_thumbnail_dimensions(self, path_to_file: str) -> Tuple:
        url = self.get_image_thumbnail_url(path_to_file)
        r = requests.get(url, auth=self.auth)
        r.raise_for_status()
        im = Image.open(BytesIO(r.content))
        return im.size

    def get_image_thumbnail(self, path_to_file: str, w=512, h=512) -> bytes:
        url = self.get_image_thumbnail_url(path_to_file, w, h)
        r = requests.get(url, auth=self.auth)
        r.raise_for_status()
        # im = Image.open(BytesIO(r.content))
        # TODO: separate method to download image and get width and height, and save image bytes to cache
        return r.content

    async def aget_image_thumbnail(self, path_to_file: str, w=512, h=512) -> bytes:
        url = self.get_image_thumbnail_url(path_to_file, w, h)
        r = await get_async_client().get(url)
        r.raise_for_status()
        return r.content

    def get_image(self, path_to_file: str) -> bytes:
        url = f"{self.url}/remote.php/dav/files/{NEXTCLOUD_USERNAME}/{path_to_file}"
        r = requests.get(url, auth=self.auth)
        r.raise_for_status()
        return r.content

    def _dav_url(self, path_to_file: str) -> str:
        return f"{self.url}/remote.php/dav/files/{NEXTCLOUD_USERNAME}/{path_to_file}"

    def upload_file(self, path_to_file: str, data: bytes) -> None:
        """PUT a file at the given (percent-encoded) path. Parent dirs must exist."""
        r = requests.put(self._dav_url(path_to_file), data=data, auth=self.auth)
        r.raise_for_status()

    def mkdirs(self, dirpath: str) -> None:
        """MKCOL each segment of dirpath; existing directories are fine."""
        segments = [s for s in dirpath.split("/") if s]
        path = ""
        for segment in segments:
            path = f"{path}{segment}/"
            r = requests.request(method="MKCOL", url=self._dav_url(path), auth=self.auth)
            # 405 Method Not Allowed = collection already exists
            if r.status_code != 405:
                r.raise_for_status()

    def file_exists(self, path_to_file: str) -> bool:
        r = requests.request(
            method="PROPFIND",
            url=self._dav_url(path_to_file),
            auth=self.auth,
            headers={"Depth": "0"},
        )
        if r.status_code == 404:
            return False
        r.raise_for_status()
        return True

    def delete_file(self, path_to_file: str) -> None:
        r = requests.delete(self._dav_url(path_to_file), auth=self.auth)
        r.raise_for_status()

    def parse_datetime_from_filepath(
        self, filepath: str, tz: str = "local"
    ) -> pendulum.DateTime:
        filepath = requests.utils.unquote(filepath)
        name = Path(filepath).stem
        # name will look like: "22-06-11 17-50-16 4704" -- capture time, then the
        # camera counter, which lands in the fractional seconds (4704 -> .470400).
        # The suffix isn't always a 4-digit counter: "23-12-10 11-38-04 zed_", and
        # a batch saved within one second came through as "26-09-06 15-01-25 45".
        # Only the timestamp is required; a short counter is zero-padded and any
        # other suffix contributes nothing.
        m = re.fullmatch(r"(\d{2}-\d{2}-\d{2} \d{2}-\d{2}-\d{2})(?: (.+))?", name)
        if m is None:
            raise ValueError(f"not a Nextcloud auto-upload filename: {name!r}")
        timestamp, suffix = m.groups()
        counter = suffix.zfill(4) if suffix and re.fullmatch(r"\d{1,4}", suffix) else "0000"
        return pendulum.from_format(
            f"{timestamp} {counter}", "YY-MM-DD HH-mm-ss SSSS", tz=tz
        )

    def get_mimetype_type(self, xml_item) -> str:
        mimetype = xml_item.find(".//{DAV:}getcontenttype")
        if mimetype is not None:
            mimetype_split = mimetype.text.split("/")
            if mimetype_split:
                return mimetype_split[0]
        return ""

    def yield_filepaths_for_day(
        self, dt: datetime, basedir="H1phone_sync", mimetype_type="image"
    ):
        url = f"{self.url}/remote.php/dav/files/{NEXTCLOUD_USERNAME}/{basedir}/{dt.year}/{dt.month:02d}/"
        r = requests.request(method="PROPFIND", url=url, auth=self.auth)
        if r.status_code == 404:
            # the month's folder only appears once its first photo syncs
            return
        r.raise_for_status()
        root = etree.fromstring(r.text)
        items = root.findall(".//{DAV:}response")
        for item in items:
            this_mimetype_type = self.get_mimetype_type(item)
            if this_mimetype_type == mimetype_type:
                filepath = item.find("{DAV:}href").text
                filepath = filepath.split("/")[-4:]
                filepath = "/".join(filepath)
                try:
                    this_dt = self.parse_datetime_from_filepath(filepath)
                except ValueError:
                    # the listing covers the whole month, so one oddly named file
                    # must not take down every day in it
                    logger.warning("skipping unparseable Nextcloud filename: %s", filepath)
                    continue
                if this_dt.is_same_day(dt):
                    yield filepath

    def get_filepaths_for_day(
        self, dt: datetime, basedir="H1phone_sync", mimetype_type="image"
    ) -> List[str]:
        """The day's photo paths, oldest first (the PROPFIND order is arbitrary)."""
        return sorted(
            self.yield_filepaths_for_day(
                dt=dt, basedir=basedir, mimetype_type=mimetype_type
            ),
            key=self.parse_datetime_from_filepath,
        )


class NextcloudPhotoSource:
    """A `PhotoSource` whose photo ids are percent-encoded Nextcloud paths.

    The kind comes from the path's top folder, the name from its filename, and
    an iPhone photo's Capture Time from its filename too."""

    def __init__(self, nextcloud: MyDiaryNextcloud) -> None:
        self.nextcloud = nextcloud

    def resolve(self, photo_id: str) -> ResolvedPhoto:
        is_upload = photo_id.startswith(f"{UPLOADS_BASEDIR}/")
        taken = None
        if not is_upload:
            try:
                taken = self.nextcloud.parse_datetime_from_filepath(photo_id)
            except Exception:
                pass
        return ResolvedPhoto(
            id=photo_id,
            name=Path(requests.utils.unquote(photo_id)).stem,
            capture_time=taken,
            kind=PhotoKind.UPLOAD if is_upload else PhotoKind.IPHONE,
            fetch=lambda: self.nextcloud.get_image(photo_id),
        )
