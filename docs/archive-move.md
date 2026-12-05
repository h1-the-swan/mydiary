# Moving the photo archive out of Nextcloud

This runbook covers two procedures carried out with the diarist: the
side-by-side phone run, which proves the Immich iOS app backs up every photo
before Nextcloud auto-upload is switched off, and the move of the phone
archive (`H1phone_sync`) and `mydiary_uploads` out of Nextcloud's data folder
into a plain folder that Immich's external library reads.

The move keeps every Immich asset id. Only the *host* source of Immich's
external-library bind mount changes; the container path stays
`/mnt/nextcloud-photos` (`ARCHIVE_CONTAINER_ROOT` in `immich_remap.py`), so each
asset's original path stays the same and Immich doesn't see new files.

## Placeholders

Machine paths never go in the repo. Fill these in on the move log
([archive-move-log-template.md](archive-move-log-template.md)), which lives in
the backup folder:

| Placeholder | What it is |
|---|---|
| `<ARCHIVE>` | the archive's current host folder, inside Nextcloud's data folder |
| `<NEW_ARCHIVE>` | the plain folder it moves to, on the same drive |
| `<UPLOADS>` | the `mydiary_uploads` host folder, inside Nextcloud's data folder |
| `<BACKUP>` | the backup folder for manifests, dumps, the archive copy and the move log |
| `<IMMICH_COMPOSE>` | the folder holding Immich's compose file and `.env` (outside this repo) |
| `<NEXTCLOUD_COMPOSE>` | the folder holding Nextcloud's compose file (outside this repo) |

Everything written during these procedures (manifests, comparison results with
filenames, dumps, logs) goes in `<BACKUP>`. Filenames in the archive carry
capture times, so none of it is committed. Tickets and notes get counts only.

## The tools

- `backend/scripts/archive_manifest.py` runs on the host, with only the
  standard library. `write FOLDER -o OUT.csv` records each file's relative
  path, size, sha256 and mtime. `diff A B` compares two folders or manifests,
  and exits non-zero if a file was added, is missing, or changed. It refuses to
  write a manifest inside a git checkout. Hashing the whole archive takes a
  long time; run it in a terminal that can stay open.
- `backend/scripts/compare_phone_backup.py` runs in the backend container. For
  a date range (default: the last seven days) it prints, per day, how many
  images Nextcloud's phone-upload folder holds and how many of them the Immich
  app hasn't uploaded, by the rule in `photo_dedupe.py`. `--names` lists the
  files behind each count. Its docstring explains every column.

## The side-by-side phone run

1. In the Immich iOS app, log in as **the account that owns the phone-archive
   library and mydiary's API keys**. An Immich key sees only its own account's
   assets, so uploads under any other account are invisible to mydiary and to
   the comparison. Back up the whole library, background backup on. Leave
   Nextcloud auto-upload as it is.
2. Weekly, or after a busy day:
   1. Before the move, scan Immich's phone-archive library (Administration →
      External Libraries → Scan). Its filesystem watch can lag behind files
      Nextcloud writes. The comparison matches a file the library hasn't
      indexed by its filename instead, and counts it as "not indexed", but the
      filename's time can be hours off, so the EXIF match is the better check.
      After the move, the folder Nextcloud recreates isn't in the library at
      all, and every file is matched by name.
   2. Run `docker compose exec backend python scripts/compare_phone_backup.py`.
   3. Record the counts, and only the counts. For anything missing, rerun
      with `--names`, find the photo on the phone, and note what kind it is
      (Live Photo, portrait, edited, screenshot, saved image) and why.
3. A Live Photo with Live switched off may arrive without its motion part. That
   isn't a failure: mydiary uses only stills, and the comparison only looks at
   stills.
4. Once a full week comes back with nothing missing, and the deployed build
   reads the day page's iPhone photos from Immich, switch off Nextcloud
   auto-upload on the phone and note the date. Before that deploy, the running
   app lists each day's iPhone photos from Nextcloud's upload folder, so
   switching it off early leaves new days without them.

## Before the move

"The new build" below means the mydiary build that reads photos from Immich by
asset id. "The old build" is the one before it, which reads them from
Nextcloud.

- Look in `<ARCHIVE>/H1phone_sync` (the folder nested inside the archive). It was
  empty when checked; if it still is, delete it. If it isn't, decide what it
  holds before going on.
- Don't move while Immich has a large thumbnail backlog (Administration →
  Jobs). The new build's day page needs `preview` renditions.
- Check free space: step 2 copies the whole archive into `<BACKUP>`.
- mydiary reads photos from Immich over HTTP and mounts neither the archive
  nor `<UPLOADS>`. If that changes, step 7 must also change the host source of
  mydiary's read-only archive mount, and the revert must change it back.

## The move

Log each step's time and result in the move log as you go.

1. **Manifest.**
   `python3 backend/scripts/archive_manifest.py write <ARCHIVE> -o <BACKUP>/manifest-archive-before.csv`,
   and the same for `<UPLOADS>` into `manifest-uploads-before.csv`.
2. **Verified backup copy.** Copy `<ARCHIVE>` to `<BACKUP>/archive-copy`
   keeping times (`cp -a` or `rsync -a`), then
   `archive_manifest.py diff <BACKUP>/manifest-archive-before.csv <BACKUP>/archive-copy`.
   It must pass. A file Nextcloud wrote after the manifest shows as added;
   rewrite the manifest and the copy until they agree.
3. **Database backups.**
   - Nextcloud: turn maintenance mode on
     (`docker compose exec -u www-data app php occ maintenance:mode --on` in
     `<NEXTCLOUD_COMPOSE>`), then dump its Postgres database
     (`docker compose exec db pg_dump -U <user> <database>`) into
     `<BACKUP>/nextcloud-db.sql`.
   - Immich: start a database backup from Administration → Jobs (or take the
     newest nightly dump from Immich's `backups/` folder), and copy it to
     `<BACKUP>`.
   - mydiary: copy the database with `sqlite3 database.db ".backup <BACKUP>/mydiary.db"`
     from `backend/`.
4. **Paperwork.** Fill in the move log's paths and backup locations, and read
   the revert section below once so its steps are known before they're needed.
5. **Stop** the mydiary backend and Nextcloud (`docker compose stop` in each).
6. **Move** `<ARCHIVE>` to `<NEW_ARCHIVE>` with `mv`. It's on the same drive, so
   this renames rather than copies.
7. **Repoint Immich.** In `<IMMICH_COMPOSE>`, change only the host side of the
   bind mount that ends in `:/mnt/nextcloud-photos:ro` to `<NEW_ARCHIVE>`.
   Restart Immich. An agent doing this stops and asks first: the file is
   outside this repo.
8. **Re-verify.** `archive_manifest.py diff <BACKUP>/manifest-archive-before.csv <NEW_ARCHIVE>`
   must pass. In Immich, scan the phone-archive library and check it reports
   no offline assets.
9. **Let Nextcloud forget the files.** Start Nextcloud, turn maintenance mode
   off, and run `occ files:scan` on the old path, so it drops their entries.
10. **Migrate mydiary's data.** Check out the new build and start only its
    backend (`docker compose up -d --build backend`), since the remap script
    exists only there. Run
    `docker compose exec backend python scripts/remap_photos_to_immich.py --dry-run`,
    then without `--dry-run` once it reports nothing unmatched. It backs the
    database up first.
11. **Bring up the rest of the new build** (`docker compose up -d --build`) and
    check the day page and a photo add in the browser.

Afterwards:

- Once the migration has verified each Upload in Immich, move the Upload
  originals from `<UPLOADS>` into `<BACKUP>/uploads`.
- If the side-by-side run is still going, the Nextcloud app recreates an empty
  upload folder in Nextcloud. It's comparison data only. Move it into
  `<BACKUP>` when Nextcloud auto-upload goes off.
- Keep `<BACKUP>/archive-copy` until the new build has run long enough that a
  revert is no longer wanted, then delete it to free the space.

## Revert

Asset ids don't change in either direction, so mydiary needs nothing redone,
and its database backup is only for a migration gone wrong.

1. Stop Immich, Nextcloud and the mydiary backend.
2. Move the files back: `mv <NEW_ARCHIVE> <ARCHIVE>`. If anything is lost or
   damaged, restore it from `<BACKUP>/archive-copy`.
3. Check `archive_manifest.py diff <BACKUP>/manifest-archive-before.csv <ARCHIVE>`
   passes.
4. In `<IMMICH_COMPOSE>`, set the bind mount's host source back to `<ARCHIVE>`
   and start Immich. Scan the library and check for offline assets.
5. If the Upload originals were moved to `<BACKUP>/uploads`, move them back
   to `<UPLOADS>` and check
   `archive_manifest.py diff <BACKUP>/manifest-uploads-before.csv <UPLOADS>`
   passes.
6. Start Nextcloud and run `occ files:scan` on the archive and `<UPLOADS>`
   paths so it lists the files again.
7. If Nextcloud's favorites or shares on those files matter, restore its
   database from the dump. With maintenance mode on and only the `db` service
   running, drop and recreate the database
   (`docker compose exec db dropdb -U <user> <database>`, then
   `createdb -U <user> -O <user> <database>`), load the dump
   (`docker compose exec -T db psql -U <user> <database> < <BACKUP>/nextcloud-db.sql`),
   start Nextcloud, turn maintenance mode off and scan again.
8. If the migration ran and the old build is going back, restore
   `<BACKUP>/mydiary.db` and deploy the old build.
9. Record every step in the move log.
