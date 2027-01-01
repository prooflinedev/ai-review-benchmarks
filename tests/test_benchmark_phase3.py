import sqlite3
import json
import tempfile
import unittest
from contextlib import contextmanager
from dataclasses import dataclass
from types import SimpleNamespace

from benchmark.database import connect_benchmark
from benchmark.evaluator import Evaluator, _f1, _precision, _recall
from benchmark.findings import (
    FindingCategory,
    NormalizationResult,
    NormalizationStatus,
    NormalizedFinding,
    Severity,
)
from benchmark.matching import MatchingEngine
from benchmark.migrations import run_benchmark_migrations
from benchmark.normalizer import FindingNormalizer
from benchmark.providers.base import ProviderRequest
from benchmark.providers.gemini import GeminiProvider
from benchmark.repository import BenchmarkRepository


def finding(id, execution=1, raw=1, version="1", ref="/findings/0",
            title="Timestamp cursor skips tied rows",
            description="History pagination uses scheduled_at but tied rows are skipped.",
            severity=Severity.HIGH, category=FindingCategory.FUNCTIONAL,
            file_path="reports.py", start=42, end=49,
            status=NormalizationStatus.NORMALIZED,
            evidence="scheduled_at is not unique"):
    return NormalizedFinding(
        provider_execution_id=execution,
        raw_review_id=raw,
        normalizer_version=version,
        provider_finding_ref=ref,
        original_finding_json='{"title":"x"}',
        normalization_status=status,
        title=title,
        description=description,
        severity=severity,
        category=category,
        file_path=file_path,
        start_line=start,
        end_line=end,
        line_coordinate_system="1-based",
        evidence=evidence,
    )


def match_finding(id, title="Timestamp cursor skips tied rows",
                  description="History pagination uses scheduled_at but tied rows are skipped.",
                  severity=Severity.HIGH,
                  category=FindingCategory.FUNCTIONAL,
                  file_path="reports.py", start=42, end=49):
    return SimpleNamespace(
        id=id, title=title, description=description, severity=severity,
        category=category, file_path=file_path, start_line=start,
        end_line=end,
    )


def ground_truth(id, title="Timestamp-only pagination cursor skips tied rows",
                 description="History pagination uses scheduled_at as a cursor but scheduled_at is not unique.",
                 severity="HIGH", category="FUNCTIONAL",
                 file_path="reports.py", start=42, end=49):
    return SimpleNamespace(
        id=id, stable_finding_id=f"gt-{id}", title=title,
        description=description, severity=severity, category=category,
        file_path=file_path, start_line=start, end_line=end,
        evidence="scheduled_at is not unique",
        expected_behavior="preserve tied rows",
    )


class Phase3PersistenceTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tempdir.cleanup)
        self.db = connect_benchmark(
            __import__("pathlib").Path(self.tempdir.name) / "benchmark.sqlite"
        )
        self.addCleanup(self.db.close)
        run_benchmark_migrations(self.db)
        self.repo = BenchmarkRepository(self.db)
        exp = self.repo.create_experiment("e", "e-key")
        snap = self.repo.create_case_snapshot(
            exp, "01", "t", "b", "p", None, "h"
        )
        provider = self.repo.create_provider("p", "fake")
        config = self.repo.create_provider_config(
            provider, "m", "{}", "h", "1"
        )
        self.execution = self.repo.create_execution(
            exp, snap, config, "x-key"
        )
        attempt = self.repo.create_review_attempt(self.execution, 1)
        self.raw = self.repo.save_raw_review(
            attempt, '{"findings":[]}', "json", "raw-hash"
        )

    def test_transactional_persistence_duplicate_and_new_version(self):
        result = NormalizationResult(
            NormalizationStatus.NORMALIZED, (finding(1),)
        )
        first = self.repo.persist_normalization_result(
            self.execution, self.raw, "1", result
        )
        second = self.repo.persist_normalization_result(
            self.execution, self.raw, "1", result
        )
        self.assertEqual(first.id, second.id)
        self.assertEqual(
            len(self.repo.list_normalized_findings(self.execution, "1")), 1
        )
        version2 = NormalizationResult(
            NormalizationStatus.NORMALIZED,
            (finding(1, version="2", ref="/findings/0"),),
        )
        self.repo.persist_normalization_result(
            self.execution, self.raw, "2", version2
        )
        self.assertEqual(
            len(self.repo.list_normalized_findings(self.execution, "2")), 1
        )

    def test_failed_partial_and_transaction_rollback(self):
        failed = NormalizationResult(
            NormalizationStatus.FAILED, error="bad json"
        )
        self.repo.persist_normalization_result(
            self.execution, self.raw, "failed", failed
        )
        partial = NormalizationResult(
            NormalizationStatus.PARTIAL,
            (finding(1, version="partial"),),
            error="one invalid finding",
        )
        self.repo.persist_normalization_result(
            self.execution, self.raw, "partial", partial
        )
        bad = NormalizationResult(
            NormalizationStatus.NORMALIZED,
            (finding(1, execution=999, version="rollback"),),
        )
        with self.assertRaises(ValueError):
            self.repo.persist_normalization_result(
                self.execution, self.raw, "rollback", bad
            )
        self.assertIsNone(
            self.repo.get_normalization_result(
                self.execution, self.raw, "rollback"
            )
        )

    def test_cross_execution_association_rejected(self):
        result = NormalizationResult(
            NormalizationStatus.NORMALIZED, (finding(1),)
        )
        self.repo.persist_normalization_result(
            self.execution, self.raw, "1", result
        )
        row = self.repo.list_normalized_findings(self.execution, "1")[0]
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute(
                "UPDATE normalized_findings SET execution_id=? WHERE id=?",
                (self.execution + 1, row.id),
            )


class Phase3GroundTruthTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tempdir.cleanup)
        self.db = connect_benchmark(
            __import__("pathlib").Path(self.tempdir.name) / "benchmark.sqlite"
        )
        self.addCleanup(self.db.close)
        run_benchmark_migrations(self.db)
        self.repo = BenchmarkRepository(self.db)

    def test_all_cases_and_zero_finding_controls(self):
        versions = self.repo.list_ground_truth_case_versions()
        self.assertEqual([v.case_id for v in versions], [f"{i:02d}" for i in range(1, 9)])
        self.assertEqual(
            [v.expected_finding_count for v in versions],
            [1, 1, 1, 1, 1, 1, 0, 0],
        )
        self.assertEqual(
            len(self.repo.list_ground_truth_findings(versions[6].id)), 0
        )
        self.assertEqual(
            len(self.repo.list_ground_truth_findings(versions[7].id)), 0
        )

    def test_duplicate_id_historical_immutability_and_invalid_ref(self):
        version = self.repo.create_ground_truth_case_version(
            "09", "1", "hash-09", 1
        )
        self.repo.create_ground_truth_finding(
            version, "stable", "t", "d", "HIGH", "FUNCTIONAL", "b"
        )
        with self.assertRaises(sqlite3.IntegrityError):
            self.repo.create_ground_truth_finding(
                version, "stable", "t2", "d2", "LOW", "FUNCTIONAL", "b2"
            )
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute(
                "UPDATE ground_truth_case_versions SET notes='changed' WHERE id=?",
                (version,),
            )
        with self.assertRaises(sqlite3.IntegrityError):
            self.repo.create_ground_truth_finding(
                999999, "stable2", "t", "d", "HIGH", "FUNCTIONAL", "b"
            )
        version2 = self.repo.create_ground_truth_case_version(
            "10", "1", "hash-10", 2
        )
        self.repo.create_ground_truth_finding(
            version2, "one", "t1", "d1", "HIGH", "FUNCTIONAL", "b1"
        )
        self.repo.create_ground_truth_finding(
            version2, "two", "t2", "d2", "LOW", "FUNCTIONAL", "b2"
        )
        self.assertEqual(
            len(self.repo.list_ground_truth_findings(version2)), 2
        )


class Phase3MatchingTests(unittest.TestCase):
    def setUp(self):
        self.engine = MatchingEngine()

    def test_exact_semantic_partial_wrong_file_and_missing(self):
        gt = ground_truth(1)
        exact = match_finding(1)
        candidates, assignments = self.engine.match_all([exact], [gt])
        self.assertEqual(candidates[0].match_type, "EXACT")
        self.assertEqual(assignments[0].assignment_type, "TRUE_POSITIVE")
        semantic = match_finding(
            1, title="Pagination cursor issue",
            description="The history pager skips rows with the same scheduled timestamp.",
            file_path="other.py", start=1, end=1,
        )
        result = self.engine.match_all_with_duplicates(
            [semantic], [gt]
        )
        self.assertEqual(result.candidates, ())
        self.assertEqual(
            result.rejected_candidates[0].reason,
            "file_path_conflict",
        )
        wrong = match_finding(
            1, title="Unrelated", description="Completely different behavior.",
            file_path="other.py", start=1, end=1,
        )
        candidates, assignments = self.engine.match_all([wrong], [gt])
        self.assertIn(
            "FALSE_POSITIVE",
            [a.assignment_type for a in assignments],
        )
        self.assertIn(
            "FALSE_NEGATIVE",
            [a.assignment_type for a in assignments],
        )

    def test_duplicates_competing_and_deterministic(self):
        gt = ground_truth(1)
        duplicate1 = match_finding(1)
        duplicate2 = match_finding(2)
        candidates, assignments = self.engine.match_all(
            [duplicate1, duplicate2], [gt]
        )
        self.assertEqual(
            sum(a.assignment_type == "TRUE_POSITIVE" for a in assignments), 1
        )
        self.assertEqual(
            sum(a.assignment_type == "FALSE_POSITIVE" for a in assignments), 0
        )
        candidates2, assignments2 = self.engine.match_all(
            [duplicate1, duplicate2], [gt]
        )
        self.assertEqual(
            [(a.normalized_finding_id, a.ground_truth_finding_id,
              a.assignment_type) for a in assignments],
            [(a.normalized_finding_id, a.ground_truth_finding_id,
              a.assignment_type) for a in assignments2],
        )


class Phase3ScoringIsolationTests(unittest.TestCase):
    def test_scoring_formulas_and_zero_denominators(self):
        self.assertEqual(_precision(2, 1), 2 / 3)
        self.assertIsNone(_precision(0, 0))
        self.assertEqual(_recall(2, 1, 3), 2 / 3)
        self.assertIsNone(_recall(0, 0, 0))
        self.assertEqual(_f1(1.0, 1.0), 1.0)
        self.assertIsNone(_f1(None, None))

    def test_provider_request_and_prompt_isolation(self):
        request = ProviderRequest(
            1, 1, 1, 1, "01", "title", "body", "patch", None,
            None, None, None, "model", {}, {
                "ground_truth": [{"stable_finding_id": "secret"}]
            }
        )
        self.assertFalse(hasattr(request, "ground_truth"))
        self.assertFalse(hasattr(request, "ground_truth_findings"))
        prompt = GeminiProvider(
            api_key="test", client_factory=lambda key: object()
        )._prompt(request)
        self.assertNotIn("secret", prompt)
        self.assertNotIn("ground_truth", prompt)

    def test_failed_and_partial_evaluation_status(self):
        class FakeDB:
            def execute(self, *args):
                return SimpleNamespace(fetchone=lambda: (1,))

        class FakeRepository:
            def __init__(self, normalization_status):
                self.db = FakeDB()
                self.normalization_status = normalization_status
                self.saved = None

            def get_execution(self, execution_id):
                return SimpleNamespace(experiment_id=1, case_snapshot_id=1)

            def get_case_snapshot(self, snapshot_id):
                return SimpleNamespace(
                    experiment_id=1, case_id="01", content_hash="h"
                )

            def get_ground_truth_case_version(self, version_id):
                return SimpleNamespace(
                    case_id="01", case_content_hash="h",
                    expected_finding_count=1,
                )

            def create_evaluation_run(self, *args, **kwargs):
                return 1

            @contextmanager
            def transaction(self):
                yield

            def list_normalized_findings(self, *args):
                return (
                    []
                    if self.normalization_status == "FAILED"
                    else [match_finding(1)]
                )

            def get_raw_review(self, raw_id):
                return SimpleNamespace(id=raw_id, attempt_id=1)

            def get_review_attempt(self, attempt_id):
                return SimpleNamespace(execution_id=1)

            def get_normalization_result(self, *args):
                return SimpleNamespace(
                    id=1,
                    normalization_status=self.normalization_status,
                    error="bad json" if self.normalization_status == "FAILED"
                    else "one invalid",
                )

            def list_normalized_findings_for_raw_review(self, *args):
                return (
                    []
                    if self.normalization_status == "FAILED"
                    else [match_finding(1)]
                )

            def list_ground_truth_findings(self, *args):
                return [ground_truth(1)]

            def save_finding_match(self, *args, **kwargs):
                return 1

            def save_evaluation_assignment(self, *args, **kwargs):
                return 1

            def save_evaluation_result(self, *args, **kwargs):
                self.saved = args
                return 1

            def get_evaluation_result(self, run_id):
                return SimpleNamespace(
                    normalization_status=self.saved[10],
                    normalization_error=self.saved[11],
                )

        failed = Evaluator(FakeRepository("FAILED")).evaluate(
            1, 1, 1, 1, "1", 1
        )
        self.assertEqual(failed.normalization_status, "FAILED")
        partial = Evaluator(FakeRepository("PARTIAL")).evaluate(
            1, 1, 1, 1, "1", 1
        )
        self.assertEqual(partial.normalization_status, "PARTIAL")


class Phase4ExactProvenanceTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tempdir.cleanup)
        self.db = connect_benchmark(
            __import__("pathlib").Path(self.tempdir.name) / "benchmark.sqlite"
        )
        self.addCleanup(self.db.close)
        run_benchmark_migrations(self.db)
        self.repo = BenchmarkRepository(self.db)
        self.exp = self.repo.create_experiment("e", "e-key")
        self.gt = self.repo.list_ground_truth_case_versions()[0]
        self.snap = self.repo.create_case_snapshot(
            self.exp, "01", "t", "b", "p", None,
            self.gt.case_content_hash,
        )
        provider = self.repo.create_provider("p", "fake")
        config = self.repo.create_provider_config(
            provider, "m", "{}", "config-hash", "1"
        )
        self.execution = self.repo.create_execution(
            self.exp, self.snap, config, "execution-key"
        )
        attempt1 = self.repo.create_review_attempt(self.execution, 1)
        attempt2 = self.repo.create_review_attempt(self.execution, 2)
        self.raw1 = self.repo.save_raw_review(
            attempt1, '{"findings":[]}', "json", "raw-hash-1"
        )
        self.raw2 = self.repo.save_raw_review(
            attempt2, '{"findings":[]}', "json", "raw-hash-2"
        )

    def _finding(
        self,
        raw,
        title,
        description,
        ref="/findings/0",
        severity=Severity.HIGH,
        category=FindingCategory.FUNCTIONAL,
        file_path="reports.py",
        start=42,
        end=49,
    ):
        return finding(
            1,
            execution=self.execution,
            raw=raw,
            version="1",
            ref=ref,
            title=title,
            description=description,
            severity=severity,
            category=category,
            file_path=file_path,
            start=start,
            end=end,
        )

    def _evaluate(self, raw, now):
        return Evaluator(self.repo).evaluate(
            self.exp,
            self.execution,
            self.snap,
            self.gt.id,
            "1",
            raw,
            now=now,
        )

    def test_two_raw_reviews_evaluate_independently(self):
        correct = self._finding(
            self.raw1,
            "Timestamp cursor skips tied rows",
            "History pagination uses scheduled_at but tied rows are skipped.",
        )
        unrelated = self._finding(
            self.raw2,
            "Unrelated",
            "Completely different behavior.",
            ref="/findings/1",
            severity=Severity.LOW,
            category=FindingCategory.MAINTAINABILITY,
            file_path="other.py",
            start=1,
            end=1,
        )
        self.repo.persist_normalization_result(
            self.execution, self.raw1, "1",
            NormalizationResult(NormalizationStatus.NORMALIZED, (correct,))
        )
        self.repo.persist_normalization_result(
            self.execution, self.raw2, "1",
            NormalizationResult(NormalizationStatus.NORMALIZED, (unrelated,))
        )
        raw2_result = self._evaluate(self.raw2, 1)
        self.assertEqual(raw2_result.true_positives, 0)
        self.assertEqual(raw2_result.false_positives, 1)
        self.assertEqual(raw2_result.false_negatives, 1)
        raw1_result = self._evaluate(self.raw1, 2)
        self.assertEqual(raw1_result.true_positives, 1)
        self.assertEqual(raw1_result.false_positives, 0)
        self.assertEqual(raw1_result.false_negatives, 0)
        runs = self.db.execute(
            """
            SELECT raw_review_id, normalization_result_id,
                   provenance_status
            FROM evaluation_runs ORDER BY id
            """
        ).fetchall()
        self.assertEqual(runs[0][0], self.raw2)
        self.assertEqual(runs[1][0], self.raw1)
        self.assertEqual(runs[0][2], "EXACT")
        self.assertEqual(runs[1][2], "EXACT")

    def test_invalid_raw_and_wrong_normalization_result_fail(self):
        other_exp = self.repo.create_experiment("other", "other-key")
        other_snap = self.repo.create_case_snapshot(
            other_exp, "01", "t", "b", "p", None,
            self.gt.case_content_hash,
        )
        provider = self.repo.create_provider("other", "fake")
        config = self.repo.create_provider_config(
            provider, "m", "{}", "other-hash", "1"
        )
        other_execution = self.repo.create_execution(
            other_exp, other_snap, config, "other-execution-key"
        )
        other_attempt = self.repo.create_review_attempt(
            other_execution, 1
        )
        other_raw = self.repo.save_raw_review(
            other_attempt, '{}', "json", "other-hash"
        )
        with self.assertRaisesRegex(ValueError, "does not belong"):
            self._evaluate(other_raw, 1)
        with self.assertRaisesRegex(ValueError, "does not exist"):
            self._evaluate(999999, 1)
        norm1 = self.repo.save_normalization_result(
            self.execution, self.raw1, "1", "FAILED",
            error="bad", created_at=1,
        )
        with self.assertRaises(sqlite3.IntegrityError):
            self.repo.create_evaluation_run(
                self.exp,
                self.execution,
                self.snap,
                self.gt.id,
                "1",
                "2.0.0",
                "FAILED",
                self.raw2,
                norm1,
                "EXACT",
                created_at=1,
            )

    def test_failed_and_partial_normalization(self):
        failed = NormalizationResult(
            NormalizationStatus.FAILED, error="bad json"
        )
        self.repo.persist_normalization_result(
            self.execution, self.raw1, "1", failed
        )
        failed_result = self._evaluate(self.raw1, 1)
        self.assertEqual(failed_result.normalization_status, "FAILED")
        self.assertEqual(failed_result.normalization_error, "bad json")
        self.assertEqual(failed_result.true_positives, 0)
        partial_finding = self._finding(
            self.raw2,
            "Timestamp cursor skips tied rows",
            "History pagination uses scheduled_at but tied rows are skipped.",
        )
        partial = NormalizationResult(
            NormalizationStatus.PARTIAL,
            (partial_finding,),
            error="one invalid finding",
        )
        self.repo.persist_normalization_result(
            self.execution, self.raw2, "1", partial
        )
        partial_result = self._evaluate(self.raw2, 2)
        self.assertEqual(partial_result.normalization_status, "PARTIAL")
        self.assertEqual(
            partial_result.normalization_error, "one invalid finding"
        )
        self.assertEqual(partial_result.true_positives, 1)

    def test_historical_evaluation_not_overwritten(self):
        correct = self._finding(
            self.raw1,
            "Timestamp cursor skips tied rows",
            "History pagination uses scheduled_at but tied rows are skipped.",
        )
        unrelated = self._finding(
            self.raw2,
            "Unrelated",
            "Completely different behavior.",
            ref="/findings/1",
            severity=Severity.LOW,
            category=FindingCategory.MAINTAINABILITY,
            file_path="other.py",
            start=1,
            end=1,
        )
        self.repo.persist_normalization_result(
            self.execution, self.raw1, "1",
            NormalizationResult(NormalizationStatus.NORMALIZED, (correct,))
        )
        self.repo.persist_normalization_result(
            self.execution, self.raw2, "1",
            NormalizationResult(NormalizationStatus.NORMALIZED, (unrelated,))
        )
        self._evaluate(self.raw1, 2)
        raw2_result = self._evaluate(self.raw2, 2)
        raw1_run = self.repo.get_evaluation_run_by_provenance(
            self.execution,
            self.raw1,
            self.repo.get_normalization_result(
                self.execution, self.raw1, "1"
            ).id,
            self.gt.id,
            "1",
            "2.0.0",
        )
        raw1_persisted = self.repo.get_evaluation_result(raw1_run.id)
        self.assertEqual(raw1_persisted.true_positives, 1)
        self.assertEqual(raw1_persisted.false_positives, 0)
        self.assertEqual(raw2_result.true_positives, 0)
        self.assertEqual(raw2_result.false_positives, 1)

    def test_historical_1_0_0_result_preserved(self):
        correct = self._finding(
            self.raw1,
            "Timestamp cursor skips tied rows",
            "History pagination uses scheduled_at but tied rows are skipped.",
        )
        self.repo.persist_normalization_result(
            self.execution,
            self.raw1,
            "1",
            NormalizationResult(
                NormalizationStatus.NORMALIZED,
                (correct,),
            ),
        )
        normalization_result = self.repo.get_normalization_result(
            self.execution,
            self.raw1,
            "1",
        )
        old_run = self.repo.create_evaluation_run(
            self.exp,
            self.execution,
            self.snap,
            self.gt.id,
            "1",
            "1.0.0",
            "COMPLETED",
            self.raw1,
            normalization_result.id,
            "EXACT",
            created_at=1,
        )
        self.repo.save_evaluation_result(
            old_run,
            1,
            0,
            0,
            1.0,
            1.0,
            1.0,
            1.0,
            1.0,
            0,
            "NORMALIZED",
            None,
            '{"historical":"1.0.0"}',
            created_at=1,
        )
        new_result = self._evaluate(self.raw1, 2)
        self.assertEqual(new_result.true_positives, 1)
        old_result = self.repo.get_evaluation_result(old_run)
        self.assertEqual(old_result.result_json, '{"historical":"1.0.0"}')
        self.assertEqual(old_result.precision, 1.0)

    def test_duplicate_aware_real_sqlite_scoring(self):
        first = self._finding(
            self.raw1,
            "Timestamp cursor skips tied rows",
            "History pagination uses scheduled_at but tied rows are skipped.",
            ref="/findings/0",
        )
        second = self._finding(
            self.raw1,
            "Timestamp cursor skips tied rows",
            "History pagination uses scheduled_at but tied rows are skipped.",
            ref="/findings/1",
        )
        self.repo.persist_normalization_result(
            self.execution,
            self.raw1,
            "1",
            NormalizationResult(
                NormalizationStatus.NORMALIZED,
                (first, second),
            ),
        )
        result = self._evaluate(self.raw1, 1)
        self.assertEqual(result.true_positives, 1)
        self.assertEqual(result.false_positives, 0)
        self.assertEqual(result.false_negatives, 0)
        self.assertEqual(result.duplicate_finding_count, 1)

    def test_missing_normalization_result_fails_clearly(self):
        with self.assertRaisesRegex(ValueError, "Normalization result"):
            self._evaluate(self.raw1, 1)

    def test_evaluator_rejects_unsupported_matcher_version(self):
        norm = self.repo.save_normalization_result(
            self.execution, self.raw1, "1", "FAILED",
            error="bad", created_at=1,
        )
        correct = Evaluator(self.repo).evaluate(
            self.exp,
            self.execution,
            self.snap,
            self.gt.id,
            "1",
            self.raw1,
            matcher_version="2.0.0",
            now=1,
        )
        self.assertEqual(correct.normalization_status, "FAILED")
        before = self.db.execute(
            "SELECT COUNT(*) FROM evaluation_runs"
        ).fetchone()[0]
        with self.assertRaisesRegex(ValueError, "does not match"):
            Evaluator(self.repo).evaluate(
                self.exp,
                self.execution,
                self.snap,
                self.gt.id,
                "1",
                self.raw1,
                matcher_version="unsupported",
                now=1,
            )
        after = self.db.execute(
            "SELECT COUNT(*) FROM evaluation_runs"
        ).fetchone()[0]
        self.assertEqual(before, after)
        self.assertIsNotNone(norm)


class RealSQLiteScoringTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tempdir.cleanup)
        self.db = connect_benchmark(
            __import__("pathlib").Path(self.tempdir.name) / "benchmark.sqlite"
        )
        self.addCleanup(self.db.close)
        run_benchmark_migrations(self.db)
        self.repo = BenchmarkRepository(self.db)
        self.provider = self.repo.create_provider("p", "fake")

    def _create_case(self, case_id, label):
        exp = self.repo.create_experiment(label, f"{label}-key")
        gt = next(
            version
            for version in self.repo.list_ground_truth_case_versions()
            if version.case_id == case_id
        )
        snap = self.repo.create_case_snapshot(
            exp,
            case_id,
            "t",
            "b",
            "p",
            None,
            gt.case_content_hash,
        )
        config = self.repo.create_provider_config(
            self.provider,
            "m",
            "{}",
            f"{label}-config",
            "1",
        )
        execution = self.repo.create_execution(
            exp,
            snap,
            config,
            f"{label}-execution",
        )
        attempt = self.repo.create_review_attempt(execution, 1)
        raw = self.repo.save_raw_review(
            attempt,
            '{"findings":[]}',
            "json",
            f"{label}-raw",
        )
        return exp, gt, snap, execution, raw

    def _finding(
        self,
        execution,
        raw,
        title="Timestamp cursor skips tied rows",
        description="History pagination uses scheduled_at but tied rows are skipped.",
        ref="/findings/0",
        severity=Severity.HIGH,
        category=FindingCategory.FUNCTIONAL,
        file_path="reports.py",
        start=42,
        end=49,
        evidence="scheduled_at is not unique",
        version="1",
    ):
        return finding(
            1,
            execution=execution,
            raw=raw,
            version=version,
            ref=ref,
            title=title,
            description=description,
            severity=severity,
            category=category,
            file_path=file_path,
            start=start,
            end=end,
            evidence=evidence,
        )

    def _evaluate(self, exp, execution, snap, gt, raw, now):
        return Evaluator(self.repo).evaluate(
            exp,
            execution,
            snap,
            gt.id,
            "1",
            raw,
            now=now,
        )

    def test_partial_match_real_sqlite_scoring(self):
        exp, gt, snap, execution, raw = self._create_case("01", "partial")
        provider_finding = self._finding(
            execution,
            raw,
            title="cursor issue",
            description="pagination cursor",
            category=FindingCategory.MAINTAINABILITY,
            evidence="cursor",
        )
        self.repo.persist_normalization_result(
            execution,
            raw,
            "1",
            NormalizationResult(
                NormalizationStatus.NORMALIZED,
                (provider_finding,),
            ),
        )
        result = self._evaluate(exp, execution, snap, gt, raw, 1)
        self.assertEqual(result.true_positives, 1)
        self.assertEqual(result.false_positives, 0)
        self.assertEqual(result.false_negatives, 0)
        result_json = json.loads(result.result_json)
        self.assertEqual(result_json["status"], "NORMALIZED")

    def test_competing_provider_findings_real_sqlite_scoring(self):
        exp, gt, snap, execution, raw = self._create_case("01", "competing")
        exact = self._finding(execution, raw)
        second = self._finding(
            execution,
            raw,
            title="Pagination cursor issue",
            description="History pager skips rows with the same scheduled timestamp.",
            ref="/findings/1",
            evidence="history pager",
        )
        self.repo.persist_normalization_result(
            execution,
            raw,
            "1",
            NormalizationResult(
                NormalizationStatus.NORMALIZED,
                (exact, second),
            ),
        )
        result = self._evaluate(exp, execution, snap, gt, raw, 1)
        self.assertEqual(result.true_positives, 1)
        self.assertEqual(result.false_positives, 1)
        self.assertEqual(result.false_negatives, 0)

    def test_zero_finding_negative_control_real_sqlite(self):
        exp, gt, snap, execution, raw = self._create_case("07", "zero")
        self.repo.persist_normalization_result(
            execution,
            raw,
            "1",
            NormalizationResult(NormalizationStatus.EMPTY),
        )
        result = self._evaluate(exp, execution, snap, gt, raw, 1)
        self.assertEqual(result.true_positives, 0)
        self.assertEqual(result.false_positives, 0)
        self.assertEqual(result.false_negatives, 0)
        self.assertIsNone(result.recall)
        self.assertEqual(result.normalization_status, "EMPTY")

    def test_finding_against_negative_control_real_sqlite(self):
        exp, gt, snap, execution, raw = self._create_case("07", "negative")
        provider_finding = self._finding(
            execution,
            raw,
            title="Unrelated",
            description="Completely different behavior.",
            file_path="other.py",
            start=1,
            end=1,
            severity=Severity.LOW,
            category=FindingCategory.MAINTAINABILITY,
            evidence="unrelated",
        )
        self.repo.persist_normalization_result(
            execution,
            raw,
            "1",
            NormalizationResult(
                NormalizationStatus.NORMALIZED,
                (provider_finding,),
            ),
        )
        result = self._evaluate(exp, execution, snap, gt, raw, 1)
        self.assertEqual(result.true_positives, 0)
        self.assertEqual(result.false_positives, 1)
        self.assertEqual(result.false_negatives, 0)
        self.assertIsNone(result.recall)

    def test_empty_normalization_real_sqlite(self):
        exp, gt, snap, execution, raw = self._create_case("01", "empty")
        self.repo.persist_normalization_result(
            execution,
            raw,
            "1",
            NormalizationResult(NormalizationStatus.EMPTY),
        )
        result = self._evaluate(exp, execution, snap, gt, raw, 1)
        self.assertEqual(result.true_positives, 0)
        self.assertEqual(result.false_positives, 0)
        self.assertEqual(result.false_negatives, 1)
        self.assertEqual(result.normalization_status, "EMPTY")

    def test_wrong_severity_real_sqlite(self):
        exp, gt, snap, execution, raw = self._create_case("01", "severity")
        provider_finding = self._finding(
            execution,
            raw,
            severity=Severity.LOW,
        )
        self.repo.persist_normalization_result(
            execution,
            raw,
            "1",
            NormalizationResult(
                NormalizationStatus.NORMALIZED,
                (provider_finding,),
            ),
        )
        result = self._evaluate(exp, execution, snap, gt, raw, 1)
        self.assertEqual(result.true_positives, 1)
        self.assertEqual(result.false_positives, 0)
        self.assertEqual(result.false_negatives, 0)
        self.assertEqual(result.severity_agreement, 0.0)

    def test_wrong_file_and_line_real_sqlite(self):
        exp, gt, snap, execution, raw = self._create_case("01", "location")
        wrong_file = self._finding(
            execution,
            raw,
            file_path="other.py",
        )
        self.repo.persist_normalization_result(
            execution,
            raw,
            "1",
            NormalizationResult(
                NormalizationStatus.NORMALIZED,
                (wrong_file,),
            ),
        )
        result = self._evaluate(exp, execution, snap, gt, raw, 1)
        self.assertEqual(result.true_positives, 0)
        self.assertEqual(result.false_positives, 1)
        self.assertEqual(result.false_negatives, 1)
        result_json = json.loads(result.result_json)
        self.assertEqual(
            result_json["rejected_candidates"][0]["reason"],
            "file_path_conflict",
        )

        exp2, gt2, snap2, execution2, raw2 = self._create_case(
            "01", "location-line"
        )
        wrong_line = self._finding(
            execution2,
            raw2,
            start=1,
            end=1,
        )
        self.repo.persist_normalization_result(
            execution2,
            raw2,
            "1",
            NormalizationResult(
                NormalizationStatus.NORMALIZED,
                (wrong_line,),
            ),
        )
        result2 = self._evaluate(
            exp2, execution2, snap2, gt2, raw2, 2
        )
        self.assertEqual(result2.true_positives, 0)
        self.assertEqual(result2.false_positives, 1)
        self.assertEqual(result2.false_negatives, 1)
        result_json2 = json.loads(result2.result_json)
        self.assertEqual(
            result_json2["rejected_candidates"][0]["reason"],
            "line_range_conflict",
        )

    def test_evaluation_result_failure_rolls_back_run(self):
        exp, gt, snap, execution, raw = self._create_case(
            "01", "rollback-result"
        )
        provider_finding = self._finding(
            execution,
            raw,
            version="1.0.0",
        )
        self.repo.persist_normalization_result(
            execution,
            raw,
            "1.0.0",
            NormalizationResult(
                NormalizationStatus.NORMALIZED,
                (provider_finding,),
            ),
        )
        original = self.repo.save_evaluation_result

        def fail(*args, **kwargs):
            raise RuntimeError("result failure")

        self.repo.save_evaluation_result = fail
        try:
            with self.assertRaisesRegex(RuntimeError, "result failure"):
                Evaluator(self.repo).evaluate(
                    exp,
                    execution,
                    snap,
                    gt.id,
                    "1.0.0",
                    raw,
                    now=1,
                )
        finally:
            self.repo.save_evaluation_result = original
        self.assertEqual(
            self.db.execute(
                "SELECT COUNT(*) FROM evaluation_runs"
            ).fetchone()[0],
            0,
        )
        self.assertEqual(
            self.db.execute(
                "SELECT COUNT(*) FROM evaluation_run_assignments"
            ).fetchone()[0],
            0,
        )
        self.assertEqual(
            self.db.execute(
                "SELECT COUNT(*) FROM finding_matches"
            ).fetchone()[0],
            0,
        )
        self.assertEqual(
            self.db.execute(
                "SELECT COUNT(*) FROM evaluation_results"
            ).fetchone()[0],
            0,
        )

    def test_evaluation_assignment_failure_rolls_back_run(self):
        exp, gt, snap, execution, raw = self._create_case(
            "01", "rollback-assignment"
        )
        provider_finding = self._finding(
            execution,
            raw,
            version="1.0.0",
        )
        self.repo.persist_normalization_result(
            execution,
            raw,
            "1.0.0",
            NormalizationResult(
                NormalizationStatus.NORMALIZED,
                (provider_finding,),
            ),
        )
        original = self.repo.save_evaluation_assignment

        def fail(*args, **kwargs):
            raise RuntimeError("assignment failure")

        self.repo.save_evaluation_assignment = fail
        try:
            with self.assertRaisesRegex(RuntimeError, "assignment failure"):
                Evaluator(self.repo).evaluate(
                    exp,
                    execution,
                    snap,
                    gt.id,
                    "1.0.0",
                    raw,
                    now=1,
                )
        finally:
            self.repo.save_evaluation_assignment = original
        self.assertEqual(
            self.db.execute(
                "SELECT COUNT(*) FROM evaluation_runs"
            ).fetchone()[0],
            0,
        )
        self.assertEqual(
            self.db.execute(
                "SELECT COUNT(*) FROM finding_matches"
            ).fetchone()[0],
            0,
        )
        self.assertEqual(
            self.db.execute(
                "SELECT COUNT(*) FROM evaluation_run_assignments"
            ).fetchone()[0],
            0,
        )
        self.assertEqual(
            self.db.execute(
                "SELECT COUNT(*) FROM evaluation_results"
            ).fetchone()[0],
            0,
        )

    def test_evaluation_match_failure_rolls_back_run(self):
        exp, gt, snap, execution, raw = self._create_case(
            "01", "rollback-match"
        )
        provider_finding = self._finding(
            execution,
            raw,
            version="1.0.0",
        )
        self.repo.persist_normalization_result(
            execution,
            raw,
            "1.0.0",
            NormalizationResult(
                NormalizationStatus.NORMALIZED,
                (provider_finding,),
            ),
        )
        original = self.repo.save_finding_match

        def fail(*args, **kwargs):
            raise RuntimeError("match failure")

        self.repo.save_finding_match = fail
        try:
            with self.assertRaisesRegex(RuntimeError, "match failure"):
                Evaluator(self.repo).evaluate(
                    exp,
                    execution,
                    snap,
                    gt.id,
                    "1.0.0",
                    raw,
                    now=1,
                )
        finally:
            self.repo.save_finding_match = original
        self.assertEqual(
            self.db.execute(
                "SELECT COUNT(*) FROM evaluation_runs"
            ).fetchone()[0],
            0,
        )
        self.assertEqual(
            self.db.execute(
                "SELECT COUNT(*) FROM finding_matches"
            ).fetchone()[0],
            0,
        )
        self.assertEqual(
            self.db.execute(
                "SELECT COUNT(*) FROM evaluation_run_assignments"
            ).fetchone()[0],
            0,
        )
        self.assertEqual(
            self.db.execute(
                "SELECT COUNT(*) FROM evaluation_results"
            ).fetchone()[0],
            0,
        )

    def test_failed_normalization_result_failure_rolls_back_run(self):
        exp, gt, snap, execution, raw = self._create_case(
            "01", "rollback-failed"
        )
        self.repo.persist_normalization_result(
            execution,
            raw,
            "1.0.0",
            NormalizationResult(
                NormalizationStatus.FAILED,
                error="bad json",
            ),
        )
        original = self.repo.save_evaluation_result

        def fail(*args, **kwargs):
            raise RuntimeError("failed result failure")

        self.repo.save_evaluation_result = fail
        try:
            with self.assertRaisesRegex(RuntimeError, "failed result failure"):
                Evaluator(self.repo).evaluate(
                    exp,
                    execution,
                    snap,
                    gt.id,
                    "1.0.0",
                    raw,
                    now=1,
                )
        finally:
            self.repo.save_evaluation_result = original
        self.assertEqual(
            self.db.execute(
                "SELECT COUNT(*) FROM evaluation_runs"
            ).fetchone()[0],
            0,
        )
        self.assertEqual(
            self.db.execute(
                "SELECT COUNT(*) FROM evaluation_results"
            ).fetchone()[0],
            0,
        )


if __name__ == "__main__":
    unittest.main()
