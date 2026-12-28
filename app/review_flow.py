"""独立审核事务和索引发布流程，外部请求期间释放数据库事务。"""
import logging
import time

from fastapi import HTTPException
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from .cleaning import clean, quality
from .conversation_store import Draft, Extraction, Review, now
from .core import Actor, audit
from .index_maintenance import lock_space
from .knowledge import EmbeddingError, active_encoder, build_index, encoder, vetted_script

logger = logging.getLogger(__name__)


def missing(session: Session, me: Actor, resource: str) -> None:
    """记录 Session 和 Actor 对 resource 资源类型字符串的落空访问，不返回，统一抛 404 HTTPException。"""
    # 不区分不存在与其他租户的资源，不将请求路径中可能存在的隐私写进审计。
    audit(session, me, "conversation.denied", resource, {"reason": "不在可见范围", "request_id": session.info.get("request_id")})
    session.commit()
    raise HTTPException(404, "记录不存在或不在本店范围")


def get_draft(session: Session, me: Actor, identifier: str, revision: int | None = None) -> Draft:
    """按 Session、Actor 和 ID 字符串查找草稿，可校验整数修订号，返回 Draft，失配抛 HTTPException。"""
    draft = session.scalar(select(Draft).where(Draft.shop_id == me.shop_id, Draft.id == identifier))
    if not draft:
        missing(session, me, "draft")
    if revision is not None and revision != draft.revision:
        raise HTTPException(409, "修订号已变化，请刷新后再操作")
    return draft


def summary(draft: Draft) -> dict:
    """选择 Draft 中允许工作台读取的字段，返回 dict，无业务异常。"""
    return {field: getattr(draft, field) for field in (
        "id", "source", "external_id", "source_version", "product_id", "status", "revision", "version",
        "published_version", "question", "answer", "category", "quality", "flags", "messages", "raw_ids",
        "reviewer", "reason", "updated_at", "index_status", "index_error", "published_at")}


def record(session: Session, me: Actor, draft: Draft, action: str) -> None:
    """将 Session 下 Actor 对 Draft 的 action 字符串动作写入历史和审计，无返回，提交错误交调用方处理。"""
    session.add(Review(shop_id=me.shop_id, draft_id=draft.id, action=action, actor=me.user_id,
                       revision=draft.revision, version=draft.version, reason=draft.reason))
    audit(session, me, "conversation." + action, draft.id, {"revision": draft.revision, "version": draft.version,
                                                           "index": draft.index_status})


def change(session: Session, me: Actor, draft: Draft, action: str, **changes: object) -> Draft:
    """按 Session、Actor、Draft、动作字符串与字段映射原子推进状态，返回新 Draft，并发冲突抛 HTTPException。"""
    # 将店铺、状态、版本与租约同时留在最终写入边界，超时任务不能覆盖重新领取的结果。
    stmt = update(Draft).where(Draft.shop_id == me.shop_id, Draft.id == draft.id, Draft.revision == draft.revision,
                               Draft.status == draft.status, Draft.index_status == draft.index_status,
                               Draft.lease_until == draft.lease_until).values(
        revision=Draft.revision + 1, updated_at=now(), **changes).returning(Draft)
    changed = session.scalar(stmt.execution_options(populate_existing=True, synchronize_session=False))
    if not changed:
        session.rollback()
        raise HTTPException(409, "其他审核人已更新这条记录，请刷新")
    record(session, me, changed, action)
    return changed


def save(session: Session, me: Actor, draft: Draft, question: str, answer: str, category: str | None) -> dict:
    """保存 Session 中 Actor 编辑的 Draft 与问答/可选场景字符串，返回草稿 dict，冲突或非法输入抛 HTTPException。"""
    decisions = [clean(text) for text in (question, answer, category or draft.category)]
    if any(item.action == "drop" for item in decisions):
        raise HTTPException(422, "问答和场景不可为空或仅含系统消息")
    q, a, scene = (item.text for item in decisions)
    flags = sorted({label for item in decisions for label in item.flags})
    # 若修改多轮末问，旧回答不能作为历史再次进入训练。原始证据保存在 raw_ids。
    turns = list(draft.messages)
    pairs = [i for i in range(len(turns) - 1)
             if turns[i]["role"] == "user" and turns[i + 1]["role"] == "assistant"]
    prefix = turns[:pairs[-1]] if pairs else []
    refs = [ref for turn in turns[len(prefix):] for ref in turn["raw_ids"]]
    messages = prefix + [{"role": "user", "content": q, "raw_ids": refs},
                         {"role": "assistant", "content": a, "raw_ids": refs}]
    saved = change(session, me, draft, "edit", question=q, answer=a, category=scene, flags=flags,
                   quality=quality(q, a, flags, len(pairs) or 1), status="pending", reason="", reviewer=None,
                   messages=messages, index_status="none", index_error="", lease_until=0)
    session.commit()
    return summary(saved)


def supersede_source(session: Session, me: Actor, claimed: Draft) -> None:
    """在最终事务按 Session、Actor 和已领取 Draft 关闭同源旧版本，无返回，过期回流或并发冲突抛 HTTPException。"""
    if claimed.source == "SQLite":
        return
    if session.get_bind().dialect.name == "sqlite":
        session.connection().exec_driver_sql("BEGIN IMMEDIATE")
    identity = (Draft.shop_id == me.shop_id, Draft.source == claimed.source,
                Draft.external_id == claimed.external_id)
    # 先按稳定顺序锁定同一来源，再读当前指针。并行回流即使各自有独立修订号也只能留下一个服务版。
    if session.get_bind().dialect.name == "postgresql":
        session.execute(select(Draft.id).where(*identity).order_by(Draft.id).with_for_update()).all()
    siblings = list(session.scalars(select(Draft).where(
        *identity, Draft.id != claimed.id, Draft.published_version.is_not(None))))
    for previous in siblings:
        # 同时接收来源的两个新版本时，入口预查可能都未看到对方，最终提交仍须保护商品归属。
        if previous.product_id != claimed.product_id:
            change(session, me, claimed, "superseded", status="revoked", reason="来源对象与已批准商品不一致",
                   published_version=None, published_at=None, index_status="none", index_error="", lease_until=0)
            session.commit()
            raise HTTPException(409, "来源对象与已批准商品不一致")
        # 数字来源版本可以识别乱序到达，非数字标签只以最后一次明确审核为准。
        if (previous.source_version.isdecimal() and claimed.source_version.isdecimal()
                and int(previous.source_version) > int(claimed.source_version)):
            change(session, me, claimed, "superseded", status="revoked", reason="同来源已有更新的发布版本",
                   published_version=None, published_at=None, index_status="none", index_error="", lease_until=0)
            session.commit()
            raise HTTPException(409, "同来源已有更新的发布版本，旧版本不能重新生效")
    for previous in siblings:
        change(session, me, previous, "superseded", status="revoked", reason="已由同来源新版替换",
               published_version=None, published_at=None, index_status="none", index_error="", lease_until=0)


def review(session: Session, me: Actor, draft: Draft, action: str, reason: str) -> dict:
    """用 Session、Actor 对 Draft 执行动作及理由字符串，返回新状态 dict，非法迁移和并发冲突抛 HTTPException。"""
    message = clean(reason).text
    if action in {"reject", "revoke"}:
        if not message:
            raise HTTPException(422, "驳回或撤回必须填写有效原因")
        if action == "reject" and draft.status != "pending":
            raise HTTPException(409, "仅可驳回待审核稿件")
        if action == "revoke" and draft.published_version is None and draft.index_status not in {"pending", "failed"}:
            raise HTTPException(409, "没有可撤回的发布或索引任务")
        # 驳回修订时继续服务上一版，显式撤回才清除服务指针并失效未完成任务。
        changes = dict(status="rejected" if action == "reject" else "revoked", reason=message,
                       reviewer=me.user_id, index_status="none", index_error="", lease_until=0)
        if action == "revoke":
            changes.update(published_version=None, published_at=None)
        changed = change(session, me, draft, action, **changes)
        session.commit()
        return summary(changed)
    if action == "approve":
        if draft.status != "pending":
            raise HTTPException(409, "请先保存待审稿再发布")
        vetted_script(draft)
        if len(draft.answer) > 5120 or len(draft.question) > 4000:
            raise HTTPException(422, "问答过长，请拆分为独立知识后发布")
        changes = dict(status="approved", reviewer=me.user_id, reason=message, version=draft.version + 1)
    else:
        if (draft.status != "approved" or draft.index_status not in {"failed", "pending"}
                or (draft.index_status == "pending" and draft.lease_until > time.time())):
            raise HTTPException(409, "仅可重试失败或租约已过期的任务")
        changes = {}
    # 本地语义模型允许较长的首次加载时间，租约需覆盖编码超时并预留提交时间。
    claimed = change(session, me, draft, action, **changes, index_status="pending",
                     index_error="", lease_until=time.time() + 120)
    # 审核生成的新版本可能来自提炼。以批准版本匹配，失败重试仍复用同一个审核决定。
    origin = session.execute(select(Extraction.id, Extraction.confidence).where(
        Extraction.shop_id == me.shop_id, Extraction.draft_id == claimed.id, Extraction.status == "accepted",
        Extraction.accepted_version == claimed.version)).first()
    adapter = active_encoder(session, me.shop_id)
    # 先持久化审批凭据和可接管的租约。超时、崩溃或外部返回异常均不会暴露半成品。
    session.commit()
    try:
        article, chunks = build_index(claimed, claimed.reviewer, adapter)
    except EmbeddingError as error:
        logger.warning("索引失败，稿件 %s 版本 %d，%s", claimed.id, claimed.version, error)
        failed = change(session, me, claimed, "index_failed", index_status="failed",
                        index_error=str(error), lease_until=0)
        session.commit()
        return summary(failed)
    # 抢占发布权后再插入索引，所有变更在一次提交中生效，丢失租约的进程丢弃计算结果。
    supersede_source(session, me, claimed)
    space = lock_space(session, me.shop_id)
    if encoder(space.active_mode) != adapter:
        # 生成向量期间完成了空间切换。回滚同源替换，再将本稿件交给可恢复队列。
        expected_revision = claimed.revision
        identifier = claimed.id
        session.rollback()
        original = get_draft(session, me, identifier, expected_revision)
        failed = change(session, me, original, "index_failed", index_status="failed",
                        index_error="编码期间已切换向量空间，请重试", lease_until=0)
        session.commit()
        return summary(failed)
    published = change(session, me, claimed, "publish", index_status="ready", index_error="", lease_until=0,
                       published_at=article.published_at, published_version=article.version)
    if origin:
        # 保留模型对证据的置信度，工作台的规则质量分独立计算，不互相冒充。
        article.confidence = origin.confidence
        outcome = session.execute(update(Extraction).where(
            Extraction.shop_id == me.shop_id, Extraction.id == origin.id, Extraction.draft_id == claimed.id,
            Extraction.accepted_version == article.version, Extraction.status == "accepted",
            Extraction.published_version.is_(None)).values(published_version=article.version, updated_at=now()))
        if outcome.rowcount != 1:
            session.rollback()
            raise HTTPException(409, "知识提炼审核状态已变更")
    session.add_all([article, *chunks])
    session.commit()
    return summary(published)
