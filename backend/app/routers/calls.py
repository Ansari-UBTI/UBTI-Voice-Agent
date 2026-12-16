import asyncio
import csv
import io
import json
import logging
import time
from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse, RedirectResponse, Response, StreamingResponse
from pydantic import BaseModel

from .. import db
from ..security import check_sig, current_user, member, sign
from ..services import bus, hot, postcall, providers, storage
from ..services.templating import clean_vars
from ..services.versions import jload

router = APIRouter(prefix="/api/calls", tags=["calls"])
log = logging.getLogger("calls")


class OutboundIn(BaseModel):
    agent_id: str
    phone_number_id: str
    to: str
    variables: Optional[dict[str, Any]] = None      # {{name}} values for this call
    metadata: Optional[dict[str, Any]] = None       # stored with the call and sent back in webhooks


LIST_FIELDS = ["agent_id", "direction", "provider", "from_number", "to_number", "status", "started_at",
               "duration_sec", "sentiment", "outcome", "cost_usd", "ended_reason", "in_voicemail", "call_successful",
               "transferred", "campaign_id", "agent_version", "recording_path"]
SEARCH_SCAN = 3000          # Firestore has no substring search: text search looks through the newest calls only


def _list_row(c: dict) -> dict:
    c["has_recording"] = bool(c.pop("recording_path", None))
    return c


@router.get("")
def list_calls(page: int = 1, size: int = 20, agent_id: str = "", status: str = "", direction: str = "",
               q: str = "", reason: str = "", u=Depends(current_user)):
    eq = {"tenant_id": u["tenant_id"]}
    for k, v in (("agent_id", agent_id), ("status", status), ("direction", direction), ("ended_reason", reason)):
        if v:
            eq[k] = v
    size, skip = min(max(size, 1), 100), (max(page, 1) - 1) * min(max(size, 1), 100)
    if q:
        needle = q.lower()
        scan = db.find("calls", order="-started_at", limit=SEARCH_SCAN, fields=LIST_FIELDS + ["summary"], **eq)
        hits = [c for c in scan if any(needle in (c.get(k) or "").lower()
                                       for k in ("from_number", "to_number", "summary"))]
        for c in hits:
            c.pop("summary", None)
        total, rows = len(hits), hits[skip:skip + size]
    else:
        total = db.count("calls", **eq)
        rows = db.find("calls", order="-started_at", offset=skip, limit=size, fields=LIST_FIELDS, **eq)
    an = db.names("agents", [c.get("agent_id") for c in rows])
    for c in rows:
        _list_row(c)["agent_name"] = an.get(c.get("agent_id"))
    return {"total": total, "items": rows}


EXPORT_COLS = ["id", "started_at", "agent", "agent_version", "direction", "provider", "from_number", "to_number",
               "status", "ended_reason", "duration_sec", "sentiment", "outcome", "call_successful", "in_voicemail",
               "summary", "analysis_json", "variables_json", "cost_ai_usd", "cost_telephony_usd", "cost_usd"]


@router.get("/export")
def export(u=Depends(current_user)):
    calls = db.find("calls", tenant_id=u["tenant_id"], order="-started_at",
                    fields=[c for c in EXPORT_COLS if c not in ("id", "agent")] + ["agent_id"])
    an = db.names("agents", [c.get("agent_id") for c in calls])
    rows = [{k: (an.get(c.get("agent_id")) if k == "agent" else c.get(k)) for k in EXPORT_COLS} for c in calls]
    buf = io.StringIO()
    if rows:
        custom = sorted({k for r in rows for k in (jload(r.get("analysis_json"), {}).get("custom") or {})})
        cols = [k for k in rows[0] if k not in ("analysis_json",)] + custom
        w = csv.DictWriter(buf, fieldnames=cols)
        w.writeheader()
        for r in rows:
            c = jload(r.pop("analysis_json"), {}).get("custom") or {}
            w.writerow({**r, **{k: c.get(k) for k in custom}})
    return StreamingResponse(iter([buf.getvalue()]), media_type="text/csv",
                             headers={"Content-Disposition": "attachment; filename=calls.csv"})


def _detail(c: dict) -> dict:
    c["transcript"] = db.transcript(c["id"])
    c["analysis"] = jload(c.pop("analysis_json", None), {})
    c["variables"] = jload(c.pop("variables_json", None), {})
    c["metadata"] = jload(c.pop("metadata_json", None), {})
    c["usage"] = jload(c.pop("usage_json", None), {})
    c["has_recording"] = bool(c.pop("recording_path", None))
    return c


@router.get("/{call_id}")
def get_call(call_id: str, u=Depends(current_user)):
    c = db.get("calls", call_id, u["tenant_id"])
    if not c:
        raise HTTPException(404, "Call not found")
    c["agent_name"] = (db.get("agents", c.get("agent_id")) or {}).get("name")
    return _detail(c)


@router.get("/{call_id}/recording-url")
def recording_url(call_id: str, u=Depends(current_user)):
    """Short-lived link the <audio> player can use directly (no auth header needed, supports seeking)."""
    c = db.get("calls", call_id, u["tenant_id"])
    if not c or not c.get("recording_path"):
        raise HTTPException(404, "No recording for this call")
    if not storage.exists(c["recording_path"]):
        raise HTTPException(404, "The recording file is missing from storage")
    url = storage.signed_url(c["recording_path"])
    if url:
        return {"url": url}
    exp = int(time.time()) + 1800
    return {"url": f"/recordings/{call_id}?exp={exp}&sig={sign(f'{call_id}:{exp}')}"}


@router.post("/outbound")
async def outbound(b: OutboundIn, u=Depends(member)):
    t0 = time.time()
    num = None
    for attempt in (0, 1):   # 2nd attempt forces a fresh read (a number added a few seconds ago)
        num = next((n for n in await hot.numbers(force=attempt == 1)
                    if n["id"] == b.phone_number_id and n["tenant_id"] == u["tenant_id"]), None)
        if num:
            break
    agent = await hot.get_agent(b.agent_id)
    if not num or not agent or agent["tenant_id"] != u["tenant_id"]:
        raise HTTPException(404, "Number or agent not found")
    if agent.get("status") != "active":
        raise HTTPException(400, "This agent is paused - activate it first")
    err = await hot.capacity_error(u["tenant_id"])
    if err:
        raise HTTPException(429, "Concurrent call limit or monthly minutes reached")
    to = "+" + "".join(ch for ch in b.to if ch.isdigit())
    if len(to) < 8:
        raise HTTPException(400, "Enter the number in international format, e.g. +9198XXXXXXXX")
    call = {"tenant_id": u["tenant_id"], "agent_id": agent["id"], "phone_number_id": num["id"],
            "provider": num["provider"], "direction": "outbound", "from_number": num["number"],
            "to_number": to, "status": "dialing", "started_at": db.now(), "agent_version": agent.get("version"),
            "variables_json": json.dumps(clean_vars(b.variables)), "metadata_json": json.dumps(b.metadata or {})}
    call["id"] = db.make_id("calls", call)
    hot.insert_call_bg(call)
    await bus.live_add(u["tenant_id"], call["id"], {"direction": "outbound", "to": to, "from": num["number"],
                                                     "agent": agent.get("name"), "status": "dialing",
                                                     "provider": num["provider"]})
    t1 = time.time()
    try:
        sid = await providers.place_call(u["tenant_id"], num["provider"], num["number"], to, call["id"], agent)
    except Exception as e:
        hot.db_update_bg(call["id"], {"status": "failed", "error": str(e)[:500], "ended_at": db.now(),
                                      "ended_reason": "dial_error"})
        hot.finish(call["id"])
        await bus.live_remove(u["tenant_id"], call["id"])
        raise HTTPException(400, f"Could not place call: {e}")
    log.info("[%s] outbound to %s: our checks %.2fs, %s accepted the call after %.2fs",
             call["id"], to, t1 - t0, num["provider"], time.time() - t1)
    if sid:
        call["provider_call_id"] = sid
        hot.db_update_bg(call["id"], {"provider_call_id": sid})
    await asyncio.to_thread(db.audit, u["tenant_id"], u["id"], "call.outbound", to)
    return {"id": call["id"], "status": "dialing"}


@router.post("/{call_id}/analyze")
async def rerun_analysis(call_id: str, u=Depends(member)):
    c = await asyncio.to_thread(db.get, "calls", call_id, u["tenant_id"])
    if not c:
        raise HTTPException(404)
    await postcall.analyse_call(c, in_voicemail=bool(c.get("in_voicemail")))
    return await asyncio.to_thread(get_call, call_id, u)


@router.post("/{call_id}/end")
async def end_call(call_id: str, u=Depends(member)):
    """End a live call from the dashboard (works on any replica)."""
    c = await asyncio.to_thread(db.get, "calls", call_id, u["tenant_id"])
    if not c:
        raise HTTPException(404)
    await bus.control(call_id, "end")
    await asyncio.to_thread(db.audit, u["tenant_id"], u["id"], "call.end", call_id)
    return {"ok": True}


@router.delete("/{call_id}")
def delete_call(call_id: str, u=Depends(member)):
    c = db.get("calls", call_id, u["tenant_id"])
    if not c:
        return {"ok": True}
    if c.get("recording_path"):
        storage.delete(c["recording_path"])
    db.delete_where("call_transcripts", call_id=call_id)
    db.update_where("campaign_contacts", {"call_id": None}, call_id=call_id)
    db.delete("calls", call_id, u["tenant_id"])
    db.audit(u["tenant_id"], u["id"], "call.delete", call_id)
    return {"ok": True}


# Served at /recordings/{id} (outside /api): local files in development; with Firebase Storage it redirects to a
# signed URL, or streams the file when the credentials cannot sign.
files_router = APIRouter(tags=["calls"])


@files_router.get("/recordings/{call_id}")
def recording_file(call_id: str, exp: int, sig: str):
    if exp < time.time() or not check_sig(f"{call_id}:{exp}", sig):
        raise HTTPException(403, "Link expired")
    c = db.get("calls", call_id)
    if not c or not c.get("recording_path"):
        raise HTTPException(404)
    key = c["recording_path"]
    media = "audio/mpeg" if key.endswith(".mp3") else "audio/wav"
    path = storage.local_path(key)
    if path:
        return FileResponse(path, media_type=media)
    if not storage.using_cloud():
        raise HTTPException(404, "The recording file is missing")
    url = storage.signed_url(key)
    if url:
        return RedirectResponse(url)
    try:                                   # credentials cannot sign URLs: stream the file through the API
        return Response(storage.get_bytes(key), media_type=media)
    except Exception:
        raise HTTPException(404, "The recording file is missing from storage")
