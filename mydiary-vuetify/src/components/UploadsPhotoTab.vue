<template>
    <div>
        <photo-grid
            :items="items"
            badge="uploaded"
            @toggle="(item) => $emit('toggle', item)"
        />
        <p v-if="!items.length" class="text-medium-emphasis mt-2">
            No uploaded images for this day.
        </p>
        <!-- uploading moves to Immich; until then it's switched off -->
        <v-file-input
            class="mt-4"
            label="Upload images"
            prepend-icon="mdi-camera"
            disabled
            hint="Uploading is coming back in the next build"
            persistent-hint
        />
        <v-btn class="mt-2" block disabled>Upload</v-btn>
    </div>
</template>

<script setup lang="ts">
import { IPhotoItem } from '@/composables/usePhotoSelection'
import PhotoGrid from '@/components/PhotoGrid.vue'

defineProps<{
    items: IPhotoItem[]
}>()
defineEmits<{
    toggle: [item: IPhotoItem]
}>()
</script>
