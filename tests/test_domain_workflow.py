"""审核、回流、分发和知识追踪的接口级集成测试。"""
import csv
import hashlib
import io
import json
import secrets
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from sqlalchemy.orm import Session

from app.conversation_store import Article, Chunk, Draft, ImportBatch, RawChat
from app.domain import seed
from app.knowledge import vetted_script

Q = "服务包里有几份指南？"
A = "随包附两份指南。"


@pytest.fixture(autouse=True)
def offline_index(monkeypatch: pytest.MonkeyPatch) -> None:
    """用环境夹具强制本地索引，远端契约用例自行注入虚构配置，无返回，无业务异常。"""
    monkeypatch.setenv("ATLAS_EMBEDDING_MODE", "local")
    monkeypatch.delenv("DASHSCOPE_API_KEY", raising=False)
    monkeypatch.delenv("ATLAS_EMBEDDING_URL", raising=False)


def feedback(client: TestClient, source: str = "P06", version: int = 1, text: str = A) -> dict:
    """用 TestClient、来源字符串、版本整数和文本字符串创建反馈，返回接收 dict，失败抛 HTTPStatusError。"""
    return client.post("/api/ingest", json={"source": source, "version": version, "external_id": "qa-guide",
                       "question": Q, "text": text, "product_id": "TRAVEL-01"}).raise_for_status().json()


def publish(client: TestClient, identifier: str, revision: int = 1) -> dict:
    """使用 TestClient、稿件字符串及修订整数批准，返回结果 dict，失败抛 HTTPStatusError。"""
    return client.post(f"/api/conversations/{identifier}/review", json={
        "revision": revision, "action": "approve"}).raise_for_status().json()


def test_seed_lease_and_search(session: Session, client: TestClient, other_client: TestClient) -> None:
    """按 Session 和两店 TestClient 核对幂等样本、已发布问答、题源与索引一致，无返回，失败抛 AssertionError。"""
    for shop in ("shop-a", "shop-b", "shop-a"):
        seed(session, shop)
    session.commit()
    assert session.scalar(select(func.count()).select_from(ImportBatch)) == 2
    assert session.scalar(select(func.count()).select_from(RawChat)) == 70
    for http, quantity in ((client, "两份"), (other_client, "一份")):
        stats = http.get("/api/conversations").json()["counts"]
        assert stats["approved"] == 10 and stats["pending"] > 0 and stats["rejected"] == 1
        result = http.get("/api/knowledge/search", params={"q": "里面有几份指南？能看看图和讲解视频吗？今天多少钱？"})
        article = result.raise_for_status().json()["items"][0]
        assert quantity in article["text"] and article["version"] == 1
        assert article["reviewer"] and article["source"] == "SQLite" and article["confidence"] >= 0.75
        assert article["chunk_text"] == article["text"]
        assert article["dimension"] == 512 and article["metric"] == "cosine"
        assert http.get("/api/knowledge/" + article["id"]).json()["chunk_id"] == article["chunk_id"]
        assert http.get("/api/knowledge/search", params={"q": "指南", "scene": "售后支持"}).json()["total"] == 0
        assert http.get("/api/knowledge/search", params={"q": "指南", "min_confidence": 1}).json()["total"] == 0
        assert http.get("/api/knowledge/search", params={"q": "代办签证吗"}).json()["total"] == 0
        assert http.get("/api/knowledge/search", params={"product_id": "OTHER"}).json()["total"] == 0
        exam = http.get("/api/exports/exam").json()
        sample = next(item for item in exam if item["id"] == article["id"])
        assert sample["version"] == article["version"] and sample["article_id"] == article["article_id"]
        assert sample["scene"] == article["scene"] and sample["reference_answer"] == article["recommended_reply"]
    assert client.get("/api/knowledge/" + article["id"]).status_code == 404


@pytest.mark.parametrize("source", ["P06", "P08", "P09"])
def test_idempotent_ingest(source: str, client: TestClient, other_client: TestClient,
                           visitor_client: TestClient, reviewer_client: TestClient, operator_client: TestClient,
                           monkeypatch: pytest.MonkeyPatch) -> None:
    """以来源字符串、多角色 TestClient 和环境注入夹具验证回流重放、同版异文和越权，无返回，失败抛 AssertionError。"""
    token = secrets.token_urlsafe(32)
    monkeypatch.setenv("ATLAS_SERVICES_JSON", json.dumps([{"shop_id": "shop-a", "name": source, "token": token}]))
    client.headers["Authorization"] = "Bearer " + token
    first = feedback(client, source)
    assert not first["duplicate"] and first["status"] == "pending"
    assert feedback(client, source) == dict(first, duplicate=True)
    second = feedback(client, source, 2)
    assert second["id"] != first["id"] and not second["duplicate"]
    assert feedback(other_client, source)["id"] != first["id"]
    assert client.post("/api/ingest", json={"source": source, "external_id": "qa-guide", "text": "其他内容"}).status_code == 409
    assert client.post("/api/ingest", json={"source": source, "external_id": "x", "text": "说明", "shop_id": "shop-b"}).status_code == 422
    assert reviewer_client.get("/api/knowledge/search").json()["items"] == []
    assert reviewer_client.get("/api/exports/sharegpt").json() == []
    assert reviewer_client.get("/api/exports/exam").json() == []
    assert client.get("/api/exports/sharegpt").status_code == 403
    path = "/api/conversations/" + first["id"] + "/review"
    for low in (operator_client, visitor_client, client):
        assert low.post(path, json={"action": "approve", "revision": 1}).status_code == 403
    assert operator_client.get("/api/exports/rag").status_code == 403
    assert visitor_client.get("/api/conversations").status_code == 403
    assert visitor_client.get("/api/knowledge/search").status_code == 403
    assert reviewer_client.post(path, json={"action": "reject", "revision": 1}).status_code == 422
    rejected = reviewer_client.post(path, json={"action": "reject", "revision": 1, "reason": "证据不足"}).json()
    assert rejected["status"] == "rejected"
    assert feedback(client, source)["status"] == "rejected"
    assert not reviewer_client.get("/api/exports/exam").json()


def test_real_concurrent_writers(client: TestClient, reviewer_client: TestClient, session: Session) -> None:
    """让两个独立 TestClient 并行竞争同一修订，用 Session 核实仅一套快照，无返回，失败抛 AssertionError。"""
    identifier = feedback(client)["id"]
    path = "/api/conversations/" + identifier
    with ThreadPoolExecutor(2) as pool:
        requests = [pool.submit(http.post, path + "/review", json={"revision": 1, "action": "approve"})
                    for http in (client, reviewer_client)]
        responses = [f.result(timeout=10) for f in requests]
    assert sorted(r.status_code for r in responses) == [200, 409]
    current = client.get(path).json()
    assert current["published_version"] == 1 and current["revision"] == 3
    assert [step["action"] for step in current["history"]] == ["publish", "approve"]
    assert session.scalar(select(func.count()).select_from(Article)) == 1
    assert session.scalar(select(func.count()).select_from(Chunk)) == 1
    assert client.put(path, json={"revision": 1, "question": "旧问题", "answer": "旧回答"}).status_code == 409


def test_all_artifacts_and_manifests(client: TestClient, session: Session, other_client: TestClient) -> None:
    """以两店 TestClient 及 Session 解析六种产物、行号、摘要和撤销影响，无返回，失败抛 AssertionError。"""
    seed(session, "shop-a")
    session.commit()
    responses = {kind: client.get("/api/exports/" + kind).raise_for_status()
                 for kind in ["sharegpt", "alpaca", "openai", "rag", "exam", "dpo"]}
    manifests = {item["id"]: item for item in client.get("/api/exports").json()["items"]}
    assert not other_client.get("/api/exports").json()["items"]
    for kind, response in responses.items():
        manifest = manifests[response.headers["X-Export-Id"]]
        assert manifest["digest"] == hashlib.sha256(response.content).hexdigest()
        assert manifest["count"] == len(manifest["samples"]) == 10
        assert manifest["affected"] == 0 and all(s["active"] for s in manifest["samples"])
        for forbidden in ("USD 1980", "1,980", "四份指南", "13800000000", "example.invalid", "[价格]", "[手机]"):
            assert forbidden not in response.text
        if kind == "openai":
            rows = [json.loads(line) for line in response.text.splitlines()]
            assert all(set(row) == {"messages"} for row in rows)
            multi = next(row for row in rows if len(row["messages"]) == 4)
            assert [m["role"] for m in multi["messages"]] == ["user", "assistant"] * 2
            assert all(m["content"].strip() for row in rows for m in row["messages"])
        elif kind == "rag":
            rows = list(csv.DictReader(io.StringIO(response.text)))
            assert all(row["question"] and row["text"] and row["version"] == "1" for row in rows)
        else:
            rows = response.json()
            if kind == "sharegpt":
                multi = next(row for row in rows if len(row["conversations"]) == 4)
                assert [t["from"] for t in multi["conversations"]] == ["human", "gpt"] * 2
            if kind == "alpaca":
                assert any(row["history"] for row in rows)
                assert all(row["instruction"] and row["output"] for row in rows)
            if kind == "dpo":
                assert all(row["chosen"] != row["rejected"] and row["annotation"] == "demo" for row in rows)
            if kind == "exam":
                assert all(row["scene"] and row["reference_answer"] and row["confidence"] > 0 for row in rows)
        assert len(rows) == 10
        if kind != "openai":
            assert [sample["id"] for sample in manifest["samples"]] == [row["id"] for row in rows]
    item = client.get("/api/knowledge/search", params={"q": "指南"}).json()["items"][0]
    current = client.get("/api/conversations/" + item["id"]).json()
    path = "/api/conversations/" + item["id"] + "/review"
    client.post(path, json={"revision": current["revision"], "action": "revoke", "reason": "下架"}).raise_for_status()
    assert all(log["affected"] == 1 for log in client.get("/api/exports").json()["items"])
    assert client.get("/api/knowledge/" + item["id"]).status_code == 404
    assert len(client.get("/api/exports/dpo").json()) == 9


def test_preference_and_csv(client: TestClient, reviewer_client: TestClient) -> None:
    """由两位审核 TestClient 检查人工偏好约束和 CSV 公式防护，无返回，失败抛 AssertionError。"""
    identifier = feedback(client, text="=SUM(1,2)\n这是合成测试。")["id"]
    publish(client, identifier)
    path = "/api/conversations/" + identifier + "/preference"
    assert client.get("/api/exports/dpo").json() == []
    assert client.post(path, json={"version": 2, "rejected": "不合适"}).status_code == 409
    for invalid in ("", "=SUM(1,2)\n这是合成测试。", "USD 1,980", "[手机]"):
        assert client.post(path, json={"version": 1, "rejected": invalid}).status_code == 422
    label = {"version": 1, "rejected": "请自行处理。"}
    reviewer_client.post(path, json=label).raise_for_status()
    assert client.post(path, json=label).status_code == 409
    row = client.get("/api/exports/dpo").json()[0]
    assert row["annotation"] == "human" and row["annotator"] == "reviewer-a"
    assert row["rejected"] == label["rejected"] and row["chosen"].startswith("=")
    csv_row = next(csv.DictReader(io.StringIO(client.get("/api/exports/rag").text)))
    assert csv_row["text"] == "'=SUM(1,2)\n这是合成测试。"


def test_truncate_complete_pairs_and_filter_empty() -> None:
    """无参数，验证超长多轮从完整问答边界截断并抛弃空占位，无返回，失败抛 AssertionError。"""
    history = [{"role": role, "content": f"{role}第{i}轮"} for i in range(12) for role in ("user", "assistant")]
    draft = Draft(messages=history, question=history[-2]["content"], answer=history[-1]["content"], category="咨询")
    history[-3]["content"] = "[价格]"
    script = vetted_script(draft)
    assert len(script) == 16 and script[0]["content"] == "user第3轮"
    assert script[-1]["content"] == "assistant第11轮" and all("第10轮" not in str(turn) for turn in script)


def test_cross_shop_audit(client: TestClient, other_client: TestClient, session: Session) -> None:
    """使用两店 TestClient 以及 Session 检查跨店拒绝与请求号可追查性，无返回，失败抛 AssertionError。"""
    from app.core import AuditEvent

    identifier = feedback(other_client)["id"]
    publish(other_client, identifier)
    denied = client.get("/api/knowledge/" + identifier)
    assert denied.status_code == 404 and A not in denied.text
    explicit = client.get("/api/knowledge/search?shop_id=shop-a&shop_id=shop-b")
    assert explicit.status_code == 403 and A not in explicit.text
    assert client.get("/api/exports/exam?shop_id=shop-b").status_code == 403
    ids = {row.detail.get("request_id") for row in session.scalars(select(AuditEvent).where(
        AuditEvent.shop_id == "shop-a", AuditEvent.action == "conversation.denied"))}
    assert {r.headers["x-request-id"] for r in (denied, explicit)} <= ids
    assert other_client.get("/api/knowledge/" + identifier).json()["text"] == A


def test_new_source_version_replaces_old(client: TestClient) -> None:
    """用 TestClient 乱序投递多个来源版本，检查批准前、批准后和旧版重放，无返回，失败抛 AssertionError。"""
    first = feedback(client, "P08", 1)["id"]
    publish(client, first)
    export_id = client.get("/api/exports/exam").headers["X-Export-Id"]
    newer = feedback(client, "P08", 3, "附三份服务指南。")["id"]
    assert client.get("/api/knowledge/search").json()["items"][0]["id"] == first
    publish(client, newer)
    assert [item["id"] for item in client.get("/api/knowledge/search").json()["items"]] == [newer]
    assert client.get("/api/exports").json()["items"][0]["id"] == export_id
    assert client.get("/api/exports").json()["items"][0]["affected"] == 1
    assert [item["id"] for item in client.get("/api/exports/sharegpt").json()] == [newer]
    late = feedback(client, "P08", 2, "过时说明。")["id"]
    path = "/api/conversations/" + late
    assert client.post(path + "/review", json={"revision": 1, "action": "approve"}).status_code == 409
    assert client.get(path).json()["status"] == "revoked"
    assert client.get("/api/knowledge/" + newer).json()["source_version"] == "3"


def test_concurrent_replay(client: TestClient, operator_client: TestClient, session: Session) -> None:
    """让管理员及运营两个 TestClient 并行回流和批次重放，使用 Session 检查原始层行数，无返回，失败抛 AssertionError。"""
    with ThreadPoolExecutor(2) as pool:
        calls = [pool.submit(feedback, http, "P09") for http in (client, operator_client)]
        rows = [call.result(timeout=15) for call in calls]
        assert rows[0]["id"] == rows[1]["id"] and sum(row["duplicate"] for row in rows) == 1
        loads = [pool.submit(http.post, "/api/imports/demo", json={}) for http in (client, operator_client)]
        batches = [call.result(timeout=15).raise_for_status().json() for call in loads]
        assert sorted(batch["inserted"] for batch in batches) == [0, 35]
    assert session.scalar(select(func.count()).select_from(RawChat)) == 35


def test_service_permissions_by_purpose(client: TestClient, session: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    """借 TestClient、Session、环境夹具验证服务名绑定、用途最小授权和拒绝后零业务写入，无返回，失败抛 AssertionError。"""
    seed(session, "shop-a")
    session.commit()
    identities = {
        "atlas-agentsafety": (True, None, set()), "atlas-harness": (True, None, set()),
        "atlas-advisor": (True, "P06", {"rag"}), "atlas-assets": (False, "P08", set()),
        "atlas-clips": (False, "P09", set()), "atlas-coach": (True, None, {"exam"}),
        "atlas-tuning": (False, None, {"sharegpt", "dpo", "alpaca", "openai"}),
        "unregistered": (False, None, set()),
    }
    tokens = [{"shop_id": "shop-a", "name": name, "token": secrets.token_urlsafe(32)} for name in identities]
    monkeypatch.setenv("ATLAS_SERVICES_JSON", json.dumps(tokens))
    initial_count = session.scalar(select(func.count()).select_from(Draft))
    for item in tokens:
        name = item["name"]
        client.headers["Authorization"] = "Bearer " + item["token"]
        read, source, formats = identities[name]
        assert client.get("/api/knowledge/search").status_code == (200 if read else 403)
        assert client.get("/api/knowledge/search?shop_id=shop-b").status_code == 403
        assert client.get("/api/conversations").status_code == 403
        assert client.get("/api/raw/anything").status_code == 403
        for kind in ("sharegpt", "dpo", "alpaca", "openai", "exam", "rag"):
            response = client.get("/api/exports/" + kind)
            assert response.status_code == (200 if kind in formats else 403)
        logs = client.get("/api/exports")
        if formats:
            assert {row["format"] for row in logs.json()["items"]} == formats
        else:
            assert logs.status_code == 403
        body = {"source": "P09" if source != "P09" else "P06", "external_id": name, "text": A}
        assert client.post("/api/ingest", json=body).status_code == 403
        if source:
            response = client.post("/api/ingest", json=dict(body, source=name)).raise_for_status()
            assert session.get(Draft, response.json()["id"]).source == source
    assert session.scalar(select(func.count()).select_from(Draft)) == initial_count + 3
