-- 0007: re-validate a validated patch on a newer base without a new investigation.
-- A rebase run carries the same edits to the new snapshot (no model call), validates them in
-- fresh containers and asks for a new approval. The original run and patch are never rewritten.

ALTER TABLE app.runs ADD COLUMN rebase_of_patch_id uuid NULL REFERENCES app.patches(id);
CREATE INDEX runs_rebase_of_patch_idx ON app.runs(rebase_of_patch_id) WHERE rebase_of_patch_id IS NOT NULL;
