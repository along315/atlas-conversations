# f-261228-atlas-conversations · 对话数据工坊

把经授权的聊天导出转换为可检索、可追溯、可撤回的知识。运营可以逐条查看清洗原因、修订草稿并复核后再向其他系统发布。

## 首次部署

使用 [Compose 脚本](../../docs/QUICKSTART.md) 时空库可自动建表。需要分离建表权限的正式环境可先由数据库管理员准备独立 PostgreSQL 17、vector 扩展和应用角色。再由目标表所有者在空库执行下列 SQL 文件。命令通过本机 libpq 的 PGHOST、PGDATABASE、PGUSER 和受限凭据文件选择目标。

```bash
psql -X -v ON_ERROR_STOP=1 -f versions/f-261228-atlas-conversations/ddl.sql
python -m app.schema_check
```

运行检查前将 `DATABASE_URL` 设置为同一数据库的 SQLAlchemy 连接地址。核对成功后设置 `ATLAS_BOOTSTRAP_SCHEMA=0`。SQL 文件与自动建表二选一。脚本以事务执行，遇到已存在的表会停止，不能用于覆盖旧库。应用首次启动时第三方组件可另行维护自身的检查点结构。

## 业务初始化与升级

在导入页面选用结构兼容的合规 SQLite 文件，或通过 /api/ingest 登记已授权的问答。审核人员保存草稿、发布后，在检索和导出中核对条目及来源版本。

本次为首个独立版本，没有生产数据回填。测试样本通过 `app.bootstrap --seed` 在受控空库中生成。真实账号和口令不随脚本分发。保留原版本与业务卷，升级前运行备份并在新卷恢复验证。发生不兼容时停止写入，在隔离恢复实例上核对账号、店铺、角色、文件和未完成任务，确认后再切换流量。

[接口结构](../../docs/API.md) · [实测与限制](../../docs/VERIFICATION.md)
