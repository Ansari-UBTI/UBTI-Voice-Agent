from collections import Counter
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from .. import db
from ..config import settings
from ..security import forget_user, require_admin
from ..services import hot, speech
from ..services.aio import spawn
from .analytics import overview_for
from .auth import PLAN_QUOTA

router = APIRouter(prefix="/api/admin", tags=["admin"])


class TenantUpd(BaseModel):
    status: Optional[str] = None
    plan: Optional[str] = None
    minutes_quota: Optional[int] = None
    max_concurrent_calls: Optional[int] = None


class Review(BaseModel):
    approve: bool
    note: Optional[str] = None


@router.get("/overview")
def overview(days: int = 30, a=Depends(require_admin)):
    data = overview_for(None, days)
    tenants = db.find("tenants", fields=["plan", "status"])
    data["platform"] = {
        "tenants": len(tenants), "active_tenants": sum(1 for t in tenants if t.get("status") == "active"),
        "users": db.count("users", is_active=True), "agents": db.count("agents"),
        "numbers": db.count("phone_numbers"), "pending_voices": db.count("voices", status="pending_review"),
        "live_calls": db.count("calls", status=["in-progress", "dialing"])}
    plans = Counter(t.get("plan") for t in tenants)
    data["plans"] = [{"name": k, "value": v} for k, v in plans.items()]
    return data


@router.get("/tenants")
def tenants(q: str = "", a=Depends(require_admin)):
    month = db.now().replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    rows = [t for t in db.find("tenants", order="-created_at") if q.lower() in (t.get("name") or "").lower()]
    users = db.find("users", is_active=True, fields=["tenant_id", "role", "email"])
    agents = Counter(r["tenant_id"] for r in db.find("agents", fields=["tenant_id"]))
    numbers = Counter(r["tenant_id"] for r in db.find("phone_numbers", fields=["tenant_id"]))
    for t in rows:
        t.pop("webhook_key", None)
        mine = [u for u in users if u.get("tenant_id") == t["id"]]
        t["users"] = len(mine)
        t["owner_email"] = next((u["email"] for u in mine if u.get("role") == "owner"), None)
        t["agents"] = agents.get(t["id"], 0)
        t["numbers"] = numbers.get(t["id"], 0)
        t["calls"] = db.count("calls", tenant_id=t["id"])
        t["minutes_month"] = (db.total("calls", "duration_sec", ("started_at", ">=", month), tenant_id=t["id"])
                              or 0) / 60.0
    return rows


@router.put("/tenants/{tid}")
def update_tenant(tid: str, b: TenantUpd, a=Depends(require_admin)):
    data = {k: v for k, v in b.model_dump().items() if v is not None}
    if b.plan and b.minutes_quota is None:
        data["minutes_quota"] = PLAN_QUOTA.get(b.plan, 100)
    if data.get("max_concurrent_calls") is not None:
        data["max_concurrent_calls"] = max(1, min(int(data["max_concurrent_calls"]), 500))
    db.update("tenants", tid, data)
    hot.drop(("tenant", tid))
    forget_user()                         # suspension / plan change applies to signed-in users at once
    db.audit(tid, a["id"], "admin.tenant.update", str(data))
    return {"ok": True}


@router.get("/calls")
def calls(page: int = 1, size: int = 25, a=Depends(require_admin)):
    total = db.count("calls")
    items = db.find("calls", order="-started_at", offset=(max(page, 1) - 1) * size, limit=min(size, 100))
    tn = db.names("tenants", [i.get("tenant_id") for i in items])
    an = db.names("agents", [i.get("agent_id") for i in items])
    for i in items:
        i["tenant_name"], i["agent_name"] = tn.get(i.get("tenant_id")), an.get(i.get("agent_id"))
        for k in ("usage_json", "analysis_json", "variables_json", "metadata_json"):
            i.pop(k, None)
    return {"total": total, "items": items}


@router.get("/calls/{cid}")
def call_detail(cid: str, a=Depends(require_admin)):
    c = db.get("calls", cid)
    if not c:
        raise HTTPException(404)
    c["tenant_name"] = (db.get("tenants", c.get("tenant_id")) or {}).get("name")
    from .calls import _detail
    return _detail(c)


@router.get("/voices")
def voices(a=Depends(require_admin)):
    rows = db.find("voices", order="-created_at", fields=["tenant_id", "name", "locale", "talent_name", "company_name",
                                                          "status", "error", "created_at", "review_note"])
    tn = db.names("tenants", [v.get("tenant_id") for v in rows])
    for v in rows:
        v["tenant_name"] = tn.get(v.pop("tenant_id", None))
    rows.sort(key=lambda v: v.get("status") != "pending_review")      # stable: pending first, newest first
    return rows


@router.post("/voices/{vid}/review")
def review(vid: str, b: Review, a=Depends(require_admin)):
    v = db.get("voices", vid)
    if not v:
        raise HTTPException(404)
    if b.approve:
        db.update("voices", vid, {"status": "approved", "review_note": b.note})
        spawn(speech.create_personal_voice(vid))     # was asyncio.get_event_loop() -> crashed in worker thread
    else:
        db.update("voices", vid, {"status": "rejected", "review_note": b.note})
    db.audit(v["tenant_id"], a["id"], "admin.voice.review", f"{vid} approve={b.approve}")
    return {"ok": True}


@router.get("/numbers")
def numbers(a=Depends(require_admin)):
    rows = db.find("phone_numbers", order="-created_at")
    tn = db.names("tenants", [p.get("tenant_id") for p in rows])
    an = db.names("agents", [p.get("agent_id") for p in rows])
    for p in rows:
        p["tenant_name"], p["agent_name"] = tn.get(p.get("tenant_id")), an.get(p.get("agent_id"))
    return rows


@router.get("/audit")
def audit(a=Depends(require_admin)):
    rows = db.find("audit_logs", order="-created_at", limit=300)
    emails = db.names("users", [r.get("user_id") for r in rows], "email")
    tn = db.names("tenants", [r.get("tenant_id") for r in rows])
    return [{"action": r.get("action"), "detail": r.get("detail"), "created_at": r.get("created_at"),
             "email": emails.get(r.get("user_id")), "tenant_name": tn.get(r.get("tenant_id"))} for r in rows]


@router.get("/health")
def health(a=Depends(require_admin)):
    try:
        dbok = db.ping()
    except Exception:
        dbok = False
    return {"firestore": dbok, "voice_live": bool(settings.VL_ENDPOINT and settings.VL_KEY),
            "acs": bool(settings.ACS_CONNECTION_STRING), "redis": bool(settings.REDIS_URL),
            "firebase_storage": bool(settings.FIREBASE_STORAGE_BUCKET),
            "embeddings": bool(settings.AOAI_EMBED_DEPLOYMENT),
            "speech": bool(settings.SPEECH_KEY), "azure_openai": bool(settings.AOAI_KEY),
            "vobiz": bool(settings.VOBIZ_AUTH_ID), "twilio": bool(settings.TWILIO_ACCOUNT_SID),
            "public_url": settings.PUBLIC_BASE_URL, "model": settings.VL_MODEL}
