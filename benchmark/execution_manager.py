"""Orchestration for benchmark experiment and execution lifecycles."""

import sqlite3
import time

from .models import (
    CaseSnapshot,
    Execution,
    Experiment,
    ProviderConfig,
    ReviewAttempt,
)
from .retry_policy import RetryPolicy


def _now():
    return int(time.time())


def _as_id(value):
    if isinstance(
        value,
        (Experiment, CaseSnapshot, ProviderConfig, Execution, ReviewAttempt),
    ):
        return value.id
    return value


def _deduplicate(values):
    return list(dict.fromkeys(values))


class LeaseOwnerMismatchError(ValueError):
    """Raised when a worker does not own an execution lease."""


class ExecutionNotRunningError(ValueError):
    """Raised when a lifecycle operation requires a RUNNING execution."""


class InvalidAttemptError(ValueError):
    """Raised when an attempt lifecycle operation is invalid."""


class InvalidExecutionTransitionError(ValueError):
    """Raised when an execution transition is invalid."""


class RetrySchedulingError(ValueError):
    """Raised when retry scheduling cannot be completed."""


class ExecutionManager:
    """Coordinate experiment creation, execution generation, and leasing."""

    def __init__(self, repository, retry_policy=None, quota_manager=None):
        self.repository = repository
        self.retry_policy = retry_policy or RetryPolicy()
        if quota_manager is None:
            from .quota_manager import QuotaManager
            quota_manager = QuotaManager(repository)
        self.quota_manager = quota_manager

    def create_experiment(
        self,
        name,
        idempotency_key,
        source_commit=None,
        harness_version=None,
        protocol_version=None,
    ):
        existing = self.repository.get_experiment_by_idempotency_key(
            idempotency_key
        )
        if existing is not None:
            return existing
        try:
            experiment_id = self.repository.create_experiment(
                name,
                idempotency_key,
                source_commit=source_commit,
                harness_version=harness_version,
                protocol_version=protocol_version,
            )
        except sqlite3.IntegrityError:
            existing = self.repository.get_experiment_by_idempotency_key(
                idempotency_key
            )
            if existing is not None:
                return existing
            raise
        return self.repository.get_experiment(experiment_id)

    def generate_executions(
        self,
        experiment,
        case_snapshots,
        provider_configs,
    ):
        experiment_id = _as_id(experiment)
        experiment_record = self.repository.get_experiment(experiment_id)
        if experiment_record is None:
            raise ValueError(f"Experiment {experiment_id} does not exist.")

        snapshot_ids = _deduplicate(_as_id(value) for value in case_snapshots)
        config_ids = _deduplicate(_as_id(value) for value in provider_configs)
        for snapshot_id in snapshot_ids:
            snapshot = self.repository.get_case_snapshot(snapshot_id)
            if snapshot is None:
                raise ValueError(
                    f"Case snapshot {snapshot_id} does not exist."
                )
            if snapshot.experiment_id != experiment_id:
                raise ValueError(
                    f"Case snapshot {snapshot_id} does not belong to "
                    f"experiment {experiment_id}."
                )
        for config_id in config_ids:
            if self.repository.get_provider_config(config_id) is None:
                raise ValueError(
                    f"Provider configuration {config_id} does not exist."
                )

        combinations = [
            (snapshot_id, config_id)
            for snapshot_id in snapshot_ids
            for config_id in config_ids
        ]
        with self.repository.transaction():
            for snapshot_id, config_id in combinations:
                idempotency_key = (
                    f"experiment:{experiment_id}:"
                    f"case:{snapshot_id}:provider:{config_id}"
                )
                try:
                    self.repository.create_execution(
                        experiment_id,
                        snapshot_id,
                        config_id,
                        idempotency_key,
                    )
                except sqlite3.IntegrityError:
                    existing = (
                        self.repository.get_execution_by_combination(
                            experiment_id, snapshot_id, config_id
                        )
                    )
                    if existing is None:
                        raise

        return [
            self.repository.get_execution_by_combination(
                experiment_id, snapshot_id, config_id
            )
            for snapshot_id, config_id in combinations
        ]

    def claim_pending_execution(
        self,
        lease_owner,
        lease_seconds=300,
        now=None,
    ):
        if not isinstance(lease_owner, str) or not lease_owner.strip():
            raise ValueError("lease_owner must be a non-empty string.")
        if lease_seconds <= 0:
            raise ValueError("lease_seconds must be greater than zero.")
        now = _now() if now is None else now
        execution_id = self.repository.claim_pending_execution(
            lease_owner,
            lease_seconds,
            now=now,
        )
        if execution_id is None:
            return None
        return self.repository.get_execution(execution_id)

    def claim_pending_execution_for_experiment(
        self,
        experiment_id,
        lease_owner,
        lease_seconds=300,
        now=None,
    ):
        if self.repository.get_experiment(experiment_id) is None:
            raise ValueError(f"Experiment {experiment_id} does not exist.")
        if not isinstance(lease_owner, str) or not lease_owner.strip():
            raise ValueError("lease_owner must be a non-empty string.")
        if lease_seconds <= 0:
            raise ValueError("lease_seconds must be greater than zero.")
        now = _now() if now is None else now
        execution_id = self.repository.claim_pending_execution(
            lease_owner,
            lease_seconds,
            now=now,
            experiment_id=experiment_id,
        )
        if execution_id is None:
            return None
        return self.repository.get_execution(execution_id)

    def heartbeat(
        self,
        execution_id,
        lease_owner,
        lease_seconds=300,
        now=None,
    ):
        if lease_seconds <= 0:
            raise ValueError("lease_seconds must be greater than zero.")
        execution = self.repository.get_execution(execution_id)
        if execution is None:
            raise ValueError(f"Execution {execution_id} does not exist.")
        if execution.status != "RUNNING":
            raise ExecutionNotRunningError(
                f"Execution {execution_id} is not RUNNING."
            )
        if execution.lease_owner != lease_owner:
            raise LeaseOwnerMismatchError(
                f"Worker {lease_owner} does not own execution {execution_id}."
            )
        now = _now() if now is None else now
        updated = self.repository.heartbeat_execution(
            execution_id,
            lease_owner,
            lease_seconds,
            now=now,
        )
        if not updated:
            raise LeaseOwnerMismatchError(
                f"Worker {lease_owner} does not own execution {execution_id} "
                "or it is no longer RUNNING."
            )
        return self.repository.get_execution(execution_id)

    def create_review_attempt(
        self,
        execution,
        parent_attempt=None,
        retry_reason=None,
        retry_after_at=None,
        retry_scheduled_at=None,
        provider_request_id=None,
        started_at=None,
    ):
        execution_id = _as_id(execution)
        execution_record = self.repository.get_execution(execution_id)
        if execution_record is None:
            raise ValueError(f"Execution {execution_id} does not exist.")
        if execution_record.status != "RUNNING":
            raise ExecutionNotRunningError(
                f"Execution {execution_id} is not RUNNING."
            )
        parent_id = _as_id(parent_attempt)
        if parent_id is not None:
            parent = self.repository.get_review_attempt(parent_id)
            if parent is None:
                raise InvalidAttemptError(
                    f"Parent attempt {parent_id} does not exist."
                )
            if parent.execution_id != execution_id:
                raise InvalidAttemptError(
                    "Parent attempt does not belong to the execution."
                )
            if parent.status not in {
                "COMPLETED", "FAILED", "QUOTA_EXCEEDED", "CANCELLED"
            }:
                raise InvalidAttemptError(
                    "Parent attempt must be in a terminal status."
                )
        started_at = _now() if started_at is None else started_at
        attempt_id = self.repository.create_review_attempt_sequential(
            execution_id,
            status="RUNNING",
            started_at=started_at,
            parent_attempt_id=parent_id,
            retry_reason=retry_reason,
            retry_after_at=retry_after_at,
            retry_scheduled_at=retry_scheduled_at,
            provider_request_id=provider_request_id,
        )
        if attempt_id is None:
            raise InvalidAttemptError(
                "Could not create a sequential review attempt."
            )
        return self.repository.get_review_attempt(attempt_id)

    def complete_review_attempt(
        self,
        attempt,
        provider_request_id=None,
        ended_at=None,
    ):
        attempt_id = _as_id(attempt)
        attempt_record = self.repository.get_review_attempt(attempt_id)
        if attempt_record is None:
            raise ValueError(f"Review attempt {attempt_id} does not exist.")
        if attempt_record.status != "RUNNING" or attempt_record.ended_at is not None:
            raise InvalidAttemptError(
                f"Review attempt {attempt_id} is not an incomplete RUNNING "
                "attempt."
            )
        ended_at = _now() if ended_at is None else ended_at
        if ended_at < attempt_record.started_at:
            raise ValueError("Attempt completion cannot precede its start.")
        duration_ms = (ended_at - attempt_record.started_at) * 1000
        updated_id = self.repository.complete_review_attempt(
            attempt_id,
            "COMPLETED",
            ended_at,
            duration_ms,
            provider_request_id=provider_request_id,
        )
        if updated_id is None:
            raise InvalidAttemptError(
                f"Review attempt {attempt_id} was already completed."
            )
        return self.repository.get_review_attempt(updated_id)

    def fail_review_attempt(
        self,
        attempt,
        error_code=None,
        error_message=None,
        provider_request_id=None,
        ended_at=None,
    ):
        attempt_id = _as_id(attempt)
        attempt_record = self.repository.get_review_attempt(attempt_id)
        if attempt_record is None:
            raise ValueError(f"Review attempt {attempt_id} does not exist.")
        if attempt_record.status != "RUNNING" or attempt_record.ended_at is not None:
            raise InvalidAttemptError(
                f"Review attempt {attempt_id} is not an incomplete RUNNING "
                "attempt."
            )
        ended_at = _now() if ended_at is None else ended_at
        if ended_at < attempt_record.started_at:
            raise ValueError("Attempt failure cannot precede its start.")
        duration_ms = (ended_at - attempt_record.started_at) * 1000
        updated_id = self.repository.complete_review_attempt(
            attempt_id,
            "FAILED",
            ended_at,
            duration_ms,
            error_code=error_code,
            error_message=error_message,
            provider_request_id=provider_request_id,
        )
        if updated_id is None:
            raise InvalidAttemptError(
                f"Review attempt {attempt_id} was already completed."
            )
        return self.repository.get_review_attempt(updated_id)

    def handle_failed_attempt(
        self,
        execution,
        attempt,
        error_code=None,
        error_message=None,
        http_status=None,
        retry_after_at=None,
        provider_request_id=None,
        ended_at=None,
        now=None,
        policy=None,
    ):
        execution_id = _as_id(execution)
        attempt_id = _as_id(attempt)
        execution_record = self.repository.get_execution(execution_id)
        if execution_record is None:
            raise ValueError(f"Execution {execution_id} does not exist.")
        if execution_record.status != "RUNNING":
            raise ExecutionNotRunningError(
                f"Execution {execution_id} is not RUNNING."
            )
        attempt_record = self.repository.get_review_attempt(attempt_id)
        if (
            attempt_record is None
            or attempt_record.execution_id != execution_id
            or attempt_record.status != "RUNNING"
        ):
            raise InvalidAttemptError(
                "Failed attempt must belong to the execution and be RUNNING."
            )
        now = _now() if now is None else now
        failed_attempt = self.fail_review_attempt(
            attempt_record,
            error_code=error_code,
            error_message=error_message,
            provider_request_id=provider_request_id,
            ended_at=ended_at or now,
        )
        policy = policy or self.retry_policy
        classification = policy.classify(
            error_code=error_code,
            http_status=http_status,
            error_message=error_message,
        )
        decision = policy.decide(
            failed_attempt.attempt_number,
            classification,
            now,
            retry_after_at=retry_after_at,
        )
        if classification == "QUOTA_EXHAUSTED":
            self.quota_manager.mark_quota_exhausted(
                execution_record.provider_config_id,
                decision.retry_at,
                now,
                error_code=error_code,
            )
        elif http_status == 429:
            self.quota_manager.mark_rate_limited(
                execution_record.provider_config_id,
                decision.retry_at,
                now,
                error_code=error_code,
            )
        if not decision.retryable:
            failed_execution = self.fail_execution(
                execution_record,
                failed_attempt,
                completed_at=now,
            )
            return {
                "attempt": failed_attempt,
                "decision": decision,
                "execution": failed_execution,
            }
        with self.repository.transaction():
            metadata_id = self.repository.set_attempt_retry_metadata(
                failed_attempt.id,
                decision.reason,
                retry_after_at,
                decision.retry_at,
            )
            if metadata_id is None:
                raise RetrySchedulingError(
                    "Retry metadata could not be persisted."
                )
            pending_id = self.repository.transition_execution_to_pending(
                execution_id
            )
            if pending_id is None:
                raise RetrySchedulingError(
                    "Execution could not become eligible for retry."
                )
        return {
            "attempt": self.repository.get_review_attempt(failed_attempt.id),
            "decision": decision,
            "execution": self.repository.get_execution(execution_id),
        }

    def complete_execution(
        self,
        execution,
        final_attempt,
        completed_at=None,
    ):
        execution_id = _as_id(execution)
        attempt_id = _as_id(final_attempt)
        execution_record = self.repository.get_execution(execution_id)
        if execution_record is None:
            raise ValueError(f"Execution {execution_id} does not exist.")
        if execution_record.status != "RUNNING":
            raise ExecutionNotRunningError(
                f"Execution {execution_id} is not RUNNING."
            )
        attempt = self.repository.get_review_attempt(attempt_id)
        if (
            attempt is None
            or attempt.execution_id != execution_id
            or attempt.status != "COMPLETED"
        ):
            raise InvalidAttemptError(
                "Final attempt must belong to the execution and be COMPLETED."
            )
        completed_at = _now() if completed_at is None else completed_at
        transitioned_id = self.repository.transition_execution(
            execution_id, "COMPLETED", completed_at
        )
        if transitioned_id is None:
            raise InvalidExecutionTransitionError(
                f"Execution {execution_id} is no longer RUNNING."
            )
        return self.repository.get_execution(transitioned_id)

    def fail_execution(
        self,
        execution,
        final_attempt,
        completed_at=None,
    ):
        execution_id = _as_id(execution)
        attempt_id = _as_id(final_attempt)
        execution_record = self.repository.get_execution(execution_id)
        if execution_record is None:
            raise ValueError(f"Execution {execution_id} does not exist.")
        if execution_record.status != "RUNNING":
            raise ExecutionNotRunningError(
                f"Execution {execution_id} is not RUNNING."
            )
        attempt = self.repository.get_review_attempt(attempt_id)
        if (
            attempt is None
            or attempt.execution_id != execution_id
            or attempt.status != "FAILED"
        ):
            raise InvalidAttemptError(
                "Final attempt must belong to the execution and be FAILED."
            )
        completed_at = _now() if completed_at is None else completed_at
        transitioned_id = self.repository.transition_execution(
            execution_id, "FAILED", completed_at
        )
        if transitioned_id is None:
            raise InvalidExecutionTransitionError(
                f"Execution {execution_id} is no longer RUNNING."
            )
        return self.repository.get_execution(transitioned_id)

    def recover_expired_execution(self, execution, now=None):
        execution_id = _as_id(execution)
        execution_record = self.repository.get_execution(execution_id)
        if execution_record is None:
            raise ValueError(f"Execution {execution_id} does not exist.")
        now = _now() if now is None else now
        if (
            execution_record.status != "RUNNING"
            or execution_record.lease_until is None
            or execution_record.lease_until >= now
        ):
            return False
        recovered_id = self.repository.recover_expired_execution(
            execution_id, now
        )
        return recovered_id is not None

    def resume_experiment(self, experiment, now=None):
        experiment_id = _as_id(experiment)
        experiment_record = self.repository.get_experiment(experiment_id)
        if experiment_record is None:
            raise ValueError(f"Experiment {experiment_id} does not exist.")
        now = _now() if now is None else now
        executions = self.repository.list_executions(experiment_id)
        completed = [
            execution for execution in executions
            if execution.status == "COMPLETED"
        ]
        failed = [
            execution for execution in executions
            if execution.status == "FAILED"
        ]
        recovered_ids = []
        with self.repository.transaction():
            for execution in executions:
                if (
                    execution.status == "RUNNING"
                    and execution.lease_until is not None
                    and execution.lease_until < now
                ):
                    recovered_id = self.repository.recover_expired_execution(
                        execution.id, now
                    )
                    if recovered_id is not None:
                        recovered_ids.append(recovered_id)
                elif execution.status == "PENDING":
                    self.repository.recover_stale_running_attempts(
                        execution.id,
                        now,
                    )
        refreshed = self.repository.list_executions(experiment_id)
        pending = [
            execution for execution in refreshed
            if execution.status == "PENDING"
        ]
        running = [
            execution for execution in refreshed
            if execution.status == "RUNNING"
        ]
        incomplete = [
            execution for execution in refreshed
            if execution.status in {"PENDING", "RUNNING"}
        ]
        return {
            "experiment_id": experiment_id,
            "resumed": len(recovered_ids),
            "resumed_execution_ids": recovered_ids,
            "completed": len(completed),
            "completed_execution_ids": [e.id for e in completed],
            "failed": len(failed),
            "failed_execution_ids": [e.id for e in failed],
            "pending": len(pending),
            "claimable": len(pending),
            "running": len(running),
            "incomplete": len(incomplete),
        }
