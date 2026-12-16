"""File storage for recordings and voice-clone audio.

Firebase Storage (a Google Cloud Storage bucket) when FIREBASE_STORAGE_BUCKET is set - required in production,
because a container's local disk (Render, Cloud Run, Container Apps ...) is wiped on every deploy and restart.
Otherwise a local folder, for development only.
"""
import asyncio
import datetime
import logging
import os
import threading

from ..config import settings

log = logging.getLogger("storage")
_bucket = None
_lock = threading.Lock()


def using_cloud() -> bool:
    return bool(settings.FIREBASE_STORAGE_BUCKET)


def _gcs():
    global _bucket
    if _bucket is None:
        with _lock:
            if _bucket is None:
                from google.cloud import storage as gcs
                from ..firebase import credentials
                creds, project = credentials()
                _bucket = gcs.Client(project=project, credentials=creds).bucket(settings.FIREBASE_STORAGE_BUCKET)
    return _bucket


def _local(path: str) -> str:
    root = os.path.normpath(os.path.abspath(settings.UPLOAD_DIR))
    p = os.path.normpath(os.path.join(root, path))
    if not p.startswith(root + os.sep):
        raise ValueError("bad path")
    return p


def put_file(path: str, src_file: str, content_type: str = "application/octet-stream"):
    if using_cloud():
        _gcs().blob(path).upload_from_filename(src_file, content_type=content_type)
        return
    dst = _local(path)
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    with open(src_file, "rb") as s, open(dst, "wb") as d:
        while chunk := s.read(1 << 20):
            d.write(chunk)


def put_bytes(path: str, data: bytes, content_type: str = "application/octet-stream"):
    if using_cloud():
        _gcs().blob(path).upload_from_string(data, content_type=content_type)
        return
    dst = _local(path)
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    with open(dst, "wb") as f:
        f.write(data)


def get_bytes(path: str) -> bytes:
    if using_cloud():
        return _gcs().blob(path).download_as_bytes()
    with open(_local(path), "rb") as f:
        return f.read()


def exists(path: str) -> bool:
    try:
        if using_cloud():
            return _gcs().blob(path).exists()
        return os.path.isfile(_local(path))
    except Exception:
        return False


def delete(path: str):
    try:
        if using_cloud():
            _gcs().blob(path).delete()
        else:
            os.remove(_local(path))
    except Exception:
        pass


def local_path(path: str) -> str | None:
    """Path of a locally stored file that exists, else None."""
    if using_cloud():
        return None
    p = _local(path)
    return p if os.path.isfile(p) else None


def signed_url(path: str, minutes: int = 30) -> str | None:
    """Short-lived direct download URL (V4 signed). None for local storage, or when the credentials cannot sign
    (no service-account key) - the API then streams the file itself."""
    if not using_cloud():
        return None
    try:
        return _gcs().blob(path).generate_signed_url(version="v4", method="GET",
                                                     expiration=datetime.timedelta(minutes=minutes))
    except Exception as e:
        log.warning("cannot sign a storage URL (%s) - streaming through the API instead", e)
        return None


async def aput_file(path: str, src_file: str, content_type: str):
    await asyncio.to_thread(put_file, path, src_file, content_type)
