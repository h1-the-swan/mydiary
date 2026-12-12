"""Tests for the two-way note-image sync service (no external APIs)."""

import hashlib
import io
import random
import threading
from datetime import date, datetime
from pathlib import Path
from typing import List, Optional

import pendulum
import pytest
from PIL import Image
from sqlmodel import Session, select

from mydiary.core import get_hash_from_txt
from mydiary.diary_note import NoteClobbered
from mydiary.image_sync import place_by_capture_time, shrink_photo, sync_note_images
from mydiary.joplin_port import JoplinError
from mydiary.immich_photos import ImmichPhotoSource, known_upload_ids
from mydiary.models import JoplinNote, JoplinNoteImageLink, MyDiaryImage, MyDiaryWords
from mydiary.photo_source import PhotoKind
from mydiary.tags import tags_for_target
from tests.fake_immich import FakeImmich
from tests.in_memory_joplin import InMemoryJoplin

DAY = "2024-05-18"

# made-up asset ids; the iPhone Photos were taken in this order on DAY
IPHONE_1 = "a5e70000-0000-4000-8000-000000000001"
IPHONE_2 = "a5e70000-0000-4000-8000-000000000002"
IPHONE_3 = "a5e70000-0000-4000-8000-000000000003"
UPLOAD = "a5e70000-0000-4000-8000-0000000000f1"

TAKEN = {
    IPHONE_1: datetime(2024, 5, 18, 13, 50, 28),
    IPHONE_2: datetime(2024, 5, 18, 14, 0, 0),
    IPHONE_3: datetime(2024, 5, 18, 15, 10, 0),
}


def small_jpeg(seed: str) -> bytes:
    """A photo under the shrink threshold, different for every seed."""
    r, g, b = hashlib.md5(seed.encode()).digest()[:3]
    buf = io.BytesIO()
    Image.new("RGB", (64, 64), (r, g, b)).save(buf, format="JPEG")
    return buf.getvalue()


class FinishesInOrder(FakeImmich):
    """Serves the previews of `order` only in that order, each one waiting
    for those before it to be served. Fetched one at a time in any other
    order, they would time out."""

    def __init__(self, order: List[str]) -> None:
        super().__init__()
        self.order = list(order)
        self.served: List[str] = []
        self.turn = threading.Condition()

    def preview(self, asset_id: str) -> bytes:
        data = super().preview(asset_id)
        if asset_id not in self.order:
            return data
        with self.turn:
            mine = self.order.index(asset_id)
            if not self.turn.wait_for(lambda: len(self.served) == mine, timeout=5):
                raise TimeoutError(f"{asset_id} waited for its turn")
            self.served.append(asset_id)
            self.turn.notify_all()
        return data


def seeded_immich(immich: Optional[FakeImmich] = None) -> FakeImmich:
    immich = immich or FakeImmich()
    for n, (asset_id, taken) in enumerate(TAKEN.items(), start=1):
        immich.add(id=asset_id, original_filename=f"IMG_000{n}.HEIC", local_capture_time=taken)
    immich.add(id=UPLOAD, original_filename="some upload.jpg", exif_make=None, exif_model=None)
    return immich


def make_note_body(*resource_ids: str) -> str:
    refs = "\n\n".join(f"![](:/{rid})" for rid in resource_ids)
    images_section = f"## Images\n\n{refs}\n" if refs else "## Images\n"
    return f"# {DAY}\n\n## Words\n\nsome words\n\n{images_section}\n## After\n\ntail\n"


@pytest.fixture
def joplin() -> InMemoryJoplin:
    return InMemoryJoplin()


@pytest.fixture
def note_id(joplin: InMemoryJoplin) -> str:
    return joplin.add_note(DAY, make_note_body())


@pytest.fixture
def db_note(db_session: Session, note_id: str) -> JoplinNote:
    """A mirror row for the note, from before any body was mirrored."""
    note = JoplinNote(
        id=note_id,
        parent_id="parent",
        title=DAY,
        body="",
        created_time=pendulum.datetime(2024, 5, 18),
        updated_time=pendulum.datetime(2024, 5, 18),
    )
    db_session.add(note)
    db_session.commit()
    return note


def add_image_row(
    db_session: Session,
    asset_id: str,
    resource_id: str,
    diary_date=None,
    link_to: JoplinNote = None,
    sequence_num: int = 1,
) -> MyDiaryImage:
    """A row as the sync writes it: an Upload stamped when it was stored, any
    other photo with its Capture Time."""
    is_upload = asset_id == UPLOAD
    img = MyDiaryImage(
        hash=f"h-{resource_id}",
        name=asset_id[-4:],
        immich_asset_id=asset_id,
        kind=PhotoKind.UPLOAD if is_upload else PhotoKind.IPHONE,
        thumbnail_size=1000,
        joplin_resource_id=resource_id,
        created_at=datetime(2024, 5, 20) if is_upload else TAKEN[asset_id],
        diary_date=diary_date,
    )
    db_session.add(img)
    if link_to is not None:
        db_session.add(
            JoplinNoteImageLink(
                note=link_to,
                mydiary_image=img,
                sequence_num=sequence_num,
                note_title=link_to.title,
            )
        )
    db_session.commit()
    return img


def get_links(db_session: Session, note_id: str):
    return db_session.exec(
        select(JoplinNoteImageLink)
        .where(JoplinNoteImageLink.joplin_note_id == note_id)
        .order_by(JoplinNoteImageLink.sequence_num)
    ).all()


def sync(db_session, joplin, note_id, asset_ids, immich=None, **kwargs):
    return sync_note_images(
        session=db_session,
        joplin=joplin,
        photo_source=ImmichPhotoSource(immich or seeded_immich(), known_upload_ids(db_session)),
        note_id=note_id,
        desired_ids=asset_ids,
        **kwargs,
    )


def test_pure_add(db_session: Session, joplin, note_id, db_note):
    result = sync(db_session, joplin, note_id, [IPHONE_1, IPHONE_2])
    assert result["added"] == [IPHONE_1, IPHONE_2]
    assert result["removed"] == []
    assert len(result["resource_ids"]) == 2
    # note body updated with both refs, in order
    assert make_note_body(*result["resource_ids"]) == joplin.notes[note_id].body
    assert all(joplin.resource_exists(rid) for rid in result["resource_ids"])
    # db rows + links
    images = db_session.exec(select(MyDiaryImage)).all()
    assert len(images) == 2
    links = get_links(db_session, note_id)
    assert [link.sequence_num for link in links] == [1, 2]
    assert db_session.get(JoplinNote, note_id).has_images is True


def test_a_new_row_carries_the_asset_id_kind_and_local_capture_time(
    db_session: Session, joplin, note_id, db_note
):
    sync(db_session, joplin, note_id, [IPHONE_1], diary_date=date(2024, 5, 18))
    (iphone,) = db_session.exec(select(MyDiaryImage)).all()
    assert (iphone.immich_asset_id, iphone.kind, iphone.name) == (IPHONE_1, PhotoKind.IPHONE, "IMG_0001")
    assert iphone.created_at == datetime(2024, 5, 18, 13, 50, 28)
    assert iphone.nextcloud_path is None
    # only an Upload takes the Diary Day onto its row
    assert iphone.diary_date is None


def test_photos_already_in_the_note_are_judged_from_their_rows(
    db_session: Session, joplin, note_id, db_note
):
    # both assets have since been deleted from Immich
    res1 = joplin.create_resource(b"one")
    res3 = joplin.create_resource(b"three")
    add_image_row(db_session, IPHONE_1, res1, link_to=db_note)
    add_image_row(db_session, IPHONE_3, res3, link_to=db_note, sequence_num=2)
    joplin.edit_note(note_id, make_note_body(res3, res1))
    immich = seeded_immich()
    del immich.assets[IPHONE_1]
    del immich.assets[IPHONE_3]

    # IPHONE_2 is placed by the kept rows' Capture Times: after 1, before 3
    result = sync(db_session, joplin, note_id, [IPHONE_1, IPHONE_2, IPHONE_3], immich=immich)
    res2 = result["resource_ids"][-1]
    assert result["resource_ids"] == [res3, res1, res2]
    result = sync(db_session, joplin, note_id, [IPHONE_2], immich=immich)
    assert sorted(result["removed"]) == sorted([IPHONE_1, IPHONE_3])


def test_pure_remove_iphone_row_deleted(db_session: Session, joplin, note_id, db_note):
    res1 = joplin.create_resource(b"one")
    res2 = joplin.create_resource(b"two")
    add_image_row(db_session, IPHONE_1, res1, link_to=db_note, sequence_num=1)
    img2 = add_image_row(db_session, IPHONE_2, res2, link_to=db_note, sequence_num=2)
    joplin.edit_note(note_id, make_note_body(res1, res2))

    result = sync(db_session, joplin, note_id, [IPHONE_2])
    assert result["removed"] == [IPHONE_1]
    assert joplin.resource_exists(res1)  # resources are never deleted (ADR 0003)
    body = joplin.notes[note_id].body
    assert f"![](:/{res1})" not in body
    assert f"![](:/{res2})" in body
    # iphone row deleted; remaining row still linked with seq renumbered
    images = db_session.exec(select(MyDiaryImage)).all()
    assert [img.immich_asset_id for img in images] == [IPHONE_2]
    links = get_links(db_session, note_id)
    assert len(links) == 1
    assert links[0].sequence_num == 1
    assert links[0].mydiary_image_id == img2.id


def show_on_another_day(
    db_session: Session, joplin: InMemoryJoplin, img: MyDiaryImage
) -> str:
    """Put the row's photo in a note for the next day, mirror and link
    included, and return that note's id."""
    body = make_note_body(img.joplin_resource_id)
    other_id = joplin.add_note("2024-05-19", body)
    other = JoplinNote(
        id=other_id,
        parent_id="parent",
        title="2024-05-19",
        body=body,
        created_time=pendulum.datetime(2024, 5, 19),
        updated_time=pendulum.datetime(2024, 5, 19),
    )
    db_session.add(other)
    db_session.add(
        JoplinNoteImageLink(note=other, mydiary_image=img, sequence_num=1, note_title=other.title)
    )
    db_session.commit()
    return other_id


def test_removing_a_photo_another_day_shows_keeps_its_row(
    db_session: Session, joplin, note_id, db_note
):
    res1 = joplin.create_resource(b"one")
    img = add_image_row(db_session, IPHONE_1, res1, link_to=db_note)
    other_id = show_on_another_day(db_session, joplin, img)
    joplin.edit_note(note_id, make_note_body(res1))

    result = sync(db_session, joplin, note_id, [])
    assert result["removed"] == [IPHONE_1]
    assert f":/{res1}" not in joplin.notes[note_id].body
    # the other day still has its photo, its row and its link
    assert joplin.resource_exists(res1)
    assert db_session.get(MyDiaryImage, img.id) is not None
    assert get_links(db_session, note_id) == []
    assert [link.mydiary_image_id for link in get_links(db_session, other_id)] == [
        img.id
    ]


def test_adding_a_photo_another_day_shows_reuses_its_resource(
    db_session: Session, joplin, note_id, db_note
):
    # the other day's resource was shrunk from different bytes (a Nextcloud
    # original), so a fresh one would get a new id and orphan the other ref
    res1 = joplin.create_resource(b"from the archive original")
    img = add_image_row(db_session, IPHONE_1, res1)
    other_id = show_on_another_day(db_session, joplin, img)

    result = sync(db_session, joplin, note_id, [IPHONE_1])
    assert result["added"] == [IPHONE_1]
    assert result["resource_ids"] == [res1]
    db_session.refresh(img)
    assert img.joplin_resource_id == res1
    assert [link.mydiary_image_id for link in get_links(db_session, other_id)] == [img.id]
    assert [link.mydiary_image_id for link in get_links(db_session, note_id)] == [img.id]


def test_an_upload_another_day_shows_stays_there(
    db_session: Session, joplin, note_id, db_note
):
    # Immich gives the same asset back when the same file is uploaded again
    resup = joplin.create_resource(b"upload")
    img = add_image_row(db_session, UPLOAD, resup, diary_date=date(2024, 5, 19))
    other_id = show_on_another_day(db_session, joplin, img)

    sync(db_session, joplin, note_id, [UPLOAD], diary_date=date(2024, 5, 18))
    db_session.refresh(img)
    assert img.joplin_resource_id == resup
    assert img.diary_date == date(2024, 5, 19)

    result = sync(db_session, joplin, note_id, [])
    assert result["removed"] == [UPLOAD]
    db_session.refresh(img)
    assert img.joplin_resource_id == resup
    assert [link.mydiary_image_id for link in get_links(db_session, other_id)] == [img.id]


def test_removing_a_library_photo_deletes_its_row(db_session: Session, joplin, note_id, db_note):
    immich = seeded_immich()
    library = immich.add(
        original_filename="scan.png", local_capture_time=datetime(2024, 5, 18, 14), exif_make="Canon"
    ).id
    (rid,) = sync(db_session, joplin, note_id, [library], immich=immich)["resource_ids"]
    (row,) = db_session.exec(select(MyDiaryImage)).all()
    assert row.kind is PhotoKind.LIBRARY

    result = sync(db_session, joplin, note_id, [], immich=immich)
    assert result["removed"] == [library]
    assert db_session.exec(select(MyDiaryImage)).all() == []
    assert joplin.resource_exists(rid)


def test_an_iphone_row_is_removed_by_its_kind_even_with_a_diary_date(
    db_session: Session, joplin, note_id, db_note
):
    res1 = joplin.create_resource(b"one")
    add_image_row(db_session, IPHONE_1, res1, diary_date=date(2024, 5, 18), link_to=db_note)
    joplin.edit_note(note_id, make_note_body(res1))

    sync(db_session, joplin, note_id, [])
    assert db_session.exec(select(MyDiaryImage)).all() == []


def test_a_reused_row_takes_the_asset_s_capture_time_and_kind(
    db_session: Session, joplin, note_id, db_note
):
    # another day's note shows the photo; its row predates the Capture Time
    # refresh, and holds the archive filename's time
    res1 = joplin.create_resource(b"one")
    row = add_image_row(db_session, IPHONE_1, res1)
    row.created_at = datetime(2024, 5, 18, 7, 50, 28)
    row.kind = None
    db_session.add(row)
    db_session.commit()

    sync(db_session, joplin, note_id, [IPHONE_1])
    db_session.refresh(row)
    assert row.created_at == TAKEN[IPHONE_1]
    assert row.kind is PhotoKind.IPHONE


def test_remove_upload_row_kept(db_session: Session, joplin, note_id, db_note):
    resup = joplin.create_resource(b"upload")
    add_image_row(
        db_session, UPLOAD, resup, diary_date=date(2024, 5, 18), link_to=db_note
    )
    joplin.edit_note(note_id, make_note_body(resup))

    result = sync(db_session, joplin, note_id, [])
    assert result["removed"] == [UPLOAD]
    assert joplin.resource_exists(resup)  # resources are never deleted (ADR 0003)
    # upload row survives with nulled resource id, keeping its diary_date
    row = db_session.exec(
        select(MyDiaryImage).where(MyDiaryImage.immich_asset_id == UPLOAD)
    ).one()
    assert row.joplin_resource_id is None
    assert row.diary_date == date(2024, 5, 18)
    assert get_links(db_session, note_id) == []
    assert db_session.get(JoplinNote, note_id).has_images is False
    # images section emptied
    assert "![](" not in joplin.notes[note_id].body


def test_add_and_remove_with_unknown_ids_preserved(
    db_session: Session, joplin, note_id, db_note
):
    res1 = joplin.create_resource(b"one")
    add_image_row(db_session, IPHONE_1, res1, link_to=db_note)
    # note contains a legacy (e.g. google photos) ref with no db row
    legacy = joplin.create_resource(b"legacy")
    joplin.edit_note(note_id, make_note_body(legacy, res1))

    result = sync(db_session, joplin, note_id, [IPHONE_2])  # remove 1, add 2
    assert result["removed"] == [IPHONE_1]
    assert result["added"] == [IPHONE_2]
    # legacy ref kept, in place, ahead of the new ref
    assert result["resource_ids"][0] == legacy
    assert f"![](:/{legacy})" in joplin.notes[note_id].body
    assert joplin.resource_exists(legacy)
    # links only cover known images (skip legacy), contiguous from 1
    links = get_links(db_session, note_id)
    assert len(links) == 1
    assert links[0].sequence_num == 1


def test_a_row_the_remap_hasnt_reached_is_left_in_place(
    db_session: Session, joplin, note_id, db_note
):
    # a Nextcloud-era row without an asset id can't be in the desired list,
    # so it is kept as an unknown ref would be, whatever is desired
    legacy_res = joplin.create_resource(b"legacy")
    legacy = add_image_row(db_session, IPHONE_2, legacy_res, link_to=db_note)
    legacy.immich_asset_id = None
    legacy.kind = None
    db_session.add(legacy)
    db_session.commit()
    joplin.edit_note(note_id, make_note_body(legacy_res))

    result = sync(db_session, joplin, note_id, [IPHONE_1])
    assert result["removed"] == []
    assert f":/{legacy_res}" in joplin.notes[note_id].body

    result = sync(db_session, joplin, note_id, [])
    assert result["removed"] == [IPHONE_1]
    assert result["resource_ids"] == [legacy_res]
    assert db_session.get(MyDiaryImage, legacy.id) is not None


def test_a_new_photo_goes_between_the_photos_taken_either_side(
    db_session: Session, joplin, note_id, db_note
):
    res1 = joplin.create_resource(b"one")
    add_image_row(db_session, IPHONE_1, res1, link_to=db_note)
    res3 = joplin.create_resource(b"three")
    add_image_row(db_session, IPHONE_3, res3, link_to=db_note, sequence_num=2)
    joplin.edit_note(note_id, make_note_body(res1, res3))

    # the page's order doesn't matter; capture time does
    result = sync(
        db_session, joplin, note_id, [IPHONE_3, IPHONE_2, IPHONE_1]
    )
    assert result["added"] == [IPHONE_2]
    res2 = result["resource_ids"][1]
    assert result["resource_ids"] == [res1, res2, res3]
    assert make_note_body(res1, res2, res3) == joplin.notes[note_id].body


def asset_ids_of(db_session: Session, resource_ids: List[str]) -> List[str]:
    by_resource = {
        img.joplin_resource_id: img.immich_asset_id
        for img in db_session.exec(select(MyDiaryImage)).all()
    }
    return [by_resource[rid] for rid in resource_ids]


@pytest.mark.parametrize("seed", range(4))
def test_photos_are_placed_by_capture_time_whatever_order_they_finish_in(
    db_session: Session, joplin, note_id, db_note, seed
):
    order = [IPHONE_1, IPHONE_2, IPHONE_3, UPLOAD]
    random.Random(seed).shuffle(order)
    immich = seeded_immich(FinishesInOrder(order))

    result = sync(db_session, joplin, note_id, [UPLOAD, IPHONE_3, IPHONE_1, IPHONE_2], immich=immich)

    assert immich.served == order
    assert asset_ids_of(db_session, result["resource_ids"]) == [IPHONE_1, IPHONE_2, IPHONE_3, UPLOAD]
    assert make_note_body(*result["resource_ids"]) == joplin.notes[note_id].body


def test_a_photo_that_fails_to_fetch_is_left_out_and_the_rest_are_written(
    db_session: Session, joplin, note_id, db_note
):
    immich = seeded_immich()
    immich.no_previews.add(IPHONE_2)

    result = sync(db_session, joplin, note_id, [IPHONE_1, IPHONE_2, IPHONE_3], immich=immich)

    assert result["added"] == [IPHONE_1, IPHONE_3]
    (failed,) = result["failed"]
    assert failed["asset_id"] == IPHONE_2
    assert failed["reason"] == "Immich hasn't made its preview yet"
    assert asset_ids_of(db_session, result["resource_ids"]) == [IPHONE_1, IPHONE_3]
    assert make_note_body(*result["resource_ids"]) == joplin.notes[note_id].body
    # no resource for the failed one
    assert sorted(joplin.resources) == sorted(result["resource_ids"])


def test_a_photo_immich_doesnt_have_fails_on_its_own(
    db_session: Session, joplin, note_id, db_note
):
    result = sync(db_session, joplin, note_id, [IPHONE_1, "no-such-asset"])
    assert result["added"] == [IPHONE_1]
    assert [f["asset_id"] for f in result["failed"]] == ["no-such-asset"]


def test_when_every_photo_fails_the_note_is_left_alone(
    db_session: Session, joplin, note_id, db_note
):
    immich = seeded_immich()
    immich.no_previews.add(IPHONE_1)
    result = sync(db_session, joplin, note_id, [IPHONE_1], immich=immich)
    assert (result["added"], result["resource_ids"]) == ([], [])
    assert [f["asset_id"] for f in result["failed"]] == [IPHONE_1]
    assert joplin.updates == []
    assert db_session.exec(select(MyDiaryImage)).all() == []


class Progress:
    """Collects (state, fraction) calls per asset id, and the reasons given
    for failures; called from many threads."""

    def __init__(self) -> None:
        self.calls: List[tuple] = []
        self.reasons: dict = {}

    def __call__(self, asset_id: str, state: str, fraction: float, reason: Optional[str]) -> None:
        self.calls.append((asset_id, state, fraction))
        assert (reason is not None) == (state == "failed")
        if reason is not None:
            self.reasons[asset_id] = reason

    def of(self, asset_id: str) -> List[tuple]:
        return [(s, f) for a, s, f in self.calls if a == asset_id]


ADDED = [
    ("queued", 0.0),
    ("fetching", 0.4),
    ("shrinking", 0.8),
    ("adding", 0.9),
    ("ready", 0.95),
    ("done", 1.0),
]


def test_the_progress_callback_sees_each_photo_s_states_in_order(
    db_session: Session, joplin, note_id, db_note
):
    res3 = joplin.create_resource(b"three")
    add_image_row(db_session, IPHONE_3, res3, link_to=db_note)
    joplin.edit_note(note_id, make_note_body(res3))
    immich = seeded_immich()
    immich.no_previews.add(IPHONE_2)
    progress = Progress()

    sync(db_session, joplin, note_id, [IPHONE_1, IPHONE_2, UPLOAD], immich=immich, progress=progress)

    assert progress.of(IPHONE_1) == ADDED
    assert progress.of(UPLOAD) == ADDED
    # a failed photo keeps the bar where it stopped
    assert progress.of(IPHONE_2) == [("queued", 0.0), ("fetching", 0.4), ("failed", 0.4)]
    assert progress.reasons == {IPHONE_2: "Immich hasn't made its preview yet"}
    assert progress.of(IPHONE_3) == [("removing", 0.0), ("done", 1.0)]


def test_a_clobbered_write_leaves_nothing_behind_and_fails_every_photo(
    db_session: Session, joplin, note_id, db_note
):
    res3 = joplin.create_resource(b"three")
    add_image_row(db_session, IPHONE_3, res3, link_to=db_note)
    joplin.edit_note(note_id, make_note_body(res3))
    joplin.clobber_next_update(note_id, make_note_body(res3))
    joplin.clobber_next_update(note_id, make_note_body(res3))
    progress = Progress()

    with pytest.raises(NoteClobbered):
        sync(db_session, joplin, note_id, [IPHONE_1, IPHONE_2], progress=progress)

    assert progress.of(IPHONE_1)[-2:] == [("ready", 0.95), ("failed", 0.95)]
    assert progress.of(IPHONE_2)[-2:] == [("ready", 0.95), ("failed", 0.95)]
    assert progress.of(IPHONE_3) == [("removing", 0.0), ("failed", 0.0)]
    assert set(progress.reasons) == {IPHONE_1, IPHONE_2, IPHONE_3}
    assert all("Images" in reason for reason in progress.reasons.values())
    # the rows are as they were; the new resources stay for a retry (ADR 0003)
    db_session.expire_all()
    assert [img.immich_asset_id for img in db_session.exec(select(MyDiaryImage)).all()] == [IPHONE_3]
    assert joplin.notes[note_id].body == make_note_body(res3)


def at(hour: int) -> pendulum.DateTime:
    return pendulum.datetime(2024, 5, 18, hour)


def test_placing_keeps_the_current_order_and_follows_the_latest_earlier_photo():
    # hand-arranged 6pm before 9am: noon follows 9am, 7am goes before 6pm
    current = [("six_pm", at(18)), ("nine_am", at(9))]
    assert place_by_capture_time(current, [("noon", at(12)), ("seven_am", at(7))]) == [
        "seven_am",
        "six_pm",
        "nine_am",
        "noon",
    ]


def test_placing_ignores_photos_without_a_capture_time():
    current = [("upload", None), ("nine_am", at(9)), ("legacy", None), ("six_pm", at(18))]
    new = [("new_upload", None), ("noon", at(12)), ("eight_am", at(8))]
    assert place_by_capture_time(current, new) == [
        "upload",
        "eight_am",
        "nine_am",
        "noon",
        "legacy",
        "six_pm",
        "new_upload",
    ]


def test_placing_into_a_section_without_timed_photos_appends():
    current = [("upload", None)]
    new = [("noon", at(12)), ("nine_am", at(9))]
    assert place_by_capture_time(current, new) == ["upload", "nine_am", "noon"]


def test_readd_upload_reuses_row(db_session: Session, joplin, note_id, db_note):
    # a previously removed upload: row exists with no resource id
    img = add_image_row(db_session, UPLOAD, None, diary_date=date(2024, 5, 18))
    sync(db_session, joplin, note_id, [UPLOAD], diary_date=date(2024, 5, 18))
    rows = db_session.exec(
        select(MyDiaryImage).where(MyDiaryImage.immich_asset_id == UPLOAD)
    ).all()
    assert len(rows) == 1  # no duplicate row
    assert rows[0].id == img.id
    assert rows[0].joplin_resource_id is not None


def test_keep_existing_adds_after_the_current_photos(
    db_session: Session, joplin, note_id, db_note
):
    res1 = joplin.create_resource(b"one")
    add_image_row(db_session, IPHONE_1, res1, link_to=db_note)
    joplin.edit_note(note_id, make_note_body(res1))

    # a row with no asset id can't be listed as desired, but isn't removed either
    old = joplin.create_resource(b"old")
    idless = add_image_row(
        db_session, IPHONE_2, old, link_to=db_note, sequence_num=2
    )
    idless.immich_asset_id = None
    db_session.add(idless)
    db_session.commit()
    joplin.edit_note(note_id, make_note_body(res1, old))

    result = sync(db_session, joplin, note_id, [UPLOAD], keep_existing=True)
    assert result["added"] == [UPLOAD]
    assert f":/{old}" in joplin.notes[note_id].body
    assert result["removed"] == []
    assert result["resource_ids"][:2] == [res1, old]
    assert len(result["resource_ids"]) == 3


def test_no_op(db_session: Session, joplin, note_id, db_note):
    res1 = joplin.create_resource(b"one")
    add_image_row(db_session, IPHONE_1, res1, link_to=db_note)
    joplin.edit_note(note_id, make_note_body(res1))

    result = sync(db_session, joplin, note_id, [IPHONE_1])
    assert result["added"] == []
    assert result["removed"] == []
    assert joplin.updates == []
    assert joplin.resource_exists(res1)


def test_note_update_failure_saves_no_rows(
    db_session: Session, joplin, note_id, db_note
):
    joplin.fail_next_update()
    with pytest.raises(JoplinError):
        sync(db_session, joplin, note_id, [IPHONE_1])
    # the resource uploaded before the failed PUT stays, for a retry to reuse
    assert len(joplin.resources) == 1
    # nothing persisted
    assert db_session.exec(select(MyDiaryImage)).all() == []
    assert get_links(db_session, note_id) == []


def test_a_write_that_keeps_being_clobbered_raises_and_saves_no_rows(
    db_session: Session, joplin, note_id, db_note
):
    joplin.clobber_next_update(note_id, make_note_body())
    joplin.clobber_next_update(note_id, make_note_body())
    with pytest.raises(NoteClobbered):
        sync(db_session, joplin, note_id, [IPHONE_1])
    assert len(joplin.resources) == 1  # kept for a retry
    assert db_session.exec(select(MyDiaryImage)).all() == []


def test_a_photo_removed_and_added_back_reuses_its_resource(
    db_session: Session, joplin, note_id, db_note
):
    # deleting it and creating it again under the same id would lose it at
    # the next Joplin sync (ADR 0003)
    (rid,) = sync(db_session, joplin, note_id, [IPHONE_1])["resource_ids"]
    sync(db_session, joplin, note_id, [])
    created = []
    real_create = joplin.create_resource
    joplin.create_resource = lambda *a, **kw: created.append(1) or real_create(*a, **kw)

    result = sync(db_session, joplin, note_id, [IPHONE_1])
    assert result["resource_ids"] == [rid]
    assert created == []
    assert f"![](:/{rid})" in joplin.notes[note_id].body


def test_the_mirror_is_current_after_a_sync(
    db_session: Session, joplin, note_id, db_note
):
    # before, photo sync left the body, hash, words and tags for the next
    # hourly sync
    joplin.tag_note(note_id, "Hiking")
    sync(db_session, joplin, note_id, [IPHONE_1])
    db_session.expire_all()
    mirrored = db_session.get(JoplinNote, note_id)
    assert mirrored.body == joplin.notes[note_id].body
    assert mirrored.body_hash == get_hash_from_txt(mirrored.body)
    assert [t.key for t, _ in tags_for_target(db_session, "day", DAY)] == ["hiking"]


def test_words_edited_in_joplin_before_a_photo_sync(
    db_session: Session, joplin, note_id, db_note
):
    # mirrored with "old words"; then edited to "some words" in the Joplin app
    db_note.body = make_note_body().replace("some words", "old words")
    db_session.add(db_note)
    db_session.add(
        MyDiaryWords(
            joplin_note_id=note_id,
            note_title=db_note.title,
            txt="old words",
            created_at=db_note.created_time,
            updated_at=db_note.updated_time,
            hash="old",
        )
    )
    db_session.commit()

    sync(db_session, joplin, note_id, [IPHONE_1])

    # the mirror refresh takes the new words without a WordsConflict
    db_session.expire_all()
    (words,) = db_session.exec(select(MyDiaryWords)).all()
    assert words.txt == "some words"


def test_first_sight_of_a_note(db_session: Session, joplin, note_id):
    sync(db_session, joplin, note_id, [IPHONE_1])
    db_note = db_session.get(JoplinNote, note_id)
    assert db_note.body == joplin.notes[note_id].body
    assert db_note.has_images is True
    assert len(get_links(db_session, note_id)) == 1


def test_a_note_without_an_images_section_gains_one(db_session: Session, joplin):
    note_id = joplin.add_note(DAY, f"# {DAY}\n\n## Words\n\nsome words\n")
    result = sync(db_session, joplin, note_id, [IPHONE_1])
    body = joplin.notes[note_id].body
    assert body.endswith(f"## Images\n\n![](:/{result['resource_ids'][0]})\n")


def test_a_note_not_titled_with_a_date_is_a_lookup_error(
    db_session: Session, joplin
):
    folder_id = joplin.get_or_create_year_folder(2024)
    note_id = joplin.create_note("Shopping list", make_note_body(), folder_id)
    with pytest.raises(LookupError):
        sync(db_session, joplin, note_id, [IPHONE_1])
    assert joplin.resources == {}


def test_shrink_photo(rootdir):
    original = Path(rootdir).joinpath("images/24-05-18 13-50-28 9143.jpg").read_bytes()
    assert len(original) > 60000
    photo = shrink_photo(original)
    assert len(photo.data) <= 60000
    assert photo.hash == hashlib.md5(photo.data).hexdigest()

    small = small_jpeg("x")
    assert shrink_photo(small).data == small
