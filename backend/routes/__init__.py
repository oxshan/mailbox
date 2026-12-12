"""Shared route helpers and business services used by both admin and open_v1 blueprints."""
import re
import secrets
import time

from flask import jsonify, request

import sources
from extract import _EMAIL, html_to_text
from outbound import SendError, send_via_resend
from accounts import AccountError
from sources import SourceError
from store import DEFAULT_SCENARIO

MAX_FORWARDS = 20
MAX_REQUEST_BYTES = 4 * 1024 * 1024
UPSTREAM_FAILED = 424
_DOMAIN = re.compile(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z][a-z0-9-]{0,61}[a-z0-9]")

_MAILBOXES = (
    "SELECT b.address, b.domain, b.created_at, b.active, b.source_id AS source, b.account_id AS account,"
    " COALESCE(src.kind, acc.kind, 'domain') AS source_kind, src.name AS source_name,"
    " s.key AS scenario, s.name AS scenario_name,"
    " COUNT(m.id) AS mail_count, MAX(m.received_at) AS last_mail_at"
    " FROM mailboxes b LEFT JOIN scenarios s ON s.id = b.scenario_id"
    " LEFT JOIN sources src ON src.id = b.source_id"
    " LEFT JOIN accounts acc ON acc.id = b.account_id"
    " LEFT JOIN mails m ON m.address = b.address AND m.deleted_at IS NULL"
    " WHERE b.deleted_at IS NULL"
)


def ok(payload):
    resp = jsonify({"code": 0, "msg": "ok", "data": payload})
    resp.status_code = 200
    resp.headers["Cache-Control"] = "no-store"
    return resp


def err(status, message):
    resp = jsonify({"code": status, "msg": message, "data": None})
    resp.status_code = status
    resp.headers["Cache-Control"] = "no-store"
    return resp


def page_of(params, default, most):
    limit = min(max(int(params.get("limit", default)), 1), most)
    offset = int(params.get("offset", 0))
    if offset < 0:
        raise ValueError("offset 不能为负数")
    return limit, offset


def as_bool(value):
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "on")
    return bool(value)


def mask(token):
    return "…" if len(token) <= 8 else "%s…%s" % (token[:4], token[-4:])


def json_params():
    """Merge query parameters and optional JSON object body."""
    params = dict(request.args)
    raw = request.get_data(as_text=True)
    if raw and raw.strip():
        body = request.get_json(force=True, silent=False)
        if not isinstance(body, dict):
            raise ValueError("request body must be a JSON object")
        params.update(body)
    return params


def source_client(mail_app, source):
    via_account = bool(mail_app.store.query("SELECT 1 FROM accounts WHERE address = ?", (source["collector"],)))
    return sources.client(mail_app.cfg, dict(source, via_account=via_account))


def list_domains(mail_app, enabled_only=False):
    where = " WHERE d.enabled = 1" if enabled_only else ""
    rows = mail_app.store.query(
        "SELECT d.*, (SELECT COUNT(*) FROM mailboxes b WHERE b.deleted_at IS NULL"
        " AND (b.domain = d.name OR (d.subdomains = 1 AND b.domain LIKE '%.' || d.name))) AS mailbox_count,"
        " (SELECT COUNT(*) FROM scenario_domains sd WHERE sd.domain_id = d.id) AS scenario_count"
        " FROM domains d" + where + " ORDER BY d.id"
    )
    for row in rows:
        row["enabled"], row["subdomains"] = bool(row["enabled"]), bool(row["subdomains"])
    return rows


def list_scenarios(mail_app):
    store = mail_app.store
    rows = store.query(
        "SELECT s.*, t.name AS template_name,"
        " (SELECT COUNT(*) FROM mailboxes b WHERE b.scenario_id = s.id AND b.deleted_at IS NULL) AS mailbox_count"
        " FROM scenarios s LEFT JOIN templates t ON t.id = s.template_id ORDER BY s.id"
    )
    domains = store.query(
        "SELECT sd.scenario_id, d.id, d.name FROM scenario_domains sd JOIN domains d ON d.id = sd.domain_id"
        " ORDER BY d.id"
    )
    linked = store.query(
        "SELECT ss.scenario_id, s.id, s.name FROM scenario_sources ss JOIN sources s ON s.id = ss.source_id"
        " ORDER BY s.id"
    )
    for row in rows:
        for field, ids, links in (("domains", "domain_ids", domains), ("sources", "source_ids", linked)):
            mine = [link for link in links if link["scenario_id"] == row["id"]]
            row[ids] = [link["id"] for link in mine]
            row[field] = [link["name"] for link in mine]
    return rows


def mailbox_rows(mail_app, where="", args=(), limit=1, offset=0):
    rows = mail_app.store.query(
        _MAILBOXES + where + " GROUP BY b.address"
        " ORDER BY COALESCE(MAX(m.received_at), b.created_at) DESC LIMIT ? OFFSET ?",
        tuple(args) + (limit, offset),
    )
    for row in rows:
        row["active"] = bool(row["active"])
    return rows


def list_mailboxes(mail_app, params):
    limit, offset = page_of(params, 100, 500)
    where, args = "", []
    scenario = str(params.get("scenario") or "").strip().lower()
    source = str(params.get("source") or "").strip().lower()
    active = params.get("active")
    keyword = str(params.get("q") or "").strip().lower()
    if keyword:
        where, args = where + " AND instr(b.address, ?) > 0", args + [keyword]
    if scenario:
        where, args = where + " AND s.key = ?", args + [scenario]
    if source == "domain":
        where += " AND b.source_id IS NULL AND b.account_id IS NULL"
    elif source == "account":
        where += " AND b.account_id IS NOT NULL"
    elif source:
        where, args = where + " AND b.source_id = ?", args + [int(source)]
    if active is not None and str(active).strip() != "":
        where, args = where + " AND b.active = ?", args + [int(as_bool(active))]
    total = mail_app.store.query(
        "SELECT COUNT(*) AS n FROM mailboxes b LEFT JOIN scenarios s ON s.id = b.scenario_id"
        " WHERE b.deleted_at IS NULL" + where,
        args,
    )[0]["n"]
    return {"mailboxes": mailbox_rows(mail_app, where, args, limit, offset), "total": total}


def pick_source(mail_app, scenario_id, params):
    store = mail_app.store
    linked = store.linked_sources(scenario_id)
    wanted = str(params.get("source") or "").strip()
    domain = str(params.get("domain") or "").strip()
    if wanted and domain:
        raise ValueError("source 和 domain 不能同时指定")
    if wanted:
        source = store.source(int(wanted)) if wanted.isdigit() else None
        if not source:
            raise ValueError("来源不存在：%s" % wanted)
        if linked and source["id"] not in [row["id"] for row in linked]:
            raise ValueError("该场景不能使用来源：%s" % source["name"])
        if not source["enabled"]:
            raise ValueError("来源已停用：%s" % source["name"])
        return source
    if domain or not linked:
        return None
    options = [row for row in linked if row["enabled"]]
    own_domains = store.query("SELECT 1 FROM scenario_domains WHERE scenario_id = ? LIMIT 1", (scenario_id,))
    if own_domains and store.usable_domains(scenario_id):
        options.append(None)
    if not options:
        raise ValueError("该场景关联的来源都已停用")
    return secrets.choice(options)


def create_mailbox(mail_app, params):
    store = mail_app.store
    key = str(params.get("scenario") or "").strip().lower() or DEFAULT_SCENARIO
    rows = store.query("SELECT id, key, name FROM scenarios WHERE key = ?", (key,))
    if not rows:
        raise ValueError("业务场景不存在：%s" % key)
    scenario = rows[0]
    source = pick_source(mail_app, scenario["id"], params)
    if source:
        alias = source_client(mail_app, source).create("mailbox：%s" % scenario["name"])
        address = alias["address"]
        if not store.add_mailbox(address, scenario["id"], source["id"], alias["remote_id"]):
            store.execute(
                "UPDATE mailboxes SET scenario_id = ?, source_id = ?, remote_id = ?, deleted_at = NULL"
                " WHERE address = ?",
                (scenario["id"], source["id"], alias["remote_id"], address),
            )
    else:
        usable = store.usable_domains(scenario["id"])
        if not usable:
            raise ValueError("该场景没有可用的域名，请先在域名管理中添加或启用域名")
        domain = str(params.get("domain") or "").strip().lower().lstrip("@") or secrets.choice(usable)
        parent = store.owner(domain) if len(domain) <= 253 and _DOMAIN.fullmatch(domain) else None
        if domain not in usable and not (parent != domain and parent in usable):
            raise ValueError("该场景不能使用域名：%s" % domain)
        address = store.create_local_mailbox(domain, scenario["id"])
    return mailbox_rows(mail_app, " AND b.address = ?", (address,))[0]


def get_mailbox(mail_app, address):
    addr = address.strip().lower()
    rows = mailbox_rows(mail_app, " AND b.address = ?", (addr,))
    if not rows:
        raise LookupError(address)
    return rows[0]


def owned_mailbox(mail_app, address):
    store = mail_app.store
    box = store.mailbox((address or "").strip().lower())
    if not box:
        raise LookupError(address)
    source = store.source(box["source_id"]) if box["source_id"] is not None else None
    return box, (source_client(mail_app, source) if source else None)


def remote_id(mail_app, box, client):
    if box["remote_id"]:
        return box["remote_id"]
    found = client.find(box["address"])
    if found:
        mail_app.store.execute("UPDATE mailboxes SET remote_id = ? WHERE address = ?", (found, box["address"]))
    return found


def set_mailbox_active(mail_app, address, active):
    box, client = owned_mailbox(mail_app, address)
    active_bool = as_bool(active)
    synced = False
    if client and "toggle" in client.capabilities:
        rid = remote_id(mail_app, box, client)
        if not rid:
            raise SourceError("%s 上找不到别名 %s" % (client.label, box["address"]))
        client.set_active(rid, active_bool)
        synced = True
    mail_app.store.execute("UPDATE mailboxes SET active = ? WHERE address = ?", (int(active_bool), box["address"]))
    return {"address": box["address"], "active": active_bool, "synced": synced}


def delete_mailbox(mail_app, address):
    box, client = owned_mailbox(mail_app, address)
    if box["account_id"] is not None:
        raise ValueError("这是接入的邮箱账号，请到“邮箱账号”页面删除")
    synced = False
    if client and "delete" in client.capabilities:
        rid = remote_id(mail_app, box, client)
        if rid:
            client.delete(rid)
            synced = True
    mail_app.store.remove_mailbox(box["address"])
    return {"address": box["address"], "synced": synced}


def pull_account(mail_app, address, max_age):
    account = mail_app.store.account_for(address)
    if account and account["enabled"]:
        try:
            mail_app.sync_account(account, max_age)
        except AccountError:
            pass


def get_mailbox_code(mail_app, address, params):
    addr = address.strip().lower()
    if "@" not in addr:
        raise ValueError("address is required")
    since = float(params.get("since") or 0)
    deadline = time.time() + min(max(float(params.get("wait") or 0), 0), 60)
    while True:
        pull_account(mail_app, addr, mail_app.cfg.account_sync_min_seconds)
        row = mail_app.store.latest_code(addr, since)
        if row or time.time() >= deadline:
            break
        time.sleep(0.5)
    row = row or {}
    return {
        "address": addr,
        "verify_code": row.get("code"),
        "from": row.get("sender"),
        "subject": row.get("subject"),
        "received_at": row.get("received_at"),
    }


def list_mails(mail_app, params, address=""):
    limit, offset = page_of(params, 50, 200)
    addr = address.strip().lower() if address else str(params.get("address") or "").strip().lower()
    if addr:
        pull_account(mail_app, addr, 60)
    where, args = " FROM mails WHERE deleted_at IS NULL", ()
    if addr:
        where, args = where + " AND address = ?", (addr,)
    rows = mail_app.store.query(
        "SELECT id, address, sender AS 'from', subject, body, html, headers, code AS verify_code, received_at,"
        " read_at IS NOT NULL AS read" + where + " ORDER BY id DESC LIMIT ? OFFSET ?",
        args + (limit, offset),
    )
    for row in rows:
        row["read"] = bool(row["read"])
    total = mail_app.store.query("SELECT COUNT(*) AS n" + where, args)[0]["n"]
    return {"mails": rows, "total": total}


def mark_mail_read(mail_app, mail_id):
    store = mail_app.store
    if not store.query("SELECT id FROM mails WHERE id = ? AND deleted_at IS NULL", (mail_id,)):
        raise LookupError(mail_id)
    store.execute("UPDATE mails SET read_at = ? WHERE id = ? AND read_at IS NULL", (time.time(), mail_id))
    return {"id": mail_id, "read": True}


def send_mail(mail_app, params):
    cfg, store = mail_app.cfg, mail_app.store
    if not cfg.resend_api_key:
        raise ValueError("发信未配置：请设置环境变量 RESEND_API_KEY")
    sender = str(params.get("from") or "").strip().lower()
    name = re.sub(r'[\r\n"<>]', "", str(params.get("from_name") or "")).strip()
    to = params.get("to") or ""
    recipients = to if isinstance(to, list) else re.split(r"[,;\s]+", str(to))
    recipients = [str(value).strip() for value in recipients if str(value).strip()]
    subject = re.sub(r"[\r\n]+", " ", str(params.get("subject") or "")).strip()
    text, rich = str(params.get("text") or ""), str(params.get("html") or "")
    if not _EMAIL.fullmatch(sender) or not store.owns(sender.rpartition("@")[2]):
        raise ValueError("发件地址必须是已添加域名下的邮箱：%s" % sender)
    if not recipients or len(recipients) > 20:
        raise ValueError("收件人数量必须在 1 到 20 之间")
    for address in recipients:
        if not _EMAIL.fullmatch(address):
            raise ValueError("收件地址格式不正确：%s" % address)
    if not subject:
        raise ValueError("主题不能为空")
    if not text.strip() and not rich.strip():
        raise ValueError("正文不能为空")
    payload = {"from": '"%s" <%s>' % (name, sender) if name else sender, "to": recipients, "subject": subject}
    if text.strip():
        payload["text"] = text
    if rich.strip():
        payload["html"] = rich
    row = (sender, ", ".join(recipients), subject, text or html_to_text(rich))
    sql = (
        "INSERT INTO sent_mails (sender, recipients, subject, body, status, error, provider_id, created_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?)"
    )
    try:
        provider_id = send_via_resend(cfg, payload)
    except SendError as exc:
        store.insert(sql, row + ("failed", str(exc), "", time.time()))
        return None, str(exc)
    new_id = store.insert(sql, row + ("sent", "", provider_id, time.time()))
    return {"id": new_id, "provider_id": provider_id}, None
