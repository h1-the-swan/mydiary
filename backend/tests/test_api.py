import contextlib
import inspect
import json
from datetime import date, datetime, timezone
import pendulum
import pytest
from pathlib import Path
from fastapi.testclient import TestClient
from sqlmodel import SQLModel, create_engine, Session, select
from sqlmodel.pool import StaticPool

from mydiary.models import (
    Dog,
    JoplinNote,
    MyDiaryImage,
    PerformSong,
    PocketArticle,
    PocketStatusEnum,
    TimeZoneChange,
    SpellingBeeDefinition,
    SpellingBeeMiss,
    SpellingBeePuzzle,
)
from mydiary.api import (
    app,
    get_job_joplin_factory,
    get_job_session_factory,
    get_mydiary_spotify_or_none,
    get_photo_jobs,
    get_session,
)
from mydiary.photo_jobs import PhotoJobRegistry
from tests.photo_job_helpers import failed_photos, sync
from mydiary.immich_photos import UPLOADS_ALBUM
from mydiary.photo_source import PhotoKind

# a well-formed asset id that the fake Immich doesn't have
MISSING_ASSET = "a5e70000-0000-4000-8000-0000000000ff"


@pytest.fixture(name="session")
def session_fixture():
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    SQLModel.metadata.create_all(engine)
    with Session(engine) as session:
        yield session


@pytest.fixture(autouse=True)
def reset_note_sync_status():
    from mydiary.api import reset_note_sync_status

    reset_note_sync_status()
    yield
    reset_note_sync_status()


@pytest.fixture(name="client")
def client_fixture(session: Session):
    def get_session_override():
        return session

    app.dependency_overrides[get_session] = get_session_override
    # PerformSong saves look up their track; never reach the real Spotify here
    app.dependency_overrides[get_mydiary_spotify_or_none] = lambda: None
    # Photo Jobs use the test's session from their thread; the test waits
    # for each job, so the two never use it at once
    app.dependency_overrides[get_job_session_factory] = lambda: lambda: contextlib.nullcontext(session)
    jobs = PhotoJobRegistry()
    app.dependency_overrides[get_photo_jobs] = lambda: jobs
    client = TestClient(app)
    yield client
    app.dependency_overrides.clear()


def test_health_check(client: TestClient):
    response = client.get("/testhealthcheck")
    assert response.status_code == 200


def test_db_status(client: TestClient):
    response = client.get("/db_status")
    assert response.status_code == 200
    assert response.json()["db_is_initialized"] is True


class TestPocketArticle:
    def test_read_pocket_articles(self, rootdir, session: Session, client: TestClient):
        from mydiary.pocket_connector import MyDiaryPocket

        mydiary_pocket = MyDiaryPocket()
        fp = Path(rootdir).joinpath("pocketitem.json")
        article_json = json.loads(fp.read_text())
        article = PocketArticle.from_pocket_item(article_json)
        now = pendulum.now(tz='UTC')
        article.time_last_api_sync = now
        # session.add(article)
        # session.commit()
        mydiary_pocket.save_articles_to_database([article], session)
        assert article.id is not None

        response = client.get("/pocket/articles")
        data = response.json()

        assert response.status_code == 200

        assert len(data) == 1
        assert data[0]["given_title"] == article.given_title
        assert data[0]["url"] == article.url
        assert data[0]["favorite"] == article.favorite
        assert data[0]["status"] == article.status
        # time_added/time_updated are stored as naive local datetimes (from datetime.fromtimestamp).
        # Compare components directly — pendulum.parse() would wrongly assume UTC.
        assert datetime.fromisoformat(data[0]["time_added"]) == article.time_added
        assert datetime.fromisoformat(data[0]["time_updated"]) == article.time_updated
        # assert pendulum.parse(data[0]["time_read"]).timestamp() == article.time_read.timestamp()
        # assert pendulum.parse(data[0]["time_favorited"]).timestamp() == article.time_favorited.timestamp()
        assert data[0]["time_read"] is None
        assert data[0]["time_favorited"] is None
        assert pendulum.parse(data[0]["time_last_api_sync"]).timestamp() == article.time_last_api_sync.timestamp()
        assert data[0]["listen_duration_estimate"] == article.listen_duration_estimate
        assert data[0]["word_count"] == article.word_count
        assert data[0]["top_image_url"] == article.top_image_url
        assert len(data[0]["tags"]) == 3
        tags = data[0]["tags"]
        assert [t["name"] for t in tags] == ["internet", "news", "quickbites"]
        assert [t["key"] for t in tags] == ["internet", "news", "quickbites"]

    def test_update_pocket_article(self, rootdir, session: Session, client: TestClient):
        from mydiary.pocket_connector import MyDiaryPocket

        mydiary_pocket = MyDiaryPocket()
        fp = Path(rootdir).joinpath("pocketitem.json")
        article_json = json.loads(fp.read_text())
        article = PocketArticle.from_pocket_item(article_json)
        # article._pocket_tags = []
        # session.add(article)
        # session.commit()
        mydiary_pocket.save_articles_to_database([article], session)

        response = client.patch(
            f"/pocket/articles/{article_json['item_id']}",
            json={
                "resolved_title": "dddd",
                "pocket_tags": ["internet", "news", "quickbites"],
            },
        )
        d = response.json()

        assert response.status_code == 200
        assert d["resolved_title"] == "dddd"
        assert d["url"] == article.url
        tags = d["tags"]
        assert [t["name"] for t in tags] == ["internet", "news", "quickbites"]
        assert [t["key"] for t in tags] == ["internet", "news", "quickbites"]

    def test_update_pocket_article_missing(self, client: TestClient):
        response = client.patch("/pocket/articles/99999", json={"resolved_title": "X"})
        assert response.status_code == 404

    def test_update_pocket_article_from_json(
        self, rootdir, session: Session, client: TestClient
    ):
        from mydiary.pocket_connector import MyDiaryPocket

        mydiary_pocket = MyDiaryPocket()
        fp = Path(rootdir).joinpath("pocketitem.json")
        article_json = json.loads(fp.read_text())
        article = PocketArticle.from_pocket_item(article_json)
        raindrop_id = 917478042
        article.raindrop_id = raindrop_id
        # article._pocket_tags = []
        # session.add(article)
        # session.commit()
        mydiary_pocket.save_articles_to_database([article], session)

        fp2 = Path(rootdir).joinpath("pocketitemupdate.json")
        article_update_json = json.loads(fp2.read_text())

        response = client.patch(
            f"/pocket/articles/{article_json['item_id']}",
            json=article_update_json,
        )
        d = response.json()

        assert response.status_code == 200
        assert (
            d["resolved_title"]
            == "A dancing cactus toy that raps in Polish about cocaine withdrawal has been pulled from sale"
        )
        assert d["url"] == article.url
        tags = d["tags"]
        assert [t["name"] for t in tags] == ["internet", "news", "quickbites"]
        assert [t["key"] for t in tags] == ["internet", "news", "quickbites"]
        assert d["raindrop_id"] == raindrop_id

        db_article = session.get(PocketArticle, article.id)
        assert db_article.status == PocketStatusEnum.ARCHIVED
        assert db_article.favorite is False
        assert db_article.word_count == 398
        assert db_article.listen_duration_estimate == 154
        assert db_article.time_added.year == 2021
        assert db_article.time_added.day == 4
        assert db_article.time_read.day == 8
        assert db_article.raindrop_id == raindrop_id

    def test_filter_by_status(self, session: Session, client: TestClient):
        unread = PocketArticle(
            id=1, given_title="Unread", resolved_title="Unread",
            url="https://example.com/1", favorite=False, status=PocketStatusEnum.UNREAD,
        )
        archived = PocketArticle(
            id=2, given_title="Archived", resolved_title="Archived",
            url="https://example.com/2", favorite=False, status=PocketStatusEnum.ARCHIVED,
        )
        session.add(unread)
        session.add(archived)
        session.commit()

        response = client.get("/pocket/articles", params={"status": 0})
        data = response.json()
        assert response.status_code == 200
        assert len(data) == 1
        assert data[0]["resolved_title"] == "Unread"

        response = client.get("/pocket/articles", params={"status": 1})
        data = response.json()
        assert len(data) == 1
        assert data[0]["resolved_title"] == "Archived"

    def test_filter_by_year(self, session: Session, client: TestClient):
        article_2021 = PocketArticle(
            id=1, given_title="Old Article", resolved_title="Old Article",
            url="https://example.com/1", favorite=False, status=PocketStatusEnum.UNREAD,
            time_added=pendulum.datetime(2021, 6, 1, tz="UTC"),
        )
        article_2023 = PocketArticle(
            id=2, given_title="New Article", resolved_title="New Article",
            url="https://example.com/2", favorite=False, status=PocketStatusEnum.UNREAD,
            time_added=pendulum.datetime(2023, 6, 1, tz="UTC"),
        )
        session.add(article_2021)
        session.add(article_2023)
        session.commit()

        response = client.get("/pocket/articles", params={"year": 2021})
        data = response.json()
        assert response.status_code == 200
        assert len(data) == 1
        assert data[0]["resolved_title"] == "Old Article"

        response = client.get("/pocket/articles", params={"year": 2023})
        data = response.json()
        assert len(data) == 1
        assert data[0]["resolved_title"] == "New Article"

    def test_filter_by_date_range(self, session: Session, client: TestClient):
        jan = PocketArticle(
            id=1, given_title="January", resolved_title="January",
            url="https://example.com/1", favorite=False, status=PocketStatusEnum.UNREAD,
            time_added=pendulum.datetime(2023, 1, 15, tz="UTC"),
        )
        mar = PocketArticle(
            id=2, given_title="March", resolved_title="March",
            url="https://example.com/2", favorite=False, status=PocketStatusEnum.UNREAD,
            time_added=pendulum.datetime(2023, 3, 15, tz="UTC"),
        )
        jun = PocketArticle(
            id=3, given_title="June", resolved_title="June",
            url="https://example.com/3", favorite=False, status=PocketStatusEnum.UNREAD,
            time_added=pendulum.datetime(2023, 6, 15, tz="UTC"),
        )
        session.add(jan)
        session.add(mar)
        session.add(jun)
        session.commit()

        response = client.get("/pocket/articles", params={"dateMin": "2023-02-01", "dateMax": "2023-05-01"})
        data = response.json()
        assert response.status_code == 200
        assert len(data) == 1
        assert data[0]["resolved_title"] == "March"

    # def test_read_perform_song_missing(self, session: Session, client: TestClient):
    #     perform_song_id = 11
    #     response = client.get(f'/performsongs/{perform_song_id}')
    #     assert response.status_code == 404


class TestPerformSong:
    perform_song_data = [
        {
            "name": "Ironic",
            "artist_name": "Alanis Morissette",
            "learned": True,
            "spotify_id": "4oGTdOClZUxcM2H3UmXlwL",
            "notes": "capo 2nd fret?",
            "lyrics": "It's like rain on your wedding day\nIt's a free ride when you've already paid",
        },
        {
            "name": "Stay (I Missed You)",
            "artist_name": "Lisa Loeb",
            "learned": False,
            "spotify_id": "00U1MDChdOTxWwtKoOoBXE",
        },
    ]

    def test_create_perform_song(self, client: TestClient):
        response = client.post("/performsongs/", json=self.perform_song_data[0])
        d = response.json()

        assert response.status_code == 200
        assert d["name"] == "Ironic"
        assert d["artist_name"] == "Alanis Morissette"
        assert d["learned"] == True
        assert d["spotify_id"] == "4oGTdOClZUxcM2H3UmXlwL"
        assert d["notes"] == "capo 2nd fret?"
        assert (
            d["lyrics"]
            == "It's like rain on your wedding day\nIt's a free ride when you've already paid"
        )

    def test_read_perform_songs(self, session: Session, client: TestClient):
        perform_song_1 = PerformSong(**self.perform_song_data[0])
        perform_song_2 = PerformSong(**self.perform_song_data[1])
        session.add(perform_song_1)
        session.add(perform_song_2)
        session.commit()
        assert perform_song_1.id is not None
        assert perform_song_2.id is not None

        response = client.get("/performsongs/")
        data = response.json()

        assert response.status_code == 200

        assert len(data) == 2
        assert data[0]["name"] == perform_song_1.name
        assert data[0]["artist_name"] == perform_song_1.artist_name
        assert data[0]["learned"] == perform_song_1.learned
        assert data[0]["spotify_id"] == perform_song_1.spotify_id
        assert data[1]["name"] == perform_song_2.name
        assert data[1]["artist_name"] == perform_song_2.artist_name
        assert data[1]["learned"] == perform_song_2.learned
        assert data[1]["spotify_id"] == perform_song_2.spotify_id

    def test_read_perform_song(self, session: Session, client: TestClient):
        perform_song_1 = PerformSong(**self.perform_song_data[0])
        session.add(perform_song_1)
        session.commit()

        response = client.get(f"/performsongs/{perform_song_1.id}")
        data = response.json()

        assert response.status_code == 200

        assert data["name"] == perform_song_1.name
        assert data["artist_name"] == perform_song_1.artist_name
        assert data["learned"] == perform_song_1.learned
        assert data["spotify_id"] == perform_song_1.spotify_id

    def test_read_perform_song_missing(self, session: Session, client: TestClient):
        perform_song_id = 11
        response = client.get(f"/performsongs/{perform_song_id}")
        assert response.status_code == 404

    def test_update_perform_song(self, session: Session, client: TestClient):
        perform_song_1 = PerformSong(**self.perform_song_data[0])
        session.add(perform_song_1)
        session.commit()
        assert perform_song_1.id is not None

        response = client.patch(
            f"/performsongs/{perform_song_1.id}", json={"notes": "capo 3rd fret"}
        )
        d = response.json()

        assert response.status_code == 200
        assert d["name"] == "Ironic"
        assert d["notes"] == "capo 3rd fret"
        assert d["id"] == perform_song_1.id

    def test_update_perform_song_missing(self, session: Session, client: TestClient):
        perform_song_id = 11
        response = client.patch(
            f"/performsongs/{perform_song_id}", json={"notes": "capo 3rd fret"}
        )
        assert response.status_code == 404

    def test_perform_song_dates_are_calendar_dates(self, client: TestClient):
        response = client.post(
            "/performsongs/",
            json={"name": "Dated Song", "learned": True,
                  "added_date": "2026-05-01", "learned_date": "2026-05-03"},
        )
        assert response.status_code == 200
        d = response.json()
        assert d["added_date"] == "2026-05-01"
        assert d["learned_date"] == "2026-05-03"

        # a save that leaves the dates out doesn't move them
        response = client.patch(f"/performsongs/{d['id']}", json={"name": "Renamed Song"})
        assert response.status_code == 200
        response = client.get(f"/performsongs/{d['id']}")
        assert response.json()["added_date"] == "2026-05-01"
        assert response.json()["learned_date"] == "2026-05-03"

        response = client.patch(f"/performsongs/{d['id']}", json={"learned_date": None})
        assert response.json()["learned_date"] is None
        assert response.json()["added_date"] == "2026-05-01"

    def test_perform_song_date_rejects_a_time_of_day(self, session: Session, client: TestClient):
        perform_song_1 = PerformSong(name="Dated Song", added_date=date(2026, 5, 1))
        session.add(perform_song_1)
        session.commit()

        # what the old form sent: toISOString() of a local midnight west of UTC
        response = client.patch(
            f"/performsongs/{perform_song_1.id}",
            json={"added_date": "2026-05-01T04:00:00.000Z"},
        )
        assert response.status_code == 422
        session.refresh(perform_song_1)
        assert perform_song_1.added_date == date(2026, 5, 1)

    def test_delete_perform_song(self, session: Session, client: TestClient):
        perform_song_1 = PerformSong(**self.perform_song_data[0])
        session.add(perform_song_1)
        session.commit()
        assert perform_song_1.id is not None

        response = client.delete(f"/performsongs/{perform_song_1.id}")

        perform_song_in_db = session.get(PerformSong, perform_song_1.id)

        assert response.status_code == 200

        assert perform_song_in_db is None

    def test_delete_perform_song_missing(self, session: Session, client: TestClient):
        perform_song_id = 11
        response = client.delete(f"/performsongs/{perform_song_id}")
        assert response.status_code == 404


class TestSpellingBee:
    def _post(self, client: TestClient, puzzle_date: str, words, **kwargs):
        body = {"puzzle_date": puzzle_date, "words": words, **kwargs}
        return client.post("/spellingbee/misses/", json=body)

    def _seed(self, session: Session, puzzle_date: str, words):
        for word in words:
            session.add(
                SpellingBeeMiss(
                    puzzle_date=pendulum.parse(puzzle_date).date(),
                    word=word,
                    created_at=pendulum.now("UTC"),
                )
            )
        session.commit()

    def test_create_misses(self, session: Session, client: TestClient):
        response = self._post(
            client, "2026-08-07", ["candid", "CADDY", "dyadic", "indicia"]
        )
        assert response.status_code == 200
        data = response.json()
        assert [m["word"] for m in data["created"]] == [
            "CANDID",
            "CADDY",
            "DYADIC",
            "INDICIA",
        ]
        assert data["skipped"] == []
        assert data["invalid"] == []

    def test_create_misses_is_idempotent(self, session: Session, client: TestClient):
        self._post(client, "2026-08-07", ["CANDID", "CADDY"])
        response = self._post(client, "2026-08-07", ["CANDID", "CADDY", "DYADIC"])
        assert response.status_code == 200
        data = response.json()
        assert sorted(data["skipped"]) == ["CADDY", "CANDID"]
        assert [m["word"] for m in data["created"]] == ["DYADIC"]
        # no duplicate rows
        misses = session.exec(select(SpellingBeeMiss)).all()
        assert len(misses) == 3

    def test_create_misses_rejects_short_words(
        self, session: Session, client: TestClient
    ):
        response = self._post(client, "2026-08-07", ["CANDID", "CAD"])
        data = response.json()
        assert data["invalid"] == ["CAD"]
        assert [m["word"] for m in data["created"]] == ["CANDID"]

    def test_same_word_on_two_dates_is_two_rows(
        self, session: Session, client: TestClient
    ):
        self._post(client, "2026-08-07", ["CANDID", "CADDY"])
        self._post(client, "2026-08-08", ["CANDID", "DYADIC"])
        misses = session.exec(select(SpellingBeeMiss)).all()
        assert len(misses) == 4

    def test_pangram_is_derived_not_stored(self, session: Session, client: TestClient):
        response = self._post(client, "2026-08-07", ["CANDIDLY", "CADDY"])
        by_word = {m["word"]: m for m in response.json()["created"]}
        assert by_word["CANDIDLY"]["is_pangram"] is True
        assert by_word["CADDY"]["is_pangram"] is False

    def test_read_misses_filtered_by_date(self, session: Session, client: TestClient):
        self._seed(session, "2026-08-07", ["CANDID", "CADDY"])
        self._seed(session, "2026-08-08", ["DYADIC"])
        response = client.get("/spellingbee/misses/", params={"puzzle_date": "2026-08-08"})
        assert response.status_code == 200
        assert [m["word"] for m in response.json()] == ["DYADIC"]

    def test_words_rollup(self, session: Session, client: TestClient):
        self._seed(session, "2026-08-07", ["CANDID", "CADDY"])
        self._seed(session, "2026-08-08", ["CANDID"])
        response = client.get("/spellingbee/words/")
        assert response.status_code == 200
        words = {w["word"]: w for w in response.json()}
        assert words["CANDID"]["times_missed"] == 2
        assert [m["puzzle_date"] for m in words["CANDID"]["misses"]] == [
            "2026-08-07",
            "2026-08-08",
        ]
        assert words["CANDID"]["first_missed"] == "2026-08-07"
        assert words["CANDID"]["last_missed"] == "2026-08-08"
        assert words["CADDY"]["times_missed"] == 1

    def test_words_rollup_carries_miss_ids_for_deletion(
        self, session: Session, client: TestClient
    ):
        # removing one day of a repeatedly-missed word needs its row id
        self._seed(session, "2026-08-07", ["CANDID"])
        self._seed(session, "2026-08-08", ["CANDID"])
        word = client.get("/spellingbee/words/").json()[0]
        ids = [m["id"] for m in word["misses"]]
        assert len(ids) == 2 and all(isinstance(i, int) for i in ids)

        client.delete(f"/spellingbee/misses/{ids[0]}")
        after = client.get("/spellingbee/words/").json()[0]
        assert after["times_missed"] == 1
        assert [m["puzzle_date"] for m in after["misses"]] == ["2026-08-08"]

    def test_words_rollup_sorts_most_missed_first(
        self, session: Session, client: TestClient
    ):
        self._seed(session, "2026-08-07", ["CANDID", "CADDY"])
        self._seed(session, "2026-08-08", ["CANDID"])
        response = client.get("/spellingbee/words/")
        assert [w["word"] for w in response.json()] == ["CANDID", "CADDY"]

    def test_words_rollup_min_misses(self, session: Session, client: TestClient):
        self._seed(session, "2026-08-07", ["CANDID", "CADDY"])
        self._seed(session, "2026-08-08", ["CANDID"])
        response = client.get("/spellingbee/words/", params={"min_misses": 2})
        assert [w["word"] for w in response.json()] == ["CANDID"]

    def test_hive_center_is_in_every_word(self, session: Session, client: TestClient):
        self._seed(session, "2026-08-07", ["CANDID", "CADDY", "DYADIC", "INDICIA"])
        response = client.get("/spellingbee/hives/")
        assert response.status_code == 200
        hive = response.json()[0]
        assert len(hive["outer_letters"]) == 6
        assert hive["center_letter"] not in hive["outer_letters"]
        assert all(hive["center_letter"] in word for word in hive["words"])
        assert hive["exact"] is False

    def test_thin_date_is_skipped_unless_its_letters_are_recorded(
        self, session: Session, client: TestClient
    ):
        # two words alone would give a board that is mostly invented padding
        self._seed(session, "2026-08-07", ["CANDID", "CANDY"])
        assert client.get("/spellingbee/hives/").json() == []

        # recorded letters are exact however few words there are
        client.put(
            "/spellingbee/puzzles/2026-08-07",
            json={"center_letter": "D", "outer_letters": "CANIYL"},
        )
        hives = client.get("/spellingbee/hives/").json()
        assert len(hives) == 1
        assert hives[0]["exact"] is True

    def test_hive_uses_recorded_letters_when_present(
        self, session: Session, client: TestClient
    ):
        self._seed(session, "2026-08-07", ["CANDID", "CADDY", "DYADIC"])
        response = client.put(
            "/spellingbee/puzzles/2026-08-07",
            json={"center_letter": "D", "outer_letters": "CANIYL"},
        )
        assert response.status_code == 200
        hive = client.get("/spellingbee/hives/").json()[0]
        assert hive["exact"] is True
        assert hive["center_letter"] == "D"
        assert sorted(hive["outer_letters"]) == list("ACILNY")

    def test_puzzle_upsert_accepts_s(self, session: Session, client: TestClient):
        # S is rare in real puzzles but it does happen -- never reject it
        response = client.put(
            "/spellingbee/puzzles/2026-08-07",
            json={"center_letter": "S", "outer_letters": "ANDIER"},
        )
        assert response.status_code == 200
        assert response.json()["center_letter"] == "S"

    def test_puzzle_upsert_rejects_wrong_letter_count(
        self, session: Session, client: TestClient
    ):
        response = client.put(
            "/spellingbee/puzzles/2026-08-07",
            json={"center_letter": "D", "outer_letters": "CAN"},
        )
        assert response.status_code == 422

    def test_puzzle_upsert_rejects_duplicate_letters(
        self, session: Session, client: TestClient
    ):
        response = client.put(
            "/spellingbee/puzzles/2026-08-07",
            json={"center_letter": "D", "outer_letters": "CANIYD"},
        )
        assert response.status_code == 422

    def test_puzzle_upsert_replaces_existing(self, session: Session, client: TestClient):
        client.put(
            "/spellingbee/puzzles/2026-08-07",
            json={"center_letter": "D", "outer_letters": "CANIYL"},
        )
        client.put(
            "/spellingbee/puzzles/2026-08-07",
            json={"center_letter": "C", "outer_letters": "ANDIYL"},
        )
        puzzles = session.exec(select(SpellingBeePuzzle)).all()
        assert len(puzzles) == 1
        assert puzzles[0].center_letter == "C"

    def test_update_miss(self, session: Session, client: TestClient):
        self._seed(session, "2026-08-07", ["CANDID"])
        miss = session.exec(select(SpellingBeeMiss)).one()
        response = client.patch(
            f"/spellingbee/misses/{miss.id}", json={"word": "candied"}
        )
        assert response.status_code == 200
        assert response.json()["word"] == "CANDIED"
        # the untouched field survives
        assert response.json()["puzzle_date"] == "2026-08-07"

    def test_update_miss_missing(self, session: Session, client: TestClient):
        response = client.patch("/spellingbee/misses/999", json={"word": "CANDID"})
        assert response.status_code == 404

    def test_delete_miss(self, session: Session, client: TestClient):
        self._seed(session, "2026-08-07", ["CANDID"])
        miss = session.exec(select(SpellingBeeMiss)).one()
        response = client.delete(f"/spellingbee/misses/{miss.id}")
        assert response.status_code == 200
        assert session.get(SpellingBeeMiss, miss.id) is None

    def test_delete_last_miss_drops_the_dates_letters(
        self, session: Session, client: TestClient
    ):
        # letters left on an empty date would refuse the next add for that
        # date, checked against a puzzle that no longer has any words
        self._seed(session, "2026-08-07", ["CANDID", "CADDY"])
        client.put(
            "/spellingbee/puzzles/2026-08-07",
            json={"center_letter": "C", "outer_letters": "ADINEY"},
        )
        first, second = session.exec(select(SpellingBeeMiss)).all()

        client.delete(f"/spellingbee/misses/{first.id}")
        assert session.get(SpellingBeePuzzle, date(2026, 8, 7)) is not None

        client.delete(f"/spellingbee/misses/{second.id}")
        session.expire_all()
        assert session.get(SpellingBeePuzzle, date(2026, 8, 7)) is None

    def test_moving_last_miss_off_a_date_drops_its_letters(
        self, session: Session, client: TestClient
    ):
        self._seed(session, "2026-08-07", ["CANDID"])
        client.put(
            "/spellingbee/puzzles/2026-08-07",
            json={"center_letter": "C", "outer_letters": "ADINEY"},
        )
        miss = session.exec(select(SpellingBeeMiss)).one()

        client.patch(f"/spellingbee/misses/{miss.id}", json={"word": "CADDY"})
        assert session.get(SpellingBeePuzzle, date(2026, 8, 7)) is not None

        client.patch(
            f"/spellingbee/misses/{miss.id}", json={"puzzle_date": "2026-08-08"}
        )
        session.expire_all()
        assert session.get(SpellingBeePuzzle, date(2026, 8, 7)) is None

    def test_bulk_delete_misses(self, session: Session, client: TestClient):
        # a whole day filed under the wrong date comes off in one go, and the
        # same word on another day stays
        self._seed(session, "2026-08-07", ["CANDID", "CADDY"])
        self._seed(session, "2026-08-08", ["CANDID"])
        client.put(
            "/spellingbee/puzzles/2026-08-07",
            json={"center_letter": "C", "outer_letters": "ADINEY"},
        )
        wrong_day = session.exec(
            select(SpellingBeeMiss.id).where(
                SpellingBeeMiss.puzzle_date == date(2026, 8, 7)
            )
        ).all()

        response = client.post(
            "/spellingbee/misses/delete", json={"ids": list(wrong_day)}
        )
        assert response.status_code == 200
        assert response.json() == {"deleted": 2}

        session.expire_all()
        left = session.exec(select(SpellingBeeMiss)).all()
        assert [(m.puzzle_date, m.word) for m in left] == [
            (date(2026, 8, 8), "CANDID")
        ]
        assert session.get(SpellingBeePuzzle, date(2026, 8, 7)) is None

    def test_bulk_delete_with_an_unknown_id_deletes_nothing(
        self, session: Session, client: TestClient
    ):
        self._seed(session, "2026-08-07", ["CANDID"])
        miss = session.exec(select(SpellingBeeMiss)).one()
        response = client.post(
            "/spellingbee/misses/delete", json={"ids": [miss.id, 999]}
        )
        assert response.status_code == 404
        session.expire_all()
        assert session.get(SpellingBeeMiss, miss.id) is not None

    def test_delete_miss_missing(self, session: Session, client: TestClient):
        response = client.delete("/spellingbee/misses/999")
        assert response.status_code == 404

    def test_definition_is_cached_after_first_lookup(
        self, session: Session, client: TestClient, monkeypatch
    ):
        calls = []

        def fake_fetch(word, timeout=10):
            calls.append(word)
            return "Frank and outspoken.", "adjective"

        monkeypatch.setattr("mydiary.api.fetch_definition", fake_fetch)

        first = client.post("/spellingbee/definitions/candid")
        assert first.status_code == 200
        assert first.json()["definition"] == "Frank and outspoken."
        assert first.json()["part_of_speech"] == "adjective"

        second = client.post("/spellingbee/definitions/CANDID")
        assert second.json()["definition"] == "Frank and outspoken."
        # the whole point of the cache: one lookup, not two
        assert calls == ["CANDID"]

    def test_definition_not_found_is_cached_too(
        self, session: Session, client: TestClient, monkeypatch
    ):
        calls = []

        def fake_fetch(word, timeout=10):
            calls.append(word)
            return None, None

        monkeypatch.setattr("mydiary.api.fetch_definition", fake_fetch)

        client.post("/spellingbee/definitions/DYADIC")
        client.post("/spellingbee/definitions/DYADIC")
        # a missing definition is an answer worth remembering
        assert calls == ["DYADIC"]
        row = session.get(SpellingBeeDefinition, "DYADIC")
        assert row is not None
        assert row.definition is None

    def test_definition_refresh_forces_a_new_lookup(
        self, session: Session, client: TestClient, monkeypatch
    ):
        calls = []

        def fake_fetch(word, timeout=10):
            calls.append(word)
            return f"sense {len(calls)}", "noun"

        monkeypatch.setattr("mydiary.api.fetch_definition", fake_fetch)

        client.post("/spellingbee/definitions/CANDID")
        response = client.post(
            "/spellingbee/definitions/CANDID", params={"refresh": True}
        )
        assert calls == ["CANDID", "CANDID"]
        assert response.json()["definition"] == "sense 2"

    def test_words_rollup_includes_cached_definition(
        self, session: Session, client: TestClient
    ):
        self._seed(session, "2026-08-07", ["CANDID"])
        session.add(
            SpellingBeeDefinition(
                word="CANDID",
                definition="Frank and outspoken.",
                part_of_speech="adjective",
                fetched_at=pendulum.now("UTC"),
            )
        )
        session.commit()
        words = client.get("/spellingbee/words/").json()
        assert words[0]["definition"] == "Frank and outspoken."

    def test_second_puzzle_on_same_date_is_refused(
        self, session: Session, client: TestClient
    ):
        # the real mistake: two days' answers filed under one date
        self._post(client, "2026-07-28", ["DENIM", "DIME", "EMEND", "GIMME"])
        response = self._post(client, "2026-07-28", ["ABROAD", "BAOBAB", "TABOO"])
        assert response.status_code == 409
        assert "can't all be from the puzzle" in response.json()["detail"]
        # and nothing was written
        words = [m.word for m in session.exec(select(SpellingBeeMiss)).all()]
        assert "ABROAD" not in words

    def test_same_puzzle_added_in_two_goes_is_fine(
        self, session: Session, client: TestClient
    ):
        self._post(client, "2026-07-28", ["DENIM", "DIME", "EMEND"])
        response = self._post(client, "2026-07-28", ["GIMME", "MIDGE"])
        assert response.status_code == 200
        assert len(response.json()["created"]) == 2

    def test_words_outside_recorded_letters_are_refused(
        self, session: Session, client: TestClient
    ):
        client.put(
            "/spellingbee/puzzles/2026-08-07",
            json={"center_letter": "D", "outer_letters": "CANIYL"},
        )
        response = self._post(client, "2026-08-07", ["CANDID", "MUFFIN"])
        assert response.status_code == 409

    def test_preview_reports_existing_words(
        self, session: Session, client: TestClient
    ):
        self._seed(session, "2026-08-07", ["CANDID", "CADDY"])
        response = client.post(
            "/spellingbee/misses/check",
            json={"puzzle_date": "2026-08-07", "words": ["CANDID", "DYADIC", "CAD"]},
        )
        assert response.status_code == 200
        data = response.json()
        assert data["existing_words"] == ["CADDY", "CANDID"]
        assert data["new_words"] == ["DYADIC"]
        assert data["duplicate_words"] == ["CANDID"]
        assert data["invalid_words"] == ["CAD"]
        assert data["conflict"] is False

    def test_preview_flags_a_conflict_and_groups_the_puzzles(
        self, session: Session, client: TestClient
    ):
        self._seed(session, "2026-07-28", ["DENIM", "DIME", "EMEND", "GIMME"])
        response = client.post(
            "/spellingbee/misses/check",
            json={
                "puzzle_date": "2026-07-28",
                "words": ["ABROAD", "BAOBAB", "TABOO"],
            },
        )
        data = response.json()
        assert data["conflict"] is True
        assert data["problems"]
        # the two puzzles are separated so the UI can show what went wrong
        assert len(data["groups"]) == 2
        assert {"ABROAD", "BAOBAB", "TABOO"} in [set(g) for g in data["groups"]]

    def test_preview_counts_how_often_each_word_was_missed_on_other_dates(
        self, session: Session, client: TestClient
    ):
        self._seed(session, "2026-08-01", ["CANDID", "CADDY"])
        self._seed(session, "2026-08-04", ["CANDID"])
        self._seed(session, "2026-08-07", ["CADDY"])
        response = client.post(
            "/spellingbee/misses/check",
            json={"puzzle_date": "2026-08-07", "words": ["CANDID", "CADDY", "DYADIC"]},
        )
        # CADDY's miss on the date being entered is not counted
        assert response.json()["missed_on_other_dates"] == {
            "CANDID": 2,
            "CADDY": 1,
            "DYADIC": 0,
        }

    def test_preview_reports_the_most_any_word_has_been_missed(
        self, session: Session, client: TestClient
    ):
        # the most-missed word needn't be one of the words being entered, and
        # every date counts, the one being entered included
        for dt in ["2026-08-01", "2026-08-04", "2026-08-07"]:
            self._seed(session, dt, ["CADDY"])
        self._seed(session, "2026-08-01", ["CANDID"])
        response = client.post(
            "/spellingbee/misses/check",
            json={"puzzle_date": "2026-08-07", "words": ["CANDID"]},
        )
        assert response.json()["max_times_missed"] == 3

    def test_preview_max_times_missed_is_zero_with_no_misses(
        self, session: Session, client: TestClient
    ):
        response = client.post(
            "/spellingbee/misses/check",
            json={"puzzle_date": "2026-08-07", "words": ["CANDID"]},
        )
        assert response.json()["max_times_missed"] == 0

    def test_preview_writes_nothing(self, session: Session, client: TestClient):
        client.post(
            "/spellingbee/misses/check",
            json={"puzzle_date": "2026-08-07", "words": ["CANDID"]},
        )
        assert session.exec(select(SpellingBeeMiss)).all() == []

    def test_empty_database_returns_empty_lists(
        self, session: Session, client: TestClient
    ):
        assert client.get("/spellingbee/words/").json() == []
        assert client.get("/spellingbee/hives/").json() == []
        assert client.get("/spellingbee/misses/").json() == []


class TestDog:
    dog_data = [
        {
            "name": "Bizzy",
            "how_met": "internet",
            "when_met": pendulum.today(),
            "owners": "Josh Gondelman and Maris Kreizman",
            "notes": "Bizzy is a pug",
        },
        {
            "name": "Lucy",
            "how_met": "Rover",
            "when_met": pendulum.yesterday(),
            "owners": "Chris?",
            "notes": "Lucy is a French Bulldog.",
        },
    ]

    def test_create_dog(self, client: TestClient):
        body = self.dog_data[0].copy()
        body["when_met"] = body["when_met"].to_iso8601_string()
        response = client.post("/dogs/", json=body)
        d = response.json()

        assert response.status_code == 200
        assert d["name"] == "Bizzy"
        assert d["how_met"] == "internet"
        assert pendulum.parse(d["when_met"]).date() == pendulum.today().date()
        assert d["owners"] == "Josh Gondelman and Maris Kreizman"
        assert d["notes"] == "Bizzy is a pug"
        assert d["estimated_bday"] is None
        assert d["id"] is not None

    def test_read_dogs(self, session: Session, client: TestClient):
        dog_1 = Dog(**self.dog_data[0])
        dog_2 = Dog(**self.dog_data[1])
        session.add(dog_1)
        session.add(dog_2)
        session.commit()
        assert dog_1.id is not None
        assert dog_2.id is not None

        response = client.get("/dogs/")
        data = response.json()

        assert response.status_code == 200

        assert len(data) == 2
        assert data[0]["name"] == dog_1.name
        assert data[0]["how_met"] == dog_1.how_met
        assert pendulum.parse(data[0]["when_met"]).is_same_day(dog_1.when_met)
        assert data[0]["owners"] == dog_1.owners
        assert data[0]["notes"] == dog_1.notes
        assert data[1]["name"] == dog_2.name
        assert data[1]["how_met"] == dog_2.how_met
        assert pendulum.parse(data[1]["when_met"]).is_same_day(dog_2.when_met)
        assert data[1]["owners"] == dog_2.owners
        assert data[1]["notes"] == dog_2.notes

    def test_read_dog(self, session: Session, client: TestClient):
        dog_1 = Dog(**self.dog_data[0])
        session.add(dog_1)
        session.commit()

        response = client.get(f"/dogs/{dog_1.id}")
        data = response.json()

        assert response.status_code == 200

        assert data["name"] == dog_1.name
        assert data["how_met"] == dog_1.how_met
        assert pendulum.parse(data["when_met"]).is_same_day(dog_1.when_met)
        assert data["owners"] == dog_1.owners
        assert data["notes"] == dog_1.notes

    def test_read_dog_missing(self, session: Session, client: TestClient):
        dog_id = 11
        response = client.get(f"/dogs/{dog_id}")
        assert response.status_code == 404

    def test_update_dog(self, session: Session, client: TestClient):
        dog_1 = Dog(**self.dog_data[0])
        session.add(dog_1)
        session.commit()
        assert dog_1.id is not None

        response = client.patch(f"/dogs/{dog_1.id}", json={"owners": "Swan"})
        d = response.json()

        assert response.status_code == 200
        assert d["name"] == "Bizzy"
        assert d["owners"] == "Swan"
        assert d["id"] == dog_1.id

    def test_update_dog_missing(self, session: Session, client: TestClient):
        dog_id = 11
        response = client.patch(f"/dogs/{dog_id}", json={"owners": "Swan"})
        assert response.status_code == 404

    def test_delete_dog(self, session: Session, client: TestClient):
        dog_1 = Dog(**self.dog_data[0])
        session.add(dog_1)
        session.commit()
        assert dog_1.id is not None

        response = client.delete(f"/dogs/{dog_1.id}")

        dog_in_db = session.get(Dog, dog_1.id)

        assert response.status_code == 200

        assert dog_in_db is None

    def test_delete_dog_missing(self, session: Session, client: TestClient):
        dog_id = 11
        response = client.delete(f"/dogs/{dog_id}")
        assert response.status_code == 404


class TestRecipe:
    recipe_data = {
        "name": "Chopped Liver",
        "notes": "tasty liver",
    }

    def test_create_recipe(self, client: TestClient):
        response = client.post("/recipes/", json=self.recipe_data)
        d = response.json()

        assert response.status_code == 200
        assert d["name"] == "Chopped Liver"
        assert d["notes"] == "tasty liver"
        assert d["upvotes"] == 0
        assert d["id"] is not None

    # def test_update_dog(self, session: Session, client: TestClient):
    #     dog_1 = Dog(**self.dog_data)
    #     session.add(dog_1)
    #     session.commit()
    #     assert dog_1.id is not None

    #     response = client.patch(f"/dogs/{dog_1.id}", json={"owners": "Swan"})
    #     d = response.json()

    #     assert response.status_code == 200
    #     assert d["name"] == "Bizzy"
    #     assert d["owners"] == "Swan"
    #     assert d["id"] == dog_1.id

    # def test_delete_dog(self, session: Session, client: TestClient):
    #     dog_1 = Dog(**self.dog_data)
    #     session.add(dog_1)
    #     session.commit()
    #     assert dog_1.id is not None

    #     response = client.delete(f"/dogs/{dog_1.id}")

    #     dog_in_db = session.get(Dog, dog_1.id)

    #     assert response.status_code == 200

    #     assert dog_in_db is None


class TestTimeZoneChange:
    def test_create_timezone_change(self, client: TestClient):
        response = client.post(
            "/tzchange/",
            params={
                "dt": "2024-03-10T02:00:00",
                "tz_before": "America/New_York",
                "tz_after": "America/Chicago",
            },
        )
        assert response.status_code == 200
        d = response.json()
        assert d["tz_before"] == "America/New_York"
        assert d["tz_after"] == "America/Chicago"
        assert d["changed_at"] is not None

    def test_read_timezone_changes_sorted(self, session: Session, client: TestClient):
        later = pendulum.datetime(2024, 6, 1, 12, 0, 0, tz="UTC")
        earlier = pendulum.datetime(2024, 3, 10, 7, 0, 0, tz="UTC")
        # insert out-of-order
        session.add(TimeZoneChange(changed_at=later, tz_before="America/Chicago", tz_after="America/New_York"))
        session.add(TimeZoneChange(changed_at=earlier, tz_before="America/New_York", tz_after="America/Chicago"))
        session.commit()

        response = client.get("/tzchange/")
        assert response.status_code == 200
        data = response.json()
        assert len(data) == 2
        assert pendulum.parse(data[0]["changed_at"]) < pendulum.parse(data[1]["changed_at"])
        assert data[0]["tz_before"] == "America/New_York"
        assert data[1]["tz_before"] == "America/Chicago"

    def test_create_and_read_roundtrip(self, client: TestClient):
        client.post(
            "/tzchange/",
            params={"dt": "2024-03-10T02:00:00", "tz_before": "America/New_York", "tz_after": "America/Chicago"},
        )
        client.post(
            "/tzchange/",
            params={"dt": "2024-11-03T02:00:00", "tz_before": "America/Chicago", "tz_after": "America/New_York"},
        )
        response = client.get("/tzchange/")
        assert response.status_code == 200
        data = response.json()
        assert len(data) == 2
        assert pendulum.parse(data[0]["changed_at"]) < pendulum.parse(data[1]["changed_at"])
        assert data[0]["tz_after"] == "America/Chicago"
        assert data[1]["tz_after"] == "America/New_York"


class TestImages:
    def test_uploaded_images_for_day_filters_by_date(
        self, session: Session, client: TestClient
    ):
        from mydiary.models import MyDiaryImage

        def make_image(name, diary_date):
            return MyDiaryImage(
                hash=f"hash-{name}",
                name=name,
                nextcloud_path=f"mydiary_uploads/2026/07/{name}.jpg",
                thumbnail_size=1000,
                joplin_resource_id=f"res-{name}",
                created_at=datetime(2026, 7, 15, 12, 0, 0),
                diary_date=diary_date,
            )

        session.add(make_image("a", datetime(2026, 7, 15).date()))
        session.add(make_image("b", datetime(2026, 7, 15).date()))
        session.add(make_image("other-day", datetime(2026, 7, 16).date()))
        # iphone-sync rows have no diary_date and must not appear
        session.add(
            MyDiaryImage(
                hash="hash-iphone",
                name="iphone",
                nextcloud_path="H1phone_sync/2026/07/x.jpg",
                thumbnail_size=1000,
                joplin_resource_id="res-iphone",
                created_at=datetime(2026, 7, 15, 12, 0, 0),
            )
        )
        session.commit()

        response = client.get("/images/uploads/2026-07-15")
        assert response.status_code == 200
        data = response.json()
        assert [img["name"] for img in data] == ["a", "b"]
        assert all(img["diary_date"] == "2026-07-15" for img in data)

    def test_joplin_note_images_tolerates_unknown_resource_ids(
        self, session: Session, client: TestClient
    ):
        from mydiary.api import get_joplin_port
        from mydiary.models import MyDiaryImage
        from tests.in_memory_joplin import InMemoryJoplin

        joplin = InMemoryJoplin()
        note_id = joplin.add_note(
            "2026-07-15", "## Images\n\n![](:/knownres)\n\n![](:/unknownres)\n"
        )
        session.add(
            MyDiaryImage(
                hash="hash-known",
                name="known",
                nextcloud_path="H1phone_sync/2026/07/known.jpg",
                thumbnail_size=1000,
                joplin_resource_id="knownres",
                created_at=datetime(2026, 7, 15, 12, 0, 0),
            )
        )
        session.commit()

        from mydiary.api import app as _app

        _app.dependency_overrides[get_joplin_port] = lambda: joplin
        try:
            response = client.get(f"/joplin/get_note_images/{note_id}")
        finally:
            del _app.dependency_overrides[get_joplin_port]
        assert response.status_code == 200
        data = response.json()
        assert len(data) == 1
        assert data[0]["joplin_resource_id"] == "knownres"

    @pytest.fixture
    def immich(self, client: TestClient):
        from mydiary.api import get_immich
        from tests.fake_immich import FakeImmich

        immich = FakeImmich()
        app.dependency_overrides[get_immich] = lambda: immich
        return immich

    @pytest.fixture
    def joplin(self, client: TestClient):
        from mydiary.api import get_joplin_port
        from tests.in_memory_joplin import InMemoryJoplin

        joplin = InMemoryJoplin()
        app.dependency_overrides[get_joplin_port] = lambda: joplin
        app.dependency_overrides[get_job_joplin_factory] = lambda: lambda: contextlib.nullcontext(joplin)
        return joplin

    def test_day_photos_are_the_iphone_and_library_photos_taken_in_the_day_s_timezone(
        self, session: Session, client: TestClient, immich
    ):
        from datetime import timedelta, timezone

        from mydiary.photo_source import PhotoKind

        session.add(
            TimeZoneChange(
                changed_at=datetime(2000, 1, 1), tz_before="UTC", tz_after="America/New_York"
            )
        )

        def taken(local, name, **kwargs):
            # made-up dates; New York is UTC-5 in February
            return immich.add(
                local_capture_time=local,
                captured_at=(local + timedelta(hours=5)).replace(tzinfo=timezone.utc),
                original_filename=name,
                **kwargs,
            ).id

        # each its own image number, or the dedupe would take them for one photo
        taken(datetime(2001, 2, 2, 23, 59, 50), name="IMG_0001.HEIC")
        last = taken(datetime(2001, 2, 3, 23, 59, 59), name="IMG_0002.HEIC")
        b = taken(datetime(2001, 2, 3, 12), name="IMG_0011.HEIC")
        a = taken(datetime(2001, 2, 3, 12), name="IMG_0010.HEIC", is_favorite=True)
        first = taken(datetime(2001, 2, 3, 0, 0, 30), name="IMG_0003.HEIC")
        camera = taken(datetime(2001, 2, 3, 9), name="DSC_0001.JPG", exif_make="Canon", exif_model="EOS")
        upload = taken(datetime(2001, 2, 3, 10), name="IMG_0004.HEIC")
        session.add(
            MyDiaryImage(
                immich_asset_id=upload,
                kind=PhotoKind.UPLOAD,
                created_at=datetime(2001, 2, 5),
                diary_date=date(2001, 2, 3),
            )
        )
        session.commit()

        r = client.get("/photos/day/2001-02-03")
        assert r.status_code == 200
        assert r.json() == [
            {"asset_id": first, "kind": "iphone", "capture_time": "2001-02-03T00:00:30", "is_favorite": False},
            {"asset_id": camera, "kind": "library", "capture_time": "2001-02-03T09:00:00", "is_favorite": False},
            {"asset_id": a, "kind": "iphone", "capture_time": "2001-02-03T12:00:00", "is_favorite": True},
            {"asset_id": b, "kind": "iphone", "capture_time": "2001-02-03T12:00:00", "is_favorite": False},
            {"asset_id": last, "kind": "iphone", "capture_time": "2001-02-03T23:59:59", "is_favorite": False},
        ]

    def test_a_photo_backed_up_twice_is_listed_once(
        self, session: Session, client: TestClient, immich, joplin
    ):
        from datetime import timezone

        from mydiary.immich_photos import ARCHIVE_CONTAINER_ROOT

        # made-up times; the day is in UTC
        local = datetime(2001, 2, 3, 10, 0, 7)
        archive = immich.add(
            original_filename="01-02-03 10-00-07 0042.jpg",
            original_path=f"{ARCHIVE_CONTAINER_ROOT}/2001/02/01-02-03 10-00-07 0042.jpg",
            library_id="11b00000-0000-4000-8000-000000000002",
            local_capture_time=local,
            captured_at=local.replace(tzinfo=timezone.utc),
        ).id
        phone = immich.add(
            original_filename="IMG_0042.HEIC",
            local_capture_time=local,
            captured_at=local.replace(tzinfo=timezone.utc),
        ).id

        def listed():
            return [p["asset_id"] for p in client.get("/photos/day/2001-02-03").json()]

        # the copy in the phone's upload library
        assert listed() == [phone]

        # an older note links the archive copy, so that's the one listed
        note_id = joplin.add_note("2001-02-03", "## Images\n")
        assert sync(client, note_id, [archive])["status"] == "succeeded"
        assert listed() == [archive]

    def test_a_library_photo_goes_among_the_iphone_photos_by_capture_time(
        self, session: Session, client: TestClient, immich, joplin
    ):
        morning = immich.add(local_capture_time=datetime(2024, 5, 18, 8), original_filename="IMG_0001.HEIC").id
        evening = immich.add(local_capture_time=datetime(2024, 5, 18, 20), original_filename="IMG_0002.HEIC").id
        noon = immich.add(
            local_capture_time=datetime(2024, 5, 18, 12),
            original_filename="DSC_0001.JPG",
            exif_make="Canon",
            exif_model="EOS",
        ).id
        note_id = joplin.add_note("2024-05-18", "## Images\n")
        sync(client, note_id, [morning, evening], dt="2024-05-18")

        job = sync(client, note_id, [morning, evening, noon], dt="2024-05-18")
        assert job["added"] == [noon]
        rows = client.get(f"/joplin/get_note_images/{note_id}").json()
        assert [(row["immich_asset_id"], row["kind"]) for row in rows] == [
            (morning, "iphone"),
            (noon, "library"),
            (evening, "iphone"),
        ]

        job = sync(client, note_id, [morning, evening])
        assert job["removed"] == [noon]
        rows = client.get(f"/joplin/get_note_images/{note_id}").json()
        assert [row["immich_asset_id"] for row in rows] == [morning, evening]
        # like an iPhone Photo's, its row goes: re-adding it recreates it
        assert session.exec(select(MyDiaryImage).where(MyDiaryImage.immich_asset_id == noon)).first() is None

    def test_a_thumbnail_asset_id_that_isn_t_a_uuid_is_refused(self, client: TestClient, immich):
        # an encoded "?" would otherwise end the Immich path, and the asset's
        # metadata would come back as the thumbnail
        asset = immich.add()
        assert client.get(f"/photos/{asset.id}%3F/thumbnail").status_code == 422

    def test_photo_thumbnails_are_cached_and_304(
        self, client: TestClient, immich, tmp_path, monkeypatch
    ):
        monkeypatch.setenv("MYDIARY_CACHE_DIR", str(tmp_path))
        asset = immich.add()
        calls = []
        real_thumbnail = immich.thumbnail
        immich.thumbnail = lambda asset_id, size="thumbnail": calls.append(size) or real_thumbnail(
            asset_id, size
        )

        r1 = client.get(f"/photos/{asset.id}/thumbnail")
        assert r1.status_code == 200
        assert r1.content == real_thumbnail(asset.id)
        assert r1.headers["content-type"] == "image/webp"
        assert "immutable" in r1.headers["cache-control"]
        assert calls == ["thumbnail"]

        # served from the disk cache
        r2 = client.get(f"/photos/{asset.id}/thumbnail")
        assert (r2.status_code, r2.content) == (200, r1.content)
        assert r2.headers["etag"] == r1.headers["etag"]
        assert calls == ["thumbnail"]

        r3 = client.get(f"/photos/{asset.id}/thumbnail", headers={"If-None-Match": r1.headers["etag"]})
        assert r3.status_code == 304
        assert calls == ["thumbnail"]

    def test_a_photo_without_a_thumbnail_is_404_and_not_cached(
        self, client: TestClient, immich, tmp_path, monkeypatch
    ):
        monkeypatch.setenv("MYDIARY_CACHE_DIR", str(tmp_path))
        assert client.get(f"/photos/{MISSING_ASSET}/thumbnail").status_code == 404
        asset = immich.add()
        immich.no_previews.add(asset.id)
        assert client.get(f"/photos/{asset.id}/thumbnail").status_code == 404
        immich.no_previews.clear()
        assert client.get(f"/photos/{asset.id}/thumbnail").status_code == 200

    def test_syncing_adds_and_removes_photos_by_asset_id(
        self, session: Session, client: TestClient, immich, joplin
    ):
        one = immich.add(local_capture_time=datetime(2024, 5, 18, 9)).id
        two = immich.add(local_capture_time=datetime(2024, 5, 18, 8)).id
        note_id = joplin.add_note("2024-05-18", "## Words\n\nhi\n\n## Images\n")

        job = sync(client, note_id, [one, two], dt="2024-05-18")
        assert job["status"] == "succeeded"
        assert job["added"] == [one, two]
        # in the note by Capture Time
        refs = [img["immich_asset_id"] for img in client.get(f"/joplin/get_note_images/{note_id}").json()]
        assert refs == [two, one]
        assert session.get(JoplinNote, note_id).has_images is True

        job = sync(client, note_id, [two])
        assert job["removed"] == [one]
        (row,) = client.get(f"/joplin/get_note_images/{note_id}").json()
        assert (row["immich_asset_id"], row["kind"]) == (two, "iphone")

    def test_a_photo_that_can_t_be_added_is_reported_with_the_rest_added(
        self, client: TestClient, immich, joplin
    ):
        photo = immich.add(local_capture_time=datetime(2024, 5, 18, 9)).id
        note_id = joplin.add_note("2024-05-18", "## Images\n")

        job = sync(client, note_id, [MISSING_ASSET, photo])

        assert job["status"] == "partly-failed"
        assert job["added"] == [photo]
        assert failed_photos(job) == [{"asset_id": MISSING_ASSET, "reason": "Immich doesn't have it"}]

    def test_syncing_into_a_non_diary_note_fails(self, client: TestClient, immich, joplin):
        not_diary = joplin.create_note("Shopping list", "## Images\n", joplin.get_or_create_year_folder(2024))
        asset = immich.add()
        job = sync(client, not_diary, [asset.id])
        assert job["status"] == "failed"
        assert job["error"]

    def test_storing_an_upload_keeps_it_in_immich_for_its_diary_day(
        self, client: TestClient, immich
    ):
        from tests.fake_immich import generated_image

        r = client.post(
            "/photos/uploads",
            params={"dt": "2024-05-18"},
            files={"file": ("from a friend.jpg", generated_image(), "image/jpeg")},
            # File.lastModified, in ms: made up
            data={"last_modified": "981173106000"},
        )

        assert r.status_code == 200, r.text
        row = r.json()
        (asset_id,) = immich.uploads
        assert immich.originals[asset_id] == generated_image()
        assert immich.get_asset(asset_id).captured_at == datetime(2001, 2, 3, 4, 5, 6, tzinfo=timezone.utc)
        assert (row["immich_asset_id"], row["kind"], row["diary_date"]) == (asset_id, "upload", "2024-05-18")
        assert (row["joplin_resource_id"], row["hash"]) == (None, None)
        assert row["name"] == "from a friend"
        # listed in the day's Uploads tab
        listed = client.get("/images/uploads/2024-05-18").json()
        assert [x["immich_asset_id"] for x in listed] == [asset_id]

    @staticmethod
    def _store(client: TestClient, data: bytes, dt: str = "2024-05-18", name: str = "a.jpg"):
        return client.post("/photos/uploads", params={"dt": dt}, files={"file": (name, data, "image/jpeg")})

    def test_the_uploads_album_is_created_on_first_use_and_reused_after(
        self, client: TestClient, immich
    ):
        from tests.fake_immich import generated_image

        a = self._store(client, generated_image(colour=(1, 2, 3))).json()["immich_asset_id"]
        assert immich.albums == {UPLOADS_ALBUM: [a]}

        b = self._store(client, generated_image(colour=(4, 5, 6))).json()["immich_asset_id"]
        assert immich.albums == {UPLOADS_ALBUM: [a, b]}

    def test_a_key_that_cannot_upload_gets_a_clear_error_and_stores_nothing(
        self, client: TestClient, immich
    ):
        from tests.fake_immich import generated_image

        immich.read_only = True

        r = self._store(client, generated_image())

        assert r.status_code == 403
        assert "can't store uploads" in r.json()["detail"]
        assert "asset.upload" in r.json()["detail"]
        assert immich.uploads == []
        assert client.get("/images/uploads/2024-05-18").json() == []

    def test_an_upload_that_fails_to_go_into_the_note_stays_in_the_uploads_tab(
        self, client: TestClient, immich, joplin, monkeypatch
    ):
        from tests.fake_immich import generated_image

        monkeypatch.setattr("mydiary.immich_photos.time.sleep", lambda s: None)
        note_id = joplin.add_note("2024-05-18", "## Images\n")
        asset_id = self._store(client, generated_image()).json()["immich_asset_id"]
        # Immich never makes its preview, so it can't be shrunk for the note
        immich.no_previews.add(asset_id)

        job = sync(client, note_id, [asset_id], dt="2024-05-18", keep_existing=True)

        assert job["status"] == "failed"
        assert failed_photos(job) == [{"asset_id": asset_id, "reason": "Immich hasn't made its preview yet"}]
        (row,) = client.get("/images/uploads/2024-05-18").json()
        assert (row["immich_asset_id"], row["joplin_resource_id"]) == (asset_id, None)
        assert asset_id in immich.albums[UPLOADS_ALBUM]

    def test_a_new_upload_goes_into_the_note_once_immich_has_its_preview(
        self, client: TestClient, immich, joplin, monkeypatch
    ):
        from tests.fake_immich import generated_image

        waits = []
        monkeypatch.setattr("mydiary.immich_photos.time.sleep", waits.append)
        note_id = joplin.add_note("2024-05-18", "## Images\n")
        asset_id = self._store(client, generated_image()).json()["immich_asset_id"]
        # Immich makes the preview a few seconds after the file is stored
        immich.previews_pending[asset_id] = 2

        job = sync(client, note_id, [asset_id], dt="2024-05-18", keep_existing=True)

        assert job["status"] == "succeeded", job
        assert job["added"] == [asset_id]
        assert len(waits) == 2

    def test_uploads_are_added_to_the_note_alongside_its_photos(
        self, client: TestClient, immich, joplin
    ):
        from tests.fake_immich import generated_image

        photo = immich.add(local_capture_time=datetime(2024, 5, 18, 9)).id
        note_id = joplin.add_note("2024-05-18", "## Images\n")
        sync(client, note_id, [photo], dt="2024-05-18")
        upload = self._store(client, generated_image()).json()["immich_asset_id"]

        job = sync(client, note_id, [upload], dt="2024-05-18", keep_existing=True)

        assert job["status"] == "succeeded"
        rows = client.get(f"/joplin/get_note_images/{note_id}").json()
        assert [row["immich_asset_id"] for row in rows] == [photo, upload]

    def test_storing_the_same_file_again_gives_back_its_upload(
        self, client: TestClient, immich
    ):
        from tests.fake_immich import generated_image

        first = self._store(client, generated_image())
        again = self._store(client, generated_image(), dt="2024-05-19")

        assert again.status_code == 200
        assert again.json()["id"] == first.json()["id"]
        # it stays an Upload of the day it was first stored to
        assert again.json()["diary_date"] == "2024-05-18"

    def test_an_upload_whose_album_step_fails_is_kept_and_a_retry_files_it(
        self, client: TestClient, immich, monkeypatch
    ):
        from mydiary.immich_port import ImmichError
        from tests.fake_immich import generated_image

        real_add = immich.add_to_album

        def unavailable(*args):
            raise ImmichError("PUT /albums: 500")

        monkeypatch.setattr(immich, "add_to_album", unavailable)
        assert self._store(client, generated_image()).status_code == 502
        (row,) = client.get("/images/uploads/2024-05-18").json()

        monkeypatch.setattr(immich, "add_to_album", real_add)
        again = self._store(client, generated_image())
        assert again.json()["id"] == row["id"]
        assert immich.albums == {UPLOADS_ALBUM: [row["immich_asset_id"]]}

    def test_storing_a_file_immich_has_as_another_photo_is_a_conflict(
        self, session: Session, client: TestClient, immich, joplin
    ):
        from tests.fake_immich import generated_image

        # Immich already holds these bytes as an iPhone Photo that a note shows
        photo = immich.add(local_capture_time=datetime(2024, 5, 18, 9)).id
        immich.originals[photo] = generated_image()
        note_id = joplin.add_note("2024-05-18", "## Images\n")
        sync(client, note_id, [photo], dt="2024-05-18")

        r = self._store(client, generated_image())

        assert r.status_code == 409
        assert "iphone" in r.json()["detail"].lower()
        assert client.get("/images/uploads/2024-05-18").json() == []
        assert UPLOADS_ALBUM not in immich.albums

    def test_the_nextcloud_photo_routes_are_gone(self, client: TestClient):
        paths = {route.path for route in app.routes}
        assert not {"/nextcloud/thumbnails/{dt}", "/nextcloud/thumbnail_img", "/images/upload/{note_id}"} & paths


class TestIPhoneCaptureTimes:
    """GET /images/iphone_captures -- feeds the Diary -> Photos Album Shortcut.

    See docs/image-workflow.md, "iPhone Photos album".
    """

    TOKEN = "test-token-abc123"

    @pytest.fixture(autouse=True)
    def _token(self, monkeypatch):
        monkeypatch.setenv("MYDIARY_API_TOKEN", self.TOKEN)

    @pytest.fixture
    def immich(self, client: TestClient):
        from mydiary.api import get_immich
        from tests.fake_immich import FakeImmich

        immich = FakeImmich()
        app.dependency_overrides[get_immich] = lambda: immich
        return immich

    @property
    def auth(self):
        return {"X-API-Key": self.TOKEN}

    @staticmethod
    def _img(
        session: Session,
        name,
        created_at,
        resource_id="res1",
        kind=PhotoKind.IPHONE,
        asset_id=None,
    ):
        img = MyDiaryImage(
            hash=f"h{created_at}{name}",
            name=name,
            immich_asset_id=asset_id or f"asset-{name}",
            kind=kind,
            created_at=pendulum.parse(created_at).naive(),
            thumbnail_size=1234,
            joplin_resource_id=resource_id,
        )
        session.add(img)
        session.commit()
        return img

    def _get(self, client: TestClient, **params):
        r = client.get(
            "/images/iphone_captures",
            params={"since": "2026-07-01", **params},
            headers=self.auth,
        )
        assert r.status_code == 200, r.text
        return r.json()

    def test_requires_api_key(self, client: TestClient, immich):
        assert client.get("/images/iphone_captures").status_code == 401
        r = client.get(
            "/images/iphone_captures", headers={"X-API-Key": "wrong"}
        )
        assert r.status_code == 401
        r = client.get(
            "/images/iphone_captures",
            params={"offset": "+09:00"},
            headers={"X-API-Key": "wrong"},
        )
        assert r.status_code == 401

    def test_unset_token_fails_closed(self, client: TestClient, monkeypatch, immich):
        # a missing MYDIARY_API_TOKEN must deny, not allow
        monkeypatch.delenv("MYDIARY_API_TOKEN", raising=False)
        r = client.get("/images/iphone_captures", headers={"X-API-Key": ""})
        assert r.status_code == 401

    def test_response_shape(self, session: Session, client: TestClient, immich):
        self._img(session, "26-07-28 09-56-03 0045", "2026-07-28T09:56:03", asset_id="a-1")
        assert self._get(client) == [
            {"capture_local": "2026-07-28T09:56:03", "img_number": "0045", "asset_id": "a-1"}
        ]

    def test_capture_local_is_naive_to_the_second(
        self, session: Session, client: TestClient, immich
    ):
        """The format is a contract with the Shortcut: naive, to the second.

        No offset and no microseconds, with or without `offset`.
        """
        self._img(session, "26-07-28 09-56-03 0045", "2026-07-28T09:56:03.004500", asset_id="a-1")
        immich.add(
            id="a-1",
            local_capture_time=datetime(2026, 7, 28, 9, 56, 3, 4500),
            captured_at=datetime(2026, 7, 28, 13, 56, 3, 4500, tzinfo=timezone.utc),
        )
        assert self._get(client)[0]["capture_local"] == "2026-07-28T09:56:03"
        assert self._get(client, offset="-04:00")[0]["capture_local"] == "2026-07-28T09:56:03"

    def test_shortcut_contains_match_works(self, session: Session, client: TestClient, immich):
        """Regression guard for the actual matching mechanism.

        Shortcuts formats a photo's date as ISO 8601 with an offset; the
        Shortcut then tests `contains` against capture_local. Verified on
        device 2026-08-09 with exactly these two strings.
        """
        self._img(session, "26-07-28 09-56-03 0045", "2026-07-28T09:56:03")
        shortcuts_iso = "2026-07-28T09:56:03-04:00"
        assert self._get(client)[0]["capture_local"] in shortcuts_iso

    def test_photo_taken_in_another_timezone(self, session: Session, client: TestClient, immich):
        """Taken at 09:00 in UTC+9, viewed on a phone back at UTC-4: Shortcuts
        shows `Date Created` as 20:00 the evening before."""
        self._img(session, "IMG_0101", "2026-07-20T09:00:00", asset_id="a-away")
        immich.add(
            id="a-away",
            original_filename="IMG_0101.HEIC",
            local_capture_time=datetime(2026, 7, 20, 9, 0, 0),
            captured_at=datetime(2026, 7, 20, 0, 0, 0, tzinfo=timezone.utc),
        )
        # without offset: the stored Capture Time, in the capture timezone
        assert self._get(client)[0]["capture_local"] == "2026-07-20T09:00:00"
        assert self._get(client, offset="-04:00")[0]["capture_local"] == "2026-07-19T20:00:00"
        # still on the trip: the phone's offset is the capture timezone's
        assert self._get(client, offset="+09:00")[0]["capture_local"] == "2026-07-20T09:00:00"

    @pytest.mark.parametrize(
        "offset", ["-04:00", "-0400", "-04", " 05:30", "+05:30", "Z", "+00:00"]
    )
    def test_offset_spellings(self, session: Session, client: TestClient, immich, offset):
        self._img(session, "IMG_0102", "2026-07-20T12:00:00", asset_id="a-1")
        immich.add(
            id="a-1",
            local_capture_time=datetime(2026, 7, 20, 12, 0, 0),
            captured_at=datetime(2026, 7, 20, 12, 0, 0, tzinfo=timezone.utc),
        )
        expected = {
            "-04:00": "08:00:00", "-0400": "08:00:00", "-04": "08:00:00",
            # an unescaped "+" arrives as a space
            " 05:30": "17:30:00", "+05:30": "17:30:00",
            "Z": "12:00:00", "+00:00": "12:00:00",
        }[offset]
        assert self._get(client, offset=offset)[0]["capture_local"] == f"2026-07-20T{expected}"

    def test_timezone_name_follows_dst(self, session: Session, client: TestClient, immich):
        """A fixed offset is right only on one side of a DST switch; a zone
        name renders each photo the way Shortcuts does, with that date's
        rules. Paris is UTC+1 in winter and UTC+2 in summer."""
        for name, when in [("IMG_0201", datetime(2026, 1, 10, 12)), ("IMG_0202", datetime(2026, 7, 10, 12))]:
            self._img(session, name, when.isoformat(), asset_id=name)
            immich.add(id=name, local_capture_time=when, captured_at=when.replace(tzinfo=timezone.utc))
        times = [i["capture_local"] for i in self._get(client, since="2026-01-01", offset="Europe/Paris")]
        assert times == ["2026-01-10T13:00:00", "2026-07-10T14:00:00"]
        fixed = [i["capture_local"] for i in self._get(client, since="2026-01-01", offset="+01:00")]
        assert fixed == ["2026-01-10T13:00:00", "2026-07-10T13:00:00"]

    @pytest.mark.parametrize(
        "offset", ["", "9", "+9:00", "+15:00", "+05:75", "EST", "+09:00:00", "Not/AZone"]
    )
    def test_bad_offset_is_422(self, session: Session, client: TestClient, immich, offset):
        r = client.get(
            "/images/iphone_captures", params={"offset": offset}, headers=self.auth
        )
        assert r.status_code == 422

    def test_offset_falls_back_when_immich_lost_the_asset(
        self, session: Session, client: TestClient, immich
    ):
        self._img(session, "IMG_0103", "2026-07-20T09:00:00", asset_id="a-gone")
        assert self._get(client, offset="-04:00")[0]["capture_local"] == "2026-07-20T09:00:00"

    def test_without_offset_immich_is_not_asked(
        self, session: Session, client: TestClient, immich
    ):
        self._img(session, "IMG_0104", "2026-07-20T09:00:00")
        self._get(client)
        assert immich.list_calls == 0

    def test_excludes_other_kinds_and_unsynced(
        self, session: Session, client: TestClient, immich
    ):
        self._img(session, "26-07-10 10-00-00 0001", "2026-07-10T10:00:00", asset_id="a-iphone")
        # Uploads and Library Photos may not exist in the phone's library at all
        self._img(session, "scan", "2026-07-11T10:00:00", kind=PhotoKind.UPLOAD)
        self._img(session, "DSC_0002", "2026-07-11T11:00:00", kind=PhotoKind.LIBRARY)
        # not currently in a note
        self._img(session, "26-07-12 10-00-00 0003", "2026-07-12T10:00:00", resource_id=None)
        assert [i["asset_id"] for i in self._get(client)] == ["a-iphone"]

    def test_since_filters_and_orders(self, session: Session, client: TestClient, immich):
        for day, n in [("20", "0003"), ("05", "0001"), ("10", "0002")]:
            self._img(session, f"26-07-{day} 10-00-00 {n}", f"2026-07-{day}T10:00:00")
        times = [i["capture_local"] for i in self._get(client, since="2026-07-10")]
        assert times == ["2026-07-10T10:00:00", "2026-07-20T10:00:00"]

    def test_img_number(self, session: Session, client: TestClient, immich):
        self._img(session, "26-07-15 18-33-23 4230", "2026-07-15T18:33:23")
        self._img(session, "IMG_0077", "2026-07-15T19:00:00")
        # the "zed_" style filename really occurs; must be null, not "0000"
        self._img(session, "26-07-16 11-38-04 zed_", "2026-07-16T11:38:04")
        assert [i["img_number"] for i in self._get(client)] == ["4230", "0077", None]


class TestTags:
    def _seed(self, session: Session):
        from mydiary.tags import set_target_tags, sync_note_tags

        song = PerformSong(name="Wonderwall")
        dog = Dog(name="Ruffles")
        session.add(song)
        session.add(dog)
        session.add(
            JoplinNote(
                id="note-2026-09-13",
                parent_id="folder",
                title="2026-09-13",
                body="Walked #dog:Ruffles and went #hiking",
                created_time=datetime(2026, 9, 13, 12),
                updated_time=datetime(2026, 9, 13, 12),
            )
        )
        session.commit()
        sync_note_tags(session, session.get(JoplinNote, "note-2026-09-13"))
        set_target_tags(session, "song", str(song.id), ["hiking", "rock"])
        set_target_tags(session, "article", "1", ["saved for later"], source="pocket", raw_names=True)
        return song, dog

    def test_read_tags_with_counts_and_filters(self, session: Session, client: TestClient):
        self._seed(session)
        r = client.get("/tags")
        assert r.status_code == 200
        by_key = {t["key"]: t for t in r.json()}
        assert set(by_key) == {"dog:ruffles", "hiking", "rock", "saved-for-later"}
        assert by_key["hiking"]["num_links"] == 2
        assert by_key["saved-for-later"]["name"] == "saved for later"
        assert by_key["dog:ruffles"]["namespace"] == "dog"

        assert [t["key"] for t in client.get("/tags", params={"namespace": "dog"}).json()] == ["dog:ruffles"]
        assert {t["key"] for t in client.get("/tags", params={"namespace": ""}).json()} == {"hiking", "rock", "saved-for-later"}
        assert [t["key"] for t in client.get("/tags", params={"q": "ruff"}).json()] == ["dog:ruffles"]
        assert {t["key"] for t in client.get("/tags", params={"target_type": "song"}).json()} == {"hiking", "rock"}
        assert client.get("/tags", params={"target_type": "unicorn"}).status_code == 404

    def test_read_namespaces(self, session: Session, client: TestClient):
        self._seed(session)
        r = client.get("/tags/namespaces")
        assert r.status_code == 200
        by_ns = {n["namespace"]: n for n in r.json()}
        assert by_ns[""] == {"namespace": "", "label": "Tag", "plural": "Tags", "resolvable": False, "num_tags": 3}
        assert by_ns["dog"] == {"namespace": "dog", "label": "Dog", "plural": "Dogs", "resolvable": True, "num_tags": 1}
        # registered kinds are always listed, so the UI knows their labels
        assert by_ns["day"] == {"namespace": "day", "label": "Day", "plural": "Days", "resolvable": True, "num_tags": 0}
        assert by_ns["article"]["resolvable"] is False
        assert [n["namespace"] for n in r.json()][0] == ""

    def test_read_tag_by_key_and_by_id(self, session: Session, client: TestClient):
        song, dog = self._seed(session)
        r = client.get("/tags/lookup", params={"key": "Dog:Ruffles"})
        assert r.status_code == 200
        d = r.json()
        assert d["key"] == "dog:ruffles"
        assert d["resolved"] == {"kind": "dog", "id": str(dog.id), "label": "Ruffles", "frontend_route": None}
        assert d["targets"] == [
            {"kind": "day", "id": "2026-09-13", "label": "2026-09-13", "source": "note", "frontend_route": "MyDiaryDay"}
        ]
        assert client.get(f"/tags/{d['id']}").json() == d
        assert client.get("/tags/lookup", params={"key": "nope"}).status_code == 404
        assert client.get("/tags/999").status_code == 404

        hiking = client.get("/tags/lookup", params={"key": "hiking"}).json()
        assert hiking["resolved"] is None
        assert [(t["kind"], t["id"], t["source"]) for t in hiking["targets"]] == [
            ("day", "2026-09-13", "note"),
            ("song", str(song.id), "manual"),
        ]
        assert hiking["targets"][1]["frontend_route"] == "performSong"

    def test_set_and_read_target_tags(self, session: Session, client: TestClient):
        r = client.put("/tagged/song/7", json=["Rock", "dog:Ruffles"])
        assert r.status_code == 200
        # bare tags first (their namespace sorts as ""), then by namespace and slug
        assert [(t["key"], t["source"]) for t in r.json()] == [("rock", "manual"), ("dog:ruffles", "manual")]
        assert [t["key"] for t in client.get("/tagged/song/7").json()] == ["rock", "dog:ruffles"]
        assert client.put("/tagged/song/7", json=[]).json() == []
        assert client.get("/tagged/unicorn/1").status_code == 404
        assert client.put("/tagged/unicorn/1", json=["x"]).status_code == 404
        assert client.put("/tagged/song/7", json=["!!!"]).status_code == 422

    def test_update_tag(self, session: Session, client: TestClient):
        self._seed(session)
        rock = client.get("/tags/lookup", params={"key": "rock"}).json()
        hiking = client.get("/tags/lookup", params={"key": "hiking"}).json()

        r = client.patch(f"/tags/{rock['id']}", json={"name": "Rock music"})
        assert r.status_code == 200
        assert r.json()["name"] == "Rock music"
        assert r.json()["key"] == "rock"

        r = client.patch(f"/tags/{rock['id']}", json={"namespace": "Genre", "slug": "Rock N Roll"})
        assert r.status_code == 200
        assert r.json()["key"] == "genre:rock-n-roll"
        assert client.get("/tags/lookup", params={"key": "rock"}).status_code == 404

        # a key that exists already
        assert client.patch(f"/tags/{rock['id']}", json={"namespace": "", "slug": "hiking"}).status_code == 409
        # a tag a note still spells out: the next sync would just recreate it
        assert client.patch(f"/tags/{hiking['id']}", json={"slug": "walking"}).status_code == 409
        # but its label is free to change
        assert client.patch(f"/tags/{hiking['id']}", json={"name": "Hiking!"}).status_code == 200
        assert client.patch(f"/tags/{hiking['id']}", json={"slug": "!!!"}).status_code == 422
        assert client.patch("/tags/999", json={"name": "x"}).status_code == 404

    def test_delete_tag(self, session: Session, client: TestClient):
        self._seed(session)
        hiking = client.get("/tags/lookup", params={"key": "hiking"}).json()
        assert client.delete(f"/tags/{hiking['id']}").status_code == 200
        assert client.get(f"/tags/{hiking['id']}").status_code == 404
        assert [t["key"] for t in client.get("/tagged/day/2026-09-13").json()] == ["dog:ruffles"]
        assert client.delete("/tags/999").status_code == 404

    def test_pocket_article_tag_filter_uses_keys(self, rootdir, session: Session, client: TestClient):
        from mydiary.pocket_connector import MyDiaryPocket

        article = PocketArticle.from_pocket_item(json.loads(Path(rootdir).joinpath("pocketitem.json").read_text()))
        MyDiaryPocket().save_articles_to_database([article], session)
        assert len(client.get("/pocket/articles", params={"tags": "internet,news"}).json()) == 1
        assert client.get("/pocket/articles", params={"tags": "internet,nothing"}).json() == []

    def test_sync_one_day(self, session: Session, client: TestClient):
        from mydiary.api import get_joplin_port
        from tests.in_memory_joplin import InMemoryJoplin

        joplin = InMemoryJoplin()
        note_id = joplin.add_note("2026-09-13", "## Words\n\nWalked #dog:Ruffles\n")
        joplin.tag_note(note_id, "Hiking")
        app.dependency_overrides[get_joplin_port] = lambda: joplin
        try:
            r = client.post("/tags/sync", params={"dt": "2026-09-13"})
            assert r.status_code == 200
            assert r.json() == {"notes_checked": 1, "notes_synced": 1, "tags_added": 2, "tags_removed": 0, "started": False, "run_id": None}
            assert [(t["key"], t["source"]) for t in client.get("/tagged/day/2026-09-13").json()] == [
                ("hiking", "joplin"),
                ("dog:ruffles", "note"),
            ]
            # the mirror was refreshed too
            assert session.get(JoplinNote, note_id).has_words is True
            assert client.post("/tags/sync", params={"dt": "2026-01-01"}).json()["notes_checked"] == 0
        finally:
            app.dependency_overrides.pop(get_joplin_port, None)

    def test_note_clobbered_is_409(self):
        from mydiary.api import diary_note_conflict_handler
        from mydiary.diary_note import NoteClobbered

        assert app.exception_handlers[NoteClobbered] is diary_note_conflict_handler
        r = diary_note_conflict_handler(None, NoteClobbered("2026-09-13", ["Location"]))
        assert r.status_code == 409
        assert b"Location" in r.body

    def test_sync_one_day_words_conflict_is_409(self, session: Session, client: TestClient):
        from mydiary.api import get_joplin_port
        from tests.in_memory_joplin import InMemoryJoplin

        joplin = InMemoryJoplin()
        note_id = joplin.add_note("2026-09-13", "## Words\n\nonly copy\n")
        app.dependency_overrides[get_joplin_port] = lambda: joplin
        try:
            assert client.post("/tags/sync", params={"dt": "2026-09-13"}).status_code == 200
            joplin.edit_note(note_id, "## Words\n\n")
            r = client.post("/tags/sync", params={"dt": "2026-09-13"})
            assert r.status_code == 409
            assert "2026-09-13" in r.json()["detail"]
        finally:
            app.dependency_overrides.pop(get_joplin_port, None)

    def test_sync_all_runs_in_the_background(self, client: TestClient, monkeypatch):
        import mydiary.api as api_module
        from mydiary.api import get_joplin_port
        from tests.in_memory_joplin import InMemoryJoplin

        calls = []
        monkeypatch.setattr(api_module, "run_full_note_sync", lambda force=False: calls.append(force))
        app.dependency_overrides[get_joplin_port] = lambda: InMemoryJoplin()
        try:
            r = client.post("/tags/sync", params={"force": "true"})
        finally:
            app.dependency_overrides.pop(get_joplin_port, None)
        assert r.status_code == 200
        assert r.json()["started"] is True
        assert r.json()["run_id"] == 1
        assert calls == [True]

    def test_sync_status_reports_the_run(self, session: Session, client: TestClient, monkeypatch):
        from contextlib import contextmanager

        import mydiary.api as api_module
        from mydiary.api import get_joplin_port
        from tests.in_memory_joplin import InMemoryJoplin

        joplin = InMemoryJoplin()
        joplin.add_note("2026-09-13", "## Words\n\n#hiking\n")

        @contextmanager
        def open_joplin_port():
            yield joplin

        # the background runner opens its own session and port; point both at the test's
        monkeypatch.setattr(api_module, "engine", session.get_bind())
        monkeypatch.setattr(api_module, "open_joplin_port", open_joplin_port)
        app.dependency_overrides[get_joplin_port] = lambda: joplin
        try:
            before = client.get("/tags/sync/status").json()
            assert before == {"running": False, "run_id": 0, "started_at": None, "finished_at": None, "last": None, "error": None}

            r = client.post("/tags/sync")  # TestClient runs the background task before returning
            assert r.json()["started"] is True

            after = client.get("/tags/sync/status").json()
            assert after["running"] is False
            assert after["run_id"] == 1
            assert after["started_at"] and after["finished_at"]
            assert after["error"] is None
            assert (after["last"]["notes_checked"], after["last"]["notes_synced"], after["last"]["tags_added"]) == (1, 1, 1)
            assert [t["key"] for t in client.get("/tagged/day/2026-09-13").json()] == ["hiking"]
        finally:
            app.dependency_overrides.pop(get_joplin_port, None)

    def test_sync_status_records_a_failure(self, session: Session, client: TestClient, monkeypatch):
        from contextlib import contextmanager

        import mydiary.api as api_module
        from mydiary.api import get_joplin_port
        from tests.in_memory_joplin import InMemoryJoplin

        @contextmanager
        def open_joplin_port():
            raise RuntimeError("failed to connect to Joplin server")
            yield

        monkeypatch.setattr(api_module, "engine", session.get_bind())
        monkeypatch.setattr(api_module, "open_joplin_port", open_joplin_port)
        app.dependency_overrides[get_joplin_port] = lambda: InMemoryJoplin()
        try:
            client.post("/tags/sync")
            status = client.get("/tags/sync/status").json()
            assert status["running"] is False
            assert "Joplin" in status["error"]
            assert status["last"] is None
        finally:
            app.dependency_overrides.pop(get_joplin_port, None)

    def test_get_note_refreshes_mirror_and_tags(self, session: Session, client: TestClient):
        from mydiary.api import get_joplin_port
        from tests.in_memory_joplin import InMemoryJoplin

        joplin = InMemoryJoplin()
        note_id = joplin.add_note(
            "2026-09-13", "## Words\n\n#hiking\n\n## Images\n\n![img](:/abc123)\n"
        )
        app.dependency_overrides[get_joplin_port] = lambda: joplin
        try:
            r = client.get(f"/joplin/get_note/{note_id}", params={"remove_image_refs": "true"})
            assert r.status_code == 200
            assert "Joplin resource_id: abc123" in r.json()["body"]
            assert [t["key"] for t in client.get("/tagged/day/2026-09-13").json()] == ["hiking"]
            db_note = session.get(JoplinNote, note_id)
            assert db_note.has_images is True
            assert "![img]" in db_note.body  # the mirror keeps the real body
        finally:
            app.dependency_overrides.pop(get_joplin_port, None)

    def test_get_note_id(self, client: TestClient):
        from mydiary.api import get_joplin_port
        from tests.in_memory_joplin import InMemoryJoplin

        joplin = InMemoryJoplin()
        note_id = joplin.add_note("2026-09-13", "body")
        app.dependency_overrides[get_joplin_port] = lambda: joplin
        try:
            assert client.get("/joplin/get_note_id/2026-09-13").text == note_id
            # the frontend still reads the sentinel for a day with no note
            assert client.get("/joplin/get_note_id/2026-09-14").text == "does_not_exist"
        finally:
            app.dependency_overrides.pop(get_joplin_port, None)

    def test_get_info_all_days(self, client: TestClient):
        from mydiary.api import get_joplin_port
        from tests.in_memory_joplin import InMemoryJoplin

        joplin = InMemoryJoplin()
        full = joplin.add_note(
            "2026-09-12", "# d\n\n## Words\n\nhi\n\n## Images\n\n![](:/abc123)\n"
        )
        # no Words or Images section at all
        bare = joplin.add_note("2026-09-14", "# d\n")
        app.dependency_overrides[get_joplin_port] = lambda: joplin
        try:
            r = client.get(
                "/joplin/get_info_all_days",
                params={"min_dt": "2026-09-12", "max_dt": "2026-09-15"},
            )
        finally:
            app.dependency_overrides.pop(get_joplin_port, None)
        assert r.status_code == 200
        assert r.json() == [
            {"title": "2026-09-12", "note_id": full, "has_words": True, "has_images": True},
            {"title": "2026-09-14", "note_id": bare, "has_words": False, "has_images": False},
        ]


class TestNoteRouteDays:
    """`init_note` and `update_note` work out the day in the diary's timezone,
    not the container's (UTC)."""

    @pytest.fixture
    def diary_tz(self, session: Session):
        session.add(
            TimeZoneChange(
                changed_at=pendulum.datetime(2031, 3, 1, 12, tz="UTC"),
                tz_before="America/New_York",
                tz_after="Pacific/Auckland",
            )
        )
        session.commit()

    @pytest.fixture
    def seen(self, monkeypatch):
        """The days the route read with `from_dt` (`seen`) and synced
        (`seen.synced`); `seen.failing` makes the sync report failures."""
        from types import SimpleNamespace

        import mydiary.api as api_module
        from mydiary.api import get_joplin_port
        from mydiary.source_sync import SourceStatus, SourceSyncReport
        from tests.in_memory_joplin import InMemoryJoplin

        class Seen(list):
            synced: list
            failing: list
            log: list  # ("sync" | "read", dt), in call order

        seen = Seen()
        seen.synced = []
        seen.failing = []
        seen.log = []

        def from_dt(dt, **kwargs):
            seen.append(dt)
            seen.log.append(("read", dt))
            return SimpleNamespace(
                update_joplin_note=lambda session: None,
                init_joplin_note=lambda session: None,
                joplin_note_id="n1",
            )

        def sync_sources(session, dt):
            seen.synced.append(dt)
            seen.log.append(("sync", dt))
            return SourceSyncReport(
                [SourceStatus(name, ok=False, error="down") for name in seen.failing]
            )

        monkeypatch.setattr(api_module.MyDiaryDay, "from_dt", from_dt)
        monkeypatch.setattr(api_module, "sync_sources", sync_sources)
        app.dependency_overrides[get_joplin_port] = lambda: InMemoryJoplin()
        yield seen
        app.dependency_overrides.pop(get_joplin_port, None)

    @pytest.mark.parametrize(
        "route, kwargs", [("update_note", {}), ("init_note", {})]
    )
    def test_defaults_to_the_diary_timezone(
        self, client: TestClient, diary_tz, seen, route, kwargs
    ):
        r = client.post(f"/joplin/{route}/2031-03-10", **kwargs)
        assert r.status_code == 200
        (dt,) = seen
        assert dt.timezone_name == "Pacific/Auckland"
        assert dt.to_date_string() == "2031-03-10"
        # the sync, if any, is of the same day
        assert all(d == dt for d in seen.synced)

    def test_update_note_syncs_first(self, client: TestClient, diary_tz, seen):
        r = client.post("/joplin/update_note/2031-03-10")
        assert r.status_code == 200
        (dt,) = seen
        assert seen.log == [("sync", dt), ("read", dt)]

    def test_init_note_does_not_sync(self, client: TestClient, diary_tz, seen):
        r = client.post("/joplin/init_note/2031-03-10")
        assert r.status_code == 200
        assert len(seen) == 1
        assert seen.synced == []

    def test_google_calendar_failing_writes_no_note(
        self, client: TestClient, diary_tz, seen
    ):
        seen.failing = ["Google Calendar"]
        r = client.post("/joplin/update_note/2031-03-10")
        assert r.status_code == 502
        assert "Google Calendar" in r.json()["detail"]
        assert seen == []

    def test_other_sources_failing_still_write(
        self, client: TestClient, diary_tz, seen
    ):
        seen.failing = ["Spotify", "OwnTracks"]
        r = client.post("/joplin/update_note/2031-03-10")
        assert r.status_code == 200
        assert len(seen) == 1

    def test_an_explicit_timezone_wins(self, client: TestClient, diary_tz, seen):
        r = client.post("/joplin/update_note/2031-03-10", params={"tz": "UTC"})
        assert r.status_code == 200
        assert seen[0].timezone_name == "UTC"

    def test_no_timezone_changes_falls_back_to_local(self, client: TestClient, seen):
        r = client.post("/joplin/update_note/2031-03-10")
        assert r.status_code == 200
        assert seen[0].to_date_string() == "2031-03-10"


class TestDayRoutes:
    """`POST /day/{dt}/sync_sources` and `GET /day/{dt}/new_note_preview`."""

    @pytest.fixture
    def diary_tz(self, session: Session):
        session.add(
            TimeZoneChange(
                changed_at=pendulum.datetime(2031, 3, 1, 12, tz="UTC"),
                tz_before="America/New_York",
                tz_after="Pacific/Auckland",
            )
        )
        session.commit()

    @pytest.fixture
    def synced(self, monkeypatch):
        import mydiary.api as api_module
        from mydiary.source_sync import SourceStatus, SourceSyncReport

        synced = []

        def sync_sources(session, dt):
            synced.append(dt)
            return SourceSyncReport(
                [
                    SourceStatus("Spotify", ok=True),
                    SourceStatus("Google Calendar", ok=False, error="KeyError: 'x'"),
                ]
            )

        monkeypatch.setattr(api_module, "sync_sources", sync_sources)
        return synced

    def test_sync_reports_each_source(self, client: TestClient, diary_tz, synced):
        r = client.post("/day/2031-03-10/sync_sources")

        assert r.status_code == 200
        assert r.json() == {
            "statuses": [
                {"source": "Spotify", "ok": True, "error": None},
                {"source": "Google Calendar", "ok": False, "error": "KeyError: 'x'"},
            ]
        }
        (dt,) = synced
        assert dt.timezone_name == "Pacific/Auckland"
        assert dt.to_date_string() == "2031-03-10"

    def test_the_old_preview_route_is_gone(self, client: TestClient):
        assert client.get("/day_init_markdown/2031-03-10").status_code == 404

    def test_sync_is_post_only(self, client: TestClient, synced):
        assert client.get("/day/2031-03-10/sync_sources").status_code == 405
        assert synced == []

    def test_preview_reads_the_day_and_syncs_nothing(
        self, client: TestClient, session: Session, diary_tz, synced
    ):
        from mydiary.models import GoogleCalendarEvent

        start = pendulum.datetime(2031, 3, 10, 9, tz="Pacific/Auckland")
        session.add(
            GoogleCalendarEvent(
                id="ev1",
                summary="Water the ferns",
                start=start,
                end=start.add(hours=1),
                start_timezone="Pacific/Auckland",
                end_timezone="Pacific/Auckland",
            )
        )
        session.commit()

        r = client.get("/day/2031-03-10/new_note_preview")

        assert r.status_code == 200
        body = r.json()
        assert body.startswith("# Mar 10, 2031")
        assert "timezone: Pacific/Auckland" in body
        assert "Water the ferns" in body
        assert synced == []

    def test_preview_takes_the_pocket_cutoff_from_the_request_session(
        self, client: TestClient, session: Session, diary_tz
    ):
        preview = "/day/2031-03-10/new_note_preview"
        assert "## Pocket articles" not in client.get(preview).json()

        # later than any article the app's own database could hold
        session.add(
            PocketArticle(
                id=1,
                given_title="Repotting ferns",
                resolved_title="Repotting ferns",
                url="https://example.com/ferns",
                favorite=False,
                status=PocketStatusEnum.UNREAD,
                time_added=datetime(2031, 3, 12),
            )
        )
        session.commit()

        assert "## Pocket articles" in client.get(preview).json()
