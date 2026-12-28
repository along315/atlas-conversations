# 对话数据工坊五轮复审与复验

## 本轮变更

**语料提炼与索引切换**　对话降噪和审核继续保留，模型提炼的候选必须再审。可为同一批已发布知识构建 BGE-M3 向量，分批重建和核查版本。

联调检验两店知识入库、查询和撤回。针对真实模型的提炼结果保留来源和复审门槛，未通过结构校验的结果不得发布。分库导入仅针对有授权的明文导出。

### 真实模型复验

早先业务测试曾遇到结构不合格和候选证据校验错误。诊断时还出现商品类别推断错误，现对场景短语、数量和新增语句逐项核查。只保留受控的错误类别，不在日志中写入完整原始对话。词面校验无法取代人工复核。

以本机 qwen2.5:3b 从合成的夜航灯咨询中提炼阅读模式问答。已核对唯一的客服原文引用，人工复核后发布第 2 版。另用 BGE-M3 建立 1024 维索引、执行语义召回并切回本地检索。本次在仅绑定回环地址的 11544 端口运行两套本地权重。向量验收用例限定这个测试端口，请先在隔离实例中准备好两套权重。

```bash
ATLAS_LLM_LIVE=1 ATLAS_LLM_MODE=cli ATLAS_LLM_MODEL=qwen2.5:3b \
  OLLAMA_HOST=http://127.0.0.1:11544 python -m pytest -q \
  tests/test_business_evolution.py::test_live_business_extraction \
  tests/test_business_evolution.py::test_live_bge_rebuild
```

## 核对方法

| 轮次 | 复核内容 | 入口 |
|---|---|---|
| 1 | 逐条核对需求、已实现路径、前置条件和明确限制 | [产品目标](PRODUCT.md) · [业务复核](BUSINESS_REVIEW.md) |
| 2 | 分开验证新店资料与样例数据，检查页面和实际接口 | [前端复核](FRONTEND_REVIEW.md) · [操作记录](VERIFICATION.md) |
| 3 | 校验店铺权限、异常处理、服务依赖与错误状态 | [部署复核](DEPLOYMENT_REVIEW.md) · [就绪条件](READINESS.md) |
| 4 | 隔离容器安装及从上一版本数据库升级，验证回退前提 | [升级手册](UPGRADE.md) · [验收程序](../acceptance/verify_release.py) |
| 5 | 重跑仓内测试、前端构建与浏览器流程，核对截图和版本 | [回归记录](VERIFICATION.md) · [录制流程](../e2e/case.py) |

## 本地复验结果

- Python 3.12 常规测试通过 185 项，另有 7 项需要显式开启环境或模型。常规计数不含这些专项。Node.js 22 通过 TypeScript 检查和 Vite 生产构建。
- 两次独立容器检查分别以新库和上版库启动，检查正式模式、空店业务和账号隔离。检查脚本使用临时 PostgreSQL 17 数据库，不连接部署数据库。升级复测需要完整 Git 历史。
- 使用本机 HTTPS、全新库和首个管理员，经 Chrome 登录、读取管理诊断、检查 390 像素窄屏、退出会话。[空店实拍](media/production.png)与[合成案例录屏](media/walkthrough.mp4)来自不同实例。
- **空店就绪结果**　已满足默认启用能力的本地就绪条件。仅配置时启用的可选服务需另行检查。

从仓库根目录执行下列命令。需要可用的 Docker Engine、Buildx、Bash、OpenSSL 与镜像源。先检查环境资源，重复执行会重新构建镜像和创建临时数据库。

```bash
./scripts/verify-release.sh fresh
./scripts/verify-release.sh upgrade
```

[模型配置](MODELS.md)提供 CLI 与 AppKey 的接入方式。[快速启动](QUICKSTART.md)说明端口、账号和运行脚本。[接口明细](API.md)用于核对输入输出。

## 部署边界

导入仅支持已获授权且符合结构的明文导出。历史已下载的训练批次要按下游留存规则处理。 本次仅使用隔离环境、合成数据和授权的本机模型。上线前应在目标环境验证受信任证书、访问控制、备份还原、模型授权和真实并发容量。
