<template>
    <v-card border>
        <v-form @submit.prevent="onSave">
            <v-card-text>
                <div class="d-flex flex-column flex-sm-row ga-4 mb-4">
                    <v-date-input
                        v-model="puzzleDate"
                        class="flex-grow-0 date-field"
                        label="Puzzle date"
                        prepend-icon=""
                        prepend-inner-icon="$calendar"
                        hide-details
                        @update:model-value="focusWords"
                        @keydown.enter.prevent
                    ></v-date-input>
                    <!-- Enter here commits a typed date and moves on to the
                         words; without .prevent it would also submit the form -->
                </div>

                <!-- a date is one puzzle, so anything already there matters -->
                <v-alert
                    v-if="alreadyRecorded.length"
                    class="mb-4"
                    type="warning"
                    variant="tonal"
                    density="comfortable"
                >
                    This date already has {{ alreadyRecorded.length }}
                    {{ alreadyRecorded.length === 1 ? 'word' : 'words' }} recorded.
                    Anything you add has to be from the same puzzle.
                    <div class="text-body-2 mt-2">
                        {{ alreadyRecorded.join(', ') }}
                    </div>
                </v-alert>

                <v-textarea
                    ref="wordsField"
                    v-model="raw"
                    label="Missed words"
                    rows="4"
                    auto-grow
                    hint="Paste the answers you didn't get — one per line, or separated by spaces or commas"
                    persistent-hint
                ></v-textarea>

                <div v-if="parsed.length" class="mt-4">
                    <div class="d-flex flex-wrap ga-2 mb-3">
                        <!-- the remove icon is kept out of the Tab order, so Tab
                             goes straight from the words to the letters -->
                        <v-chip
                            v-for="word in parsed"
                            :key="word"
                            size="small"
                            :color="chipColor(word)"
                            :prepend-icon="
                                isPangram(word) ? 'mdi-star-four-points' : undefined
                            "
                        >
                            {{ word }}
                            <template #append>
                                <v-icon
                                    icon="$close"
                                    size="x-small"
                                    class="ms-1"
                                    tabindex="-1"
                                    :aria-label="`Remove ${word}`"
                                    @click="removeWord(word)"
                                ></v-icon>
                            </template>
                        </v-chip>
                    </div>

                    <div
                        class="text-body-2"
                        :class="
                            tooManyLetters ? 'text-warning' : 'text-medium-emphasis'
                        "
                    >
                        {{ summary }}
                    </div>
                    <div v-if="tooManyLetters" class="text-body-2 text-warning">
                        A Spelling Bee puzzle only has {{ HIVE_SIZE }} letters, so
                        something here is probably a typo or from another day.
                    </div>
                    <div v-if="alreadyRecorded.length" class="text-body-2 text-medium-emphasis">
                        {{ alreadyRecorded.length }} already recorded for this date.
                    </div>
                </div>

                <div class="mt-4">
                    <div class="d-flex flex-wrap align-center ga-4">
                        <v-text-field
                            v-model="letterInput"
                            class="letters-field"
                            label="Puzzle letters (optional)"
                            maxlength="7"
                            hide-details
                        ></v-text-field>
                        <!-- an <input> can't bold one character, so the
                             parsed letters are echoed back instead -->
                        <div v-if="puzzleLetters" class="letter-preview">
                            <span class="letter-preview__center">
                                {{ puzzleLetters[0] }}
                            </span>
                            <span
                                v-for="(letter, i) in puzzleLetters.slice(1)"
                                :key="`${letter}-${i}`"
                            >
                                {{ letter }}
                            </span>
                        </div>
                    </div>
                    <div class="text-body-2 text-medium-emphasis mt-2">
                        All seven, <strong>center letter first</strong>. Without
                        them the hive is worked out from your words, which is
                        usually right — recording them makes it exact.
                    </div>
                    <div v-if="letterError" class="text-body-2 text-warning mt-2">
                        {{ letterError }}
                    </div>
                </div>
            </v-card-text>

            <v-card-actions>
                <v-spacer></v-spacer>
                <v-btn
                    color="primary"
                    variant="elevated"
                    type="submit"
                    :disabled="!parsed.length || saving || !!letterError"
                    :loading="saving || checking"
                >
                    Add {{ parsed.length || '' }}
                    {{ parsed.length === 1 ? 'word' : 'words' }}
                </v-btn>
            </v-card-actions>
        </v-form>

        <v-dialog
            v-model="confirmDialog"
            max-width="600"
            @after-enter="focusConfirm"
            @after-leave="focusWords"
        >
            <v-card v-if="preview || previewError">
                <v-card-item>
                    <div class="text-label-large text-medium-emphasis">Adding to</div>
                    <div class="text-display-small">{{ heading.weekday }}</div>
                    <div class="text-title-large">{{ heading.date }}</div>
                </v-card-item>

                <v-card-text>
                    <v-date-input
                        v-model="puzzleDate"
                        class="date-field dialog-date-field mb-4"
                        label="Change date"
                        prepend-icon=""
                        prepend-inner-icon="$calendar"
                        density="compact"
                        hide-details
                    ></v-date-input>

                    <v-alert
                        v-if="previewError"
                        type="error"
                        variant="tonal"
                        class="mb-4"
                    >
                        Couldn't check these words for this date: {{ previewError }}
                    </v-alert>

                    <template v-if="preview">
                    <template v-if="preview.conflict">
                        <v-alert type="error" variant="tonal" class="mb-4">
                            <p
                                v-for="problem in preview.problems"
                                :key="problem"
                                class="text-body-2 mb-2"
                            >
                                {{ problem }}
                            </p>
                            <p class="text-body-2 mb-3">
                                One date is one puzzle. These look like
                                {{ preview.groups.length }} different puzzles:
                            </p>
                            <div
                                v-for="(group, i) in preview.groups"
                                :key="i"
                                class="mb-2"
                            >
                                <div class="text-label-large mb-1">
                                    {{ groupLabel(group) }}
                                </div>
                                <div class="text-body-2">{{ group.join(', ') }}</div>
                            </div>
                            <p class="text-body-2 mb-0">
                                Pick another date, or cancel and remove the words
                                that don't belong here.
                            </p>
                        </v-alert>
                    </template>

                    <div class="text-label-large text-medium-emphasis mb-1">
                        {{ preview.new_words.length }}
                        {{ preview.new_words.length === 1 ? 'word' : 'words' }}
                        to add
                    </div>
                    <div class="d-flex flex-wrap ga-2 mb-2">
                        <v-chip
                            v-for="word in preview.new_words"
                            :key="word"
                            size="small"
                            :variant="timesMissed(word) ? 'flat' : 'outlined'"
                            :style="missColor(timesMissed(word), preview.max_times_missed)"
                        >
                            {{ word }}
                            <span v-if="timesMissed(word)" class="ms-1 font-weight-bold">
                                ×{{ timesMissed(word) }}
                            </span>
                        </v-chip>
                        <span v-if="!preview.new_words.length" class="text-body-2">—</span>
                    </div>
                    <p
                        v-if="missedBefore"
                        class="text-body-2 text-medium-emphasis mb-3"
                    >
                        ×N is how many other dates you've missed the word on.
                    </p>

                    <template v-if="preview.duplicate_words.length">
                        <div class="text-label-large text-medium-emphasis mb-1">
                            Already recorded for this date, skipped
                        </div>
                        <p class="text-body-2 mb-3">
                            {{ preview.duplicate_words.join(', ') }}
                        </p>
                    </template>

                    <template v-if="preview.invalid_words.length">
                        <div class="text-label-large text-medium-emphasis mb-1">
                            Too short to count, skipped
                        </div>
                        <p class="text-body-2 mb-3">
                            {{ preview.invalid_words.join(', ') }}
                        </p>
                    </template>
                    </template>
                </v-card-text>

                <v-card-actions>
                    <v-spacer></v-spacer>
                    <v-btn variant="text" @click="confirmDialog = false">Cancel</v-btn>
                    <v-btn
                        ref="confirmButton"
                        color="primary"
                        variant="elevated"
                        :loading="saving || checking"
                        :disabled="!preview || preview.conflict || !preview.new_words.length"
                        @click="save"
                    >
                        Add {{ preview?.new_words.length ?? '' }}
                    </v-btn>
                </v-card-actions>
            </v-card>
        </v-dialog>

        <v-snackbar v-model="snackbar" :timeout="snackbarTimeout">
            {{ snackbarText }}
            <template #actions>
                <v-btn variant="text" @click="snackbar = false">Close</v-btn>
            </template>
        </v-snackbar>
    </v-card>
</template>

<script setup lang="ts">
import { computed, nextTick, onMounted, ref, watch } from 'vue'
import Axios from 'axios'
Axios.defaults.baseURL = '/api'
import {
    SpellingBeeAddPreview,
    createSpellingBeeMisses,
    previewSpellingBeeMisses,
    readSpellingBeeMissesList,
    upsertSpellingBeePuzzle,
} from '@/api'
import {
    HIVE_SIZE,
    MIN_WORD_LEN,
    distinctLetters,
    formatDate,
    isPangram,
    isoDate,
    missColor,
    nextDay,
    normalizeWord,
    parseWords,
    weekdayAndDate,
    yesterday,
} from '@/spellingBee'

const emit = defineEmits<{ saved: [] }>()

const puzzleDate = ref<Date>(yesterday())
const raw = ref('')
// all seven at once, center letter first
const letterInput = ref('')
const saving = ref(false)
const checking = ref(false)
// what the backend says this add would do, fetched before writing anything
const preview = ref<SpellingBeeAddPreview>()
const confirmDialog = ref(false)
const snackbar = ref(false)
const snackbarText = ref('')
// failures stay up until closed; a routine "Added 7" goes on its own
const snackbarTimeout = ref(4000)
// why the last preview failed, shown in the dialog in place of the word list
const previewError = ref('')
// what's already stored for the selected date, so the form can say so up front
const alreadyRecorded = ref<string[]>([])
const wordsField = ref<{ focus: () => void }>()
const confirmButton = ref<{ $el: HTMLElement }>()

const parsed = computed(() => parseWords(raw.value))
const tooShort = computed(() =>
    parsed.value.filter((w) => w.length < MIN_WORD_LEN)
)
const letters = computed(() => distinctLetters(parsed.value))
const tooManyLetters = computed(() => letters.value.size > HIVE_SIZE)
const pangrams = computed(() => parsed.value.filter(isPangram))

const summary = computed(() => {
    const parts = [
        `${parsed.value.length} ${parsed.value.length === 1 ? 'word' : 'words'}`,
        `${letters.value.size} distinct letters`,
    ]
    if (pangrams.value.length) {
        parts.push(
            `${pangrams.value.length} pangram${pangrams.value.length > 1 ? 's' : ''}`
        )
    }
    if (tooShort.value.length) {
        parts.push(`${tooShort.value.length} too short to count`)
    }
    return parts.join(' · ')
})

const puzzleLetters = computed(() => normalizeWord(letterInput.value))

const letterError = computed(() => {
    const value = puzzleLetters.value
    if (!value) return ''
    if (value.length !== HIVE_SIZE) {
        return `Give all ${HIVE_SIZE} letters, center letter first.`
    }
    if (new Set(value).size !== HIVE_SIZE) {
        return 'The seven letters must all be different.'
    }
    return ''
})

const lettersReady = computed(
    () => puzzleLetters.value.length === HIVE_SIZE && !letterError.value
)

const heading = computed(() => weekdayAndDate(puzzleDate.value))

function timesMissed(word: string): number {
    return preview.value?.missed_on_other_dates[word] ?? 0
}

const missedBefore = computed(() =>
    (preview.value?.new_words ?? []).some((w) => timesMissed(w) > 0)
)

/**
 * Back to the words, ready for the next puzzle. Waits a frame so a closing
 * date-picker menu or dialog has handed focus back before it's taken.
 */
function focusWords() {
    if (confirmDialog.value) return
    nextTick(() => requestAnimationFrame(() => wordsField.value?.focus()))
}
onMounted(focusWords)

function focusConfirm() {
    confirmButton.value?.$el.focus()
}

function chipColor(word: string) {
    if (word.length < MIN_WORD_LEN) return 'warning'
    if (alreadyRecorded.value.includes(word)) return undefined
    if (isPangram(word)) return 'secondary'
    return 'primary'
}

function removeWord(word: string) {
    raw.value = parsed.value.filter((w) => w !== word).join('\n')
}

async function loadExisting() {
    alreadyRecorded.value = await readSpellingBeeMissesList({
        puzzle_date: isoDate(puzzleDate.value),
    }).then((res) => res.data.map((m) => m.word))
}
watch(puzzleDate, loadExisting, { immediate: true })
// the dialog's date picker edits the same date, so its preview has to follow
watch(puzzleDate, () => {
    if (confirmDialog.value) loadPreview()
})

function groupLabel(group: string[]) {
    const letters = [...new Set(group.join(''))].sort().join('')
    const common = group
        .slice(1)
        .reduce(
            (acc, word) => acc.filter((c) => word.includes(c)),
            [...new Set(group[0])]
        )
    const centre = common.length ? ` · centre ${common.join('/')}` : ''
    return `${group.length} words · ${letters}${centre}`
}

// bumped per request, so a slow answer for a date no longer picked is dropped
let previewRequest = 0

function notify(text: string, failed = false) {
    snackbarText.value = text
    snackbarTimeout.value = failed ? -1 : 4000
    snackbar.value = true
}

function errorText(error: unknown): string {
    if (Axios.isAxiosError(error)) {
        const detail = error.response?.data?.detail
        if (typeof detail === 'string') return detail
    }
    return error instanceof Error ? error.message : String(error)
}

/**
 * Ask the backend what this add would do, without writing anything. On a
 * failure the old preview is dropped, since it belongs to whatever date was
 * checked before and would otherwise let a save through unchecked.
 */
async function loadPreview(): Promise<boolean> {
    const request = ++previewRequest
    checking.value = true
    previewError.value = ''
    try {
        const data = (
            await previewSpellingBeeMisses({
                puzzle_date: isoDate(puzzleDate.value),
                words: parsed.value,
                center_letter: lettersReady.value
                    ? puzzleLetters.value[0]
                    : undefined,
                outer_letters: lettersReady.value
                    ? puzzleLetters.value.slice(1)
                    : undefined,
            })
        ).data
        if (request === previewRequest) preview.value = data
        return true
    } catch (error) {
        if (request === previewRequest) {
            preview.value = undefined
            previewError.value = errorText(error)
        }
        return false
    } finally {
        if (request === previewRequest) checking.value = false
    }
}

/**
 * Every add goes through the confirmation dialog: it names the date, lists the
 * words with how often each was missed before, and refuses a set that can't
 * be one puzzle.
 */
async function onSave() {
    if (!parsed.value.length) return
    if (await loadPreview()) {
        confirmDialog.value = true
    } else {
        notify(`Couldn't check these words: ${previewError.value}`, true)
    }
}

async function save() {
    if (!preview.value || preview.value.conflict || checking.value) return
    saving.value = true
    const submitted = puzzleDate.value
    const dt = isoDate(submitted)

    let result
    try {
        result = (
            await createSpellingBeeMisses({
                puzzle_date: dt,
                words: parsed.value,
            })
        ).data
    } catch (error) {
        // nothing was written, so the dialog stays open to try again
        saving.value = false
        notify(`Couldn't add the words: ${errorText(error)}`, true)
        return
    }

    const added = result.created.length
    const bits = [
        `Added ${added} ${added === 1 ? 'word' : 'words'} for ${formatDate(submitted)}`,
    ]
    if (result.skipped.length) bits.push(`${result.skipped.length} already recorded`)
    if (result.invalid.length) bits.push(`${result.invalid.length} too short`)
    let failed = false

    // the first letter typed is the center one; the rest are the outer six
    if (lettersReady.value) {
        try {
            await upsertSpellingBeePuzzle(dt, {
                center_letter: puzzleLetters.value[0],
                outer_letters: puzzleLetters.value.slice(1),
            })
        } catch (error) {
            // the words are in, so carry on to the next day, but say so
            failed = true
            bits.push(
                `but the letters ${puzzleLetters.value} weren't saved: ${errorText(error)}`
            )
        }
    }
    notify(`${bits.join(' · ')}.`, failed)

    raw.value = ''
    letterInput.value = ''
    saving.value = false
    confirmDialog.value = false
    // on to the next puzzle; the dialog's after-leave puts focus on the words
    puzzleDate.value = nextDay(submitted)
    emit('saved')
}
</script>

<style scoped>
.date-field {
    min-width: 220px;
}

.dialog-date-field {
    max-width: 240px;
}

.letters-field {
    max-width: 220px;
}

/* words and letters are stored uppercase, so type them that way rather than
   quietly changing what you wrote when it saves. the date field is left
   alone. */
:deep(textarea),
:deep(.letters-field input) {
    text-transform: uppercase;
}

/* echoes back what was typed, so the center letter is visibly the first one */
.letter-preview {
    display: flex;
    gap: 0.5rem;
    font-size: 1.25rem;
    font-weight: 400;
    letter-spacing: 0.08em;
    color: rgba(var(--v-theme-on-surface), var(--v-medium-emphasis-opacity));
}

.letter-preview__center {
    font-weight: 800;
    color: rgb(var(--v-theme-primary));
}
</style>
