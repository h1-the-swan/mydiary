# mydiary

Maintain a personal diary, with assistance from automated daily journal entries generated from connected third-party APIs.

## What is this?

Maintaining a personal diary has [numerous benefits](https://lifehacker.com/why-you-should-keep-a-journal-and-how-to-start-yours-1547057185), but I haven't always been able to keep up the habit. I started this project as a way to generate automated outlines for daily journal entries from different sources, such as Google Calendar for the events of a day, and Spotify for the songs I listened to on a day. I can add my own writing on top of these automated diary entries, but even when I don't, I have some information about the day that I can go back to later.

Additionally, this project is an excuse to learn and tinker with a wide variety of digital tools and APIs. I've learned a great deal about developing full-stack software, gaining experience with [SQLModel](https://sqlmodel.tiangolo.com/), [SQLAlchemy](https://www.sqlalchemy.org/), [FastAPI](https://fastapi.tiangolo.com/), [React](https://react.dev/), [Vue](https://vuejs.org/), and [Docker Compose](https://docs.docker.com/compose/), just to name a few. Some of these skills have been helpful professionally, but they've all been pretty fun to learn.

Finally, this project is also the home for some of my own [Personal Information](https://en.wikipedia.org/wiki/Personal_information_management). I like to play guitar and sing, for instance, so I use this mydiary database to keep track of all the songs I know how to perform, as well as songs I want to learn.

## What this isn't

This is **not** a plug-and-play solution for starting or maintaining a diary. The primary purpose of the project for me is to tinker, and certainly not to make things easy. There are surely many existing journaling solutions out there, but I made this with a focus on wrangling a bunch of open-source and customizable technologies together with third-party APIs to create something clunky, fun, and bespoke to me. If this resonates with you, maybe you could use what I've done as an example to do something similar for yourself! Just don't expect something easy and working out of box.

## Diary entries (MyDiaryDay)

Each daily diary entry has a few different sections, which are connected to other apps and services. The entries are generated as [Markdown](https://en.wikipedia.org/wiki/Markdown) (.md) files, with these sections outlined and filled in as much as possible.

### Words

This is the text part of the diary entry, which I write after the rest as been generated (if I'm not being lazy or otherwise neglecting it). I use [Joplin](https://joplinapp.org/) to write and maintain the full entries. Joplin is a Markdown-based note-taking app—sort of an open-source version of Evernote. I sync all of my Joplin notes using the open-source [Nextcloud](https://nextcloud.com/) software.

### Images

Every day I choose a few images (usually between 1 and 5) and add them to this section. I sync my images to Nextcloud, use a custom system in mydiary to select them and reduce the image sizes in order to keep the full diary more trim.

### Location

I run the [OwnTracks](https://owntracks.org/) app on my phone, which reports my location to a self-hosted [recorder](https://github.com/owntracks/recorder). Mydiary pulls those fixes into its own database and draws a map of where the day went, which I can add to the entry as an image, along with a short text itinerary of the places I stopped and for how long.

Most of the work here turned out to be cleanup rather than drawing. The phone reports on significant location change rather than continuously, so a day is only a few dozen points, and putting them on a map raw looks bizarre: straight lines cutting through buildings, cell-tower fixes that fling the position across the neighborhood, and a pile of overlapping markers wherever I sat still. So mydiary throws out the imprecise fixes, works out where I actually stopped, and tries to be honest about the stretches where the phone went quiet — sometimes that silence means I was sitting at home, and sometimes it means I went somewhere by a route it can't know, and those get drawn differently. The track is colored by time of day, and the places I lingered get a circle sized by how long I was there. Adding a map to an entry is deliberate, not scheduled. [docs/location-workflow.md](docs/location-workflow.md) has the details.

### Google Calendar events

Mydiary connects to my personal Google Calendar and fills in all the events for a day. I often use my calendar as a lightweight journaling solution, even backfilling things I did in the last few days when I have a few minutes to do so. When I backfill a day that already has an entry, the "Refresh calendar events" button on the day page shows what would change in the entry's calendar section and writes it once I confirm.

### Pocket articles (deprecated)

I used [Pocket](https://en.wikipedia.org/wiki/Pocket_(service)) as my read-it-later app for internet articles and other content, and mydiary connected to the Pocket API to get the articles I saved, read, and/or favorited on a given day. Pocket was shut down on July 8, 2025, so this integration is deprecated: the articles already collected remain in the database and in past diary entries, but no new data is fetched, and diary entries after the date of the last Pocket item no longer include a Pocket articles section.

### Spotify tracks

I mainly use [Spotify](https://www.spotify.com) to listen to music. Mydiary uses the [Spotipy](https://pypi.org/project/spotipy/) Python library to get my listening history and collect all of the songs I listened to in a day.

## Development

### .env files

There's a committed `.env.example` beside each of the three `.env` files —
`.env.example`, `backend/.env.example` and `mydiary-vuetify/.env.example` —
listing every key with a comment on what it's for and where to get it. Copying
those and filling in the blanks is the quickest route; the rest of this section
explains the ones with a story behind them.

Set the following environment variables in `backend/.env`:

```
SPOTIPY_CLIENT_ID=
SPOTIPY_CLIENT_SECRET=
SPOTIPY_REDIRECT_URI=
SPOTIFY_TOKEN_CACHE_PATH=
JOPLIN_AUTH_TOKEN=
JOPLIN_BASE_URL=
JOPLIN_NOTEBOOK_ID=
GOOGLECALENDAR_TOKEN_CACHE=
GOOGLECALENDAR_CREDENTIALS_FILE=
NEXTCLOUD_URL=
NEXTCLOUD_USERNAME=
NEXTCLOUD_PASSWORD=
OWNTRACKS_RECORDER_URL=
OWNTRACKS_USER=
CARTO_BASEMAP_KEY=
```

And this one in `mydiary-vuetify/.env`:

```
VITE_CARTO_BASEMAP_KEY=
```

That last one is the same value twice, which needs a word of explanation. Both
maps — the interactive one in the browser and the image the backend renders into
a Joplin note — draw their background tiles from [CARTO](https://carto.com/),
and in August 2026 CARTO started stamping `API KEY REQUIRED` across any tile
fetched without a key. The key is free and takes a minute to request at
[carto.com/basemaps/apikey](https://carto.com/basemaps/apikey/); you don't need a
CARTO account. It isn't really a secret, since it goes out with every tile
request the browser makes, but it's specific to whoever set the thing up, so it
lives in the environment instead of in the source. It gets declared twice because
Vite only hands variables to browser code when they start with `VITE_`, and the
frontend container can't see the backend's `.env`.

Both are optional. Leave them out and the maps still draw perfectly well, just
with the watermark across them.

After adding them, bring the stack back up with `docker compose up -d`. Note that
`docker compose restart` is *not* enough for the backend: it reuses the existing
container, environment and all, so Compose never re-reads `env_file`. The
frontend is fine with a restart, since Vite reads its `.env` off disk each time
it starts — which makes for a confusing failure where the browser map comes back
clean and the rendered map images are still watermarked.

### Working on a branch in a git worktree

A second checkout can run its own stack next to the main one, on its own ports,
so a feature doesn't have to stop the app you use every day:

```sh
git worktree add ../mydiary-worktrees/<feature> -b <feature>
cd ../mydiary-worktrees/<feature>
scripts/bootstrap-worktree.sh --db snapshot   # or --db empty
docker compose up -d
```

The script shares the credentials with the primary checkout rather than copying
them, finds free ports, and turns off the things that don't tolerate a second
stack: the Tailscale sidecar, the hourly sync jobs, and Vite's hot-reload
socket, which would otherwise connect to the other stack. Run it with `--help`
for the `--db` tradeoff, which is a real choice each time — a snapshot gives you
the real diary to develop against but forks from it immediately, while an empty
database gives you a working app with nothing in it.

Joplin and the OwnTracks recorder stay shared, since each is a single instance
on the host. Reads are fine; a worktree stack writing to Joplin edits the real
notes. CLAUDE.md has the full detail.

### Alembic

After making changes or adding or removing any database models (`SQLModel` models with `table=True`), run:

```sh
alembic revision --autogenerate -m "REVISION DESCRIPTION"

alembic upgrade head
```

### Code coverage

`pytest --cov=mydiary tests/ --cov-report xml:cov.xml`

### API codegen

Mydiary uses [Orval](https://orval.dev/) to generate client API code from the OpenAPI spec generated by FastAPI. If you change anything in the API (`api.py`), you can update the client (`api.ts`) by running `npm run generateClientAPI`.