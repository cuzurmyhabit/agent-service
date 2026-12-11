-- 0004 isolated test executions, patch proposals with validation capsules,
-- approvals bound to hashes, and the original-tree apply ledger.

CREATE TABLE app.test_executions (
    id               uuid PRIMARY KEY,
    run_id           uuid NOT NULL REFERENCES app.runs(id),
    purpose          text NOT NULL CHECK (purpose IN ('repro','validate_base','validate_patch','validate_base_all','validate_patch_all','experiment')),
    executor         text NOT NULL CHECK (executor IN ('docker','fake')),
    manifest         jsonb NOT NULL,                 -- EnvironmentManifest built from observed values
    manifest_hash    text NOT NULL CHECK (manifest_hash ~ '^[0-9a-f]{64}$'),
    exit_code        integer NULL,
    outcome          text NOT NULL CHECK (outcome IN ('passed','failed','timeout','resource_limit','infrastructure_error')),
    results          jsonb NOT NULL DEFAULT '{}',
    output_artifact_id uuid NOT NULL REFERENCES app.run_artifacts(id),
    fresh_execution  boolean NOT NULL DEFAULT true,
    reused_from      uuid NULL REFERENCES app.test_executions(id),
    observed         jsonb NOT NULL DEFAULT '{}',     -- started_at, duration, container: audit only, never compared
    created_at       timestamptz NOT NULL DEFAULT now(),
    CHECK (fresh_execution = (reused_from IS NULL))
);
CREATE INDEX test_executions_run_idx ON app.test_executions (run_id, created_at);

CREATE TABLE app.patches (
    id                       uuid PRIMARY KEY,
    run_id                   uuid NOT NULL REFERENCES app.runs(id),
    candidate                integer NOT NULL CHECK (candidate >= 1),
    source_version_id        uuid NOT NULL REFERENCES app.source_versions(id),
    path                     text NOT NULL,
    base_commit              text NOT NULL CHECK (base_commit ~ '^[0-9a-f]{40}$'),
    before_hash              text NOT NULL CHECK (before_hash ~ '^[0-9a-f]{64}$'),
    after_hash               text NOT NULL CHECK (after_hash ~ '^[0-9a-f]{64}$'),
    edit                     jsonb NOT NULL,          -- {old_text, new_text, rationale}
    diff                     text NOT NULL,
    patch_hash               text NOT NULL CHECK (patch_hash ~ '^[0-9a-f]{64}$'),
    capsule                  jsonb NULL,              -- validation capsule (immutable once set)
    validation_capsule_hash  text NULL CHECK (validation_capsule_hash ~ '^[0-9a-f]{64}$'),
    status                   text NOT NULL CHECK (status IN ('proposed','validation_failed','validated_waiting_review','approved','rejected','stale','applied','reconciliation_required')),
    validation_passed        boolean NOT NULL DEFAULT false,
    failure_reasons          jsonb NOT NULL DEFAULT '[]',
    artifact_revision_id     uuid NOT NULL REFERENCES app.artifact_revisions(id),
    created_at               timestamptz NOT NULL DEFAULT now(),
    updated_at               timestamptz NOT NULL DEFAULT now(),
    UNIQUE (run_id, candidate)
);

CREATE TABLE app.approvals (
    id                    uuid PRIMARY KEY,
    patch_id              uuid NOT NULL REFERENCES app.patches(id),
    run_id                uuid NOT NULL REFERENCES app.runs(id),
    decision              text NOT NULL CHECK (decision IN ('approve','reject')),
    status                text NOT NULL CHECK (status IN ('approved','rejected','stale','consumed')),
    scope                 text NOT NULL CHECK (scope = 'apply_working_tree'),
    patch_hash            text NOT NULL,
    capsule_hash          text NOT NULL,
    base_commit           text NOT NULL,
    expires_at            timestamptz NOT NULL,
    consumed_at           timestamptz NULL,
    artifact_revision_id  uuid NOT NULL REFERENCES app.artifact_revisions(id),
    created_at            timestamptz NOT NULL DEFAULT now()
);
-- at most one live (approved, unconsumed) authorization per patch
CREATE UNIQUE INDEX approvals_live_idx ON app.approvals (patch_id) WHERE status = 'approved';

-- Intent is written before the file is touched; the actual file hash decides recovery.
CREATE TABLE app.apply_ledger (
    patch_id      uuid PRIMARY KEY REFERENCES app.patches(id),
    approval_id   uuid NOT NULL REFERENCES app.approvals(id),
    run_id        uuid NOT NULL REFERENCES app.runs(id),
    repo_path     text NOT NULL,
    path          text NOT NULL,
    before_hash   text NOT NULL,
    after_hash    text NOT NULL,
    state         text NOT NULL CHECK (state IN ('intent','applied','reconciliation_required','refused')),
    detail        jsonb NOT NULL DEFAULT '{}',
    created_at    timestamptz NOT NULL DEFAULT now(),
    updated_at    timestamptz NOT NULL DEFAULT now()
);
