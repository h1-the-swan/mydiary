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
                    :progress="photoJob.tiles.value"
                    :running="syncing"
                    @toggle="(item) => (item.selected = !item.selected)"
                    @retry="onRetry"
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
                    :progress="photoJob.tiles.value"
                    :running="syncing"
                    @toggle="(item) => (item.selected = !item.selected)"
                    @retry="onRetry"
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
                    :photo-job="photoJob"
                    @toggle="(item) => (item.selected = !item.selected)"
                    @retry="onRetry"
                    @uploaded="onUploaded"
                />
            </v-window-item>
        </v-window>
        <v-btn
            class="mt-4"
            color="primary"
            :loading="syncing"
            :disabled="syncDisabled || syncing"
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
    PhotoJobRead,
    uploadedImagesForDay,
} from '@/api'
import {
    thumbnailSrc,
    usePhotoSelection,
} from '@/composables/usePhotoSelection'
import {
    JobOutcome,
    jobMessage,
    usePhotoJob,
} from '@/composables/usePhotoJob'
import PhotoGrid from '@/components/PhotoGrid.vue'
import { detailOf } from '@/util'
import SectionHeader from '@/components/SectionHeader.vue'
import UploadsPhotoTab from '@/components/UploadsPhotoTab.vue'
import { useAppStore } from '@/store/app'

const props = defineProps<{
    dt: string
    joplinNoteId?: string
}>()

const app = useAppStore()
const tab = ref('iphone')
const syncError = ref('')
const noteImages = ref<MyDiaryImageRead[]>([])

const iphone = usePhotoSelection()
const library = usePhotoSelection()
const uploads = usePhotoSelection()
const tabs = [iphone, library, uploads]

const noteExists = computed<boolean>(() => {
    return !!props.joplinNoteId && props.joplinNoteId !== 'does_not_exist'
})
// a job running when the page loads (from a reload, or another tab) is
// picked up, and its photos' progress shown
const photoJob = usePhotoJob(
    () => (noteExists.value ? props.joplinNoteId : undefined),
    (job) => afterJob(job)
)
const syncing = photoJob.running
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

// show how a job went, and the note as it now is
async function afterJob(job: PhotoJobRead) {
    // a job for a day left since still refreshes, but its message would be
    // about another day's photos
    if (job.note_id === props.joplinNoteId) syncError.value = jobMessage(job)
    app.calendarShouldUpdate = true
    await Promise.all([fetchNoteImages(), fetchUploads()])
}

async function runJob(begin: () => Promise<JobOutcome>) {
    syncError.value = ''
    try {
        const { job, started } = await begin()
        await afterJob(job)
        if (!started && job.note_id === props.joplinNoteId) {
            const theirs = syncError.value ? ` It ended: ${syncError.value}` : ''
            syncError.value = `Another photo job was running for this note, so your selection wasn't synced; try again.${theirs}`
        }
    } catch (e) {
        syncError.value = detailOf(e)
    }
}

function onSync() {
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
    // a job already running (from another tab, say) is shown instead
    return runJob(() => photoJob.start({ photos: desired, dt: props.dt }))
}

function onRetry() {
    return runJob(() => photoJob.retry())
}
</script>
