-- 0008: runtime clock probe for comparison experiments. The static "Fixed clock contract" check
-- is complemented by running the control arm with the clock shifted (Python-level shim): if the
-- results change, the tests read the wall clock and the comparison cannot conclude.

ALTER TABLE app.test_executions DROP CONSTRAINT test_executions_purpose_check;
ALTER TABLE app.test_executions ADD CONSTRAINT test_executions_purpose_check
    CHECK (purpose IN ('repro','validate_base','validate_patch','validate_base_all','validate_patch_all','experiment','clock_probe'));
ALTER TABLE app.experiments ADD COLUMN clock_probe jsonb NULL;
