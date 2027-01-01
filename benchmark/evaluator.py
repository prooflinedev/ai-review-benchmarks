"""Historical evaluation and scoring for normalized findings."""

import json
import time

from .matching import MatchingEngine


def _now():
    return int(time.time())


def _precision(tp, fp):
    denominator = tp + fp
    return tp / denominator if denominator else None


def _recall(tp, fn, expected_count):
    if expected_count == 0:
        return None
    denominator = tp + fn
    return tp / denominator if denominator else 0.0


def _f1(precision, recall):
    if precision is None or recall is None:
        return None
    denominator = precision + recall
    return 2 * precision * recall / denominator if denominator else 0.0


class Evaluator:
    def __init__(self, repository, matching_engine=None):
        self.repository = repository
        self.matching_engine = matching_engine or MatchingEngine()

    def evaluate(
        self,
        experiment_id,
        execution_id,
        case_snapshot_id,
        ground_truth_case_version_id,
        normalizer_version,
        raw_review_id,
        matcher_version=None,
        now=None,
    ):
        now = _now() if now is None else now
        matcher_version = (
            matcher_version or self.matching_engine.matcher_version
        )
        if matcher_version != self.matching_engine.matcher_version:
            raise ValueError(
                "matcher_version does not match the matching engine."
            )
        execution = self.repository.get_execution(execution_id)
        snapshot = self.repository.get_case_snapshot(case_snapshot_id)
        gt_version = self.repository.get_ground_truth_case_version(
            ground_truth_case_version_id
        )
        if execution is None:
            raise ValueError(f"Execution {execution_id} does not exist.")
        if snapshot is None:
            raise ValueError(
                f"Case snapshot {case_snapshot_id} does not exist."
            )
        if gt_version is None:
            raise ValueError(
                "Ground-truth case version does not exist."
            )
        if execution.experiment_id != experiment_id:
            raise ValueError("Execution does not belong to experiment.")
        if execution.case_snapshot_id != case_snapshot_id:
            raise ValueError("Execution does not use case snapshot.")
        if snapshot.experiment_id != experiment_id:
            raise ValueError("Case snapshot does not belong to experiment.")
        if snapshot.case_id != gt_version.case_id:
            raise ValueError("Case snapshot does not match ground truth.")
        if snapshot.content_hash != gt_version.case_content_hash:
            raise ValueError(
                "Case snapshot content hash does not match ground truth."
            )
        raw_review = self.repository.get_raw_review(raw_review_id)
        if raw_review is None:
            raise ValueError(
                f"Raw review {raw_review_id} does not exist."
            )
        raw_review_attempt = self.repository.get_review_attempt(
            raw_review.attempt_id
        )
        if (
            raw_review_attempt is None
            or raw_review_attempt.execution_id != execution_id
        ):
            raise ValueError(
                "Raw review does not belong to the specified execution."
            )
        normalization_result = self.repository.get_normalization_result(
            execution_id,
            raw_review_id,
            normalizer_version,
        )
        if normalization_result is None:
            raise ValueError(
                "Normalization result does not exist for the selected "
                "raw review and normalizer version."
            )
        normalized = self.repository.list_normalized_findings_for_raw_review(
            execution_id,
            raw_review_id,
            normalizer_version,
        )
        normalization_status = normalization_result.normalization_status
        normalization_error = normalization_result.error
        run_status = (
            "FAILED" if normalization_status == "FAILED"
            else "PARTIAL" if normalization_status == "PARTIAL"
            else "COMPLETED"
        )
        if normalization_status == "FAILED":
            result_json = json.dumps(
                {
                    "status": "FAILED",
                    "normalization_error": normalization_error,
                },
                sort_keys=True,
            )
            with self.repository.transaction():
                run_id = self.repository.create_evaluation_run(
                    experiment_id,
                    execution_id,
                    case_snapshot_id,
                    ground_truth_case_version_id,
                    normalizer_version,
                    matcher_version,
                    run_status,
                    raw_review_id,
                    normalization_result.id,
                    "EXACT",
                    created_at=now,
                )
                if run_id is None:
                    raise ValueError("Evaluation run already exists.")
                self.repository.save_evaluation_result(
                    run_id,
                    0,
                    0,
                    0,
                    None,
                    None,
                    None,
                    None,
                    None,
                    self.matching_engine.duplicate_count(normalized),
                    "FAILED",
                    normalization_error,
                    result_json,
                    created_at=now,
                )
            return self.repository.get_evaluation_result(run_id)
        ground_truth = self.repository.list_ground_truth_findings(
            ground_truth_case_version_id
        )
        matching_result = self.matching_engine.match_all_with_duplicates(
            normalized, ground_truth
        )
        candidates = matching_result.candidates
        assignments = matching_result.assignments
        duplicate_count = matching_result.duplicate_count
        tp = sum(
            1 for assignment in assignments
            if assignment.assignment_type == "TRUE_POSITIVE"
        )
        fp = sum(
            1 for assignment in assignments
            if assignment.assignment_type == "FALSE_POSITIVE"
        )
        fn = sum(
            1 for assignment in assignments
            if assignment.assignment_type == "FALSE_NEGATIVE"
        )
        precision = _precision(tp, fp)
        recall = _recall(tp, fn, gt_version.expected_finding_count)
        f1 = _f1(precision, recall)
        severity_agreement = None
        category_agreement = None
        if tp:
            normalized_by_id = {item.id: item for item in normalized}
            gt_by_id = {item.id: item for item in ground_truth}
            severity_matches = 0
            category_matches = 0
            for assignment in assignments:
                if assignment.assignment_type != "TRUE_POSITIVE":
                    continue
                provider = normalized_by_id[
                    assignment.normalized_finding_id
                ]
                expected = gt_by_id[assignment.ground_truth_finding_id]
                severity_matches += provider.severity == expected.severity
                category_matches += provider.category == expected.category
            severity_agreement = severity_matches / tp
            category_agreement = category_matches / tp
        result_json = json.dumps(
            {
                "status": normalization_status,
                "true_positives": tp,
                "false_positives": fp,
                "false_negatives": fn,
                "precision": precision,
                "recall": recall,
                "f1_score": f1,
                "severity_agreement": severity_agreement,
                "category_agreement": category_agreement,
                "duplicate_finding_count": duplicate_count,
                "rejected_candidates": [
                    {
                        "normalized_finding_id": item.normalized_finding_id,
                        "ground_truth_finding_id": item.ground_truth_finding_id,
                        "reason": item.reason,
                        "evidence": item.evidence,
                    }
                    for item in matching_result.rejected_candidates
                ],
            },
            sort_keys=True,
        )
        with self.repository.transaction():
            run_id = self.repository.create_evaluation_run(
                experiment_id,
                execution_id,
                case_snapshot_id,
                ground_truth_case_version_id,
                normalizer_version,
                matcher_version,
                run_status,
                raw_review_id,
                normalization_result.id,
                "EXACT",
                created_at=now,
            )
            if run_id is None:
                raise ValueError("Evaluation run already exists.")
            for candidate in candidates:
                self.repository.save_finding_match(
                    candidate.normalized_finding_id,
                    candidate.ground_truth_finding_id,
                    matcher_version,
                    candidate.match_type,
                    candidate.match_status,
                    candidate.confidence,
                    candidate.rationale,
                    json.dumps(candidate.evidence, sort_keys=True),
                    created_at=now,
                )
            for assignment in assignments:
                self.repository.save_evaluation_assignment(
                    run_id,
                    assignment.normalized_finding_id,
                    assignment.ground_truth_finding_id,
                    assignment.assignment_type,
                    created_at=now,
                )
            self.repository.save_evaluation_result(
                run_id,
                tp,
                fp,
                fn,
                precision,
                recall,
                f1,
                severity_agreement,
                category_agreement,
                duplicate_count,
                normalization_status,
                normalization_error
                if normalization_status == "PARTIAL"
                else None,
                result_json,
                created_at=now,
            )
        return self.repository.get_evaluation_result(run_id)
