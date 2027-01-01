"""Contracts for normalized provider findings."""

import json
import math
from dataclasses import dataclass
from enum import StrEnum


class Severity(StrEnum):
    CRITICAL = "CRITICAL"
    HIGH = "HIGH"
    MEDIUM = "MEDIUM"
    LOW = "LOW"
    INFO = "INFO"
    UNKNOWN = "UNKNOWN"


FindingSeverity = Severity


class FindingCategory(StrEnum):
    FUNCTIONAL = "FUNCTIONAL"
    SECURITY = "SECURITY"
    PERFORMANCE = "PERFORMANCE"
    RELIABILITY = "RELIABILITY"
    COMPATIBILITY = "COMPATIBILITY"
    MAINTAINABILITY = "MAINTAINABILITY"
    UNKNOWN = "UNKNOWN"


Category = FindingCategory


class NormalizationStatus(StrEnum):
    NORMALIZED = "NORMALIZED"
    PARTIAL = "PARTIAL"
    FAILED = "FAILED"
    EMPTY = "EMPTY"


def _positive_int(value, field_name):
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValueError(f"{field_name} must be a positive integer.")


def _non_empty_string(value, field_name):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field_name} must be a non-empty string.")


def _optional_string(value, field_name):
    if value is not None and not isinstance(value, str):
        raise ValueError(f"{field_name} must be a string or None.")


def _validate_json(value):
    _non_empty_string(value, "original_finding_json")
    try:
        json.loads(value)
    except (json.JSONDecodeError, TypeError) as error:
        raise ValueError(
            "original_finding_json must contain valid JSON."
        ) from error


@dataclass(frozen=True)
class NormalizedFinding:
    provider_execution_id: int
    raw_review_id: int
    normalizer_version: str
    provider_finding_ref: str
    original_finding_json: str
    normalization_status: NormalizationStatus
    title: str
    description: str
    severity: Severity
    category: FindingCategory
    original_severity: str | None = None
    original_category: str | None = None
    file_path: str | None = None
    start_line: int | None = None
    end_line: int | None = None
    line_coordinate_system: str | None = None
    evidence: str | None = None
    suggested_fix: str | None = None
    confidence: float | None = None
    provider_finding_id: str | None = None
    normalization_error: str | None = None

    def __post_init__(self):
        _positive_int(
            self.provider_execution_id,
            "provider_execution_id",
        )
        _positive_int(self.raw_review_id, "raw_review_id")
        _non_empty_string(self.normalizer_version, "normalizer_version")
        _non_empty_string(
            self.provider_finding_ref,
            "provider_finding_ref",
        )
        _validate_json(self.original_finding_json)
        object.__setattr__(
            self,
            "normalization_status",
            NormalizationStatus(self.normalization_status),
        )
        object.__setattr__(self, "severity", Severity(self.severity))
        object.__setattr__(
            self,
            "category",
            FindingCategory(self.category),
        )
        _non_empty_string(self.title, "title")
        _non_empty_string(self.description, "description")
        _optional_string(self.original_severity, "original_severity")
        _optional_string(self.original_category, "original_category")
        _optional_string(self.file_path, "file_path")
        _optional_string(
            self.line_coordinate_system,
            "line_coordinate_system",
        )
        _optional_string(self.evidence, "evidence")
        _optional_string(self.suggested_fix, "suggested_fix")
        _optional_string(self.provider_finding_id, "provider_finding_id")
        _optional_string(
            self.normalization_error,
            "normalization_error",
        )
        if self.start_line is not None:
            _positive_int(self.start_line, "start_line")
        if self.end_line is not None:
            _positive_int(self.end_line, "end_line")
        if self.end_line is not None and self.start_line is None:
            raise ValueError(
                "end_line requires start_line."
            )
        if (
            self.start_line is not None
            and self.end_line is not None
            and self.end_line < self.start_line
        ):
            raise ValueError(
                "end_line cannot precede start_line."
            )
        if self.confidence is not None:
            if (
                isinstance(self.confidence, bool)
                or not isinstance(self.confidence, (int, float))
                or not math.isfinite(self.confidence)
                or self.confidence < 0
                or self.confidence > 1
            ):
                raise ValueError(
                    "confidence must be a finite number between 0 and 1."
                )
            object.__setattr__(
                self,
                "confidence",
                float(self.confidence),
            )


@dataclass(frozen=True)
class NormalizationResult:
    normalization_status: NormalizationStatus
    findings: tuple[NormalizedFinding, ...] = ()
    error: str | None = None

    def __post_init__(self):
        object.__setattr__(
            self,
            "normalization_status",
            NormalizationStatus(self.normalization_status),
        )
        object.__setattr__(self, "findings", tuple(self.findings))
        if not all(
            isinstance(finding, NormalizedFinding)
            for finding in self.findings
        ):
            raise ValueError(
                "findings must contain only NormalizedFinding values."
            )
        _optional_string(self.error, "error")
        status = self.normalization_status
        if status == NormalizationStatus.NORMALIZED:
            if not self.findings:
                raise ValueError(
                    "NORMALIZED result must contain findings."
                )
            if self.error is not None:
                raise ValueError(
                    "NORMALIZED result cannot contain an error."
                )
        elif status == NormalizationStatus.PARTIAL:
            if not self.findings:
                raise ValueError(
                    "PARTIAL result must contain findings."
                )
        elif status == NormalizationStatus.EMPTY:
            if self.findings:
                raise ValueError(
                    "EMPTY result cannot contain findings."
                )
            if self.error is not None:
                raise ValueError(
                    "EMPTY result cannot contain an error."
                )
        elif status == NormalizationStatus.FAILED:
            if self.findings:
                raise ValueError(
                    "FAILED result cannot contain findings."
                )
            _non_empty_string(self.error, "error")
