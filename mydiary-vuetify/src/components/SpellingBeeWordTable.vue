<template>
    <div>
        <div class="d-flex flex-wrap align-center ga-4 mb-4">
            <v-text-field
                v-model="search"
                class="flex-grow-1 search-field"
                label="Search words"
                prepend-inner-icon="mdi-magnify"
                hide-details
                single-line
                clearable
            ></v-text-field>
            <v-btn-toggle v-model="minMisses" mandatory density="comfortable" divided>
                <v-btn :value="1">All</v-btn>
                <v-btn :value="2">Missed 2+</v-btn>
                <v-btn :value="3">Missed 3+</v-btn>
            </v-btn-toggle>
            <!-- narrows the table to one day's words, e.g. a batch filed under
                 the wrong date, so they can be selected all at once -->
            <v-select
                v-model="missedOn"
                class="date-field"
                :items="dateOptions"
                label="Missed on"
                prepend-inner-icon="mdi-calendar"
                hide-details
                single-line
                clearable
            ></v-select>
        </div>

        <div v-if="selected.length" class="d-flex align-center ga-4 mb-2">
            <span class="text-body-2">
                {{ selected.length }}
                {{ selected.length === 1 ? 'word' : 'words' }} selected
            </span>
            <v-btn variant="text" size="small" @click="selected = []">
                Clear
            </v-btn>
            <v-btn
                color="error"
                variant="tonal"
                size="small"
                prepend-icon="mdi-delete"
                @click="startBulkRemove"
            >
                Remove selected
            </v-btn>
        </div>

        <v-data-table
            :items="filtered"
            :headers="displayCols"
            :items-per-page="25"
            :search="search"
            :sort-by="[{ key: 'times_missed', order: 'desc' }]"
            v-model="selected"
            item-value="word"
            show-select
            select-strategy="all"
        >
            <template #item="{ item, internalItem, isSelected, toggleSelect }">
                <tr>
                    <td>
                        <v-checkbox-btn
                            :model-value="isSelected(internalItem)"
                            :aria-label="`Select ${item.word}`"
                            @update:model-value="toggleSelect(internalItem)"
                        ></v-checkbox-btn>
                    </td>
                    <td>
                        <span class="font-weight-medium">{{ item.word }}</span>
                        <v-chip
                            v-if="item.is_pangram"
                            class="ml-2"
                            size="x-small"
                            color="secondary"
                            prepend-icon="mdi-star-four-points"
                        >
                            Pangram
                        </v-chip>
                    </td>
                    <td>
                        <v-chip size="small" :color="missColor(item.times_missed)">
                            {{ item.times_missed }}
                        </v-chip>
                    </td>
                    <td>{{ formatDate(item.first_missed) }}</td>
                    <td>{{ formatDate(item.last_missed) }}</td>
                    <td>
                        <div v-if="item.definition" class="text-body-2 py-2">
                            <span
                                v-if="item.part_of_speech"
                                class="text-medium-emphasis font-italic"
                            >
                                {{ item.part_of_speech }} —
                            </span>
                            {{ item.definition }}
                        </div>
                        <span
                            v-else-if="notFound.has(item.word)"
                            class="text-disabled text-body-2"
                        >
                            No definition found
                        </span>
                        <v-btn
                            v-else
                            size="small"
                            variant="text"
                            prepend-icon="mdi-book-open-variant"
                            :loading="pending.has(item.word)"
                            @click="lookUp(item)"
                        >
                            Look up
                        </v-btn>
                    </td>
                    <td class="text-right">
                        <v-btn
                            icon="mdi-close"
                            size="small"
                            variant="text"
                            density="comfortable"
                            :aria-label="`Remove ${item.word}`"
                            @click="startRemove(item)"
                        ></v-btn>
                    </td>
                </tr>
            </template>

            <template #no-data>
                <div class="py-8 text-center text-medium-emphasis">
                    No words yet — add the ones you missed above.
                </div>
            </template>
        </v-data-table>

        <!-- a word missed on several days needs to say WHICH day to forget -->
        <v-dialog v-model="removeDialog" max-width="460">
            <v-card v-if="removing">
                <v-card-title>Remove {{ removing.word }}?</v-card-title>

                <!-- one occurrence is unambiguous, so just confirm it -->
                <v-card-text v-if="removing.times_missed === 1">
                    <p class="text-body-2 text-medium-emphasis">
                        Missed on {{ formatDate(removing.misses[0].puzzle_date) }}.
                        This takes it off your list.
                    </p>
                </v-card-text>

                <!-- several means the word has a history: ask which day to forget -->
                <v-card-text v-else>
                    <p class="text-body-2 text-medium-emphasis mb-4">
                        You missed this on {{ removing.times_missed }} days. Pick the
                        ones to forget.
                    </p>
                    <v-checkbox
                        v-for="miss in removing.misses"
                        :key="miss.id"
                        v-model="selectedIds"
                        :value="miss.id"
                        :label="formatDate(miss.puzzle_date)"
                        density="compact"
                        hide-details
                    ></v-checkbox>
                </v-card-text>

                <v-card-actions>
                    <v-btn
                        v-if="removing.times_missed > 1"
                        variant="text"
                        @click="selectedIds = allIds"
                    >
                        Select all
                    </v-btn>
                    <v-spacer></v-spacer>
                    <v-btn variant="text" @click="removeDialog = false">Cancel</v-btn>
                    <v-btn
                        color="error"
                        variant="elevated"
                        :disabled="!selectedIds.length"
                        :loading="deleting"
                        @click="confirmRemove"
                    >
                        {{ removeLabel }}
                    </v-btn>
                </v-card-actions>
            </v-card>
        </v-dialog>

        <!-- selected words can carry other days' misses too, so the removal
             is chosen by day; only the filtered day starts ticked -->
        <v-dialog v-model="bulkDialog" max-width="520">
            <v-card>
                <v-card-title>
                    Remove {{ selected.length }}
                    {{ selected.length === 1 ? 'word' : 'words' }}?
                </v-card-title>
                <v-card-text>
                    <p class="text-body-2 text-medium-emphasis mb-4">
                        Pick the days to remove them from. A word's misses on
                        days you leave unticked stay on your list.
                    </p>
                    <v-checkbox
                        v-for="group in bulkGroups"
                        :key="group.date"
                        v-model="bulkDates"
                        :value="group.date"
                        density="compact"
                        hide-details
                    >
                        <template #label>
                            <div>
                                <div>
                                    {{ formatDate(group.date) }} ·
                                    {{ group.words.length }}
                                    {{ group.words.length === 1 ? 'word' : 'words' }}
                                </div>
                                <div class="text-caption text-medium-emphasis">
                                    {{ preview(group.words) }}
                                </div>
                            </div>
                        </template>
                    </v-checkbox>
                    <v-alert
                        v-if="bulkError"
                        class="mt-4"
                        type="error"
                        variant="tonal"
                        density="compact"
                    >
                        {{ bulkError }}
                    </v-alert>
                </v-card-text>
                <v-card-actions>
                    <v-btn
                        v-if="bulkGroups.length > 1"
                        variant="text"
                        @click="bulkDates = bulkGroups.map((g) => g.date)"
                    >
                        Select all
                    </v-btn>
                    <v-spacer></v-spacer>
                    <v-btn variant="text" @click="bulkDialog = false">Cancel</v-btn>
                    <v-btn
                        color="error"
                        variant="elevated"
                        :disabled="!bulkIds.length"
                        :loading="deleting"
                        @click="confirmBulkRemove"
                    >
                        {{ bulkIds.length ? `Remove ${bulkIds.length}` : 'Remove' }}
                    </v-btn>
                </v-card-actions>
            </v-card>
        </v-dialog>
    </div>
</template>

<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import Axios from 'axios'
Axios.defaults.baseURL = '/api'
import {
    SpellingBeeWordRead,
    deleteSpellingBeeMisses,
    fetchSpellingBeeDefinition,
} from '@/api'
import { errorText, formatDate } from '@/spellingBee'

const props = defineProps<{ words?: SpellingBeeWordRead[] }>()
const emit = defineEmits<{ removed: [] }>()

const search = ref('')
const minMisses = ref(1)
const pending = ref(new Set<string>())
// looked up and genuinely not in the dictionary -- don't offer to retry
const notFound = ref(new Set<string>())

const displayCols = ref([
    { key: 'word', title: 'Word' },
    { key: 'times_missed', title: 'Times missed' },
    { key: 'first_missed', title: 'First missed' },
    { key: 'last_missed', title: 'Last missed' },
    { key: 'definition', title: 'Meaning', sortable: false },
    { key: 'remove', title: '', sortable: false, width: 56 },
])

const removeDialog = ref(false)
const removing = ref<SpellingBeeWordRead>()
const selectedIds = ref<number[]>([])
const deleting = ref(false)

const allIds = computed(() => removing.value?.misses.map((m) => m.id) ?? [])

const removeLabel = computed(() => {
    if (removing.value?.times_missed === 1) return 'Remove'
    return selectedIds.value.length
        ? `Remove ${selectedIds.value.length}`
        : 'Remove'
})

/**
 * Always confirm -- a removal isn't undoable. A word missed once just needs a
 * yes; several means the word has a history, and forgetting the wrong day
 * would quietly corrupt the counts, so ask which.
 */
function startRemove(word: SpellingBeeWordRead) {
    removing.value = word
    // a single occurrence has nothing to choose between, so it's pre-selected
    selectedIds.value = word.times_missed === 1 ? [word.misses[0].id] : []
    removeDialog.value = true
}

async function confirmRemove() {
    deleting.value = true
    try {
        await deleteSpellingBeeMisses({ ids: selectedIds.value })
    } finally {
        deleting.value = false
    }
    removeDialog.value = false
    emit('removed')
}

// ISO date of the day the table is narrowed to, if any
const missedOn = ref<string | null>(null)

// every day with a miss on it, newest first, labelled with its word count
const dateOptions = computed(() => {
    const counts = new Map<string, number>()
    for (const word of props.words ?? []) {
        for (const miss of word.misses) {
            counts.set(miss.puzzle_date, (counts.get(miss.puzzle_date) ?? 0) + 1)
        }
    }
    return [...counts.keys()]
        .sort()
        .reverse()
        .map((date) => ({
            value: date,
            title: `${formatDate(date)} (${counts.get(date)})`,
        }))
})

const filtered = computed(() =>
    (props.words ?? []).filter(
        (w) =>
            w.times_missed >= minMisses.value &&
            (!missedOn.value ||
                w.misses.some((m) => m.puzzle_date === missedOn.value))
    )
)

// words, by item-value. cleared when the filters change, so nothing selected
// can sit out of sight while "Remove selected" acts on it.
const selected = ref<string[]>([])
watch([missedOn, minMisses], () => {
    selected.value = []
})

const bulkDialog = ref(false)
const bulkDates = ref<string[]>([])
const bulkError = ref('')

// the selected words' misses, grouped by the day they were missed on
const bulkGroups = computed(() => {
    const chosen = new Set(selected.value)
    const byDate = new Map<string, { id: number; word: string }[]>()
    for (const word of props.words ?? []) {
        if (!chosen.has(word.word)) continue
        for (const miss of word.misses) {
            const group = byDate.get(miss.puzzle_date) ?? []
            group.push({ id: miss.id, word: word.word })
            byDate.set(miss.puzzle_date, group)
        }
    }
    return [...byDate.entries()]
        .sort(([a], [b]) => b.localeCompare(a))
        .map(([date, misses]) => ({
            date,
            ids: misses.map((m) => m.id),
            words: misses.map((m) => m.word).sort(),
        }))
})

const bulkIds = computed(() =>
    bulkGroups.value
        .filter((g) => bulkDates.value.includes(g.date))
        .flatMap((g) => g.ids)
)

function preview(words: string[]): string {
    const shown = words.slice(0, 8).join(', ')
    return words.length > 8 ? `${shown}, …` : shown
}

/**
 * Tick the filtered day if there is one. With no filter, tick every day only
 * when that can't reach past what was selected: each word missed just once.
 */
function startBulkRemove() {
    const groups = bulkGroups.value
    if (missedOn.value) {
        bulkDates.value = [missedOn.value]
    } else if (groups.reduce((n, g) => n + g.ids.length, 0) === selected.value.length) {
        bulkDates.value = groups.map((g) => g.date)
    } else {
        bulkDates.value = []
    }
    bulkError.value = ''
    bulkDialog.value = true
}

async function confirmBulkRemove() {
    deleting.value = true
    bulkError.value = ''
    try {
        await deleteSpellingBeeMisses({ ids: bulkIds.value })
    } catch (error) {
        // the backend removes all or none, so nothing changed
        bulkError.value = `Couldn't remove them: ${errorText(error)}`
        return
    } finally {
        deleting.value = false
    }
    bulkDialog.value = false
    selected.value = []
    emit('removed')
}

// a word you keep missing deserves to stand out more each time
function missColor(times: number) {
    if (times >= 5) return 'error'
    if (times >= 3) return 'warning'
    if (times >= 2) return 'primary'
    return undefined
}

async function lookUp(word: SpellingBeeWordRead) {
    pending.value = new Set(pending.value).add(word.word)
    const result = (await fetchSpellingBeeDefinition(word.word)).data
    if (result.definition) {
        word.definition = result.definition
        word.part_of_speech = result.part_of_speech
    } else {
        notFound.value = new Set(notFound.value).add(word.word)
    }
    const next = new Set(pending.value)
    next.delete(word.word)
    pending.value = next
}
</script>

<style scoped>
.search-field {
    min-width: 240px;
}

/* room for the longest label, "Sep 30, 2026 (22)" */
.date-field {
    min-width: 260px;
    max-width: 260px;
}

/* the words it searches are all uppercase, so the query looks like them */
:deep(.search-field input) {
    text-transform: uppercase;
}
</style>
