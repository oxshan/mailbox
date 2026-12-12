"""Console authentication routes (username + password -> JWT)."""
from apiflask import APIBlueprint
from flask import current_app, g, request

from auth import (
    check_login_rate_limit,
    clear_login_failures,
    issue_jwt,
    record_login_failure,
    require_jwt,
    verify_admin_credentials,
)
from routes import err, json_params, ok

bp = APIBlueprint("auth", __name__, url_prefix="/api/auth", enable_openapi=False)


@bp.post("/login")
def login():
    client_ip = request.remote_addr or "unknown"
    if not check_login_rate_limit(client_ip):
        return err(429, "登录失败次数过多，请稍后再试")
    params = json_params()
    username = str(params.get("username") or "").strip()
    password = str(params.get("password") or "")
    mail_app = current_app.config["MAIL_APP"]
    if not username or not password or not verify_admin_credentials(mail_app, username, password):
        record_login_failure(client_ip)
        return err(401, "用户名或密码错误")
    clear_login_failures(client_ip)
    token, expires_at = issue_jwt(mail_app.cfg.admin_username, mail_app.jwt_secret, mail_app.cfg.jwt_expire_hours)
    return ok({"token": token, "username": mail_app.cfg.admin_username, "expires_at": expires_at})


@bp.get("/me")
@require_jwt
def me():
    return ok({"username": g.admin_user})
