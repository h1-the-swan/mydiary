"""Helpers for tests that run Photo Jobs through the API."""

import threading
import time

from fastapi.testclient import TestClient


def finished(client: TestClient, job_id: str, timeout: float = 10.0) -> dict:
    """The job's snapshot, once it has finished."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        r = client.get(f"/photo_jobs/{job_id}")
        assert r.status_code == 200
        if r.json()["status"] != "running":
            return r.json()
        # not time.sleep, which some tests patch to count Immich waits
        threading.Event().wait(0.01)
    raise AssertionError(f"photo job {job_id} didn't finish in {timeout} s")


def sync(client: TestClient, note_id: str, photos: list, **options) -> dict:
    """Run a Photo Job for the note to its end; its final snapshot."""
    r = client.post(f"/photo_jobs/{note_id}", json={"photos": photos, **options})
    assert r.status_code == 200, r.text
    return finished(client, r.json()["id"])


def failed_photos(job: dict) -> list:
    return [
        {"asset_id": p["asset_id"], "reason": p["reason"]}
        for p in job["photos"]
        if p["state"] == "failed"
    ]
