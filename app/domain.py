"""对话数据工坊的店铺鉴权入口、跨产品回流协议与可复现的合成初始化。"""
import os
import re
from contextlib import asynccontextmanager
from typing import Annotated, AsyncIterator, Literal

from fastapi import APIRouter, Body, Depends, FastAPI, File, Form, HTTPException, Query, Request, Response, UploadFile
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from .cleaning import classify, clean, digest, quality
from .conversation_store import Draft, Extraction, ImportBatch, Preference, RawChat, Review
from .core import Account, Actor, actor, audit, db, flag, require
from .distribution import Format, download, manifests, valid_value
from .extraction import ExtractRequest, ExtractionReview, current_mode, decide_extraction, extract, view
from .index_maintenance import Rebuild, RetryBatch, index_state, rebuild, retry_batch
from .knowledge import Encoder, active_encoder, build_index, published, search
from .review_flow import get_draft, missing, record, review, save, summary
from .shards import FILES, MAX_FILE, MAX_SECONDS, demo_files, demo_topics, import_batch, insert_unique, read_shards

DB = Annotated[Session, Depends(db)]
Staff = Annotated[Actor, Depends(require("operator", "reviewer"))]
Reviewer = Annotated[Actor, Depends(require("reviewer"))]
Reader = Annotated[Actor, Depends(require("operator", "reviewer", "agent", "service"))]
Consumer = Annotated[Actor, Depends(require("reviewer", "service"))]
Limit = Annotated[int, Query(ge=1, le=100)]
Offset = Annotated[int, Query(ge=0, le=100_000)]
Product = Annotated[str, Field(pattern=r"^[A-Za-z0-9_:-]{1,80}$")]


# 权限按已认证来源和用途分开。咨询、媒体及转写服务均不能领走训练语料。
_SERVICE_NAMES = {"atlas-agentsafety": "P01", "atlas-harness": "P04", "atlas-advisor": "P06",
                  "atlas-assets": "P08", "atlas-clips": "P09", "atlas-coach": "P10", "atlas-tuning": "P11"}
_READERS = {"P01", "P04", "P06", "P10"}
_INGESTERS = {"P06", "P08", "P09"}
_FORMATS = {"P06": {"rag"}, "P10": {"exam"}, "P11": {"sharegpt", "alpaca", "openai", "dpo"}}


def service_code(me: Actor) -> str:
    """按 Actor 的受信名称映射跨仓编号 str，未知主体返回空串，无业务异常。"""
    return _SERVICE_NAMES.get(me.name, me.name if me.name in _SERVICE_NAMES.values() else "")


def deny(session: Session, me: Actor, resource: str) -> None:
    """用 Session 与 Actor 对资源类型 str 记录最小化拒绝凭证，无返回，抛 HTTPException 403。"""
    audit(session, me, "conversation.denied", resource, {"request_id": session.info.get("request_id")})
    session.commit()
    raise HTTPException(403, "当前身份不可访问该资源")


def verify_scope(request: Request, session: DB, me: Actor = Depends(actor)) -> None:
    """将 Request 的追踪号绑定到 Session，校验 Actor 店铺，无返回，显式跨店请求抛 HTTPException。"""
    request_id = request.state.request_id
    session.info["request_id"] = request_id
    # 允许调用方自检已知店铺，但不得通过重复参数、参数顺序或正文覆盖实际的登录范围。
    if any(shop != me.shop_id for shop in request.query_params.getlist("shop_id")):
        deny(session, me, "shop")
    if me.role == "service":
        # 解析 FastAPI 已匹配的端点名称，防止路径编码、末尾斜线或重复参数改变权限判定。
        endpoint = request.scope["endpoint"].__name__
        code = service_code(me)
        formats = _FORMATS.get(code, set())
        allowed = ((endpoint in {"find", "article_detail"} and code in _READERS)
                   or (endpoint == "ingest" and code in _INGESTERS)
                   or (endpoint == "export" and request.path_params.get("kind") in formats)
                   or (endpoint == "history" and bool(formats)))
        if not allowed:
            deny(session, me, "service")


router = APIRouter(dependencies=[Depends(verify_scope)])


class Input(BaseModel):
    """禁止传入身份、店铺及未声明的工作流字段。"""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Window(Input):
    """用闭区间 Unix 秒限定本次导入的消息范围。"""

    start: int = Field(default=0, ge=0, le=MAX_SECONDS)
    end: int = Field(default=MAX_SECONDS, ge=0, le=MAX_SECONDS)


class Edit(Input):
    """运营编辑的末轮问答，带读取时的预期修订号。"""

    revision: int = Field(ge=1)
    question: str = Field(min_length=1, max_length=4000)
    answer: str = Field(min_length=1, max_length=5000)
    category: str | None = Field(default=None, min_length=1, max_length=64)


class Verdict(Input):
    """审核命令不接受正文，避免将未经保存及复核的内容直接发布。"""

    revision: int = Field(ge=1)
    action: Literal["approve", "reject", "revoke", "retry"]
    reason: str = Field(default="", max_length=500)


class Annotation(Input):
    """绑定到当前外发版本的人工偏好，优选回答取自不可变发布快照。"""

    version: int = Field(ge=1)
    rejected: str = Field(min_length=1, max_length=4000)


class Feedback(Input):
    """外部系统的版本化回流，内容一律进入待审区。"""

    source: str = Field(min_length=1, max_length=64)
    external_id: str = Field(min_length=1, max_length=180)
    version: str | int = 1
    product_id: Product = "TRAVEL-01"
    text: str = Field(min_length=1, max_length=5000)
    question: str | None = Field(default=None, max_length=4000)


def seed(session: Session, shop_id: str) -> None:
    """以 Session 和 shop_id 店铺字符串初始化合成证据，幂等且由调用方提交，无返回，失败抛数据库或格式异常。"""
    if session.scalar(select(ImportBatch.id).where(ImportBatch.shop_id == shop_id).limit(1)):
        return
    records = read_shards(demo_files(shop_id), 0, MAX_SECONDS)
    batch, drafts = import_batch(session, shop_id, records, demo=True)
    reviewer = session.scalar(select(Account.id).where(Account.shop_id == shop_id, Account.role == "reviewer")
                              .order_by(Account.id).limit(1)) or "demo-reviewer"
    me = Actor(reviewer, "reviewer", shop_id, "合成审核员")
    audit(session, me, "conversation.seed", batch.id, {"created": batch.created})
    annotations = {digest(shop_id, name)[:20]: (name, rejected)
                   for name, _, _, rejected in demo_topics(shop_id)}
    for draft in drafts:
        name, rejected = annotations.get(draft.external_id.split("-")[0], ("", ""))
        if name == "rejected":
            draft.status, draft.reviewer, draft.reason = "rejected", reviewer, "与审核版的服务说明不符"
            record(session, me, draft, "reject")
        elif rejected:
            draft.status, draft.reviewer, draft.version = "approved", reviewer, 1
            # 初始化永不触发计费接口。生产选用其他模型时，需要重新审核生成同空间索引。
            article, chunks = build_index(draft, reviewer, Encoder("local", "local-zh-bigram-v1", 512))
            draft.published_version, draft.published_at, draft.index_status = 1, article.published_at, "ready"
            preference = Preference(shop_id=shop_id, article_id=article.id, rejected=rejected,
                                    annotation="demo", actor=reviewer)
            session.add_all([article, *chunks, preference])
            record(session, me, draft, "publish")
    session.flush()


def batch_info(batch: ImportBatch, include_items: bool = True) -> dict:
    """把 ImportBatch 及 include_items 布尔开关投影成 dict，延迟读取明细可能抛数据库异常。"""
    details = {k: getattr(batch, k) for k in ("id", "at", "read", "inserted", "duplicates", "filtered", "created")}
    if include_items:
        details["items"] = batch.items
    return details


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """主入口验证配置后为 FastAPI 冻结本次部署的环境标记，返回异步上下文，配置异常抛 ValueError。"""
    # 仅允许经过主入口启动校验且未放开明文联调的正式实例提供生产来源声明。
    environment = os.getenv("ATLAS_ENV", "development")
    if environment == "production" and flag("ATLAS_ALLOW_HTTP_PEERS", False):
        environment = "unverified"
    app.state.conversation_environment = environment
    try:
        yield
    finally:
        app.state.conversation_environment = "unverified"


def verified_environment(request: Request, session: Session) -> str:
    """根据请求的启动状态与会话的实际数据库方言返回环境字符串，未通过核验返回未验证标记，绑定失败抛数据库异常。"""
    environment = getattr(request.app.state, "conversation_environment", "unverified")
    if environment != os.getenv("ATLAS_ENV", "development"):
        return "unverified"
    if environment == "production" and session.get_bind().dialect.name != "postgresql":
        return "unverified"
    return environment


def demo_enabled(request: Request, session: Session) -> bool:
    """通过请求和数据库会话判断是否允许演示入口，返回布尔值，绑定失败抛数据库异常。"""
    return verified_environment(request, session) in {"development", "test"}


def load(session: Session, me: Actor, files: dict[str, bytes], start: int, end: int,
         product_id: str, *, demo: bool = False) -> dict:
    """按会话、身份、文件字节映射、起止秒数、商品字符串和演示标记导入，返回批次字典，格式异常抛 HTTPException。"""
    if not valid_value(product_id):
        raise HTTPException(422, "请使用不含敏感信息的商品编码")
    records = read_shards(files, start, end)
    batch, _ = import_batch(session, me.shop_id, records, product_id, demo=demo)
    audit(session, me, "conversation.import", batch.id, {**batch_info(batch, False),
                                                       "product_id": product_id, "demo": demo})
    session.commit()
    return batch_info(batch)


@router.post("/imports/demo")
def demo(request: Request, session: DB, me: Staff, window: Window = Body(default_factory=Window)) -> dict:
    """以请求、会话、身份和时间窗口生成合成分库并真实导入，返回批次 dict，窗口非法或未经授权抛 HTTPException。"""
    # 前端能力标记只用于呈现，直接调用接口也必须在生成样本和写库之前拦截。
    if not demo_enabled(request, session):
        deny(session, me, "imports.demo")
    return load(session, me, demo_files(me.shop_id), window.start, window.end, "TRAVEL-01", demo=True)


@router.post("/imports/sqlite")
def upload(request: Request, session: DB, me: Staff, files: list[UploadFile] = File(...),
           product_id: str | None = Form(None, pattern=r"^[A-Za-z0-9_:-]{1,80}$"),
           start: int = Form(0), end: int = Form(MAX_SECONDS)) -> dict:
    """校验请求、会话、身份、七个 UploadFile、商品编码和整数秒区间，返回批次 dict，格式或范围错误抛 HTTPException。"""
    if not product_id and not demo_enabled(request, session):
        raise HTTPException(422, "正式导入必须指定商品编码")
    if len(files) != 7 or {f.filename for f in files} != FILES:
        raise HTTPException(422, "必须且只能各上传一次 MSG0.db 至 MSG5.db 和 MicroMsg.db")
    return load(session, me, {f.filename: f.file.read(MAX_FILE + 1) for f in files}, start, end,
                product_id or "TRAVEL-01")


@router.get("/imports")
def batches(request: Request, session: DB, me: Staff, limit: Limit = 30, offset: Offset = 0) -> dict:
    """按请求、会话、身份和分页整数查询批次摘要，返回字典，数据库错误透传。"""
    stmt = select(ImportBatch).where(ImportBatch.shop_id == me.shop_id).order_by(ImportBatch.at.desc())
    return {"demo_enabled": demo_enabled(request, session),
            "items": [batch_info(b, False) for b in session.scalars(stmt.offset(offset).limit(limit))]}


@router.get("/imports/{identifier}")
def batch_detail(identifier: str, session: DB, me: Staff) -> dict:
    """凭批次 ID 字符串、Session 和 Actor 读取脱敏结果，返回 dict，越界或不存在抛 HTTPException。"""
    batch = session.scalar(select(ImportBatch).where(ImportBatch.id == identifier, ImportBatch.shop_id == me.shop_id))
    if not batch:
        missing(session, me, "import")
    return batch_info(batch)


@router.get("/raw/{identifier}")
def raw(identifier: str, session: DB, me: Actor = Depends(actor)) -> dict:
    """按原始记录 ID 字符串、Session 和管理员 Actor 单条读取并留痕，返回 dict，禁止越界并抛 HTTPException。"""
    if me.role != "admin":
        deny(session, me, "raw")
    row = session.scalar(select(RawChat).where(RawChat.id == identifier, RawChat.shop_id == me.shop_id))
    if not row:
        missing(session, me, "raw")
    audit(session, me, "conversation.raw.read", row.id, {"request_id": session.info["request_id"]})
    session.commit()
    return {k: getattr(row, k) for k in ("id", "text", "shard", "source_id", "timestamp")}


@router.post("/ingest")
def ingest(request: Request, body: Feedback, session: DB, me: Actor = Depends(require("operator", "reviewer", "service"))) -> dict:
    """将 Feedback 按 Session、Actor 的店铺与来源版本去重，返回待审 ID 等 dict，同版本异文抛 HTTPException。"""
    if "product_id" not in body.model_fields_set and not demo_enabled(request, session):
        raise HTTPException(422, "正式回流必须明确指定商品编码")
    source = service_code(me) if me.role == "service" else body.source
    if me.role == "service" and body.source not in {source, me.name}:
        deny(session, me, "ingest.source")
    version = str(body.version)
    if (not re.fullmatch(r"[\w.:-]{1,64}", version) or not valid_value(version)
            or not re.fullmatch(r"[\w.:-]{1,64}", body.source)
            or not valid_value(body.source) or body.source.casefold() == "sqlite" or not valid_value(body.product_id)):
        raise HTTPException(422, "来源、版本或商品必须使用非敏感业务标识")
    external = body.external_id
    if not valid_value(external) or not re.fullmatch(r"[\w.:/-]+", external):
        external = "ref-" + digest(me.shop_id, external)
    # 相同来源对象不能通过递增版本把已审事实悄悄换绑到另一件商品。
    conflict = session.scalar(select(Draft.id).where(
        Draft.shop_id == me.shop_id, Draft.source == source, Draft.external_id == external,
        Draft.product_id != body.product_id).limit(1))
    if conflict:
        raise HTTPException(409, "该来源对象已绑定其他商品，请核对来源编号")
    question = clean(body.question or "这条资料说明了什么？")
    answer = clean(body.text)
    if answer.action == "drop" or question.action == "drop":
        raise HTTPException(422, "回流需包含有效对话或资料正文")
    flags = sorted(set(answer.flags + question.flags))
    turns = [{"role": "user", "content": question.text, "raw_ids": []},
             {"role": "assistant", "content": answer.text, "raw_ids": []}]
    payload = digest(body.question, body.text, body.product_id)
    data = dict(shop_id=me.shop_id, source=source, external_id=external, source_version=version,
                product_id=body.product_id, payload_digest=payload, question=question.text, answer=answer.text,
                category=classify(question.text + answer.text), quality=quality(question.text, answer.text, flags, 1),
                messages=turns, raw_ids=[], flags=flags)
    identifier, created = insert_unique(session, Draft, data, ["shop_id", "source", "external_id", "source_version"])
    draft = get_draft(session, me, identifier)
    if draft.payload_digest != payload:
        raise HTTPException(409, "该来源版本已有不同内容，请递增来源版本")
    audit(session, me, "conversation.ingest", identifier, {"duplicate": not created})
    session.commit()
    return {"id": identifier, "duplicate": not created, "status": draft.status}


@router.get("/conversations")
def listing(session: DB, me: Staff, status: Literal["pending", "approved", "rejected", "revoked"] | None = None,
            q: str = Query("", max_length=128), limit: Limit = 100, offset: Offset = 0) -> dict:
    """按 Session、Actor、可选状态和关键字字符串及分页整数查工作台，返回 dict，数据库错误透传。"""
    filters = [Draft.shop_id == me.shop_id]
    if q.strip():
        filters.append(or_(Draft.question.contains(q.strip(), autoescape=True),
                           Draft.answer.contains(q.strip(), autoescape=True)))
    counts = dict.fromkeys(("pending", "approved", "rejected", "revoked"), 0)
    counts.update(dict(session.execute(select(Draft.status, func.count()).where(*filters).group_by(Draft.status)).all()))
    if status:
        filters.append(Draft.status == status)
    statement = select(Draft).where(*filters).order_by(Draft.updated_at.desc(), Draft.id).offset(offset).limit(limit)
    return {"items": [summary(row) for row in session.scalars(statement)], "counts": counts,
            "total": counts[status] if status else sum(counts.values()), "mode": active_encoder(session, me.shop_id).mode}


@router.get("/conversations/{identifier}")
def detail(identifier: str, session: DB, me: Staff) -> dict:
    """以 ID 字符串、Session、Actor 读取工作稿与历史 dict，目标不在范围抛 HTTPException。"""
    draft = get_draft(session, me, identifier)
    events = session.scalars(select(Review).where(Review.shop_id == me.shop_id, Review.draft_id == draft.id)
                             .order_by(Review.revision.desc()).limit(100))
    history = [{k: getattr(event, k) for k in ("action", "actor", "at", "revision", "reason", "version")}
               for event in events]
    return dict(summary(draft), history=history)


@router.put("/conversations/{identifier}")
def edit(identifier: str, body: Edit, session: DB, me: Staff) -> dict:
    """使用 ID 字符串、Edit、Session 和 Actor 保存新草稿，返回 dict，冲突及越界抛 HTTPException。"""
    return save(session, me, get_draft(session, me, identifier, body.revision), body.question, body.answer, body.category)


@router.post("/conversations/{identifier}/review")
def decide(identifier: str, body: Verdict, session: DB, me: Reviewer) -> dict:
    """校验 ID 字符串、Verdict、Session 和审核 Actor 后执行审批，返回 dict，冲突或越界抛 HTTPException。"""
    return review(session, me, get_draft(session, me, identifier, body.revision), body.action, body.reason)


@router.post("/conversations/{identifier}/preference")
def preference(identifier: str, body: Annotation, session: DB, me: Reviewer) -> dict:
    """按 ID 字符串、Annotation、Session、Actor 对发布版标注偏好，返回 dict，重复、越界或无效对照抛 HTTPException。"""
    if session.get_bind().dialect.name == "sqlite":
        # SQLite 不执行行锁，先取得写入资格，避免标注期间同一知识被撤回。
        session.connection().exec_driver_sql("BEGIN IMMEDIATE")
    result = session.execute(published(me.shop_id).where(Draft.id == identifier).with_for_update()).first()
    if not result:
        missing(session, me, "article")
    draft, article = result
    if article.version != body.version:
        raise HTTPException(409, "发布版本已变化，请重新获取")
    rejected = clean(body.rejected).text
    if not valid_value(rejected) or re.sub(r"[\W_]", "", rejected.casefold()) == re.sub(
            r"[\W_]", "", article.recommended_reply.casefold()):
        raise HTTPException(422, "对照回答必须非空、无敏感信息且不同于批准回复")
    _, created = insert_unique(session, Preference, dict(shop_id=me.shop_id, article_id=article.id,
                               rejected=rejected, annotation="human", actor=me.user_id), ["shop_id", "article_id"])
    if not created:
        raise HTTPException(409, "该批准版本已有偏好标注")
    audit(session, me, "conversation.preference", draft.id, {"version": article.version})
    session.commit()
    return {"id": draft.id, "version": article.version}


@router.get("/knowledge/search")
def find(session: DB, me: Reader, q: str = Query("", max_length=1000), product_id: Product | None = None,
         scene: str | None = Query(None, max_length=64), min_confidence: float = Query(0, ge=0, le=1),
         limit: Limit = 10, offset: Offset = 0) -> dict:
    """按 Session、Actor、问句/商品/场景字符串、置信度浮点及分页整数检索，返回 dict，嵌入失败抛 HTTPException。"""
    return search(session, me.shop_id, q, product_id, scene, min_confidence, limit, offset)


@router.get("/knowledge/{identifier}")
def article_detail(identifier: str, session: DB, me: Reader) -> dict:
    """按 ID 字符串、Session、Actor 复核知识当前版本，返回 dict，已撤回或越界抛 HTTPException。"""
    items = search(session, me.shop_id, "", None, None, 0, 1, 0, identifier)["items"]
    if not items:
        missing(session, me, "knowledge")
    return items[0]


@router.get("/exports")
def history(session: DB, me: Consumer, limit: Limit = 20, offset: Offset = 0) -> dict:
    """按 Session、Actor、分页整数查看历史交付影响，返回 dict，数据库错误透传。"""
    allowed = _FORMATS[service_code(me)] if me.role == "service" else None
    return manifests(session, me.shop_id, limit, offset, allowed)


@router.get("/exports/{kind}")
def export(kind: Format, request: Request, session: DB, me: Consumer, product_id: Product | None = None) -> Response:
    """用格式字符串、请求、会话、身份和可选商品字符串创建文件响应，超限或越权抛 HTTPException。"""
    environment = verified_environment(request, session)
    response = download(session, me, kind, product_id)
    response.headers["X-Atlas-Environment"] = environment
    return response



@router.get("/conversations/{identifier}/extractions")
def candidates(identifier: str, session: DB, me: Staff) -> dict:
    """按稿件 ID 字符串、Session 和运营 Actor 返回最近二十次候选字典，越界抛 HTTPException。"""
    draft = get_draft(session, me, identifier)
    stmt = select(Extraction).where(Extraction.shop_id == me.shop_id, Extraction.draft_id == identifier)
    rows = session.scalars(stmt.order_by(Extraction.base_revision.desc()).limit(20))
    return {"mode": current_mode(), "items": [view(row, draft) for row in rows]}


@router.post("/conversations/{identifier}/extract")
def extract_article(identifier: str, body: ExtractRequest, session: DB, me: Staff) -> dict:
    """按 ID 字符串、ExtractRequest、Session 和运营 Actor 申请模型提炼，返回候选字典，冲突抛 HTTPException。"""
    return extract(session, me, identifier, body.revision)


@router.post("/conversations/{identifier}/extractions/{extraction_id}/review")
def verify_candidate(identifier: str, extraction_id: str, body: ExtractionReview, session: DB, me: Reviewer) -> dict:
    """按两个 ID 字符串、ExtractionReview、Session 和审核 Actor 人工决定，返回稿件字典，越界或冲突抛 HTTPException。"""
    return decide_extraction(session, me, identifier, extraction_id, body)

@router.get("/index")
def space_state(session: DB, me: Staff) -> dict:
    """用 Session 和工作台 Actor 查看当前向量空间、片段覆盖和失败数，返回字典，数据库错误透传。"""
    return index_state(session, me.shop_id)


@router.post("/index/rebuild")
def rebuild_index(body: Rebuild, session: DB, me: Reviewer) -> dict:
    """按 Rebuild、Session 和审核 Actor 分批重建缺失片段，返回字典，修订或租约冲突抛 HTTPException。"""
    return rebuild(session, me, body)


@router.post("/index/retry")
def retry_failed(body: RetryBatch, session: DB, me: Reviewer) -> dict:
    """按 RetryBatch、Session 和审核 Actor 恢复到期或失败稿件，返回逐项字典，数据库错误透传。"""
    return retry_batch(session, me, body.limit)
