<template>
    <v-chip
        :color="chip.color"
        :variant="chip.color ? 'flat' : undefined"
        @click="open"
    >
        <v-icon v-if="chip.icon" :icon="chip.icon" start />
        {{ chip.text }}
    </v-chip>
    <v-dialog v-model="dialog" max-width="600">
        <v-card title="Sign in to Spotify">
            <v-form @submit.prevent="submit">
                <v-card-text>
                    <p class="mb-4">
                        Spotify ends a login 180 days after you sign in. Plays
                        aren't saved while you are signed out.
                    </p>
                    <p class="mb-4">
                        Open
                        <a :href="loginUrl" target="_blank" rel="noreferrer"
                            >Spotify's sign-in page</a
                        >
                        and approve, checking that it shows your own account.
                        Then copy the full address of the page you
                        land on and paste it here:
                    </p>
                    <v-text-field
                        v-model="redirectedUrl"
                        color="primary"
                        label="Address"
                        autocomplete="off"
                        :error-messages="error"
                    />
                </v-card-text>
                <v-card-actions>
                    <v-spacer />
                    <v-btn text="Cancel" @click="dialog = false" />
                    <v-btn
                        type="submit"
                        color="primary"
                        text="Sign in"
                        :loading="submitting"
                        :disabled="!redirectedUrl.trim()"
                    />
                </v-card-actions>
            </v-form>
        </v-card>
    </v-dialog>
</template>

<script lang="ts" setup>
import Axios from 'axios'
Axios.defaults.baseURL = '/api'
import {
    getSpotifyLoginStatus,
    getSpotifyLoginUrl,
    logInToSpotify,
    SpotifyLoginStatus,
} from '@/api'
import { computed, onMounted, ref } from 'vue'

const status = ref<SpotifyLoginStatus>()
const unavailable = ref(false)
const dialog = ref(false)
const loginUrl = ref('')
const redirectedUrl = ref('')
const error = ref('')
const submitting = ref(false)

const chip = computed(() => {
    if (unavailable.value) return { text: "Couldn't check the Spotify login" }
    if (!status.value) return { text: 'Checking the Spotify login...' }
    if (!status.value.signed_in)
        return {
            text: 'Not signed in to Spotify. Click to sign in.',
            color: 'red',
            icon: 'mdi-alert-circle',
        }
    if (!status.value.expires_at)
        return {
            text: 'Spotify login has no known expiry date. Click to sign in again.',
            color: 'warning',
            icon: 'mdi-alert',
        }
    const date = new Date(status.value.expires_at).toLocaleDateString()
    if (status.value.expires_soon)
        return {
            text: `Spotify login expires ${date}. Click to renew.`,
            color: 'warning',
            icon: 'mdi-alert',
        }
    return {
        text: `Spotify login, until ${date}`,
        color: 'green',
        icon: 'mdi-check-circle',
    }
})

async function check() {
    try {
        status.value = (await getSpotifyLoginStatus()).data
        unavailable.value = false
    } catch {
        unavailable.value = true
    }
}

async function open() {
    redirectedUrl.value = ''
    error.value = ''
    try {
        loginUrl.value = (await getSpotifyLoginUrl()).data
        dialog.value = true
    } catch {
        unavailable.value = true
    }
}

async function submit() {
    submitting.value = true
    error.value = ''
    try {
        status.value = (
            await logInToSpotify({ redirected_url: redirectedUrl.value })
        ).data
        unavailable.value = false
        dialog.value = false
    } catch (e) {
        const detail = Axios.isAxiosError(e) && e.response?.data?.detail
        error.value =
            typeof detail === 'string' ? detail : "Couldn't sign in to Spotify"
    } finally {
        submitting.value = false
    }
}

onMounted(check)
</script>
