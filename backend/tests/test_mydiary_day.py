import pendulum
import pytest
import requests
from pathlib import Path

from mydiary.diary_note import image_resource_ids_of, refresh_note_mirror
from mydiary.image_sync import shrink_photo
from mydiary.mydiary_day import MyDiaryDay
from mydiary.joplin_connector import MyDiaryJoplin
from mydiary.joplin_port import HttpJoplin
from mydiary.models import (
    GoogleCalendarEvent,
    JoplinNote,
    JoplinNoteImageLink,
    MyDiaryWords,
)
from sqlmodel import Session, SQLModel, create_engine, select

SECTIONS = [
    "Words",
    "Images",
    "Google Calendar events",
    "Pocket Articles",
    "Spotify tracks",
]


@pytest.fixture(name="day")
def mydiary_day_from_loaded_db(loaded_db: Session):
    dt = pendulum.datetime(2024, 10, 19, tz="America/New_York")
    day = MyDiaryDay.from_dt(dt=dt, session=loaded_db)
    yield day


@pytest.fixture(name="day_initialized")
def mydiary_day_joplin_initialized(
    day: MyDiaryDay, joplin_client: MyDiaryJoplin, loaded_db: Session
):
    day.init_or_update_joplin_note(joplin_connector=joplin_client, session=loaded_db)
    yield day

    # teardown: delete note from joplin
    requests.delete(
        f"{joplin_client.base_url}/notes/{day.joplin_note_id}",
        params={"token": joplin_client.token},
    )


# @pytest.fixture(name="loaded_db_with_note")
# def loaded_db_with_note(
#     loaded_db: Session, joplin_client: MyDiaryJoplin, day_initialized: MyDiaryDay
# ):
#     # add JoplinNote to database
#     note = joplin_client.get_note(day_initialized.joplin_note_id)
#     note.time_last_api_sync = pendulum.now(tz="UTC")
#     loaded_db.add(note)
#     loaded_db.commit()
#     yield loaded_db


@pytest.mark.external_api
def test_mydiary_day_from_dt():
    # this tests created a day from production database, not test temp db
    dt = pendulum.parse("2022-11-02")
    day = MyDiaryDay.from_dt(dt=dt)
    assert dt.is_same_day(day.dt)
    assert len(day.google_calendar_events) > 0
    assert len(day.pocket_articles) > 0
    assert len(day.spotify_tracks) > 0


def test_mydiary_day_from_loaded_db(day: MyDiaryDay, loaded_db: Session):
    # the day's events the fixture stored, read from the database
    stored = [
        e
        for e in loaded_db.exec(select(GoogleCalendarEvent))
        if e.status != "cancelled" and day.dt.is_same_day(e.start)
    ]
    assert stored
    assert {e.id for e in day.google_calendar_events} == {e.id for e in stored}
    assert len(day.pocket_articles) > 0
    assert len(day.spotify_tracks) > 0
    assert day.words is not None
    md = day.init_markdown(session=loaded_db)
    assert md.startswith("# Oct 19, 2024")
    assert "Test words." in md


def test_from_dt_reads_only_the_database(loaded_db: Session, monkeypatch):
    import socket

    from sqlalchemy import event

    # recorded rather than only raised: a caller catching Exception (as
    # syncs inside day assembly used to) would swallow the error
    attempts = []

    def no_network(*args, **kwargs):
        attempts.append(args)
        raise OSError("from_dt tried the network")

    monkeypatch.setattr(socket.socket, "connect", no_network)
    monkeypatch.setattr(socket.socket, "connect_ex", no_network)
    monkeypatch.setattr(socket, "create_connection", no_network)
    monkeypatch.setattr(socket, "getaddrinfo", no_network)
    first = loaded_db.exec(select(GoogleCalendarEvent)).first()
    first.status = "cancelled"
    loaded_db.add(first)
    loaded_db.commit()
    flushes = []
    event.listen(loaded_db, "after_flush", lambda session, ctx: flushes.append(1))
    commits = []
    monkeypatch.setattr(loaded_db, "commit", lambda: commits.append(1))

    day = MyDiaryDay.from_dt(
        pendulum.datetime(2024, 10, 19, tz="America/New_York"), session=loaded_db
    )

    assert [e.id for e in day.google_calendar_events] != []
    assert first.id not in [e.id for e in day.google_calendar_events]
    assert attempts == []
    assert flushes == [] and commits == []
    assert not (loaded_db.new or loaded_db.dirty or loaded_db.deleted)


@pytest.mark.external_api
def test_mydiary_day_loaded_db_joplin(
    loaded_db: Session,
    joplin_client: MyDiaryJoplin,
    day_initialized: MyDiaryDay,
):
    note = joplin_client.get_note(day_initialized.joplin_note_id)
    for section in SECTIONS:
        assert note.md_note.get_section_by_title(section)
    assert note.md_note.txt.startswith("# Oct 19, 2024")
    assert note.md_note.get_section_by_title("words").content == "Test words."

    db_note = loaded_db.get(JoplinNote, day_initialized.joplin_note_id)
    assert db_note.md_note.txt == note.md_note.txt


@pytest.mark.external_api
def test_add_images(
    rootdir: str,
    joplin_client: MyDiaryJoplin,
    loaded_db: Session,
    day_initialized: MyDiaryDay,
):
    # The photos' resources are left in Joplin afterwards, like the app leaves
    # them (ADR 0003): their ids are fixed, so deleting them would make the
    # next run's re-create vanish at the following sync. That run reuses them.
    note_id = day_initialized.joplin_note_id
    note = joplin_client.get_note(note_id)
    db_note = loaded_db.get(JoplinNote, note_id)
    datadir = Path(rootdir).joinpath("mydiary_day_data")
    resource_ids = []
    md_note = note.md_note
    sec_images = md_note.get_section_by_title("images")
    for i, fp in enumerate(datadir.glob("*.jpg")):
        image_bytes = fp.read_bytes()
        image_name = fp.stem
        created_at = pendulum.from_format(
            image_name, "YY-MM-DD HH-mm-ss SSSS", tz="America/New_York"
        )
        photo = shrink_photo(image_bytes)
        port = HttpJoplin(joplin_client)
        resource_id = photo.hash
        if not port.resource_exists(resource_id):
            resource_id = port.create_resource(photo.data, title=image_name)
        mydiary_image = photo.image_row(
            resource_id, name=image_name, nextcloud_path=fp.name, created_at=created_at
        )
        resource_ids.append(resource_id)
        note_image_link = JoplinNoteImageLink(
            note=db_note,
            mydiary_image=mydiary_image,
            sequence_num=i + 1,
            note_title=note.title,
        )
        loaded_db.add(note_image_link)
    loaded_db.commit()

    resource_ids_md = [f"![](:/{resource_id})" for resource_id in resource_ids]
    assert (len(resource_ids_md)) == 2
    sec_images.set_content("\n\n".join(resource_ids_md))
    for item in resource_ids_md:
        assert item in sec_images.txt
        assert item in md_note.txt
    r_put_note = joplin_client.update_note_body(note_id, md_note.txt)
    r_put_note.raise_for_status()

    note_refreshed = joplin_client.get_note(note_id)
    assert len(image_resource_ids_of(note_refreshed.body)) == 2


@pytest.mark.external_api
def test_alter_note_and_sync(
    joplin_client: MyDiaryJoplin,
    loaded_db: Session,
    day_initialized: MyDiaryDay,
):
    note_id = day_initialized.joplin_note_id
    note = joplin_client.get_note(note_id)
    orig_db_note = loaded_db.get(JoplinNote, note_id)
    orig_sync_dt = orig_db_note.time_last_api_sync
    orig_body_hash = orig_db_note.body_hash
    assert note.md_note.get_section_by_title("words").get_content()
    words = loaded_db.exec(
        select(MyDiaryWords).where(MyDiaryWords.joplin_note_id == note.id)
    ).one()
    assert words.txt == "Test words."
    assert words.joplin_note_id == note.id
    assert words.joplin_note is not None
    md_note = note.md_note
    sec_words = md_note.get_section_by_title("words")
    assert sec_words.get_content() == "Test words."
    new_words = "Test altered words."
    status = sec_words.set_content(new_words)
    assert status == "updated"
    assert sec_words.get_content() == new_words
    assert new_words in md_note.txt
    r_put_note = joplin_client.update_note_body(note_id, md_note.txt)
    r_put_note.raise_for_status()

    port = HttpJoplin(joplin_client)
    refresh_note_mirror(loaded_db, port, port.get_note(note_id))

    db_note = loaded_db.get(JoplinNote, note_id)
    assert db_note.time_last_api_sync > orig_sync_dt
    assert db_note.body_hash != orig_body_hash
    assert db_note.words is not None
    assert db_note.words.txt == new_words
