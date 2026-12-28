-- PostgreSQL 增量升级，适用于已完成旧版首次建库的实例。先核对备份和迁移角色权限。
-- 仅新增候选、审核记录、检索空间及附加向量，无需回填原始层、工作稿和已发布快照。
BEGIN;
CREATE TABLE knowledge_extractions (
    draft_id VARCHAR NOT NULL,
    base_article_id VARCHAR NOT NULL,
    base_revision INTEGER NOT NULL,
    base_version INTEGER NOT NULL,
    status VARCHAR NOT NULL,
    attempt INTEGER NOT NULL,
    lease_until DOUBLE PRECISION NOT NULL,
    mode VARCHAR NOT NULL,
    model VARCHAR NOT NULL,
    scene VARCHAR NOT NULL,
    customer_script VARCHAR NOT NULL,
    recommended_reply VARCHAR NOT NULL,
    confidence DOUBLE PRECISION,
    evidence JSON NOT NULL,
    error VARCHAR NOT NULL,
    requested_by VARCHAR NOT NULL,
    reviewer VARCHAR,
    reason VARCHAR NOT NULL,
    accepted_version INTEGER,
    published_version INTEGER,
    created_at VARCHAR NOT NULL,
    updated_at VARCHAR NOT NULL,
    id VARCHAR NOT NULL,
    shop_id VARCHAR NOT NULL,
    PRIMARY KEY (id),
    UNIQUE (shop_id, draft_id, base_revision),
    UNIQUE (shop_id, draft_id, accepted_version)
);
COMMENT ON TABLE knowledge_extractions IS '由已审知识版本生成的结构化候选和人工复核凭证';
COMMENT ON COLUMN knowledge_extractions.base_revision IS '发起时工作稿修订号，编辑或撤销后旧候选失效';
COMMENT ON COLUMN knowledge_extractions.accepted_version IS '审核通过时拟发布的批准版本，未通过为空';
COMMENT ON COLUMN knowledge_extractions.published_version IS '索引完成后实际发布的版本，失败或未发布为空';
CREATE TABLE knowledge_search_spaces (
    revision INTEGER NOT NULL,
    active_mode VARCHAR,
    target_mode VARCHAR,
    lease_until DOUBLE PRECISION NOT NULL,
    error VARCHAR NOT NULL,
    updated_at VARCHAR NOT NULL,
    id VARCHAR NOT NULL,
    shop_id VARCHAR NOT NULL,
    PRIMARY KEY (id),
    UNIQUE (shop_id)
);
CREATE TABLE knowledge_chunk_vectors (
    chunk_id VARCHAR NOT NULL,
    model VARCHAR NOT NULL,
    dimension INTEGER NOT NULL,
    metric VARCHAR NOT NULL,
    vector JSON NOT NULL,
    created_at VARCHAR NOT NULL,
    id VARCHAR NOT NULL,
    shop_id VARCHAR NOT NULL,
    PRIMARY KEY (id),
    UNIQUE (shop_id, chunk_id, model, dimension, metric)
);
COMMENT ON TABLE knowledge_search_spaces IS '按店铺控制当前向量空间及可续建的目标空间';
COMMENT ON TABLE knowledge_chunk_vectors IS '保留原始索引并存储同一生效片段的额外模型向量';
COMMIT;
-- 回退先暂停提炼与审核写入，待在途请求结束，再回退应用。保留三张新表。回退前确认旧服务使用的模型与已发布片段主向量兼容。
-- 若运维要求回退结构，先备份再以迁移角色将表改名归档，禁止直接删除复核证据。
-- ALTER TABLE knowledge_extractions RENAME TO knowledge_extractions_archive;
-- ALTER TABLE knowledge_search_spaces RENAME TO knowledge_search_spaces_archive;
-- ALTER TABLE knowledge_chunk_vectors RENAME TO knowledge_chunk_vectors_archive;
-- 再次上线时先在维护窗口恢复归档表原名并核对列与唯一约束，已恢复的库不要重复执行建表。
