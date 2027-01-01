import tempfile
import threading
import unittest
from pathlib import Path

from benchmark.database import connect_benchmark
from benchmark.migrations import run_benchmark_migrations
from benchmark.quota_manager import QuotaManager
from benchmark.repository import BenchmarkRepository


class QuotaManagerTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tempdir.cleanup)
        self.db_path = Path(self.tempdir.name) / "benchmark.sqlite"
        self.db = connect_benchmark(self.db_path)
        self.addCleanup(lambda: self.db.close())
        run_benchmark_migrations(self.db)
        self.repo = BenchmarkRepository(self.db)
        self.manager = QuotaManager(self.repo)
        provider = self.repo.create_provider("fake", "fake")
        self.config = self.repo.create_provider_config(
            provider, "model", "{}", "config", "1"
        )

    def test_initial_quota_state(self):
        self.assertIsNone(self.manager.get_state(self.config))
        self.assertTrue(self.manager.can_call(self.config, 100))

    def test_rate_limit_persistence(self):
        self.manager.mark_rate_limited(
            self.config, 200, 100, error_code="429"
        )
        state = self.manager.get_state(self.config)
        self.assertEqual(state.status, "RATE_LIMITED")
        self.assertEqual(state.retry_after_at, 200)
        self.assertEqual(state.last_429_at, 100)

    def test_quota_exhaustion_persistence(self):
        self.manager.mark_quota_exhausted(
            self.config, 300, 100, error_code="QUOTA"
        )
        state = self.manager.get_state(self.config)
        self.assertEqual(state.status, "QUOTA_EXCEEDED")
        self.assertEqual(state.quota_reset_at, 300)
        self.assertEqual(state.exhausted_at, 100)

    def test_retry_after_handling(self):
        self.manager.mark_rate_limited(self.config, 200, 100)
        self.assertFalse(self.manager.can_call(self.config, 150))
        self.assertEqual(
            self.manager.next_eligible_request_time(self.config, 150), 200
        )
        self.assertTrue(self.manager.can_call(self.config, 200))

    def test_quota_reset(self):
        self.manager.mark_quota_exhausted(self.config, 300, 100)
        self.assertFalse(self.manager.can_call(self.config, 299))
        self.assertTrue(self.manager.can_call(self.config, 300))
        self.assertEqual(
            self.manager.get_state(self.config).status, "AVAILABLE"
        )

    def test_missing_quota_record_handling(self):
        self.assertTrue(self.manager.can_call(999, 100))
        self.assertEqual(
            self.manager.next_eligible_request_time(999, 100), 100
        )

    def test_stale_update_does_not_overwrite_newer_state(self):
        self.manager.mark_rate_limited(self.config, 200, 200)
        self.manager.mark_quota_exhausted(self.config, 300, 300)
        self.manager.update_state(
            self.config,
            "RATE_LIMITED",
            retry_after_at=150,
            updated_at=250,
        )
        state = self.manager.get_state(self.config)
        self.assertEqual(state.status, "QUOTA_EXCEEDED")
        self.assertEqual(state.quota_reset_at, 300)

    def test_concurrent_quota_update_protection(self):
        barrier = threading.Barrier(2)
        results = []

        def update(status):
            connection = connect_benchmark(self.db_path)
            try:
                manager = QuotaManager(BenchmarkRepository(connection))
                barrier.wait()
                results.append(
                    manager.update_state(
                        self.config,
                        status,
                        updated_at=300,
                    )
                )
            finally:
                connection.close()

        threads = [
            threading.Thread(target=update, args=("RATE_LIMITED",)),
            threading.Thread(target=update, args=("QUOTA_EXCEEDED",)),
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(sum(result is not None for result in results), 1)
        state = self.manager.get_state(self.config)
        self.assertIn(state.status, {"RATE_LIMITED", "QUOTA_EXCEEDED"})

    def test_persistence_after_reopening(self):
        self.manager.mark_rate_limited(self.config, 200, 100)
        self.db.close()
        self.db = connect_benchmark(self.db_path)
        self.repo = BenchmarkRepository(self.db)
        state = QuotaManager(self.repo).get_state(self.config)
        self.assertEqual(state.status, "RATE_LIMITED")


if __name__ == "__main__":
    unittest.main()
