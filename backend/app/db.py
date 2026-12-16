"""Firestore data access.

One collection per entity (see schema.py), one document per row, document id = row id. Rows come back as plain
dicts shaped like before: `id` included, timestamps as ISO-8601 UTC strings ("2026-01-31T10:00:00Z"), booleans
as bool, *_json fields as JSON text.

Query helpers take equality filters as keyword arguments and other filters as (field, op, value) tuples:

    db.find("calls", ("started_at", ">=", since), tenant_id=tid, order="-started_at", limit=20)

Ordering: with `limit`/`offset` the query is ordered by Firestore (a composite index may be needed - see
firestore.indexes.json); without them all matching documents are read and sorted here, which keeps small
per-tenant lists (agents, tools, numbers ...) free of index requirements.
"""
import datetime
import decimal
import json
import logging
import threading
import uuid

from google.cloud import firestore
from google.cloud.firestore_v1.base_query import FieldFilter

from . import ids
from .config import settings
from .schema import FIELDS

log = logging.getLogger("db")
UTC = datetime.timezone.utc
BATCH = 400                       # Firestore allows 500 writes per batch

_client = None
_lock = threading.Lock()


def client() -> firestore.Client:
    global _client
    if _client is None:
        with _lock:
            if _client is None:
                from .firebase import credentials
                creds, project = credentials()
                _client = firestore.Client(project=project, credentials=creds,
                                           database=settings.FIRESTORE_DATABASE or "(default)")
    return _client


def col(name: str):
    return client().collection(name)


# ---------------- value conversion ----------------

def _to_dt(v):
    if isinstance(v, datetime.datetime):
        return v.replace(tzinfo=UTC) if v.tzinfo is None else v
    if isinstance(v, datetime.date):
        return datetime.datetime(v.year, v.month, v.day, tzinfo=UTC)
    if isinstance(v, str) and v:
        try:
            return _to_dt(datetime.datetime.fromisoformat(v.replace("Z", "+00:00")))
        except ValueError:
            return v
    return v


def _val(v, kind: str | None = None):
    """Python value -> stored value (typed by the schema where the field is known)."""
    if v is None:
        return None
    if isinstance(v, decimal.Decimal):
        v = float(v)
    if isinstance(v, uuid.UUID):
        v = str(v)
    if kind == "dt" or isinstance(v, (datetime.datetime, datetime.date)):
        return _to_dt(v)
    if kind == "bool":
        return bool(v)
    if kind == "int" and isinstance(v, (int, float, str)) and not isinstance(v, bool):
        try:
            return int(float(v))
        except ValueError:
            return v
    if kind == "float" and isinstance(v, (int, float, str)) and not isinstance(v, bool):
        try:
            return float(v)
        except ValueError:
            return v
    if isinstance(v, (dict, list, tuple)) and kind != "bytes":
        return json.dumps(v, default=str)
    if isinstance(v, (bytearray, memoryview)):
        return bytes(v)
    return v


def _row(coll: str, data: dict) -> dict:
    kinds = FIELDS.get(coll, {})
    return {k: _val(v, kinds.get(k)) for k, v in data.items()}


def _fval(coll: str, field: str, v):
    """Filter value -> stored representation."""
    kind = FIELDS.get(coll, {}).get(field)
    if isinstance(v, (list, tuple, set)):
        return [_val(x, kind) for x in v]
    return _val(v, kind)


def _out(snap) -> dict:
    d = snap.to_dict() or {}
    for k, v in d.items():
        if isinstance(v, datetime.datetime):
            d[k] = v.astimezone(UTC).replace(tzinfo=None, microsecond=0).isoformat() + "Z"
    d["id"] = snap.id
    return d


def _sort(rows: list[dict], order: str | None) -> list[dict]:
    if not order:
        return rows
    for key in reversed([o.strip() for o in order.split(",")]):
        desc = key.startswith("-")
        f = key.lstrip("-")
        present = [r for r in rows if r.get(f) is not None]
        missing = [r for r in rows if r.get(f) is None]
        present.sort(key=lambda r: r[f], reverse=desc)
        rows = present + missing if desc else missing + present      # nulls first ascending, last descending
    return rows


# ---------------- queries ----------------

def _query(coll: str, where=(), eq=None):
    q = col(coll)
    for k, v in (eq or {}).items():
        q = q.where(filter=FieldFilter(k, "in" if isinstance(v, (list, tuple, set)) else "==", _fval(coll, k, v)))
    for f, op, v in where:
        q = q.where(filter=FieldFilter(f, op, _fval(coll, f, v)))
    return q


def get(coll: str, doc_id: str | None, tenant_id: str | None = None) -> dict | None:
    if not doc_id:
        return None
    s = col(coll).document(str(doc_id)).get()
    if not s.exists:
        return None
    r = _out(s)
    if tenant_id is not None and r.get("tenant_id") != tenant_id:
        return None
    return r


def get_many(coll: str, ids, fields: list[str] | None = None) -> dict[str, dict]:
    """{id: row} for the given ids (missing ones left out). Use for what SQL did with a JOIN."""
    ids = list({str(i) for i in ids if i})
    out = {}
    for i in range(0, len(ids), 300):
        refs = [col(coll).document(x) for x in ids[i:i + 300]]
        for s in client().get_all(refs, field_paths=fields):
            if s.exists:
                out[s.id] = _out(s)
    return out


def names(coll: str, ids, field: str = "name") -> dict[str, str]:
    return {k: v.get(field) for k, v in get_many(coll, ids, [field]).items()}


def find(coll: str, *where, order: str | None = None, limit: int | None = None, offset: int | None = None,
         fields: list[str] | None = None, **eq) -> list[dict]:
    q = _query(coll, where, eq)
    if fields:
        q = q.select(list({*fields, "id"}))
    if limit is None and offset is None:
        return _sort([_out(s) for s in q.stream()], order)
    for key in [o.strip() for o in (order or "").split(",") if o.strip()]:
        q = q.order_by(key.lstrip("-"), direction=firestore.Query.DESCENDING if key.startswith("-")
                       else firestore.Query.ASCENDING)
    if offset:
        q = q.offset(int(offset))
    if limit is not None:
        q = q.limit(int(limit))
    return [_out(s) for s in q.stream()]


def first(coll: str, *where, order: str | None = None, **eq) -> dict | None:
    rows = find(coll, *where, order=order, **eq) if order else find(coll, *where, limit=1, **eq)
    return rows[0] if rows else None


def exists(coll: str, *where, **eq) -> bool:
    return bool(_query(coll, where, eq).select(["id"]).limit(1).get())


def count(coll: str, *where, **eq) -> int:
    res = _query(coll, where, eq).count(alias="n").get()
    return int(res[0][0].value) if res and res[0] else 0


def total(coll: str, field: str, *where, **eq) -> float:
    res = _query(coll, where, eq).sum(field, alias="s").get()
    return (res[0][0].value or 0) if res and res[0] else 0


# ---------------- writes ----------------

def new_id() -> str:
    """Random id - only for things that are not Firestore documents. Documents: make_id()."""
    return str(uuid.uuid4())


def make_id(coll: str, row: dict) -> str:
    """Readable id for a new document (see ids.py), e.g. calls -> 20261216-153012-919876543210-a1b2"""
    return ids.make(coll, row)


def _exists_error(e: Exception) -> bool:
    return type(e).__name__ in ("AlreadyExists", "Conflict")


def now() -> datetime.datetime:
    """Naive UTC (stored as a Firestore timestamp)."""
    return datetime.datetime.now(UTC).replace(tzinfo=None)


def _full(coll: str, data: dict) -> dict:
    """Every schema field present (null when not given), like a SQL row."""
    base = {k: None for k in FIELDS.get(coll, {})}
    base.update(data)
    return base


def insert(coll: str, data: dict) -> dict:
    """Create a document; never overwrites one. Without an id, a readable one is made from the fields."""
    data = dict(data)
    auto = not data.get("id")
    for attempt in range(5):
        if auto:
            data["id"] = ids.make(coll, data)
        data["id"] = str(data["id"])
        try:
            col(coll).document(data["id"]).create(_row(coll, _full(coll, data)))
            return data
        except Exception as e:
            if not (_exists_error(e) and auto and ids.has_suffix(coll, data) and attempt < 4):
                raise
    return data


def insert_many(coll: str, rows: list[dict], batch: int = BATCH) -> int:
    if not rows:
        return 0
    rows = [{**r, "id": r.get("id") or ids.make(coll, r)} for r in rows]
    for i in range(0, len(rows), batch):
        b = client().batch()
        for r in rows[i:i + batch]:
            b.create(col(coll).document(str(r["id"])), _row(coll, _full(coll, r)))
        b.commit()
    return len(rows)


def update(coll: str, row_id: str, data: dict, tenant_id: str | None = None) -> int:
    """Returns 1 if the document existed (and belongs to tenant_id when given), else 0."""
    if not data or not row_id:
        return 0
    ref = col(coll).document(str(row_id))
    if tenant_id is not None:
        s = ref.get(field_paths=["tenant_id"])
        if not s.exists or (s.to_dict() or {}).get("tenant_id") != tenant_id:
            return 0
    try:
        ref.update(_row(coll, {k: v for k, v in data.items() if k != "id"}))
        return 1
    except Exception as e:
        if type(e).__name__ == "NotFound":
            return 0
        raise


def _refs(coll: str, where, eq) -> list:
    return [s.reference for s in _query(coll, where, eq).select(["id"]).stream()]


def update_where(coll: str, data: dict, *where, **eq) -> int:
    refs = _refs(coll, where, eq)
    vals = _row(coll, data)
    for i in range(0, len(refs), BATCH):
        b = client().batch()
        for r in refs[i:i + BATCH]:
            b.update(r, vals)
        b.commit()
    return len(refs)


def delete(coll: str, row_id: str, tenant_id: str | None = None) -> int:
    if tenant_id is not None and not get(coll, row_id, tenant_id):
        return 0
    col(coll).document(str(row_id)).delete()
    return 1


def delete_where(coll: str, *where, **eq) -> int:
    refs = _refs(coll, where, eq)
    for i in range(0, len(refs), BATCH):
        b = client().batch()
        for r in refs[i:i + BATCH]:
            b.delete(r)
        b.commit()
    return len(refs)


def ping() -> bool:
    list(col("tenants").select(["id"]).limit(1).stream())
    return True


def audit(tenant_id, user_id, action: str, detail: str = ""):
    try:
        insert("audit_logs", {"tenant_id": tenant_id, "user_id": user_id, "action": action,
                              "detail": (detail or "")[:1000], "created_at": now()})
    except Exception:
        pass


# ---------------- small shared reads ----------------

def transcript(call_id: str) -> list[dict]:
    """Transcript turns of a call in order: [{role, text, offset_ms}]"""
    rows = find("call_transcripts", call_id=call_id, order="offset_ms", fields=["role", "text", "offset_ms"])
    return [{"role": r.get("role"), "text": r.get("text"), "offset_ms": r.get("offset_ms")} for r in rows]


def update_if(coll: str, row_id: str, data: dict, field: str, allowed) -> dict | None:
    """Atomically update a document only while `field` is one of `allowed` (e.g. claim a batch contact that is
    still pending). Returns the updated row, or None if it changed meanwhile or does not exist."""
    ref = col(coll).document(str(row_id))
    allowed = set(allowed if isinstance(allowed, (list, tuple, set)) else [allowed])

    @firestore.transactional
    def run(tx):
        s = ref.get(transaction=tx)
        if not s.exists:
            return None
        cur = s.to_dict() or {}
        if cur.get(field) not in allowed:
            return None
        vals = _row(coll, {k: (v(cur) if callable(v) else v) for k, v in data.items()})
        tx.update(ref, vals)
        cur.update(vals)
        cur["id"] = s.id
        return cur

    row = run(client().transaction())
    if row:
        for k, v in row.items():
            if isinstance(v, datetime.datetime):
                row[k] = v.astimezone(UTC).replace(tzinfo=None, microsecond=0).isoformat() + "Z"
    return row
