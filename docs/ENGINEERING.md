# 对话数据工坊工程说明

> 文中测试数量是各模块开发时的阶段记录。整仓构建、浏览器场景和补充专项测试见[版本验收记录](VERIFICATION.md)。

P02 将有来源的合成客服消息和跨产品回流整理成待审问答。审核员发布后，咨询、出题和训练系统可领取同一版本的知识。撤回会阻断新分发，并指出历史清单中的受影响样本。

本仓是独立工程复现。需求据项目验收清单 P02-01 至 P02-07 及 E01、E02、E03、E05、E06、E07 整理。清单标注原材料第 4 页，无法核对原过滤类别、顺序、阈值和原表字段。以下数据结构、九级规则、评分、窗口及性能预算均为本实现的工程选择。业务模块只依赖公共 requirements.txt 和 Python 3.12 标准库，需要 SQLite 支持 serialize、deserialize 和 RETURNING。

## 从合成样本走一遍

按 [部署与运维](OPERATIONS.md) 在全新隔离卷执行合成初始化。已有业务账号的环境禁止加载演示种子。单元和接口测试使用独立的临时 SQLite，执行下列命令无须启动其他仓或配置供应商。

```bash
python -m pip install -r requirements-dev.txt
ATLAS_EMBEDDING_MODE=local python -m pytest -q tests/test_domain*.py
ATLAS_EMBEDDING_MODE=local python -m pytest -q
```

1. 使用 A 店运营账号打开导入清洗。隔离开发或测试库第一次调用 `POST /api/imports/demo` 可读 36 条物理消息，35 条进入只追加层，1 条为跨库重复，2 条被清洗过滤。第二次读相同窗口时新增原文和草稿均为 0。若已执行初始化，第一次手工导入即是重放，查看首个合成批次对比。默认 UTC 起点为 2025-01-01 00:00:00。
2. 审核队列中的合成基线每店有 10 篇批准文章，另有被驳回的四份指南话术、未决说明、联系方式、过时金额和群聊。用管理员按原始消息 ID 单条对照，普通运营访问原文得到 403。工作区只返回类型标记。
3. 查询 `GET /api/knowledge/search?product_id=TRAVEL-01&q=指南`。A 店应为两份，B 店为一份。取 A 店命中的 id，读取 `GET /api/conversations/{id}`，以返回的 revision 及完整 question、answer 发起 PUT。把答案改成三份后先只保存，检索继续返回两份。
4. 用审核员调用 `POST /api/conversations/{id}/review`，提交保存后的 revision 与 action=approve。确认 index_status 为 ready 且 published_version 等于 version，重问应得到三份。沿用旧修订号再审应为 409。查看 `GET /api/knowledge/{id}` 复核文章 ID、块 ID、审核人、来源版本及发布时间。
5. 下载 `GET /api/exports/exam`，按响应头 X-Export-Id 到 `GET /api/exports` 查行号和摘要。提交 action=revoke 及 reason 后，详情应为 404，后续导出不含该条，旧清单相应行 active=false。B 店结果不变。
6. 以服务或运营身份向 `POST /api/ingest` 提交下方合成对象。重复发送返回相同 ID 和 duplicate=true。同一版本改正文会返回 409。审核前不会进入知识、题库和训练集。

```json
{"source":"P09","external_id":"demo-clip-17:segment-2","version":1,"product_id":"TRAVEL-01","question":"怎样切换阅读语言？","text":"在资料阅读页选择语言后重新打开文件。"}
```

## 数据流和写入边界

```mermaid
flowchart LR
  A[合成七库] --> B[raw_chats]
  A --> C[conversation_imports]
  B --> D[清洗与切段]
  D --> E[staging_conversations]
  F[P06 反馈 / P08 素材 / P09 转写] --> E
  E --> G[conversation_reviews]
  G --> H[重新扫描与向量编码]
  H --> I[knowledge_articles]
  H --> J[knowledge_chunks]
  I --> K[按店铺与当前发布指针联查]
  J --> K
  K --> L[P06 / P10 检索]
  K --> M[六类文件及 conversation_exports]
  N[conversation_preferences] --> M
```

```mermaid
sequenceDiagram
  participant R as 审核员
  participant A as 业务 API
  participant D as 业务库
  participant V as 本地或百炼编码器
  R->>A: 审核命令和读取时修订号
  A->>D: 校验店铺与状态，领取 60 秒租约并提交
  A->>V: 仅发送再次复核的问答
  alt 超时或参数异常
    A->>D: 保存受控错误，不移动服务指针
    A-->>R: failed，可重试
  else 编码成功
    A->>D: 复核租约和修订，同事务写文章、块和服务指针
    D-->>A: 提交成功或竞争失败
    A-->>R: ready 或 409
  end
```

- [模型定义](../app/conversation_store.py) 在应用创建表前注册。首次建表会为 SQLite 创建更新、删除两个拒绝触发器，为 PostgreSQL 创建拒绝函数和触发器。现有表若绕过首次建表，需要迁移角色先补齐约束。公共的 create_all 不承担旧库升级。禁止把测试中的 drop_all 用于业务库。
- [读取与分段](../app/shards.py) 在解析完所有分片后才开始写入。每条原始消息用店铺、会话、Unix 秒和原始内容的稳定摘要唯一化，群成员前缀保留在原始内容中。数据库冲突分支取已有主键，重复物理来源通过批次明细的 shard、source_id 和 raw_id 回溯。原文、明细、草稿和审计由同一事务提交。重复回流使用店铺、来源、外部对象和来源版本做唯一键，再校验正文、问题和商品摘要。
- [发布事务](../app/review_flow.py) 区分 revision、version 和 published_version。分别保护并发修改、表示最近批准版和指定服务快照。草稿和驳回不覆盖已有服务版。通过审核会同步尝试编码，成功事务提交后下一次查询即可见，无缓存刷新等待。编码失败不会提前改变检索结果，原审批可用 retry 重建。若进程在领取后退出，租约到期后审核员可提交最新修订及 retry。任务失败后按整篇重新计算，未设无人值守重试。撤销或编辑抢先提交时，迟到的计算结果无法通过最终条件写入。
- 同来源新版本批准前保留旧版，发布时先按相同次序锁定来源对象，再把旧快照和新指针放在一个事务中切换。数字版本低于当前服务版时拒绝回滚，非数字标签以最后成功审核为准。撤回后不会自动恢复更早的版本。
- [分发](../app/distribution.py) 只读取当前指针对应的不可变文章。PostgreSQL 按稿件取共享行锁，SQLite 先申请写事务。清单和文件在一次事务中确定，若在生成期间发生撤销，两项操作按事务先后排序。已交付字节无法从接收方收回，接收方应复核清单、按失效行停止后续使用并反馈处理结果。

## 输入、清洗和质量

正式部署设定 `ATLAS_ENV=production`。这时 `GET /api/imports` 返回 `demo_enabled=false`，页面只显示分库上传，内置导入接口 `POST /api/imports/demo` 拒绝请求并记录审计。停用入口不会清理已有样本，正式环境应使用新库，不要直接切换演示库的环境标记。

上传时将一个商品的七个分库放在同一请求中，另以表单字段 `product_id` 提交 1 至 80 位的英文字母、数字、下划线、冒号或连字符组合，例如 `PACK-NORTH-02`。正式部署必填，开发和测试省略时沿用 `TRAVEL-01`。每条新草稿固定归属本次商品，消息去重范围仍为全店，换商品重传不会重绑旧草稿。审核前应核对商品，无法按商品拆分的单条内容可用 `POST /api/ingest` 单独指定归属。

训练导出附 `X-Atlas-Environment` 响应头，便于生产 P11 拒绝来自开发或测试部署的批次。声明在主入口完成启动校验后冻结，并复核当前会话的数据库方言。进程未完成启动、部署环境发生变化、正式部署允许明文联调或正式请求未使用 PostgreSQL 时返回 `unverified`。内置样本的 SQLite 来源版本标记为 `demo-v1`。生产训练导出遇到此标记或演示偏好标注时整批返回 409，需先复核并撤回有关条目。该标记无法代替对用户自行上传文件的来源审核。

`POST /api/imports/sqlite` 采用 multipart，files 重复七次。MicroMsg.db 只含 Contact(UserName, NickName)，MSG0.db 至 MSG5.db 各含 MSG(localId, StrTalker, CreateTime, IsSender, Type, StrContent)。时间按 UTC 整数秒，start、end 均包含端点。IsSender=1 为客服，Type=1 为文本。群会话标识以 @chatroom 结尾，入站文本首行包含成员标识、冒号和换行，成员经 Contact 映射。仅接受上述固定结构的明文文件。解析器禁用可信 schema，设只读、列数、字段长度和 SQLite 执行步数预算，拒绝视图、额外业务对象和重复文件名。每库最多 2 MiB，每批最多 2,000 条消息，单条最多 4,000 字。应在入口代理另设 multipart 总请求体上限。

[清洗规则](../app/cleaning.py) 先规范化全角和控制字符，再对同一份文本收集全部敏感区间。相交区间取并集，主因取优先级最高的标签。普通工作区只展示脱敏结果，批准写入和分发各自复核，禁止凭据、历史价格、空占位及危险指令进入下游。

| 级别 | 判决 | 合成正例或边界 |
| --- | --- | --- |
| 1 | 空白、系统和非文本消息丢弃 | 撤回系统标记会丢弃，询问如何撤销申请保留 |
| 2 | 密钥遮蔽 | 带令牌前缀的合成串，商品编码保留 |
| 3 | 证件遮蔽 | 证件号或带护照标识的号码，普通询问保留 |
| 4 | 银行卡遮蔽 | 按分隔数字串识别，明确的国际电话格式交给下一层 |
| 5 | 联系电话遮蔽 | 国际区号、分隔手机号，视频时间保留 |
| 6 | 邮箱遮蔽 | 包含加号的合成邮箱，收信流程保留 |
| 7 | 价格遮蔽 | 币种前后缀、报价上下文、千分位和中文金额，查询方法保留 |
| 8 | 重复转发丢弃 | ATLAS_FILTER_FORWARD=0 关闭该项 |
| 9 | 风险指令、待核实说明进入复核 | ATLAS_FILTER_REVIEW=0 关闭入站标签，发布仍拦截风险指令 |

第 8、9 级是补充假设。若手机号和金额同时匹配，主因记第 5 级，两处都遮蔽。入站命中较高优先级敏感项时允许进入脱敏待审区，不会自动发布。规则只能覆盖已识别格式，不能保证识别自然语言中的全部隐晦表达。

切段只比较同店同会话的相邻有效消息。299 秒和 300 秒同段，301 秒新段。连续同角色同发言人合并，重复话术只展示一次，原消息引用全部保留。合并后再次检查跨消息片段。最近完整问答作为编辑目标，允许补齐只有问题或只有回复的候选。问题有效计 20 分，回复有效计 35 分，回复字数每字 2 分封顶 25，完整问答每轮 10 分封顶 20，每类标签扣 10 分最多扣 30。置信度取质量分除以 100，用于筛选，不代表统计校准概率。

## 身份和接口

浏览器角色使用共享会话，内部服务通过 ATLAS_SERVICES_JSON 的令牌、name、shop_id 绑定。账号管理和密钥轮换按运维手册。服务名称可用仓库全称或对应项目编号。服务提交的 source 需与认证来源一致，入库由认证主体派生。显式跨店参数返回 403，其他店的资源 ID 统一返回 404。拒绝审计中的 request_id 对应 X-Request-ID。

| 主体 | 允许的业务入口 |
| --- | --- |
| admin | 全部业务入口，含单条原文和原文访问审计 |
| operator / reviewer | 导入、清洗批次、回流、列表和编辑、知识检索 |
| reviewer 额外能力 | 审核、撤回、失败重试、偏好标注及六类导出 |
| agent / visitor | agent 仅查发布知识，visitor 无工作台权限 |
| P01、P04 | 查询发布知识 |
| P06 | 查询知识、提交反馈、领取 RAG |
| P08、P09 | 只提交本服务的素材或转写 |
| P10 | 查询知识，领取 exam |
| P11 | 领取 ShareGPT、Alpaca、OpenAI、DPO |
| 其他服务 | 默认拒绝，服务清单只允许读取自身被授权的格式 |

- 列表 `GET /api/conversations` 支持 status、q、limit、offset。详情返回最近 100 条审核历史。保存 PUT 必传 revision、question、answer，category 可选。审核 POST 支持 approve、reject、revoke、retry，驳回和撤回需填写 reason。
- 批次摘要与明细分别使用 `GET /api/imports` 和 `GET /api/imports/{id}`。原文仅可从 `GET /api/raw/{raw_id}` 按条读取。清洗明细含主因、全部标签、物理分片和原始行引用。
- `GET /api/knowledge/search` 支持 q、product_id、scene、min_confidence、offset、limit，单页最多 100 条。结果包含文章及命中块 ID、片段、推荐回复、分类、置信度、模型空间、版本与发布时间。详情接口用于下游用前复核。空查询为已发布目录，非空查询按当前模型空间检索。
- `POST /api/conversations/{id}/preference` 接收 version 和 rejected。优选回答取同题当前批准版。拒绝相同或仅标点不同的回答、空串、敏感内容和重复标注。演示标注为 demo，审核员实际标注为 human。
- `GET /api/exports/{format}` 支持 product_id。同步导出上限 5,000 行、估算 16 MiB。X-Export-Id 关联清单，X-Export-Skipped 为未交付条数，含缺少标注的 DPO 样本。清单摘要为实际下载字节的 SHA-256，row 从 1 开始，CSV 不计表头。

| 格式 | 接收方可解析的内容 |
| --- | --- |
| sharegpt | JSON 数组，conversations 含 human/gpt 与 value，来源和版本在样本上 |
| alpaca | JSON 数组，instruction、output 和完整历史问答对，空补充字段省略 |
| openai | 每行一个 messages 对象，user 和 assistant 交替，来源按清单行号查 |
| rag | UTF-8 CSV，每行一个索引块，包含店铺、商品、文章、片段、版本，防止公式前缀执行 |
| dpo | JSON 数组，同问题 prompt、chosen、rejected、annotation 及标注人 |
| exam | JSON 数组，问题、参考答案、场景、置信度、文章与首块引用 |

多轮样本取最近八个完整问答对。交付前若发现脏轮次，隔离整条候选，避免拼接错位。清单只保存引用，不存一份可绕过撤回检查的下载文件。

## 嵌入模式和恢复

[向量适配器](../app/knowledge.py) 默认 ATLAS_EMBEDDING_MODE=local，中文相邻字组和英文词映射至 512 维本地特征空间，按归一化余弦、词面重合和连续短语综合排序。本地必须有词面证据以消除纯哈希碰撞。无语义模型时，纯同义改写可能漏召回。远端模式允许余弦达到 0.55 时补召回。文章全文保留，每块最多 512 字，最多 10 块。当前向量存 JSON，按发布指针筛选后在进程计算，相似度检索为线性扫描，尚无大规模索引性能结果。

显式选择 ATLAS_EMBEDDING_MODE=dashscope 时需通过部署侧配置 ATLAS_EMBEDDING_URL 和 DASHSCOPE_API_KEY。地址是对应工作空间以 /compatible-mode/v1/embeddings 结尾的 HTTPS 端点。请求采用 text-embedding-v3、1024 维和 float 格式。连接预算 3 秒，读写预算 8 秒，不跟随重定向，不转发环境代理。校验响应序号、维度、模型标识、零向量和非有限分量。异常只留受控错误，不记录授权头和响应正文。供应商调用可能收费，合成初始化固定走本地，测试未请求真实端点。

模型切换应在隔离升级窗口完成。先冻结写入，按店铺导出当前 ID 与版本清单，保存备份，再为目标环境显式选定模型。逐条核对已发布正文和在审草稿，保存并重新批准需要迁移的版本。按店铺核对发布总数、每条详情的 model、dimension、metric 及固定问题集首条命中结果，全部通过后切换流量。存在未迁移文章时，目录仍可读，带查询的检索跳过不兼容向量。迁移会产生新批准版本和新的下游验证需求，历史偏好不能自动套用。当前无无停机全量重建器，回退需恢复原环境快照和原编码模式。

## 一手资料和实现取舍

- 阅读 [Microsoft Presidio 的 AnonymizerEngine](https://github.com/microsoft/presidio/blob/main/presidio-anonymizer/presidio_anonymizer/anonymizer_engine.py) 中的 anonymize 与冲突处理。该项目采用 [MIT 许可](https://github.com/microsoft/presidio/blob/main/LICENSE)。它在替换前排序并解决重叠实体，本实现独立计算命中区间并取并集，标签取本地九级优先级，避免被手机号规则部分覆盖后残留卡号尾部。未复制源代码，也没有引入 NLP 模型依赖。
- 阅读 [LLaMA-Factory 的 converter.py](https://github.com/hiyouga/LLaMA-Factory/blob/main/src/llamafactory/data/converter.py) 的 SharegptDatasetConverter 和 AlpacaDatasetConverter，项目使用 [Apache-2.0 许可](https://github.com/hiyouga/LLaMA-Factory/blob/main/LICENSE)。其转换逻辑检查角色交替与轮次奇偶，并为排序数据拆出候选回复。本仓独立实现导出端约束，将 SFT 对话和同题偏好按稿件 ID 与版本关联，交给 P11 转换。未调用该项目训练。
- [阿里云百炼同步文本向量接口](https://help.aliyun.com/zh/model-studio/text-embedding-synchronous-api) 用于核对请求结构、维度、编码格式和端点。外部接口的真实配额、网络与性能未验证。
- [SQLite 官方安全指引](https://www.sqlite.org/security.html) 用于确定不受信文件的读取约束。附加了本项目的静态表名、结构和大小限制，禁止解析真实客户聊天库。

## 运维与剩余风险

- 示例和回归测试仅使用合成分库。正式实例只允许使用获准的明文导出，上传前按商品分批并移除不必要的个人信息。原文以明文进入受限数据库表，触发器不能约束拥有删表或改触发器权限的所有者。部署前需区分迁移、备份和运行身份，禁止运行身份持有表所有权，原始层只授予必要的读取和插入权限。数据库卷、备份和传输应由部署设施加密，禁止把原始库复制到日常开发环境。
- 每次原文读取按管理员、店铺、原文 ID 和请求号核账。备份恢复应在隔离环境禁用对外 API，授权人员按批次复核可访问范围与原始层触发器后才能开放。销毁隔离演示库时按运维手册核对独立卷及备份清单，经授权后整卷清退并保留处置凭证。当前没有自动执行保留期限的清退任务，也没有按客户逐条销毁的入口。
- 网关和 HTTP 访问日志应禁记查询串、请求体、响应体和认证头，尤其是 q 参数。业务审核流水只留动作和裁剪后的理由。供应商失败可按稿件 ID、版本、index_status 和 index_error 排查。
- 每批独立分段，跨批重复原文能识别，迟到消息不会自动重排已发布段。服务接收端需在消费时复核 P02 版本或清单。未提供向已领取方自动发送撤销回执的通道。

## 验收记录

2026-12-28 在 Python 3.12.16 和隔离 SQLite 上执行。工作区先加载统一工具环境，再在本仓执行 `pytest -q tests/test_domain*.py`，结果 **55 passed in 32.88s**。随后执行 `ATLAS_EMBEDDING_MODE=local pytest -q --tb=short`，当时本仓 **64 passed in 33.02s**，包含通用访问控制和独立验收用例。pytest-asyncio 提示默认异步 fixture 作用域将调整。测试使用合成数据、FastAPI TestClient、临时数据库、独立浏览器会话和受控 HTTP 传输替身。

| 验收项 | 入口、关键实现与复现证据 | 实测结果及未验证范围 |
| --- | --- | --- |
| P02-01 / E01 | [七库读取与原始写入](../app/shards.py) 的 read_shards、import_batch、insert_unique。[实测](../tests/test_domain_pipeline.py) 上传完整包、缺失包、损坏库、同秒群聊和精确时间范围 | 跨库重复、并行重放、只读触发器、角色和跨店拒绝通过。未导入真实聊天库 |
| P02-02 / E01 | [九级规则](../app/cleaning.py) 的 clean、safe。[独立注入](../tests/test_domain_pipeline.py) 对各级正反例、重叠和三道边界分别断言 | 初测发现带国际区号的手机号被归为银行卡，已按明确电话格式修正，回归通过。未知语言和混淆格式无完整覆盖证明 |
| P02-03 | [分段与提炼](../app/cleaning.py) 的 segments、summarize、classify、quality。[窗口测试](../tests/test_domain_pipeline.py) 对照 299、300、301 秒及不同发言人 | 分别得到 1、1、2 段，引用和合并后再脱敏通过。未实现跨批迟到事件自动重排 |
| P02-04 / E02、E05、E06 | [审核状态机](../app/review_flow.py) 与 [并行写入测试](../tests/test_domain_workflow.py)。两个登录态同时批准同一修订，再修改、发布和撤回 | 一次成功一次 409，数据库只有一套文章和片段。旧清单受影响行可回查。未实测 PostgreSQL 并行锁 |
| P02-05 / E02 | [分发实现](../app/distribution.py) 与 [逐格式解析](../tests/test_domain_workflow.py)。实际读回六类文件、逐行摘要核对、偏好冲突与 CSV 公式样本 | 合成基线每种 10 行，撤回其中一篇后既有六份清单各 1 行失效，新 DPO 为 9 行。未运行外部训练或上传文件 |
| P02-06 / E03、E05 | [向量及检索](../app/knowledge.py) 与 [索引故障测试](../tests/test_domain_index.py)。检查本地两店首条、文章和题源版本、乱序响应、超时、过期接管、长文分块及撤回竞争 | 本地模式和 HTTP 契约通过。外部 text-embedding-v3 真实调用、容量及延迟指标未验证 |
| P02-07 / E07 | [回流与授权](../app/domain.py) 的 ingest、verify_scope。[服务身份矩阵](../tests/test_domain_workflow.py) 以多套合成服务令牌验证来源、版本、伪造来源、越权和同版异文 | P06、P08、P09 的 P02 接收端测试通过，未在本轮独立启动其他产品实测分布式调用 |

本记录只对上述命令执行时的代码和数据负责。浏览器录制、跨仓部署、外部推理、正式库升级、加密备份恢复与大规模性能均需独立证据。
