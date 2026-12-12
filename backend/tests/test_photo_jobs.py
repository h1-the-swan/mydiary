"""Photo Jobs: the registry and job in photo_jobs.py, and their routes."""

import contextlib
import json
import threading
import time
from datetime import datetime

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, SQLModel, create_engine, select
from sqlmodel.pool import StaticPool

from mydiary.api import (
    app,
    get_immich,
    get_job_joplin_factory,
    get_job_session_factory,
    get_photo_jobs,
    get_session,
)
from mydiary.image_sync import PhotoState
from mydiary.models import MyDiaryImage
from mydiary.photo_jobs import JobStatus, PhotoJob, PhotoJobRegistry
from tests.fake_immich import FakeImmich
from tests.photo_job_helpers import finished
from tests.in_memory_joplin import InMemoryJoplin

# a well-formed asset id that the fake Immich doesn't have
MISSING = "a5e70000-0000-4000-8000-0000000000ff"


@pytest.fixture
def engine():
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    SQLModel.metadata.create_all(engine)
    return engine


@pytest.fixture
def immich():
    return FakeImmich()


@pytest.fixture
def joplin():
    return InMemoryJoplin()


@pytest.fixture
def jobs():
    return PhotoJobRegistry()


@pytest.fixture
def opened():
    """What the jobs opened: their sessions and Joplin ports."""
    return {"sessions": [], "joplins": []}


@pytest.fixture
def client(engine, immich, joplin, jobs, opened):
    def open_session():
        session = Session(engine)
        opened["sessions"].append(session)
        return session

    @contextlib.contextmanager
    def open_joplin():
        opened["joplins"].append(joplin)
        yield joplin

    def no_request_session():
        raise AssertionError("a photo job route used the request's session")

    app.dependency_overrides[get_session] = no_request_session
    app.dependency_overrides[get_immich] = lambda: immich
    app.dependency_overrides[get_photo_jobs] = lambda: jobs
    app.dependency_overrides[get_job_session_factory] = lambda: open_session
    app.dependency_overrides[get_job_joplin_factory] = lambda: open_joplin
    yield TestClient(app)
    app.dependency_overrides.clear()


@pytest.fixture
def gate(immich):
    """Holds every preview fetch until `gate.set()`, so a job stays running."""
    gate = threading.Event()
    real_preview = immich.preview

    def preview(asset_id):
        assert gate.wait(timeout=10), "the test never opened the gate"
        return real_preview(asset_id)

    immich.preview = preview
    yield gate
    gate.set()


def photo(immich: FakeImmich, hour: int) -> str:
    return immich.add(local_capture_time=datetime(2024, 5, 18, hour)).id


def note_assets(engine, joplin: InMemoryJoplin, note_id: str) -> list:
    from mydiary.diary_note import image_resource_ids_of

    with Session(engine) as session:
        return [
            session.exec(
                select(MyDiaryImage).where(MyDiaryImage.joplin_resource_id == rid)
            ).one().immich_asset_id
            for rid in image_resource_ids_of(joplin.get_note(note_id).body)
        ]


def test_a_job_adds_the_photos_and_its_snapshot_shows_them_done(
    client, immich, joplin, engine, gate
):
    one, two = photo(immich, 9), photo(immich, 8)
    note_id = joplin.add_note("2024-05-18", "## Images\n")

    r = client.post(f"/photo_jobs/{note_id}", json={"photos": [one, two], "dt": "2024-05-18"})
    assert r.status_code == 200
    assert (r.json()["note_id"], r.json()["status"]) == (note_id, "running")

    gate.set()
    job = finished(client, r.json()["id"])
    assert job["status"] == "succeeded"
    assert job["error"] is None
    assert (job["added"], job["removed"]) == ([one, two], [])
    assert (job["desired_ids"], job["keep_existing"], job["dt"]) == ([one, two], False, "2024-05-18")
    assert [(p["asset_id"], p["state"], p["fraction"]) for p in job["photos"]] == [
        (one, "done", 1.0),
        (two, "done", 1.0),
    ]
    assert note_assets(engine, joplin, note_id) == [two, one]


def test_a_second_start_on_the_note_gets_409_with_the_running_job_s_id(
    client, immich, joplin, gate
):
    note_id = joplin.add_note("2024-05-18", "## Images\n")
    other_note = joplin.add_note("2024-05-19", "## Images\n")
    first = client.post(f"/photo_jobs/{note_id}", json={"photos": [photo(immich, 9)]}).json()

    r = client.post(f"/photo_jobs/{note_id}", json={"photos": [photo(immich, 10)]})
    assert r.status_code == 409
    assert r.json()["detail"]["job_id"] == first["id"]
    # another note's job isn't held up
    assert client.post(f"/photo_jobs/{other_note}", json={"photos": []}).status_code == 200

    gate.set()
    finished(client, first["id"])
    assert client.post(f"/photo_jobs/{note_id}", json={"photos": []}).status_code == 200


def test_the_active_job_is_found_while_running_and_after_finishing(
    client, immich, joplin, gate
):
    note_id = joplin.add_note("2024-05-18", "## Images\n")
    assert client.get("/photo_jobs", params={"note_id": note_id}).json() is None
    started = client.post(f"/photo_jobs/{note_id}", json={"photos": [photo(immich, 9)]}).json()

    active = client.get("/photo_jobs", params={"note_id": note_id}).json()
    assert (active["id"], active["status"]) == (started["id"], "running")

    gate.set()
    finished(client, started["id"])
    active = client.get("/photo_jobs", params={"note_id": note_id}).json()
    assert (active["id"], active["status"]) == (started["id"], "succeeded")


def test_a_job_finishes_on_its_own_session_and_joplin_port_after_the_request_returns(
    client, immich, joplin, engine, gate, opened
):
    one = photo(immich, 9)
    note_id = joplin.add_note("2024-05-18", "## Images\n")

    r = client.post(f"/photo_jobs/{note_id}", json={"photos": [one]})
    # the request has returned, and the job is held at its fetch
    assert r.status_code == 200
    assert client.get(f"/photo_jobs/{r.json()['id']}").json()["status"] == "running"

    gate.set()
    assert finished(client, r.json()["id"])["status"] == "succeeded"
    assert len(opened["sessions"]) == 1
    assert opened["joplins"] == [joplin]
    assert note_assets(engine, joplin, note_id) == [one]


def test_a_partly_failed_job_gives_the_failed_photo_s_reason(client, immich, joplin):
    good = photo(immich, 9)
    note_id = joplin.add_note("2024-05-18", "## Images\n")

    r = client.post(f"/photo_jobs/{note_id}", json={"photos": [MISSING, good]})
    job = finished(client, r.json()["id"])

    assert job["status"] == "partly-failed"
    by_id = {p["asset_id"]: p for p in job["photos"]}
    assert by_id[good]["state"] == "done"
    assert (by_id[MISSING]["state"], by_id[MISSING]["reason"]) == (
        "failed",
        "Immich doesn't have it",
    )


def test_a_job_where_every_photo_fails_has_failed(client, joplin):
    note_id = joplin.add_note("2024-05-18", "## Images\n")
    r = client.post(f"/photo_jobs/{note_id}", json={"photos": [MISSING]})
    job = finished(client, r.json()["id"])
    assert job["status"] == "failed"
    assert job["photos"][0]["state"] == "failed"


def test_an_asset_id_that_isn_t_a_uuid_is_refused(client, joplin):
    note_id = joplin.add_note("2024-05-18", "## Images\n")
    r = client.post(f"/photo_jobs/{note_id}", json={"photos": [f"{MISSING}?x"]})
    assert r.status_code == 422


def test_a_job_on_a_note_that_isn_t_a_diary_note_fails_with_the_reason(
    client, immich, joplin
):
    not_diary = joplin.create_note(
        "Shopping list", "## Images\n", joplin.get_or_create_year_folder(2024)
    )
    r = client.post(f"/photo_jobs/{not_diary}", json={"photos": [photo(immich, 9)]})
    job = finished(client, r.json()["id"])
    assert job["status"] == "failed"
    assert job["error"]


def test_an_unknown_job_is_404(client):
    assert client.get("/photo_jobs/nope").status_code == 404
    assert client.get("/photo_jobs/nope/events").status_code == 404


def parse_events(text: str) -> list:
    events = []
    for block in text.strip().split("\n\n"):
        lines = dict(line.split(": ", 1) for line in block.splitlines() if not line.startswith(":"))
        if lines:
            events.append((lines["event"], json.loads(lines["data"])))
    return events


def test_the_event_stream_gives_a_snapshot_each_photo_s_states_in_order_then_end(
    client, immich, joplin, gate
):
    one, two = photo(immich, 9), photo(immich, 8)
    note_id = joplin.add_note("2024-05-18", "## Images\n")
    job_id = client.post(f"/photo_jobs/{note_id}", json={"photos": [one, two]}).json()["id"]

    threading.Timer(0.2, gate.set).start()
    with client.stream("GET", f"/photo_jobs/{job_id}/events") as r:
        assert r.status_code == 200
        assert r.headers["content-type"].startswith("text/event-stream")
        assert r.headers["x-accel-buffering"] == "no"
        events = parse_events(r.read().decode())

    assert events[0][0] == "snapshot"
    assert events[-1][0] == "end"
    assert events[-1][1]["status"] == "succeeded"
    assert {e for e, _ in events[1:-1]} == {"photo"}
    # what the snapshot already showed, then the stream's changes
    states = {
        p["asset_id"]: [p["state"]] for p in events[0][1]["photos"]
    }
    for _, p in events[1:-1]:
        states.setdefault(p["asset_id"], []).append(p["state"])
    # the job is held at its fetch, so the snapshot shows each photo at
    # `fetching` or before it, and the stream carries on from there
    order = ["queued", "fetching", "shrinking", "adding", "ready", "done"]
    for asset_id in (one, two):
        seen = states[asset_id]
        assert order.index(seen[0]) <= order.index("fetching")
        assert seen == order[order.index(seen[0]):]


def test_a_stream_opened_after_the_job_finished_is_a_snapshot_then_end(client, joplin):
    note_id = joplin.add_note("2024-05-18", "## Images\n")
    job_id = client.post(f"/photo_jobs/{note_id}", json={"photos": []}).json()["id"]
    finished(client, job_id)
    with client.stream("GET", f"/photo_jobs/{job_id}/events") as r:
        events = parse_events(r.read().decode())
    assert [e for e, _ in events] == ["snapshot", "end"]


def test_the_stream_sends_a_keepalive_while_nothing_changes():
    job = PhotoJob(note_id="n", desired_ids=["a"])
    events = job.events(keepalive_seconds=0.01)
    assert next(events)[0] == "snapshot"
    assert next(events) == ("keepalive", None)
    job.report("a", PhotoState.QUEUED, 0.0, None)
    assert next(events) == ("photo", {"asset_id": "a", "state": "queued", "fraction": 0.0, "reason": None})
    job.finish({"added": ["a"], "removed": [], "failed": []})
    event, snapshot = next(events)
    assert (event, snapshot["status"]) == ("end", "succeeded")
    assert list(events) == []


def test_a_finished_job_is_forgotten_after_a_while():
    jobs = PhotoJobRegistry(keep_finished_seconds=0)
    job = jobs.start(PhotoJob(note_id="n", desired_ids=[]), lambda job: {"added": [], "removed": [], "failed": []})
    deadline = time.monotonic() + 5
    while not job.finished and time.monotonic() < deadline:
        time.sleep(0.01)
    assert job.status is JobStatus.SUCCEEDED
    time.sleep(0.01)
    assert jobs.get(job.id) is None
    assert jobs.for_note("n") is None
