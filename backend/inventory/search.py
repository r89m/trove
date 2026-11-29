"""Search over boxes and locations: their names and their contents lists.

Two layers, merged:

- Keywords, with SQLite FTS5. Every box, location and item has a row in two FTS tables kept in
  step by SQL triggers (see migration 0005), so edits made anywhere, Django admin included, are
  searchable at once. `inventory_search` is stemmed ("screw" finds "screws"); `inventory_search_words`
  is not, so a half-typed word still matches by prefix ("decorat" finds "decorations").
- Meaning, with a small local embedding model ("scissors" finds a box holding shears). Vectors
  live in the Embedding table; the same triggers delete a vector when its text changes, and
  missing ones are filled in by the next search or by `manage.py rebuild_search_index`, so saving
  never waits for the model. Without the model, search is keyword-only.
"""
import logging
import re
import time
from dataclasses import dataclass, field
from importlib import import_module

from django.conf import settings
from django.db import DatabaseError, connection

from .models import Box, Embedding, Item, Location

log = logging.getLogger(__name__)

# Tuned on a household test set (see README): below this, "related" results are mostly noise.
RELATED_THRESHOLD = 0.73
# And within RELATED_MARGIN of the closest thing of all, so that a query with a strong match
# ("screws": "Wood screws") does not also drag in things that merely look alike ("Shears"). Anything
# closer than RELATED_CEILING counts as that close, so an exact match ("scissors": "Scissors")
# does not hide its synonyms ("Shears").
RELATED_MARGIN = 0.12
RELATED_CEILING = 0.9
RELATED_LIMIT = 5
# Shorter queries are half-typed words, which mean nothing to the model.
RELATED_MIN_LENGTH = 3
# Missing vectors embedded per search, so a search never stalls on a large backlog.
FILL_PER_SEARCH = 200
MAX_TERMS = 8

# FTS rows are keyed by rowid = object id * 4 + kind, so triggers can replace them directly.
KINDS = {"box": 1, "location": 2, "item": 3}
WORD = re.compile(r"[^\W_]+")


# ---------------------------------------------------------------- texts


def box_text(name: str, description: str) -> str:
    return f"{name}. {description}" if description.strip() else name


def item_text(name: str, notes: str) -> str:
    return f"{name}. {notes}" if notes.strip() else name


def current_texts(kind: str, ids=None) -> dict[int, str]:
    """What gets embedded for each box, location or item."""
    if kind == "box":
        rows = Box.objects.values_list("pk", "name", "description")
        make = box_text
    elif kind == "item":
        rows = Item.objects.values_list("pk", "name", "notes")
        make = item_text
    else:
        rows = Location.objects.values_list("pk", "name")
        make = lambda name: name  # noqa: E731
    if ids is not None:
        rows = rows.filter(pk__in=ids)
    return {pk: make(*rest) for pk, *rest in rows}


# ---------------------------------------------------------------- embedder


class FastEmbedEmbedder:
    """The real model, run on the CPU with ONNX. The image downloads it at build time."""

    def __init__(self):
        from fastembed import TextEmbedding  # imported lazily: large, and only needed here

        self.name = settings.SEARCH_MODEL
        self.model = TextEmbedding(
            settings.SEARCH_MODEL, cache_dir=settings.SEARCH_MODEL_DIR, threads=1, local_files_only=True
        )

    def embed(self, texts: list[str]):
        import numpy as np

        vectors = np.array(list(self.model.embed(texts)), dtype=np.float32)
        return vectors / np.linalg.norm(vectors, axis=1, keepdims=True)


_embedders: dict[str, object] = {}


def get_embedder():
    """The configured embedder, loaded once per process; None if there is none or it fails to load."""
    path = settings.SEARCH_EMBEDDER
    if not path:
        return None
    if path not in _embedders:
        try:
            module, cls = path.rsplit(".", 1)
            started = time.monotonic()
            _embedders[path] = getattr(import_module(module), cls)()
            log.info("Loaded search model %s in %.1fs", path, time.monotonic() - started)
        except Exception:
            log.warning("Search model unavailable, searching by keyword only", exc_info=True)
            _embedders[path] = None
    return _embedders[path]


# ---------------------------------------------------------------- vectors


def fill_embeddings(embedder, limit: int | None = None) -> int:
    """Embed what has no vector yet, or one made by another model or from old text. Returns how many."""
    import numpy as np

    Embedding.objects.exclude(model=embedder.name).delete()
    stored = {(k, i): t for k, i, t in Embedding.objects.values_list("kind", "object_id", "text")}
    todo, stale = [], []
    for kind in KINDS:
        for pk, text in current_texts(kind).items():
            old = stored.pop((kind, pk), None)
            if old != text:
                todo.append((kind, pk, text))
                if old is not None:
                    stale.append((kind, pk))
    # Vectors of things that no longer exist (normally deleted by the triggers already).
    stale += list(stored)
    for kind, pk in stale:
        Embedding.objects.filter(kind=kind, object_id=pk).delete()
    todo = todo[:limit] if limit is not None else todo
    for start in range(0, len(todo), 64):
        batch = todo[start : start + 64]
        vectors = embedder.embed([text for _, _, text in batch]).astype(np.float32)
        # Another worker may be filling in the same ones; its vectors are just as good.
        Embedding.objects.bulk_create(
            [
                Embedding(kind=kind, object_id=pk, text=text, model=embedder.name, vector=v.tobytes())
                for (kind, pk, text), v in zip(batch, vectors)
            ],
            ignore_conflicts=True,
        )
    return len(todo)


def _missing_embeddings(model: str) -> bool:
    with connection.cursor() as c:
        for kind in KINDS:
            c.execute(
                f"SELECT 1 FROM inventory_{kind} t LEFT JOIN inventory_embedding e "
                "ON e.kind = %s AND e.object_id = t.id AND e.model = %s WHERE e.id IS NULL LIMIT 1",
                [kind, model],
            )
            if c.fetchone():
                return True
    return False


_vectors: dict = {}


def _load_vectors(model: str):
    import numpy as np

    rows = list(Embedding.objects.filter(model=model).values_list("kind", "object_id", "vector"))
    keys = [(kind, pk) for kind, pk, _ in rows]
    matrix = np.array([np.frombuffer(v, dtype=np.float32) for *_, v in rows], dtype=np.float32)
    return keys, matrix


def _all_vectors(model: str):
    """(keys, matrix) of every stored vector, cached per process until the table changes.

    The cache is keyed on (model, row count, highest id). That pins down what is in the table
    because rows are only ever inserted or deleted, never changed, and the id is AUTOINCREMENT:
    SQLite never hands out an id again, even after the highest row is deleted, so any insert
    raises the highest id and deletes alone lower the count. Every search checks the key, so each
    worker sees the others' changes as soon as they are committed.

    The exception is a rollback, which rolls the id sequence back too, so that rows nobody else
    ever saw can come back with the same ids and different vectors. So the cache only ever holds
    committed data: inside a transaction (a test, or any caller's atomic block) it is not used.
    """
    if not connection.get_autocommit():
        return _load_vectors(model)
    with connection.cursor() as c:
        c.execute("SELECT count(*), max(id) FROM inventory_embedding WHERE model = %s", [model])
        version = (model, *c.fetchone())
    if _vectors.get("version") != version:
        # Loaded after the key was read, so never older than it; if another worker commits in
        # between, the key is merely out of date and the next search loads again.
        keys, matrix = _load_vectors(model)
        _vectors.update(version=version, keys=keys, matrix=matrix)
    return _vectors["keys"], _vectors["matrix"]


# ---------------------------------------------------------------- keyword search


def terms(q: str) -> list[str]:
    """The words of a query. Only letters and digits survive, so nothing typed can break FTS syntax."""
    return [w.lower() for w in WORD.findall(q)][:MAX_TERMS]


def _keyword_rows(term: str) -> dict[tuple[str, int], float]:
    """(kind, id) -> score of every row matching one word, stemmed or as a prefix. Higher is better."""
    found: dict[tuple[str, int], float] = {}
    query = f'"{term}"*'
    with connection.cursor() as c:
        for table in ("inventory_search", "inventory_search_words"):
            # Column weights: the name counts most, then the code, then descriptions and notes.
            try:
                c.execute(
                    f"SELECT kind, object_id, -bm25({table}, 0, 0, 10.0, 2.0, 5.0) FROM {table} "
                    f"WHERE {table} MATCH %s",
                    [query],
                )
            except DatabaseError:
                log.warning("FTS query failed for %r", query, exc_info=True)
                continue
            for kind, pk, score in c.fetchall():
                found[(kind, pk)] = max(found.get((kind, pk), 0.0), score)
    return found


@dataclass
class Hit:
    type: str  # "box" or "location"
    pk: int
    score: float = 0.0
    item_ids: set[int] = field(default_factory=set)
    related: bool = False


def _owners(item_ids) -> dict[int, tuple[str, int]]:
    return {
        pk: ("box", box_id) if box_id else ("location", location_id)
        for pk, box_id, location_id in Item.objects.filter(pk__in=item_ids).values_list("pk", "box_id", "location_id")
    }


def _keyword_hits(q: str, parents: dict[int, int | None], box_locations: dict[int, int | None]) -> list[Hit]:
    words = terms(q)
    if not words:
        return []
    per_word = [_keyword_rows(w) for w in words]
    owners = _owners({pk for rows in per_word for kind, pk in rows if kind == "item"})

    def ancestors(owner: tuple[str, int]) -> list[int]:
        node = box_locations.get(owner[1]) if owner[0] == "box" else parents.get(owner[1])
        found, seen = [], set()
        while node is not None and node not in seen:
            seen.add(node)
            found.append(node)
            node = parents.get(node)
        return found

    # Per word: what each box or location scored itself or through its contents.
    direct: list[dict[tuple[str, int], float]] = []
    items: dict[tuple[str, int], set[int]] = {}
    for rows in per_word:
        scores: dict[tuple[str, int], float] = {}
        for (kind, pk), score in rows.items():
            owner = owners.get(pk) if kind == "item" else (kind, pk)
            if owner is None:
                continue
            scores[owner] = max(scores.get(owner, 0.0), score)
            if kind == "item":
                items.setdefault(owner, set()).add(pk)
        direct.append(scores)

    hits = []
    for owner in set().union(*direct):
        total = 0.0
        for rows, scores in zip(per_word, direct):
            if owner in scores:
                total += scores[owner]
            else:
                # A word can also name where it is: "garage drill" is the drill in the garage.
                around = [rows[("location", a)] for a in ancestors(owner) if ("location", a) in rows]
                if not around:
                    break
                total += max(around) / 4
        else:
            hits.append(Hit(owner[0], owner[1], total, items.get(owner, set())))

    # An exact code beats everything: it is what a label says.
    code = q.strip().upper()
    for model, kind in ((Box, "box"), (Location, "location")):
        for pk in model.objects.filter(code=code).values_list("pk", flat=True):
            hit = next((h for h in hits if (h.type, h.pk) == (kind, pk)), None)
            if hit is None:
                hits.append(hit := Hit(kind, pk))
            hit.score += 1000
    # Ties in a fixed order, not that of the set they came from (which varies with PYTHONHASHSEED).
    hits.sort(key=lambda h: (-h.score, h.type, h.pk))
    return hits


# ---------------------------------------------------------------- related (by meaning)


def _related_hits(q: str, exclude: set[tuple[str, int]]) -> list[Hit]:
    """Boxes and locations whose own text or contents are close in meaning to `q`, closest first."""
    if len(q.strip()) < RELATED_MIN_LENGTH:
        return []
    embedder = get_embedder()
    if embedder is None:
        return []
    try:
        if _missing_embeddings(embedder.name):
            fill_embeddings(embedder, limit=FILL_PER_SEARCH)
        keys, matrix = _all_vectors(embedder.name)
        if not keys:
            return []
        similarity = matrix @ embedder.embed([q.strip()])[0]
    except Exception:
        log.warning("Related search failed, showing keyword results only", exc_info=True)
        return []
    cut = max(RELATED_THRESHOLD, min(float(similarity.max()), RELATED_CEILING) - RELATED_MARGIN)
    close = [(keys[i], float(similarity[i])) for i in (similarity >= cut).nonzero()[0]]
    owners = _owners([pk for (kind, pk), _ in close if kind == "item"])
    hits: dict[tuple[str, int], Hit] = {}
    for (kind, pk), score in close:
        owner = owners.get(pk) if kind == "item" else (kind, pk)
        if owner is None or owner in exclude:
            continue
        hit = hits.setdefault(owner, Hit(owner[0], owner[1], related=True))
        hit.score = max(hit.score, score)
        if kind == "item":
            hit.item_ids.add(pk)
    return sorted(hits.values(), key=lambda h: (-h.score, h.type, h.pk))


# ---------------------------------------------------------------- search


def search(q: str, within: set[int] | None = None) -> list[Hit]:
    """Boxes and locations matching `q`: keyword hits by rank, then up to RELATED_LIMIT related ones.

    `within`, if given, is the set of location ids to search in (a location and everything below it).
    """
    parents = dict(Location.objects.values_list("pk", "parent_id"))
    box_locations = dict(Box.objects.values_list("pk", "location_id"))

    def inside(hit: Hit) -> bool:
        if within is None:
            return True
        return (box_locations.get(hit.pk) if hit.type == "box" else hit.pk) in within

    keyword = [h for h in _keyword_hits(q, parents, box_locations) if inside(h)]
    # Neither a keyword hit again, nor a place that merely holds one (the garage, for the drill in it).
    seen = {(h.type, h.pk) for h in keyword}
    for hit in keyword:
        node = box_locations.get(hit.pk) if hit.type == "box" else parents.get(hit.pk)
        while node is not None and ("location", node) not in seen:
            seen.add(("location", node))
            node = parents.get(node)
    related = [h for h in _related_hits(q, seen) if inside(h)][:RELATED_LIMIT]
    return keyword + related


# ---------------------------------------------------------------- index tables and triggers

FTS_TABLES = {
    "inventory_search": "porter unicode61 remove_diacritics 2",
    "inventory_search_words": "unicode61 remove_diacritics 2",
}
# kind -> (table, columns that are searched as name, body, code; columns embedded)
SOURCES = {
    "box": ("inventory_box", ("name", "description", "code"), ("name", "description")),
    "location": ("inventory_location", ("name", "''", "code"), ("name",)),
    "item": ("inventory_item", ("name", "notes", "''"), ("name", "notes")),
}


FTS_COLUMNS = "rowid, kind, object_id, name, body, code"


def _fts_values(kind: str, row: str) -> str:
    """The FTS columns for a source row, as SQL expressions on `row` (new, old or the table)."""
    col = lambda c: c if c == "''" else f"{row}.{c}"  # noqa: E731
    return ", ".join([f"{row}.id * 4 + {KINDS[kind]}", f"'{kind}'", f"{row}.id", *map(col, SOURCES[kind][1])])


def install() -> None:
    """Create the FTS tables and the triggers that keep them (and the vectors) in step, then fill them.

    Idempotent. Run by the migration and by `rebuild_search_index` on every start, because SQLite
    drops a table's triggers when a later migration rebuilds that table.
    """
    with connection.cursor() as c:
        for table, tokenize in FTS_TABLES.items():
            c.execute(
                f"CREATE VIRTUAL TABLE IF NOT EXISTS {table} USING fts5("
                f"kind UNINDEXED, object_id UNINDEXED, name, body, code, tokenize = '{tokenize}')"
            )
        for kind, (source, searched, embedded) in SOURCES.items():
            key = f"old.id * 4 + {KINDS[kind]}"
            inserts = " ".join(f"INSERT INTO {t}({FTS_COLUMNS}) VALUES ({_fts_values(kind, 'new')});" for t in FTS_TABLES)
            deletes = " ".join(f"DELETE FROM {t} WHERE rowid = {key};" for t in FTS_TABLES)
            drop_vector = f"DELETE FROM inventory_embedding WHERE kind = '{kind}' AND object_id = old.id"
            changed = " OR ".join(f"old.{c} IS NOT new.{c}" for c in embedded)
            columns = ", ".join(c for c in searched if c != "''")
            c.execute(f"CREATE TRIGGER IF NOT EXISTS {source}_search_insert AFTER INSERT ON {source} BEGIN {inserts} END")
            c.execute(
                f"CREATE TRIGGER IF NOT EXISTS {source}_search_update AFTER UPDATE OF {columns} ON {source} "
                f"BEGIN {deletes} {inserts} {drop_vector} AND ({changed}); END"
            )
            c.execute(
                f"CREATE TRIGGER IF NOT EXISTS {source}_search_delete AFTER DELETE ON {source} "
                f"BEGIN {deletes} {drop_vector}; END"
            )
        for table in FTS_TABLES:
            c.execute(f"DELETE FROM {table}")
            for kind, (source, *_) in SOURCES.items():
                c.execute(f"INSERT INTO {table}({FTS_COLUMNS}) SELECT {_fts_values(kind, source)} FROM {source}")


def uninstall() -> None:
    with connection.cursor() as c:
        for source, *_ in SOURCES.values():
            for event in ("insert", "update", "delete"):
                c.execute(f"DROP TRIGGER IF EXISTS {source}_search_{event}")
        for table in FTS_TABLES:
            c.execute(f"DROP TABLE IF EXISTS {table}")
