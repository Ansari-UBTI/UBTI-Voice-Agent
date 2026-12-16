import datetime
from collections import Counter, defaultdict

from fastapi import APIRouter, Depends

from .. import db
from ..security import current_user

router = APIRouter(prefix="/api/analytics", tags=["analytics"])

FIELDS = ["status", "direction", "duration_sec", "cost_usd", "transferred", "started_at", "sentiment", "agent_id",
          "outcome", "language", "ended_reason", "in_voicemail", "call_successful", "cost_ai_usd",
          "cost_telephony_usd"]


def _top(counter: Counter, n: int) -> list[dict]:
    return [{"name": k, "value": v} for k, v in counter.most_common(n)]


def overview_for(tenant_id: str | None, days: int):
    """Dashboard numbers. Firestore has no GROUP BY: the calls of the period are read (only the fields needed)
    and aggregated here."""
    since = db.now() - datetime.timedelta(days=days)
    eq = {"tenant_id": tenant_id} if tenant_id else {}
    calls = db.find("calls", ("started_at", ">=", since), fields=FIELDS, **eq)
    total = len(calls)
    secs = [c.get("duration_sec") or 0 for c in calls]
    durs = [c["duration_sec"] for c in calls if c.get("duration_sec") is not None]
    k = {"total_calls": total,
         "completed": sum(1 for c in calls if c.get("status") == "completed"),
         "failed": sum(1 for c in calls if c.get("status") in ("failed", "no-answer", "busy")),
         "inbound": sum(1 for c in calls if c.get("direction") == "inbound"),
         "outbound": sum(1 for c in calls if c.get("direction") == "outbound"),
         "total_seconds": sum(secs), "avg_seconds": (sum(durs) // len(durs)) if durs else 0,
         "cost_usd": sum(c.get("cost_usd") or 0 for c in calls),
         "transferred": sum(1 for c in calls if c.get("transferred")),
         "voicemail": sum(1 for c in calls if c.get("in_voicemail")),
         "successful": sum(1 for c in calls if c.get("call_successful")),
         "cost_ai_usd": sum(c.get("cost_ai_usd") or 0 for c in calls),
         "cost_telephony_usd": sum(c.get("cost_telephony_usd") or 0 for c in calls)}
    k["success_rate"] = round(k["completed"] * 100 / total, 1) if total else 0

    per_day: dict = defaultdict(lambda: [0, 0])
    for c in calls:
        if c.get("started_at"):
            d = per_day[c["started_at"][:10]]
            d[0] += 1
            d[1] += c.get("duration_sec") or 0
    daily = [{"day": day, "calls": n, "minutes": s / 60.0} for day, (n, s) in sorted(per_day.items())]

    sentiment = Counter((c.get("sentiment") or "unknown") for c in calls)
    agent_names = db.names("agents", {c.get("agent_id") for c in calls})
    by: dict = defaultdict(list)
    for c in calls:
        by[agent_names.get(c.get("agent_id")) or "Deleted"].append(c.get("duration_sec"))
    by_agent = sorted(({"name": n, "calls": len(v), "avg_sec": (sum(x for x in v if x is not None) //
                        max(1, sum(1 for x in v if x is not None)))} for n, v in by.items()),
                      key=lambda r: -r["calls"])[:8]
    return {"kpis": k, "daily": daily, "sentiment": _top(sentiment, 50), "by_agent": by_agent,
            "outcomes": _top(Counter(c["outcome"] for c in calls if c.get("outcome")), 6),
            "languages": _top(Counter(c["language"] for c in calls if c.get("language")), 6),
            "end_reasons": _top(Counter(c["ended_reason"] for c in calls if c.get("ended_reason")), 8)}


def minutes_used(tenant_id: str) -> float:
    month = db.now().replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    return (db.total("calls", "duration_sec", ("started_at", ">=", month), tenant_id=tenant_id) or 0) / 60


@router.get("/overview")
def overview(days: int = 30, u=Depends(current_user)):
    tid = u["tenant_id"]
    data = overview_for(tid, days)
    t = db.get("tenants", tid) or {}
    data["usage"] = {"minutes_used": round(minutes_used(tid), 1), "minutes_quota": t.get("minutes_quota")}
    data["counts"] = {"agents": db.count("agents", tenant_id=tid), "numbers": db.count("phone_numbers", tenant_id=tid),
                      "docs": db.count("knowledge_docs", tenant_id=tid)}
    recent = db.find("calls", tenant_id=tid, order="-started_at", limit=6,
                     fields=["direction", "from_number", "to_number", "status", "duration_sec", "sentiment",
                             "started_at", "agent_id"])
    names = db.names("agents", [c.get("agent_id") for c in recent])
    for c in recent:
        c["agent_name"] = names.get(c.pop("agent_id", None))
    data["recent"] = recent
    return data
