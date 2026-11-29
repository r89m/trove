# Storage

Household storage manager: rooms → units → boxes, QR labels, photos of box contents,
a searchable contents list, and secret read-only share links.

- `backend/` – Django + Django Ninja API, label PDFs (WeasyPrint), share-link pages.
- `frontend/` – Angular app. `src/app/api/` is generated from `openapi.json`; do not edit it.
- `compose.yaml` – two containers, `web` (nginx + Angular) and `api` (Django), on one origin.

## Run it

    cp .env.example .env      # set SECRET_KEY and PUBLIC_URL
    docker compose up -d --build

Point Nginx Proxy Manager at `PORT` (default 8080). The first visit asks you to create
the admin account. Add further users in Django admin at `/admin/`.

`PUBLIC_URL` is encoded in every QR label, so settle on it before printing.
All data (SQLite database and photos) lives in the `data` volume.

## Develop

    cd backend  && DEBUG=1 uv run python manage.py migrate && DEBUG=1 uv run python manage.py seed_label_templates
    cd backend  && DEBUG=1 uv run python manage.py runserver      # API on :8000
    cd frontend && npm start                                      # app on :4200, proxies to :8000

Label PDFs need Pango on the host (`brew install pango`); everything else runs without it.

After changing the API, regenerate the schema and the Angular client:

    cd backend  && DEBUG=1 uv run python manage.py export_openapi_schema --api inventory.api.api --indent 2 > ../openapi.json
    cd frontend && npm run api

Tests: `cd backend && DEBUG=1 uv run python manage.py test`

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

Turn it on by setting a token in `.env` and restarting (`docker compose up -d`):

    MCP_TOKEN=...             # generate with: openssl rand -hex 32

Without `MCP_TOKEN` the endpoint does not exist (404). The server is at `<PUBLIC_URL>/api/mcp`
(Streamable HTTP; plain JSON responses, no sessions; both the current stateless protocol,
2026-07-28, and the older `initialize`-handshake versions 2025-03-26 to 2025-11-25). Point any MCP
client at it with the token as a bearer header, e.g.:

    {
      "mcpServers": {
        "storage": {
          "type": "http",
          "url": "https://storage.example.com/api/mcp",
          "headers": { "Authorization": "Bearer <MCP_TOKEN>" }
        }
      }
    }

The URL is only as reachable as the app itself: on your network, or through whatever remote access
you already use for it. Anyone with the token can read the whole inventory, so treat it like a
password; requests from a browser on another site are refused.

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

## Label templates

Templates are rows in the database, edited in Django admin under **Label templates**.
Each has a page size, a label size, and an HTML/CSS body rendered once per label with
`name`, `description`, `code`, `location`, `url` and `qr` available, plus the thing's slot in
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

`manage.py seed_label_templates --reset` restores the built-in templates,
discarding any edits made to them. Without `--reset`, existing templates are never
changed, so an upgrade that improves the built-ins does not reach a database that already has them.
