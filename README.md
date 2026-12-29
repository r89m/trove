# Trove

[![CI](../../actions/workflows/ci.yml/badge.svg)](../../actions/workflows/ci.yml)

Household storage manager: rooms → units → boxes, QR labels, photos of box contents,
a searchable contents list, and secret read-only share links.

- `backend/` – Django + Django Ninja API, label PDFs (WeasyPrint), share-link pages.
- `frontend/` – Angular app. `src/app/api/` is generated from `openapi.json`; do not edit it.
- `compose.yaml` – two containers, `web` (nginx + Angular) and `api` (Django), on one origin.

## Run it

Built from source on this machine (for a server, use the published images: see [Deployment](#deployment)):

    cp .env.example .env      # set SECRET_KEY and PUBLIC_URL
    docker compose up -d --build

Point Nginx Proxy Manager at `PORT` (default 8080). The first visit asks you to create
the admin account. Add further users in Django admin at `/admin/`.

`PUBLIC_URL` is encoded in every QR label, so settle on it before printing.
All data (SQLite database and photos) lives in the `data` volume.

## Deployment

Every push to `main` runs the tests and builds (`.github/workflows/ci.yml`); if they pass, GitHub
publishes both images to GitHub Container Registry, for amd64 and arm64:

    ghcr.io/<owner>/<repo>-api    ghcr.io/<owner>/<repo>-web     tags: latest, and <date>-<short commit>, e.g. 2026-12-26-a9517df

The home server pulls them itself, on a timer: GitHub never connects to the server and holds no
credentials for it, so the server can stay unreachable from the internet. Everything the server needs
is in `deploy/`.

### First-time server setup

1. Copy `deploy/` to the server, e.g. to `/opt/trove` (only those files; no checkout needed).
2. `cp .env.example .env` and fill it in: `SECRET_KEY`, `PUBLIC_URL`, `PORT`, `DATA_DIR`,
   optionally `MCP_TOKEN` (legacy; users can make their own MCP tokens in the app). `chmod 600 .env`. (A fork changes the two `image:` lines in
   `compose.yaml` to its own images.)
   Create the data folder (see below).
3. `docker compose up -d --wait`
4. Point Nginx Proxy Manager at `http://<server>:<PORT>`. Open the app: the first visit asks you to
   create the admin account. Add further users in Django admin at `/admin/`.
5. Set `PUBLIC_URL` to its final value **before printing labels**: it is baked into every QR code.
   Changing it later means reprinting.
6. Turn on automatic updates, either with systemd (edit the paths in the service file if not
   `/opt/trove`):

       sudo cp trove-update.service trove-update.timer /etc/systemd/system/
       sudo systemctl daemon-reload && sudo systemctl enable --now trove-update.timer
       journalctl -u trove-update.service        # what it did

   or with cron (output is mailed, if cron mail is set up; a run with nothing to do prints nothing):

       */10 * * * * /opt/trove/update.sh

   Either way it runs as root or a user in the `docker` group.

**Image visibility.** Packages published by the workflow of a public repository are public, so the
server needs no login to pull them. If the repository is private, log the server in with a classic
personal access token that has only `read:packages`:
`echo <token> | docker login ghcr.io -u <github user> --password-stdin` (as the user that runs `update.sh`).

**The data folder.** The database and photos live in `DATA_DIR` on the host (default `./data` next
to `compose.yaml`). The api container runs as user 1000, so the folder must be writable by it:
`mkdir -p <folder> && chown -R 1000:1000 <folder>`.

**Unraid.** Install the Docker Compose Manager plugin, put `compose.yaml` and `.env` in a stack, and
set `DATA_DIR` to a folder in appdata, e.g. `/mnt/user/appdata/trove`. Keep the appdata share on
one pool (the usual cache-only setup), as for any app with a database. There is no systemd, so run
`update.sh` from the User Scripts plugin on a schedule, or fix `IMAGE_TAG` to a version and update
by hand.

### How updates work

`update.sh` runs `docker compose pull`. If no image (or setting in `.env`) changed, it exits silently.
Otherwise it:

1. backs up the SQLite database with SQLite's online backup API, from inside the running `api`
   container, to `backups/db-<date>-<time>-<previous commit>.sqlite3` next to `compose.yaml`, after an
   integrity check; it keeps the newest 14 (`KEEP_BACKUPS` in `.env`);
2. `docker compose up -d --wait`: the containers are recreated on the new images, migrations run on
   start, and it waits until both report healthy and the app answers through nginx;
3. prints what changed (old → new commit, with a GitHub compare link) and removes the old, now
   unused images.

Two runs never overlap (a lock in `.update.lock`). If the containers are up but unhealthy, every run
says so and exits non-zero. If the stack is stopped, the next run starts it: to keep it down for
maintenance, stop the timer first (`systemctl stop trove-update.timer`).

Run an update by hand at any time with `./update.sh`. The backups hold the whole inventory, including
password hashes: they are created readable by their owner only.

The backups cover the database only. Photos live in `DATA_DIR/media`; back that folder up with
the rest of the server.

### Rollback

If an update does not come up, `update.sh` prints the steps, with the actual values filled in:

1. In `.env`, set `IMAGE_TAG` to the tag of the version that was running before: its commit's date and
   short hash, e.g. `2026-12-26-a9517df` (the hash is also in the backup's file name; the tags are listed
   on the package page in GitHub). Images published before the tags were dated are tagged with their
   full commit SHA instead.
2. Only if the new version changed the database (a migration), put the backup back:

       docker compose stop
       docker compose run --rm --no-deps -T api sh -c 'cat > /data/db.sqlite3 && rm -f /data/db.sqlite3-wal /data/db.sqlite3-shm' < backups/<file>.sqlite3

3. `docker compose up -d --wait`

While `IMAGE_TAG` names a version, `update.sh` leaves that version in place. Set it back to `latest`
once `main` is fixed.

The data is a folder on the host (`DATA_DIR`), so it survives updates, re-creating the containers
and `docker compose down`. The only volume, `static`, holds Django admin's CSS and JS and is
rewritten on every start.

## Develop

    cd backend  && DEBUG=1 uv run python manage.py migrate && DEBUG=1 uv run python manage.py seed_label_templates
    cd backend  && DEBUG=1 uv run python manage.py runserver      # API on :8000
    cd frontend && npm start                                      # app on :4200, proxies to :8000

Label PDFs need Pango on the host (`brew install pango`); everything else runs without it.

After changing the API, regenerate the schema and the Angular client:

    cd backend  && DEBUG=1 uv run python manage.py export_openapi_schema --api inventory.api.api --indent 2 > ../openapi.json
    cd frontend && npm run api

Tests: `cd backend && DEBUG=1 uv run python manage.py test`

## Developing with real data

To build and try a change against the real inventory, pull a copy of the server's data to this
machine and run the working tree on that copy.

**One way only.** `scripts/pull-data.sh` only reads from the server: there is no command, flag or
code path that writes to it. On the server it does nothing but read, plus create and delete one
temporary file inside the api container (the database snapshot, `/tmp/trove-pull-*.sqlite3`).
Whatever you then do to the copy, migrations from a feature branch included, never goes back.

**Privacy.** `dev-data/` holds real personal data, photos and password hashes. It is git-ignored,
outside both Docker build contexts, and readable by you only (mode 700). Do not copy it elsewhere.

### Once

1. An ssh key that logs in to the server without a password prompt. On Unraid the user is
   `root`; recent Unraid versions take the public key under *Users › root › SSH authorized keys*
   (keys put straight into `/root/.ssh` are lost on reboot). Check that `ssh root@tower true` works
   without asking anything.
2. Optionally, `scripts/.pull-data.env` (git-ignored), so the target need not be typed:

       TROVE_SSH=root@tower
       # TROVE_CONTAINER=trove-api-1      the api container (the default suits deploy/compose.yaml)
       # TROVE_SSH_OPTS=-p 2222           extra ssh options
       # TROVE_DOCKER=docker              the docker command on the server

   The environment variables of the same names work too, and win.

### Pull

    scripts/pull-data.sh root@tower           # or just scripts/pull-data.sh with TROVE_SSH set
    scripts/pull-data.sh --dry-run root@tower # row counts and photo sizes only; nothing written

It takes a consistent snapshot of the database with SQLite's online backup API inside the running
api container (as `deploy/update.sh` does; safe while the app is in use), integrity-checks it there,
streams it and the photos (`/data/media`, as a tar) over the one ssh connection, and checks the
database's checksum and integrity again here. Then, on the copy only, it signs everyone out (deletes
all sessions), revokes every personal MCP token, and creates a local superuser `dev` with a random password. Real users stay as they
are, password hashes included; nobody needs a real password to work on the copy.

What is copied: the whole database and every photo, and the server's `PUBLIC_URL` (that one setting
only). What is not: `SECRET_KEY`, `MCP_TOKEN` and the rest of the server's `.env`, and the backups.

It ends with a summary (counts of locations, boxes, items, photos and users). The data lands in:

| Folder | Holds |
|---|---|
| `dev-data/pulled/` | the data as pulled, never run on |
| `dev-data/current/` | a working copy of it (an APFS clone on macOS: instant, no extra space), what the stack runs on |
| `dev-data/previous/` | the pull before (one generation) |

A pull that fails or is interrupted leaves all three as they were. If a dev stack is running on the
copy, it is stopped for the swap and started again afterwards.

### Run the working tree on it

With [devserver](https://github.com/hypervisionsurgical/devserver), which finds
`docker-compose.dev.yml` and `devserver.toml`:

    devserver up              # https://web-<worktree>.trove.dev.localhost
    devserver run login       # where the dev password is
    devserver down

Without it, the same compose file on a plain port (`REALDATA_PORT`, default 8089):

    scripts/dev.sh up         # docker compose -f docker-compose.dev.yml up -d --build --wait
    scripts/dev.sh logs api
    scripts/dev.sh down

A saved file is served without a rebuild: the backend's two packages (`backend/config`,
`backend/inventory`) are mounted over the copies in the image, where gunicorn reloads them, and the
frontend is Angular's dev server, in front of nginx with the deployed `nginx.conf`. Both work the same
under `devserver up` and plain `docker compose`. A new migration still needs `devserver restart api`, and
so does a change to a template; a dependency added to `frontend/package.json` needs
`devserver restart web`, which installs it; a change to `pyproject.toml`, `uv.lock`, the Dockerfile,
`entrypoint.sh` or `manage.py` needs `devserver up`, which builds. Nothing watches for any of these.

Either way it builds the working tree, runs its migrations on `dev-data/current`, and has a fixed,
non-secret `SECRET_KEY` and no MCP endpoint (set `TROVE_DEV_MCP_TOKEN` for one, or make a personal
token on the copy). It is a separate
Compose project with its own data, so the default stack (`docker compose up`, its `data` volume)
is untouched; just do not run the devserver and plain versions at once, as both use `dev-data/current`.

Sign in as **dev** with the password in `dev-data/current/.dev-login`. `devserver run new-login`
(or `scripts/dev.sh login --new`) signs everyone out and makes a new one.

**PUBLIC_URL.** The stack uses the server's own `PUBLIC_URL`, so QR codes and label previews are
exactly what the server would print, and labels are not all flagged "out of date" merely because the
address differs. The trade-off: links and QR codes on labels and share links made on the copy point
at the real server. To use the stack's own address instead, start it with `TROVE_DEV_PUBLIC_URL=dev`
(`lan` for devserver's network address, or any URL); every printed label then shows as out of date.
Signing in works at the stack's own addresses either way (`EXTRA_ORIGINS`, fed from devserver's
`DEVSERVER_ORIGINS_WEB`).

### Reset, re-pull

    scripts/dev.sh reset              # devserver run reset
    scripts/dev.sh reset --previous   # back to the pull before
    scripts/pull-data.sh              # devserver run pull [-- root@tower]

`reset` throws away everything done to the copy, migrations of a feature branch included, by making
`dev-data/current` a fresh clone of `dev-data/pulled`: instant, no new pull. A running stack is
restarted on it and runs its migrations again. A new pull replaces `pulled/`, keeps the one before
as `previous/`, and replaces `current/` (anything done to the old working copy is gone).

### Worktrees

`dev-data/` belongs to its worktree, so a new worktree has none. Pull there, or reuse another
worktree's pull (cloned, so it costs no space on macOS):

    scripts/dev.sh clone-from ../storage        # devserver run clone-data -- ../storage

Each worktree then runs its own stack on its own copy, side by side under devserver.

### On a phone

The scanner needs the camera, and a phone allows that only over https. `devserver expose` serves the
stack at `https://<this machine's IP>:<port>` on the local network for an hour; the phone must trust
devserver's certificate once (open `http://<this machine's IP>:8090/` on it and follow the steps).
Sign-in works at that address too. The app's own scanner reads a label's code whatever host its QR
code names, so real printed labels scan into the copy; the phone's camera app would open the real
server instead.

## Search

The home page searches box names, descriptions and codes, location names, and every contents
list, and says which items matched. Words match by prefix and by stem ("sciss", "screws" for
"screw"; SQLite FTS5, kept in step by triggers). After those come up to five **Related** results
found by meaning ("scissors" finds a box holding shears), from a small embedding model
(`BAAI/bge-small-en-v1.5` via fastembed/ONNX, CPU only) that is baked into the `api` image and
runs locally; nothing leaves the server. Related results need a cosine similarity of at least 0.73
(`RELATED_THRESHOLD` in `backend/inventory/search.py`), tuned on a household test set so that unrelated
searches show none. Close synonyms work well; broad category words ("first aid" for plasters) mostly
do not, so a contents list is still worth keeping.

`manage.py rebuild_search_index` (run on every start) rebuilds the index and embeds anything new.
Without the model (e.g. in development, or `SEARCH_EMBEDDER=""`) search is keyword-only. To try
related results locally, download the model once into `backend/models/`:

    cd backend && uv run python -c "from fastembed import TextEmbedding; TextEmbedding('BAAI/bge-small-en-v1.5', cache_dir='models')"

## Ask a local LLM (MCP)

The `api` container can also serve the inventory to an LLM over the
[Model Context Protocol](https://modelcontextprotocol.io), so a local model can answer
"where are my scissors?" by reading it. It is **read-only**: there are no tools that change anything.

**Personal tokens (recommended).** Each user makes their own under **Account → MCP access**
(top bar, or "More" on a phone): give it a name ("Claude on my laptop"), and the token is shown once,
with the server's address and a ready-to-paste client configuration. Only a hash of it is stored.
Requests made with it are that user's; revoking it there, or deactivating the user, stops it at once.
Admins (staff who may change access tokens in Django admin; superusers) see and can revoke
everyone's tokens in the app and in Django admin. Tokens start with `trove_`, so a leaked one is
easy to recognise.

**One shared token (legacy).** Setting `MCP_TOKEN` in `.env` and restarting (`docker compose up -d`)
still works as before, alongside personal tokens:

    MCP_TOKEN=...             # generate with: openssl rand -hex 32

The endpoint exists while some token could work: `MCP_TOKEN` is set, or at least one active user has a
token that is not revoked. Otherwise it is 404, as before, so a server that never had MCP turned
on does not gain an endpoint until someone makes a token. Every signed-in user can already read the
whole inventory, so a personal token gives nobody more than they have; there is no separate switch.

The server is at `<PUBLIC_URL>/api/mcp`
(Streamable HTTP; plain JSON responses, no sessions; both the current stateless protocol,
2026-07-28, and the older `initialize`-handshake versions 2025-03-26 to 2025-11-25). Point any MCP
client at it with the token as a bearer header, e.g.:

    {
      "mcpServers": {
        "trove": {
          "type": "http",
          "url": "https://trove.example.com/api/mcp",
          "headers": { "Authorization": "Bearer <token>" }
        }
      }
    }

The URL is only as reachable as the app itself: on your network, or through whatever remote access
you already use for it. Anyone with a token can read the whole inventory, so treat it like a
password; requests from a browser on another site are refused. Everything is visible to every
signed-in user (share links are public read-only links, not per-user permissions), so a token sees
the same whoever owns it. Tokens are never logged.

Tools: `list_inventory` (the whole inventory as compact text, about 3,300 tokens for 40 boxes and
300 items, so the model can reason over categories that search cannot match), `search` (the
same search as the app), `get_box` and `get_location` (full detail by code, with a link into the app).

## Slots, grids and depth

Everything directly inside a location (child locations and boxes) can have a numbered slot,
printed on its label so a drawer taken out goes back in the right place. A location can
instead have a grid of up to 26 columns by 50 rows: slot numbers then run row by row
from the top left, and are shown and printed as the cell, column letter then row number
(slot 7 in a 5-wide grid is "B2"). Resizing a grid keeps everything in its cell, and is
refused if something would end up outside it; removing the grid keeps the numbers.

A unit two drawers deep is one location holding two, e.g. "Front" and "Back", each with its
own grid. Set Front's "behind" to Back (they must share a parent) and each front drawer's
label names what is in the same cell at the back.

## Organising by scanning

The camera on a phone can put things away by their QR labels:

- **Location first.** On a location's page, **Scan boxes into here** opens the camera. Each box label
  read moves that box straight into the location, or into a shelf or drawer inside it: pick it at the top,
  or scan that shelf's own label. Right after each box, tap its cell on the mini grid (or "No cell"), or
  give it a slot number; scanning the next box just leaves the last one without. **Undo** puts the latest
  box back where it was, in its old slot.
- **Box first.** On a box's page, **Scan its location** (in "Where it lives") opens the camera; scanning a
  shelf, drawer or unit's label moves the box there and then opens its grid, or the slot field.

Every move is in the box's history as usual (an undone move shows as a move there and one back). A label
is read once while it stays in view. Labels printed under an older `PUBLIC_URL` still work: only the
`/box/<code>` or `/location/<code>` part of the link counts. Each dialog also takes the 5-character code
typed in, for when there is no camera.

**The camera needs HTTPS.** Browsers only give a page the camera on `https://` addresses (or `localhost`),
so open the app through Nginx Proxy Manager with a certificate; over plain `http://` on the network the
scanner says so and only typing a code works. QR codes are read by the browser's own `BarcodeDetector`
where it has one (Chrome on Android), otherwise by [ZXing-C++](https://github.com/zxing-cpp/zxing-cpp)
compiled to WebAssembly (`zxing-wasm`; iOS Safari, Firefox): about 1 MB, served by the app itself from
`/zxing/` and fetched the first time the scanner opens.

## Label templates

Templates are rows in the database, edited in Django admin under **Label templates**.
Each has a page size, a label size, and an HTML/CSS body rendered once per label with
`name`, `description`, `code`, `location` (the whole path to where it is), `location_name` (just that
place's own name, e.g. "Front"), `url` and `qr` available, plus the thing's slot in
its parent: `position` (the slot as shown: a number, or the grid cell such as "B3" when the
parent has a grid; empty when it has no slot or is not placed in the grid), `position_in` (where that
slot is: the parent's name, with the grandparent's in front when the parent is a part of a
unit or room, e.g. "Tool unit › Back"), `position_text` (e.g. "Slot 3 in Tool unit" or
"Slot B3 in Tool unit › Back") and `behind` (the names of whatever sits directly behind it,
joined with ", ", e.g. the back drawer behind a front one; empty when nothing is). Boxes and locations share the same
templates. Labels smaller than the page are tiled onto it for cutting.
To support a new stock, add a template with that stock's page size.

The built-ins are for 100×150 mm stock: one full label, three 100×50 strips, six 50×50 squares,
and `150x100-2up`, the sheet turned landscape for two 150×50 strips (the page is 150 wide, so the
print dialog's auto-rotate, or the printer driver, turns it onto the 100×150 stock).

A location can set a **default label template** for what is inside it (the Layout card on its page).
It covers boxes there and further in, and the labels of the drawers or shelves inside it, unless one of
those sets its own; a location's own label follows its parent's default, not its own. Printing preselects
the default (it can still be changed); the PDF always uses the template chosen, since one PDF has one page size.

### Print batch

Labels can be collected to print later in one go: **Add to print batch** on a box's or location's Label
card (with the template chosen there), on the rows of **Print labels › Needs reprinting**, and after adding
several boxes or shelves/drawers (each with the template it would print with now). The batch is kept per
user on the server, so it follows you between phone and desktop. While it holds anything, a bar along
the bottom of every page shows how many labels on how many sheets; open it to change a label's template
or take it out, and **Print** for one PDF of the whole batch. Opening it records each label as printed,
as **Open PDF** does; the batch is left as it is until you clear it.

Labels cut the same way (same page size and label size) share sheets even when their templates differ:
each is rendered by its own template alone and placed in its cell. Same-size stock comes together in the
PDF, each page the size of its stock; when the batch spans several stock sizes, the opened bar also offers
one PDF per size. **Clear** can be undone from the bar for a few seconds, and **Restore last print batch**
on the Print labels page brings the last cleared batch back for 30 days (until the next clear).

`manage.py seed_label_templates --reset` restores the built-in templates,
discarding any edits made to them (but not their QR glyph setting, below). Without `--reset`, existing templates are never
changed, so an upgrade that improves the built-ins does not reach a database that already has them.
Neither ever touches a design made in the label editor.

Rendering a label loads nothing but `data:` URIs (the QR code is one): a template cannot read files on the
server or fetch anything from the network; such an image or stylesheet is simply left out.

### Designing labels

**Print labels › Label designs** (for staff who may change label templates in admin; on a screen at least
900 px wide) lists every template and opens the label editor. A new design starts from a stock (100×150 one
label, three strips, six squares, or two 150×50 strips) with a starter layout of QR code, name,
description, slot badge, location and code. Elements are placed in millimetres from the label's top-left:
QR code, text, and lines or boxes. Text can hold fields in braces — `{name}`, `{description}`, `{code}`,
`{location}`, `{location_name}`, `{position}`, `{position_in}`, `{position_text}`, `{behind}` — and has a size, line height,
letter spacing, bold, italic, capitals, monospace, alignment (across and down), wrap (else one line ending
in "…"), border, corner radius, padding and white-on-black. Any element can be hidden when a field is empty,
e.g. the slot badge when there is no slot. Text that does not fit is cut off at its box: there is no flowing
layout, so check the preview with long names.

The canvas shows one real label rendered by the server exactly as it prints (the first box or location
picked above it), with each element outlined to drag, resize with its handles, or nudge with the arrow keys
(1 mm, Shift 0.1 mm); dragging snaps to 1 mm, Alt moves freely. Delete removes, Ctrl/⌘+D duplicates,
Ctrl/⌘+Z and Shift+Ctrl/⌘+Z undo and redo, Ctrl/⌘+S saves. The page preview beside it tiles all the picked
boxes and locations as the PDF would.

A design is stored as its layout (`LabelTemplate.layout`, see `backend/inventory/label_layout.py`), and its
HTML and CSS are generated from that on every save, so printing, previews and out-of-date tracking treat it
like any other template; saving a change to what it prints flags labels printed with it. Text typed into a
design is always printed as written: it cannot use the template language. Hand-written templates (the
built-ins, and any made in admin) are not editable in the editor; designs cannot be turned into HTML
templates to edit by hand, or the other way round.

### A glyph in the QR code

A template can put a small glyph in the middle of its QR code: a box on box labels, a map pin on location
labels, so the two can be told apart at a glance. It is off unless chosen: **Show a box or pin in the QR
code** in the label editor's design settings, or the same checkbox in admin for hand-written templates
(the built-ins). Templates need no change: `{{ qr }}` carries it.

The glyph sits on a blank patch of whole modules in the middle of the code (5×5 of 33 modules for the URLs
this app prints: 15% of the width), never over the code's finder, timing or alignment patterns. To make up
for it the code uses error correction level Q (H when that fits in the same size) instead of M, which makes
it one size denser (33 modules instead of 29 for a short `PUBLIC_URL`; long ones are already 33). The
patch is kept small enough to use at most 40% of what each error-correction block can fix, leaving as much
spare correction as a plain code has. URLs too long for a version-6 code (about 60 characters) have an
alignment pattern in the middle, so they print without the glyph. With the setting off, codes are exactly
as before. Turning it on or off counts as changing the template, so labels printed before are flagged.

`backend/scripts/qr_glyph_scan_eval.py` measures the cost on simulated thermal prints and phone photos. A
real phone at a normal distance should not notice, but test-scan a printed label of the smallest stock
before relying on it.

### Out-of-date labels

Opening a label PDF counts as printing it: for each box or location the app keeps its latest print,
with the template used and the value of every label field that template actually read (a field read
only inside `{% if %}` counts; one the template never mentions does not). When the label would now
print differently (renamed, moved, a new cell, an ancestor renamed, something new behind it) or the
template has been edited or deleted since, the box or location page says "Label out of date" with
what changed, and the **Print labels** page lists everything to reprint, and everything never printed.
Reading `qr` counts as reading `url`, so changing `PUBLIC_URL` flags every label too. Only edits to a
template's sizes, HTML, CSS or QR glyph setting count as changing it; renaming it, or seeding the built-ins again on
start, does not. Since one PDF has one page size, that list prints one PDF per template: each label
with the template it was last printed with, else its default.
