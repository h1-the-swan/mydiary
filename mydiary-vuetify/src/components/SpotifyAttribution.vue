<template>
    <a
        :href="href"
        target="_blank"
        rel="noreferrer"
        class="d-inline-flex align-center ga-2 text-body-2 text-high-emphasis"
    >
        <!-- Spotify's minimum size for its icon is 21px -->
        <v-icon icon="mdi-spotify" size="24" />
        Listen on Spotify
    </a>
</template>

<script lang="ts" setup>
// Spotify asks for its mark and a link back wherever its artwork or track
// details are shown. The icon takes the text colour because the green one is
// only allowed on plain black or white.
import { computed } from 'vue'
const props = defineProps<{ trackId?: string; search?: string }>()
const href = computed(() =>
    props.trackId
        ? `https://open.spotify.com/track/${props.trackId}`
        : `https://open.spotify.com/search/${encodeURIComponent(props.search ?? '')}`
)
</script>
