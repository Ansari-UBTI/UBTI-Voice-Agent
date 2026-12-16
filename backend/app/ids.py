"""Readable, stable document ids.

Each id is built from a field that identifies the record and does not change afterwards, so the Firestore console
shows what a document is at a glance:

    tenants            ubti-platform-3f9a                      company name + 4-char suffix
    users              ann@acme.com                            email (unique, cannot be changed in the app)
    agents             hospital-receptionist-7k2f              name at creation + suffix
    agent_versions     hospital-receptionist-7k2f-v3           agent + version number
    agent_tools        hospital-receptionist-7k2f-check-order-x9p1
    phone_numbers      +919876543210                           the number (unique)
    provider_credentials  ubti-platform-3f9a-twilio            tenant + provider (one per provider)
    calls              20261216-153012-919876543210-a1b2       start time (UTC) + other party's number + suffix
    call_transcripts   <call id>-00012500-k3m9                 call + offset in ms + suffix
    knowledge_docs     refund-policy-q8w2                      document name + suffix
    knowledge_chunks   refund-policy-q8w2-0007                 document + chunk number
    campaigns          december-renewals-m4n6                  batch name + suffix
    campaign_contacts  december-renewals-m4n6-919876543210     batch + phone (unique in a batch)
    voices             priya-voice-z5c1                        voice name + suffix
    api_keys           key-zapier-p0o9                         key name + suffix
    webhooks           hook-hooks-example-com-l2k8             endpoint host + suffix
    audit_logs         20261216-153012-agent-update-r7t3       time + action + suffix

The suffix keeps ids unique when two records share a name, and a later rename does not change the id (the
name shown in the dashboard is the `name` field). Pass `seed` to get the same suffix every time (migrations).
"""
import datetime
import hashlib
import re
import secrets
import unicodedata
from urllib.parse import urlparse

_ALPHA = "0123456789abcdefghijklmnopqrstuvwxyz"


def slug(text, limit: int = 40) -> str:
    t = unicodedata.normalize("NFKD", str(text or "")).encode("ascii", "ignore").decode()
    t = re.sub(r"[^a-z0-9]+", "-", t.lower()).strip("-")
    return t[:limit].rstrip("-")


def digits(text) -> str:
    return re.sub(r"\D", "", str(text or ""))


def suffix(seed: str | None = None, n: int = 4) -> str:
    if seed:
        h = int(hashlib.sha1(seed.encode()).hexdigest(), 16)
        return "".join(_ALPHA[(h >> (6 * i)) % 36] for i in range(n))
    return "".join(secrets.choice(_ALPHA) for _ in range(n))


def _stamp(v) -> str:
    if isinstance(v, str) and v:
        try:
            v = datetime.datetime.fromisoformat(v.replace("Z", "+00:00"))
        except ValueError:
            v = None
    if isinstance(v, datetime.datetime):
        if v.tzinfo:
            v = v.astimezone(datetime.timezone.utc).replace(tzinfo=None)
        return v.strftime("%Y%m%d-%H%M%S")
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%d-%H%M%S")


def _clean(i: str) -> str:
    """Firestore ids: no '/', not '.' or '..', at most 1500 bytes."""
    i = i.replace("/", "-").strip()
    return i[:300] if i not in ("", ".", "..") else suffix()


def make(coll: str, row: dict, seed: str | None = None) -> str:
    """The id for a new document of `coll` (row = its fields)."""
    s = suffix(seed)
    g = row.get
    if coll == "users" and "@" in str(g("email") or ""):
        i = str(g("email")).strip().lower()
    elif coll == "phone_numbers" and digits(g("number")):
        i = "+" + digits(g("number"))
    elif coll == "agent_versions" and g("agent_id") and g("version") is not None:
        i = f"{g('agent_id')}-v{int(g('version'))}"
    elif coll == "knowledge_chunks" and g("doc_id") and g("seq") is not None:
        i = f"{g('doc_id')}-{int(g('seq')):04d}"
    elif coll == "campaign_contacts" and g("campaign_id") and digits(g("phone")):
        i = f"{g('campaign_id')}-{digits(g('phone'))}"
    elif coll == "provider_credentials" and g("tenant_id") and g("provider"):
        i = f"{g('tenant_id')}-{slug(g('provider'))}"
    elif coll == "calls":
        other = g("from_number") if g("direction") == "inbound" else g("to_number")
        i = f"{_stamp(g('started_at'))}-{digits(other) or slug(g('provider')) or 'call'}-{s}"
    elif coll == "call_transcripts" and g("call_id"):
        i = f"{g('call_id')}-{int(g('offset_ms') or 0):08d}-{s}"
    elif coll == "agent_tools":
        i = f"{g('agent_id') or 'agent'}-{slug(g('name'), 30) or 'function'}-{s}"
    elif coll == "audit_logs":
        i = f"{_stamp(g('created_at'))}-{slug(g('action'), 30) or 'event'}-{s}"
    elif coll == "api_keys":
        i = f"key-{slug(g('name'), 30) or 'api'}-{s}"
    elif coll == "webhooks":
        i = f"hook-{slug(urlparse(str(g('url') or '')).hostname or '', 30) or 'endpoint'}-{s}"
    else:            # tenants, agents, knowledge_docs, campaigns, voices ...
        base = {"tenants": "tenant", "agents": "agent", "knowledge_docs": "doc", "campaigns": "batch",
                "voices": "voice"}.get(coll, coll.rstrip("s"))
        i = f"{slug(g('name')) or base}-{s}"
    return _clean(i)


def has_suffix(coll: str, row: dict) -> bool:
    """True when make() adds a random part (a clash can be retried with a new id)."""
    if coll == "users" and "@" in str(row.get("email") or ""):
        return False
    if coll == "phone_numbers" and digits(row.get("number")):
        return False
    if coll == "agent_versions" and row.get("agent_id") and row.get("version") is not None:
        return False
    if coll == "knowledge_chunks" and row.get("doc_id") and row.get("seq") is not None:
        return False
    if coll == "campaign_contacts" and row.get("campaign_id") and digits(row.get("phone")):
        return False
    if coll == "provider_credentials" and row.get("tenant_id") and row.get("provider"):
        return False
    return True
