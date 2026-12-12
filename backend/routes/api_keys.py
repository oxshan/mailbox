"""Console API Key management routes (JWT protected)."""
from apiflask import APIBlueprint
from flask import current_app

from auth import check_jwt, generate_api_key, require_jwt
from routes import as_bool, json_params, ok

bp = APIBlueprint("api_keys", __name__, url_prefix="/api/api-keys", enable_openapi=False)


@bp.before_request
def _enforce_jwt():
    return check_jwt()


@bp.get("")
@require_jwt
def list_keys():
    store = current_app.config["MAIL_APP"].store
    return ok({"api_keys": store.list_api_keys()})


@bp.post("")
@require_jwt
def create_key():
    params = json_params()
    name = str(params.get("name") or "").strip()
    if not name:
        raise ValueError("API Key 名称不能为空")
    if len(name) > 64:
        raise ValueError("API Key 名称不能超过 64 个字符")
    raw, prefix, key_hash = generate_api_key()
    store = current_app.config["MAIL_APP"].store
    record = store.create_api_key(name, prefix, key_hash, raw)
    return ok({"api_key": record, "key": raw})


@bp.patch("/<int:key_id>")
@require_jwt
def update_key(key_id):
    params = json_params()
    enabled = as_bool(params["enabled"]) if "enabled" in params else None
    name = None
    if "name" in params:
        name = str(params["name"] or "").strip()
        if not name:
            raise ValueError("API Key 名称不能为空")
        if len(name) > 64:
            raise ValueError("API Key 名称不能超过 64 个字符")
    store = current_app.config["MAIL_APP"].store
    if not store.update_api_key(key_id, enabled=enabled, name=name):
        raise LookupError(key_id)
    return ok({"id": key_id})


@bp.delete("/<int:key_id>")
@require_jwt
def delete_key(key_id):
    store = current_app.config["MAIL_APP"].store
    if not store.delete_api_key(key_id):
        raise LookupError(key_id)
    return ok({"id": key_id})
