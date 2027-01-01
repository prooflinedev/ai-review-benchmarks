import hashlib
import tempfile
import unittest
from pathlib import Path

from benchmark.database import connect_benchmark
from benchmark.execution_manager import ExecutionManager
from benchmark.migrations import run_benchmark_migrations
from benchmark.providers.fake import FakeProvider
from benchmark.providers.gemini import GeminiProvider
from benchmark.providers.registry import ProviderRegistry
from benchmark.providers.service import ProviderExecutionService
from benchmark.repository import BenchmarkRepository
from benchmark.retry_policy import RetryPolicy


class ProviderExecutionServiceTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tempdir.cleanup)
        self.db_path = Path(self.tempdir.name) / "benchmark.sqlite"
        self.db = connect_benchmark(self.db_path)
        self.addCleanup(self.db.close)
        run_benchmark_migrations(self.db)
        self.repo = BenchmarkRepository(self.db)
        self.manager = ExecutionManager(
            self.repo,
            retry_policy=RetryPolicy(
                max_retries=3,
                base_delay=10,
                max_delay=100,
                jitter=lambda delay: delay,
            ),
        )
        self.registry = ProviderRegistry()
        self.service = ProviderExecutionService(
            self.repo, self.manager, self.registry
        )

    def _create_execution(self, provider=None, provider_name="fake"):
        experiment = self.manager.create_experiment(
            "experiment", "experiment-key"
        )
        snapshot = self.repo.create_case_snapshot(
            experiment.id,
            "01",
            "title",
            "body",
            "patch",
            None,
            "hash",
        )
        provider_record = self.repo.create_provider(
            provider_name, "fake"
        )
        config = self.repo.create_provider_config(
            provider_record,
            "fake-model",
            "{}",
            "config",
            "1",
        )
        execution = self.manager.generate_executions(
            experiment, [snapshot], [config]
        )[0]
        claimed = self.manager.claim_pending_execution(
            "worker-1", lease_seconds=60, now=100
        )
        self.registry.register(provider or FakeProvider())
        return execution, claimed

    def test_successful_execution_persistence(self):
        execution, claimed = self._create_execution()
        result = self.service.execute(claimed, now=110)
        self.assertTrue(result["success"])
        self.assertEqual(result["execution"].status, "COMPLETED")
        raw = self.repo.get_raw_review(
            self.db.execute(
                "SELECT id FROM raw_reviews"
            ).fetchone()[0]
        )
        self.assertEqual(raw.raw_response, '{"findings":[]}')
        self.assertEqual(raw.response_format, "json")
        self.assertEqual(raw.provider_request_id, "fake-request")
        self.assertEqual(
            raw.response_hash,
            hashlib.sha256(b'{"findings":[]}')
            .hexdigest(),
        )

    def test_failed_provider_attempt_persistence(self):
        execution, claimed = self._create_execution(
            FakeProvider(outcome="authorization")
        )
        result = self.service.execute(claimed, now=110)
        self.assertFalse(result["success"])
        self.assertEqual(result["execution"].status, "FAILED")
        attempt = result["attempt"]
        self.assertEqual(attempt.status, "FAILED")
        self.assertEqual(attempt.error_code, "UNAUTHORIZED")
        self.assertEqual(attempt.error_message, "authorization failed")

    def test_http_429_updates_quota(self):
        execution, claimed = self._create_execution(
            FakeProvider(outcome="rate_limit")
        )
        result = self.service.execute(claimed, now=110)
        state = self.manager.quota_manager.get_state(
            execution.provider_config_id
        )
        self.assertEqual(state.status, "RATE_LIMITED")
        self.assertEqual(state.retry_after_at, 200)
        self.assertEqual(result["execution"].status, "PENDING")

    def test_temporary_failure_schedules_retry(self):
        execution, claimed = self._create_execution(
            FakeProvider(outcome="temporary")
        )
        result = self.service.execute(claimed, now=110)
        self.assertEqual(result["execution"].status, "PENDING")
        self.assertTrue(result["decision"].retryable)
        self.assertEqual(result["attempt"].retry_scheduled_at, 120)

    def test_unexpected_provider_exception_fails_attempt(self):
        class UnexpectedProvider(FakeProvider):
            def execute(self, request):
                raise RuntimeError("secret-key")

        execution, claimed = self._create_execution(
            UnexpectedProvider()
        )
        result = self.service.execute(claimed, now=110)
        self.assertFalse(result["success"])
        self.assertEqual(result["error"].error_code, "UNKNOWN")
        self.assertEqual(result["attempt"].status, "FAILED")
        self.assertEqual(result["execution"].status, "FAILED")
        self.assertEqual(result["attempt"].error_code, "UNKNOWN")
        self.assertIn("RuntimeError", result["attempt"].error_message)
        self.assertNotIn("secret-key", result["attempt"].error_message)

    def test_gemini_initialization_failure_lifecycle(self):
        def fail_factory(key):
            raise RuntimeError("secret-key")

        provider = GeminiProvider(
            api_key="test-key",
            client_factory=fail_factory,
        )
        execution, claimed = self._create_execution(
            provider, provider_name="gemini"
        )
        result = self.service.execute(claimed, now=110)
        self.assertFalse(result["success"])
        self.assertEqual(
            result["error"].error_code,
            "CLIENT_INITIALIZATION_FAILED",
        )
        self.assertEqual(result["attempt"].status, "FAILED")
        self.assertEqual(result["execution"].status, "PENDING")
        self.assertTrue(result["decision"].retryable)
        self.assertEqual(
            result["attempt"].error_code,
            "CLIENT_INITIALIZATION_FAILED",
        )
        self.assertNotIn("secret-key", result["attempt"].error_message)

    def test_completed_execution_protection(self):
        execution, claimed = self._create_execution()
        self.service.execute(claimed, now=110)
        from benchmark.execution_manager import ExecutionNotRunningError
        with self.assertRaises(ExecutionNotRunningError):
            self.service.execute(claimed, now=120)

    def test_duplicate_execution_prevention(self):
        execution, claimed = self._create_execution()
        self.service.execute(claimed, now=110)
        self.assertEqual(
            self.db.execute("SELECT COUNT(*) FROM executions").fetchone()[0],
            1,
        )

    def test_gemini_integration_with_execution_service(self):
        class Models:
            def generate_content(self, **kwargs):
                class Response:
                    text = '{"findings":[]}'
                    response_id = "gemini-request"
                    model_version = "gemini-test"
                    usage_metadata = None
                return Response()

        class Client:
            models = Models()

        provider = GeminiProvider(
            model="gemini-test",
            api_key="test-key",
            client_factory=lambda key: Client(),
        )
        execution, claimed = self._create_execution(
            provider, provider_name="gemini"
        )
        result = self.service.execute(claimed, now=110)
        self.assertTrue(result["success"])
        self.assertEqual(result["execution"].status, "COMPLETED")
        self.assertEqual(result["response"].model, "gemini-test")
        self.assertEqual(
            result["response"].provider_request_id, "gemini-request"
        )


if __name__ == "__main__":
    unittest.main()
