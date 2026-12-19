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
    "test_modeling_workflow.py",
    "test_posterior_service.py",
    "test_posterior_auth_identity.py",
    "test_posterior_persistence_export.py",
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
)

POSIX_EXPORT_INJECTION_CASES = (
    "test_export_detects_destination_replacement_and_does_not_delete_replacement",
    "test_export_parent_swap_cannot_redirect_staging_or_cleanup",
    "test_export_cleanup_uses_pinned_directories_after_parent_swap",
    "test_export_cleanup_retains_replacement_staging_directory",
    "test_export_closes_raw_descriptors_on_setup_failure[fstat-write]",
    "test_export_closes_raw_descriptors_on_setup_failure[stream-write]",
    "test_export_closes_raw_descriptors_on_setup_failure[fstat-read]",
    "test_export_closes_raw_descriptors_on_setup_failure[stream-read]",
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
            expected += _cases(
                "test_project_numeric_platforms",
                "This runtime has no additional floating precision",
                (
                    "test_unrepresentable_extended_value_fails_before_allocation",
                    "test_portable_complex_nan_does_not_hide_loss_of_the_other_component",
                ),
            )
    if coverage == "full":
        expected += _cases(
            "test_project_numeric_platforms",
            "This runtime has no extended floating storage; actual Linux artifacts are exchanged in CI",
            (
                f"test_exact_extended_values_reopen_on_foreign_numeric_abi[{dtype}]"
                for dtype, size, base_size in (
                    ("real", identity["longdouble_itemsize"], 8),
                    ("complex", identity["clongdouble_itemsize"], 16),
                )
                if size <= base_size
            ),
        )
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
        expected += _cases(
            "test_utility_helpers",
            "POSIX os.open injection; Windows uses retained NTFS handles",
            (
                "test_read_grant_rejects_swap_between_path_check_and_descriptor_open",
                "test_write_grant_rejects_swap_between_path_check_and_parent_open",
            ),
        ) + _cases(
            "test_io_utility_service",
            "POSIX descriptor injection; NTFS races are tested in test_windows_secure_publication",
            POSIX_EXPORT_INJECTION_CASES,
        )
    if os_name != "posix" or not identity["posix_descriptor_publication"]:
        expected += _cases(
            "test_secure_publication",
            "POSIX descriptor-relative publication primitives are required",
            POSIX_PUBLICATION_CASES,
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
    "test_intrinsic_coherence_matches_vaughan_nowak_and_is_unity_for_a_coherent_signal[False]",
    "test_intrinsic_coherence_matches_vaughan_nowak_and_is_unity_for_a_coherent_signal[True]",
    "test_intrinsic_coherence_warns_about_few_averages",
)
INTRINSIC_METHOD_CASES = (
    "test_stingray_2_3_0_per_frequency_path_matches_the_method[False]",
    "test_stingray_2_3_0_per_frequency_path_matches_the_method[True]",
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
            "test_varenergy_service",
            "Compares with the 2.3 LagSpectrum",
            ("test_rebound_lag_spectrum_matches_stingray_where_it_already_agrees",),
        )
        expected += _cases(
            "test_scientific_compatibility",
            "Stingray before 2.3 computes raw coherence differently",
            ("test_raw_coherence_matches_stingray_2_3",),
        )
    if release < Version("2.3.1"):
        expected += _cases(
            "test_phase_lags_and_intrinsic_coherence",
            "Compares with the 2.3.1+ AveragedCrossspectrum method",
            INTRINSIC_METHOD_CASES,
        )
    return expected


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
