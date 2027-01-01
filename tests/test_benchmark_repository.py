import sqlite3
import tempfile
import unittest
from pathlib import Path

from benchmark.database import connect_benchmark
from benchmark.migrations import run_benchmark_migrations
from benchmark.repository import BenchmarkRepository
from benchmark.models import (
    ATTEMPT_STATUSES,
    EXECUTION_STATUSES,
    EXPERIMENT_STATUSES,
    QUOTA_STATUSES,
)


class BenchmarkRepositoryTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tempdir.cleanup)
        self.db_path = Path(self.tempdir.name) / "benchmark.sqlite"
        self.db = connect_benchmark(self.db_path)
        self.addCleanup(lambda: self.db.close())
        run_benchmark_migrations(self.db)
        self.repo = BenchmarkRepository(self.db)

    def _create_experiment(self):
        return self.repo.create_experiment(
            "experiment",
            "experiment-key",
            source_commit="abc",
            harness_version="1",
            protocol_version="1",
        )

    def _create_provider_config(self):
        provider_id = self.repo.create_provider("fake", "fake")
        return self.repo.create_provider_config(
            provider_id,
            "fake-model",
            '{"temperature": 0}',
            "config-hash",
            "1",
            secret_reference="ENV:FAKE_API_KEY",
        )

    def _create_execution(self):
        experiment_id = self._create_experiment()
        snapshot_id = self.repo.create_case_snapshot(
            experiment_id,
            "01",
            "title",
            "body",
            "patch",
            None,
            "case-hash",
        )
        config_id = self._create_provider_config()
        execution_id = self.repo.create_execution(
            experiment_id,
            snapshot_id,
            config_id,
            "execution-key",
        )
        return execution_id

    def test_persistence_after_reopening(self):
        experiment_id = self._create_experiment()
        self.db.close()
        self.db = connect_benchmark(self.db_path)
        self.repo = BenchmarkRepository(self.db)
        experiment = self.repo.get_experiment(experiment_id)
        self.assertEqual(experiment.name, "experiment")
        self.assertEqual(experiment.idempotency_key, "experiment-key")

    def test_raw_review_persistence_after_reopening(self):
        execution_id = self._create_execution()
        attempt_id = self.repo.create_review_attempt(execution_id, 1)
        raw_id = self.repo.save_raw_review(
            attempt_id, '{"findings":[]}', "json", "raw-hash"
        )
        self.db.close()
        self.db = connect_benchmark(self.db_path)
        self.repo = BenchmarkRepository(self.db)
        raw = self.repo.get_raw_review(raw_id)
        self.assertEqual(raw.raw_response, '{"findings":[]}')

    def test_duplicate_attempt_number_is_rejected(self):
        execution_id = self._create_execution()
        self.repo.create_review_attempt(execution_id, 1)
        with self.assertRaises(sqlite3.IntegrityError):
            self.repo.create_review_attempt(execution_id, 1)

    def test_raw_review_duplication_is_rejected(self):
        execution_id = self._create_execution()
        attempt_id = self.repo.create_review_attempt(execution_id, 1)
        self.repo.save_raw_review(attempt_id, "raw", "json", "hash")
        with self.assertRaises(sqlite3.IntegrityError):
            self.repo.save_raw_review(attempt_id, "raw2", "json", "hash2")

    def test_invalid_foreign_key_is_rejected(self):
        with self.assertRaises(sqlite3.IntegrityError):
            self.repo.create_case_snapshot(
                999,
                "01",
                "title",
                "body",
                "patch",
                None,
                "hash",
            )

    def test_provider_config_is_immutable(self):
        config_id = self._create_provider_config()
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute(
                "UPDATE provider_configs SET model = ? WHERE id = ?",
                ("changed", config_id),
            )
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute(
                "DELETE FROM provider_configs WHERE id = ?",
                (config_id,),
            )

    def test_provider_enabled_is_bool(self):
        provider_id = self.repo.create_provider("fake", "fake", enabled=False)
        provider = self.repo.get_provider(provider_id)
        self.assertIs(provider.enabled, False)

    def test_quota_status_constants_match_schema(self):
        self.assertEqual(
            QUOTA_STATUSES,
            {"AVAILABLE", "RATE_LIMITED", "QUOTA_EXCEEDED"},
        )

    def test_status_constants_match_schema(self):
        self.assertEqual(
            EXPERIMENT_STATUSES,
            {"PENDING", "RUNNING", "COMPLETED", "FAILED", "CANCELLED"},
        )
        self.assertEqual(
            EXECUTION_STATUSES,
            {
                "PENDING",
                "RUNNING",
                "COMPLETED",
                "FAILED",
                "QUOTA_EXCEEDED",
                "CANCELLED",
            },
        )
        self.assertEqual(ATTEMPT_STATUSES, EXECUTION_STATUSES)

    def test_invalid_json_is_rejected(self):
        provider_id = self.repo.create_provider("fake", "fake")
        with self.assertRaises(ValueError):
            self.repo.create_provider_config(
                provider_id,
                "fake-model",
                "{bad json",
                "bad-json-hash",
                "1",
            )

    def test_secret_reference_must_be_a_reference(self):
        provider_id = self.repo.create_provider("fake", "fake")
        with self.assertRaises(ValueError):
            self.repo.create_provider_config(
                provider_id,
                "fake-model",
                "{}",
                "secret-value-hash",
                "1",
                secret_reference="sk-test-secret-value",
            )
        config_id = self.repo.create_provider_config(
            provider_id,
            "fake-model",
            "{}",
            "secret-reference-hash",
            "1",
            secret_reference="ENV:FAKE_API_KEY",
        )
        self.assertEqual(
            self.repo.get_provider_config(config_id).secret_reference,
            "ENV:FAKE_API_KEY",
        )

    def test_valid_json_round_trip(self):
        provider_id = self.repo.create_provider("fake", "fake")
        config_id = self.repo.create_provider_config(
            provider_id,
            "fake-model",
            {"temperature": 0, "nested": {"b": 2, "a": 1}},
            "config-hash",
            "1",
        )
        config = self.repo.get_provider_config(config_id)
        self.assertEqual(
            config.settings_json,
            '{"nested":{"a":1,"b":2},"temperature":0}',
        )
        self.assertEqual(
            self.repo.get_provider_settings(config_id),
            {"temperature": 0, "nested": {"b": 2, "a": 1}},
        )

    def test_cross_experiment_snapshot_is_rejected(self):
        exp1 = self._create_experiment()
        exp2 = self.repo.create_experiment("second", "second-key")
        snapshot1 = self.repo.create_case_snapshot(
            exp1, "01", "title", "body", "patch", None, "hash1"
        )
        config_id = self._create_provider_config()
        with self.assertRaises(sqlite3.IntegrityError):
            self.repo.create_execution(
                exp2, snapshot1, config_id, "cross-experiment-key"
            )

    def test_cross_execution_parent_is_rejected(self):
        execution1 = self._create_execution()
        exp2 = self.repo.create_experiment("second", "second-key")
        snapshot2 = self.repo.create_case_snapshot(
            exp2, "02", "title", "body", "patch", None, "hash2"
        )
        config_id = self.repo.create_provider_config(
            self.repo.create_provider("fake2", "fake"),
            "fake-model",
            '{"temperature":0}',
            "config-hash-2",
            "1",
        )
        execution2 = self.repo.create_execution(
            exp2,
            snapshot2,
            config_id,
            "execution2-key",
        )
        parent = self.repo.create_review_attempt(execution1, 1)
        with self.assertRaises(sqlite3.IntegrityError):
            self.repo.create_review_attempt(
                execution2, 2, parent_attempt_id=parent
            )

    def test_parent_attempt_ordering_is_enforced(self):
        execution_id = self._create_execution()
        attempt1 = self.repo.create_review_attempt(execution_id, 1)
        attempt2 = self.repo.create_review_attempt(
            execution_id, 2, parent_attempt_id=attempt1
        )
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute(
                "UPDATE review_attempts SET parent_attempt_id = ? WHERE id = ?",
                (attempt2, attempt1),
            )
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute(
                "UPDATE review_attempts SET parent_attempt_id = ? WHERE id = ?",
                (attempt2, attempt2),
            )

    def test_self_parent_is_rejected(self):
        execution_id = self._create_execution()
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute(
                """
                INSERT INTO review_attempts (
                    id, execution_id, attempt_number, parent_attempt_id,
                    status, started_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (50, execution_id, 1, 50, "PENDING", 1),
            )

    def test_lease_and_pending_indexes_exist(self):
        indexes = {
            row[0]
            for row in self.db.execute(
                "SELECT name FROM sqlite_master WHERE type = 'index'"
            )
        }
        self.assertIn("idx_executions_pending_created", indexes)
        self.assertIn("idx_executions_running_lease", indexes)
        self.assertIn("idx_attempts_running_lease", indexes)
        self.assertIn("idx_review_attempts_parent", indexes)

    def test_timestamp_and_lease_constraints(self):
        with self.assertRaises(sqlite3.IntegrityError):
            self.repo.create_experiment(
                "negative", "negative-key", created_at=-1
            )
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute(
                """
                UPDATE executions SET lease_until = -1
                WHERE id = ?
                """,
                (self._create_execution(),),
            )

    def test_quota_state_is_upserted(self):
        config_id = self._create_provider_config()
        self.repo.update_quota_state(
            config_id,
            "RATE_LIMITED",
            retry_after_at=200,
            last_429_at=100,
            last_error_code="429",
        )
        self.repo.update_quota_state(
            config_id,
            "QUOTA_EXCEEDED",
            exhausted_at=300,
            last_error_code="QUOTA",
        )
        state = self.repo.get_quota_state(config_id)
        self.assertEqual(state.status, "QUOTA_EXCEEDED")
        self.assertEqual(state.exhausted_at, 300)
        self.assertEqual(state.last_error_code, "QUOTA")

    def test_attempt_history_is_not_overwritten(self):
        execution_id = self._create_execution()
        first_id = self.repo.create_review_attempt(execution_id, 1)
        second_id = self.repo.create_review_attempt(
            execution_id,
            2,
            parent_attempt_id=first_id,
            retry_reason="timeout",
        )
        self.assertIsNotNone(self.repo.get_review_attempt(first_id))
        second = self.repo.get_review_attempt(second_id)
        self.assertEqual(second.parent_attempt_id, first_id)
        self.assertEqual(second.retry_reason, "timeout")


if __name__ == "__main__":
    unittest.main()
