CREATE TRIGGER normalization_results_raw_review_execution_valid_update
BEFORE UPDATE OF execution_id, raw_review_id ON normalization_results
FOR EACH ROW
BEGIN
    SELECT CASE
        WHEN NOT EXISTS (
            SELECT 1
            FROM raw_reviews raw
            JOIN review_attempts attempt ON attempt.id = raw.attempt_id
            WHERE raw.id = NEW.raw_review_id
              AND attempt.execution_id = NEW.execution_id
        )
        THEN RAISE(ABORT, 'raw review does not belong to execution')
    END;
END;

CREATE TRIGGER normalized_findings_raw_review_execution_valid_update
BEFORE UPDATE OF execution_id, raw_review_id ON normalized_findings
FOR EACH ROW
BEGIN
    SELECT CASE
        WHEN NOT EXISTS (
            SELECT 1
            FROM raw_reviews raw
            JOIN review_attempts attempt ON attempt.id = raw.attempt_id
            WHERE raw.id = NEW.raw_review_id
              AND attempt.execution_id = NEW.execution_id
        )
        THEN RAISE(ABORT, 'raw review does not belong to execution')
    END;
END;

CREATE TRIGGER evaluation_run_execution_snapshot_valid_update
BEFORE UPDATE OF experiment_id, execution_id, case_snapshot_id,
    ground_truth_case_version_id ON evaluation_runs
FOR EACH ROW
BEGIN
    SELECT CASE
        WHEN NOT EXISTS (
            SELECT 1
            FROM executions execution
            JOIN case_snapshots snapshot
              ON snapshot.id = NEW.case_snapshot_id
             AND snapshot.experiment_id = execution.experiment_id
            JOIN ground_truth_case_versions gt
              ON gt.id = NEW.ground_truth_case_version_id
            WHERE execution.id = NEW.execution_id
              AND execution.experiment_id = NEW.experiment_id
              AND execution.case_snapshot_id = NEW.case_snapshot_id
              AND snapshot.case_id = gt.case_id
              AND snapshot.content_hash = gt.case_content_hash
        )
        THEN RAISE(ABORT, 'evaluation run references inconsistent execution/snapshot/ground truth')
    END;
END;

CREATE TRIGGER ground_truth_finding_count_valid
BEFORE INSERT ON ground_truth_findings
FOR EACH ROW
BEGIN
    SELECT CASE
        WHEN (
            SELECT COUNT(*)
            FROM ground_truth_findings
            WHERE case_version_id = NEW.case_version_id
        ) + 1 > (
            SELECT expected_finding_count
            FROM ground_truth_case_versions
            WHERE id = NEW.case_version_id
        )
        THEN RAISE(ABORT, 'ground truth finding count exceeds expected finding count')
    END;
END;
