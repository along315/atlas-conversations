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

对话降噪和审核继续保留，模型提炼的候选必须再审。可为同一批已发布知识构建 BGE-M3 向量，分批重建和核查版本。导入仅支持已获授权且符合结构的明文导出。历史已下载的训练批次要按下游留存规则处理。

从 `0f2cc6bf40` 更新时，先在隔离副本执行 `./scripts/verify-release.sh upgrade`。具体见[数据迁移与回退](../../docs/UPGRADE.md)。更新后需重新登录。首次运行自己的商品请按 [README](../../README.md) 操作，合成样本只允许独立演练空库。

[接口结构](../../docs/API.md) · [业务复核](../../docs/BUSINESS_REVIEW.md) · [页面复核](../../docs/FRONTEND_REVIEW.md) · [实测与限制](../../docs/VERIFICATION.md)
