# n8n: appointment functions on Google Calendar

`appointments-google-calendar.json` is an n8n workflow the voice agent calls during a call (custom functions):

| Function | What happens in Google Calendar |
|---|---|
| `check_available_slots` | Reads that day's events and returns up to 3 free times (clinic hours minus bookings, breaks and closed days) |
| `reschedule_appointment` | Moves the patient's event (found by MR number) - yellow, `RESCHEDULED - ...`. Creates it if there is none |
| `confirm_appointment` | Marks the event green, `CONFIRMED - ...` |
| `cancel_appointment` | Marks the event red, `CANCELLED - ...`, and frees the slot (event set to "free") |

Every change adds a line to the event description: `[Voice agent, 16 Dec 10:42] Moved from ... to ...`.

## Set up (about 20 minutes)

1. **Google Calendar**: create a calendar, e.g. "Nirmal Eye - Demo". Copy its ID from
   *Settings and sharing -> Integrate calendar -> Calendar ID*.
2. **n8n -> Credentials -> New -> Google Calendar OAuth2 API** and sign in with the Google account that owns
   the calendar. (Self-hosted n8n: create an OAuth client in Google Cloud with the Calendar API enabled and
   add n8n's redirect URL; n8n Cloud: just sign in.)
3. **n8n -> Workflows -> Import from file** -> `appointments-google-calendar.json`.
4. Open each of the 5 nodes **List events of the day, Find patient event, Update event, Create event,
   Add to calendar** and pick that credential.
5. In **Prepare**, set `CALENDAR_ID` and `TIMEZONE` (also `OPEN`, `CLOSE`, `SLOT_MINUTES`, `BREAKS`,
   `CLOSED_DAYS`). In **Demo appointments**, set the same `CALENDAR_ID` and `TIMEZONE`.
6. Click **Create demo appointments (run once) -> Execute workflow** once: the 5 demo patients plus a few
   other bookings appear in the calendar (same patients as `demo/nirmal-eye-demo-batch.xlsx`).
7. **Activate** the workflow and use the *production* URLs (`/webhook/...`, not `/webhook-test/...`).
   The voice platform must reach n8n over public HTTPS.
8. Add the functions below to the agent (Agent -> Functions) and **publish** the agent.

`N8N` = your n8n base URL, e.g. `https://n8n.example.com`.

| Function name | Method + URL | Parameters | Description (paste as is) |
|---|---|---|---|
| `check_available_slots` | POST `N8N/webhook/clinic/check-slots` | `preferred_date` (string, required): "Day the patient wants as YYYY-MM-DD. Work it out from today's date." · `time_of_day` (string, optional): "morning, afternoon or evening" | Find free appointment times on a day. Call it before offering any new time. Offer at most two of the returned times. |
| `reschedule_appointment` | POST `N8N/webhook/clinic/reschedule` | `new_date` (string, required): "YYYY-MM-DD from check_available_slots" · `new_time` (string, required): "One of the returned times, e.g. 10:30 AM" | Move the appointment after the patient has chosen one of the available times. |
| `confirm_appointment` | POST `N8N/webhook/clinic/confirm` | none | Record that the patient will come to their current appointment. |
| `cancel_appointment` | POST `N8N/webhook/clinic/cancel` | `reason` (string, optional): "Reason in a few words" | Cancel the appointment when the patient clearly says they do not want it. |

Wait message for `check_available_slots` and `reschedule_appointment`: `One moment.`

The agent sends the patient's Excel row (`name`, `mr_no`, `department`, `doctor_name`, ...) with every request,
so the workflow finds the right event without asking the patient for an ID. Events are matched by the MR
number in their title or description, within the next 90 days.

## Test without a phone call

```
curl -X POST N8N/webhook/clinic/check-slots -H "Content-Type: application/json" \
  -d '{"preferred_date":"2026-12-18","time_of_day":"morning","_variables":{"mr_no":"NEH-240233"}}'
```

## Limits (fine for a demo, change before real use)

- One calendar for all doctors. Per-doctor: one calendar each and pick `CALENDAR_ID` from `doctor_name`.
- A reschedule does not re-check that the slot is still free (the agent checks just before).
- For real patient data: set `API_KEY` in **Prepare** and add the header `x-agent-key: <same value>` to
  each function; keep diagnosis details out of event titles.
