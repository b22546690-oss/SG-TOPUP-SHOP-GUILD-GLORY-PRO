"""Small Firebase Realtime Database JSON store with safe one-time local migration."""
import json
import os
import threading
from pathlib import Path

_LOCK = threading.RLock()
_APP = None
_INIT_ERROR = None
_ENV_KEY = "FIREBASE_SERVICE_ACCOUNT_JSON"
_DATABASE_URL = "https://ff-giuld-glory-bot-default-rtdb.firebaseio.com"


def _firebase_app():
    global _APP, _INIT_ERROR
    if _APP is not None:
        return _APP
    if _INIT_ERROR is not None:
        raise RuntimeError("Firebase Admin initialization previously failed") from _INIT_ERROR
    raw = os.environ.get(_ENV_KEY, "").strip()
    if not raw:
        return None
    with _LOCK:
        if _APP is not None:
            return _APP
        try:
            import firebase_admin
            from firebase_admin import credentials
            from firebase_admin import db
            service_account = json.loads(raw)
            options = {"databaseURL": _DATABASE_URL}
            if firebase_admin._apps:
                _APP = firebase_admin.get_app()
            else:
                _APP = firebase_admin.initialize_app(
                    credentials.Certificate(service_account), options
                )
            return _APP
        except Exception as exc:
            _INIT_ERROR = exc
            raise RuntimeError("Firebase Admin initialization failed; check Railway variable formatting") from exc


def _local_read(local_path, default):
    path = Path(local_path)
    try:
        if path.is_file():
            with path.open("r", encoding="utf-8") as handle:
                return json.load(handle), True
    except Exception:
        pass
    return default, False


def _write_local(local_path, value):
    path = Path(local_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + ".tmp")
    with temp.open("w", encoding="utf-8") as handle:
        json.dump(value, handle, ensure_ascii=False, indent=2)
    os.replace(str(temp), str(path))


def load_json(key, local_path, default):
    """Firebase is authoritative; migrate local JSON only when the DB node is empty."""
    app = _firebase_app()
    if app is None:
        value, _ = _local_read(local_path, default)
        return value
    from firebase_admin import db
    ref = db.reference("app_data/" + str(key), app=app)
    try:
        remote_value = ref.get()
    except Exception:
        # Do not migrate/write on a transient read failure.
        value, _ = _local_read(local_path, default)
        return value
    if remote_value is not None:
        return remote_value
    local_value, exists = _local_read(local_path, default)
    if exists:
        # One-time migration: never replace a non-empty Firebase node.
        ref.set(local_value)
        return local_value
    # Initialize an empty node only when Firebase has no value and no local file exists.
    ref.set(default)
    return default


def save_json(key, local_path, value):
    """Write to Firebase first, then keep a local best-effort mirror."""
    app = _firebase_app()
    if app is not None:
        from firebase_admin import db
        db.reference("app_data/" + str(key), app=app).set(value)
    _write_local(local_path, value)
