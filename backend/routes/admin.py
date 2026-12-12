"""Console management routes under /api (JWT protected, excluded from OpenAPI docs)."""
import copy
import re
import secrets
import sqlite3
import time

from apiflask import APIBlueprint
from flask import current_app, jsonify, request

import accounts
import mxcheck
import sources
from accounts import AccountError
from auth import check_jwt, require_jwt
from extract import _EMAIL, compile_template, extract_with_template
from routes import (
    MAX_FORWARDS,
    UPSTREAM_FAILED,
    _DOMAIN,
    as_bool,
    create_mailbox,
    delete_mailbox,
    err,
    get_mailbox,
    get_mailbox_code,
    json_params,
    list_domains,
    list_mailboxes,
    list_mails,
    list_scenarios,
    mark_mail_read,
    mask,
    ok,
    page_of,
    send_mail,
    set_mailbox_active,
    source_client,
)
from store import DEFAULT_SCENARIO

bp = APIBlueprint("admin", __name__, url_prefix="/api", enable_openapi=False)


@bp.before_request
def _enforce_jwt():
    return check_jwt()


def _app():
    return current_app.config["MAIL_APP"]


def _openapi_spec():
    spec = copy.deepcopy(current_app.spec)
    base = request.host_url.rstrip("/")
    spec["servers"] = [{"url": base, "description": "Current Mailbox Server"}]
    return spec


# --- OpenAPI JSON for console Docs view ---


@bp.get("/docs/openapi.json")
@require_jwt
def admin_openapi():
    resp = jsonify(_openapi_spec())
    resp.headers["Cache-Control"] = "no-store"
    return resp


# --- Domains ---


def _guard_collectors(mail_app, name, subdomains_only):
    store = mail_app.store
    for source in store.collectors().values():
        domain = source["collector"].rpartition("@")[2]
        if store.owner(domain) == name and not (subdomains_only and domain == name):
            where = "这个域名的子域名" if domain != name else "这个域名"
            raise ValueError("来源「%s」的收集地址在%s下，请先修改或删除该来源" % (source["name"], where))


@bp.get("/domains")
@require_jwt
def get_domains():
    return ok({"domains": list_domains(_app(), enabled_only=False)})


@bp.post("/domains")
@require_jwt
def post_domains():
    store = _app().store
    params = json_params()
    name = str(params.get("name", "")).strip().lower().lstrip("@")
    if len(name) > 253 or not _DOMAIN.fullmatch(name):
        raise ValueError("域名格式不正确：%s" % name)
    try:
        new_id = store.insert(
            "INSERT INTO domains (name, enabled, subdomains, note, created_at) VALUES (?, ?, ?, ?, ?)",
            (
                name,
                int(bool(params.get("enabled", True))),
                int(bool(params.get("subdomains", False))),
                str(params.get("note", "")).strip(),
                time.time(),
            ),
        )
    except sqlite3.IntegrityError:
        raise ValueError("域名已存在：%s" % name)
    return ok({"id": new_id, "name": name})


@bp.post("/domains/check")
@require_jwt
def check_domain():
    mail_app = _app()
    params = json_params()
    name = str(params.get("name", "")).strip().lower().lstrip("@")
    if name not in mail_app.store.domain_names():
        raise LookupError(name)
    cfg = mail_app.cfg
    return ok(mxcheck.check_domain(name, mail_app.instance_id, cfg.mx_check_port, own_ip=mxcheck.public_ip(cfg)))


@bp.put("/domains/<int:domain_id>")
@require_jwt
def put_domains(domain_id):
    mail_app = _app()
    store = mail_app.store
    params = json_params()
    rows = store.query("SELECT name, enabled, subdomains, note FROM domains WHERE id = ?", (domain_id,))
    if not rows:
        raise LookupError(domain_id)
    enabled = int(bool(params.get("enabled", rows[0]["enabled"])))
    subdomains = int(bool(params.get("subdomains", rows[0]["subdomains"])))
    note = str(params.get("note", rows[0]["note"])).strip()
    if rows[0]["subdomains"] and not subdomains:
        _guard_collectors(mail_app, rows[0]["name"], subdomains_only=True)
    store.execute(
        "UPDATE domains SET enabled = ?, subdomains = ?, note = ? WHERE id = ?",
        (enabled, subdomains, note, domain_id),
    )
    return ok({"id": domain_id})


@bp.delete("/domains/<int:domain_id>")
@require_jwt
def delete_domains(domain_id):
    mail_app = _app()
    store = mail_app.store
    rows = store.query("SELECT name FROM domains WHERE id = ?", (domain_id,))
    if not rows:
        raise LookupError(domain_id)
    _guard_collectors(mail_app, rows[0]["name"], subdomains_only=False)
    store.execute("DELETE FROM domains WHERE id = ?", (domain_id,))
    store.execute("DELETE FROM scenario_domains WHERE domain_id = ?", (domain_id,))
    return ok({"id": domain_id})


# --- Sources ---


def _source_view(row):
    view = {key: value for key, value in row.items() if key != "token"}
    view["token_mask"] = mask(row["token"])
    view["enabled"] = bool(row["enabled"])
    view["capabilities"] = list(sources.KINDS[row["kind"]].capabilities)
    return view


def _source_fields(mail_app, params, current):
    store = mail_app.store
    fields = dict(current)
    for key in ("name", "collector", "alias_domain", "alias_format", "note"):
        if key in params:
            fields[key] = str(params[key]).strip()
    fields["collector"] = fields["collector"].lower()
    fields["alias_domain"] = fields["alias_domain"].lower().lstrip("@")
    if str(params.get("token", "")).strip():
        fields["token"] = str(params["token"]).strip()
    if "enabled" in params:
        fields["enabled"] = int(as_bool(params["enabled"]))
    if not fields["name"]:
        raise ValueError("来源名称不能为空")
    if not fields["token"]:
        raise ValueError("令牌不能为空")
    collector = fields["collector"]
    if len(collector) > 254 or not _EMAIL.fullmatch(collector):
        raise ValueError("收集地址格式不正确：%s" % collector)
    own_domain = store.owns(collector.rpartition("@")[2])
    if not own_domain and not store.query("SELECT 1 FROM accounts WHERE address = ?", (collector,)):
        raise ValueError("收集地址必须是已添加域名下的邮箱，或一个已接入的邮箱账号：%s" % collector)
    box = store.mailbox(collector)
    if box and box["source_id"] is not None:
        raise ValueError("收集地址不能是外部来源的邮箱：%s" % collector)
    if fields["kind"] != "addy":
        fields["alias_domain"] = fields["alias_format"] = ""
    if fields["alias_domain"] and not _DOMAIN.fullmatch(fields["alias_domain"]):
        raise ValueError("别名域名格式不正确：%s" % fields["alias_domain"])
    if fields["alias_format"] and fields["alias_format"] not in sources.ADDY_FORMATS:
        raise ValueError("别名格式只能是：%s" % "、".join(sources.ADDY_FORMATS))
    return fields


@bp.get("/sources")
@require_jwt
def get_sources():
    rows = _app().store.query(
        "SELECT s.*, (SELECT COUNT(*) FROM mailboxes b WHERE b.source_id = s.id AND b.deleted_at IS NULL)"
        " AS mailbox_count,"
        " (SELECT COUNT(*) FROM scenario_sources ss WHERE ss.source_id = s.id) AS scenario_count"
        " FROM sources s ORDER BY s.id"
    )
    return ok({"sources": [_source_view(row) for row in rows]})


@bp.post("/sources")
@require_jwt
def post_sources():
    mail_app = _app()
    params = json_params()
    kind = str(params.get("kind", "")).strip().lower()
    if kind not in sources.KINDS:
        raise ValueError("来源类型只能是：%s" % "、".join(sorted(sources.KINDS)))
    blank = {
        "kind": kind,
        "name": "",
        "token": "",
        "collector": "",
        "alias_domain": "",
        "alias_format": "",
        "enabled": 1,
        "note": "",
    }
    fields = _source_fields(mail_app, params, blank)
    try:
        new_id = mail_app.store.insert(
            "INSERT INTO sources (kind, name, token, collector, alias_domain, alias_format, enabled, note,"
            " created_at) VALUES (:kind, :name, :token, :collector, :alias_domain, :alias_format, :enabled,"
            " :note, :created_at)",
            dict(fields, created_at=time.time()),
        )
    except sqlite3.IntegrityError:
        raise ValueError("收集地址已被另一个来源使用：%s" % fields["collector"])
    return ok({"id": new_id})


@bp.post("/sources/<int:source_id>/check")
@require_jwt
def check_source(source_id):
    mail_app = _app()
    source = mail_app.store.source(source_id)
    if not source:
        raise LookupError(source_id)
    return ok(source_client(mail_app, source).check())


@bp.put("/sources/<int:source_id>")
@require_jwt
def put_sources(source_id):
    mail_app = _app()
    source = mail_app.store.source(source_id)
    if not source:
        raise LookupError(source_id)
    fields = _source_fields(mail_app, json_params(), source)
    try:
        mail_app.store.execute(
            "UPDATE sources SET name = :name, token = :token, collector = :collector,"
            " alias_domain = :alias_domain, alias_format = :alias_format, enabled = :enabled, note = :note"
            " WHERE id = :id",
            fields,
        )
    except sqlite3.IntegrityError:
        raise ValueError("收集地址已被另一个来源使用：%s" % fields["collector"])
    return ok({"id": source["id"]})


@bp.delete("/sources/<int:source_id>")
@require_jwt
def delete_sources(source_id):
    store = _app().store
    source = store.source(source_id)
    if not source:
        raise LookupError(source_id)
    used = store.query("SELECT COUNT(*) AS n FROM mailboxes WHERE source_id = ?", (source["id"],))[0]["n"]
    if used:
        raise ValueError("该来源下还有 %d 个邮箱，请先删除这些邮箱" % used)
    store.execute("DELETE FROM sources WHERE id = ?", (source["id"],))
    store.execute("DELETE FROM scenario_sources WHERE source_id = ?", (source["id"],))
    return ok({"id": source["id"]})


# --- Accounts (Outlook) ---


def _account_view(row):
    view = {key: value for key, value in row.items() if key != "refresh_token"}
    view["token_mask"] = mask(row["refresh_token"])
    view["enabled"] = bool(row["enabled"])
    return view


def _account_lines(params):
    if "text" not in params:
        fields = [str(params.get(key, "")).strip() for key in ("address", "client_id", "refresh_token")]
        return [fields + [str(params.get("note", "")).strip()]]
    lines = []
    for number, line in enumerate(str(params["text"]).splitlines(), 1):
        if not line.strip():
            continue
        parts = [part.strip() for part in line.strip().split("----")]
        if len(parts) < 4:
            raise ValueError("第 %d 行格式不对，应为：邮箱----密码----client_id----refresh_token" % number)
        lines.append([parts[0], parts[2], "----".join(parts[3:]), ""])
    if not lines:
        raise ValueError("没有可导入的账号")
    return lines


def _save_signed_in(mail_app, address, refresh_token):
    store, client_id = mail_app.store, mail_app.cfg.ms_client_id
    if store.owns(address.rpartition("@")[2]):
        raise ValueError("自有域名下的邮箱不需要接入：%s" % address)
    added = bool(store.add_account("outlook", address, client_id, refresh_token))
    if not added:
        store.execute(
            "UPDATE accounts SET client_id = ?, refresh_token = ?, status = '', error = '' WHERE address = ?",
            (client_id, refresh_token, address),
        )
    return {"status": "done", "address": address, "added": added}


@bp.get("/accounts")
@require_jwt
def get_accounts():
    rows = _app().store.query(
        "SELECT a.*, (SELECT COUNT(*) FROM mails m WHERE m.address = a.address AND m.deleted_at IS NULL)"
        " AS mail_count,"
        " (SELECT COUNT(*) FROM sources s WHERE s.collector = a.address) AS source_count"
        " FROM accounts a ORDER BY a.id"
    )
    return ok({"accounts": [_account_view(row) for row in rows]})


@bp.post("/accounts")
@require_jwt
def post_accounts():
    store = _app().store
    params = json_params()
    kind = str(params.get("kind", "outlook")).strip().lower()
    if kind not in accounts.KINDS:
        raise ValueError("账号类型只能是：%s" % "、".join(accounts.KINDS))
    lines = _account_lines(params)
    for address, client_id, refresh_token, _ in lines:
        if len(address) > 254 or not _EMAIL.fullmatch(address):
            raise ValueError("邮箱地址格式不正确：%s" % address)
        if store.owns(address.lower().rpartition("@")[2]):
            raise ValueError("自有域名下的邮箱不需要接入：%s" % address)
        if not client_id or not refresh_token:
            raise ValueError("%s 缺少 client_id 或 refresh_token" % address)
    added, skipped = [], []
    for address, client_id, refresh_token, note in lines:
        new_id = store.add_account(kind, address.lower(), client_id, refresh_token, note)
        (added if new_id else skipped).append(address.lower())
    if not added and len(lines) == 1:
        raise ValueError("账号已存在：%s" % skipped[0])
    return ok({"added": added, "skipped": skipped})


def _prune_authorizations(mail_app, now):
    with mail_app.auth_lock:
        expired = [k for k, pending in list(mail_app.authorizations.items()) if pending["expires_at"] < now]
        for k in expired:
            mail_app.authorizations.pop(k, None)


@bp.post("/accounts/authorize")
@require_jwt
def authorize_account():
    mail_app = _app()
    params = json_params()
    now = time.time()
    _prune_authorizations(mail_app, now)
    if "id" not in params:
        reply = accounts.start_authorization(mail_app.cfg)
        key = secrets.token_urlsafe(12)
        expires_in = int(reply.get("expires_in", 900))
        with mail_app.auth_lock:
            mail_app.authorizations[key] = {"device_code": reply["device_code"], "expires_at": now + expires_in}
        return ok(
            {
                "id": key,
                "user_code": reply.get("user_code", ""),
                "verification_uri": reply.get("verification_uri", ""),
                "expires_in": expires_in,
                "interval": int(reply.get("interval", 5)),
            }
        )
    key = str(params["id"])
    with mail_app.auth_lock:
        pending = mail_app.authorizations.get(key)
    if not pending or "device_code" not in pending:
        raise ValueError("这次授权已过期，请重新开始")
    try:
        result = accounts.finish_authorization(mail_app.cfg, pending["device_code"])
    except AccountError:
        with mail_app.auth_lock:
            mail_app.authorizations.pop(key, None)
        raise
    if result is None:
        return ok({"status": "pending"})
    with mail_app.auth_lock:
        mail_app.authorizations.pop(key, None)
    return ok(_save_signed_in(mail_app, *result))


@bp.post("/accounts/callback")
@require_jwt
def authorize_callback():
    mail_app = _app()
    params = json_params()
    now = time.time()
    _prune_authorizations(mail_app, now)
    if not str(params.get("callback_url", "")).strip():
        link, state, verifier = accounts.authorization_link(mail_app.cfg)
        expires_in = 600
        with mail_app.auth_lock:
            mail_app.authorizations[state] = {"verifier": verifier, "expires_at": now + expires_in}
        return ok({"url": link, "redirect_uri": mail_app.cfg.ms_redirect_uri, "expires_in": expires_in})
    callback = accounts.callback_params(params["callback_url"])
    if callback.get("error"):
        detail = callback.get("error_description") or callback["error"]
        raise ValueError("微软登录：%s" % detail.splitlines()[0][:200])
    if not callback.get("code"):
        raise ValueError("这个地址里没有授权码，请复制登录后浏览器地址栏里的完整地址")
    with mail_app.auth_lock:
        pending = mail_app.authorizations.pop(callback.get("state", ""), None)
    if not pending or "verifier" not in pending:
        raise ValueError("这个地址不属于一次进行中的授权，或已超过 10 分钟，请重新获取登录链接")
    return ok(_save_signed_in(mail_app, *accounts.redeem_code(mail_app.cfg, callback["code"], pending["verifier"])))


@bp.post("/accounts/<int:account_id>/sync")
@require_jwt
def sync_account(account_id):
    mail_app = _app()
    account = mail_app.store.account(account_id)
    if not account:
        raise LookupError(account_id)
    return ok(mail_app.sync_account(account))


@bp.put("/accounts/<int:account_id>")
@require_jwt
def put_accounts(account_id):
    store = _app().store
    account = store.account(account_id)
    if not account:
        raise LookupError(account_id)
    params = json_params()
    client_id = str(params.get("client_id", "")).strip() or account["client_id"]
    refresh_token = str(params.get("refresh_token", "")).strip() or account["refresh_token"]
    enabled = int(as_bool(params.get("enabled", account["enabled"])))
    note = str(params.get("note", account["note"])).strip()
    store.execute(
        "UPDATE accounts SET client_id = ?, refresh_token = ?, enabled = ?, note = ? WHERE id = ?",
        (client_id, refresh_token, enabled, note, account["id"]),
    )
    return ok({"id": account["id"]})


@bp.delete("/accounts/<int:account_id>")
@require_jwt
def delete_accounts(account_id):
    store = _app().store
    account = store.account(account_id)
    if not account:
        raise LookupError(account_id)
    users = store.query("SELECT name FROM sources WHERE collector = ?", (account["address"],))
    if users:
        raise ValueError("来源「%s」用它作收集地址，请先修改或删除该来源" % users[0]["name"])
    store.remove_account(account)
    return ok({"id": account["id"]})


# --- Forwards ---


@bp.get("/forwards")
@require_jwt
def get_forwards():
    mail_app = _app()
    rows = mail_app.store.query("SELECT * FROM forwards ORDER BY id")
    for row in rows:
        row["enabled"] = bool(row["enabled"])
    cfg = mail_app.cfg
    return ok({"configured": bool(cfg.resend_api_key), "hourly_limit": cfg.forward_hourly_limit, "forwards": rows})


@bp.post("/forwards")
@require_jwt
def post_forwards():
    store = _app().store
    params = json_params()
    address = str(params.get("address", "")).strip().lower()
    if len(address) > 254 or not _EMAIL.fullmatch(address):
        raise ValueError("邮箱地址格式不正确：%s" % address)
    if store.owns(address.rpartition("@")[2]):
        raise ValueError("不能转发到本系统自己的域名：%s" % address)
    if len(store.query("SELECT id FROM forwards")) >= MAX_FORWARDS:
        raise ValueError("转发邮箱最多 %d 个" % MAX_FORWARDS)
    try:
        new_id = store.insert(
            "INSERT INTO forwards (address, enabled, note, created_at) VALUES (?, ?, ?, ?)",
            (address, int(bool(params.get("enabled", True))), str(params.get("note", "")).strip(), time.time()),
        )
    except sqlite3.IntegrityError:
        raise ValueError("转发邮箱已存在：%s" % address)
    return ok({"id": new_id, "address": address})


@bp.put("/forwards/<int:forward_id>")
@require_jwt
def put_forwards(forward_id):
    store = _app().store
    params = json_params()
    rows = store.query("SELECT enabled, note FROM forwards WHERE id = ?", (forward_id,))
    if not rows:
        raise LookupError(forward_id)
    enabled = int(bool(params.get("enabled", rows[0]["enabled"])))
    note = str(params.get("note", rows[0]["note"])).strip()
    store.execute("UPDATE forwards SET enabled = ?, note = ? WHERE id = ?", (enabled, note, forward_id))
    return ok({"id": forward_id})


@bp.delete("/forwards/<int:forward_id>")
@require_jwt
def delete_forwards(forward_id):
    store = _app().store
    if not store.execute("DELETE FROM forwards WHERE id = ?", (forward_id,)):
        raise LookupError(forward_id)
    return ok({"id": forward_id})


# --- Templates ---


def _template_fields(params):
    name = str(params.get("name", "")).strip()
    mode, pattern = str(params.get("mode", "placeholder")), str(params.get("pattern", "")).strip()
    if not name:
        raise ValueError("模板名称不能为空")
    compile_template(mode, pattern)
    return name, mode, pattern, str(params.get("sample", ""))


def _scenarios_using(store, template_id):
    rows = store.query("SELECT id FROM scenarios WHERE template_id = ?", (template_id,))
    return [row["id"] for row in rows]


@bp.get("/templates")
@require_jwt
def get_templates():
    rows = _app().store.query(
        "SELECT t.*, (SELECT COUNT(*) FROM scenarios s WHERE s.template_id = t.id) AS scenario_count"
        " FROM templates t ORDER BY t.id DESC"
    )
    return ok({"templates": rows})


@bp.post("/templates")
@require_jwt
def post_templates():
    fields = _template_fields(json_params())
    new_id = _app().store.insert(
        "INSERT INTO templates (name, mode, pattern, sample, created_at) VALUES (?, ?, ?, ?, ?)",
        fields + (time.time(),),
    )
    return ok({"id": new_id})


@bp.post("/templates/test")
@require_jwt
def test_templates():
    params = json_params()
    regex = compile_template(str(params.get("mode", "placeholder")), str(params.get("pattern", "")))
    return ok({"verify_code": extract_with_template(regex, "", str(params.get("sample", "")), "")})


@bp.put("/templates/<int:template_id>")
@require_jwt
def put_templates(template_id):
    store = _app().store
    fields = _template_fields(json_params())
    if not store.execute(
        "UPDATE templates SET name = ?, mode = ?, pattern = ?, sample = ? WHERE id = ?", fields + (template_id,)
    ):
        raise LookupError(template_id)
    store.reparse(_scenarios_using(store, template_id))
    return ok({"id": template_id})


@bp.delete("/templates/<int:template_id>")
@require_jwt
def delete_templates(template_id):
    store = _app().store
    affected = _scenarios_using(store, template_id)
    if not store.execute("DELETE FROM templates WHERE id = ?", (template_id,)):
        raise LookupError(template_id)
    store.execute("UPDATE scenarios SET template_id = NULL WHERE template_id = ?", (template_id,))
    store.reparse(affected)
    return ok({"id": template_id})


# --- Scenarios ---


def _linked_ids(store, params, field, table, missing):
    ids = params.get(field) or []
    if not isinstance(ids, list):
        raise ValueError("%s 必须是数组" % field)
    ids = sorted({int(value) for value in ids})
    known = {row["id"] for row in store.query("SELECT id FROM %s" % table)}
    if not known.issuperset(ids):
        raise ValueError(missing)
    return ids


def _scenario_fields(store, params):
    name = str(params.get("name", "")).strip()
    key = str(params.get("key", "")).strip().lower() or "s" + secrets.token_hex(4)
    template_id = params.get("template_id") or None
    if not name:
        raise ValueError("场景名称不能为空")
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,31}", key):
        raise ValueError("场景标识只能包含小写字母、数字、下划线和连字符，最长 32 位")
    domain_ids = _linked_ids(store, params, "domain_ids", "domains", "关联的域名不存在")
    source_ids = _linked_ids(store, params, "source_ids", "sources", "关联的来源不存在")
    if template_id is not None:
        template_id = int(template_id)
        if not store.query("SELECT id FROM templates WHERE id = ?", (template_id,)):
            raise ValueError("邮件模板不存在")
    return name, key, template_id, domain_ids, source_ids


def _link_scenario(store, scenario_id, domain_ids, source_ids):
    for table, ids in (("scenario_domains", domain_ids), ("scenario_sources", source_ids)):
        store.execute("DELETE FROM %s WHERE scenario_id = ?" % table, (scenario_id,))
        for linked_id in ids:
            store.execute("INSERT INTO %s VALUES (?, ?)" % table, (scenario_id, linked_id))


@bp.get("/scenarios")
@require_jwt
def get_scenarios():
    return ok({"scenarios": list_scenarios(_app())})


@bp.post("/scenarios")
@require_jwt
def post_scenarios():
    store = _app().store
    name, key, template_id, domain_ids, source_ids = _scenario_fields(store, json_params())
    try:
        new_id = store.insert(
            "INSERT INTO scenarios (name, key, template_id, created_at) VALUES (?, ?, ?, ?)",
            (name, key, template_id, time.time()),
        )
    except sqlite3.IntegrityError:
        raise ValueError("场景标识已存在：%s" % key)
    _link_scenario(store, new_id, domain_ids, source_ids)
    return ok({"id": new_id, "key": key})


@bp.put("/scenarios/<int:scenario_id>")
@require_jwt
def put_scenarios(scenario_id):
    store = _app().store
    name, key, template_id, domain_ids, source_ids = _scenario_fields(store, json_params())
    if scenario_id == store.default_scenario_id:
        key = DEFAULT_SCENARIO
    try:
        updated = store.execute(
            "UPDATE scenarios SET name = ?, key = ?, template_id = ? WHERE id = ?",
            (name, key, template_id, scenario_id),
        )
    except sqlite3.IntegrityError:
        raise ValueError("场景标识已存在：%s" % key)
    if not updated:
        raise LookupError(scenario_id)
    _link_scenario(store, scenario_id, domain_ids, source_ids)
    store.reparse([scenario_id])
    return ok({"id": scenario_id, "key": key})


@bp.delete("/scenarios/<int:scenario_id>")
@require_jwt
def delete_scenarios(scenario_id):
    store = _app().store
    if scenario_id == store.default_scenario_id:
        raise ValueError("默认场景不能删除")
    if not store.execute("DELETE FROM scenarios WHERE id = ?", (scenario_id,)):
        raise LookupError(scenario_id)
    _link_scenario(store, scenario_id, [], [])
    store.execute(
        "UPDATE mailboxes SET scenario_id = ? WHERE scenario_id = ?", (store.default_scenario_id, scenario_id)
    )
    store.reparse([store.default_scenario_id])
    return ok({"id": scenario_id})


# --- Mailboxes ---


@bp.get("/mailboxes")
@require_jwt
def admin_list_mailboxes():
    return ok(list_mailboxes(_app(), json_params()))


@bp.post("/mailboxes")
@require_jwt
def admin_create_mailbox():
    return ok(create_mailbox(_app(), json_params()))


@bp.get("/mailboxes/<string:address>/mails")
@require_jwt
def admin_mailbox_mails(address):
    return ok(list_mails(_app(), json_params(), address))


@bp.get("/mailboxes/<string:address>/code")
@require_jwt
def admin_mailbox_code(address):
    return ok(get_mailbox_code(_app(), address, json_params()))


@bp.get("/mailboxes/<string:address>")
@require_jwt
def admin_get_mailbox(address):
    return ok(get_mailbox(_app(), address))


@bp.put("/mailboxes/<string:address>")
@require_jwt
def admin_put_mailbox(address):
    params = json_params()
    if "active" not in params:
        raise ValueError("active is required")
    return ok(set_mailbox_active(_app(), address, params["active"]))


@bp.delete("/mailboxes/<string:address>")
@require_jwt
def admin_delete_mailbox(address):
    return ok(delete_mailbox(_app(), address))


# --- Mails / Send / Sent / Stats ---


@bp.get("/mails")
@require_jwt
def admin_list_mails():
    return ok(list_mails(_app(), json_params()))


@bp.post("/mails/<int:mail_id>/read")
@require_jwt
def admin_mark_read(mail_id):
    return ok(mark_mail_read(_app(), mail_id))


@bp.get("/sent")
@require_jwt
def admin_get_sent():
    mail_app = _app()
    limit, offset = page_of(json_params(), 50, 200)
    rows = mail_app.store.query(
        "SELECT id, sender AS 'from', recipients AS 'to', subject, body, status, error, kind, created_at"
        " FROM sent_mails WHERE deleted_at IS NULL ORDER BY id DESC LIMIT ? OFFSET ?",
        (limit, offset),
    )
    total = mail_app.store.query("SELECT COUNT(*) AS n FROM sent_mails WHERE deleted_at IS NULL")[0]["n"]
    return ok({"configured": bool(mail_app.cfg.resend_api_key), "mails": rows, "total": total})


@bp.post("/send")
@require_jwt
def admin_post_send():
    result, error = send_mail(_app(), json_params())
    if error is not None:
        return err(UPSTREAM_FAILED, error)
    return ok(result)


@bp.get("/stats")
@require_jwt
def admin_stats():
    store, day_ago = _app().store, time.time() - 86400
    row = store.query(
        "SELECT (SELECT COUNT(*) FROM mailboxes WHERE deleted_at IS NULL) AS mailboxes,"
        " (SELECT COUNT(*) FROM mails WHERE deleted_at IS NULL) AS mails,"
        " (SELECT COUNT(*) FROM mails WHERE received_at >= ? AND deleted_at IS NULL) AS mails_24h,"
        " (SELECT COUNT(*) FROM mails WHERE code IS NOT NULL AND deleted_at IS NULL) AS codes,"
        " (SELECT COUNT(*) FROM sources) AS sources, (SELECT COUNT(*) FROM accounts) AS accounts",
        (day_ago,),
    )[0]
    row["domains"] = len(store.domain_names())
    return ok(row)
