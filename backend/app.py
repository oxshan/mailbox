"""APIFlask application factory: registers console/open blueprints, error handlers, and SPA static serving."""
import ipaddress
import mimetypes
import os

from apiflask import APIFlask, HTTPError
from flask import Response, request
from werkzeug.exceptions import HTTPException, RequestEntityTooLarge
from werkzeug.middleware.proxy_fix import ProxyFix

from accounts import AccountError
from routes import MAX_REQUEST_BYTES, UPSTREAM_FAILED, err
from routes.admin import bp as admin_bp
from routes.api_keys import bp as api_keys_bp
from routes.auth import bp as auth_bp
from routes.open_v1 import bp as open_v1_bp
from sources import SourceError


def _is_trusted_proxy(remote_addr):
    """Only honor X-Forwarded-* when the immediate peer is loopback or private/Docker bridge."""
    if not remote_addr:
        return False
    try:
        addr = ipaddress.ip_address(remote_addr)
        return addr.is_loopback or addr.is_private
    except ValueError:
        return False


class TrustedProxyFix:
    def __init__(self, wsgi_app):
        self.raw_app = wsgi_app
        self.proxy_app = ProxyFix(wsgi_app, x_for=1, x_proto=1, x_host=1)

    def __call__(self, environ, start_response):
        if _is_trusted_proxy(environ.get("REMOTE_ADDR", "")):
            return self.proxy_app(environ, start_response)
        return self.raw_app(environ, start_response)


def create_app(mail_app):
    app = APIFlask(
        "mailbox",
        title="Mailbox Open API",
        version="1.0.0",
        docs_path=None,
        spec_path=None,
    )
    app.wsgi_app = TrustedProxyFix(app.wsgi_app)
    app.config["MAIL_APP"] = mail_app
    app.config["MAX_CONTENT_LENGTH"] = MAX_REQUEST_BYTES
    app.config["JSON_ENSURE_ASCII"] = False
    app.config["DESCRIPTION"] = (
        "Mailbox 对外开放接口（/open/v1）。所有接口均通过请求头 X-API-Key 或 Authorization: Bearer <API_KEY> 鉴权，"
        "业务响应统一为 {\"code\": 0, \"msg\": \"ok\", \"data\": ...}（/open/v1/docs 直接返回 OpenAPI 3.0 JSON）。"
    )
    app.config["SECURITY_SCHEMES"] = {
        "ApiKeyAuth": {
            "type": "apiKey",
            "in": "header",
            "name": "X-API-Key",
            "description": "在控制台「API Key」页面创建的密钥，也支持通过 Authorization: Bearer <API_KEY> 传递。",
        }
    }

    app.register_blueprint(auth_bp)
    app.register_blueprint(api_keys_bp)
    app.register_blueprint(admin_bp)
    app.register_blueprint(open_v1_bp)

    @app.after_request
    def add_security_headers(response):
        response.headers["X-Frame-Options"] = "SAMEORIGIN"
        response.headers["Content-Security-Policy"] = "frame-ancestors 'self'"
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response

    @app.errorhandler(LookupError)
    def handle_lookup(_exc):
        return err(404, "not found")

    @app.errorhandler(ValueError)
    def handle_value(exc):
        return err(400, str(exc))

    @app.errorhandler(SourceError)
    @app.errorhandler(AccountError)
    def handle_upstream(exc):
        return err(UPSTREAM_FAILED, str(exc))

    @app.errorhandler(RequestEntityTooLarge)
    def handle_too_large(_exc):
        return err(413, "请求体长度无效或超过 %d MB" % (MAX_REQUEST_BYTES // 1024 // 1024))

    @app.errorhandler(HTTPError)
    def handle_apiflask_error(exc):
        detail = getattr(exc, "detail", None)
        msg = exc.message or "请求参数无效"
        if detail:
            msg = "%s: %s" % (msg, detail)
        return err(exc.status_code, msg)

    @app.errorhandler(HTTPException)
    def handle_http_exception(exc):
        return err(exc.code or 500, exc.description or "request error")

    def serve_static(path):
        clean = path.lstrip("/")
        root = os.path.realpath(mail_app.cfg.static_dir)
        target = os.path.realpath(os.path.join(root, clean))
        is_asset = clean.startswith("assets/")
        if not target.startswith(root + os.sep) or not os.path.isfile(target):
            if is_asset:
                return err(404, "asset not found")
            target = os.path.join(root, "index.html")
            is_asset = False
        if not os.path.isfile(target):
            return err(404, "frontend not built")
        with open(target, "rb") as handle:
            body = handle.read()
        mimetype = mimetypes.guess_type(target)[0] or "application/octet-stream"
        resp = Response(body, status=200, mimetype=mimetype)
        if is_asset:
            resp.headers["Cache-Control"] = "public, max-age=31536000, immutable"
        elif os.path.basename(target) == "index.html":
            resp.headers["Cache-Control"] = "no-cache"
        return resp

    @app.route("/", methods=["GET"], endpoint="spa_root")
    def spa_root():
        return serve_static("")

    @app.route("/<path:path>", methods=["GET", "POST", "PUT", "PATCH", "DELETE"], endpoint="spa_path")
    def spa_path(path):
        if path == "api" or path.startswith("api/") or path == "open" or path.startswith("open/"):
            return err(404, "not found")
        if request.method != "GET":
            return err(405, "method not allowed")
        return serve_static(path)

    # Exclude SPA fallback routes from OpenAPI spec
    app.view_functions["spa_root"]._spec = {"hide": True}
    app.view_functions["spa_path"]._spec = {"hide": True}

    return app
