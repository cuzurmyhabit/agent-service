// Mirrors domain.schema.json#/$defs/Health and ErrorEnvelope (backend/contracts).
export interface Health {
  status: "ready" | "not_ready";
  version: string;
  model_ready: boolean;
  model_locked: boolean;
  docker_ready: boolean;
  active_job_id: string | null;
  issues: string[];
  database_ready: boolean;
}

export interface ErrorEnvelope {
  code: string;
  message: string;
  retryable: boolean;
  details: { field: string; expected: string | null; actual: string | null }[];
  request_id: string;
}

export type NodeKind = "evidence" | "hypothesis" | "experiment" | "observation" | "patch" | "approval";
export type EdgeKind = "supports" | "refutes" | "tested_by" | "derived_from" | "validated_by" | "authorized_by";
export type HypothesisStatus = "proposed" | "supported" | "refuted" | "inconclusive";
export type Validity = "reusable" | "needs_review" | "unknown";

export interface Snapshot {
  id: string; repository_id: string; commit: string; source_tree_hash: string; created_at: string;
  index_status: "not_indexed" | "queued" | "indexing" | "ready" | "failed";
}
export interface Repository { id: string; display_name: string; source_path: string; created_at: string; snapshots?: Snapshot[] }
export interface SourceVersion {
  id: string; snapshot_id: string; logical_key: string; path: string; content_hash: string;
  kind: "code" | "test" | "document" | "config" | "log"; embedding_fingerprint: string | null; artifact_revision_id: string;
}
export interface SnapshotDetail extends Snapshot {
  included_files: number; included_bytes: number; excluded: { path: string; reason: string }[];
  sources: (SourceVersion & { line_count: number })[];
}
export interface Job { id: string; kind: string; status: "queued" | "running" | "completed" | "failed" | "cancelled"; run_id: string | null; created_at: string; error?: { code: string; message: string } | null }
export interface SourceContent { source: SourceVersion; start_line: number; end_line: number; text: string; truncated: boolean }
export interface SearchHit {
  chunk_id: string; source_version_id: string; path: string; kind: string; symbol: string | null;
  start_line: number; end_line: number; body: string; score: number;
  keyword_rank: number | null; semantic_rank: number | null; exact: boolean; distance: number | null;
}
export interface SearchResult { snapshot_id: string; query: string; embedding_fingerprint: string; hits: SearchHit[] }

export type RunStatus = "queued" | "running" | "waiting_input" | "waiting_approval" | "cancelling" | "completed" | "inconclusive" | "cancelled" | "failed";
export interface RunSummary {
  id: string; snapshot_id: string; status: RunStatus; phase: string; state_revision: number;
  created_at: string; updated_at: string; report_text: string | null; error: ErrorEnvelope | null;
}
export interface RunListItem extends RunSummary {
  model_id: string | null; model_is_fake: boolean | null; pending_question: string | null; patch_status: PatchStatus | null;
}
export interface Evidence {
  id: string; run_id: string; source_version_id: string; start_line: number; end_line: number; excerpt: string;
  observed_at: string; artifact_revision_id: string;
}
export interface Hypothesis {
  id: string; run_id: string; label: string; summary: string; status: "proposed" | "supported" | "refuted" | "inconclusive";
  evidence_ids: string[]; expected_observation: string; artifact_revision_id: string;
}
export interface ArtifactRevision {
  id: string; entity_id: string; artifact_kind: string; revision: number; created_seq: number; content_hash: string;
  dependency_artifact_ids: string[]; dependencies_complete: boolean;
}
export type PatchStatus = "proposed" | "validation_failed" | "validated_waiting_review" | "approved" | "rejected" | "stale" | "applied" | "reconciliation_required";
export interface PatchProposal {
  id: string; run_id: string; base_commit: string; patch_hash: string; validation_capsule_hash: string; diff: string;
  status: PatchStatus; validation_passed: boolean; artifact_revision_id: string;
}
export interface Approval {
  id: string; patch_id: string; decision: "approve" | "reject"; status: "approved" | "rejected" | "stale" | "consumed"; scope: "apply_working_tree";
  patch_hash: string; capsule_hash: string; base_commit: string; expires_at: string; consumed_at: string | null; artifact_revision_id: string;
}
export interface CapsuleExecution {
  purpose: string; executor: "docker" | "fake"; manifest_hash: string; outcome: string; exit_code: number | null;
  results: Record<string, string>; runner_image_digest: string; source_tree_hash: string; error_lines?: string[];
}
export interface PatchView {
  patch: PatchProposal;
  extra: {
    id: string; candidate: number; path: string; before_hash: string; after_hash: string; has_capsule: boolean; failure_reasons: string[]; rationale: string;
    capsule: null | { timezone: string; timezone_from_log: boolean; failing_test_ids: string[]; executions: CapsuleExecution[]; passed: boolean; reproduced: boolean; reasons: string[] };
  };
  approvals: Approval[];
  apply_ledger: null | { state: string; path: string; before_hash: string; after_hash: string; detail: Record<string, unknown>; updated_at: string };
  approval_ttl_seconds: number;
}
export interface RunDetail {
  run: RunSummary; evidence: Evidence[]; hypotheses: Hypothesis[]; artifact_revisions: ArtifactRevision[];
  experiments: Experiment[]; observations: Observation[]; comparisons: ComparisonResult[]; patches: PatchProposal[]; approvals: Approval[];
  validity_assessments: ValidityAssessment[];
}
export interface RunEvent {
  event_id: string; run_id: string; seq: number; state_revision: number; type: string; timestamp: string; entity_refs: string[];
  payload: { message: string; entity_id: string | null; entity_kind: string | null; reason_code: string | null; changed_ids: string[] };
}

// ---------- canvas & comparison ----------
export interface GraphNode {
  id: string; kind: NodeKind; entity_id: string; label: string; role: string | null; status_text: string; validity: Validity | null; artifact_revision_id: string;
}
export interface GraphEdge { id: string; source: string; target: string; kind: EdgeKind }
export interface Position { node_id: string; x: number; y: number }
export interface Viewport { x: number; y: number; zoom: number }
export interface CanvasLayout { layout_revision: number; positions: Position[]; viewport: Viewport }
export interface GraphSnapshot { run_id: string; state_revision: number; target_snapshot_id: string; nodes: GraphNode[]; edges: GraphEdge[]; layout: CanvasLayout }
export type Tz = "UTC" | "Asia/Seoul";
export interface EnvironmentManifest {
  snapshot_id: string; source_tree_hash: string; runner_image_digest: string; test_profile_id: string; command_argv: string[]; test_ids: string[];
  fixed_clock_contract: "fixture_v1" | "none"; fixed_clock_value: string | null; timezone: Tz; python_version: string; dependency_lock_hash: string;
  network_policy: string;
}
export interface Experiment {
  id: string; run_id: string; hypothesis_ids: string[]; baseline: EnvironmentManifest; arms: { key: "control" | "treatment"; timezone: Tz }[];
  repetitions_per_arm: number; spec_hash: string; status: "planned" | "queued" | "running" | "completed" | "failed" | "cancelled"; artifact_revision_id: string;
}
export interface Observation {
  id: string; experiment_id: string; arm: "control" | "treatment"; repetition: number; actual_manifest: EnvironmentManifest; exit_code: number | null;
  outcome: "passed" | "failed" | "timeout" | "resource_limit" | "infrastructure_error"; artifact_id: string; fresh_execution: boolean; reused_from: string | null;
  artifact_revision_id: string;
}
export interface ComparisonResult {
  experiment_id: string; comparability: "comparable" | "incomparable" | "unknown"; reason_details: ErrorEnvelope["details"]; stable_repetitions: boolean;
  conclusion: "supports_hypothesis" | "refutes_hypothesis" | "inconclusive" | "blocked"; hypothesis_id: string | null;
}
export interface ExperimentPreview {
  baseline: EnvironmentManifest; arms: Experiment["arms"]; repetitions_per_arm: number; hypotheses: { id: string; alias: string; label: string }[];
  allowed_difference: string; warnings: string[]; expected_comparability: string;
}
export type Prediction = Record<string, string>;
export interface ExperimentView {
  experiment: Experiment; predictions: Record<string, Prediction> | null; clock_reasons: string[]; revalidates: string | null; target_snapshot_id: string;
  clock_probe: null | { status: "no_clock_effect" | "clock_dependent" | "unusable" | "skipped"; reason: string; changed_tests?: string[];
    runs: { offset_seconds: number; outcome: string; results: Record<string, string> }[] };
  observations: (Observation & { executor: "docker" | "fake" })[];
  comparison: (ComparisonResult & { pattern: Record<string, string>; verdicts: Record<string, string> }) | null;
}

// ---------- change impact & feature C ----------
export interface ValidityAssessment { id: string; run_id: string; target_snapshot_id: string; node_id: string; validity: Validity; reason_codes: string[]; changed_source_ids: string[] }
export interface ImpactNode { kind: NodeKind; validity: Validity; reason_codes: string[]; changed_source_ids: string[] }
export interface Impact {
  run_id: string; base_snapshot_id: string; target_snapshot_id: string; base_commit: string; target_commit: string; runner_changed: boolean;
  diff: { path: string; change: "modified" | "added" | "removed"; old_source_id: string | null; new_source_id: string | null }[];
  nodes: Record<string, ImpactNode>;
  rerun_plan: { experiment_id: string; reason_codes: string[]; arms: string[]; hypothesis_ids: string[] }[];
  hypothesis_status: Record<string, Hypothesis["status"]>;
  recorded: ValidityAssessment[];
}
export interface SourceUsage {
  sources: { ref: string; label: string; kind: "log" | "source"; roles: string[]; calls: number; text: string }[];
  evidence_groups: { source_id: string; path: string; evidence: string[]; text: string }[];
  model_calls: number; counts: { read_requests: number; tool_steps: number; fresh_executions: number; reused_executions: number }; note: string;
}

// ---------- chat ----------
export interface ChatTurn { role: "user" | "assistant"; content: string }
export interface ChatSource { alias: string; source_version_id: string; path: string; start_line: number; end_line: number }
export type ChatEvent =
  | { type: "start"; model_id: string; dropped_turns: number; sources: ChatSource[] }
  | { type: "delta"; text: string }
  | { type: "done"; truncated: boolean; prompt_tokens?: number; output_tokens?: number; input_tokens?: number }
  | { type: "error"; code: string; message: string; retryable: boolean };
