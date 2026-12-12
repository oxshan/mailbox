"""Authentication helpers: admin JWT and multi-API-Key verification."""
import hashlib
import hmac
import secrets
import threading
import time
from functools import wraps

import jwt
from flask import current_app, g, jsonify, request

_LOGIN_FAILURES = {}
_GLOBAL_FAILURES = []
_LOGIN_LOCK = threading.Lock()
_MAX_IP_FAILURES = 20
_MAX_GLOBAL_FAILURES = 80
_WINDOW_SECONDS = 300
_TOUCH_INTERVAL_SECONDS = 10


def hash_api_key(raw_key):
    return hashlib.sha256(raw_key.encode("utf-8")).hexdigest()


def generate_api_key():
    raw = "mb_" + secrets.token_hex(24)
    prefix = raw[:11] + "…"
    return raw, prefix, hash_api_key(raw)


def verify_admin_credentials(mail_app, username, password):
    expected_user = mail_app.cfg.admin_username
    expected_pass = mail_app.admin_password
    u_ok = hmac.compare_digest(str(username or "").encode("utf-8"), expected_user.encode("utf-8"))
    p_ok = hmac.compare_digest(str(password or "").encode("utf-8"), expected_pass.encode("utf-8"))
    return u_ok and p_ok


def _prune_failures_locked(now):
    global _GLOBAL_FAILURES
    cutoff = now - _WINDOW_SECONDS
    _GLOBAL_FAILURES = [ts for ts in _GLOBAL_FAILURES if ts > cutoff]
    expired_ips = []
    for ip, timestamps in _LOGIN_FAILURES.items():
        fresh = [ts for ts in timestamps if ts > cutoff]
        if fresh:
            _LOGIN_FAILURES[ip] = fresh
        else:
            expired_ips.append(ip)
    for ip in expired_ips:
        del _LOGIN_FAILURES[ip]


def check_login_rate_limit(client_ip):
    now = time.time()
    with _LOGIN_LOCK:
        _prune_failures_locked(now)
        if len(_GLOBAL_FAILURES) >= _MAX_GLOBAL_FAILURES:
            return False
        return len(_LOGIN_FAILURES.get(client_ip, ())) < _MAX_IP_FAILURES


def record_login_failure(client_ip):
    now = time.time()
    with _LOGIN_LOCK:
        _prune_failures_locked(now)
        _GLOBAL_FAILURES.append(now)
        _LOGIN_FAILURES.setdefault(client_ip, []).append(now)


def clear_login_failures(client_ip):
    with _LOGIN_LOCK:
        _LOGIN_FAILURES.pop(client_ip, None)


def issue_jwt(username, secret, expire_hours):
    now = time.time()
    exp = now + max(float(expire_hours), 0.01) * 3600
    token = jwt.encode({"sub": username, "iat": int(now), "exp": int(exp)}, secret, algorithm="HS256")
    if isinstance(token, bytes):
        token = token.decode("utf-8")
    return token, exp


def verify_jwt(token, secret):
    if not token:
        return None
    try:
        return jwt.decode(token, secret, algorithms=["HS256"])
    except jwt.PyJWTError:
        return None


def extract_bearer():
    auth = request.headers.get("Authorization", "")
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    return ""


def extract_api_key():
    key = request.headers.get("X-API-Key", "").strip()
    if key:
        return key
    return extract_bearer()


def _unauth(message):
    resp = jsonify({"code": 401, "msg": message, "data": None})
    resp.status_code = 401
    resp.headers["Cache-Control"] = "no-store"
    return resp


def check_jwt():
    """Validate console JWT; returns None on success, or a 401 Response."""
    if getattr(g, "admin_user", None):
        return None
    mail_app = current_app.config["MAIL_APP"]
    payload = verify_jwt(extract_bearer(), mail_app.jwt_secret)
    if not payload:
        return _unauth("未登录或登录已过期")
    g.admin_user = payload.get("sub", mail_app.cfg.admin_username)
    return None


def check_api_key():
    """Validate external API Key; returns None on success, or a 401 Response."""
    if getattr(g, "api_key", None):
        return None
    mail_app = current_app.config["MAIL_APP"]
    raw = extract_api_key()
    if not raw:
        return _unauth("缺少 API Key")
    row = mail_app.store.get_api_key_by_hash(hash_api_key(raw))
    if not row or not row["enabled"]:
        return _unauth("API Key 无效或已禁用")
    last_used = row.get("last_used_at")
    if not last_used or (time.time() - last_used) >= _TOUCH_INTERVAL_SECONDS:
        mail_app.store.touch_api_key(row["id"])
    g.api_key = row
    return None


def require_jwt(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        denied = check_jwt()
        if denied is not None:
            return denied
        return fn(*args, **kwargs)

    return wrapper


def require_api_key(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        denied = check_api_key()
        if denied is not None:
            return denied
        return fn(*args, **kwargs)

    return wrapper
