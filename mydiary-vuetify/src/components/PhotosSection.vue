<template>
    <section>
        <section-header label="Photos" :meta="photoCountLabel" />
        <v-tabs v-model="tab" density="compact">
            <v-tab value="iphone">iPhone photos</v-tab>
            <v-tab value="library">Library photos</v-tab>
            <v-tab value="uploads">Uploads</v-tab>
        </v-tabs>
        <v-window v-model="tab" class="mt-4">
            <v-window-item value="iphone">
                <photo-grid
                    :items="iphone.items.value"
                    @toggle="(item) => (item.selected = !item.selected)"
                />
                <p
                    v-if="!iphone.items.value.length"
                    class="text-medium-emphasis mt-2"
                >
                    No synced iPhone photos for this day.
                </p>
            </v-window-item>
            <v-window-item value="library">
                <photo-grid
                    :items="library.items.value"
                    @toggle="(item) => (item.selected = !item.selected)"
                />
                <p
                    v-if="!library.items.value.length"
                    class="text-medium-emphasis mt-2"
                >
                    No other photos in the library for this day.
                </p>
            </v-window-item>
            <v-window-item value="uploads">
                <uploads-photo-tab
                    :dt="dt"
                    :joplin-note-id="joplinNoteId"
                    :items="uploads.items.value"
                    @toggle="(item) => (item.selected = !item.selected)"
                    @uploaded="onUploaded"
                />
            </v-window-item>
        </v-window>
        <v-btn
            class="mt-4"
            color="primary"
            :loading="syncing"
            :disabled="syncDisabled"
            @click="onSync"
        >
            Sync selection to note
        </v-btn>
        <v-alert
            v-if="syncError"
            class="mt-2"
            type="error"
            closable
            @click:close="syncError = ''"
        >
            {{ syncError }}
        </v-alert>
    </section>
</template>

<script setup lang="ts">
import { computed, ref, watch, watchEffect } from 'vue'
import Axios from 'axios'
Axios.defaults.baseURL = '/api'
import {
    dayPhotos,
    PhotoKind,
    joplinNoteImages,
    MyDiaryImageRead,
    syncNoteImages,
    uploadedImagesForDay,
} from '@/api'
import {
    thumbnailSrc,
    usePhotoSelection,
} from '@/composables/usePhotoSelection'
import PhotoGrid from '@/components/PhotoGrid.vue'
import { NotAddedPhoto, notAddedMessage } from '@/util'
import SectionHeader from '@/components/SectionHeader.vue'
import UploadsPhotoTab from '@/components/UploadsPhotoTab.vue'
import { useAppStore } from '@/store/app'

const props = defineProps<{
    dt: string
    joplinNoteId?: string
}>()

const app = useAppStore()
const tab = ref('iphone')
const syncing = ref(false)
const syncError = ref('')
const noteImages = ref<MyDiaryImageRead[]>([])

const iphone = usePhotoSelection()
const library = usePhotoSelection()
const uploads = usePhotoSelection()
const tabs = [iphone, library, uploads]

const noteExists = computed<boolean>(() => {
    return !!props.joplinNoteId && props.joplinNoteId !== 'does_not_exist'
})
const syncDisabled = computed<boolean>(() => {
    return !noteExists.value || !tabs.some((t) => t.dirty.value)
})
const photoCountLabel = computed<string>(() => {
    const total = tabs.reduce((n, t) => n + t.items.value.length, 0)
    if (!total) return ''
    const selected = tabs.reduce((n, t) => n + t.selectedIds.value.length, 0)
    return selected ? `${total} · ${selected} selected` : `${total}`
})

async function fetchDayPhotos() {
    const photos = (await dayPhotos(props.dt)).data
    const ofKind = (kind: PhotoKind) =>
        photos
            .filter((photo) => photo.kind === kind)
            .map((photo) => ({
                id: photo.asset_id,
                src: thumbnailSrc(photo.asset_id),
                selected: false,
                existing: false,
                isUpload: false,
            }))
    iphone.items.value = ofKind(PhotoKind.iphone)
    library.items.value = ofKind(PhotoKind.library)
}
async function fetchUploads() {
    const rows = (await uploadedImagesForDay(props.dt)).data
    uploads.items.value = rows
        .filter((row) => !!row.immich_asset_id)
        .map((row) => ({
            id: row.immich_asset_id as string,
            src: thumbnailSrc(row.immich_asset_id as string),
            selected: false,
            existing: false,
            isUpload: true,
        }))
}
async function fetchNoteImages() {
    // assigned once, so a refresh doesn't pass through an empty note, which
    // would reset unsaved selections (see applyExisting)
    noteImages.value =
        noteExists.value && props.joplinNoteId
            ? (await joplinNoteImages(props.joplinNoteId)).data
            : []
}
watch(() => props.dt, fetchDayPhotos, { immediate: true })
watch(() => props.dt, fetchUploads, { immediate: true })
watch(() => props.joplinNoteId, fetchNoteImages, { immediate: true })

// mark grid items already present in the note (full opacity, pre-selected)
watchEffect(() => {
    const existingIds = noteImages.value
        .map((img) => img.immich_asset_id)
        .filter((id): id is string => !!id)
    tabs.forEach((t) => t.applyExisting(existingIds))
})

async function onUploaded() {
    app.calendarShouldUpdate = true
    await Promise.all([fetchNoteImages(), fetchUploads()])
}

async function onSync() {
    if (!props.joplinNoteId) return
    // full desired set: every tab's selections, plus any note images that
    // belong to no tab's universe (defensive: e.g. an upload row from
    // another day), which should be preserved
    const gridIds = new Set(
        tabs.flatMap((t) => t.items.value).map((item) => item.id)
    )
    const outOfGridIds = noteImages.value
        .map((img) => img.immich_asset_id)
        .filter((id): id is string => !!id && !gridIds.has(id))
    const desired = [
        ...tabs.flatMap((t) => t.selectedIds.value),
        ...outOfGridIds,
    ]
    syncing.value = true
    syncError.value = ''
    try {
        const r = await syncNoteImages(props.joplinNoteId, desired, {
            dt: props.dt,
        })
        syncError.value = notAddedMessage(r.data.failed as NotAddedPhoto[])
        app.calendarShouldUpdate = true
        await fetchNoteImages()
        await fetchUploads()
    } catch (e: any) {
        syncError.value =
            e?.response?.data?.detail || e?.message || 'sync failed'
    } finally {
        syncing.value = false
    }
}
</script>
