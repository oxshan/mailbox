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
_LOGIN_LOCK = threading.Lock()
_MAX_FAILURES = 20
_WINDOW_SECONDS = 300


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


def check_login_rate_limit(client_ip):
    now = time.time()
    with _LOGIN_LOCK:
        hits = [ts for ts in _LOGIN_FAILURES.get(client_ip, []) if now - ts < _WINDOW_SECONDS]
        _LOGIN_FAILURES[client_ip] = hits
        return len(hits) < _MAX_FAILURES


def record_login_failure(client_ip):
    now = time.time()
    with _LOGIN_LOCK:
        hits = [ts for ts in _LOGIN_FAILURES.get(client_ip, []) if now - ts < _WINDOW_SECONDS]
        hits.append(now)
        _LOGIN_FAILURES[client_ip] = hits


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


def require_jwt(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        mail_app = current_app.config["MAIL_APP"]
        payload = verify_jwt(extract_bearer(), mail_app.jwt_secret)
        if not payload:
            return _unauth("未登录或登录已过期")
        g.admin_user = payload.get("sub", mail_app.cfg.admin_username)
        return fn(*args, **kwargs)

    return wrapper


def require_api_key(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        mail_app = current_app.config["MAIL_APP"]
        raw = extract_api_key()
        if not raw:
            return _unauth("缺少 API Key")
        row = mail_app.store.get_api_key_by_hash(hash_api_key(raw))
        if not row or not row["enabled"]:
            return _unauth("API Key 无效或已禁用")
        mail_app.store.touch_api_key(row["id"])
        g.api_key = row
        return fn(*args, **kwargs)

    return wrapper
