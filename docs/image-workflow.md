# Image workflow

How photos get from Nextcloud (and manual uploads) into diary entries. Verified end-to-end on 2026-07-19.

## Overview

The diary day page (`/day?dt=YYYY-MM-DD`) shows a grid of that day's photos. Photos already included in the day's Joplin note render at full opacity; others at 50%. Clicking toggles selection; submitting syncs the selection to the note: each included image is shrunk, recorded in the database, uploaded to Joplin as a resource, and referenced in the note's `## Images` markdown section.

Data sources:

1. **iPhone photos synced to Nextcloud** (`H1phone_sync/{YYYY}/{MM}/` in Nextcloud) — discovered per-day automatically.
2. **Manual uploads** — arbitrary images uploaded from the browser; originals are stored in Nextcloud under `mydiary_uploads/{YYYY}/{MM}/` and associated with a diary date in the database.

(Google Photos was formerly a third source; the integration was removed — see [Deprecated: Google Photos](#deprecated-google-photos).)

## Day photo discovery (Nextcloud iPhone sync)

`MyDiaryNextcloud.get_filepaths_for_day` (`backend/mydiary/nextcloud_connector.py`):

- WebDAV `PROPFIND` on `{NEXTCLOUD_URL}/remote.php/dav/files/{user}/H1phone_sync/{year}/{month}/`
- Filters to `image/*` mimetypes, then parses a datetime out of each **filename** (capture time, then the 4-digit camera counter, e.g. `26-07-15 07-42-20 4222.jpg`) and keeps files matching the requested day. The counter lands in the fractional seconds (`4222` → `.422200`).
- Not every suffix is a 4-digit counter: `zed_` occurs, and images saved in a batch within one second arrive with 1–2 digit counters. Only the timestamp is required — short counters are zero-padded and any other suffix counts as `0000`. The listing covers the whole month, so a name that still can't be parsed is logged and skipped rather than failing every day in it.
- Returned paths are **percent-encoded** (taken from the WebDAV `href`), e.g. `H1phone_sync/2026/07/26-07-15%2007-42-20%204222.jpg`. This encoded string is the canonical identifier used everywhere: stored as `MyDiaryImage.nextcloud_path`, matched by the frontend, and passed to the thumbnail proxy.

Route: `GET /nextcloud/thumbnails/{dt}` (`nextcloudPhotosThumbnailUrls`) → list of these path strings.

## Thumbnails

Route: `GET /nextcloud/thumbnail_img?url={path}` proxies Nextcloud's preview endpoint (`/index.php/core/preview.png?file={path}&x=512&y=512&a=1`) with HTTP Basic auth, so the browser never needs Nextcloud credentials. The frontend builds `<img src="/api/nextcloud/thumbnail_img?url=...">` per photo.

Performance design (added in the 2026-07 overhaul):

- **Disk cache**: thumbnail bytes are cached under `{MYDIARY_CACHE_DIR or {rootdir}/.cache}/nextcloud_thumbnails/{sha256(path|WxH)}.img`. Photo filenames embed their capture timestamp, so cached files are treated as immutable — there is no invalidation; delete the directory to reset.
- **Async fetching**: cache misses are fetched with a shared `httpx.AsyncClient` (connection reuse, concurrent requests) instead of a blocking `requests.get` per thumbnail.
- **Browser caching**: responses carry `ETag` + `Cache-Control: private, max-age=31536000, immutable`; conditional requests get `304`.
- Non-200 upstream responses are never cached (Nextcloud can briefly 404/500 while generating a preview for a fresh file).

## Adding / syncing photos to the Joplin note

Route: `POST /images/sync_note/{note_id}` (`syncNoteImages`), body = the **full desired list** of `nextcloud_path`s. This performs a two-way sync of the note's `## Images` section (service: `sync_note_images` in `backend/mydiary/image_sync.py`). The write is one `DiaryNote.edit()` (see [architecture.md](architecture.md#diary-notes-and-joplin)), so the note is read, written and verified under that note's lock.

`sync_note_images` doesn't talk to Nextcloud itself. It takes a `PhotoSource` (`photo_source.py`), which resolves each photo id to its name, Capture Time, kind (iPhone or Upload) and a callable that fetches its bytes. The routes pass `NextcloudPhotoSource` (`nextcloud_connector.py`), whose ids are the `nextcloud_path`s: the kind comes from the top folder, and the name and Capture Time from the filename.

For each photo being **added**:

1. Full-resolution download from Nextcloud (WebDAV GET), through the photo source's fetch.
2. Shrink: `shrink_photo` → `reduce_size_recurse` (`core.py`) repeatedly thumbnails (EXIF-rotation-corrected) until ≤ 60000 bytes. It is a pure function returning the bytes and both hashes.
3. Upload to Joplin as a resource (`edit.add_resource`); the resource id is the md5 of the shrunk bytes. Because the id is content-derived, byte-identical images map to a single Joplin resource. An existing resource is reused instead of re-uploaded (Joplin rejects a duplicate id), and the images section dedupes repeated refs.
4. `MyDiaryImage` row: `hash` (md5 of shrunk bytes), `nextcloud_path`, `thumbnail_size`, `joplin_resource_id`, `created_at` (parsed from the filename when possible), `diary_date` (uploads only).
5. `![](:/{resource_id})` placed in the `## Images` section by Capture Time (`place_by_capture_time`): directly after the photo with the latest Capture Time before its own, or before the first iPhone Photo if none is earlier. Uploads and unknown refs aren't used as neighbours, and a new Upload goes at the end. Photos already in the section keep their order, so an order set by hand in Joplin survives. The order of the desired list doesn't matter; the iPhone photos tab lists the day's photos oldest first.

For each photo being **removed** (present in the note but not in the desired list):

- The markdown ref is removed. The Joplin resource stays in Joplin, so adding the photo back reuses it ([ADR 0003](adr/0003-mydiary-never-deletes-joplin-resources.md)).
- iPhone-sync rows (`H1phone_sync/…`): the `MyDiaryImage` row is **deleted** (with its link rows first), since it is derived data, recreated identically on re-add. A row another note also links is kept.
- Upload rows (`mydiary_uploads/…`): the row is **kept** with `joplin_resource_id` nulled, so the image still appears (deselected) in the uploads tab and can be re-added later.

Bookkeeping:

- **Unknown resource ids** — refs in the Images section with no matching `MyDiaryImage` row (e.g. images added by the removed Google Photos flow) — are preserved in place and never touched.
- `JoplinNoteImageLink` rows are part of the Note Mirror. Every mirror refresh (this sync's write, the hourly sync, opening the day) rebuilds them from the Images section's refs in order, with contiguous `sequence_num`, skipping unknown ids. So the links also follow photos reordered or removed by hand in Joplin.
- Failure: the DB is rolled back. Resources this sync uploaded stay in Joplin, and a retry reuses them. A write the Joplin app keeps overwriting fails with 409 (`NoteClobbered`).

Reading back: `GET /joplin/get_note_images/{note_id}` (`joplinNoteImages`) takes the resource ids from the note's Images section and joins them to `MyDiaryImage` rows by `joplin_resource_id` (unknown ids are skipped). The frontend marks a grid photo as "in the note" iff its path appears among the returned `nextcloud_path`s.

## Manual uploads

Route: `POST /images/upload/{note_id}?dt=YYYY-MM-DD` (`uploadImagesToNote`), multipart with one or more files.

Per file:

1. Original bytes are stored **unmodified** in Nextcloud at `mydiary_uploads/{YYYY}/{MM}/{original filename}` (percent-encoded path; filename collisions get `-1`, `-2`, … suffixes).
2. The image then goes through the same sync pipeline as iPhone photos (shrink → DB row → Joplin resource → markdown ref), arriving pre-selected in the note.
3. `MyDiaryImage.diary_date` records which diary day the upload belongs to (an upload's filename carries no date, and its file may not sit in a month folder matching the diary date).

`GET /images/uploads/{dt}` (`uploadedImagesForDay`) lists a day's uploaded images from the DB; the uploads tab uses it to rebuild the grid (with sync state) on page load.

Upload size limit: nginx `client_max_body_size` is set in `nginx-vue/nginx.conf` (default nginx limit is 1 MB, which would reject photo uploads).

## Frontend

`views/MyDiaryDay.vue` resolves the date and Joplin note id, then renders `components/PhotosSection.vue`, which owns:

- a `v-tabs` pair: **iPhone photos** (`NextcloudPhotoTab.vue`) and **Uploads** (`UploadsPhotoTab.vue`, badge-marked grid + file input);
- shared selection state via `composables/usePhotoSelection.ts` (per-photo `{path, src, selected, existing}`; a photo is dirty when `selected !== existing`);
- the grid itself, `components/PhotoGrid.vue`: lazy-loaded thumbnails with loading placeholders and error fallbacks; selected photos at full opacity, unselected at 50%;
- one Sync button that submits the union of both tabs' selections to `syncNoteImages`.

## iPhone Photos album (Shortcut)

The selection also flows back to the phone: an iOS Shortcut, run daily by a personal automation, collects the photos chosen for diary entries into a Photos album. iOS lets only on-device apps write the Photos library, so the phone pulls.

Route: `GET /images/iphone_captures?since=YYYY-MM-DD&offset=±HH:MM` (`iphoneCaptureTimes`), gated by the `X-API-Key` header (`MYDIARY_API_TOKEN`, see [env-vars.md](env-vars.md)). It returns the rows of kind `iphone` currently in a note, ordered by `created_at`, with `since` defaulting to 14 days ago. Uploads and Library Photos are left out, because they may not be in the phone's library at all. Each item has `capture_local`, `img_number` and `asset_id`.

- `capture_local` is **naive** wall-clock time to the second (`2026-07-15T18:33:23`), with no offset and no microseconds. That string is the contract with the Shortcut.
  - With `offset` (the phone's timezone name, like `Europe/Paris`, or its current UTC offset), it is the photo's capture instant, read from Immich, shown in that zone. Shortcuts renders `Date Created` in the phone's current timezone, so the two compare directly, including for photos taken in another timezone. If Immich no longer has the asset, the stored Capture Time is used.
  - Without `offset`, it is the stored Capture Time (`MyDiaryImage.created_at`), which only matches the phone for photos taken in its current timezone. The Shortcut should always send `offset`.
  - `offset` accepts an IANA zone name or a UTC offset (`+09:00`, `-0400`, `+05`, `Z`). Prefer the name: Shortcuts renders each photo with the DST rules of its own date, so a fixed offset is an hour off for photos from before a DST switch, which the rolling window still holds for two weeks after one. An unescaped `+` in a query string decodes to a space, so a leading space is read as `+`, and the Shortcut doesn't need to escape it. Anything else is a 422.
- `img_number` is the 4-digit camera counter from the original filename (`YY-MM-DD HH-MM-SS NNNN` or `IMG_NNNN`), or `null` when there isn't one.
- `asset_id` is the Immich asset id, for debugging.

### Sending `offset` from the Shortcut

The diarist makes this edit once on the phone. In the outline, one line is one action, `←` is the value picked in a slot, `·` is a setting on that action, and `⟨X⟩` means insert variable X as a token (put the cursor there, then pick it from the strip above the keyboard, or long-press → Select Variable). Don't type it. `#` lines are notes, not actions.

```
# add at the top of the Shortcut, before the URL is built
Format Date  · Date: Current Date · Date Format: Custom · Format String: VV
Set Variable  PhoneOffset ← Formatted Date

# in the existing URL (the Text or URL action that feeds Get Contents of URL),
# add the parameter to the end:
…/images/iphone_captures?since=…&offset=⟨PhoneOffset⟩
# (or ?offset=⟨PhoneOffset⟩ if the URL has no query string yet)
```

- `Current Date` is the variable offered in Format Date's Date slot. If the phone names it differently, pick whatever gives today's date and time.
- `VV` is the Unicode date pattern for the timezone name, e.g. `America/Chicago`. It hasn't been tried on the phone yet; stage 1 checks it. If it doesn't give a name with a `/`, use `xxx` instead, the offset with a colon (`-04:00`), and accept a few misses for two weeks after each DST switch.

Test it in stages:

1. After `Set Variable`, add a temporary `Quick Look · input: PhoneOffset` and run. Expect the phone's timezone name, like `America/Chicago` (or with `xxx`, its offset, like `-04:00`). Delete the Quick Look.
2. After `Get Contents of URL`, add a temporary `Quick Look · input: Contents of URL` and run. Expect the usual JSON list, now with `asset_id` in place of `nextcloud_path`. A 422 error means `offset` arrived malformed. Delete the Quick Look.
3. Forced miss: change `Format String` to `HH` and run once. The request should fail with a 422 (`not a UTC offset or timezone name`) instead of matching nothing. Set it back.
4. Travel check: after a trip, the photos taken away should be filed the next run, without a miss in the notification.

On the phone, for each timestamp the Shortcut searches for photos whose `Date Created` is that minute and that aren't in the album yet, confirms the exact second by formatting each candidate's date, and files the match into the album with `Save to Photos`. Photos already in the album are never passed to `Save to Photos` again, because it duplicates a photo that is already in the target album. A timestamp that was neither added nor found already in the album is reported as missed in the run notification. The rolling window means a day the phone missed is covered by the next run.

### Design rules

These come from the build (2026-08/09) and are easy to break by accident:

- **The phone has to pull.** Only on-device apps can write the Photos library (PhotoKit). There's no server-side API, no iCloud Photos sync to use as a channel, and the host is Windows/WSL, so the macOS route (`osxphotos`, AppleScript) doesn't exist. A Shortcut on a timed automation is the only mechanism. PhotoSync (WebDAV to album) was rejected because it re-imports copies, duplicating every diary photo in a local-only library.
- **Match in the phone's current timezone.** Shortcuts renders `Date Created` in the device's *current* timezone, while the Photos app shows the capture timezone; a travel photo can differ between the two, and that's expected. `MyDiaryImage.created_at` holds the Capture Time, which is wall-clock time in the capture timezone (Immich's `localDateTime`; rows from the Nextcloud era hold it once the remap's `refresh_capture_times` has run), so on its own it only matches photos taken in the phone's current timezone. That's why the Shortcut sends `offset` and the route converts the capture instant. Don't store `created_at` as UTC: the day page and the note-writing pipeline place photos by it.
- **The residual timezone risk is detected, not assumed away.** A photo whose capture instant Immich lacks falls back to the stored Capture Time, and a Shortcut run without `offset` matches only photos taken in the current timezone. Either shows up as a miss in the run notification.
- **Minute precision plus a check on the exact second.** `Find Photos` date filters only go down to the minute, and same-minute collisions affect about 18% of selected photos, so the Shortcut formats each candidate's date and compares the second.
- **Don't match on `orig_image_hash`.** Files reach Nextcloud as `.jpg` converted from HEIC, so the bytes differ from the on-device original.
- **Keep the Shortcut a thin dispatcher.** Shortcuts can't be version-controlled, diffed or tested. The endpoint returns identity (`capture_local`, `img_number`, `asset_id`), never instructions, and any future selection rule (other albums, favorites) belongs server-side, e.g. as a `target` field in the response.
- **Authentication is per-route.** `/images/iphone_captures` uses the `require_api_token` dependency rather than global middleware, because the app has no login flow yet and a global gate would lock the browser out of the whole UI. See [env-vars.md](env-vars.md).

## Database models (`backend/mydiary/models.py`)

- `MyDiaryImage` — one row per image included in (or, for uploads, associated with) a diary entry. Key fields: `nextcloud_path` (canonical identifier), `joplin_resource_id`, `hash`, `thumbnail_size`, `orig_image_hash` (no longer written; null on new rows, nothing reads it), `created_at`, `diary_date` (uploads).
- `JoplinNoteImageLink` — note ↔ image link with `sequence_num` ordering; PK `(joplin_note_id, mydiary_image_id, sequence_num)`.
- `JoplinNote.has_images` — convenience flag maintained on sync.

## Deprecated: Google Photos

The Google Photos integration (thumbnail listing + add-to-Joplin routes) was removed in 2026-07. It was never used by the frontend and never persisted to the database, so old notes may contain image refs with no `MyDiaryImage` row; the sync logic preserves such refs untouched. Refreshing a note (`MyDiaryDay.update_joplin_note`, the `joplinUpdateNote` route) doesn't touch the Images section, so it leaves those refs alone too.
