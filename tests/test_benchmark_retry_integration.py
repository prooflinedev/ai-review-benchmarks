import tempfile
import threading
import unittest
from pathlib import Path

from benchmark.database import connect_benchmark
from benchmark.execution_manager import ExecutionManager, ExecutionNotRunningError
from benchmark.migrations import run_benchmark_migrations
from benchmark.repository import BenchmarkRepository
from benchmark.retry_policy import RetryPolicy


class RetryIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tempdir.cleanup)
        self.db_path = Path(self.tempdir.name) / "benchmark.sqlite"
        self.db = connect_benchmark(self.db_path)
        self.addCleanup(self.db.close)
        run_benchmark_migrations(self.db)
        self.repo = BenchmarkRepository(self.db)
        self.policy = RetryPolicy(
            max_retries=3,
            base_delay=10,
            max_delay=100,
            jitter=lambda delay: delay,
        )
        self.manager = ExecutionManager(self.repo, retry_policy=self.policy)

    def _create_execution(self):
        experiment = self.manager.create_experiment(
            "experiment", "experiment-key"
        )
        snapshot = self.repo.create_case_snapshot(
            experiment.id, "01", "title", "body", "patch", None, "hash"
        )
        provider = self.repo.create_provider("fake", "fake")
        config = self.repo.create_provider_config(
            provider, "model", "{}", "config", "1"
        )
        execution = self.manager.generate_executions(
            experiment, [snapshot], [config]
        )[0]
        claimed = self.manager.claim_pending_execution(
            "worker-1", lease_seconds=60, now=100
        )
        attempt = self.manager.create_review_attempt(
            claimed, started_at=100
        )
        return experiment, execution, claimed, attempt

    def test_temporary_failure_schedules_retry(self):
        _, execution, _, attempt = self._create_execution()
        result = self.manager.handle_failed_attempt(
            execution,
            attempt,
            error_code="TIMEOUT",
            error_message="timeout",
            ended_at=110,
            now=110,
        )
        self.assertTrue(result["decision"].retryable)
        self.assertEqual(result["execution"].status, "PENDING")
        self.assertEqual(result["attempt"].retry_scheduled_at, 120)

    def test_permanent_failure_does_not_retry(self):
        _, execution, _, attempt = self._create_execution()
        result = self.manager.handle_failed_attempt(
            execution,
            attempt,
            error_code="INVALID_REQUEST",
            http_status=400,
            ended_at=110,
            now=110,
        )
        self.assertFalse(result["decision"].retryable)
        self.assertEqual(result["execution"].status, "FAILED")

    def test_http_429_updates_quota_state(self):
        _, execution, _, attempt = self._create_execution()
        result = self.manager.handle_failed_attempt(
            execution,
            attempt,
            error_code="429",
            http_status=429,
            retry_after_at=200,
            ended_at=110,
            now=110,
        )
        state = self.manager.quota_manager.get_state(
            execution.provider_config_id
        )
        self.assertEqual(state.status, "RATE_LIMITED")
        self.assertEqual(state.retry_after_at, 200)
        self.assertTrue(result["decision"].retryable)

    def test_retry_blocked_while_quota_unavailable(self):
        _, execution, _, attempt = self._create_execution()
        self.manager.handle_failed_attempt(
            execution,
            attempt,
            error_code="429",
            http_status=429,
            retry_after_at=200,
            ended_at=110,
            now=110,
        )
        self.assertIsNone(
            self.manager.claim_pending_execution(
                "worker-2", lease_seconds=60, now=150
            )
        )

    def test_retry_eligible_after_quota_reset(self):
        _, execution, _, attempt = self._create_execution()
        self.manager.handle_failed_attempt(
            execution,
            attempt,
            error_code="429",
            http_status=429,
            retry_after_at=200,
            ended_at=110,
            now=110,
        )
        claimed = self.manager.claim_pending_execution(
            "worker-2", lease_seconds=60, now=200
        )
        self.assertEqual(claimed.id, execution.id)

    def test_retry_creates_new_attempt_with_history(self):
        _, execution, claimed, attempt = self._create_execution()
        self.manager.handle_failed_attempt(
            execution,
            attempt,
            error_code="TIMEOUT",
            ended_at=110,
            now=110,
        )
        claimed = self.manager.claim_pending_execution(
            "worker-2", lease_seconds=60, now=120
        )
        retry = self.manager.create_review_attempt(
            claimed,
            parent_attempt=attempt,
            retry_reason="temporary",
            started_at=120,
        )
        self.assertEqual(retry.attempt_number, 2)
        self.assertEqual(retry.parent_attempt_id, attempt.id)
        self.assertEqual(len(self.repo.list_review_attempts(execution.id)), 2)

    def test_latest_null_retry_schedule_claims_immediately(self):
        _, execution, _, attempt = self._create_execution()
        self.manager.handle_failed_attempt(
            execution,
            attempt,
            error_code="TIMEOUT",
            ended_at=110,
            now=110,
        )
        claimed = self.manager.claim_pending_execution(
            "worker-2", lease_seconds=60, now=120
        )
        retry = self.manager.create_review_attempt(
            claimed,
            parent_attempt=attempt,
            started_at=120,
        )
        self.manager.fail_review_attempt(
            retry,
            error_code="RECOVERED_STALE_ATTEMPT",
            error_message="stale",
            ended_at=130,
        )
        self.repo.transition_execution_to_pending(execution.id)
        claimed = self.manager.claim_pending_execution(
            "worker-3", lease_seconds=60, now=120
        )
        self.assertEqual(claimed.id, execution.id)

    def test_mixed_retry_schedules_use_latest_attempt(self):
        _, execution, _, attempt = self._create_execution()
        self.manager.handle_failed_attempt(
            execution,
            attempt,
            error_code="TIMEOUT",
            ended_at=110,
            now=110,
        )
        self.db.execute(
            "UPDATE review_attempts SET retry_scheduled_at=300 WHERE id=?",
            (attempt.id,),
        )
        self.db.execute(
            """
            INSERT INTO review_attempts (
                execution_id, attempt_number, status, started_at,
                retry_scheduled_at
            ) VALUES (?, 2, 'FAILED', 120, 250)
            """,
            (execution.id,),
        )
        self.db.execute(
            """
            INSERT INTO review_attempts (
                execution_id, attempt_number, status, started_at,
                retry_scheduled_at
            ) VALUES (?, 3, 'FAILED', 130, NULL)
            """,
            (execution.id,),
        )
        self.db.execute(
            "UPDATE executions SET status='PENDING' WHERE id=?",
            (execution.id,),
        )
        self.db.commit()
        claimed = self.manager.claim_pending_execution(
            "worker-3", lease_seconds=60, now=200
        )
        self.assertEqual(claimed.id, execution.id)

    def test_completed_execution_is_never_retried(self):
        _, execution, _, attempt = self._create_execution()
        completed = self.manager.complete_review_attempt(
            attempt, ended_at=110
        )
        self.manager.complete_execution(
            execution, completed, completed_at=120
        )
        self.assertEqual(
            self.repo.get_execution(execution.id).status, "COMPLETED"
        )
        with self.assertRaises(ExecutionNotRunningError):
            self.manager.handle_failed_attempt(
                execution,
                completed,
                error_code="TIMEOUT",
                ended_at=130,
                now=130,
            )

    def test_maximum_attempts_prevent_further_retry(self):
        _, execution, _, attempt = self._create_execution()
        policy = RetryPolicy(max_retries=1, base_delay=10)
        result = self.manager.handle_failed_attempt(
            execution,
            attempt,
            error_code="TIMEOUT",
            ended_at=110,
            now=110,
            policy=policy,
        )
        self.assertTrue(result["decision"].retryable)
        claimed = self.manager.claim_pending_execution(
            "worker-2", lease_seconds=60, now=120
        )
        retry = self.manager.create_review_attempt(
            claimed, parent_attempt=attempt, started_at=120
        )
        result = self.manager.handle_failed_attempt(
            claimed,
            retry,
            error_code="TIMEOUT",
            ended_at=130,
            now=130,
            policy=policy,
        )
        self.assertFalse(result["decision"].retryable)
        self.assertEqual(result["execution"].status, "FAILED")

    def test_two_workers_cannot_create_duplicate_retry_attempt(self):
        _, execution, _, attempt = self._create_execution()
        self.manager.handle_failed_attempt(
            execution,
            attempt,
            error_code="TIMEOUT",
            ended_at=110,
            now=110,
        )
        barrier = threading.Barrier(2)
        results = []

        def create():
            connection = connect_benchmark(self.db_path)
            try:
                manager = ExecutionManager(
                    BenchmarkRepository(connection),
                    retry_policy=self.policy,
                )
                barrier.wait()
                claimed = manager.claim_pending_execution(
                    "worker-2", lease_seconds=60, now=120
                )
                if claimed is None:
                    results.append(None)
                    return
                try:
                    results.append(
                        manager.create_review_attempt(
                            claimed,
                            parent_attempt=attempt,
                            started_at=120,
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

    def test_resume_preserves_retry_history(self):
        experiment, execution, _, attempt = self._create_execution()
        self.manager.handle_failed_attempt(
            execution,
            attempt,
            error_code="TIMEOUT",
            ended_at=110,
            now=110,
        )
        summary = self.manager.resume_experiment(experiment, now=120)
        self.assertEqual(summary["claimable"], 1)
        self.assertEqual(len(self.repo.list_review_attempts(execution.id)), 1)
        self.assertEqual(
            self.repo.list_review_attempts(execution.id)[0].id, attempt.id
        )


if __name__ == "__main__":
    unittest.main()
