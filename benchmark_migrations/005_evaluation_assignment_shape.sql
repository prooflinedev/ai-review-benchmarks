CREATE TEMP TABLE assignment_shape_existing_check (
    malformed_count INTEGER NOT NULL
);

CREATE TEMP TRIGGER assignment_shape_existing_check_trigger
BEFORE INSERT ON assignment_shape_existing_check
FOR EACH ROW
WHEN NEW.malformed_count > 0
BEGIN
    SELECT RAISE(
        ABORT,
        'existing malformed evaluation assignment records detected'
    );
END;

INSERT INTO assignment_shape_existing_check (malformed_count)
SELECT COUNT(*)
FROM evaluation_run_assignments
WHERE
    (
        assignment_type = 'TRUE_POSITIVE'
        AND (
            normalized_finding_id IS NULL
            OR ground_truth_finding_id IS NULL
        )
    )
    OR (
        assignment_type = 'FALSE_POSITIVE'
        AND (
            normalized_finding_id IS NULL
            OR ground_truth_finding_id IS NOT NULL
        )
    )
    OR (
        assignment_type = 'FALSE_NEGATIVE'
        AND (
            normalized_finding_id IS NOT NULL
            OR ground_truth_finding_id IS NULL
        )
    );

DROP TRIGGER assignment_shape_existing_check_trigger;
DROP TABLE assignment_shape_existing_check;

CREATE TRIGGER evaluation_run_assignment_shape_insert
BEFORE INSERT ON evaluation_run_assignments
FOR EACH ROW
BEGIN
    SELECT CASE
        WHEN NEW.assignment_type = 'TRUE_POSITIVE'
         AND (
             NEW.normalized_finding_id IS NULL
             OR NEW.ground_truth_finding_id IS NULL
         )
        THEN RAISE(ABORT, 'TRUE_POSITIVE requires both finding ids')
    END;
    SELECT CASE
        WHEN NEW.assignment_type = 'FALSE_POSITIVE'
         AND (
             NEW.normalized_finding_id IS NULL
             OR NEW.ground_truth_finding_id IS NOT NULL
         )
        THEN RAISE(ABORT, 'FALSE_POSITIVE requires normalized finding only')
    END;
    SELECT CASE
        WHEN NEW.assignment_type = 'FALSE_NEGATIVE'
         AND (
             NEW.normalized_finding_id IS NOT NULL
             OR NEW.ground_truth_finding_id IS NULL
         )
        THEN RAISE(ABORT, 'FALSE_NEGATIVE requires ground truth finding only')
    END;
END;

CREATE TRIGGER evaluation_run_assignment_shape_update
BEFORE UPDATE OF normalized_finding_id, ground_truth_finding_id,
    assignment_type ON evaluation_run_assignments
FOR EACH ROW
BEGIN
    SELECT CASE
        WHEN NEW.assignment_type = 'TRUE_POSITIVE'
         AND (
             NEW.normalized_finding_id IS NULL
             OR NEW.ground_truth_finding_id IS NULL
         )
        THEN RAISE(ABORT, 'TRUE_POSITIVE requires both finding ids')
    END;
    SELECT CASE
        WHEN NEW.assignment_type = 'FALSE_POSITIVE'
         AND (
             NEW.normalized_finding_id IS NULL
             OR NEW.ground_truth_finding_id IS NOT NULL
         )
        THEN RAISE(ABORT, 'FALSE_POSITIVE requires normalized finding only')
    END;
    SELECT CASE
        WHEN NEW.assignment_type = 'FALSE_NEGATIVE'
         AND (
             NEW.normalized_finding_id IS NOT NULL
             OR NEW.ground_truth_finding_id IS NULL
         )
        THEN RAISE(ABORT, 'FALSE_NEGATIVE requires ground truth finding only')
    END;
END;
