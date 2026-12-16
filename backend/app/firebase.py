"""Google credentials shared by Firestore (database) and Firebase Storage (recordings, voice-clone audio).

Set the three service-account fields as separate environment variables (from the key JSON you download in
Firebase console > Project settings > Service accounts):

    FIREBASE_PROJECT_ID     "project_id"     e.g. ubti-voice-agent
    FIREBASE_CLIENT_EMAIL   "client_email"   e.g. firebase-adminsdk-xxxxx@ubti-voice-agent.iam.gserviceaccount.com
    FIREBASE_PRIVATE_KEY    "private_key"    -----BEGIN PRIVATE KEY-----\\n...\\n-----END PRIVATE KEY-----\\n
                            (with \\n escapes on one line, or with real line breaks - both work)

Alternative: FIREBASE_CREDENTIALS = the whole JSON, base64 of it, or a path to the .json file.
Neither set: Application Default Credentials (gcloud auth application-default login, or Google Cloud's runtime).
"""
import base64
import json
import os
import threading

from .config import settings

_lock = threading.Lock()
_creds = None
TOKEN_URI = "https://oauth2.googleapis.com/token"


def _unquote(v: str) -> str:
    v = (v or "").strip()
    if len(v) >= 2 and v[0] == v[-1] and v[0] in "'\"":
        v = v[1:-1].strip()
    return v


def _private_key(raw: str) -> str:
    key = _unquote(raw).replace("\\r", "").replace("\\n", "\n").replace("\r\n", "\n")
    if "-----BEGIN PRIVATE KEY-----" not in key or "-----END PRIVATE KEY-----" not in key:
        raise RuntimeError("FIREBASE_PRIVATE_KEY must be the whole \"private_key\" value, from "
                           "-----BEGIN PRIVATE KEY----- to -----END PRIVATE KEY-----")
    return key.strip() + "\n"


def _info() -> dict | None:
    email, key = _unquote(settings.FIREBASE_CLIENT_EMAIL), settings.FIREBASE_PRIVATE_KEY
    if email or key:
        if not (email and key):
            raise RuntimeError("Set both FIREBASE_CLIENT_EMAIL and FIREBASE_PRIVATE_KEY")
        return {"type": "service_account", "project_id": _unquote(settings.FIREBASE_PROJECT_ID),
                "client_email": email, "private_key": _private_key(key), "token_uri": TOKEN_URI}
    raw = _unquote(settings.FIREBASE_CREDENTIALS)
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
        raise RuntimeError("FIREBASE_CREDENTIALS must be service-account JSON, base64 JSON or a path to the file "
                           "(or use FIREBASE_PROJECT_ID + FIREBASE_CLIENT_EMAIL + FIREBASE_PRIVATE_KEY)")


def credentials():
    """(credentials, project_id)"""
    global _creds
    with _lock:
        if _creds is None:
            info = _info()
            project = _unquote(settings.FIREBASE_PROJECT_ID)
            if info:
                from google.oauth2 import service_account
                c = service_account.Credentials.from_service_account_info(
                    info, scopes=["https://www.googleapis.com/auth/cloud-platform"])
                _creds = (c, project or info.get("project_id"))
            else:
                import google.auth
                c, default_project = google.auth.default(scopes=["https://www.googleapis.com/auth/cloud-platform"])
                _creds = (c, project or default_project)
        return _creds
