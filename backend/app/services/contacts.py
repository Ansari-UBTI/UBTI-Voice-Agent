"""Batch-call contact lists: phone number normalisation, Excel upload and the Excel template."""
import csv
import datetime
import io
import re

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

# country -> (dialling code, lengths of a national number without the leading 0)
COUNTRIES = {
    "IN": ("91", (10,)),            # mobiles and landlines with STD code
    "AE": ("971", (8, 9)),          # 4xxxxxxx landline, 5xxxxxxxx mobile
    "US": ("1", (10,)),
    "SG": ("65", (8,)),
    "GB": ("44", (10,)),
}
EXAMPLE_PHONE = {"IN": "919876543210", "AE": "971501234567", "US": "12025550123", "SG": "6591234567",
                 "GB": "447700900123"}
MAX_ROWS = 10000


def normalize_phone(raw, country: str | None = None) -> str | None:
    """'+971 50 123 4567', '00971501234567', '0501234567' (AE), '9876543210' (IN) -> E.164, else None."""
    s = str(raw or "").strip()
    if re.search(r"\d[eE]\+?\d", s):         # 9.19877E+11 - Excel already lost the digits
        return None
    digits = re.sub(r"\D", "", s)
    if not digits:
        return None
    if s.startswith("+"):
        out = digits
    elif digits.startswith("00"):
        out = digits[2:]
    else:
        code, lengths = COUNTRIES.get((country or "").upper(), (None, ()))
        national = digits.lstrip("0")
        out = code + national if code and len(national) in lengths else digits
    return "+" + out if 8 <= len(out) <= 15 else None


def _cell(v) -> str:
    """Excel cell -> text the agent can say. Dates and times come out the way people speak them."""
    if v is None:
        return ""
    if isinstance(v, bool):
        return "yes" if v else "no"
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    if isinstance(v, datetime.datetime):
        day = v.strftime("%A, %d %B %Y")
        return day if v.time() == datetime.time(0) else f"{day} at {v.strftime('%I:%M %p').lstrip('0')}"
    if isinstance(v, datetime.date):
        return v.strftime("%A, %d %B %Y")
    if isinstance(v, datetime.time):
        return v.strftime("%I:%M %p").lstrip("0")
    return re.sub(r"\s+", " ", str(v)).strip()


def xlsx_to_csv(data: bytes) -> str:
    """First sheet (or the one named 'Contacts') of an .xlsx file -> CSV text for the batch form."""
    wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    try:
        ws = wb["Contacts"] if "Contacts" in wb.sheetnames else wb.worksheets[0]
        buf = io.StringIO()
        w = csv.writer(buf, lineterminator="\n")
        n = 0
        for row in ws.iter_rows(values_only=True):
            cells = [_cell(v).replace('"', "'") for v in row]
            while cells and not cells[-1]:
                cells.pop()
            if not cells:
                continue
            w.writerow(cells)
            n += 1
            if n > MAX_ROWS:
                break
        return buf.getvalue()
    finally:
        wb.close()


def template_xlsx(columns: list[str], defaults: dict, country: str | None) -> bytes:
    """Empty 'Contacts' sheet with the agent's columns (phone stored as text) + a 'How to fill' sheet."""
    cols = ["phone", "name"] + [c for c in columns if c not in ("phone", "name")]
    wb = Workbook()
    ws = wb.active
    ws.title = "Contacts"
    head_font, head_fill = Font(bold=True, color="FFFFFF"), PatternFill("solid", fgColor="2563EB")
    for i, c in enumerate(cols, 1):
        cell = ws.cell(row=1, column=i, value=c)
        cell.font, cell.fill = head_font, head_fill
        ws.column_dimensions[get_column_letter(i)].width = max(16, len(c) + 4)
    for r in range(2, 2002):                  # phone as text: Excel must not turn 9198... into 9.19E+11
        ws.cell(row=r, column=1).number_format = "@"
    ws.freeze_panes = "A2"

    country = (country or "IN").upper()
    example = {"phone": EXAMPLE_PHONE.get(country, EXAMPLE_PHONE["IN"]), "name": "Priya Sharma",
               **{k: str(v) for k, v in (defaults or {}).items()}}
    help_ws = wb.create_sheet("How to fill")
    lines = [
        ["How to fill the Contacts sheet"],
        [],
        ["1. One row per person. Keep the header row exactly as it is."],
        ["2. phone: include the country code, e.g. 919876543210 (India), 971501234567 (UAE), "
         "12025550123 (US). Numbers without it get the country picked in the batch form."],
        ["3. name and every other column are read out by the agent as {{column}} - write them the way they "
         "should be spoken, e.g. 'Tuesday, 16 December' and '10:30 AM'. Excel dates and times are converted "
         "automatically."],
        ["4. Leave a cell empty if you do not have the value. Do not add medical details the call does not need."],
        ["5. Save as .xlsx and upload it in Batch Calls -> New batch -> Upload."],
        [],
        ["Example row (do not paste it into Contacts - it would be dialled):"],
        cols,
        [example.get(c, "") for c in cols],
    ]
    for line in lines:
        help_ws.append(line)
    help_ws["A1"].font = Font(bold=True, size=13)
    help_ws.column_dimensions["A"].width = 24
    for i in range(1, len(cols) + 1):
        help_ws.cell(row=10, column=i).font = Font(bold=True)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


# ---------------- batch results report ----------------

NOT_REACHED = {"no_answer": "No answer", "no-answer": "No answer", "busy": "Busy", "voicemail": "Voicemail",
               "ivr": "Automated menu (IVR)", "dial_error": "Could not dial", "failed": "Call failed",
               "canceled": "Cancelled", "no_media": "No audio", "error": "Technical error"}
WAITING = {"pending": "Not called yet", "retry": "Retry scheduled", "calling": "In a call now",
           "skipped": "Skipped (batch stopped)"}
HEAD_FONT, HEAD_FILL = Font(bold=True, color="FFFFFF"), PatternFill("solid", fgColor="2563EB")
FOLLOW_FILL = PatternFill("solid", fgColor="FEF3C7")


def _result(r: dict) -> str:
    st = r.get("status")
    if st == "done":
        return "Reached"
    if st in WAITING:
        return WAITING[st]
    why = r.get("last_error") or r.get("ended_reason") or r.get("call_status") or ""
    if r.get("in_voicemail"):
        why = "voicemail"
    return NOT_REACHED.get(why, "Not reached")


def _local(dt, tz: str | None) -> str:
    if not dt:
        return ""
    if isinstance(dt, str):          # rows carry timestamps as ISO strings ("2026-01-31T10:00:00Z")
        try:
            dt = datetime.datetime.fromisoformat(dt.replace("Z", "+00:00")).replace(tzinfo=None)
        except ValueError:
            return dt
    try:
        from zoneinfo import ZoneInfo
        dt = dt.replace(tzinfo=datetime.timezone.utc).astimezone(ZoneInfo(tz or "Asia/Kolkata"))
    except Exception:
        pass
    return dt.strftime("%d %b %Y %I:%M %p")


def _header(ws, cols: list[str], widths: dict | None = None):
    ws.append(cols)
    for i, c in enumerate(cols, 1):
        cell = ws.cell(row=1, column=i)
        cell.font, cell.fill = HEAD_FONT, HEAD_FILL
        ws.column_dimensions[get_column_letter(i)].width = (widths or {}).get(c, max(14, min(len(c) + 4, 30)))
    ws.freeze_panes = "A2"


def report_xlsx(camp: dict, rows: list[dict], fields: list[dict], totals: dict, tz: str | None) -> bytes:
    """Summary / Follow up / All contacts workbook for one batch."""
    from .versions import jload
    for r in rows:
        r["_vars"] = jload(r.get("variables_json"), {})
        r["_custom"] = (jload(r.get("analysis_json"), {}) or {}).get("custom") or {}
        r["_result"] = _result(r)
    var_cols = []
    for r in rows:
        for k in r["_vars"]:
            if k not in var_cols and k not in ("name", "customer_name"):
                var_cols.append(k)
    custom_cols = [f["name"] for f in fields if f.get("name")]
    for r in rows:
        for k in r["_custom"]:
            if k not in custom_cols:
                custom_cols.append(k)

    def yes(v):
        return "" if v is None else ("Yes" if v else "No")

    def line(r):
        return ([r.get("phone"), r.get("name") or ""] + [r["_vars"].get(k, "") for k in var_cols]
                + [r["_result"], r.get("attempts") or 0, _local(r.get("started_at"), tz),
                   round((r.get("duration_sec") or 0) / 60, 1) if r.get("duration_sec") else "",
                   r.get("outcome") or "", yes(r.get("call_successful")), r.get("sentiment") or "",
                   r.get("summary") or ""]
                + [r["_custom"].get(k) if not isinstance(r["_custom"].get(k), bool) else yes(r["_custom"][k])
                   for k in custom_cols])

    cols = (["phone", "name"] + var_cols + ["result", "attempts", "last call", "minutes", "outcome", "goal achieved",
                                            "sentiment", "summary"] + custom_cols)
    widths = {"summary": 60, "result": 22, "last call": 20, "outcome": 24}

    wb = Workbook()
    # --- Summary
    ws = wb.active
    ws.title = "Summary"
    reached = [r for r in rows if r["_result"] == "Reached"]
    not_reached = [r for r in rows if r.get("status") == "failed"]
    waiting = [r for r in rows if r.get("status") in WAITING]
    goal = [r for r in reached if r.get("call_successful")]
    mins = sum((r.get("duration_sec") or 0) for r in rows) / 60
    info = [
        ("Batch", camp.get("name")), ("Agent", camp.get("agent_name") or ""),
        ("Status", camp.get("status")), ("Started", _local(camp.get("started_at"), tz)),
        ("Finished", _local(camp.get("finished_at"), tz)), ("", ""),
        ("Contacts", len(rows)),
        ("Reached", f"{len(reached)} ({round(100 * len(reached) / len(rows)) if rows else 0}%)"),
        ("  - goal achieved", len(goal)),
        ("Not reached after all attempts", len(not_reached)),
        ("Not finished yet", len(waiting)),
        ("Calls placed (incl. retries)", totals.get("calls") or 0),
        ("Talk time (minutes)", round(mins, 1)),
        ("Cost (USD)", round(float(totals.get("cost") or 0), 2)),
    ]
    ws.column_dimensions["A"].width, ws.column_dimensions["B"].width = 34, 40
    ws.append(["Batch call report"])
    ws["A1"].font = Font(bold=True, size=14)
    ws.append([])
    for k, v in info:
        ws.append([k, v])
        ws.cell(row=ws.max_row, column=1).font = Font(bold=bool(k) and not k.startswith("  "))

    def breakdown(title, counts):
        if not counts:
            return
        ws.append([])
        ws.append([title, "Contacts"])
        for c in (1, 2):
            cell = ws.cell(row=ws.max_row, column=c)
            cell.font, cell.fill = HEAD_FONT, HEAD_FILL
        for k, v in sorted(counts.items(), key=lambda x: -x[1]):
            ws.append([k, v])

    def count(vals):
        out = {}
        for v in vals:
            if v not in (None, ""):
                out[str(v)] = out.get(str(v), 0) + 1
        return out

    breakdown("Result", count(r["_result"] for r in rows))
    breakdown("Outcome (AI)", count(r.get("outcome") for r in reached))
    for f in fields:
        if f.get("type") in ("enum", "boolean"):
            vals = [r["_custom"].get(f["name"]) for r in reached]
            breakdown(f["name"], count(yes(v) if isinstance(v, bool) else v for v in vals))

    # --- Follow up: not reached, or reached but the goal was not achieved
    fu = wb.create_sheet("Follow up")
    _header(fu, ["why"] + cols, {**widths, "why": 30})
    for r in rows:
        why = ""
        if r.get("status") == "failed":
            why = f"Not reached - {r['_result'].lower()}"
        elif r.get("status") == "skipped":
            why = "Not called (batch stopped)"
        elif r["_result"] == "Reached" and r.get("call_successful") is False:
            why = "Reached - goal not achieved"
        if why:
            fu.append([why] + line(r))
            for c in range(1, len(cols) + 2):
                fu.cell(row=fu.max_row, column=c).fill = FOLLOW_FILL
    if fu.max_row > 1:
        fu.auto_filter.ref = fu.dimensions

    # --- All contacts
    al = wb.create_sheet("All contacts")
    _header(al, cols, widths)
    for r in rows:
        al.append(line(r))
    if al.max_row > 1:
        al.auto_filter.ref = al.dimensions
    for ws_ in (fu, al):                         # wrap the summary column, align everything to the top
        summary_col = [h.value for h in ws_[1]].index("summary") + 1
        for row in ws_.iter_rows(min_row=2):
            for cell in row:
                cell.alignment = Alignment(vertical="top", wrap_text=cell.column == summary_col)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
