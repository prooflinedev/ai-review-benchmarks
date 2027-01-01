"""SQLite connection management for the benchmark database."""

import sqlite3
from pathlib import Path


DEFAULT_BENCHMARK_DB = "benchmark.sqlite"


def ensure_benchmark_foreign_keys(connection):
    """Enable and verify SQLite foreign-key enforcement."""
    if connection.in_transaction:
        enabled = connection.execute("PRAGMA foreign_keys").fetchone()[0]
        if enabled != 1:
            raise RuntimeError(
                "Benchmark connection has an active transaction with "
                "foreign-key enforcement disabled."
            )
        return
    connection.execute("PRAGMA foreign_keys = ON")
    enabled = connection.execute("PRAGMA foreign_keys").fetchone()[0]
    if enabled != 1:
        raise RuntimeError(
            "Could not enable foreign-key enforcement on benchmark connection."
        )


def connect_benchmark(db_path=DEFAULT_BENCHMARK_DB):
    """Open a benchmark SQLite connection with foreign keys enabled."""
    path = Path(db_path)
    connection = sqlite3.connect(str(path))
    ensure_benchmark_foreign_keys(connection)
    connection.execute("PRAGMA busy_timeout = 5000")
    return connection
