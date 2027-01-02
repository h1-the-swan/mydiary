<template>
    <div>
        <v-row v-if="sending.length" density="compact" class="mb-1">
            <v-col
                v-for="tile in sending"
                :key="tile.key"
                class="d-flex child-flex"
                cols="4"
                sm="3"
                md="2"
            >
                <v-img
                    :src="tile.src"
                    class="sending-thumb rounded-lg"
                    :class="{ failed: tile.state === 'failed' }"
                    aspect-ratio="1"
                    cover
                    :alt="tile.name"
                >
                    <template #error>
                        <!-- e.g. HEIC, which browsers can't show -->
                        <div
                            class="d-flex align-center justify-center fill-height text-caption text-center pa-1 thumb-error"
                        >
                            {{ tile.name }}
                        </div>
                    </template>
                    <template v-if="tile.state === 'failed'">
                        <v-tooltip :text="tile.error" location="top">
                            <template #activator="{ props: tip }">
                                <v-icon
                                    v-bind="tip"
                                    class="thumb-state"
                                    icon="mdi-alert-circle"
                                    color="error"
                                    :aria-label="`Not stored: ${tile.error}`"
                                />
                            </template>
                        </v-tooltip>
                        <v-btn
                            class="thumb-dismiss"
                            icon="mdi-close"
                            size="x-small"
                            variant="elevated"
                            aria-label="Dismiss"
                            @click="dismiss(tile)"
                        />
                    </template>
                    <v-progress-linear
                        v-else
                        class="thumb-bar"
                        location="bottom"
                        :model-value="barFor(tile)"
                        color="primary"
                        height="6"
                        :aria-label="`Sending ${tile.name}`"
                    />
                </v-img>
            </v-col>
        </v-row>
        <photo-grid
            :items="items"
            badge="uploaded"
            :progress="photoJob.tiles.value"
            :running="photoJob.running.value"
            @toggle="(item) => $emit('toggle', item)"
            @retry="onRetry"
        />
        <p
            v-if="!items.length && !sending.length"
            class="text-medium-emphasis mt-2"
        >
            No uploaded images for this day.
        </p>
        <v-file-input
            v-model="pendingFiles"
            class="mt-4"
            label="Upload images"
            accept="image/*"
            multiple
            show-size
            prepend-icon="mdi-camera"
            :disabled="!noteExists || busy"
            :hint="noteExists ? '' : 'Initialize the note before uploading'"
            persistent-hint
        />
        <v-btn
            class="mt-2"
            block
            :loading="busy"
            :disabled="!noteExists || !pendingFiles.length"
            @click="onUpload"
        >
            Upload
        </v-btn>
        <v-alert
            v-if="uploadError"
            class="mt-2"
            type="error"
            closable
            @click:close="uploadError = ''"
        >
            {{ uploadError }}
        </v-alert>
    </div>
</template>

<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { storeUpload } from '@/api'
import { detailOf } from '@/util'
import {
    jobMessage,
    PhotoJobHandle,
    stageBar,
} from '@/composables/usePhotoJob'
import { IPhotoItem } from '@/composables/usePhotoSelection'
import PhotoGrid from '@/components/PhotoGrid.vue'

// how many files are sent at once
const CONCURRENCY = 3

interface ISendingTile {
    key: number
    file: File
    name: string
    src: string // a local object URL, until the stored photo replaces it
    sent: number // 0-1, from upload progress events
    // adding: stored in Immich and going into the note through a Photo
    // Job; stored: done, shown until the Uploads list has it
    state: 'queued' | 'sending' | 'adding' | 'stored' | 'failed'
    error: string
    assetId?: string
}

const props = defineProps<{
    dt: string
    joplinNoteId?: string
    items: IPhotoItem[]
    // the note's Photo Jobs, shared with the other tabs
    photoJob: PhotoJobHandle
}>()
const emit = defineEmits<{
    toggle: [item: IPhotoItem]
    retry: []
    // files were stored, whether or not they made it into the note
    uploaded: []
}>()

const pendingFiles = ref<File[]>([])
const sending = ref<ISendingTile[]>([])
const busy = ref(false)
const uploadError = ref('')
let nextKey = 0

const noteExists = computed<boolean>(() => {
    return !!props.joplinNoteId && props.joplinNoteId !== 'does_not_exist'
})

// sending fills the bar's first 40%; then the Photo Job's stages take over
function barFor(tile: ISendingTile): number {
    const sent = stageBar('sending', tile.sent) ?? 0
    const inJob = tile.assetId
        ? props.photoJob.tiles.value[tile.assetId]?.bar
        : undefined
    return Math.max(sent, inJob ?? 0)
}

// the page retries the job; what this tab said about it is out of date
function onRetry() {
    uploadError.value = ''
    emit('retry')
}

function dismiss(tile: ISendingTile) {
    URL.revokeObjectURL(tile.src)
    sending.value = sending.value.filter((t) => t.key !== tile.key)
}

async function send(tile: ISendingTile, dt: string) {
    const file = tile.file
    tile.state = 'sending'
    try {
        const row = (
            await storeUpload(
                { file, last_modified: file.lastModified },
                { dt },
                {
                    onUploadProgress: (e) => {
                        if (e.total) tile.sent = e.loaded / e.total
                    },
                }
            )
        ).data
        tile.sent = 1
        tile.assetId = row.immich_asset_id ?? undefined
        tile.state = 'adding'
    } catch (e: any) {
        tile.state = 'failed'
        tile.error = detailOf(e)
    }
}

async function onUpload() {
    const noteId = props.joplinNoteId
    const dt = props.dt
    if (!noteId || !pendingFiles.value.length) return
    const files = pendingFiles.value
    pendingFiles.value = []
    uploadError.value = ''
    busy.value = true
    // tiles left from an earlier batch's failures go
    sending.value.filter((t) => t.state === 'failed').forEach(dismiss)
    const batch = files.map((file) => {
        const tile: ISendingTile = {
            key: nextKey++,
            file,
            name: file.name,
            src: URL.createObjectURL(file),
            sent: 0,
            state: 'queued',
            error: '',
        }
        sending.value.push(tile)
        // the reactive proxy, so progress updates reach the template
        return sending.value[sending.value.length - 1]
    })

    try {
        let next = 0
        const worker = async () => {
            while (next < batch.length) {
                const i = next++
                await send(batch[i], dt)
            }
        }
        await Promise.all(
            Array.from({ length: Math.min(CONCURRENCY, batch.length) }, worker)
        )

        const errors: string[] = []
        const failed = batch.filter((t) => t.state === 'failed')
        if (failed.length) {
            const reasons = [...new Set(failed.map((t) => t.error))]
            errors.push(
                `${failed.length} of ${batch.length} not stored: ${reasons.join('; ')}`
            )
        }
        const stored = batch.filter((t) => t.state === 'adding')
        const assetIds = stored
            .map((t) => t.assetId)
            .filter((id): id is string => !!id)
        if (assetIds.length) {
            try {
                // after any job already running for the note
                // to the note the files were picked on, even if the day
                // has changed since
                const { job, started } = await props.photoJob.start(
                    { photos: assetIds, dt, keep_existing: true },
                    { note: noteId, waitIfBusy: true }
                )
                // those left out stay in Immich and in this tab, unselected
                const notAdded = started
                    ? jobMessage(job)
                    : 'not added to the note: other photo jobs kept it busy'
                if (notAdded) errors.push(`Stored, but ${notAdded}`)
            } catch (e: any) {
                // they stay in Immich and in this tab, unselected
                errors.push(
                    `Stored, but not added to the note: ${detailOf(e)}`
                )
            }
            stored.forEach((t) => (t.state = 'stored'))
            emit('uploaded')
        }
        uploadError.value = errors.join(' ')
    } finally {
        busy.value = false
    }
}

// stored tiles give way to the real ones when the Uploads list is refetched
// (an Upload first stored to another day isn't in this day's list)
watch(
    () => props.items,
    () => sending.value.filter((t) => t.state === 'stored').forEach(dismiss)
)
// another day's finished tiles go; ones still being sent stay
watch(
    () => props.dt,
    () =>
        sending.value
            .filter((t) => t.state === 'stored' || t.state === 'failed')
            .forEach(dismiss)
)

onBeforeUnmount(() => {
    sending.value.forEach((t) => URL.revokeObjectURL(t.src))
})
</script>

<style scoped>
.sending-thumb {
    opacity: 0.85;
}

.sending-thumb.failed {
    opacity: 0.5;
}

.thumb-bar {
    position: absolute;
    bottom: 0;
    left: 0;
    right: 0;
}

.thumb-state {
    position: absolute;
    top: 4px;
    left: 4px;
    border-radius: 50%;
    background: rgb(var(--v-theme-surface));
}

.thumb-dismiss {
    position: absolute;
    top: 4px;
    right: 4px;
}

.thumb-error {
    background: rgba(var(--v-theme-on-surface), 0.06);
    word-break: break-all;
}
</style>
