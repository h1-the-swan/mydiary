import { computed, ref } from 'vue'

export interface IPhotoItem {
    id: string // Immich asset id (canonical identifier)
    src: string
    selected: boolean
    existing: boolean // whether this image is currently in the joplin note
    isUpload: boolean
}

export function thumbnailSrc(assetId: string): string {
    return `/api/photos/${encodeURIComponent(assetId)}/thumbnail`
}

export function usePhotoSelection() {
    const items = ref<IPhotoItem[]>([])

    // note: only reads item.id here (never item.selected), so calling this
    // from a watchEffect will not re-trigger when the user toggles selection
    function applyExisting(existingIds: string[]) {
        items.value.forEach((item) => {
            const val = existingIds.includes(item.id)
            item.existing = val
            item.selected = val
        })
    }

    const selectedIds = computed<string[]>(() =>
        items.value.filter((item) => item.selected).map((item) => item.id)
    )
    const dirty = computed<boolean>(() =>
        items.value.some((item) => item.selected !== item.existing)
    )

    return { items, applyExisting, selectedIds, dirty }
}
