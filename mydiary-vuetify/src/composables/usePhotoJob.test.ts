import { describe, expect, it } from 'vitest'
import type { PhotoJobRead, PhotoProgressRead } from '@/api'
import {
    foldPhoto,
    foldSnapshot,
    jobMessage,
    overlayFor,
    stageBar,
    TileProgress,
} from './usePhotoJob'

const event = (
    asset_id: string,
    state: string,
    reason: string | null = null
): PhotoProgressRead => ({ asset_id, state, fraction: 0, reason })

const snapshot = (fields: Partial<PhotoJobRead>): PhotoJobRead => ({
    id: 'job',
    note_id: 'note',
    desired_ids: [],
    keep_existing: false,
    dt: null,
    status: 'running',
    error: null,
    photos: [],
    added: [],
    removed: [],
    started_at: '2001-02-03T00:00:00',
    finished_at: null,
    ...fields,
})

describe('stageBar', () => {
    it('places each stage on the bar', () => {
        expect(stageBar('queued')).toBe(0)
        expect(stageBar('fetching')).toBe(40)
        expect(stageBar('shrinking')).toBe(80)
        expect(stageBar('adding')).toBe(90)
        expect(stageBar('ready')).toBe(95)
        expect(stageBar('done')).toBe(100)
    })

    it('fills the first 40% while an Upload is sent', () => {
        expect(stageBar('sending', 0)).toBe(0)
        expect(stageBar('sending', 0.5)).toBe(20)
        expect(stageBar('sending', 1)).toBe(40)
        expect(stageBar('sending', 2)).toBe(40)
    })

    it('leaves a failed photo where it was', () => {
        expect(stageBar('failed')).toBeNull()
    })
})

describe('folding events into tiles', () => {
    it('follows a photo through its stages', () => {
        let tiles: Record<string, TileProgress> = {}
        const bars: number[] = []
        for (const state of ['queued', 'fetching', 'shrinking', 'adding', 'ready', 'done']) {
            tiles = foldPhoto(tiles, event('a', state))
            bars.push(tiles.a.bar)
        }
        expect(bars).toEqual([0, 40, 80, 90, 95, 100])
        expect(tiles.a.state).toBe('done')
    })

    it('keeps each photo apart', () => {
        let tiles: Record<string, TileProgress> = {}
        tiles = foldPhoto(tiles, event('a', 'shrinking'))
        tiles = foldPhoto(tiles, event('b', 'fetching'))
        expect(tiles.a.bar).toBe(80)
        expect(tiles.b.bar).toBe(40)
    })

    it('keeps a failed photo at its bar, with the reason', () => {
        let tiles = foldPhoto({}, event('a', 'shrinking'))
        tiles = foldPhoto(tiles, event('a', 'failed', "Immich doesn't have it"))
        expect(tiles.a).toEqual({ state: 'failed', bar: 80, reason: "Immich doesn't have it" })
    })

    it('never moves a bar back, so a sent Upload stays at 40% while queued', () => {
        const tiles = foldPhoto({ a: { state: 'sending', bar: 40 } }, event('a', 'queued'))
        expect(tiles.a).toEqual({ state: 'queued', bar: 40, reason: null })
    })

    it('folds a snapshot, and a stream event after it, without losing either', () => {
        let tiles = foldSnapshot({}, snapshot({ photos: [event('a', 'fetching'), event('b', 'queued')] }))
        tiles = foldPhoto(tiles, event('b', 'fetching'))
        expect(tiles.a.state).toBe('fetching')
        expect(tiles.b.state).toBe('fetching')
    })

    it('does not change the tiles it was given', () => {
        const tiles = {}
        foldPhoto(tiles, event('a', 'queued'))
        expect(tiles).toEqual({})
    })
})

describe('overlayFor', () => {
    const done: TileProgress = { state: 'done', bar: 100 }
    const failed: TileProgress = { state: 'failed', bar: 40, reason: 'x' }

    it('shows nothing for a photo the job has no word on', () => {
        expect(overlayFor(undefined, true)).toBeNull()
    })

    it('shows a done photo only while its job runs', () => {
        expect(overlayFor(done, true)).toBe(done)
        expect(overlayFor(done, false)).toBeNull()
    })

    it('keeps showing a failure after the job ends, for Retry', () => {
        expect(overlayFor(failed, false)).toBe(failed)
    })
})

describe('jobMessage', () => {
    it('is empty when every photo made it', () => {
        expect(jobMessage(snapshot({ status: 'succeeded', photos: [event('a', 'done')] }))).toBe('')
    })

    it('names the reasons photos were left out', () => {
        const job = snapshot({
            status: 'partly-failed',
            photos: [event('a', 'done'), event('b', 'failed', "Immich doesn't have it")],
        })
        expect(jobMessage(job)).toBe("1 photo wasn't added: Immich doesn't have it")
    })

    it("gives the job's own error when it failed as a whole", () => {
        expect(jobMessage(snapshot({ status: 'failed', error: 'not a diary note' }))).toBe(
            'not a diary note'
        )
    })
})
