# Testing and Validation

## 1. Results summary (real output)

| Suite | Command | Result |
|---|---|---|
| Unit + component (local, moto) | `python -m pytest` | **121 passed, 6 skipped** (85 platform + 21 APEX API + 15 PowerShell; the skipped tests are the live suite, which is opt-in) |
| APEX frontend | `cd frontend && npm test` / `npx tsc -b` | **17 passed** / typecheck clean |
| APEX runtime (live) | `run-apex.ps1`, `check-apex.ps1`, `deploy-apex.ps1`, `stop-apex.ps1` | all checks OK; no duplicate servers; plan "nothing to deploy"; clean stop. See [apex-frontend.md §9](apex-frontend.md#9-live-verification-2026-10-10) |
| Live AWS integration | `F1CAP_LIVE_TESTS=1 python -m pytest -m live` | **6 passed** |
| Live configuration validation | `python scripts/validate_live.py` | **43 passed, 0 failed** |
| Live smoke test incl. rejection path | `python scripts/smoke_test.py --malformed --cleanup` | **PASS** |
| Live DR drill | `python scripts/dr_drill.py` | **PASS** |
| Pre-deployment checks | `python scripts/preflight.py` | **PASS** (20 checks) |
| HA simulation (local) | `python scripts/simulate_ha.py` | completed; see [`evidence/ha-simulation.md`](evidence/ha-simulation.md) |
| Cross-check against the reference warehouse | ad hoc DuckDB query (section 4) | **0 mismatches** across 21 drivers |

The verbatim per-test output is in [`evidence/test-results.md`](evidence/test-results.md). Timestamps for every live run are in [`evidence/deployment-log.md`](evidence/deployment-log.md).

### Failures encountered during development (and fixed)

These were real issues, recorded here rather than hidden:

| Issue | How it was found | Fix |
|---|---|---|
| Wet-race laps discarded as outliers (Australia: 407 laps, only 11 drivers with pace) | full-season local run | per-condition (slick/wet) outlier threshold |
| Pit-lane passes counted as pit stops (Australia: 82 "stops") | output sanity check against the race | tyre-change detection; passes counted separately |
| Used-set tyre change missed; drive-through miscounted (Monaco) | inspecting exclusions | tyre life must advance by exactly 1 lap |
| Miami rejected for 35% missing tyre data | ingest validation | tyre columns degradable (50% budget, warnings); untrusted drivers' transits counted as stops |
| Two wrong test expectations (DuckDB `DESCRIBE` column name; race-median arithmetic) | first pytest run (71/73) | the tests were corrected; the code was right |
| First deploy attempt: `ConnectionClosedError` | live deploy | SDK retries enabled for scripts; idempotent re-run succeeded |
| Alarm time labelled UTC while actually IST | reviewing validation output | converted to UTC |
| Smoke-test timing misleading when the input was already processed | reviewing output | message now says the status came from an earlier run |

## 2. Coverage by requirement

| Requirement | Test(s) | Level |
|---|---|---|
| Input validation: columns, types, nulls, size, row bounds, BOM | `test_parsing_validation.py` (21 tests) | unit |
| Successful ETL execution | `test_success_publishes_all_outputs_with_schema`; live `test_every_raw_manifest_has_succeeded_status_and_outputs` | component + **live** |
| Correct curated output | hand-calculated pace metrics, pit-stop and stint scenarios from real races, 2025 Abu Dhabi winner = VER, Australia winner = NOR | unit + component |
| Schema consistency | builder/schema guard; `test_transform_outputs_follow_schemas_and_are_deterministic`; live `test_curated_schema_and_grain_in_s3`; typed DuckDB views | unit + **live** |
| Duplicate event handling | `test_duplicate_event_is_skipped_without_rewriting`, `test_handler_duplicate_event_is_noop`; live `test_duplicate_invocation_is_idempotent`; smoke test | component + **live** |
| Retry behaviour | `test_retry_*` (bounded attempts, backoff bounds, non-transient not retried); `test_transient_failure_records_failed_then_retry_succeeds`; `test_handler_raises_on_failure_so_lambda_retries` | unit + component |
| Failure logging / rejection | `test_malformed_input_rejected_and_nothing_published`, `test_checksum_mismatch_rejected`, `test_invalid_manifest_rejected`; live malformed smoke test; alarm fired (CloudWatch history) | component + **live** |
| Concurrency / stale runs | `test_superseded_run_does_not_publish`; DynamoDB lease-expiry and ownership tests (moto) | component |
| Recursion safety | `test_handler_ignores_non_manifest_keys` (3 cases), other-bucket test; live `test_non_manifest_event_is_ignored`; IAM simulation | component + **live** |
| IAM permissions | `test_lambda_role_is_least_privilege` (static); 11 IAM simulator cases (live validation); live `test_lambda_cannot_write_raw_zone` | static + **live** |
| Deployed resource configuration | `validate_live.py`: 43 checks across S3, DynamoDB, Lambda, logs, IAM, network, monitoring and cost | **live** |
| Cost controls | `test_infra.py` cost-guard tests; preflight alarm budget; live checks (no NAT, IGW or EIP; PROVISIONED table; PITR off; 6 custom metrics) | static + **live** |
| Recovery procedures | DR drill (object undelete, status rebuild); DLQ listing; cleanup dry run | **live** |
| Analytics correctness | `test_championship_progression_is_cumulative`, standings totals, views compile with missing datasets | component |
| Reproducible packaging | `test_lambda_package_excludes_heavy_modules` (identical SHA on rebuild) | unit |

## 3. Test data

* Three real sample races are committed in `sample_data/2025/` (1.2 MB): Australia (wet, safety-car pit-lane passes), Monaco (used-set stop, drive-through) and Abu Dhabi.
* Synthetic lap rows (`tests/conftest.py::make_lap`) cover each edge case in isolation.
* The full season (24 races, read-only from the reference project) was used for local runs and the live deployment.
* Live tests run against the deployed resources, read mostly and in small numbers. The original PostgreSQL warehouse was **never** accessed.

## 4. Agreement with the reference project

The season standings computed by this platform (DuckDB view `vw_driver_standings` over the curated `race_results` produced in the cloud) were compared driver by driver with the reference warehouse's `fact_championship_standings_2025.csv`. **All 21 drivers match exactly**: NOR 394, VER 389, PIA 381, RUS 289, LEC 225 …, Grand Prix points. Driving-style full-throttle ratios agree closely with the reference telemetry facts, for example ALB at 0.479 here vs 0.490 there. The small difference is expected: this platform excludes stationary samples.

## 5. Not tested / limitations

| Item | Status |
|---|---|
| Delivery of the alarm email to the inbox | the SNS publish was verified; receipt was not verified by tooling |
| Region-failover procedure | documented, not executed |
| Production HA template | syntax-validated only; behaviour simulated locally |
| Load testing | deliberately not run (cost and the brief); the Lambda concurrency limit of 10 is documented |
| Power BI integration | documented, not tested |
| `scripts/cleanup.py --execute` | only the dry run was executed, because the platform must stay deployed for the demonstration |
| `scripts/replay_dlq.py --replay` | the DLQ has always been empty; listing verified, replay path unit-level only |
