CREATE TABLE experiments (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    status TEXT NOT NULL CHECK (
        status IN ('PENDING', 'RUNNING', 'COMPLETED', 'FAILED', 'CANCELLED')
    ),
    idempotency_key TEXT NOT NULL UNIQUE,
    created_at INTEGER NOT NULL CHECK (created_at >= 0),
    started_at INTEGER CHECK (started_at IS NULL OR started_at >= 0),
    completed_at INTEGER CHECK (completed_at IS NULL OR completed_at >= 0),
    source_commit TEXT,
    harness_version TEXT,
    protocol_version TEXT,
    CHECK (
        started_at IS NULL OR completed_at IS NULL
        OR completed_at >= started_at
    )
);

CREATE TABLE case_snapshots (
    id INTEGER PRIMARY KEY,
    experiment_id INTEGER NOT NULL REFERENCES experiments(id),
    case_id TEXT NOT NULL,
    title TEXT NOT NULL,
    body TEXT NOT NULL,
    patch TEXT NOT NULL,
    evidence TEXT,
    content_hash TEXT NOT NULL,
    source_commit TEXT,
    base_commit TEXT,
    head_commit TEXT,
    snapshot_at INTEGER NOT NULL CHECK (snapshot_at >= 0),
    UNIQUE (experiment_id, case_id, content_hash),
    UNIQUE (experiment_id, id)
);

CREATE TABLE providers (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    adapter_type TEXT NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0, 1)),
    created_at INTEGER NOT NULL CHECK (created_at >= 0)
);

CREATE TABLE provider_configs (
    id INTEGER PRIMARY KEY,
    provider_id INTEGER NOT NULL REFERENCES providers(id),
    model TEXT NOT NULL,
    settings_json TEXT NOT NULL,
    config_hash TEXT NOT NULL,
    config_version TEXT NOT NULL,
    secret_reference TEXT,
    created_at INTEGER NOT NULL CHECK (created_at >= 0),
    UNIQUE (provider_id, config_hash)
);

CREATE TABLE executions (
    id INTEGER PRIMARY KEY,
    experiment_id INTEGER NOT NULL REFERENCES experiments(id),
    case_snapshot_id INTEGER NOT NULL,
    provider_config_id INTEGER NOT NULL REFERENCES provider_configs(id),
    idempotency_key TEXT NOT NULL UNIQUE,
    status TEXT NOT NULL CHECK (
        status IN (
            'PENDING', 'RUNNING', 'COMPLETED', 'FAILED',
            'QUOTA_EXCEEDED', 'CANCELLED'
        )
    ),
    created_at INTEGER NOT NULL CHECK (created_at >= 0),
    started_at INTEGER CHECK (started_at IS NULL OR started_at >= 0),
    completed_at INTEGER CHECK (completed_at IS NULL OR completed_at >= 0),
    lease_owner TEXT,
    lease_until INTEGER CHECK (lease_until IS NULL OR lease_until >= 0),
    heartbeat_at INTEGER CHECK (heartbeat_at IS NULL OR heartbeat_at >= 0),
    CHECK (
        started_at IS NULL OR completed_at IS NULL
        OR completed_at >= started_at
    ),
    CHECK (
        heartbeat_at IS NULL OR lease_until IS NULL
        OR lease_until >= heartbeat_at
    ),
    UNIQUE (experiment_id, case_snapshot_id, provider_config_id),
    FOREIGN KEY (experiment_id, case_snapshot_id)
        REFERENCES case_snapshots(experiment_id, id)
);

CREATE TABLE review_attempts (
    id INTEGER PRIMARY KEY,
    execution_id INTEGER NOT NULL REFERENCES executions(id),
    attempt_number INTEGER NOT NULL CHECK (attempt_number > 0),
    parent_attempt_id INTEGER REFERENCES review_attempts(id),
    status TEXT NOT NULL CHECK (
        status IN (
            'PENDING', 'RUNNING', 'COMPLETED', 'FAILED',
            'QUOTA_EXCEEDED', 'CANCELLED'
        )
    ),
    started_at INTEGER NOT NULL CHECK (started_at >= 0),
    ended_at INTEGER CHECK (ended_at IS NULL OR ended_at >= 0),
    duration_ms INTEGER CHECK (duration_ms IS NULL OR duration_ms >= 0),
    error_code TEXT,
    error_message TEXT,
    retry_reason TEXT,
    retry_after_at INTEGER CHECK (
        retry_after_at IS NULL OR retry_after_at >= 0
    ),
    retry_scheduled_at INTEGER CHECK (
        retry_scheduled_at IS NULL OR retry_scheduled_at >= 0
    ),
    provider_request_id TEXT,
    lease_owner TEXT,
    lease_until INTEGER CHECK (lease_until IS NULL OR lease_until >= 0),
    heartbeat_at INTEGER CHECK (heartbeat_at IS NULL OR heartbeat_at >= 0),
    CHECK (
        ended_at IS NULL OR started_at IS NULL
        OR ended_at >= started_at
    ),
    CHECK (
        retry_after_at IS NULL OR retry_scheduled_at IS NULL
        OR retry_scheduled_at >= retry_after_at
    ),
    CHECK (
        heartbeat_at IS NULL OR lease_until IS NULL
        OR lease_until >= heartbeat_at
    ),
    UNIQUE (execution_id, attempt_number)
);

CREATE TABLE raw_reviews (
    id INTEGER PRIMARY KEY,
    attempt_id INTEGER NOT NULL UNIQUE REFERENCES review_attempts(id),
    raw_response TEXT NOT NULL,
    response_format TEXT NOT NULL,
    response_hash TEXT NOT NULL,
    provider_request_id TEXT,
    http_status INTEGER CHECK (
        http_status IS NULL OR (http_status >= 100 AND http_status <= 599)
    ),
    captured_at INTEGER NOT NULL CHECK (captured_at >= 0)
);

CREATE TABLE quota_states (
    id INTEGER PRIMARY KEY,
    provider_config_id INTEGER NOT NULL UNIQUE REFERENCES provider_configs(id),
    status TEXT NOT NULL CHECK (
        status IN ('AVAILABLE', 'RATE_LIMITED', 'QUOTA_EXCEEDED')
    ),
    retry_after_at INTEGER CHECK (
        retry_after_at IS NULL OR retry_after_at >= 0
    ),
    quota_reset_at INTEGER CHECK (
        quota_reset_at IS NULL OR quota_reset_at >= 0
    ),
    exhausted_at INTEGER CHECK (
        exhausted_at IS NULL OR exhausted_at >= 0
    ),
    last_429_at INTEGER CHECK (
        last_429_at IS NULL OR last_429_at >= 0
    ),
    last_error_code TEXT,
    updated_at INTEGER NOT NULL CHECK (updated_at >= 0)
);

CREATE INDEX idx_case_snapshots_experiment
    ON case_snapshots(experiment_id);
CREATE INDEX idx_executions_experiment_status
    ON executions(experiment_id, status);
CREATE INDEX idx_executions_case_snapshot
    ON executions(case_snapshot_id);
CREATE INDEX idx_executions_provider_config
    ON executions(provider_config_id);
CREATE INDEX idx_review_attempts_execution_status
    ON review_attempts(execution_id, status);
CREATE INDEX idx_review_attempts_retry_after
    ON review_attempts(retry_after_at)
    WHERE retry_after_at IS NOT NULL;
CREATE INDEX idx_quota_states_status
    ON quota_states(status);

CREATE INDEX idx_executions_pending_created
    ON executions(status, created_at)
    WHERE status = 'PENDING';
CREATE INDEX idx_executions_running_lease
    ON executions(status, lease_until)
    WHERE status = 'RUNNING';
CREATE INDEX idx_attempts_running_lease
    ON review_attempts(status, lease_until)
    WHERE status = 'RUNNING';
CREATE INDEX idx_review_attempts_parent
    ON review_attempts(parent_attempt_id)
    WHERE parent_attempt_id IS NOT NULL;

CREATE TRIGGER provider_configs_immutable
BEFORE UPDATE ON provider_configs
BEGIN
    SELECT RAISE(ABORT, 'provider configurations are immutable');
END;

CREATE TRIGGER provider_configs_delete_immutable
BEFORE DELETE ON provider_configs
BEGIN
    SELECT RAISE(ABORT, 'provider configurations are immutable');
END;

CREATE TRIGGER review_attempt_parent_valid
BEFORE INSERT ON review_attempts
FOR EACH ROW
BEGIN
    SELECT CASE
        WHEN NEW.parent_attempt_id IS NOT NULL
         AND NEW.parent_attempt_id = NEW.id
        THEN RAISE(ABORT, 'attempt cannot parent itself')
    END;
    SELECT CASE
        WHEN NEW.parent_attempt_id IS NOT NULL
         AND NOT EXISTS (
             SELECT 1 FROM review_attempts parent
             WHERE parent.id = NEW.parent_attempt_id
               AND parent.execution_id = NEW.execution_id
               AND parent.attempt_number < NEW.attempt_number
         )
        THEN RAISE(ABORT, 'parent attempt must belong to same execution and precede attempt')
    END;
END;

CREATE TRIGGER review_attempt_parent_valid_update
BEFORE UPDATE OF execution_id, attempt_number, parent_attempt_id ON review_attempts
FOR EACH ROW
BEGIN
    SELECT CASE
        WHEN NEW.parent_attempt_id IS NOT NULL
         AND NEW.parent_attempt_id = NEW.id
        THEN RAISE(ABORT, 'attempt cannot parent itself')
    END;
    SELECT CASE
        WHEN NEW.parent_attempt_id IS NOT NULL
         AND NOT EXISTS (
             SELECT 1 FROM review_attempts parent
             WHERE parent.id = NEW.parent_attempt_id
               AND parent.execution_id = NEW.execution_id
               AND parent.attempt_number < NEW.attempt_number
         )
        THEN RAISE(ABORT, 'parent attempt must belong to same execution and precede attempt')
    END;
END;
