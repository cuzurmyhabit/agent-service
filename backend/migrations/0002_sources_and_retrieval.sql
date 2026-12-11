-- 0002 repositories, immutable snapshots & source versions, artifact revisions,
-- command receipts (idempotency), durable job queue, and the rag chunk index.

CREATE TABLE app.repositories (
    id            uuid PRIMARY KEY,
    display_name  text NOT NULL CHECK (length(display_name) BETWEEN 1 AND 100),
    source_path   text NOT NULL UNIQUE,
    created_at    timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE app.snapshots (
    id                uuid PRIMARY KEY,
    repository_id     uuid NOT NULL REFERENCES app.repositories(id),
    commit            text NOT NULL CHECK (commit ~ '^[0-9a-f]{40}$'),
    source_tree_hash  text NOT NULL CHECK (source_tree_hash ~ '^[0-9a-f]{64}$'),
    created_at        timestamptz NOT NULL DEFAULT now(),
    index_status      text NOT NULL DEFAULT 'not_indexed'
                      CHECK (index_status IN ('not_indexed','queued','indexing','ready','failed')),
    included_files    integer NOT NULL,
    included_bytes    bigint NOT NULL,
    excluded          jsonb NOT NULL DEFAULT '[]'::jsonb,
    UNIQUE (repository_id, commit)
);

-- Monotonic creation order for ArtifactRevision.created_seq (parents must be older).
CREATE SEQUENCE app.artifact_seq;

CREATE TABLE app.artifact_revisions (
    id                       uuid PRIMARY KEY,
    entity_id                uuid NOT NULL,
    artifact_kind            text NOT NULL CHECK (artifact_kind IN ('source','evidence','hypothesis','experiment','observation','patch','approval')),
    revision                 integer NOT NULL CHECK (revision >= 1),
    created_seq              bigint NOT NULL UNIQUE DEFAULT nextval('app.artifact_seq'),
    content_hash             text NOT NULL CHECK (content_hash ~ '^[0-9a-f]{64}$'),
    dependency_artifact_ids  uuid[] NOT NULL DEFAULT '{}',
    dependencies_complete    boolean NOT NULL,
    created_at               timestamptz NOT NULL DEFAULT now(),
    UNIQUE (entity_id, revision)
);

CREATE TABLE app.source_versions (
    id                     uuid PRIMARY KEY,
    snapshot_id            uuid NOT NULL REFERENCES app.snapshots(id),
    logical_key            text NOT NULL,
    path                   text NOT NULL,
    content_hash           text NOT NULL CHECK (content_hash ~ '^[0-9a-f]{64}$'),
    kind                   text NOT NULL CHECK (kind IN ('code','test','document','config','log')),
    byte_size              integer NOT NULL,
    line_count             integer NOT NULL,
    git_mode               text NOT NULL,
    embedding_fingerprint  text NULL,
    artifact_revision_id   uuid NOT NULL REFERENCES app.artifact_revisions(id),
    UNIQUE (snapshot_id, path)
);
CREATE INDEX source_versions_hash_idx ON app.source_versions (content_hash);

CREATE TABLE app.command_receipts (
    scope            text NOT NULL,
    idempotency_key  text NOT NULL,
    request_hash     text NOT NULL,
    status_code      integer NOT NULL,
    response         jsonb NOT NULL,
    created_at       timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (scope, idempotency_key)
);

CREATE TABLE app.jobs (
    id                uuid PRIMARY KEY,
    kind              text NOT NULL CHECK (kind IN ('index','investigate','compare','revalidate','resume','apply')),
    status            text NOT NULL DEFAULT 'queued' CHECK (status IN ('queued','running','completed','failed','cancelled')),
    run_id            uuid NULL,
    payload           jsonb NOT NULL,
    attempts          integer NOT NULL DEFAULT 0,
    lease_owner       text NULL,
    lease_expires_at  timestamptz NULL,
    heartbeat_at      timestamptz NULL,
    error             jsonb NULL,
    created_at        timestamptz NOT NULL DEFAULT now(),
    updated_at        timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX jobs_claim_idx ON app.jobs (status, created_at) WHERE status IN ('queued','running');

CREATE TABLE rag.embedding_pipelines (
    fingerprint       text PRIMARY KEY CHECK (fingerprint ~ '^[0-9a-f]{64}$'),
    model_id          text NOT NULL,
    model_revision    text NOT NULL,
    files_fingerprint text NOT NULL,
    dimensions        integer NOT NULL CHECK (dimensions = 384),
    pipeline          jsonb NOT NULL,
    created_at        timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE rag.chunks (
    id                     uuid PRIMARY KEY,
    repository_id          uuid NOT NULL REFERENCES app.repositories(id),
    snapshot_id            uuid NOT NULL REFERENCES app.snapshots(id),
    source_version_id      uuid NOT NULL REFERENCES app.source_versions(id),
    embedding_fingerprint  text NOT NULL REFERENCES rag.embedding_pipelines(fingerprint),
    path                   text NOT NULL,
    kind                   text NOT NULL,
    symbol                 text NULL,
    symbol_norm            text NULL,
    start_line             integer NOT NULL CHECK (start_line >= 1),
    end_line               integer NOT NULL CHECK (end_line >= start_line),
    body                   text NOT NULL,
    body_hash              text NOT NULL,
    input_hash             text NOT NULL,
    e5_tokens              integer NOT NULL,
    search_text            text NOT NULL,
    tsv                    tsvector GENERATED ALWAYS AS (to_tsvector('pg_catalog.simple', search_text)) STORED,
    embedding              ext.vector(384) NOT NULL,
    UNIQUE (snapshot_id, embedding_fingerprint, source_version_id, start_line, end_line)
);
CREATE INDEX chunks_scope_idx ON rag.chunks (snapshot_id, embedding_fingerprint);
CREATE INDEX chunks_tsv_idx ON rag.chunks USING gin (tsv);
CREATE INDEX chunks_symbol_idx ON rag.chunks (snapshot_id, symbol_norm);

-- Vector reuse is keyed by the exact model input and pipeline, never by file hash alone.
CREATE TABLE rag.embedding_cache (
    input_hash             text NOT NULL,
    embedding_fingerprint  text NOT NULL REFERENCES rag.embedding_pipelines(fingerprint),
    embedding              ext.vector(384) NOT NULL,
    created_at             timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (input_hash, embedding_fingerprint)
);
