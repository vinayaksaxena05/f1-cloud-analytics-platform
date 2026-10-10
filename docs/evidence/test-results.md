# Test Run Output (verbatim)

Captured 2026-10-10 20:46 UTC. Regenerate with the commands shown.

## Unit + component tests: `python -m pytest -v`

```text
tests/integration/test_live_aws.py::test_all_stacks_complete SKIPPED
tests/integration/test_live_aws.py::test_every_raw_manifest_has_succeeded_status_and_outputs SKIPPED
tests/integration/test_live_aws.py::test_curated_schema_and_grain_in_s3 SKIPPED
tests/integration/test_live_aws.py::test_duplicate_invocation_is_idempotent SKIPPED
tests/integration/test_live_aws.py::test_non_manifest_event_is_ignored SKIPPED
tests/integration/test_live_aws.py::test_lambda_cannot_write_raw_zone SKIPPED
tests/test_analytics.py::test_championship_progression_is_cumulative PASSED
tests/test_analytics.py::test_standings_have_one_row_per_driver_and_team PASSED
tests/test_analytics.py::test_views_compile_when_optional_dataset_missing PASSED
tests/test_analytics.py::test_typed_columns PASSED
tests/test_infra.py::test_deployed_templates_pass_cost_guard[app] PASSED
tests/test_infra.py::test_deployed_templates_pass_cost_guard[network] PASSED
tests/test_infra.py::test_deployed_templates_pass_cost_guard[storage] PASSED
tests/test_infra.py::test_reference_ha_template_is_refused_by_cost_guard PASSED
tests/test_infra.py::test_reference_ha_template_requires_explicit_cost_acknowledgement PASSED
tests/test_infra.py::test_interface_endpoint_would_be_refused PASSED
tests/test_infra.py::test_on_demand_dynamodb_and_kms_would_be_refused PASSED
tests/test_infra.py::test_alarm_budget PASSED
tests/test_infra.py::test_lambda_role_is_least_privilege PASSED
tests/test_infra.py::test_bucket_is_private_encrypted_versioned_and_retained PASSED
tests/test_infra.py::test_network_has_no_internet_path PASSED
tests/test_infra.py::test_lambda_package_excludes_heavy_modules PASSED
tests/test_lambda_and_s3.py::test_s3_backend_writes_checksum_metadata_and_skips_identical PASSED
tests/test_lambda_and_s3.py::test_handler_processes_manifest_event_end_to_end PASSED
tests/test_lambda_and_s3.py::test_handler_duplicate_event_is_noop PASSED
tests/test_lambda_and_s3.py::test_handler_ignores_non_manifest_keys[curated/2025/race_results/race_id=abu_dhabi/data.csv] PASSED
tests/test_lambda_and_s3.py::test_handler_ignores_non_manifest_keys[processed/2025/abu_dhabi/_SUCCESS.json] PASSED
tests/test_lambda_and_s3.py::test_handler_ignores_non_manifest_keys[raw/2025/abu_dhabi/laps.csv] PASSED
tests/test_lambda_and_s3.py::test_handler_ignores_other_buckets PASSED
tests/test_lambda_and_s3.py::test_handler_decodes_url_encoded_keys PASSED
tests/test_lambda_and_s3.py::test_handler_replay_payload PASSED
tests/test_lambda_and_s3.py::test_handler_raises_on_failure_so_lambda_retries PASSED
tests/test_lambda_and_s3.py::test_manifest_key_parser_is_strict PASSED
tests/test_parsing_validation.py::test_parse_duration[0 days 00:01:31.677000-91.677] PASSED
tests/test_parsing_validation.py::test_parse_duration[0 days 01:26:07.469000-5167.469] PASSED
tests/test_parsing_validation.py::test_parse_duration[1 days 00:00:00-86400.0] PASSED
tests/test_parsing_validation.py::test_parse_duration[0 days 00:00:12.5-12.5] PASSED
tests/test_parsing_validation.py::test_null_markers_are_none[] PASSED
tests/test_parsing_validation.py::test_null_markers_are_none[nan] PASSED
tests/test_parsing_validation.py::test_null_markers_are_none[NaT] PASSED
tests/test_parsing_validation.py::test_null_markers_are_none[None0] PASSED
tests/test_parsing_validation.py::test_null_markers_are_none[None1] PASSED
tests/test_parsing_validation.py::test_parse_duration_rejects_malformed[91.6] PASSED
tests/test_parsing_validation.py::test_parse_duration_rejects_malformed[00:01:31] PASSED
tests/test_parsing_validation.py::test_parse_duration_rejects_malformed[abc] PASSED
tests/test_parsing_validation.py::test_parse_int_accepts_float_text_but_not_fractions PASSED
tests/test_parsing_validation.py::test_real_sample_files_pass_their_contracts PASSED
tests/test_parsing_validation.py::test_missing_required_column_rejected PASSED
tests/test_parsing_validation.py::test_unparseable_values_rejected_with_examples PASSED
tests/test_parsing_validation.py::test_null_ratio_over_budget_rejected PASSED
tests/test_parsing_validation.py::test_row_count_bounds_and_empty_and_oversize PASSED
tests/test_parsing_validation.py::test_bom_is_tolerated PASSED
tests/test_parsing_validation.py::test_duplicate_keys_detected PASSED
tests/test_parsing_validation.py::test_curated_validation_catches_nulls_and_duplicates PASSED
tests/test_pipeline.py::test_success_publishes_all_outputs_with_schema PASSED
tests/test_pipeline.py::test_duplicate_event_is_skipped_without_rewriting PASSED
tests/test_pipeline.py::test_changed_input_is_reprocessed PASSED
tests/test_pipeline.py::test_malformed_input_rejected_and_nothing_published PASSED
tests/test_pipeline.py::test_checksum_mismatch_rejected PASSED
tests/test_pipeline.py::test_invalid_manifest_rejected PASSED
tests/test_pipeline.py::test_transient_failure_records_failed_then_retry_succeeds PASSED
tests/test_pipeline.py::test_superseded_run_does_not_publish PASSED
tests/test_status_and_retry.py::test_claim_decisions[None-fp-r-expected0] PASSED
tests/test_status_and_retry.py::test_claim_decisions[item1-fp-r-expected1] PASSED
tests/test_status_and_retry.py::test_claim_decisions[item2-fp-r-expected2] PASSED
tests/test_status_and_retry.py::test_claim_decisions[item3-fp-r-expected3] PASSED
tests/test_status_and_retry.py::test_claim_decisions[item4-fp-r-expected4] PASSED
tests/test_status_and_retry.py::test_claim_decisions[item5-fp-r-expected5] PASSED
tests/test_status_and_retry.py::test_claim_decisions[item6-fp-r-expected6] PASSED
tests/test_status_and_retry.py::test_claim_decisions[item7-fp-r-expected7] PASSED
tests/test_status_and_retry.py::test_dynamo_store_full_lifecycle PASSED
tests/test_status_and_retry.py::test_dynamo_store_lease_expiry_and_ownership PASSED
tests/test_status_and_retry.py::test_transient_classification PASSED
tests/test_status_and_retry.py::test_retry_succeeds_after_transient_failures_with_bounded_backoff PASSED
tests/test_status_and_retry.py::test_retry_gives_up_after_max_attempts PASSED
tests/test_status_and_retry.py::test_non_transient_error_is_not_retried PASSED
tests/test_transform.py::test_real_tyre_change_starts_new_stint_and_counts_stop PASSED
tests/test_transform.py::test_safety_car_pit_lane_pass_is_not_a_stop PASSED
tests/test_transform.py::test_switch_to_used_set_of_same_compound_is_a_stop PASSED
tests/test_transform.py::test_unknown_tyre_data_assumes_stop_and_flags_it PASSED
tests/test_transform.py::test_implausible_pit_lane_time_kept_with_null_duration PASSED
tests/test_transform.py::test_lap_exclusion_reasons[change0-no_lap_time] PASSED
tests/test_transform.py::test_lap_exclusion_reasons[change1-opening_lap] PASSED
tests/test_transform.py::test_lap_exclusion_reasons[change2-pit_lap] PASSED
tests/test_transform.py::test_lap_exclusion_reasons[change3-deleted] PASSED
tests/test_transform.py::test_lap_exclusion_reasons[change4-not_green_flag] PASSED
tests/test_transform.py::test_lap_exclusion_reasons[change5-slow_outlier] PASSED
tests/test_transform.py::test_wet_laps_use_their_own_outlier_threshold PASSED
tests/test_transform.py::test_driver_pace_metrics_match_hand_calculation PASSED
tests/test_transform.py::test_race_results_positions_gained_handles_pit_lane_start PASSED
tests/test_transform.py::test_transform_outputs_follow_schemas_and_are_deterministic PASSED
======================== 85 passed, 6 skipped in 6.05s ========================
```

## Live AWS integration tests: `F1CAP_LIVE_TESTS=1 python -m pytest -m live -v`

```text
tests/integration/test_live_aws.py::test_all_stacks_complete PASSED
tests/integration/test_live_aws.py::test_every_raw_manifest_has_succeeded_status_and_outputs PASSED
tests/integration/test_live_aws.py::test_curated_schema_and_grain_in_s3 PASSED
tests/integration/test_live_aws.py::test_duplicate_invocation_is_idempotent PASSED
tests/integration/test_live_aws.py::test_non_manifest_event_is_ignored PASSED
tests/integration/test_live_aws.py::test_lambda_cannot_write_raw_zone PASSED
====================== 6 passed, 85 deselected in 28.17s ======================
```
