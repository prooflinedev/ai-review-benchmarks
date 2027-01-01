"""Basic SQLite persistence operations for benchmark execution records."""

import json
import time
from contextlib import contextmanager

from .database import ensure_benchmark_foreign_keys
from .findings import NormalizationResult

from .models import (
    CaseSnapshot,
    Execution,
    Experiment,
    Provider,
    ProviderConfig,
    QuotaState,
    PersistedNormalizedFinding,
    GroundTruthCaseVersion,
    GroundTruthFinding,
    FindingMatch,
    EvaluationRun,
    EvaluationResult,
    NormalizationResultRecord,
    RawReview,
    ReviewAttempt,
)


def _now():
    return int(time.time())


def _row_to_experiment(row):
    return Experiment(*row)


def _row_to_snapshot(row):
    return CaseSnapshot(*row)


def _row_to_provider(row):
    return Provider(row[0], row[1], row[2], bool(row[3]), row[4])


def _row_to_provider_config(row):
    return ProviderConfig(*row)


def _row_to_execution(row):
    return Execution(*row)


def _row_to_attempt(row):
    return ReviewAttempt(*row)


def _row_to_raw_review(row):
    return RawReview(*row)


def _row_to_quota(row):
    return QuotaState(*row)


def _row_to_normalized(row):
    return PersistedNormalizedFinding(*row)


def _row_to_gt_version(row):
    return GroundTruthCaseVersion(*row)


def _row_to_gt_finding(row):
    return GroundTruthFinding(*row)


def _row_to_match(row):
    return FindingMatch(*row)


def _row_to_evaluation_run(row):
    return EvaluationRun(*row)


def _row_to_evaluation_result(row):
    return EvaluationResult(*row)


def _row_to_normalization_result(row):
    return NormalizationResultRecord(*row)


@contextmanager
def _repository_transaction(db):
    if db.in_transaction:
        db.execute("SAVEPOINT benchmark_repository")
        try:
            yield
        except Exception:
            db.execute("ROLLBACK TO benchmark_repository")
            db.execute("RELEASE benchmark_repository")
            raise
        else:
            db.execute("RELEASE benchmark_repository")
    else:
        with db:
            db.execute("BEGIN")
            yield


@contextmanager
def repository_transaction(db):
    """Run writes in a repository transaction or nested savepoint."""
    with _repository_transaction(db):
        yield


def _canonical_settings(settings_json):
    try:
        parsed = (
            settings_json
            if isinstance(settings_json, dict)
            else json.loads(settings_json)
        )
    except (json.JSONDecodeError, TypeError) as error:
        raise ValueError("Provider settings must be valid JSON.") from error
    if not isinstance(parsed, dict):
        raise ValueError("Provider settings JSON must be an object.")
    try:
        return json.dumps(parsed, sort_keys=True, separators=(",", ":"))
    except (TypeError, ValueError) as error:
        raise ValueError("Provider settings must contain JSON-safe values.") from error


def _validate_secret_reference(secret_reference):
    if secret_reference is None:
        return None
    if not isinstance(secret_reference, str) or not secret_reference.strip():
        raise ValueError("secret_reference must be a non-empty reference.")
    reference = secret_reference.strip()
    prefixes = ("ENV:", "SECRET:", "VAULT:", "ARN:", "URI:", "arn:")
    if reference.startswith(prefixes) or "/" in reference:
        return reference
    raise ValueError(
        "secret_reference must identify a secret reference, not a secret value."
    )


class BenchmarkRepository:
    def __init__(self, db):
        ensure_benchmark_foreign_keys(db)
        self.db = db

    def transaction(self):
        """Return a transaction context for coordinated repository writes."""
        return repository_transaction(self.db)

    def create_experiment(
        self,
        name,
        idempotency_key,
        status="PENDING",
        source_commit=None,
        harness_version=None,
        protocol_version=None,
        created_at=None,
    ):
        created_at = _now() if created_at is None else created_at
        with _repository_transaction(self.db):
            row = self.db.execute(
                """
                INSERT INTO experiments (
                    name, status, idempotency_key, created_at,
                    source_commit, harness_version, protocol_version
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    name,
                    status,
                    idempotency_key,
                    created_at,
                    source_commit,
                    harness_version,
                    protocol_version,
                ),
            )
        return row.lastrowid

    def get_experiment(self, experiment_id):
        row = self.db.execute(
            """
            SELECT id, name, status, idempotency_key, created_at,
                   started_at, completed_at, source_commit,
                   harness_version, protocol_version
            FROM experiments WHERE id = ?
            """,
            (experiment_id,),
        ).fetchone()
        return _row_to_experiment(row) if row else None

    def get_experiment_by_idempotency_key(self, idempotency_key):
        row = self.db.execute(
            """
            SELECT id, name, status, idempotency_key, created_at,
                   started_at, completed_at, source_commit,
                   harness_version, protocol_version
            FROM experiments WHERE idempotency_key = ?
            """,
            (idempotency_key,),
        ).fetchone()
        return _row_to_experiment(row) if row else None

    def create_case_snapshot(
        self,
        experiment_id,
        case_id,
        title,
        body,
        patch,
        evidence,
        content_hash,
        source_commit=None,
        base_commit=None,
        head_commit=None,
        snapshot_at=None,
    ):
        snapshot_at = _now() if snapshot_at is None else snapshot_at
        with _repository_transaction(self.db):
            row = self.db.execute(
                """
                INSERT INTO case_snapshots (
                    experiment_id, case_id, title, body, patch, evidence,
                    content_hash, source_commit, base_commit, head_commit,
                    snapshot_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    experiment_id,
                    case_id,
                    title,
                    body,
                    patch,
                    evidence,
                    content_hash,
                    source_commit,
                    base_commit,
                    head_commit,
                    snapshot_at,
                ),
            )
        return row.lastrowid

    def get_case_snapshot(self, snapshot_id):
        row = self.db.execute(
            """
            SELECT id, experiment_id, case_id, title, body, patch, evidence,
                   content_hash, source_commit, base_commit, head_commit,
                   snapshot_at
            FROM case_snapshots WHERE id = ?
            """,
            (snapshot_id,),
        ).fetchone()
        return _row_to_snapshot(row) if row else None

    def create_provider(
        self, name, adapter_type, enabled=True, created_at=None
    ):
        created_at = _now() if created_at is None else created_at
        with _repository_transaction(self.db):
            row = self.db.execute(
                """
                INSERT INTO providers (name, adapter_type, enabled, created_at)
                VALUES (?, ?, ?, ?)
                """,
                (name, adapter_type, int(enabled), created_at),
            )
        return row.lastrowid

    def get_provider(self, provider_id):
        row = self.db.execute(
            """
            SELECT id, name, adapter_type, enabled, created_at
            FROM providers WHERE id = ?
            """,
            (provider_id,),
        ).fetchone()
        return _row_to_provider(row) if row else None

    def create_provider_config(
        self,
        provider_id,
        model,
        settings_json,
        config_hash,
        config_version,
        secret_reference=None,
        created_at=None,
    ):
        created_at = _now() if created_at is None else created_at
        canonical_settings = _canonical_settings(settings_json)
        secret_reference = _validate_secret_reference(secret_reference)
        with _repository_transaction(self.db):
            row = self.db.execute(
                """
                INSERT INTO provider_configs (
                    provider_id, model, settings_json, config_hash,
                    config_version, secret_reference, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    provider_id,
                    model,
                    canonical_settings,
                    config_hash,
                    config_version,
                    secret_reference,
                    created_at,
                ),
            )
        return row.lastrowid

    def get_provider_config(self, config_id):
        row = self.db.execute(
            """
            SELECT id, provider_id, model, settings_json, config_hash,
                   config_version, secret_reference, created_at
            FROM provider_configs WHERE id = ?
            """,
            (config_id,),
        ).fetchone()
        return _row_to_provider_config(row) if row else None

    def get_provider_settings(self, config_id):
        config = self.get_provider_config(config_id)
        if config is None:
            return None
        return json.loads(config.settings_json)

    def save_normalized_finding(
        self,
        execution_id,
        raw_review_id,
        normalizer_version,
        provider_finding_ref,
        original_finding_json,
        normalization_status,
        title,
        description,
        severity,
        category,
        original_severity=None,
        original_category=None,
        file_path=None,
        start_line=None,
        end_line=None,
        line_coordinate_system=None,
        evidence=None,
        suggested_fix=None,
        confidence=None,
        provider_finding_id=None,
        normalization_error=None,
        created_at=None,
    ):
        created_at = _now() if created_at is None else created_at
        with _repository_transaction(self.db):
            row = self.db.execute(
                """
                INSERT INTO normalized_findings (
                    execution_id, raw_review_id, normalizer_version,
                    provider_finding_ref, original_finding_json,
                    normalization_status, title, description, severity,
                    category, original_severity, original_category,
                    file_path, start_line, end_line, line_coordinate_system,
                    evidence, suggested_fix, confidence,
                    provider_finding_id, normalization_error, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(raw_review_id, normalizer_version, provider_finding_ref)
                DO UPDATE SET provider_finding_ref = excluded.provider_finding_ref
                RETURNING id
                """,
                (
                    execution_id, raw_review_id, normalizer_version,
                    provider_finding_ref, original_finding_json,
                    normalization_status, title, description, severity,
                    category, original_severity, original_category,
                    file_path, start_line, end_line, line_coordinate_system,
                    evidence, suggested_fix, confidence,
                    provider_finding_id, normalization_error, created_at,
                ),
            ).fetchone()
        return row[0] if row else None

    def list_normalized_findings(self, execution_id, normalizer_version=None):
        query = """
            SELECT id, execution_id, raw_review_id, normalizer_version,
                   provider_finding_ref, original_finding_json,
                   normalization_status, title, description, severity,
                   category, original_severity, original_category,
                   file_path, start_line, end_line, line_coordinate_system,
                   evidence, suggested_fix, confidence,
                   provider_finding_id, normalization_error, created_at
            FROM normalized_findings WHERE execution_id = ?
        """
        params = [execution_id]
        if normalizer_version is not None:
            query += " AND normalizer_version = ?"
            params.append(normalizer_version)
        query += " ORDER BY normalizer_version, provider_finding_ref"
        return [_row_to_normalized(row) for row in self.db.execute(query, params)]

    def list_normalized_findings_for_raw_review(
        self,
        execution_id,
        raw_review_id,
        normalizer_version,
    ):
        rows = self.db.execute(
            """
            SELECT id, execution_id, raw_review_id, normalizer_version,
                   provider_finding_ref, original_finding_json,
                   normalization_status, title, description, severity,
                   category, original_severity, original_category,
                   file_path, start_line, end_line, line_coordinate_system,
                   evidence, suggested_fix, confidence,
                   provider_finding_id, normalization_error, created_at
            FROM normalized_findings
            WHERE execution_id = ?
              AND raw_review_id = ?
              AND normalizer_version = ?
            ORDER BY provider_finding_ref
            """,
            (execution_id, raw_review_id, normalizer_version),
        ).fetchall()
        return [_row_to_normalized(row) for row in rows]

    def save_normalization_result(
        self,
        execution_id,
        raw_review_id,
        normalizer_version,
        normalization_status,
        error=None,
        created_at=None,
    ):
        created_at = _now() if created_at is None else created_at
        with _repository_transaction(self.db):
            row = self.db.execute(
                """
                INSERT INTO normalization_results (
                    execution_id, raw_review_id, normalizer_version,
                    normalization_status, error, created_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(execution_id, raw_review_id, normalizer_version)
                DO UPDATE SET normalizer_version = excluded.normalizer_version
                RETURNING id
                """,
                (
                    execution_id, raw_review_id, normalizer_version,
                    normalization_status, error, created_at,
                ),
            ).fetchone()
        return row[0] if row else None

    def get_normalization_result(
        self, execution_id, raw_review_id, normalizer_version
    ):
        row = self.db.execute(
            """
            SELECT id, execution_id, raw_review_id, normalizer_version,
                   normalization_status, error, created_at
            FROM normalization_results
            WHERE execution_id = ?
              AND raw_review_id = ?
              AND normalizer_version = ?
            """,
            (execution_id, raw_review_id, normalizer_version),
        ).fetchone()
        return _row_to_normalization_result(row) if row else None

    def get_normalization_result_by_id(self, result_id):
        row = self.db.execute(
            """
            SELECT id, execution_id, raw_review_id, normalizer_version,
                   normalization_status, error, created_at
            FROM normalization_results WHERE id = ?
            """,
            (result_id,),
        ).fetchone()
        return _row_to_normalization_result(row) if row else None

    def persist_normalization_result(
        self,
        execution_id,
        raw_review_id,
        normalizer_version,
        result,
        created_at=None,
    ):
        if not isinstance(result, NormalizationResult):
            raise ValueError("result must be a NormalizationResult.")
        created_at = _now() if created_at is None else created_at
        with _repository_transaction(self.db):
            existing = self.get_normalization_result(
                execution_id,
                raw_review_id,
                normalizer_version,
            )
            if existing is not None:
                return existing
            self.save_normalization_result(
                execution_id,
                raw_review_id,
                normalizer_version,
                result.normalization_status.value,
                error=result.error,
                created_at=created_at,
            )
            for finding in result.findings:
                if finding.provider_execution_id != execution_id:
                    raise ValueError(
                        "Finding execution does not match persistence execution."
                    )
                if finding.raw_review_id != raw_review_id:
                    raise ValueError(
                        "Finding raw review does not match persistence raw review."
                    )
                if finding.normalizer_version != normalizer_version:
                    raise ValueError(
                        "Finding normalizer version does not match persistence version."
                    )
                self.save_normalized_finding(
                    finding.provider_execution_id,
                    finding.raw_review_id,
                    finding.normalizer_version,
                    finding.provider_finding_ref,
                    finding.original_finding_json,
                    finding.normalization_status.value,
                    finding.title,
                    finding.description,
                    finding.severity.value,
                    finding.category.value,
                    original_severity=finding.original_severity,
                    original_category=finding.original_category,
                    file_path=finding.file_path,
                    start_line=finding.start_line,
                    end_line=finding.end_line,
                    line_coordinate_system=finding.line_coordinate_system,
                    evidence=finding.evidence,
                    suggested_fix=finding.suggested_fix,
                    confidence=finding.confidence,
                    provider_finding_id=finding.provider_finding_id,
                    normalization_error=finding.normalization_error,
                    created_at=created_at,
                )
            return self.get_normalization_result(
                execution_id,
                raw_review_id,
                normalizer_version,
            )

    def create_ground_truth_case_version(
        self, case_id, dataset_version, case_content_hash,
        expected_finding_count, source_commit=None,
        evidence_reference=None, notes=None, created_at=None,
    ):
        created_at = _now() if created_at is None else created_at
        with _repository_transaction(self.db):
            row = self.db.execute(
                """
                INSERT INTO ground_truth_case_versions (
                    case_id, dataset_version, case_content_hash,
                    source_commit, evidence_reference,
                    expected_finding_count, notes, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                RETURNING id
                """,
                (
                    case_id, dataset_version, case_content_hash,
                    source_commit, evidence_reference,
                    expected_finding_count, notes, created_at,
                ),
            ).fetchone()
        return row[0] if row else None

    def get_ground_truth_case_version(self, version_id):
        row = self.db.execute(
            """
            SELECT id, case_id, dataset_version, case_content_hash,
                   source_commit, evidence_reference,
                   expected_finding_count, notes, created_at
            FROM ground_truth_case_versions WHERE id = ?
            """,
            (version_id,),
        ).fetchone()
        return _row_to_gt_version(row) if row else None

    def list_ground_truth_case_versions(self):
        rows = self.db.execute(
            """
            SELECT id, case_id, dataset_version, case_content_hash,
                   source_commit, evidence_reference,
                   expected_finding_count, notes, created_at
            FROM ground_truth_case_versions ORDER BY case_id, dataset_version
            """
        ).fetchall()
        return [_row_to_gt_version(row) for row in rows]

    def create_ground_truth_finding(
        self, case_version_id, stable_finding_id, title, description,
        severity, category, expected_behavior, file_path=None,
        start_line=None, end_line=None, evidence=None,
        suggested_fix=None, created_at=None,
    ):
        created_at = _now() if created_at is None else created_at
        with _repository_transaction(self.db):
            row = self.db.execute(
                """
                INSERT INTO ground_truth_findings (
                    case_version_id, stable_finding_id, title, description,
                    severity, category, file_path, start_line, end_line,
                    evidence, expected_behavior, suggested_fix, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                RETURNING id
                """,
                (
                    case_version_id, stable_finding_id, title, description,
                    severity, category, file_path, start_line, end_line,
                    evidence, expected_behavior, suggested_fix, created_at,
                ),
            ).fetchone()
        return row[0] if row else None

    def list_ground_truth_findings(self, case_version_id):
        rows = self.db.execute(
            """
            SELECT id, case_version_id, stable_finding_id, title,
                   description, severity, category, file_path,
                   start_line, end_line, evidence, expected_behavior,
                   suggested_fix, created_at
            FROM ground_truth_findings
            WHERE case_version_id = ?
            ORDER BY stable_finding_id
            """,
            (case_version_id,),
        ).fetchall()
        return [_row_to_gt_finding(row) for row in rows]

    def create_evaluation_run(
        self,
        experiment_id,
        execution_id,
        case_snapshot_id,
        ground_truth_case_version_id,
        normalizer_version,
        matcher_version,
        status,
        raw_review_id,
        normalization_result_id,
        provenance_status="EXACT",
        created_at=None,
    ):
        created_at = _now() if created_at is None else created_at
        with _repository_transaction(self.db):
            row = self.db.execute(
                """
                INSERT INTO evaluation_runs (
                    experiment_id, execution_id, case_snapshot_id,
                    ground_truth_case_version_id, normalizer_version,
                    matcher_version, status, raw_review_id,
                    normalization_result_id, provenance_status, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT DO NOTHING
                RETURNING id
                """,
                (
                    experiment_id, execution_id, case_snapshot_id,
                    ground_truth_case_version_id, normalizer_version,
                    matcher_version, status, raw_review_id,
                    normalization_result_id, provenance_status, created_at,
                ),
            ).fetchone()
        return row[0] if row else None

    def get_evaluation_run(self, evaluation_run_id):
        row = self.db.execute(
            """
            SELECT id, experiment_id, execution_id, case_snapshot_id,
                   ground_truth_case_version_id, normalizer_version,
                   matcher_version, status, raw_review_id,
                   normalization_result_id, provenance_status, created_at
            FROM evaluation_runs WHERE id = ?
            """,
            (evaluation_run_id,),
        ).fetchone()
        return _row_to_evaluation_run(row) if row else None

    def get_evaluation_run_by_provenance(
        self,
        execution_id,
        raw_review_id,
        normalization_result_id,
        ground_truth_case_version_id,
        normalizer_version,
        matcher_version,
    ):
        row = self.db.execute(
            """
            SELECT id, experiment_id, execution_id, case_snapshot_id,
                   ground_truth_case_version_id, normalizer_version,
                   matcher_version, status, raw_review_id,
                   normalization_result_id, provenance_status, created_at
            FROM evaluation_runs
            WHERE execution_id = ?
              AND raw_review_id = ?
              AND normalization_result_id = ?
              AND ground_truth_case_version_id = ?
              AND normalizer_version = ?
              AND matcher_version = ?
            """,
            (
                execution_id,
                raw_review_id,
                normalization_result_id,
                ground_truth_case_version_id,
                normalizer_version,
                matcher_version,
            ),
        ).fetchone()
        return _row_to_evaluation_run(row) if row else None

    def save_finding_match(
        self,
        normalized_finding_id,
        ground_truth_finding_id,
        matcher_version,
        match_type,
        match_status,
        confidence,
        rationale,
        evidence_json,
        created_at=None,
    ):
        created_at = _now() if created_at is None else created_at
        with _repository_transaction(self.db):
            row = self.db.execute(
                """
                INSERT INTO finding_matches (
                    normalized_finding_id, ground_truth_finding_id,
                    matcher_version, match_type, match_status,
                    confidence, rationale, evidence_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(
                    normalized_finding_id,
                    ground_truth_finding_id,
                    matcher_version
                ) DO NOTHING
                RETURNING id
                """,
                (
                    normalized_finding_id, ground_truth_finding_id,
                    matcher_version, match_type, match_status,
                    confidence, rationale, evidence_json, created_at,
                ),
            ).fetchone()
        return row[0] if row else None

    def save_evaluation_assignment(
        self,
        evaluation_run_id,
        normalized_finding_id,
        ground_truth_finding_id,
        assignment_type,
        created_at=None,
    ):
        created_at = _now() if created_at is None else created_at
        with _repository_transaction(self.db):
            row = self.db.execute(
                """
                INSERT INTO evaluation_run_assignments (
                    evaluation_run_id, normalized_finding_id,
                    ground_truth_finding_id, assignment_type, created_at
                ) VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(evaluation_run_id, normalized_finding_id)
                DO NOTHING
                RETURNING id
                """,
                (
                    evaluation_run_id, normalized_finding_id,
                    ground_truth_finding_id, assignment_type, created_at,
                ),
            ).fetchone()
        return row[0] if row else None

    def save_evaluation_result(
        self,
        evaluation_run_id,
        true_positives,
        false_positives,
        false_negatives,
        precision,
        recall,
        f1_score,
        severity_agreement,
        category_agreement,
        duplicate_finding_count,
        normalization_status,
        normalization_error,
        result_json,
        created_at=None,
    ):
        created_at = _now() if created_at is None else created_at
        with _repository_transaction(self.db):
            row = self.db.execute(
                """
                INSERT INTO evaluation_results (
                    evaluation_run_id, true_positives, false_positives,
                    false_negatives, precision, recall, f1_score,
                    severity_agreement, category_agreement,
                    duplicate_finding_count, normalization_status,
                    normalization_error, result_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(evaluation_run_id) DO NOTHING
                RETURNING id
                """,
                (
                    evaluation_run_id, true_positives, false_positives,
                    false_negatives, precision, recall, f1_score,
                    severity_agreement, category_agreement,
                    duplicate_finding_count, normalization_status,
                    normalization_error, result_json, created_at,
                ),
            ).fetchone()
        return row[0] if row else None

    def get_evaluation_result(self, evaluation_run_id):
        row = self.db.execute(
            """
            SELECT id, evaluation_run_id, true_positives,
                   false_positives, false_negatives, precision, recall,
                   f1_score, severity_agreement, category_agreement,
                   duplicate_finding_count, normalization_status,
                   normalization_error, result_json, created_at
            FROM evaluation_results WHERE evaluation_run_id = ?
            """,
            (evaluation_run_id,),
        ).fetchone()
        return _row_to_evaluation_result(row) if row else None

    def create_execution(
        self,
        experiment_id,
        case_snapshot_id,
        provider_config_id,
        idempotency_key,
        status="PENDING",
        created_at=None,
    ):
        created_at = _now() if created_at is None else created_at
        with _repository_transaction(self.db):
            row = self.db.execute(
                """
                INSERT INTO executions (
                    experiment_id, case_snapshot_id, provider_config_id,
                    idempotency_key, status, created_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    experiment_id,
                    case_snapshot_id,
                    provider_config_id,
                    idempotency_key,
                    status,
                    created_at,
                ),
            )
        return row.lastrowid

    def get_execution(self, execution_id):
        row = self.db.execute(
            """
            SELECT id, experiment_id, case_snapshot_id, provider_config_id,
                   idempotency_key, status, created_at, started_at,
                   completed_at, lease_owner, lease_until, heartbeat_at
            FROM executions WHERE id = ?
            """,
            (execution_id,),
        ).fetchone()
        return _row_to_execution(row) if row else None

    def get_execution_by_combination(
        self, experiment_id, case_snapshot_id, provider_config_id
    ):
        row = self.db.execute(
            """
            SELECT id, experiment_id, case_snapshot_id, provider_config_id,
                   idempotency_key, status, created_at, started_at,
                   completed_at, lease_owner, lease_until, heartbeat_at
            FROM executions
            WHERE experiment_id = ?
              AND case_snapshot_id = ?
              AND provider_config_id = ?
            """,
            (experiment_id, case_snapshot_id, provider_config_id),
        ).fetchone()
        return _row_to_execution(row) if row else None

    def list_executions(self, experiment_id):
        rows = self.db.execute(
            """
            SELECT id, experiment_id, case_snapshot_id, provider_config_id,
                   idempotency_key, status, created_at, started_at,
                   completed_at, lease_owner, lease_until, heartbeat_at
            FROM executions
            WHERE experiment_id = ?
            ORDER BY created_at, id
            """,
            (experiment_id,),
        ).fetchall()
        return [_row_to_execution(row) for row in rows]

    def claim_pending_execution(
        self, lease_owner, lease_seconds, now=None, experiment_id=None
    ):
        now = _now() if now is None else now
        lease_until = now + lease_seconds
        with _repository_transaction(self.db):
            row = self.db.execute(
                """
                UPDATE executions
                SET status = 'RUNNING',
                    lease_owner = ?,
                    lease_until = ?,
                    started_at = COALESCE(started_at, ?),
                    heartbeat_at = ?
                WHERE id = (
                    SELECT execution.id
                    FROM executions execution
                    JOIN provider_configs config
                      ON config.id = execution.provider_config_id
                    LEFT JOIN quota_states quota
                      ON quota.provider_config_id = config.id
                    WHERE execution.status = 'PENDING'
                      AND (
                          ? IS NULL
                          OR execution.experiment_id = ?
                      )
                      AND NOT EXISTS (
                          SELECT 1
                          FROM review_attempts running
                          WHERE running.execution_id = execution.id
                            AND running.status = 'RUNNING'
                      )
                      AND COALESCE(
                          (
                              SELECT attempt.retry_scheduled_at
                              FROM review_attempts attempt
                              WHERE attempt.execution_id = execution.id
                              ORDER BY attempt.attempt_number DESC
                              LIMIT 1
                          ),
                          0
                      ) <= ?
                      AND (
                          quota.id IS NULL
                          OR quota.status = 'AVAILABLE'
                          OR (
                              quota.status = 'RATE_LIMITED'
                              AND quota.retry_after_at IS NOT NULL
                              AND quota.retry_after_at <= ?
                          )
                          OR (
                              quota.status = 'QUOTA_EXCEEDED'
                              AND quota.quota_reset_at IS NOT NULL
                              AND quota.quota_reset_at <= ?
                          )
                      )
                    ORDER BY execution.created_at, execution.id
                    LIMIT 1
                )
                RETURNING id
                """,
                (
                    lease_owner,
                    lease_until,
                    now,
                    now,
                    experiment_id,
                    experiment_id,
                    now,
                    now,
                    now,
                ),
            ).fetchone()
        return row[0] if row else None

    def heartbeat_execution(
        self,
        execution_id,
        lease_owner,
        lease_seconds,
        now=None,
    ):
        now = _now() if now is None else now
        lease_until = now + lease_seconds
        with _repository_transaction(self.db):
            cursor = self.db.execute(
                """
                UPDATE executions
                SET heartbeat_at = ?,
                    lease_until = MAX(COALESCE(lease_until, 0), ?)
                WHERE id = ?
                  AND status = 'RUNNING'
                  AND lease_owner = ?
                """,
                (now, lease_until, execution_id, lease_owner),
            )
        return cursor.rowcount == 1

    def transition_execution(self, execution_id, status, completed_at):
        with _repository_transaction(self.db):
            row = self.db.execute(
                """
                UPDATE executions
                SET status = ?,
                    completed_at = ?,
                    lease_owner = NULL,
                    lease_until = NULL,
                    heartbeat_at = NULL
                WHERE id = ?
                  AND status = 'RUNNING'
                RETURNING id
                """,
                (status, completed_at, execution_id),
            ).fetchone()
        return row[0] if row else None

    def transition_execution_to_pending(self, execution_id):
        with _repository_transaction(self.db):
            row = self.db.execute(
                """
                UPDATE executions
                SET status = 'PENDING',
                    completed_at = NULL,
                    lease_owner = NULL,
                    lease_until = NULL,
                    heartbeat_at = NULL
                WHERE id = ?
                  AND status = 'RUNNING'
                RETURNING id
                """,
                (execution_id,),
            ).fetchone()
        return row[0] if row else None

    def recover_expired_execution(self, execution_id, now):
        with _repository_transaction(self.db):
            row = self.db.execute(
                """
                UPDATE executions
                SET status = 'PENDING',
                    lease_owner = NULL,
                    lease_until = NULL,
                    heartbeat_at = NULL
                WHERE id = ?
                  AND status = 'RUNNING'
                  AND lease_until IS NOT NULL
                  AND lease_until < ?
                RETURNING id
                """,
                (execution_id, now),
            ).fetchone()
            if row is None:
                return None
            self.db.execute(
                """
                UPDATE review_attempts
                SET status = 'FAILED',
                    ended_at = ?,
                    duration_ms = MAX(
                        0,
                        (? - started_at) * 1000
                    ),
                    error_code = 'RECOVERED_LEASE_EXPIRED',
                    error_message =
                        'Lease expired with incomplete review attempt.'
                WHERE execution_id = ?
                  AND status = 'RUNNING'
                  AND ended_at IS NULL
                """,
                (now, now, execution_id),
            )
        return row[0] if row else None

    def recover_stale_running_attempts(self, execution_id, now):
        with _repository_transaction(self.db):
            cursor = self.db.execute(
                """
                UPDATE review_attempts
                SET status = 'FAILED',
                    ended_at = ?,
                    duration_ms = MAX(
                        0,
                        (? - started_at) * 1000
                    ),
                    error_code = 'RECOVERED_STALE_ATTEMPT',
                    error_message =
                        'Stale RUNNING attempt recovered while execution was pending.'
                WHERE execution_id = ?
                  AND status = 'RUNNING'
                  AND ended_at IS NULL
                """,
                (now, now, execution_id),
            )
        return cursor.rowcount

    def create_review_attempt(
        self,
        execution_id,
        attempt_number,
        status="PENDING",
        started_at=None,
        parent_attempt_id=None,
        retry_reason=None,
        retry_after_at=None,
        retry_scheduled_at=None,
        provider_request_id=None,
    ):
        started_at = _now() if started_at is None else started_at
        with _repository_transaction(self.db):
            row = self.db.execute(
                """
                INSERT INTO review_attempts (
                    execution_id, attempt_number, parent_attempt_id, status,
                    started_at, retry_reason, retry_after_at,
                    retry_scheduled_at, provider_request_id
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    execution_id,
                    attempt_number,
                    parent_attempt_id,
                    status,
                    started_at,
                    retry_reason,
                    retry_after_at,
                    retry_scheduled_at,
                    provider_request_id,
                ),
            )
        return row.lastrowid

    def create_review_attempt_sequential(
        self,
        execution_id,
        status="RUNNING",
        started_at=None,
        parent_attempt_id=None,
        retry_reason=None,
        retry_after_at=None,
        retry_scheduled_at=None,
        provider_request_id=None,
    ):
        started_at = _now() if started_at is None else started_at
        with _repository_transaction(self.db):
            row = self.db.execute(
                """
                INSERT INTO review_attempts (
                    execution_id, attempt_number, parent_attempt_id, status,
                    started_at, retry_reason, retry_after_at,
                    retry_scheduled_at, provider_request_id
                )
                SELECT ?, numbers.attempt_number, ?, ?, ?, ?, ?, ?, ?
                FROM (
                    SELECT COALESCE(MAX(attempt_number), 0) + 1
                           AS attempt_number
                    FROM review_attempts
                    WHERE execution_id = ?
                ) numbers
                WHERE NOT EXISTS (
                      SELECT 1
                      FROM review_attempts running
                      WHERE running.execution_id = ?
                        AND running.status = 'RUNNING'
                )
                RETURNING id
                """,
                (
                    execution_id,
                    parent_attempt_id,
                    status,
                    started_at,
                    retry_reason,
                    retry_after_at,
                    retry_scheduled_at,
                    provider_request_id,
                    execution_id,
                    execution_id,
                ),
            ).fetchone()
        return row[0] if row else None

    def get_review_attempt(self, attempt_id):
        row = self.db.execute(
            """
            SELECT id, execution_id, attempt_number, parent_attempt_id,
                   status, started_at, ended_at, duration_ms, error_code,
                   error_message, retry_reason, retry_after_at,
                   retry_scheduled_at, provider_request_id, lease_owner,
                   lease_until, heartbeat_at
            FROM review_attempts WHERE id = ?
            """,
            (attempt_id,),
        ).fetchone()
        return _row_to_attempt(row) if row else None

    def list_review_attempts(self, execution_id):
        rows = self.db.execute(
            """
            SELECT id, execution_id, attempt_number, parent_attempt_id,
                   status, started_at, ended_at, duration_ms, error_code,
                   error_message, retry_reason, retry_after_at,
                   retry_scheduled_at, provider_request_id, lease_owner,
                   lease_until, heartbeat_at
            FROM review_attempts
            WHERE execution_id = ?
            ORDER BY attempt_number
            """,
            (execution_id,),
        ).fetchall()
        return [_row_to_attempt(row) for row in rows]

    def complete_review_attempt(
        self,
        attempt_id,
        status,
        ended_at,
        duration_ms,
        error_code=None,
        error_message=None,
        provider_request_id=None,
    ):
        with _repository_transaction(self.db):
            row = self.db.execute(
                """
                UPDATE review_attempts
                SET status = ?,
                    ended_at = ?,
                    duration_ms = ?,
                    error_code = ?,
                    error_message = ?,
                    provider_request_id = COALESCE(?, provider_request_id)
                WHERE id = ?
                  AND status = 'RUNNING'
                  AND ended_at IS NULL
                RETURNING id
                """,
                (
                    status,
                    ended_at,
                    duration_ms,
                    error_code,
                    error_message,
                    provider_request_id,
                    attempt_id,
                ),
            ).fetchone()
        return row[0] if row else None

    def set_attempt_retry_metadata(
        self,
        attempt_id,
        retry_reason,
        retry_after_at,
        retry_scheduled_at,
    ):
        with _repository_transaction(self.db):
            row = self.db.execute(
                """
                UPDATE review_attempts
                SET retry_reason = ?,
                    retry_after_at = ?,
                    retry_scheduled_at = ?
                WHERE id = ?
                  AND status = 'FAILED'
                  AND retry_scheduled_at IS NULL
                RETURNING id
                """,
                (
                    retry_reason,
                    retry_after_at,
                    retry_scheduled_at,
                    attempt_id,
                ),
            ).fetchone()
        return row[0] if row else None

    def save_raw_review(
        self,
        attempt_id,
        raw_response,
        response_format,
        response_hash,
        provider_request_id=None,
        http_status=None,
        captured_at=None,
    ):
        captured_at = _now() if captured_at is None else captured_at
        with _repository_transaction(self.db):
            row = self.db.execute(
                """
                INSERT INTO raw_reviews (
                    attempt_id, raw_response, response_format, response_hash,
                    provider_request_id, http_status, captured_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    attempt_id,
                    raw_response,
                    response_format,
                    response_hash,
                    provider_request_id,
                    http_status,
                    captured_at,
                ),
            )
        return row.lastrowid

    def get_raw_review(self, raw_review_id):
        row = self.db.execute(
            """
            SELECT id, attempt_id, raw_response, response_format,
                   response_hash, provider_request_id, http_status, captured_at
            FROM raw_reviews WHERE id = ?
            """,
            (raw_review_id,),
        ).fetchone()
        return _row_to_raw_review(row) if row else None

    def get_quota_state(self, provider_config_id):
        row = self.db.execute(
            """
            SELECT id, provider_config_id, status, retry_after_at,
                   quota_reset_at, exhausted_at, last_429_at,
                   last_error_code, updated_at
            FROM quota_states WHERE provider_config_id = ?
            """,
            (provider_config_id,),
        ).fetchone()
        return _row_to_quota(row) if row else None

    def update_quota_state(
        self,
        provider_config_id,
        status,
        retry_after_at=None,
        quota_reset_at=None,
        exhausted_at=None,
        last_429_at=None,
        last_error_code=None,
        updated_at=None,
    ):
        updated_at = _now() if updated_at is None else updated_at
        with _repository_transaction(self.db):
            self.db.execute(
                """
                INSERT INTO quota_states (
                    provider_config_id, status, retry_after_at,
                    quota_reset_at, exhausted_at, last_429_at,
                    last_error_code, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(provider_config_id) DO UPDATE SET
                    status = excluded.status,
                    retry_after_at = excluded.retry_after_at,
                    quota_reset_at = excluded.quota_reset_at,
                    exhausted_at = excluded.exhausted_at,
                    last_429_at = excluded.last_429_at,
                    last_error_code = excluded.last_error_code,
                    updated_at = excluded.updated_at
                """,
                (
                    provider_config_id,
                    status,
                    retry_after_at,
                    quota_reset_at,
                    exhausted_at,
                    last_429_at,
                    last_error_code,
                    updated_at,
                ),
            )

    def update_quota_state_if_fresh(
        self,
        provider_config_id,
        status,
        retry_after_at=None,
        quota_reset_at=None,
        exhausted_at=None,
        last_429_at=None,
        last_error_code=None,
        updated_at=None,
    ):
        updated_at = _now() if updated_at is None else updated_at
        with _repository_transaction(self.db):
            row = self.db.execute(
                """
                INSERT INTO quota_states (
                    provider_config_id, status, retry_after_at,
                    quota_reset_at, exhausted_at, last_429_at,
                    last_error_code, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(provider_config_id) DO UPDATE SET
                    status = excluded.status,
                    retry_after_at = excluded.retry_after_at,
                    quota_reset_at = excluded.quota_reset_at,
                    exhausted_at = excluded.exhausted_at,
                    last_429_at = excluded.last_429_at,
                    last_error_code = excluded.last_error_code,
                    updated_at = excluded.updated_at
                WHERE quota_states.updated_at < excluded.updated_at
                RETURNING id
                """,
                (
                    provider_config_id,
                    status,
                    retry_after_at,
                    quota_reset_at,
                    exhausted_at,
                    last_429_at,
                    last_error_code,
                    updated_at,
                ),
            ).fetchone()
        return row[0] if row else None
