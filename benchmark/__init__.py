"""Persistent benchmark execution database foundation."""

from .database import connect_benchmark
from .migrations import run_benchmark_migrations

__all__ = ["connect_benchmark", "run_benchmark_migrations"]
