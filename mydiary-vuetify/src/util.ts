import { computed, ref, watch, watchEffect } from 'vue'
import { useRouter, useRoute } from 'vue-router'
import { isAxiosError } from 'axios'

export function useDiaryDate() {
    const route = useRoute()
    return computed(() => {
        const qd = route.query.dt
        if (!qd || qd === 'yesterday') {
            const dt = new Date()
            dt.setDate(dt.getDate() - 1)
            return dt
        } else if (qd === 'today') {
            return new Date()
        } else {
            return new Date(`${route.query.dt as string}T00:00`)
        }
    })
}

export function toDateStr(dt: Date): string {
    const year = dt.getFullYear()
    const month = String(dt.getMonth() + 1).padStart(2, '0')
    const day = String(dt.getDate()).padStart(2, '0')
    return `${year}-${month}-${day}`
}

// Inverse of toDateStr: 'YYYY-MM-DD' to local midnight. new Date('YYYY-MM-DD')
// parses as UTC midnight, which is the previous day west of UTC.
export function fromDateStr(s: string): Date {
    const [year, month, day] = s.split('-').map(Number)
    return new Date(year, month - 1, day)
}

// A photo `syncNoteImages` left out of the note, and why
export interface NotAddedPhoto {
    asset_id: string
    reason: string
}

// What to tell the diarist about the photos a sync left out; '' if none
export function notAddedMessage(failed: NotAddedPhoto[] | undefined): string {
    if (!failed?.length) return ''
    const reasons = [...new Set(failed.map((f) => f.reason))]
    const n = failed.length
    return `${n} ${n === 1 ? "photo wasn't" : "photos weren't"} added: ${reasons.join('; ')}`
}

// What to show for a failed API call: the route's `detail` when it sent one
export function detailOf(e: unknown): string {
    if (isAxiosError(e)) {
        const detail = e.response?.data?.detail
        if (typeof detail === 'string') return detail
        return e.message
    }
    return String(e)
}
