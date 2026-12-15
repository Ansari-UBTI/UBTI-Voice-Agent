"""Batch calls. The dialing itself is done by services/scheduler.py (database-driven, restart-safe)."""
import asyncio
import json
import re
from typing import Any, List, Optional

from fastapi import APIRouter, Depends, File, HTTPException, Response, UploadFile
from pydantic import BaseModel

from .. import db
from ..security import current_user, member
from ..services.contacts import normalize_phone, report_xlsx, template_xlsx, xlsx_to_csv
from ..services.templating import clean_vars, names, system_vars
from ..services.versions import jload

router = APIRouter(prefix="/api/campaigns", tags=["batch calls"])
HM = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")


class Contact(BaseModel):
    phone: str
    name: Optional[str] = None
    variables: Optional[dict[str, Any]] = None


class CampaignIn(BaseModel):
    name: str
    agent_id: str
    phone_number_id: str
    concurrency: int = 1
    contacts: List[Contact]
    window_start: Optional[str] = None      # "09:30"
    window_end: Optional[str] = None        # "18:00"
    window_days: Optional[str] = "0,1,2,3,4,5"   # 0 = Monday
    timezone: Optional[str] = None
    max_attempts: int = 2
    retry_delay_min: int = 60
    start_now: bool = False
    country: Optional[str] = None           # adds this country's code to numbers written without one


@router.get("")
def list_campaigns(u=Depends(current_user)):
    return db.query("""SELECT c.*, a.name AS agent_name, p.number AS from_number,
                       (SELECT COUNT(*) FROM campaign_contacts x WHERE x.campaign_id = c.id AND x.status = 'calling') AS calling,
                       (SELECT COUNT(*) FROM campaign_contacts x WHERE x.campaign_id = c.id AND x.status = 'retry') AS retrying
                       FROM campaigns c
                       LEFT JOIN agents a ON a.id = c.agent_id LEFT JOIN phone_numbers p ON p.id = c.phone_number_id
                       WHERE c.tenant_id = ? ORDER BY c.created_at DESC""", u["tenant_id"])


@router.post("")
def create(b: CampaignIn, u=Depends(member)):
    if not b.contacts:
        raise HTTPException(400, "Add at least one contact")
    if not db.one("SELECT id FROM agents WHERE id = ? AND tenant_id = ?", b.agent_id, u["tenant_id"]):
        raise HTTPException(404, "Agent not found")
    if not db.one("SELECT id FROM phone_numbers WHERE id = ? AND tenant_id = ?", b.phone_number_id, u["tenant_id"]):
        raise HTTPException(404, "Number not found")
    for v in (b.window_start, b.window_end):
        if v and not HM.match(v):
            raise HTTPException(400, "Calling window times must look like 09:30")
    country = b.country
    if country is None:
        t = db.one("SELECT country FROM tenants WHERE id = ?", u["tenant_id"])
        country = (t or {}).get("country")
    contacts, seen, skipped = [], set(), 0
    for ct in b.contacts[:10000]:
        phone = normalize_phone(ct.phone, country)
        if not phone:
            skipped += 1
            continue
        if phone in seen:
            continue
        seen.add(phone)
        contacts.append((phone, (ct.name or "")[:200] or None, clean_vars(ct.variables)))
    if not contacts:
        raise HTTPException(400, "No valid phone numbers")
    c = db.insert("campaigns", {"tenant_id": u["tenant_id"], "name": b.name, "agent_id": b.agent_id,
                                "phone_number_id": b.phone_number_id, "status": "running" if b.start_now else "draft",
                                "concurrency": max(1, min(b.concurrency, 20)), "total": len(contacts),
                                "completed": 0, "failed": 0, "created_at": db.now(),
                                "started_at": db.now() if b.start_now else None,
                                "window_start": b.window_start or None, "window_end": b.window_end or None,
                                "window_days": b.window_days or None, "timezone": b.timezone or None,
                                "max_attempts": max(1, min(b.max_attempts, 5)),
                                "retry_delay_min": max(5, min(b.retry_delay_min, 1440))})
    db.insert_many("campaign_contacts", [{"campaign_id": c["id"], "phone": phone, "name": name, "status": "pending",
                                          "attempts": 0, "variables_json": json.dumps(variables)}
                                         for phone, name, variables in contacts])
    db.audit(u["tenant_id"], u["id"], "campaign.create", b.name)
    return {**c, "skipped": skipped}


@router.post("/parse")
async def parse_file(file: UploadFile = File(...), u=Depends(member)):
    """Excel (.xlsx) -> CSV text, which the batch form shows and maps like a pasted CSV."""
    if not (file.filename or "").lower().endswith((".xlsx", ".xlsm")):
        raise HTTPException(400, "Upload an .xlsx file (old .xls: open it in Excel and save as .xlsx)")
    data = await file.read(10 * 1024 * 1024 + 1)
    if len(data) > 10 * 1024 * 1024:
        raise HTTPException(400, "The file is larger than 10 MB")
    try:
        return {"csv": await asyncio.to_thread(xlsx_to_csv, data)}
    except Exception:
        raise HTTPException(400, "Could not read this Excel file")


@router.get("/template")
def template(agent_id: Optional[str] = None, country: Optional[str] = None, u=Depends(current_user)):
    """Excel template with the columns the agent uses as {{variables}}."""
    columns, defaults, name = [], {}, "contacts"
    if agent_id:
        a = db.one("SELECT name, system_prompt, first_message, voicemail_message, screening_message, variables_json "
                   "FROM agents WHERE id = ? AND tenant_id = ?", agent_id, u["tenant_id"])
        if not a:
            raise HTTPException(404, "Agent not found")
        builtin = set(system_vars({})) | {"customer_name"}
        text = " ".join(str(a.get(k) or "") for k in ("system_prompt", "first_message", "voicemail_message",
                                                      "screening_message"))
        columns = [v for v in names(text) if v not in builtin]
        defaults = jload(a.get("variables_json"), {})
        name = re.sub(r"[^A-Za-z0-9]+", "-", a.get("name") or "agent").strip("-").lower() or "agent"
    if not country:
        t = db.one("SELECT country FROM tenants WHERE id = ?", u["tenant_id"])
        country = (t or {}).get("country")
    data = template_xlsx(columns, defaults, country)
    return Response(data, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": f'attachment; filename="batch-template-{name}.xlsx"'})


def _get(cid, u):
    c = db.one("SELECT * FROM campaigns WHERE id = ? AND tenant_id = ?", cid, u["tenant_id"])
    if not c:
        raise HTTPException(404)
    return c


@router.get("/{cid}")
def detail(cid: str, u=Depends(current_user)):
    c = _get(cid, u)
    rows = db.query("""SELECT cc.*, cl.duration_sec, cl.outcome, cl.ended_reason, cl.in_voicemail, cl.call_successful
                       FROM campaign_contacts cc LEFT JOIN calls cl ON cl.id = cc.call_id
                       WHERE cc.campaign_id = ? ORDER BY cc.phone""", cid)
    for r in rows:
        r["variables"] = jload(r.pop("variables_json", None), {})
    c["contacts"] = rows
    return c


@router.get("/{cid}/report")
def report(cid: str, u=Depends(current_user)):
    """Excel report: summary, contacts to follow up (not reached / goal not achieved), every contact's result."""
    c = _get(cid, u)
    a = db.one("SELECT name, analysis_fields_json, published_json FROM agents WHERE id = ?", c["agent_id"]) or {}
    pub = jload(a.get("published_json"), {}) or {}
    fields = jload(pub.get("analysis_fields_json") or a.get("analysis_fields_json"), [])
    rows = db.query("""SELECT cc.phone, cc.name, cc.status, cc.attempts, cc.last_error, cc.variables_json,
                              cl.started_at, cl.duration_sec, cl.status AS call_status, cl.ended_reason,
                              cl.in_voicemail, cl.outcome, cl.summary, cl.sentiment, cl.call_successful,
                              cl.analysis_json
                       FROM campaign_contacts cc LEFT JOIN calls cl ON cl.id = cc.call_id
                       WHERE cc.campaign_id = ? ORDER BY cc.name, cc.phone""", cid)
    totals = db.one("SELECT COUNT(*) AS calls, SUM(cost_usd) AS cost FROM calls WHERE campaign_id = ?", cid) or {}
    t = db.one("SELECT timezone FROM tenants WHERE id = ?", u["tenant_id"]) or {}
    data = report_xlsx({**c, "agent_name": a.get("name")}, rows, fields, totals, c.get("timezone") or t.get("timezone"))
    fname = re.sub(r"[^A-Za-z0-9]+", "-", c.get("name") or "batch").strip("-").lower() or "batch"
    return Response(data, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": f'attachment; filename="{fname}-report.xlsx"'})


@router.post("/{cid}/start")
def start(cid: str, u=Depends(member)):
    c = _get(cid, u)
    if c["status"] in ("completed", "stopped"):
        raise HTTPException(400, f"This batch is {c['status']}")
    db.update("campaigns", cid, {"status": "running", "started_at": c.get("started_at") or db.now()})
    return {"status": "running"}


@router.post("/{cid}/pause")
def pause(cid: str, u=Depends(member)):
    _get(cid, u)
    db.update("campaigns", cid, {"status": "paused"})        # calls in progress finish normally
    return {"status": "paused"}


@router.post("/{cid}/stop")
def stop(cid: str, u=Depends(member)):
    _get(cid, u)
    db.execute("UPDATE campaign_contacts SET status = 'skipped' WHERE campaign_id = ? AND status IN ('pending', 'retry')",
               cid)
    db.update("campaigns", cid, {"status": "stopped", "finished_at": db.now()})
    return {"status": "stopped"}


@router.post("/{cid}/retry-failed")
def retry_failed(cid: str, u=Depends(member)):
    c = _get(cid, u)
    n = db.execute("UPDATE campaign_contacts SET status = 'pending', next_attempt_at = NULL, attempts = 0 "
                   "WHERE campaign_id = ? AND status = 'failed'", cid)
    if n and c["status"] in ("completed", "stopped"):
        db.update("campaigns", cid, {"status": "paused"})
    return {"requeued": n}


@router.delete("/{cid}")
def delete(cid: str, u=Depends(member)):
    _get(cid, u)
    db.execute("DELETE FROM campaign_contacts WHERE campaign_id = ?", cid)
    db.execute("DELETE FROM campaigns WHERE id = ? AND tenant_id = ?", cid, u["tenant_id"])
    return {"ok": True}
