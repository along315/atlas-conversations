"""在版本一致的空间内建立文章和检索索引，离线与百炼适配器共用发布边界。"""
import hashlib
import math
import os
import re
from collections import Counter
from dataclasses import dataclass
from operator import itemgetter
from urllib.parse import urlsplit

import httpx
from fastapi import HTTPException
from sqlalchemy import Select, and_, or_, select
from sqlalchemy.orm import Session, defer, load_only

from .cleaning import clean, safe
from .conversation_store import Article, Chunk, ChunkVector, Draft, Extraction, SearchSpace, now, uid


class EmbeddingError(Exception):
    """向调用者传递可重试的索引错误，只允许传递已裁剪的诊断。"""


def grams(text: str) -> Counter:
    """把 str 文本按中英文词汇和相邻汉字编码为 Counter 词频，无业务异常。"""
    tokens = re.findall(r"[\u3400-\u9fff]+|[a-z0-9]+", text.lower())
    counts = Counter()
    for token in tokens:
        if token.isascii() or len(token) <= 1:
            counts[token] += 1
        else:
            counts.update(token[i:i + 2] for i in range(len(token) - 1))
    return counts


def unit(vector: list[float]) -> list[float]:
    """归一化 float 列表为单位向量列表，遇非有限数、全零或异常类型抛 EmbeddingError。"""
    if not vector or any(type(x) not in (int, float) or not -1e20 < x < 1e20 for x in vector):
        raise EmbeddingError("向量包含非法分量")
    length = math.hypot(*vector)
    if not length:
        raise EmbeddingError("向量长度为零")
    return [value / length for value in vector]


@dataclass(frozen=True)
class Encoder:
    """封装固定向量空间，外部密钥只在发送时读取，不进入日志、模型元数据及返回值。"""

    mode: str
    model: str
    dimension: int

    def encode(self, texts: list[str]) -> list[list[float]]:
        """将 texts 字符串列表编码为同序浮点向量列表，配置、网络或响应不合法抛 EmbeddingError。"""
        if self.mode == "local":
            vectors = []
            for text in texts:
                values = [0.0] * self.dimension
                for word, count in (grams(text) or {text: 1}).items():
                    index = int.from_bytes(hashlib.blake2b(word.encode(), digest_size=4).digest(), "big")
                    values[index % self.dimension] += math.sqrt(count)
                vectors.append(unit(values))
            return vectors
        if self.mode == "ollama":
            return self.ollama(texts)
        if self.mode != "dashscope":
            raise EmbeddingError("嵌入模式配置无效")
        endpoint = os.getenv("ATLAS_EMBEDDING_URL", "")
        token = os.getenv("DASHSCOPE_API_KEY", "")
        try:
            parts = urlsplit(endpoint)
            if (not token or parts.scheme != "https" or not parts.hostname or parts.username
                    or parts.fragment or parts.query or not parts.path.endswith("/embeddings")):
                raise EmbeddingError("请配置 HTTPS 嵌入地址及服务凭据")
            # 禁止跟随重定向和继承代理，确保服务密钥只交付给部署侧指定的固定端点。
            with httpx.Client(timeout=httpx.Timeout(8, connect=3), trust_env=False,
                              follow_redirects=False) as client:
                response = client.post(endpoint, headers={"Authorization": "Bearer " + token},
                                       json={"model": self.model, "input": texts, "dimensions": self.dimension,
                                             "encoding_format": "float"})
            if response.status_code != 200:
                raise EmbeddingError(f"嵌入服务返回 HTTP {response.status_code}")
            payload = response.json()
            if payload.get("model", self.model) != self.model:
                raise EmbeddingError("嵌入模型不匹配")
            data = sorted(payload["data"], key=itemgetter("index"))
            if (any(type(item["index"]) is not int for item in data)
                    or [item["index"] for item in data] != list(range(len(texts)))):
                raise EmbeddingError("嵌入服务返回的序号不完整")
            if any(not isinstance(item["embedding"], list) or len(item["embedding"]) != self.dimension
                   for item in data):
                raise EmbeddingError("嵌入向量维度与索引空间不匹配")
            return [unit(item["embedding"]) for item in data]
        except httpx.TimeoutException:
            raise EmbeddingError("嵌入请求超时，请稍后重试") from None
        except (httpx.HTTPError, httpx.InvalidURL, ValueError, TypeError, KeyError, AttributeError, OverflowError):
            raise EmbeddingError("嵌入连接或响应格式异常") from None


    def ollama(self, texts: list[str]) -> list[list[float]]:
        """向部署指定的本地服务批量提交字符串列表，返回同序单位向量列表，超时、配置和协议错误抛 EmbeddingError。"""
        root = os.getenv("ATLAS_OLLAMA_EMBEDDING_HOST") or os.getenv("OLLAMA_HOST", "http://127.0.0.1:11434")
        root = root.rstrip("/")
        try:
            parts = urlsplit(root)
            if (parts.scheme != "http" or parts.hostname not in {"localhost", "127.0.0.1", "::1", "ollama"}
                    or parts.username is not None or parts.path or parts.query or parts.fragment or not parts.port):
                raise EmbeddingError("本地嵌入服务仅可使用明确端口的回环或独立容器地址")
            # 禁止自动截断，避免索引实际编码的内容与审核记录不一致。
            with httpx.Client(timeout=httpx.Timeout(90, connect=4), trust_env=False, follow_redirects=False) as client:
                response = client.post(root + "/api/embed", json={"model": self.model, "input": texts, "truncate": False})
            if response.status_code != 200:
                raise EmbeddingError(f"本地向量服务返回 HTTP {response.status_code}")
            payload = response.json()
            vectors = payload["embeddings"]
            if (payload.get("model") != self.model or not isinstance(vectors, list) or len(vectors) != len(texts)
                    or any(not isinstance(v, list) or len(v) != self.dimension for v in vectors)):
                raise EmbeddingError("本地向量返回的模型、数量或维度不一致")
            return [unit(v) for v in vectors]
        except httpx.TimeoutException:
            raise EmbeddingError("本地向量服务请求超时") from None
        except (httpx.HTTPError, httpx.InvalidURL, ValueError, TypeError, KeyError, AttributeError, OverflowError):
            raise EmbeddingError("本地向量服务连接或格式异常") from None


def encoder(mode: str | None = None) -> Encoder:
    """根据可选模式 str 或部署默认值选择 Encoder，返回适配器，配置错误在编码时报告。"""
    if mode is None:
        mode = os.getenv("ATLAS_EMBEDDING_MODE", "local")
    if mode == "ollama":
        return Encoder(mode, "bge-m3:latest", 1024)
    if mode == "local":
        return Encoder(mode, "local-zh-bigram-v1", 512)
    return Encoder(mode, "text-embedding-v3", 1024)


def active_encoder(session: Session, shop_id: str) -> Encoder:
    """按 Session 和店铺标识 str 取得已切换成功的 Encoder，无覆盖时沿用部署配置，数据库错误透传。"""
    mode = session.scalar(select(SearchSpace.active_mode).where(SearchSpace.shop_id == shop_id))
    return encoder(mode)


def vector_join(adapter: Encoder):
    """按 Encoder 构造当前片段附加向量的 SQLAlchemy 连接条件，返回布尔表达式，无业务异常。"""
    return and_(ChunkVector.shop_id == Chunk.shop_id, ChunkVector.chunk_id == Chunk.id,
                ChunkVector.model == adapter.model, ChunkVector.dimension == adapter.dimension,
                ChunkVector.metric == "cosine")


def native_space(adapter: Encoder):
    """按 Encoder 构造片段主向量的空间匹配条件，返回 SQLAlchemy 布尔表达式，无业务异常。"""
    return and_(Chunk.model == adapter.model, Chunk.dimension == adapter.dimension, Chunk.metric == "cosine")


def vetted_script(draft: Draft) -> list[dict]:
    """从 Draft 中选取最近完整轮次并重扫敏感信息，返回问答列表，正文无效时抛 HTTPException。"""
    if any(not safe(text) or clean(text).flags or safe(text) != text
           for text in (draft.question, draft.answer, draft.category)):
        raise HTTPException(422, "请先移除敏感内容、占位或风险指令，并补齐有效问答与场景")
    script = []
    for left, right in zip(draft.messages, draft.messages[1:]):
        if left["role"] != "user" or right["role"] != "assistant":
            continue
        q, a = left["content"], right["content"]
        if not safe(q) or not safe(a) or any(clean(t).flags or safe(t) != t for t in (q, a)):
            continue
        script.extend([{"role": "user", "content": q}, {"role": "assistant", "content": a}])
    # 编辑后的最终问答与按钮所确认的展示保持一致，只保留完整的历史轮次。
    if script and script[-2]["content"] == draft.question and script[-1]["content"] == draft.answer:
        script = script[:-2]
    script.extend([{"role": "user", "content": safe(draft.question)},
                   {"role": "assistant", "content": safe(draft.answer)}])
    return script[-16:]


def build_index(draft: Draft, reviewer: str, adapter: Encoder) -> tuple[Article, list[Chunk]]:
    """按 Draft、审核人 str、Encoder 构造文章和块列表，内容无效抛 HTTPException，嵌入失败抛 EmbeddingError。"""
    script = vetted_script(draft)
    question, answer = script[-2]["content"], script[-1]["content"]
    # 分块不截断文章全文，单次最多十块，避免超出远程批量限制。
    texts = [answer[i:i + 512] for i in range(0, len(answer), 512)]
    if len(texts) > 10 or len(question) > 4000:
        raise HTTPException(422, "问答过长，请拆分为独立知识后发布")
    vectors = adapter.encode([question + "\n" + part for part in texts])
    article = Article(id=uid(), shop_id=draft.shop_id, draft_id=draft.id, version=draft.version,
                      question=question, recommended_reply=answer, scene=safe(draft.category), script=script,
                      confidence=round(draft.quality / 100, 2), reviewer=reviewer, published_at=now(),
                      source=draft.source, source_version=draft.source_version,
                      conversation_id=(draft.external_id.split("-")[0] if draft.source == "SQLite" else draft.id))
    chunks = [Chunk(id=uid(), shop_id=draft.shop_id, article_id=article.id, position=i, text=text,
                    model=adapter.model, dimension=adapter.dimension, metric="cosine", vector=vector)
              for i, (text, vector) in enumerate(zip(texts, vectors, strict=True))]
    return article, chunks


def published(shop_id: str) -> Select:
    """构造 shop_id 字符串对应发布快照的 SQLAlchemy Select，返回联表语句，无业务异常。"""
    # 当前指针和快照同一条 SQL 读取，避免先查 ID 再查快照时穿越撤回或替换的时间窗口。
    return select(Draft, Article).join(Article, and_(
        Article.shop_id == Draft.shop_id, Article.draft_id == Draft.id,
        Article.version == Draft.published_version)).where(Draft.shop_id == shop_id)


def search(session: Session, shop_id: str, query: str, product: str | None, scene: str | None,
           threshold: float, limit: int, offset: int, identifier: str | None = None) -> dict:
    """按 Session、店铺/查询/商品/场景字符串、置信度浮点、分页整数及可选 ID 检索，返回 dict，编码失败抛 HTTPException。"""
    adapter = active_encoder(session, shop_id)
    # 先结束配置读取事务，远端编码不能长期占用数据库连接。
    session.commit()
    term = safe(query)
    if query.strip() and not term:
        return {"items": [], "mode": adapter.mode, "total": 0}
    try:
        vector = adapter.encode([term])[0] if term else None
    except EmbeddingError as error:
        raise HTTPException(503, str(error)) from None
    stmt = published(shop_id).options(load_only(Draft.id, Draft.product_id), defer(Article.script))
    stmt = stmt.add_columns(Chunk).join(Chunk, and_(
        Chunk.shop_id == Article.shop_id, Chunk.article_id == Article.id)).where(Article.confidence >= threshold)
    stmt = stmt.add_columns(Extraction.id).outerjoin(Extraction, and_(
        Extraction.shop_id == Draft.shop_id, Extraction.draft_id == Draft.id,
        Extraction.accepted_version == Article.version, Extraction.published_version == Article.version,
        Extraction.status == "accepted"))
    if product:
        stmt = stmt.where(Draft.product_id == product)
    if scene:
        stmt = stmt.where(Article.scene == scene)
    if identifier:
        stmt = stmt.where(Draft.id == identifier)
    stmt = stmt.outerjoin(ChunkVector, vector_join(adapter))
    if term:
        stmt = stmt.where(or_(native_space(adapter), ChunkVector.id.is_not(None))).add_columns(ChunkVector.vector)
    else:
        stmt = stmt.where(Chunk.position == 0).options(defer(Chunk.vector)).add_columns(ChunkVector.id)
    matches = {}
    keywords = set(grams(term))
    for draft, article, chunk, extraction_id, alternate in session.execute(stmt.execution_options(yield_per=128)):
        relevance = 1.0
        if vector:
            body = article.question + "\n" + chunk.text
            tokens = set(grams(body))
            overlap = keywords.intersection(tokens)
            exact = term.casefold() in body.casefold()
            # 本地哈希会碰撞，必须还有真实词面证据。远程语义模式允许高相似度补召回。
            values = alternate if alternate is not None else chunk.vector
            if len(values) != adapter.dimension:
                continue
            cosine = sum(a * b for a, b in zip(vector, values, strict=True))
            if not exact and not overlap and (adapter.mode == "local" or cosine < 0.55):
                continue
            relevance = min(1.0, 0.55 * max(0, cosine) + 0.30 * len(overlap) / max(1, len(keywords))
                            + 0.15 * exact)
        if draft.id in matches and matches[draft.id]["score"] >= round(relevance, 6):
            continue
        reply = safe(article.recommended_reply)
        question = safe(article.question)
        if (not reply or not question or reply != article.recommended_reply or question != article.question
                or chunk.text not in reply or not safe(article.scene)):
            continue
        matches[draft.id] = dict(id=draft.id, article_id=article.id, chunk_id=chunk.id, version=article.version,
                                 shop_id=shop_id, status="approved", active=True, extraction_id=extraction_id,
                                 origin="llm_reviewed" if extraction_id else "manual",
                                 product_id=draft.product_id, text=reply, recommended_reply=reply,
                                 question=question, scene=safe(article.scene), confidence=article.confidence,
                                 source=article.source, source_version=article.source_version, reviewer=article.reviewer,
                                 published_at=article.published_at, score=round(relevance, 6),
                                 kind="article", title=question, chunk_text=safe(chunk.text),
                                 model=adapter.model if alternate is not None else chunk.model, metric=chunk.metric,
                                 dimension=adapter.dimension if alternate is not None else chunk.dimension)
    ordered = sorted(matches.values(), key=itemgetter("score", "published_at", "id"), reverse=True)
    return {"items": ordered[offset:offset + limit], "total": len(ordered), "mode": adapter.mode}
