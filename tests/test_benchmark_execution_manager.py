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
    LeaseOwnerMismatchError,
)
from benchmark.migrations import run_benchmark_migrations
from benchmark.repository import BenchmarkRepository


class BenchmarkExecutionManagerTests(unittest.TestCase):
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
            provider_id,
            "fake-model",
            "{}",
            config_hash,
            "1",
        )

    def _create_experiment(self, key="experiment-key"):
        return self.manager.create_experiment(
            "experiment", key, source_commit="abc"
        )

    def _create_snapshot(self, experiment_id, case_id="01", hash_value="hash"):
        return self.repo.create_case_snapshot(
            experiment_id,
            case_id,
            f"title-{case_id}",
            "body",
            "patch",
            None,
            hash_value,
        )

    def _create_generation_inputs(self):
        experiment = self._create_experiment()
        snapshots = [
            self._create_snapshot(experiment.id, "01", "hash-1"),
            self._create_snapshot(experiment.id, "02", "hash-2"),
        ]
        configs = [
            self._create_provider_config("fake-1", "config-1"),
            self._create_provider_config("fake-2", "config-2"),
            self._create_provider_config("fake-3", "config-3"),
        ]
        return experiment, snapshots, configs

    def test_successful_experiment_creation(self):
        experiment = self._create_experiment()
        self.assertEqual(experiment.name, "experiment")
        self.assertEqual(experiment.idempotency_key, "experiment-key")
        self.assertEqual(experiment.source_commit, "abc")

    def test_duplicate_idempotency_key_returns_existing(self):
        first = self._create_experiment()
        second = self.manager.create_experiment(
            "different name", "experiment-key"
        )
        self.assertEqual(second.id, first.id)
        self.assertEqual(
            self.db.execute(
                "SELECT COUNT(*) FROM experiments WHERE idempotency_key = ?",
                ("experiment-key",),
            ).fetchone()[0],
            1,
        )

    def test_different_idempotency_keys_create_separate_experiments(self):
        first = self._create_experiment("key-1")
        second = self._create_experiment("key-2")
        self.assertNotEqual(first.id, second.id)

    def test_experiment_persistence_after_reopening(self):
        experiment = self._create_experiment()
        self.db.close()
        self.db = connect_benchmark(self.db_path)
        self.repo = BenchmarkRepository(self.db)
        self.manager = ExecutionManager(self.repo)
        persisted = self.manager.create_experiment(
            "different", "experiment-key"
        )
        self.assertEqual(persisted.id, experiment.id)

    def test_correct_case_provider_combinations(self):
        experiment, snapshots, configs = self._create_generation_inputs()
        executions = self.manager.generate_executions(
            experiment, snapshots[:1], configs[:1]
        )
        self.assertEqual(len(executions), 1)
        self.assertEqual(executions[0].case_snapshot_id, snapshots[0])
        self.assertEqual(executions[0].provider_config_id, configs[0])

    def test_multiple_cases_and_providers(self):
        experiment, snapshots, configs = self._create_generation_inputs()
        executions = self.manager.generate_executions(
            experiment, snapshots, configs
        )
        combinations = {
            (execution.case_snapshot_id, execution.provider_config_id)
            for execution in executions
        }
        self.assertEqual(len(executions), 6)
        self.assertEqual(
            combinations,
            {(snapshot, config) for snapshot in snapshots for config in configs},
        )

    def test_duplicate_generation_does_not_create_duplicates(self):
        experiment, snapshots, configs = self._create_generation_inputs()
        first = self.manager.generate_executions(
            experiment, snapshots, configs
        )
        second = self.manager.generate_executions(
            experiment, snapshots, configs
        )
        self.assertEqual([execution.id for execution in first],
                         [execution.id for execution in second])
        self.assertEqual(
            self.db.execute("SELECT COUNT(*) FROM executions").fetchone()[0],
            6,
        )

    def test_existing_completed_execution_remains_unchanged(self):
        experiment, snapshots, configs = self._create_generation_inputs()
        execution = self.manager.generate_executions(
            experiment, snapshots[:1], configs[:1]
        )[0]
        self.db.execute(
            """
            UPDATE executions
            SET status = 'COMPLETED', completed_at = 100
            WHERE id = ?
            """,
            (execution.id,),
        )
        self.manager.generate_executions(
            experiment, snapshots[:1], configs[:1]
        )
        unchanged = self.repo.get_execution(execution.id)
        self.assertEqual(unchanged.status, "COMPLETED")
        self.assertEqual(unchanged.completed_at, 100)

    def test_invalid_experiment_reference(self):
        with self.assertRaisesRegex(ValueError, "Experiment"):
            self.manager.generate_executions(999, [], [])

    def test_invalid_case_snapshot_reference(self):
        experiment = self._create_experiment()
        with self.assertRaisesRegex(ValueError, "Case snapshot"):
            self.manager.generate_executions(experiment, [999], [])

    def test_invalid_provider_configuration_reference(self):
        experiment = self._create_experiment()
        with self.assertRaisesRegex(ValueError, "Provider configuration"):
            self.manager.generate_executions(experiment, [], [999])

    def test_transaction_rolls_back_if_generation_fails(self):
        experiment, snapshots, configs = self._create_generation_inputs()
        original = self.repo.create_execution
        calls = 0

        def fail_second(*args, **kwargs):
            nonlocal calls
            calls += 1
            if calls == 2:
                raise sqlite3.IntegrityError("forced failure")
            return original(*args, **kwargs)

        with patch.object(self.repo, "create_execution", side_effect=fail_second):
            with self.assertRaises(sqlite3.IntegrityError):
                self.manager.generate_executions(
                    experiment, snapshots[:1], configs[:2]
                )
        self.assertEqual(
            self.db.execute("SELECT COUNT(*) FROM executions").fetchone()[0],
            0,
        )

    def test_successfully_claim_pending_execution(self):
        experiment, snapshots, configs = self._create_generation_inputs()
        execution = self.manager.generate_executions(
            experiment, snapshots[:1], configs[:1]
        )[0]
        claimed = self.manager.claim_pending_execution(
            "worker-1", lease_seconds=60, now=100
        )
        self.assertEqual(claimed.id, execution.id)

    def test_claimed_execution_becomes_running(self):
        experiment, snapshots, configs = self._create_generation_inputs()
        self.manager.generate_executions(
            experiment, snapshots[:1], configs[:1]
        )
        claimed = self.manager.claim_pending_execution(
            "worker-1", lease_seconds=60, now=100
        )
        self.assertEqual(claimed.status, "RUNNING")

    def test_claim_records_lease_owner(self):
        experiment, snapshots, configs = self._create_generation_inputs()
        self.manager.generate_executions(
            experiment, snapshots[:1], configs[:1]
        )
        claimed = self.manager.claim_pending_execution(
            "worker-1", lease_seconds=60, now=100
        )
        self.assertEqual(claimed.lease_owner, "worker-1")

    def test_claim_records_lease_expiry(self):
        experiment, snapshots, configs = self._create_generation_inputs()
        self.manager.generate_executions(
            experiment, snapshots[:1], configs[:1]
        )
        claimed = self.manager.claim_pending_execution(
            "worker-1", lease_seconds=60, now=100
        )
        self.assertEqual(claimed.lease_until, 160)

    def test_claim_sets_started_and_heartbeat_timestamps(self):
        experiment, snapshots, configs = self._create_generation_inputs()
        self.manager.generate_executions(
            experiment, snapshots[:1], configs[:1]
        )
        claimed = self.manager.claim_pending_execution(
            "worker-1", lease_seconds=60, now=100
        )
        self.assertEqual(claimed.started_at, 100)
        self.assertEqual(claimed.heartbeat_at, 100)

    def test_completed_execution_is_not_claimed(self):
        experiment, snapshots, configs = self._create_generation_inputs()
        execution = self.manager.generate_executions(
            experiment, snapshots[:1], configs[:1]
        )[0]
        self.db.execute(
            "UPDATE executions SET status = 'COMPLETED' WHERE id = ?",
            (execution.id,),
        )
        self.assertIsNone(
            self.manager.claim_pending_execution(
                "worker-1", lease_seconds=60, now=100
            )
        )

    def test_failed_execution_is_not_claimed(self):
        experiment, snapshots, configs = self._create_generation_inputs()
        execution = self.manager.generate_executions(
            experiment, snapshots[:1], configs[:1]
        )[0]
        self.db.execute(
            "UPDATE executions SET status = 'FAILED' WHERE id = ?",
            (execution.id,),
        )
        self.assertIsNone(
            self.manager.claim_pending_execution(
                "worker-1", lease_seconds=60, now=100
            )
        )

    def test_no_pending_execution_returns_none(self):
        self.assertIsNone(
            self.manager.claim_pending_execution(
                "worker-1", lease_seconds=60, now=100
            )
        )

    def test_two_workers_cannot_claim_same_execution(self):
        experiment, snapshots, configs = self._create_generation_inputs()
        self.manager.generate_executions(
            experiment, snapshots[:1], configs[:1]
        )
        barrier = threading.Barrier(2)
        results = []

        def claim(worker):
            connection = connect_benchmark(self.db_path)
            try:
                manager = ExecutionManager(BenchmarkRepository(connection))
                barrier.wait()
                results.append(
                    manager.claim_pending_execution(
                        worker, lease_seconds=60, now=100
                    )
                )
            finally:
                connection.close()

        threads = [
            threading.Thread(target=claim, args=("worker-1",)),
            threading.Thread(target=claim, args=("worker-2",)),
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(sum(result is not None for result in results), 1)

    def test_valid_owner_can_extend_lease(self):
        experiment, snapshots, configs = self._create_generation_inputs()
        self.manager.generate_executions(
            experiment, snapshots[:1], configs[:1]
        )
        claimed = self.manager.claim_pending_execution(
            "worker-1", lease_seconds=60, now=100
        )
        heartbeat = self.manager.heartbeat(
            claimed.id, "worker-1", lease_seconds=90, now=120
        )
        self.assertEqual(heartbeat.heartbeat_at, 120)
        self.assertEqual(heartbeat.lease_until, 210)

    def test_wrong_worker_cannot_extend_lease(self):
        experiment, snapshots, configs = self._create_generation_inputs()
        self.manager.generate_executions(
            experiment, snapshots[:1], configs[:1]
        )
        claimed = self.manager.claim_pending_execution(
            "worker-1", lease_seconds=60, now=100
        )
        with self.assertRaises(LeaseOwnerMismatchError):
            self.manager.heartbeat(
                claimed.id, "worker-2", lease_seconds=90, now=120
            )

    def test_completed_execution_cannot_receive_heartbeat(self):
        experiment, snapshots, configs = self._create_generation_inputs()
        execution = self.manager.generate_executions(
            experiment, snapshots[:1], configs[:1]
        )[0]
        self.db.execute(
            "UPDATE executions SET status = 'COMPLETED' WHERE id = ?",
            (execution.id,),
        )
        with self.assertRaises(ExecutionNotRunningError):
            self.manager.heartbeat(
                execution.id, "worker-1", lease_seconds=90, now=120
            )

    def test_failed_execution_cannot_receive_heartbeat(self):
        experiment, snapshots, configs = self._create_generation_inputs()
        execution = self.manager.generate_executions(
            experiment, snapshots[:1], configs[:1]
        )[0]
        self.db.execute(
            "UPDATE executions SET status = 'FAILED' WHERE id = ?",
            (execution.id,),
        )
        with self.assertRaises(ExecutionNotRunningError):
            self.manager.heartbeat(
                execution.id, "worker-1", lease_seconds=90, now=120
            )


if __name__ == "__main__":
    unittest.main()
