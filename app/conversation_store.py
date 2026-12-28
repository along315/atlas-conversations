"""店铺隔离的原始层、审核状态、知识快照和分发凭证。"""
from datetime import UTC, datetime
from uuid import uuid4

from sqlalchemy import DDL, JSON, Index, Text, UniqueConstraint, event
from sqlalchemy.orm import Mapped, mapped_column

from .core import Base


def uid() -> str:
    """生成跨店不可枚举的主键。无参数，返回 str，系统随机源不可用时抛 OSError。"""
    return str(uuid4())


def now() -> str:
    """记录 UTC 时刻。无参数，返回 ISO 格式 str，无业务异常。"""
    return datetime.now(UTC).isoformat(timespec="microseconds")


class TenantRecord:
    """提供全局主键和必填店铺列，由每项业务查询显式校验店铺。"""

    id: Mapped[str] = mapped_column(primary_key=True, default=uid)
    shop_id: Mapped[str]


class RawChat(TenantRecord, Base):
    """保存接收时的原文及首个物理来源，禁止原地修改或删除。"""

    __tablename__ = "raw_chats"
    __table_args__ = (UniqueConstraint("shop_id", "fingerprint"),)
    fingerprint: Mapped[str]
    shard: Mapped[str]
    source_id: Mapped[str]
    conversation: Mapped[str]
    sender: Mapped[str]
    role: Mapped[str]
    timestamp: Mapped[int]
    text: Mapped[str] = mapped_column(Text)


# 数据库约束也覆盖绕过 ORM 的批量 DML。管理性销毁由整库重置流程处理。
for operation in ("UPDATE", "DELETE"):
    event.listen(RawChat.__table__, "after_create", DDL(
        f"CREATE TRIGGER raw_no_{operation.lower()} BEFORE {operation} ON raw_chats "
        "BEGIN SELECT RAISE(ABORT, 'raw_chats 仅可追加'); END"
    ).execute_if(dialect="sqlite"))
event.listen(RawChat.__table__, "after_create", DDL(
    "CREATE OR REPLACE FUNCTION atlas_raw_guard() RETURNS trigger LANGUAGE plpgsql "
    "AS $$ BEGIN RAISE EXCEPTION 'raw_chats 仅可追加'; END; $$"
).execute_if(dialect="postgresql"))
event.listen(RawChat.__table__, "after_create", DDL(
    "CREATE TRIGGER raw_no_change BEFORE UPDATE OR DELETE ON raw_chats "
    "FOR EACH ROW EXECUTE FUNCTION atlas_raw_guard()"
).execute_if(dialect="postgresql"))


class ImportBatch(TenantRecord, Base):
    """记录每次读取的清洗判决和次级来源，重放也保留独立记录。"""

    __tablename__ = "conversation_imports"
    __table_args__ = (Index("ix_import_shop_at", "shop_id", "at"),)
    at: Mapped[str] = mapped_column(default=now)
    read: Mapped[int]
    inserted: Mapped[int]
    duplicates: Mapped[int]
    filtered: Mapped[int]
    created: Mapped[int]
    items: Mapped[list] = mapped_column(JSON, deferred=True)


class Draft(TenantRecord, Base):
    """待审工作副本，revision 保护并发写，published_version 唯一决定对外可见性。"""

    __tablename__ = "staging_conversations"
    __table_args__ = (
        UniqueConstraint("shop_id", "source", "external_id", "source_version"),
        Index("ix_draft_shop_status", "shop_id", "status", "updated_at"),
        Index("ix_draft_shop_product", "shop_id", "product_id", "published_version"),
    )
    source: Mapped[str]
    external_id: Mapped[str]
    source_version: Mapped[str]
    payload_digest: Mapped[str]
    product_id: Mapped[str]
    status: Mapped[str] = mapped_column(default="pending")
    revision: Mapped[int] = mapped_column(default=1)
    version: Mapped[int] = mapped_column(default=0)
    published_version: Mapped[int | None]
    question: Mapped[str]
    answer: Mapped[str]
    category: Mapped[str]
    quality: Mapped[int]
    flags: Mapped[list] = mapped_column(JSON)
    messages: Mapped[list] = mapped_column(JSON)
    raw_ids: Mapped[list] = mapped_column(JSON)
    reviewer: Mapped[str | None]
    reason: Mapped[str] = mapped_column(default="")
    updated_at: Mapped[str] = mapped_column(default=now)
    index_status: Mapped[str] = mapped_column(default="none")
    index_error: Mapped[str] = mapped_column(default="")
    published_at: Mapped[str | None]
    lease_until: Mapped[float] = mapped_column(default=0.0)


class Review(TenantRecord, Base):
    """不可覆盖的审核流水，记录每个版本的动作、责任人和脱敏理由。"""

    __tablename__ = "conversation_reviews"
    __table_args__ = (UniqueConstraint("shop_id", "draft_id", "revision"),)
    draft_id: Mapped[str]
    revision: Mapped[int]
    version: Mapped[int]
    action: Mapped[str]
    actor: Mapped[str]
    at: Mapped[str] = mapped_column(default=now)
    reason: Mapped[str]


class Article(TenantRecord, Base):
    """固定一次审核的洁净话术、问答、置信度、来源与审核人，供检索和导出共用。"""

    __tablename__ = "knowledge_articles"
    __table_args__ = (UniqueConstraint("shop_id", "draft_id", "version"),)
    draft_id: Mapped[str]
    version: Mapped[int]
    question: Mapped[str]
    recommended_reply: Mapped[str]
    scene: Mapped[str]
    confidence: Mapped[float]
    script: Mapped[list] = mapped_column(JSON)
    reviewer: Mapped[str]
    published_at: Mapped[str]
    source: Mapped[str]
    source_version: Mapped[str]
    conversation_id: Mapped[str]


class Chunk(TenantRecord, Base):
    """关联单一审核版的检索块，严格区分不同模型及维度的向量空间。"""

    __tablename__ = "knowledge_chunks"
    __table_args__ = (UniqueConstraint("shop_id", "article_id", "position"),)
    article_id: Mapped[str]
    position: Mapped[int]
    text: Mapped[str]
    model: Mapped[str]
    dimension: Mapped[int]
    metric: Mapped[str]
    vector: Mapped[list] = mapped_column(JSON)


class Preference(TenantRecord, Base):
    """对一个批准版本记录同问题的对照回答及显式标注来源。"""

    __tablename__ = "conversation_preferences"
    __table_args__ = (UniqueConstraint("shop_id", "article_id"),)
    article_id: Mapped[str]
    rejected: Mapped[str]
    annotation: Mapped[str]
    actor: Mapped[str]
    at: Mapped[str] = mapped_column(default=now)


class Manifest(TenantRecord, Base):
    """按交付批次固定店铺、文件摘要和样本清单，支持下线影响追踪。"""

    __tablename__ = "conversation_exports"
    __table_args__ = (Index("ix_export_shop_at", "shop_id", "at"),)
    at: Mapped[str] = mapped_column(default=now)
    format: Mapped[str]
    digest: Mapped[str]
    samples: Mapped[list] = mapped_column(JSON)


class Extraction(TenantRecord, Base):
    """保存一次已审文章的提炼候选及其租约、复核人和新发布版本，独立于可对外读取的知识。"""

    __tablename__ = "knowledge_extractions"
    __table_args__ = (
        UniqueConstraint("shop_id", "draft_id", "base_revision"),
        UniqueConstraint("shop_id", "draft_id", "accepted_version"),
    )
    draft_id: Mapped[str]
    base_article_id: Mapped[str]
    base_revision: Mapped[int]
    base_version: Mapped[int]
    status: Mapped[str]
    attempt: Mapped[int]
    lease_until: Mapped[float]
    mode: Mapped[str]
    model: Mapped[str] = mapped_column(default="")
    scene: Mapped[str] = mapped_column(default="")
    customer_script: Mapped[str] = mapped_column(default="")
    recommended_reply: Mapped[str] = mapped_column(default="")
    confidence: Mapped[float | None]
    evidence: Mapped[list] = mapped_column(JSON, default=list)
    error: Mapped[str] = mapped_column(default="")
    requested_by: Mapped[str]
    reviewer: Mapped[str | None]
    reason: Mapped[str] = mapped_column(default="")
    accepted_version: Mapped[int | None]
    published_version: Mapped[int | None]
    created_at: Mapped[str] = mapped_column(default=now)
    updated_at: Mapped[str] = mapped_column(default=now)


class SearchSpace(TenantRecord, Base):
    """每店一行，控制当前检索空间、分批重建目标、竞争租约和失败恢复。"""

    __tablename__ = "knowledge_search_spaces"
    __table_args__ = (UniqueConstraint("shop_id"),)
    revision: Mapped[int] = mapped_column(default=0)
    active_mode: Mapped[str | None]
    target_mode: Mapped[str | None]
    lease_until: Mapped[float] = mapped_column(default=0.0)
    error: Mapped[str] = mapped_column(default="")
    updated_at: Mapped[str] = mapped_column(default=now)


class ChunkVector(TenantRecord, Base):
    """保存已发布片段在其他兼容空间的向量，重建失败不覆盖当前生产向量。"""

    __tablename__ = "knowledge_chunk_vectors"
    __table_args__ = (UniqueConstraint("shop_id", "chunk_id", "model", "dimension", "metric"),)
    chunk_id: Mapped[str]
    model: Mapped[str]
    dimension: Mapped[int]
    metric: Mapped[str]
    vector: Mapped[list] = mapped_column(JSON)
    created_at: Mapped[str] = mapped_column(default=now)
