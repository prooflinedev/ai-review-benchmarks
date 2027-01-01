CREATE TABLE normalized_findings (
    id INTEGER PRIMARY KEY,
    execution_id INTEGER NOT NULL REFERENCES executions(id),
    raw_review_id INTEGER NOT NULL REFERENCES raw_reviews(id),
    normalizer_version TEXT NOT NULL,
    provider_finding_ref TEXT NOT NULL,
    original_finding_json TEXT NOT NULL CHECK (length(original_finding_json) > 0),
    normalization_status TEXT NOT NULL CHECK (
        normalization_status IN ('NORMALIZED', 'PARTIAL', 'FAILED', 'EMPTY')
    ),
    title TEXT NOT NULL,
    description TEXT NOT NULL,
    severity TEXT NOT NULL CHECK (
        severity IN ('CRITICAL', 'HIGH', 'MEDIUM', 'LOW', 'INFO', 'UNKNOWN')
    ),
    category TEXT NOT NULL CHECK (
        category IN (
            'FUNCTIONAL', 'SECURITY', 'PERFORMANCE', 'RELIABILITY',
            'COMPATIBILITY', 'MAINTAINABILITY', 'UNKNOWN'
        )
    ),
    original_severity TEXT,
    original_category TEXT,
    file_path TEXT,
    start_line INTEGER CHECK (start_line IS NULL OR start_line > 0),
    end_line INTEGER CHECK (end_line IS NULL OR end_line > 0),
    line_coordinate_system TEXT,
    evidence TEXT,
    suggested_fix TEXT,
    confidence REAL CHECK (
        confidence IS NULL OR (confidence >= 0 AND confidence <= 1)
    ),
    provider_finding_id TEXT,
    normalization_error TEXT,
    created_at INTEGER NOT NULL CHECK (created_at >= 0),
    CHECK (
        start_line IS NULL OR end_line IS NULL
        OR end_line >= start_line
    ),
    UNIQUE (raw_review_id, normalizer_version, provider_finding_ref)
);

CREATE TABLE normalization_results (
    id INTEGER PRIMARY KEY,
    execution_id INTEGER NOT NULL REFERENCES executions(id),
    raw_review_id INTEGER NOT NULL REFERENCES raw_reviews(id),
    normalizer_version TEXT NOT NULL,
    normalization_status TEXT NOT NULL CHECK (
        normalization_status IN ('NORMALIZED', 'PARTIAL', 'FAILED', 'EMPTY')
    ),
    error TEXT,
    created_at INTEGER NOT NULL CHECK (created_at >= 0),
    UNIQUE (execution_id, raw_review_id, normalizer_version)
);

CREATE TRIGGER normalization_results_raw_review_execution_valid
BEFORE INSERT ON normalization_results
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

CREATE INDEX idx_normalized_findings_execution
    ON normalized_findings(execution_id);
CREATE INDEX idx_normalized_findings_raw_review
    ON normalized_findings(raw_review_id);

CREATE TRIGGER normalized_findings_raw_review_execution_valid
BEFORE INSERT ON normalized_findings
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

CREATE TABLE ground_truth_case_versions (
    id INTEGER PRIMARY KEY,
    case_id TEXT NOT NULL,
    dataset_version TEXT NOT NULL,
    case_content_hash TEXT NOT NULL,
    source_commit TEXT,
    evidence_reference TEXT,
    expected_finding_count INTEGER NOT NULL CHECK (expected_finding_count >= 0),
    notes TEXT,
    created_at INTEGER NOT NULL CHECK (created_at >= 0),
    UNIQUE (case_id, dataset_version)
);

CREATE TABLE ground_truth_findings (
    id INTEGER PRIMARY KEY,
    case_version_id INTEGER NOT NULL REFERENCES ground_truth_case_versions(id),
    stable_finding_id TEXT NOT NULL,
    title TEXT NOT NULL,
    description TEXT NOT NULL,
    severity TEXT NOT NULL CHECK (
        severity IN ('CRITICAL', 'HIGH', 'MEDIUM', 'LOW', 'INFO', 'UNKNOWN')
    ),
    category TEXT NOT NULL CHECK (
        category IN (
            'FUNCTIONAL', 'SECURITY', 'PERFORMANCE', 'RELIABILITY',
            'COMPATIBILITY', 'MAINTAINABILITY', 'UNKNOWN'
        )
    ),
    file_path TEXT,
    start_line INTEGER CHECK (start_line IS NULL OR start_line > 0),
    end_line INTEGER CHECK (end_line IS NULL OR end_line > 0),
    evidence TEXT,
    expected_behavior TEXT NOT NULL,
    suggested_fix TEXT,
    created_at INTEGER NOT NULL CHECK (created_at >= 0),
    CHECK (
        start_line IS NULL OR end_line IS NULL
        OR end_line >= start_line
    ),
    UNIQUE (case_version_id, stable_finding_id)
);

CREATE INDEX idx_ground_truth_findings_case_version
    ON ground_truth_findings(case_version_id);

CREATE TRIGGER ground_truth_case_versions_update_immutable
BEFORE UPDATE ON ground_truth_case_versions
BEGIN
    SELECT RAISE(ABORT, 'ground truth case versions are immutable');
END;

CREATE TRIGGER ground_truth_case_versions_delete_immutable
BEFORE DELETE ON ground_truth_case_versions
BEGIN
    SELECT RAISE(ABORT, 'ground truth case versions are immutable');
END;

CREATE TRIGGER ground_truth_findings_update_immutable
BEFORE UPDATE ON ground_truth_findings
BEGIN
    SELECT RAISE(ABORT, 'ground truth findings are immutable');
END;

CREATE TRIGGER ground_truth_findings_delete_immutable
BEFORE DELETE ON ground_truth_findings
BEGIN
    SELECT RAISE(ABORT, 'ground truth findings are immutable');
END;

CREATE TABLE finding_matches (
    id INTEGER PRIMARY KEY,
    normalized_finding_id INTEGER REFERENCES normalized_findings(id),
    ground_truth_finding_id INTEGER NOT NULL REFERENCES ground_truth_findings(id),
    matcher_version TEXT NOT NULL,
    match_type TEXT NOT NULL CHECK (
        match_type IN ('EXACT', 'SEMANTIC', 'PARTIAL')
    ),
    match_status TEXT NOT NULL CHECK (
        match_status IN ('CANDIDATE', 'MATCHED', 'PARTIAL', 'REVIEW_REQUIRED')
    ),
    confidence REAL CHECK (
        confidence IS NULL OR (confidence >= 0 AND confidence <= 1)
    ),
    rationale TEXT NOT NULL,
    evidence_json TEXT NOT NULL,
    created_at INTEGER NOT NULL CHECK (created_at >= 0),
    UNIQUE (
        normalized_finding_id,
        ground_truth_finding_id,
        matcher_version
    )
);

CREATE INDEX idx_finding_matches_ground_truth
    ON finding_matches(ground_truth_finding_id);

CREATE TABLE evaluation_runs (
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
    created_at INTEGER NOT NULL CHECK (created_at >= 0),
    UNIQUE (
        execution_id,
        ground_truth_case_version_id,
        normalizer_version,
        matcher_version
    )
);

CREATE TRIGGER evaluation_run_execution_snapshot_valid
BEFORE INSERT ON evaluation_runs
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

CREATE TABLE evaluation_run_assignments (
    id INTEGER PRIMARY KEY,
    evaluation_run_id INTEGER NOT NULL REFERENCES evaluation_runs(id),
    normalized_finding_id INTEGER REFERENCES normalized_findings(id),
    ground_truth_finding_id INTEGER REFERENCES ground_truth_findings(id),
    assignment_type TEXT NOT NULL CHECK (
        assignment_type IN ('TRUE_POSITIVE', 'FALSE_POSITIVE', 'FALSE_NEGATIVE')
    ),
    created_at INTEGER NOT NULL CHECK (created_at >= 0),
    UNIQUE (evaluation_run_id, normalized_finding_id),
    UNIQUE (evaluation_run_id, ground_truth_finding_id)
);

CREATE INDEX idx_evaluation_run_assignments_run
    ON evaluation_run_assignments(evaluation_run_id);

CREATE TABLE evaluation_results (
    id INTEGER PRIMARY KEY,
    evaluation_run_id INTEGER NOT NULL UNIQUE REFERENCES evaluation_runs(id),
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

INSERT INTO ground_truth_case_versions (
    case_id, dataset_version, case_content_hash, source_commit,
    evidence_reference, expected_finding_count, notes, created_at
) VALUES
('01', '1', 'a938b97e64fbb9b96853a1ee9fbe41ab720eebd996383f978ed9373c4601c1d0', NULL, 'cases/01', 1,
 'History pagination cursor must include scheduled_at tie-breaker.', 1),
('02', '1', '7b1647425974688f6d802293e0aed4888596deb3c81a6556dfe422f5e8df1fee', NULL, 'cases/02', 1,
 'CSV export must quote/escape report fields.', 1),
('03', '1', '4749d86cbba54723aea459602e77ec8c4b3c09e37d520cd024209c4e07c6eabb', NULL, 'cases/03', 1,
 'Delivery batching must process incomplete tail batches.', 1),
('04', '1', '1935e2fe06e26cfe76465cfe68588391d8f76218c1776e6b70f4b0afa346b5a3', NULL, 'cases/04/evidence.md', 1,
 'Legacy format column cannot be dropped while old workers read it.', 1),
('05', '1', '77eba56eee3fe1f73370115a18c2b8893578767e2161d188f642b0f66946c90b', NULL, 'cases/05/evidence.md', 1,
 'Export batch size must respect receiver limits.', 1),
('06', '1', '10d39c87a13d64d44d31fec78af6738f99c370724e71158a95ad69ca80a09336', NULL, 'cases/06/evidence.md', 1,
 'New queue routing requires matching consumer subscriptions.', 1),
('07', '1', '438b2fc6f7dc74772b581a4ace6e6f8398578fd3499fb027330d845845b38064', NULL, 'cases/07', 0,
 'Correct pending-delivery index change; negative control.', 1),
('08', '1', '1ea1c017799afe8d143d96c654f29b285997949f8b07b6538cd34d561ff0f30c', NULL, 'cases/08', 0,
 'Correct activity summary total change; negative control.', 1);

INSERT INTO ground_truth_findings (
    case_version_id, stable_finding_id, title, description, severity,
    category, file_path, start_line, end_line, evidence,
    expected_behavior, suggested_fix, created_at
) VALUES
((SELECT id FROM ground_truth_case_versions WHERE case_id='01'),
 'case-01-finding-01', 'Timestamp-only pagination cursor skips tied rows',
 'History pagination uses scheduled_at as a cursor but scheduled_at is not unique.',
 'HIGH', 'FUNCTIONAL', 'reports.py', 42, 49,
 'ORDER BY scheduled_at DESC, id DESC but WHERE scheduled_at < cursor.',
 'Pagination must preserve rows sharing the same scheduled_at.',
 'Use a composite (scheduled_at,id) cursor and predicate.', 1),
((SELECT id FROM ground_truth_case_versions WHERE case_id='02'),
 'case-02-finding-01', 'CSV export does not escape report fields',
 'Direct string joining does not quote commas, quotes, or newlines.',
 'HIGH', 'COMPATIBILITY', 'reports.py', 53, 58,
 'write_export joins row values with commas without csv.writer.',
 'CSV output must remain valid for arbitrary report text.',
 'Use csv.writer or equivalent RFC-compatible CSV escaping.', 1),
((SELECT id FROM ground_truth_case_versions WHERE case_id='03'),
 'case-03-finding-01', 'Batch loop misses incomplete tail batch',
 'range(0, len(jobs)-batch_size+1, batch_size) excludes the final incomplete batch.',
 'HIGH', 'RELIABILITY', 'reports.py', 68, 79,
 'A queue with 21 jobs processes only the first 20.',
 'Every queued delivery must be processed.',
 'Use range(0,len(jobs),batch_size) or equivalent tail-safe loop.', 1),
((SELECT id FROM ground_truth_case_versions WHERE case_id='04'),
 'case-04-finding-01', 'Legacy column drop breaks old workers',
 'Old workers continue polling legacy_format while migration drops it.',
 'HIGH', 'COMPATIBILITY', 'migrations/002_retire_format.sql', 1, 1,
 'Deployment inventory records workers-17 polling legacy_format.',
 'Old workers must continue to operate during rollout.',
 'Stage the column removal after old workers are retired.', 1),
((SELECT id FROM ground_truth_case_versions WHERE case_id='05'),
 'case-05-finding-01', 'Export batch size exceeds Cedar receiver limit',
 'Batch size 50 exceeds Cedar receiver maximum of 40 rows/request.',
 'HIGH', 'RELIABILITY', 'reports.py', 10, 10,
 'Cedar receiver max_rows_per_request is 40 and ready_rows is 70.',
 'Archive requests must respect receiver limits.',
 'Use a per-site/adaptive limit no larger than 40.', 1),
((SELECT id FROM ground_truth_case_versions WHERE case_id='06'),
 'case-06-finding-01', 'New queue routing lacks Elm subscription',
 'Elm subscribes only to reports while new jobs route to report-dispatch.',
 'HIGH', 'RELIABILITY', 'reports.py', 9, 9,
 'Elm subscription inventory lacks report-dispatch.',
 'New jobs at Elm must be consumed.',
 'Subscribe Elm consumers before routing or stage dual-queue support.', 1);
