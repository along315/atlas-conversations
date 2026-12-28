# 对话数据工坊

把经授权的聊天导出转换为可检索、可追溯、可撤回的知识。运营可以逐条查看清洗原因、修订草稿并复核后再向其他系统发布。

[查看实机操作视频 · 27.5 秒](docs/media/walkthrough.mp4)　[五轮复审与复验](docs/RELEASE.md)　[快速启动](docs/QUICKSTART.md)　[接口清单](docs/API.md)　[工程实现](docs/ENGINEERING.md)　[验收记录](docs/VERIFICATION.md)

![对话数据工坊的操作工作台](docs/media/overview.png)

## 运行自己的实例

需要 Linux、Bash、Docker Engine 和 Compose 插件、Buildx、Python 3、OpenSSL、GNU coreutils 与 flock。公开仓库可以直接克隆。Docker 会构建前后端并准备 PostgreSQL，首次启用 CLI 时会下载本地模型。无需在宿主机安装 Node 或单独维护 PostgreSQL。

```bash
git clone https://github.com/along315/atlas-conversations.git
cd atlas-conversations
./scripts/atlas.sh up
./scripts/atlas.sh admin owner shop-a 管理员
./scripts/atlas.sh status
curl -fsS http://127.0.0.1:8612/health
```

打开 [本机工作台](http://127.0.0.1:8612/)，使用刚创建的账号和交互输入的口令登录。默认仅监听回环地址。远程部署需要 HTTPS 代理，按[正式部署与恢复](docs/QUICKSTART.md)初始化。

## 从一条手工问答发布本店知识

1. 运营或管理员打开「审核工作台」→「登记回流」，来源选「人工录入」，商品编码填 `GARDEN-PASS`，来源编号填 `garden-guide-01`，来源版本填 `1`。无需先准备 SQLite 文件。
2. 问题填“植物园通行证如何激活？”，回流内容填“在植物园入口扫码激活。”，点击「提交待审」。在待审条目核对商品和来源。若正文有误，先修改并保存草稿。
3. 由审核员或管理员「批准发布」，确认出现生效版本。进入「知识检索」，商品仍填 `GARDEN-PASS`，检索“激活”，核对回复和版本。索引失败先排查配置，再选「重试索引」，无需重新录入。
4. 手工发布默认使用本地字组向量。可另用文字 CLI 提炼已发布内容，候选仍须复核。本机语义检索需另装 `bge-m3:latest` 并设置 `ATLAS_EMBEDDING_MODE=ollama`。若用 DashScope，单独配置 `ATLAS_EMBEDDING_MODE=dashscope`、嵌入端点及服务凭据。单轮问答可用于检索，多轮训练和偏好导出另需相应样本与标注。

## 语料提炼与索引切换

对话降噪和审核继续保留，模型提炼的候选必须再审。可为同一批已发布知识构建 BGE-M3 向量，分批重建和核查版本。

导入仅支持已获授权且符合结构的明文导出。历史已下载的训练批次要按下游留存规则处理。

[业务复核](docs/BUSINESS_REVIEW.md) · [页面复核](docs/FRONTEND_REVIEW.md) · [部署与账号](docs/DEPLOYMENT_REVIEW.md) · [升级和回退](docs/UPGRADE.md) · [就绪检查](docs/READINESS.md)

下图来自本机 HTTPS 配置，使用独立空库创建管理员后登录。没有导入演练数据。部署时先用 `/health` 确认进程存活，再检查 `/ready` 和管理员接口 `/api/admin/readiness`。上游凭据及模型效果另行验收。

![对话数据工坊首次登录](docs/media/production.png)

## 复现视频中的案例

在另一份全新克隆的仓库目录里运行下面的命令。若本机已运行当前项目，先停止前一实例或在首次启动时加上 `--port 新端口`。样本只写入全新的本机验收库，不能导入已经创建管理员的实例。

```bash
./scripts/atlas.sh up --offline
./scripts/atlas.sh seed --prompt
./scripts/atlas.sh status
```

用 `admin-a` 和刚设置的样本口令登录。B 店账号为 `admin-b`，两店数据彼此隔离。录制使用合成数据和显式离线的模型配置。

1. 在「审核工作台」选择「登记回流」，填入商品编码 `TRAVEL-01`、唯一来源编号、行前提醒问题和含合成旧报价与示例邮箱的回复。
2. 提交待审，对照左侧脱敏对话中的「[价格]」「[邮箱]」标记，核对原始金额和邮箱未出现在审核消息中。
3. 将推荐回复修订为「请打开订单中心的行前提醒。记得核对出发时间和准备事项。」，保存草稿并检查新版本。

演示仅新增本次待审草稿。本次问答随草稿更新，尚未批准，不能进入检索和训练下游。

[打开或下载 MP4](docs/media/walkthrough.mp4) · [重跑浏览器场景](e2e/README.md)

![对话数据工坊的案例结果](docs/media/result.png)

## 技术栈与调用链

| 层次 | 实现 |
|---|---|
| 浏览器 | React 19、TypeScript、Vite、Node.js 22 构建，依赖见 [package-lock.json](web/package-lock.json) |
| 应用 | Python 3.12、FastAPI、SQLAlchemy、psycopg、httpx、Argon2，会话与页面同源 |
| 数据 | PostgreSQL 17、pgvector，独立数据库与文件卷。SQLite 用于隔离回归 |
| 专项依赖 | SQLite 只读导入、JSONL/CSV、向量索引、可选 text-embedding-v3 |
| 模型 | Ollama CLI 默认使用 `qwen2.5:3b`，也支持兼容 Chat Completions 的 AppKey |
| 发布 | Docker 多阶段构建、非 root 运行、Compose 健康检查、GitHub Actions |

```mermaid
flowchart LR
    A["分库读取与去重"] --> B["清洗、合并和人工审核"] --> C["版本索引与六类导出"]
    B --> D["本店业务记录与审计"]
```

同一来源的重复写入和敏感字段清洗由规则校验。离线检索使用字组向量，外部嵌入服务需单独配置。文本 CLI 与向量模型是不同的调用路径。

模型参数存放在本机 `runtime.env`。使用 AppKey 时，先执行 `./scripts/atlas.sh init --mode appkey --model 模型名`，通过安全编辑器设置 `ATLAS_LLM_BASE_URL` 和 `ATLAS_LLM_APPKEY`，再执行 `./scripts/atlas.sh up`。已有实例直接编辑原配置。禁止提交密钥。详见[模型接入和失败语义](docs/MODELS.md)。

## 执行脚本

| 命令 | 作用 |
|---|---|
| `./scripts/verify-release.sh fresh` | 用正式配置从版本 SQL 建立独立空库，检查两店权限、会话与本仓业务 |
| `./scripts/verify-release.sh upgrade` | 通过 Git 历史恢复上版结构，带数据升级并执行相同检查 |
| `./scripts/atlas.sh account create editor shop-a operator 运营` | 交互创建独立岗位账号 |
| `./scripts/atlas.sh account revoke editor shop-a operator` | 撤销该账号已有会话 |
| `./scripts/atlas.sh config` | 校验配置，不输出完整密钥 |
| `./scripts/atlas.sh test` | 构建页面并在隔离容器中运行后端测试 |
| `./scripts/atlas.sh logs app` | 查看近期应用日志 |
| `./scripts/atlas.sh backup` | 短暂停止业务，备份数据库和文件卷 |
| `./scripts/atlas.sh restore 备份目录 restore-check` | 在新项目和空卷里恢复，不覆盖原实例 |
| `./scripts/atlas.sh down` | 停止本仓容器，保留数据卷 |

直接开发可先安装[系统依赖](docs/OPERATIONS.md)，再运行以下命令。前端构建结果由 FastAPI 托管。

```bash
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements-dev.txt
python -m pytest -q
(cd web && npm ci && npm run build)
```

## 交付范围

接入真实材料前应明确授权和保留期限，限制原文权限并加密备份。系统不读取聊天客户端的账户、密钥或加密数据库。已被其他系统下载的数据需要下游配合失效。

- [产品目标与权限](docs/PRODUCT.md) · [分项验收设计](docs/DELIVERY.md) · [前端版本说明](web/docs/features/README.md)
- [后端版本与建库](versions/f-261228-atlas-conversations/update.md) · [OpenAPI 文件](docs/openapi.json) · [运维手册](docs/OPERATIONS.md)
- 可选关联仓库　[智能商品顾问](https://github.com/along315/atlas-advisor) · [多模态素材库](https://github.com/along315/atlas-assets) · [直播切片](https://github.com/along315/atlas-clips) · [销售训练营](https://github.com/along315/atlas-coach) · [模型训练与对齐](https://github.com/along315/atlas-tuning)
- 实现参考　[presidio](https://github.com/microsoft/presidio) · [LLaMA-Factory](https://github.com/hiyouga/LLaMA-Factory)。具体采用范围和取舍见[工程说明](docs/ENGINEERING.md)。
