# UBTI Voice Agent - v2

Multi-tenant voice AI agent platform (Retell / ElevenLabs style) on **Azure Voice Live** (gpt-realtime), with
**Vobiz**, **Twilio** and **Azure Communication Services** (ACS numbers + your own **SIP trunk** via Direct Routing),
**Firestore** as the database, **Firebase Storage** for recordings, and a React dashboard. One container runs both
the API and the dashboard (deployed on Render).

```
 Caller ──PSTN──> Vobiz / Twilio / ACS (number or SIP trunk via SBC)
                       │  webhook (signed)            │ media WebSocket (signed, bidirectional audio)
                       ▼                              ▼
              ┌──────────────── Render web service (this repo) ──────────────────┐
              │ FastAPI: answer webhooks · CallSession bridge · REST API · UI    │
              │  - silence / voicemail / IVR / DTMF / transfer / recording       │
              │  - functions · knowledge search · variables · live monitor       │
              └──────┬───────────────┬────────────────┬─────────────┬────────────┘
                     │ WebSocket     │ gRPC           │ HTTPS       │ Redis (optional, multi-replica)
                     ▼               ▼                ▼             ▼
              Azure Voice Live   Firestore       Firebase      pub/sub + live registry
                                                 Storage (recordings, voice clones)
              (gpt-realtime)     (+ Azure OpenAI: post-call analysis, embeddings)
```

---

## 1. What's new in v2

| Area | What you get |
|---|---|
| **Bug fixes** | "Start batch" and "Approve voice" no longer crash (worker-thread event-loop bug). A paused agent no longer answers calls. "Who speaks first" setting replaces the misleading empty-first-message hint. Transfer works on Vobiz (and no longer gets hung up on Twilio). Functions tab added. |
| **Azure SIP (ACS)** | ACS Call Automation: ACS phone numbers **and Direct Routing SIP trunks**, inbound via Event Grid, outbound calls, bidirectional 24 kHz audio, DTMF, cold + warm transfer, ring timeout. |
| **Call handling** | End call on silence, "are you still there?" reminders, pause before speaking, voicemail detection (carrier AMD on Twilio/Vobiz + AI detection) with hang up or leave-a-message, IVR hang-up, call-screening message, ring duration, max duration. |
| **Dynamic variables** | `{{customer_name}}`, `{{due_amount}}`... in prompt, first message, voicemail text and functions. Filled from the outbound API, batch CSV columns or agent defaults. System variables: `current_time`, `current_date`, `day_of_week`, `user_number`, `agent_number`, ... |
| **Functions** | Dashboard tab: method, URL with variables, headers, parameters, wait message, timeout, **retries**, test button. |
| **Transfers** | Cold transfer on Vobiz / Twilio / ACS. Warm transfer: Twilio & Vobiz whisper an AI briefing to the human first; ACS adds the human, the AI introduces the caller, then leaves. |
| **Recordings** | Two-channel recording (caller left / agent right) made inside the bridge for every provider, MP3, stored in Firebase Storage, player in call details. |
| **Post-call analysis** | Built-ins (summary, sentiment, outcome, language, call successful, reached voicemail) + **custom fields** (string/number/boolean/enum). Re-run analysis. Webhooks `call.started`, `call.ended`, `call.analyzed` (HMAC signed, retried). CSV export includes custom fields. |
| **Security** | Every provider URL signed (outbound `?sig=`, inbound per-tenant key `?k=`, media WebSocket signature in path). Weak `JWT_SECRET` refused. Roles enforced (viewer read-only, member builds, admin manages numbers/keys/team/privacy). SSRF guard on functions, knowledge URLs and webhooks. |
| **Knowledge base** | No more silent cut-off at 15k: small KBs go in the prompt, large ones are chunked and searched during the call (`search_knowledge` tool) - Azure OpenAI embeddings or BM25 keyword fallback. Re-fetch URL, re-index. |
| **Agent versions** | Edits are saved as a draft; **Publish** creates a version used by live calls; view, restore, roll back. Browser test uses the draft. |
| **Cost** | Real per-call cost from Voice Live token usage x model rates + telephony minutes x carrier rate (rates configurable). |
| **Boosted keywords** | Phrase list for names/brands sent to Voice Live transcription. |
| **Keypad (DTMF)** | Timeout, termination key, digit limit (Twilio, ACS, browser test keypad). |
| **Batch calls** | Database-driven scheduler (restart-safe, multi-replica-safe): calling windows + days + timezone, retries for no-answer/busy/voicemail, stop, retry-failed, CSV columns become variables, up to 20 parallel. |
| **Live monitoring** | Live Calls page: all calls in progress, live transcript, end call (works across replicas). |
| **Privacy** | PII redaction of transcripts/summaries/webhooks (phone, email, card, Emirates ID, Aadhaar, PAN, IBAN, spoken numbers) + data retention period (auto-delete). |
| **Multi-replica** | Set `REDIS_URL` and run several replicas: control/monitor messages, live-call registry, transfer state and the scheduler lock go through Redis. |

---

## 2. Where it runs (and why not Firebase Functions)

Every call - Vobiz, Twilio, ACS and the browser test - is a **WebSocket that stays open for the whole call** and streams
audio both ways between the phone line and Voice Live. Cloud Functions for Firebase only answer one HTTP request at a
time (no WebSocket server) and throttle work after the response (recording upload, post-call analysis). So the backend
runs as a long-lived container: **Render** (current), or Google Cloud Run / Azure Container Apps - the same Dockerfile.

Data lives in Firebase, not on the server: **Firestore** holds every record and **Firebase Storage** every recording
and voice-clone sample. A container's disk is wiped on each deploy and restart, so nothing may be kept there.

### Data model (Firestore)

One collection per entity, one document per record (see `backend/app/schema.py`). Document ids are readable and built
from a field that does not change (`backend/app/ids.py`): `agents/hospital-receptionist-7k2f`, `users/ann@acme.com`,
`phone_numbers/+919876543210`, `calls/20261216-153012-919876543210-a1b2`, `agent_versions/<agent>-v3`. The suffix
keeps ids unique; renaming a record changes its `name` field, not its id.

| Collection | What | Main fields |
|---|---|---|
| `tenants` | customer accounts | name, plan, status, minutes_quota, max_concurrent_calls, timezone, pii_redaction, retention_days |
| `users` | dashboard users | tenant_id, email, role (owner/admin/member/viewer), password_hash, is_active, is_superadmin |
| `agents` | voice agents (draft + published config) | tenant_id, name, prompts, voice, language, model, call handling, published_json, published_version |
| `agent_versions` | published snapshots (rollback) | agent_id, version, config_json, note, created_by |
| `agent_tools` | custom functions | agent_id, name, method, url, headers_json, parameters_json, timeout_sec, retries, enabled |
| `phone_numbers` | numbers and their agent | tenant_id, provider, number, agent_id, status |
| `provider_credentials` | tenant's own Vobiz / Twilio / ACS keys (encrypted) | tenant_id, provider, account_id, auth_token_enc |
| `calls` | every call | tenant_id, agent_id, direction, from/to, status, started_at, duration_sec, cost, summary, sentiment, outcome, analysis_json, recording_path |
| `call_transcripts` | one document per spoken turn | call_id, role, text, offset_ms |
| `knowledge_docs` | knowledge base documents | tenant_id, agent_id (null = shared), name, content, chars, chunks, embedded |
| `knowledge_chunks` | search chunks + embeddings | doc_id, tenant_id, agent_id, seq, text, embedding (float32 bytes) |
| `campaigns` / `campaign_contacts` | batch calls and their contacts | status, window, concurrency, attempts, next_attempt_at, call_id |
| `voices` | cloned voices | tenant_id, consent_path, sample_path, status, speaker_profile_id |
| `api_keys`, `webhooks`, `audit_logs` | developer settings and history | tenant_id, ... |

Every document has every field (null when unset) and every tenant-owned document carries `tenant_id`, which every
query filters on. Composite indexes are in `firestore.indexes.json`; large text fields are excluded from indexing.
The dashboard never reads Firestore directly - `firestore.rules` and `storage.rules` deny all client access and the
backend uses a service account.

---

## 3. Set up Firebase (once)

1. [Firebase console](https://console.firebase.google.com) > your project (or **Add project**).
2. **Build > Firestore Database > Create database**, *Native mode*, location close to your server and to Voice Live
   (e.g. `europe-west1` for a Frankfurt / Sweden setup, `asia-south1` for India). The location cannot be changed later.
3. **Build > Storage > Get started** (needs the Blaze plan). Note the bucket name, e.g. `my-project.firebasestorage.app`.
4. **Project settings > Service accounts > Generate new private key** - a JSON file. Keep it secret.
5. Deploy the indexes and the deny-all rules from the repo root:
   ```bash
   npm i -g firebase-tools && firebase login
   firebase deploy --only firestore:indexes,firestore:rules,storage --project <project-id>
   ```
   Index builds take a few minutes; the call history is slow or errors until they finish.

## 4. Run locally

Prereqs: Python 3.12, Node 20+, ffmpeg (optional, MP3 recordings), a tunnel (ngrok / Cloudflare) for phone calls.

```bash
# backend
cd backend
python -m venv .venv && source .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -r requirements.txt
# backend/.env: JWT_SECRET, FIREBASE_PROJECT_ID / FIREBASE_CLIENT_EMAIL / FIREBASE_PRIVATE_KEY, FIREBASE_STORAGE_BUCKET,
#               Voice Live, Azure OpenAI, PUBLIC_BASE_URL (tunnel URL)
uvicorn app.main:app --reload --port 8000

# dashboard (second terminal)
cd frontend
npm install
npm run dev                   # http://localhost:5173  (talks to http://localhost:8000)
```

## 5. Deploy on Render

Web service > **Docker** (Dockerfile at the repo root), instance with at least 1 GB RAM, **not** the free plan (it
sleeps after 15 minutes and the first call after that fails while it wakes up). Environment variables:

| Variable | Value |
|---|---|
| `FIREBASE_PROJECT_ID` | `project_id` from the service-account key file, e.g. `ubti-voice-agent` |
| `FIREBASE_CLIENT_EMAIL` | `client_email` from the key file |
| `FIREBASE_PRIVATE_KEY` | `private_key` from the key file, from `-----BEGIN PRIVATE KEY-----` to `-----END PRIVATE KEY-----\n` (the `\n` escapes may stay) |
| `FIREBASE_STORAGE_BUCKET` | `my-project.firebasestorage.app` |
| `PUBLIC_BASE_URL`, `FRONTEND_ORIGIN` | `https://<service>.onrender.com` (or your domain) |
| `JWT_SECRET`, `ADMIN_EMAIL`, `ADMIN_PASSWORD` | as before |
| `AZURE_VOICELIVE_*`, `AZURE_OPENAI_*`, `AZURE_SPEECH_*`, `VOBIZ_*`, `TWILIO_*`, `ACS_CONNECTION_STRING` | as before |

Check the log for `Connected to Firestore` and
`UBTI Voice Agent ready`; Admin > Health shows Firestore and Firebase Storage as connected.

Every deploy restarts the service and ends live calls - deploy in quiet hours.

**Scaling beyond one instance**: set `REDIS_URL` (e.g. Render Key Value) and raise the instance count. Each live call is
one WebSocket on one instance.

---

## 6. Connect phone numbers

All webhook URLs are shown in the dashboard: **Phone Numbers > Setup** (owner/admin only). They contain your account key - keep them private.

### Vobiz (India)
Console > Voice > Applications: Answer URL = the dashboard's *Answer URL* (POST), Hangup URL = *Status URL*. Attach the app to the number.
Outbound, batch, ring timeout (`hangup_on_ring`), answering-machine detection and transfers use the REST API with the saved credentials.

### Twilio
Number > Voice: "A call comes in" = *Answer URL* (POST), "Call status changes" = *Status URL*. Outbound calls use
`MachineDetection` (+ `DetectMessageEnd` when leaving voicemails) and `Timeout` (ring duration).

### Azure Communication Services - "Azure SIP"
ACS Call Automation is Microsoft's documented way to connect phone calls to Voice Live. It covers two cases with the same code:
* **ACS phone numbers** bought in Azure (availability depends on the country - check *Phone numbers > Get* in the portal), and
* **Direct Routing**: connect a carrier SIP trunk (e.g. your Kaleyra / local carrier trunk) through a **Microsoft-certified SBC**
  (AudioCodes, Ribbon, Oracle, ... or an SBC-as-a-service provider). This is how you keep your own carrier and numbers.

```bash
az communication create -n ubti-acs -g $RG --location global --data-location UAE      # or India, Europe, ...
az communication list-key -n ubti-acs -g $RG --query primaryConnectionString -o tsv    # -> ACS_CONNECTION_STRING
```
1. Put the connection string in `ACS_CONNECTION_STRING` (platform-wide) **or** per tenant in the dashboard: Phone Numbers > Azure (ACS) card > key icon.
2. **Numbers:** Portal > ACS resource > *Phone numbers* > Get, **or** *Direct routing*:
   - *Domains*: add and verify the domain of your SBC (TXT record),
   - *Session Border Controllers*: add the SBC FQDN (TLS 5061, public CA certificate on the SBC),
   - *Voice routes*: number pattern (e.g. `^\+971\d+$`) -> your SBC.
   - On the SBC: trunk to the carrier on one side, to `sip.pstnhub.microsoft.com` (+ `sip2`/`sip3`) on the other, SRTP.
3. **Incoming calls:** subscribe the ACS resource to Event Grid with the *Event Grid webhook URL* from Phone Numbers > Setup:
   ```bash
   ACS_ID=$(az communication show -n ubti-acs -g $RG --query id -o tsv)
   az eventgrid event-subscription create --name ubti-incoming-call --source-resource-id $ACS_ID \
     --endpoint "https://<your-host>/telephony/acs/incoming?k=<key>" \
     --included-event-types Microsoft.Communication.IncomingCall
   ```
   (The validation handshake is answered automatically.)
4. In the dashboard add the number with provider **Azure (ACS)** (+E.164, for Direct Routing the number your trunk delivers) and assign an agent.

Per-call events (connected, disconnected, transfer, participant joined) come back on a signed callback URL that is set
automatically for every call - nothing to configure.

---

## 7. Upgrading from v1 (checklist)

1. **Secrets**: set a strong `JWT_SECRET` (the app refuses the sample one outside `DEV_MODE`). Put the old value in
   `OLD_JWT_SECRET` so saved Vobiz/Twilio tokens can still be decrypted (or re-enter them). Everyone signs in again.
2. **Database**: on first start every agent that was never published is published as **v1** (`python -m app.migrate`).
3. **Webhook URLs changed** (now signed). Deploy with `ALLOW_UNSIGNED_WEBHOOKS=true`, update each Vobiz/Twilio number
   with the URLs from Phone Numbers > Setup, test a call, then set `ALLOW_UNSIGNED_WEBHOOKS=false`.
4. **Publish after editing**: agent edits are drafts now - press **Publish** for live calls to use them.
5. **Recordings / voice clones** need `FIREBASE_STORAGE_BUCKET` in production (a server's local disk is temporary).
6. Existing knowledge documents work immediately; press **Re-index** on the Knowledge page after enabling embeddings.
7. Roles are enforced now: give team members `member` (builds agents) or `admin` (numbers, keys, team) as needed.

---

## 8. API quick reference

```bash
# Outbound call with variables + metadata (API key from Developers page)
curl -X POST https://<host>/api/calls/outbound -H "X-API-Key: ubti_xxx" -H "Content-Type: application/json" \
  -d '{"agent_id":"<id>","phone_number_id":"<id>","to":"+971501234567",
       "variables":{"customer_name":"Aisha","due_amount":"1200 AED"},"metadata":{"crm_id":"L-1029"}}'

# End a live call
curl -X POST https://<host>/api/calls/<call_id>/end -H "X-API-Key: ubti_xxx"
```

Webhooks: `POST` JSON `{"event": "call.analyzed", "data": {...call, transcript, analysis: {custom: {...}}}}` with headers
`X-UBTI-Event` and `X-UBTI-Signature` = hex HMAC-SHA256 of the raw body with the endpoint's signing secret.
```python
import hmac, hashlib
ok = hmac.compare_digest(hmac.new(secret.encode(), raw_body, hashlib.sha256).hexdigest(), request.headers["X-UBTI-Signature"])
```
Interactive API docs: `https://<host>/docs`.

---

## 9. Good to know

* **Run one uvicorn worker per container** (the Dockerfile does). Scale with replicas + `REDIS_URL`, not workers.
* **Keypad (DTMF)**: Twilio and ACS send keypad presses in the media stream; Vobiz's stream currently does not (the code handles it if Vobiz adds a `dtmf` event).
* **Voicemail on ACS**: ACS has no carrier answering-machine detection, so on ACS the agent's own detection is used.
* **Warm transfer on Vobiz** uses `<Dial confirmSound>` to play the briefing - verify the behaviour on your Vobiz account.
* **Pricing defaults are placeholders**: put your Azure Voice Live / carrier rates in `PRICING_JSON` for accurate per-call costs.
* **Boosted keywords** use Voice Live's `phrase_list` (azure-speech transcription). If Voice Live rejects the settings, the bridge automatically retries with reduced settings (see logs: "settings level").
* Recordings cover the AI part of the call; after a transfer the human conversation is not recorded.
