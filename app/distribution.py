"""统一发布快照的六种分发序列化与撤回影响查询。"""
import csv
import hashlib
import io
import json
import os
import re
from typing import Literal

from fastapi import HTTPException, Response
from sqlalchemy import and_, select
from sqlalchemy.orm import Session, load_only

from .cleaning import clean, safe, training_text
from .conversation_store import Article, Chunk, Draft, Manifest, Preference
from .core import Actor, audit
from .knowledge import published

Format = Literal["sharegpt", "alpaca", "openai", "rag", "dpo", "exam"]
COLUMNS = ["id", "article_id", "chunk_id", "shop_id", "version", "source", "source_version", "conversation_id", "product_id",
           "question", "text", "scene", "confidence"]


def valid_value(value: str) -> bool:
    """检查 str 文本是否允许原样交付，返回 bool，规则异常向上传递。"""
    return bool(value and safe(value) == value and not clean(value).flags)


def export_row(kind: Format, draft: Draft, article: Article, preference: Preference | None) -> dict | None:
    """按格式字符串、Draft、Article 和可选 Preference 生成单条 dict，不安全的样本返回 None，无业务异常。"""
    question, answer = article.question, article.recommended_reply
    script = article.script[-16:]
    # 交付不依赖清洗和审核曾经成功。旧数据或遭到污染的多轮样本按整条隔离，不能拼接错位问答。
    if (not all(valid_value(x) for x in (question, answer, article.scene))
            or not script or len(script) % 2 or script[-2]["content"] != question or script[-1]["content"] != answer
            or any(turn["role"] != ("assistant" if index % 2 else "user") or not valid_value(turn["content"])
                   for index, turn in enumerate(script))):
        return None
    meta = dict(id=draft.id, version=article.version, source=article.source, source_version=article.source_version,
                conversation_id=article.conversation_id, product_id=draft.product_id)
    turns = [{"role": m["role"], "content": m["content"]} for m in script]
    if kind in {"sharegpt", "alpaca", "openai", "dpo"}:
        # 所有训练格式按完全相同的轮次清理，避免同一版本的偏好对与 SFT 样本错题。
        cleaned = []
        for index in range(0, len(turns), 2):
            question = training_text(turns[index]["content"], "user")
            answer = training_text(turns[index + 1]["content"], "assistant")
            if not question or not answer:
                if index == len(turns) - 2:
                    return None
                continue
            cleaned.extend([{"role": "user", "content": question}, {"role": "assistant", "content": answer}])
        turns = cleaned
    if kind == "sharegpt":
        return dict(meta, conversations=[{"from": "human" if t["role"] == "user" else "gpt", "value": t["content"]}
                                         for t in turns])
    if kind == "alpaca":
        history = [[t["content"], turns[i + 1]["content"]] for i, t in enumerate(turns[:-2]) if i % 2 == 0]
        return dict(meta, instruction=question, output=answer, history=history)
    if kind == "openai":
        # 兼容严格 JSONL 上传端，来源与行号保存在同事务的导出清单中。
        return {"messages": turns}
    if kind == "rag":
        return dict(meta, question=question, text=answer, scene=article.scene, confidence=article.confidence)
    if kind == "dpo":
        if (not preference or preference.annotation not in {"human", "demo"}
                or not valid_value(preference.rejected) or preference.rejected.casefold() == answer.casefold()):
            return None
        alternative = training_text(preference.rejected, "assistant")
        if not alternative or re.sub(r"[\W_]", "", alternative.casefold()) == re.sub(r"[\W_]", "", answer.casefold()):
            return None
        return dict(meta, prompt=question, chosen=answer, rejected=alternative,
                    annotation=preference.annotation, annotator=preference.actor)
    return dict(meta, question=question, reference_answer=answer, scene=article.scene,
                confidence=article.confidence, article_id=article.id)


def serialize(kind: Format, rows: list[dict]) -> tuple[bytes, str, str]:
    """将格式字符串和样本 dict 列表编码为文件字节、MIME、扩展名，非法字段抛 ValueError 或 TypeError。"""
    if kind == "rag":
        buffer = io.StringIO(newline="")
        writer = csv.DictWriter(buffer, fieldnames=COLUMNS)
        writer.writeheader()
        for row in rows:
            # 表格客户端会把这些前缀解释为公式，即便 CSV 已用双引号包围。
            writer.writerow({k: ("'" + v if isinstance(v, str) and v.lstrip().startswith(("=", "+", "-", "@"))
                                 else v) for k, v in row.items()})
        return buffer.getvalue().encode(), "text/csv", "csv"
    if kind == "openai":
        data = "".join(json.dumps(row, ensure_ascii=False, allow_nan=False) + "\n" for row in rows)
        return data.encode(), "application/x-ndjson", "jsonl"
    return json.dumps(rows, ensure_ascii=False, allow_nan=False).encode(), "application/json", "json"


def download(session: Session, me: Actor, kind: Format, product_id: str | None) -> Response:
    """按 Session、Actor、格式字符串与可选商品 str 导出并写清单，返回 Response，超限抛 HTTPException。"""
    if session.get_bind().dialect.name == "sqlite":
        # 文件和清单由一次有序事务决定，SQLite 的延迟事务需显式获取写资格。
        session.connection().exec_driver_sql("BEGIN IMMEDIATE")
    stmt = published(me.shop_id).options(load_only(Draft.id, Draft.product_id)).add_columns(Preference).outerjoin(Preference, and_(
        Preference.shop_id == Article.shop_id, Preference.article_id == Article.id))
    if product_id:
        stmt = stmt.where(Draft.product_id == product_id)
    # 题源跟随文章首块。RAG 逐块导出，保留片段引用，不将长文章伪装成一个检索块。
    stmt = stmt.add_columns(Chunk.id, Chunk.text).join(Chunk, and_(
        Chunk.article_id == Article.id, Chunk.shop_id == Article.shop_id))
    if kind != "rag":
        stmt = stmt.where(Chunk.position == 0)
    if session.get_bind().dialect.name == "postgresql":
        stmt = stmt.with_for_update(read=True, of=Draft)
    # 同一只读快照确定全部行及行号，设置同步上限防止无界文件拖垮进程。
    rows, samples = [], []
    excluded = size = 0
    stmt = stmt.order_by(Draft.id, Chunk.position).limit(5001).execution_options(yield_per=100)
    for index, (draft, article, preference, chunk_id, chunk_text) in enumerate(session.execute(stmt)):
        if index >= 5000:
            raise HTTPException(413, "单次最多导出 5000 行，请按商品缩小范围")
        # 拒绝整批而非静默少发一部分，避免两份训练导出错配。旧的种子还可能仅有演示标注。
        if os.getenv("ATLAS_ENV") == "production" and kind in {"sharegpt", "alpaca", "openai", "dpo"} and (
                (article.source == "SQLite" and article.source_version == "demo-v1") or
                (preference and preference.annotation == "demo")):
            raise HTTPException(409, "当前商品包含演示样本，请先撤回后再导出训练数据")
        row = export_row(kind, draft, article, preference)
        if (row is None or not valid_value(article.source) or not valid_value(article.source_version)
                or not valid_value(draft.product_id)):
            excluded += 1
            continue
        if kind in {"rag", "exam"}:
            row.update(shop_id=me.shop_id, article_id=article.id, chunk_id=chunk_id)
        if kind == "rag":
            # 必须是经过复核的完整文章的片段，拒绝损坏、空白或被单独污染的索引块。
            if not chunk_text.strip() or chunk_text not in article.recommended_reply or clean(chunk_text).flags:
                excluded += 1
                continue
            row["text"] = chunk_text
        size += len(json.dumps(row, ensure_ascii=False).encode())
        if size > 16 * 1024 * 1024:
            raise HTTPException(413, "同步导出超过 16 MiB，请按商品分批")
        rows.append(row)
        samples.append(dict(id=draft.id, version=article.version, source=article.source,
                            article_id=article.id, chunk_id=chunk_id, row=len(rows)))
    data, mime, extension = serialize(kind, rows)
    manifest = Manifest(shop_id=me.shop_id, format=kind, samples=samples, digest=hashlib.sha256(data).hexdigest())
    session.add(manifest)
    session.flush()
    audit(session, me, "conversation.export", manifest.id, {"format": kind, "count": len(rows), "skipped": excluded})
    session.commit()
    return Response(data, media_type=mime, headers={"X-Export-Id": manifest.id, "X-Export-Skipped": str(excluded),
                    "Content-Disposition": f'attachment; filename="{kind}-{manifest.id}.{extension}"'})


def manifests(session: Session, shop_id: str, limit: int, offset: int, formats: set[str] | None = None) -> dict:
    """以 Session、店铺 str、分页整数 limit、offset 及可选格式集合 formats 返回带影响标记的清单 dict，数据库错误透传。"""
    stmt = select(Manifest).where(Manifest.shop_id == shop_id)
    if formats is not None:
        stmt = stmt.where(Manifest.format.in_(formats))
    batches = list(session.scalars(stmt.order_by(Manifest.at.desc()).offset(offset).limit(limit)))
    ids = sorted({sample["id"] for batch in batches for sample in batch.samples})
    active = {}
    # 分页后再按有限集合批查，避免每行一次 SQL，并兼容 SQLite 绑定变量上限。
    for index in range(0, len(ids), 500):
        stmt = select(Draft.id, Draft.published_version).where(
            Draft.shop_id == shop_id, Draft.id.in_(ids[index:index + 500]))
        active.update(dict(session.execute(stmt).all()))
    items = []
    for batch in batches:
        samples = [dict(sample, active=active.get(sample["id"]) == sample["version"]) for sample in batch.samples]
        items.append(dict(id=batch.id, at=batch.at, format=batch.format, count=len(samples), digest=batch.digest,
                          affected=sum(not s["active"] for s in samples), samples=samples))
    return {"items": items}
