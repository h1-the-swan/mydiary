# Archive move log

Copy this file into the backup folder and fill it in there. It holds machine
paths and dates, so the filled-in copy is never committed. The procedure is in
[archive-move.md](archive-move.md).

## Paths

| Placeholder | Value on this machine |
|---|---|
| `<ARCHIVE>` | |
| `<NEW_ARCHIVE>` | |
| `<UPLOADS>` | |
| `<BACKUP>` | |
| `<IMMICH_COMPOSE>` | |
| `<NEXTCLOUD_COMPOSE>` | |

## Backups

| What | File | Taken at | Checked |
|---|---|---|---|
| archive manifest or file list | | | |
| uploads manifest | | | |
| archive copy | | | diff passed? |
| Nextcloud database dump | | | |
| Immich database backup | | | |
| mydiary database | | | |

## Steps

| Step | Started | Done | Result, and anything unexpected |
|---|---|---|---|
| 1. manifest | | | |
| 2. verified backup copy | | | |
| 3. database backups | | | |
| 4. paperwork | | | |
| 5. stop mydiary backend, Nextcloud and Immich | | | |
| 6. move the archive | | | |
| 7. repoint Immich's mount | | | old host source: / new: |
| 8. re-verify (manifest diff, Immich offline assets) | | | |
| 9. `occ files:scan` on the old path | | | |
| 10. data migration (dry run, then real) | | | |
| 11. new build checked in the browser | | | |
| Upload originals moved to the backup folder | | | |
| Archive copy deleted | | | |

## Revert (only if used)

| Step | Done | Result |
|---|---|---|
| | | |
