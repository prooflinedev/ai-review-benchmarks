UPDATE evaluation_runs
SET
    raw_review_id = NULL,
    normalization_result_id = NULL
WHERE provenance_status = 'LEGACY_UNKNOWN'
  AND (
      raw_review_id IS NOT NULL
      OR normalization_result_id IS NOT NULL
  );
