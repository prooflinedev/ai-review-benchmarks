import sqlite3
import shutil
import tempfile
import threading
import unittest
from pathlib import Path

from benchmark.database import connect_benchmark
from benchmark.migrations import (
    MigrationChecksumMismatchError,
    MigrationApplicationError,
    run_benchmark_migrations,
)
from benchmark.repository import BenchmarkRepository


class BenchmarkDatabaseTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tempdir.cleanup)
        self.db_path = Path(self.tempdir.name) / "benchmark.sqlite"
        self.db = connect_benchmark(self.db_path)
        self.addCleanup(self.db.close)

    def test_migrations_run_twice(self):
        run_benchmark_migrations(self.db)
        version = self.db.execute(
            "SELECT COUNT(*) FROM benchmark_schema_migrations"
        ).fetchone()[0]
        run_benchmark_migrations(self.db)
        version_after = self.db.execute(
            "SELECT COUNT(*) FROM benchmark_schema_migrations"
        ).fetchone()[0]
        self.assertEqual(version, 6)
        self.assertEqual(version_after, version)

    def test_existing_001_003_database_upgrades_to_004(self):
        migration_dir = Path(self.tempdir.name) / "migrations"
        migration_dir.mkdir()
        source_dir = Path(__file__).resolve().parents[1] / "benchmark_migrations"
        for name in (
            "001_benchmark_execution.sql",
            "002_phase3_findings_ground_truth_evaluation.sql",
            "003_phase3_integrity_fixes.sql",
        ):
            shutil.copy(source_dir / name, migration_dir / name)
        run_benchmark_migrations(self.db, migration_dir)
        repo = BenchmarkRepository(self.db)
        exp = repo.create_experiment("e", "e-key")
        gt = repo.list_ground_truth_case_versions()[0]
        snap = repo.create_case_snapshot(
            exp, "01", "t", "b", "p", None,
            gt.case_content_hash,
        )
        provider = repo.create_provider("p", "fake")
        config = repo.create_provider_config(
            provider, "m", "{}", "config-hash", "1"
        )
        execution = repo.create_execution(
            exp, snap, config, "execution-key"
        )
        attempt = repo.create_review_attempt(execution, 1)
        raw = repo.save_raw_review(
            attempt, '{"findings":[]}', "json", "raw-hash"
        )
        result = repo.save_normalization_result(
            execution, raw, "1", "FAILED", error="bad json",
            created_at=1,
        )
        self.db.execute(
            """
            INSERT INTO evaluation_runs (
                experiment_id, execution_id, case_snapshot_id,
                ground_truth_case_version_id, normalizer_version,
                matcher_version, status, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (exp, execution, snap, gt.id, "1", "1.0.0", "FAILED", 1),
        )
        self.db.commit()
        shutil.copy(
            source_dir / "004_evaluation_exact_provenance.sql",
            migration_dir / "004_evaluation_exact_provenance.sql",
        )
        run_benchmark_migrations(self.db, migration_dir)
        row = self.db.execute(
            """
            SELECT raw_review_id, normalization_result_id,
                   provenance_status
            FROM evaluation_runs
            """
        ).fetchone()
        self.assertEqual(row, (raw, result, "EXACT"))

    def test_existing_001_003_database_preserves_run_assignment_result(
        self,
    ):
        migration_dir = Path(self.tempdir.name) / "migrations"
        migration_dir.mkdir()
        source_dir = Path(__file__).resolve().parents[1] / "benchmark_migrations"
        for name in (
            "001_benchmark_execution.sql",
            "002_phase3_findings_ground_truth_evaluation.sql",
            "003_phase3_integrity_fixes.sql",
        ):
            shutil.copy(source_dir / name, migration_dir / name)
        run_benchmark_migrations(self.db, migration_dir)
        repo = BenchmarkRepository(self.db)
        exp = repo.create_experiment("e", "e-key")
        gt = repo.list_ground_truth_case_versions()[0]
        snap = repo.create_case_snapshot(
            exp, "01", "t", "b", "p", None,
            gt.case_content_hash,
        )
        provider = repo.create_provider("p", "fake")
        config = repo.create_provider_config(
            provider, "m", "{}", "config-hash", "1"
        )
        execution = repo.create_execution(
            exp, snap, config, "execution-key"
        )
        attempt = repo.create_review_attempt(execution, 1)
        raw = repo.save_raw_review(
            attempt, '{"findings":[]}', "json", "raw-hash"
        )
        normalization_result = repo.save_normalization_result(
            execution, raw, "1", "FAILED", error="bad json",
            created_at=1,
        )
        run_id = self.db.execute(
            """
            INSERT INTO evaluation_runs (
                experiment_id, execution_id, case_snapshot_id,
                ground_truth_case_version_id, normalizer_version,
                matcher_version, status, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (exp, execution, snap, gt.id, "1", "1.0.0", "FAILED", 1),
        ).lastrowid
        assignment_id = self.db.execute(
            """
            INSERT INTO evaluation_run_assignments (
                evaluation_run_id, normalized_finding_id,
                ground_truth_finding_id, assignment_type, created_at
            ) VALUES (?, ?, ?, ?, ?)
            """,
            (run_id, None, None, "FALSE_NEGATIVE", 1),
        ).lastrowid
        result_id = self.db.execute(
            """
            INSERT INTO evaluation_results (
                evaluation_run_id, true_positives, false_positives,
                false_negatives, precision, recall, f1_score,
                severity_agreement, category_agreement,
                duplicate_finding_count, normalization_status,
                normalization_error, result_json, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                run_id, 0, 0, 1, None, None, None, None, None,
                0, "FAILED", "bad json", '{"status":"FAILED"}', 1,
            ),
        ).lastrowid
        self.db.commit()
        before_run = self.db.execute(
            "SELECT * FROM evaluation_runs WHERE id = ?", (run_id,)
        ).fetchone()
        before_assignment = self.db.execute(
            "SELECT * FROM evaluation_run_assignments WHERE id = ?",
            (assignment_id,),
        ).fetchone()
        before_result = self.db.execute(
            "SELECT * FROM evaluation_results WHERE id = ?", (result_id,)
        ).fetchone()
        shutil.copy(
            source_dir / "004_evaluation_exact_provenance.sql",
            migration_dir / "004_evaluation_exact_provenance.sql",
        )
        shutil.copy(
            source_dir / "006_legacy_provenance_backfill_correction.sql",
            migration_dir / "006_legacy_provenance_backfill_correction.sql",
        )
        run_benchmark_migrations(self.db, migration_dir)
        after_run = self.db.execute(
            "SELECT * FROM evaluation_runs WHERE id = ?", (run_id,)
        ).fetchone()
        after_assignment = self.db.execute(
            "SELECT * FROM evaluation_run_assignments WHERE id = ?",
            (assignment_id,),
        ).fetchone()
        after_result = self.db.execute(
            "SELECT * FROM evaluation_results WHERE id = ?", (result_id,)
        ).fetchone()
        self.assertEqual(before_run[:8], after_run[:8])
        self.assertEqual(before_assignment, after_assignment)
        self.assertEqual(before_result, after_result)
        self.assertEqual(after_run[8], raw)
        self.assertEqual(after_run[9], normalization_result)
        self.assertEqual(after_run[10], "EXACT")
        self.assertEqual(self.db.execute("PRAGMA foreign_key_check").fetchall(), [])

    def test_migration_005_rejects_existing_malformed_assignment(self):
        migration_dir = Path(self.tempdir.name) / "migrations"
        migration_dir.mkdir()
        source_dir = Path(__file__).resolve().parents[1] / "benchmark_migrations"
        for name in (
            "001_benchmark_execution.sql",
            "002_phase3_findings_ground_truth_evaluation.sql",
            "003_phase3_integrity_fixes.sql",
            "004_evaluation_exact_provenance.sql",
        ):
            shutil.copy(source_dir / name, migration_dir / name)
        run_benchmark_migrations(self.db, migration_dir)
        repo = BenchmarkRepository(self.db)
        exp = repo.create_experiment("e", "e-key")
        gt = repo.list_ground_truth_case_versions()[0]
        snap = repo.create_case_snapshot(
            exp, "01", "t", "b", "p", None,
            gt.case_content_hash,
        )
        provider = repo.create_provider("p", "fake")
        config = repo.create_provider_config(
            provider, "m", "{}", "config-hash", "1"
        )
        execution = repo.create_execution(
            exp, snap, config, "execution-key"
        )
        run_id = self.db.execute(
            """
            INSERT INTO evaluation_runs (
                experiment_id, execution_id, case_snapshot_id,
                ground_truth_case_version_id, normalizer_version,
                matcher_version, status, raw_review_id,
                normalization_result_id, provenance_status, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                exp, execution, snap, gt.id, "1", "1.0.0",
                "FAILED", None, None, "LEGACY_UNKNOWN", 1,
            ),
        ).lastrowid
        self.db.execute(
            """
            INSERT INTO evaluation_run_assignments (
                evaluation_run_id, normalized_finding_id,
                ground_truth_finding_id, assignment_type, created_at
            ) VALUES (?, ?, ?, ?, ?)
            """,
            (run_id, None, None, "TRUE_POSITIVE", 1),
        )
        self.db.commit()
        shutil.copy(
            source_dir / "005_evaluation_assignment_shape.sql",
            migration_dir / "005_evaluation_assignment_shape.sql",
        )
        with self.assertRaises(MigrationApplicationError):
            run_benchmark_migrations(self.db, migration_dir)
        malformed = self.db.execute(
            """
            SELECT COUNT(*)
            FROM evaluation_run_assignments
            WHERE normalized_finding_id IS NULL
              AND ground_truth_finding_id IS NULL
              AND assignment_type = 'TRUE_POSITIVE'
            """
        ).fetchone()[0]
        self.assertEqual(malformed, 1)

    def test_legacy_backfill_correction_classifications(self):
        migration_dir = Path(self.tempdir.name) / "migrations"
        migration_dir.mkdir()
        source_dir = Path(__file__).resolve().parents[1] / "benchmark_migrations"
        for name in (
            "001_benchmark_execution.sql",
            "002_phase3_findings_ground_truth_evaluation.sql",
            "003_phase3_integrity_fixes.sql",
        ):
            shutil.copy(source_dir / name, migration_dir / name)
        run_benchmark_migrations(self.db, migration_dir)
        repo = BenchmarkRepository(self.db)
        gt = repo.list_ground_truth_case_versions()[0]
        provider = repo.create_provider("p", "fake")
        config = repo.create_provider_config(
            provider, "m", "{}", "config-hash", "1"
        )

        def create_execution(label):
            exp = repo.create_experiment(label, f"{label}-key")
            snap = repo.create_case_snapshot(
                exp, "01", "t", "b", "p", None,
                gt.case_content_hash,
            )
            config_id = repo.create_provider_config(
                provider, "m", "{}", f"{label}-hash", "1"
            )
            execution = repo.create_execution(
                exp, snap, config_id, f"{label}-execution-key"
            )
            return exp, snap, execution

        def create_old_run(exp, snap, execution):
            return self.db.execute(
                """
                INSERT INTO evaluation_runs (
                    experiment_id, execution_id, case_snapshot_id,
                    ground_truth_case_version_id, normalizer_version,
                    matcher_version, status, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    exp, execution, snap, gt.id, "1", "1.0.0",
                    "FAILED", 1,
                ),
            ).lastrowid

        exp1, snap1, exe1 = create_execution("exact")
        attempt1 = repo.create_review_attempt(exe1, 1)
        raw1 = repo.save_raw_review(
            attempt1, '{}', "json", "raw-1"
        )
        norm1 = repo.save_normalization_result(
            exe1, raw1, "1", "FAILED", error="bad", created_at=1
        )
        exact_run = create_old_run(exp1, snap1, exe1)

        exp2, snap2, exe2 = create_execution("multi_raw")
        attempt2a = repo.create_review_attempt(exe2, 1)
        attempt2b = repo.create_review_attempt(exe2, 2)
        raw2a = repo.save_raw_review(
            attempt2a, '{}', "json", "raw-2a"
        )
        repo.save_raw_review(attempt2b, '{}', "json", "raw-2b")
        repo.save_normalization_result(
            exe2, raw2a, "1", "FAILED", error="bad", created_at=1
        )
        multi_raw_run = create_old_run(exp2, snap2, exe2)

        exp3, snap3, exe3 = create_execution("multi_norm")
        attempt3a = repo.create_review_attempt(exe3, 1)
        attempt3b = repo.create_review_attempt(exe3, 2)
        raw3a = repo.save_raw_review(
            attempt3a, '{}', "json", "raw-3a"
        )
        raw3b = repo.save_raw_review(
            attempt3b, '{}', "json", "raw-3b"
        )
        repo.save_normalization_result(
            exe3, raw3a, "1", "FAILED", error="bad", created_at=1
        )
        repo.save_normalization_result(
            exe3, raw3b, "1", "FAILED", error="bad", created_at=1
        )
        multi_norm_run = create_old_run(exp3, snap3, exe3)

        exp4, snap4, exe4 = create_execution("no_raw")
        no_raw_run = create_old_run(exp4, snap4, exe4)

        exp5, snap5, exe5 = create_execution("no_norm")
        attempt5 = repo.create_review_attempt(exe5, 1)
        repo.save_raw_review(attempt5, '{}', "json", "raw-5")
        no_norm_run = create_old_run(exp5, snap5, exe5)
        self.db.commit()

        shutil.copy(
            source_dir / "004_evaluation_exact_provenance.sql",
            migration_dir / "004_evaluation_exact_provenance.sql",
        )
        shutil.copy(
            source_dir / "006_legacy_provenance_backfill_correction.sql",
            migration_dir / "006_legacy_provenance_backfill_correction.sql",
        )
        run_benchmark_migrations(self.db, migration_dir)

        exact = self.db.execute(
            """
            SELECT raw_review_id, normalization_result_id,
                   provenance_status
            FROM evaluation_runs WHERE id = ?
            """,
            (exact_run,),
        ).fetchone()
        self.assertEqual(exact, (raw1, norm1, "EXACT"))
        for run_id in (
            multi_raw_run,
            multi_norm_run,
            no_raw_run,
            no_norm_run,
        ):
            legacy = self.db.execute(
                """
                SELECT raw_review_id, normalization_result_id,
                       provenance_status
                FROM evaluation_runs WHERE id = ?
                """,
                (run_id,),
            ).fetchone()
            self.assertEqual(legacy, (None, None, "LEGACY_UNKNOWN"))
            self.db.execute(
                "UPDATE evaluation_runs SET created_at = created_at + 1 "
                "WHERE id = ?",
                (run_id,),
            )
        self.db.commit()

    def test_assignment_shape_insert_and_update(self):
        run_benchmark_migrations(self.db)
        repo = BenchmarkRepository(self.db)
        exp = repo.create_experiment("e", "e-key")
        gt = repo.list_ground_truth_case_versions()[0]
        snap = repo.create_case_snapshot(
            exp, "01", "t", "b", "p", None,
            gt.case_content_hash,
        )
        provider = repo.create_provider("p", "fake")
        config = repo.create_provider_config(
            provider, "m", "{}", "config-hash", "1"
        )
        execution = repo.create_execution(
            exp, snap, config, "execution-key"
        )
        attempt = repo.create_review_attempt(execution, 1)
        raw = repo.save_raw_review(
            attempt, '{"findings":[]}', "json", "raw-hash"
        )
        normalized_id = repo.save_normalized_finding(
            execution,
            raw,
            "1",
            "/findings/0",
            '{"title":"x"}',
            "NORMALIZED",
            "title",
            "description",
            "HIGH",
            "FUNCTIONAL",
            created_at=1,
        )
        ground_truth_id = self.db.execute(
            """
            SELECT id FROM ground_truth_findings
            WHERE case_version_id = ?
            """,
            (gt.id,),
        ).fetchone()[0]

        def create_legacy_run(label):
            return self.db.execute(
                """
                INSERT INTO evaluation_runs (
                    experiment_id, execution_id, case_snapshot_id,
                    ground_truth_case_version_id, normalizer_version,
                    matcher_version, status, raw_review_id,
                    normalization_result_id, provenance_status, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    exp, execution, snap, gt.id, "1", "1.0.0",
                    "FAILED", None, None, "LEGACY_UNKNOWN", 1,
                ),
            ).lastrowid

        valid_true = create_legacy_run("true")
        valid_false_positive = create_legacy_run("false-positive")
        valid_false_negative = create_legacy_run("false-negative")
        self.db.execute(
            """
            INSERT INTO evaluation_run_assignments (
                evaluation_run_id, normalized_finding_id,
                ground_truth_finding_id, assignment_type, created_at
            ) VALUES (?, ?, ?, ?, ?)
            """,
            (valid_true, normalized_id, ground_truth_id,
             "TRUE_POSITIVE", 1),
        )
        self.db.execute(
            """
            INSERT INTO evaluation_run_assignments (
                evaluation_run_id, normalized_finding_id,
                ground_truth_finding_id, assignment_type, created_at
            ) VALUES (?, ?, ?, ?, ?)
            """,
            (valid_false_positive, normalized_id, None,
             "FALSE_POSITIVE", 1),
        )
        self.db.execute(
            """
            INSERT INTO evaluation_run_assignments (
                evaluation_run_id, normalized_finding_id,
                ground_truth_finding_id, assignment_type, created_at
            ) VALUES (?, ?, ?, ?, ?)
            """,
            (valid_false_negative, None, ground_truth_id,
             "FALSE_NEGATIVE", 1),
        )
        self.db.commit()

        invalid_combinations = (
            ("TRUE_POSITIVE", None, None),
            ("TRUE_POSITIVE", normalized_id, None),
            ("TRUE_POSITIVE", None, ground_truth_id),
            ("FALSE_POSITIVE", None, None),
            ("FALSE_POSITIVE", None, ground_truth_id),
            ("FALSE_POSITIVE", normalized_id, ground_truth_id),
            ("FALSE_NEGATIVE", None, None),
            ("FALSE_NEGATIVE", normalized_id, None),
            ("FALSE_NEGATIVE", normalized_id, ground_truth_id),
        )
        for index, (assignment_type, normalized, ground_truth) in enumerate(
            invalid_combinations
        ):
            run_id = create_legacy_run(f"invalid-{index}")
            with self.assertRaises(sqlite3.IntegrityError):
                self.db.execute(
                    """
                    INSERT INTO evaluation_run_assignments (
                        evaluation_run_id, normalized_finding_id,
                        ground_truth_finding_id, assignment_type, created_at
                    ) VALUES (?, ?, ?, ?, ?)
                    """,
                    (
                        run_id,
                        normalized,
                        ground_truth,
                        assignment_type,
                        1,
                    ),
                )

        for index, (assignment_type, normalized, ground_truth) in enumerate(
            invalid_combinations
        ):
            run_id = create_legacy_run(f"update-{index}")
            assignment_id = self.db.execute(
                """
                INSERT INTO evaluation_run_assignments (
                    evaluation_run_id, normalized_finding_id,
                    ground_truth_finding_id, assignment_type, created_at
                ) VALUES (?, ?, ?, ?, ?)
                """,
                (
                    run_id,
                    normalized_id,
                    ground_truth_id,
                    "TRUE_POSITIVE",
                    1,
                ),
            ).lastrowid
            with self.assertRaises(sqlite3.IntegrityError):
                self.db.execute(
                    """
                    UPDATE evaluation_run_assignments
                    SET normalized_finding_id = ?,
                        ground_truth_finding_id = ?,
                        assignment_type = ?
                    WHERE id = ?
                    """,
                    (
                        normalized,
                        ground_truth,
                        assignment_type,
                        assignment_id,
                    ),
                )
        self.db.commit()

    def test_sequential_migration_attempt_skips_applied(self):
        migration_dir = Path(self.tempdir.name) / "migrations"
        migration_dir.mkdir()
        migration = migration_dir / "001_test.sql"
        migration.write_text("CREATE TABLE test_table (id INTEGER PRIMARY KEY);")
        run_benchmark_migrations(self.db, migration_dir)
        run_benchmark_migrations(self.db, migration_dir)
        ledger = self.db.execute(
            "SELECT COUNT(*) FROM benchmark_schema_migrations "
            "WHERE migration_name = '001_test.sql'"
        ).fetchone()[0]
        self.assertEqual(ledger, 1)

    def test_concurrent_migration_attempts_apply_once(self):
        migration_dir = Path(self.tempdir.name) / "migrations"
        migration_dir.mkdir()
        migration = migration_dir / "001_test.sql"
        migration.write_text("CREATE TABLE test_table (id INTEGER PRIMARY KEY);")
        barrier = threading.Barrier(2)
        errors = []

        def apply():
            connection = connect_benchmark(self.db_path)
            try:
                barrier.wait()
                run_benchmark_migrations(connection, migration_dir)
            except Exception as error:
                errors.append(error)
            finally:
                connection.close()

        threads = [threading.Thread(target=apply) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(errors, [])
        ledger = self.db.execute(
            "SELECT COUNT(*) FROM benchmark_schema_migrations "
            "WHERE migration_name = '001_test.sql'"
        ).fetchone()[0]
        self.assertEqual(ledger, 1)

    def test_foreign_keys_are_enabled(self):
        run_benchmark_migrations(self.db)
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute(
                """
                INSERT INTO case_snapshots (
                    experiment_id, case_id, title, body, patch,
                    evidence, content_hash, snapshot_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (999, "01", "title", "body", "patch", None, "hash", 1),
            )

    def test_invalid_status_is_rejected(self):
        run_benchmark_migrations(self.db)
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute(
                """
                INSERT INTO experiments (
                    name, status, idempotency_key, created_at
                ) VALUES (?, ?, ?, ?)
                """,
                ("bad", "UNKNOWN", "key", 1),
            )

    def test_duplicate_experiment_idempotency_key_is_rejected(self):
        run_benchmark_migrations(self.db)
        self.db.execute(
            """
            INSERT INTO experiments (
                name, status, idempotency_key, created_at
            ) VALUES (?, ?, ?, ?)
            """,
            ("first", "PENDING", "same-key", 1),
        )
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute(
                """
                INSERT INTO experiments (
                    name, status, idempotency_key, created_at
                ) VALUES (?, ?, ?, ?)
                """,
                ("second", "PENDING", "same-key", 2),
            )

    def test_checksum_mismatch_is_detected(self):
        migration_dir = Path(self.tempdir.name) / "migrations"
        migration_dir.mkdir()
        migration = migration_dir / "001_test.sql"
        migration.write_text("CREATE TABLE test_table (id INTEGER PRIMARY KEY);")
        run_benchmark_migrations(self.db, migration_dir)
        migration.write_text("CREATE TABLE changed_table (id INTEGER PRIMARY KEY);")
        with self.assertRaises(MigrationChecksumMismatchError):
            run_benchmark_migrations(self.db, migration_dir)
        original = self.db.execute(
            "SELECT name FROM sqlite_master WHERE name = 'test_table'"
        ).fetchone()
        changed = self.db.execute(
            "SELECT name FROM sqlite_master WHERE name = 'changed_table'"
        ).fetchone()
        checksum = self.db.execute(
            "SELECT checksum FROM benchmark_schema_migrations "
            "WHERE migration_name = '001_test.sql'"
        ).fetchone()[0]
        self.assertIsNotNone(original)
        self.assertIsNone(changed)
        self.assertNotEqual(checksum, "changed")

    def test_migration_transaction_rolls_back_on_failure(self):
        migration_dir = Path(self.tempdir.name) / "migrations"
        migration_dir.mkdir()
        migration = migration_dir / "001_test.sql"
        migration.write_text(
            "CREATE TABLE first_table (id INTEGER PRIMARY KEY);"
            "THIS IS NOT SQL;"
        )
        with self.assertRaises(MigrationApplicationError):
            run_benchmark_migrations(self.db, migration_dir)
        table = self.db.execute(
            "SELECT name FROM sqlite_master WHERE name = 'first_table'"
        ).fetchone()
        ledger = self.db.execute(
            "SELECT name FROM sqlite_master "
            "WHERE name = 'benchmark_schema_migrations'"
        ).fetchone()
        self.assertIsNone(table)
        self.assertIsNone(ledger)

    def test_existing_transaction_is_rejected(self):
        self.db.execute("BEGIN")
        with self.assertRaisesRegex(
            MigrationApplicationError, "active transaction"
        ):
            run_benchmark_migrations(self.db)
        self.db.execute("ROLLBACK")

    def test_transaction_control_is_rejected(self):
        migration_dir = Path(self.tempdir.name) / "migrations"
        migration_dir.mkdir()
        migration = migration_dir / "001_test.sql"
        migration.write_text("BEGIN; CREATE TABLE test_table (id INTEGER);")
        with self.assertRaises(MigrationApplicationError):
            run_benchmark_migrations(self.db, migration_dir)
        table = self.db.execute(
            "SELECT name FROM sqlite_master WHERE name = 'test_table'"
        ).fetchone()
        self.assertIsNone(table)

    def test_ledger_insertion_failure_rolls_back_schema(self):
        migration_dir = Path(self.tempdir.name) / "migrations"
        migration_dir.mkdir()
        migration = migration_dir / "001_test.sql"
        migration.write_text(
            "DROP TABLE benchmark_schema_migrations;"
            "CREATE TABLE test_table (id INTEGER PRIMARY KEY);"
        )
        with self.assertRaises(MigrationApplicationError):
            run_benchmark_migrations(self.db, migration_dir)
        ledger = self.db.execute(
            "SELECT name FROM sqlite_master "
            "WHERE name = 'benchmark_schema_migrations'"
        ).fetchone()
        table = self.db.execute(
            "SELECT name FROM sqlite_master WHERE name = 'test_table'"
        ).fetchone()
        self.assertIsNone(ledger)
        self.assertIsNone(table)

    def test_raw_connection_foreign_keys_are_enabled(self):
        raw = sqlite3.connect(self.db_path)
        self.addCleanup(raw.close)
        run_benchmark_migrations(raw)
        enabled = raw.execute("PRAGMA foreign_keys").fetchone()[0]
        self.assertEqual(enabled, 1)

    def test_active_transaction_with_foreign_keys_disabled_is_rejected(self):
        raw = sqlite3.connect(self.db_path)
        self.addCleanup(raw.close)
        raw.execute("BEGIN")
        with self.assertRaisesRegex(RuntimeError, "active transaction"):
            from benchmark.database import ensure_benchmark_foreign_keys
            ensure_benchmark_foreign_keys(raw)


if __name__ == "__main__":
    unittest.main()
