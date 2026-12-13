# Designing the comparison

An engineer reading your results should be able to answer two questions. Did these tools review the same change with the same information? Could I add a reviewer tomorrow and get a comparable result? The format and implementation are yours.

**Define the unit of observation.** One attempt has a provider, a case, a base and head commit, a context condition, and a run identifier. Record the trigger, plan or model when visible, settings, timestamps, terminal outcome, and original review. Show which attempts came from retries. For example, a second delivery of the same GitHub webhook should leave you with one attempt. An intentional second review should be identifiable as a repeat.

**Keep answers out of the review.** A copy of the challenge includes the case catalog. Once you add expected findings or results, any reviewer installed there can read those too. The app-only branches documented in the case guide give you a clean starting point. Decide who can see your calibration notes, CI failures, earlier PR comments and other repositories. Turn off shared learning or indexing where available and document any uncertainty. To probe familiarity with the provided cases, try an original, held-out change after freezing the rules. [App-only branches](../cases/README.md)

**Control the deployment information.** For a code-only review, a reviewer can reasonably identify a failure that depends on how the app is deployed. For a review with a snapshot, ask whether the reviewer can identify the affected deployment and cite the evidence. Give every provider the same snapshot in that comparison. The live AWS starter exercises one report workload. The two-site records in cases 04–06 are synthetic inputs. Label the source of each fact in your report.

**Score claims you can check.** Decide how to treat correct findings, duplicates, unsupported warnings, missed defects, and valid findings you didn’t anticipate. A quiet review can be a good outcome on a correct change. A tool that never finished provides a different observation. Keep the raw comment and a reason for the score. Where practical, grade the claims with the provider names hidden and have a second reader check ambiguous calls.

**Make breadth visible.** Use one row per distinct reviewer and one column per case for each context condition. Show which providers actually ran, which need an installation or manual trigger, and which ran out of quota. Start additional providers on the same batch so partial runs still overlap. Report raw counts alongside rates and name the cases shared by each comparison. Eight related changes in one application give limited evidence about performance elsewhere, even when many providers review them.

## Benchmark run ledger

Use `benchmark.py` to keep an append-only JSONL record of provider attempts. The ledger
is provider-neutral and needs no API key, network call, AWS account or third-party
package. It records what happened without treating missing evidence as a success.

Each JSONL line is one attempt and must use this schema. Version 1 is strict: unknown
fields and schema versions are rejected. Non-standard JSON numbers (`NaN`,
`Infinity`, and `-Infinity`) are rejected when reading or writing.

```json
{
  "schema_version": 1,
  "attempt_id": "unique-delivery-or-repeat-id",
  "run_id": "named-benchmark-run",
  "provider": "provider-name",
  "case": "01",
  "base_commit": "40-character-full-base-sha",
  "head_commit": "40-character-full-head-sha",
  "context": "code",
  "trigger": "manual",
  "settings": {"model": "visible-plan-or-model"},
  "started_at": "2026-12-13T10:00:00Z",
  "finished_at": "2026-12-13T10:01:00Z",
  "terminal_status": "completed",
  "retry_of": null,
  "repeat_of": null,
  "raw_review": {"findings": []},
  "score": null
}
```

`context` is `code` or `snapshot`. `terminal_status` is `completed`, `quota`, `error`,
or `unattempted`. A completed attempt's `raw_review` must be a nonempty JSON object,
array, or string; booleans, numbers, empty values, and null are not review evidence.
Only a completed attempt may contain `raw_review` or an actual score. `score: null`
means the completed review has not been scored. Quota, error, and unattempted
attempts must use `raw_review: null` and `score: null`. An absent provider/case pair
is reported as `missing`, never as zero completed or successful.

`retry_of` must name an earlier attempt with the same provider, case, base/head
commit, context, trigger, settings, and `run_id`. It means another try of the same
logical attempt. `repeat_of` must name an earlier attempt with the same comparison
configuration but a distinct `run_id`; it records an intentional new experiment,
not a retry. Missing, self, forward, or cross-identity references are rejected.
Reusing an `attempt_id` with identical data is replay-safe; changing its data is
rejected.

The comparison key is `(provider, case, base_commit, head_commit, context, trigger,
canonical settings)`. It excludes `attempt_id`, `run_id`, timestamps, retry/repeat
links and terminal status. Therefore retries and intentional repeats increase raw
attempt counts but do not increase unique comparison coverage. Raw status counts
include every attempt. `unique_completed` counts distinct comparison keys with at
least one completed attempt; quota, error, and unattempted records do not qualify.
Reports also separate scored attempts and score-label counts. Timestamps must include
a timezone and latest-attempt selection compares them as UTC instants.

Appending is serialized across threads and processes with a stable sibling lock
file (`.<ledger-name>.lock`), which is intentionally retained. Writers validate,
check references and duplicate IDs, then replace the ledger atomically while holding
the lock. A later append removes stale temporary files matching this ledger's
temporary-file pattern while locked. A failed replacement leaves the prior ledger
intact.

```sh
python3 benchmark.py append --ledger results/run.jsonl --attempt attempt.json
python3 benchmark.py validate --ledger results/run.jsonl
python3 benchmark.py report --ledger results/run.jsonl --format markdown --output results/report.md
python3 benchmark.py report --ledger results/run.jsonl --format csv --output results/coverage.csv
python3 -m unittest discover -s tests -v
```

Reports preserve the raw status denominators and label missing combinations separately.
Supported score labels are `correct`, `partial`, `unsupported`, `missed`, `duplicate`,
`valid_not_anticipated`, `quiet`, and `not_applicable`. A score is one transparent
attempt-level adjudication with a required reason; it is not a per-finding grading
format. The ledger never turns an absent score or missing observation into a pass.
