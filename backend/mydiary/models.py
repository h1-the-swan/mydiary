from re import S
from typing import Any, List, Dict, Tuple, Union, Optional
from enum import Enum, IntEnum
from requests import Response
import json
import hashlib
import pendulum
from sqlmodel import DateTime, Field, Relationship, SQLModel
from pydantic import validator, PrivateAttr
from datetime import datetime, date
from pendulum import now
from pathlib import Path

from sqlalchemy import Enum as SAEnum, event, Index, UniqueConstraint
from sqlalchemy.orm import reconstructor
from sqlalchemy.orm.attributes import set_committed_value

from .core import get_hash_from_txt
from .hashtags import tag_key
from .markdown_edits import MarkdownDoc
from .photo_source import PhotoKind

import logging

root_logger = logging.getLogger()
logger = root_logger.getChild(__name__)


def make_markdown_table_header(columns: List[str]) -> str:
    sep = " | "
    header = sep.join(columns)
    header_sep = sep.join(["---"] * len(columns))
    return "\n".join([header, header_sep])


class SpotifyTrackBase(SQLModel):
    spotify_id: str = Field(primary_key=True)
    name: str = Field(index=True)
    artist_name: str = Field(index=True)
    uri: str = Field(index=True)

    @staticmethod
    def parse_track(t: Dict) -> Dict:
        # Parse a spotify track from the Spotify API
        if "track" in t:
            track_data = t["track"]
        else:
            track_data = t
        return {
            "track_id": track_data["id"],
            "track_name": track_data["name"],
            "track_artist": ", ".join(
                [artist["name"] for artist in track_data["artists"]]
            ),
            "track_uri": track_data["uri"],
        }

    @classmethod
    def from_spotify_track(cls, t: Dict) -> "SpotifyTrack":
        track_data = cls.parse_track(t)
        return cls(
            spotify_id=track_data["track_id"],
            name=track_data["track_name"],
            artist_name=track_data["track_artist"],
            uri=track_data["track_uri"],
        )

    def update_track_data(self, t: Dict) -> "SpotifyTrack":
        track_data = self.parse_track(t)
        # self.spotify_id=track_data["track_id"],
        self.name = track_data["track_name"]
        self.artist_name = track_data["track_artist"]
        self.uri = track_data["track_uri"]
        return self


class SpotifyTrack(SpotifyTrackBase, table=True):
    track_history: List["SpotifyTrackHistory"] = Relationship(back_populates="track")
    audio_features: "SpotifyTrackAudioFeatures" = Relationship(back_populates="track")


class SpotifyContextTypeEnum(IntEnum):
    album = 0
    playlist = 1
    artist = 2


class SpotifyTrackHistoryBase(SQLModel):
    id: Optional[int] = Field(default=None, primary_key=True)
    played_at: datetime = Field(
        index=True, sa_type=DateTime
    )  # stored in the database in UTC timezone
    context_uri: Optional[str] = Field(default=None, index=True)
    context_name: Optional[str] = Field(default=None, index=True)
    # context_type: Optional[SpotifyContextTypeEnum]
    context_type: Optional[int] = Field(default=None)

    spotify_id: str = Field(foreign_key="spotifytrack.spotify_id", index=True)

    @classmethod
    def from_spotify_track(cls, t: Dict) -> "SpotifyTrackHistoryBase":
        # Parse a spotify track from the Spotify API
        played_at = t.get("played_at", None)
        if played_at is not None:
            played_at = pendulum.parse(played_at)
        if "track" in t:
            track_data = t["track"]
        else:
            track_data = t
        track_id = track_data["id"]
        track_context = t.get("context", None)
        context_uri = track_context["uri"] if track_context else None
        return cls(
            spotify_id=track_id,
            played_at=played_at,
            context_uri=context_uri,
        )


class SpotifyTrackHistory(SpotifyTrackHistoryBase, table=True):
    __table_args__ = (
        UniqueConstraint("spotify_id", "played_at", name="uix_track_datetime"),
    )
    track: SpotifyTrack = Relationship(
        back_populates="track_history", sa_relationship_kwargs={"lazy": "joined"}
    )


class SpotifyTrackHistoryFrozen(SQLModel):
    id: int
    played_at: datetime
    context_uri: Optional[str]
    context_name: Optional[str]
    # context_type: Optional[SpotifyContextTypeEnum]
    context_type: Optional[int]
    track: SpotifyTrack

    def to_markdown(self, timezone=None) -> str:
        if self.played_at:
            played_at = pendulum.instance(self.played_at)
            if timezone:
                played_at = played_at.in_timezone(timezone)
            played_at = f"{played_at:%H:%M:%S}"
        else:
            played_at = ""

        if self.context_uri:
            context = f"[{self.context_name}]({self.context_uri})"
        else:
            context = ""
        return f"[{self.track.name}]({self.track.uri}) | {self.track.artist_name} | {played_at} | {context}"


# class SpotifyTrackHistory(SQLModel):
#     __table_args__ = (UniqueConstraint('spotify_id', 'played_at', name="uix_track_datetime"),)
#     id: Optional[int] = Field(default=None, primary_key=True)
#     spotify_id: str
#     played_at: datetime


class SpotifyTrackAudioFeaturesBase(SQLModel):
    spotify_id: str = Field(primary_key=True, foreign_key="spotifytrack.spotify_id")
    acousticness: float = Field(index=True)
    danceability: float = Field(index=True)
    duration_ms: int = Field(index=True)
    energy: float = Field(index=True)
    instrumentalness: float = Field(index=True)
    key: int = Field(
        index=True
    )  # uses standard Pitch Class notation. e.g. 0 = C, 1 = C#/Db, -1 means no key detected
    liveness: float = Field(index=True)
    mode: int = Field(index=True)  # Major is 1, minor is 0
    speechiness: float = Field(index=True)
    tempo: float = Field(index=True)  # in BPM
    time_signature: int = Field(
        index=True
    )  # The time signature ranges from 3 to 7 indicating time signatures of "3/4", to "7/4".
    valence: float = Field(index=True)  # higher values mean happy, cheerful, euphoric
    updated_at: datetime = Field(
        index=True, sa_type=DateTime
    )  # stored in the database in UTC timezone

    @classmethod
    def from_api_response(cls, resp: Dict | List) -> "SpotifyTrackAudioFeatures":
        if isinstance(resp, list):
            resp = resp[0]
        spotify_id = resp.get("id")
        resp["spotify_id"] = spotify_id
        return cls(**resp)


class SpotifyTrackAudioFeatures(SpotifyTrackAudioFeaturesBase, table=True):
    track: SpotifyTrack = Relationship(
        back_populates="audio_features", sa_relationship_kwargs={"lazy": "joined"}
    )


class PerformSongBase(SQLModel):
    name: str = Field(index=True)
    artist_name: Optional[str] = Field(default=None, index=True)
    learned: bool = Field(default=True, index=True)
    spotify_id: Optional[str] = Field(
        foreign_key="spotifytrack.spotify_id", default=None, index=True
    )
    notes: Optional[str] = Field(default=None)
    perform_url: Optional[str] = Field(default=None)
    added_date: Optional[date] = Field(default=None, index=True)
    key: Optional[str] = Field(default=None, index=True)  # musical key of the song
    capo: Optional[int] = Field(default=None, index=True)  # fret of capo (0 if no capo)
    lyrics: Optional[str] = Field(default=None)
    learned_date: Optional[date] = Field(default=None, index=True)


class PerformSong(PerformSongBase, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)


class SongArrangementBase(SQLModel):
    # one instrument's version of a song. `key` is what it sounds in; the chords
    # written in `sheet` (ChordPro text, parsed only by the frontend) are the
    # shapes fingered, so with a capo the two differ
    perform_song_id: int = Field(foreign_key="performsong.id", index=True)
    instrument: str = Field(index=True)  # "guitar" or "ukulele"
    key: Optional[str] = Field(default=None)
    capo: Optional[int] = Field(default=None)  # fret, 0 for none
    sheet: str = Field(default="")
    # where the sheet started: paste, lrclib, manual, or copied:<arrangement id>
    source: str = Field(default="manual")


class SongArrangement(SongArrangementBase, table=True):
    __table_args__ = (
        UniqueConstraint(
            "perform_song_id", "instrument", name="uix_songarrangement_song_instrument"
        ),
    )
    id: Optional[int] = Field(default=None, primary_key=True)
    created_at: datetime = Field(
        sa_type=DateTime
    )  # stored in the database in UTC timezone
    updated_at: datetime = Field(
        sa_type=DateTime
    )  # stored in the database in UTC timezone


class PracticeRunBase(SQLModel):
    # one play-through (or part of one), recorded by the after-run check
    perform_song_id: int = Field(foreign_key="performsong.id", index=True)
    # null for practice away from the instrument ("lyrics only"), and for runs
    # whose arrangement was later deleted -- the run still belongs to the song
    arrangement_id: Optional[int] = Field(
        default=None, foreign_key="songarrangement.id", index=True
    )
    instrument: Optional[str] = Field(default=None)
    practiced_at: datetime = Field(
        index=True, sa_type=DateTime
    )  # stored in the database in UTC timezone
    note: Optional[str] = Field(default=None)


class PracticeRun(PracticeRunBase, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)


class PracticeRunSection(SQLModel, table=True):
    # one row per section actually played; a section skipped gets no row, so it
    # neither helps nor hurts that section's level. keyed by the section label
    # as written in the sheet, which is shared by all of a song's arrangements
    run_id: int = Field(foreign_key="practicerun.id", primary_key=True)
    section_key: str = Field(primary_key=True)
    stumbled: bool = Field(default=False)
    position: int = Field(default=0)  # order in the sheet, for the diary line


class SectionLevelOverride(SQLModel, table=True):
    # a level set by hand. the level rules continue from it with the runs
    # recorded after set_at (see song_practice.py)
    perform_song_id: int = Field(foreign_key="performsong.id", primary_key=True)
    section_key: str = Field(primary_key=True)
    level: str
    set_at: datetime = Field(sa_type=DateTime)  # stored in the database in UTC timezone


class PocketStatusEnum(IntEnum):
    UNREAD = 0
    ARCHIVED = 1
    SHOULD_BE_DELETED = 2


class PocketArticleBase(SQLModel):
    given_title: str = Field(index=True)
    resolved_title: str = Field(index=True)
    url: str
    favorite: bool = Field(index=True)
    status: PocketStatusEnum = Field(index=True)
    time_added: Optional[datetime] = Field(default=None, index=True, sa_type=DateTime)
    time_updated: Optional[datetime] = Field(default=None, index=True, sa_type=DateTime)
    time_read: Optional[datetime] = Field(default=None, index=True, sa_type=DateTime)
    time_favorited: Optional[datetime] = Field(
        default=None, index=True, sa_type=DateTime
    )
    listen_duration_estimate: Optional[int] = Field(default=None, index=True)
    word_count: Optional[int] = Field(default=None, index=True)
    top_image_url: Optional[str] = Field(default=None)
    raindrop_id: Optional[int] = Field(default=None, index=True)
    time_pocket_raindrop_sync: Optional[datetime] = Field(
        default=None, index=True, sa_type=DateTime
    )
    time_last_api_sync: Optional[datetime] = Field(
        default=None, index=True, sa_type=DateTime
    )

    # private attributes -- not included in the database table
    _pocket_item: Optional[Dict] = PrivateAttr()
    # tag names as Pocket exported them; persisted as TagLinks with
    # source="pocket" by MyDiaryPocket.save_articles_to_database
    _pocket_tags: List[str] = PrivateAttr(default_factory=list)

    @property
    def pocket_tags(self) -> List[str]:
        return list(self._pocket_tags)

    @property
    def pocket_url(self) -> str:
        return f"https://getpocket.com/read/{self.id}"

    @property
    def archived(self) -> bool:
        return self.status == PocketStatusEnum.ARCHIVED

    def to_markdown(self) -> str:
        if self.resolved_title:
            title = self.resolved_title
        elif self.given_title:
            title = self.given_title
        else:
            title = "Unknown title"
        pocket_link = f"[Pocket link]({self.pocket_url})"
        return f"[{title}]({self.url}) ({pocket_link})"


class PocketArticle(PocketArticleBase, table=True):
    id: int = Field(primary_key=True)

    @classmethod
    def from_pocket_item(cls, item: Dict) -> "PocketArticle":
        # Parse a Pocket article item in the (now defunct) Pocket API format
        id = item["item_id"]
        given_title = item.get("given_title", "")
        resolved_title = item.get("resolved_title", "")
        url = item.get("resolved_url", "")
        favorite = bool(int(item.get("favorite", "0")))
        status = int(item["status"])
        time_added = (
            datetime.fromtimestamp(int(item["time_added"]))
            if "time_added" in item and int(item["time_added"]) != 0
            else None
        )
        time_updated = (
            datetime.fromtimestamp(int(item["time_updated"]))
            if "time_updated" in item and int(item["time_updated"]) != 0
            else None
        )
        time_read = (
            datetime.fromtimestamp(int(item["time_read"]))
            if "time_read" in item and int(item["time_read"]) != 0
            else None
        )
        time_favorited = (
            datetime.fromtimestamp(int(item["time_favorited"]))
            if "time_favorited" in item and int(item["time_favorited"]) != 0
            else None
        )
        listen_duration_estimate = (
            int(item["listen_duration_estimate"])
            if "listen_duration_estimate" in item
            else None
        )
        word_count = int(item["word_count"]) if "word_count" in item else None
        top_image_url = item.get("top_image_url", None)
        _pocket_tags = [t["tag"] for t in item.get("tags", {}).values()]
        ret = cls(
            id=id,
            given_title=given_title,
            resolved_title=resolved_title,
            url=url,
            favorite=favorite,
            status=status,
            time_added=time_added,
            time_updated=time_updated,
            time_read=time_read,
            time_favorited=time_favorited,
            listen_duration_estimate=listen_duration_estimate,
            word_count=word_count,
            top_image_url=top_image_url,
        )
        ret._pocket_item = item
        ret._pocket_tags = _pocket_tags
        return ret


class PocketArticleUpdate(SQLModel):
    given_title: Optional[str] = None
    resolved_title: Optional[str] = None
    url: Optional[str] = None
    favorite: Optional[bool] = None
    status: Optional[PocketStatusEnum] = None
    time_added: Optional[datetime] = None
    time_updated: Optional[datetime] = None
    time_read: Optional[datetime] = None
    time_favorited: Optional[datetime] = None
    listen_duration_estimate: Optional[int] = None
    word_count: Optional[int] = None
    top_image_url: Optional[str] = None
    pocket_tags: Optional[List[str]] = None
    raindrop_id: Optional[int] = None
    time_pocket_raindrop_sync: Optional[datetime] = None
    time_last_api_sync: Optional[datetime] = None


class GoogleCalendarEvent(SQLModel, table=True):
    id: str = Field(primary_key=True)
    summary: str = Field(index=True)
    location: Optional[str] = Field(default=None, index=True)
    description: Optional[str] = Field(default=None)
    start: datetime = Field(index=True, sa_type=DateTime)
    end: datetime = Field(index=True, sa_type=DateTime)
    start_timezone: str
    end_timezone: str
    time_last_api_sync: Optional[datetime] = Field(
        default=None, index=True, sa_type=DateTime
    )
    # Google's own status: "confirmed", "tentative" or "cancelled". A
    # cancelled event keeps its row, marked, and never appears in a note.
    status: str = Field(
        default="confirmed", sa_column_kwargs={"server_default": "confirmed"}
    )

    @reconstructor
    def init_on_load(self):
        # Initialize the dates as pendulum instances in the case where the class
        # is loaded from the database. Set as committed values: an assignment
        # would mark every row read as changed, and the session's next commit
        # would write them all back.
        if not isinstance(self.start, pendulum.DateTime):
            set_committed_value(
                self, "start", pendulum.instance(self.start, tz=self.start_timezone)
            )
        if not isinstance(self.end, pendulum.DateTime):
            set_committed_value(
                self, "end", pendulum.instance(self.end, tz=self.end_timezone)
            )

    @classmethod
    def from_gcal_api_event(cls, event: Dict) -> "GoogleCalendarEvent":
        # Parse a Google calendar event from the API
        id = event["id"]
        # Google leaves out the summary of an untitled event
        summary = event.get("summary", "")
        location = event.get("location", None)
        description = event.get("description", None)
        start = cls.get_datetime_or_date(event["start"])
        end = cls.get_datetime_or_date(event["end"])
        return cls(
            id=id,
            summary=summary,
            location=location,
            description=description,
            start=start,
            end=end,
            start_timezone=start.timezone_name,
            end_timezone=end.timezone_name,
            status=event.get("status", "confirmed"),
        )

    @classmethod
    def get_datetime_or_date(self, obj: Dict) -> pendulum.DateTime:
        tz = obj.get("timeZone", "local")
        if "dateTime" in obj:
            return pendulum.parse(obj["dateTime"]).in_timezone(tz=tz)
        elif "date" in obj:
            return pendulum.parse(obj["date"]).in_timezone(tz=tz)
        else:
            raise ValueError(
                f'passed object {obj} does not have key "dateTime" or "date"'
            )

    def to_markdown(self) -> str:
        # header = "Start | End | Summary"
        if not self.start.is_same_day(self.end):
            fmt = "%Y-%m-%d %H:%M:%S"
        else:
            fmt = "%H:%M:%S"
        return f"{self.start.strftime(fmt)} | {self.end.strftime(fmt)} | {self.summary}"


@event.listens_for(GoogleCalendarEvent, "refresh")
def gcal_on_refresh(target: GoogleCalendarEvent, context, attrs):
    # init_on_load() is only called when an instances is created, not refreshed
    # so this will make it run when a refresh happens
    target.init_on_load()


class JoplinFolder(SQLModel):
    """This is actually a notebook. Internally notebooks are called "folders".
    See https://joplinapp.org/api/references/rest_api/
    """

    id: str
    title: str
    created_time: datetime
    updated_time: datetime
    parent_id: str

    @classmethod
    def from_api_response(cls, r: Union[Response, Dict]) -> "JoplinFolder":
        if isinstance(r, Response):
            r = r.json()
        return cls(
            id=r["id"],
            title=r["title"],
            created_time=datetime.fromtimestamp(r["created_time"] / 1000),
            updated_time=datetime.fromtimestamp(r["updated_time"] / 1000),
            parent_id=r["parent_id"],
        )


class JoplinNoteImageLink(SQLModel, table=True):
    joplin_note_id: Optional[str] = Field(
        default=None, foreign_key="joplinnote.id", primary_key=True
    )
    mydiary_image_id: Optional[int] = Field(
        default=None, foreign_key="mydiaryimage.id", primary_key=True
    )
    sequence_num: int = Field(primary_key=True)
    note_title: Optional[str] = Field(default=None, index=True)

    note: "JoplinNote" = Relationship(back_populates="mydiary_image_links")
    mydiary_image: "MyDiaryImage" = Relationship(back_populates="note_links")


class JoplinNoteBase(SQLModel):
    id: str = Field(primary_key=True)
    parent_id: str  # notebook id
    title: str = Field(unique=True)
    body: Optional[str] = None  # in markdown
    created_time: datetime = Field(sa_type=DateTime)
    updated_time: datetime = Field(sa_type=DateTime)
    body_hash: Optional[str] = Field(default=None, index=True)
    has_words: bool = Field(default=False, index=True)
    has_images: bool = Field(default=False, index=True)

    @classmethod
    def from_api_response(cls, r: Union[Response, Dict]) -> "JoplinNote":
        if isinstance(r, Response):
            r = r.json()
        body = r.get("body", None)
        body_hash = get_hash_from_txt(body) if body else None
        return cls(
            id=r["id"],
            parent_id=r["parent_id"],
            title=r["title"],
            body=body,
            created_time=datetime.fromtimestamp(r["created_time"] / 1000),
            updated_time=datetime.fromtimestamp(r["updated_time"] / 1000),
            body_hash=body_hash,
        )

    @property
    def md_note(self):
        return MarkdownDoc(self.body, parent=self)


class JoplinNote(JoplinNoteBase, table=True):
    time_last_api_sync: Optional[datetime] = Field(
        default=None, index=True, sa_type=DateTime
    )

    words: Optional["MyDiaryWords"] = Relationship(back_populates="joplin_note")
    mydiary_image_links: List[JoplinNoteImageLink] = Relationship(back_populates="note")


class TagBase(SQLModel):
    # "" means the tag has no namespace. An empty string rather than NULL,
    # because SQLite treats NULLs as distinct in a UNIQUE constraint, and two
    # bare `#hiking` rows must not be possible.
    namespace: str = Field(default="", index=True)
    slug: str = Field(index=True)
    # display label; defaults to the slug, editable
    name: str


class Tag(TagBase, table=True):
    __table_args__ = (
        UniqueConstraint("namespace", "slug", name="uix_tag_namespace_slug"),
    )
    id: Optional[int] = Field(default=None, primary_key=True)
    created_at: datetime = Field(
        default_factory=lambda: pendulum.now("UTC"), index=True, sa_type=DateTime
    )

    @property
    def key(self) -> str:
        return tag_key(self.namespace, self.slug)


class TagLink(SQLModel, table=True):
    """A tag attached to something: a day, a song, an article, a dog...

    Polymorphic on purpose. `target_type` is a key in `tags.ENTITY_KINDS` and
    `target_id` is that row's id as a string (a date for a day, an integer for
    most tables), so one table links tags to every kind of thing without a
    link table per kind. SQLite does not enforce the foreign keys here, so
    a deleted target leaves its links behind and readers skip them.
    """

    __table_args__ = (Index("ix_taglink_target", "target_type", "target_id"),)
    tag_id: int = Field(foreign_key="tag.id", primary_key=True)
    target_type: str = Field(primary_key=True, index=True)
    target_id: str = Field(primary_key=True, index=True)
    # "note": parsed from the note body, replaced on every sync
    # "manual": set through the API/UI, never touched by a sync
    # "pocket": imported with the article
    source: str = Field(default="manual", index=True)
    created_at: datetime = Field(
        default_factory=lambda: pendulum.now("UTC"), index=True, sa_type=DateTime
    )


class TimeZoneChange(SQLModel, table=True):
    changed_at: datetime = Field(primary_key=True, sa_type=DateTime)  # in UTC
    tz_before: str
    tz_after: str


class MyDiaryImageBase(SQLModel):
    # the shrunk image's hash and size; None for a stored Upload that hasn't
    # been added to a note yet
    hash: Optional[str] = Field(default=None, index=True)
    name: Optional[str] = None
    filepath: Optional[str] = None
    nextcloud_path: Optional[str] = None
    # the Photo's identity in Immich; None until the id remap has run on a row
    immich_asset_id: Optional[str] = Field(default=None, unique=True, index=True)
    kind: Optional[PhotoKind] = Field(
        default=None,
        index=True,
        # store the values ("iphone"), not the member names
        sa_type=SAEnum(
            PhotoKind,
            values_callable=lambda kinds: [k.value for k in kinds],
            native_enum=False,
            length=16,
        ),
    )
    description: Optional[str] = None
    thumbnail_size: Optional[int] = None
    joplin_resource_id: Optional[str] = Field(index=True, default=None)
    created_at: datetime = Field(
        index=True, sa_type=DateTime
    )  # stored in the database in UTC timezone
    orig_image_hash: Optional[str] = Field(default=None, index=True)
    # diary date this image is associated with; only set for manually uploaded
    # images (iPhone-sync photos derive their day from the filename)
    diary_date: Optional[date] = Field(default=None, index=True)


class MyDiaryImage(MyDiaryImageBase, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)

    note_links: List[JoplinNoteImageLink] = Relationship(back_populates="mydiary_image")


class MyDiaryWordsBase(SQLModel):
    # the "Words" section of a diary day entry
    joplin_note_id: Optional[str] = Field(
        default=None, index=True, foreign_key="joplinnote.id"
    )
    note_title: Optional[str] = Field(default=None, index=True)
    txt: str = ""  # in markdown
    created_at: datetime = Field(
        index=True, sa_type=DateTime
    )  # stored in the database in UTC timezone
    updated_at: datetime = Field(
        index=True, sa_type=DateTime
    )  # stored in the database in UTC timezone
    hash: str = Field(index=True)


class MyDiaryWords(MyDiaryWordsBase, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)

    joplin_note: Optional[JoplinNote] = Relationship(back_populates="words")

    @classmethod
    def from_joplin_note(
        cls, note: JoplinNote, body: Optional[str] = None
    ) -> "MyDiaryWords":
        if body is None:
            body = note.body
        if body is None:
            raise ValueError(
                "body must be specified or JoplinNote instance must have a 'body' value"
            )
        md_note = MarkdownDoc(body)
        txt = md_note.get_section_by_title("words").get_content()
        return cls(
            joplin_note_id=note.id,
            note_title=note.title,
            txt=txt,
            created_at=note.created_time,
            updated_at=note.updated_time,
            hash=get_hash_from_txt(txt),
        )

    @classmethod
    def from_txt(cls, txt: str, title: Optional[str] = None) -> "MyDiaryWords":
        now = pendulum.now().in_timezone("UTC")
        return cls(
            note_title=title,
            txt=txt,
            created_at=now,
            updated_at=now,
            hash=get_hash_from_txt(txt),
        )


class DogBase(SQLModel):
    name: str = Field(index=True)
    how_met: Optional[str] = Field(default=None, index=True)
    when_met: Optional[datetime] = Field(default=None, index=True, sa_type=DateTime)
    owners: Optional[str] = Field(default=None)
    # images: List[MyDiaryImage] = []
    estimated_bday: Optional[datetime] = Field(
        default=None, index=True, sa_type=DateTime
    )
    notes: Optional[str] = Field(default=None)


class Dog(DogBase, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)


class RecipeBase(SQLModel):
    name: str = Field(index=True)
    upvotes: int = Field(default=0, index=True)
    notes: Optional[str] = None


class Recipe(RecipeBase, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)

    recipe_events: Optional[List["RecipeEvent"]] = Relationship(back_populates="recipe")


class RecipeEventBase(SQLModel):
    timestamp: int = Field(index=True)
    notes: Optional[str] = Field(default=None)

    recipe_id: int = Field(foreign_key="recipe.id", index=True)


class RecipeEvent(RecipeEventBase, table=True):
    __table_args__ = (
        UniqueConstraint("recipe_id", "timestamp", name="uix_recipe_timestamp"),
    )
    id: Optional[int] = Field(default=None, primary_key=True)
    recipe: Recipe = Relationship(back_populates="recipe_events")


class OwnTracksLocationBase(SQLModel):
    # a single location fix reported by the OwnTracks app, mirrored from the
    # OwnTracks recorder. see owntracks_connector.py
    tst: datetime = Field(
        index=True, sa_type=DateTime
    )  # stored in the database in UTC timezone
    lat: float
    lon: float
    acc: Optional[int] = None  # horizontal accuracy, in meters
    vac: Optional[int] = None  # vertical accuracy, in meters
    alt: Optional[int] = None
    vel: Optional[int] = None  # velocity, km/h
    cog: Optional[int] = None  # course over ground
    batt: Optional[int] = None
    conn: Optional[str] = None  # "w" (wifi) | "m" (mobile) | "o" (offline)
    trigger: Optional[str] = None  # the recorder's `t` field
    motion: Optional[str] = None  # motionactivities, comma-joined
    ssid: Optional[str] = None
    username: str = Field(index=True)
    device: str = Field(index=True)

    @classmethod
    def from_api_response(cls, item: Dict[str, Any]) -> "OwnTracksLocationBase":
        motionactivities = item.get("motionactivities") or []
        return cls(
            tst=pendulum.from_timestamp(item["tst"], tz="UTC"),
            lat=item["lat"],
            lon=item["lon"],
            acc=item.get("acc"),
            vac=item.get("vac"),
            alt=item.get("alt"),
            vel=item.get("vel"),
            cog=item.get("cog"),
            batt=item.get("batt"),
            conn=item.get("conn"),
            trigger=item.get("t"),
            motion=",".join(motionactivities) or None,
            ssid=item.get("ssid"),
            username=item["username"],
            device=item["device"],
        )


class OwnTracksLocation(OwnTracksLocationBase, table=True):
    __table_args__ = (
        UniqueConstraint("username", "device", "tst", name="uix_owntracks_fix"),
    )
    id: Optional[int] = Field(default=None, primary_key=True)


class OwnTracksDayMap(SQLModel, table=True):
    # bookkeeping for the rendered daily map, so that re-rendering an unchanged
    # day reuses its Joplin resource instead of orphaning one
    diary_date: date = Field(primary_key=True)
    # 0 is the whole-day overview, and on most days the only map there is; a day
    # spent in two or more distinct areas adds a tighter panel per area
    panel: int = Field(default=0, primary_key=True)
    joplin_resource_id: str
    # sha256 over this panel's track plus the render params
    content_hash: str = Field(index=True)
    num_points: int
    num_stays: int
    distance_m: int
    created_at: datetime = Field(
        sa_type=DateTime
    )  # stored in the database in UTC timezone


class SpellingBeeMissBase(SQLModel):
    # a word from the NYT Spelling Bee that wasn't found on the day it ran.
    # entered by hand -- there's no API for the puzzle.
    puzzle_date: date = Field(index=True)
    word: str = Field(index=True)  # normalized to uppercase on write
    created_at: datetime = Field(
        index=True, sa_type=DateTime
    )  # stored in the database in UTC timezone


class SpellingBeeMiss(SpellingBeeMissBase, table=True):
    # the same word missed on two different days is two rows -- that repetition
    # is the whole point of the feature
    __table_args__ = (
        UniqueConstraint("puzzle_date", "word", name="uix_spellingbee_miss"),
    )
    id: Optional[int] = Field(default=None, primary_key=True)


class SpellingBeePuzzleBase(SQLModel):
    # the day's seven letters. entirely optional -- recorded only when known.
    # without it the hive is worked out from the words themselves, since every
    # word in a puzzle is built from the same seven (see spelling_bee.py).
    center_letter: str  # the mandatory one
    outer_letters: str  # the other six, as one string
    created_at: datetime = Field(
        sa_type=DateTime
    )  # stored in the database in UTC timezone


class SpellingBeePuzzle(SpellingBeePuzzleBase, table=True):
    puzzle_date: date = Field(primary_key=True)


class SpellingBeeDefinitionBase(SQLModel):
    # cached dictionaryapi.dev lookup, keyed by word rather than by the miss
    # that triggered it -- a word missed five times needs one definition, not
    # five copies. a row with a null definition means "looked up and not
    # found", which is common for Bee words and shouldn't be retried.
    definition: Optional[str] = Field(default=None)
    part_of_speech: Optional[str] = Field(default=None)
    fetched_at: datetime = Field(
        index=True, sa_type=DateTime
    )  # stored in the database in UTC timezone


class SpellingBeeDefinition(SpellingBeeDefinitionBase, table=True):
    word: str = Field(primary_key=True)
