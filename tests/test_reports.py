
import csv
import io
import sqlite3
import unittest

import reports


class ReportServiceTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        reports.migrate(self.db)

    def tearDown(self):
        self.db.close()

    def test_migration_creates_required_tables(self):
        tables = {
            row[0]
            for row in self.db.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        }
        self.assertTrue({"deliveries", "receipts"}.issubset(tables))

    def test_migration_can_run_again(self):
        version_before = self.db.execute(
            "PRAGMA user_version"
        ).fetchone()[0]

        reports.migrate(self.db)

        version_after = self.db.execute(
            "PRAGMA user_version"
        ).fetchone()[0]

        self.assertEqual(version_after, version_before)

    def test_schedule_creates_report(self):
        report_id = reports.schedule(self.db, "Weekly orders", 1700000000)
        row = self.db.execute(
            "SELECT report, scheduled_at, queue FROM deliveries WHERE id = ?",
            (report_id,),
        ).fetchone()

        self.assertEqual(row, ("Weekly orders", 1700000000, reports.DELIVERY_QUEUE))

    def test_deliver_due_processes_only_due_jobs(self):
        due_id = reports.schedule(self.db, "Due report", 100)
        future_id = reports.schedule(self.db, "Future report", 200)

        delivered = reports.deliver_due(self.db, reports.DELIVERY_QUEUE, 150)

        self.assertEqual(delivered, 1)

        due_time = self.db.execute(
            "SELECT delivered_at FROM deliveries WHERE id = ?", (due_id,)
        ).fetchone()[0]
        future_time = self.db.execute(
            "SELECT delivered_at FROM deliveries WHERE id = ?", (future_id,)
        ).fetchone()[0]

        self.assertEqual(due_time, 150)
        self.assertIsNone(future_time)

    def test_summary_counts_delivered_and_pending_reports(self):
        report_id = reports.schedule(self.db, "Delivered report", 100)
        reports.schedule(self.db, "Pending report", 200)
        reports.deliver_due(self.db, reports.DELIVERY_QUEUE, 150)

        self.assertEqual(
            reports.summary(self.db),
            {"delivered": 1, "pending": 1},
        )

    def test_history_returns_reports_in_descending_id_order(self):
        first_id = reports.schedule(self.db, "First report", 100)
        second_id = reports.schedule(self.db, "Second report", 200)

        page = reports.history(self.db, limit=10)

        self.assertEqual(
            [row[0] for row in page.rows],
            [second_id, first_id],
        )
        self.assertIsNone(page.next_cursor)

    def test_export_writes_header_and_report_records(self):
        reports.schedule(self.db, "Weekly orders", 1700000000)
        output = io.StringIO()
        reports.write_export(self.db, output)

        rows = list(csv.reader(io.StringIO(output.getvalue())))
        self.assertEqual(rows[0], ["id", "report", "scheduled_at"])
        self.assertEqual(rows[1][1:], ["Weekly orders", "1700000000"])


if __name__ == "__main__":
    unittest.main()
