import unittest

from benchmark.findings import (
    FindingCategory,
    NormalizationResult,
    NormalizationStatus,
    NormalizedFinding,
    Severity,
)


def finding(**overrides):
    values = {
        "provider_execution_id": 10,
        "raw_review_id": 20,
        "normalizer_version": "1",
        "provider_finding_ref": "/findings/0",
        "original_finding_json": '{"title":"Issue","description":"Bug"}',
        "normalization_status": NormalizationStatus.NORMALIZED,
        "title": "Issue",
        "description": "Bug",
        "severity": Severity.HIGH,
        "category": FindingCategory.FUNCTIONAL,
    }
    values.update(overrides)
    return NormalizedFinding(**values)


class NormalizedFindingTests(unittest.TestCase):
    def test_valid_normalized_finding(self):
        value = finding(
            file_path="reports.py",
            start_line=42,
            end_line=45,
            confidence=0.75,
        )
        self.assertEqual(value.severity, Severity.HIGH)
        self.assertEqual(value.category, FindingCategory.FUNCTIONAL)
        self.assertEqual(value.confidence, 0.75)

    def test_missing_optional_fields(self):
        value = finding()
        self.assertIsNone(value.file_path)
        self.assertIsNone(value.start_line)
        self.assertIsNone(value.end_line)
        self.assertIsNone(value.confidence)
        self.assertIsNone(value.original_severity)

    def test_unknown_severity_and_category(self):
        value = finding(
            severity=Severity.UNKNOWN,
            category=FindingCategory.UNKNOWN,
            original_severity="P0",
            original_category="CUSTOM",
        )
        self.assertEqual(value.severity, Severity.UNKNOWN)
        self.assertEqual(value.category, FindingCategory.UNKNOWN)
        self.assertEqual(value.original_severity, "P0")
        self.assertEqual(value.original_category, "CUSTOM")

    def test_missing_severity_and_category_as_unknown(self):
        value = finding(
            severity=Severity.UNKNOWN,
            category=FindingCategory.UNKNOWN,
        )
        self.assertEqual(value.severity, Severity.UNKNOWN)
        self.assertEqual(value.category, FindingCategory.UNKNOWN)
        self.assertIsNone(value.original_severity)
        self.assertIsNone(value.original_category)

    def test_confidence_boundaries(self):
        self.assertEqual(finding(confidence=0).confidence, 0.0)
        self.assertEqual(finding(confidence=1).confidence, 1.0)

    def test_invalid_confidence(self):
        for confidence in (-0.01, 1.01, float("nan"), float("inf"), True):
            with self.assertRaises(ValueError):
                finding(confidence=confidence)

    def test_valid_single_line_range(self):
        value = finding(start_line=10, end_line=10)
        self.assertEqual(value.start_line, 10)
        self.assertEqual(value.end_line, 10)

    def test_valid_multi_line_range(self):
        value = finding(start_line=10, end_line=20)
        self.assertEqual(value.end_line - value.start_line, 10)

    def test_invalid_line_range(self):
        for overrides in (
            {"start_line": 0},
            {"start_line": -1},
            {"start_line": 10, "end_line": 9},
            {"end_line": 10},
            {"start_line": True},
        ):
            with self.assertRaises(ValueError):
                finding(**overrides)

    def test_empty_normalization_result(self):
        result = NormalizationResult(
            NormalizationStatus.EMPTY,
            findings=(),
        )
        self.assertEqual(result.normalization_status, NormalizationStatus.EMPTY)
        self.assertEqual(result.findings, ())
        self.assertIsNone(result.error)

    def test_failed_normalization_result(self):
        result = NormalizationResult(
            NormalizationStatus.FAILED,
            error="invalid JSON",
        )
        self.assertEqual(result.normalization_status, NormalizationStatus.FAILED)
        self.assertEqual(result.error, "invalid JSON")

    def test_partial_normalization_result(self):
        result = NormalizationResult(
            NormalizationStatus.PARTIAL,
            findings=(finding(),),
            error="one finding was malformed",
        )
        self.assertEqual(result.normalization_status, NormalizationStatus.PARTIAL)
        self.assertEqual(len(result.findings), 1)

    def test_provenance_validation(self):
        for overrides in (
            {"provider_execution_id": 0},
            {"provider_execution_id": True},
            {"raw_review_id": -1},
            {"normalizer_version": ""},
            {"provider_finding_ref": ""},
        ):
            with self.assertRaises(ValueError):
                finding(**overrides)

    def test_original_provider_finding_data_is_preserved(self):
        original = '{"title":"Issue","description":"Bug","custom":{"x":1}}'
        value = finding(original_finding_json=original)
        self.assertEqual(value.original_finding_json, original)

    def test_invalid_original_provider_json_is_rejected(self):
        with self.assertRaises(ValueError):
            finding(original_finding_json="{bad json")


if __name__ == "__main__":
    unittest.main()
