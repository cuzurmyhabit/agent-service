-- 0005 comparison experiments (2 hypotheses × timezone), observations (fresh runs only
-- count), comparison results, hypothesis revision history, canvas layout (UI only).

CREATE TABLE app.experiments (
    id                    uuid PRIMARY KEY,
    run_id                uuid NOT NULL REFERENCES app.runs(id),
    hypothesis_ids        uuid[] NOT NULL CHECK (cardinality(hypothesis_ids) = 2),
    intervention          text NOT NULL CHECK (intervention = 'timezone'),
    baseline              jsonb NOT NULL,          -- expected EnvironmentManifest (control timezone)
    arms                  jsonb NOT NULL,          -- [{key, timezone}, {key, timezone}]
    repetitions_per_arm   integer NOT NULL CHECK (repetitions_per_arm = 3),
    spec_hash             text NOT NULL CHECK (spec_hash ~ '^[0-9a-f]{64}$'),
    clock_reasons         jsonb NOT NULL DEFAULT '[]',
    predictions           jsonb NULL,              -- recorded before any execution
    status                text NOT NULL CHECK (status IN ('planned','queued','running','completed','failed','cancelled')),
    target_snapshot_id    uuid NOT NULL REFERENCES app.snapshots(id),
    revalidates           uuid NULL REFERENCES app.experiments(id),   -- re-run of an earlier experiment on a new base
    artifact_revision_id  uuid NOT NULL REFERENCES app.artifact_revisions(id),
    created_at            timestamptz NOT NULL DEFAULT now(),
    updated_at            timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX experiments_run_idx ON app.experiments (run_id, created_at);

CREATE TABLE app.observations (
    id                    uuid PRIMARY KEY,
    experiment_id         uuid NOT NULL REFERENCES app.experiments(id),
    arm                   text NOT NULL CHECK (arm IN ('control','treatment')),
    repetition            integer NOT NULL CHECK (repetition BETWEEN 1 AND 3),
    execution_id          uuid NOT NULL REFERENCES app.test_executions(id),
    actual_manifest       jsonb NOT NULL,
    exit_code             integer NULL,
    outcome               text NOT NULL,
    artifact_id           uuid NOT NULL REFERENCES app.run_artifacts(id),
    fresh_execution       boolean NOT NULL,
    reused_from           uuid NULL,
    artifact_revision_id  uuid NOT NULL REFERENCES app.artifact_revisions(id),
    created_at            timestamptz NOT NULL DEFAULT now(),
    UNIQUE (experiment_id, arm, repetition),
    CHECK (fresh_execution = (reused_from IS NULL))
);

CREATE TABLE app.comparisons (
    experiment_id      uuid PRIMARY KEY REFERENCES app.experiments(id),
    comparability      text NOT NULL CHECK (comparability IN ('comparable','incomparable','unknown')),
    reason_details     jsonb NOT NULL DEFAULT '[]',
    stable_repetitions boolean NOT NULL,
    conclusion         text NOT NULL CHECK (conclusion IN ('supports_hypothesis','refutes_hypothesis','inconclusive','blocked')),
    hypothesis_id      uuid NULL,
    pattern            jsonb NOT NULL DEFAULT '{}',
    verdicts           jsonb NOT NULL DEFAULT '{}',
    created_at         timestamptz NOT NULL DEFAULT now()
);

-- Canvas positions / viewport: UI arrangement only, never read by domain rules.
CREATE TABLE app.canvas_layouts (
    run_id           uuid PRIMARY KEY REFERENCES app.runs(id),
    layout_revision  integer NOT NULL CHECK (layout_revision >= 0),
    positions        jsonb NOT NULL DEFAULT '[]',
    viewport         jsonb NOT NULL DEFAULT '{"x":0,"y":0,"zoom":1}',
    updated_at       timestamptz NOT NULL DEFAULT now()
);

-- (feature C): which logical role was given which source in each model call.
ALTER TABLE app.model_calls ADD COLUMN provided_refs uuid[] NOT NULL DEFAULT '{}';
