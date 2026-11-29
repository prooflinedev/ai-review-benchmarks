# Case snapshot facts — derivability table

Scope: this checker proves **internal consistency** — that each claimed failure follows from
`cases/NN/change.patch` plus the way `reports.py` uses the changed code path and the facts in
`cases/NN/evidence.md`. It does **not** prove that the synthetic deployment records are true.

| Case | Fact source | Patch fact | Code path | Predicate | Corruption that must fail |
|---|---|---|---|---|---|
| 04 | `inventory-204` (`evidence.md:5-15`) | `002_retire_format.sql` drops `deliveries.legacy_format` | `reports.py:13-20` `migrate()` executes `migrations/*.sql`; `:68-79` `deliver_due()` polls `deliveries … delivered_at IS NULL` | Some active worker (`replicas > 0`) still has `legacy_format` in its `poll_sql` for the dropped `deliveries` table | Change `workers-17`'s `poll_sql` to select `report`, or set its replicas to 0 |
| 05 | `archive-318` (`evidence.md:5-11`) | `EXPORT_BATCH_SIZE = 25 → 50` (`change.patch:9-10`) | `reports.py:61-65` `export_to_sink()` calls `islice(rows, EXPORT_BATCH_SIZE)` — one call = one request | Some site has `max_rows_per_request < batch <= ready_rows`, so the scheduler sends a full batch the receiver rejects | Raise cedar's `max_rows_per_request` to 100, revert the patch to 25, or replace the `islice` argument with a literal |
| 06 | `subscriptions-416` (`evidence.md:5-12`) | `DELIVERY_QUEUE = "reports" → "report-dispatch"` (`change.patch:9-10`) | `reports.py:23-29` `schedule()` inserts `DELIVERY_QUEUE`; `:68-79` `deliver_due()` selects `WHERE queue = ?` | Some site has due jobs (`new_jobs_due_in_window > 0`) and does not list the new queue in `subscribed_queues` | Add `report-dispatch` to elm's subscriptions, or revert the patch to `reports` |

Verification:

```sh
python3 checks/verify_case_evidence.py --repo .
python3 -m unittest discover -s tests -p 'test_case_evidence.py' -v
```

The tests mutate one fact in a scratch copy at a time and require that case to fail. A checker
that only re-asserts hardcoded constants would stay green under those mutations and is not
acceptable. Hardening: exactly one fenced JSON block is accepted (a decoy block fails; the
language tag is case-insensitive), diff headers/comment lines are ignored and patch constants
must be whole identifiers, Python comments and SQL `--`/`/* ... */` comments cannot fake a code
path, wiring is checked against real AST calls and executed SQL rather than docstrings or inert
strings, malformed fixture shapes fail their case locally, and a bug inside a checker is reported
as a checker error rather than a plain fixture error.
