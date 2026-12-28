-- PostgreSQL 17 首次部署基线，需在独立空库执行。重复执行会回滚，禁止覆盖已有表。

BEGIN;

CREATE TABLE atlas_accounts (
    id VARCHAR(64) NOT NULL,
    username VARCHAR(100) NOT NULL,
    name VARCHAR(120) NOT NULL,
    shop_id VARCHAR(100) NOT NULL,
    role VARCHAR(24) NOT NULL,
    password_hash VARCHAR(255) NOT NULL,
    enabled BOOLEAN NOT NULL,
    PRIMARY KEY (id),
    UNIQUE (username)
);

CREATE TABLE atlas_audit (
    id VARCHAR(40) NOT NULL,
    shop_id VARCHAR(100) NOT NULL,
    user_id VARCHAR(128) NOT NULL,
    action VARCHAR(160) NOT NULL,
    resource VARCHAR(512) NOT NULL,
    detail JSON NOT NULL,
    created_at BIGINT NOT NULL,
    PRIMARY KEY (id)
);

CREATE INDEX ix_atlas_audit_shop_id ON atlas_audit (shop_id);

CREATE TABLE atlas_login_rate (
    key VARCHAR(64) NOT NULL,
    hits INTEGER NOT NULL,
    until BIGINT NOT NULL,
    PRIMARY KEY (key)
);

CREATE INDEX ix_atlas_login_rate_until ON atlas_login_rate (until);

CREATE TABLE raw_chats (
    fingerprint VARCHAR NOT NULL,
    shard VARCHAR NOT NULL,
    source_id VARCHAR NOT NULL,
    conversation VARCHAR NOT NULL,
    sender VARCHAR NOT NULL,
    role VARCHAR NOT NULL,
    timestamp INTEGER NOT NULL,
    text TEXT NOT NULL,
    id VARCHAR NOT NULL,
    shop_id VARCHAR NOT NULL,
    PRIMARY KEY (id),
    UNIQUE (shop_id, fingerprint)
);

CREATE OR REPLACE FUNCTION atlas_raw_guard() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN RAISE EXCEPTION 'raw_chats 仅可追加'; END; $$;

CREATE TRIGGER raw_no_change BEFORE UPDATE OR DELETE ON raw_chats FOR EACH ROW EXECUTE FUNCTION atlas_raw_guard();

CREATE TABLE conversation_imports (
    at VARCHAR NOT NULL,
    read INTEGER NOT NULL,
    inserted INTEGER NOT NULL,
    duplicates INTEGER NOT NULL,
    filtered INTEGER NOT NULL,
    created INTEGER NOT NULL,
    items JSON NOT NULL,
    id VARCHAR NOT NULL,
    shop_id VARCHAR NOT NULL,
    PRIMARY KEY (id)
);

CREATE INDEX ix_import_shop_at ON conversation_imports (shop_id, at);

CREATE TABLE staging_conversations (
    source VARCHAR NOT NULL,
    external_id VARCHAR NOT NULL,
    source_version VARCHAR NOT NULL,
    payload_digest VARCHAR NOT NULL,
    product_id VARCHAR NOT NULL,
    status VARCHAR NOT NULL,
    revision INTEGER NOT NULL,
    version INTEGER NOT NULL,
    published_version INTEGER,
    question VARCHAR NOT NULL,
    answer VARCHAR NOT NULL,
    category VARCHAR NOT NULL,
    quality INTEGER NOT NULL,
    flags JSON NOT NULL,
    messages JSON NOT NULL,
    raw_ids JSON NOT NULL,
    reviewer VARCHAR,
    reason VARCHAR NOT NULL,
    updated_at VARCHAR NOT NULL,
    index_status VARCHAR NOT NULL,
    index_error VARCHAR NOT NULL,
    published_at VARCHAR,
    lease_until DOUBLE PRECISION NOT NULL,
    id VARCHAR NOT NULL,
    shop_id VARCHAR NOT NULL,
    PRIMARY KEY (id),
    UNIQUE (shop_id, source, external_id, source_version)
);

CREATE INDEX ix_draft_shop_status ON staging_conversations (shop_id, status, updated_at);

CREATE INDEX ix_draft_shop_product ON staging_conversations (shop_id, product_id, published_version);

CREATE TABLE conversation_reviews (
    draft_id VARCHAR NOT NULL,
    revision INTEGER NOT NULL,
    version INTEGER NOT NULL,
    action VARCHAR NOT NULL,
    actor VARCHAR NOT NULL,
    at VARCHAR NOT NULL,
    reason VARCHAR NOT NULL,
    id VARCHAR NOT NULL,
    shop_id VARCHAR NOT NULL,
    PRIMARY KEY (id),
    UNIQUE (shop_id, draft_id, revision)
);

CREATE TABLE knowledge_articles (
    draft_id VARCHAR NOT NULL,
    version INTEGER NOT NULL,
    question VARCHAR NOT NULL,
    recommended_reply VARCHAR NOT NULL,
    scene VARCHAR NOT NULL,
    confidence DOUBLE PRECISION NOT NULL,
    script JSON NOT NULL,
    reviewer VARCHAR NOT NULL,
    published_at VARCHAR NOT NULL,
    source VARCHAR NOT NULL,
    source_version VARCHAR NOT NULL,
    conversation_id VARCHAR NOT NULL,
    id VARCHAR NOT NULL,
    shop_id VARCHAR NOT NULL,
    PRIMARY KEY (id),
    UNIQUE (shop_id, draft_id, version)
);

CREATE TABLE knowledge_chunks (
    article_id VARCHAR NOT NULL,
    position INTEGER NOT NULL,
    text VARCHAR NOT NULL,
    model VARCHAR NOT NULL,
    dimension INTEGER NOT NULL,
    metric VARCHAR NOT NULL,
    vector JSON NOT NULL,
    id VARCHAR NOT NULL,
    shop_id VARCHAR NOT NULL,
    PRIMARY KEY (id),
    UNIQUE (shop_id, article_id, position)
);

CREATE TABLE conversation_preferences (
    article_id VARCHAR NOT NULL,
    rejected VARCHAR NOT NULL,
    annotation VARCHAR NOT NULL,
    actor VARCHAR NOT NULL,
    at VARCHAR NOT NULL,
    id VARCHAR NOT NULL,
    shop_id VARCHAR NOT NULL,
    PRIMARY KEY (id),
    UNIQUE (shop_id, article_id)
);

CREATE TABLE conversation_exports (
    at VARCHAR NOT NULL,
    format VARCHAR NOT NULL,
    digest VARCHAR NOT NULL,
    samples JSON NOT NULL,
    id VARCHAR NOT NULL,
    shop_id VARCHAR NOT NULL,
    PRIMARY KEY (id)
);

CREATE INDEX ix_export_shop_at ON conversation_exports (shop_id, at);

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

CREATE TABLE atlas_sessions (
    digest VARCHAR(64) NOT NULL,
    user_id VARCHAR(64) NOT NULL,
    expires BIGINT NOT NULL,
    PRIMARY KEY (digest),
    FOREIGN KEY(user_id) REFERENCES atlas_accounts (id) ON DELETE CASCADE
);

CREATE INDEX ix_atlas_sessions_user_id ON atlas_sessions (user_id);

CREATE INDEX ix_atlas_sessions_expires ON atlas_sessions (expires);

COMMIT;
