# Git worktrees

A second checkout can run its own stack alongside the primary one, so a feature
can be developed on its own branch without stopping the main app:

```sh
git worktree add ../mydiary-worktrees/<feature> -b <feature>
cd ../mydiary-worktrees/<feature>
scripts/bootstrap-worktree.sh --db snapshot   # or --db empty
docker compose up -d
```

Run these from the primary checkout. Worktrees go in a `mydiary-worktrees/`
directory beside it, one per feature, named by the feature's slug.
Which work gets a worktree at all is in
[agents/workflow.md](agents/workflow.md#tracks).

The script picks free host ports and writes the worktree's root `.env`. That
file sets `COMPOSE_PROJECT_NAME` to the directory name, with `mydiary-` put in
front unless it already starts with it. Containers, networks and volumes are
therefore separate from every other stack, and they keep their names if the
directory moves later. A worktree bootstrapped before this setting existed
has no such line, so its stack takes its name from the directory. Add the
line to its `.env` before moving it, or the moved stack starts on fresh
volumes. The script refuses to set up a new worktree whose project name
already has containers, since two checkouts of one slug would share volumes.

Sharing the credentials takes two mechanisms, and it's worth knowing why. The
script leaves host symlinks (`backend/.env`, `mydiary-vuetify/.env`, the three
`token_cache/` files) for anything run outside Docker, but **a symlink to an
absolute host path is dangling inside the containers** — only `./backend` and
`./mydiary-vuetify` are mounted in, so nothing above them resolves. The overlay
therefore bind-mounts the primary's `token_cache/` and `mydiary-vuetify/.env`
as well. `backend/.env` needs no mount, since Compose reads it host-side as
`env_file`. The bootstrap script checks a token file is readable *inside* the
container before declaring success, because a dangling symlink otherwise shows
up much later as an unexplained `FileNotFoundError` or, for the frontend, a
silently watermarked map.

The stacks share one Spotify login, and `spotify.json` records the permissions of
the code that last refreshed it. A branch whose `scopes` (in
`spotify_connector.py`) has one the file lacks treats the login as missing, and
its Spotify calls fail until it merges main.

The script also symlinks the worktree's `.scratch` to the primary's. That
directory is the issue tracker (backlog, specs, issues; see
[agents/issue-tracker.md](agents/issue-tracker.md)), and it's gitignored, so
without the link a worktree would start with none of it, and specs written
there would vanish at teardown. If the worktree already has a real `.scratch`,
the script leaves it and prints the commands to merge and link it by hand.
Teardown removes only the link.

## Choosing `--db`

The flag is required and has no default, because the right answer depends on the
feature. `MYDIARY_ROOTDIR` ([db.py:7](../backend/mydiary/db.py#L7)) remains the
escape hatch for pointing a stack at a database outside the tree, but neither
mode needs it — the `./backend` bind mount already gives each worktree its own
`database.db`.

| | `--db snapshot` | `--db empty` |
|---|---|---|
| Setup | instant, copies the primary's database | `create_all()` + `alembic stamp head` |
| Data | the real diary, forked at copy time | schema only, no rows |
| Use for | UI work, anything needing realistic volume or real edge cases | schema and migration work, connector work, routes you'll populate yourself |
| Watch for | it diverges as soon as either side writes — throwaway, never copy it back | every view is blank until you sync, and Joplin-backed views stay blank |

The snapshot is taken through sqlite's online backup API, so it's consistent
even if the primary stack is mid-write, and a `database.db.snapshot-info` file
is written beside it recording where it came from.

`--db empty` runs `backend/scripts/init_db.py` (`create_all()` off the SQLModel
metadata) and then stamps alembic at head. It deliberately does **not** run
`alembic upgrade head`: the migration history can't build a schema from
nothing, because its root revision (`1e4c09f9bc6e`, "fresh start") has an empty
`upgrade()` — alembic was adopted after the database already existed. Replaying
from zero fails on an `ALTER TABLE pocketarticle` for a table nothing ever
created. The stamp is what lets later migrations apply normally.

## What a worktree stack turns off, and what it still shares

[docker-compose.worktree.yaml](../docker-compose.worktree.yaml) patches a handful
of keys into the base compose file.

| Turned off | Why |
|---|---|
| the `tailscale` sidecar (gated behind an unused profile) | `TS_HOSTNAME` is hardcoded to `mydiary` and the authkey is reusable, so a second node would race the real one and force a fresh Let's Encrypt fetch, against a limit of 5 failed validations per hour. A worktree stack is localhost-only. |
| the APScheduler jobs (`MYDIARY_ENABLE_SCHEDULER=0`) | Both stacks would poll Spotify hourly for the same plays, with the same login. This also stops the OwnTracks and Joplin-note-sync jobs; see [env-vars.md](env-vars.md). |
| writing to Immich (`IMMICH_API_KEY` replaced by `IMMICH_API_KEY_READONLY` from the root `.env`) | The worktree reads the real photo library, and an experiment must not leave stray assets or albums in it. The read-only key has only `asset.read`, `asset.view` and `asset.download`, so uploads fail with a permission error. `bootstrap-worktree.sh` doesn't write the key; without it every Immich call from the worktree is refused. |

One more thing two stacks would otherwise collide over: Vite's HMR websocket
can't upgrade through nginx, so the client falls back to the dev server's own
port. With a single stack that's invisible; with two, the worktree's browser
connects to whichever stack published 3001 — the primary. `VITE_HMR_CLIENT_PORT`
(set from `MYDIARY_VITE_PORT` in the base compose file, defaulting to 3001)
pins it to the right one.

Still shared, and not solved: Joplin (the headless client the data API comes
from, see [env-vars.md](env-vars.md#joplin_base_url-and-joplin_auth_token))
and the OwnTracks recorder are single instances on the host, and every stack
talks to the same ones. Reading from
either is harmless. **Joplin writes are not** — anything reaching
`DiaryNote.create()` or `DiaryNote.edit()` (the "Init note" button, adding photos
or a map, `POST /joplin/update_note/{dt}`, the `joplin_init*` / `joplin_update*`
scripts) edits the real diary notes, and it will do that with whatever the
worktree's database happens to contain. Point
`JOPLIN_NOTEBOOK_ID` at a scratch notebook if a feature needs to exercise those
paths.

With a scratch notebook, the date-addressed writes resolve their note inside
it. The routes that take a note id instead (`POST /images/upload/{note_id}` and
`POST /images/sync_note/{note_id}`) get their note through `DiaryNote.get`,
which answers 404 for any note that isn't the Diary Note for its date in the
configured notebook. So a real note's id, which a `--db snapshot` database
holds in its `joplinnote` table, can't be used to edit the real diary from a
scratch-notebook stack.

## After merging one back

The worktree's stack ran on its own copy of the database and its own container
images, so the primary stack hasn't picked up the branch's migrations or new
packages yet. After the merge, pull main in the primary checkout and then:

- **If the branch added an alembic migration:** back up the primary database,
  then migrate it. The worktree only migrated its own copy.

  ```sh
  docker compose exec backend python scripts/backup_db.py
  docker compose exec backend alembic upgrade head
  ```

- **If the branch changed `nginx-vue/nginx.conf`:** recreate the proxy
  container. Git replaces the file when it updates it, and the old container
  stays tied to the replaced one, so `docker compose restart` can fail and
  leave the app down.

  ```sh
  docker compose up -d --no-deps --force-recreate proxy-vue
  ```

- **If the branch changed `package.json` or `package-lock.json`:** rebuild the
  frontend container, since its `node_modules` volume doesn't refresh on its
  own (see [dev-commands.md](dev-commands.md#frontend-dependencies)).

  ```sh
  docker compose up -d --build -V mydiary-vuetify
  ```

- **If the branch changed `backend/poetry.lock`:** rebuild the backend image,
  which is where its packages are installed.

  ```sh
  docker compose up -d --build backend
  ```

To see whether any of these apply, run this right after the pull. `HEAD@{1}` is
main before the pull. `ORIG_HEAD` won't work here, because a fast-forward pull
doesn't set it.

```sh
git diff --stat 'HEAD@{1}..HEAD' -- \
  backend/alembic/versions nginx-vue/nginx.conf backend/poetry.lock \
  mydiary-vuetify/package.json mydiary-vuetify/package-lock.json
```

Then close the feature out in the issue tracker (see
[issue-tracker.md](agents/issue-tracker.md#keeping-it-current)).

## Tearing one down

```sh
cd ../mydiary-worktrees/<feature>
docker compose down -v
cd -
git worktree remove ../mydiary-worktrees/<feature> && git branch -d <feature>
```

`git worktree remove` will fail with `Permission denied`. The containers run as
root and leave root-owned `__pycache__` and `.pytest_cache` directories behind
in the bind-mounted `backend/`. Clear them with a container before removing:

```sh
docker run --rm -v "$(realpath ../mydiary-worktrees/<feature>)":/wt alpine \
  sh -c 'rm -rf /wt/* /wt/.[!.]*'
rmdir ../mydiary-worktrees/<feature> && git worktree prune
```

That wipes gitignored files as well, so first look through
`git status --short --ignored` in the worktree for anything worth keeping, such
as agent build notes. Copy those into `.scratch/<feature>/`. The database
snapshot, `.env` files and token caches are copies made at bootstrap, and can
go. The worktree's `.scratch` is a symlink, and `rm -rf` removes only the link.

PRs are normally merged with a merge commit (see
[agents/workflow.md](agents/workflow.md#merging)), and `git branch -d` works
after one. It refuses a branch that was squash-merged on GitHub instead,
because none of its commits are on main. Check that the squash commit has the same
tree as the branch tip, then delete it with `-D`:

```sh
git diff --stat <feature> $(gh pr view <PR#> --json mergeCommit -q .mergeCommit.oid)
git branch -D <feature>
```

No output from the diff means nothing on the branch is missing from main.
