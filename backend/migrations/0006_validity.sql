-- 0006 recorded current-base validity assessments. Each assessment is a separate versioned
-- record (batch); past runs' original results are never rewritten.

CREATE TABLE app.validity_assessments (
    id                  uuid PRIMARY KEY,
    batch_id            uuid NOT NULL,
    run_id              uuid NOT NULL REFERENCES app.runs(id),
    target_snapshot_id  uuid NOT NULL REFERENCES app.snapshots(id),
    node_id             uuid NOT NULL,
    node_kind           text NOT NULL,
    validity            text NOT NULL CHECK (validity IN ('reusable','needs_review','unknown')),
    reason_codes        text[] NOT NULL DEFAULT '{}',
    changed_source_ids  uuid[] NOT NULL DEFAULT '{}',
    created_at          timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX validity_run_idx ON app.validity_assessments (run_id, target_snapshot_id, created_at);
