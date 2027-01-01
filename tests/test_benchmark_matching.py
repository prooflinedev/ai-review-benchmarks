import unittest
from types import SimpleNamespace

from benchmark.findings import FindingCategory, Severity
from benchmark.matching import MatchingEngine, MatchCandidate


def finding(
    finding_id,
    title="Timestamp cursor skips tied rows",
    description="History pagination uses scheduled_at but tied rows are skipped.",
    file_path="reports.py",
    start=42,
    end=49,
    severity=Severity.HIGH,
    category=FindingCategory.FUNCTIONAL,
    evidence="scheduled_at is not unique",
    provider_finding_id=None,
):
    return SimpleNamespace(
        id=finding_id,
        title=title,
        description=description,
        file_path=file_path,
        start_line=start,
        end_line=end,
        severity=severity,
        category=category,
        evidence=evidence,
        confidence=1.0,
        provider_finding_id=provider_finding_id,
    )


def ground_truth(finding_id=1):
    return SimpleNamespace(
        id=finding_id,
        title="Timestamp-only pagination cursor skips tied rows",
        description="History pagination uses scheduled_at as a cursor but scheduled_at is not unique.",
        file_path="reports.py",
        start_line=42,
        end_line=49,
        severity=Severity.HIGH,
        category=FindingCategory.FUNCTIONAL,
        evidence="scheduled_at is not unique",
    )


class MatchingAlgorithmTests(unittest.TestCase):
    def setUp(self):
        self.engine = MatchingEngine()

    def test_global_optimal_assignment_counterexample(self):
        engine = MatchingEngine()

        def candidate(normalized, ground_truth):
            scores = {
                (1, 1): 0.90,
                (1, 2): 0.80,
                (2, 1): 0.85,
            }
            quality = scores.get((normalized.id, ground_truth.id))
            if quality is None:
                return None
            return MatchCandidate(
                normalized.id,
                ground_truth.id,
                "SEMANTIC",
                "MATCHED",
                quality,
                "test",
                {"score": quality},
            )

        engine._candidate = candidate
        engine.detect_duplicates = lambda findings: (
            (),
            {finding.id: finding for finding in findings},
        )
        result = engine.match_all_with_duplicates(
            [finding(1), finding(2)],
            [ground_truth(1), ground_truth(2)],
        )
        true_positives = [
            assignment
            for assignment in result.assignments
            if assignment.assignment_type == "TRUE_POSITIVE"
        ]
        self.assertEqual(len(true_positives), 2)
        self.assertEqual(
            {
                (item.normalized_finding_id, item.ground_truth_finding_id)
                for item in true_positives
            },
            {(1, 2), (2, 1)},
        )

    def test_exact_quality_not_lost_to_integer_scaling(self):
        engine = MatchingEngine()
        candidates = [
            MatchCandidate(1, 1, "SEMANTIC", "MATCHED", 0.5000002, "test", {}),
            MatchCandidate(1, 2, "SEMANTIC", "MATCHED", 0.5000002, "test", {}),
            MatchCandidate(2, 1, "SEMANTIC", "MATCHED", 0.5000000, "test", {}),
            MatchCandidate(2, 2, "SEMANTIC", "MATCHED", 0.5000001, "test", {}),
        ]
        result = engine._optimal_assignment(
            [finding(1), finding(2)],
            [ground_truth(1), ground_truth(2)],
            candidates,
        )
        self.assertEqual(result, {1: 1, 2: 2})

    def test_maximum_quality_tie_after_cardinality(self):
        engine = MatchingEngine()

        def candidate(normalized, ground_truth):
            scores = {
                (1, 1): 0.80,
                (1, 2): 0.70,
                (2, 1): 0.60,
                (2, 2): 0.90,
            }
            quality = scores.get((normalized.id, ground_truth.id))
            if quality is None:
                return None
            return MatchCandidate(
                normalized.id,
                ground_truth.id,
                "SEMANTIC",
                "MATCHED",
                quality,
                "test",
                {"score": quality},
            )

        engine._candidate = candidate
        engine.detect_duplicates = lambda findings: (
            (),
            {finding.id: finding for finding in findings},
        )
        result = engine.match_all_with_duplicates(
            [finding(1), finding(2)],
            [ground_truth(1), ground_truth(2)],
        )
        self.assertEqual(
            {
                (item.normalized_finding_id, item.ground_truth_finding_id)
                for item in result.assignments
                if item.assignment_type == "TRUE_POSITIVE"
            },
            {(1, 1), (2, 2)},
        )

    def test_wrong_file_and_wrong_line_rejected(self):
        gt = ground_truth()
        wrong_file = finding(1, file_path="other.py")
        wrong_line = finding(1, start=1, end=1)
        wrong_both = finding(1, file_path="other.py", start=1, end=1)
        for provider in (wrong_file, wrong_line, wrong_both):
            result = self.engine.match_all_with_duplicates(
                [provider], [gt]
            )
            self.assertEqual(result.candidates, ())
            self.assertEqual(result.assignments[0].assignment_type, "FALSE_NEGATIVE")
            self.assertEqual(result.assignments[1].assignment_type, "FALSE_POSITIVE")
            self.assertTrue(result.rejected_candidates)

    def test_parent_path_is_not_alias_for_current_path(self):
        gt = ground_truth()
        provider = finding(1, file_path="../reports.py")
        result = self.engine.match_all_with_duplicates(
            [provider], [gt]
        )
        self.assertEqual(result.candidates, ())
        self.assertEqual(
            result.rejected_candidates[0].reason,
            "file_path_conflict",
        )

    def test_missing_location_evidence_is_unknown(self):
        gt = ground_truth()
        missing = finding(1, file_path=None, start=None, end=None)
        result = self.engine.match_all_with_duplicates([missing], [gt])
        self.assertEqual(len(result.candidates), 1)
        self.assertEqual(
            result.assignments[0].assignment_type,
            "TRUE_POSITIVE",
        )
        self.assertTrue(result.candidates[0].evidence["path_missing"])
        self.assertTrue(result.candidates[0].evidence["line_missing"])

    def test_severity_disagreement_does_not_reject(self):
        gt = ground_truth()
        provider = finding(1, severity=Severity.LOW)
        result = self.engine.match_all_with_duplicates([provider], [gt])
        self.assertEqual(len(result.candidates), 1)
        self.assertFalse(result.candidates[0].evidence["severity_match"])
        self.assertEqual(
            result.assignments[0].assignment_type,
            "TRUE_POSITIVE",
        )

    def test_semantic_duplicate_cluster_and_representative(self):
        first = finding(
            1,
            title="Timestamp cursor skips tied rows",
            description="History pagination uses scheduled_at but tied rows are skipped.",
        )
        second = finding(
            2,
            title="Timestamp cursor skips tied rows",
            description="The history pagination uses scheduled_at but tied rows are skipped.",
        )
        result = self.engine.match_all_with_duplicates(
            [second, first], [ground_truth()]
        )
        self.assertEqual(result.duplicate_count, 1)
        self.assertEqual(result.duplicate_clusters[0].representative_id, 1)
        self.assertEqual(
            result.duplicate_clusters[0].member_ids,
            (1, 2),
        )
        true_positives = [
            item
            for item in result.assignments
            if item.assignment_type == "TRUE_POSITIVE"
        ]
        self.assertEqual(len(true_positives), 1)
        self.assertEqual(true_positives[0].normalized_finding_id, 1)

    def test_transitive_chain_does_not_merge_endpoints(self):
        first = finding(
            1,
            title="a b c d",
            description="a b c d",
            evidence=None,
        )
        bridge = finding(
            2,
            title="a b c d e",
            description="a b c d e",
            evidence=None,
        )
        last = finding(
            3,
            title="a b c d e f",
            description="a b c d e f",
            evidence=None,
        )
        clusters, _ = self.engine.detect_duplicates(
            [first, bridge, last]
        )
        self.assertEqual(
            [cluster.member_ids for cluster in clusters],
            [(1, 2)],
        )

    def test_provider_id_different_location_does_not_merge(self):
        first = finding(
            1,
            provider_finding_id="same",
            file_path="reports.py",
            start=42,
            end=49,
        )
        second = finding(
            2,
            title="Different finding",
            description="Different behavior.",
            provider_finding_id="same",
            file_path="other.py",
            start=1,
            end=1,
        )
        clusters, _ = self.engine.detect_duplicates([first, second])
        self.assertEqual(clusters, ())

    def test_provider_id_distant_lines_do_not_merge(self):
        first = finding(
            1,
            provider_finding_id="same",
            start=42,
            end=49,
        )
        second = finding(
            2,
            title="Different finding",
            description="Different behavior.",
            provider_finding_id="same",
            start=100,
            end=110,
        )
        clusters, _ = self.engine.detect_duplicates([first, second])
        self.assertEqual(clusters, ())

    def test_ground_truth_aware_representative(self):
        first = finding(
            1,
            title="Timestamp cursor skips tied rows",
            description="History pagination uses scheduled_at but tied rows are skipped.",
            provider_finding_id="same",
        )
        second = finding(
            2,
            title="Pagination cursor issue",
            description="The history pager skips rows with the same scheduled timestamp.",
            provider_finding_id="same",
        )
        result = self.engine.match_all_with_duplicates(
            [first, second], [ground_truth()]
        )
        self.assertEqual(
            result.duplicate_clusters[0].representative_id,
            1,
        )

    def test_unmatched_duplicate_cluster_one_false_positive(self):
        first = finding(
            1,
            title="Unrelated",
            description="Completely different behavior.",
            file_path="other.py",
            start=1,
            end=1,
        )
        second = finding(
            2,
            title="Unrelated",
            description="Completely different behavior.",
            file_path="other.py",
            start=1,
            end=1,
        )
        result = self.engine.match_all_with_duplicates(
            [first, second], [ground_truth()]
        )
        self.assertEqual(result.duplicate_count, 1)
        self.assertEqual(
            [
                item.assignment_type
                for item in result.assignments
                if item.assignment_type == "FALSE_POSITIVE"
            ],
            ["FALSE_POSITIVE"],
        )
        self.assertEqual(
            [
                item.assignment_type
                for item in result.assignments
                if item.assignment_type == "FALSE_NEGATIVE"
            ],
            ["FALSE_NEGATIVE"],
        )

    def test_deterministic_reordered_inputs(self):
        first = finding(1)
        second = finding(2)
        gt = ground_truth()
        first_result = self.engine.match_all_with_duplicates(
            [first, second], [gt]
        )
        second_result = self.engine.match_all_with_duplicates(
            [second, first], [gt]
        )
        self.assertEqual(
            first_result.assignments,
            second_result.assignments,
        )
        self.assertEqual(
            first_result.candidates,
            second_result.candidates,
        )


if __name__ == "__main__":
    unittest.main()
