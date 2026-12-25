import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { isAxiosError } from 'axios'
import {
    activePhotoJob,
    photoJob,
    PhotoJobRead,
    PhotoProgressRead,
    startPhotoJob,
    StartPhotoJob,
} from '@/api'
import { notAddedMessage } from '@/util'

// A photo's place in a Photo Job (see PhotoState in the backend's
// image_sync.py), plus `sending`, an Upload's file on its way to Immich
export type PhotoStage =
    | 'sending'
    | 'queued'
    | 'fetching'
    | 'shrinking'
    | 'adding'
    | 'ready'
    | 'done'
    | 'failed'
    | 'removing'

export interface TileProgress {
    state: PhotoStage
    bar: number // 0-100
    reason?: string | null // why it failed
}

const STAGE_BAR: Record<Exclude<PhotoStage, 'sending' | 'failed'>, number> = {
    queued: 0,
    // the backend reports no progress within a fetch, so the bar waits at
    // the start of the fetch's share, 40-70%
    fetching: 40,
    shrinking: 80,
    adding: 90,
    ready: 95,
    done: 100,
    removing: 0,
}

// Where a tile's bar stands at a stage. `sent` is how much of an Upload's
// file has gone, 0-1, which fills the bar's first 40%. A failed photo
// keeps its bar where it was, so this gives null.
export function stageBar(stage: PhotoStage, sent = 0): number | null {
    if (stage === 'failed') return null
    if (stage === 'sending') return 40 * Math.min(Math.max(sent, 0), 1)
    return STAGE_BAR[stage]
}

// Fold one photo event into the tiles. A bar never moves back within a
// job: an Upload sent to 40% stays there while it's queued.
export function foldPhoto(
    tiles: Record<string, TileProgress>,
    photo: PhotoProgressRead
): Record<string, TileProgress> {
    const stage = photo.state as PhotoStage
    const before = tiles[photo.asset_id]?.bar ?? 0
    const at = stageBar(stage)
    return {
        ...tiles,
        [photo.asset_id]: {
            state: stage,
            bar: at === null ? before : Math.max(before, at),
            reason: photo.reason,
        },
    }
}

export function foldSnapshot(
    tiles: Record<string, TileProgress>,
    job: PhotoJobRead
): Record<string, TileProgress> {
    return job.photos.reduce(foldPhoto, tiles)
}

// What a tile shows over its photo, or null for nothing. A done photo's
// full bar shows only while its job runs.
export function overlayFor(
    progress: TileProgress | undefined,
    running: boolean
): TileProgress | null {
    if (!progress) return null
    if (progress.state === 'done' && !running) return null
    return progress
}

// What to tell the diarist about a finished job; '' if all went well
export function jobMessage(job: PhotoJobRead): string {
    if (job.error) return job.error
    return notAddedMessage(
        job.photos
            .filter((p) => p.state === 'failed')
            .map((p) => ({ asset_id: p.asset_id, reason: p.reason || 'unknown error' }))
    )
}

const POLL_MS = 1000

// The id of the running job a 409 names, if the error is one
function busyJobId(e: unknown): string | null {
    if (isAxiosError(e) && e.response?.status === 409) {
        return e.response.data?.detail?.job_id ?? null
    }
    return null
}

// What `start` gives back: the job's final snapshot, and whether it was
// the one asked for (false: another job was running for the note, and
// this followed it instead)
export interface JobOutcome {
    job: PhotoJobRead
    started: boolean
}

// how many running jobs `start` waits behind, with `waitIfBusy`
const MAX_WAITS = 5

// Photo Jobs for the page's note: start one, or pick up the one already
// running; watch each over its event stream, or by polling if the stream
// fails; and fold the current note's job into `tiles`, keyed by asset id.
//
// Each job is watched until it ends, even after the page moves to another
// note, so every caller's promise settles; only the current note's job is
// shown. `onAttachedFinished` is called once when a job this page didn't
// start or follow from `start` ends: one running when the note was opened.
export function usePhotoJob(
    noteId: () => string | undefined,
    onAttachedFinished?: (job: PhotoJobRead) => void
) {
    const job = ref<PhotoJobRead | null>(null)
    const tiles = ref<Record<string, TileProgress>>({})
    const running = computed(() => job.value?.status === 'running')

    const watchers = new Map<
        string,
        { done: Promise<PhotoJobRead>; stop: (why: Error) => void }
    >()
    // jobs whose outcome a `start` caller handles
    const followed = new Set<string>()
    let unmounted = false

    // Show a snapshot, if it's the current note's
    function show(snapshot: PhotoJobRead) {
        if (snapshot.note_id !== noteId()) return
        if (job.value?.id !== snapshot.id) tiles.value = {}
        job.value = snapshot
        tiles.value = foldSnapshot(tiles.value, snapshot)
    }

    // Follow a job until it ends; the promise gives its final snapshot
    function attach(id: string): Promise<PhotoJobRead> {
        const known = watchers.get(id)
        if (known) return known.done
        let stop: (why: Error) => void = () => {}
        const done = new Promise<PhotoJobRead>((resolve, reject) => {
            let source: EventSource | null = null
            let timer: ReturnType<typeof setTimeout> | null = null
            let stopped = false
            const close = () => {
                stopped = true
                source?.close()
                if (timer) clearTimeout(timer)
                watchers.delete(id)
            }
            stop = (why) => {
                close()
                reject(why)
            }
            const finish = (snapshot: PhotoJobRead) => {
                close()
                show(snapshot)
                resolve(snapshot)
            }
            const poll = async () => {
                if (stopped) return
                try {
                    const snapshot = (await photoJob(id)).data
                    if (stopped) return
                    if (snapshot.status !== 'running') return finish(snapshot)
                    // a snapshot has each photo's latest state, so folding
                    // it in replaces nothing the stream would have given
                    show(snapshot)
                } catch (e) {
                    // a job forgotten by a restarted backend is gone
                    if (isAxiosError(e) && e.response?.status === 404) {
                        return stop(new Error('the photo job was lost'))
                    }
                }
                timer = setTimeout(poll, POLL_MS)
            }
            if (typeof EventSource === 'undefined') {
                poll()
                return
            }
            source = new EventSource(`/api/photo_jobs/${id}/events`)
            source.addEventListener('snapshot', (e) =>
                show(JSON.parse((e as MessageEvent).data))
            )
            source.addEventListener('photo', (e) => {
                if (job.value?.id !== id) return
                tiles.value = foldPhoto(
                    tiles.value,
                    JSON.parse((e as MessageEvent).data)
                )
            })
            // close it, or the browser would reconnect and replay the job
            source.addEventListener('end', (e) =>
                finish(JSON.parse((e as MessageEvent).data))
            )
            source.onerror = () => {
                if (stopped) return
                source?.close()
                source = null
                poll()
            }
        })
        watchers.set(id, { done, stop })
        done.then(
            (finished) => {
                if (!followed.has(finished.id)) onAttachedFinished?.(finished)
            },
            () => {}
        )
        return done
    }

    // Start a job. `note` defaults to the page's note; a caller that began
    // its work on one note passes it, so a day change meanwhile can't send
    // the photos to another. If a job is running for the note already,
    // this follows it instead and gives its outcome, with `started` false;
    // with `waitIfBusy`, it waits for that job and then starts this one.
    async function start(
        request: StartPhotoJob,
        { note = noteId(), waitIfBusy = false } = {}
    ): Promise<JobOutcome> {
        if (!note) throw new Error('no note to add photos to')
        for (let waits = 0; ; waits++) {
            try {
                const started = (await startPhotoJob(note, request)).data
                followed.add(started.id)
                show(started)
                return { job: await attach(started.id), started: true }
            } catch (e) {
                const busy = busyJobId(e)
                if (!busy) throw e
                followed.add(busy)
                const other = await attach(busy)
                if (!waitIfBusy || waits >= MAX_WAITS) {
                    return { job: other, started: false }
                }
            }
        }
    }

    // Run the shown job again, with what it was asked for
    function retry(): Promise<JobOutcome> {
        const shown = job.value
        if (!shown) return Promise.reject(new Error('no photo job to retry'))
        return start(
            {
                photos: shown.desired_ids,
                keep_existing: shown.keep_existing,
                dt: shown.dt,
            },
            { note: shown.note_id }
        )
    }

    // Show the note's running job, if it has one
    async function reattach() {
        const id = noteId()
        job.value = null
        tiles.value = {}
        if (!id) return
        const active = (await activePhotoJob({ note_id: id })).data
        if (unmounted || noteId() !== id) return
        if (active?.status === 'running') {
            const watched = watchers.has(active.id)
            show(active)
            attach(active.id).catch(() => {})
            if (watched) {
                // its events while another note was shown were dropped;
                // a fresh snapshot catches the tiles up
                photoJob(active.id)
                    .then((r) => show(r.data))
                    .catch(() => {})
            }
        }
    }

    watch(noteId, () => reattach().catch(() => {}), { immediate: true })
    onBeforeUnmount(() => {
        unmounted = true
        for (const w of [...watchers.values()]) {
            w.stop(new Error('the page was closed'))
        }
    })

    return { job, tiles, running, start, retry }
}

export type PhotoJobHandle = ReturnType<typeof usePhotoJob>
