# -*- coding: utf-8 -*-

from datetime import datetime

import pytest
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from mydiary.models import (
    Dog,
    JoplinNote,
    PerformSong,
    PocketArticle,
    PocketStatusEnum,
    Tag,
    TagLink,
)
from mydiary.tags import (
    ENTITY_KINDS,
    UnknownTargetType,
    TagConflict,
    TagKeyTaken,
    TagWrittenInNotes,
    delete_tag,
    edit_tag,
    find_tags,
    get_or_create_tag,
    has_all_tags,
    namespaces,
    resolve_tag,
    set_target_tags,
    sync_note_tags,
    tag_by_key,
    tag_link_counts,
    tag_targets,
    tags_for_target,
    targets_with_all_tags,
    tags_for_targets,
)


def make_note(title: str, body: str, note_id: str = None) -> JoplinNote:
    ts = datetime(2026, 9, 13, 12, 0, 0)
    return JoplinNote(
        id=note_id or f"note-{title}",
        parent_id="folder",
        title=title,
        body=body,
        created_time=ts,
        updated_time=ts,
    )


def links(session: Session, **where):
    stmt = select(TagLink)
    for k, v in where.items():
        stmt = stmt.where(getattr(TagLink, k) == v)
    return session.exec(stmt).all()


class TestTagModel:
    def test_bare_tag_has_empty_namespace_and_key_is_slug(self, db_session: Session):
        tag = Tag(slug="hiking", name="hiking")
        db_session.add(tag)
        db_session.commit()
        assert tag.namespace == ""
        assert tag.key == "hiking"

    def test_namespaced_key(self):
        assert Tag(namespace="dog", slug="ruffles", name="Ruffles").key == "dog:ruffles"

    def test_namespace_slug_is_unique(self, db_session: Session):
        db_session.add(Tag(namespace="dog", slug="ruffles", name="a"))
        db_session.commit()
        db_session.add(Tag(namespace="dog", slug="ruffles", name="b"))
        with pytest.raises(IntegrityError):
            db_session.commit()
        db_session.rollback()

    def test_same_slug_in_different_namespaces_is_fine(self, db_session: Session):
        db_session.add(Tag(namespace="dog", slug="ruffles", name="a"))
        db_session.add(Tag(namespace="", slug="ruffles", name="b"))
        db_session.commit()
        assert len(db_session.exec(select(Tag)).all()) == 2


class TestGetOrCreate:
    def test_idempotent(self, db_session: Session):
        a = get_or_create_tag(db_session, "dog", "ruffles")
        b = get_or_create_tag(db_session, "dog", "ruffles")
        assert a.id == b.id
        assert len(db_session.exec(select(Tag)).all()) == 1

    def test_name_defaults_to_slug_and_is_kept_on_repeat(self, db_session: Session):
        a = get_or_create_tag(db_session, "", "saved-for-later", name="saved for later")
        b = get_or_create_tag(db_session, "", "saved-for-later", name="ignored")
        assert a.name == "saved for later"
        assert b.name == "saved for later"
        assert get_or_create_tag(db_session, "", "hiking").name == "hiking"

    def test_tag_by_key(self, db_session: Session):
        made = get_or_create_tag(db_session, "dog", "ruffles")
        assert tag_by_key(db_session, "dog:ruffles").id == made.id
        assert tag_by_key(db_session, "Dog:Ruffles").id == made.id
        assert tag_by_key(db_session, "cat:ruffles") is None


class TestSyncNoteTags:
    def test_creates_note_links_for_the_day(self, db_session: Session):
        note = make_note("2026-09-13", "Walked #dog:Ruffles, went #hiking.")
        added, removed = sync_note_tags(db_session, note)
        assert (added, removed) == (2, 0)
        day_links = links(db_session, target_type="day", target_id="2026-09-13")
        assert {l.source for l in day_links} == {"note"}
        assert sorted(t.key for t, _ in tags_for_target(db_session, "day", "2026-09-13")) == [
            "dog:ruffles",
            "hiking",
        ]

    def test_second_sync_changes_nothing(self, db_session: Session):
        note = make_note("2026-09-13", "#hiking")
        sync_note_tags(db_session, note)
        assert sync_note_tags(db_session, note) == (0, 0)
        assert len(links(db_session)) == 1

    def test_removed_hashtag_removes_only_its_note_link(self, db_session: Session):
        note = make_note("2026-09-13", "#hiking #rain")
        sync_note_tags(db_session, note)
        set_target_tags(db_session, "day", "2026-09-13", ["manual-one"])
        note.body = "#rain"
        assert sync_note_tags(db_session, note) == (0, 1)
        assert sorted(t.key for t, _ in tags_for_target(db_session, "day", "2026-09-13")) == [
            "manual-one",
            "rain",
        ]

    def test_existing_manual_link_is_left_alone(self, db_session: Session):
        set_target_tags(db_session, "day", "2026-09-13", ["hiking"])
        note = make_note("2026-09-13", "#hiking")
        assert sync_note_tags(db_session, note) == (0, 0)
        (link,) = links(db_session, target_id="2026-09-13")
        assert link.source == "manual"
        # and dropping the hashtag later does not take the manual link with it
        note.body = "nothing here"
        assert sync_note_tags(db_session, note) == (0, 0)
        assert len(links(db_session, target_id="2026-09-13")) == 1

    def test_empty_body(self, db_session: Session):
        note = make_note("2026-09-13", None)
        assert sync_note_tags(db_session, note) == (0, 0)

    def test_tags_of_other_days_are_untouched(self, db_session: Session):
        sync_note_tags(db_session, make_note("2026-09-12", "#hiking"))
        sync_note_tags(db_session, make_note("2026-09-13", "#rain"))
        assert len(links(db_session, target_id="2026-09-12")) == 1
        assert len(links(db_session, target_id="2026-09-13")) == 1


class TestSetTargetTags:
    def test_sets_and_replaces(self, db_session: Session):
        tags = set_target_tags(db_session, "song", "7", ["Rock", "dog:Ruffles"])
        assert sorted(t.key for t in tags) == ["dog:ruffles", "rock"]
        set_target_tags(db_session, "song", "7", ["rock", "new"])
        assert sorted(t.key for t, _ in tags_for_target(db_session, "song", "7")) == [
            "new",
            "rock",
        ]
        assert {l.source for l in links(db_session, target_id="7")} == {"manual"}

    def test_empty_list_clears_manual_links(self, db_session: Session):
        set_target_tags(db_session, "song", "7", ["rock"])
        assert set_target_tags(db_session, "song", "7", []) == []
        assert links(db_session, target_id="7") == []

    def test_note_links_are_neither_removed_nor_duplicated(self, db_session: Session):
        sync_note_tags(db_session, make_note("2026-09-13", "#hiking"))
        set_target_tags(db_session, "day", "2026-09-13", ["hiking", "extra"])
        day_links = links(db_session, target_id="2026-09-13")
        assert len(day_links) == 2
        by_key = {tag_by_key(db_session, k).id: k for k in ["hiking", "extra"]}
        sources = {by_key[l.tag_id]: l.source for l in day_links}
        assert sources == {"hiking": "note", "extra": "manual"}
        # removing it from the manual set leaves the note link
        set_target_tags(db_session, "day", "2026-09-13", [])
        assert [l.source for l in links(db_session, target_id="2026-09-13")] == ["note"]

    def test_each_source_owns_its_own_links(self, db_session: Session):
        from mydiary.tags import sync_joplin_note_tags

        sync_joplin_note_tags(db_session, "2026-09-13", ["hiking"])
        set_target_tags(db_session, "day", "2026-09-13", ["extra"])
        assert sorted((t.key, s) for t, s in tags_for_target(db_session, "day", "2026-09-13")) == [
            ("extra", "manual"),
            ("hiking", "joplin"),
        ]
        # clearing the manual set leaves the Joplin link; and the other way round
        set_target_tags(db_session, "day", "2026-09-13", [])
        assert [s for _, s in tags_for_target(db_session, "day", "2026-09-13")] == ["joplin"]
        set_target_tags(db_session, "day", "2026-09-13", ["hiking"])  # already there as joplin
        sync_joplin_note_tags(db_session, "2026-09-13", [])
        assert tags_for_target(db_session, "day", "2026-09-13") == []

    def test_joplin_tag_titles_are_keys_with_their_title_as_name(self, db_session: Session):
        from mydiary.tags import sync_joplin_note_tags

        sync_joplin_note_tags(db_session, "2026-09-13", ["Dog:Ruffles", "Saved For Later"])
        got = {t.key: t.name for t, _ in tags_for_target(db_session, "day", "2026-09-13")}
        assert got == {"dog:ruffles": "Dog:Ruffles", "saved-for-later": "Saved For Later"}

    def test_source_is_recorded(self, db_session: Session):
        set_target_tags(db_session, "article", "123", ["news"], source="pocket")
        (link,) = links(db_session, target_id="123")
        assert link.source == "pocket"

    def test_unknown_target_type(self, db_session: Session):
        with pytest.raises(UnknownTargetType):
            set_target_tags(db_session, "unicorn", "1", ["x"])
        with pytest.raises(UnknownTargetType):
            tags_for_target(db_session, "unicorn", "1")

    def test_unparseable_key_is_rejected(self, db_session: Session):
        with pytest.raises(ValueError):
            set_target_tags(db_session, "song", "7", ["!!!"])


class TestLookups:
    def test_tags_for_targets_is_batched_by_id(self, db_session: Session):
        set_target_tags(db_session, "article", "1", ["a", "b"])
        set_target_tags(db_session, "article", "2", ["b"])
        got = tags_for_targets(db_session, "article", ["1", "2", "3"])
        assert sorted(t.key for t in got["1"]) == ["a", "b"]
        assert [t.key for t in got["2"]] == ["b"]
        assert got["3"] == []

    def test_link_counts_and_namespaces(self, db_session: Session):
        set_target_tags(db_session, "article", "1", ["a", "dog:x"])
        set_target_tags(db_session, "article", "2", ["a"])
        get_or_create_tag(db_session, "book", "lonely")
        counts = tag_link_counts(db_session)
        assert counts[tag_by_key(db_session, "a").id] == 2
        assert counts[tag_by_key(db_session, "dog:x").id] == 1
        assert tag_by_key(db_session, "book:lonely").id not in counts
        assert namespaces(db_session) == [
            ("", 1),
            ("article", 0),
            ("book", 1),
            ("day", 0),
            ("dog", 1),
            ("recipe", 0),
            ("song", 0),
        ]

    def test_delete_tag_removes_links(self, db_session: Session):
        set_target_tags(db_session, "article", "1", ["a", "b"])
        delete_tag(db_session, tag_by_key(db_session, "a"))
        assert tag_by_key(db_session, "a") is None
        assert [t.key for t, _ in tags_for_target(db_session, "article", "1")] == ["b"]


class TestFindTags:
    def _seed(self, session: Session):
        set_target_tags(session, "song", "7", ["rock", "dog:ruffles"])
        set_target_tags(session, "article", "1", ["Saved For Later"], source="pocket", raw_names=True)
        get_or_create_tag(session, "book", "lonely")

    def test_everything_bare_tags_first_then_by_namespace_and_slug(self, db_session: Session):
        self._seed(db_session)
        assert [t.key for t in find_tags(db_session)] == [
            "rock",
            "saved-for-later",
            "book:lonely",
            "dog:ruffles",
        ]

    def test_exact_namespace_and_empty_for_bare(self, db_session: Session):
        self._seed(db_session)
        assert [t.key for t in find_tags(db_session, namespace="dog")] == ["dog:ruffles"]
        assert [t.key for t in find_tags(db_session, namespace="")] == ["rock", "saved-for-later"]
        assert find_tags(db_session, namespace="do") == []

    def test_q_matches_name_slug_or_namespace_ignoring_case(self, db_session: Session):
        self._seed(db_session)
        assert [t.key for t in find_tags(db_session, q="RUFF")] == ["dog:ruffles"]
        assert [t.key for t in find_tags(db_session, q=" for later ")] == ["saved-for-later"]
        assert [t.key for t in find_tags(db_session, q="boo")] == ["book:lonely"]

    def test_target_type_keeps_tags_on_that_kind(self, db_session: Session):
        self._seed(db_session)
        assert [t.key for t in find_tags(db_session, target_type="song")] == ["rock", "dog:ruffles"]
        assert find_tags(db_session, target_type="recipe") == []
        with pytest.raises(UnknownTargetType):
            find_tags(db_session, target_type="unicorn")

    def test_offset_and_limit(self, db_session: Session):
        self._seed(db_session)
        assert [t.key for t in find_tags(db_session, offset=1, limit=2)] == [
            "saved-for-later",
            "book:lonely",
        ]


class TestTargetsWithAllTags:
    def _ids(self, session: Session, target_type: str, keys):
        return sorted(session.exec(targets_with_all_tags(session, target_type, keys)).all())

    def _seed(self, session: Session):
        set_target_tags(session, "article", "1", ["news", "internet"])
        set_target_tags(session, "article", "2", ["news"])
        set_target_tags(session, "article", "3", ["internet"], source="pocket")
        set_target_tags(session, "song", "1", ["news", "internet"])

    def test_one_key(self, db_session: Session):
        self._seed(db_session)
        assert self._ids(db_session, "article", ["news"]) == ["1", "2"]

    def test_every_key_must_be_present(self, db_session: Session):
        self._seed(db_session)
        assert self._ids(db_session, "article", ["news", "internet"]) == ["1"]

    def test_keys_are_normalised_and_any_source_counts(self, db_session: Session):
        self._seed(db_session)
        assert self._ids(db_session, "article", ["Internet"]) == ["1", "3"]

    def test_a_repeated_key_counts_once(self, db_session: Session):
        self._seed(db_session)
        assert self._ids(db_session, "article", ["news", "news"]) == ["1", "2"]

    def test_a_key_with_no_tag_matches_nothing(self, db_session: Session):
        self._seed(db_session)
        assert self._ids(db_session, "article", ["news", "nothing"]) == []

    def test_an_unparseable_key_matches_nothing(self, db_session: Session):
        self._seed(db_session)
        assert self._ids(db_session, "article", ["news", "!!!"]) == []
        assert self._ids(db_session, "article", ["news", ""]) == []

    def test_other_target_types_are_ignored(self, db_session: Session):
        self._seed(db_session)
        assert self._ids(db_session, "song", ["news", "internet"]) == ["1"]
        assert self._ids(db_session, "dog", ["news"]) == []

    def test_unknown_target_type(self, db_session: Session):
        with pytest.raises(UnknownTargetType):
            targets_with_all_tags(db_session, "unicorn", ["news"])

    def test_no_keys_matches_nothing(self, db_session: Session):
        self._seed(db_session)
        assert self._ids(db_session, "article", []) == []


class TestHasAllTags:
    def _seed(self, session: Session):
        for i in (1, 2, 3):
            session.add(
                PocketArticle(
                    id=i, given_title=f"A{i}", resolved_title=f"A{i}",
                    url=f"https://example.com/{i}", favorite=False,
                    status=PocketStatusEnum.UNREAD,
                )
            )
        session.commit()
        set_target_tags(session, "article", "1", ["news", "internet"])
        set_target_tags(session, "article", "2", ["news"])

    def _ids(self, session: Session, keys):
        stmt = select(PocketArticle.id).where(
            has_all_tags(session, PocketArticle.id, "article", keys)
        )
        return sorted(session.exec(stmt).all())

    def test_filters_an_integer_id_column(self, db_session: Session):
        self._seed(db_session)
        assert self._ids(db_session, ["news"]) == [1, 2]
        assert self._ids(db_session, ["news", "internet"]) == [1]

    def test_an_unknown_key_matches_nothing(self, db_session: Session):
        self._seed(db_session)
        assert self._ids(db_session, ["news", "nothing"]) == []


class TestEditTag:
    def test_name_alone_changes_the_label_and_keeps_the_key(self, db_session: Session):
        tag = get_or_create_tag(db_session, "", "rock")
        edit_tag(db_session, tag, name="  Rock music ")
        assert (tag.key, tag.name) == ("rock", "Rock music")

    def test_empty_name_is_ignored(self, db_session: Session):
        tag = get_or_create_tag(db_session, "", "rock", name="Rock")
        edit_tag(db_session, tag, name="")
        assert tag.name == "Rock"

    def test_rekey_normalises_both_halves_and_keeps_links(self, db_session: Session):
        set_target_tags(db_session, "song", "7", ["rock"])
        tag = tag_by_key(db_session, "rock")
        edit_tag(db_session, tag, namespace="Genre", slug="Rock N Roll")
        assert tag.key == "genre:rock-n-roll"
        assert tag_by_key(db_session, "rock") is None
        assert [t.key for t, _ in tags_for_target(db_session, "song", "7")] == ["genre:rock-n-roll"]

    def test_default_name_follows_the_slug(self, db_session: Session):
        tag = get_or_create_tag(db_session, "", "rock")
        edit_tag(db_session, tag, slug="punk")
        assert tag.name == "punk"

    def test_a_chosen_name_stays_through_a_rekey(self, db_session: Session):
        tag = get_or_create_tag(db_session, "", "rock", name="Rock music")
        edit_tag(db_session, tag, slug="punk")
        assert tag.name == "Rock music"

    def test_none_or_empty_namespace_clears_it(self, db_session: Session):
        tag = get_or_create_tag(db_session, "genre", "rock")
        edit_tag(db_session, tag, namespace=None)
        assert tag.key == "rock"
        other = get_or_create_tag(db_session, "genre", "jazz")
        edit_tag(db_session, other, namespace="")
        assert other.key == "jazz"

    def test_unset_fields_are_left_alone(self, db_session: Session):
        tag = get_or_create_tag(db_session, "genre", "rock", name="Rock")
        edit_tag(db_session, tag)
        assert (tag.key, tag.name) == ("genre:rock", "Rock")

    def test_key_taken_by_another_tag_is_refused(self, db_session: Session):
        get_or_create_tag(db_session, "", "hiking")
        tag = get_or_create_tag(db_session, "genre", "rock")
        with pytest.raises(TagKeyTaken, match="hiking"):
            edit_tag(db_session, tag, namespace="", slug="hiking")
        assert tag.key == "genre:rock"

    def test_a_conflict_is_not_a_value_error(self):
        # keeps a 409 out of the route's 422 handler for bad input
        for error in (TagKeyTaken, TagWrittenInNotes):
            assert issubclass(error, TagConflict)
            assert not issubclass(error, ValueError)

    def test_rekey_onto_its_own_key_is_fine(self, db_session: Session):
        tag = get_or_create_tag(db_session, "", "rock")
        edit_tag(db_session, tag, slug="Rock", name="Rock!")
        assert (tag.key, tag.name) == ("rock", "Rock!")

    def test_a_tag_written_in_a_note_cannot_be_rekeyed(self, db_session: Session):
        sync_note_tags(db_session, make_note("2026-09-13", "#hiking"))
        tag = tag_by_key(db_session, "hiking")
        with pytest.raises(TagWrittenInNotes, match="1 note"):
            edit_tag(db_session, tag, slug="walking")
        # its label is still free to change
        edit_tag(db_session, tag, name="Hiking!")
        assert (tag.key, tag.name) == ("hiking", "Hiking!")

    def test_a_manual_link_does_not_block_a_rekey(self, db_session: Session):
        set_target_tags(db_session, "day", "2026-09-13", ["hiking"])
        tag = tag_by_key(db_session, "hiking")
        edit_tag(db_session, tag, slug="walking")
        assert tag.key == "walking"

    def test_nothing_slug_shaped_is_a_value_error(self, db_session: Session):
        tag = get_or_create_tag(db_session, "", "rock")
        with pytest.raises(ValueError):
            edit_tag(db_session, tag, slug="!!!")
        with pytest.raises(ValueError):
            edit_tag(db_session, tag, slug=None)
        with pytest.raises(ValueError):
            edit_tag(db_session, tag, namespace="!!!")
        assert tag.key == "rock"


class TestResolution:
    def test_registry_shape(self):
        assert set(ENTITY_KINDS) >= {"day", "dog", "recipe", "song", "article"}
        assert ENTITY_KINDS["article"].resolve is None
        assert ENTITY_KINDS["song"].frontend_route == "performSong"

    def test_dog_resolves_by_slugified_name(self, db_session: Session):
        dog = Dog(name="Ruffles")
        db_session.add(dog)
        db_session.commit()
        ref = resolve_tag(db_session, get_or_create_tag(db_session, "dog", "ruffles"))
        assert ref is not None
        assert (ref.kind, ref.id, ref.label) == ("dog", str(dog.id), "Ruffles")

    def test_no_row_and_ambiguous_rows_do_not_resolve(self, db_session: Session):
        tag = get_or_create_tag(db_session, "dog", "ruffles")
        assert resolve_tag(db_session, tag) is None
        db_session.add(Dog(name="Ruffles"))
        db_session.add(Dog(name="ruffles"))
        db_session.commit()
        assert resolve_tag(db_session, tag) is None

    def test_unregistered_namespace_and_bare_tag_do_not_resolve(self, db_session: Session):
        assert resolve_tag(db_session, get_or_create_tag(db_session, "book", "x")) is None
        assert resolve_tag(db_session, get_or_create_tag(db_session, "", "x")) is None

    def test_song_resolves_with_a_route(self, db_session: Session):
        song = PerformSong(name="Wonderwall", artist_name="Oasis")
        db_session.add(song)
        db_session.commit()
        ref = resolve_tag(db_session, get_or_create_tag(db_session, "song", "wonderwall"))
        assert (ref.id, ref.label, ref.frontend_route) == (
            str(song.id),
            "Wonderwall",
            "performSong",
        )

    def test_day_resolves_to_a_note_by_title(self, db_session: Session):
        db_session.add(make_note("2026-09-13", ""))
        db_session.commit()
        ref = resolve_tag(db_session, get_or_create_tag(db_session, "day", "2026-09-13"))
        assert (ref.kind, ref.id, ref.frontend_route) == ("day", "2026-09-13", "MyDiaryDay")
        assert resolve_tag(db_session, get_or_create_tag(db_session, "day", "2026-01-01")) is None


class TestTagTargets:
    def test_hydrates_every_kind_and_skips_missing_rows(self, db_session: Session):
        song = PerformSong(name="Wonderwall")
        db_session.add(song)
        db_session.add(make_note("2026-09-13", "#hiking"))
        db_session.commit()
        sync_note_tags(db_session, db_session.exec(select(JoplinNote)).one())
        set_target_tags(db_session, "song", str(song.id), ["hiking"])
        set_target_tags(db_session, "song", "9999", ["hiking"])  # no such song

        refs = tag_targets(db_session, tag_by_key(db_session, "hiking"))
        assert [(r.kind, r.id, r.label, r.source) for r in refs] == [
            ("day", "2026-09-13", "2026-09-13", "note"),
            ("song", str(song.id), "Wonderwall", "manual"),
        ]
        assert refs[1].frontend_route == "performSong"

    def test_days_are_newest_first_and_need_no_note_row(self, db_session: Session):
        set_target_tags(db_session, "day", "2026-09-01", ["hiking"])
        set_target_tags(db_session, "day", "2026-09-13", ["hiking"])
        refs = tag_targets(db_session, tag_by_key(db_session, "hiking"))
        assert [r.id for r in refs] == ["2026-09-13", "2026-09-01"]
