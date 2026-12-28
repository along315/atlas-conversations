"""独立验收 P02。以导入、回流、审核和下游文件反查知识发布状态。"""

import csv
import io
import json

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.conversation_store import RawChat


def test_import_is_append_only_and_redacted(
    client: TestClient, operator_client: TestClient, other_client: TestClient, session: Session
) -> None:
    """重放同一批分库，检验原文只追加。参数为甲店管理员、运营、乙店管理员客户端和隔离会话。无返回值，异常为 AssertionError。"""
    first = operator_client.post("/api/imports/demo", json={}).raise_for_status().json()
    assert first["inserted"] > 0 and first["duplicates"] > 0
    assert first["read"] == len(first["items"])
    assert all(row["reason"] for row in first["items"])
    texts = [row["text"].replace(",", "") for row in first["items"]]
    assert not any(secret in text for secret in ("1980", "13800000000", "demo@example.invalid") for text in texts)
    replay = operator_client.post("/api/imports/demo", json={}).raise_for_status().json()
    assert replay["inserted"] == replay["created"] == 0
    assert session.scalar(select(func.count()).select_from(RawChat)) == first["inserted"]

    raw_id = next(row["raw_id"] for row in first["items"] if row["raw_id"])
    path = f"/api/raw/{raw_id}"
    assert operator_client.get(path).status_code == 403
    assert other_client.get(path).status_code == 404
    before = client.get(path).raise_for_status().json()
    # 直接验证数据库约束，避免仅靠界面隐藏编辑按钮而遗漏批量更新路径。
    with pytest.raises(IntegrityError):
        session.execute(update(RawChat).where(RawChat.id == raw_id).values(text="篡改原文"))
    session.rollback()
    assert client.get(path).json() == before


def test_publish_and_revoke_preserve_export_history(
    client: TestClient, reviewer_client: TestClient, other_client: TestClient
) -> None:
    """验证旧审核失效、草稿隔离和撤回影响面。参数为甲店管理员、审核员和乙店管理员客户端。无返回值，断言失败抛 AssertionError。"""
    message = {
        "source": "P09", "external_id": "qa-guide", "version": 5, "product_id": "TRAVEL-01",
        "question": "服务包包含几份指南？", "text": "远行服务包附两份折页指南。",
    }
    first = client.post("/api/ingest", json=message).raise_for_status().json()
    replay = client.post("/api/ingest", json=message).json()
    assert replay["duplicate"] and replay["id"] == first["id"]
    conflict = {**message, "text": "同版本改为赠送四份指南。"}
    assert client.post("/api/ingest", json=conflict).status_code == 409
    path = "/api/conversations/" + first["id"]
    assert other_client.get(path).status_code == 404
    pending = client.get(path).json()
    assert client.get("/api/knowledge/search").json()["items"] == []
    assert reviewer_client.get("/api/exports/exam").json() == []
    review = {"revision": pending["revision"], "action": "approve"}
    live = reviewer_client.post(path + "/review", json=review).raise_for_status().json()
    assert client.post(path + "/review", json={**review, "action": "reject", "reason": "旧页面"}).status_code == 409
    assert live["published_version"] == 1
    draft = client.put(path, json={
        "revision": live["revision"], "question": message["question"], "answer": "附三份折页指南。",
    }).raise_for_status().json()
    result = client.get("/api/knowledge/search").json()["items"]
    assert len(result) == 1 and "两份" in result[0]["text"] and result[0]["version"] == 1
    assert result[0]["reviewer"] and result[0]["published_at"]
    assert other_client.get("/api/knowledge/search").json()["items"] == []

    # 解析真实下载文件，避免只校验导出任务的条数而漏掉草稿泄漏。
    for kind in ("sharegpt", "alpaca", "openai", "rag", "exam"):
        response = reviewer_client.get("/api/exports/" + kind).raise_for_status()
        if kind == "openai":
            records = [json.loads(line) for line in response.text.splitlines() if line.strip()]
        elif kind == "rag":
            records = list(csv.DictReader(io.StringIO(response.text)))
        else:
            records = response.json()
        assert len(records) == 1
        assert "两份" in str(records) and "三份" not in str(records)
    export_id = response.headers["X-Export-Id"]
    assert reviewer_client.get("/api/exports/dpo").json() == []
    release = reviewer_client.post(path + "/review", json={"revision": draft["revision"], "action": "approve"}).json()
    assert release["published_version"] == 2
    assert "三份" in client.get("/api/knowledge/search").json()["items"][0]["text"]
    reviewer_client.post(path + "/review", json={
        "revision": release["revision"], "action": "revoke", "reason": "指南停发",
    }).raise_for_status()
    assert client.get("/api/knowledge/search").json()["items"] == []
    assert reviewer_client.get("/api/exports/exam").json() == []
    manifest = next(row for row in client.get("/api/exports").json()["items"] if row["id"] == export_id)
    assert manifest["affected"] == 1 and not manifest["samples"][0]["active"]


def test_rejected_and_pending_data_do_not_enter_preference_export(
    client: TestClient, reviewer_client: TestClient
) -> None:
    """验证偏好对仅来自当前批准版。参数为管理员和审核员客户端。无返回值，失败抛 AssertionError 或 HTTPStatusError。"""
    ids = []
    for index, answer in enumerate(("两份使用指南", "赠送四份指南", "待确认的八份指南")):
        message = {
            "source": "P06", "product_id": "TRAVEL-01", "external_id": f"guide-{index}",
            "question": "服务包附有几份指南？", "text": answer,
        }
        receipt = client.post("/api/ingest", json=message).raise_for_status().json()
        ids.append(receipt["id"])
        path = "/api/conversations/" + receipt["id"]
        if index != 2:
            reviewer_client.post(path + "/review", json={
                "revision": client.get(path).json()["revision"], "action": "approve" if index == 0 else "reject",
                "reason": "依据合成商品资料审核",
            }).raise_for_status()
    preference = {"version": 1, "rejected": "请自行查阅说明。"}
    reviewer_client.post(f"/api/conversations/{ids[0]}/preference", json=preference).raise_for_status()
    row, = reviewer_client.get("/api/exports/dpo").raise_for_status().json()
    assert row["id"] == ids[0] and row["version"] == 1 and row["chosen"] == "两份使用指南"
    assert row["rejected"] == preference["rejected"]
    assert {item["id"] for item in client.get("/api/knowledge/search").json()["items"]} == {ids[0]}
    for kind in ("rag", "exam", "sharegpt", "openai", "alpaca", "dpo"):
        export = reviewer_client.get("/api/exports/" + kind).raise_for_status()
        assert "两份" in export.text and "四份" not in export.text and "八份" not in export.text
