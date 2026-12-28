"""索引的确定性适配器契约、失败恢复、空间隔离和任务竞争。"""
import json
import secrets
import time
from concurrent.futures import ThreadPoolExecutor
from threading import Event

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.conversation_store import Article, Chunk, Draft
from app.knowledge import Encoder, EmbeddingError, encoder


@pytest.fixture(autouse=True)
def offline_index(monkeypatch: pytest.MonkeyPatch) -> None:
    """用环境夹具强制本地索引，远端契约用例自行注入虚构配置，无返回，无业务异常。"""
    monkeypatch.setenv("ATLAS_EMBEDDING_MODE", "local")
    monkeypatch.delenv("DASHSCOPE_API_KEY", raising=False)
    monkeypatch.delenv("ATLAS_EMBEDDING_URL", raising=False)


def configure(monkeypatch: pytest.MonkeyPatch) -> str:
    """给 monkeypatch 环境夹具写入虚构网关配置，返回随机合成令牌 str，随机源错误抛 OSError。"""
    token = secrets.token_urlsafe()
    monkeypatch.setenv("ATLAS_EMBEDDING_MODE", "dashscope")
    monkeypatch.setenv("ATLAS_EMBEDDING_URL", "https://vector.invalid/compatible-mode/v1/embeddings")
    monkeypatch.setenv("DASHSCOPE_API_KEY", token)
    return token


def test_embedding_contract(monkeypatch: pytest.MonkeyPatch) -> None:
    """在 monkeypatch 注入的 HTTP 传输层核实百炼请求、超时与乱序响应，无返回，失败抛 AssertionError。"""
    token = configure(monkeypatch)

    def transport(client: httpx.Client, request: httpx.Request) -> httpx.Response:
        """接收 HTTP 客户端和 Request，验证请求并返回乱序 Response，偏差抛 AssertionError。"""
        assert request.method == "POST" and request.url.host == "vector.invalid"
        assert request.headers["authorization"] == "Bearer " + token
        assert request.extensions["timeout"]["connect"] == 3 and request.extensions["timeout"]["read"] == 8
        assert not client.follow_redirects and not client.trust_env
        assert json.loads(request.content) == {"model": "text-embedding-v3", "input": ["指南", "流程"],
                                               "encoding_format": "float", "dimensions": 1024}
        return httpx.Response(200, json={"model": "text-embedding-v3", "data": [
            {"index": 1, "embedding": [0, 3] + [0] * 1022}, {"index": 0, "embedding": [2] + [0] * 1023}]})

    monkeypatch.setattr(httpx.Client, "_send_single_request", transport)
    first, second = encoder().encode(["指南", "流程"])
    assert first[:2] == [1.0, 0] and second[:2] == [0, 1.0]


@pytest.mark.parametrize("failure", ["timeout", "quota", "length", "zero", "missing", "model", "number", "shape"])
def test_provider_failures(failure: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """根据 failure 故障名字符串及 monkeypatch 模拟非法响应，保证异常无供应商正文，无返回，失败抛 AssertionError。"""
    token = configure(monkeypatch)

    def remote(client: httpx.Client, request: httpx.Request) -> httpx.Response:
        """按故障类型向 HTTP 客户端和 Request 返回错误 Response，超时时抛 ReadTimeout。"""
        if failure == "timeout":
            raise httpx.ReadTimeout(token, request=request)
        if failure == "quota":
            return httpx.Response(429, text=token)
        if failure == "shape":
            return httpx.Response(200, json=[token])
        vector = [1] * 1024
        if failure == "length":
            vector.pop()
        if failure == "number":
            vector[0] = "1"
        if failure == "zero":
            vector = [0] * 1024
        return httpx.Response(200, json={"model": "other" if failure == "model" else "text-embedding-v3",
                                        "data": [{"index": int(failure == "missing"), "embedding": vector}]})

    monkeypatch.setattr(httpx.Client, "_send_single_request", remote)
    with pytest.raises(EmbeddingError) as error:
        encoder().encode(["批准样本"])
    assert token not in str(error.value)


def initial(client: TestClient) -> str:
    """由 TestClient 提交首版资料并返回 str 工作稿路径，接口错误抛 HTTPStatusError。"""
    result = client.post("/api/ingest", json={"source": "P08", "external_id": "item456",
                         "question": "有几份指南？", "text": "共有两份指南。"}).raise_for_status()
    return "/api/conversations/" + result.json()["id"]


def test_index_outage_and_recovery(client: TestClient, session: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    """用 TestClient、Session 和环境夹具切换适配器，检查失败时仍服务旧版、重试后原子切换，无返回，失败抛 AssertionError。"""
    path = initial(client)
    live = client.post(path + "/review", json={"action": "approve", "revision": 1}).json()
    assert live["published_version"] == 1
    draft = client.put(path, json={"question": "有几份指南？", "answer": "新版本有三份指南。",
                                   "revision": live["revision"]}).json()
    monkeypatch.setenv("ATLAS_EMBEDDING_MODE", "dashscope")
    monkeypatch.delenv("ATLAS_EMBEDDING_URL", raising=False)
    failed = client.post(path + "/review", json={"action": "approve", "revision": draft["revision"]}).json()
    assert failed["index_status"] == "failed" and failed["index_error"] and failed["published_version"] == 1
    assert failed["version"] == 2
    assert "两份" in client.get("/api/knowledge/search").json()["items"][0]["text"]
    assert client.get("/api/knowledge/search?q=指南").status_code == 503
    assert "两份" in client.get("/api/exports/openai").text
    monkeypatch.setenv("ATLAS_EMBEDDING_MODE", "local")
    retry = {"action": "retry", "revision": failed["revision"]}
    restored = client.post(path + "/review", json=retry).raise_for_status().json()
    assert restored["index_status"] == "ready" and restored["published_version"] == restored["version"] == 2
    assert client.post(path + "/review", json=retry).status_code == 409
    assert client.post(path + "/review", json=dict(retry, revision=restored["revision"])).status_code == 409
    hits = client.get("/api/knowledge/search?q=指南").json()["items"]
    assert len(hits) == 1 and hits[0]["version"] == 2 and "三份" in hits[0]["text"]
    assert "两份" not in client.get("/api/exports/sharegpt").text
    assert len(session.scalars(select(Article)).all()) == len(session.scalars(select(Chunk)).all()) == 2
    # 模拟版本迁移时留下的不同空间，不能把它混进当前空间排序。
    session.execute(update(Chunk).where(Chunk.id == hits[0]["chunk_id"]).values(model="deprecated"))
    session.commit()
    assert client.get("/api/knowledge/search?q=指南").json()["items"] == []


def test_stale_worker_cannot_resurrect(client: TestClient, reviewer_client: TestClient,
                                       monkeypatch: pytest.MonkeyPatch, session: Session) -> None:
    """用两 TestClient、环境夹具及 Session 在编码期间发起撤销，验证旧任务失去写权限，无返回，失败抛 AssertionError。"""
    path = initial(client)
    entered, release = Event(), Event()
    original = Encoder.encode

    def blocked(adapter: Encoder, texts: list[str]) -> list[list[float]]:
        """把 Encoder 对字符串列表的编码暂停至撤销完成，返回向量列表，阻塞超时抛 AssertionError。"""
        entered.set()
        assert release.wait(10)
        return original(adapter, texts)

    monkeypatch.setattr(Encoder, "encode", blocked)
    with ThreadPoolExecutor(1) as pool:
        task = pool.submit(client.post, path + "/review", json={"revision": 1, "action": "approve"})
        try:
            assert entered.wait(10)
            pending = reviewer_client.get(path).json()
            assert pending["index_status"] == "pending" and not pending["published_version"]
            assert reviewer_client.post(path + "/review", json={
                "revision": pending["revision"], "action": "retry"}).status_code == 409
            reviewer_client.post(path + "/review", json={
                "revision": pending["revision"], "action": "revoke", "reason": "说明有误"}).raise_for_status()
        finally:
            release.set()
        assert task.result(timeout=10).status_code == 409
    assert client.get(path).json()["status"] == "revoked"
    assert not session.scalar(select(Article.id)) and not session.scalar(select(Chunk.id))


def test_expired_lease_and_multiple_chunks(client: TestClient, session: Session) -> None:
    """通过 TestClient 和 Session 模拟中断并接管过期任务，校验长文切块及检索，无返回，失败抛 AssertionError。"""
    path = initial(client)
    identifier = path.rsplit("/", 1)[1]
    long_answer = "资料支持离线阅读。" * 65 + "激活之后打开订单。"
    edited = client.put(path, json={"revision": 1, "question": "资料如何使用？", "answer": long_answer}).json()
    session.execute(update(Draft).where(Draft.id == identifier).values(
        status="approved", version=1, reviewer="reviewer-a", index_status="pending", lease_until=time.time() - 1))
    session.commit()
    live = client.post(path + "/review", json={"revision": edited["revision"], "action": "retry"}).json()
    assert live["index_status"] == "ready" and live["published_version"] == 1
    chunks = session.scalars(select(Chunk).order_by(Chunk.position)).all()
    assert len(chunks) == 2 and "".join(row.text for row in chunks) == long_answer
    result = client.get("/api/knowledge/search?q=激活").json()["items"]
    assert len(result) == 1 and result[0]["chunk_id"] == chunks[1].id and result[0]["text"] == long_answer
