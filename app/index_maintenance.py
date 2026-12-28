"""按店铺分批续建向量，目标空间完整后才切换检索与新发布所用的编码器。"""
import time
from typing import Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import Select, and_, func, or_, select
from sqlalchemy.orm import Session

from .conversation_store import Article, Chunk, ChunkVector, Draft, SearchSpace, now
from .core import Actor, audit
from .distribution import valid_value
from .knowledge import EmbeddingError, Encoder, encoder, native_space, vector_join
from .shards import insert_unique


class Rebuild(BaseModel):
    """由操作人显式指定目标模式及读取到的索引修订，避免误切换或无界供应商请求。"""

    model_config = ConfigDict(extra="forbid", strict=True)
    revision: int = Field(ge=0)
    mode: Literal["local", "ollama", "dashscope"]
    limit: int = Field(default=8, ge=1, le=10)


class RetryBatch(BaseModel):
    """单批重试的上限，用户不可绕过租约指定执行中任务。"""

    model_config = ConfigDict(extra="forbid", strict=True)
    limit: int = Field(default=5, ge=1, le=10)


def lock_space(session: Session, shop_id: str) -> SearchSpace:
    """按 Session 与店铺 ID 字符串取得独占 SearchSpace 行锁，首次使用幂等创建，数据库错误透传。"""
    # 插入冲突检测在 SQLite 获得写入资格，PostgreSQL 再显式锁行，避免首批重建和发布交错。
    insert_unique(session, SearchSpace, {"shop_id": shop_id}, ["shop_id"])
    stmt = select(SearchSpace).where(SearchSpace.shop_id == shop_id).with_for_update()
    return session.scalars(stmt.execution_options(populate_existing=True)).one()


def live_chunks(shop_id: str, target: Encoder | None = None) -> Select:
    """按店铺字符串及可选 Encoder 构造当前发布或缺失向量的 Select，返回查询，无业务异常。"""
    stmt = select(Chunk.id, Chunk.text, Article.question, Article.recommended_reply).select_from(Draft).join(
        Article, and_(Article.shop_id == Draft.shop_id, Article.draft_id == Draft.id,
                      Article.version == Draft.published_version)).join(
        Chunk, and_(Chunk.shop_id == Article.shop_id, Chunk.article_id == Article.id)).where(Draft.shop_id == shop_id)
    if target is not None:
        stmt = stmt.outerjoin(ChunkVector, vector_join(target)).where(~native_space(target), ChunkVector.id.is_(None))
    return stmt


def retryable(shop_id: str):
    """按 shop_id 字符串构造可重试的已批准稿件条件，返回 SQLAlchemy 表达式，无业务异常。"""
    return and_(Draft.shop_id == shop_id, Draft.status == "approved",
                or_(Draft.index_status == "failed", and_(Draft.index_status == "pending",
                                                         Draft.lease_until <= time.time())))


def index_state(session: Session, shop_id: str) -> dict:
    """按 Session 与店铺编号 str 查询空间兼容度和待恢复的稿件数，返回字典，数据库错误透传。"""
    space = session.scalar(select(SearchSpace).where(SearchSpace.shop_id == shop_id)
                           .execution_options(populate_existing=True))
    active = encoder(space.active_mode if space else None)
    target_mode = space.target_mode if space else None
    total = session.scalar(live_chunks(shop_id).with_only_columns(func.count(Chunk.id)))
    remaining = session.scalar(live_chunks(shop_id, encoder(target_mode) if target_mode else active)
                               .with_only_columns(func.count(Chunk.id)))
    counts = dict(session.execute(select(Draft.index_status, func.count(Draft.id))
                                  .where(retryable(shop_id)).group_by(Draft.index_status)).all())
    return dict(revision=space.revision if space else 0, mode=active.mode, model=active.model,
                dimension=active.dimension, target_mode=target_mode, total=total, remaining=remaining,
                failed=counts.get("failed", 0), expired=counts.get("pending", 0),
                running=bool(space and space.lease_until > time.time()), error=space.error if space else "",
                updated_at=space.updated_at if space else None)


def rebuild(session: Session, me: Actor, body: Rebuild) -> dict:
    """按 Session、Actor 和 Rebuild 请求处理一批缺失片段，返回最新状态字典，竞争或过期时抛 HTTPException。"""
    space = lock_space(session, me.shop_id)
    if space.revision != body.revision or space.lease_until > time.time():
        raise HTTPException(409, "索引已有新操作，请刷新后再试")
    target = encoder(body.mode)
    work = session.execute(live_chunks(me.shop_id, target).order_by(Chunk.id).limit(body.limit)).all()
    space.revision += 1
    space.target_mode, space.error = body.mode, ""
    space.lease_until, space.updated_at = time.time() + 120, now()
    revision, expiry = space.revision, space.lease_until
    audit(session, me, "index.rebuild.start", space.id, {"revision": revision, "mode": body.mode, "size": len(work)})
    session.commit()
    error = ""
    try:
        # 重建也属于外发写入边界，不从原始层或工作稿取数，受污染的历史行不能进入新空间。
        if any(not valid_value(question) or not valid_value(answer) or not part.strip() or part not in answer
               for _, part, question, answer in work):
            raise EmbeddingError("存在需复核的历史片段，请修订或撤回后重试")
        texts = [question + "\n" + part for _, part, question, _ in work]
        vectors = target.encode(texts) if texts else []
    except EmbeddingError as exc:
        error = str(exc)
        vectors = []
    space = lock_space(session, me.shop_id)
    if (space.revision != revision or space.target_mode != body.mode or space.lease_until != expiry
            or time.time() > expiry):
        raise HTTPException(409, "重建任务已过期，请刷新后续建")
    processed = 0
    if not error:
        ids = [item.id for item in work]
        visible = set(session.scalars(live_chunks(me.shop_id, target).with_only_columns(Chunk.id)
                                      .where(Chunk.id.in_(ids)))) if ids else set()
        for item, vector in zip(work, vectors, strict=True):
            if item.id in visible:
                session.add(ChunkVector(shop_id=me.shop_id, chunk_id=item.id, model=target.model,
                                        dimension=target.dimension, metric="cosine", vector=vector))
                processed += 1
        session.flush()
        # 发布事务也持有同一空间锁。领取后新增的文章必须计入最终覆盖检查，已撤回片段不阻塞切换。
        if session.scalar(live_chunks(me.shop_id, target).limit(1)) is None:
            space.active_mode, space.target_mode = body.mode, None
    space.error, space.lease_until, space.updated_at = error, 0, now()
    space.revision += 1
    audit(session, me, "index.rebuild.failed" if error else "index.rebuild.complete", space.id,
          {"mode": body.mode, "revision": space.revision, "processed": processed, "switched": not space.target_mode})
    session.commit()
    return dict(index_state(session, me.shop_id), processed=processed)


def retry_batch(session: Session, me: Actor, limit: int) -> dict:
    """按 Session、Actor 和整数上限逐件重试可接管的批准稿，返回分项结果字典，未预期数据库异常透传。"""
    from .review_flow import get_draft, review

    rows = session.execute(select(Draft.id, Draft.revision).where(retryable(me.shop_id))
                           .order_by(Draft.updated_at, Draft.id).limit(limit)).all()
    session.commit()
    items = []
    for identifier, revision in rows:
        try:
            # 逐件重读并通过原审批 CAS 领取，单件被抢占、撤回或编码失败不会取消前面已提交的结果。
            draft = get_draft(session, me, identifier, revision)
            result = review(session, me, draft, "retry", "")
            items.append({"id": identifier, "status": result["index_status"], "error": result["index_error"]})
        except HTTPException as exc:
            session.rollback()
            items.append({"id": identifier, "status": "conflict" if exc.status_code == 409 else "failed",
                          "error": exc.detail})
    ready = sum(item["status"] == "ready" for item in items)
    return dict(processed=len(items), ready=ready, failed=len(items) - ready, items=items)
