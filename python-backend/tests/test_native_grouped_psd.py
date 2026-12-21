"""Exact group proofs on measured RXTE M82 native fractional spectra."""

from copy import copy, deepcopy

import numpy as np
import pytest
from stingray import AveragedPowerspectrum

from services.fit_products import power_rounding_bounds
from services.psd_groups import _native_linear_replay, group_power_evaluation_encoding, verify_source
from services.spectrum_binning import rebin_linear_spectrum, repair_legacy_power_errors
from services.spectrum_service import SpectrumService
from services.state_manager import StateManager
from tests.mission_rxte import load_observation, reference_events


def measured_groups(dt, segment, factor, log=False):
    state = StateManager()
    load_observation(state)
    service = SpectrumService(state)
    parent = service.create_averaged_power_spectrum(
        "m82", dt, segment, norm="frac", output_name="parent"
    )
    assert parent["success"], parent["message"]
    result = service.rebin_spectrum("parent", factor, log, "groups")
    assert result["success"], result["message"]
    original = state.get_spectrum_data("parent")
    groups = state.get_spectrum_data("groups")
    events = reference_events()
    # The measured detector tick constrains the light-curve bin width on all
    # releases. Older from_events() does not round the requested width.
    width = round(dt / events.dt) * events.dt
    curve = events.to_lc(width)
    direct = AveragedPowerspectrum.from_lightcurve(
        curve, segment_size=segment, norm="frac", silent=True,
    )
    n = round(segment / width)
    assert original.n == n
    assert original.dt == curve.dt == width
    assert original.segment_size == n * width
    native = type(original.df)
    resolution = native(1) / (native(n) * native(width))
    assert original.df == resolution
    np.testing.assert_array_equal(original.freq, np.arange(1, (n + 1) // 2) * resolution)
    np.testing.assert_array_equal(original.freq, direct.freq)
    np.testing.assert_array_equal(original.power, direct.power)
    np.testing.assert_array_equal(original.unnorm_power, direct.unnorm_power)
    return state, original, groups


def is_wider(values):
    return not np.array_equal(values, values.astype(np.float64).astype(values.dtype))


@pytest.mark.parametrize("dt,segment,factor", [
    (1/16, 8, 2), (1/16, 8, 4), (1/8, 4.75, 4), (0.1, 6, 2),
])
def test_exact_native_linear_groups_and_selected_power_proof(dt, segment, factor):
    state, original, groups = measured_groups(dt, segment, factor)
    identity = original.result_identity["result_id"]
    verified = verify_source(state, groups, identity, with_power_encoding=True)
    _, frequency, power, temporal, counts, resolution, parent_id, proof = verified
    assert parent_id == identity and temporal == original.m and resolution == float(original.df)
    assert len(power) == len(original.power) // factor
    np.testing.assert_array_equal(counts, np.full(len(power), factor))
    np.testing.assert_array_equal(power, groups.power)
    np.testing.assert_array_equal(frequency, groups.freq.astype(frequency.dtype))
    params = groups.result_identity["provenance"]["parameters"]
    indexed = params.get("linear_bin_geometry") == "fourier_index"
    physical = original.rebin(f=factor)
    if indexed:
        grid = np.asarray(original.freq)
        edges = np.append(grid, grid[-1] + original.df)
        physical_edges = np.arange(edges[0], edges[-1] + factor * original.df, factor * original.df)
        assert len(physical.freq) == len(power)
        assert not np.array_equal(physical_edges[:len(power)+1], edges[np.arange(len(power)+1)*factor])
        # Independent actual Stingray reference on exact integer indices.
        index_view = copy(original)
        index_view.freq = np.arange(1, len(grid)+1, dtype=float)
        index_view.df = 1.
        direct = index_view.rebin(f=factor)
        expected_centers = grid[0] + (direct.freq - 1.) * original.df
        np.testing.assert_array_equal(groups.freq, expected_centers)
        raw = np.asarray(original.unnorm_power)[:len(power)*factor].reshape(-1, factor)
        np.testing.assert_array_equal(groups.unnorm_power, raw.mean(axis=1))
    else:
        direct = physical
    np.testing.assert_array_equal(groups.power, direct.power)
    np.testing.assert_array_equal(groups.unnorm_power, direct.unnorm_power)
    independent = original.power[:len(power)*factor].reshape(-1, factor).mean(axis=1)
    if is_wider(original.power):
        np.testing.assert_array_equal(power, independent)
        method = groups.result_identity["provenance"]["parameters"].get(
            "linear_error_propagation", "upstream_quadrature"
        )
        reconstructed = _native_linear_replay(
            original, factor, producer_error_method=method, indexed_geometry=indexed,
        )
        for field in ("power_err", "unnorm_power_err"):
            actual_errors = np.asarray(getattr(groups, field))
            np.testing.assert_array_equal(getattr(reconstructed, field), actual_errors)
            if indexed:
                source_errors = np.asarray(getattr(original, field))[:len(power)*factor]
                independent_errors = np.hypot.reduce(source_errors.reshape(-1, factor), axis=1) / factor
                np.testing.assert_allclose(actual_errors, independent_errors,
                                           rtol=2*np.finfo(actual_errors.dtype).eps, atol=0)
        assert proof["normalization_proof"] == "grouped_linear_native_exact"
        assert proof["normalization"] == "frac"
        assert proof["source_precision_bits"] == np.finfo(power.dtype).nmant + 1
        assert proof["model_power_dtype"] == "float64"
        assert all(proof[k] == v for k, v in power_rounding_bounds(power).items())
        selected = slice(1, min(5, len(power)))
        assert group_power_evaluation_encoding(groups, proof, selected) == {
            **proof, **power_rounding_bounds(power[selected]),
        }
        # The archive validator resolves the exact decoded original product
        # before it is published into the live state.
        recovered = verify_source(None, groups, identity, with_power_encoding=True,
                                  source_lookup={"parent": original}.get)
        np.testing.assert_array_equal(recovered[2], power)
        assert recovered[-1] == proof
    else:
        np.testing.assert_allclose(power, independent, rtol=2e-12, atol=0)
        assert proof is None


def test_wider_native_groups_reject_rounded_shared_linear_edges():
    state, original, groups = measured_groups(1/8, 4.75, 2)
    if is_wider(original.power):
        producer = groups.result_identity["parameters"]
        if producer.get("linear_bin_geometry") == "fourier_index":
            # This actual new producer can be fitted because its groups do
            # not share powers. Replay of a historical unmarked direct
            # Stingray producer must still refuse the unaligned geometry.
            assert verify_source(state, groups, with_power_encoding=True)[-1]
            warnings = []
            legacy = rebin_linear_spectrum(original, 2, warnings)
            params = dict(rebin_factor=2, log=False, output_name="legacy", norm=original.norm)
            if repair_legacy_power_errors(original, legacy, 2):
                params["linear_error_propagation"] = "weighted_quadrature"
            identity = original.result_identity
            # The historical service's unchanged physical-grid path and real
            # publication of the measured source produce an unmarked result.
            SpectrumService(state)._complete(
                legacy, "legacy", "rebin_spectrum", identity["inputs"], params,
                warnings, parent=(identity, "parent"), pinned=True,
            )
            historical = state.get_spectrum_data("legacy")
            np.testing.assert_array_equal(historical.power, original.rebin(f=2).power)
            with pytest.raises(ValueError, match="exact whole-bin boundaries"):
                verify_source(state, historical, with_power_encoding=True)
            damaged = deepcopy(groups)
            del damaged.result_identity["parameters"]["linear_bin_geometry"]
            damaged.result_identity["provenance"]["parameters"].pop("linear_bin_geometry", None)
            with pytest.raises(ValueError):
                verify_source(state, damaged, with_power_encoding=True)
        else:
            with pytest.raises(ValueError, match="exact whole-bin boundaries"):
                verify_source(state, groups, with_power_encoding=True)
    else:
        # Preserve the historical portable grouped likelihood outside the
        # wider-power extension, on platforms where this source is f64.
        assert verify_source(state, groups, with_power_encoding=True)[-1] is None


@pytest.mark.parametrize("dt,segment", [(1/16, 8), (1/8, 4.75)])
def test_logarithmic_group_cast_uses_actual_double_membership(dt, segment):
    state, original, groups = measured_groups(dt, segment, .13, True)
    _, _, observed, _, counts, _, _, proof = verify_source(
        state, groups, with_power_encoding=True
    )
    assert proof is None and observed.dtype == np.dtype(np.float64)
    direct = original.rebin_log(.13)
    np.testing.assert_array_equal(observed, direct.power)
    np.testing.assert_array_equal(groups.unnorm_power, direct.unnorm_power)
    ends = np.cumsum(counts)
    starts = ends - counts
    native_means = np.array([original.power[lo:hi].mean() for lo, hi in zip(starts, ends)])
    membership = np.repeat(np.arange(len(counts)), counts)
    for key in ("freq", "power", "unnorm_power"):
        original_values = np.asarray(getattr(original, key), dtype=np.float64)
        means = np.bincount(membership, weights=original_values) / counts
        np.testing.assert_array_equal(getattr(groups, key), means)
    if is_wider(original.power):
        # Copying the already-cast native group result is not equivalent to
        # taking a native mean and rounding afterwards.
        assert np.any(native_means.astype(np.float64) != observed)


@pytest.mark.parametrize("field", ["power", "unnorm_power", "power_err", "unnorm_power_err", "lineage", "version", "inconsistent_version", "error_method"])
def test_native_group_proof_refuses_corrupted_measured_child(field):
    state, original, groups = measured_groups(1/16, 8, 2)
    damaged = deepcopy(groups)
    if is_wider(original.power):
        if field == "lineage":
            damaged.result_identity["provenance"]["parent_provenance"]["parameters"]["norm"] = "leahy"
        elif field == "version":
            damaged.result_identity["provenance"]["stingray_version"] = "99.0"
            damaged.result_identity["provenance"]["versions"]["stingray"] = "99.0"
        elif field == "inconsistent_version":
            damaged.result_identity["provenance"]["stingray_version"] = "2.2"
            damaged.result_identity["provenance"]["versions"]["stingray"] = "2.3.2"
        elif field == "error_method":
            damaged.result_identity["parameters"]["linear_error_propagation"] = "unknown"
            damaged.result_identity["provenance"]["parameters"]["linear_error_propagation"] = "unknown"
        else:
            values = getattr(damaged, field)
            before = values[0]
            values[0] = np.nextafter(before, values.dtype.type(np.inf))
            assert values[0] != before
            if field == "power":
                assert float(values[0]) == float(before)
        with pytest.raises(ValueError, match="[Nn]ative"):
            verify_source(state, damaged, with_power_encoding=True)
    else:
        # The old portable path has its own measured corruption controls.
        # Exercise its actual group means here without a native-only marker.
        damaged.power[[0, 1]] = damaged.power[[1, 0]]
        with pytest.raises(ValueError, match="Rebinned powers differ"):
            verify_source(state, damaged, with_power_encoding=True)
