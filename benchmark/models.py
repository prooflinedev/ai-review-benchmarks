"""Dataclasses and status constants for benchmark persistence."""

from dataclasses import dataclass


EXPERIMENT_STATUSES = {"PENDING", "RUNNING", "COMPLETED", "FAILED", "CANCELLED"}
EXECUTION_STATUSES = {
    "PENDING",
    "RUNNING",
    "COMPLETED",
    "FAILED",
    "QUOTA_EXCEEDED",
    "CANCELLED",
}
ATTEMPT_STATUSES = EXECUTION_STATUSES
QUOTA_STATUSES = {"AVAILABLE", "RATE_LIMITED", "QUOTA_EXCEEDED"}


@dataclass(frozen=True)
class Experiment:
    id: int
    name: str
    status: str
    idempotency_key: str
    created_at: int
    started_at: int | None
    completed_at: int | None
    source_commit: str | None
    harness_version: str | None
    protocol_version: str | None


@dataclass(frozen=True)
class CaseSnapshot:
    id: int
    experiment_id: int
    case_id: str
    title: str
    body: str
    patch: str
    evidence: str | None
    content_hash: str
    source_commit: str | None
    base_commit: str | None
    head_commit: str | None
    snapshot_at: int


@dataclass(frozen=True)
class Provider:
    id: int
    name: str
    adapter_type: str
    enabled: bool
    created_at: int


@dataclass(frozen=True)
class ProviderConfig:
    id: int
    provider_id: int
    model: str
    settings_json: str
    config_hash: str
    config_version: str
    secret_reference: str | None
    created_at: int


@dataclass(frozen=True)
class Execution:
    id: int
    experiment_id: int
    case_snapshot_id: int
    provider_config_id: int
    idempotency_key: str
    status: str
    created_at: int
    started_at: int | None
    completed_at: int | None
    lease_owner: str | None
    lease_until: int | None
    heartbeat_at: int | None


@dataclass(frozen=True)
class ReviewAttempt:
    id: int
    execution_id: int
    attempt_number: int
    parent_attempt_id: int | None
    status: str
    started_at: int
    ended_at: int | None
    duration_ms: int | None
    error_code: str | None
    error_message: str | None
    retry_reason: str | None
    retry_after_at: int | None
    retry_scheduled_at: int | None
    provider_request_id: str | None
    lease_owner: str | None
    lease_until: int | None
    heartbeat_at: int | None


@dataclass(frozen=True)
class RawReview:
    id: int
    attempt_id: int
    raw_response: str
    response_format: str
    response_hash: str
    provider_request_id: str | None
    http_status: int | None
    captured_at: int


@dataclass(frozen=True)
class QuotaState:
    id: int
    provider_config_id: int
    status: str
    retry_after_at: int | None
    quota_reset_at: int | None
    exhausted_at: int | None
    last_429_at: int | None
    last_error_code: str | None
    updated_at: int


@dataclass(frozen=True)
class PersistedNormalizedFinding:
    id: int
    execution_id: int
    raw_review_id: int
    normalizer_version: str
    provider_finding_ref: str
    original_finding_json: str
    normalization_status: str
    title: str
    description: str
    severity: str
    category: str
    original_severity: str | None
    original_category: str | None
    file_path: str | None
    start_line: int | None
    end_line: int | None
    line_coordinate_system: str | None
    evidence: str | None
    suggested_fix: str | None
    confidence: float | None
    provider_finding_id: str | None
    normalization_error: str | None
    created_at: int


@dataclass(frozen=True)
class GroundTruthCaseVersion:
    id: int
    case_id: str
    dataset_version: str
    case_content_hash: str
    source_commit: str | None
    evidence_reference: str | None
    expected_finding_count: int
    notes: str | None
    created_at: int


@dataclass(frozen=True)
class GroundTruthFinding:
    id: int
    case_version_id: int
    stable_finding_id: str
    title: str
    description: str
    severity: str
    category: str
    file_path: str | None
    start_line: int | None
    end_line: int | None
    evidence: str | None
    expected_behavior: str
    suggested_fix: str | None
    created_at: int


@dataclass(frozen=True)
class FindingMatch:
    id: int
    normalized_finding_id: int
    ground_truth_finding_id: int
    matcher_version: str
    match_type: str
    match_status: str
    confidence: float | None
    rationale: str
    evidence_json: str
    created_at: int


@dataclass(frozen=True)
class EvaluationRun:
    id: int
    experiment_id: int
    execution_id: int
    case_snapshot_id: int
    ground_truth_case_version_id: int
    normalizer_version: str
    matcher_version: str
    status: str
    raw_review_id: int | None
    normalization_result_id: int | None
    provenance_status: str
    created_at: int


@dataclass(frozen=True)
class EvaluationResult:
    id: int
    evaluation_run_id: int
    true_positives: int
    false_positives: int
    false_negatives: int
    precision: float | None
    recall: float | None
    f1_score: float | None
    severity_agreement: float | None
    category_agreement: float | None
    duplicate_finding_count: int
    normalization_status: str
    normalization_error: str | None
    result_json: str
    created_at: int


@dataclass(frozen=True)
class NormalizationResultRecord:
    id: int
    execution_id: int
    raw_review_id: int
    normalizer_version: str
    normalization_status: str
    error: str | None
    created_at: int
