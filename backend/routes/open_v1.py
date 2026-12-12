"""External Open API v1 routes under /open/v1 (API Key protected, OpenAPI documented)."""
import copy

from apiflask import APIBlueprint, Schema
from apiflask.fields import Boolean, Float, Integer, Raw, String
from flask import current_app, jsonify, request

from auth import check_api_key, require_api_key
from routes import (
    UPSTREAM_FAILED,
    create_mailbox,
    delete_mailbox,
    err,
    get_mailbox,
    get_mailbox_code,
    list_domains,
    list_mailboxes,
    list_mails,
    list_scenarios,
    mark_mail_read,
    ok,
    send_mail,
    set_mailbox_active,
)

bp = APIBlueprint(
    "open_v1",
    __name__,
    url_prefix="/open/v1",
    tag={"name": "Open API v1", "description": "对外开放接口，使用 X-API-Key 或 Authorization: Bearer <API_KEY> 鉴权"},
)


@bp.before_request
def _enforce_api_key():
    return check_api_key()


def _app():
    return current_app.config["MAIL_APP"]


# --- Schemas ---


class MailboxListQuery(Schema):
    q = String(load_default="", metadata={"description": "按邮箱地址关键字模糊搜索"})
    scenario = String(load_default="", metadata={"description": "按业务场景标识筛选"})
    source = String(load_default="", metadata={"description": "按来源筛选：domain / account / 来源 ID"})
    active = String(load_default="", metadata={"description": "是否启用：true / false"})
    limit = Integer(load_default=100, metadata={"description": "每页数量（1~500）"})
    offset = Integer(load_default=0, metadata={"description": "偏移量（>=0）"})


class CreateMailboxIn(Schema):
    scenario = String(load_default="", metadata={"description": "业务场景标识，留空使用 default"})
    domain = String(load_default="", metadata={"description": "指定域名（不可与 source 同时指定）"})
    source = String(load_default="", metadata={"description": "指定外部来源 ID（不可与 domain 同时指定）"})


class UpdateMailboxIn(Schema):
    active = Boolean(required=True, metadata={"description": "是否启用该邮箱"})


class MailListQuery(Schema):
    address = String(load_default="", metadata={"description": "按邮箱地址筛选"})
    limit = Integer(load_default=50, metadata={"description": "每页数量（1~200）"})
    offset = Integer(load_default=0, metadata={"description": "偏移量（>=0）"})


class MailboxMailsQuery(Schema):
    limit = Integer(load_default=50, metadata={"description": "每页数量（1~200）"})
    offset = Integer(load_default=0, metadata={"description": "偏移量（>=0）"})


class MailboxCodeQuery(Schema):
    since = Float(load_default=0.0, metadata={"description": "仅匹配此 Unix 时间戳（秒）之后收到的邮件"})
    wait = Float(load_default=0.0, metadata={"description": "最长等待秒数（0~60），轮询直到收到验证码或超时"})


class SendMailIn(Schema):
    sender = String(data_key="from", required=True, metadata={"description": "发件人地址（需在已添加域名下）"})
    from_name = String(load_default="", metadata={"description": "发件人显示名称"})
    to = Raw(required=True, metadata={"description": "收件人，支持字符串（逗号分隔）或字符串数组，最多 20 个"})
    subject = String(required=True, metadata={"description": "邮件主题"})
    text = String(load_default="", metadata={"description": "纯文本正文（text 和 html 至少填一个）"})
    html = String(load_default="", metadata={"description": "HTML 正文"})


# --- OpenAPI Docs endpoint (API Key protected) ---


@bp.get("/docs")
@bp.doc(
    summary="获取 OpenAPI 3.0 JSON 文档",
    description="返回所有 /open/v1/ 对外接口的 OpenAPI 3.0 JSON 规范，便于外部脚本或 AI Agent 直接查询。",
    security="ApiKeyAuth",
)
@require_api_key
def open_docs():
    spec = copy.deepcopy(current_app.spec)
    spec["servers"] = [{"url": request.host_url.rstrip("/"), "description": "Current Mailbox Server"}]
    resp = jsonify(spec)
    resp.headers["Cache-Control"] = "no-store"
    return resp


# --- Read-only metadata ---


@bp.get("/domains")
@bp.doc(summary="查询可用域名列表", description="返回当前已启用的收信域名列表。", security="ApiKeyAuth")
@require_api_key
def open_domains():
    return ok({"domains": list_domains(_app(), enabled_only=True)})


@bp.get("/scenarios")
@bp.doc(summary="查询业务场景列表", description="返回所有业务场景及其关联的域名和来源。", security="ApiKeyAuth")
@require_api_key
def open_scenarios():
    return ok({"scenarios": list_scenarios(_app())})


# --- Mailboxes ---


@bp.get("/mailboxes")
@bp.input(MailboxListQuery, location="query")
@bp.doc(summary="查询邮箱列表", description="支持关键字搜索、场景/来源/启停状态筛选与分页。", security="ApiKeyAuth")
@require_api_key
def open_list_mailboxes(query_data):
    return ok(list_mailboxes(_app(), query_data))


@bp.post("/mailboxes")
@bp.input(CreateMailboxIn, location="json")
@bp.doc(summary="创建邮箱", description="按场景、指定域名或外部来源创建一个新邮箱。", security="ApiKeyAuth")
@require_api_key
def open_create_mailbox(json_data):
    return ok(create_mailbox(_app(), json_data))


@bp.get("/mailboxes/<string:address>")
@bp.doc(summary="获取单个邮箱详情", security="ApiKeyAuth")
@require_api_key
def open_get_mailbox(address):
    return ok(get_mailbox(_app(), address))


@bp.put("/mailboxes/<string:address>")
@bp.input(UpdateMailboxIn, location="json")
@bp.doc(summary="启用或停用邮箱", security="ApiKeyAuth")
@require_api_key
def open_update_mailbox(address, json_data):
    return ok(set_mailbox_active(_app(), address, json_data["active"]))


@bp.delete("/mailboxes/<string:address>")
@bp.doc(summary="删除邮箱", security="ApiKeyAuth")
@require_api_key
def open_delete_mailbox(address):
    return ok(delete_mailbox(_app(), address))


@bp.get("/mailboxes/<string:address>/mails")
@bp.input(MailboxMailsQuery, location="query")
@bp.doc(summary="获取指定邮箱的邮件列表", security="ApiKeyAuth")
@require_api_key
def open_mailbox_mails(address, query_data):
    return ok(list_mails(_app(), query_data, address))


@bp.get("/mailboxes/<string:address>/code")
@bp.input(MailboxCodeQuery, location="query")
@bp.doc(
    summary="提取指定邮箱最新验证码",
    description="返回最新一封包含验证码的邮件提取结果；可传 wait（最多 60 秒）轮询等待新邮件到达。",
    security="ApiKeyAuth",
)
@require_api_key
def open_mailbox_code(address, query_data):
    return ok(get_mailbox_code(_app(), address, query_data))


# --- Mails & Send ---


@bp.get("/mails")
@bp.input(MailListQuery, location="query")
@bp.doc(summary="查询邮件列表", description="可按 address 筛选指定邮箱的邮件。", security="ApiKeyAuth")
@require_api_key
def open_list_mails(query_data):
    return ok(list_mails(_app(), query_data))


@bp.post("/mails/<int:mail_id>/read")
@bp.doc(summary="标记邮件已读", security="ApiKeyAuth")
@require_api_key
def open_mark_read(mail_id):
    return ok(mark_mail_read(_app(), mail_id))


@bp.post("/send")
@bp.input(SendMailIn, location="json")
@bp.doc(summary="发送邮件", description="通过已配置的 Resend 渠道发送邮件。", security="ApiKeyAuth")
@require_api_key
def open_send_mail(json_data):
    params = dict(json_data)
    if "sender" in params:
        params["from"] = params.pop("sender")
    result, error = send_mail(_app(), params)
    if error is not None:
        return err(UPSTREAM_FAILED, error)
    return ok(result)
