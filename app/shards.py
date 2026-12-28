"""按固定目标表读取获授权的 SQLite 明文多表导出包，所有读取均在内存进行。"""
import sqlite3
from contextlib import closing, contextmanager
from operator import itemgetter
from typing import Iterator

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session

from .cleaning import classify_message, clean, digest, segments, summarize
from .conversation_store import Draft, ImportBatch, RawChat, uid

MSG = tuple(f"MSG{i}.db" for i in range(6))
CONTACTS = "MicroMsg.db"
FILES = {*MSG, CONTACTS}
EPOCH = 1_735_689_600
MAX_FILE = 2 * 1024 * 1024
MAX_ROWS = 2000
MAX_TEXT = 4000
MAX_SECONDS = 2_147_483_647


def demo_topics(shop_id: str) -> list[tuple[str, str, str, str]]:
    """按 shop_id 店铺 str 提供合成会话、问答与对照回复四元组列表，无业务异常。"""
    quantity = "两" if shop_id == "shop-a" else "一"
    # 每条的最后一项为经演示标注的对照回复，使用明显质量差异，不投放旧报价或错误指南数。
    return [
        ("guide", "远行服务包附几份使用指南？", f"远行服务包附{quantity}份使用指南。", "请自己查看介绍。"),
        ("delivery", "电子资料多久送达？", "确认后可在订单详情查看电子资料，到账情况以站内通知为准。", "等通知。"),
        ("activation", "怎么激活服务？", "打开订单中的服务入口，选择激活并按页面步骤完成确认。", "按按钮。"),
        ("support", "需要售后支持怎么办？", "请在订单详情选择售后支持，说明遇到的问题，客服会跟进。", "找客服。"),
        ("invoice", "发票在哪里申请？", "打开订单详情的发票入口，填写抬头后提交申请。", "自己找入口。"),
        ("language", "资料支持哪些语言？", "电子资料提供简体中文和英文，可在阅读页切换。", "看资料。"),
        ("download", "离线时还能查看吗？", "出行前可在资料页下载文件，离线时用本地阅读器打开。", "下载。"),
        ("change", "怎样修改出行日期？", "请在订单中提交变更申请，是否可调整以服务人员确认结果为准。", "改一下就好。"),
        ("family", "可以把服务转给家人吗？", "请先通过订单页核对适用人范围，转让需由服务人员确认。", "去问其他人。"),
        ("receipt", "如何确认申请已受理？", "提交申请后可在工单记录中查看受理状态和更新时间。", "刷新页面。"),
        ("pending", "能安排专人说明吗？", "可以留言说明方便沟通的时段，安排情况待核实。", ""),
        ("rejected", "随包会赠送什么？", "赠送四份指南。", ""),
    ]


def demo_files(shop_id: str) -> dict[str, bytes]:
    """为 shop_id 店铺字符串生成七个合成库字节映射，SQLite 序列化异常向上抛出。"""
    files = {}
    topics = demo_topics(shop_id)
    with closing(sqlite3.connect(":memory:")) as db:
        db.execute("CREATE TABLE Contact(UserName TEXT PRIMARY KEY, NickName TEXT)")
        db.executemany("INSERT INTO Contact VALUES(?,?)",
                       [(name, "访客" + str(i)) for i, (name, *_) in enumerate(topics)] +
                       [("team@chatroom", "合成小组"), ("river", "小河"), ("dawn", "晨光"),
                        ("contact", "访客晨星"), ("old", "历史咨询")])
        db.commit()
        files[CONTACTS] = db.serialize()
    shards = [[] for _ in MSG]
    for i, (name, question, answer, _) in enumerate(topics):
        moment = EPOCH + i * 1000
        shards[i % 6].extend([(name, moment, 0, 1, question), (name, moment + 15, 1, 1, answer)])
    shards[1].append(shards[0][0])
    shards[2].extend([("delivery", EPOCH + 1050, 0, 1, "收到后从哪里打开？"),
                      ("delivery", EPOCH + 1070, 1, 1, "进入订单详情，点击电子资料即可打开。")])
    shards[3].extend([("team@chatroom", EPOCH + 13000, 0, 1, "river:\n支持纸质版吗？"),
                      ("team@chatroom", EPOCH + 13000, 0, 1, "dawn:\n可以自行打印吗？"),
                      ("team@chatroom", EPOCH + 13300, 1, 1, "电子资料下载后可以自行打印。"),
                      ("team@chatroom", EPOCH + 13601, 0, 1, "river:\n能寄到海外吗？")])
    shards[4].extend([("contact", EPOCH + 14000, 0, 1, "请联系我 13800000000 或 demo@example.invalid"),
                      ("contact", EPOCH + 14010, 1, 1, "请通过站内工单联系，避免泄露隐私。"),
                      ("contact", EPOCH + 14020, 1, 10000, "[系统消息] 已读")])
    shards[5].extend([("old", EPOCH + 15000, 1, 1, "历史报价 USD 1,980，仅供旧记录核对。"),
                      ("old", EPOCH + 15030, 1, 1, "[转发] 重复的服务通知")])
    for filename, records in zip(MSG, shards, strict=True):
        with closing(sqlite3.connect(":memory:")) as db:
            db.execute("CREATE TABLE MSG(localId INTEGER PRIMARY KEY, StrTalker TEXT, "
                       "CreateTime INTEGER, IsSender INTEGER, Type INTEGER, StrContent TEXT)")
            db.executemany("INSERT INTO MSG(StrTalker,CreateTime,IsSender,Type,StrContent) VALUES(?,?,?,?,?)",
                           records)
            db.commit()
            files[filename] = db.serialize()
    return files


@contextmanager
def read_db(data: bytes, table: str) -> Iterator[sqlite3.Connection]:
    """按 data 字节和 table 固定表名打开只读内存库，迭代返回连接，异常格式抛 HTTPException。"""
    if not data.startswith(b"SQLite format 3\x00") or len(data) > MAX_FILE:
        raise HTTPException(422, "文件不是受支持的 SQLite 明文分库或超过 2 MiB")
    try:
        with closing(sqlite3.connect(":memory:")) as db:
            db.deserialize(data)
            db.execute("PRAGMA trusted_schema=OFF")
            db.execute("PRAGMA query_only=ON")
            db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, 65536)
            db.setlimit(sqlite3.SQLITE_LIMIT_COLUMN, 256)
            db.setlimit(sqlite3.SQLITE_LIMIT_ATTACHED, 0)
            # 对畸形库限制虚拟机执行步数，拒绝对象伪装成普通表的视图、虚拟表及触发器。
            def interrupt() -> int:
                """达到 SQLite 步数预算时中断当前语句，无参数，返回整数 1，无异常。"""
                return 1

            db.set_progress_handler(interrupt, 500_000)
            schema = db.execute("SELECT type,name,sql FROM sqlite_schema WHERE name NOT LIKE 'sqlite_%' LIMIT 257").fetchall()
            # 真实导出常有辅助表、索引及扩展列。只读指定普通表，拒绝任何可执行对象和虚拟表。
            if (len(schema) > 256 or not any(kind == "table" and name.lower() == table.lower()
                                            for kind, name, _ in schema)
                    or any(kind not in {"index", "table"} or (
                        kind == "table" and not str(sql).upper().startswith("CREATE TABLE "))
                        for kind, _, sql in schema)):
                raise HTTPException(422, f"分库需包含普通表 {table}，不允许视图、触发器或虚拟表")
            yield db
    except (sqlite3.Error, UnicodeError, OverflowError):
        raise HTTPException(422, f"{table} 分库损坏、字段不符或超过读取预算") from None


def read_shards(files: dict[str, bytes], start: int, end: int) -> list[dict]:
    """从 files 七库映射读取闭区间 start、end 整数秒，返回事件字典列表，格式或预算异常抛 HTTPException。"""
    if set(files) != FILES or not 0 <= start <= end <= MAX_SECONDS:
        raise HTTPException(422, "请提供 MSG0.db 至 MSG5.db 和 MicroMsg.db，并检查起止秒数")
    with read_db(files[CONTACTS], "Contact") as db:
        columns = {col[1].casefold() for col in db.execute("PRAGMA table_info(Contact)")}
        fields = "UserName,NickName,Remark" if "remark" in columns else "UserName,NickName,NULL"
        names = []
        for account, nick, remark in db.execute("SELECT " + fields + " FROM Contact LIMIT ?", (MAX_ROWS + 1,)):
            # 正式明文导出的备注名优先，空备注回落昵称，空昵称也不能暴露内部账号。
            display = (remark.strip() if isinstance(remark, str) else "") or nick or "未知联系人"
            names.append((account, display))
        if len(names) > MAX_ROWS or any(not isinstance(x, str) or not 1 <= len(x) <= 120 or "\x00" in x for pair in names for x in pair):
            raise HTTPException(422, "联系人数量或名称不符合要求")
        contacts = dict(names)
        if len(contacts) != len(names):
            raise HTTPException(422, "联系人标识不可重复")
    rows = []
    for shard in MSG:
        with read_db(files[shard], "MSG") as db:
            messages = db.execute("SELECT localId,StrTalker,CreateTime,IsSender,Type,StrContent FROM MSG "
                                  "WHERE CreateTime BETWEEN ? AND ? ORDER BY CreateTime,localId LIMIT ?",
                                  (start, end, MAX_ROWS + 1 - len(rows)))
            for local_id, talker, moment, outgoing, kind, content in messages:
                if (not isinstance(local_id, int) or not isinstance(talker, str) or not 1 <= len(talker) <= 120
                        or not isinstance(moment, int) or outgoing not in (0, 1) or not isinstance(kind, int)
                        or not isinstance(content, str) or len(content) > MAX_TEXT or "\x00" in content + talker
                        or len(rows) >= MAX_ROWS):
                    raise HTTPException(422, "消息字段无效或超出单批 2000 行、单条 4000 字上限")
                sender = talker
                body = content
                if not outgoing and talker.endswith("@chatroom"):
                    member, sep, message = content.replace("\r\n", "\n").partition(":\n")
                    if sep and 0 < len(member) <= 120:
                        sender, body = member, message
                    else:
                        sender = "未知成员"
                nickname = clean(contacts.get(sender, "未知联系人")).text
                rows.append({"shard": shard, "source_id": str(local_id), "timestamp": moment,
                             "conversation": talker, "sender": "客服" if outgoing else nickname,
                             "role": "assistant" if outgoing else "user", "kind": kind,
                             "sender_key": "operator" if outgoing else digest(talker, sender),
                             "original": content, "body": body, "order": len(rows)})
    return rows


def insert_unique(session: Session, model: type, values: dict, keys: list[str]) -> tuple[str, bool]:
    """以 Session、ORM 类型、字段 dict 及唯一列名列表幂等插入，返回主键 str 和新增 bool，数据库异常透传。"""
    insert = pg_insert if session.get_bind().dialect.name == "postgresql" else sqlite_insert
    statement = insert(model).values(id=uid(), **values).on_conflict_do_nothing(index_elements=keys)
    identifier = session.scalar(statement.returning(model.id))
    if identifier:
        return identifier, True
    criteria = [getattr(model, key) == values[key] for key in keys]
    return session.scalars(select(model.id).where(*criteria)).one(), False


def import_batch(session: Session, shop_id: str, records: list[dict], product_id: str = "TRAVEL-01",
                 *, demo: bool = False) -> tuple[ImportBatch, list[Draft]]:
    """按会话、店铺字符串、事件列表、商品字符串和内置样本标记创建批次与草稿列表，持久化失败抛数据库异常。"""
    details, eligible, drafts = [], [], []
    duplicate_count = filtered = 0
    # 多进程导入交叠文件时统一锁顺序，降低唯一索引互等风险，分段再恢复原始顺序。
    for row in sorted(records, key=itemgetter("conversation", "timestamp", "original", "order")):
        fingerprint = digest(row["conversation"], row["timestamp"], row["original"])
        data = {k: row[k] for k in ("shard", "source_id", "conversation", "sender", "role", "timestamp")}
        raw_id, inserted = insert_unique(session, RawChat, dict(data, shop_id=shop_id, fingerprint=fingerprint,
                                                              text=row["original"]), ["shop_id", "fingerprint"])
        verdict = clean(row["body"], row["kind"])
        item = dict(data, id=uid(), raw_id=raw_id, **classify_message(row["body"], row["kind"], verdict))
        # 联系人内部标识可能本身就是电话或邮箱，工作区只显示稳定假名。
        item["conversation"] = "会话-" + digest(shop_id, row["conversation"])[:12]
        if not inserted:
            duplicate_count += 1
            item.update(action="duplicate", reason="会话、时间和内容重复")
        elif item["action"] == "drop":
            filtered += 1
        else:
            eligible.append(dict(item, shop_id=shop_id, order=row["order"], conversation=row["conversation"],
                                 sender_key=row.get("sender_key", row["sender"])))
        details.append(item)
    for segment in segments(eligible):
        info = summarize(segment)
        conversation = segment[0]["conversation"]
        key = digest(shop_id, conversation)[:20] + "-" + digest(info["raw_ids"])[:16]
        # 来源版本随审核快照一并冻结，避免示例在重新标注后失去其内置来源标记。
        draft = Draft(shop_id=shop_id, source="SQLite", external_id=key, source_version="demo-v1" if demo else "1",
                      payload_digest=digest(info["raw_ids"]), product_id=product_id, **info)
        session.add(draft)
        drafts.append(draft)
    batch = ImportBatch(shop_id=shop_id, read=len(records), inserted=len(records) - duplicate_count,
                        duplicates=duplicate_count, filtered=filtered, created=len(drafts), items=details)
    session.add(batch)
    session.flush()
    return batch, drafts
