"""Separate numbered migration runner for benchmark.sqlite."""

import hashlib
import re
import sqlite3
import time
from pathlib import Path

from .database import ensure_benchmark_foreign_keys


class MigrationChecksumMismatchError(RuntimeError):
    """Raised when an applied migration file changed."""


class MigrationApplicationError(RuntimeError):
    """Raised when a benchmark migration cannot be applied."""


def _migration_number(path):
    try:
        return int(path.name.split("_", 1)[0])
    except (ValueError, IndexError) as error:
        raise MigrationApplicationError(
            f"Invalid benchmark migration filename: {path.name}"
        ) from error


TRANSACTION_CONTROL = {
    "BEGIN",
    "COMMIT",
    "END",
    "ROLLBACK",
    "SAVEPOINT",
    "RELEASE",
}


def _leading_keyword(statement):
    without_line_comments = re.sub(r"--.*?$", "", statement, flags=re.MULTILINE)
    without_comments = re.sub(r"/\*.*?\*/", "", without_line_comments, flags=re.DOTALL)
    stripped = without_comments.lstrip()
    if not stripped:
        return ""
    return stripped.split(None, 1)[0].upper()


def _split_sql_statements(sql):
    """Split SQL while preserving trigger bodies containing semicolons."""
    buffer = ""
    for character in sql:
        buffer += character
        if character == ";" and sqlite3.complete_statement(buffer):
            statement = buffer.strip()
            if statement:
                yield statement
            buffer = ""
    if buffer.strip():
        yield buffer.strip()


def _validate_statement(statement):
    keyword = _leading_keyword(statement)
    if keyword in TRANSACTION_CONTROL:
        raise MigrationApplicationError(
            f"Migration contains prohibited transaction-control statement: "
            f"{keyword}"
        )


def _create_ledger(db):
    db.execute(
        """
        CREATE TABLE IF NOT EXISTS benchmark_schema_migrations (
            migration_name TEXT PRIMARY KEY,
            checksum TEXT NOT NULL,
            applied_at INTEGER NOT NULL
        )
        """
    )


def _applied_migrations(db):
    return {
        row[0]: row[1]
        for row in db.execute(
            "SELECT migration_name, checksum FROM benchmark_schema_migrations"
        )
    }


def _apply_migration(db, path, checksum):
    sql = path.read_text(encoding="utf-8")
    applied_at = int(time.time())
    for statement in _split_sql_statements(sql):
        _validate_statement(statement)
        db.execute(statement)
    db.execute(
        """
        INSERT INTO benchmark_schema_migrations
        (migration_name, checksum, applied_at)
        VALUES (?, ?, ?)
        """,
        (path.name, checksum, applied_at),
    )


def run_benchmark_migrations(db, migrations_dir=None):
    """Apply numbered benchmark migrations once, in filename order."""
    if migrations_dir is None:
        migrations_dir = Path(__file__).resolve().parents[1] / "benchmark_migrations"
    else:
        migrations_dir = Path(migrations_dir)

    paths = sorted(
        migrations_dir.glob("*.sql"),
        key=lambda path: (_migration_number(path), path.name),
    )
    try:
        ensure_benchmark_foreign_keys(db)
    except RuntimeError as error:
        raise MigrationApplicationError(str(error)) from error
    if db.in_transaction:
        raise MigrationApplicationError(
            "Cannot run benchmark migrations with an active transaction."
        )
    db.execute("PRAGMA busy_timeout = 5000")
    try:
        db.execute("BEGIN IMMEDIATE")
        _create_ledger(db)
        applied = _applied_migrations(db)
        for path in paths:
            _migration_number(path)
            checksum = hashlib.sha256(path.read_bytes()).hexdigest()
            previous = applied.get(path.name)
            if previous == checksum:
                continue
            if previous is not None:
                raise MigrationChecksumMismatchError(
                    f"Applied benchmark migration {path.name} has changed. "
                    f"Expected checksum {previous}, found {checksum}."
                )
            _apply_migration(db, path, checksum)
            applied[path.name] = checksum
        db.execute("COMMIT")
    except MigrationChecksumMismatchError:
        if db.in_transaction:
            db.execute("ROLLBACK")
        raise
    except MigrationApplicationError:
        if db.in_transaction:
            db.execute("ROLLBACK")
        raise
    except sqlite3.Error as error:
        if db.in_transaction:
            db.execute("ROLLBACK")
        raise MigrationApplicationError(
            f"Failed to apply benchmark migrations: {error}"
        ) from error
