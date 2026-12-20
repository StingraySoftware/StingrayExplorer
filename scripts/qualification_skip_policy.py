"""Exact, capability-conditioned pytest skips for release qualification."""

PULSAR_TESTS = (
    "test_pulsar_adversarial.py",
    "test_pulsar_export_reader.py",
    "test_pulsar_http.py",
    "test_pulsar_independent_persistence.py",
    "test_pulsar_independent_science.py",
    "test_pulsar_math_execution.py",
    "test_pulsar_products.py",
    "test_pulsar_service.py",
    "test_event_selection_routes.py::test_every_event_list_route_is_covered_or_exempt",
    "test_event_selection_routes.py::test_pulsar_routes_analyze_the_derived_selection",
)

FOCUSED_TESTS = (
    "test_psd_fit_scientific.py",
    "test_modeling_service.py",
    "test_psd_fit_persistence_export.py",
    "test_marked_fit_project.py",
    "test_native_grouped_psd.py",
    "test_modeling_workflow.py",
    "test_posterior_service.py",
    "test_posterior_auth_identity.py",
    "test_posterior_persistence_export.py",
    "test_grouped_posterior.py::test_fractional_native_grouped_posterior_preserves_power_and_membership",
    "test_posterior_workflow.py::test_authenticated_posterior_save_fresh_reopen_and_verified_exports[constant-log_uniform]",
    "test_posterior_workflow.py::test_real_compound_posterior_exports_preserve_frequency_and_index_units",
    "test_assessment_service.py",
    "test_assessment_auth_identity.py",
    "test_assessment_persistence_export.py",
    "test_assessment_workflow.py::test_authenticated_assessment_save_fresh_reopen_and_verified_exports",
    "test_assessment_workflow.py::test_candidate_search_uses_actual_version_specific_frequency_grid",
    "test_simulator_stingray_compatibility.py",
    "test_simulator_service.py",
    "test_simulator_auth_identity.py",
    "test_simulator_persistence_export.py",
    "test_rxte_psd_simulation.py::test_measured_fractional_native_power_simulation",
    "test_rxte_psd_simulation.py::test_fractional_native_simulation_nonmeasured_lineage",
    "test_simulator_workflow.py::test_authenticated_simulator_save_fresh_reopen_and_verified_exports",
    "test_simulator_workflow.py::test_sparse_realizations_keep_failed_trials_and_unknown_outcomes",
    *PULSAR_TESTS,
)

FOCUSED_EXCLUSION_REASON = (
    "Repeated version-sensitive coverage uses direct scientific and HTTP paths; "
    "the four spawned-worker comparisons repeat in the full suite and the "
    "frozen checks independently exercise actual workers and cancellation."
)
FOCUSED_EXCLUSIONS = (
    "test_modeling_service.py::test_real_spawned_fit_worker_matches_direct_and_cancel_never_publishes",
    "test_posterior_service.py::test_real_spawned_posterior_matches_direct_and_cancel_releases_every_lease",
    "test_assessment_service.py::test_real_spawned_assessment_matches_direct_and_cancel_releases_leases",
    "test_simulator_service.py::test_actual_spawned_generation_recovery_match_direct_and_cancel_releases_resources",
)

NO_GIT_REASON = "Git subprocesses disabled for this qualification run"
GIT_CASES = (
    "test_clean_repository_passes",
    "test_tracked_private_material_fails_and_is_named[AI_DOCS/guide.md]",
    "test_tracked_private_material_fails_and_is_named[.claude/settings.local.json]",
    "test_tracked_private_material_fails_and_is_named[ai_docs/notes.md]",
    "test_tracked_private_material_fails_and_is_named[nested/AI_DOCS/notes.md]",
    "test_tracked_private_material_fails_and_is_named[nested/.claude/launch.json]",
    "test_this_repository_tracks_no_private_material",
)

WINDOWS_NTFS_CASES = (
    "test_windows_native_rename_uses_nt_class_10_and_relative_parent_handle",
    "test_windows_drive_root_is_really_pinned",
    "test_windows_v3_grant_rejects_malformed_and_future_tokens",
    "test_windows_publication_is_seekable_verified_and_handle_clean",
    "test_windows_publication_rejects_grant_expired_before_admission",
    "test_windows_publication_checks_final_reopen_identity",
    "test_windows_grants_reject_junction_prefixes",
)

WINDOWS_MISSION_CASES = (
    "test_windows_v3_grant_pins_read_identity_and_closes_handles",
    "test_windows_v3_grants_reject_stale_file_and_parent_identities",
    "test_windows_publication_roundtrips_real_hdf5_file_object_driver",
    "test_windows_publication_enforces_verified_lifecycle_and_nonempty_output",
    "test_windows_publication_refuses_late_target_race_without_replacement",
    "test_windows_publication_cleans_owned_handles_after_writer_failure",
    "test_windows_invalid_stream_mode_closes_every_owned_handle[writer]",
    "test_windows_invalid_stream_mode_closes_every_owned_handle[reader]",
)

POSIX_PUBLICATION_CASES = (
    "test_posix_publication_contract_writes_reopens_and_publishes",
    "test_posix_publication_writer_supports_seekable_read_write_stream",
    "test_posix_publication_uses_fixed_grant_admission_time",
    "test_posix_publication_rejects_grant_expired_before_admission",
    "test_posix_publication_refuses_a_late_existing_target",
    "test_posix_publication_cleans_owned_staging_after_writer_failure",
    "test_posix_publication_enforces_verified_lifecycle",
    "test_posix_writer_stream_construction_closes_descriptor_once",
    "test_posix_invalid_stream_modes_close_transferred_descriptors",
    "test_project_abrupt_exit_at_atomic_link[before]",
    "test_project_abrupt_exit_at_atomic_link[after]",
    "test_project_save_reports_incomplete_cleanup_without_deleting_other_files",
    "test_curve_pair_export_and_reopen",
    "test_dynamical_diagnostics_reopen_and_export",
    "test_curve_transforms_project_and_scientific_exports",
    "test_curve_segment_export_masks_after_reopen",
    "test_gti_mask_history_and_export_after_reopen",
    "test_gti_csv_condition_project_roundtrip_and_grants",
    "test_split_event_project_and_columns",
    "test_exposure_correction_project_and_ecsv",
    "test_curve_background_project_and_ecsv",
    "test_curve_baseline_project_and_ecsv",
    "test_response_import_preserves_channel_mapping_through_export",
    "test_observation_average_export_and_reopen",
    "test_normalized_cross_reopen_and_export",
    "test_cospectral_table_reopen",
    "test_complex_covariance_reopen",
)

POSIX_EXPORT_RACE_CASES = (
    "test_export_detects_destination_replacement_and_does_not_delete_replacement",
    "test_export_parent_swap_cannot_redirect_staging_or_cleanup",
    "test_export_cleanup_uses_pinned_directories_after_parent_swap",
    "test_export_cleanup_retains_replacement_staging_directory",
)


def _cases(module, message, names):
    return [
        {
            "classname": f"python-backend.tests.{module}",
            "name": name,
            "message": message,
        }
        for name in names
    ]


MARKED_FIT_PROJECT_CASES = (
    "test_marked_renderer_without_canonical_fit_retains_only_display_authority",
    "test_marked_renderer_disagreement_refuses_save_and_checksum_valid_reopen[missing_marker]",
    "test_marked_renderer_disagreement_refuses_save_and_checksum_valid_reopen[rounding_bound]",
    "test_marked_renderer_disagreement_refuses_save_and_checksum_valid_reopen[completion_time]",
    "test_marked_fit_refuses_changed_native_parent_before_publication",
    "test_native_fit_missing_power_declaration_refuses_save_and_reopen",
)


def _precision_skips(identity, coverage):
    expected = []
    no_extra_precision = identity["longdouble_mantissa"] <= identity["float64_mantissa"]
    if no_extra_precision:
        expected += _cases(
            "test_pulsar_adversarial",
            "This platform has no extended native timing precision",
            (
                "test_phaseogram_outer_edges_cover_extended_precision_observing_window[start]",
                "test_phaseogram_outer_edges_cover_extended_precision_observing_window[stop]",
            ),
        ) + _cases(
            "test_pulsar_products",
            "This native platform has no extra long-double precision",
            ("test_source_fingerprint_retains_extended_precision_and_ignores_padding",),
        )
        if coverage != "pulsar":
            expected += _cases(
                "test_modeling_service",
                "Platform longdouble has no extra precision",
                ("test_precision_loss_is_explicit_and_original_source_unchanged",),
            )
    if coverage == "full":
        if not identity["longdouble_exceeds_float64_range"]:
            expected += _cases(
                "test_extended_precision_export",
                "This native ABI has no finite longdouble beyond float64 range",
                ("test_values_float64_cannot_hold_are_refused_not_rounded[overflow]",),
            )
        if no_extra_precision:
            expected += _cases(
                "test_extended_precision_export",
                "This native ABI has no extended precision below float64 subnormal rounding",
                ("test_values_float64_cannot_hold_are_refused_not_rounded[underflow]",),
            )
            expected += _cases(
                "test_event_precision_import",
                "This corruption must be distinguished from the genuine foreign-precision value",
                tuple(
                    f"test_malformed_measured_split_table_is_refused_without_publication[{damage}]"
                    for damage in (
                        "int_main",
                        "float32_residual",
                        "unit",
                        "mask",
                        "missing_column",
                        "orphan",
                        "duplicate_path",
                        "missing_path",
                        "wrong_shape",
                        "noncanonical",
                        "source_bits",
                        "metadata_unit",
                    )
                ),
            )
    if coverage != "pulsar":
        if no_extra_precision:
            marked_fit_reason = "Requires native wider-than-float64 measured PSD powers"
        elif identity["marked_fit_power_probe"]["nonportable_values"] == 0:
            marked_fit_reason = "Measured PSD powers are already exactly representable in float64 on this runtime"
        else:
            marked_fit_reason = None
        if marked_fit_reason:
            expected += _cases(
                "test_marked_fit_project", marked_fit_reason, MARKED_FIT_PROJECT_CASES
            )
    # The project codec now exchanges captured x87 arrays on all platforms.
    return expected


def _platform_skips(identity):
    expected = []
    os_name = identity["os_name"]
    if os_name != "nt":
        expected += _cases(
            "test_windows_secure_publication",
            "Real Windows NTFS handles are required",
            WINDOWS_NTFS_CASES,
        ) + _cases(
            "test_windows_mission_files",
            "Real Windows NTFS handles are required",
            WINDOWS_MISSION_CASES,
        )
    else:
        symlinks_reason = "Windows symlinks require extra privileges"
        expected += (
            _cases(
                "test_frozen_bundle_audit",
                symlinks_reason,
                ("test_dependency_symlink_cannot_escape_bundle",),
            )
            + _cases(
                "test_packaging_pipeline",
                symlinks_reason,
                (
                    "test_bundle_integrity_covers_symlink_target_but_excludes_own_receipt",
                    "test_frozen_bundle_must_own_every_resolved_symlink[external]",
                    "test_frozen_bundle_must_own_every_resolved_symlink[dangling]",
                    "test_frozen_bundle_must_own_every_resolved_symlink[chain]",
                ),
            )
            + _cases(
                "test_packaging_pipeline",
                "Windows does not expose POSIX executable modes",
                ("test_bundle_integrity_covers_lost_executable_permissions",),
            )
        )
    if os_name != "posix":
        expected += (
            _cases(
                "test_utility_helpers",
                "POSIX open race; Windows retains NTFS handles",
                (
                    "test_read_grant_rejects_swap_between_path_check_and_descriptor_open",
                ),
            )
            + _cases(
                "test_utility_helpers",
                "POSIX parent open race; Windows retains NTFS handles",
                ("test_write_grant_rejects_swap_between_path_check_and_parent_open",),
            )
            + _cases(
                "test_io_utility_service",
                "POSIX descriptor race; NTFS races are tested in test_windows_secure_publication",
                POSIX_EXPORT_RACE_CASES,
            )
            + _cases(
                "test_io_utility_service",
                "Native POSIX file-size limit",
                ("test_export_writer_failure_cleanup",),
            )
            + _cases(
                "test_io_utility_service",
                "Observe the POSIX staged-file boundary",
                tuple(
                    f"test_ecsv_gti_verifier_rejects_altered_private_stage[{case}]"
                    for case in ("status", "coordinates", "units", "undeclared")
                ),
            )
            + _cases(
                "test_io_utility_service",
                "Native POSIX descriptor lifecycle",
                tuple(
                    f"{case}[{mode}]"
                    for case in (
                        "test_export_closes_raw_descriptors_on_stream_setup_failure",
                        "test_export_invalidated_descriptor_fails_closed",
                    )
                    for mode in ("write", "read")
                ),
            )
        )
    if os_name != "posix" or not identity["posix_descriptor_publication"]:
        reason = "POSIX descriptor-relative publication primitives are required"
        expected += _cases("test_secure_publication", reason, POSIX_PUBLICATION_CASES)
        expected += _cases(
            "test_weighted_events",
            reason,
            ("test_weighted_lightcurve_project_and_export",),
        )
    if os_name in {"posix", "nt"}:
        expected += _cases(
            "test_secure_publication",
            "Requires an actual unsupported OS",
            ("test_secure_publication_fails_closed_without_a_platform_adapter",),
        )
    if identity["sys_platform"] != "darwin":
        expected += _cases(
            "test_retained_input_integrity",
            "Darwin SMB timestamp regression",
            SMB_CASES,
        )
    return expected


def _warning_mode_skips(identity):
    if not identity["context_aware_warnings_available"]:
        reason = "interpreter has no context-aware warnings mode"
        return (
            _cases(
                "test_analysis_helpers",
                reason + " (needs Python 3.14+)",
                ("test_context_aware_branch_isolates_overlapping_captures",),
            )
            + _cases(
                "test_analysis_helpers",
                reason,
                (
                    "test_capture_survives_the_log_stream_showwarning_hook[context-aware]",
                ),
            )
            + _cases(
                "test_warning_failures",
                reason,
                (
                    "test_failed_capture_with_production_log_hook_in_both_warning_modes[context-aware]",
                ),
            )
        )
    if identity["context_aware_warnings_enabled"]:
        return _cases(
            "test_analysis_helpers",
            "there is no module-global capture state to orphan in context-aware "
            "mode, and replacing _showwarnmsg_impl (this test's probe) bypasses "
            "context-local recording outright",
            ("test_concurrent_collect_warnings_leaves_global_state_intact",),
        )
    return []


INTRINSIC_COHERENCE_CASES = (
    "test_intrinsic_coherence_matches_vaughan_nowak_for_noise_dominated_measurements[False]",
    "test_intrinsic_coherence_matches_vaughan_nowak_for_noise_dominated_measurements[True]",
    "test_intrinsic_coherence_warns_about_few_averages",
)
INTRINSIC_METHOD_CASES = (
    "test_intrinsic_coherence_installed_release_matches_independent_math[False]",
    "test_intrinsic_coherence_installed_release_matches_independent_math[True]",
    "test_intrinsic_coherence_on_independent_nicer_detectors[False]",
    "test_intrinsic_coherence_on_independent_nicer_detectors[True]",
)


def _release_skips(identity):
    """Cases that compare with behaviour newer than the installed release."""
    from packaging.version import Version

    release = Version(identity["version"])
    expected = []
    if release < Version("2.3.0"):
        expected += _cases(
            "test_phase_lags_and_intrinsic_coherence",
            "Intrinsic coherence needs Stingray 2.3.0 or newer",
            INTRINSIC_COHERENCE_CASES,
        )
        expected += _cases(
            "test_scientific_compatibility",
            "Stingray before 2.3 computes raw coherence differently",
            ("test_raw_coherence_matches_stingray_2_3",),
        )
        expected += _cases(
            "test_phase_lags_and_intrinsic_coherence",
            "Intrinsic coherence requires Stingray 2.3.0 or newer",
            INTRINSIC_METHOD_CASES,
        )
    else:
        expected += _cases(
            "test_phase_lags_and_intrinsic_coherence",
            "Run this case on an actual Stingray release before 2.3",
            ("test_intrinsic_coherence_is_unavailable_before_stingray_2_3",),
        )
    expected += _cases(
        "test_project_compatibility",
        "This check requires an actual unsupported Stingray installation",
        ("test_unsupported_runtime_fails_without_publishing",),
    )
    if identity["hdf5_runtime_available"]:
        expected += _cases(
            "test_hdf5_export",
            "Run in a qualification environment without optional h5py",
            ("test_missing_h5py_is_honest_and_does_not_disable_other_formats",),
        )
    if not identity["hue_from_power_color_available"]:
        expected += _cases(
            "test_power_color_helpers",
            "installed Stingray has no hue_from_power_color",
            ("test_stingray_release_provides_the_hue_functions",),
        )
    if not identity["bispectrum_estimator_choice"]:
        expected += _cases(
            "test_scientific_compatibility",
            "Installed public release still offers only the cumulant constructor",
            ("test_bispectrum_adapter_requests_the_cumulant_estimator_by_name",),
        )
    if identity["bispectrum_estimator_choice"] or release < Version("2.2.3"):
        expected += _cases(
            "test_scientific_compatibility",
            "Run on the actual cumulant-only public interface in Stingray 2.2.3–2.3.2",
            ("test_bispectrum_adapter_keeps_the_cumulant_only_call_on_older_releases",),
        )
    if identity["sort_check_requires_fallback"]:
        expected += _cases(
            "test_scientific_compatibility",
            "Actual installed sort check already uses the necessary fallback",
            ("test_sort_check_is_left_alone_where_long_double_already_works",),
        )
    else:
        expected += _cases(
            "test_scientific_compatibility",
            "Actual installed sort check supports this machine's long double",
            ("test_sort_check_replacement_reaches_modules_that_imported_it",),
        )
    return expected


SMB_CASES = tuple(
    f"test_smb_forward_access_time_with_real_nicer_mapping[{value}]"
    for value in (False, True)
)


def expected_skips(identity, *, coverage="full", allow_git=False):
    """Compute the exact multiset, including case identity and reported reason."""
    if coverage not in {"full", "focused", "pulsar"}:
        raise ValueError(f"Unsupported compatibility coverage: {coverage}")
    expected = _precision_skips(identity, coverage)
    if coverage == "full":
        expected += (
            _platform_skips(identity)
            + _warning_mode_skips(identity)
            + _release_skips(identity)
        )
        if not allow_git:
            expected += _cases("test_repository_hygiene", NO_GIT_REASON, GIT_CASES)
        elif not identity["git_available"]:
            expected += _cases(
                "test_repository_hygiene",
                "needs git",
                GIT_CASES,
            )
    return sorted(expected, key=lambda skip: (skip["classname"], skip["name"]))


# Optional evidence is enumerated by actual collected pytest identities. These
# cases stay mandatory for local/release qualification; the portable CI opt-in
# can report them as pending only when their input or reader is really absent.
NUSTAR_A_CASES = {
    "test_compressed_mission_fits": (
        "test_compressed_response_inspection_and_calibration_match_real_bounds[bzip2]",
        "test_compressed_response_inspection_and_calibration_match_real_bounds[gzip]",
        "test_compressed_response_inspection_and_calibration_match_real_bounds[xz]",
    ),
    "test_io_utility_service": (
        "test_active_calibration_after_multiple_conversions_and_filter",
        "test_convert_pasted_pi_matches_public_stingray_call",
        "test_ecsv_event_import_applies_pinned_response_and_keeps_all_columns",
        "test_event_list_conversion_preview_and_save_are_immutable",
        "test_event_list_duplicate_derived_name_never_replaces_existing",
        "test_event_list_save_as_name_is_validated",
        "test_event_list_without_pi_is_rejected",
        "test_rmf_conversion_provenance_survives_safe_exports[ecsv]",
        "test_rmf_conversion_provenance_survives_safe_exports[fits]",
        "test_rmf_conversion_provenance_survives_safe_exports[json]",
        "test_rmf_refuses_superseded_selection",
        "test_rmf_replacement_after_calibration_rejects_preview_and_save[None]",
        "test_rmf_replacement_after_calibration_rejects_preview_and_save[calibrated]",
    ),
    "test_mission_cross_reference": (
        "test_measured_cross_spectrum_lag_and_coherence[nustar]",
    ),
    "test_nustar_deadtime": (
        "test_documented_nustar_source_fits_imports_measured_aperture[A]",
        "test_nustar_fad_refuses_separate_bands_of_one_focal_plane",
    ),
    "test_nustar_detector_import": (
        "test_nustar_detector_ids_follow_selected_photons[full]",
        "test_nustar_detector_ids_follow_selected_photons[rows]",
        "test_nustar_detector_ids_follow_selected_photons[time]",
    ),
    "test_nustar_pulsar_underflow": (
        "test_measured_phase_selection_underflow_capture_matches_independent_math",
    ),
    "test_nustar_pulsar_workflow": (
        "test_local_magnetar_search_fold_and_phaseogram[A-53-102.1829642449]",
        "test_real_sparse_local_window_has_missing_and_measured_zero_bins",
    ),
    "test_nustar_pulse_recovery": (
        "test_nustar_pulse_injection_recovery_on_local_clock",
    ),
    "test_pulsar_export_reader": (
        "test_real_dataservice_fits_ingestion_and_native_json_export_match_observation",
    ),
    "test_pulsar_independent_persistence": (
        "test_spin_solution_and_conditional_search_draws_survive_export[ecsv]",
        "test_spin_solution_and_conditional_search_draws_survive_export[fits]",
        "test_spin_solution_and_conditional_search_draws_survive_export[json]",
    ),
    "test_search_calibration": (
        "test_conditional_window_maxima_and_probability[epoch_folding]",
        "test_conditional_window_maxima_and_probability[z2_n]",
    ),
    "test_secure_data_boundary": (
        "test_ingestion_response_normalizes_bounds_and_checks_channels[duplicate]",
        "test_ingestion_response_normalizes_bounds_and_checks_channels[missing]",
        "test_ingestion_response_normalizes_bounds_and_checks_channels[mixed]",
        "test_ingestion_response_normalizes_bounds_and_checks_channels[unitless]",
        "test_rmf_swap_after_grant_open_cannot_redirect_calibration",
        "test_shared_rmf_batch_is_serialized_to_avoid_seek_races",
    ),
}

NUSTAR_B_CASES = {
    "test_nustar_deadtime": (
        "test_documented_nustar_source_fits_imports_measured_aperture[B]",
    ),
    "test_nustar_pulsar_workflow": (
        "test_local_magnetar_search_fold_and_phaseogram[B-54-98.2692613495]",
    ),
}

NICER_TUTORIAL_CASES = {
    "test_gti_service": (
        "test_mask_event_cap_prevents_mask_allocation",
        "test_mask_preview_is_bounded_and_json_safe",
    ),
    "test_hdf5_export": ("test_hdf5_caps_run_before_copy_and_table_construction",),
    "test_io_utility_service": (
        "test_analysis_catalog_checks_row_cap_before_table_copy",
        "test_analysis_row_cap_runs_before_sequence_array_conversion_or_deepcopy",
        "test_convert_pi_enforces_output_cap[False]",
        "test_convert_pi_enforces_output_cap[True]",
        "test_export_row_cap",
        "test_loaded_time_row_cap_precedes_array_materialization",
    ),
    "test_misc_service": ("test_poisson_lookup_cap_for_actual_tutorial_count",),
    "test_mission_io_service": ("test_identification_snapshot_is_bounded",),
    "test_nicer_positive_power_colors": (
        "test_positive_measured_power_colours_capture",
    ),
    "test_secure_data_boundary": (
        "test_scanning_event_units_does_not_copy_entire_fits_columns[s]",
        "test_scanning_event_units_does_not_copy_entire_fits_columns[us]",
    ),
    "test_timing_service": (
        "test_power_colour_hue_and_rms_survive_project_save_and_reopen",
    ),
}

LZW_CASES = {
    "test_compressed_mission_fits": (
        "test_compressed_response_inspection_and_calibration_match_real_bounds[lzw]",
        "test_disguised_compressed_observation_keeps_full_and_partial_selections[lzw]",
        "test_lzw_invalid_code_width_rejected_before_decoder",
        "test_real_fits_decoder_exact_byte_limit_and_cancellation[lzw]",
    ),
    "test_mission_batch": (
        "test_mixed_tabular_first_batch_recognizes_compressed_mission_fits[lzw-direct]",
    ),
}

NUSTAR_REASON = (
    "Install the verified NuSTAR observation from "
    "https://heasarc.gsfc.nasa.gov/FTP/nustar/data/obs/00/3/30001023002/event_cl/"
)
NICER_TUTORIAL_REASON = (
    "Optional verified NICER spectral timing tutorial observation unavailable"
)
NATIVE_LINUX_WORKSPACE_CASES = {
    "a": "test_native_rxte_workspace_requires_exact_numeric_abi[a-0c989dbf0b461a32309f3087c634c6dd7746d04d851ee2dc12c0de9e042b7079-spectra0]",
    "b": "test_native_rxte_workspace_requires_exact_numeric_abi[b-da1a8853913c7d36e0d6be050611ec193f2f2a5c90e333b79789b6726ba6edea-spectra1]",
}


def _case_group(group, reason):
    return [
        case
        for module, names in group.items()
        for case in _cases(module, reason, names)
    ]


def _nustar_reason(module):
    return NUSTAR_REASON + f"nu30001023002{module}01_cl.evt.gz"


# Controlled remote faults have no genuine observation/transport harness yet.
# Retired mock assertions are retained as inert references. Remove an entry
# only once that exact case runs a genuine verification path.
REMOTE_CONTROL_PENDING = {
    "test_remote_source": {
        "test_form_post_is_bounded_pinned_and_does_not_follow_redirects": "Genuine HEASARC TAP POST redirect is unavailable",
        "test_dns_rejects_mixed_public_and_private_results": "Genuine mixed public/private DNS answer is unavailable",
        "test_empty_and_invalid_dns_results_fail_closed": "Genuine empty or malformed DNS address results are unavailable",
        "test_non_public_peer_is_rejected_after_dns_validation": "Genuine non-public connected peer after approved DNS is unavailable",
        "test_dns_rebinding_cannot_change_numeric_connection_target": "Genuine hostile DNS rebind after validation is unavailable",
        "test_approved_addresses_are_tried_by_numeric_ip_without_new_dns": "Genuine first-approved-address failure followed by alternate-address success is unavailable",
        "test_archive_redirect_cannot_escape_exact_boundary": "Genuine HEASARC redirect outside the archive path is unavailable",
        "test_every_redirect_is_re_resolved_and_peer_validated": "Genuine cross-host redirect between authorized public sources is unavailable",
        "test_redirect_to_private_dns_target_is_rejected_before_second_request": "Genuine public redirect resolving to private DNS is unavailable",
        "test_redirect_cannot_downgrade_to_http": "Genuine HTTPS archive redirect to HTTP is unavailable",
        "test_redirect_limit_and_missing_location_are_bounded": "Genuine multiple-hop redirect over the bound and redirect missing Location are unavailable",
        "test_non_identity_content_encoding_is_rejected": "Genuine archive response ignoring identity encoding is unavailable",
        "test_monotonic_total_deadline_covers_dns": "Genuine total deadline expiry while DNS is in progress is unavailable",
        "test_httpx_read_timeout_is_sanitized": "Genuine remote response body stall triggering read timeout is unavailable",
    },
    "test_archive_search_security": {
        "test_name_search_uses_one_pinned_client_per_hop_and_bound_requests": "Genuine name resolution via pinned CDS Sesame followed by HEASARC TAP is unavailable",
        "test_source_name_parser_is_local_and_does_not_use_astropy_network": "Genuine CDS Sesame name-response parsing without alternate network resolver is unavailable",
        "test_name_search_route_runs_on_a_worker_thread": "Genuine successful CDS Sesame name-search worker workflow is unavailable",
    },
    "test_archive_download_security": {
        "test_disconnect_after_publication_suppresses_sse_but_preserves_commit": "Genuine ASGI disconnect recognized after publication before SSE receipt is unavailable",
        "test_cancel_or_remote_failure_cleans_only_private_staging[failure1-The HEASARC download failed validation]": "Genuine mid-transfer archive server failure after partial bytes is unavailable",
        "test_content_length_mismatch_never_publishes": "Genuine HTTP 200 archive response ending short of its declared Content-Length is unavailable",
        "test_partial_content_response_is_never_published": "Genuine unsolicited HTTP 206 archive response to a complete download request is unavailable",
    },
}


def _pending_remote_controls():
    return [
        case
        for module, controls in REMOTE_CONTROL_PENDING.items()
        for name, condition in controls.items()
        for case in _cases(
            module,
            f"{condition}; original assertions retained in {module}.legacy-reference.txt",
            (name,),
        )
    ]


def pending_evidence_skips(identity, *, coverage="full"):
    """Compute exact unavailable mission, adapter and genuine fault-control evidence."""
    from packaging.version import Version

    caps = identity["optional_evidence"]
    pending = _pending_remote_controls()
    if not caps["nustar_a"]:
        pending += _case_group(NUSTAR_A_CASES, _nustar_reason("A"))
        if identity["os_name"] == "posix" and identity["posix_descriptor_publication"]:
            pending += _cases(
                "test_secure_publication",
                _nustar_reason("A"),
                ("test_response_import_preserves_channel_mapping_through_export",),
            )
    if not caps["nustar_b"]:
        pending += _case_group(NUSTAR_B_CASES, _nustar_reason("B"))
    if not caps["nustar_a"] or not caps["nustar_b"]:
        module = "A" if not caps["nustar_a"] else "B"
        pending += _cases(
            "test_nustar_deadtime",
            _nustar_reason(module),
            ("test_nustar_fad_matches_independent_detector_reference[30001023002]",),
        )
    if not caps["nustar_a_nas"]:
        pending += _cases(
            "test_hdf5_export",
            "Optional verified HEASARC NuSTAR 30001023002 FPMA observation unavailable",
            ("test_hdf5_nustar_detector_response_provenance",),
        )
    if not caps["vela_pair"]:
        pending += _cases(
            "test_nustar_deadtime",
            "Install the verified Vela X-1 observation from the HEASARC NuSTAR archive",
            ("test_nustar_fad_matches_independent_detector_reference[10002007001]",),
        )
    if not caps["nicer_tutorial"]:
        pending += _case_group(NICER_TUTORIAL_CASES, NICER_TUTORIAL_REASON)
        if Version(identity["version"]) >= Version("2.3.0"):
            pending += _cases(
                "test_phase_lags_and_intrinsic_coherence",
                NICER_TUTORIAL_REASON,
                (
                    "test_intrinsic_coherence_on_independent_nicer_detectors[False]",
                    "test_intrinsic_coherence_on_independent_nicer_detectors[True]",
                ),
            )
    if not caps["xrism_native"]:
        pending += _cases(
            "test_io_utility_service",
            "Optional verified XRISM Resolve 201114010 native response and spectrum unavailable",
            ("test_rmf_unique_pi_work_cap_precedes_public_stingray_call",),
        )
    if not caps["xrism_compressed"]:
        pending += _cases(
            "test_compressed_mission_fits",
            "Optional verified XRISM Resolve 201114010 archive products unavailable",
            ("test_official_compressed_xrism_response_has_measured_midpoint_parity",),
        )
    for module, case in (
        ("hendrics", ("test_ecsv_events", "test_optional_hendrics_ecsv_readers")),
        (
            "lightkurve",
            ("test_explorer_tables", "test_optional_lightkurve_clock_and_identity"),
        ),
        (
            "xarray",
            ("test_explorer_tables", "test_optional_xarray_in_memory_round_trip"),
        ),
    ):
        if not caps[module]:
            target = "hendrics.io" if module == "hendrics" else module
            pending += _cases(
                case[0],
                f"could not import '{target}': No module named '{module}'",
                (case[1],),
            )
    if not caps["uncompresspy"]:
        pending += _case_group(
            LZW_CASES, "could not import 'uncompresspy': No module named 'uncompresspy'"
        )
    elif not caps["compress_encoder"]:
        pending += _case_group(
            LZW_CASES,
            "UNIX compress encoder unavailable for re-encoding the measured FITS records",
        )
    elif not caps["nustar_a"]:
        pending += _cases(
            "test_compressed_mission_fits",
            _nustar_reason("A"),
            (
                "test_compressed_response_inspection_and_calibration_match_real_bounds[lzw]",
            ),
        )
    for name, case in NATIVE_LINUX_WORKSPACE_CASES.items():
        if not caps[f"native_linux_workspace_{name}"]:
            pending += _cases(
                "test_project_numeric_platforms",
                "Optional native Linux RXTE workspace archive unavailable",
                (case,),
            )
    if identity["sys_platform"] == "darwin" and not caps["darwin_smb"]:
        pending += _cases(
            "test_retained_input_integrity",
            "Requires an actual Darwin SMB test directory",
            SMB_CASES,
        )
    if coverage != "full":
        selected = PULSAR_TESTS if coverage == "pulsar" else FOCUSED_TESTS
        pending = [
            case
            for case in pending
            if (
                f"{case['classname'].split('.')[-1]}.py" in selected
                or f"{case['classname'].split('.')[-1]}.py::{case['name']}" in selected
            )
        ]
    return sorted(pending, key=lambda skip: (skip["classname"], skip["name"]))
