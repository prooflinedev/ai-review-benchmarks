import tempfile
import unittest
from pathlib import Path

from benchmark.database import connect_benchmark
from benchmark.evaluator import Evaluator
from benchmark.execution_manager import ExecutionManager
from benchmark.migrations import run_benchmark_migrations
from benchmark.normalizer import normalize_raw_response
from benchmark.orchestrator import ExperimentOrchestrator
from benchmark.providers.base import (
    Provider,
    ProviderFailure,
    ProviderResponse,
)
from benchmark.providers.registry import ProviderRegistry
from benchmark.providers.service import ProviderExecutionService
from benchmark.repository import BenchmarkRepository
from benchmark.retry_policy import RetryPolicy


FINDING_RESPONSE = (
    '{"findings":[{"title":"Timestamp cursor skips tied rows",'
    '"description":"History pagination uses scheduled_at but tied rows '
    'are skipped.","severity":"HIGH","category":"FUNCTIONAL",'
    '"file_path":"reports.py","start_line":42,"end_line":49,'
    '"evidence":"scheduled_at is not unique"}]}'
)


class CaseBehaviorProvider(Provider):
    def __init__(self, name, retry_case=False):
        self._name = name
        self._model = f"{name}-model"
        self.retry_case = retry_case
        self.case01_calls = 0

    @property
    def name(self):
        return self._name

    @property
    def model(self):
        return self._model

    def execute(self, request):
        if self._name == "provider-one":
            if request.case_id == "01":
                return ProviderResponse(
                    FINDING_RESPONSE,
                    "request-one-01",
                    request.model,
                    "json",
                    200,
                    0,
                )
            return ProviderResponse(
                '{"findings":[]}',
                "request-one-07",
                request.model,
                "json",
                200,
                0,
            )
        if request.case_id == "01":
            self.case01_calls += 1
            if self.case01_calls == 1:
                raise ProviderFailure(
                    "TEMPORARY_FAILURE",
                    "temporary failure",
                    http_status=503,
                )
            return ProviderResponse(
                FINDING_RESPONSE,
                "request-two-01",
                request.model,
                "json",
                200,
                0,
            )
        return ProviderResponse(
            "{bad json",
            "request-two-07",
            request.model,
            "json",
            200,
            0,
        )


class BenchmarkEndToEndTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tempdir.cleanup)
        self.db_path = Path(self.tempdir.name) / "benchmark.sqlite"
        self.db = connect_benchmark(self.db_path)
        self.addCleanup(lambda: self.db.close())
        run_benchmark_migrations(self.db)
        self.repo = BenchmarkRepository(self.db)
        self.manager = ExecutionManager(
            self.repo,
            retry_policy=RetryPolicy(
                max_retries=3,
                base_delay=1,
                max_delay=1,
            ),
        )
        registry = ProviderRegistry()
        registry.register(CaseBehaviorProvider("provider-one"))
        registry.register(CaseBehaviorProvider("provider-two", retry_case=True))
        self.provider_service = ProviderExecutionService(
            self.repo,
            self.manager,
            registry,
        )
        self.orchestrator = ExperimentOrchestrator(
            self.repo,
            self.manager,
            self.provider_service,
        )

    def _latest_raw(self, execution_id):
        row = self.db.execute(
            """
            SELECT raw.id
            FROM raw_reviews raw
            JOIN review_attempts attempt ON attempt.id = raw.attempt_id
            WHERE attempt.execution_id = ?
            ORDER BY attempt.attempt_number DESC
            LIMIT 1
            """,
            (execution_id,),
        ).fetchone()
        return self.repo.get_raw_review(row[0]) if row else None

    def test_complete_fake_provider_lifecycle(self):
        experiment = self.manager.create_experiment(
            "end-to-end",
            "end-to-end-key",
        )
        versions = {
            version.case_id: version
            for version in self.repo.list_ground_truth_case_versions()
        }
        snap01 = self.repo.create_case_snapshot(
            experiment.id,
            "01",
            "title",
            "body",
            "patch",
            None,
            versions["01"].case_content_hash,
        )
        snap07 = self.repo.create_case_snapshot(
            experiment.id,
            "07",
            "title",
            "body",
            "patch",
            None,
            versions["07"].case_content_hash,
        )
        provider1 = self.repo.create_provider("provider-one", "fake")
        provider2 = self.repo.create_provider("provider-two", "fake")
        config1 = self.repo.create_provider_config(
            provider1,
            "provider-one-model",
            "{}",
            "provider-one-config",
            "1.0.0",
        )
        config2 = self.repo.create_provider_config(
            provider2,
            "provider-two-model",
            "{}",
            "provider-two-config",
            "1.0.0",
        )
        executions = self.manager.generate_executions(
            experiment,
            [snap01, snap07],
            [config1, config2],
        )
        self.assertEqual(len(executions), 4)
        first_summary = self.orchestrator.run(
            experiment.id,
            "worker",
            now=100,
        )
        self.assertEqual(first_summary["completed_executions"], 3)
        retry_summary = self.orchestrator.run(
            experiment.id,
            "worker",
            now=101,
        )
        self.assertEqual(retry_summary["completed_executions"], 4)

        by_case_provider = {}
        for execution in executions:
            snapshot = self.repo.get_case_snapshot(
                execution.case_snapshot_id
            )
            config = self.repo.get_provider_config(
                execution.provider_config_id
            )
            provider = self.repo.get_provider(config.provider_id)
            by_case_provider[(snapshot.case_id, provider.name)] = execution

        provider1_01 = by_case_provider[("01", "provider-one")]
        provider1_07 = by_case_provider[("07", "provider-one")]
        provider2_01 = by_case_provider[("01", "provider-two")]
        provider2_07 = by_case_provider[("07", "provider-two")]

        attempts2_01 = self.repo.list_review_attempts(provider2_01.id)
        self.assertEqual(len(attempts2_01), 2)
        self.assertEqual(attempts2_01[0].status, "FAILED")
        self.assertEqual(attempts2_01[1].status, "COMPLETED")

        raw1_01 = self._latest_raw(provider1_01.id)
        raw1_07 = self._latest_raw(provider1_07.id)
        raw2_01 = self._latest_raw(provider2_01.id)
        raw2_07 = self._latest_raw(provider2_07.id)
        self.assertEqual(raw1_01.raw_response, FINDING_RESPONSE)
        self.assertEqual(raw1_07.raw_response, '{"findings":[]}')
        self.assertEqual(raw2_01.raw_response, FINDING_RESPONSE)
        self.assertEqual(raw2_07.raw_response, "{bad json")

        for execution, raw in (
            (provider1_01, raw1_01),
            (provider1_07, raw1_07),
            (provider2_01, raw2_01),
            (provider2_07, raw2_07),
        ):
            result = normalize_raw_response(
                raw.raw_response,
                raw.response_format,
                execution.id,
                raw.id,
            )
            self.repo.persist_normalization_result(
                execution.id,
                raw.id,
                "1.0.0",
                result,
            )

        evaluator = Evaluator(self.repo)
        result1_01 = evaluator.evaluate(
            experiment.id,
            provider1_01.id,
            provider1_01.case_snapshot_id,
            versions["01"].id,
            "1.0.0",
            raw1_01.id,
            now=102,
        )
        result1_07 = evaluator.evaluate(
            experiment.id,
            provider1_07.id,
            provider1_07.case_snapshot_id,
            versions["07"].id,
            "1.0.0",
            raw1_07.id,
            now=102,
        )
        result2_01 = evaluator.evaluate(
            experiment.id,
            provider2_01.id,
            provider2_01.case_snapshot_id,
            versions["01"].id,
            "1.0.0",
            raw2_01.id,
            now=102,
        )
        result2_07 = evaluator.evaluate(
            experiment.id,
            provider2_07.id,
            provider2_07.case_snapshot_id,
            versions["07"].id,
            "1.0.0",
            raw2_07.id,
            now=102,
        )
        self.assertEqual(
            (result1_01.true_positives, result1_01.false_positives),
            (1, 0),
        )
        self.assertEqual(
            (result1_07.true_positives, result1_07.false_positives),
            (0, 0),
        )
        self.assertIsNone(result1_07.recall)
        self.assertEqual(
            (result2_01.true_positives, result2_01.false_positives),
            (1, 0),
        )
        self.assertEqual(result2_07.normalization_status, "FAILED")
        self.assertEqual(result2_07.true_positives, 0)
        self.assertEqual(result2_07.false_positives, 0)

        resumed = self.orchestrator.run(
            experiment.id,
            "worker",
            now=103,
        )
        self.assertEqual(resumed["completed_executions"], 4)
        self.assertEqual(
            len(self.repo.list_review_attempts(provider2_01.id)), 2
        )
        self.assertEqual(
            self.db.execute(
                "SELECT COUNT(*) FROM evaluation_runs"
            ).fetchone()[0],
            4,
        )


if __name__ == "__main__":
    unittest.main()
