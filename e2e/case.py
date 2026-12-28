"""录制对话工坊的合成反馈登记、敏感字段处理和人工草稿复核。"""

from collections.abc import Callable
from uuid import uuid4

from playwright.sync_api import Page, expect


def run(page: Page, shot: Callable[[str], None]) -> None:
    """在已登录的 Page 上登记一条新反馈，通过 shot(str) 截图，返回 None。

    页面操作超时抛 Playwright TimeoutError，敏感字段未脱敏、记录状态错误时抛
    AssertionError，截图回调异常原样传递。
    """
    expect(page.get_by_role("heading", name="审核工作台")).to_be_visible()
    expect(page.locator("#review-editor .rv-thread")).to_be_visible()
    page.wait_for_timeout(1_500)
    shot("overview")

    page.get_by_role("button", name="登记回流").click()
    dialog = page.get_by_role("dialog")
    expect(dialog).to_be_visible()
    # 每次登记独立的合成来源，不修改已有知识或其他服务回流的真实记录。
    dialog.get_by_label("商品编码").fill("TRAVEL-01")
    dialog.get_by_label("来源编号").fill("demo-trip-" + uuid4().hex[:8])
    dialog.get_by_label("问题").press_sequentially("出发前在哪里查看行前提醒？", delay=80)
    page.wait_for_timeout(700)
    dialog.get_by_label("回流内容").press_sequentially(
        "请查看订单中心的行前提醒。旧报价 USD 1980，示例地址 demo@example.invalid。", delay=40
    )
    page.wait_for_timeout(1_100)
    with page.expect_response("**/api/ingest") as registered:
        dialog.get_by_role("button", name="提交待审").click()
    assert registered.value.ok, "回流登记失败"
    record = registered.value.json()
    assert not record["duplicate"], "来源编号重复"
    expect(page.locator(".rv-item[aria-pressed=true]")).to_have_attribute("value", record["id"])
    editor = page.locator("#review-editor")
    thread = editor.locator(".rv-thread")
    expect(thread).to_contain_text("[价格]")
    expect(thread).to_contain_text("[邮箱]")
    expect(thread).not_to_contain_text("1980")
    expect(thread).not_to_contain_text("demo@example.invalid")
    expect(editor.get_by_text("待审核", exact=True)).to_be_visible()
    page.wait_for_timeout(1_200)
    shot("result")

    # 新草稿会同步更新问答轮次，只调整本次示例，不将其发布到检索和训练下游。
    answer = editor.get_by_label("推荐回复")
    answer.fill("")
    draft = "请打开订单中心的行前提醒。记得核对出发时间和准备事项。"
    answer.press_sequentially(draft, delay=60)
    page.wait_for_timeout(800)
    with page.expect_response("**/api/conversations/" + record["id"]) as saved:
        editor.get_by_role("button", name="保存草稿").click()
    assert saved.value.ok and saved.value.json()["status"] == "pending"
    expect(page.locator(".notice[role=status]")).to_contain_text("草稿已保存")
    expect(editor.get_by_label("推荐回复")).to_have_value(draft)
    expect(editor.get_by_text("暂无生效版本", exact=True)).to_be_visible()
    expect(thread).to_contain_text(draft)
    page.wait_for_timeout(2_000)
