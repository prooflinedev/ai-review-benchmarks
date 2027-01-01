"""Deterministic explainable baseline finding matcher."""

import re
from dataclasses import dataclass
from fractions import Fraction


MATCHER_VERSION = "2.0.0"
LINE_CONFLICT_DISTANCE = 25
SEMANTIC_DUPLICATE_THRESHOLD = 0.80


SYNONYMS = {
    "cursor": {"cursor", "pagination", "pager"},
    "timestamp": {"timestamp", "scheduled_at", "time"},
    "skip": {"skip", "miss", "exclude", "omit"},
    "tied": {"tied", "duplicate", "same"},
    "csv": {"csv", "comma", "quote", "escape"},
    "batch": {"batch", "queue", "delivery"},
    "tail": {"tail", "remainder", "incomplete"},
    "column": {"column", "field"},
    "worker": {"worker", "consumer"},
    "queue": {"queue", "dispatch"},
    "limit": {"limit", "maximum", "capacity"},
}


def _tokens(text):
    words = set(re.findall(r"[a-z0-9]+", (text or "").lower()))
    expanded = set(words)
    for word in words:
        for key, values in SYNONYMS.items():
            if word == key or word in values:
                expanded.add(key)
                expanded.update(values)
    return expanded


def _similarity(left, right):
    left_tokens = _tokens(left)
    right_tokens = _tokens(right)
    if not left_tokens or not right_tokens:
        return 0.0
    return len(left_tokens & right_tokens) / len(left_tokens | right_tokens)


def _path(value):
    if not value:
        return ""
    normalized = value.replace("\\", "/").lower()
    while normalized.startswith("./"):
        normalized = normalized[2:]
    return normalized


def _line_overlap(start_a, end_a, start_b, end_b):
    if None in (start_a, end_a, start_b, end_b):
        return 0.0
    overlap = max(
        0,
        min(end_a, end_b) - max(start_a, start_b) + 1,
    )
    union = max(end_a, end_b) - min(start_a, start_b) + 1
    return overlap / union


def _line_proximity(start_a, end_a, start_b, end_b):
    if None in (start_a, end_a, start_b, end_b):
        return 0.0
    distance = max(
        0,
        max(start_a, start_b) - min(end_a, end_b),
    )
    return max(0.0, 1.0 - distance / 25.0)


def _line_distance(start_a, end_a, start_b, end_b):
    if None in (start_a, end_a, start_b, end_b):
        return None
    return max(
        0,
        max(start_a, start_b) - min(end_a, end_b),
    )


def _location_conflict(left, right):
    left_path = _path(left.file_path)
    right_path = _path(right.file_path)
    path_conflict = bool(left_path and right_path and left_path != right_path)
    line_distance = _line_distance(
        left.start_line,
        left.end_line,
        right.start_line,
        right.end_line,
    )
    line_overlap = _line_overlap(
        left.start_line,
        left.end_line,
        right.start_line,
        right.end_line,
    )
    line_conflict = (
        line_distance is not None
        and line_overlap == 0.0
        and line_distance > LINE_CONFLICT_DISTANCE
    )
    return path_conflict, line_conflict


def _location_compatible(left, right):
    path_conflict, line_conflict = _location_conflict(left, right)
    return not path_conflict and not line_conflict


def _complete_link_clusters(items, relation):
    """Build deterministic complete-link clusters."""
    clusters = [
        {item.id}
        for item in sorted(items, key=lambda item: item.id)
    ]
    by_id = {item.id: item for item in items}
    while True:
        merge = None
        for left_index, left in enumerate(clusters):
            for right_index in range(left_index + 1, len(clusters)):
                right = clusters[right_index]
                if all(
                    relation(by_id[left_id], by_id[right_id])
                    for left_id in left
                    for right_id in right
                ):
                    candidate = (
                        min(left),
                        min(right),
                        max(left),
                        max(right),
                    )
                    if merge is None or candidate < merge[0]:
                        merge = (candidate, left_index, right_index)
        if merge is None:
            break
        _, left_index, right_index = merge
        clusters[left_index] = clusters[left_index] | clusters[right_index]
        del clusters[right_index]
    return [
        tuple(sorted(cluster))
        for cluster in sorted(clusters, key=lambda cluster: min(cluster))
    ]


def _semantic_similarity(left, right):
    return max(
        _similarity(left.title, right.title),
        _similarity(left.description, right.description),
        _similarity(
            getattr(left, "evidence", None),
            getattr(right, "evidence", None),
        ),
    )


def _exact_fingerprint(finding):
    return (
        finding.title.strip().lower(),
        finding.description.strip().lower(),
        _path(finding.file_path),
        finding.start_line,
        finding.end_line,
        str(finding.severity),
        str(finding.category),
        (getattr(finding, "evidence", None) or "").strip().lower(),
    )


def _representative_quality(finding):
    range_present = (
        finding.start_line is not None
        and finding.end_line is not None
    )
    evidence_quality = (
        1 if _path(finding.file_path) else 0,
        1 if range_present else 0,
        1 if getattr(finding, "evidence", None) else 0,
        1 if getattr(finding, "confidence", None) is not None else 0,
        1 if finding.title.strip() and finding.description.strip() else 0,
    )
    confidence = (
        getattr(finding, "confidence", None)
        if getattr(finding, "confidence", None) is not None
        else 0.0
    )
    return evidence_quality, confidence


def _candidate_quality(candidate):
    if isinstance(candidate, MatchCandidate):
        return candidate.confidence
    return -1.0


@dataclass(frozen=True)
class MatchCandidate:
    normalized_finding_id: int
    ground_truth_finding_id: int
    match_type: str
    match_status: str
    confidence: float
    rationale: str
    evidence: dict


@dataclass(frozen=True)
class RejectedCandidate:
    normalized_finding_id: int
    ground_truth_finding_id: int
    reason: str
    evidence: dict


@dataclass(frozen=True)
class Assignment:
    normalized_finding_id: int | None
    ground_truth_finding_id: int | None
    assignment_type: str


@dataclass(frozen=True)
class DuplicateCluster:
    representative_id: int
    member_ids: tuple[int, ...]
    duplicate_count: int


@dataclass(frozen=True)
class MatchingResult:
    candidates: tuple[MatchCandidate, ...]
    rejected_candidates: tuple[RejectedCandidate, ...]
    assignments: tuple[Assignment, ...]
    duplicate_clusters: tuple[DuplicateCluster, ...]
    duplicate_count: int
    representative_ids: tuple[int, ...]


class _UnionFind:
    def __init__(self, values):
        self.parent = {value: value for value in values}

    def find(self, value):
        parent = self.parent[value]
        if parent != value:
            self.parent[value] = self.find(parent)
        return self.parent[value]

    def union(self, left, right):
        left_root = self.find(left)
        right_root = self.find(right)
        if left_root == right_root:
            return
        if left_root < right_root:
            self.parent[right_root] = left_root
        else:
            self.parent[left_root] = right_root


def _hungarian_min_cost(cost):
    """Minimum-cost assignment for rows <= columns using integer costs."""
    row_count = len(cost)
    if row_count == 0:
        return []
    column_count = len(cost[0])
    if row_count > column_count:
        raise ValueError("Hungarian rows cannot exceed columns.")
    infinity = 10**30
    u = [0] * (row_count + 1)
    v = [0] * (column_count + 1)
    p = [0] * (column_count + 1)
    way = [0] * (column_count + 1)
    for row in range(1, row_count + 1):
        p[0] = row
        column0 = 0
        min_values = [infinity] * (column_count + 1)
        used = [False] * (column_count + 1)
        while True:
            used[column0] = True
            row0 = p[column0]
            delta = infinity
            column1 = 0
            for column in range(1, column_count + 1):
                if used[column]:
                    continue
                current = (
                    cost[row0 - 1][column - 1]
                    - u[row0]
                    - v[column]
                )
                if current < min_values[column]:
                    min_values[column] = current
                    way[column] = column0
                if min_values[column] < delta:
                    delta = min_values[column]
                    column1 = column
            for column in range(column_count + 1):
                if used[column]:
                    u[p[column]] += delta
                    v[column] -= delta
                else:
                    min_values[column] -= delta
            column0 = column1
            if p[column0] == 0:
                break
        while True:
            column1 = way[column0]
            p[column0] = p[column1]
            column0 = column1
            if column0 == 0:
                break
    assignment = [-1] * row_count
    for column in range(1, column_count + 1):
        if p[column] != 0:
            assignment[p[column] - 1] = column - 1
    return assignment


class MatchingEngine:
    def __init__(self, matcher_version=MATCHER_VERSION):
        self.matcher_version = matcher_version

    def _candidate(self, normalized, ground_truth):
        description_similarity = _similarity(
            normalized.description,
            ground_truth.description,
        )
        title_similarity = _similarity(
            normalized.title,
            ground_truth.title,
        )
        evidence_similarity = _similarity(
            getattr(normalized, "evidence", None),
            getattr(ground_truth, "evidence", None),
        )
        semantic = max(
            description_similarity,
            title_similarity,
            evidence_similarity,
        )
        normalized_path = _path(normalized.file_path)
        ground_truth_path = _path(ground_truth.file_path)
        path_match = (
            bool(normalized_path)
            and normalized_path == ground_truth_path
        )
        path_conflict = bool(
            normalized_path
            and ground_truth_path
            and normalized_path != ground_truth_path
        )
        path_missing = not normalized_path or not ground_truth_path
        line_overlap = _line_overlap(
            normalized.start_line,
            normalized.end_line,
            ground_truth.start_line,
            ground_truth.end_line,
        )
        line_proximity = _line_proximity(
            normalized.start_line,
            normalized.end_line,
            ground_truth.start_line,
            ground_truth.end_line,
        )
        line_distance = _line_distance(
            normalized.start_line,
            normalized.end_line,
            ground_truth.start_line,
            ground_truth.end_line,
        )
        line_conflict = (
            line_distance is not None
            and line_overlap == 0.0
            and line_distance > LINE_CONFLICT_DISTANCE
        )
        line_missing = (
            normalized.start_line is None
            or normalized.end_line is None
            or ground_truth.start_line is None
            or ground_truth.end_line is None
        )
        category_match = normalized.category == ground_truth.category
        severity_match = normalized.severity == ground_truth.severity
        score = (
            semantic * 0.40
            + evidence_similarity * 0.10
            + (0.20 if path_match else 0.0)
            + line_overlap * 0.10
            + line_proximity * 0.05
            + (0.10 if category_match else 0.0)
            + (0.05 if severity_match else 0.0)
        )
        evidence = {
            "semantic_similarity": semantic,
            "description_similarity": description_similarity,
            "title_similarity": title_similarity,
            "evidence_similarity": evidence_similarity,
            "path_match": path_match,
            "path_conflict": path_conflict,
            "path_missing": path_missing,
            "line_overlap": line_overlap,
            "line_proximity": line_proximity,
            "line_distance": line_distance,
            "line_conflict": line_conflict,
            "line_missing": line_missing,
            "category_match": category_match,
            "severity_match": severity_match,
            "score": score,
        }
        if path_conflict:
            return RejectedCandidate(
                normalized.id,
                ground_truth.id,
                "file_path_conflict",
                evidence,
            )
        if line_conflict:
            return RejectedCandidate(
                normalized.id,
                ground_truth.id,
                "line_range_conflict",
                evidence,
            )
        exact = (
            path_match
            and line_overlap > 0
            and semantic >= 0.35
            and category_match
            and severity_match
        )
        semantic_match = (
            semantic >= 0.55
            or (
                path_match
                and line_overlap > 0
                and category_match
            )
        )
        if exact:
            match_type = "EXACT"
            status = "MATCHED"
        elif semantic_match:
            match_type = "SEMANTIC"
            status = "MATCHED"
        elif score >= 0.25:
            match_type = "PARTIAL"
            status = "PARTIAL"
        else:
            return RejectedCandidate(
                normalized.id,
                ground_truth.id,
                "insufficient_similarity",
                evidence,
            )
        rationale = (
            f"semantic={semantic:.3f}, path_match={path_match}, "
            f"path_conflict={path_conflict}, "
            f"line_overlap={line_overlap:.3f}, "
            f"line_conflict={line_conflict}, "
            f"category_match={category_match}, "
            f"severity_match={severity_match}"
        )
        return MatchCandidate(
            normalized.id,
            ground_truth.id,
            match_type,
            status,
            score,
            rationale,
            evidence,
        )

    def detect_duplicates(self, normalized_findings):
        findings = sorted(
            normalized_findings,
            key=lambda finding: finding.id,
        )
        union_find = _UnionFind([finding.id for finding in findings])
        by_id = {finding.id: finding for finding in findings}
        exact = {}
        for finding in findings:
            fingerprint = _exact_fingerprint(finding)
            exact.setdefault(("fingerprint", fingerprint), []).append(
                finding.id
            )
        for ids in exact.values():
            for finding_id in ids[1:]:
                union_find.union(ids[0], finding_id)
        provider_groups = {}
        for finding in findings:
            provider_id = getattr(finding, "provider_finding_id", None)
            if provider_id:
                provider_groups.setdefault(provider_id, []).append(finding)
        for members in provider_groups.values():
            for cluster in _complete_link_clusters(
                members,
                lambda left, right: (
                    left.category == right.category
                    and _location_compatible(left, right)
                ),
            ):
                for finding_id in cluster[1:]:
                    union_find.union(cluster[0], finding_id)
        for cluster in _complete_link_clusters(
            findings,
            lambda left, right: (
                left.category == right.category
                and _location_compatible(left, right)
                and _semantic_similarity(left, right)
                >= SEMANTIC_DUPLICATE_THRESHOLD
            ),
        ):
            for finding_id in cluster[1:]:
                union_find.union(cluster[0], finding_id)
        groups = {}
        for finding in findings:
            root = union_find.find(finding.id)
            groups.setdefault(root, []).append(finding)
        clusters = []
        for members in groups.values():
            members.sort(key=lambda finding: finding.id)
            if len(members) == 1:
                continue
            representative = min(
                members,
                key=lambda finding: (
                    tuple(-value for value in _representative_quality(finding)[0]),
                    -_representative_quality(finding)[1],
                    finding.id,
                ),
            )
            clusters.append(
                DuplicateCluster(
                    representative.id,
                    tuple(finding.id for finding in members),
                    len(members) - 1,
                )
            )
        clusters.sort(
            key=lambda cluster: (
                cluster.representative_id,
                cluster.member_ids,
            )
        )
        return tuple(clusters), by_id

    def duplicate_count(self, normalized_findings):
        clusters, _ = self.detect_duplicates(normalized_findings)
        return sum(cluster.duplicate_count for cluster in clusters)

    def _optimal_assignment(self, representatives, ground_truth, candidates):
        provider_ids = [finding.id for finding in representatives]
        ground_truth_ids = [finding.id for finding in ground_truth]
        candidate_by_pair = {
            (
                candidate.normalized_finding_id,
                candidate.ground_truth_finding_id,
            ): candidate
            for candidate in candidates
        }
        row_count = len(provider_ids)
        if row_count == 0:
            return {}
        column_count = len(ground_truth_ids) + row_count
        cardinality_scale = Fraction(row_count + 1, 1)
        missing_cost = 10**18
        cost = []
        for provider_id in provider_ids:
            row = []
            for ground_truth_id in ground_truth_ids:
                candidate = candidate_by_pair.get(
                    (provider_id, ground_truth_id)
                )
                if candidate is None:
                    row.append(missing_cost)
                else:
                    quality = Fraction(str(candidate.confidence))
                    row.append(
                        -(cardinality_scale + quality)
                    )
            row.extend([0] * row_count)
            cost.append(row)
        assignment = _hungarian_min_cost(cost)
        result = {}
        for row, column in enumerate(assignment):
            if column < len(ground_truth_ids):
                provider_id = provider_ids[row]
                ground_truth_id = ground_truth_ids[column]
                candidate = candidate_by_pair.get(
                    (provider_id, ground_truth_id)
                )
                if candidate is not None:
                    result[provider_id] = ground_truth_id
        return result

    def match_all_with_duplicates(
        self,
        normalized_findings,
        ground_truth_findings,
    ):
        normalized = sorted(
            normalized_findings,
            key=lambda finding: finding.id,
        )
        ground_truth = sorted(
            ground_truth_findings,
            key=lambda finding: finding.id,
        )
        clusters, by_id = self.detect_duplicates(normalized)
        ground_truth_aware_clusters = []
        for cluster in clusters:
            members = [
                by_id[finding_id]
                for finding_id in cluster.member_ids
            ]
            candidate_qualities = {}
            for member in members:
                qualities = []
                for ground_truth_finding in ground_truth:
                    candidate = self._candidate(
                        member,
                        ground_truth_finding,
                    )
                    qualities.append(_candidate_quality(candidate))
                candidate_qualities[member.id] = max(
                    qualities,
                    default=-1.0,
                )
            representative = min(
                members,
                key=lambda finding: (
                    -candidate_qualities[finding.id],
                    tuple(
                        -value
                        for value in _representative_quality(finding)[0]
                    ),
                    -_representative_quality(finding)[1],
                    finding.id,
                ),
            )
            ground_truth_aware_clusters.append(
                DuplicateCluster(
                    representative.id,
                    cluster.member_ids,
                    cluster.duplicate_count,
                )
            )
        clusters = tuple(
            sorted(
                ground_truth_aware_clusters,
                key=lambda cluster: (
                    cluster.representative_id,
                    cluster.member_ids,
                ),
            )
        )
        representative_ids = set(
            finding.id for finding in normalized
        )
        for cluster in clusters:
            representative_ids.discard(cluster.representative_id)
            for member_id in cluster.member_ids:
                if member_id != cluster.representative_id:
                    representative_ids.discard(member_id)
            representative_ids.add(cluster.representative_id)
        representatives = [
            by_id[finding_id]
            for finding_id in sorted(representative_ids)
        ]
        candidates = []
        rejected = []
        for normalized_finding in representatives:
            for ground_truth_finding in ground_truth:
                candidate = self._candidate(
                    normalized_finding,
                    ground_truth_finding,
                )
                if isinstance(candidate, MatchCandidate):
                    candidates.append(candidate)
                elif isinstance(candidate, RejectedCandidate):
                    rejected.append(candidate)
        optimal = self._optimal_assignment(
            representatives,
            ground_truth,
            candidates,
        )
        assignments = []
        assigned_ground_truth = set()
        for provider_id, ground_truth_id in sorted(optimal.items()):
            assignments.append(
                Assignment(
                    provider_id,
                    ground_truth_id,
                    "TRUE_POSITIVE",
                )
            )
            assigned_ground_truth.add(ground_truth_id)
        assigned_provider = set(optimal)
        for finding in representatives:
            if finding.id not in assigned_provider:
                assignments.append(
                    Assignment(
                        finding.id,
                        None,
                        "FALSE_POSITIVE",
                    )
                )
        for finding in ground_truth:
            if finding.id not in assigned_ground_truth:
                assignments.append(
                    Assignment(
                        None,
                        finding.id,
                        "FALSE_NEGATIVE",
                    )
                )
        assignments.sort(
            key=lambda item: (
                item.assignment_type,
                item.normalized_finding_id or 0,
                item.ground_truth_finding_id or 0,
            )
        )
        candidates.sort(
            key=lambda item: (
                item.normalized_finding_id,
                item.ground_truth_finding_id,
            )
        )
        rejected.sort(
            key=lambda item: (
                item.normalized_finding_id,
                item.ground_truth_finding_id,
                item.reason,
            )
        )
        duplicate_count = sum(
            cluster.duplicate_count for cluster in clusters
        )
        return MatchingResult(
            tuple(candidates),
            tuple(rejected),
            tuple(assignments),
            tuple(clusters),
            duplicate_count,
            tuple(sorted(representative_ids)),
        )

    def match_all(self, normalized_findings, ground_truth_findings):
        result = self.match_all_with_duplicates(
            normalized_findings,
            ground_truth_findings,
        )
        return list(result.candidates), list(result.assignments)
