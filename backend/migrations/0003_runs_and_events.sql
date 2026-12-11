-- 0003 investigation runs, persisted events (per-run seq), run artifacts,
-- evidence, hypotheses, step ledger (model calls + tool invocations), model call records.

-- Revision content is kept with the immutable revision so past judgements stay readable (VALID-04).
ALTER TABLE app.artifact_revisions ADD COLUMN content jsonb NULL;

CREATE TABLE app.runs (
    id               uuid PRIMARY KEY,
    snapshot_id      uuid NOT NULL REFERENCES app.snapshots(id),
    status           text NOT NULL DEFAULT 'queued' CHECK (status IN ('queued','running','waiting_input','waiting_approval','cancelling','completed','inconclusive','cancelled','failed')),
    phase            text NOT NULL DEFAULT 'queued',
    state_revision   integer NOT NULL DEFAULT 0 CHECK (state_revision >= 0),
    event_seq        bigint NOT NULL DEFAULT 0,          -- per-run counter row: locked to assign seq
    log_artifact_id  uuid NOT NULL,
    test_profile_id  text NOT NULL,
    test_ids         text[] NOT NULL DEFAULT '{}',
    thread_id        text NOT NULL UNIQUE,                -- LangGraph thread
    model_id         text NULL,
    model_is_fake    boolean NULL,
    pending_question text NULL,
    report_text      text NULL,
    error            jsonb NULL,
    created_at       timestamptz NOT NULL DEFAULT now(),
    updated_at       timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX runs_created_idx ON app.runs (created_at DESC);

CREATE TABLE app.run_artifacts (
    id            uuid PRIMARY KEY,
    run_id        uuid NULL,
    kind          text NOT NULL CHECK (kind IN ('log','diff','report','manifest')),
    text          text NOT NULL,
    truncated     boolean NOT NULL DEFAULT false,
    content_hash  text NOT NULL CHECK (content_hash ~ '^[0-9a-f]{64}$'),
    created_at    timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE app.run_events (
    run_id          uuid NOT NULL REFERENCES app.runs(id),
    seq             bigint NOT NULL CHECK (seq >= 1),
    event_id        text NOT NULL UNIQUE,
    type            text NOT NULL,
    state_revision  integer NOT NULL,
    entity_refs     uuid[] NOT NULL DEFAULT '{}',
    payload         jsonb NOT NULL,
    created_at      timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (run_id, seq)
);

CREATE TABLE app.evidence (
    id                    uuid PRIMARY KEY,
    run_id                uuid NOT NULL REFERENCES app.runs(id),
    alias                 text NOT NULL,
    source_version_id     uuid NOT NULL REFERENCES app.source_versions(id),
    start_line            integer NOT NULL CHECK (start_line >= 1),
    end_line              integer NOT NULL CHECK (end_line >= start_line),
    excerpt               text NOT NULL,
    origin                text NOT NULL,
    observed_at           timestamptz NOT NULL DEFAULT now(),
    artifact_revision_id  uuid NOT NULL REFERENCES app.artifact_revisions(id),
    UNIQUE (run_id, alias),
    UNIQUE (run_id, source_version_id, start_line, end_line)
);

CREATE TABLE app.hypotheses (
    id                    uuid PRIMARY KEY,
    run_id                uuid NOT NULL REFERENCES app.runs(id),
    alias                 text NOT NULL,
    label                 text NOT NULL,
    summary               text NOT NULL,
    status                text NOT NULL CHECK (status IN ('proposed','supported','refuted','inconclusive')),
    evidence_ids          uuid[] NOT NULL,
    expected_observation  text NOT NULL,
    artifact_revision_id  uuid NOT NULL REFERENCES app.artifact_revisions(id),
    created_at            timestamptz NOT NULL DEFAULT now(),
    UNIQUE (run_id, alias)
);

-- Step ledger: one row per completed model decision / tool execution, written in the same
-- transaction as the domain rows it produced. Replayed graph nodes read it instead of re-running.
CREATE TABLE app.tool_invocations (
    run_id        uuid NOT NULL REFERENCES app.runs(id),
    call_key      text NOT NULL,
    kind          text NOT NULL CHECK (kind IN ('model','tool')),
    name          text NOT NULL,
    request_hash  text NOT NULL,
    result        jsonb NOT NULL,
    created_at    timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (run_id, call_key)
);

CREATE TABLE app.model_calls (
    id                    uuid PRIMARY KEY,
    run_id                uuid NOT NULL REFERENCES app.runs(id),
    call_key              text NOT NULL,
    purpose               text NOT NULL,
    model_id              text NOT NULL,
    is_fake               boolean NOT NULL,
    attempts              integer NOT NULL,
    valid                 boolean NOT NULL,
    errors                jsonb NOT NULL DEFAULT '[]',
    counted_input_tokens  integer NULL,
    prompt_eval_count     integer NULL,
    eval_count            integer NULL,
    duration_ms           integer NULL,
    created_at            timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX model_calls_run_idx ON app.model_calls (run_id, created_at);
