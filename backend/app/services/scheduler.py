"""Background jobs, driven by the database so they survive restarts and work with several replicas:

- batch calls: claim contacts inside the calling window, respect concurrency, retry no-answer / voicemail
- stuck calls: 'dialing' rows the carrier never reported back
- data retention: delete calls, transcripts and recordings older than the tenant's retention period
"""
import asyncio
import datetime
import json
import logging

from .. import db
from . import bus, hot, providers, storage
from .versions import jload

log = logging.getLogger("scheduler")
TICK = 5
DONE = ("completed", "failed", "no-answer", "busy", "canceled")


def in_window(c: dict, tz_default: str | None) -> bool:
    if not (c.get("window_start") and c.get("window_end")):
        days = c.get("window_days")
        if not days:
            return True
    try:
        from zoneinfo import ZoneInfo
        now = datetime.datetime.now(ZoneInfo(c.get("timezone") or tz_default or "Asia/Kolkata"))
    except Exception:
        now = datetime.datetime.utcnow()
    days = [int(d) for d in (c.get("window_days") or "0,1,2,3,4,5,6").split(",") if d.strip().isdigit()]
    if now.weekday() not in days:            # 0 = Monday
        return False
    if c.get("window_start") and c.get("window_end"):
        hm = now.strftime("%H:%M")
        s, e = c["window_start"], c["window_end"]
        return s <= hm < e if s <= e else (hm >= s or hm < e)     # windows past midnight
    return True


def _resolve_finished_contacts():
    """Contacts whose call has ended: done, retry later, or failed."""
    calling = db.find("campaign_contacts", status="calling", fields=["campaign_id", "attempts", "call_id"])
    if not calling:
        return
    calls = db.get_many("calls", [r.get("call_id") for r in calling],
                        ["status", "in_voicemail", "ended_reason", "ended_at"])
    camps = db.get_many("campaigns", [r.get("campaign_id") for r in calling], ["max_attempts", "retry_delay_min"])
    for r in calling:
        c, cp = calls.get(r.get("call_id")), camps.get(r.get("campaign_id")) or {}
        if not c or c.get("status") not in DONE or (c["status"] == "completed" and not c.get("ended_at")):
            continue
        reached = c["status"] == "completed" and not c.get("in_voicemail") and c.get("ended_reason") not in ("ivr",)
        if reached:
            db.update("campaign_contacts", r["id"], {"status": "done"})
        elif (r.get("attempts") or 0) < (cp.get("max_attempts") or 1):
            nxt = db.now() + datetime.timedelta(minutes=cp.get("retry_delay_min") or 60)
            db.update("campaign_contacts", r["id"], {"status": "retry", "next_attempt_at": nxt,
                                                      "last_error": c.get("ended_reason") or c["status"]})
        else:
            db.update("campaign_contacts", r["id"], {"status": "failed",
                                                      "last_error": c.get("ended_reason") or c["status"]})


def _refresh_counts(cid: str):
    db.update("campaigns", cid, {"completed": db.count("campaign_contacts", campaign_id=cid, status="done"),
                                 "failed": db.count("campaign_contacts", campaign_id=cid, status="failed")})


def _claim(cid: str, n: int) -> list[dict]:
    """Up to n contacts due for a call, each switched to 'calling' atomically (safe with several replicas)."""
    now = db.now()
    due = db.find("campaign_contacts", campaign_id=cid, status="pending", limit=n)
    if len(due) < n:
        due += db.find("campaign_contacts", ("next_attempt_at", "<=", now), campaign_id=cid, status="retry",
                       limit=n - len(due))
    if len(due) < n:
        due += db.find("campaign_contacts", campaign_id=cid, status="retry", next_attempt_at=None, limit=n - len(due))
    out = []
    for ct in due:
        row = db.update_if("campaign_contacts", ct["id"],
                           {"status": "calling", "attempts": lambda cur: (cur.get("attempts") or 0) + 1,
                            "last_attempt_at": now}, "status", ("pending", "retry"))
        if row:
            out.append(row)
    return out


async def _dial(c: dict, num: dict, agent: dict, ct: dict):
    variables = {**jload(ct.get("variables_json"), {})}
    if ct.get("name"):
        variables.setdefault("customer_name", ct["name"])
        variables.setdefault("name", ct["name"])
    call = {"tenant_id": c["tenant_id"], "agent_id": c["agent_id"], "phone_number_id": num["id"],
            "provider": num["provider"], "direction": "outbound", "from_number": num["number"],
            "to_number": ct["phone"], "status": "dialing", "campaign_id": c["id"], "started_at": db.now(),
            "variables_json": json.dumps(variables), "agent_version": agent.get("version")}
    call["id"] = db.make_id("calls", call)
    await asyncio.to_thread(db.insert, "calls", call)
    await asyncio.to_thread(db.update, "campaign_contacts", ct["id"], {"call_id": call["id"]})
    await bus.live_add(c["tenant_id"], call["id"], {"direction": "outbound", "to": ct["phone"], "status": "dialing",
                                                     "agent": agent.get("name"), "campaign": c["name"]})
    try:
        pid = await providers.place_call(c["tenant_id"], num["provider"], num["number"], ct["phone"], call["id"], agent)
        if pid:
            await asyncio.to_thread(db.update, "calls", call["id"], {"provider_call_id": pid})
    except Exception as e:
        log.warning("[%s] dial %s failed: %s", c["id"], ct["phone"], e)
        await asyncio.to_thread(db.update, "calls", call["id"], {"status": "failed", "error": str(e)[:400],
                                                                  "ended_at": db.now(), "ended_reason": "dial_error"})
        await bus.live_remove(c["tenant_id"], call["id"])


async def run_campaigns():
    await asyncio.to_thread(_resolve_finished_contacts)
    camps = await asyncio.to_thread(db.find, "campaigns", status="running")
    for c in camps:
        try:
            await asyncio.to_thread(_refresh_counts, c["id"])
            waiting = await asyncio.to_thread(db.count, "campaign_contacts", campaign_id=c["id"],
                                              status=["pending", "retry"])
            calling = await asyncio.to_thread(db.count, "campaign_contacts", campaign_id=c["id"], status="calling")
            if not waiting and not calling:
                await asyncio.to_thread(db.update, "campaigns", c["id"], {"status": "completed",
                                                                           "finished_at": db.now()})
                continue
            t = await hot.tenant(c["tenant_id"])
            if not in_window(c, (t or {}).get("timezone")):
                continue
            agent = await hot.get_agent(c["agent_id"])
            num = next((n for n in await hot.numbers() if n["id"] == c["phone_number_id"]), None)
            if not agent or not num or agent.get("status") != "active":
                await asyncio.to_thread(db.update, "campaigns", c["id"], {"status": "paused"})
                log.warning("campaign %s paused: agent inactive or number missing", c["id"])
                continue
            if await hot.capacity_error(c["tenant_id"]):
                continue
            limit = (t or {}).get("max_concurrent_calls") or 5
            free = min((c.get("concurrency") or 1) - calling, limit - await bus.live_count(c["tenant_id"]))
            if free <= 0:
                continue
            for ct in await asyncio.to_thread(_claim, c["id"], free):
                asyncio.create_task(_dial(c, num, agent, ct))
        except Exception:
            log.exception("campaign %s tick failed", c["id"])


def _stuck_calls() -> list[dict]:
    """Carrier never reported back: dialing for 5+ minutes -> no answer."""
    cutoff = db.now() - datetime.timedelta(minutes=5)
    out = []
    for c in db.find("calls", ("started_at", "<", cutoff), status="dialing", fields=["tenant_id"]):
        row = db.update_if("calls", c["id"], {"status": "no-answer", "ended_at": db.now(), "ended_reason": "no_answer"},
                           "status", "dialing")
        if row:
            out.append({"id": c["id"], "tenant_id": row.get("tenant_id")})
    return out


def _retention():
    for t in db.find("tenants", ("retention_days", ">", 0), fields=["retention_days"]):
        cutoff = db.now() - datetime.timedelta(days=int(t["retention_days"]))
        old = [c for c in db.find("calls", ("started_at", "<", cutoff), tenant_id=t["id"], order="started_at",
                                  limit=500, fields=["recording_path", "status"])
               if c.get("status") not in ("in-progress", "dialing")]
        for c in old:
            if c.get("recording_path"):
                storage.delete(c["recording_path"])
            db.delete_where("call_transcripts", call_id=c["id"])
            db.update_where("campaign_contacts", {"call_id": None}, call_id=c["id"])
            db.delete("calls", c["id"])
        if old:
            log.info("retention: deleted %d calls of tenant %s", len(old), t["id"])


async def loop():
    n = 0
    while True:
        await asyncio.sleep(TICK)
        n += 1
        try:
            if not await bus.lock("scheduler", TICK - 0.5):     # one replica runs each tick
                continue
            await run_campaigns()
            if n % 12 == 0:
                for c in await asyncio.to_thread(_stuck_calls):
                    await bus.live_remove(c["tenant_id"], c["id"])      # free the concurrency slot
            if n % 720 == 0:                                      # about hourly
                await asyncio.to_thread(_retention)
        except Exception:
            log.exception("scheduler tick failed")
