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
  and exits non-zero if a file was added, is missing, or changed. A file that
  can't be read is recorded without a hash, and both commands list it and exit
  non-zero. A folder that can't be listed stops the run. It refuses to write a
  manifest inside a git checkout or over an existing one. Hashing the whole
  archive takes a long time; run it in a terminal that can stay open.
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
- Choose which version of the move to follow. The main one reads the whole
  archive several times and needs free space in `<BACKUP>` for a full copy.
  [Moving without reading the photos](#moving-without-reading-the-photos) needs
  neither, but leaves no verified copy.
- mydiary reads photos from Immich over HTTP and mounts neither the archive
  nor `<UPLOADS>`. If that changes, step 7 must also change the host source of
  mydiary's read-only archive mount, and the revert must change it back.

## The move

Log each step's time and result in the move log as you go.

1. **Manifest.**
   `python3 backend/scripts/archive_manifest.py write <ARCHIVE> -o <BACKUP>/manifest-archive-before.csv`,
   and the same for `<UPLOADS>` into `manifest-uploads-before.csv`.

   If it lists unreadable files, stop and find out why before
   going on. Keep this manifest, since a later run may fail to read files that
   this one hashed. Record the unreadable files in the move log, and replace
   each from another copy if there is one.

   Below, a `diff` against this manifest *passes* if it exits 0, or if the only
   files it reports are unreadable ones recorded in the move log. Those have no
   hash here, so they show as `unreadable` even once replaced; check each
   replacement against the copy it came from. One listed as `missing` is a
   failure, except in step 2, where the copy may have had to skip it.
2. **Verified backup copy.** Copy `<ARCHIVE>` to `<BACKUP>/archive-copy`
   keeping times (`cp -a` or `rsync -a`), then
   `archive_manifest.py diff <BACKUP>/manifest-archive-before.csv <BACKUP>/archive-copy`.
   It must pass. A file Nextcloud wrote after the manifest shows as added;
   write a new manifest under another name, update the copy, and repeat until
   they agree. Use the manifest that agreed in the later steps.
3. **Database backups.**
   - Nextcloud: turn maintenance mode on
     (`docker compose exec -u www-data app php occ maintenance:mode --on` in
     `<NEXTCLOUD_COMPOSE>`), then dump its Postgres database
     (`docker compose exec db pg_dump -U <user> <database>`) into
     `<BACKUP>/nextcloud-db.sql`.
   - Immich: start a database backup from Administration → Jobs (or take the
     newest nightly dump from Immich's `backups/` folder), and copy it to
     `<BACKUP>`.
   - mydiary: from the primary checkout, copy the database into
     `<BACKUP>/mydiary-before-migration.db`. This is safe while the backend
     runs. Never repeat it under that name once step 10 has migrated the
     database, since the revert needs the old one:

     ```sh
     python3 -c 'import sqlite3, sys; s, d = map(sqlite3.connect, sys.argv[1:]); s.backup(d)' \
       backend/mydiary/database.db <BACKUP>/mydiary-before-migration.db
     ```
4. **Paperwork.** Fill in the move log's paths and backup locations, and read
   the revert section below once so its steps are known before they're needed.
5. **Stop** the mydiary backend, Nextcloud and Immich (`docker compose stop` in
   each). Immich has the archive mounted, and a library scan during the move
   would mark its photos offline.
6. **Move** it with `mv --no-copy -T <ARCHIVE> <NEW_ARCHIVE>`. On the same drive
   this is a rename, which doesn't read or write the photos. `--no-copy` makes
   `mv` fail if it can't rename, where it would otherwise copy and delete.
7. **Repoint Immich.** In `<IMMICH_COMPOSE>`, change only the host side of the
   bind mount that ends in `:/mnt/nextcloud-photos:ro` to `<NEW_ARCHIVE>`.
   Start Immich with `docker compose up -d`; `start` and `restart` would keep
   the old mount. Before going on, check that
   `docker compose exec <immich server service> ls /mnt/nextcloud-photos` lists
   the year folders, because scanning an empty mount marks every photo offline.
   An agent doing this stops and asks first: the file is outside this repo.
8. **Re-verify.** `archive_manifest.py diff <BACKUP>/manifest-archive-before.csv <NEW_ARCHIVE>`
   must pass. In Immich, scan the phone-archive library and check it reports
   no offline assets.
9. **Let Nextcloud forget the files.** Start Nextcloud, turn maintenance mode
   off, and run `occ files:scan` on the old path, so it drops their entries.
10. **Migrate mydiary's data.** Check out the new build and start only its
    backend (`docker compose up -d --build backend`), since the remap script
    exists only there. Run `docker compose exec backend alembic upgrade head`,
    which adds the columns the remap fills in. Then run
    `docker compose exec backend python scripts/remap_photos_to_immich.py --dry-run`,
    and again without `--dry-run` once it reports nothing unmatched. The real
    run backs the database up first.
11. **Bring up the rest of the new build** (`docker compose up -d --build`) and
    check the day page and a photo add in the browser.

### Moving without reading the photos

This version suits an archive that is too large to copy or hash in reasonable
time. It compares file names, sizes and times, so it shows that the move lost
nothing, but not that every file is intact. It makes no copy of the archive, so
back that up separately.

1. **Put `<BACKUP>` on a different drive from the archive.** It holds only the file lists, the
   database dumps, a copy of `<UPLOADS>` and the move log, which are small.
2. **Save the Uploads.** Write `manifest-uploads-before.csv` as in step 1, copy
   `<UPLOADS>` to `<BACKUP>/uploads-copy` with `cp -a`, and check that
   `archive_manifest.py diff` passes between the two.
3. **Deploy the new build first**, with the archive where it is: the mydiary
   backup from step 3, then steps 10 and 11. The new build finds the archive by
   its container path, so it works the same before and after the move. If the
   dry run reports recent photos with no Immich asset, scan the phone-archive
   library and run it again.
4. **Switch off Nextcloud auto-upload** once the side-by-side run has had its
   full week with nothing missing and the day page shows a new day's iPhone
   photos from Immich. The archive then stops changing, and the phone
   doesn't look for a folder that has moved.
5. **List the files in place of steps 1 and 2.** This reads names, sizes and
   times only:

   ```sh
   list() { (cd "$1" && find . -type f -printf '%P\t%s\t%T@\n' | LC_ALL=C sort); }
   list <ARCHIVE> > <BACKUP>/list-archive-before.tsv
   ```

   Stop if `find` prints an error.
6. **Carry on with steps 3 to 9**, leaving out the mydiary backup in step 3,
   which is already done. In step 8, compare lists instead of manifests. `diff`
   must print nothing (in a new terminal, define `list` again first):

   ```sh
   list <NEW_ARCHIVE> | diff <BACKUP>/list-archive-before.tsv -
   ```
7. **Start mydiary again** with `docker compose up -d`, and check that the day
   page still shows photos from the archive.

In a revert, step 2 has no archive copy to restore from, and step 3 becomes
`list <ARCHIVE> | diff <BACKUP>/list-archive-before.tsv -`.

### Afterwards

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
2. Move the files back. If `<ARCHIVE>` exists again, because the Nextcloud app
   or Docker recreated it, first move that folder into `<BACKUP>`. Then run
   `mv --no-copy -T <NEW_ARCHIVE> <ARCHIVE>`. If anything is lost or damaged,
   restore it from `<BACKUP>/archive-copy`.
3. Check `archive_manifest.py diff <BACKUP>/manifest-archive-before.csv <ARCHIVE>`
   passes.
4. In `<IMMICH_COMPOSE>`, set the bind mount's host source back to `<ARCHIVE>`
   and start Immich with `docker compose up -d`. Check the mount as in step 7 of
   the move, then scan the library and check for offline assets.
5. If the Upload originals were moved to `<BACKUP>/uploads`, move them back
   to `<UPLOADS>` and check
   `archive_manifest.py diff <BACKUP>/manifest-uploads-before.csv <UPLOADS>`
   passes.
6. Start Nextcloud, turn maintenance mode off if it is on, and run `occ files:scan` on the archive and `<UPLOADS>`
   paths so it lists the files again.
7. If Nextcloud's favorites or shares on those files matter, restore its
   database from the dump. With maintenance mode on and only the `db` service
   running, drop and recreate the database
   (`docker compose exec db dropdb -U <user> <database>`, then
   `createdb -U <user> -O <user> <database>`), load the dump
   (`docker compose exec -T db psql -U <user> <database> < <BACKUP>/nextcloud-db.sql`),
   start Nextcloud, turn maintenance mode off and scan again.
8. If the migration ran and the old build is going back, restore
   `<BACKUP>/mydiary-before-migration.db` and deploy the old build. Otherwise
   start the mydiary backend again.
9. Record every step in the move log.
