# Architecture

What the code doesn't make obvious: history, design rules, and UI conventions.
For what the app does, start with the [README](../README.md).

## Former data sources

Pocket and Google Photos were formerly data sources. The Google Photos
integration was removed in 2026-07 (it was never used by the frontend and
never persisted to the database; old diary notes may still contain image refs
from it, which the image sync preserves untouched — see
[image-workflow.md](image-workflow.md)). Pocket's service was shut down on
2025-07-08 and the API integration is deprecated. Existing Pocket articles
remain in the database (read/update API routes and the frontend Pocket view
still work), but no new data is fetched, and diary entries for days after the
latest Pocket item in the database omit the Pocket articles section (see
`get_pocket_section_cutoff` in `pocket_connector.py`).

## Backend (`backend/mydiary/`)

Modules are named for what they do: one `*_connector.py` per external service, with `api.py` holding every route and the APScheduler jobs. `owntracks_track.py`, `spelling_bee.py`, `hashtags.py` and `song_practice.py` are pure functions with no I/O; keep them that way.

The diary entry format is a Markdown document with named sections (words, images, Google Calendar events, Spotify tracks and, on days with practice, a Practice section; older entries also have a Pocket articles section). `MyDiaryDay.init_markdown()` generates the template; Joplin stores the actual notes.

The image workflow (Nextcloud photos ↔ Joplin notes, manual uploads, thumbnail caching) is documented in [image-workflow.md](image-workflow.md).

The location workflow (OwnTracks recorder → database → smoothed track → rendered map → Joplin note) is documented in [location-workflow.md](location-workflow.md).

The tag system (`#slug` / `#namespace:slug` hashtags, the registry, sync, routes, UI) is documented in [tags.md](tags.md).

The song-practice workflow (per-instrument ChordPro sheets, the fading practice sheet, the after-run check, the Practice diary section) is documented in [song-practice.md](song-practice.md).

Filling a PerformSong's name and artist from Spotify (lookup by pasted ID, the "Find on Spotify" search, and storing the Reference Recording's track row on save) is documented in [performsong-spotify.md](performsong-spotify.md).

The Spotify login, which expires and has to be renewed, is documented in [spotify-login.md](spotify-login.md).

### Diary Days and Source Syncs

The terms Source and Source Sync are defined in [CONTEXT.md](../CONTEXT.md). Building a Diary Day and syncing its Sources are separate steps:

- `MyDiaryDay.from_dt(dt, session)` reads the day from the database only. It makes no network call and writes nothing, so the new-note preview and the template tests run offline.
- `sync_sources(session, dt)` in `source_sync.py` runs a Source Sync of every Source and returns a `SourceSyncReport`. Each Source is built and run on its own: one that fails (an expired token, an unreachable recorder) is logged, rolled back and reported, and the others still run. It commits or rolls back the session it is given, so call it with nothing pending. Most Sources sync what they have recently, so an old day gains nothing from them; Google Calendar syncs the requested day (see the `sync_sources` docstring).

Who runs a Source Sync of every Source:

- The create dialog in `MyDiaryDay.vue` calls `POST /day/{dt}/sync_sources`, shows each failed Source as a warning, then loads `GET /day/{dt}/new_note_preview`. Create (`POST /joplin/init_note/{dt}`) builds the note from the database as the preview showed it and syncs nothing.
- `POST /joplin/update_note/{dt}` and the `joplin_*` scripts in `backend/scripts/` sync first, then read, then Refresh or create. They stop (502 in the route) when Google Calendar failed, since the calendar section is written from what it saved (`SourceSyncReport.require`). Any other Source's failure is only logged.
- Outside these, Spotify and OwnTracks also sync on their own: hourly through the scheduler jobs added in `lifespan` in `api.py`, and on demand through their own routes. Google Calendar syncs only through `sync_sources` and the Refresh's apply route (below).

Google Calendar events (`GoogleCalendarEvent`, synced in `googlecalendar_connector.py`):

- Rows store naive wall-clock times in each event's own zone (`start_timezone`, `end_timezone`). All-day events carry no marker: they are stored as UTC midnight, shown in whatever zone the process ran in. `events_for_day` therefore queries a padded window and filters in Python. A timed event belongs to a day if it overlaps the day in the day's zone. A row whose start and end are both UTC midnight counts as all-day, and belongs to the days its UTC dates cover. All-day events sort at the start of the day, as Google orders them.
- `status` mirrors Google's (`confirmed`, `tentative`, `cancelled`). Cancelled events are marked and kept, and never appear in a note.
- `save_calendar_day` is the Google Calendar Source Sync. `get_day` lists the day with `showDeleted=true`. Any row the database had on the day that the listing left out is fetched by id: if it moved, its row takes the new times; if it was cancelled or deleted, its row is marked cancelled. All lookups happen before the first write. The Refresh's apply route saves through the same function.
- `GoogleCalendarEvent.init_on_load` turns the stored times into pendulum datetimes with `set_committed_value`. A plain assignment would mark every row it loads as changed, and the session's next commit would write them all back.
- Test fakes build fresh events (`fresh` in `tests/test_gcal_refresh.py`): `model_copy()` shares the original's SQLAlchemy state, and saving the copy expires the original.

### Diary Notes and Joplin

The terms used here (Diary Note, Note Mirror, Written, App-owned and Frozen Sections) are defined in [CONTEXT.md](../CONTEXT.md). Who may write which section is recorded in [ADR 0002](adr/0002-diary-note-sections-have-one-owner.md).

`diary_note.py` owns the Diary Note. It holds the section registry (`SECTIONS`, in note order, each with its owner) and the `![](:/id)` resource-ref syntax (`resource_ref`, `resource_ids_in`, `readable_body`). It finds notes by date, or by id through `DiaryNote.get`, which refuses a note that isn't the one finding by date would return (see [worktrees.md](worktrees.md) for why). It creates notes (`DiaryNote.create`) and does every later write (`DiaryNote.edit()`). It also refreshes the Note Mirror (`refresh_note_mirror`), which the hourly sync, `GET /joplin/get_note/{id}` and every write share. Code that wants to change a note goes through `edit()`:

```python
with diary_note.edit(session) as edit:
    rid = edit.add_resource(png_bytes, title="map", ext="png")
    edit.set_section("Location", content)   # App-owned Sections only
    session.merge(OwnTracksDayMap(...))     # the caller's own rows
```

On leaving the block, `edit()` re-reads the note and applies the staged sections to that fresh copy, so text typed in Joplin meanwhile survives. It PUTs only if the body changed, then re-reads to verify the write. Joplin's API has no conditional write, and the Joplin app's autosave can write back a stale copy of a note it has open. A section that didn't stick is rewritten once; if it still doesn't stick, the edit raises `NoteClobbered`. The mirror is refreshed from the last read and committed in the same transaction as the caller's rows. On any failure the session is rolled back.

Nothing in the app deletes a Joplin resource, including ones an edit uploaded and ones a note stops using, and `JoplinPort` has no method for it. Joplin's sync loses a resource that is deleted and then created again with the same id before the next sync, and resource ids are the md5 of the bytes, so a photo removed and added back would vanish. Adding the same bytes again reuses the resource that is still there. Unused resources are left to the Joplin desktop app's orphan cleanup. See [ADR 0003](adr/0003-mydiary-never-deletes-joplin-resources.md).

The verifying re-read only sees a clobber that lands before it. When the app's autosave arrives later (seen on 2026-09-26 with the note open and being typed in), Joplin keeps both versions. The app's copy goes back on the note, with the app's older `updated_time`, and the edit's write is set aside as a conflict note (`is_conflict`) with the same title in the same folder. The edit has already reported success by then. Any resource the app's copy shows (an older map, say) still exists. Running the same sync again (the map button, say) puts the section back onto the note, and the diarist deletes or merges the conflict note in the Joplin app.

Things to know when calling it:

- One edit per note at a time, through an in-process lock. Routes that edit or create a note are plain `def`s, so a wait on the lock happens in the threadpool. That includes `POST /images/upload/{note_id}`, so it reads its uploads with `UploadFile.file.read()`.
- Autoflush is off inside the block, so rows added there reach SQLite only after Joplin has been written, and SQLite's write lock isn't held through the Joplin requests (which have no timeout). Commit your own pending writes before entering; a failed edit rolls back the whole session.
- The Words check protects the words when the database holds the only copy. A refresh raises `WordsConflict` when the stored words don't match the Words of the note last mirrored, or when the note's Words section has gone empty while the database still has words. `edit()` runs the check on entering and again before writing. The hourly sync logs a conflict and skips that note.
- A refresh (`MyDiaryDay._refresh`, behind `update_joplin_note` and `init_or_update_joplin_note`) skips Spotify tracks when the new content would drop a play or an embedded resource the note has, and logs a warning. See ADR 0002. `POST /joplin/init_note/{dt}` and `POST /joplin/update_note/{dt}` default to `tz=infer`, which resolves the day in the diary's timezone from `TimeZoneChange`. The container itself runs on UTC.
- Lookups by date and the year listing skip conflict notes, so a day with one still has one Diary Note. The hourly sync fetches a note whose `updated_time` differs from the mirror's in either direction, which catches the older timestamp a collision leaves behind.
- Write routes answer `NoteClobbered` and `WordsConflict` with 409 (app-wide handlers in `api.py`). `GET /joplin/get_note/{id}` logs a failed mirror refresh and returns the note anyway.

The day page's "Refresh calendar events" button refreshes the Google Calendar events section on its own, behind a Refresh Preview (`gcal_refresh.py`, `GcalRefreshDialog.vue`). `GET /joplin/gcal_refresh_preview/{dt}` renders the day's events with the note template's markdown (`google_calendar_events_markdown` in `mydiary_day.py`) and diffs the result line by line against the note's section. It writes nothing to the note or the database (building the Google client may still save a refreshed OAuth token). `POST /joplin/gcal_refresh/{dt}` takes back the preview's `before` and `after` and writes `after` exactly. If Google now renders something else, or the note's section no longer matches `before`, it answers 409 and writes nothing. Once the note is written, applying runs Google Calendar's Source Sync for the day (`save_calendar_day`), which also marks cancelled events. Neither route syncs Spotify or OwnTracks; `POST /joplin/update_note/{dt}` syncs every Source before its Refresh. The statuses the dialog explains to the diarist are listed in `_GCAL_REFRESH_ERRORS` in `api.py`.

`joplin_port.py` defines `JoplinPort`, the narrow set of Joplin calls the app makes: notes, resources, tags and year folders. `HttpJoplin` implements it by wrapping `MyDiaryJoplin` (`joplin_connector.py`), whose methods mostly return raw `requests.Response` objects. The adapter turns those into plain values and any failed request into `JoplinError`. A missing note is `None` at the port. Only the `GET /joplin/get_note_id/{dt}` route turns that into the `"does_not_exist"` string the frontend reads. Routes get a port from the `get_joplin_port` dependency, and the hourly sync opens one with `open_joplin_port()`.

The API at the other end is a headless Joplin client running on the host, which syncs the same notes as the desktop app and the phone. [env-vars.md](env-vars.md#joplin_base_url-and-joplin_auth_token) covers the URL, the token and falling back to the desktop app. The headless client doesn't do everything the desktop app does: edits made through it get no entry in Joplin's note history until a desktop edit, and it runs no orphan-resource cleanup. The desktop app still does that cleanup, and [ADR 0003](adr/0003-mydiary-never-deletes-joplin-resources.md) relies on it.

Tests use `tests/in_memory_joplin.py::InMemoryJoplin`. It implements the whole port without subclassing the HTTP client, so a method it lacks raises `AttributeError`. It can simulate the Joplin app's autosave (`clobber_next_update`) and a failed PUT (`fail_next_update`). `tests/test_joplin_port.py` runs the same contract against the real Joplin when given `-m external_api`. It writes to a `2098` folder in the `mydiary_test` notebook (`JOPLIN_TEST_NOTEBOOK_ID` in `tests/conftest.py`) and deletes what it creates, including a temporary tag and some resources. Tags and resources in Joplin belong to the whole profile. An autouse fixture in `tests/conftest.py` (`_no_network_without_marker`) fails any test not marked `external_api` that opens a network connection.

`immich_port.py` defines `ImmichPort`, everything the app asks of Immich (the photo library that is replacing Nextcloud), and `HttpImmich`, its adapter over Immich's v3 REST API with one shared, thread-safe client. Assets come back as `PhotoAsset`, which deliberately drops every location field Immich returns; raw responses are never logged. Failures surface as `ImmichError` subclasses: `AssetNotFound`, `MediaNotReady` (a `preview` or `thumbnail` Immich hasn't generated yet, which can last hours behind a scan backlog) and `PermissionDenied` (what a worktree's read-only key gets on any write). Tests use `tests/fake_immich.py::FakeImmich`. `tests/test_immich_port.py` checks `HttpImmich` against a mock transport replaying Immich's response shapes, and against the real server with `-m external_api` and `IMMICH_LIVE` set (its docstring has the details).

`immich_remap.py` gives existing `MyDiaryImage` rows their `immich_asset_id` and `kind`, matching iPhone rows to the phone-archive library by path and uploading Upload originals. Run it with `scripts/remap_photos_to_immich.py` (`--dry-run` first); it's safe to re-run.

## Frontend (`mydiary-vuetify/src/`)

The Spelling Bee tracker records words missed in the NYT puzzle, entered by hand. Its one non-obvious idea: every word in a puzzle is built from the same seven letters and every word contains the centre letter, so a playable hive can be reconstructed from the words alone — recording the letters (`SpellingBeePuzzle`, optional, one row per date) only makes it exact. `spelling_bee.py` owns that derivation; `SpellingBeeHive.vue` is a dumb renderer. Word helpers are mirrored in `src/spellingBee.ts` so the entry form can validate a paste as it is typed.

`api.ts` is **auto-generated** from the FastAPI OpenAPI spec via [Orval](https://orval.dev/) — do not edit it by hand. See [dev-commands.md](dev-commands.md#api-client-codegen) for the regeneration command.

### UI conventions

The app was generated by `create-vuetify` and is being incrementally moved off the scaffold. When touching UI, prefer these shared pieces over per-view styling:

| Piece | Purpose |
|-------|---------|
| `plugins/vuetify.ts` | Theme colors **and** the global `defaults` block. Change component look here first — it applies everywhere with no component churn. |
| `components/PageShell.vue` | Page container plus the eyebrow/title/actions header. Every view should be wrapped in it. |
| `components/SectionHeader.vue` | Section label with a live count/meta. Use it for every section heading. |
| `styles/app.css` | The `.reading` column for text/controls, and the `.prose` class for rendered Markdown. |

- Wrap `v-html` Markdown output in `.prose`, render it with the shared `md` from `src/markdown.ts` (it links `#tags`), and put `v-router-links` on the container so those links stay in the SPA. Do **not** add `white-space: pre-wrap`/`pre` — markdown-it already emits block HTML, and it doubles the blank lines.
- The four time-of-day colors (`morning`/`afternoon`/`evening`/`night`) are registered theme colors. They originate in the backend's `map_render.py` and must stay in sync with it; `MapSection.vue` keeps local copies for the Leaflet legend.
- Label things for the user, not after the model or DB column: no component names as page titles, no raw `added_date`/`learned_date` as form labels or table headers, no record IDs in headings.
- Light theme only so far. Dark mode is blocked on three things: the Leaflet basemap is hardcoded to CARTO `light_all`, `v-calendar` ships its own CSS that ignores the Vuetify theme, and some components still use hardcoded `grey-*` utility classes.
- Don't nest a `v-row`/`v-col` grid inside a flex container — the column widths are a fraction of the row, not the flex parent, so children overflow and overlap. Use `d-flex` + `ga-*` for toolbars.
