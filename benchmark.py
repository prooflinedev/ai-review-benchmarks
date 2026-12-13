"""Provider-neutral ledger and report tools for AI review benchmarks."""

from __future__ import annotations

import argparse
import csv
import errno
import json
import os
import sys
import tempfile
import threading
import time
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable, Iterator, Sequence


SCHEMA_VERSION = 1
VALID_STATUSES = frozenset({"completed", "quota", "error", "unattempted"})
VALID_CONTEXTS = frozenset({"code", "snapshot"})
VALID_SCORE_LABELS = frozenset(
    {
        "correct",
        "partial",
        "unsupported",
        "missed",
        "duplicate",
        "valid_not_anticipated",
        "quiet",
        "not_applicable",
    }
)
_thread_locks: dict[str, threading.Lock] = {}
_thread_locks_guard = threading.Lock()


class LedgerError(ValueError):
    """Raised when a ledger or attempt is invalid."""


@dataclass(frozen=True)
class Attempt:
    schema_version: int
    attempt_id: str
    run_id: str
    provider: str
    case: str
    base_commit: str
    head_commit: str
    context: str
    trigger: str
    settings: dict[str, object]
    started_at: str
    finished_at: str
    terminal_status: str
    retry_of: str | None
    repeat_of: str | None
    raw_review: object | None
    score: dict[str, str] | None

    def to_dict(self) -> dict[str, object]:
        return asdict(self)


def _require_text(record: dict[str, object], name: str) -> str:
    value = record.get(name)
    if not isinstance(value, str) or not value.strip():
        raise LedgerError(f"{name} must be a nonempty string")
    return value


def _validate_timestamp(record: dict[str, object], name: str) -> str:
    value = _require_text(record, name)
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as error:
        raise LedgerError(f"{name} must be an RFC3339 timestamp") from error
    if parsed.tzinfo is None:
        raise LedgerError(f"{name} must include a UTC offset")
    return value


def _timestamp_utc(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(
        timezone.utc
    )


def _reject_json_constant(value: str) -> None:
    raise LedgerError(f"non-standard JSON number {value} is not allowed")


def _reject_duplicate_keys(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise LedgerError(f"duplicate JSON object key {key!r}")
        result[key] = value
    return result


def _load_json(text: str, source: str) -> object:
    try:
        return json.loads(
            text,
            object_pairs_hook=_reject_duplicate_keys,
            parse_constant=_reject_json_constant,
        )
    except json.JSONDecodeError as error:
        raise LedgerError(f"{source}: invalid JSON: {error.msg}") from error


def _canonical_json(value: object) -> str:
    try:
        return json.dumps(
            value,
            sort_keys=True,
            ensure_ascii=False,
            separators=(",", ":"),
            allow_nan=False,
        )
    except (TypeError, ValueError) as error:
        raise LedgerError(f"value is not valid JSON: {error}") from error


def _validate_commit(record: dict[str, object], name: str) -> str:
    value = _require_text(record, name).lower()
    if len(value) != 40 or any(char not in "0123456789abcdef" for char in value):
        raise LedgerError(f"{name} must be a full 40-character lowercase or uppercase commit SHA")
    return value


def attempt_from_dict(record: dict[str, object]) -> Attempt:
    if not isinstance(record, dict):
        raise LedgerError("each ledger line must be a JSON object")

    if set(record) != {
        "schema_version",
        "attempt_id",
        "run_id",
        "provider",
        "case",
        "base_commit",
        "head_commit",
        "context",
        "trigger",
        "settings",
        "started_at",
        "finished_at",
        "terminal_status",
        "retry_of",
        "repeat_of",
        "raw_review",
        "score",
    }:
        raise LedgerError("attempt contains missing or unknown fields")

    if (
        type(record["schema_version"]) is not int
        or record["schema_version"] != SCHEMA_VERSION
    ):
        raise LedgerError(f"schema_version must be {SCHEMA_VERSION}")

    attempt_id = _require_text(record, "attempt_id")
    run_id = _require_text(record, "run_id")
    provider = _require_text(record, "provider")
    case = _require_text(record, "case")
    base_commit = _validate_commit(record, "base_commit")
    head_commit = _validate_commit(record, "head_commit")
    context = _require_text(record, "context")
    if context not in VALID_CONTEXTS:
        raise LedgerError("context must be code or snapshot")
    trigger = _require_text(record, "trigger")
    settings = record["settings"]
    if not isinstance(settings, dict) or not all(
        isinstance(key, str) for key in settings
    ):
        raise LedgerError("settings must be a JSON object with string keys")
    started_at = _validate_timestamp(record, "started_at")
    finished_at = _validate_timestamp(record, "finished_at")
    started = _timestamp_utc(started_at)
    finished = _timestamp_utc(finished_at)
    if finished < started:
        raise LedgerError("finished_at cannot be earlier than started_at")
    terminal_status = _require_text(record, "terminal_status")
    if terminal_status not in VALID_STATUSES:
        raise LedgerError(
            "terminal_status must be completed, quota, error, or unattempted"
        )

    retry_of = record["retry_of"]
    repeat_of = record["repeat_of"]
    if retry_of is not None and (
        not isinstance(retry_of, str) or not retry_of.strip()
    ):
        raise LedgerError("retry_of must be null or a nonempty attempt_id")
    if repeat_of is not None and (
        not isinstance(repeat_of, str) or not repeat_of.strip()
    ):
        raise LedgerError("repeat_of must be null or a nonempty attempt_id")
    if retry_of is not None and repeat_of is not None:
        raise LedgerError("an attempt cannot be both a retry and an intentional repeat")

    raw_review = record["raw_review"]
    if terminal_status == "completed":
        valid_review_type = isinstance(raw_review, (dict, list, str))
        empty_review = (
            isinstance(raw_review, str) and not raw_review.strip()
        ) or (isinstance(raw_review, (dict, list)) and not raw_review)
        if not valid_review_type or empty_review:
            raise LedgerError(
                "completed attempts must retain a nonempty raw_review object, array, or string"
            )
    elif raw_review is not None:
        raise LedgerError(
            "quota, error, and unattempted attempts must use raw_review: null"
        )

    score = record["score"]
    if terminal_status != "completed" and score is not None:
        raise LedgerError("only completed attempts may carry a score")
    if score is not None:
        if not isinstance(score, dict):
            raise LedgerError("score must be null or a JSON object")
        label = score.get("label")
        reason = score.get("reason")
        if set(score) != {"label", "reason"}:
            raise LedgerError("score must contain exactly label and reason")
        if not isinstance(label, str) or label not in VALID_SCORE_LABELS:
            raise LedgerError("score.label is not a supported transparent score label")
        if not isinstance(reason, str) or not reason.strip():
            raise LedgerError("score.reason must be a nonempty string")

    _canonical_json(record)

    return Attempt(
        schema_version=SCHEMA_VERSION,
        attempt_id=attempt_id,
        run_id=run_id,
        provider=provider,
        case=case,
        base_commit=base_commit,
        head_commit=head_commit,
        context=context,
        trigger=trigger,
        settings=settings,
        started_at=started_at,
        finished_at=finished_at,
        terminal_status=terminal_status,
        retry_of=retry_of,
        repeat_of=repeat_of,
        raw_review=raw_review,
        score=score,
    )


def read_ledger(path: str | Path) -> list[Attempt]:
    ledger = Path(path)
    if not ledger.exists():
        return []

    attempts: list[Attempt] = []
    seen_ids: set[str] = set()
    previous: dict[str, Attempt] = {}
    with ledger.open("r", encoding="utf-8") as handle:
        for line_number, line in enumerate(handle, start=1):
            if not line.strip():
                continue
            record = _load_json(line, f"{ledger}: line {line_number}")
            attempt = attempt_from_dict(record)
            if attempt.attempt_id in seen_ids:
                raise LedgerError(
                    f"{ledger}: duplicate attempt_id {attempt.attempt_id!r}"
                )
            _validate_reference(attempt, previous, ledger)
            seen_ids.add(attempt.attempt_id)
            attempts.append(attempt)
            previous[attempt.attempt_id] = attempt
    return attempts


def _comparison_key(attempt: Attempt) -> tuple[str, str, str, str, str, str, str]:
    return (
        attempt.provider,
        attempt.case,
        attempt.base_commit,
        attempt.head_commit,
        attempt.context,
        attempt.trigger,
        _canonical_json(attempt.settings),
    )


def _validate_reference(
    attempt: Attempt,
    previous: dict[str, Attempt],
    ledger: Path | None = None,
) -> None:
    prefix = f"{ledger}: " if ledger is not None else ""
    for relation, reference_id in (
        ("retry_of", attempt.retry_of),
        ("repeat_of", attempt.repeat_of),
    ):
        if reference_id is None:
            continue
        if reference_id == attempt.attempt_id:
            raise LedgerError(
                f"{prefix}{relation} cannot reference the attempt itself"
            )
        original = previous.get(reference_id)
        if original is None:
            raise LedgerError(
                f"{prefix}{relation} {reference_id!r} must refer to an existing earlier attempt"
            )
        if _comparison_key(attempt) != _comparison_key(original):
            raise LedgerError(
                f"{prefix}{relation} must reference the same provider, case, "
                "commit pair, context, trigger, and settings"
            )
        if relation == "retry_of" and attempt.run_id != original.run_id:
            raise LedgerError(
                f"{prefix}a retry must use the original run_id"
            )
        if relation == "repeat_of" and attempt.run_id == original.run_id:
            raise LedgerError(
                f"{prefix}a repeat must use a distinct run_id"
            )


def _canonical_attempt(attempt: Attempt) -> str:
    return _canonical_json(attempt.to_dict())


def _thread_lock_for(path: Path) -> threading.Lock:
    key = os.path.normcase(str(path.resolve()))
    with _thread_locks_guard:
        lock = _thread_locks.get(key)
        if lock is None:
            lock = threading.Lock()
            _thread_locks[key] = lock
        return lock


@contextmanager
def _ledger_lock(path: Path) -> Iterator[None]:
    lock_path = path.with_name(f".{path.name}.lock")
    thread_lock = _thread_lock_for(path)
    with thread_lock:
        with lock_path.open("a+b") as lock_file:
            lock_file.seek(0, os.SEEK_END)
            if lock_file.tell() == 0:
                lock_file.write(b"\0")
                lock_file.flush()
            lock_file.seek(0)

            if os.name == "nt":
                import msvcrt

                while True:
                    try:
                        lock_file.seek(0)
                        msvcrt.locking(
                            lock_file.fileno(), msvcrt.LK_NBLCK, 1
                        )
                        break
                    except OSError as error:
                        if error.errno not in (errno.EACCES, errno.EDEADLK) and getattr(
                            error, "winerror", None
                        ) != 33:
                            raise
                        time.sleep(0.05)
                try:
                    yield
                finally:
                    lock_file.seek(0)
                    msvcrt.locking(
                        lock_file.fileno(), msvcrt.LK_UNLCK, 1
                    )
            else:
                import fcntl

                fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
                try:
                    yield
                finally:
                    fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)


def _cleanup_stale_temps(ledger: Path) -> None:
    for candidate in ledger.parent.glob(f".{ledger.name}.*.tmp"):
        if candidate.is_file() or candidate.is_symlink():
            try:
                candidate.unlink()
            except FileNotFoundError:
                pass


def append_attempt(
    path: str | Path, attempt: Attempt
) -> str:
    """Serialize and atomically add an attempt; identical replays are idempotent."""
    ledger = Path(path)
    attempt = attempt_from_dict(attempt.to_dict())
    ledger.parent.mkdir(parents=True, exist_ok=True)
    with _ledger_lock(ledger):
        _cleanup_stale_temps(ledger)
        existing = read_ledger(ledger)
        previous = {item.attempt_id: item for item in existing}
        old = previous.get(attempt.attempt_id)
        if old is not None:
            if _canonical_attempt(old) == _canonical_attempt(attempt):
                return "replayed"
            raise LedgerError(
                f"attempt_id {attempt.attempt_id!r} already exists with different data"
            )
        _validate_reference(attempt, previous, ledger)

        records = [_canonical_attempt(item) for item in existing]
        records.append(_canonical_attempt(attempt))
        fd, temporary_name = tempfile.mkstemp(
            prefix=f".{ledger.name}.", suffix=".tmp", dir=ledger.parent
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
                for record in records:
                    handle.write(record)
                    handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary_name, ledger)
        except Exception:
            try:
                os.unlink(temporary_name)
            except FileNotFoundError:
                pass
            raise
    return "added"


def validate_attempt_file(path: str | Path) -> list[Attempt]:
    return read_ledger(path)


def discover_cases(root: str | Path) -> list[str]:
    cases_dir = Path(root) / "cases"
    if not cases_dir.exists():
        return []
    return sorted(
        path.name
        for path in cases_dir.iterdir()
        if path.is_dir() and path.name[:1].isdigit()
    )


def coverage_rows(
    attempts: Sequence[Attempt],
    cases: Iterable[str] | None = None,
) -> list[dict[str, object]]:
    case_names = (
        sorted(set(cases))
        if cases is not None
        else sorted({attempt.case for attempt in attempts})
    )
    providers = sorted({attempt.provider for attempt in attempts})
    contexts = sorted({attempt.context for attempt in attempts})
    if not providers:
        return []

    rows: list[dict[str, object]] = []
    for provider in providers:
        for context in contexts:
            for case in case_names:
                matches = [
                    attempt
                    for attempt in attempts
                    if attempt.provider == provider
                    and attempt.context == context
                    and attempt.case == case
                ]
                counts = {status: 0 for status in VALID_STATUSES}
                for attempt in matches:
                    counts[attempt.terminal_status] += 1
                completed = [
                    attempt
                    for attempt in matches
                    if attempt.terminal_status == "completed"
                ]
                score_labels = {
                    label: sum(
                        attempt.score is not None
                        and attempt.score["label"] == label
                        for attempt in completed
                    )
                    for label in sorted(VALID_SCORE_LABELS)
                }
                latest_status = (
                    max(
                        matches,
                        key=lambda attempt: (
                            _timestamp_utc(attempt.finished_at),
                            attempt.attempt_id,
                        ),
                    ).terminal_status
                    if matches
                    else "missing"
                )
                rows.append(
                    {
                        "provider": provider,
                        "context": context,
                        "case": case,
                        "completed": counts["completed"],
                        "quota": counts["quota"],
                        "error": counts["error"],
                        "unattempted": counts["unattempted"],
                        "observation_count": len(matches),
                        "retries": sum(attempt.retry_of is not None for attempt in matches),
                        "repeats": sum(attempt.repeat_of is not None for attempt in matches),
                        "unique_completed": len(
                            {_comparison_key(attempt) for attempt in completed}
                        ),
                        "unique_scored": len(
                            {
                                _comparison_key(attempt)
                                for attempt in completed
                                if attempt.score is not None
                            }
                        ),
                        "latest_status": latest_status,
                        "scored": sum(
                            attempt.score is not None
                            and attempt.terminal_status == "completed"
                            for attempt in matches
                        ),
                        "not_scored": sum(
                            attempt.score is None
                            for attempt in matches
                            if attempt.terminal_status == "completed"
                        ),
                        "score_labels": score_labels,
                    }
                )
    return rows


def render_csv(attempts: Sequence[Attempt], cases: Iterable[str] | None = None) -> str:
    fieldnames = [
        "provider",
        "context",
        "case",
        "completed",
        "quota",
        "error",
        "unattempted",
        "observation_count",
        "retries",
        "repeats",
        "unique_completed",
        "unique_scored",
        "latest_status",
        "scored",
        "not_scored",
        *[f"score_{label}" for label in sorted(VALID_SCORE_LABELS)],
    ]
    from io import StringIO

    output = StringIO(newline="")
    writer = csv.DictWriter(output, fieldnames=fieldnames, lineterminator="\n")
    writer.writeheader()
    for row in coverage_rows(attempts, cases):
        score_labels = row.pop("score_labels")
        writer.writerow(
            {
                **row,
                **{
                    f"score_{label}": score_labels[label]
                    for label in sorted(VALID_SCORE_LABELS)
                },
            }
        )
    return output.getvalue()


def render_markdown(
    attempts: Sequence[Attempt],
    cases: Iterable[str] | None = None,
) -> str:
    case_names = (
        sorted(set(cases))
        if cases is not None
        else sorted({attempt.case for attempt in attempts})
    )
    providers = sorted({attempt.provider for attempt in attempts})
    contexts = sorted({attempt.context for attempt in attempts})
    counts = {status: 0 for status in VALID_STATUSES}
    for attempt in attempts:
        counts[attempt.terminal_status] += 1

    lines = [
        "# AI Review Benchmark Report",
        "",
        "## Run summary",
        "",
        f"- Attempts: {len(attempts)}",
        f"- Distinct providers: {len(providers)}",
        f"- Distinct cases: {len(set(attempt.case for attempt in attempts))}",
        f"- Completed: {counts['completed']}",
        f"- Quota: {counts['quota']}",
        f"- Error: {counts['error']}",
        f"- Unattempted: {counts['unattempted']}",
        f"- Retries: {sum(attempt.retry_of is not None for attempt in attempts)}",
        f"- Intentional repeats: {sum(attempt.repeat_of is not None for attempt in attempts)}",
        f"- Scored completed attempts: {sum(attempt.score is not None and attempt.terminal_status == 'completed' for attempt in attempts)}",
        f"- Completed attempts not scored: {sum(attempt.score is None and attempt.terminal_status == 'completed' for attempt in attempts)}",
        f"- Unique completed comparison keys: {len({_comparison_key(attempt) for attempt in attempts if attempt.terminal_status == 'completed'})}",
        f"- Unique scored comparison keys: {len({_comparison_key(attempt) for attempt in attempts if attempt.terminal_status == 'completed' and attempt.score is not None})}",
        "",
        "Missing provider/context/case combinations are shown as `missing`; they are not successes.",
        "",
    ]

    for context in contexts:
        lines.extend(
            [
                f"## Context: `{context}`",
                "",
                "| Provider | " + " | ".join(case_names) + " |",
                "|" + "|".join(["---"] * (len(case_names) + 1)) + "|",
            ]
        )
        for provider in providers:
            cells = [provider]
            for case in case_names:
                matches = [
                    attempt
                    for attempt in attempts
                    if attempt.provider == provider
                    and attempt.context == context
                    and attempt.case == case
                ]
                if not matches:
                    cells.append("missing")
                    continue
                status_counts = {status: 0 for status in VALID_STATUSES}
                for attempt in matches:
                    status_counts[attempt.terminal_status] += 1
                summary = ", ".join(
                    f"{status}={status_counts[status]}"
                    for status in (
                        "completed",
                        "quota",
                        "error",
                        "unattempted",
                    )
                )
                unique_completed = len(
                    {
                        _comparison_key(attempt)
                        for attempt in matches
                        if attempt.terminal_status == "completed"
                    }
                )
                score_labels = {
                    label: sum(
                        attempt.score is not None
                        and attempt.score["label"] == label
                        and attempt.terminal_status == "completed"
                        for attempt in matches
                    )
                    for label in sorted(VALID_SCORE_LABELS)
                }
                labels = ", ".join(
                    f"{label}={count}"
                    for label, count in sorted(score_labels.items())
                    if count
                )
                cells.append(
                    f"{summary}; unique_completed={unique_completed}; "
                    f"scored={sum(score_labels.values())}; "
                    f"scores={labels or 'none'}"
                )
            lines.append("| " + " | ".join(cells) + " |")
        lines.append("")
    return "\n".join(lines)


def load_attempt_json(path: str | Path) -> Attempt:
    source = Path(path)
    record = _load_json(source.read_text(encoding="utf-8"), str(source))
    if not isinstance(record, dict):
        raise LedgerError(f"{source}: attempt JSON must be an object")
    return attempt_from_dict(record)


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Record and report provider-neutral AI review benchmark attempts."
    )
    subcommands = parser.add_subparsers(dest="command", required=True)

    append = subcommands.add_parser(
        "append", help="Atomically append one attempt JSON object."
    )
    append.add_argument("--ledger", required=True, type=Path)
    append.add_argument("--attempt", required=True, type=Path)

    validate = subcommands.add_parser(
        "validate", help="Validate every record in a JSONL ledger."
    )
    validate.add_argument("--ledger", required=True, type=Path)

    report = subcommands.add_parser(
        "report", help="Generate a deterministic coverage report."
    )
    report.add_argument("--ledger", required=True, type=Path)
    report.add_argument("--format", choices=("markdown", "csv"), required=True)
    report.add_argument("--output", type=Path)
    report.add_argument(
        "--cases",
        nargs="+",
        help="Optional case IDs to include; defaults to repository cases plus ledger cases.",
    )
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        if args.command == "append":
            attempt = load_attempt_json(args.attempt)
            result = append_attempt(args.ledger, attempt)
            print(result)
            return 0

        if args.command == "validate":
            attempts = validate_attempt_file(args.ledger)
            print(f"validated {len(attempts)} attempts")
            return 0

        attempts = validate_attempt_file(args.ledger)
        repo_cases = discover_cases(Path(__file__).resolve().parent)
        cases = (
            sorted(set(args.cases))
            if args.cases
            else sorted(set(repo_cases) | {attempt.case for attempt in attempts})
        )
        if args.format == "csv":
            rendered = render_csv(attempts, cases)
        else:
            rendered = render_markdown(attempts, cases)
        if args.output:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(rendered, encoding="utf-8", newline="\n")
        else:
            sys.stdout.write(rendered)
        return 0
    except (LedgerError, OSError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
