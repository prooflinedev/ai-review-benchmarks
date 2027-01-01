"""Provider-independent JSON normalization for reviewer findings."""

import json
import math
from dataclasses import dataclass

from .findings import (
    FindingCategory,
    NormalizationResult,
    NormalizationStatus,
    NormalizedFinding,
    Severity,
)


NORMALIZER_VERSION = "1.0.0"


SEVERITY_MAP = {
    "CRITICAL": Severity.CRITICAL,
    "BLOCKER": Severity.CRITICAL,
    "P0": Severity.CRITICAL,
    "HIGH": Severity.HIGH,
    "IMPORTANT": Severity.HIGH,
    "P1": Severity.HIGH,
    "MEDIUM": Severity.MEDIUM,
    "MODERATE": Severity.MEDIUM,
    "WARNING": Severity.MEDIUM,
    "P2": Severity.MEDIUM,
    "LOW": Severity.LOW,
    "MINOR": Severity.LOW,
    "NIT": Severity.LOW,
    "P3": Severity.LOW,
    "INFO": Severity.INFO,
    "INFORMATIONAL": Severity.INFO,
}


CATEGORY_MAP = {
    "FUNCTIONAL": FindingCategory.FUNCTIONAL,
    "BUG": FindingCategory.FUNCTIONAL,
    "BEHAVIOR": FindingCategory.FUNCTIONAL,
    "SECURITY": FindingCategory.SECURITY,
    "VULNERABILITY": FindingCategory.SECURITY,
    "PERFORMANCE": FindingCategory.PERFORMANCE,
    "EFFICIENCY": FindingCategory.PERFORMANCE,
    "RELIABILITY": FindingCategory.RELIABILITY,
    "RESILIENCE": FindingCategory.RELIABILITY,
    "AVAILABILITY": FindingCategory.RELIABILITY,
    "COMPATIBILITY": FindingCategory.COMPATIBILITY,
    "BACKWARD_COMPATIBILITY": FindingCategory.COMPATIBILITY,
    "MAINTAINABILITY": FindingCategory.MAINTAINABILITY,
    "STYLE": FindingCategory.MAINTAINABILITY,
    "READABILITY": FindingCategory.MAINTAINABILITY,
}


def _failed(error):
    return NormalizationResult(NormalizationStatus.FAILED, error=error)


def _supported_format(response_format):
    if not isinstance(response_format, str):
        return False
    normalized = response_format.strip().lower()
    return normalized in {
        "json",
        "application/json",
        "application/json; charset=utf-8",
    }


def _find_findings_array_start(text):
    decoder = json.JSONDecoder()
    try:
        value, top_end = decoder.raw_decode(text.lstrip())
    except json.JSONDecodeError:
        return None
    if not isinstance(value, dict):
        return None
    stripped = text.lstrip()
    leading = len(text) - len(stripped)
    index = leading + 1
    depth = 1
    in_string = False
    escaped = False
    while index < leading + top_end:
        character = text[index]
        if in_string:
            if escaped:
                escaped = False
            elif character == "\\":
                escaped = True
            elif character == '"':
                in_string = False
            index += 1
            continue
        if character == '"':
            try:
                key, key_end = decoder.raw_decode(text[index:])
            except json.JSONDecodeError:
                index += 1
                continue
            if depth == 1 and key == "findings":
                cursor = index + key_end
                while cursor < len(text) and text[cursor].isspace():
                    cursor += 1
                if cursor < len(text) and text[cursor] == ":":
                    cursor += 1
                    while cursor < len(text) and text[cursor].isspace():
                        cursor += 1
                    if cursor < len(text) and text[cursor] == "[":
                        return cursor
            index += key_end
            continue
        if character == "{":
            depth += 1
        elif character == "}":
            depth -= 1
        index += 1
    return None


def _array_elements(text, array_start):
    decoder = json.JSONDecoder()
    elements = []
    index = array_start + 1
    length = len(text)
    while index < length:
        while index < length and text[index].isspace():
            index += 1
        if index >= length:
            return None
        if text[index] == "]":
            return elements
        start = index
        try:
            _, element_end = decoder.raw_decode(text[start:])
        except json.JSONDecodeError:
            return None
        elements.append(text[start:start + element_end])
        index = start + element_end
        while index < length and text[index].isspace():
            index += 1
        if index >= length:
            return None
        if text[index] == ",":
            index += 1
            continue
        if text[index] == "]":
            return elements
        return None
    return None


def _original_json(value):
    return json.dumps(
        value,
        ensure_ascii=False,
        separators=(",", ":"),
    )


def _map_severity(value):
    original = None
    if isinstance(value, str):
        original = value
        key = value.strip().upper()
    elif value is not None:
        original = str(value)
        key = original.strip().upper()
    else:
        key = ""
    return SEVERITY_MAP.get(key, Severity.UNKNOWN), original


def _map_category(value):
    original = None
    if isinstance(value, str):
        original = value
        key = value.strip().upper().replace(" ", "_")
    elif value is not None:
        original = str(value)
        key = original.strip().upper().replace(" ", "_")
    else:
        key = ""
    return CATEGORY_MAP.get(key, FindingCategory.UNKNOWN), original


def _optional_string(value):
    if isinstance(value, str):
        return value
    return None


def _optional_id(value):
    if isinstance(value, (str, int)) and not isinstance(value, bool):
        return str(value)
    return None


def _line_range(value):
    start = value.get("start_line")
    end = value.get("end_line")
    if start is None and end is None:
        return None, None, None
    if (
        isinstance(start, bool)
        or not isinstance(start, int)
        or start <= 0
        or isinstance(end, bool)
        or not isinstance(end, int)
        or end <= 0
        or end < start
    ):
        return None, None, "invalid line range"
    return start, end, None


def _confidence(value):
    if value is None:
        return None, None
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
        or value < 0
        or value > 1
    ):
        return None, "invalid confidence"
    return float(value), None


@dataclass(frozen=True)
class FindingNormalizer:
    normalizer_version: str = NORMALIZER_VERSION

    def normalize(
        self,
        raw_response,
        response_format,
        provider_execution_id,
        raw_review_id,
    ):
        if not isinstance(raw_response, str):
            return _failed("raw_response must be text.")
        if not _supported_format(response_format):
            return _failed(
                f"Unsupported response format: {response_format!r}"
            )
        try:
            parsed = json.loads(raw_response)
        except json.JSONDecodeError as error:
            return _failed(f"Invalid JSON: {error.msg}")
        if not isinstance(parsed, dict):
            return _failed("Top-level JSON value must be an object.")
        if "findings" not in parsed:
            return _failed("Missing findings field.")
        findings = parsed["findings"]
        if not isinstance(findings, list):
            return _failed("findings field must be an array.")
        if not findings:
            return NormalizationResult(NormalizationStatus.EMPTY)
        array_start = _find_findings_array_start(raw_response)
        if array_start is None:
            return _failed("Could not locate findings array.")
        exact_elements = _array_elements(raw_response, array_start)
        if exact_elements is None or len(exact_elements) != len(findings):
            return _failed("Could not preserve original finding JSON.")

        normalized = []
        invalid = []
        warnings = []
        for index, (value, original_json) in enumerate(
            zip(findings, exact_elements)
        ):
            if not isinstance(value, dict):
                invalid.append(
                    f"finding {index} is not an object"
                )
                continue
            title = value.get("title")
            description = value.get("description")
            if not isinstance(title, str) or not title.strip():
                invalid.append(
                    f"finding {index} has invalid title"
                )
                continue
            if not isinstance(description, str) or not description.strip():
                invalid.append(
                    f"finding {index} has invalid description"
                )
                continue
            severity, original_severity = _map_severity(
                value.get("severity")
            )
            category, original_category = _map_category(
                value.get("category")
            )
            start_line, end_line, line_error = _line_range(value)
            confidence, confidence_error = _confidence(
                value.get("confidence")
            )
            finding_warnings = []
            if line_error:
                finding_warnings.append(line_error)
            if confidence_error:
                finding_warnings.append(confidence_error)
            file_path = _optional_string(value.get("file_path"))
            if value.get("file_path") is not None and file_path is None:
                finding_warnings.append("invalid file_path")
            evidence = _optional_string(value.get("evidence"))
            if value.get("evidence") is not None and evidence is None:
                finding_warnings.append("invalid evidence")
            suggested_fix = _optional_string(value.get("suggested_fix"))
            if (
                value.get("suggested_fix") is not None
                and suggested_fix is None
            ):
                finding_warnings.append("invalid suggested_fix")
            coordinate = _optional_string(
                value.get("line_coordinate_system")
            )
            if (
                value.get("line_coordinate_system") is not None
                and coordinate is None
            ):
                finding_warnings.append(
                    "invalid line_coordinate_system"
                )
            provider_id = _optional_id(
                value.get("provider_finding_id")
                or value.get("finding_id")
                or value.get("id")
            )
            if (
                value.get("provider_finding_id")
                or value.get("finding_id")
                or value.get("id")
            ) and provider_id is None:
                finding_warnings.append("invalid provider_finding_id")
            status = NormalizationStatus.NORMALIZED
            if finding_warnings:
                status = NormalizationStatus.PARTIAL
                warnings.append(
                    f"finding {index}: {', '.join(finding_warnings)}"
                )
            normalized.append(
                NormalizedFinding(
                    provider_execution_id=provider_execution_id,
                    raw_review_id=raw_review_id,
                    normalizer_version=self.normalizer_version,
                    provider_finding_ref=f"/findings/{index}",
                    original_finding_json=original_json,
                    normalization_status=status,
                    title=title,
                    description=description,
                    severity=severity,
                    category=category,
                    original_severity=original_severity,
                    original_category=original_category,
                    file_path=file_path,
                    start_line=start_line,
                    end_line=end_line,
                    line_coordinate_system=coordinate,
                    evidence=evidence,
                    suggested_fix=suggested_fix,
                    confidence=confidence,
                    provider_finding_id=provider_id,
                    normalization_error=(
                        ", ".join(finding_warnings)
                        if finding_warnings
                        else None
                    ),
                )
            )
        if not normalized:
            return _failed(
                "All findings invalid: " + "; ".join(invalid)
            )
        if invalid:
            warnings.extend(invalid)
        if warnings:
            return NormalizationResult(
                NormalizationStatus.PARTIAL,
                findings=tuple(normalized),
                error="; ".join(warnings),
            )
        return NormalizationResult(
            NormalizationStatus.NORMALIZED,
            findings=tuple(normalized),
        )


def normalize_raw_response(
    raw_response,
    response_format,
    provider_execution_id,
    raw_review_id,
    normalizer_version=NORMALIZER_VERSION,
):
    normalizer = FindingNormalizer(normalizer_version)
    return normalizer.normalize(
        raw_response,
        response_format,
        provider_execution_id,
        raw_review_id,
    )
