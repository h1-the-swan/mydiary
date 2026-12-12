import { afterEach, describe, expect, it } from 'vitest'
import { AxiosError, AxiosHeaders } from 'axios'
import { detailOf, fromDateStr, notAddedMessage, toDateStr } from './util'

const originalTZ = process.env.TZ

afterEach(() => {
    // Assigning undefined would store the string "undefined", which Node reads as UTC
    if (originalTZ === undefined) delete process.env.TZ
    else process.env.TZ = originalTZ
})

// Node rereads TZ on each change, so every case below runs in its zone.
// The offset check guards against the zone silently not applying.
const zones = [
    { tz: 'America/Los_Angeles', januaryOffset: 480 },
    { tz: 'Pacific/Auckland', januaryOffset: -780 },
]

describe.each(zones)('calendar date helpers in $tz', ({ tz, januaryOffset }) => {
    const useZone = () => {
        process.env.TZ = tz
        expect(new Date(2026, 0, 15).getTimezoneOffset()).toBe(januaryOffset)
    }

    it('reads a date string as local midnight on that day', () => {
        useZone()
        const d = fromDateStr('2026-05-01')
        expect(d.getFullYear()).toBe(2026)
        expect(d.getMonth()).toBe(4)
        expect(d.getDate()).toBe(1)
        expect(d.getHours()).toBe(0)
    })

    it('round-trips a date string', () => {
        useZone()
        for (const s of ['2026-01-01', '2026-05-01', '2026-12-31', '2024-02-29']) {
            expect(toDateStr(fromDateStr(s))).toBe(s)
        }
    })

    it('formats a late-evening local time as that local day', () => {
        useZone()
        expect(toDateStr(new Date(2026, 4, 1, 23, 30))).toBe('2026-05-01')
    })
})

describe('calendar date helpers where midnight is skipped', () => {
    it('keeps the day when DST starts at midnight', () => {
        // In Chile, local midnight on 2026-09-06 doesn't exist: clocks go from 00:00 to 01:00.
        process.env.TZ = 'America/Santiago'
        const d = fromDateStr('2026-09-06')
        expect(d.getHours()).toBe(1) // midnight really was skipped
        expect(d.getDate()).toBe(6)
        expect(toDateStr(d)).toBe('2026-09-06')
    })
})

describe('detailOf', () => {
    function failed(status: number, data: unknown): AxiosError {
        const config = { headers: new AxiosHeaders() }
        return new AxiosError(`Request failed with status code ${status}`, 'ERR_BAD_RESPONSE', config, null, {
            status,
            statusText: '',
            headers: {},
            config,
            data,
        })
    }

    it("prefers the route's detail", () => {
        expect(detailOf(failed(502, { detail: 'Google Calendar is unavailable' }))).toBe(
            'Google Calendar is unavailable'
        )
    })

    it('falls back to the request error', () => {
        expect(detailOf(failed(500, 'Internal Server Error'))).toBe(
            'Request failed with status code 500'
        )
    })

    it('stringifies anything else', () => {
        expect(detailOf(new Error('boom'))).toBe('Error: boom')
    })
})

describe('notAddedMessage', () => {
    it('is empty when every photo was added', () => {
        expect(notAddedMessage(undefined)).toBe('')
        expect(notAddedMessage([])).toBe('')
    })

    it('counts the photos and gives each reason once', () => {
        expect(
            notAddedMessage([
                { asset_id: 'a', reason: "Immich hasn't made its preview yet" },
                { asset_id: 'b', reason: "Immich doesn't have it" },
                { asset_id: 'c', reason: "Immich hasn't made its preview yet" },
            ])
        ).toBe(
            "3 photos weren't added: Immich hasn't made its preview yet; Immich doesn't have it"
        )
    })

    it('says photo for one', () => {
        expect(notAddedMessage([{ asset_id: 'a', reason: 'boom' }])).toBe(
            "1 photo wasn't added: boom"
        )
    })
})
