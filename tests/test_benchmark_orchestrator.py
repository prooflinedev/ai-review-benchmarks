import tempfile
import unittest
from pathlib import Path

from benchmark.database import connect_benchmark
from benchmark.execution_manager import ExecutionManager
from benchmark.migrations import run_benchmark_migrations
from benchmark.orchestrator import ExperimentOrchestrator
from benchmark.providers.fake import FakeProvider
from benchmark.providers.registry import ProviderRegistry
from benchmark.providers.service import ProviderExecutionService
from benchmark.repository import BenchmarkRepository
from benchmark.retry_policy import RetryPolicy


class OrchestratorTests(unittest.TestCase):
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
        self.orchestrator = ExperimentOrchestrator(
            self.repo, self.manager, self.service
        )

    def _create_experiment(self, key="experiment-key"):
        return self.manager.create_experiment("experiment", key)

    def _create_provider(self, name, config_hash, model="model"):
        provider_id = self.repo.create_provider(name, "fake")
        return self.repo.create_provider_config(
            provider_id,
            model,
            "{}",
            config_hash,
            "1",
        )

    def _create_snapshot(self, experiment, case_id, hash_value):
        return self.repo.create_case_snapshot(
            experiment.id,
            case_id,
            f"title-{case_id}",
            f"body-{case_id}",
            f"patch-{case_id}",
            None,
            hash_value,
        )

    def _generate(self, experiment, snapshots, configs):
        return self.manager.generate_executions(
            experiment, snapshots, configs
        )

    def _register(self, name, provider):
        self.registry.register(provider)

    def test_one_provider_one_case(self):
        experiment = self._create_experiment()
        snapshot = self._create_snapshot(experiment, "01", "hash-1")
        config = self._create_provider("fake", "config-1")
        self._generate(experiment, [snapshot], [config])
        self._register("fake", FakeProvider(name="fake"))
        summary = self.orchestrator.run(
            experiment.id, "worker-1", now=100
        )
        self.assertEqual(summary["total_executions"], 1)
        self.assertEqual(summary["completed_executions"], 1)

    def test_multiple_providers_same_case(self):
        experiment = self._create_experiment()
        snapshot = self._create_snapshot(experiment, "01", "hash-1")
        configs = [
            self._create_provider("fake-1", "config-1"),
            self._create_provider("fake-2", "config-2"),
        ]
        self._generate(experiment, [snapshot], configs)
        self._register("fake-1", FakeProvider(name="fake-1"))
        self._register("fake-2", FakeProvider(name="fake-2"))
        summary = self.orchestrator.run(
            experiment.id, "worker-1", now=100
        )
        self.assertEqual(summary["completed_executions"], 2)
        self.assertEqual(len(summary["per_provider"]), 2)

    def test_one_provider_multiple_cases(self):
        experiment = self._create_experiment()
        snapshots = [
            self._create_snapshot(experiment, "01", "hash-1"),
            self._create_snapshot(experiment, "02", "hash-2"),
        ]
        config = self._create_provider("fake", "config-1")
        self._generate(experiment, snapshots, [config])
        self._register("fake", FakeProvider(name="fake"))
        summary = self.orchestrator.run(
            experiment.id, "worker-1", now=100
        )
        self.assertEqual(summary["completed_executions"], 2)
        self.assertEqual(len(summary["per_case"]), 2)

    def test_different_model_configurations(self):
        experiment = self._create_experiment()
        snapshot = self._create_snapshot(experiment, "01", "hash-1")
        configs = [
            self._create_provider("fake", "config-1", model="model-1"),
            self._create_provider("fake-2", "config-2", model="model-2"),
        ]
        self._generate(experiment, [snapshot], configs)
        self._register("fake", FakeProvider(name="fake"))
        self._register("fake-2", FakeProvider(name="fake-2"))
        summary = self.orchestrator.run(
            experiment.id, "worker-1", now=100
        )
        models = {item["model"] for item in summary["per_provider"]}
        self.assertEqual(models, {"model-1", "model-2"})

    def test_one_provider_fails_another_succeeds(self):
        experiment = self._create_experiment()
        snapshot = self._create_snapshot(experiment, "01", "hash-1")
        configs = [
            self._create_provider("bad", "config-1"),
            self._create_provider("good", "config-2"),
        ]
        self._generate(experiment, [snapshot], configs)
        self._register("bad", FakeProvider(name="bad", outcome="authorization"))
        self._register("good", FakeProvider(name="good"))
        summary = self.orchestrator.run(
            experiment.id, "worker-1", now=100
        )
        self.assertEqual(summary["completed_executions"], 1)
        self.assertEqual(summary["failed_executions"], 1)

    def test_quota_blocked_provider_does_not_block_another(self):
        experiment = self._create_experiment()
        snapshot = self._create_snapshot(experiment, "01", "hash-1")
        configs = [
            self._create_provider("blocked", "config-1"),
            self._create_provider("good", "config-2"),
        ]
        executions = self._generate(experiment, [snapshot], configs)
        self.manager.quota_manager.mark_rate_limited(
            configs[0], 200, 100, error_code="429"
        )
        self._register("blocked", FakeProvider(name="blocked"))
        self._register("good", FakeProvider(name="good"))
        summary = self.orchestrator.run(
            experiment.id, "worker-1", now=100
        )
        self.assertEqual(summary["completed_executions"], 1)
        self.assertEqual(summary["quota_blocked_executions"], 1)

    def test_retry_scheduled_execution(self):
        experiment = self._create_experiment()
        snapshot = self._create_snapshot(experiment, "01", "hash-1")
        config = self._create_provider("fake", "config-1")
        self._generate(experiment, [snapshot], [config])
        self._register("fake", FakeProvider(name="fake", outcome="temporary"))
        summary = self.orchestrator.run(
            experiment.id, "worker-1", now=100
        )
        self.assertEqual(summary["pending_executions"], 1)
        self.assertEqual(summary["retry_scheduled_executions"], 1)

    def test_resume_incomplete_experiment(self):
        experiment = self._create_experiment()
        snapshot = self._create_snapshot(experiment, "01", "hash-1")
        config = self._create_provider("fake", "config-1")
        execution = self._generate(experiment, [snapshot], [config])[0]
        self.manager.claim_pending_execution(
            "worker-1", lease_seconds=60, now=100
        )
        self.db.execute(
            "UPDATE executions SET lease_until = 150 WHERE id = ?",
            (execution.id,),
        )
        self._register("fake", FakeProvider(name="fake"))
        summary = self.orchestrator.run(
            experiment.id, "worker-1", now=161
        )
        self.assertEqual(summary["completed_executions"], 1)

    def test_completed_execution_not_repeated(self):
        experiment = self._create_experiment()
        snapshot = self._create_snapshot(experiment, "01", "hash-1")
        config = self._create_provider("fake", "config-1")
        execution = self._generate(experiment, [snapshot], [config])[0]
        self._register("fake", FakeProvider(name="fake"))
        self.orchestrator.run(experiment.id, "worker-1", now=100)
        summary = self.orchestrator.run(
            experiment.id, "worker-1", now=200
        )
        self.assertEqual(summary["completed_executions"], 1)
        self.assertEqual(
            self.db.execute(
                "SELECT COUNT(*) FROM review_attempts "
                "WHERE execution_id = ?",
                (execution.id,),
            ).fetchone()[0],
            1,
        )

    def test_duplicate_execution_prevention(self):
        experiment = self._create_experiment()
        snapshot = self._create_snapshot(experiment, "01", "hash-1")
        config = self._create_provider("fake", "config-1")
        self._generate(experiment, [snapshot], [config])
        self._register("fake", FakeProvider(name="fake"))
        self.orchestrator.run(experiment.id, "worker-1", now=100)
        self.orchestrator.run(experiment.id, "worker-1", now=200)
        self.assertEqual(
            self.db.execute("SELECT COUNT(*) FROM executions").fetchone()[0],
            1,
        )

    def test_consistent_case_snapshot_across_providers(self):
        experiment = self._create_experiment()
        snapshot = self._create_snapshot(experiment, "01", "hash-1")
        configs = [
            self._create_provider("fake-1", "config-1"),
            self._create_provider("fake-2", "config-2"),
        ]
        executions = self._generate(experiment, [snapshot], configs)
        self._register("fake-1", FakeProvider(name="fake-1"))
        self._register("fake-2", FakeProvider(name="fake-2"))
        self.orchestrator.run(experiment.id, "worker-1", now=100)
        self.assertEqual(
            {execution.case_snapshot_id for execution in executions},
            {snapshot},
        )

    def test_independent_provider_execution_histories(self):
        experiment = self._create_experiment()
        snapshot = self._create_snapshot(experiment, "01", "hash-1")
        configs = [
            self._create_provider("fake-1", "config-1"),
            self._create_provider("fake-2", "config-2"),
        ]
        executions = self._generate(experiment, [snapshot], configs)
        self._register("fake-1", FakeProvider(name="fake-1"))
        self._register("fake-2", FakeProvider(name="fake-2"))
        self.orchestrator.run(experiment.id, "worker-1", now=100)
        histories = [
            self.repo.list_review_attempts(execution.id)
            for execution in executions
        ]
        self.assertEqual([len(history) for history in histories], [1, 1])
        self.assertNotEqual(histories[0][0].id, histories[1][0].id)


if __name__ == "__main__":
    unittest.main()
