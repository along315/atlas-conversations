# HTTP 接口索引

以下列表从应用路由生成。参数、请求结构和响应类型请导入 [OpenAPI 文档](openapi.json)。接口按会话授权，未登录返回 401，无操作权限时返回 403。浏览器修改请求须来自允许的来源，凭据不要放入 URL。

| 方法 | 路径 | 处理说明 |
|---|---|---|
| GET | `/health` | 无参数，检查数据库连通性后返回状态字典，数据库异常使探针失败 |
| POST | `/api/auth/login` | 校验 Login、Request 来源和 Session，给 Response 设置 Cookie，返回身份字典，失败抛 401 或 429 |
| POST | `/api/auth/logout` | 从 Request 读取令牌，在 Session 和 Response 同时撤销，返回状态字典，数据库异常回滚 |
| GET | `/api/auth/me` | 返回 Actor 身份字典，身份缺失由依赖抛 401 |
| GET | `/api/audit` | 按 Actor 店铺从 Session 分页读取审计，返回字典，越权或页码无效抛 403 或 422 |
| POST | `/api/imports/demo` | 以 Session、Actor 及 Window 生成合成分库并真实导入，返回批次 dict，窗口非法抛 HTTPException |
| POST | `/api/imports/sqlite` | 校验 Session、Actor、七个 UploadFile 及整数秒区间，返回批次 dict，重复文件、超限或格式错误抛 HTTPException |
| GET | `/api/imports` | 按 Session、Actor 和分页整数查询批次摘要，返回 dict，数据库错误透传 |
| GET | `/api/imports/{identifier}` | 凭批次 ID 字符串、Session 和 Actor 读取脱敏结果，返回 dict，越界或不存在抛 HTTPException |
| GET | `/api/raw/{identifier}` | 按原始记录 ID 字符串、Session 和管理员 Actor 单条读取并留痕，返回 dict，禁止越界并抛 HTTPException |
| POST | `/api/ingest` | 将 Feedback 按 Session、Actor 的店铺与来源版本去重，返回待审 ID 等 dict，同版本异文抛 HTTPException |
| GET | `/api/conversations` | 按 Session、Actor、可选状态和关键字字符串及分页整数查工作台，返回 dict，数据库错误透传 |
| GET | `/api/conversations/{identifier}` | 以 ID 字符串、Session、Actor 读取工作稿与历史 dict，目标不在范围抛 HTTPException |
| PUT | `/api/conversations/{identifier}` | 使用 ID 字符串、Edit、Session 和 Actor 保存新草稿，返回 dict，冲突及越界抛 HTTPException |
| POST | `/api/conversations/{identifier}/review` | 校验 ID 字符串、Verdict、Session 和审核 Actor 后执行审批，返回 dict，冲突或越界抛 HTTPException |
| POST | `/api/conversations/{identifier}/preference` | 按 ID 字符串、Annotation、Session、Actor 对发布版标注偏好，返回 dict，重复、越界或无效对照抛 HTTPException |
| GET | `/api/knowledge/search` | 按 Session、Actor、问句/商品/场景字符串、置信度浮点及分页整数检索，返回 dict，嵌入失败抛 HTTPException |
| GET | `/api/knowledge/{identifier}` | 按 ID 字符串、Session、Actor 复核知识当前版本，返回 dict，已撤回或越界抛 HTTPException |
| GET | `/api/exports` | 按 Session、Actor、分页整数查看历史交付影响，返回 dict，数据库错误透传 |
| GET | `/api/exports/{kind}` | 用格式字符串、Session、Actor 和可选商品字符串创建文件 Response，超限或越权抛 HTTPException |
