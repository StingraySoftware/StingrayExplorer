"""RXTE PCA M82 linear Fourier groups and complex uncertainty propagation."""

from astropy import units as u
from astropy.table import Table
import numpy as np
import pytest
from stingray import AveragedCrossspectrum, AveragedPowerspectrum

from services.misc_service import LINEAR_REBIN_NEEDS_VARIANCE_INPUT
from services.spectrum_products import spectrum_table
from services.spectrum_service import SpectrumService
from services.state_manager import StateManager
from tests.mission_rxte import reference_events
from tests.mission_session import grant, grant_session as grant_session


def selection(cross, segment):
    state = StateManager()
    service = SpectrumService(state)
    raw = reference_events()
    settings = dict(dt=.125, segment_size=segment, norm="leahy")
    if cross:
        first, second = [raw.filter_energy_range(b, use_pi=True) for b in ((0, 64), (64, 256))]
        state.add_event_data("soft", first)
        state.add_event_data("hard", second)
        created = service.create_averaged_cross_spectrum(
            "soft", "hard", **settings, output_name="original"
        )
        direct = AveragedCrossspectrum.from_events(first, second, **settings, silent=True)
    else:
        state.add_event_data("m82", raw)
        created = service.create_averaged_power_spectrum("m82", **settings, output_name="original")
        direct = AveragedPowerspectrum.from_events(raw, **settings, silent=True)
    assert created["success"], created["message"]
    source = state.get_spectrum_data("original")
    for field in ("freq", "power", "power_err", "unnorm_power", "unnorm_power_err"):
        np.testing.assert_array_equal(getattr(source, field), getattr(direct, field))
    return state, direct


def rebin(state, factor):
    parent = state.get_spectrum_data("original")
    result = SpectrumService(state).rebin_spectrum(
        "original", factor, output_name="grouped",
        expected_result_id=parent.result_identity["result_id"],
    )
    assert result["success"], result["message"]
    child = state.get_spectrum_data("grouped")
    assert child.result_identity["provenance"]["parent_result"]["result_id"] == (
        parent.result_identity["result_id"]
    )
    return child


@pytest.mark.parametrize("cross", [False, True])
def test_complete_m82_fourier_pairs_survive_roundoff(cross):
    state, direct = selection(cross, 4.75)
    native = direct.rebin(f=2)
    result = rebin(state, 2.)
    assert len(direct.freq) == 18 and len(result.freq) == 9
    assert result.m == direct.m * 2 == 40
    table = spectrum_table(result)
    assert table["freq"].unit == u.Hz
    np.testing.assert_array_equal(table["freq"], result.freq)
    if len(native.freq) != 9:
        assert len(native.freq) == 8
        assert any("rounding" in w for w in result.result_identity["warnings"])
    for key in ("freq", "power", "unnorm_power"):
        measured = getattr(direct, key)
        expected = measured.reshape(9, 2).mean(axis=1)
        actual = getattr(result, key)
        np.testing.assert_allclose(actual, expected, rtol=2e-13, atol=1e-13)
        np.testing.assert_allclose(actual[:len(native.freq)], getattr(native, key),
                                   rtol=2e-13, atol=1e-13)
        np.testing.assert_array_equal(getattr(state.get_spectrum_data("original"), key), measured)
    if cross:
        for field in ("pds1", "pds2"):
            auto = getattr(result, field)
            original = getattr(direct, field)
            np.testing.assert_array_equal(auto.freq, result.freq)
            np.testing.assert_allclose(auto.power, original.power.reshape(9, 2).mean(axis=1))
            np.testing.assert_array_equal(getattr(state.get_spectrum_data("original"), field).freq,
                                          original.freq)
    else:
        errors = np.linalg.norm(direct.power_err.reshape(9, 2), axis=1) / 2
        np.testing.assert_allclose(result.power_err, errors, rtol=1e-13)
        assert result.power[-1] == pytest.approx(2.3244795984815387, abs=1e-12)


@pytest.mark.parametrize("factor", [2., 1.5])
def test_existing_partial_m82_group_conventions(factor):
    state, direct = selection(False, 8.)
    native = direct.rebin(f=factor)
    result = rebin(state, factor)
    assert len(result.freq) == int(31 / factor)
    for field in ("freq", "power", "unnorm_power", "df", "m"):
        np.testing.assert_array_equal(getattr(result, field), getattr(native, field))
    for field in ("power_err", "unnorm_power_err"):
        assert_weighted_errors(direct, native, result, field, factor)
    if LINEAR_REBIN_NEEDS_VARIANCE_INPUT:
        table = spectrum_table(result)
        assert table.meta["parameters"]["linear_error_propagation"] == "weighted_quadrature"
        assert "quadrature" in table.meta["uncertainty_convention"]
        np.testing.assert_array_equal(table["power_err"], result.power_err)
    assert not any("frequency edge rounding" in w for w in result.result_identity["warnings"])
    assert any("between-group covariance" in w for w in result.result_identity["warnings"]) == (
        not factor.is_integer()
    )


def assert_weighted_errors(source, native, result, field, factor):
    values = getattr(source, field)
    x = np.arange(len(values))
    low = np.arange(len(result.freq))[:, None] * factor
    weights = np.maximum(0., np.minimum(low + factor, x + 1) - np.maximum(low, x))
    expected = np.linalg.norm(weights * values, axis=1) / factor
    if LINEAR_REBIN_NEEDS_VARIANCE_INPUT:
        # Keep checking the exact legacy convention as well as the correction.
        np.testing.assert_allclose(getattr(native, field), np.sqrt(weights @ values) / factor)
    else:
        np.testing.assert_array_equal(getattr(result, field), getattr(native, field))
    np.testing.assert_allclose(getattr(result, field), expected, rtol=2e-13, atol=1e-13)


@pytest.mark.parametrize("factor,segment", [(2., 4.75), (2., 8.), (1.5, 8.)])
def test_m82_cross_errors_are_propagated_per_component(factor, segment):
    from stingray.utils import rebin_data

    state, direct = selection(True, segment)
    child = rebin(state, factor)
    table = spectrum_table(child)
    if segment == 8.:
        native = direct.rebin(f=factor)
        for auto in ("pds1", "pds2"):
            for field in ("power_err", "unnorm_power_err"):
                assert_weighted_errors(
                    getattr(direct, auto), getattr(native, auto), getattr(child, auto), field, factor
                )
    # Independent overlaps in original Fourier-bin units. The final
    # partial group, if any, is outside the returned spectrum.
    source = np.arange(len(direct.freq))
    low = np.arange(len(child.freq))[:, None] * factor
    weights = np.maximum(0., np.minimum(low + factor, source + 1) - np.maximum(low, source))
    np.testing.assert_array_equal(weights.sum(axis=1), factor)
    np.testing.assert_allclose(child.power, weights @ direct.power / factor, atol=1e-13)
    for name in ("power_err", "unnorm_power_err"):
        parent = getattr(direct, name)
        measured = getattr(child, name)
        for part in ("real", "imag"):
            values = getattr(parent, part)
            expected = np.linalg.norm(weights * values, axis=1) / factor
            # Run the same real-valued uncertainty operation on each
            # component, in bin coordinates so the final group survives.
            _, _, errors, _ = rebin_data(source + 1., values, factor, yerr=values, dx=1., method="mean")
            upstream = np.sqrt(weights @ values) / factor if LINEAR_REBIN_NEEDS_VARIANCE_INPUT else expected
            np.testing.assert_allclose(errors, upstream, rtol=2e-13, atol=1e-13)
            np.testing.assert_allclose(getattr(measured, part), expected, rtol=2e-13, atol=1e-13)
            if name == "power_err":
                np.testing.assert_array_equal(table["power_err_" + part], getattr(measured, part))
        np.testing.assert_array_equal(getattr(state.get_spectrum_data("original"), name), parent)
    assert "separately" in table.meta["uncertainty_convention"]
    assert table.meta["parameters"]["complex_error_propagation"] == "component_quadrature"


def test_single_rxte_spectrum_errors_after_two_linear_groups():
    state = StateManager()
    events = reference_events()
    state.add_event_data("m82", events)
    service = SpectrumService(state)
    single = service.create_power_spectrum("m82", dt=1 / 16, norm="leahy", output_name="original")
    assert single["success"], single["message"]
    source = state.get_spectrum_data("original")
    edges = events.gti[0, 0] + np.arange(1585) / 16
    counts = np.diff(np.searchsorted(events.time, edges))
    power = abs(np.fft.rfft(counts)[1:-1]) ** 2
    assert len(power) == 791 and counts.sum() == 3415
    grouped = rebin(state, 4.)
    second = service.rebin_spectrum(
        "grouped", 2., output_name="eight", expected_result_id=grouped.result_identity["result_id"]
    )
    assert second["success"], second["message"]
    for width, product in ((1, source), (4, grouped), (8, state.get_spectrum_data("eight"))):
        rows = power[:len(power) // width * width].reshape(-1, width)
        for prefix, scale in (("", 2 / counts.sum()), ("unnorm_", 1)):
            values = getattr(product, prefix + "power")
            errors = getattr(product, prefix + "power_err")
            np.testing.assert_allclose(values, scale * rows.mean(axis=1), rtol=2e-12, atol=2e-12)
            np.testing.assert_allclose(
                errors, scale * np.linalg.norm(rows, axis=1) / width, rtol=2e-12, atol=2e-12
            )


def test_m82_cross_component_errors_round_trip(grant_session, tmp_path):
    grant_session.submit(_round_trip, tmp_path).result()


def _round_trip(tmp_path):
    from services.io_utility_service import IOUtilityService
    from services.project_service import ProjectService

    state, _ = selection(True, 4.75)
    result = rebin(state, 2.)
    project = tmp_path / "m82.srproj"
    saved = ProjectService(state).save(str(project), grant(project, "write"), {})
    assert saved["success"], saved["message"]
    target = StateManager()
    opened = ProjectService(target).reopen(str(project), grant(project, "read"))
    assert opened["success"], opened["message"]
    stored = target.get_spectrum_data("grouped")
    assert result.result_identity == stored.result_identity
    for field in ("freq", "power", "power_err", "unnorm_power", "unnorm_power_err"):
        np.testing.assert_array_equal(getattr(stored, field), getattr(result, field))
    path = tmp_path / "cross.ecsv"
    exported = IOUtilityService(target).export_object(
        "spectrum", "grouped", "ecsv", str(path), grant(path, "write"),
        expected_result_id=stored.result_identity["result_id"],
    )
    assert exported["success"], exported["message"]
    table = Table.read(path, format="ascii.ecsv")
    assert "separately" in table.meta["uncertainty_convention"]
    for field in ("power", "power_err"):
        for part in ("real", "imag"):
            np.testing.assert_array_equal(table[field + "_" + part],
                                          getattr(getattr(result, field), part))
