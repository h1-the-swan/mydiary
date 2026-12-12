<template>
    <v-row dense>
        <v-col
            v-for="item in items"
            :key="item.id"
            class="d-flex child-flex"
            cols="4"
            sm="3"
            md="2"
        >
            <!-- v-img lazy-loads via IntersectionObserver unless `eager` is set -->
            <v-img
                :src="item.src"
                class="photo-thumb rounded-lg"
                :class="{ selectedImg: item.selected }"
                aspect-ratio="1"
                cover
                role="button"
                tabindex="0"
                :aria-pressed="item.selected"
                @click="$emit('toggle', item)"
                @keydown.enter.prevent="$emit('toggle', item)"
                @keydown.space.prevent="$emit('toggle', item)"
            >
                <template #placeholder>
                    <div class="d-flex align-center justify-center fill-height">
                        <v-progress-circular indeterminate color="primary" />
                    </div>
                </template>
                <template #error>
                    <div
                        class="d-flex align-center justify-center fill-height thumb-error"
                    >
                        <v-icon icon="mdi-image-broken-variant" />
                    </div>
                </template>
                <v-chip
                    v-if="badge"
                    class="thumb-badge"
                    size="x-small"
                    variant="elevated"
                >
                    {{ badge }}
                </v-chip>
                <v-icon
                    v-if="item.selected"
                    class="thumb-check"
                    icon="mdi-check-circle"
                    color="primary"
                />
                <template v-if="overlays[item.id]">
                    <template v-if="overlays[item.id]?.state === 'failed'">
                        <v-tooltip
                            :text="overlays[item.id]?.reason || 'failed'"
                            location="top"
                        >
                            <template #activator="{ props: tip }">
                                <v-icon
                                    v-bind="tip"
                                    class="thumb-state"
                                    icon="mdi-alert-circle"
                                    color="error"
                                    :aria-label="`Not added: ${overlays[item.id]?.reason}`"
                                />
                            </template>
                        </v-tooltip>
                        <v-btn
                            class="thumb-retry"
                            size="x-small"
                            variant="elevated"
                            prepend-icon="mdi-refresh"
                            :disabled="running"
                            @click.stop="$emit('retry')"
                            @keydown.stop
                        >
                            Retry
                        </v-btn>
                    </template>
                    <v-icon
                        v-else
                        class="thumb-state"
                        size="small"
                        :icon="STAGE_ICON[overlays[item.id]!.state]"
                        :aria-label="overlays[item.id]?.state"
                    />
                    <v-progress-linear
                        class="thumb-bar"
                        location="bottom"
                        :model-value="overlays[item.id]?.bar"
                        :color="overlays[item.id]?.state === 'failed' ? 'error' : 'primary'"
                        height="6"
                        :aria-label="`Adding to the note: ${overlays[item.id]?.state}`"
                    />
                </template>
            </v-img>
        </v-col>
    </v-row>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { IPhotoItem } from '@/composables/usePhotoSelection'
import {
    overlayFor,
    PhotoStage,
    TileProgress,
} from '@/composables/usePhotoJob'

const props = defineProps<{
    items: IPhotoItem[]
    badge?: string
    // each photo's place in the note's Photo Job, by asset id
    progress?: Record<string, TileProgress>
    running?: boolean
}>()
defineEmits<{
    toggle: [item: IPhotoItem]
    retry: []
}>()

const STAGE_ICON: Record<PhotoStage, string> = {
    sending: 'mdi-upload',
    queued: 'mdi-clock-outline',
    fetching: 'mdi-download',
    shrinking: 'mdi-arrow-collapse',
    adding: 'mdi-note-plus-outline',
    ready: 'mdi-timer-sand',
    done: 'mdi-check',
    failed: 'mdi-alert-circle',
    removing: 'mdi-minus-circle-outline',
}

// what each tile shows over its photo, by asset id
const overlays = computed<Record<string, TileProgress | null>>(() =>
    Object.fromEntries(
        props.items.map((item) => [
            item.id,
            overlayFor(props.progress?.[item.id], !!props.running),
        ])
    )
)
</script>

<style scoped>
/* Unselected photos are dimmed, but only slightly — the positive signal for
   selection is the ring and the check, not the absence of transparency. */
.photo-thumb {
    cursor: pointer;
    opacity: 0.7;
    outline: 2px solid transparent;
    outline-offset: -2px;
    transition:
        opacity 150ms ease,
        outline-color 150ms ease;
}

.photo-thumb:hover,
.photo-thumb:focus-visible {
    opacity: 1;
}

.photo-thumb.selectedImg {
    opacity: 1;
    outline-color: rgb(var(--v-theme-primary));
}

.thumb-badge {
    position: absolute;
    top: 4px;
    left: 4px;
}

.thumb-check {
    position: absolute;
    top: 4px;
    right: 4px;
    border-radius: 50%;
    background: rgb(var(--v-theme-surface));
}

.thumb-error {
    background: rgba(var(--v-theme-on-surface), 0.06);
}

.thumb-bar {
    position: absolute;
    bottom: 0;
    left: 0;
    right: 0;
}

.thumb-state {
    position: absolute;
    bottom: 10px;
    left: 4px;
    border-radius: 50%;
    background: rgb(var(--v-theme-surface));
}

.thumb-retry {
    position: absolute;
    bottom: 10px;
    right: 4px;
}

@media (prefers-reduced-motion: reduce) {
    .photo-thumb {
        transition: none;
    }
}
</style>
