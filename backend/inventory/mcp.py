"""A read-only MCP server, so a local LLM can read the inventory and answer "where are my scissors?".

Transport: MCP Streamable HTTP at /api/mcp, implemented directly in one Django view rather than
with the official SDK, whose server side is async (ASGI) while this app runs under sync gunicorn
workers. The view is stateless and only ever answers with plain `application/json` (no SSE
stream, no sessions), which is a complete, valid subset of the transport for a server that only
has tools and never needs to talk first. It is dual-era:

- Modern (2026-07-28): every request carries its protocol version and client capabilities in
  `params._meta`, mirrored in the `MCP-Protocol-Version`, `Mcp-Method` and `Mcp-Name` headers,
  which must match. `server/discover` describes the server.
- Legacy (2025-03-26 to 2025-11-25): an `initialize` handshake first, then `MCP-Protocol-Version`
  on later requests (absent means 2025-03-26). No `Mcp-Session-Id` is issued, so there is no
  session to end.

GET and DELETE get 405, as both eras allow for a server without a standalone stream or sessions.
JSON-RPC batches are refused (removed in 2025-06-18; never part of the modern era).

Auth is a bearer token: a user's personal access token (made in the app, stored hashed; requests
are then that user's), or the legacy system-wide MCP_TOKEN. The endpoint exists (otherwise 404)
while either could work: MCP_TOKEN is set, or some active user has an unrevoked personal token.
Tokens are never logged.
"""
import base64
import binascii
import hmac
import json
from collections import defaultdict
from urllib.parse import urlsplit

from django.conf import settings
from django.http import HttpResponse, JsonResponse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt

from .api import SLOT_ITEM_PREVIEW, _boxes, _location, _slots, search_results
from .models import (
    AccessToken,
    Box,
    Item,
    Location,
    MoveEvent,
    same_cell,
    things_behind,
    things_in_front,
)

MODERN_VERSIONS = ("2026-07-28",)
LEGACY_VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26")
SUPPORTED_VERSIONS = (*MODERN_VERSIONS, *LEGACY_VERSIONS)
# What an older client is assumed to speak when it sends no MCP-Protocol-Version (spec: MAY).
DEFAULT_LEGACY_VERSION = "2025-03-26"

META_VERSION = "io.modelcontextprotocol/protocolVersion"
META_CAPABILITIES = "io.modelcontextprotocol/clientCapabilities"
META_SERVER_INFO = "io.modelcontextprotocol/serverInfo"

SERVER_INFO = {"name": "trove", "title": "Trove household inventory", "version": "0.1.0"}

PARSE_ERROR = -32700
INVALID_REQUEST = -32600
METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602
HEADER_MISMATCH = -32020
UNSUPPORTED_VERSION = -32022

# How long a modern client may cache tools/list and server/discover. The tools only change with
# an upgrade; "private" because the answers sit behind a token.
CACHE = {"ttlMs": 3_600_000, "cacheScope": "private"}

INSTRUCTIONS = """\
Read-only access to a household storage inventory. Nothing can be changed through this server.

Data model:
- Locations are fixed places, nested: room > unit (cabinet, shelving, drawer unit) > drawer or \
shelf > ... Their path is written "Garage › Tool unit › Drawer 2".
- Boxes are movable containers sitting in a location (or in no location yet).
- Boxes and locations both have contents lists (items, with quantity and notes) and a permanent \
5-character code such as "K7M2Q", printed on their QR label. Use codes to fetch details.
- Things inside a location can have a slot: a number (slot 3), or a grid cell when the location \
has a grid, written column letter then row number from the top left ("cell B2").
- A unit two drawers deep has a Front and a Back location; "behind" names what is in the same \
cell at the back.

How to answer "where is X?": search first if X is a specific word likely to be written down. \
Search matches words and close synonyms only, so if it finds nothing, or X is a category \
("first aid", "baking stuff"), call list_inventory and reason over the whole contents yourself. \
Tell the user the location path, the box name and code, and the slot or cell, and give the \
box's link from get_box when useful."""

READ_ONLY = {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False}
CODE_SCHEMA = {
    "type": "string",
    "description": 'The 5-character code, e.g. "K7M2Q" (case does not matter).',
    "minLength": 1,
    "maxLength": 16,
}

TOOLS = [
    {
        "name": "list_inventory",
        "title": "List the whole inventory",
        "description": (
            "Return the ENTIRE inventory as compact text: every room, unit, drawer and shelf with "
            "its code, and every box with its code, slot, description and full contents list. "
            "Use this for 'where is X?' when search finds nothing or X is a category or a vague "
            "description (e.g. 'first aid stuff', 'something to cut with'), and for overviews "
            "such as 'what is in the garage?'. Read it and reason over it yourself."
        ),
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
        "annotations": READ_ONLY,
    },
    {
        "name": "search",
        "title": "Search the inventory",
        "description": (
            "Find boxes and locations by word: matches names, descriptions, codes and contents "
            "lists by word prefix and stem ('screw' finds 'Wood screws'), plus a few 'related' "
            "results that are close in meaning ('scissors' finds 'shears'). Returns where each "
            "hit is and which items matched. Use short queries of one or two words. It does NOT "
            "understand categories ('first aid' will not find plasters): if nothing useful comes "
            "back, call list_inventory instead."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "One or two words, e.g. 'scissors' or 'garage drill'.",
                    "minLength": 1,
                },
                "within": {
                    **CODE_SCHEMA,
                    "description": "Optional location code: only search that location and what is inside it.",
                },
            },
            "required": ["query"],
            "additionalProperties": False,
        },
        "annotations": READ_ONLY,
    },
    {
        "name": "get_box",
        "title": "Get a box by code",
        "description": (
            "Full detail of one BOX by its code: where it is (location path and slot or grid "
            "cell), what sits behind or in front of it, its complete contents list, photo "
            "captions, its history of moves, and a link to it in the app to give the user. "
            "Box codes appear in search and list_inventory results."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {"code": CODE_SCHEMA},
            "required": ["code"],
            "additionalProperties": False,
        },
        "annotations": READ_ONLY,
    },
    {
        "name": "get_location",
        "title": "Get a location by code",
        "description": (
            "Full detail of one LOCATION (room, unit, drawer or shelf) by its code: its path, "
            "slot in its parent, grid, its own contents list, and everything directly inside it "
            "(drawers, shelves and boxes, in physical order, with a preview of their contents), "
            "plus a link to it in the app. Use get_box for a box's full contents."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {"code": CODE_SCHEMA},
            "required": ["code"],
            "additionalProperties": False,
        },
        "annotations": READ_ONLY,
    },
]


class RpcError(Exception):
    def __init__(self, code: int, message: str, status: int = 200, data=None):
        super().__init__(message)
        self.code, self.message, self.status, self.data = code, message, status, data


class ToolError(Exception):
    """Reported to the model as a tool result with isError, so it can correct itself."""


# ---------------------------------------------------------------- formatting


def _qty(item) -> str:
    text = item.name if item.quantity == 1 else f"{item.name} x{item.quantity}"
    return f"{text} ({item.notes})" if item.notes.strip() else text


def _items_text(items) -> str:
    return "; ".join(_qty(i) for i in items) if items else "empty"


def _slot_text(parent: Location | None, position: int | None) -> str:
    if parent is None or position is None:
        return ""
    name = parent.slot_name(position)
    if name is None:
        return ""
    return f"cell {name}" if parent.has_grid else f"slot {name}"


def _when(dt) -> str:
    return timezone.localtime(dt).strftime("%Y-%m-%d %H:%M") if dt else "never"


def _names(things) -> str:
    return ", ".join(f"{t.name} [{t.code}]" for t in things)


# ---------------------------------------------------------------- tools


def list_inventory() -> str:
    """The whole inventory in a few queries, as indented text."""
    locations = list(Location.objects.all())  # already in sibling order
    boxes = list(Box.objects.all())
    by_id = {l.pk: l for l in locations}
    items = defaultdict(list)
    for item in Item.objects.all():
        items[("box", item.box_id) if item.box_id else ("location", item.location_id)].append(item)

    children, boxes_in = defaultdict(list), defaultdict(list)
    at = defaultdict(list)  # (location id, position) -> names of what sits there, for "behind"
    for l in locations:
        children[l.parent_id if l.parent_id in by_id else None].append(l)
        if l.parent_id and l.position is not None:
            at[(l.parent_id, l.position)].append(l.name)
    for b in boxes:
        boxes_in[b.location_id if b.location_id in by_id else None].append(b)
        if b.location_id and b.position is not None:
            at[(b.location_id, b.position)].append(b.name)

    def behind(parent: Location | None, position: int | None) -> list[str]:
        back = by_id.get(parent.behind_id) if parent and parent.behind_id else None
        target = same_cell(parent, back, position) if back else None
        return sorted(at.get((back.pk, target), []), key=str.lower) if target else []

    def details(parent, thing, extra: list[str]) -> str:
        parts = [p for p in (_slot_text(parent, thing.position), *extra) if p]
        if names := behind(parent, thing.position):
            parts.append(f"behind it: {', '.join(names)}")
        return f" ({'; '.join(parts)})" if parts else ""

    count = sum(len(v) for v in items.values())
    lines = [
        f"Inventory: {len(locations)} locations, {len(boxes)} boxes, {count} items.",
        ("Format: [CODE] name (kind; slot or grid cell in its parent; what sits behind it). Indented lines "
        "are inside the line above; after the colon is the contents list. 'x3' is a quantity; notes are in brackets."),
    ]

    def box_line(depth: int, parent: Location | None, b: Box) -> None:
        extra = [f'"{b.description.strip()}"'] if b.description.strip() else []
        lines.append(f"{'  ' * depth}[{b.code}] BOX {b.name}{details(parent, b, extra)}: "
                     f"{_items_text(items[('box', b.pk)])}")

    seen = set()

    def walk(l: Location, depth: int) -> None:
        if l.pk in seen:
            return
        seen.add(l.pk)
        parent = by_id.get(l.parent_id)
        extra = [l.kind]
        if l.has_grid:
            extra.append(f"grid {l.grid_columns} wide x {l.grid_rows} high")
        if l.behind_id in by_id:
            extra.append(f"in front of {by_id[l.behind_id].name}")
        own = items[("location", l.pk)]
        lines.append(f"{'  ' * depth}[{l.code}] {l.name}{details(parent, l, extra)}"
                     + (f": {_items_text(own)}" if own else ""))
        # Child locations and boxes in physical order, as in the app.
        inside = [(c.position, c.name.lower(), 0, c) for c in children[l.pk]]
        inside += [(b.position, b.name.lower(), 1, b) for b in boxes_in[l.pk]]
        inside.sort(key=lambda t: (t[0] is None, t[0] or 0, t[1], t[2]))
        for *_, thing in inside:
            if isinstance(thing, Box):
                box_line(depth + 1, l, thing)
            else:
                walk(thing, depth + 1)

    for root in children[None]:
        walk(root, 0)
    if boxes_in[None]:
        lines.append("Boxes with no location:")
        for b in boxes_in[None]:
            box_line(1, None, b)
    return "\n".join(lines)


def search(query: str, within: str | None = None) -> str:
    location = None
    if within:
        location = Location.objects.filter(code=within.strip().upper()).first()
        if location is None:
            raise ToolError(f"No location has the code {within!r}. Leave 'within' out to search everything.")
    hits = search_results(query, set(location.descendant_ids()) if location else None)
    scope = f" in {location.path}" if location else ""
    if not hits:
        return (f"No matches for {query!r}{scope}. Search only matches words and close synonyms; "
                "call list_inventory and look through the contents yourself.")
    lines = [f"{len(hits)} result(s) for {query!r}{scope}:"]
    for h in hits:
        where = h["location_path"] or "no location"
        if h["grid_ref"]:
            where += f", cell {h['grid_ref']}"
        elif h["position"] is not None:
            where += f", slot {h['position']}"
        label = "BOX" if h["type"] == "box" else h["kind"]
        line = f"[{h['code']}] {label} {h['name']} - in {where}"
        if h["description"].strip():
            line += f' - "{h["description"].strip()}"'
        if h["matched_items"]:
            line += f" - matching contents: {'; '.join(h['matched_items'])}"
        if h["related"]:
            line += " - (related by meaning, not an exact word match)"
        lines.append(line)
    return "\n".join(lines)


def _not_found(kind: str, code: str) -> ToolError:
    other = Location if kind == "box" else Box
    if other.objects.filter(code=code).exists():
        hint = f" {code} is a {'location; use get_location' if kind == 'box' else 'box; use get_box'}."
    else:
        hint = " Codes are 5 characters, e.g. K7M2Q; find them with search or list_inventory."
    return ToolError(f"No {kind} has the code {code!r}.{hint}")


def get_box(code: str) -> str:
    code = code.strip().upper()
    box = _boxes().prefetch_related("items").filter(code=code).first()
    if box is None:
        raise _not_found("box", code)
    place = box.location
    lines = [f"BOX {box.name} [{box.code}]", f"Link: {box.url}"]
    if box.description.strip():
        lines.append(f"Description: {box.description.strip()}")
    if place:
        slot = _slot_text(place, box.position)
        lines.append(f"Location: {place.path} [{place.code}]" + (f", {slot}" if slot else ""))
    else:
        lines.append("Location: none (not put away anywhere)")
    if behind := things_behind(place, box.position):
        lines.append(f"Behind it: {_names(behind)}")
    if in_front := things_in_front(place, box.position):
        lines.append(f"In front of it: {_names(in_front)}")
    items = list(box.items.all())
    lines.append(f"Contents ({len(items)}):" if items else "Contents: empty (or never listed)")
    lines += [f"- {_qty(i)}" for i in items]
    photos = list(box.photos.all())
    if photos:
        captions = [p.caption.strip() for p in photos if p.caption.strip()]
        lines.append(f"Photos: {len(photos)}" + (f" ({'; '.join(captions)})" if captions else ""))
    lines.append(f"Contents last checked: {_when(box.last_verified_at)}; record created {_when(box.created_at)}, "
                 f"updated {_when(box.updated_at)}")
    moves = list(MoveEvent.objects.filter(box=box).select_related("moved_by")[:20])
    if moves:
        lines.append("Moves, newest first:")
        for m in moves:
            who = f" by {m.moved_by.username}" if m.moved_by else ""
            lines.append(f"- {_when(m.moved_at)}: {m.from_path or 'nowhere'} -> {m.to_path or 'nowhere'}{who}")
    return "\n".join(lines)


def get_location(code: str) -> str:
    code = code.strip().upper()
    if not Location.objects.filter(code=code).exists():
        raise _not_found("location", code)
    location = _location(code)
    parent = location.parent
    lines = [f"{location.kind.upper()} {location.name} [{location.code}]", f"Link: {location.url}",
             f"Path: {location.path}"]
    if parent:
        slot = _slot_text(parent, location.position)
        lines.append(f"Inside: {parent.path} [{parent.code}]" + (f", {slot}" if slot else ""))
    if location.has_grid:
        lines.append(f"Grid: {location.grid_columns} columns (A-{chr(64 + location.grid_columns)}) x "
                     f"{location.grid_rows} rows; cells are column letter then row number from the top left")
    if location.behind:
        lines.append(f"Behind it: {location.behind.name} [{location.behind.code}] (same cells at the back)")
    in_front = list(location.in_front.all())
    if in_front:
        lines.append(f"In front of it: {_names(in_front)}")
    if behind := things_behind(parent, location.position):
        lines.append(f"Behind its slot: {_names(behind)}")
    items = list(location.items.all())
    if items:
        lines.append(f"Its own contents ({len(items)}):")
        lines += [f"- {_qty(i)}" for i in items]
    photos = list(location.photos.all())
    if photos:
        captions = [p.caption.strip() for p in photos if p.caption.strip()]
        lines.append(f"Photos: {len(photos)}" + (f" ({'; '.join(captions)})" if captions else ""))
    slots = _slots(location)
    total = Box.objects.filter(location_id__in=location.descendant_ids()).count()
    lines.append(f"Directly inside ({len(slots)}), in physical order; {total} box(es) anywhere inside:"
                 if slots else "Nothing else is inside it.")
    for s in slots:
        where = f"cell {s['grid_ref']}" if s["grid_ref"] else (f"slot {s['position']}" if s["position"] else "")
        label = "BOX" if s["type"] == "box" else s["kind"]
        line = f"- [{s['code']}] {label} {s['name']}" + (f" ({where})" if where else "")
        if s["item_count"]:
            more = s["item_count"] - len(s["item_names"])
            line += f": {'; '.join(s['item_names'])}" + (f" +{more} more" if more > 0 else "")
        elif s["type"] == "box":
            line += ": empty"
        if s.get("box_count"):
            line += f" [{s['box_count']} box(es) inside]"
        lines.append(line)
    if any(s["item_count"] > SLOT_ITEM_PREVIEW for s in slots):
        lines.append("Use get_box / get_location on a code for its full contents.")
    return "\n".join(lines)


def _code_arg(args: dict) -> str:
    code = args.get("code")
    if not isinstance(code, str) or not code.strip():
        raise ToolError("Give 'code', the 5-character code of the box or location, e.g. K7M2Q.")
    return code


def _call(name: str, args: dict) -> str:
    if name == "list_inventory":
        return list_inventory()
    if name == "search":
        query, within = args.get("query"), args.get("within")
        if not isinstance(query, str) or not query.strip():
            raise ToolError("Give 'query', one or two words to look for.")
        if within is not None and not isinstance(within, str):
            raise ToolError("'within' must be a location code.")
        return search(query, within)
    if name == "get_box":
        return get_box(_code_arg(args))
    return get_location(_code_arg(args))


def call_tool(params: dict) -> dict:
    name, args = params.get("name"), params.get("arguments") or {}
    if not isinstance(name, str) or name not in {t["name"] for t in TOOLS}:
        raise RpcError(INVALID_PARAMS, f"Unknown tool: {name!r}")
    if not isinstance(args, dict):
        raise RpcError(INVALID_PARAMS, "arguments must be an object")
    try:
        return {"content": [{"type": "text", "text": _call(name, args)}], "isError": False}
    except ToolError as e:
        return {"content": [{"type": "text", "text": str(e)}], "isError": True}


# ---------------------------------------------------------------- transport


def _error(code: int, message: str, request_id=None, status: int = 200, data=None) -> JsonResponse:
    error = {"code": code, "message": message}
    if data is not None:
        error["data"] = data
    return JsonResponse({"jsonrpc": "2.0", "id": request_id, "error": error}, status=status)


def _origin_ok(origin: str | None) -> bool:
    """Browsers send Origin; a page on another site must not reach this (DNS rebinding)."""
    if origin is None:
        return True  # not a browser: MCP clients, curl
    allowed = {f"{u.scheme}://{u.netloc}".lower() for u in map(urlsplit, [settings.PUBLIC_URL, *settings.EXTRA_ORIGINS])}
    return origin.rstrip("/").lower() in allowed


def _enabled() -> bool:
    return bool(settings.MCP_TOKEN) or AccessToken.objects.usable().exists()


def _authorised(request) -> bool:
    """Checks the bearer token; a personal one makes the request its owner's (request.user)."""
    scheme, _, token = request.headers.get("Authorization", "").partition(" ")
    token = token.strip()
    if scheme.lower() != "bearer" or not token:
        return False
    if settings.MCP_TOKEN and hmac.compare_digest(token.encode(), settings.MCP_TOKEN.encode()):
        return True
    record = AccessToken.authenticate(token)
    if record is None:
        return False
    request.user = record.owner
    return True


def _decode_header(value: str | None) -> str | None:
    """Undo the spec's `=?base64?...?=` wrapping of header values that are not plain ASCII."""
    if value and value.startswith("=?base64?") and value.endswith("?="):
        try:
            return base64.b64decode(value[9:-2], validate=True).decode()
        except (binascii.Error, UnicodeDecodeError):
            return None
    return value


def _check_modern(request, message: dict, meta: dict) -> str:
    """Validate a 2026-07-28 request's envelope and mirrored headers; returns its version."""
    version = meta[META_VERSION]
    if not isinstance(meta.get(META_CAPABILITIES), dict):
        raise RpcError(INVALID_PARAMS, f"params._meta must carry {META_CAPABILITIES!r}", 400)
    header = request.headers.get("MCP-Protocol-Version")
    if header is None or header != version:
        raise RpcError(HEADER_MISMATCH, "MCP-Protocol-Version header does not match params._meta", 400)
    method = message["method"]
    if request.headers.get("Mcp-Method") != method:
        raise RpcError(HEADER_MISMATCH, "Mcp-Method header does not match the request's method", 400)
    if method == "tools/call":
        name = message["params"].get("name")
        if _decode_header(request.headers.get("Mcp-Name")) != name:
            raise RpcError(HEADER_MISMATCH, "Mcp-Name header does not match the tool name", 400)
    if version not in MODERN_VERSIONS:
        raise RpcError(UNSUPPORTED_VERSION, "Unsupported protocol version", 400,
                       {"supported": list(SUPPORTED_VERSIONS), "requested": version})
    return version


def _legacy_version(request) -> str:
    header = request.headers.get("MCP-Protocol-Version")
    if header is None:
        return DEFAULT_LEGACY_VERSION
    if header in LEGACY_VERSIONS:
        return header
    if header in MODERN_VERSIONS:
        raise RpcError(HEADER_MISMATCH, f"MCP-Protocol-Version is {header} but params._meta has no "
                       f"{META_VERSION!r}", 400)
    raise RpcError(UNSUPPORTED_VERSION, "Unsupported protocol version", 400,
                   {"supported": list(SUPPORTED_VERSIONS), "requested": header})


def _initialize(params: dict) -> dict:
    requested = params.get("protocolVersion")
    return {
        "protocolVersion": requested if requested in LEGACY_VERSIONS else LEGACY_VERSIONS[0],
        "capabilities": {"tools": {"listChanged": False}},
        "serverInfo": SERVER_INFO,
        "instructions": INSTRUCTIONS,
    }


def _dispatch(method: str, params: dict, modern: bool) -> dict:
    if method == "tools/list":
        return {"tools": TOOLS, **(CACHE if modern else {})}
    if method == "tools/call":
        return call_tool(params)
    if modern and method == "server/discover":
        return {"supportedVersions": list(SUPPORTED_VERSIONS), "capabilities": {"tools": {}},
                "instructions": INSTRUCTIONS, **CACHE}
    if not modern and method == "initialize":
        return _initialize(params)
    if not modern and method == "ping":
        return {}
    raise RpcError(METHOD_NOT_FOUND, f"Method not found: {method}", 404 if modern else 200)


@csrf_exempt
def endpoint(request):
    if not _enabled():
        return HttpResponse(status=404)
    if not _origin_ok(request.headers.get("Origin")):
        return _error(INVALID_REQUEST, "Origin not allowed", status=403)
    if not _authorised(request):
        response = HttpResponse("Missing or wrong bearer token", status=401, content_type="text/plain")
        response["WWW-Authenticate"] = 'Bearer realm="trove-mcp"'
        return response
    if request.method != "POST":
        # No standalone SSE stream and no sessions to end, so GET and DELETE are not offered.
        response = HttpResponse(status=405)
        response["Allow"] = "POST"
        return response
    if request.content_type != "application/json":
        return _error(INVALID_REQUEST, "Content-Type must be application/json", status=415)

    try:
        message = json.loads(request.body)
    except (ValueError, UnicodeDecodeError):
        return _error(PARSE_ERROR, "Parse error: the body is not valid JSON", status=400)
    if isinstance(message, list):
        return _error(INVALID_REQUEST, "JSON-RPC batches are not supported: send one message per POST", status=400)
    if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
        return _error(INVALID_REQUEST, "Not a JSON-RPC 2.0 message", status=400)

    if "method" not in message:
        # A response to us: we never send requests, but accepting it is harmless.
        if "result" in message or "error" in message:
            return HttpResponse(status=202)
        return _error(INVALID_REQUEST, "Not a JSON-RPC 2.0 message", status=400)
    method, params = message["method"], message.get("params", {})
    if not isinstance(method, str) or not isinstance(params, dict):
        return _error(INVALID_REQUEST, "method must be a string and params an object", message.get("id"), 400)
    if "id" not in message:
        return HttpResponse(status=202)  # a notification, e.g. notifications/initialized
    request_id = message["id"]
    if not isinstance(request_id, (str, int)) or isinstance(request_id, bool):
        return _error(INVALID_REQUEST, "id must be a string or a number", status=400)

    meta = params.get("_meta")
    modern = isinstance(meta, dict) and META_VERSION in meta and method != "initialize"
    try:
        if modern:
            _check_modern(request, message, meta)
        elif method != "initialize":
            _legacy_version(request)
        result = _dispatch(method, params, modern)
    except RpcError as e:
        return _error(e.code, e.message, request_id, e.status, e.data)
    if modern:
        result = {"resultType": "complete", **result, "_meta": {META_SERVER_INFO: SERVER_INFO}}
    return JsonResponse({"jsonrpc": "2.0", "id": request_id, "result": result})
