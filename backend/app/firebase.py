"""Google credentials shared by Firestore (database) and Firebase Storage (recordings, voice-clone audio).

FIREBASE_CREDENTIALS may be the service-account JSON itself (handy on Render: paste it as one env var),
the same JSON base64-encoded, or a path to the .json file. Unset: Application Default Credentials
(gcloud auth application-default login, or the runtime's service account on Google Cloud).
"""
import base64
import json
import os
import threading

from .config import settings

_lock = threading.Lock()
_creds = None


def _info() -> dict | None:
    raw = (settings.FIREBASE_CREDENTIALS or "").strip()
    if not raw:
        return None
    if raw.startswith("{"):
        return json.loads(raw)
    if os.path.isfile(raw):
        with open(raw, encoding="utf-8") as f:
            return json.load(f)
    try:
        return json.loads(base64.b64decode(raw).decode("utf-8"))
    except Exception:
        raise RuntimeError("FIREBASE_CREDENTIALS must be service-account JSON, base64 JSON or a path to the file")


def credentials():
    """(credentials, project_id)"""
    global _creds
    with _lock:
        if _creds is None:
            info = _info()
            if info:
                from google.oauth2 import service_account
                c = service_account.Credentials.from_service_account_info(
                    info, scopes=["https://www.googleapis.com/auth/cloud-platform"])
                _creds = (c, settings.FIREBASE_PROJECT_ID or info.get("project_id"))
            else:
                import google.auth
                c, project = google.auth.default(scopes=["https://www.googleapis.com/auth/cloud-platform"])
                _creds = (c, settings.FIREBASE_PROJECT_ID or project)
        return _creds
