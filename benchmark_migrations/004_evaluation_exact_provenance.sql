CREATE TABLE evaluation_runs_v4 (
    id INTEGER PRIMARY KEY,
    experiment_id INTEGER NOT NULL REFERENCES experiments(id),
    execution_id INTEGER NOT NULL REFERENCES executions(id),
    case_snapshot_id INTEGER NOT NULL REFERENCES case_snapshots(id),
    ground_truth_case_version_id INTEGER NOT NULL
        REFERENCES ground_truth_case_versions(id),
    normalizer_version TEXT NOT NULL,
    matcher_version TEXT NOT NULL,
    status TEXT NOT NULL CHECK (
        status IN ('COMPLETED', 'PARTIAL', 'FAILED')
    ),
    raw_review_id INTEGER REFERENCES raw_reviews(id),
    normalization_result_id INTEGER
        REFERENCES normalization_results(id),
    provenance_status TEXT NOT NULL CHECK (
        provenance_status IN ('EXACT', 'LEGACY_UNKNOWN')
    ),
    created_at INTEGER NOT NULL CHECK (created_at >= 0)
);

INSERT INTO evaluation_runs_v4 (
    id, experiment_id, execution_id, case_snapshot_id,
    ground_truth_case_version_id, normalizer_version, matcher_version,
    status, raw_review_id, normalization_result_id,
    provenance_status, created_at
)
SELECT
    old.id,
    old.experiment_id,
    old.execution_id,
    old.case_snapshot_id,
    old.ground_truth_case_version_id,
    old.normalizer_version,
    old.matcher_version,
    old.status,
    (
        SELECT MAX(raw.id)
        FROM raw_reviews raw
        JOIN review_attempts attempt ON attempt.id = raw.attempt_id
        WHERE attempt.execution_id = old.execution_id
        HAVING COUNT(*) = 1
    ),
    (
        SELECT MAX(result.id)
        FROM normalization_results result
        WHERE result.execution_id = old.execution_id
          AND result.raw_review_id = (
              SELECT MAX(raw.id)
              FROM raw_reviews raw
              JOIN review_attempts attempt ON attempt.id = raw.attempt_id
              WHERE attempt.execution_id = old.execution_id
              HAVING COUNT(*) = 1
          )
          AND result.normalizer_version = old.normalizer_version
        HAVING COUNT(*) = 1
    ),
    CASE
        WHEN (
            SELECT MAX(raw.id)
            FROM raw_reviews raw
            JOIN review_attempts attempt ON attempt.id = raw.attempt_id
            WHERE attempt.execution_id = old.execution_id
            HAVING COUNT(*) = 1
        ) IS NOT NULL
         AND (
            SELECT MAX(result.id)
            FROM normalization_results result
            WHERE result.execution_id = old.execution_id
              AND result.raw_review_id = (
                  SELECT MAX(raw.id)
                  FROM raw_reviews raw
                  JOIN review_attempts attempt ON attempt.id = raw.attempt_id
                  WHERE attempt.execution_id = old.execution_id
                  HAVING COUNT(*) = 1
              )
              AND result.normalizer_version = old.normalizer_version
            HAVING COUNT(*) = 1
        ) IS NOT NULL
        THEN 'EXACT'
        ELSE 'LEGACY_UNKNOWN'
    END,
    old.created_at
FROM evaluation_runs old;

CREATE TABLE evaluation_run_assignments_v4 (
    id INTEGER PRIMARY KEY,
    evaluation_run_id INTEGER NOT NULL
        REFERENCES evaluation_runs_v4(id),
    normalized_finding_id INTEGER REFERENCES normalized_findings(id),
    ground_truth_finding_id INTEGER REFERENCES ground_truth_findings(id),
    assignment_type TEXT NOT NULL CHECK (
        assignment_type IN ('TRUE_POSITIVE', 'FALSE_POSITIVE', 'FALSE_NEGATIVE')
    ),
    created_at INTEGER NOT NULL CHECK (created_at >= 0),
    UNIQUE (evaluation_run_id, normalized_finding_id),
    UNIQUE (evaluation_run_id, ground_truth_finding_id)
);

INSERT INTO evaluation_run_assignments_v4 (
    id, evaluation_run_id, normalized_finding_id,
    ground_truth_finding_id, assignment_type, created_at
)
SELECT id, evaluation_run_id, normalized_finding_id,
       ground_truth_finding_id, assignment_type, created_at
FROM evaluation_run_assignments;

CREATE TABLE evaluation_results_v4 (
    id INTEGER PRIMARY KEY,
    evaluation_run_id INTEGER NOT NULL UNIQUE
        REFERENCES evaluation_runs_v4(id),
    true_positives INTEGER NOT NULL CHECK (true_positives >= 0),
    false_positives INTEGER NOT NULL CHECK (false_positives >= 0),
    false_negatives INTEGER NOT NULL CHECK (false_negatives >= 0),
    precision REAL,
    recall REAL,
    f1_score REAL,
    severity_agreement REAL,
    category_agreement REAL,
    duplicate_finding_count INTEGER NOT NULL CHECK (
        duplicate_finding_count >= 0
    ),
    normalization_status TEXT NOT NULL CHECK (
        normalization_status IN ('NORMALIZED', 'PARTIAL', 'FAILED', 'EMPTY')
    ),
    normalization_error TEXT,
    result_json TEXT NOT NULL,
    created_at INTEGER NOT NULL CHECK (created_at >= 0)
);

INSERT INTO evaluation_results_v4 (
    id, evaluation_run_id, true_positives, false_positives,
    false_negatives, precision, recall, f1_score,
    severity_agreement, category_agreement,
    duplicate_finding_count, normalization_status,
    normalization_error, result_json, created_at
)
SELECT id, evaluation_run_id, true_positives, false_positives,
       false_negatives, precision, recall, f1_score,
       severity_agreement, category_agreement,
       duplicate_finding_count, normalization_status,
       normalization_error, result_json, created_at
FROM evaluation_results;

DROP TABLE evaluation_run_assignments;
DROP TABLE evaluation_results;
DROP TABLE evaluation_runs;

ALTER TABLE evaluation_runs_v4 RENAME TO evaluation_runs;
ALTER TABLE evaluation_run_assignments_v4
    RENAME TO evaluation_run_assignments;
ALTER TABLE evaluation_results_v4 RENAME TO evaluation_results;

CREATE UNIQUE INDEX evaluation_runs_exact_provenance_unique
    ON evaluation_runs (
        execution_id,
        raw_review_id,
        normalization_result_id,
        ground_truth_case_version_id,
        normalizer_version,
        matcher_version
    )
    WHERE raw_review_id IS NOT NULL
      AND normalization_result_id IS NOT NULL;

CREATE INDEX idx_evaluation_runs_raw_review
    ON evaluation_runs(raw_review_id);
CREATE INDEX idx_evaluation_runs_normalization_result
    ON evaluation_runs(normalization_result_id);
CREATE INDEX idx_evaluation_run_assignments_run
    ON evaluation_run_assignments(evaluation_run_id);

CREATE TRIGGER evaluation_run_provenance_valid_insert
BEFORE INSERT ON evaluation_runs
FOR EACH ROW
BEGIN
    SELECT CASE
        WHEN NEW.provenance_status = 'EXACT'
         AND (
             NEW.raw_review_id IS NULL
             OR NEW.normalization_result_id IS NULL
         )
        THEN RAISE(ABORT, 'exact evaluation provenance requires raw review and normalization result')
    END;
    SELECT CASE
        WHEN NEW.provenance_status = 'LEGACY_UNKNOWN'
         AND (
             NEW.raw_review_id IS NOT NULL
             OR NEW.normalization_result_id IS NOT NULL
         )
        THEN RAISE(ABORT, 'legacy unknown evaluation provenance must not contain provenance ids')
    END;
    SELECT CASE
        WHEN NEW.provenance_status = 'EXACT'
         AND NOT EXISTS (
             SELECT 1
             FROM executions execution
             JOIN case_snapshots snapshot
               ON snapshot.id = NEW.case_snapshot_id
              AND snapshot.experiment_id = execution.experiment_id
             JOIN ground_truth_case_versions gt
               ON gt.id = NEW.ground_truth_case_version_id
             JOIN raw_reviews raw
               ON raw.id = NEW.raw_review_id
             JOIN review_attempts attempt
               ON attempt.id = raw.attempt_id
             JOIN normalization_results result
               ON result.id = NEW.normalization_result_id
             WHERE execution.id = NEW.execution_id
               AND execution.experiment_id = NEW.experiment_id
               AND execution.case_snapshot_id = NEW.case_snapshot_id
               AND snapshot.case_id = gt.case_id
               AND snapshot.content_hash = gt.case_content_hash
               AND attempt.execution_id = NEW.execution_id
               AND result.execution_id = NEW.execution_id
               AND result.raw_review_id = NEW.raw_review_id
               AND result.normalizer_version = NEW.normalizer_version
         )
        THEN RAISE(ABORT, 'evaluation provenance associations are inconsistent')
    END;
END;

CREATE TRIGGER evaluation_run_provenance_valid_update
BEFORE UPDATE ON evaluation_runs
FOR EACH ROW
BEGIN
    SELECT CASE
        WHEN NEW.provenance_status = 'EXACT'
         AND (
             NEW.raw_review_id IS NULL
             OR NEW.normalization_result_id IS NULL
         )
        THEN RAISE(ABORT, 'exact evaluation provenance requires raw review and normalization result')
    END;
    SELECT CASE
        WHEN NEW.provenance_status = 'LEGACY_UNKNOWN'
         AND (
             NEW.raw_review_id IS NOT NULL
             OR NEW.normalization_result_id IS NOT NULL
         )
        THEN RAISE(ABORT, 'legacy unknown evaluation provenance must not contain provenance ids')
    END;
    SELECT CASE
        WHEN NEW.provenance_status = 'EXACT'
         AND NOT EXISTS (
             SELECT 1
             FROM executions execution
             JOIN case_snapshots snapshot
               ON snapshot.id = NEW.case_snapshot_id
              AND snapshot.experiment_id = execution.experiment_id
             JOIN ground_truth_case_versions gt
               ON gt.id = NEW.ground_truth_case_version_id
             JOIN raw_reviews raw
               ON raw.id = NEW.raw_review_id
             JOIN review_attempts attempt
               ON attempt.id = raw.attempt_id
             JOIN normalization_results result
               ON result.id = NEW.normalization_result_id
             WHERE execution.id = NEW.execution_id
               AND execution.experiment_id = NEW.experiment_id
               AND execution.case_snapshot_id = NEW.case_snapshot_id
               AND snapshot.case_id = gt.case_id
               AND snapshot.content_hash = gt.case_content_hash
               AND attempt.execution_id = NEW.execution_id
               AND result.execution_id = NEW.execution_id
               AND result.raw_review_id = NEW.raw_review_id
               AND result.normalizer_version = NEW.normalizer_version
         )
        THEN RAISE(ABORT, 'evaluation provenance associations are inconsistent')
    END;
END;
