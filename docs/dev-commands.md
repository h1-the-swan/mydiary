# Development commands

The everyday commands are the `package.json` scripts and standard poetry/pytest/alembic. This file only covers what they don't tell you.

## Frontend lint and build

Run `lint`, `build` and `test` **inside the container** — the host `node_modules` is incomplete (it lacks `leaflet`, so `vue-tsc` fails on `MapSection.vue` regardless of your changes):

```sh
docker compose exec mydiary-vuetify npm run build
docker compose exec mydiary-vuetify npm run lint
docker compose exec mydiary-vuetify npm test    # vitest: the *.test.ts files under src/
```

`npm run lint` only reports; `npm run lint:fix` applies eslint's fixes to the files. A clean checkout has no lint errors, so fix any that a change introduces.

## CI

`.github/workflows/ci.yml` runs on every pull request and on every push to main. It builds the backend image and runs the default pytest selection in it, and runs the frontend's lint, tests and build.

It uses no secrets and doesn't have the app's database. The backend tests run without network access, and the settings some of them look for get placeholder values in the workflow file. A new default-run test that needs another setting needs a placeholder there too. A test that calls a real service gets the `external_api` marker, which the default run leaves out.

## Backend dependencies

Poetry must not run on the bind-mounted `backend/` from inside the container, because it would replace the host's `.venv`. Edit the version ranges in `backend/pyproject.toml`, then relock a copy inside the container and write only the lock file back:

```sh
docker compose run --rm --no-deps -T --entrypoint sh backend -c '
  mkdir /tmp/lock && cp pyproject.toml poetry.lock /tmp/lock && cd /tmp/lock &&
  poetry update <packages> --lock && poetry check --lock &&
  cat poetry.lock > "$OLDPWD/poetry.lock"'
```

`poetry update <packages> --lock` moves only the named packages and what they need. Use `poetry lock` in its place when only the Python range changed.

The packages are installed when the image is built, so rebuild it after any change to `poetry.lock`, including one that arrives by pulling or merging:

```sh
docker compose up -d --build backend
```

## Checking what a lock file change did

`scripts/lock-diff.py` lists every package whose version changed in `poetry.lock` and `package-lock.json`, compared with `HEAD` or the ref you give it. It also warns when `poetry.lock` holds a package at more than one version. That usually happens when the newest version doesn't support every Python in `requires-python`, and the older entry can keep a security alert open.

```sh
# uncommitted changes
scripts/lock-diff.py
# everything on the branch
scripts/lock-diff.py "$(git merge-base origin/main HEAD)"
```

## Frontend dependencies

The `mydiary-vuetify` image installs its npm packages at build time. The container keeps them in an anonymous volume, which is filled from the image when the volume is first created (see the comment on that service in `docker-compose.yaml`). After that, the volume doesn't refresh on its own, even after a rebuild. So whenever `mydiary-vuetify/package.json` or `package-lock.json` changes, rebuild the container and recreate the volume. That includes changes that arrive by pulling or merging a branch.

```sh
docker compose up -d --build -V mydiary-vuetify
```

If you skip it, the container still starts and the rest of the app works. Only the pages that import a new package fail to load, so the problem is easy to miss. To check, list the new package inside the container, e.g. `docker compose exec mydiary-vuetify ls node_modules/svguitar`.

## Alembic in the container

`alembic revision --autogenerate` run through `docker compose exec backend` writes the new migration as root, so the host user can't write to it. Hand it over before editing:

```sh
docker compose exec backend chown "$(id -u):$(id -g)" alembic/versions/<revision>.py
```

## API client codegen

After changing any route in `api.py`, run **inside the docker container** (with the compose stack up):

```sh
docker compose exec mydiary-vuetify npm run generateClientAPI
```

This fetches the OpenAPI JSON from the running backend and regenerates `src/api.ts` (which syncs to the host via the `src/` volume mount). Prefer running it in the container — the default OpenAPI URL (`http://backend:8888`) only resolves on the compose network, and the backend's port 8888 is not mapped to the host.

Alternatively, run it on the host (from `mydiary-vuetify/`) by pointing `OPENAPI_URL` at the backend through the nginx proxy:

```sh
OPENAPI_URL=http://localhost:8086/api/generate_openapi_json npm run generateClientAPI
```
