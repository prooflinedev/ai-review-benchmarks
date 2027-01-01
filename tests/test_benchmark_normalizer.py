import unittest

from benchmark.findings import (
    FindingCategory,
    NormalizationStatus,
    Severity,
)
from benchmark.normalizer import (
    NORMALIZER_VERSION,
    FindingNormalizer,
    normalize_raw_response,
)


class FindingNormalizerTests(unittest.TestCase):
    def normalize(self, raw, response_format="json"):
        return normalize_raw_response(raw, response_format, 10, 20)

    def test_valid_json_multiple_findings(self):
        raw = (
            '{"findings":[{"title":"A","description":"Bug A",'
            '"severity":"high","category":"security"},'
            '{"title":"B","description":"Bug B","severity":"low",'
            '"category":"performance"}]}'
        )
        result = self.normalize(raw)
        self.assertEqual(result.normalization_status, NormalizationStatus.NORMALIZED)
        self.assertEqual(len(result.findings), 2)
        self.assertEqual(result.findings[0].severity, Severity.HIGH)
        self.assertEqual(result.findings[0].category, FindingCategory.SECURITY)

    def test_valid_empty_findings_array(self):
        result = self.normalize('{"findings":[]}')
        self.assertEqual(result.normalization_status, NormalizationStatus.EMPTY)
        self.assertEqual(result.findings, ())

    def test_missing_findings_field(self):
        result = self.normalize('{"reviews":[]}')
        self.assertEqual(result.normalization_status, NormalizationStatus.FAILED)
        self.assertIn("Missing findings", result.error)

    def test_invalid_json(self):
        result = self.normalize("{bad json")
        self.assertEqual(result.normalization_status, NormalizationStatus.FAILED)
        self.assertIn("Invalid JSON", result.error)

    def test_incorrect_findings_type(self):
        result = self.normalize('{"findings":{}}')
        self.assertEqual(result.normalization_status, NormalizationStatus.FAILED)
        self.assertIn("array", result.error)

    def test_missing_title_or_description(self):
        raw = (
            '{"findings":[{"description":"Bug"},'
            '{"title":"Issue"}]}'
        )
        result = self.normalize(raw)
        self.assertEqual(result.normalization_status, NormalizationStatus.FAILED)
        self.assertIn("All findings invalid", result.error)

    def test_unknown_severity_and_category(self):
        raw = (
            '{"findings":[{"title":"Issue","description":"Bug",'
            '"severity":"P9","category":"custom"}]}'
        )
        result = self.normalize(raw)
        finding = result.findings[0]
        self.assertEqual(finding.severity, Severity.UNKNOWN)
        self.assertEqual(finding.category, FindingCategory.UNKNOWN)
        self.assertEqual(finding.original_severity, "P9")
        self.assertEqual(finding.original_category, "custom")

    def test_missing_severity_and_category(self):
        raw = '{"findings":[{"title":"Issue","description":"Bug"}]}'
        result = self.normalize(raw)
        finding = result.findings[0]
        self.assertEqual(finding.severity, Severity.UNKNOWN)
        self.assertEqual(finding.category, FindingCategory.UNKNOWN)
        self.assertIsNone(finding.original_severity)
        self.assertIsNone(finding.original_category)

    def test_invalid_optional_line_range(self):
        raw = (
            '{"findings":[{"title":"Issue","description":"Bug",'
            '"start_line":10,"end_line":5,"file_path":"reports.py"}]}'
        )
        result = self.normalize(raw)
        self.assertEqual(result.normalization_status, NormalizationStatus.PARTIAL)
        finding = result.findings[0]
        self.assertIsNone(finding.start_line)
        self.assertIsNone(finding.end_line)
        self.assertEqual(finding.file_path, "reports.py")
        self.assertIn("invalid line range", finding.normalization_error)

    def test_invalid_confidence(self):
        raw = (
            '{"findings":[{"title":"Issue","description":"Bug",'
            '"confidence":2}]}'
        )
        result = self.normalize(raw)
        self.assertEqual(result.normalization_status, NormalizationStatus.PARTIAL)
        self.assertIsNone(result.findings[0].confidence)
        self.assertIn("invalid confidence", result.findings[0].normalization_error)

    def test_invalid_optional_fields(self):
        raw = (
            '{"findings":[{"title":"Issue","description":"Bug",'
            '"file_path":[],"evidence":3,"suggested_fix":{},'
            '"provider_finding_id":[],"line_coordinate_system":4}]}'
        )
        result = self.normalize(raw)
        self.assertEqual(result.normalization_status, NormalizationStatus.PARTIAL)
        finding = result.findings[0]
        self.assertIsNone(finding.file_path)
        self.assertIsNone(finding.evidence)
        self.assertIsNone(finding.suggested_fix)
        self.assertIsNone(finding.provider_finding_id)
        self.assertIsNone(finding.line_coordinate_system)

    def test_mixed_valid_and_invalid_findings(self):
        raw = (
            '{"findings":[{"title":"Valid","description":"Bug"},'
            '{"description":"Missing title"}]}'
        )
        result = self.normalize(raw)
        self.assertEqual(result.normalization_status, NormalizationStatus.PARTIAL)
        self.assertEqual(len(result.findings), 1)
        self.assertIn("finding 1", result.error)

    def test_all_findings_invalid(self):
        raw = (
            '{"findings":[{"description":"Missing title"},'
            "null]}"
        )
        result = self.normalize(raw)
        self.assertEqual(result.normalization_status, NormalizationStatus.FAILED)
        self.assertEqual(result.findings, ())
        self.assertIn("All findings invalid", result.error)

    def test_exact_original_finding_json_preservation(self):
        raw = (
            '{ "findings" : [ { "title" : "Issue", '
            '"description" : "Bug", "custom" : { "x" : 1 } } ] }'
        )
        result = self.normalize(raw)
        original = result.findings[0].original_finding_json
        self.assertEqual(
            original,
            '{ "title" : "Issue", '
            '"description" : "Bug", "custom" : { "x" : 1 } }',
        )

    def test_provenance_propagation(self):
        result = self.normalize(
            '{"findings":[{"title":"Issue","description":"Bug"}]}'
        )
        finding = result.findings[0]
        self.assertEqual(finding.provider_execution_id, 10)
        self.assertEqual(finding.raw_review_id, 20)
        self.assertEqual(finding.provider_finding_ref, "/findings/0")

    def test_deterministic_normalizer_version(self):
        first = self.normalize(
            '{"findings":[{"title":"Issue","description":"Bug"}]}'
        )
        second = normalize_raw_response(
            '{"findings":[{"title":"Issue","description":"Bug"}]}',
            "json",
            10,
            20,
        )
        self.assertEqual(first.findings[0].normalizer_version, NORMALIZER_VERSION)
        self.assertEqual(
            first.findings[0].normalizer_version,
            second.findings[0].normalizer_version,
        )
        self.assertEqual(
            FindingNormalizer("test-version").normalizer_version,
            "test-version",
        )

    def test_unsupported_response_format(self):
        result = self.normalize('{"findings":[]}', "text")
        self.assertEqual(result.normalization_status, NormalizationStatus.FAILED)
        self.assertIn("Unsupported response format", result.error)


if __name__ == "__main__":
    unittest.main()
