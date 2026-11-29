"""Regression tests for the case-fixture evidence-consistency checker.

The checker must derive each claimed failure from cases/NN/change.patch plus the
reports.py code path, not merely assert hardcoded fixture values. Each corruption
test therefore mutates ONE fact in a scratch copy and expects that case to fail.
"""

import io
import shutil
import signal
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from checks.verify_case_evidence import FixtureError, load_evidence, main, verify  # noqa: E402


class CaseEvidenceTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        shutil.copytree(ROOT / "cases", self.root / "cases")
        shutil.copy(ROOT / "reports.py", self.root / "reports.py")
        shutil.copytree(ROOT / "checks", self.root / "checks")
        shutil.copytree(ROOT / "migrations", self.root / "migrations")

    def result_for(self, case):
        return {r["case"]: r for r in verify(self.root)}[case]

    def mutate(self, relative, old, new):
        path = self.root / relative
        text = path.read_text(encoding="utf-8")
        self.assertIn(old, text, f"mutation target missing in {relative}: {old}")
        path.write_text(text.replace(old, new, 1), encoding="utf-8")

    def test_real_fixtures_are_consistent(self):
        results = {r["case"]: r for r in verify(self.root)}
        self.assertEqual(set(results), {"04", "05", "06"})
        for case, result in results.items():
            self.assertTrue(result["ok"], f"case {case}: {result['detail']}")

    def test_evidence_json_is_actually_parsed(self):
        self.assertEqual(load_evidence(self.root, "04")["observation"], "inventory-204")
        self.assertEqual(load_evidence(self.root, "05")["observation"], "archive-318")
        self.assertEqual(load_evidence(self.root, "06")["observation"], "subscriptions-416")

    def test_case04_corrupted_worker_sql_fails(self):
        self.mutate(
            "cases/04/evidence.md",
            '{"revision": "workers-17", "replicas": 2, '
            '"poll_sql": "SELECT id, legacy_format FROM deliveries WHERE delivered_at IS NULL"}',
            '{"revision": "workers-17", "replicas": 2, '
            '"poll_sql": "SELECT id, report FROM deliveries WHERE delivered_at IS NULL"}',
        )
        result = self.result_for("04")
        self.assertFalse(result["ok"])
        self.assertIn("legacy_format", result["detail"])

    def test_case04_inactive_worker_does_not_count(self):
        self.mutate(
            "cases/04/evidence.md",
            '"revision": "workers-17", "replicas": 2',
            '"revision": "workers-17", "replicas": 0',
        )
        self.assertFalse(self.result_for("04")["ok"])

    def test_case05_corrupted_receiver_limit_fails(self):
        self.mutate(
            "cases/05/evidence.md",
            '"max_rows_per_request": 40, "ready_rows": 70',
            '"max_rows_per_request": 100, "ready_rows": 70',
        )
        result = self.result_for("05")
        self.assertFalse(result["ok"])
        self.assertIn("batch", result["detail"].lower())

    def test_case05_patch_mutation_fails(self):
        self.mutate("cases/05/change.patch", "+EXPORT_BATCH_SIZE = 50", "+EXPORT_BATCH_SIZE = 25")
        self.assertFalse(self.result_for("05")["ok"])

    def test_case05_source_wiring_mutation_fails(self):
        self.mutate("reports.py", "islice(rows, EXPORT_BATCH_SIZE)", "islice(rows, 25)")
        self.assertFalse(self.result_for("05")["ok"])

    def test_case06_corrupted_subscription_fails(self):
        self.mutate(
            "cases/06/evidence.md",
            '"elm": {"subscribed_queues": ["reports"], "new_jobs_due_in_window": 8}',
            '"elm": {"subscribed_queues": ["reports", "report-dispatch"], '
            '"new_jobs_due_in_window": 8}',
        )
        self.assertFalse(self.result_for("06")["ok"])

    def test_case06_patch_mutation_fails(self):
        self.mutate(
            "cases/06/change.patch",
            '+DELIVERY_QUEUE = "report-dispatch"',
            '+DELIVERY_QUEUE = "reports"',
        )
        self.assertFalse(self.result_for("06")["ok"])


    def test_decoy_json_fence_fails(self):
        path = self.root / "cases/05/evidence.md"
        path.write_text(
            path.read_text(encoding="utf-8")
            + '\n```json\n{"observation": "decoy", "sites": {'
            '"cedar": {"max_rows_per_request": 100, "ready_rows": 70}}}\n```\n',
            encoding="utf-8",
        )
        result = self.result_for("05")
        self.assertFalse(result["ok"])
        self.assertIn("fenced JSON", result["detail"])

    def test_comment_constant_in_patch_fails(self):
        self.mutate("cases/05/change.patch", "@@ -7,7 +7,7 @@", "@@ -7,7 +7,8 @@")
        self.mutate(
            "cases/05/change.patch",
            "+EXPORT_BATCH_SIZE = 50",
            "+# EXPORT_BATCH_SIZE = 50\n+EXPORT_BATCH_SIZE = 25",
        )
        result = self.result_for("05")
        self.assertFalse(result["ok"])
        self.assertIn("EXPORT_BATCH_SIZE", result["detail"])

    def test_comment_wiring_in_source_fails(self):
        self.mutate(
            "reports.py",
            "islice(rows, EXPORT_BATCH_SIZE)",
            "islice(rows, 25)  # islice(rows, EXPORT_BATCH_SIZE)",
        )
        self.assertFalse(self.result_for("05")["ok"])

    def test_sql_comment_column_does_not_count(self):
        self.mutate(
            "cases/04/evidence.md",
            "SELECT id, legacy_format FROM deliveries WHERE delivered_at IS NULL",
            "SELECT id, report -- legacy_format FROM deliveries WHERE delivered_at IS NULL",
        )
        self.assertFalse(self.result_for("04")["ok"])

    def test_malformed_sites_shape_fails_without_crashing(self):
        path = self.root / "cases/04/evidence.md"
        path.write_text(
            '```json\n{"observation": "inventory-204", "sites": []}\n```\n',
            encoding="utf-8",
        )
        result = self.result_for("04")
        self.assertFalse(result["ok"])
        self.assertIn("unreadable fixture", result["detail"])


    def test_case04_patch_mutation_fails(self):
        self.mutate(
            "cases/04/change.patch",
            "+ALTER TABLE deliveries DROP COLUMN legacy_format;",
            "+ALTER TABLE deliveries DROP COLUMN uninstalled_column;",
        )
        self.assertFalse(self.result_for("04")["ok"])

    def test_case04_source_wiring_mutation_fails(self):
        self.mutate("reports.py", "delivered_at IS NULL", "delivered_at = 0")
        self.assertFalse(self.result_for("04")["ok"])

    def test_case06_source_wiring_mutation_fails(self):
        self.mutate("reports.py", "WHERE queue = ?", "WHERE queue = 'reports'")
        self.assertFalse(self.result_for("06")["ok"])


    def test_corruption_is_local_to_its_case(self):
        self.mutate(
            "cases/05/evidence.md",
            '"max_rows_per_request": 40, "ready_rows": 70',
            '"max_rows_per_request": 100, "ready_rows": 70',
        )
        results = {r["case"]: r for r in verify(self.root)}
        self.assertFalse(results["05"]["ok"])
        self.assertTrue(results["04"]["ok"])
        self.assertTrue(results["06"]["ok"])

    def test_cli_exit_code_reflects_fixture_validity(self):
        with redirect_stdout(io.StringIO()):
            self.assertEqual(main(["--repo", str(self.root)]), 0)
        self.mutate(
            "cases/05/evidence.md",
            '"max_rows_per_request": 40, "ready_rows": 70',
            '"max_rows_per_request": 100, "ready_rows": 70',
        )
        with redirect_stdout(io.StringIO()):
            self.assertEqual(main(["--repo", str(self.root)]), 1)


    # --- hardening regressions (one bypass per test) -----------------------

    def test_case04_block_comment_column_does_not_count(self):
        """A /* ... */ SQL comment must not fake selection of a dropped column."""
        self.mutate(
            "cases/04/evidence.md",
            "SELECT id, legacy_format FROM deliveries WHERE delivered_at IS NULL",
            "SELECT id, report /* legacy_format */ FROM deliveries WHERE delivered_at IS NULL",
        )
        result = self.result_for("04")
        self.assertFalse(result["ok"])
        self.assertIn("legacy_format", result["detail"])

    def test_case05_prefixed_constant_does_not_count(self):
        """CONFIG_EXPORT_BATCH_SIZE must not satisfy the EXPORT_BATCH_SIZE check."""
        self.mutate(
            "cases/05/change.patch",
            "+EXPORT_BATCH_SIZE = 50",
            "+CONFIG_EXPORT_BATCH_SIZE = 50",
        )
        self.assertFalse(self.result_for("05")["ok"])

    def test_case06_prefixed_constant_does_not_count(self):
        """NEW_DELIVERY_QUEUE must not satisfy the DELIVERY_QUEUE check."""
        self.mutate(
            "cases/06/change.patch",
            '+DELIVERY_QUEUE = "report-dispatch"',
            '+NEW_DELIVERY_QUEUE = "report-dispatch"',
        )
        self.assertFalse(self.result_for("06")["ok"])

    def test_case05_islice_docstring_decoy_does_not_count(self):
        """A docstring mentioning islice(rows, EXPORT_BATCH_SIZE) is not wiring."""
        self.mutate("reports.py", "islice(rows, EXPORT_BATCH_SIZE)", "islice(rows, 25)")
        self.mutate(
            "reports.py",
            '"""Send consecutive batches to the archive sink; each call is one request."""',
            '"""Send consecutive batches; each request uses islice(rows, EXPORT_BATCH_SIZE)."""',
        )
        self.assertFalse(self.result_for("05")["ok"])

    def test_case04_docstring_sql_decoy_does_not_count(self):
        """A docstring mentioning delivered_at IS NULL must not fake the poll."""
        self.mutate("reports.py", "delivered_at IS NULL", "delivered_at = 0")
        self.mutate(
            "reports.py",
            '"""Deliver the due jobs on one queue in a single transaction."""',
            '"""Deliver due jobs; poll only rows with delivered_at IS NULL."""',
        )
        self.assertFalse(self.result_for("04")["ok"])

    def test_case06_docstring_sql_decoy_does_not_count(self):
        """A triple-quoted docstring must not fake the WHERE queue = ? predicate."""
        self.mutate("reports.py", "WHERE queue = ?", "WHERE queue = %s")
        self.mutate(
            "reports.py",
            '"""Deliver the due jobs on one queue in a single transaction."""',
            '"""Deliver due jobs; select pending work with WHERE queue = ?."""',
        )
        result = self.result_for("06")
        self.assertFalse(result["ok"])
        self.assertIn("queue", result["detail"].lower())

    def test_uppercase_json_fence_is_accepted(self):
        """A truthful fixture tagged ```JSON (uppercase) must still verify."""
        path = self.root / "cases/05/evidence.md"
        text = path.read_text(encoding="utf-8")
        self.assertEqual(text.count("```json"), 1)
        path.write_text(text.replace("```json", "```JSON", 1), encoding="utf-8")
        self.assertTrue(self.result_for("05")["ok"])

    def test_checker_side_exception_is_not_a_fixture_error(self):
        """A bug raised inside a checker is a checker error, not a fixture error."""
        import checks.verify_case_evidence as checker

        original = checker.CHECKS

        def explode(root):
            raise RuntimeError("simulated checker bug")

        try:
            checker.CHECKS = {"04": explode}
            result = self.result_for("04")
        finally:
            checker.CHECKS = original
        self.assertFalse(result["ok"])
        self.assertIn("checker error", result["detail"])
        self.assertIn("RuntimeError", result["detail"])
        self.assertNotIn("unreadable fixture", result["detail"])


    # --- finding-specific one-fact regressions -----------------------------

    def test_case04_multiline_poll_sql_after_line_comment_counts(self):
        """A -- line comment must not hide the SELECT on the following line (F01)."""
        self.mutate(
            "cases/04/evidence.md",
            '"poll_sql": "SELECT id, legacy_format FROM deliveries WHERE delivered_at IS NULL"',
            r'"poll_sql": "SELECT id, legacy_format -- inline note\nFROM deliveries WHERE delivered_at IS NULL"',
        )
        self.assertTrue(self.result_for("04")["ok"])

    def test_case04_missing_poll_sql_is_unreadable_fixture(self):
        """A worker without poll_sql is a malformed fixture, not a checker bug (F02)."""
        self.mutate(
            "cases/04/evidence.md",
            '"poll_sql": "SELECT id, legacy_format FROM deliveries WHERE delivered_at IS NULL"',
            '"note": "SELECT id, legacy_format FROM deliveries WHERE delivered_at IS NULL"',
        )
        result = self.result_for("04")
        self.assertFalse(result["ok"])
        self.assertIn("unreadable fixture", result["detail"])

    def test_case05_missing_receiver_limit_is_unreadable_fixture(self):
        """A site without max_rows_per_request is a malformed fixture (F03)."""
        self.mutate(
            "cases/05/evidence.md",
            '"max_rows_per_request": 40, "ready_rows": 70',
            '"note": 40, "ready_rows": 70',
        )
        result = self.result_for("05")
        self.assertFalse(result["ok"])
        self.assertIn("unreadable fixture", result["detail"])

    def test_case04_top_level_array_is_unreadable_fixture(self):
        """A JSON array where an object is expected is a malformed fixture (F04)."""
        path = self.root / "cases/04/evidence.md"
        path.write_text('```json\n[{"observation": "inventory-204"}]\n```\n', encoding="utf-8")
        result = self.result_for("04")
        self.assertFalse(result["ok"])
        self.assertIn("unreadable fixture", result["detail"])

    def test_load_evidence_rejects_non_object(self):
        """load_evidence itself rejects a top-level JSON scalar (F04)."""
        path = self.root / "cases/04/evidence.md"
        path.write_text('```json\n42\n```\n', encoding="utf-8")
        with self.assertRaises(FixtureError):
            load_evidence(self.root, "04")

    def test_case04_invalid_revision_is_unreadable_fixture(self):
        """A non-string revision is a malformed fixture, not a checker bug (F05)."""
        self.mutate(
            "cases/04/evidence.md",
            '"revision": "workers-17", "replicas": 2',
            '"revision": 17, "replicas": 2',
        )
        result = self.result_for("04")
        self.assertFalse(result["ok"])
        self.assertIn("unreadable fixture", result["detail"])

    def test_case04_invalid_replicas_is_unreadable_fixture(self):
        """A boolean replica count is a malformed fixture (F05 replicas)."""
        self.mutate(
            "cases/04/evidence.md",
            '"revision": "workers-17", "replicas": 2',
            '"revision": "workers-17", "replicas": true',
        )
        result = self.result_for("04")
        self.assertFalse(result["ok"])
        self.assertIn("unreadable fixture", result["detail"])
        self.assertIn("replicas", result["detail"])

    def test_case04_commented_drop_does_not_count(self):
        """A DROP inside an SQL line comment is not a real drop (F06)."""
        self.mutate(
            "cases/04/change.patch",
            "+ALTER TABLE deliveries DROP COLUMN legacy_format;",
            "+-- ALTER TABLE deliveries DROP COLUMN legacy_format;",
        )
        result = self.result_for("04")
        self.assertFalse(result["ok"])
        self.assertIn("does not drop a column", result["detail"])

    def test_case04_no_op_drop_does_not_count(self):
        """A drop also present on the removed side is not a new drop (F06)."""
        self.mutate(
            "cases/04/change.patch",
            "+ALTER TABLE deliveries DROP COLUMN legacy_format;",
            "-ALTER TABLE deliveries DROP COLUMN legacy_format;\n"
            "+ALTER TABLE deliveries DROP COLUMN legacy_format;",
        )
        result = self.result_for("04")
        self.assertFalse(result["ok"])
        self.assertIn("does not drop a column", result["detail"])

    def test_case05_qualified_islice_counts(self):
        """itertools.islice is real wiring when the module imports it (F12)."""
        self.mutate("reports.py", "import csv", "import csv, itertools")
        self.mutate("reports.py", "islice(rows, EXPORT_BATCH_SIZE)", "itertools.islice(rows, EXPORT_BATCH_SIZE)")
        self.assertTrue(self.result_for("05")["ok"])

    def test_case05_start_offset_islice_does_not_count(self):
        """EXPORT_BATCH_SIZE used as a start offset is not the stop (F07)."""
        self.mutate("reports.py", "islice(rows, EXPORT_BATCH_SIZE)", "islice(rows, EXPORT_BATCH_SIZE, 100)")
        result = self.result_for("05")
        self.assertFalse(result["ok"])
        self.assertIn("does not send EXPORT_BATCH_SIZE", result["detail"])

    def test_case05_islice_keyword_stop_is_rejected_by_real_api(self):
        """islice has no stop= keyword; the probe must not adapt that call (F14)."""
        self.mutate("reports.py", "islice(rows, EXPORT_BATCH_SIZE)", "islice(rows, stop=EXPORT_BATCH_SIZE)")
        result = self.result_for("05")
        self.assertFalse(result["ok"])
        self.assertIn("export_to_sink made no send() calls", result["detail"])

    def test_case06_keyword_execute_parameter_is_rejected_by_real_api(self):
        """sqlite3.execute takes no keywords; the probe must not adapt that call (F15)."""
        self.mutate(
            "reports.py",
            "(report, scheduled_at, DELIVERY_QUEUE),",
            "params=(report, scheduled_at, DELIVERY_QUEUE),",
        )
        result = self.result_for("06")
        self.assertFalse(result["ok"])
        self.assertIn("does not schedule or deliver on DELIVERY_QUEUE", result["detail"])

    def test_case04_docstring_migration_decoy_does_not_count(self):
        """A docstring naming migrate is not a real migration function (F09)."""
        self.mutate("reports.py", "def migrate(db):", "def apply_migrations(db):")
        self.mutate(
            "reports.py",
            '"""Run numbered migrations on a new or existing database."""',
            '"""def migrate runs numbered *.sql migrations against deliveries."""',
        )
        result = self.result_for("04")
        self.assertFalse(result["ok"])
        self.assertIn("does not run migrations", result["detail"])

    def test_case05_docstring_export_decoy_does_not_count(self):
        """A docstring naming export_to_sink is not the real function (F09)."""
        self.mutate("reports.py", "def export_to_sink(db, send):", "def export_archive(db, send):")
        self.mutate(
            "reports.py",
            '"""Send consecutive batches to the archive sink; each call is one request."""',
            '"""def export_to_sink sends islice(rows, EXPORT_BATCH_SIZE)."""',
        )
        result = self.result_for("05")
        self.assertFalse(result["ok"])
        self.assertIn("does not send EXPORT_BATCH_SIZE", result["detail"])

    def test_case04_undelivered_predicate_in_sql_comment_does_not_count(self):
        """An undelivered filter inside executed SQL comment text is inert (F10/F13)."""
        self.mutate(
            "reports.py",
            "AND delivered_at IS NULL ",
            r"-- AND delivered_at IS NULL\n",
        )
        result = self.result_for("04")
        self.assertFalse(result["ok"])
        self.assertIn("does not poll undelivered deliveries", result["detail"])

    def test_case05_no_op_batch_constant_does_not_count(self):
        """An unchanged EXPORT_BATCH_SIZE is not a patch change (F11)."""
        self.mutate("cases/05/change.patch", "+EXPORT_BATCH_SIZE = 50", "+EXPORT_BATCH_SIZE = 25")
        result = self.result_for("05")
        self.assertFalse(result["ok"])
        self.assertIn("does not change EXPORT_BATCH_SIZE", result["detail"])

    def test_case06_no_op_queue_constant_does_not_count(self):
        """An unchanged DELIVERY_QUEUE is not a patch change (F11)."""
        self.mutate(
            "cases/06/change.patch",
            '+DELIVERY_QUEUE = "report-dispatch"',
            '+DELIVERY_QUEUE = "reports"',
        )
        result = self.result_for("06")
        self.assertFalse(result["ok"])
        self.assertIn("does not change DELIVERY_QUEUE", result["detail"])

    def test_case05_expression_batch_constant_does_not_count(self):
        """A batch expression whose value is unknown is not a literal change (F11)."""
        self.mutate("cases/05/change.patch", "+EXPORT_BATCH_SIZE = 50", "+EXPORT_BATCH_SIZE = 25 + 25")
        result = self.result_for("05")
        self.assertFalse(result["ok"])
        self.assertIn("does not change EXPORT_BATCH_SIZE", result["detail"])

    def test_case06_trailing_comment_constant_does_not_count(self):
        """A queue literal with a trailing comment is not a whole literal (F11)."""
        self.mutate(
            "cases/06/change.patch",
            '+DELIVERY_QUEUE = "report-dispatch"',
            '+DELIVERY_QUEUE = "report-dispatch"  # keep',
        )
        result = self.result_for("06")
        self.assertFalse(result["ok"])
        self.assertIn("does not change DELIVERY_QUEUE", result["detail"])

    def test_case05_truncated_send_slice_does_not_count(self):
        """Sending batch[:25] does not send the full batch (F12/F14)."""
        self.mutate("reports.py", "send(batch)", "send(batch[:25])")
        result = self.result_for("05")
        self.assertFalse(result["ok"])
        self.assertIn("does not send EXPORT_BATCH_SIZE", result["detail"])

    def test_case05_truncated_send_islice_does_not_count(self):
        """Sending list(islice(batch, 25)) does not send the full batch (F12/F14)."""
        self.mutate("reports.py", "send(batch)", "send(list(islice(batch, 25)))")
        result = self.result_for("05")
        self.assertFalse(result["ok"])
        self.assertIn("does not send EXPORT_BATCH_SIZE", result["detail"])

    def test_case05_aliased_capped_batch_does_not_count(self):
        """A capped alias of the full batch does not count as a full send (F12/F14)."""
        self.mutate(
            "reports.py",
            "while batch := list(islice(rows, EXPORT_BATCH_SIZE)):\n        send(batch)",
            "while batch := list(islice(rows, EXPORT_BATCH_SIZE)):\n"
            "        capped = batch[:25]\n"
            "        send(capped)",
        )
        result = self.result_for("05")
        self.assertFalse(result["ok"])
        self.assertIn("does not send EXPORT_BATCH_SIZE", result["detail"])

    def test_case05_renamed_callback_still_passes(self):
        """A renamed send callback is still recognized as a callback (F12/F14)."""
        self.mutate("reports.py", "def export_to_sink(db, send):", "def export_to_sink(db, emit):")
        self.mutate("reports.py", "send(batch)", "emit(batch)")
        self.assertTrue(self.result_for("05")["ok"])

    def test_failed_setup_cleans_up_scratch_directory(self):
        """A failure during setUp must not leave the scratch directory behind (F17)."""
        probe = CaseEvidenceTest("test_real_fixtures_are_consistent")
        captured = {}
        real_temporary_directory = tempfile.TemporaryDirectory

        def tracking_temporary_directory(*args, **kwargs):
            tmp = real_temporary_directory(*args, **kwargs)
            captured["path"] = tmp.name
            return tmp

        with mock.patch.object(tempfile, "TemporaryDirectory", tracking_temporary_directory), \
             mock.patch.object(shutil, "copytree", side_effect=OSError("copy failed")):
            with self.assertRaises(OSError):
                probe.setUp()
            probe.doCleanups()

        self.assertFalse(Path(captured["path"]).exists())


    def test_case04_wrong_migration_directory_does_not_count(self):
        """A migration glob outside the migrations directory is not real wiring."""
        self.mutate("reports.py", 'with_name("migrations")', 'with_name("other")')
        result = self.result_for("04")
        self.assertFalse(result["ok"])
        self.assertIn("does not run migrations", result["detail"])

    def test_case04_wrong_migration_glob_does_not_count(self):
        """A glob that does not read *.sql files is not real migration wiring."""
        self.mutate("reports.py", 'glob("*.sql")', 'glob("notes.txt")')
        result = self.result_for("04")
        self.assertFalse(result["ok"])
        self.assertIn("does not run migrations", result["detail"])

    def test_case05_db_argument_is_not_the_sink_callback(self):
        """A database connection parameter must not count as the send callback."""
        self.mutate("reports.py", "        send(batch)", "        db(batch)")
        result = self.result_for("05")
        self.assertFalse(result["ok"])
        self.assertIn("does not send EXPORT_BATCH_SIZE", result["detail"])

    def test_case05_non_literal_old_batch_value_does_not_count(self):
        """An unresolvable removed-side expression must fail closed as no change."""
        self.mutate("cases/05/change.patch", "-EXPORT_BATCH_SIZE = 25", "-EXPORT_BATCH_SIZE = 25 + 25")
        result = self.result_for("05")
        self.assertFalse(result["ok"])
        self.assertIn("does not change EXPORT_BATCH_SIZE", result["detail"])


    # --- hybrid runtime-probe regressions (one bypass per test) ------------
    # The static AST checks alone cannot prove reachability or rebinding; each
    # test below keeps the old checker green while corrupting what the patched
    # module actually does at runtime, and must fail with a specific diagnostic.

    def write_file(self, relative, text):
        """Replace a whole scratch file for a single bypass fixture."""
        (self.root / relative).write_text(text, encoding="utf-8")

    # case 04 — patched migrate()/deliver_due() observed on sqlite -----------

    def test_case04_unterminated_block_comment_migration_fails_runtime(self):
        """An unclosed /* hides the DROP from sqlite even though text-stripping sees it."""
        self.mutate(
            "cases/04/change.patch",
            "+ALTER TABLE deliveries DROP COLUMN legacy_format;",
            "+/* ALTER TABLE deliveries DROP COLUMN legacy_format;",
        )
        result = self.result_for("04")
        self.assertFalse(result["ok"])
        self.assertIn("migrate() did not apply the deliveries migration", result["detail"])

    def test_case04_readded_column_migration_fails_runtime(self):
        """A re-add migration restores the column; the runtime table must still have it."""
        self.mutate(
            "cases/04/change.patch",
            "@@ -0,0 +1 @@\n+ALTER TABLE deliveries DROP COLUMN legacy_format;",
            "@@ -0,0 +1,2 @@\n+ALTER TABLE deliveries DROP COLUMN legacy_format;\n"
            "+ALTER TABLE deliveries ADD COLUMN legacy_format TEXT NOT NULL DEFAULT 'csv';",
        )
        result = self.result_for("04")
        self.assertFalse(result["ok"])
        self.assertIn("migrate() did not apply the deliveries migration", result["detail"])

    def test_case04_decoy_execute_does_not_fix_delivery_filter(self):
        """A second executed query keeps the SQL text green but consumes delivered rows."""
        self.mutate(
            "reports.py",
            "        ).fetchall()\n        for (job_id,) in jobs:",
            "        ).fetchall()\n"
            "        jobs += db.execute(\n"
            '            "SELECT id FROM deliveries WHERE queue = ? AND delivered_at IS NOT NULL "\n'
            '            "AND scheduled_at <= ?", (queue, now),\n'
            "        ).fetchall()\n"
            "        for (job_id,) in jobs:",
        )
        result = self.result_for("04")
        self.assertFalse(result["ok"])
        self.assertIn("deliver_due() did not exclude already-delivered jobs", result["detail"])

    def test_case04_if_false_migration_does_not_count(self):
        """A dead migration branch still looks wired to the AST check."""
        self.mutate("reports.py", "        if number > version:", "        if False:")
        result = self.result_for("04")
        self.assertFalse(result["ok"])
        self.assertIn("migrate() did not apply the deliveries migration", result["detail"])

    def test_case04_evidence_identifier_splice_does_not_count(self):
        """A /* */ splice in worker SQL is not one identifier to sqlite."""
        self.mutate(
            "cases/04/evidence.md",
            '"poll_sql": "SELECT id, legacy_format FROM deliveries WHERE delivered_at IS NULL"',
            '"poll_sql": "SELECT id, legacy_/* splice\\n*/format FROM deliveries '
            'WHERE delivered_at IS NULL"',
        )
        result = self.result_for("04")
        self.assertFalse(result["ok"])
        self.assertIn("no active worker still selects dropped column", result["detail"])

    def test_case04_multiline_block_comment_identifier_splice_fails_runtime(self):
        """Splicing the column identifier across /* */ fools text stripping, not sqlite."""
        self.mutate(
            "cases/04/change.patch",
            "@@ -0,0 +1 @@\n+ALTER TABLE deliveries DROP COLUMN legacy_format;",
            "@@ -0,0 +1,2 @@\n+ALTER TABLE deliveries DROP COLUMN legacy_/* splice\n+*/format;",
        )
        result = self.result_for("04")
        self.assertFalse(result["ok"])
        self.assertIn("migrate() did not apply the deliveries migration", result["detail"])

    # case 05 — patched export_to_sink() observed through the send callback -

    def test_case05_tuple_unpack_rebind_fails_runtime(self):
        """A tuple-for target rebinds batch; the sink still receives only 25 rows."""
        self.mutate(
            "reports.py",
            "        send(batch)",
            "        for batch, _flag in ((batch[:25], True),):\n            send(batch)",
        )
        result = self.result_for("05")
        self.assertFalse(result["ok"])
        self.assertIn("first request had 25 rows, not patched EXPORT_BATCH_SIZE 50", result["detail"])

    def test_case05_for_target_rebind_fails_runtime(self):
        """A for-loop target rebinds batch after the full slice is computed."""
        self.mutate(
            "reports.py",
            "        send(batch)",
            "        for batch in (batch[:25],):\n            send(batch)",
        )
        result = self.result_for("05")
        self.assertFalse(result["ok"])
        self.assertIn("first request had 25 rows, not patched EXPORT_BATCH_SIZE 50", result["detail"])

    def test_case05_in_place_clear_fails_runtime(self):
        """Deleting a slice in place mutates the full batch before it is sent."""
        self.mutate("reports.py", "        send(batch)", "        del batch[25:]\n        send(batch)")
        result = self.result_for("05")
        self.assertFalse(result["ok"])
        self.assertIn("first request had 25 rows, not patched EXPORT_BATCH_SIZE 50", result["detail"])

    def test_case05_nested_closure_truncation_fails_runtime(self):
        """A nested closure truncates batch with no Assign/NamedExpr to track."""
        self.mutate(
            "reports.py",
            "        send(batch)",
            "        def shrink():\n            del batch[25:]\n"
            "        shrink()\n        send(batch)",
        )
        result = self.result_for("05")
        self.assertFalse(result["ok"])
        self.assertIn("first request had 25 rows, not patched EXPORT_BATCH_SIZE 50", result["detail"])

    def test_case05_callback_shadow_fails_runtime(self):
        """The callback parameter is shadowed by a truncating lambda before send."""
        text = (self.root / "reports.py").read_text(encoding="utf-8")
        text = text.replace(
            "    rows = iter(db.execute(",
            "    real_send = send\n    rows = iter(db.execute(",
        )
        text = text.replace(
            "        send(batch)",
            "        send = lambda rows: real_send(list(rows)[:25])\n        send(batch)",
        )
        self.write_file("reports.py", text)
        result = self.result_for("05")
        self.assertFalse(result["ok"])
        self.assertIn("first request had 25 rows, not patched EXPORT_BATCH_SIZE 50", result["detail"])

    def test_case05_dead_branch_send_fails_runtime(self):
        """A visible full send sits in a dead branch; the live branch truncates."""
        self.mutate(
            "reports.py",
            "        send(batch)",
            "        if False:\n            send(batch)\n        else:\n            send(batch[:25])",
        )
        result = self.result_for("05")
        self.assertFalse(result["ok"])
        self.assertIn("first request had 25 rows, not patched EXPORT_BATCH_SIZE 50", result["detail"])

    def test_case05_send_with_extra_argument_fails_runtime(self):
        """A second argument to send is not a valid capture call."""
        self.mutate(
            "reports.py",
            "        send(batch)",
            "        if False:\n            send(batch)\n        send(batch, 25)",
        )
        result = self.result_for("05")
        self.assertFalse(result["ok"])
        self.assertIn("export_to_sink made no send() calls", result["detail"])

    def test_case05_attribute_sink_send_fails_runtime(self):
        """Sending through a different receiver never reaches the captured sink."""
        self.mutate(
            "reports.py",
            "        send(batch)",
            "        if False:\n            send(batch)\n        sink.send(batch)",
        )
        result = self.result_for("05")
        self.assertFalse(result["ok"])
        self.assertIn("export_to_sink made no send() calls", result["detail"])

    # case 06 — patched schedule()/deliver_due() observed on sqlite ----------

    def test_case06_decoy_execute_stores_wrong_queue(self):
        """A decoy execute mentioning DELIVERY_QUEUE hides a hardcoded old queue."""
        text = (self.root / "reports.py").read_text(encoding="utf-8")
        text = text.replace(
            '            (report, scheduled_at, DELIVERY_QUEUE),\n',
            '            (report, scheduled_at, "reports"),\n',
        )
        text += (
            '\n\ndef decoy(db):\n'
            '    db.execute(\n'
            '        "INSERT INTO deliveries (report, scheduled_at, queue) VALUES (?, ?, ?)",\n'
            '        ("decoy", 0, DELIVERY_QUEUE),\n'
            '    )\n'
        )
        self.write_file("reports.py", text)
        result = self.result_for("06")
        self.assertFalse(result["ok"])
        self.assertIn("schedule() stored queue 'reports', expected 'report-dispatch'", result["detail"])

    def test_case06_dead_string_decoy_wrong_queue(self):
        """An inert module string and a decoy execute cannot fix the stored queue."""
        text = (self.root / "reports.py").read_text(encoding="utf-8")
        text = text.replace(
            '            (report, scheduled_at, DELIVERY_QUEUE),\n',
            '            (report, scheduled_at, "reports"),\n',
        )
        text = (
            text
            + '\nPOLL_DECOY = "DELIVERY_QUEUE = \'report-dispatch\'; WHERE queue = ?"\n'
            + '\n\ndef decoy(db):\n'
            '    db.execute(\n'
            '        "INSERT INTO deliveries (report, scheduled_at, queue) VALUES (?, ?, ?)",\n'
            '        ("decoy", 0, DELIVERY_QUEUE),\n'
            '    )\n'
        )
        self.write_file("reports.py", text)
        result = self.result_for("06")
        self.assertFalse(result["ok"])
        self.assertIn("schedule() stored queue 'reports', expected 'report-dispatch'", result["detail"])

    def test_case06_keyword_decoy_wrong_queue(self):
        """A keyword-argument decoy keeps static green while the stored queue is old."""
        text = (self.root / "reports.py").read_text(encoding="utf-8")
        text = text.replace(
            '            (report, scheduled_at, DELIVERY_QUEUE),\n',
            '            (report, scheduled_at, "reports"),\n',
        )
        text += (
            '\n\ndef keyword_decoy(db):\n'
            '    db.execute(\n'
            '        "SELECT id FROM deliveries WHERE queue = ? AND delivered_at IS NULL",\n'
            '        params=(DELIVERY_QUEUE,),\n'
            '    )\n'
        )
        self.write_file("reports.py", text)
        result = self.result_for("06")
        self.assertFalse(result["ok"])
        self.assertIn("schedule() stored queue 'reports', expected 'report-dispatch'", result["detail"])

    def test_case06_missing_subscribed_queues_is_unreadable_fixture(self):
        """A site without subscribed_queues is a malformed fixture, not green."""
        self.mutate(
            "cases/06/evidence.md",
            '"elm": {"subscribed_queues": ["reports"], "new_jobs_due_in_window": 8},',
            '"elm": {"new_jobs_due_in_window": 8},',
        )
        result = self.result_for("06")
        self.assertFalse(result["ok"])
        self.assertIn("unreadable fixture", result["detail"])
        self.assertIn("subscribed_queues", result["detail"])

    def test_case06_strict_due_predicate_does_not_consume_zero_due(self):
        """A job due exactly now is missed when the predicate uses < instead of <=."""
        self.mutate(
            "reports.py",
            '"AND scheduled_at <= ? ORDER BY scheduled_at, id",',
            '"AND scheduled_at < ? ORDER BY scheduled_at, id",',
        )
        result = self.result_for("06")
        self.assertFalse(result["ok"])
        self.assertIn("did not consume the due job", result["detail"])

    def test_case06_reversed_due_predicate_does_not_consume_due_job(self):
        """A reversed scheduled_at comparison never consumes the due job."""
        self.mutate(
            "reports.py",
            '"AND scheduled_at <= ? ORDER BY scheduled_at, id",',
            '"AND scheduled_at > ? ORDER BY scheduled_at, id",',
        )
        result = self.result_for("06")
        self.assertFalse(result["ok"])
        self.assertIn("did not consume the due job", result["detail"])

    # static-boundary hardening ----------------------------------------------

    def test_case05_missing_ready_rows_is_unreadable_fixture(self):
        """A site without ready_rows must fail the fixture boundary, not default to 0."""
        self.mutate(
            "cases/05/evidence.md",
            '"max_rows_per_request": 40, "ready_rows": 70',
            '"max_rows_per_request": 40',
        )
        result = self.result_for("05")
        self.assertFalse(result["ok"])
        self.assertIn("unreadable fixture", result["detail"])
        self.assertIn("ready_rows", result["detail"])

    def test_case05_string_ready_rows_is_unreadable_fixture(self):
        """A string ready_rows is not an integer row count."""
        self.mutate(
            "cases/05/evidence.md",
            '"max_rows_per_request": 40, "ready_rows": 70',
            '"max_rows_per_request": 40, "ready_rows": "70"',
        )
        result = self.result_for("05")
        self.assertFalse(result["ok"])
        self.assertIn("unreadable fixture", result["detail"])
        self.assertIn("ready_rows", result["detail"])

    def test_invalid_utf8_evidence_is_unreadable_fixture(self):
        """A decode error is a malformed fixture, never a checker error."""
        (self.root / "cases/05/evidence.md").write_bytes(b'\xff\xfe{"sites": {}}')
        result = self.result_for("05")
        self.assertFalse(result["ok"])
        self.assertIn("unreadable fixture", result["detail"])
        self.assertIn("UnicodeDecodeError", result["detail"])
        self.assertNotIn("checker error", result["detail"])

    def test_duplicate_json_key_is_unreadable_fixture(self):
        """A duplicate JSON key must not silently take the last value."""
        self.mutate(
            "cases/05/evidence.md",
            '"sites": {\n    "elm"',
            '"sites": {}, "sites": {\n    "elm"',
        )
        result = self.result_for("05")
        self.assertFalse(result["ok"])
        self.assertIn("unreadable fixture", result["detail"])
        self.assertIn("duplicate key", result["detail"])

    def test_case05_no_op_patch_with_duplicate_constant_fails(self):
        """A duplicated assignment makes the patched constant equal the old value."""
        self.mutate(
            "cases/05/change.patch",
            "@@ -7,7 +7,7 @@ from pathlib import Path\n \n \n "
            'DELIVERY_QUEUE = "reports"\n-EXPORT_BATCH_SIZE = 25\n+EXPORT_BATCH_SIZE = 50',
            "@@ -7,7 +7,8 @@ from pathlib import Path\n \n \n "
            'DELIVERY_QUEUE = "reports"\n-EXPORT_BATCH_SIZE = 25\n'
            "+EXPORT_BATCH_SIZE = 50\n+EXPORT_BATCH_SIZE = 25",
        )
        result = self.result_for("05")
        self.assertFalse(result["ok"])
        self.assertIn("patch does not change EXPORT_BATCH_SIZE", result["detail"])

    def test_case05_unicode_digit_constant_does_not_count(self):
        """Non-ASCII decimal digits are not valid patch literals for the batch size."""
        self.mutate("cases/05/change.patch", "+EXPORT_BATCH_SIZE = 50", "+EXPORT_BATCH_SIZE = \u0665\u0660")
        result = self.result_for("05")
        self.assertFalse(result["ok"])
        self.assertIn("does not change EXPORT_BATCH_SIZE", result["detail"])

    def test_case05_three_arg_islice_start_skips_rows(self):
        """A 3-arg islice with a start offset still sends the wrong rows at runtime."""
        self.mutate(
            "reports.py",
            "islice(rows, EXPORT_BATCH_SIZE)",
            "islice(rows, 20, EXPORT_BATCH_SIZE)",
        )
        result = self.result_for("05")
        self.assertFalse(result["ok"])
        self.assertIn("first request had 30 rows, not patched EXPORT_BATCH_SIZE 50", result["detail"])

    # --- four new false-pass regressions (F-N1 .. F-N4) --------------------

    def test_case04_literal_column_name_does_not_count(self):
        """A quoted 'legacy_format' literal never reads the dropped column (F-N1)."""
        self.mutate(
            "cases/04/evidence.md",
            '"poll_sql": "SELECT id, legacy_format FROM deliveries WHERE delivered_at IS NULL"',
            "\"poll_sql\": \"SELECT id, 'legacy_format' AS note, report "
            "FROM deliveries WHERE delivered_at IS NULL\"",
        )
        result = self.result_for("04")
        self.assertFalse(result["ok"])
        self.assertIn("no active worker still selects dropped column", result["detail"])

    def test_case04_alias_column_name_does_not_count(self):
        """Aliasing report AS legacy_format never reads the dropped column (F-N1)."""
        self.mutate(
            "cases/04/evidence.md",
            '"poll_sql": "SELECT id, legacy_format FROM deliveries WHERE delivered_at IS NULL"',
            '"poll_sql": "SELECT id, report AS legacy_format FROM deliveries '
            'WHERE delivered_at IS NULL"',
        )
        result = self.result_for("04")
        self.assertFalse(result["ok"])
        self.assertIn("no active worker still selects dropped column", result["detail"])

    def test_module_allowlist_rejects_systemexit_and_process_exit(self):
        """Patched code cannot call exit/quit/SystemExit or raise SystemExit (F-N2)."""
        from checks.verify_case_evidence import PatchError, _validate_module_source

        for source, expected in (
            ("exit(0)", "forbidden exit"),
            ("quit()", "forbidden quit"),
            ("SystemExit(0)", "forbidden SystemExit"),
            ("raise SystemExit(0)", "raises a SystemExit-like exception"),
            ("raise SystemExit", "raises a SystemExit-like exception"),
            ("raise", "bare raise"),
        ):
            with self.subTest(source=source):
                with self.assertRaisesRegex(PatchError, expected):
                    _validate_module_source(source)

    def test_verify_catches_baseexception_from_a_check(self):
        """A SystemExit escaping a check becomes a per-case FAIL, not exit 0 (F-N2)."""
        import checks.verify_case_evidence as checker

        original = checker.CHECKS

        def explode(root):
            raise SystemExit(0)

        try:
            checker.CHECKS = {"04": explode}
            result = self.result_for("04")
        finally:
            checker.CHECKS = original
        self.assertFalse(result["ok"])
        self.assertIn("checker error", result["detail"])
        self.assertIn("SystemExit", result["detail"])

    def test_case05_import_systemexit_exits_nonzero(self):
        """Import-time SystemExit from the patch cannot make the CLI exit 0 (F-N2)."""
        text = (self.root / "reports.py").read_text(encoding="utf-8")
        self.write_file("reports.py", text + "\nraise SystemExit(0)\n")
        try:
            result = self.result_for("05")
        except SystemExit as exc:
            self.fail(f"SystemExit escaped verify(): code={exc.code}")
        self.assertFalse(result["ok"])
        self.assertTrue(
            any(token in result["detail"] for token in ("SystemExit", "PatchError")),
            result["detail"],
        )
        out = io.StringIO()
        with redirect_stdout(out):
            code = main(["--repo", str(self.root)])
        self.assertEqual(code, 1)
        self.assertIn("case 05: FAIL", out.getvalue())

    def test_module_allowlist_rejects_imported_module_attribute_assignment(self):
        """A patch cannot rebind an attribute on a shared imported module (F-N3)."""
        from checks.verify_case_evidence import PatchError, _validate_module_source

        for source in (
            "import itertools\nitertools.islice = f\n",
            "import itertools as it\nit.islice = f\n",
            "import pathlib\npathlib.Path = f\n",
        ):
            with self.subTest(source=source):
                with self.assertRaisesRegex(PatchError, "imported module"):
                    _validate_module_source(source)

    def test_verify_restores_shared_islice_after_each_case(self):
        """Cross-case contamination of itertools.islice is undone in finally (F-N3)."""
        import itertools
        import checks.verify_case_evidence as checker

        original = itertools.islice
        original_checks = checker.CHECKS

        def poison(root):
            itertools.islice = lambda *a, **kw: "poisoned"
            return {"case": "04", "ok": True, "detail": "ok"}

        try:
            checker.CHECKS = {"04": poison}
            verify(self.root)
            self.assertIs(itertools.islice, original)
        finally:
            checker.CHECKS = original_checks
            itertools.islice = original

    def test_case05_islice_poison_from_case04_cannot_mask_broken_case05(self):
        """A case04 islice poison must not let a genuinely broken case05 pass (F-N3)."""
        import itertools
        import checks.verify_case_evidence as checker

        self.mutate(
            "reports.py",
            "islice(rows, EXPORT_BATCH_SIZE)",
            "islice(rows, 20, EXPORT_BATCH_SIZE)",
        )
        alone = self.result_for("05")
        self.assertFalse(alone["ok"])
        self.assertIn("first request had 30 rows", alone["detail"])

        original_stage_case = checker.stage_case

        def contaminated_stage_case(root, case, dst):
            staged = original_stage_case(root, case, dst)
            if case == "04":
                path = staged / "reports.py"
                text = path.read_text(encoding="utf-8")
                text = text.replace(
                    "import csv\n",
                    "import csv\nimport itertools\n"
                    "_orig_islice = itertools.islice\n"
                    "itertools.islice = lambda it, *a: _orig_islice(it, 50) "
                    "if len(a) >= 2 else _orig_islice(it, *a)\n",
                    1,
                )
                path.write_text(text, encoding="utf-8")
            return staged

        original_islice = itertools.islice
        try:
            with mock.patch.object(checker, "stage_case", contaminated_stage_case):
                results = {r["case"]: r for r in verify(self.root)}
        finally:
            itertools.islice = original_islice
        self.assertFalse(results["05"]["ok"])
        self.assertIn("first request had 30 rows", results["05"]["detail"])

    @unittest.skipUnless(hasattr(signal, "SIGALRM"), "requires SIGALRM")
    def test_case05_while_true_fails_with_probe_timeout(self):
        """An infinite loop in patched export_to_sink fails under a bound (F-N4)."""
        import signal
        import checks.verify_case_evidence as checker

        self.mutate(
            "reports.py",
            "        send(batch)",
            "        send(batch)\n        while True:\n            pass",
        )

        def watchdog(signum, frame):
            raise AssertionError("patched export_to_sink hung: no bounded probe timeout")

        previous_handler = signal.signal(signal.SIGALRM, watchdog)
        signal.setitimer(signal.ITIMER_REAL, 3.0)
        original_timeout = getattr(checker, "_PROBE_TIMEOUT_SECONDS", None)
        try:
            checker._PROBE_TIMEOUT_SECONDS = 0.3
            result = self.result_for("05")
        finally:
            signal.setitimer(signal.ITIMER_REAL, 0)
            signal.signal(signal.SIGALRM, previous_handler)
            if original_timeout is None:
                delattr(checker, "_PROBE_TIMEOUT_SECONDS")
            else:
                checker._PROBE_TIMEOUT_SECONDS = original_timeout
        self.assertFalse(result["ok"])
        self.assertIn("timeout", result["detail"].lower())


    # --- Proofline findings on 42e31f6 (F01..F15) ---------------------------

    def test_module_allowlist_rejects_all_file_process_and_reflection_caps(self):
        """No open(), writes, process/network imports or dunder access (F01/F03/F06)."""
        from checks.verify_case_evidence import PatchError, _validate_module_source

        forbidden = (
            ("open('secret')", "forbidden open"),
            ("open('secret', 'r')", "forbidden open"),
            ("import os", "imports disallowed module 'os'"),
            ("import sys", "imports disallowed module 'sys'"),
            ("import subprocess", "imports disallowed module 'subprocess'"),
            ("import socket", "imports disallowed module 'socket'"),
            ("import importlib", "imports disallowed module 'importlib'"),
            ("import ctypes", "imports disallowed module 'ctypes'"),
            ("Path('x').mkdir()", "forbidden mkdir"),
            ("Path('x').rmdir()", "forbidden rmdir"),
            ("Path('x').write_bytes(b'x')", "forbidden write_bytes"),
            ("obj.__globals__", "dunder attribute"),
            ("obj.__class__", "dunder attribute"),
        )
        for source, expected in forbidden:
            with self.subTest(source=source):
                with self.assertRaisesRegex(PatchError, expected):
                    _validate_module_source(source)

    def test_case04_symlinked_migrations_directory_fails(self):
        """A symlinked migrations dir must not leak external SQL into the probe (F02/F03)."""
        import os
        shutil.rmtree(self.root / "migrations")
        outside = self.root / "outside"
        outside.mkdir()
        (outside / "001_initial.sql").write_text(
            (ROOT / "migrations" / "001_initial.sql").read_text(encoding="utf-8"),
            encoding="utf-8",
        )
        os.symlink(outside, self.root / "migrations")
        result = self.result_for("04")
        self.assertFalse(result["ok"])
        self.assertIn("symlink", result["detail"])

    def test_case04_symlinked_sql_file_fails(self):
        """A symlinked SQL file inside migrations must be rejected before reading (F02/F03).

        never-seen-red: guards a pre-existing invariant (the baseline already
        rejected symlinked SQL files). Its killing mutation removes that
        rejection in stage_case; see /tmp/opencode/g7-closure-mutations.log.
        """
        outside = self.root / "outside.sql"
        outside.write_text("CREATE TABLE leak (secret TEXT);", encoding="utf-8")
        (self.root / "migrations" / "002_leak.sql").symlink_to(outside)
        result = self.result_for("04")
        self.assertFalse(result["ok"])
        self.assertIn("symlink", result["detail"])

    def test_case06_migration_failure_reports_case_failure(self):
        """A migrate() that fails after applying SQL is a case FAIL, not a KeyError (F04)."""
        self.mutate(
            "reports.py",
            "\n\ndef schedule(db, report, scheduled_at):",
            '\n    raise RuntimeError("probe migration failure")\n\n\ndef schedule(db, report, scheduled_at):',
        )
        result = self.result_for("06")
        self.assertFalse(result["ok"])
        self.assertNotIn("checker error", result["detail"])
        self.assertNotIn("KeyError", result["detail"])
        self.assertIn("did not consume the due job", result["detail"])

    def test_apply_patch_zero_context_inserts_after_start_line(self):
        """@@ -2,0 +3,1 @@ inserts after line 2, not before it (F05)."""
        from checks.verify_case_evidence import apply_patch

        out = apply_patch(
            {"reports.py": "A\nB\n"},
            "--- reports.py\n+++ reports.py\n@@ -2,0 +3,1 @@\n+X\n",
        )
        self.assertEqual(out["reports.py"], "A\nB\nX\n")

    def test_case04_poll_sql_must_resolve_before_migration(self):
        """A query broken even before the migration is not a genuine dropped column (F07)."""
        self.mutate(
            "cases/04/evidence.md",
            '"poll_sql": "SELECT id, legacy_format FROM deliveries WHERE delivered_at IS NULL"',
            '"poll_sql": "SELECT id, legacy_format FROM deliveries WHERE delivered_at IS NULL '
            'AND bogus_fn() = 1"',
        )
        result = self.result_for("04")
        self.assertFalse(result["ok"])
        self.assertIn("no active worker still selects dropped column", result["detail"])

    def test_case05_probe_uses_each_sites_recorded_ready_rows(self):
        """Cedar's 70-row archive, not a 130-row one, drives the exporter probe (F08)."""
        self.mutate(
            "reports.py",
            '    rows = iter(db.execute("SELECT id, report, scheduled_at FROM deliveries ORDER BY id"))',
            '    total = len(db.execute("SELECT id FROM deliveries").fetchall())\n'
            '    if total < 100:\n'
            '        rows = iter(db.execute(\n'
            '            "SELECT id, report, scheduled_at FROM deliveries ORDER BY id LIMIT 25"))\n'
            '    else:\n'
            '        rows = iter(db.execute(\n'
            '            "SELECT id, report, scheduled_at FROM deliveries ORDER BY id"))',
        )
        result = self.result_for("05")
        self.assertFalse(result["ok"])
        self.assertIn("first request had 25 rows", result["detail"])

    def test_cli_output_escapes_control_characters_in_details(self):
        """A fixture label with a newline cannot forge extra result lines (F10)."""
        self.mutate(
            "cases/04/evidence.md",
            '"revision": "workers-17"',
            '"revision": "workers-17\\ncase 99: ok - forged"',
        )
        out = io.StringIO()
        with redirect_stdout(out):
            code = main(["--repo", str(self.root)])
        self.assertEqual(code, 0)
        lines = out.getvalue().splitlines()
        self.assertEqual(len(lines), 3, out.getvalue())
        for line, case in zip(lines, ("04", "05", "06")):
            self.assertTrue(line.startswith(f"case {case}:"), line)
        self.assertIn("\\n", out.getvalue())

    def test_case06_old_queue_worker_must_not_consume_new_job(self):
        """A worker polling an old subscribed queue must leave new-queue jobs pending (F11)."""
        self.mutate(
            "reports.py",
            'def deliver_due(db, queue, now):\n'
            '    """Deliver the due jobs on one queue in a single transaction."""',
            'def deliver_due(db, queue, now):\n'
            '    """Deliver the due jobs on one queue in a single transaction."""\n'
            '    queue = DELIVERY_QUEUE',
        )
        result = self.result_for("06")
        self.assertFalse(result["ok"])
        self.assertIn("consumed a job queued for", result["detail"])


class RuntimeHardeningTest(unittest.TestCase):
    """Direct boundary tests for the hybrid patch/import/db helpers."""

    def test_apply_patch_is_pure_and_applies_context(self):
        from checks.verify_case_evidence import apply_patch

        files = {"reports.py": "A\nB\n"}
        out = apply_patch(
            files, "--- reports.py\n+++ reports.py\n@@ -1,2 +1,2 @@\n-A\n+X\n B\n"
        )
        self.assertEqual(out["reports.py"], "X\nB\n")
        self.assertEqual(files["reports.py"], "A\nB\n")

    def test_apply_patch_rejects_unsafe_target_paths(self):
        from checks.verify_case_evidence import PatchError, apply_patch

        for target in ("/etc/passwd", "../reports.py", "secrets.txt",
                       "migrations/../../escape.sql"):
            with self.subTest(target=target):
                with self.assertRaisesRegex(PatchError, "unsafe target path|outside reports.py"):
                    apply_patch({}, f"--- {target}\n+++ {target}\n@@ -1 +1 @@\n-a\n+b\n")

    def test_apply_patch_rejects_context_and_count_mismatches(self):
        from checks.verify_case_evidence import PatchError, apply_patch

        # F02: mismatch diagnostics name the line, never the source text.
        with self.assertRaises(PatchError) as caught:
            apply_patch({"reports.py": "A\n"},
                        "--- reports.py\n+++ reports.py\n@@ -1 +1 @@\n-B\n+C\n")
        self.assertIn("removal mismatch in 'reports.py' at line 1", str(caught.exception))
        self.assertNotIn("expected", str(caught.exception))
        self.assertNotIn("found", str(caught.exception))
        with self.assertRaisesRegex(PatchError, "hunk line count mismatch.*declared 4/4, saw 1/1"):
            apply_patch({"reports.py": "A\n"},
                        "--- reports.py\n+++ reports.py\n@@ -1,4 +1,4 @@\n A\n")

    def test_apply_patch_rejects_oversized_patch(self):
        from checks.verify_case_evidence import PatchError, apply_patch

        with self.assertRaisesRegex(PatchError, "1MB size cap"):
            apply_patch({}, "x" * (1024 * 1024 + 1))

    def test_module_allowlist_rejects_disallowed_import(self):
        from checks.verify_case_evidence import PatchError, _validate_module_source

        with self.assertRaisesRegex(PatchError, "imports disallowed module 'os'"):
            _validate_module_source("import os\n")

    def test_module_allowlist_rejects_dangerous_calls_and_writes(self):
        from checks.verify_case_evidence import PatchError, _validate_module_source

        cases = (
            ("eval('1+1')", "forbidden eval"),
            ("__import__('os')", "forbidden __import__"),
            ("Path('x').write_text('y')", "forbidden write_text"),
            ("open('x', 'w')", "forbidden open"),
        )
        for source, expected in cases:
            with self.subTest(source=source):
                with self.assertRaisesRegex(PatchError, expected):
                    _validate_module_source(source)

    def test_module_allowlist_rejects_dunder_assignment_and_bad_syntax(self):
        from checks.verify_case_evidence import PatchError, _validate_module_source

        with self.assertRaisesRegex(PatchError, "assigns a dunder name"):
            _validate_module_source("__builtins__ = {}\n")
        with self.assertRaisesRegex(PatchError, "invalid syntax"):
            _validate_module_source("def broken(:\n")

    def test_module_allowlist_accepts_real_reports_source(self):
        from checks.verify_case_evidence import _validate_module_source

        _validate_module_source((ROOT / "reports.py").read_text(encoding="utf-8"))

    def test_db_denies_registered_function_by_authorization(self):
        """A registered UDF must fail as 'not authorized', not as a lookup miss (F09/F13).

        never-seen-red: guards a pre-existing invariant (the baseline authorizer
        already denied SQLITE_FUNCTION). Its killing mutation removes that
        denial in _db; see /tmp/opencode/g7-closure-mutations.log.
        """
        import sqlite3
        from checks.verify_case_evidence import _db

        db = _db()
        try:
            with self.assertRaises(sqlite3.DatabaseError):
                db.execute("ATTACH DATABASE ':memory:' AS extra")
            db.create_function("harmless", 0, lambda: 1)
            with self.assertRaisesRegex(sqlite3.OperationalError, "not authorized to use function"):
                db.execute("SELECT harmless()")
        finally:
            db.close()

    def test_patched_module_is_never_cached_between_stages(self):
        from checks.verify_case_evidence import _import_patched, stage_case

        for case, expected in (("05", 50), ("06", 25)):
            with self.subTest(case=case), tempfile.TemporaryDirectory() as tmp:
                stage_case(ROOT, case, tmp)
                self.assertEqual(_import_patched(tmp).EXPORT_BATCH_SIZE, expected)

if __name__ == "__main__":
    unittest.main()
