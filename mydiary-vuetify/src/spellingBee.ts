import Axios from 'axios'

/**
 * Word helpers for the Spelling Bee tracker, mirroring the backend's
 * spelling_bee.py so the entry form can validate a paste as it is typed
 * rather than waiting for a round trip.
 */

// the Bee never accepts words shorter than this
export const MIN_WORD_LEN = 4
// a hive is always seven letters: one centre, six outer
export const HIVE_SIZE = 7

export function normalizeWord(word: string): string {
    return (word || '').trim().toUpperCase().replace(/[^A-Z]/g, '')
}

/**
 * Split a pasted answer list into words, keeping the order they were typed.
 * The NYT list copies one word per line, but people also use spaces or commas.
 */
export function parseWords(blob: string): string[] {
    const seen = new Set<string>()
    const out: string[] = []
    for (const chunk of (blob || '').split(/[\s,;]+/)) {
        const word = normalizeWord(chunk)
        if (word && !seen.has(word)) {
            seen.add(word)
            out.push(word)
        }
    }
    return out
}

/**
 * A puzzle only has seven letters, so any valid word using seven distinct
 * ones is necessarily a pangram. Nothing to record -- just count.
 */
export function isPangram(word: string): boolean {
    return new Set(normalizeWord(word)).size === HIVE_SIZE
}

export function distinctLetters(words: string[]): Set<string> {
    return new Set(words.join('').split(''))
}

/**
 * A date as YYYY-MM-DD in the *local* calendar.
 *
 * Deliberately not toISOString(): the date picker hands back local midnight,
 * which converts to the previous day in UTC anywhere east of Greenwich.
 */
export function isoDate(d: Date): string {
    return d.toLocaleDateString('en-CA')
}

export function formatDate(value: string | Date | null | undefined): string {
    if (!value) return ''
    const d = typeof value === 'string' ? new Date(`${value}T00:00`) : value
    return d.toLocaleDateString(undefined, {
        year: 'numeric',
        month: 'short',
        day: 'numeric',
    })
}

/** Yesterday -- you enter a puzzle's answers the day after playing it. */
export function yesterday(): Date {
    const d = new Date()
    d.setDate(d.getDate() - 1)
    return d
}

/** The calendar day after `d`, at the same local time. */
export function nextDay(d: Date): Date {
    const next = new Date(d)
    next.setDate(next.getDate() + 1)
    return next
}

/** "Friday" and "October 2, 2026", for headings that name the day. */
export function weekdayAndDate(d: Date): { weekday: string; date: string } {
    return {
        weekday: d.toLocaleDateString(undefined, { weekday: 'long' }),
        date: d.toLocaleDateString(undefined, {
            year: 'numeric',
            month: 'long',
            day: 'numeric',
        }),
    }
}

// the miss scale runs from a pale amber to a deep red, in HSL
const MISS_SCALE = {
    from: { h: 45, s: 95, l: 78 },
    to: { h: 0, s: 75, l: 38 },
}

function hslToRgb(h: number, s: number, l: number): [number, number, number] {
    s /= 100
    l /= 100
    const k = (n: number) => (n + h / 30) % 12
    const a = s * Math.min(l, 1 - l)
    const f = (n: number) =>
        l - a * Math.max(-1, Math.min(k(n) - 3, Math.min(9 - k(n), 1)))
    return [f(0), f(8), f(4)]
}

function relativeLuminance([r, g, b]: [number, number, number]): number {
    const lin = (c: number) =>
        c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4
    return 0.2126 * lin(r) + 0.7152 * lin(g) + 0.0722 * lin(b)
}

/**
 * Fill and text colour for a word that has been missed `times` times before,
 * placed linearly between 1 and `max` (the most any word has been missed), so
 * the scale stretches as the history grows. Never-missed words get nothing.
 */
export function missColor(
    times: number,
    max: number
): { backgroundColor: string; color: string } | undefined {
    if (times < 1) return undefined
    const t = max <= 1 ? 1 : Math.min(1, (times - 1) / (max - 1))
    const { from, to } = MISS_SCALE
    const h = from.h + (to.h - from.h) * t
    const s = from.s + (to.s - from.s) * t
    const l = from.l + (to.l - from.l) * t
    // pick whichever of black or white text contrasts more with the fill
    const lum = relativeLuminance(hslToRgb(h, s, l))
    const color = (lum + 0.05) / 0.05 > 1.05 / (lum + 0.05) ? '#000' : '#fff'
    return { backgroundColor: `hsl(${h} ${s}% ${l}%)`, color }
}

/** The backend's own message for a failed request, if it sent one. */
export function errorText(error: unknown): string {
    if (Axios.isAxiosError(error)) {
        const detail = error.response?.data?.detail
        if (typeof detail === 'string') return detail
    }
    return error instanceof Error ? error.message : String(error)
}
