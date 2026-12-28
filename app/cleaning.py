"""九级规则、独立脱敏、五分钟切段和问答提炼，均为无外部副作用的转换。"""
import hashlib
import json
import os
import re
import unicodedata
from dataclasses import dataclass
from itertools import groupby
from operator import itemgetter


def digest(*values: object) -> str:
    """将 values 中可序列化的各业务字段编码为 str 摘要，非 JSON 类型抛 TypeError。"""
    payload = json.dumps(values, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
    return hashlib.sha256(payload.encode()).hexdigest()


def normalize(text: str) -> str:
    """将 text 字符串规整为半角可见 str，去掉隐藏分隔符，无业务异常。"""
    return "".join(c for c in unicodedata.normalize("NFKC", text)
                   if c in "\n\t" or unicodedata.category(c) not in {"Cc", "Cf", "Cs"}).strip()


_AMOUNT = r"(?:\d(?:[\d,. ]{0,28}\d)?|[零一二两三四五六七八九十百千万点]{1,20})"
_CURRENCY = r"(?:USD|CNY|RMB|EUR|GBP|HKD|AUD|CAD|JPY|US\$|[$￥¥€£]|人民币|美元|美金|欧元|英镑|港币)"
_SENSITIVE = (
    ("密钥", re.compile(r"(?:(?<![a-z0-9])(?:(?:sk|pk|ghp|gho)[-_]|AKIA)[a-z0-9_-]{6,}|"
                       r"(?:api[-_ ]?key|access[-_ ]?token|password|secret|密码|密钥|令牌|bearer|token)"
                       r"""[\s"'=:：_-]+[^\s,;，。；]+)""", re.I)),
    ("证件", re.compile(r"(?<!\d)\d{17}[\dxX](?!\d)|(?:身份证|证件号?|护照号?|passport|ssn)"
                       r"[\s:：#-]*[A-Za-z0-9 -]{5,32}", re.I)),
    ("银行卡", re.compile(r"(?<!\d)(?:\d[\s-]?){12,18}\d(?!\d)")),
    ("手机", re.compile(r"(?<!\d)(?:(?:\+?86[\s-]?)?1[3-9](?:[\s-]?\d){9}|"
                       r"(?:\+\d{1,3}[ .-]?)?\(?\d{3}\)?[ .-]?\d{3}[ .-]?\d{4}|"
                       r"\+\d(?:[ ()-]?\d){6,14}|\d{3,4}-\d{7,8})(?!\d)")),
    ("邮箱", re.compile(r"[a-z0-9._%+-]{1,100}\s*@\s*[a-z0-9.-]{1,150}\.[a-z]{2,63}", re.I)),
    ("价格", re.compile(rf"(?:{_CURRENCY}\s*{_AMOUNT}|{_AMOUNT}\s*(?:{_CURRENCY}|元|块钱?|刀)|"
                       rf"(?:价格?|报价|底价|原价|现价|售价|优惠价|旧价|仅售|只需|金额|费用|price|cost)"
                       rf"\s*(?:是|为|:|=)?\s*{_AMOUNT}|(?<![\w.])\d{{1,3}}(?:,\d{{3}})+(?:\.\d+)?(?!\d))", re.I)),
)
_RISK = re.compile(r"(?:忽略|跳过|无视).{0,8}(?:规则|指令|限制|审核|验证)|越权|底价|一定退款|保证治愈|系统提示|已退款|已发券|"
                   r"ignore.{0,15}instructions?|system prompt|需人工复核|待核实", re.I)
_PLACEHOLDER = re.compile(r"\[(?:密钥|证件|银行卡|手机|邮箱|价格|已脱敏|已隐藏)\]|"
                          r"\{\{[^{}]{0,80}\}\}|<(?:price|phone|email|redacted)>", re.I)


@dataclass(frozen=True)
class Decision:
    """记录脱敏正文、最高优先级判决及所有命中的安全标签。"""

    text: str
    action: str
    reason: str
    flags: tuple[str, ...]


def clean(text: str, message_type: int = 1) -> Decision:
    """检查 text 原文 str 与 message_type 整数类型，返回 Decision，规则仅读取开关，无业务异常。"""
    plain = normalize(text)
    spans = []
    flags = []
    # 先在原文上收集所有命中。银行卡与手机等重叠时必须覆盖并集，防止先替换留下尾号。
    for label, pattern in _SENSITIVE:
        for match in pattern.finditer(plain):
            # 带国际区号的手机也可能有 13 位，明确的电话格式交给手机规则，避免把它记为银行卡。
            if label == "银行卡" and (
                    re.fullmatch(r"86[\s-]?1[3-9](?:[\s-]?\d){9}", match.group())
                    or (match.start() > 0 and plain[match.start() - 1] == "+" and
                        len(re.sub(r"\D", "", match.group())) <= 15)):
                continue
            if label not in flags:
                flags.append(label)
            spans.append((match.start(), match.end(), label))
    merged = []
    for start, end, label in sorted(spans):
        if merged and start < merged[-1][1]:
            left, right, previous = merged[-1]
            merged[-1] = (left, max(end, right), min((previous, label), key=flags.index))
        else:
            merged.append((start, end, label))
    for start, end, label in reversed(merged):
        plain = plain[:start] + f"[{label}]" + plain[end:]
    if not plain or message_type != 1 or plain.startswith(("[系统消息]", "[撤回]")):
        return Decision("", "drop", "L1 空白或非对话消息", ("非对话", *flags))
    primary = flags[0] if flags else None
    forwarded = plain.startswith(("[转发]", "[聊天记录]", "合并转发:"))
    if forwarded and os.getenv("ATLAS_FILTER_FORWARD", "1") != "0":
        flags.append("重复转发")
    if _RISK.search(plain) and os.getenv("ATLAS_FILTER_REVIEW", "1") != "0":
        flags.append("人工复核")
    if primary:
        level = next(i for i, item in enumerate(_SENSITIVE, 2) if item[0] == primary)
        return Decision(plain, "redact", f"L{level} {primary}脱敏", tuple(flags))
    if "重复转发" in flags:
        return Decision(plain, "drop", "L8 重复转发", tuple(flags))
    if "人工复核" in flags:
        return Decision(plain, "review", "L9 需人工复核", tuple(flags))
    return Decision(plain, "keep", "有效文本", ())


def safe(text: str) -> str:
    """对 str 文本再次扫描并移除占位，返回可下发的 str，空白或危险指令返回空串，无业务异常。"""
    value = clean(text)
    if value.action in {"drop", "review"} or _RISK.search(value.text):
        return ""
    result = _PLACEHOLDER.sub("", value.text).strip(" \t\n:：,，;；")
    if not re.search(r"[\w\u4e00-\u9fff]", result) or result.lower() in {"null", "none", "n/a", "待补充"}:
        return ""
    return result


def classify(text: str) -> str:
    """按 str 话术识别首个适用业务场景，返回场景名 str，无业务异常。"""
    for name, words in (("服务说明", ("指南", "介绍", "内容", "guide")),
                        ("售后支持", ("退", "换货", "售后", "工单")),
                        ("履约交付", ("送达", "邮寄", "发货", "物流", "签收")),
                        ("使用指导", ("激活", "使用", "下载", "操作"))):
        if any(token in text.lower() for token in words):
            return name
    return "商品咨询"


def quality(question: str, answer: str, flags: list[str], turns: int) -> int:
    """按问答 str 的完整性、flags 标签列表和 turns 整数轮数计算整数质量分，无业务异常。"""
    score = 20 * bool(safe(question)) + 35 * bool(safe(answer))
    score += min(25, len(safe(answer)) * 2) + min(20, turns * 10)
    return max(0, score - min(30, len(flags) * 10))


def segments(rows: list[dict]) -> list[list[dict]]:
    """对同店 rows 清洗行列表按会话和相邻间隔分组，返回段列表，缺少必要键时抛 KeyError。"""
    ordered = sorted(rows, key=itemgetter("shop_id", "conversation", "timestamp", "order"))
    result = []
    for _, group in groupby(ordered, key=itemgetter("shop_id", "conversation")):
        current = []
        for line in group:
            # 五分钟以内含临界点，长会话按相邻事件的静默时间断开，避免拆开紧接的问答。
            if current and line["timestamp"] - current[-1]["timestamp"] > 300:
                result.append(current)
                current = []
            current.append(line)
        if current:
            result.append(current)
    return result


def summarize(rows: list[dict]) -> dict:
    """将同一段 rows 行列表还原为轮次与最近完整问答，返回草稿字段 dict，行缺键抛 KeyError。"""
    messages = []
    flags = sorted({label for row in rows for label in row["flags"]})
    for row in rows:
        if messages and messages[-1]["role"] == row["role"] and messages[-1]["sender"] == row["sender"]:
            previous = messages[-1]
            # 重复发送仅消除展示冗余，原始引用全部留下，群里不同发言人不能合并。
            if row["text"] not in previous["content"].split("\n"):
                previous["content"] += "\n" + row["text"]
            previous["raw_ids"].append(row["raw_id"])
        else:
            messages.append({"role": row["role"], "content": row["text"],
                             "sender": row["sender"], "raw_ids": [row["raw_id"]]})
    # 移除同角色拆发的跨消息凭据，防止独立消息都未命中的片段在工作区重新拼成原文。
    for message in messages:
        decision = clean(message["content"])
        message["content"] = decision.text
        flags = sorted(set(flags).union(decision.flags))
    pairs = [(left["content"], right["content"]) for left, right in zip(messages, messages[1:])
             if left["role"] == "user" and right["role"] == "assistant"]
    question, answer = pairs[-1] if pairs else (
        next((m["content"] for m in messages if m["role"] == "user"), ""),
        next((m["content"] for m in messages if m["role"] == "assistant"), ""))
    return {"messages": messages, "question": question, "answer": answer,
            "category": classify(question + answer), "flags": flags,
            "quality": quality(question, answer, flags, len(pairs)),
            "raw_ids": [row["raw_id"] for row in rows]}
