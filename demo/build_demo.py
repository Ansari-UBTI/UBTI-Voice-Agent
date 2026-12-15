"""Builds the demo batch Excel and the n8n Google Calendar workflow from one patient list.
Usage: python build_demo.py <repo root>"""
import json
import sys
import uuid
from pathlib import Path

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

ROOT = Path(sys.argv[1])
TZ = "Asia/Kolkata"

# date (ISO), spoken date, time (24h), spoken time
D17, D18, D19 = ("2026-12-17", "Thursday, 17 December"), ("2026-12-18", "Friday, 18 December"), ("2026-12-19", "Saturday, 19 December")
PATIENTS = [
    dict(name="Lakshmi Narayanan", mr_no="NEH-240117", department="Cataract consultation", doctor_name="Dr. Priya Raman",
         day=D17, time=("10:30", "10:30 AM"),
         who="Team member 1", lang="English", say="Yes, I will come.",
         expect="Agent confirms. Calendar: event turns green 'CONFIRMED'. Report: Reached, goal achieved."),
    dict(name="Karthik Raja", mr_no="NEH-240233", department="Retina review", doctor_name="Dr. Arun Kumar",
         day=D17, time=("11:30", "11:30 AM"),
         who="Team member 2", lang="Tamil", say="Thursday mudiyathu, Friday morning varalaama? (Thursday is not possible, can I come Friday morning?)",
         expect="Agent switches to Tamil, checks the calendar, offers Friday morning times, moves the event. Calendar: event moves to Friday, yellow 'RESCHEDULED'."),
    dict(name="Rahul Verma", mr_no="NEH-240305", department="Glaucoma check-up", doctor_name="Dr. Priya Raman",
         day=D18, time=("15:00", "3:00 PM"),
         who="Team member 3", lang="Hindi", say="Mujhe appointment cancel karna hai, main bahar ja raha hoon. (I want to cancel, I am travelling.)",
         expect="Agent switches to Hindi and cancels. Calendar: event turns red 'CANCELLED', the slot becomes free."),
    dict(name="Anitha Joseph", mr_no="NEH-240412", department="Post-surgery review", doctor_name="Dr. Arun Kumar",
         day=D18, time=("10:00", "10:00 AM"),
         who="Team member 4", lang="Malayalam", say="Njan avarude makal aanu, amma ippol illa. (I am her daughter, mother is not here.)",
         expect="Agent does not share the appointment details and asks when to call back. Report: Follow up - goal not achieved."),
    dict(name="Suresh Kumar", mr_no="NEH-240588", department="Spectacle check", doctor_name="Dr. Meera Nair",
         day=D19, time=("09:30", "9:30 AM"),
         who="Team member 5", lang="-", say="Do not answer the call.",
         expect="No answer. Report: Follow up - not reached (retried if attempts > 1)."),
]
# other bookings so the calendar looks real and some slots are taken
FILLERS = [(D17[0], "09:30"), (D17[0], "10:00"), (D17[0], "14:00"), (D18[0], "09:30"), (D18[0], "11:30"),
           (D18[0], "14:30"), (D19[0], "10:00"), (D19[0], "10:30")]

COLS = ["phone", "name", "mr_no", "department", "doctor_name", "appointment_date", "appointment_time"]
HEAD_FONT, HEAD_FILL = Font(bold=True, color="FFFFFF"), PatternFill("solid", fgColor="2563EB")
TODO_FILL = PatternFill("solid", fgColor="FEF08A")


def excel():
    wb = Workbook()
    ws = wb.active
    ws.title = "Contacts"
    ws.append(COLS)
    widths = [18, 22, 14, 26, 20, 24, 18]
    for i, c in enumerate(COLS, 1):
        ws.cell(row=1, column=i).font, ws.cell(row=1, column=i).fill = HEAD_FONT, HEAD_FILL
        ws.column_dimensions[get_column_letter(i)].width = widths[i - 1]
    for p in PATIENTS:
        ws.append(["ADD NUMBER", p["name"], p["mr_no"], p["department"], p["doctor_name"], p["day"][1], p["time"][1]])
        cell = ws.cell(row=ws.max_row, column=1)
        cell.fill, cell.number_format, cell.font = TODO_FILL, "@", Font(bold=True, color="B91C1C")
    ws.freeze_panes = "A2"

    sc = wb.create_sheet("Demo script")
    head = ["Contact", "Who answers", "Language", "What to say", "What the audience sees"]
    sc.append(head)
    for i, (c, w) in enumerate(zip(head, [22, 16, 12, 60, 70]), 1):
        sc.cell(row=1, column=i).font, sc.cell(row=1, column=i).fill = HEAD_FONT, HEAD_FILL
        sc.column_dimensions[get_column_letter(i)].width = w
    for p in PATIENTS:
        sc.append([p["name"], p["who"], p["lang"], p["say"], p["expect"]])
    sc.append([])
    for line in [
        "Before the demo:",
        "1. Contacts sheet: replace every ADD NUMBER with a team member's mobile, with country code (e.g. 919876543210).",
        "2. n8n: run 'Create demo appointments' once - the 5 appointments above appear in the demo Google Calendar.",
        "3. Batch: attempts 1 (or 2 with 5 minutes wait to show a retry), parallel calls 5, calling hours off.",
        "During the demo: keep the Google Calendar open next to the Batch Calls page.",
        "After the batch: Batch Calls -> Report -> open the Excel (Summary, Follow up, All contacts).",
    ]:
        sc.append([line])
    for row in sc.iter_rows(min_row=2):
        for cell in row:
            cell.alignment = Alignment(vertical="top", wrap_text=True)
    out = ROOT / "demo" / "nirmal-eye-demo-batch.xlsx"
    out.parent.mkdir(exist_ok=True)
    wb.save(out)
    return out


# ---------------- n8n workflow ----------------

SETTINGS = r"""// ===== Settings - the only place to edit =====
const CALENDAR_ID = 'primary';       // or the demo calendar's ID: Google Calendar -> calendar settings -> Integrate calendar
const TIMEZONE = 'Asia/Kolkata';     // Asia/Dubai, America/New_York ...
const OPEN = '09:30';                // first appointment of the day
const CLOSE = '17:30';               // the last appointment ends here
const SLOT_MINUTES = 30;
const BREAKS = [['13:00', '14:00']]; // lunch
const CLOSED_DAYS = [0];             // 0 = Sunday, 6 = Saturday
const API_KEY = '';                  // optional: same value as the header x-agent-key in the agent's functions
"""

PREPARE = SETTINGS + r"""
// The voice agent sends the arguments it collected + the contact's Excel columns (_variables).
const req = $input.first().json;
const action = String(req.webhookUrl || '').split('?')[0].replace(/\/+$/, '').split('/').pop();
const a = req.body || {};
const v = a._variables || {};
const DAY = 86400000;
const fail = (error) => [{ json: { action: 'error', reply: { error } } }];
if (API_KEY && (req.headers || {})['x-agent-key'] !== API_KEY) return fail('Not authorised');

const toMin = (hm) => { const [h, m] = hm.split(':').map(Number); return h * 60 + m; };
const toHM = (n) => `${String(Math.floor(n / 60)).padStart(2, '0')}:${String(n % 60).padStart(2, '0')}`;
function parseDate(s) {
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(String(s || '').trim());
  return m ? new Date(Date.UTC(+m[1], +m[2] - 1, +m[3])) : null;
}
function parseTime(s) {                     // "10:30 AM", "4 pm", "16:00" -> "HH:MM"
  const m = /^(\d{1,2})(?::(\d{2}))?\s*([ap])?\.?\s*m?\.?$/i.exec(String(s || '').trim());
  if (!m) return null;
  let h = +m[1]; const mi = +(m[2] || 0); const ap = (m[3] || '').toLowerCase();
  if (ap === 'p' && h < 12) h += 12;
  if (ap === 'a' && h === 12) h = 0;
  return h < 24 && mi < 60 ? toHM(h * 60 + mi) : null;
}
const iso = (d) => d.toISOString().slice(0, 10);
const today = parseDate(new Intl.DateTimeFormat('en-CA', { timeZone: TIMEZONE }).format(new Date()));

const base = {
  action, calendarId: encodeURIComponent(CALENDAR_ID), timeZone: TIMEZONE,
  open: OPEN, close: CLOSE, slotMinutes: SLOT_MINUTES, breaks: BREAKS,
  patient: {
    name: v.name || v.customer_name || '', mr_no: v.mr_no || '', phone: v.user_number || '',
    department: v.department || '', doctor: v.doctor_name || '',
    current: [v.appointment_date, v.appointment_time].filter(Boolean).join(' at '),
  },
};

if (action === 'check-slots') {
  const requested = parseDate(a.preferred_date);
  let d = requested && requested > today ? requested : new Date(today.getTime() + DAY);
  while (CLOSED_DAYS.includes(d.getUTCDay())) d = new Date(d.getTime() + DAY);
  return [{ json: { ...base, date: iso(d), moved: !!requested && iso(requested) !== iso(d),
    timeOfDay: String(a.time_of_day || '').toLowerCase().trim(),
    timeMin: new Date(d.getTime() - DAY).toISOString(), timeMax: new Date(d.getTime() + 2 * DAY).toISOString() } }];
}

if (['reschedule', 'confirm', 'cancel'].includes(action)) {
  const search = base.patient.mr_no || base.patient.phone;
  if (!search) return fail('This call has no patient id (mr_no) - the front desk will update it.');
  const out = { ...base, search, findFrom: new Date(Date.now() - DAY).toISOString(),
    findTo: new Date(Date.now() + 90 * DAY).toISOString(), reason: a.reason || '' };
  if (action === 'reschedule') {
    const d = parseDate(a.new_date), t = parseTime(a.new_time);
    if (!d || !t) return fail('new_date must be YYYY-MM-DD and new_time like 10:30 AM. Check available slots first.');
    if (d <= today || CLOSED_DAYS.includes(d.getUTCDay())) return fail('That day is not possible. Check available slots first.');
    out.newDate = iso(d); out.newStart = t; out.newEnd = toHM(toMin(t) + SLOT_MINUTES);
  }
  return [{ json: out }];
}
return fail(`Unknown action: ${action}`);
"""

FREE_SLOTS = r"""// Free times = clinic hours minus calendar events (cancelled / 'free' events do not block) minus breaks.
const p = $('Prepare').first().json;
const toMin = (hm) => { const [h, m] = hm.split(':').map(Number); return h * 60 + m; };
const to12 = (n) => { const h = Math.floor(n / 60), m = n % 60; return `${h % 12 || 12}:${String(m).padStart(2, '0')} ${h >= 12 ? 'PM' : 'AM'}`; };
const busy = p.breaks.map(([s, e]) => [toMin(s), toMin(e)]);
for (const e of $json.items || []) {
  if (e.status === 'cancelled' || e.transparency === 'transparent' || !e.start) continue;
  if (e.start.date) {                                   // all-day event (holiday, leave)
    if (e.start.date <= p.date && p.date < e.end.date) busy.push([0, 1440]);
    continue;
  }
  const s = e.start.dateTime, en = e.end.dateTime;      // already in the clinic timezone (timeZone query)
  if (en.slice(0, 10) < p.date || s.slice(0, 10) > p.date) continue;
  busy.push([s.slice(0, 10) < p.date ? 0 : toMin(s.slice(11, 16)), en.slice(0, 10) > p.date ? 1440 : toMin(en.slice(11, 16))]);
}
const ranges = { morning: [0, 720], afternoon: [720, 1020], evening: [1020, 1440] };
const [from, to] = ranges[p.timeOfDay] || [0, 1440];
const free = [];
for (let t = toMin(p.open); t + p.slotMinutes <= toMin(p.close); t += p.slotMinutes) {
  if (t < from || t >= to) continue;
  if (busy.some(([s, e]) => t < e && t + p.slotMinutes > s)) continue;
  free.push(t);
}
const pick = free.length <= 3 ? free : [free[0], free[Math.floor(free.length / 2)], free[free.length - 1]];
const spoken = new Date(p.date + 'T00:00:00Z').toLocaleDateString('en-GB', { timeZone: 'UTC', weekday: 'long', day: 'numeric', month: 'long' });
return [{ json: { reply: {
  date: p.date, date_spoken: spoken, available_times: pick.map(to12),
  note: !free.length ? 'No free time on this day - ask the patient for another day.'
    : (p.moved ? 'The requested day is closed or past - offer this day instead.' : ''),
} } }];
"""

PLAN = r"""// Decide what to change on the patient's calendar event: the next 90 days' events whose title or
// description contains the MR number (exact match, done here rather than with Google's text search).
const p = $('Prepare').first().json;
const mine = ($json.items || []).filter((e) => e.status !== 'cancelled'
  && `${e.summary || ''} ${e.description || ''}`.includes(p.search));
const ev = mine.find((e) => !/^CANCELLED/.test(e.summary || '')) || mine[0];
const stamp = new Date().toLocaleString('en-GB', { timeZone: p.timeZone, day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' });
const clean = (s) => String(s || '').replace(/^((CONFIRMED|CANCELLED|RESCHEDULED) - )+/, '');
const title = clean(ev && ev.summary)
  || `${p.patient.name} - ${p.patient.department || 'Appointment'}${p.patient.doctor ? ` (${p.patient.doctor})` : ''} ${p.patient.mr_no}`.trim();
const note = (t) => `${ev && ev.description ? ev.description + '\n' : ''}[Voice agent, ${stamp}] ${t}`;
const out = (op, body, reply) => [{ json: { op, calendarId: p.calendarId, eventId: ev ? ev.id : '', body, reply } }];

if (p.action === 'confirm') {
  if (!ev) return out('none', null, { status: 'confirmed', note: 'Not in the calendar - the front desk will check.' });
  return out('patch', { summary: `CONFIRMED - ${title}`, colorId: '10', description: note('Patient confirmed by phone.') },
    { status: 'confirmed' });
}
if (p.action === 'cancel') {
  if (!ev) return out('none', null, { status: 'cancelled', note: 'Not in the calendar - the front desk will check.' });
  return out('patch', { summary: `CANCELLED - ${title}`, colorId: '11', transparency: 'transparent',
    description: note(`Cancelled by the patient${p.reason ? ': ' + p.reason : '.'}`) }, { status: 'cancelled' });
}
// reschedule
const [h, m] = p.newStart.split(':').map(Number);
const spokenDay = new Date(p.newDate + 'T00:00:00Z').toLocaleDateString('en-GB', { timeZone: 'UTC', weekday: 'long', day: 'numeric', month: 'long' });
const when = `${spokenDay} at ${h % 12 || 12}:${String(m).padStart(2, '0')} ${h >= 12 ? 'PM' : 'AM'}`;
const time = { start: { dateTime: `${p.newDate}T${p.newStart}:00`, timeZone: p.timeZone },
               end: { dateTime: `${p.newDate}T${p.newEnd}:00`, timeZone: p.timeZone } };
const reply = { status: 'rescheduled', new_appointment: when };
if (ev) {
  return out('patch', { ...time, summary: `RESCHEDULED - ${title}`, colorId: '5', transparency: 'opaque',
    description: note(`Moved from ${p.patient.current || 'the earlier time'} to ${when}.`) }, reply);
}
return out('create', { ...time, summary: `RESCHEDULED - ${title}`, colorId: '5',
  description: `MR: ${p.patient.mr_no}\nPhone: ${p.patient.phone}\n[Voice agent, ${stamp}] Booked by phone - no earlier appointment found.` }, reply);
"""


def seed_code():
    rows = [{"title": f"{p['name']} - {p['department']} ({p['doctor_name']}) {p['mr_no']}", "date": p["day"][0],
             "time": p["time"][0], "description": f"MR: {p['mr_no']}"} for p in PATIENTS]
    rows += [{"title": "Booked - OPD patient", "date": d, "time": t, "description": "Other booking (demo)"}
             for d, t in FILLERS]
    return (SETTINGS.split("const OPEN")[0] + "const SLOT_MINUTES = 30;\n\n"
            "// Demo appointments - same patients as demo/nirmal-eye-demo-batch.xlsx. Run once before the demo.\n"
            f"const APPOINTMENTS = {json.dumps(rows, indent=2)};\n\n" + r"""
const toHM = (n) => `${String(Math.floor(n / 60)).padStart(2, '0')}:${String(n % 60).padStart(2, '0')}`;
return APPOINTMENTS.map((x) => {
  const [h, m] = x.time.split(':').map(Number);
  return { json: { calendarId: encodeURIComponent(CALENDAR_ID), body: {
    summary: x.title, description: x.description,
    start: { dateTime: `${x.date}T${x.time}:00`, timeZone: TIMEZONE },
    end: { dateTime: `${x.date}T${toHM(h * 60 + m + SLOT_MINUTES)}:00`, timeZone: TIMEZONE },
  } } };
});
""")


GCAL = "https://www.googleapis.com/calendar/v3/calendars/{{ $json.calendarId }}/events"


def nid():
    return str(uuid.uuid4())


def node(name, type_, version, params, pos, **extra):
    return {"parameters": params, "id": nid(), "name": name, "type": f"n8n-nodes-base.{type_}", "typeVersion": version,
            "position": pos, **extra}


def http(name, method, url, pos, query=None, body=False):
    p = {"method": method, "url": "=" + url, "authentication": "predefinedCredentialType",
         "nodeCredentialType": "googleCalendarOAuth2Api", "options": {}}
    if query:
        p["sendQuery"] = True
        p["queryParameters"] = {"parameters": [{"name": k, "value": v} for k, v in query.items()]}
    if body:
        p.update(sendBody=True, specifyBody="json", jsonBody="={{ JSON.stringify($json.body) }}")
    return node(name, "httpRequest", 4.2, p, pos)


def switch(name, field, outputs, pos):
    rules = []
    for key, op, value in outputs:
        rules.append({"conditions": {"options": {"caseSensitive": True, "leftValue": "", "typeValidation": "strict"},
                                     "conditions": [{"id": nid(), "leftValue": "={{ $json.%s }}" % field,
                                                     "rightValue": value,
                                                     "operator": {"type": "string", "operation": op}}],
                                     "combinator": "and"},
                      "renameOutput": True, "outputKey": key})
    return node(name, "switch", 3, {"rules": {"values": rules}, "options": {}}, pos)


def respond(name, expr, pos):
    return node(name, "respondToWebhook", 1.1, {"respondWith": "json", "responseBody": "={{ JSON.stringify(%s) }}" % expr,
                                                "options": {}}, pos)


def workflow():
    nodes, conns = [], {}

    def link(a, b, out=0):
        outs = conns.setdefault(a, {"main": []})["main"]
        while len(outs) <= out:
            outs.append([])
        outs[out].append({"node": b, "type": "main", "index": 0})

    for i, path in enumerate(["check-slots", "reschedule", "confirm", "cancel"]):
        name = f"Webhook {path}"
        nodes.append(node(name, "webhook", 2, {"httpMethod": "POST", "path": f"clinic/{path}",
                                               "responseMode": "responseNode", "options": {}},
                          [0, i * 160], webhookId=nid()))
        link(name, "Prepare")
    nodes += [
        node("Prepare", "code", 2, {"jsCode": PREPARE}, [260, 240]),
        switch("Route", "action", [("slots", "equals", "check-slots"),
                                   ("change", "regex", "^(reschedule|confirm|cancel)$"),
                                   ("error", "equals", "error")], [480, 240]),
        http("List events of the day", "GET", GCAL, [720, 40],
             query={"timeMin": "={{ $json.timeMin }}", "timeMax": "={{ $json.timeMax }}", "singleEvents": "true",
                    "orderBy": "startTime", "maxResults": "250", "timeZone": "={{ $json.timeZone }}"}),
        node("Free slots", "code", 2, {"jsCode": FREE_SLOTS}, [960, 40]),
        http("Find patient event", "GET", GCAL, [720, 260],
             query={"timeMin": "={{ $json.findFrom }}", "timeMax": "={{ $json.findTo }}", "singleEvents": "true",
                    "maxResults": "2500", "timeZone": "={{ $json.timeZone }}"}),
        node("Plan change", "code", 2, {"jsCode": PLAN}, [960, 260]),
        switch("Apply", "op", [("patch", "equals", "patch"), ("create", "equals", "create"),
                               ("none", "equals", "none")], [1180, 260]),
        http("Update event", "PATCH", GCAL + "/{{ $json.eventId }}", [1420, 160], body=True),
        http("Create event", "POST", GCAL, [1420, 340], body=True),
        respond("Reply", "$json.reply", [1660, 40]),
        respond("Reply after update", "$('Plan change').first().json.reply", [1660, 260]),
        node("Create demo appointments (run once)", "manualTrigger", 1, {}, [0, 720]),
        node("Demo appointments", "code", 2, {"jsCode": seed_code()}, [260, 720]),
        http("Add to calendar", "POST", GCAL, [480, 720], body=True),
    ]
    link("Prepare", "Route")
    link("Route", "List events of the day", 0)
    link("Route", "Find patient event", 1)
    link("Route", "Reply", 2)
    link("List events of the day", "Free slots")
    link("Free slots", "Reply")
    link("Find patient event", "Plan change")
    link("Plan change", "Apply")
    link("Apply", "Update event", 0)
    link("Apply", "Create event", 1)
    link("Apply", "Reply", 2)
    link("Update event", "Reply after update")
    link("Create event", "Reply after update")
    link("Create demo appointments (run once)", "Demo appointments")
    link("Demo appointments", "Add to calendar")
    wf = {"name": "Voice agent - appointments (Google Calendar)", "nodes": nodes, "connections": conns,
          "settings": {"executionOrder": "v1"}, "pinData": {}, "active": False}
    out = ROOT / "integrations" / "n8n" / "appointments-google-calendar.json"
    out.write_text(json.dumps(wf, indent=2), encoding="utf-8")
    return out


if __name__ == "__main__":
    print(excel())
    print(workflow())
