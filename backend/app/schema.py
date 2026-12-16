"""The data model: one Firestore collection per entity, one document per row, document id = the row's `id`.

Every document carries every field listed here (missing ones are written as null), so equality-on-null queries
and ordering behave the same for old and new documents. Types: str, int, float, bool, dt (timestamp), bytes.
Fields ending in _json hold JSON text (parsed by the code that reads them).

Multi-tenant isolation: every tenant-owned document has tenant_id, and every query filters on it.
"""

ID = "id str"

COLLECTIONS: dict[str, str] = {
    "tenants": """id str, name str, plan str, status str, country str, timezone str, minutes_quota int,
        max_concurrent_calls int, webhook_key str, pii_redaction bool, retention_days int, created_at dt""",
    "users": """id str, tenant_id str, email str, name str, role str, password_hash str, is_superadmin bool,
        is_active bool, created_at dt, last_login_at dt""",
    "agents": """id str, tenant_id str, name str, first_message str, system_prompt str, language str,
        auto_detect_language bool, voice_type str, voice_name str, voice_rate float, speaker_profile_id str,
        model str, temperature float, max_call_seconds int, transfer_number str, end_call_enabled bool,
        interrupt_sensitivity str, status str, created_at dt, updated_at dt,
        start_speaker str, begin_delay_ms int, silence_end_seconds int, reminder_seconds int, reminder_max int,
        voicemail_detection bool, voicemail_action str, voicemail_message str, ivr_hangup bool,
        screening_message str, ring_seconds int, dtmf_enabled bool, dtmf_timeout_ms int, dtmf_terminator str,
        dtmf_max_digits int, recording_enabled bool, boosted_keywords str, transfer_mode str,
        transfer_ring_seconds int, analysis_fields_json str, variables_json str, published_json str,
        published_version int, published_at dt""",
    "agent_tools": """id str, tenant_id str, agent_id str, name str, description str, method str, url str,
        headers_json str, parameters_json str, wait_message str, timeout_sec int, retries int, enabled bool,
        created_at dt""",
    "agent_versions": """id str, tenant_id str, agent_id str, version int, config_json str, note str,
        created_by str, created_at dt""",
    "phone_numbers": """id str, tenant_id str, provider str, number str, label str, agent_id str, country str,
        status str, created_at dt""",
    "provider_credentials": """id str, tenant_id str, provider str, account_id str, auth_token_enc str,
        updated_at dt""",
    "calls": """id str, tenant_id str, agent_id str, phone_number_id str, campaign_id str, provider str,
        direction str, from_number str, to_number str, status str, provider_call_id str, started_at dt,
        answered_at dt, ended_at dt, duration_sec int, cost_usd float, transferred bool, error str, summary str,
        sentiment str, outcome str, language str, ended_reason str, in_voicemail bool, call_successful bool,
        analysis_json str, variables_json str, metadata_json str, usage_json str, cost_ai_usd float,
        cost_telephony_usd float, recording_path str, agent_version int, transfer_target str""",
    "call_transcripts": """id str, call_id str, role str, text str, offset_ms int, created_at dt""",
    "knowledge_docs": """id str, tenant_id str, agent_id str, name str, source_type str, source_url str,
        content str, chars int, chunks int, embedded bool, created_at dt""",
    "knowledge_chunks": """id str, doc_id str, tenant_id str, agent_id str, seq int, text str, embedding bytes,
        created_at dt""",
    "voices": """id str, tenant_id str, name str, locale str, talent_name str, company_name str,
        consent_path str, sample_path str, status str, speaker_profile_id str, error str, review_note str,
        created_by str, created_at dt""",
    "api_keys": """id str, tenant_id str, name str, key_prefix str, key_hash str, revoked bool, created_at dt,
        last_used_at dt""",
    "webhooks": """id str, tenant_id str, url str, events str, secret str, active bool, created_at dt,
        last_status str, last_fired_at dt, last_error str""",
    "audit_logs": """id str, tenant_id str, user_id str, action str, detail str, created_at dt""",
    "campaigns": """id str, tenant_id str, name str, agent_id str, phone_number_id str, status str,
        concurrency int, total int, completed int, failed int, created_at dt, started_at dt, window_start str,
        window_end str, window_days str, timezone str, max_attempts int, retry_delay_min int, finished_at dt""",
    "campaign_contacts": """id str, campaign_id str, phone str, name str, status str, attempts int, call_id str,
        variables_json str, next_attempt_at dt, last_attempt_at dt, last_error str""",
}


def _parse(spec: str) -> dict[str, str]:
    out = {}
    for part in spec.split(","):
        name, kind = part.split()
        out[name] = kind
    return out


FIELDS: dict[str, dict[str, str]] = {name: _parse(spec) for name, spec in COLLECTIONS.items()}
