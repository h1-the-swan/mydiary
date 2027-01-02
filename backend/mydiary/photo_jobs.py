# -*- coding: utf-8 -*-

DESCRIPTION = """Photo Jobs: adding photos to a note as a job that callers can watch."""

import threading
import uuid
from dataclasses import dataclass, field
from enum import Enum
from typing import Callable, Dict, Iterator, List, Optional, Tuple

import pendulum

from .image_sync import PhotoState

import logging

root_logger = logging.getLogger()
logger = root_logger.getChild(__name__)

# how long a finished job stays readable, so a reloaded page can see how it went
KEEP_FINISHED_SECONDS = 15 * 60


class JobStatus(str, Enum):
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    PARTLY_FAILED = "partly-failed"
    FAILED = "failed"


@dataclass
class PhotoProgress:
    asset_id: str
    state: PhotoState
    fraction: float
    reason: Optional[str] = None

    def as_dict(self) -> dict:
        return {
            "asset_id": self.asset_id,
            "state": self.state.value,
            "fraction": self.fraction,
            "reason": self.reason,
        }


class JobAlreadyRunning(Exception):
    def __init__(self, job: "PhotoJob") -> None:
        super().__init__(f"a photo job is already running for this note: {job.id}")
        self.job = job


@dataclass
class PhotoJob:
    """One run of `sync_note_images` for a note, with each photo's latest
    state and a log of every change, for the event stream.

    Photos appear once the sync reports them, in that order. A photo the
    note already shows and keeps is never reported.
    """

    note_id: str
    desired_ids: List[str]
    keep_existing: bool = False
    dt: Optional[str] = None
    id: str = field(default_factory=lambda: uuid.uuid4().hex)
    status: JobStatus = JobStatus.RUNNING
    error: Optional[str] = None
    started_at: pendulum.DateTime = field(default_factory=pendulum.now)
    finished_at: Optional[pendulum.DateTime] = None
    photos: Dict[str, PhotoProgress] = field(default_factory=dict)
    # the asset ids the finished sync added to and removed from the note
    added: List[str] = field(default_factory=list)
    removed: List[str] = field(default_factory=list)
    # every photo change, in order; a stream reads from an index into it
    changes: List[PhotoProgress] = field(default_factory=list)
    _changed: threading.Condition = field(default_factory=threading.Condition, repr=False)

    @property
    def finished(self) -> bool:
        return self.status is not JobStatus.RUNNING

    def report(
        self, asset_id: str, state: PhotoState, fraction: float, reason: Optional[str]
    ) -> None:
        """A `ProgressCallback` for `sync_note_images`. Called from its worker
        threads as well as the job's own."""
        progress = PhotoProgress(asset_id, state, fraction, reason)
        with self._changed:
            self.photos[asset_id] = progress
            self.changes.append(progress)
            self._changed.notify_all()

    def finish(self, result: Optional[dict], error: Optional[str] = None) -> None:
        """Set the overall status from the sync's result, or from the error
        that stopped it."""
        with self._changed:
            if error is not None:
                self.status = JobStatus.FAILED
                self.error = error
            elif result and result["failed"]:
                changed = result["added"] or result["removed"]
                self.status = JobStatus.PARTLY_FAILED if changed else JobStatus.FAILED
            else:
                self.status = JobStatus.SUCCEEDED
            if result:
                self.added = list(result["added"])
                self.removed = list(result["removed"])
            self.finished_at = pendulum.now()
            self._changed.notify_all()

    def _snapshot(self) -> dict:
        return {
            "id": self.id,
            "note_id": self.note_id,
            # what the job was asked for, so it can be run again
            "desired_ids": list(self.desired_ids),
            "keep_existing": self.keep_existing,
            "dt": self.dt,
            "status": self.status.value,
            "error": self.error,
            "photos": [p.as_dict() for p in self.photos.values()],
            "added": list(self.added),
            "removed": list(self.removed),
            "started_at": self.started_at.isoformat(),
            "finished_at": self.finished_at.isoformat() if self.finished_at else None,
        }

    def snapshot(self) -> dict:
        with self._changed:
            return self._snapshot()

    def events(self, keepalive_seconds: float = 15.0) -> Iterator[Tuple[str, Optional[dict]]]:
        """The job as a stream of (event, data): a `snapshot`, then a `photo`
        for each change after it, then `end` with the final snapshot. While
        nothing changes for `keepalive_seconds`, yields ("keepalive", None)."""
        with self._changed:
            yield_from = len(self.changes)
            first = self._snapshot()
        yield "snapshot", first
        while True:
            with self._changed:
                if yield_from == len(self.changes) and not self.finished:
                    self._changed.wait(timeout=keepalive_seconds)
                new = self.changes[yield_from:]
                yield_from = len(self.changes)
                last = self._snapshot() if self.finished else None
            for progress in new:
                yield "photo", progress.as_dict()
            if last is not None:
                yield "end", last
                return
            if not new:
                yield "keepalive", None


# runs the job's sync, given the job to report to; returns the sync's result
JobRunner = Callable[[PhotoJob], dict]


class PhotoJobRegistry:
    """The process's Photo Jobs: at most one running per note, and finished
    ones for `KEEP_FINISHED_SECONDS`. A backend restart loses them, which
    is safe because the note write is atomic."""

    def __init__(self, keep_finished_seconds: float = KEEP_FINISHED_SECONDS) -> None:
        self.keep_finished_seconds = keep_finished_seconds
        self._jobs: Dict[str, PhotoJob] = {}
        self._lock = threading.Lock()

    def _prune(self) -> None:
        cutoff = pendulum.now().subtract(seconds=self.keep_finished_seconds)
        for job_id, job in list(self._jobs.items()):
            if job.finished_at is not None and job.finished_at < cutoff:
                del self._jobs[job_id]

    def start(self, job: PhotoJob, run: JobRunner) -> PhotoJob:
        """Run `job` on a thread of its own. Raises `JobAlreadyRunning` if
        the note has a running job."""
        with self._lock:
            self._prune()
            for other in self._jobs.values():
                if other.note_id == job.note_id and not other.finished:
                    raise JobAlreadyRunning(other)
            self._jobs[job.id] = job
        try:
            threading.Thread(
                target=_run, args=(job, run), name=f"photo-job-{job.id[:8]}", daemon=True
            ).start()
        except BaseException as e:
            # unstarted, it must not hold the note's slot
            job.finish(None, error=f"couldn't start the job: {e}")
            raise
        return job

    def get(self, job_id: str) -> Optional[PhotoJob]:
        with self._lock:
            self._prune()
            return self._jobs.get(job_id)

    def for_note(self, note_id: str) -> Optional[PhotoJob]:
        """The note's running job, or else its most recently started one."""
        with self._lock:
            self._prune()
            jobs = [j for j in self._jobs.values() if j.note_id == note_id]
        running = [j for j in jobs if not j.finished]
        if running:
            return running[0]
        return max(jobs, key=lambda j: j.started_at, default=None)


def _run(job: PhotoJob, run: JobRunner) -> None:
    try:
        result = run(job)
    except Exception as e:
        # a note that isn't a diary note is a LookupError too, but so is a
        # KeyError from a bug, so every failure is logged with its traceback
        logger.exception(f"photo job {job.id} failed")
        job.finish(None, error=str(e) or type(e).__name__)
    else:
        job.finish(result)
    finally:
        if not job.finished:
            # a BaseException; the job mustn't stay running and hold the note
            job.finish(None, error="the job was interrupted")
