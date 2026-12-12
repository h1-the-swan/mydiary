import functools
import os
from datetime import datetime, date
import requests
import io
import json
import re
import secrets
import threading
import pendulum
from typing import Any, Callable, ContextManager, Dict, List, Literal, Optional, Set, Tuple, Union
from pathlib import Path
from urllib.parse import urlsplit
from fastapi import (
    Depends,
    FastAPI,
    File,
    Form,
    Header,
    HTTPException,
    Query,
    Request,
    UploadFile,
)
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response, StreamingResponse
from fastapi import BackgroundTasks, Body
from dataclasses import asdict
import pydantic
from contextlib import asynccontextmanager, contextmanager
from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger
from sqlalchemy import desc, all_, String, cast, or_
from sqlalchemy.sql.functions import count
from sqlalchemy.orm import make_transient_to_detached
from sqlmodel import Field, SQLModel
import spotipy
from spotipy.oauth2 import SpotifyOauthError

from mydiary.joplin_connector import MyDiaryJoplin
from .diary_note import (
    DiaryNote,
    NoteClobbered,
    WordsConflict,
    image_resource_ids_of,
    readable_body,
    refresh_note_mirror,
    sync_changed_notes,
    sync_one_day,
    words_of,
)
from .joplin_port import HttpJoplin, JoplinPort
from .photo_jobs import JobAlreadyRunning, PhotoJob, PhotoJobRegistry
from .db import Session, engine, select, func, get_db_status
from .hashtags import slugify_tag, tag_key
from .tags import (
    ENTITY_KINDS,
    SOURCE_NOTE,
    UnknownTargetType,
    delete_tag,
    kind_for,
    namespace_label,
    namespaces,
    resolve_tag,
    set_target_tags,
    tag_by_key,
    tag_link_counts,
    tag_targets,
    tags_for_target,
    tags_for_targets,
)
from .models import (
    Recipe,
    RecipeBase,
    RecipeEventBase,
    SpotifyTrack,
    SpotifyTrackBase,
    SpotifyTrackHistoryBase,
    SpotifyTrackHistory,
    PerformSongBase,
    PerformSong,
    DogBase,
    Dog,
    GoogleCalendarEvent,
    PocketStatusEnum,
    SpotifyTrackHistoryFrozen,
    Tag,
    TagBase,
    TagLink,
    PocketArticle,
    PocketArticleBase,
    PocketArticleUpdate,
    JoplinNoteImageLink,
    JoplinNote,
    MyDiaryImageBase,
    MyDiaryImage,
    TimeZoneChange,
    SpellingBeeMiss,
    SpellingBeeMissBase,
    SpellingBeePuzzle,
    SpellingBeePuzzleBase,
    SpellingBeeDefinition,
    SpellingBeeDefinitionBase,
    SongArrangementBase,
    SongArrangement,
    PracticeRunBase,
    PracticeRun,
)
from .immich_port import (
    AssetId,
    AssetNotFound,
    HttpImmich,
    ImmichError,
    ImmichPort,
    MediaNotReady,
    PermissionDenied,
    immich_from_env,
)
from .photo_source import PhotoKind
from . import spelling_bee
from . import songs
from . import lrclib_connector
from .dictionary_connector import fetch_definition
from .spotify_connector import (
    MyDiarySpotify,
    SpotifyTrackNotFound,
    SpotifyUnavailable,
    TrackSummary,
    normalize_spotify_id,
)
from .pocket_connector import MyDiaryPocket
from .core import diary_day_start as _diary_day, get_last_timezone
from .source_sync import GOOGLE_CALENDAR, SourceSyncFailed, sync_sources
from .gcal_refresh import (
    CalendarSource,
    CalendarUnavailable,
    GcalSectionChanged,
    NoDiaryNote,
    SectionUnreadable,
    apply_gcal_refresh,
    preview_gcal_refresh,
)

# a route default, so it has to be resolved at import time rather than lazily
# like the rest of the owntracks imports. owntracks_track is pure and cheap.
from .owntracks_track import AREA_SPLIT_M
from .mydiary_day import MyDiaryDay
import uvicorn

import logging

root_logger = logging.getLogger("uvicorn")
logger = root_logger.getChild(__name__)


class GoogleCalendarEventRead(GoogleCalendarEvent):
    pass


class TagRead(TagBase):
    id: int
    key: str
    created_at: datetime
    # how many things carry the tag; None where a route did not count
    num_links: Optional[int] = None


class TargetTagRead(TagRead):
    # how the tag got onto this target: "note", "manual" or "pocket"
    source: str


class TagUpdate(SQLModel):
    name: Optional[str] = None
    namespace: Optional[str] = None
    slug: Optional[str] = None


class ResolvedRefRead(SQLModel):
    kind: str
    id: str
    label: str
    frontend_route: Optional[str] = None


class TargetRefRead(SQLModel):
    kind: str
    id: str
    label: str
    source: str
    frontend_route: Optional[str] = None


class TagDetailRead(TagRead):
    resolved: Optional[ResolvedRefRead] = None
    targets: List[TargetRefRead] = []


class TagNamespaceRead(SQLModel):
    namespace: str
    label: str
    plural: str
    resolvable: bool
    num_tags: int


class TagSyncResult(SQLModel):
    notes_checked: int = 0
    notes_synced: int = 0
    tags_added: int = 0
    tags_removed: int = 0
    # True when the all-notes sync was handed to a background task; poll
    # GET /tags/sync/status for the outcome
    started: bool = False
    run_id: Optional[int] = None


class TagSyncStatus(SQLModel):
    running: bool = False
    # counts background runs since the process started
    run_id: int = 0
    started_at: Optional[datetime] = None
    finished_at: Optional[datetime] = None
    last: Optional[TagSyncResult] = None
    error: Optional[str] = None


class PocketArticleRead(PocketArticleBase):
    tags: List[TagRead] = []


class SpotifyTrackHistoryCreate(SpotifyTrackHistoryBase):
    pass


class SpotifyTrackHistoryRead(SpotifyTrackHistoryBase):
    id: int
    track: SpotifyTrackBase


class PerformSongRead(PerformSongBase):
    id: int


class PerformSongCreate(PerformSongBase):
    pass


class TrackSummaryRead(TrackSummary):
    # the lowest-id PerformSong whose Reference Recording is this track, if any
    used_by_perform_song_id: Optional[int] = None


class PerformSongUpdate(SQLModel):
    name: Optional[str] = None
    artist_name: Optional[str] = None
    learned: Optional[bool] = None
    spotify_id: Optional[str] = None
    notes: Optional[str] = None
    perform_url: Optional[str] = None
    added_date: Optional[date] = None
    key: Optional[str] = None
    capo: Optional[int] = None
    lyrics: Optional[str] = None
    learned_date: Optional[date] = None


class SongArrangementRead(SongArrangementBase):
    id: int
    created_at: datetime
    updated_at: datetime


class SongArrangementCreate(SQLModel):
    instrument: str
    key: Optional[str] = None
    capo: Optional[int] = None
    sheet: str = ""
    source: str = "manual"


class SongArrangementUpdate(SQLModel):
    # instrument is fixed once created: a ukulele copy is a new arrangement
    key: Optional[str] = None
    capo: Optional[int] = None
    sheet: Optional[str] = None
    source: Optional[str] = None


class PracticeRunSectionIn(SQLModel):
    section_key: str
    stumbled: bool = False


class PracticeRunCreate(SQLModel):
    perform_song_id: int
    arrangement_id: Optional[int] = None  # none for practice away from the instrument
    practiced_at: Optional[datetime] = None  # defaults to now
    note: Optional[str] = None
    sections: List[PracticeRunSectionIn]


class PracticeRunSectionRead(SQLModel):
    section_key: str
    stumbled: bool


class PracticeRunRead(PracticeRunBase):
    id: int
    sections: List[PracticeRunSectionRead]


class SectionLevelRead(SQLModel):
    section_key: str
    level: str
    clean_streak: int
    num_runs: int
    last_practiced_at: Optional[datetime] = None
    overridden: bool


class SectionLevelOverrideIn(SQLModel):
    section_key: str
    level: str


class SectionRename(SQLModel):
    from_key: str
    to_key: str


class SectionRenameResult(SQLModel):
    moved: int


class LearningSongRead(SQLModel):
    song: PerformSongRead
    instruments: List[str]
    # the sheet whose section order the queue card shows: guitar's if there is one
    sheet: Optional[str] = None
    levels: List[SectionLevelRead]
    last_practiced_at: Optional[datetime] = None


class LrclibLyricsRead(SQLModel):
    track_name: str
    artist_name: str
    duration: Optional[float] = None
    plain_lyrics: str


class MyDiaryImageRead(MyDiaryImageBase):
    id: int


class IPhoneCaptureRead(SQLModel):
    """One diary photo, identified the way the iPhone Photos library sees it.

    Consumed by the "Diary -> Photos Album" Shortcut, not by the frontend.
    See docs/image-workflow.md, "iPhone Photos album".
    """

    # Naive local wall-clock capture time, seconds precision, NO offset and NO
    # microseconds -- e.g. "2026-07-28T09:56:03". This exact string is what the
    # Shortcut matches against, so the format is a contract, not a detail:
    #
    #   Shortcuts `Format Date` (ISO 8601)  ->  "2026-07-28T09:56:03-04:00"
    #   this field                          ->  "2026-07-28T09:56:03"
    #
    # and the Shortcut tests `contains`. Appending an offset, converting to
    # UTC, or leaving the microseconds on (they hold the camera counter, see
    # below) would each break every match.
    capture_local: str
    # The camera's 4-digit counter from the original filename, e.g. "4230"
    # from "26-07-15 18-33-23 4230" or IMG_4230. A hint for debugging only --
    # it is not monotonic and not unique across sources -- and None when the
    # filename holds no counter.
    img_number: Optional[str] = None
    asset_id: str


class DogRead(DogBase):
    id: int


class DogCreate(DogBase):
    pass


class DogUpdate(SQLModel):
    name: Optional[str] = None
    how_met: Optional[str] = None
    when_met: Optional[datetime] = None
    owners: Optional[str] = None
    # images: List[MyDiaryImage] = []
    estimated_bday: Optional[datetime] = None
    notes: Optional[str] = None


class RecipeRead(RecipeBase):
    id: int


class RecipeCreate(RecipeBase):
    pass


class RecipeUpdate(SQLModel):
    name: Optional[str] = None
    upvotes: Optional[int] = None
    notes: Optional[str] = None


class RecipeEventRead(RecipeEventBase):
    id: int


class RecipeEventCreate(RecipeEventBase):
    pass


class RecipeEventUpdate(SQLModel):
    timestamp: Optional[int] = None
    notes: Optional[str] = None
    recipe_id: Optional[int] = None


class SpellingBeeMissRead(SpellingBeeMissBase):
    id: int
    # derived, not stored: a puzzle has exactly seven letters, so any valid
    # word with seven distinct ones is necessarily a pangram
    is_pangram: bool


class SpellingBeeMissUpdate(SQLModel):
    puzzle_date: Optional[date] = None
    word: Optional[str] = None


class SpellingBeeMissBulkCreate(SQLModel):
    # you miss a handful of words per puzzle, so entry is bulk by default
    puzzle_date: date
    words: List[str]
    center_letter: Optional[str] = None
    outer_letters: Optional[str] = None


class SpellingBeeMissBulkResult(SQLModel):
    # these are always sent, so they're required -- an optional list would make
    # every caller in the frontend guard against an undefined that never comes
    puzzle_date: date
    created: List[SpellingBeeMissRead]
    skipped: List[str]  # already recorded for this date
    invalid: List[str]  # too short to be a Bee answer


class SpellingBeeAddPreview(SQLModel):
    """What would happen if these words were added to this date.

    The entry form asks for this before writing, so it can warn about a date
    that already has words and refuse a set that can't be one puzzle.
    """

    puzzle_date: date
    existing_words: List[str]  # already recorded for this date
    new_words: List[str]  # would be added
    duplicate_words: List[str]  # already recorded, would be skipped
    invalid_words: List[str]  # too short to be a Bee answer
    conflict: bool  # existing + new can't be one puzzle
    problems: List[str]
    combined_letters: List[str]
    center_candidates: List[str]
    groups: List[List[str]]  # words split into the puzzles they look like
    # per valid word: how many *other* dates it is already a miss on
    missed_on_other_dates: Dict[str, int]
    # the most dates any one word has been a miss on, across every date
    max_times_missed: int


class SpellingBeePuzzleRead(SpellingBeePuzzleBase):
    puzzle_date: date


class SpellingBeePuzzleUpsert(SQLModel):
    center_letter: str
    outer_letters: str


class SpellingBeeDefinitionRead(SpellingBeeDefinitionBase):
    word: str


class SpellingBeeWordMiss(SQLModel):
    # one occurrence behind a rolled-up word. carries the id so a single day
    # can be removed without deleting the whole word's history.
    id: int
    puzzle_date: date


class SpellingBeeWordRead(SQLModel):
    # one row per distinct word, rolled up across every day you missed it
    word: str
    times_missed: int
    first_missed: date
    last_missed: date
    misses: List[SpellingBeeWordMiss]
    is_pangram: bool
    definition: Optional[str] = None
    part_of_speech: Optional[str] = None


class SpellingBeeHiveRead(SQLModel):
    puzzle_date: date
    center_letter: str
    outer_letters: List[str]
    exact: bool  # False == letters worked out from the words, not recorded
    words: List[str]
    pangrams: List[str]
    warnings: List[str]


def get_session():
    with Session(engine) as session:
        yield session


def parse_dt(dt: str, tz: str = "local") -> pendulum.DateTime:
    """The `dt` path/query idiom shared by the Joplin routes."""
    if dt == "today":
        return pendulum.today(tz=tz)
    if dt == "yesterday":
        return pendulum.yesterday(tz=tz)
    return pendulum.parse(dt, tz=tz)


_UTC_OFFSET = re.compile(r"([+-])(\d{2}):?(\d{2})?")


def parse_phone_zone(offset: str) -> Union[pendulum.FixedTimezone, pendulum.Timezone]:
    """The phone's timezone as the Shortcut sends it: a UTC offset (`+09:00`,
    `-0400`, `+05`, `Z`) or an IANA name (`Europe/Paris`).

    A name is better: Shortcuts renders each photo's date with the zone's DST
    rules for that date, which a fixed offset gets wrong for photos from
    before a DST switch. A leading space counts as `+`, because an unescaped
    `+` in a query string decodes to a space. ValueError for anything else,
    or beyond ±14:00.
    """
    text = offset.strip()
    if "/" in text:
        try:
            return pendulum.timezone(text)
        except ValueError:  # pendulum's InvalidTimezone
            raise ValueError(f"not a UTC offset or timezone name: {offset!r}")
    if text.upper() == "Z":
        return pendulum.FixedTimezone(0)
    if offset[:1] == " " and text[:1].isdigit():
        text = "+" + text
    m = _UTC_OFFSET.fullmatch(text)
    if not m:
        raise ValueError(f"not a UTC offset or timezone name: {offset!r}")
    sign, hours, minutes = m[1], int(m[2]), int(m[3] or 0)
    seconds = hours * 3600 + minutes * 60
    if minutes >= 60 or seconds > 14 * 3600:
        raise ValueError(f"not a UTC offset or timezone name: {offset!r}")
    return pendulum.FixedTimezone(-seconds if sign == "-" else seconds)


def require_api_token(x_api_key: str = Header(default="")):
    """Gate a single route with the static API token.

    Deliberately a per-route dependency rather than global middleware: the app
    has no login flow yet, so a global gate would lock the browser out of the
    whole UI. See docs/image-workflow.md, "iPhone Photos album".
    """
    expected = os.environ.get("MYDIARY_API_TOKEN", "")
    # fail closed: an unset token denies everything rather than allowing it
    if not expected or not secrets.compare_digest(x_api_key, expected):
        raise HTTPException(status_code=401, detail="invalid or missing API key")


def get_joplin_client():
    with MyDiaryJoplin(init_config=False) as j:
        yield j


@contextmanager
def open_joplin_port():
    with MyDiaryJoplin(init_config=False) as j:
        yield HttpJoplin(j)


def get_joplin_port():
    with open_joplin_port() as joplin:
        yield joplin


@functools.lru_cache(maxsize=1)
def _app_immich() -> HttpImmich:
    # one for the app: its HTTP client is thread-safe and reuses connections
    return immich_from_env()


def get_immich() -> ImmichPort:
    try:
        return _app_immich()
    except ImmichError as e:
        raise HTTPException(status_code=502, detail=f"Immich is unavailable: {e}")


@contextmanager
def _immich_errors():
    """Immich failures as HTTP errors: an asset Immich doesn't have, or a
    rendition it hasn't generated yet, is 404; anything else is 502."""
    try:
        yield
    except (AssetNotFound, MediaNotReady) as e:
        raise HTTPException(status_code=404, detail=str(e))
    except ImmichError as e:
        raise HTTPException(status_code=502, detail=f"Immich request failed: {e}")


def get_gcal() -> CalendarSource:
    """Google Calendar for a Refresh. 502 if it can't be set up (an expired
    token, say), with the reason for the dialog to show."""
    from .googlecalendar_connector import MyDiaryGCal

    try:
        return MyDiaryGCal()
    except Exception as e:
        raise HTTPException(
            status_code=502, detail=f"Google Calendar is unavailable: {e}"
        )


def get_mydiary_spotify_or_none() -> Optional[MyDiarySpotify]:
    # retries off: urllib3 honors Retry-After, so a rate-limited call would
    # otherwise hold the request open for as long as Spotify asks
    try:
        return MyDiarySpotify(spotipy.Spotify(retries=0, status_retries=0))
    except SpotifyOauthError as e:
        # e.g. no client ID in the environment
        logger.warning(f"Spotify client not configured: {e}")
        return None


def get_mydiary_spotify(
    mydiary_spotify: Optional[MyDiarySpotify] = Depends(get_mydiary_spotify_or_none),
) -> MyDiarySpotify:
    if mydiary_spotify is None:
        raise HTTPException(status_code=502, detail="Spotify is unavailable")
    return mydiary_spotify


# handler = logging.StreamHandler()
# handler.setFormatter(
#     logging.Formatter(
#         fmt="%(asctime)s %(name)s.%(lineno)d %(levelname)s : %(message)s",
#         datefmt="%H:%M:%S",
#     )
# )
# # root_logger.addHandler(handler)
# # logger.addHandler(handler)
# logging.getLogger("mydiary").addHandler(handler)
# # root_logger.setLevel(logging.DEBUG)
# # logger.setLevel(logging.DEBUG)
# logging.getLogger("mydiary").setLevel(logging.DEBUG)
# logging.getLogger("uvicorn.error").propagate = False
# logger.debug("debug mode is on")
# logger.info("info")
# logger.error("error")
# print('print')


def scheduled_spotify_save_recent_tracks():
    from mydiary.spotify_connector import MyDiarySpotify

    mydiary_spotify = MyDiarySpotify()
    num_saved = mydiary_spotify.save_recent_tracks_to_database(add_or_update_audio_features=False)
    logger.info(f"{num_saved} recent spotify tracks saved")



def scheduled_owntracks_sync():
    from mydiary.owntracks_connector import MyDiaryOwnTracks

    num_saved = MyDiaryOwnTracks().save_locations_to_database()
    logger.info(f"{num_saved} owntracks locations saved")


# One background note sync at a time, and a record of the last one, so the
# UI can poll for the outcome of a sync it started instead of reloading blind.
_note_sync_lock = threading.Lock()
note_sync_status = TagSyncStatus()


def reset_note_sync_status() -> None:
    global note_sync_status
    note_sync_status = TagSyncStatus()


def run_full_note_sync(force: bool = False):
    """Mirror every changed diary note from Joplin and re-sync its tags.

    Shared by the hourly job and POST /tags/sync. Opens its own session and
    client because it runs outside any request (a request's dependencies are
    closed before a background task starts). Never raises: an unreachable
    Joplin is logged into the status, and the next run picks up where this
    one left off. A run that overlaps another is skipped."""
    if not _note_sync_lock.acquire(blocking=False):
        logger.info("joplin note sync already running; skipping this run")
        return None
    note_sync_status.running = True
    note_sync_status.started_at = pendulum.now("UTC")
    note_sync_status.error = None
    try:
        with Session(engine) as session, open_joplin_port() as joplin:
            summary = sync_changed_notes(session, joplin, force=force)
        note_sync_status.last = TagSyncResult(**asdict(summary))
        logger.info(f"joplin note sync: {summary}")
        return summary
    except Exception as e:
        logger.exception("joplin note sync failed")
        note_sync_status.error = str(e) or type(e).__name__
        return None
    finally:
        note_sync_status.running = False
        note_sync_status.finished_at = pendulum.now("UTC")
        _note_sync_lock.release()


def scheduled_joplin_note_sync():
    run_full_note_sync()


scheduler = BackgroundScheduler()

apscheduler_logger = logging.getLogger("apscheduler")
apscheduler_logger.setLevel(logging.INFO)
if not apscheduler_logger.handlers:
    apscheduler_handler = logging.StreamHandler()
    apscheduler_handler.setFormatter(
        logging.Formatter("%(asctime)s %(name)s %(levelname)s: %(message)s")
    )
    apscheduler_logger.addHandler(apscheduler_handler)


def scheduler_is_enabled() -> bool:
    # On by default. A second stack (a git worktree) turns it off, because both
    # stacks would poll Spotify hourly against one shared token cache file, and
    # a refresh by one invalidates the other's token. See
    # docker-compose.worktree.yaml.
    return os.getenv("MYDIARY_ENABLE_SCHEDULER", "1").lower() not in (
        "0",
        "false",
        "no",
    )


@asynccontextmanager
async def lifespan(app: FastAPI):
    # logger.info('lifespan startup!')
    # print('lifespan startup!')
    if scheduler_is_enabled():
        scheduler.add_job(
            scheduled_spotify_save_recent_tracks,
            CronTrigger.from_crontab("10 * * * *"),
            # sleep/suspend (e.g. WSL2 host sleeping) makes wakeups miss the default
            # 1-second misfire grace time; run the job however late it fires
            misfire_grace_time=None,
        )  # At 10 minutes past the hour
        scheduler.add_job(
            scheduled_owntracks_sync,
            CronTrigger.from_crontab("25 * * * *"),
            misfire_grace_time=None,
        )  # At 25 minutes past the hour
        scheduler.add_job(
            scheduled_joplin_note_sync,
            CronTrigger.from_crontab("40 * * * *"),
            misfire_grace_time=None,
        )  # At 40 minutes past the hour: notes edited in the Joplin app, and their tags
        # nothing writes a map into a note on a schedule: that is a manual action,
        # via the "Add map to note" button or POST /owntracks/map/{dt}/to_note
        # scheduler.add_job(lambda: logger.info("heartbeat"), "interval", minutes=1)
        scheduler.start()
    else:
        logger.info("scheduler disabled via MYDIARY_ENABLE_SCHEDULER")
    yield
    from .nextcloud_connector import close_async_client

    await close_async_client()


app = FastAPI(
    lifespan=lifespan,
    title="mydiary",
    root_path="/api",
    openapi_url="/openapi.json",
    debug=True,
)

app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"])


@app.exception_handler(WordsConflict)
@app.exception_handler(NoteClobbered)
def diary_note_conflict_handler(request: Request, e: Exception):
    return JSONResponse(status_code=409, content={"detail": str(e)})


@app.get("/testhealthcheck", operation_id="testHealthCheck2")
async def testhealthcheck():
    return "hello all good"


@app.get("/db_status", operation_id="dbStatus")
async def db_status(
    more: bool = False, session: Session = Depends(get_session)
) -> Dict[str, Any]:
    # Report on the session's own engine rather than the module global, so this
    # says something about the database the rest of the app is actually using.
    return get_db_status(more=more, engine=session.get_bind())


@app.get("/gcal/get_auth_url", operation_id="getGCalAuthUrl", response_model=str)
async def get_gcal_auth_url():
    from mydiary.googlecalendar_connector import MyDiaryGCal

    mydiary_gcal = MyDiaryGCal(init_service=False)
    mydiary_gcal._init_flow()
    return Response(mydiary_gcal.flow.authorization_url()[0])


@app.post("/gcal/refresh_token", operation_id="refreshGCalToken")
async def refresh_gcal_token(code: str):
    from mydiary.googlecalendar_connector import MyDiaryGCal

    mydiary_gcal = MyDiaryGCal(init_service=False)
    mydiary_gcal._init_flow()
    mydiary_gcal.flow.fetch_token(code=code)
    mydiary_gcal._save_token_cache()


@app.post("/gcal/check_auth", operation_id="checkGCalAuth")
async def check_gcal_auth():
    try:
        from mydiary.googlecalendar_connector import MyDiaryGCal

        MyDiaryGCal().get_day(pendulum.today())
        return Response(status_code=200)
    except Exception as e:
        raise HTTPException(
            status_code=500,
            detail=getattr(e, "message", "NO EXCEPTION MESSAGE AVAILABLE"),
        )


@app.get(
    "/gcal/events",
    operation_id="readGCalEvents",
    response_model=List[GoogleCalendarEventRead],
)
def read_gcal_events(
    *,
    session: Session = Depends(get_session),
    offset: int = 0,
    limit: int = Query(default=100, lte=100),
):
    events = session.exec(select(GoogleCalendarEvent).offset(offset).limit(limit)).all()
    return events


def _kind_or_404(target_type: str):
    try:
        return kind_for(target_type)
    except UnknownTargetType as e:
        raise HTTPException(status_code=404, detail=str(e))


def _tag_read(
    tag: Tag, counts: Optional[Dict[int, int]] = None, source: Optional[str] = None
) -> TagRead:
    data = {
        "key": tag.key,
        "num_links": counts.get(tag.id, 0) if counts is not None else None,
    }
    if source is not None:
        return TargetTagRead.model_validate(tag, update={**data, "source": source})
    return TagRead.model_validate(tag, update=data)


def _tag_detail(session: Session, tag: Tag) -> TagDetailRead:
    resolved = resolve_tag(session, tag)
    num_links = session.exec(
        select(func.count()).where(TagLink.tag_id == tag.id)
    ).one()
    return TagDetailRead.model_validate(
        tag,
        update={
            "key": tag.key,
            "num_links": num_links,
            "resolved": ResolvedRefRead(**asdict(resolved)) if resolved else None,
            "targets": [TargetRefRead(**asdict(t)) for t in tag_targets(session, tag)],
        },
    )


def _target_tag_reads(session: Session, target_type: str, target_id: str):
    return [
        _tag_read(tag, source=source)
        for tag, source in tags_for_target(session, target_type, target_id)
    ]


@app.get("/tags", operation_id="readTags", response_model=List[TagRead])
def read_tags(
    *,
    session: Session = Depends(get_session),
    namespace: Optional[str] = Query(
        None, description='Exact namespace; "" for tags without one'
    ),
    q: Optional[str] = Query(None, description="Substring of name, slug or namespace"),
    target_type: Optional[str] = Query(
        None, description="Only tags attached to at least one thing of this kind"
    ),
    offset: int = 0,
    limit: int = Query(default=1000, le=5000),
):
    stmt = select(Tag)
    if namespace is not None:
        stmt = stmt.where(Tag.namespace == namespace)
    if q:
        like = f"%{q.strip().lower()}%"
        stmt = stmt.where(
            or_(
                func.lower(Tag.name).like(like),
                Tag.slug.like(like),
                Tag.namespace.like(like),
            )
        )
    if target_type is not None:
        _kind_or_404(target_type)
        stmt = stmt.where(
            Tag.id.in_(
                select(TagLink.tag_id).where(TagLink.target_type == target_type)
            )
        )
    stmt = stmt.order_by(Tag.namespace, Tag.slug).offset(offset).limit(limit)
    tags = session.exec(stmt).all()
    counts = tag_link_counts(session)
    return [_tag_read(tag, counts) for tag in tags]


@app.get(
    "/tags/namespaces",
    operation_id="readTagNamespaces",
    response_model=List[TagNamespaceRead],
)
def read_tag_namespaces(*, session: Session = Depends(get_session)):
    out = []
    for ns, num_tags in namespaces(session):
        label, plural = namespace_label(ns)
        kind = ENTITY_KINDS.get(ns) if ns else None
        out.append(
            TagNamespaceRead(
                namespace=ns,
                label=label,
                plural=plural,
                resolvable=bool(kind is not None and kind.resolve is not None),
                num_tags=num_tags,
            )
        )
    return out


@app.get("/tags/lookup", operation_id="readTagByKey", response_model=TagDetailRead)
def read_tag_by_key(
    *,
    session: Session = Depends(get_session),
    key: str = Query(..., description="namespace:slug, or a bare slug"),
):
    # a query parameter rather than a path segment, so a bare tag called
    # "lookup" or "sync" stays reachable
    try:
        tag = tag_by_key(session, key)
    except ValueError:
        tag = None
    if tag is None:
        raise HTTPException(status_code=404, detail="Tag not found")
    return _tag_detail(session, tag)


@app.post("/tags/sync", operation_id="syncTags", response_model=TagSyncResult)
def sync_tags(
    *,
    background_tasks: BackgroundTasks,
    session: Session = Depends(get_session),
    joplin: JoplinPort = Depends(get_joplin_port),
    dt: Optional[str] = Query(None, description="One day; omit for every note"),
    tz: str = "local",
    force: bool = Query(False, description="Re-fetch notes that look unchanged"),
):
    """Pull notes from Joplin into the database and re-read their hashtags.

    One day is synchronous. Every note is one Joplin request per changed
    note, too long to hold an HTTP request open through the proxy, so it is
    handed to a background task and `started` comes back true."""
    if dt is None:
        # marked running here, not in the task, so a poll that lands before
        # the task has started still sees it as in progress
        note_sync_status.run_id += 1
        note_sync_status.running = True
        background_tasks.add_task(run_full_note_sync, force=force)
        return TagSyncResult(started=True, run_id=note_sync_status.run_id)
    summary = sync_one_day(session, joplin, parse_dt(dt, tz))
    return TagSyncResult(**asdict(summary))


@app.get(
    "/tags/sync/status", operation_id="readTagSyncStatus", response_model=TagSyncStatus
)
def read_tag_sync_status():
    """Whether a background note sync is running, and how the last one went."""
    return note_sync_status


@app.get("/tags/{tag_id}", operation_id="readTag", response_model=TagDetailRead)
def read_tag(*, session: Session = Depends(get_session), tag_id: int):
    tag = session.get(Tag, tag_id)
    if not tag:
        raise HTTPException(status_code=404, detail="Tag not found")
    return _tag_detail(session, tag)


@app.patch("/tags/{tag_id}", operation_id="updateTag", response_model=TagRead)
def update_tag(
    *,
    session: Session = Depends(get_session),
    tag_id: int,
    tag_update: TagUpdate,
):
    tag = session.get(Tag, tag_id)
    if not tag:
        raise HTTPException(status_code=404, detail="Tag not found")
    data = tag_update.model_dump(exclude_unset=True)
    namespace, slug = tag.namespace, tag.slug
    try:
        if "namespace" in data:
            namespace = slugify_tag(data["namespace"]) if data["namespace"] else ""
        if "slug" in data:
            slug = slugify_tag(data["slug"] or "")
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))
    if (namespace, slug) != (tag.namespace, tag.slug):
        note_links = session.exec(
            select(func.count()).where(
                TagLink.tag_id == tag.id, TagLink.source == SOURCE_NOTE
            )
        ).one()
        if note_links:
            # the next sync would read the old hashtag and recreate it
            raise HTTPException(
                status_code=409,
                detail=(
                    f"#{tag.key} is written in {note_links} note(s); change it there "
                    "and sync again, or edit the name instead"
                ),
            )
        clash = session.exec(
            select(Tag).where(Tag.namespace == namespace, Tag.slug == slug)
        ).one_or_none()
        if clash is not None and clash.id != tag.id:
            raise HTTPException(
                status_code=409,
                detail=f"a tag with key {tag_key(namespace, slug)} already exists",
            )
        if tag.name == tag.slug:
            tag.name = slug  # the label was the default; keep it so
        tag.namespace, tag.slug = namespace, slug
    if data.get("name"):
        tag.name = data["name"].strip()
    session.add(tag)
    session.commit()
    session.refresh(tag)
    return _tag_read(tag, tag_link_counts(session))


@app.delete("/tags/{tag_id}", operation_id="deleteTag")
def delete_tag_route(*, session: Session = Depends(get_session), tag_id: int):
    tag = session.get(Tag, tag_id)
    if not tag:
        raise HTTPException(status_code=404, detail="Tag not found")
    delete_tag(session, tag)
    return {"ok": True}


@app.get(
    "/tagged/{target_type}/{target_id}",
    operation_id="readTargetTags",
    response_model=List[TargetTagRead],
)
def read_target_tags(
    *, session: Session = Depends(get_session), target_type: str, target_id: str
):
    _kind_or_404(target_type)
    return _target_tag_reads(session, target_type, target_id)


@app.put(
    "/tagged/{target_type}/{target_id}",
    operation_id="setTargetTags",
    response_model=List[TargetTagRead],
)
def set_target_tags_route(
    *,
    session: Session = Depends(get_session),
    target_type: str,
    target_id: str,
    keys: List[str] = Body(..., description="Tag keys: namespace:slug or slug"),
):
    """Replace the manually set tags on one thing. Tags that come from a
    note's hashtags stay whatever this list says."""
    _kind_or_404(target_type)
    try:
        set_target_tags(session, target_type, target_id, keys)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))
    return _target_tag_reads(session, target_type, target_id)


def _pocket_article_reads(
    session: Session, articles: List[PocketArticle]
) -> List[PocketArticleRead]:
    tags_by_id = tags_for_targets(session, "article", [str(a.id) for a in articles])
    return [
        PocketArticleRead.model_validate(
            a, update={"tags": [_tag_read(t) for t in tags_by_id[str(a.id)]]}
        )
        for a in articles
    ]


@app.get(
    "/pocket/articles/count", operation_id="countPocketArticles", response_model=int
)
def count_pocket_articles(*, session: Session = Depends(get_session)):
    return session.exec(count(PocketArticle.id)).scalar()


@app.get(
    "/pocket/articles",
    operation_id="readPocketArticles",
    response_model=List[PocketArticleRead],
)
def read_pocket_articles(
    *,
    session: Session = Depends(get_session),
    offset: int = 0,
    limit: int = Query(default=100),
    status: Optional[Set[int]] = Query(None),
    tags: Optional[str] = Query(None, description="Tag keys (comma separated)"),
    dateMin: Optional[str] = Query(None),
    dateMax: Optional[str] = Query(None),
    year: Optional[int] = Query(
        None, description="Year added (ignored if dateRange is specified)"
    ),
):
    stmt = (
        select(PocketArticle)
        # .join(PocketArticle.tags, isouter=True)
        .order_by(desc(PocketArticle.time_updated))
    )
    if status is not None:
        stmt = stmt.where(PocketArticle.status.in_([PocketStatusEnum(s) for s in status]))
    if tags:
        for key in tags.split(","):
            try:
                tag = tag_by_key(session, key)
            except ValueError:
                tag = None
            if tag is None:
                return []  # nothing carries a tag that does not exist
            stmt = stmt.where(
                cast(PocketArticle.id, String).in_(
                    select(TagLink.target_id).where(
                        TagLink.tag_id == tag.id, TagLink.target_type == "article"
                    )
                )
            )

    if dateMin:
        stmt = stmt.where(PocketArticle.time_added >= dateMin)
    if dateMax:
        stmt = stmt.where(PocketArticle.time_added <= dateMax)
    if year is not None and (not dateMin and not dateMax):
        # stmt = stmt.where(PocketArticle.time_added.year==year)
        # The above doesn't work (maybe a SQLite issue?) so do this instead:
        dt = pendulum.datetime(year=year, month=1, day=1)
        stmt = stmt.where(PocketArticle.time_added >= dt.start_of("year"))
        stmt = stmt.where(PocketArticle.time_added < dt.end_of("year"))
    articles = session.exec(stmt.offset(offset).limit(limit)).all()
    return _pocket_article_reads(session, articles)


@app.patch(
    "/pocket/articles/{article_id}",
    operation_id="updatePocketArticle",
    response_model=PocketArticleRead,
)
def update_pocket_article(
    *,
    session: Session = Depends(get_session),
    article_id: int,
    article: PocketArticleUpdate,
):
    db_article = session.get(PocketArticle, article_id)
    if not db_article:
        raise HTTPException(status_code=404, detail="PocketArticle not found")
    mydiary_pocket = MyDiaryPocket()
    db_article = mydiary_pocket.update_article(
        db_article=db_article,
        article_update=article,
        session=session,
        post_commit=False,
    )
    session.commit()
    return _pocket_article_reads(session, [db_article])[0]


@app.get(
    "/spotify/history",
    operation_id="readSpotifyHistory",
    response_model=List[SpotifyTrackHistoryRead],
)
async def read_spotify_history(
    *,
    session: Session = Depends(get_session),
    offset: int = 0,
    limit: int = Query(default=100),
):
    stmt = select(SpotifyTrackHistory).order_by(desc(SpotifyTrackHistory.played_at))
    tracks = session.exec(stmt.offset(offset).limit(limit)).all()
    return tracks


@app.get(
    "/spotify/history/count", operation_id="spotifyHistoryCount", response_model=int
)
async def spotify_history_count(*, session: Session = Depends(get_session)):
    stmt = select(func.count(SpotifyTrackHistory.id))
    return session.exec(stmt).one()


def _with_used_by(
    session: Session, summaries: List[TrackSummary]
) -> List[TrackSummaryRead]:
    ids = [s.spotify_id for s in summaries]
    stmt = (
        select(PerformSong.spotify_id, func.min(PerformSong.id))
        .where(PerformSong.spotify_id.in_(ids))
        .group_by(PerformSong.spotify_id)
    )
    used_by = dict(session.exec(stmt).all()) if ids else {}
    return [
        TrackSummaryRead(
            **s.model_dump(), used_by_perform_song_id=used_by.get(s.spotify_id)
        )
        for s in summaries
    ]


# plain defs: spotipy blocks, which would stall the event loop
@app.get(
    "/spotify/tracks/lookup",
    operation_id="lookupSpotifyTrack",
    response_model=TrackSummaryRead,
)
def lookup_spotify_track(
    *,
    session: Session = Depends(get_session),
    mydiary_spotify: MyDiarySpotify = Depends(get_mydiary_spotify),
    id: str,
):
    """One track, by Spotify ID, URI or open.spotify.com URL."""
    try:
        summary = mydiary_spotify.lookup_track(id)
    except SpotifyTrackNotFound:
        raise HTTPException(status_code=404, detail=f"No Spotify track found for {id!r}")
    except SpotifyUnavailable as e:
        logger.warning(f"Spotify lookup failed: {e}")
        raise HTTPException(status_code=502, detail="Spotify is unavailable")
    return _with_used_by(session, [summary])[0]


@app.get(
    "/spotify/tracks/search",
    operation_id="searchSpotifyTracks",
    response_model=List[TrackSummaryRead],
)
def search_spotify_tracks(
    *,
    session: Session = Depends(get_session),
    mydiary_spotify: MyDiarySpotify = Depends(get_mydiary_spotify),
    q: str,
):
    """Up to 10 tracks from Spotify's whole catalog."""
    try:
        summaries = mydiary_spotify.search_tracks(q)
    except SpotifyUnavailable as e:
        logger.warning(f"Spotify search failed: {e}")
        raise HTTPException(status_code=502, detail="Spotify is unavailable")
    return _with_used_by(session, summaries)


@app.get(
    "/spotify/album_image_url/{track_id}",
    operation_id="getSpotifyImageUrl",
    response_model=str,
)
async def get_spotify_image_url(
    *,
    session: Session = Depends(get_session),
    track_id: Optional[str],
):
    if not track_id:
        return ""
    from mydiary.spotify_connector import MyDiarySpotify

    mydiary_spotify = MyDiarySpotify()
    sp = mydiary_spotify.sp
    track = sp.track(track_id)
    return Response(track["album"]["images"][0]["url"].strip('"'))


@app.post(
    "/spotify/save_recent_tracks_to_database",
    operation_id="spotifySaveRecentTracksToDatabase",
    response_model=int,
)
async def spotify_save_recent_tracks_to_database():
    from mydiary.spotify_connector import MyDiarySpotify

    mydiary_spotify = MyDiarySpotify()
    num_saved = mydiary_spotify.save_recent_tracks_to_database()
    return num_saved


@app.get("/joplin/get_note_id/{dt}", operation_id="joplinGetNoteId", response_model=str)
def joplin_get_note_id(
    dt: str, joplin: JoplinPort = Depends(get_joplin_port)
) -> str:
    if dt == "today":
        dt = pendulum.today()
    elif dt == "yesterday":
        dt = pendulum.yesterday()
    else:
        dt = pendulum.parse(dt)
    diary_note = DiaryNote.find(joplin, dt)
    # the frontend still reads this sentinel for a day with no note
    return Response(diary_note.id if diary_note is not None else "does_not_exist")


def _sync_for_note(session: Session, dt: pendulum.DateTime) -> None:
    """Source Sync ahead of writing the day's note. 502 if Google Calendar
    failed, since the note's calendar section is written from what it saves;
    the other Sources' failures are only logged."""
    try:
        sync_sources(session, dt).require(GOOGLE_CALENDAR)
    except SourceSyncFailed as e:
        raise HTTPException(status_code=502, detail=str(e)) from e


@app.post(
    "/joplin/init_note/{dt}",
    operation_id="joplinInitNote",
)
def joplin_init_note(
    dt: str,
    tz: str = "infer",
    session: Session = Depends(get_session),
    joplin: JoplinPort = Depends(get_joplin_port),
) -> str:
    """Create the day's Diary Note from the template, filled from the
    database as `GET /day/{dt}/new_note_preview` shows it. No Source Sync:
    the create dialog runs one before its preview."""
    # a plain def: creating waits on a lock for the day, which would block the
    # event loop
    dt = _diary_day(dt, tz, session)
    try:
        day = MyDiaryDay.from_dt(dt, joplin_connector=joplin, session=session)
        logger.debug("created MyDiaryDay instance")
        day.init_joplin_note(session=session)
        logger.debug("initialized note")
        return day.joplin_note_id
    except Exception as e:
        # raise HTTPException(status_code=500, detail=getattr(e, 'message', 'NO EXCEPTION MESSAGE AVAILABLE'))
        print(e)
        raise


class SourceStatusRead(SQLModel):
    source: str
    ok: bool
    error: Optional[str] = None


class SourceSyncReportRead(SQLModel):
    statuses: List[SourceStatusRead]


@app.post(
    "/day/{dt}/sync_sources",
    operation_id="daySyncSources",
    response_model=SourceSyncReportRead,
)
def day_sync_sources(
    dt: str, tz: str = "infer", session: Session = Depends(get_session)
):
    """Source Sync of the day: each Source's latest data into the database.
    A Source that fails is reported, not raised, so this answers 200 even
    when every Source failed."""
    # a plain def: the Sources are network calls, which would block the
    # event loop
    report = sync_sources(session, _diary_day(dt, tz, session))
    return SourceSyncReportRead(
        statuses=[
            SourceStatusRead(source=s.source, ok=s.ok, error=s.error)
            for s in report.statuses
        ]
    )


@app.get(
    "/day/{dt}/new_note_preview",
    operation_id="dayNewNotePreview",
    response_model=str,
)
def day_new_note_preview(
    dt: str, tz: str = "infer", session: Session = Depends(get_session)
):
    """The body a new Diary Note for the day would get, from the database
    as it is. Writes nothing and calls no Source."""
    day = _diary_day(dt, tz, session)
    return MyDiaryDay.from_dt(day, session=session).init_markdown()


@app.get(
    "/joplin/get_note/{note_id}",
    operation_id="joplinGetNote",
    response_model=JoplinNote,
)
def joplin_get_note(
    note_id: str,
    remove_image_refs: bool = False,
    session: Session = Depends(get_session),
    joplin: JoplinPort = Depends(get_joplin_port),
):
    note = joplin.get_note(note_id)
    # A read that also writes, on purpose: this is the moment the app holds the
    # note exactly as Joplin has it, so the Note Mirror (body, words, photos,
    # tags) is refreshed here instead of waiting for the hourly sync.
    # Idempotent, and never allowed to break the view.
    try:
        refresh_note_mirror(session, joplin, note)
    except Exception:
        logger.exception(f"could not mirror note {note_id} to the database")
        session.rollback()
    if remove_image_refs is True:
        note.body = readable_body(note.body)
    return note


@app.get(
    "/joplin/get_note_images/{note_id}",
    operation_id="joplinNoteImages",
    response_model=List[MyDiaryImageRead],
)
def joplin_get_note_images(
    note_id: str,
    session: Session = Depends(get_session),
    joplin: JoplinPort = Depends(get_joplin_port),
):
    note = joplin.get_note(note_id)
    images = [
        session.exec(
            select(MyDiaryImage).where(MyDiaryImage.joplin_resource_id == resource_id)
        ).first()
        for resource_id in image_resource_ids_of(note.body)
    ]
    # skip resource ids with no database row (e.g. images added by the removed
    # Google Photos integration)
    return [img for img in images if img is not None]


@app.post(
    "/joplin/update_note/{dt}",
    operation_id="joplinUpdateNote",
)
def joplin_update_note(
    dt: str,
    tz: str = "infer",
    session: Session = Depends(get_session),
    joplin: JoplinPort = Depends(get_joplin_port),
):
    # a plain def: the edit waits on the note's lock, which would block the
    # event loop
    dt = _diary_day(dt, tz, session)
    try:
        _sync_for_note(session, dt)
        day = MyDiaryDay.from_dt(dt, joplin_connector=joplin, session=session)
        logger.debug("created MyDiaryDay instance")
        day.update_joplin_note(session=session)
        logger.debug("updated note")
    except Exception as e:
        # raise HTTPException(status_code=500, detail=getattr(e, 'message', 'NO EXCEPTION MESSAGE AVAILABLE'))
        print(e)
        raise


class GcalRefreshDiffLine(SQLModel):
    op: Literal["same", "add", "remove"]
    text: str


class GcalRefreshPreviewRead(SQLModel):
    before: str
    after: str
    changed: bool
    diff: List[GcalRefreshDiffLine]


class GcalRefreshApply(SQLModel):
    # the preview's `before` and `after`, sent back as the diarist saw them
    before: str
    after: str


class GcalRefreshResult(SQLModel):
    wrote: bool


# the status each Refresh failure maps to; its message is what the dialog shows
_GCAL_REFRESH_ERRORS = (
    (NoDiaryNote, 404),
    (GcalSectionChanged, 409),
    (SectionUnreadable, 422),
    (CalendarUnavailable, 502),
)


def _gcal_refresh_http_error(e: Exception) -> HTTPException:
    status = next(code for exc, code in _GCAL_REFRESH_ERRORS if isinstance(e, exc))
    return HTTPException(status_code=status, detail=str(e))


@app.get(
    "/joplin/gcal_refresh_preview/{dt}",
    operation_id="joplinGcalRefreshPreview",
    response_model=GcalRefreshPreviewRead,
)
def joplin_gcal_refresh_preview(
    dt: str,
    tz: str = "infer",
    session: Session = Depends(get_session),
    joplin: JoplinPort = Depends(get_joplin_port),
    gcal: CalendarSource = Depends(get_gcal),
):
    """What a Refresh of the day's Google Calendar events section would
    write. Writes nothing."""
    day = _diary_day(dt, tz, session)
    try:
        preview = preview_gcal_refresh(joplin, day, gcal)
    except tuple(exc for exc, _ in _GCAL_REFRESH_ERRORS) as e:
        raise _gcal_refresh_http_error(e) from e
    return GcalRefreshPreviewRead(
        before=preview.before,
        after=preview.after,
        changed=preview.changed,
        diff=[GcalRefreshDiffLine(op=d.op, text=d.text) for d in preview.diff],
    )


@app.post(
    "/joplin/gcal_refresh/{dt}",
    operation_id="joplinGcalRefresh",
    response_model=GcalRefreshResult,
)
def joplin_gcal_refresh(
    dt: str,
    body: GcalRefreshApply,
    tz: str = "infer",
    session: Session = Depends(get_session),
    joplin: JoplinPort = Depends(get_joplin_port),
    gcal: CalendarSource = Depends(get_gcal),
):
    """Write a Refresh Preview's `after` as the day's Google Calendar events
    section. 409 and nothing written if the calendar or the section changed
    since the preview."""
    # a plain def: the edit waits on the note's lock, which would block the
    # event loop
    day = _diary_day(dt, tz, session)
    try:
        wrote = apply_gcal_refresh(session, joplin, day, body.before, body.after, gcal)
    except tuple(exc for exc, _ in _GCAL_REFRESH_ERRORS) as e:
        raise _gcal_refresh_http_error(e) from e
    return GcalRefreshResult(wrote=wrote)


@app.get(
    "/joplin/get_info_all_days",
    operation_id="joplinGetInfoAllDays",
    response_model=list,
)
def joplin_get_info_all_days(
    min_dt: str, max_dt: str, joplin: JoplinPort = Depends(get_joplin_port)
):
    data = []
    dt = pendulum.parse(min_dt)
    end = pendulum.parse(max_dt)
    while dt < end:
        diary_note = DiaryNote.find(joplin, dt)
        if diary_note is not None:
            note = diary_note.read()
            data.append(
                {
                    "title": note.title,
                    "note_id": note.id,
                    "has_words": len(words_of(note.body)) > 0,
                    "has_images": len(image_resource_ids_of(note.body)) > 0,
                }
            )
        dt = dt.add(days=1)
    return data


class DayPhotoRead(SQLModel):
    asset_id: str
    kind: PhotoKind
    # local wall-clock time, naive (Immich's localDateTime)
    capture_time: Optional[datetime] = None
    is_favorite: bool


@app.get(
    "/photos/day/{dt}",
    operation_id="dayPhotos",
    response_model=List[DayPhotoRead],
)
def day_photos_route(
    dt: str,
    tz: str = "infer",
    session: Session = Depends(get_session),
    immich: ImmichPort = Depends(get_immich),
):
    """The Diary Day's iPhone and Library Photos in Immich, each photo once
    (see `immich_photos.day_photos`), oldest first."""
    from .immich_photos import capture_window, day_photos, known_upload_ids

    with _immich_errors():
        photos = day_photos(
            immich,
            capture_window(dt, session, tz),
            known_upload_ids(session),
            session,
            owner_id=immich.owner_id(),
        )
    return [
        DayPhotoRead(
            asset_id=p.asset.id,
            kind=p.kind,
            capture_time=p.asset.local_capture_time,
            is_favorite=p.asset.is_favorite,
        )
        for p in photos
    ]


@app.get(
    "/photos/{asset_id}/thumbnail",
    operation_id="photoThumbnail",
    # the media type for the OpenAPI schema
    responses={200: {"content": {"image/webp": {}}}},
)
def photo_thumbnail(
    asset_id: AssetId, request: Request, immich: ImmichPort = Depends(get_immich)
):
    """Immich's `thumbnail` rendition, through mydiary's disk cache."""
    from . import thumbnail_cache

    size = "thumbnail"
    key = thumbnail_cache.cache_key(asset_id, size)
    etag = f'"{key}"'
    if request.headers.get("if-none-match") == etag:
        return Response(status_code=304)

    image_bytes = thumbnail_cache.get_cached(key)
    if image_bytes is None:
        with _immich_errors():
            image_bytes = immich.thumbnail(asset_id, size)
        thumbnail_cache.store(key, image_bytes)
    return Response(
        content=image_bytes,
        media_type=thumbnail_cache.sniff_media_type(image_bytes),
        headers={
            "ETag": etag,
            "Cache-Control": "private, max-age=31536000, immutable",
        },
    )


def _track_params(
    max_acc: int,
    stay_radius_m: float,
    stay_minutes: float,
    gap_minutes: float,
    gap_metres: float,
    dwell_max_kmh: float,
) -> "TrackParams":
    from .owntracks_track import TrackParams

    return TrackParams(
        max_acc=max_acc,
        stay_radius_m=stay_radius_m,
        stay_minutes=stay_minutes,
        gap_minutes=gap_minutes,
        gap_metres=gap_metres,
        dwell_max_kmh=dwell_max_kmh,
    )


@app.get("/owntracks/locations/{dt}", operation_id="owntracksLocationsForDay")
def owntracks_locations_for_day(
    dt: str, tz: str = "infer", session: Session = Depends(get_session)
):
    """The day's raw location fixes, before any smoothing."""
    from .owntracks_connector import MyDiaryOwnTracks

    dt_obj = _diary_day(dt, tz, session)
    locations = MyDiaryOwnTracks().get_locations_for_day(dt_obj, session=session)
    return {
        "type": "FeatureCollection",
        "features": [
            {
                "type": "Feature",
                "geometry": {"type": "Point", "coordinates": [loc.lon, loc.lat]},
                "properties": {
                    "tst": pendulum.instance(loc.tst, tz="UTC")
                    .in_timezone(dt_obj.timezone_name)
                    .isoformat(),
                    "acc": loc.acc,
                    "motion": loc.motion,
                    "trigger": loc.trigger,
                    "device": loc.device,
                },
            }
            for loc in locations
        ],
    }


@app.get("/owntracks/track/{dt}", operation_id="owntracksTrackForDay")
def owntracks_track_for_day(
    dt: str,
    tz: str = "infer",
    area_threshold_m: float = AREA_SPLIT_M,
    max_acc: int = 100,
    stay_radius_m: float = 150.0,
    stay_minutes: float = 20.0,
    gap_minutes: float = 45.0,
    gap_metres: float = 250.0,
    dwell_max_kmh: float = 1.0,
    session: Session = Depends(get_session),
):
    """The processed day: stays and links, as GeoJSON.

    The frontend map draws this, so the interactive view and the rendered image
    always agree -- including how many maps the day is in: every feature carries
    the index of the area it belongs to, and `properties.areas` describes them.
    """
    from .owntracks_connector import MyDiaryOwnTracks
    from .owntracks_track import (
        build_track,
        points_from_locations,
        split_into_areas,
        track_to_geojson,
    )

    dt_obj = _diary_day(dt, tz, session)
    params = _track_params(
        max_acc, stay_radius_m, stay_minutes, gap_minutes, gap_metres, dwell_max_kmh
    )
    locations = MyDiaryOwnTracks().get_locations_for_day(dt_obj, session=session)
    points = points_from_locations(locations, timezone=dt_obj.timezone_name)
    track = build_track(points, params)
    return track_to_geojson(track, split_into_areas(track, area_threshold_m))


@app.get(
    "/owntracks/map/{dt}",
    operation_id="owntracksDayMapImage",
    responses={200: {"content": {"image/jpeg": {}}}},
)
def owntracks_day_map_image(
    dt: str,
    request: Request,
    tz: str = "infer",
    width: int = 1200,
    height: int = 900,
    fmt: str = "JPEG",
    quality: int = 85,
    panel: int = 0,
    max_acc: int = 100,
    stay_radius_m: float = 150.0,
    stay_minutes: float = 20.0,
    gap_minutes: float = 45.0,
    gap_metres: float = 250.0,
    dwell_max_kmh: float = 1.0,
    session: Session = Depends(get_session),
):
    """The day's map. Panel 0 is the whole day; on a day spent in two or more
    distinct areas, higher panels are the per-area maps."""
    from .map_render import RenderParams
    from .owntracks_maps import render_for_day

    dt_obj = _diary_day(dt, tz, session)
    params = _track_params(
        max_acc, stay_radius_m, stay_minutes, gap_minutes, gap_metres, dwell_max_kmh
    )
    render = RenderParams(width=width, height=height, fmt=fmt, quality=quality)
    try:
        media_type = render.media_type
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    try:
        data, _, content_hash = render_for_day(dt_obj, session, params, render, panel)
    except LookupError as e:
        raise HTTPException(status_code=404, detail=str(e))
    # the content hash covers geometry and encoding on its own
    etag = f'"{content_hash}"'
    if request.headers.get("if-none-match") == etag:
        return Response(status_code=304)
    return Response(
        content=data,
        media_type=media_type,
        headers={"ETag": etag, "Cache-Control": "private, max-age=3600"},
    )


@app.get("/owntracks/areas/{dt}", operation_id="owntracksAreasForDay")
def owntracks_areas_for_day(
    dt: str,
    tz: str = "infer",
    area_threshold_m: float = AREA_SPLIT_M,
    max_acc: int = 100,
    stay_radius_m: float = 150.0,
    stay_minutes: float = 20.0,
    gap_minutes: float = 45.0,
    gap_metres: float = 250.0,
    dwell_max_kmh: float = 1.0,
    session: Session = Depends(get_session),
):
    """The parts of the day worth framing separately, empty when one map fits.

    Clustering runs on stays only: a road trip's waypoints are each far apart,
    so clustering every point would report a single drive as dozens of areas.
    """
    from .owntracks_maps import day_track
    from .owntracks_track import split_into_areas

    dt_obj = _diary_day(dt, tz, session)
    params = _track_params(
        max_acc, stay_radius_m, stay_minutes, gap_minutes, gap_metres, dwell_max_kmh
    )
    try:
        track = day_track(dt_obj, session, params)
    except LookupError as e:
        raise HTTPException(status_code=404, detail=str(e))
    areas = split_into_areas(track, area_threshold_m)
    return {
        "num_areas": len(areas),
        # the whole-day overview counts too, so a two-area day is three maps
        "num_maps": 1 + len(areas),
        "areas": [
            {
                "index": i,
                "label": area.label(),
                "t_start": area.t_start.isoformat(),
                "t_end": area.t_end.isoformat(),
                "num_stays": len(area.track.stays),
                "distance_m": round(area.track.distance_m),
                # the frame, not the contents: what the panel is fitted to
                "bounds": area.frame.bounds(),
            }
            for i, area in enumerate(areas)
        ],
    }


@app.post("/owntracks/sync", operation_id="owntracksSyncLocations")
def owntracks_sync_locations(
    days_back: int = 7, session: Session = Depends(get_session)
):
    from .owntracks_connector import MyDiaryOwnTracks

    num_added = MyDiaryOwnTracks().save_locations_to_database(
        session=session, days_back=days_back
    )
    return {"num_added": num_added}


@app.post("/owntracks/map/{dt}/to_note", operation_id="owntracksMapToNote")
def owntracks_map_to_note(
    dt: str,
    tz: str = "infer",
    force: bool = False,
    session: Session = Depends(get_session),
    joplin: JoplinPort = Depends(get_joplin_port),
):
    """Render the day's map(s) and write them into the note's Location section."""
    from .owntracks_maps import sync_day_map_to_note

    dt_obj = _diary_day(dt, tz, session)
    try:
        result, num_maps = sync_day_map_to_note(
            dt_obj, session=session, joplin=joplin, force=force
        )
    except LookupError as e:
        raise HTTPException(status_code=404, detail=str(e))
    return {"result": result, "num_maps": num_maps}


@app.get(
    "/images/uploads/{dt}",
    operation_id="uploadedImagesForDay",
    response_model=List[MyDiaryImageRead],
)
def uploaded_images_for_day(dt: str, session: Session = Depends(get_session)):
    diary_date = pendulum.parse(dt).date()
    return session.exec(
        select(MyDiaryImage)
        .where(MyDiaryImage.diary_date == diary_date)
        .order_by(MyDiaryImage.created_at)
    ).all()


@app.post(
    "/photos/uploads",
    operation_id="storeUpload",
    response_model=MyDiaryImageRead,
)
def store_upload_route(
    *,
    dt: str,
    file: UploadFile = File(...),
    # the browser's File.lastModified, in ms since the epoch
    last_modified: Optional[int] = Form(default=None),
    session: Session = Depends(get_session),
    immich: ImmichPort = Depends(get_immich),
):
    """Store one file in Immich as an Upload of the Diary Day `dt`, and add it
    to the uploads album. Returns its row, which has no resource until the
    photo is added to a note."""
    from .immich_photos import StoredAsAnotherKind, store_upload

    filename = Path(file.filename or "").name
    if not filename:
        raise HTTPException(status_code=400, detail="upload has no filename")
    file_time = (
        pendulum.from_timestamp(last_modified / 1000)
        if last_modified is not None
        else None
    )
    try:
        with _immich_errors():
            try:
                return store_upload(
                    session,
                    immich,
                    file.file.read(),
                    filename,
                    pendulum.parse(dt).date(),
                    file_time=file_time,
                )
            except PermissionDenied as e:
                raise HTTPException(
                    status_code=403,
                    detail=f"This app's Immich API key can't store uploads ({e}). "
                    "A worktree's key is read-only on purpose.",
                )
    except StoredAsAnotherKind as e:
        kind = {PhotoKind.IPHONE: "an iPhone Photo", PhotoKind.LIBRARY: "a Library Photo"}.get(
            e.kind, "another Photo"
        )
        raise HTTPException(
            status_code=409,
            detail=f"{filename} is already in Immich as {kind}; pick it from that tab instead.",
        )


@app.get(
    "/images/iphone_captures",
    operation_id="iphoneCaptureTimes",
    response_model=List[IPhoneCaptureRead],
    dependencies=[Depends(require_api_token)],
)
def iphone_capture_times(
    *,
    session: Session = Depends(get_session),
    immich: ImmichPort = Depends(get_immich),
    since: Optional[str] = None,
    offset: Optional[str] = None,
):
    """Capture times of diary photos, for filing into an iPhone Photos album.

    Returns iPhone Photos currently referenced by a Joplin note, newest last.
    `since` defaults to 14 days ago -- a rolling window rather than a
    high-water mark, because Shortcuts has no durable cross-run state. Re-runs
    are cheap: the Shortcut's `Album is not Diary` filter makes an already-filed
    photo a no-op.

    `offset` is the phone's current UTC offset (`+09:00`) or, better, its
    timezone name (`Europe/Paris`). With it, `capture_local` is the capture
    instant shown in that zone, which is how Shortcuts renders `Date Created`,
    so photos taken in another timezone still match. Without it, `capture_local` is the stored Capture Time.

    Uploads and Library Photos are excluded on purpose: they may not exist in
    the phone's library at all.
    """
    from .photo_dedupe import img_number

    phone_zone = None
    if offset is not None:
        try:
            phone_zone = parse_phone_zone(offset)
        except ValueError as e:
            raise HTTPException(status_code=422, detail=str(e))
    if since is None:
        since_dt = pendulum.now().subtract(days=14).start_of("day").naive()
    else:
        since_dt = pendulum.parse(since).start_of("day").naive()
    images = session.exec(
        select(MyDiaryImage)
        .where(MyDiaryImage.kind == PhotoKind.IPHONE)
        .where(MyDiaryImage.immich_asset_id != None)  # noqa: E711
        .where(MyDiaryImage.joplin_resource_id != None)  # noqa: E711
        .where(MyDiaryImage.created_at >= since_dt)
        .order_by(MyDiaryImage.created_at)
    ).all()
    instants = _capture_instants(immich, images) if phone_zone is not None and images else {}

    def capture_local(img: MyDiaryImage) -> datetime:
        instant = instants.get(img.immich_asset_id)
        if instant is None:
            # no offset given, or Immich has lost the asset
            return img.created_at
        return pendulum.instance(instant).in_timezone(phone_zone)

    return [
        IPhoneCaptureRead(
            # strftime, not .isoformat(): isoformat() would emit the
            # microseconds and the offset, either of which breaks the
            # Shortcut's match.
            capture_local=capture_local(img).strftime("%Y-%m-%dT%H:%M:%S"),
            img_number=img_number(img.name) if img.name else None,
            asset_id=img.immich_asset_id,
        )
        for img in images
    ]


def _capture_instants(immich: ImmichPort, images: List[MyDiaryImage]) -> Dict[str, datetime]:
    """Asset id -> capture instant, from one Immich search around the rows'
    Capture Times. These are wall-clock times in the capture timezone, so a
    day's margin either side covers every UTC offset."""
    times = [img.created_at for img in images]
    margin = pendulum.duration(days=1)
    with _immich_errors():
        assets = immich.list_assets(
            taken_after=pendulum.instance(min(times), tz="UTC") - margin,
            taken_before=pendulum.instance(max(times), tz="UTC") + margin,
        )
    wanted = {img.immich_asset_id for img in images}
    return {a.id: a.captured_at for a in assets if a.id in wanted and a.captured_at is not None}


def _immich_photo_source(session: Session, immich: ImmichPort):
    from .immich_photos import ImmichPhotoSource, known_upload_ids

    return ImmichPhotoSource(immich, known_upload_ids(session), owner_id=immich.owner_id())


_photo_jobs = PhotoJobRegistry()


def get_photo_jobs() -> PhotoJobRegistry:
    return _photo_jobs


def get_job_session_factory() -> Callable[[], ContextManager[Session]]:
    """How a Photo Job opens its own session. The request's session closes
    when the response is sent, long before the job ends."""
    return lambda: Session(engine)


def get_job_joplin_factory() -> Callable[[], ContextManager[JoplinPort]]:
    """How a Photo Job opens its own Joplin port, for the same reason."""
    return open_joplin_port


class StartPhotoJob(SQLModel):
    photos: List[AssetId]  # the desired Immich asset ids
    keep_existing: bool = False
    dt: Optional[str] = None


class PhotoProgressRead(SQLModel):
    asset_id: str
    state: str
    fraction: float
    reason: Optional[str] = None


class PhotoJobRead(SQLModel):
    id: str
    note_id: str
    # the request that started it, for Retry
    desired_ids: List[str]
    keep_existing: bool
    dt: Optional[str] = None
    status: str
    error: Optional[str] = None
    photos: List[PhotoProgressRead]
    # filled in when the job finishes
    added: List[str]
    removed: List[str]
    started_at: str
    finished_at: Optional[str] = None


@app.post(
    "/photo_jobs/{note_id}",
    operation_id="startPhotoJob",
    response_model=PhotoJobRead,
    responses={409: {"description": "the note already has a running job; detail.job_id names it"}},
)
def start_photo_job(
    *,
    note_id: str,
    body: StartPhotoJob,
    jobs: PhotoJobRegistry = Depends(get_photo_jobs),
    open_session: Callable[[], ContextManager[Session]] = Depends(get_job_session_factory),
    open_joplin: Callable[[], ContextManager[JoplinPort]] = Depends(get_job_joplin_factory),
    immich: ImmichPort = Depends(get_immich),
):
    """Make the note's images section show the photos in `body.photos`
    (see `sync_note_images`), on a thread of its own. Watch it with
    `photoJob` or its event stream, `GET /photo_jobs/{job_id}/events`."""
    from .image_sync import sync_note_images

    diary_date = pendulum.parse(body.dt).date() if body.dt else None

    def run(job: PhotoJob) -> dict:
        with open_session() as session, open_joplin() as joplin:
            return sync_note_images(
                session=session,
                joplin=joplin,
                photo_source=_immich_photo_source(session, immich),
                note_id=note_id,
                desired_ids=body.photos,
                diary_date=diary_date,
                keep_existing=body.keep_existing,
                progress=job.report,
            )

    job = PhotoJob(
        note_id=note_id,
        desired_ids=list(body.photos),
        keep_existing=body.keep_existing,
        dt=body.dt,
    )
    try:
        jobs.start(job, run)
    except JobAlreadyRunning as e:
        raise HTTPException(
            status_code=409, detail={"message": str(e), "job_id": e.job.id}
        )
    return job.snapshot()


@app.get("/photo_jobs/{job_id}", operation_id="photoJob", response_model=PhotoJobRead)
def read_photo_job(*, job_id: str, jobs: PhotoJobRegistry = Depends(get_photo_jobs)):
    job = jobs.get(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="no such photo job, or it finished a while ago")
    return job.snapshot()


@app.get(
    "/photo_jobs",
    operation_id="activePhotoJob",
    response_model=Optional[PhotoJobRead],
)
def read_active_photo_job(*, note_id: str, jobs: PhotoJobRegistry = Depends(get_photo_jobs)):
    """The note's running job, or else its most recent finished one if that
    finished recently; null if neither."""
    job = jobs.for_note(note_id)
    return job.snapshot() if job is not None else None


def _sse(event: str, data: Optional[dict]) -> str:
    if data is None:
        # a comment line, which EventSource ignores; it keeps proxies from
        # timing the stream out while nothing changes
        return f": {event}\n\n"
    return f"event: {event}\ndata: {json.dumps(data)}\n\n"


@app.get("/photo_jobs/{job_id}/events", include_in_schema=False)
def photo_job_events(*, job_id: str, jobs: PhotoJobRegistry = Depends(get_photo_jobs)):
    """Server-sent events: a `snapshot`, then a `photo` per change, then
    `end` with the final snapshot. Left out of the OpenAPI schema: the
    frontend reads it with EventSource, not the generated client."""
    job = jobs.get(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="no such photo job, or it finished a while ago")
    return StreamingResponse(
        (_sse(event, data) for event, data in job.events()),
        media_type="text/event-stream",
        # X-Accel-Buffering turns off nginx's buffering, so each event goes
        # out as it happens
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


def _spotify_id_error(msg: str) -> HTTPException:
    # shaped like FastAPI's own validation errors, so the form can put it on the field
    return HTTPException(
        status_code=422,
        detail=[{"loc": ["body", "spotify_id"], "msg": msg, "type": "value_error"}],
    )


SPOTIFY_TRACK_ID_RE = re.compile(r"[0-9A-Za-z]{22}")


def _normalize_spotify_id_or_422(spotify_id: Optional[str]) -> Optional[str]:
    """A bare track ID from an ID, URI or URL; None for a missing or blank one."""
    spotify_id = (spotify_id or "").strip()
    if not spotify_id:
        return None
    try:
        normalized = normalize_spotify_id(spotify_id)
    except ValueError:
        normalized = ""
    # also catches what normalize_spotify_id passes through untouched, like a
    # link with no scheme, which Spotify would resolve but we'd store as is
    if not SPOTIFY_TRACK_ID_RE.fullmatch(normalized) or not _is_track_link(
        spotify_id, normalized
    ):
        raise _spotify_id_error(f"Not a Spotify track ID or link: {spotify_id}")
    return normalized


def _is_track_link(given: str, normalized: str) -> bool:
    # an album or artist link has a valid-looking ID too, which would be stored
    # as is whenever Spotify can't be asked to reject it
    if given == normalized:
        return True  # a bare ID
    if ":" in given and not re.match(r"https?://", given):
        parts = given.split(":")
    else:
        parts = urlsplit(given).path.split("/")
    return len(parts) >= 2 and parts[-2] == "track"


def _save_reference_recording(
    session: Session,
    mydiary_spotify: Optional[MyDiarySpotify],
    spotify_id: str,
    reject_unknown: bool = True,
) -> None:
    """Upsert the SpotifyTrack row for a PerformSong's Reference Recording.

    Doesn't commit: the row goes in with the PerformSong. If Spotify can't be
    reached, the PerformSong is saved without the row.
    """
    if mydiary_spotify is None:
        logger.warning(f"Spotify not configured; saving {spotify_id} without its track")
        return
    try:
        track = mydiary_spotify.get_track(spotify_id)
    except SpotifyTrackNotFound:
        if reject_unknown:
            raise _spotify_id_error(f"Spotify has no track with ID {spotify_id}")
        logger.warning(f"Spotify has no track {spotify_id}; keeping the ID")
        return
    except SpotifyUnavailable as e:
        logger.warning(f"Spotify unavailable; saving {spotify_id} without its track: {e}")
        return
    mydiary_spotify.save_one_track_but_not_history(track, session=session, commit=False)


@app.post(
    "/performsongs/", operation_id="createPerformSong", response_model=PerformSongRead
)
def create_perform_song(
    *,
    session: Session = Depends(get_session),
    mydiary_spotify: Optional[MyDiarySpotify] = Depends(get_mydiary_spotify_or_none),
    perform_song: PerformSongCreate,
):
    perform_song.spotify_id = _normalize_spotify_id_or_422(perform_song.spotify_id)
    if perform_song.spotify_id:
        _save_reference_recording(session, mydiary_spotify, perform_song.spotify_id)
    db_perform_song = PerformSong.model_validate(perform_song)
    session.add(db_perform_song)
    session.commit()
    session.refresh(db_perform_song)
    return db_perform_song


@app.get("/performsongs/count", operation_id="performSongCount", response_model=int)
async def perform_song__count(*, session: Session = Depends(get_session)):
    stmt = select(func.count(PerformSong.id))
    return session.exec(stmt).one()


@app.get(
    "/performsongs/",
    operation_id="readPerformSongsList",
    response_model=List[PerformSongRead],
)
def read_perform_songs(
    *,
    session: Session = Depends(get_session),
    offset: int = 0,
    limit: int = Query(default=100, lte=5000),
):
    perform_songs = session.exec(select(PerformSong).offset(offset).limit(limit)).all()
    return perform_songs


@app.get(
    "/performsongs/{perform_song_id}",
    operation_id="readPerformSong",
    response_model=PerformSongRead,
)
def read_perform_song(
    *,
    session: Session = Depends(get_session),
    perform_song_id: int,
):
    perform_song = session.get(PerformSong, perform_song_id)
    if not perform_song:
        raise HTTPException(status_code=404, detail="PerformSong not found")
    return perform_song


@app.patch(
    "/performsongs/{perform_song_id}",
    operation_id="updatePerformSong",
    response_model=PerformSongRead,
)
def update_perform_song(
    *,
    session: Session = Depends(get_session),
    mydiary_spotify: Optional[MyDiarySpotify] = Depends(get_mydiary_spotify_or_none),
    perform_song_id: int,
    perform_song: PerformSongUpdate,
):
    db_perform_song = session.get(PerformSong, perform_song_id)
    if not db_perform_song:
        raise HTTPException(status_code=404, detail="PerformSong not found")
    perform_song_data = perform_song.model_dump(exclude_unset=True)
    if "spotify_id" in perform_song_data:
        spotify_id = _normalize_spotify_id_or_422(perform_song_data["spotify_id"])
        perform_song_data["spotify_id"] = spotify_id
        changed = spotify_id != db_perform_song.spotify_id
        # an unchanged ID is looked up only to fill in a missing track row, and
        # isn't rejected if Spotify no longer has it
        if spotify_id and (changed or session.get(SpotifyTrack, spotify_id) is None):
            _save_reference_recording(
                session, mydiary_spotify, spotify_id, reject_unknown=changed
            )
    db_perform_song.sqlmodel_update(perform_song_data)
    session.add(db_perform_song)
    session.commit()
    session.refresh(db_perform_song)
    return db_perform_song


@app.delete("/performsongs/{perform_song_id}", operation_id="deletePerformSong")
def delete_perform_song(
    *, session: Session = Depends(get_session), perform_song_id: int
):
    db_perform_song = session.get(PerformSong, perform_song_id)
    if not db_perform_song:
        raise HTTPException(status_code=404, detail="PerformSong not found")
    songs.delete_song_practice_data(session, perform_song_id)
    session.delete(db_perform_song)
    session.commit()
    return {"ok": True}


def _get_song_or_404(session: Session, perform_song_id: int) -> PerformSong:
    song = session.get(PerformSong, perform_song_id)
    if not song:
        raise HTTPException(status_code=404, detail="PerformSong not found")
    return song


def _get_arrangement_or_404(session: Session, arrangement_id: int) -> SongArrangement:
    arrangement = session.get(SongArrangement, arrangement_id)
    if not arrangement:
        raise HTTPException(status_code=404, detail="Arrangement not found")
    return arrangement


def _levels_read(session: Session, song_id: int) -> List[SectionLevelRead]:
    return [
        SectionLevelRead(section_key=key, **asdict(level))
        for key, level in songs.levels_for_song(session, song_id).items()
    ]


def _run_read(run: PracticeRun, sections) -> PracticeRunRead:
    return PracticeRunRead(
        **run.model_dump(),
        sections=[
            PracticeRunSectionRead(section_key=s.section_key, stumbled=s.stumbled)
            for s in sections
        ],
    )


@app.get(
    "/performsongs/{perform_song_id}/arrangements",
    operation_id="listSongArrangements",
    response_model=List[SongArrangementRead],
)
def list_song_arrangements(
    *, session: Session = Depends(get_session), perform_song_id: int
):
    _get_song_or_404(session, perform_song_id)
    return songs.arrangements_for_song(session, perform_song_id)


@app.post(
    "/performsongs/{perform_song_id}/arrangements",
    operation_id="createSongArrangement",
    response_model=SongArrangementRead,
)
def create_song_arrangement(
    *,
    session: Session = Depends(get_session),
    perform_song_id: int,
    arrangement: SongArrangementCreate,
):
    song = _get_song_or_404(session, perform_song_id)
    try:
        # exclude_unset: a key or capo left out comes from the song, but an
        # explicit null (a cleared field) is kept
        return songs.create_arrangement(
            session, song, **arrangement.model_dump(exclude_unset=True)
        )
    except songs.ArrangementExists as e:
        raise HTTPException(status_code=409, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))


@app.get(
    "/arrangements/{arrangement_id}",
    operation_id="readSongArrangement",
    response_model=SongArrangementRead,
)
def read_song_arrangement(
    *, session: Session = Depends(get_session), arrangement_id: int
):
    return _get_arrangement_or_404(session, arrangement_id)


@app.patch(
    "/arrangements/{arrangement_id}",
    operation_id="updateSongArrangement",
    response_model=SongArrangementRead,
)
def update_song_arrangement(
    *,
    session: Session = Depends(get_session),
    arrangement_id: int,
    arrangement: SongArrangementUpdate,
):
    db_arrangement = _get_arrangement_or_404(session, arrangement_id)
    return songs.update_arrangement(
        session, db_arrangement, arrangement.model_dump(exclude_unset=True)
    )


@app.delete("/arrangements/{arrangement_id}", operation_id="deleteSongArrangement")
def delete_song_arrangement(
    *, session: Session = Depends(get_session), arrangement_id: int
):
    songs.delete_arrangement(session, _get_arrangement_or_404(session, arrangement_id))
    return {"ok": True}


@app.post(
    "/practice/runs", operation_id="createPracticeRun", response_model=PracticeRunRead
)
def create_practice_run(
    *, session: Session = Depends(get_session), run: PracticeRunCreate
):
    _get_song_or_404(session, run.perform_song_id)
    arrangement = None
    if run.arrangement_id is not None:
        arrangement = _get_arrangement_or_404(session, run.arrangement_id)
        if arrangement.perform_song_id != run.perform_song_id:
            raise HTTPException(
                status_code=422, detail="That arrangement belongs to another song"
            )
    try:
        db_run = songs.create_run(
            session,
            run.perform_song_id,
            [(s.section_key, s.stumbled) for s in run.sections],
            arrangement=arrangement,
            practiced_at=run.practiced_at,
            note=run.note,
        )
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))
    return _run_read(db_run, songs.sections_for_runs(session, [db_run.id])[db_run.id])


@app.get(
    "/performsongs/{perform_song_id}/practice/runs",
    operation_id="listPracticeRunsForSong",
    response_model=List[PracticeRunRead],
)
def list_practice_runs_for_song(
    *, session: Session = Depends(get_session), perform_song_id: int
):
    _get_song_or_404(session, perform_song_id)
    runs = songs.runs_for_song(session, perform_song_id)
    sections = songs.sections_for_runs(session, [r.id for r in runs])
    return [_run_read(r, sections[r.id]) for r in runs]


@app.get(
    "/performsongs/{perform_song_id}/practice/levels",
    operation_id="readSectionLevels",
    response_model=List[SectionLevelRead],
)
def read_section_levels(
    *, session: Session = Depends(get_session), perform_song_id: int
):
    _get_song_or_404(session, perform_song_id)
    return _levels_read(session, perform_song_id)


@app.put(
    "/performsongs/{perform_song_id}/practice/levels",
    operation_id="setSectionLevelOverride",
    response_model=List[SectionLevelRead],
)
def set_section_level_override(
    *,
    session: Session = Depends(get_session),
    perform_song_id: int,
    override: SectionLevelOverrideIn,
):
    _get_song_or_404(session, perform_song_id)
    try:
        songs.set_override(session, perform_song_id, override.section_key, override.level)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))
    return _levels_read(session, perform_song_id)


@app.delete(
    "/performsongs/{perform_song_id}/practice/levels",
    operation_id="clearSectionLevelOverride",
    response_model=List[SectionLevelRead],
)
def clear_section_level_override(
    *,
    session: Session = Depends(get_session),
    perform_song_id: int,
    section_key: str,
):
    _get_song_or_404(session, perform_song_id)
    songs.clear_override(session, perform_song_id, section_key)
    return _levels_read(session, perform_song_id)


@app.post(
    "/performsongs/{perform_song_id}/practice/rename",
    operation_id="renamePracticeSection",
    response_model=SectionRenameResult,
)
def rename_practice_section(
    *,
    session: Session = Depends(get_session),
    perform_song_id: int,
    rename: SectionRename,
):
    _get_song_or_404(session, perform_song_id)
    moved = songs.rename_section(
        session, perform_song_id, rename.from_key, rename.to_key
    )
    return SectionRenameResult(moved=moved)


@app.get(
    "/practice/learning",
    operation_id="listLearningSongs",
    response_model=List[LearningSongRead],
)
def list_learning_songs(*, session: Session = Depends(get_session)):
    """The learning queue: never-practiced songs first, then the longest idle."""
    queue = session.exec(
        select(PerformSong).where(PerformSong.learned == False)  # noqa: E712
    ).all()
    rows = []
    for song in queue:
        arrangements = songs.arrangements_for_song(session, song.id)
        by_instrument = {a.instrument: a for a in arrangements}
        primary = by_instrument.get("guitar") or (arrangements[0] if arrangements else None)
        rows.append(
            LearningSongRead(
                song=PerformSongRead.model_validate(song),
                instruments=[a.instrument for a in arrangements],
                sheet=primary.sheet if primary else None,
                levels=_levels_read(session, song.id),
                last_practiced_at=songs.last_practiced(session, song.id),
            )
        )
    rows.sort(
        key=lambda r: (
            r.last_practiced_at is not None,
            r.last_practiced_at or datetime.min,
            r.song.name.lower(),
        )
    )
    return rows


def _spotify_duration_s(spotify_id: str) -> Optional[float]:
    # best effort: without a duration the LRCLIB match is only looser
    try:
        from .spotify_connector import MyDiarySpotify

        return MyDiarySpotify().sp.track(spotify_id)["duration_ms"] / 1000
    except Exception as e:
        logger.warning(f"no Spotify duration for {spotify_id}: {e}")
        return None


@app.get(
    "/performsongs/{perform_song_id}/lyrics/lrclib",
    operation_id="lookupLrclibLyrics",
    response_model=LrclibLyricsRead,
)
def lookup_lrclib_lyrics(
    *, session: Session = Depends(get_session), perform_song_id: int
):
    song = _get_song_or_404(session, perform_song_id)
    duration = _spotify_duration_s(song.spotify_id) if song.spotify_id else None
    try:
        found = lrclib_connector.fetch_lyrics(song.name, song.artist_name, duration)
    except requests.RequestException as e:
        raise HTTPException(status_code=502, detail=f"LRCLIB lookup failed: {e}")
    if found is None:
        raise HTTPException(status_code=404, detail="No lyrics found on LRCLIB")
    return LrclibLyricsRead(**asdict(found))


@app.post("/dogs/", operation_id="createDog", response_model=DogRead)
def create_dog(*, session: Session = Depends(get_session), dog: DogCreate):
    db_dog = Dog.model_validate(dog)
    session.add(db_dog)
    session.commit()
    session.refresh(db_dog)
    return db_dog


@app.get("/dogs/", operation_id="readDogsList", response_model=List[DogRead])
def read_dogs(
    *,
    session: Session = Depends(get_session),
    offset: int = 0,
    limit: int = Query(default=100, lte=1000),
):
    dogs = session.exec(select(Dog).offset(offset).limit(limit)).all()
    return dogs


@app.get("/dogs/{dog_id}", operation_id="readDog", response_model=DogRead)
def read_dog(
    *,
    session: Session = Depends(get_session),
    dog_id: int,
):
    dog = session.get(Dog, dog_id)
    if not dog:
        raise HTTPException(status_code=404, detail="Dog not found")
    return dog


@app.patch("/dogs/{dog_id}", operation_id="updateDog", response_model=DogRead)
def update_dog(
    *,
    session: Session = Depends(get_session),
    dog_id: int,
    dog: DogUpdate,
):
    db_dog = session.get(Dog, dog_id)
    if not db_dog:
        raise HTTPException(status_code=404, detail="Dog not found")
    dog_data = dog.model_dump(exclude_unset=True)
    for k, v in dog_data.items():
        setattr(db_dog, k, v)
    session.add(db_dog)
    session.commit()
    session.refresh(db_dog)
    return db_dog


@app.delete("/dogs/{dog_id}", operation_id="deleteDog")
def delete_dog(*, session: Session = Depends(get_session), dog_id: int):
    db_dog = session.get(Dog, dog_id)
    if not db_dog:
        raise HTTPException(status_code=404, detail="Dog not found")
    session.delete(db_dog)
    session.commit()
    return {"ok": True}


@app.post("/recipes/", operation_id="createRecipe", response_model=RecipeRead)
def create_recipe(*, session: Session = Depends(get_session), recipe: RecipeCreate):
    db_recipe = Recipe.model_validate(recipe)
    session.add(db_recipe)
    session.commit()
    session.refresh(db_recipe)
    return db_recipe


@app.get("/recipes/", operation_id="readRecipesList", response_model=RecipeRead)
def read_recipes(
    *,
    session: Session = Depends(get_session),
    offset: int = 0,
    limit: int = Query(default=100, lte=1000),
):
    recipes = session.exec(select(Recipe).offset(offset).limit(limit)).all()
    return recipes


@app.get(
    "/tzchange/",
    operation_id="readTimeZoneChangeList",
    response_model=List[TimeZoneChange],
)
def read_timezonechange(
    *,
    session: Session = Depends(get_session),
    offset: int = 0,
    limit: int = Query(default=100, lte=1000),
):
    tz_changes = session.exec(select(TimeZoneChange).offset(offset).limit(limit)).all()
    return sorted(tz_changes, key=lambda x: x.changed_at)


@app.post(
    "/tzchange/", operation_id="createTimeZoneChange", response_model=TimeZoneChange
)
def create_timezonechange(
    *, session: Session = Depends(get_session), dt: str, tz_before: str, tz_after: str
):
    dt_str = dt.split("Z")[0]
    dt_resolved = pendulum.parse(dt_str, tz=tz_after)
    tz_change = TimeZoneChange.model_validate(
        {
            "changed_at": dt_resolved.in_timezone("UTC"),
            "tz_before": tz_before,
            "tz_after": tz_after,
        }
    )
    session.add(tz_change)
    session.commit()
    session.refresh(tz_change)
    return tz_change


def _miss_read(miss: SpellingBeeMiss) -> SpellingBeeMissRead:
    return SpellingBeeMissRead(
        **miss.model_dump(), is_pangram=spelling_bee.is_pangram(miss.word)
    )


def _date_consistency(
    session: Session,
    puzzle_date: date,
    existing: Set[str],
    incoming: List[str],
    payload: Optional[SpellingBeeMissBulkCreate] = None,
) -> spelling_bee.Consistency:
    """Check a date's whole word list, existing plus incoming, as one puzzle."""
    center = payload.center_letter if payload else None
    outer = payload.outer_letters if payload else None
    if not center or not outer:
        puzzle = session.get(SpellingBeePuzzle, puzzle_date)
        if puzzle:
            center, outer = puzzle.center_letter, puzzle.outer_letters
    return spelling_bee.check_consistency(
        sorted(existing) + [w for w in incoming if w not in existing],
        center_letter=center,
        outer_letters=outer,
    )


@app.post(
    "/spellingbee/misses/",
    operation_id="createSpellingBeeMisses",
    response_model=SpellingBeeMissBulkResult,
)
def create_spelling_bee_misses(
    *, session: Session = Depends(get_session), payload: SpellingBeeMissBulkCreate
):
    valid, invalid = spelling_bee.validate_words(payload.words)

    existing = set(
        session.exec(
            select(SpellingBeeMiss.word).where(
                SpellingBeeMiss.puzzle_date == payload.puzzle_date
            )
        ).all()
    )

    # a date is one puzzle. filing a second day's answers under it silently
    # breaks the hive and the letter counts, so refuse rather than warn.
    consistency = _date_consistency(
        session, payload.puzzle_date, existing, valid, payload
    )
    if not consistency.ok:
        raise HTTPException(
            status_code=409,
            detail=(
                "These words can't all be from the puzzle already recorded for "
                f"{payload.puzzle_date}. " + " ".join(consistency.problems)
            ),
        )
    now = pendulum.now().in_timezone("UTC")
    created = []
    skipped = []
    for word in valid:
        if word in existing:
            skipped.append(word)
            continue
        miss = SpellingBeeMiss(
            puzzle_date=payload.puzzle_date, word=word, created_at=now
        )
        session.add(miss)
        created.append(miss)

    # letters are optional, and only recorded when the caller bothered to
    if payload.center_letter and payload.outer_letters:
        _upsert_puzzle(
            session, payload.puzzle_date, payload.center_letter, payload.outer_letters
        )

    session.commit()
    for miss in created:
        session.refresh(miss)

    return SpellingBeeMissBulkResult(
        puzzle_date=payload.puzzle_date,
        created=[_miss_read(m) for m in created],
        skipped=skipped,
        invalid=invalid,
    )


@app.post(
    "/spellingbee/misses/check",
    operation_id="previewSpellingBeeMisses",
    response_model=SpellingBeeAddPreview,
)
def preview_spelling_bee_misses(
    *, session: Session = Depends(get_session), payload: SpellingBeeMissBulkCreate
):
    """Dry run of an add, so the form can warn before it writes anything."""
    valid, invalid = spelling_bee.validate_words(payload.words)
    existing = set(
        session.exec(
            select(SpellingBeeMiss.word).where(
                SpellingBeeMiss.puzzle_date == payload.puzzle_date
            )
        ).all()
    )
    new_words = [w for w in valid if w not in existing]
    duplicates = [w for w in valid if w in existing]

    consistency = _date_consistency(
        session, payload.puzzle_date, existing, valid, payload
    )
    combined = sorted(existing) + new_words

    missed_on_other_dates = dict.fromkeys(valid, 0)
    if valid:
        rows = session.exec(
            select(SpellingBeeMiss.word, func.count())
            .where(
                SpellingBeeMiss.word.in_(valid),
                SpellingBeeMiss.puzzle_date != payload.puzzle_date,
            )
            .group_by(SpellingBeeMiss.word)
        ).all()
        missed_on_other_dates.update(dict(rows))
    per_word = (
        select(func.count().label("n"))
        .select_from(SpellingBeeMiss)
        .group_by(SpellingBeeMiss.word)
        .subquery()
    )
    max_times_missed = session.exec(select(func.max(per_word.c.n))).one() or 0

    return SpellingBeeAddPreview(
        puzzle_date=payload.puzzle_date,
        existing_words=sorted(existing),
        new_words=new_words,
        duplicate_words=duplicates,
        invalid_words=invalid,
        conflict=not consistency.ok,
        problems=list(consistency.problems),
        combined_letters=list(consistency.letters),
        center_candidates=list(consistency.center_candidates),
        groups=spelling_bee.split_by_puzzle(combined) if not consistency.ok else [],
        missed_on_other_dates=missed_on_other_dates,
        max_times_missed=max_times_missed,
    )


@app.get(
    "/spellingbee/misses/",
    operation_id="readSpellingBeeMissesList",
    response_model=List[SpellingBeeMissRead],
)
def read_spelling_bee_misses(
    *,
    session: Session = Depends(get_session),
    puzzle_date: Optional[date] = None,
    offset: int = 0,
    limit: int = Query(default=500, lte=5000),
):
    stmt = select(SpellingBeeMiss)
    if puzzle_date:
        stmt = stmt.where(SpellingBeeMiss.puzzle_date == puzzle_date)
    misses = session.exec(stmt.offset(offset).limit(limit)).all()
    return [_miss_read(m) for m in misses]


@app.get(
    "/spellingbee/words/",
    operation_id="readSpellingBeeWordsList",
    response_model=List[SpellingBeeWordRead],
)
def read_spelling_bee_words(
    *,
    session: Session = Depends(get_session),
    min_misses: int = Query(default=1, ge=1),
    offset: int = 0,
    limit: int = Query(default=1000, lte=5000),
):
    """Every distinct word, rolled up across the days it was missed.

    Aggregated in Python rather than SQL: the volume is a handful of words a
    day, and the per-word list of dates would need group_concat and
    string-splitting to come back out of a GROUP BY.
    """
    misses = session.exec(select(SpellingBeeMiss)).all()
    definitions = {
        d.word: d for d in session.exec(select(SpellingBeeDefinition)).all()
    }

    by_word: Dict[str, List[SpellingBeeMiss]] = {}
    for miss in misses:
        by_word.setdefault(miss.word, []).append(miss)

    words = []
    for word, word_misses in by_word.items():
        if len(word_misses) < min_misses:
            continue
        word_misses = sorted(word_misses, key=lambda m: m.puzzle_date)
        definition = definitions.get(word)
        words.append(
            SpellingBeeWordRead(
                word=word,
                times_missed=len(word_misses),
                first_missed=word_misses[0].puzzle_date,
                last_missed=word_misses[-1].puzzle_date,
                misses=[
                    SpellingBeeWordMiss(id=m.id, puzzle_date=m.puzzle_date)
                    for m in word_misses
                ],
                is_pangram=spelling_bee.is_pangram(word),
                definition=definition.definition if definition else None,
                part_of_speech=definition.part_of_speech if definition else None,
            )
        )

    # most-missed first -- those are the ones worth practising
    words.sort(key=lambda w: (-w.times_missed, w.word))
    return words[offset : offset + limit]


@app.get(
    "/spellingbee/hives/",
    operation_id="readSpellingBeeHivesList",
    response_model=List[SpellingBeeHiveRead],
)
def read_spelling_bee_hives(
    *,
    session: Session = Depends(get_session),
    min_words: int = Query(default=3, ge=1),
    limit: int = Query(default=500, lte=5000),
):
    """One playable board per recorded day, newest first."""
    misses = session.exec(select(SpellingBeeMiss)).all()
    puzzles = {p.puzzle_date: p for p in session.exec(select(SpellingBeePuzzle)).all()}

    by_date: Dict[date, List[str]] = {}
    for miss in misses:
        by_date.setdefault(miss.puzzle_date, []).append(miss.word)

    hives = []
    for puzzle_date, words in by_date.items():
        puzzle = puzzles.get(puzzle_date)
        hive = spelling_bee.derive_hive(
            puzzle_date,
            words,
            center_letter=puzzle.center_letter if puzzle else None,
            outer_letters=puzzle.outer_letters if puzzle else None,
        )
        if not hive.words:
            continue
        # min_words guards against a board that is mostly invented padding.
        # recorded letters are exact however few words there are, so they're
        # trustworthy regardless.
        if len(words) < min_words and not hive.exact:
            continue
        hives.append(
            SpellingBeeHiveRead(
                puzzle_date=hive.puzzle_date,
                center_letter=hive.center_letter,
                outer_letters=list(hive.outer_letters),
                exact=hive.exact,
                words=list(hive.words),
                pangrams=list(hive.pangrams),
                warnings=list(hive.warnings),
            )
        )

    hives.sort(key=lambda h: h.puzzle_date, reverse=True)
    return hives[:limit]


@app.get(
    "/spellingbee/puzzles/",
    operation_id="readSpellingBeePuzzlesList",
    response_model=List[SpellingBeePuzzleRead],
)
def read_spelling_bee_puzzles(
    *,
    session: Session = Depends(get_session),
    offset: int = 0,
    limit: int = Query(default=500, lte=5000),
):
    puzzles = session.exec(select(SpellingBeePuzzle).offset(offset).limit(limit)).all()
    return sorted(puzzles, key=lambda p: p.puzzle_date, reverse=True)


@app.patch(
    "/spellingbee/misses/{miss_id}",
    operation_id="updateSpellingBeeMiss",
    response_model=SpellingBeeMissRead,
)
def update_spelling_bee_miss(
    *,
    session: Session = Depends(get_session),
    miss_id: int,
    miss: SpellingBeeMissUpdate,
):
    db_miss = session.get(SpellingBeeMiss, miss_id)
    if not db_miss:
        raise HTTPException(status_code=404, detail="SpellingBeeMiss not found")
    miss_data = miss.model_dump(exclude_unset=True)
    if miss_data.get("word"):
        miss_data["word"] = spelling_bee.normalize_word(miss_data["word"])
    old_date = db_miss.puzzle_date
    db_miss.sqlmodel_update(miss_data)
    session.add(db_miss)
    if db_miss.puzzle_date != old_date:
        _drop_letters_if_date_empty(session, old_date)
    session.commit()
    session.refresh(db_miss)
    return _miss_read(db_miss)


@app.delete("/spellingbee/misses/{miss_id}", operation_id="deleteSpellingBeeMiss")
def delete_spelling_bee_miss(
    *, session: Session = Depends(get_session), miss_id: int
):
    db_miss = session.get(SpellingBeeMiss, miss_id)
    if not db_miss:
        raise HTTPException(status_code=404, detail="SpellingBeeMiss not found")
    session.delete(db_miss)
    _drop_letters_if_date_empty(session, db_miss.puzzle_date)
    session.commit()
    return {"ok": True}


class SpellingBeeMissBulkDelete(SQLModel):
    ids: List[int]


class SpellingBeeMissBulkDeleteResult(SQLModel):
    deleted: int


@app.post(
    "/spellingbee/misses/delete",
    operation_id="deleteSpellingBeeMisses",
    response_model=SpellingBeeMissBulkDeleteResult,
)
def delete_spelling_bee_misses(
    *, session: Session = Depends(get_session), payload: SpellingBeeMissBulkDelete
):
    """Remove several misses at once, all or none.

    For undoing a batch filed under the wrong date. A POST, because a DELETE
    with a body isn't something every client sends.
    """
    ids = set(payload.ids)
    misses = session.exec(select(SpellingBeeMiss).where(SpellingBeeMiss.id.in_(ids))).all()
    if len(misses) != len(ids):
        missing = sorted(ids - {m.id for m in misses})
        raise HTTPException(
            status_code=404, detail=f"SpellingBeeMiss not found: {missing}"
        )
    for miss in misses:
        session.delete(miss)
    for puzzle_date in {m.puzzle_date for m in misses}:
        _drop_letters_if_date_empty(session, puzzle_date)
    session.commit()
    return SpellingBeeMissBulkDeleteResult(deleted=len(misses))


def _drop_letters_if_date_empty(session: Session, puzzle_date: date) -> None:
    """Forget a date's recorded letters once no missed words are left on it.

    Letters left on an empty date still feed the consistency check, so a later
    add for that date would be judged against a puzzle that has no words left,
    as happens when words filed under the wrong date are removed by hand.
    """
    session.flush()
    remaining = session.exec(
        select(SpellingBeeMiss.id).where(SpellingBeeMiss.puzzle_date == puzzle_date)
    ).first()
    if remaining is None:
        puzzle = session.get(SpellingBeePuzzle, puzzle_date)
        if puzzle:
            session.delete(puzzle)


def _upsert_puzzle(
    session: Session, puzzle_date: date, center_letter: str, outer_letters: str
) -> SpellingBeePuzzle:
    center = spelling_bee.normalize_word(center_letter)
    outer = spelling_bee.normalize_word(outer_letters)
    # note that S is perfectly legal here. it's rare in real puzzles, which is
    # why it's never *guessed* when deriving a hive, but a recorded S puzzle
    # must be storable.
    if len(center) != 1 or len(outer) != spelling_bee.HIVE_SIZE - 1:
        raise HTTPException(
            status_code=422,
            detail="A puzzle needs one center letter and six outer letters",
        )
    if len({center} | set(outer)) != spelling_bee.HIVE_SIZE:
        raise HTTPException(
            status_code=422, detail="The seven letters must all be different"
        )

    db_puzzle = session.get(SpellingBeePuzzle, puzzle_date)
    if db_puzzle:
        db_puzzle.center_letter = center
        db_puzzle.outer_letters = outer
    else:
        db_puzzle = SpellingBeePuzzle(
            puzzle_date=puzzle_date,
            center_letter=center,
            outer_letters=outer,
            created_at=pendulum.now().in_timezone("UTC"),
        )
    session.add(db_puzzle)
    return db_puzzle


@app.put(
    "/spellingbee/puzzles/{puzzle_date}",
    operation_id="upsertSpellingBeePuzzle",
    response_model=SpellingBeePuzzleRead,
)
def upsert_spelling_bee_puzzle(
    *,
    session: Session = Depends(get_session),
    puzzle_date: date,
    puzzle: SpellingBeePuzzleUpsert,
):
    db_puzzle = _upsert_puzzle(
        session, puzzle_date, puzzle.center_letter, puzzle.outer_letters
    )
    session.commit()
    session.refresh(db_puzzle)
    return db_puzzle


@app.post(
    "/spellingbee/definitions/{word}",
    operation_id="fetchSpellingBeeDefinition",
    response_model=SpellingBeeDefinitionRead,
)
def fetch_spelling_bee_definition(
    *,
    session: Session = Depends(get_session),
    word: str,
    refresh: bool = False,
):
    """Look a word up, caching the answer -- including "not found"."""
    word = spelling_bee.normalize_word(word)
    if not word:
        raise HTTPException(status_code=422, detail="No word given")

    db_definition = session.get(SpellingBeeDefinition, word)
    if db_definition and not refresh:
        return db_definition

    definition, part_of_speech = fetch_definition(word)
    if db_definition:
        db_definition.definition = definition
        db_definition.part_of_speech = part_of_speech
        db_definition.fetched_at = pendulum.now().in_timezone("UTC")
    else:
        db_definition = SpellingBeeDefinition(
            word=word,
            definition=definition,
            part_of_speech=part_of_speech,
            fetched_at=pendulum.now().in_timezone("UTC"),
        )
    session.add(db_definition)
    session.commit()
    session.refresh(db_definition)
    return db_definition


@app.get("/generate_openapi_json")
def send_api_json():
    return app.openapi()


### Experimental


@app.get("/experimental/get_spotify_playlist")
def experimental_get_spotify_playlist(playlist_id: str):
    from mydiary.spotify_connector import MyDiarySpotify, normalize_spotify_id

    mydiary_spotify = MyDiarySpotify()
    playlist_id = normalize_spotify_id(playlist_id)
    playlist = mydiary_spotify.sp.playlist(playlist_id)
    tracks = playlist["tracks"]
    tracks_items = tracks["items"]
    while tracks["next"]:
        tracks = mydiary_spotify.sp.next(tracks)
        tracks_items = tracks["items"]
        playlist["tracks"]["items"] += tracks_items
    return playlist


@app.get("/experimental/get_spotify_audio_features")
def experimental_get_spotify_audio_features(track_id: str):
    from mydiary.spotify_connector import MyDiarySpotify, normalize_spotify_id

    mydiary_spotify = MyDiarySpotify()
    track_id = normalize_spotify_id(track_id)
    return mydiary_spotify.sp.audio_features(track_id)


@app.get("/experimental/lifespan")
def experimental_lifespan():
    # f = io.StringIO()
    # scheduler.export_jobs(f)
    # f.seek(0)
    # txt = f.read()
    # logger.info(txt)
    # return json.loads(txt)
    print(pendulum.now())
    scheduler.print_jobs()


@app.get("/experimental/joplinevents")
def joplinevents(mydiary_joplin: MyDiaryJoplin = Depends(get_joplin_client)):

    # params = {
    #     "token": mydiary_joplin.token,
    #     "cursor": pendulum.now().subtract(days=100).int_timestamp,
    # }
    # r = requests.get(f"{mydiary_joplin.base_url}/events", params=params)
    # return r.json()
    fields = [
        "id",
        "parent_id",
        "title",
        "body",
        "created_time",
        "updated_time",
        "source",
    ]
    params = {
        "token": mydiary_joplin.token,
        "fields": fields,
        "query": "updated:20241220",
        "limit": 25,
        "order_by": "updated_time",
        "order_dir": "DESC",
    }
    # r = requests.get(f"{mydiary_joplin.base_url}/notes", params=params)
    r = requests.get(f"{mydiary_joplin.base_url}/search", params=params)
    return r.json()
    # items = r.json()["items"]
    # dt = pendulum.now().subtract(days=10)
    # return {
    #     # "items": [item for item in items if int(item["updated_time"])//1000>dt.int_timestamp],
    #     "items": items,
    #     "dt": dt.int_timestamp,
    #     "has_more": r.json().get("has_more", False)
    # }


if __name__ == "__main__":
    uvicorn.run(
        "mydiary.api:app",
        proxy_headers=True,
        host="0.0.0.0",
        reload=True,
        port=8888,
        timeout_keep_alive=120,
        log_level="debug",
        access_log=True,
    )
