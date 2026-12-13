import concurrent.futures
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

import benchmark


ROOT = Path(__file__).resolve().parents[1]
BASE = "a" * 40
HEAD = "b" * 40


def attempt(**overrides):
    record = {
        "schema_version": 1,
        "attempt_id": "attempt-1",
        "run_id": "run-1",
        "provider": "proofline",
        "case": "01",
        "base_commit": BASE,
        "head_commit": HEAD,
        "context": "code",
        "trigger": "manual",
        "settings": {"model": "pinned"},
        "started_at": "2026-12-13T10:00:00Z",
        "finished_at": "2026-12-13T10:01:00Z",
        "terminal_status": "completed",
        "retry_of": None,
        "repeat_of": None,
        "raw_review": {"findings": [{"title": "One finding"}]},
        "score": None,
    }
    record.update(overrides)
    return benchmark.attempt_from_dict(record)


def _process_append_code() -> str:
    return """
import json, sys, time
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import benchmark
ledger, start_file, payload = Path(sys.argv[2]), Path(sys.argv[3]), json.loads(sys.argv[4])
deadline = time.monotonic() + 20
while not start_file.exists():
    if time.monotonic() > deadline:
        raise TimeoutError("start signal was not created")
    time.sleep(0.01)
try:
    result = benchmark.append_attempt(ledger, benchmark.attempt_from_dict(payload))
    print(result)
except benchmark.LedgerError as error:
    print("rejected:" + str(error))
"""


class AttemptValidationTests(unittest.TestCase):
    def test_accepts_completed_attempt(self):
        value = attempt()
        self.assertEqual(value.terminal_status, "completed")
        self.assertEqual(value.base_commit, BASE)

    def test_rejects_boolean_schema_version(self):
        with self.assertRaises(benchmark.LedgerError):
            attempt(schema_version=True)

    def test_rejects_unknown_status(self):
        with self.assertRaises(benchmark.LedgerError):
            attempt(terminal_status="success")

    def test_rejects_unknown_context(self):
        with self.assertRaises(benchmark.LedgerError):
            attempt(context="deployed")

    def test_rejects_abbreviated_commit(self):
        with self.assertRaises(benchmark.LedgerError):
            attempt(base_commit="abc123")

    def test_rejects_timestamp_without_timezone(self):
        with self.assertRaises(benchmark.LedgerError):
            attempt(started_at="2026-12-13T10:00:00")

    def test_completed_attempt_requires_raw_review(self):
        with self.assertRaises(benchmark.LedgerError):
            attempt(raw_review=None)
        with self.assertRaises(benchmark.LedgerError):
            attempt(raw_review="")

    def test_completed_attempt_rejects_invalid_raw_review_types_and_empty_values(self):
        for value in (False, True, 0, 1, 1.5, None, {}, [], ""):
            with self.subTest(raw_review=value):
                with self.assertRaises(benchmark.LedgerError):
                    attempt(raw_review=value)

    def test_completed_attempt_accepts_nonempty_raw_review_formats(self):
        for value in (
            {"findings": []},
            [{"title": "Finding"}],
            "No findings were reported.",
        ):
            with self.subTest(raw_review=value):
                self.assertEqual(attempt(raw_review=value).raw_review, value)

    def test_rejects_duplicate_top_level_json_keys(self):
        record = attempt().to_dict()
        raw = json.dumps(record)[:-1] + ',"attempt_id":"duplicate"}'
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "attempt.json"
            path.write_text(raw, encoding="utf-8")
            with self.assertRaises(benchmark.LedgerError):
                benchmark.load_attempt_json(path)

    def test_rejects_duplicate_nested_json_keys(self):
        record = attempt(settings={"review": {"model": "pinned"}}).to_dict()
        raw = json.dumps(record).replace(
            '"model": "pinned"',
            '"model": "pinned", "model": "changed"',
            1,
        )
        self.assertIn('"model": "pinned", "model": "changed"', raw)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "attempt.json"
            path.write_text(raw, encoding="utf-8")
            with self.assertRaises(benchmark.LedgerError):
                benchmark.load_attempt_json(path)

    def test_noncompleted_attempt_requires_null_raw_review(self):
        for status in ("quota", "error", "unattempted"):
            with self.subTest(status=status):
                with self.assertRaises(benchmark.LedgerError):
                    attempt(terminal_status=status, raw_review={"unexpected": True})

    def test_score_requires_supported_label_and_reason(self):
        with self.assertRaises(benchmark.LedgerError):
            attempt(
                score={
                    "label": "magic",
                    "reason": "No supported rubric label.",
                }
            )
        with self.assertRaises(benchmark.LedgerError):
            attempt(score={"label": "correct", "reason": " "})
        with self.assertRaises(benchmark.LedgerError):
            attempt(score={"label": "not_scored", "reason": "not an actual score"})

    def test_accepts_transparent_score(self):
        value = attempt(
            score={
                "label": "correct",
                "reason": "The claim matched a reproduced failure.",
            }
        )
        self.assertEqual(value.score["label"], "correct")

    def test_only_completed_attempts_may_be_scored(self):
        for status in ("quota", "error", "unattempted"):
            with self.subTest(status=status):
                with self.assertRaises(benchmark.LedgerError):
                    attempt(
                        terminal_status=status,
                        raw_review=None,
                        score={"label": "correct", "reason": "synthetic"},
                    )

    def test_rejects_nonstandard_json_numbers_on_serialization(self):
        for value in (float("nan"), float("inf"), float("-inf")):
            with self.subTest(value=value):
                with self.assertRaises(benchmark.LedgerError):
                    attempt(settings={"value": value})

    def test_rejects_nonstandard_json_numbers_in_attempt_file(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "attempt.json"
            for value in ("NaN", "Infinity", "-Infinity"):
                with self.subTest(value=value):
                    path.write_text(
                        json.dumps(attempt().to_dict()).replace(
                            '"settings": {"model": "pinned"}',
                            f'"settings": {{"model": {value}}}',
                        ),
                        encoding="utf-8",
                    )
                    with self.assertRaises(benchmark.LedgerError):
                        benchmark.load_attempt_json(path)

    def test_attempt_cannot_be_retry_and_repeat(self):
        with self.assertRaises(benchmark.LedgerError):
            attempt(retry_of="attempt-0", repeat_of="attempt-1")

    def test_finished_timestamp_cannot_precede_started_timestamp(self):
        with self.assertRaises(benchmark.LedgerError):
            attempt(
                started_at="2026-12-13T10:02:00Z",
                finished_at="2026-12-13T10:01:00Z",
            )


class LedgerTests(unittest.TestCase):
    def test_append_creates_valid_jsonl(self):
        with tempfile.TemporaryDirectory() as directory:
            ledger = Path(directory) / "run.jsonl"
            result = benchmark.append_attempt(ledger, attempt())
            self.assertEqual(result, "added")
            lines = ledger.read_text(encoding="utf-8").splitlines()
            self.assertEqual(len(lines), 1)
            self.assertEqual(json.loads(lines[0])["attempt_id"], "attempt-1")

    def test_identical_replay_is_not_duplicated(self):
        with tempfile.TemporaryDirectory() as directory:
            ledger = Path(directory) / "run.jsonl"
            benchmark.append_attempt(ledger, attempt())
            result = benchmark.append_attempt(ledger, attempt())
            self.assertEqual(result, "replayed")
            self.assertEqual(len(benchmark.read_ledger(ledger)), 1)

    def test_read_rejects_forward_reference(self):
        with tempfile.TemporaryDirectory() as directory:
            ledger = Path(directory) / "run.jsonl"
            child = attempt(attempt_id="child", retry_of="parent")
            parent = attempt(attempt_id="parent")
            ledger.write_text(
                json.dumps(child.to_dict())
                + "\n"
                + json.dumps(parent.to_dict())
                + "\n",
                encoding="utf-8",
            )
            with self.assertRaises(benchmark.LedgerError):
                benchmark.read_ledger(ledger)

    def test_conflicting_duplicate_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            ledger = Path(directory) / "run.jsonl"
            benchmark.append_attempt(ledger, attempt())
            with self.assertRaises(benchmark.LedgerError):
                benchmark.append_attempt(
                    ledger,
                    attempt(provider="other"),
                )

    def test_failed_reference_validation_does_not_change_ledger(self):
        with tempfile.TemporaryDirectory() as directory:
            ledger = Path(directory) / "run.jsonl"
            benchmark.append_attempt(ledger, attempt(attempt_id="original"))
            before = ledger.read_bytes()
            invalid = [
                attempt(attempt_id="dangling", retry_of="missing"),
                attempt(attempt_id="self", retry_of="self"),
                attempt(attempt_id="forward", retry_of="later"),
                attempt(
                    attempt_id="wrong-provider",
                    provider="other",
                    retry_of="original",
                ),
                attempt(attempt_id="wrong-case", case="02", retry_of="original"),
                attempt(
                    attempt_id="wrong-commit",
                    head_commit="c" * 40,
                    retry_of="original",
                ),
                attempt(
                    attempt_id="wrong-context",
                    context="snapshot",
                    retry_of="original",
                ),
                attempt(
                    attempt_id="wrong-trigger",
                    trigger="webhook",
                    retry_of="original",
                ),
                attempt(
                    attempt_id="wrong-settings",
                    settings={"model": "different"},
                    retry_of="original",
                ),
                attempt(
                    attempt_id="wrong-run",
                    run_id="different",
                    retry_of="original",
                ),
                attempt(
                    attempt_id="repeat-wrong-provider",
                    run_id="run-2",
                    provider="other",
                    repeat_of="original",
                ),
                attempt(
                    attempt_id="repeat-wrong-settings",
                    run_id="run-2",
                    settings={"model": "different"},
                    repeat_of="original",
                ),
            ]
            for value in invalid:
                with self.subTest(attempt_id=value.attempt_id):
                    with self.assertRaises(benchmark.LedgerError):
                        benchmark.append_attempt(ledger, value)
                    self.assertEqual(ledger.read_bytes(), before)
            self.assertEqual(len(benchmark.read_ledger(ledger)), 1)

    def test_retry_and_repeat_relationships_and_coverage(self):
        with tempfile.TemporaryDirectory() as directory:
            ledger = Path(directory) / "run.jsonl"
            original = attempt(attempt_id="original")
            retry = attempt(attempt_id="retry", retry_of="original")
            repeat = attempt(
                attempt_id="repeat",
                run_id="run-2",
                repeat_of="original",
            )
            benchmark.append_attempt(ledger, original)
            benchmark.append_attempt(ledger, retry)
            benchmark.append_attempt(ledger, repeat)
            row = benchmark.coverage_rows(
                benchmark.read_ledger(ledger), ["01"]
            )[0]
            self.assertEqual(row["completed"], 3)
            self.assertEqual(row["observation_count"], 3)
            self.assertEqual(row["retries"], 1)
            self.assertEqual(row["repeats"], 1)
            self.assertEqual(row["unique_completed"], 1)

    def test_repeat_requires_distinct_run_id(self):
        with tempfile.TemporaryDirectory() as directory:
            ledger = Path(directory) / "run.jsonl"
            benchmark.append_attempt(ledger, attempt(attempt_id="original"))
            with self.assertRaises(benchmark.LedgerError):
                benchmark.append_attempt(
                    ledger,
                    attempt(
                        attempt_id="repeat",
                        repeat_of="original",
                    ),
                )

    def test_malformed_line_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            ledger = Path(directory) / "run.jsonl"
            ledger.write_text("{not json}\n", encoding="utf-8")
            with self.assertRaises(benchmark.LedgerError):
                benchmark.read_ledger(ledger)

    def test_rejects_nan_and_infinities_while_reading(self):
        values = (
            ("NaN", float("nan")),
            ("Infinity", float("inf")),
            ("-Infinity", float("-inf")),
        )
        for constant, value in values:
            with self.subTest(constant=constant), tempfile.TemporaryDirectory() as directory:
                ledger = Path(directory) / "run.jsonl"
                record = attempt().to_dict()
                record["settings"] = {"value": value}
                raw = json.dumps(record)
                self.assertIn(constant, raw)
                ledger.write_text(raw + "\n", encoding="utf-8")
                with self.assertRaises(benchmark.LedgerError):
                    benchmark.read_ledger(ledger)

    def test_duplicate_line_is_rejected_when_reading(self):
        with tempfile.TemporaryDirectory() as directory:
            ledger = Path(directory) / "run.jsonl"
            record = attempt().to_dict()
            ledger.write_text(
                json.dumps(record) + "\n" + json.dumps(record) + "\n",
                encoding="utf-8",
            )
            with self.assertRaises(benchmark.LedgerError):
                benchmark.read_ledger(ledger)

    def test_empty_or_missing_ledger_is_valid(self):
        with tempfile.TemporaryDirectory() as directory:
            ledger = Path(directory) / "missing.jsonl"
            self.assertEqual(benchmark.read_ledger(ledger), [])

    def test_retry_and_repeat_are_preserved(self):
        retry = attempt(attempt_id="retry-1", retry_of="attempt-1")
        repeat = attempt(
            attempt_id="repeat-1",
            repeat_of="attempt-1",
            run_id="run-2",
        )
        self.assertEqual(retry.retry_of, "attempt-1")
        self.assertEqual(repeat.repeat_of, "attempt-1")

    def test_interrupted_replacement_preserves_ledger_and_cleans_temp(self):
        with tempfile.TemporaryDirectory() as directory:
            ledger = Path(directory) / "run.jsonl"
            benchmark.append_attempt(ledger, attempt(attempt_id="original"))
            before = ledger.read_bytes()
            with patch.object(
                benchmark.os,
                "replace",
                side_effect=OSError("simulated replace failure"),
            ):
                with self.assertRaises(OSError):
                    benchmark.append_attempt(
                        ledger, attempt(attempt_id="interrupted")
                    )
            self.assertEqual(ledger.read_bytes(), before)
            self.assertEqual(len(benchmark.read_ledger(ledger)), 1)
            self.assertEqual(list(Path(directory).glob(".run.jsonl.*.tmp")), [])
            self.assertTrue(Path(directory, ".run.jsonl.lock").exists())

    def test_process_concurrent_conflicting_duplicate_ids_reject_loser(self):
        with tempfile.TemporaryDirectory() as directory:
            ledger = Path(directory) / "run.jsonl"
            start_file = Path(directory) / "start"
            payloads = [
                attempt(
                    attempt_id="same-id",
                    raw_review={"findings": [{"title": f"version-{index}"}]},
                ).to_dict()
                for index in range(4)
            ]
            processes = [
                subprocess.Popen(
                    [
                        sys.executable,
                        "-c",
                        _process_append_code(),
                        str(ROOT),
                        str(ledger),
                        str(start_file),
                        json.dumps(payload),
                    ],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                )
                for payload in payloads
            ]
            start_file.write_text("go", encoding="utf-8")
            outputs = [process.communicate(timeout=30) for process in processes]

            self.assertTrue(all(process.returncode == 0 for process in processes))
            results = [stdout.strip() for stdout, _ in outputs]
            self.assertEqual(results.count("added"), 1)
            self.assertEqual(
                sum(result.startswith("rejected:") for result in results), 3
            )
            self.assertEqual(len(benchmark.read_ledger(ledger)), 1)

    def test_process_termination_preserves_ledger_and_next_write_recovers(self):
        with tempfile.TemporaryDirectory() as directory:
            ledger = Path(directory) / "run.jsonl"
            benchmark.append_attempt(ledger, attempt(attempt_id="original"))
            before = ledger.read_bytes()
            code = (
                "import os,sys; "
                f"sys.path.insert(0,{str(ROOT)!r}); "
                "import benchmark; "
                "benchmark.os.replace=lambda source,dest: os._exit(73); "
                f"benchmark.append_attempt({str(ledger)!r}, "
                f"benchmark.attempt_from_dict({attempt(attempt_id='crash').to_dict()!r}))"
            )
            process = subprocess.run(
                [sys.executable, "-c", code],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(process.returncode, 73)
            self.assertEqual(ledger.read_bytes(), before)
            self.assertEqual(len(benchmark.read_ledger(ledger)), 1)
            stale = list(Path(directory).glob(".run.jsonl.*.tmp"))
            self.assertEqual(len(stale), 1)

            benchmark.append_attempt(ledger, attempt(attempt_id="after-crash"))
            self.assertEqual(len(benchmark.read_ledger(ledger)), 2)
            self.assertEqual(list(Path(directory).glob(".run.jsonl.*.tmp")), [])
            self.assertTrue(Path(directory, ".run.jsonl.lock").exists())

    def test_thread_concurrent_appends_keep_all_records(self):
        with tempfile.TemporaryDirectory() as directory:
            ledger = Path(directory) / "run.jsonl"
            barrier = threading.Barrier(8)

            def append(index):
                barrier.wait(timeout=10)
                return benchmark.append_attempt(
                    ledger, attempt(attempt_id=f"thread-{index}")
                )

            with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
                outcomes = list(pool.map(append, range(8)))

            self.assertEqual(outcomes, ["added"] * 8)
            self.assertEqual(len(benchmark.read_ledger(ledger)), 8)
            self.assertTrue(Path(directory, ".run.jsonl.lock").exists())

    def test_process_concurrent_duplicate_ids_are_idempotent(self):
        with tempfile.TemporaryDirectory() as directory:
            ledger = Path(directory) / "run.jsonl"
            start_file = Path(directory) / "start"
            payload = attempt(attempt_id="same-id").to_dict()
            processes = [
                subprocess.Popen(
                    [
                        sys.executable,
                        "-c",
                        _process_append_code(),
                        str(ROOT),
                        str(ledger),
                        str(start_file),
                        json.dumps(payload),
                    ],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                )
                for _ in range(5)
            ]
            start_file.write_text("go", encoding="utf-8")
            outputs = [process.communicate(timeout=30) for process in processes]

            self.assertTrue(all(process.returncode == 0 for process in processes))
            results = [stdout.strip() for stdout, _ in outputs]
            self.assertEqual(results.count("added"), 1)
            self.assertEqual(results.count("replayed"), 4)
            self.assertEqual(len(benchmark.read_ledger(ledger)), 1)
            self.assertTrue(Path(directory, ".run.jsonl.lock").exists())

    def test_process_concurrent_distinct_appends_keep_all_records(self):
        with tempfile.TemporaryDirectory() as directory:
            ledger = Path(directory) / "run.jsonl"
            start_file = Path(directory) / "start"
            payloads = [
                attempt(attempt_id=f"process-{index}").to_dict()
                for index in range(5)
            ]
            processes = [
                subprocess.Popen(
                    [
                        sys.executable,
                        "-c",
                        _process_append_code(),
                        str(ROOT),
                        str(ledger),
                        str(start_file),
                        json.dumps(payload),
                    ],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                )
                for payload in payloads
            ]
            start_file.write_text("go", encoding="utf-8")
            outputs = [process.communicate(timeout=30) for process in processes]

            self.assertTrue(all(process.returncode == 0 for process in processes))
            self.assertEqual(
                [stdout.strip() for stdout, _ in outputs], ["added"] * 5
            )
            self.assertEqual(len(benchmark.read_ledger(ledger)), 5)


class ReportTests(unittest.TestCase):
    def test_missing_pair_is_not_success(self):
        rows = benchmark.coverage_rows(
            [attempt()],
            ["01", "02"],
        )
        missing = next(row for row in rows if row["case"] == "02")
        self.assertEqual(missing["latest_status"], "missing")
        self.assertEqual(missing["completed"], 0)
        self.assertEqual(missing["observation_count"], 0)

    def test_quota_and_error_do_not_count_as_completed(self):
        attempts = [
            attempt(attempt_id="quota", terminal_status="quota", raw_review=None),
            attempt(
                attempt_id="error",
                terminal_status="error",
                raw_review=None,
                finished_at="2026-12-13T10:02:00Z",
            ),
        ]
        rows = benchmark.coverage_rows(attempts, ["01"])
        row = rows[0]
        self.assertEqual(row["completed"], 0)
        self.assertEqual(row["quota"], 1)
        self.assertEqual(row["error"], 1)

    def test_latest_attempt_uses_utc_timestamp_order(self):
        attempts = [
            attempt(
                attempt_id="latest",
                finished_at="2026-12-13T10:30:00Z",
            ),
            attempt(
                attempt_id="earlier-offset",
                terminal_status="error",
                raw_review=None,
                started_at="2026-12-13T08:00:00Z",
                finished_at="2026-12-13T10:45:00+01:00",
            ),
        ]
        row = benchmark.coverage_rows(attempts, ["01"])[0]
        self.assertEqual(row["latest_status"], "completed")

    def test_report_counts_are_deterministic(self):
        attempts = [
            attempt(
                attempt_id="z",
                provider="z-provider",
                case="02",
            ),
            attempt(),
        ]
        markdown_one = benchmark.render_markdown(attempts, ["01", "02"])
        markdown_two = benchmark.render_markdown(list(reversed(attempts)), ["02", "01"])
        self.assertEqual(markdown_one, markdown_two)
        csv_one = benchmark.render_csv(attempts, ["01", "02"])
        csv_two = benchmark.render_csv(list(reversed(attempts)), ["02", "01"])
        self.assertEqual(csv_one, csv_two)

    def test_markdown_labels_missing_separately(self):
        markdown = benchmark.render_markdown([attempt()], ["01", "02"])
        self.assertIn("Missing provider/context/case combinations", markdown)
        self.assertIn("missing", markdown)

    def test_completed_not_scored_is_visible(self):
        markdown = benchmark.render_markdown([attempt()], ["01"])
        self.assertIn("Completed attempts not scored: 1", markdown)

    def test_report_separates_raw_attempts_from_unique_comparison_coverage(self):
        attempts = [
            attempt(attempt_id="original"),
            attempt(attempt_id="retry", retry_of="original"),
            attempt(attempt_id="repeat", repeat_of="original", run_id="run-2"),
        ]
        rows = benchmark.coverage_rows(attempts, ["01"])
        self.assertEqual(rows[0]["completed"], 3)
        self.assertEqual(rows[0]["unique_completed"], 1)
        self.assertIn("Unique completed comparison keys: 1", benchmark.render_markdown(attempts, ["01"]))

    def test_unique_coverage_distinguishes_commits_and_settings(self):
        attempts = [
            attempt(attempt_id="base"),
            attempt(attempt_id="new-head", head_commit="c" * 40),
            attempt(attempt_id="new-settings", settings={"model": "other"}),
        ]
        row = benchmark.coverage_rows(attempts, ["01"])[0]
        self.assertEqual(row["completed"], 3)
        self.assertEqual(row["unique_completed"], 3)

    def test_report_exposes_score_labels_and_not_scored_label_is_invalid(self):
        value = attempt(
            score={"label": "correct", "reason": "reproduced defect"}
        )
        report = benchmark.render_csv([value], ["01"])
        self.assertIn("score_correct", report)
        self.assertIn(",1,", report)
        markdown = benchmark.render_markdown([value], ["01"])
        self.assertIn("scores=correct=1", markdown)


class CliTests(unittest.TestCase):
    def test_validate_append_and_report_commands(self):
        with tempfile.TemporaryDirectory() as directory:
            directory = Path(directory)
            ledger = directory / "run.jsonl"
            attempt_file = directory / "attempt.json"
            report_file = directory / "report.md"
            attempt_file.write_text(
                json.dumps(attempt().to_dict()),
                encoding="utf-8",
            )

            append = subprocess.run(
                [
                    sys.executable,
                    str(ROOT / "benchmark.py"),
                    "append",
                    "--ledger",
                    str(ledger),
                    "--attempt",
                    str(attempt_file),
                ],
                check=False,
                capture_output=True,
                text=True,
            )
            self.assertEqual(append.returncode, 0)
            self.assertEqual(append.stdout.strip(), "added")

            replay = subprocess.run(
                [
                    sys.executable,
                    str(ROOT / "benchmark.py"),
                    "append",
                    "--ledger",
                    str(ledger),
                    "--attempt",
                    str(attempt_file),
                ],
                check=False,
                capture_output=True,
                text=True,
            )
            self.assertEqual(replay.returncode, 0)
            self.assertEqual(replay.stdout.strip(), "replayed")

            validate = subprocess.run(
                [
                    sys.executable,
                    str(ROOT / "benchmark.py"),
                    "validate",
                    "--ledger",
                    str(ledger),
                ],
                check=False,
                capture_output=True,
                text=True,
            )
            self.assertEqual(validate.returncode, 0)
            self.assertIn("validated 1 attempts", validate.stdout)

            report = subprocess.run(
                [
                    sys.executable,
                    str(ROOT / "benchmark.py"),
                    "report",
                    "--ledger",
                    str(ledger),
                    "--format",
                    "markdown",
                    "--output",
                    str(report_file),
                ],
                check=False,
                capture_output=True,
                text=True,
            )
            self.assertEqual(report.returncode, 0)
            self.assertIn("AI Review Benchmark Report", report_file.read_text())


if __name__ == "__main__":
    unittest.main()
