import sqlite3
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from benchmark.database import connect_benchmark
from benchmark.execution_manager import (
    ExecutionManager,
    ExecutionNotRunningError,
    InvalidAttemptError,
    InvalidExecutionTransitionError,
)
from benchmark.migrations import run_benchmark_migrations
from benchmark.repository import BenchmarkRepository


class BenchmarkExecutionRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tempdir.cleanup)
        self.db_path = Path(self.tempdir.name) / "benchmark.sqlite"
        self.db = connect_benchmark(self.db_path)
        self.addCleanup(lambda: self.db.close())
        run_benchmark_migrations(self.db)
        self.repo = BenchmarkRepository(self.db)
        self.manager = ExecutionManager(self.repo)

    def _create_provider_config(self, name="fake", config_hash="config"):
        provider_id = self.repo.create_provider(name, "fake")
        return self.repo.create_provider_config(
            provider_id, "fake-model", "{}", config_hash, "1"
        )

    def _create_experiment(self, key="experiment-key"):
        return self.manager.create_experiment("experiment", key)

    def _create_execution(self, experiment=None, case_id="01"):
        experiment = experiment or self._create_experiment()
        snapshot = self.repo.create_case_snapshot(
            experiment.id,
            case_id,
            "title",
            "body",
            "patch",
            None,
            f"hash-{case_id}",
        )
        config = self._create_provider_config(
            f"provider-{case_id}", f"config-{case_id}"
        )
        execution = self.manager.generate_executions(
            experiment, [snapshot], [config]
        )[0]
        return experiment, execution

    def _claim(self, execution, now=100):
        return self.manager.claim_pending_execution(
            "worker-1", lease_seconds=60, now=now
        )

    def _complete_attempt(self, attempt, ended_at=110):
        return self.manager.complete_review_attempt(
            attempt, provider_request_id="request-1", ended_at=ended_at
        )

    def test_create_first_review_attempt(self):
        _, execution = self._create_execution()
        self._claim(execution)
        attempt = self.manager.create_review_attempt(
            execution, started_at=100
        )
        self.assertEqual(attempt.attempt_number, 1)
        self.assertEqual(attempt.status, "RUNNING")
        self.assertEqual(attempt.started_at, 100)

    def test_sequential_attempt_numbering(self):
        _, execution = self._create_execution()
        self._claim(execution)
        first = self.manager.create_review_attempt(execution, started_at=100)
        self._complete_attempt(first, 110)
        second = self.manager.create_review_attempt(
            execution, parent_attempt=first, started_at=120
        )
        self.assertEqual(first.attempt_number, 1)
        self.assertEqual(second.attempt_number, 2)
        self.assertEqual(second.parent_attempt_id, first.id)

    def test_invalid_execution_reference(self):
        with self.assertRaisesRegex(ValueError, "Execution"):
            self.manager.create_review_attempt(999)

    def test_attempt_cannot_be_created_for_completed_execution(self):
        _, execution = self._create_execution()
        self._claim(execution)
        attempt = self.manager.create_review_attempt(execution, started_at=100)
        attempt = self._complete_attempt(attempt)
        self.manager.complete_execution(execution, attempt, completed_at=120)
        with self.assertRaises(ExecutionNotRunningError):
            self.manager.create_review_attempt(execution)

    def test_attempt_cannot_be_created_for_failed_execution(self):
        _, execution = self._create_execution()
        self._claim(execution)
        attempt = self.manager.create_review_attempt(execution, started_at=100)
        attempt = self.manager.fail_review_attempt(
            attempt, error_code="E", ended_at=110
        )
        self.manager.fail_execution(execution, attempt, completed_at=120)
        with self.assertRaises(ExecutionNotRunningError):
            self.manager.create_review_attempt(execution)

    def test_valid_attempt_completion(self):
        _, execution = self._create_execution()
        self._claim(execution)
        attempt = self.manager.create_review_attempt(execution, started_at=100)
        completed = self._complete_attempt(attempt, 110)
        self.assertEqual(completed.status, "COMPLETED")
        self.assertEqual(completed.ended_at, 110)
        self.assertEqual(completed.duration_ms, 10000)
        self.assertEqual(completed.provider_request_id, "request-1")

    def test_attempt_failure_and_error_persistence(self):
        _, execution = self._create_execution()
        self._claim(execution)
        attempt = self.manager.create_review_attempt(execution, started_at=100)
        failed = self.manager.fail_review_attempt(
            attempt,
            error_code="TIMEOUT",
            error_message="timed out",
            provider_request_id="request-2",
            ended_at=115,
        )
        self.assertEqual(failed.status, "FAILED")
        self.assertEqual(failed.error_code, "TIMEOUT")
        self.assertEqual(failed.error_message, "timed out")
        self.assertEqual(failed.provider_request_id, "request-2")
        self.assertEqual(failed.duration_ms, 15000)

    def test_execution_completion(self):
        _, execution = self._create_execution()
        self._claim(execution)
        attempt = self.manager.create_review_attempt(execution, started_at=100)
        attempt = self._complete_attempt(attempt)
        completed = self.manager.complete_execution(
            execution, attempt, completed_at=120
        )
        self.assertEqual(completed.status, "COMPLETED")
        self.assertEqual(completed.completed_at, 120)

    def test_execution_failure(self):
        _, execution = self._create_execution()
        self._claim(execution)
        attempt = self.manager.create_review_attempt(execution, started_at=100)
        attempt = self.manager.fail_review_attempt(
            attempt, error_code="E", ended_at=110
        )
        failed = self.manager.fail_execution(
            execution, attempt, completed_at=120
        )
        self.assertEqual(failed.status, "FAILED")
        self.assertEqual(failed.completed_at, 120)

    def test_invalid_lifecycle_transitions(self):
        _, execution = self._create_execution()
        self._claim(execution)
        attempt = self.manager.create_review_attempt(execution, started_at=100)
        with self.assertRaises(InvalidAttemptError):
            self.manager.complete_execution(execution, attempt)
        with self.assertRaises(InvalidAttemptError):
            self.manager.fail_execution(execution, attempt)

    def test_completed_execution_cannot_be_overwritten(self):
        _, execution = self._create_execution()
        self._claim(execution)
        attempt = self.manager.create_review_attempt(execution, started_at=100)
        attempt = self._complete_attempt(attempt)
        self.manager.complete_execution(execution, attempt, completed_at=120)
        with self.assertRaises(ExecutionNotRunningError):
            self.manager.fail_execution(execution, attempt)

    def test_expired_lease_recovery(self):
        _, execution = self._create_execution()
        self._claim(execution, now=100)
        recovered = self.manager.recover_expired_execution(
            execution, now=161
        )
        self.assertTrue(recovered)
        recovered_execution = self.repo.get_execution(execution.id)
        self.assertEqual(recovered_execution.status, "PENDING")
        self.assertIsNone(recovered_execution.lease_owner)
        self.assertIsNone(recovered_execution.lease_until)

    def test_unexpired_lease_is_not_recovered(self):
        _, execution = self._create_execution()
        self._claim(execution, now=100)
        self.assertFalse(
            self.manager.recover_expired_execution(execution, now=160)
        )

    def test_direct_unexpired_recovery_does_not_fail_attempt(self):
        _, execution = self._create_execution()
        self._claim(execution, now=100)
        attempt = self.manager.create_review_attempt(execution, started_at=100)
        recovered_id = self.repo.recover_expired_execution(
            execution.id,
            now=160,
        )
        self.assertIsNone(recovered_id)
        persisted = self.repo.get_review_attempt(attempt.id)
        self.assertEqual(persisted.status, "RUNNING")

    def test_completed_execution_is_not_recovered(self):
        _, execution = self._create_execution()
        self._claim(execution)
        attempt = self.manager.create_review_attempt(execution, started_at=100)
        attempt = self._complete_attempt(attempt)
        self.manager.complete_execution(execution, attempt, completed_at=120)
        self.assertFalse(
            self.manager.recover_expired_execution(execution, now=300)
        )

    def test_recovery_preserves_attempt_history(self):
        _, execution = self._create_execution()
        self._claim(execution)
        attempt = self.manager.create_review_attempt(execution, started_at=100)
        self._complete_attempt(attempt)
        self.manager.recover_expired_execution(execution, now=161)
        attempts = self.repo.list_review_attempts(execution.id)
        self.assertEqual(len(attempts), 1)
        self.assertEqual(attempts[0].id, attempt.id)

    def test_recovery_does_not_create_duplicate_attempts(self):
        _, execution = self._create_execution()
        self._claim(execution)
        attempt = self.manager.create_review_attempt(execution, started_at=100)
        self.manager.recover_expired_execution(execution, now=161)
        self.assertEqual(
            len(self.repo.list_review_attempts(execution.id)), 1
        )
        self.assertEqual(
            self.repo.list_review_attempts(execution.id)[0].id, attempt.id
        )

    def test_expired_lease_fails_stale_running_attempt(self):
        _, execution = self._create_execution()
        self._claim(execution, now=100)
        attempt = self.manager.create_review_attempt(execution, started_at=100)
        recovered = self.manager.recover_expired_execution(
            execution, now=161
        )
        self.assertTrue(recovered)
        persisted = self.repo.get_review_attempt(attempt.id)
        self.assertEqual(persisted.status, "FAILED")
        self.assertEqual(persisted.error_code, "RECOVERED_LEASE_EXPIRED")
        self.assertEqual(persisted.ended_at, 161)
        self.assertEqual(persisted.duration_ms, 61000)
        claimed = self.manager.claim_pending_execution(
            "worker-2", lease_seconds=60, now=161
        )
        retry = self.manager.create_review_attempt(
            claimed,
            started_at=161,
        )
        self.assertEqual(retry.attempt_number, 2)

    def test_pending_execution_repairs_stale_running_attempt(self):
        _, execution = self._create_execution()
        self._claim(execution, now=100)
        attempt = self.manager.create_review_attempt(execution, started_at=100)
        self.repo.transition_execution_to_pending(execution.id)
        summary = self.manager.resume_experiment(execution.experiment_id, now=161)
        persisted = self.repo.get_review_attempt(attempt.id)
        self.assertEqual(persisted.status, "FAILED")
        self.assertEqual(persisted.error_code, "RECOVERED_STALE_ATTEMPT")
        self.assertEqual(summary["resumed"], 0)
        claimed = self.manager.claim_pending_execution(
            "worker-2", lease_seconds=60, now=161
        )
        retry = self.manager.create_review_attempt(
            claimed,
            started_at=161,
        )
        self.assertEqual(retry.attempt_number, 2)

    def test_two_workers_cannot_create_concurrent_attempts(self):
        _, execution = self._create_execution()
        self._claim(execution, now=100)
        barrier = threading.Barrier(2)
        results = []

        def create():
            connection = connect_benchmark(self.db_path)
            try:
                manager = ExecutionManager(BenchmarkRepository(connection))
                barrier.wait()
                try:
                    results.append(
                        manager.create_review_attempt(
                            execution,
                            started_at=100,
                        )
                    )
                except Exception:
                    results.append(None)
            finally:
                connection.close()

        threads = [threading.Thread(target=create) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(sum(result is not None for result in results), 1)
        attempts = self.repo.list_review_attempts(execution.id)
        self.assertEqual(len(attempts), 1)
        self.assertEqual(attempts[0].status, "RUNNING")

    def test_sequential_attempt_creation_rejects_existing_running(self):
        _, execution = self._create_execution()
        self._claim(execution, now=100)
        first = self.manager.create_review_attempt(execution, started_at=100)
        second = self.repo.create_review_attempt_sequential(
            execution.id,
            status="RUNNING",
            started_at=170,
        )
        self.assertIsNone(second)
        attempts = self.repo.list_review_attempts(execution.id)
        self.assertEqual(len(attempts), 1)
        self.assertEqual(attempts[0].id, first.id)

    def test_two_workers_cannot_recover_same_execution(self):
        _, execution = self._create_execution()
        self._claim(execution)
        barrier = threading.Barrier(2)
        results = []

        def recover():
            connection = connect_benchmark(self.db_path)
            try:
                manager = ExecutionManager(BenchmarkRepository(connection))
                barrier.wait()
                results.append(
                    manager.recover_expired_execution(execution, now=161)
                )
            finally:
                connection.close()

        threads = [threading.Thread(target=recover) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(sum(results), 1)

    def test_resume_incomplete_experiment(self):
        experiment = self._create_experiment()
        _, execution = self._create_execution(experiment, "01")
        self._claim(execution, now=100)
        summary = self.manager.resume_experiment(experiment, now=161)
        self.assertEqual(summary["resumed"], 1)
        self.assertEqual(summary["claimable"], 1)
        self.assertEqual(summary["incomplete"], 1)

    def test_resume_preserves_completed_executions(self):
        experiment = self._create_experiment()
        _, execution = self._create_execution(experiment, "01")
        self._claim(execution)
        attempt = self.manager.create_review_attempt(execution, started_at=100)
        attempt = self._complete_attempt(attempt)
        self.manager.complete_execution(execution, attempt, completed_at=120)
        summary = self.manager.resume_experiment(experiment, now=300)
        self.assertEqual(summary["completed"], 1)
        self.assertEqual(summary["completed_execution_ids"], [execution.id])
        self.assertEqual(self.repo.get_execution(execution.id).status,
                         "COMPLETED")

    def test_resume_does_not_duplicate_completed_work(self):
        experiment = self._create_experiment()
        _, execution = self._create_execution(experiment, "01")
        self._claim(execution)
        attempt = self.manager.create_review_attempt(execution, started_at=100)
        attempt = self._complete_attempt(attempt)
        self.manager.complete_execution(execution, attempt, completed_at=120)
        self.manager.resume_experiment(experiment, now=300)
        self.assertEqual(
            self.db.execute("SELECT COUNT(*) FROM executions").fetchone()[0],
            1,
        )

    def test_resume_handles_no_incomplete_executions(self):
        experiment = self._create_experiment()
        summary = self.manager.resume_experiment(experiment, now=300)
        self.assertEqual(summary["incomplete"], 0)
        self.assertEqual(summary["resumed"], 0)
        self.assertEqual(summary["claimable"], 0)

    def test_persistence_after_database_reopening(self):
        _, execution = self._create_execution()
        self._claim(execution)
        attempt = self.manager.create_review_attempt(execution, started_at=100)
        self._complete_attempt(attempt)
        self.db.close()
        self.db = connect_benchmark(self.db_path)
        self.repo = BenchmarkRepository(self.db)
        self.manager = ExecutionManager(self.repo)
        persisted = self.repo.get_review_attempt(attempt.id)
        self.assertEqual(persisted.status, "COMPLETED")

    def test_transaction_rollback_on_lifecycle_failure(self):
        experiment = self._create_experiment()
        _, execution = self._create_execution(experiment, "01")
        self._claim(execution, now=100)
        original = self.repo.recover_expired_execution
        calls = 0

        def fail_second(*args, **kwargs):
            nonlocal calls
            calls += 1
            if calls == 2:
                raise sqlite3.IntegrityError("forced failure")
            return original(*args, **kwargs)

        _, execution2 = self._create_execution(experiment, "02")
        self._claim(execution2, now=100)
        with patch.object(
            self.repo, "recover_expired_execution", side_effect=fail_second
        ):
            with self.assertRaises(sqlite3.IntegrityError):
                self.manager.resume_experiment(experiment, now=161)
        self.assertEqual(
            self.repo.get_execution(execution.id).status, "RUNNING"
        )
        self.assertEqual(
            self.repo.get_execution(execution2.id).status, "RUNNING"
        )


if __name__ == "__main__":
    unittest.main()
