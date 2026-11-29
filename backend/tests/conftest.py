import json
import os
import socket
from pathlib import Path
from unittest.mock import patch
import pytest
from sqlmodel import Session, SQLModel, create_engine, select
from sqlmodel.pool import StaticPool

from mydiary.models import GoogleCalendarEvent, PocketArticle, MyDiaryWords, SpotifyContextTypeEnum
from mydiary.googlecalendar_connector import MyDiaryGCal
from mydiary.pocket_connector import MyDiaryPocket
from mydiary.spotify_connector import MyDiarySpotify
from mydiary.joplin_connector import MyDiaryJoplin

JOPLIN_TEST_NOTEBOOK_ID = "84f655fb941440d78f993adc8bb731b3"


@pytest.fixture(autouse=True)
def _no_network_without_marker(request, monkeypatch):
    """Refuse outbound connections from any test not marked `external_api`.

    The default run deselects that marker, so an unmarked test that reaches a
    real service fails here instead of passing or failing on the service's
    state (an expired token, Joplin not running). Unix sockets stay allowed,
    since asyncio uses them internally."""
    if request.node.get_closest_marker("external_api"):
        return
    real_connect = socket.socket.connect
    real_connect_ex = socket.socket.connect_ex

    def _refuse(sock, address):
        if sock.family != getattr(socket, "AF_UNIX", None):
            raise RuntimeError(
                f"{request.node.nodeid} tried to connect to {address!r}. "
                "Tests that call a real service need @pytest.mark.external_api; "
                "otherwise use a fixture or a fake."
            )

    def guarded_connect(sock, address):
        _refuse(sock, address)
        return real_connect(sock, address)

    def guarded_connect_ex(sock, address):
        _refuse(sock, address)
        return real_connect_ex(sock, address)

    monkeypatch.setattr(socket.socket, "connect", guarded_connect)
    monkeypatch.setattr(socket.socket, "connect_ex", guarded_connect_ex)


@pytest.fixture(scope="session")
def joplin_client():
    # with scope="session": the instance is shared across tests (so only initialized once)
    with MyDiaryJoplin(init_config=False, notebook_id=JOPLIN_TEST_NOTEBOOK_ID) as j:
        yield j


@pytest.fixture
def resource(joplin_client: MyDiaryJoplin):
    """Create resources in Joplin, deleted again at teardown. Pass bytes no
    other run uses: a resource deleted and then created again with the same
    id before the next Joplin sync is lost (ADR 0003)."""
    created_resources = []

    def _create_resource(data: bytes):
        r = joplin_client.create_resource(data=data)
        resource_id = r.json()["id"]
        created_resources.append(resource_id)
        return r

    yield _create_resource
    for resource_id in created_resources:
        joplin_client.delete_resource(resource_id, force=True)


@pytest.fixture
def rootdir() -> str:
    # path to tests directory
    return os.path.dirname(os.path.abspath(__file__))


@pytest.fixture(name="db_session")
def session_fixture():
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    SQLModel.metadata.create_all(engine)
    with Session(engine) as session:
        yield session


@pytest.fixture
def loaded_db(rootdir: str, db_session: Session):
    datadir = Path(rootdir).joinpath("mydiary_day_data")

    words = MyDiaryWords.from_txt(txt="Test words.", title="2024-10-19")
    db_session.add(words)
    db_session.commit()

    gcal_events = json.loads(datadir.joinpath("gcal_events.json").read_text())
    for e in gcal_events:
        event = GoogleCalendarEvent.from_gcal_api_event(e)
        db_session.add(event)
    db_session.commit()

    pocket_articles_json = json.loads(
        datadir.joinpath("pocket_articles.json").read_text()
    )
    pocket_articles = [PocketArticle.from_pocket_item(a) for a in pocket_articles_json]
    mydiary_pocket = MyDiaryPocket()
    mydiary_pocket.save_articles_to_database(pocket_articles, session=db_session)

    spotify_tracks_json = json.loads(
        datadir.joinpath("spotify_tracks.json").read_text()
    )
    mydiary_spotify = MyDiarySpotify()

    def _fake_hydrate_context(context_uri: str, force: bool = False):
        return {
            "context_uri": context_uri,
            "context_name": "Test Playlist",
            "context_type": SpotifyContextTypeEnum.playlist.value,
        }

    with patch.object(mydiary_spotify, "hydrate_context", _fake_hydrate_context):
        for t in spotify_tracks_json:
            mydiary_spotify.save_one_track_to_database(t, session=db_session, commit=False)
    db_session.commit()

    yield db_session


@pytest.fixture
def note_body(rootdir: str):
    yield Path(rootdir).joinpath("test_mydiaryday_20221102.md").read_text()
