"""Var-energy, correlation and dead-time results stored under an output name.

Each analysis returns the same response with or without ``output_name``; with
one, a record is published to ``analysis_results`` that the registry
identifies by its operation, that a project saves and reopens with identical
values and provenance, and that General I/O exports as verified tables.
"""

import json
import math

import numpy as np
import pytest
from astropy.io import fits
from astropy.table import Table
from stingray import EventList

from services.color_service import ColorService
from services.correlation_service import CorrelationService
from services.deadtime_service import DeadtimeService
from services.cospectral_significance import CospectralRequest, CospectralService
from services.cross_products import CovarianceRequest, CrossProductService
from services.curve_pairs import CurvePairRequest, CurvePairService
from services.bayesian_blocks import BlockRequest, BlockService
from services.bayesian_variance import VarianceRequest, VarianceService
from services.harmonic_waveform import WaveformRequest, WaveformService
from services.curve_segments import SegmentRequest, SegmentService
from services.dynamical_diagnostics import DiagnosticRequest, DiagnosticService
from services.spectrum_service import SpectrumService
from services.pulsar_scan import ScanRequest, ScanService
from services.pulsed_fraction import BandRequest, BandService
from services.phase_dispersion import DispersionRequest, DispersionService
from services.cross_delay import DelayRequest, DelayService
from services.curve_likelihood import CurveLikelihood, LikelihoodRequest
from services.fit_comparison import CompareRequest, CompareService
from services.multitaper import MultitaperRequest, MultitaperService
from services.gti_periodogram import GtiPeriodogramRequest, GtiPeriodogramService
from services.io_utility_service import IOUtilityService
from services.lomb_scargle import LombScargleService
from services.project_service import ProjectService
from services.result_registry import kind_of
from services.state_manager import StateManager
from services.stored_results import STORED_OPERATIONS, list_stored_records
from services.timing_service import TimingService
from services.varenergy_service import VarEnergyService
from tests.test_io_utility_service import TEST_SECRET, make_grant
from tests.test_varenergy_service import modulated_event_list

ESPEC = dict(energy_min=0.5, energy_max=10.0, n_bands=4)
COLORS = dict(
    color1_soft=(0.5, 2.0),
    color1_hard=(2.0, 4.0),
    color2_soft=(4.0, 6.0),
    color2_hard=(6.0, 10.0),
    intensity_band=(0.5, 10.0),
    segment_size=8.0,
    hid_color="color2",
)
FREQ = dict(freq_min=0.1, freq_max=1.0)
VARENERGY = dict(bin_time=0.0625, **ESPEC)


@pytest.fixture(autouse=True)
def file_grant_secret(monkeypatch):
    monkeypatch.setenv("STINGRAY_FILE_GRANT_SECRET", TEST_SECRET)


@pytest.fixture(scope="module")
def inputs():
    """Event lists shared (read-only) by every case."""
    rng = np.random.default_rng(42)
    dead = EventList(
        time=np.sort(rng.uniform(0.0, 200.0, 60000)), gti=[[0.0, 200.0]]
    ).apply_deadtime(0.0025)
    detectors = {}
    for name, seed in (("det_a", 11), ("det_b", 12)):
        times = np.sort(np.random.default_rng(seed).uniform(0.0, 64.0, 20000))
        detectors[name] = EventList(time=times, gti=[[0.0, 64.0]]).apply_deadtime(
            0.0025
        )
    return {
        "mod": modulated_event_list(n_events=40000),
        "mod2": modulated_event_list(seed=23, n_events=40000),
        "dead": dead,
        **detectors,
    }


def _state(inputs):
    state = StateManager()
    for name, events in inputs.items():
        state.add_event_data(name, events)
    state.add_lightcurve_data("sampled", inputs["mod"].to_lc(dt=0.125))
    return state


def _product_request(state, operation):
    """Build real parent products only for cases using their saved identities."""
    if operation == "pulsar_scan":
        return dict(event_list_name="mod", expected_event_list_id=state.get_event_identity("mod"),
                    mode="acceleration", frequency_min=1., frequency_max=2., frequency_count=5,
                    acceleration_min=-1., acceleration_max=1., acceleration_count=3, nharm=1)
    if operation == "pulsed_fraction":
        return dict(event_list_name="mod", expected_event_list_id=state.get_event_identity("mod"),
                    axis="energy", edges=[0.5, 2., 4., 10.], frequency=2., nbin=8, fixed_model=True)
    if operation == "phase_dispersion":
        return dict(name="sampled", expected_result_id=state.get_lightcurve_identity("sampled"),
                    frequency_min=0.9, frequency_max=1.1, frequency_count=11, nbin=8)
    if operation == "curve_likelihood":
        return dict(name="sampled", expected_result_id=state.get_lightcurve_identity("sampled"), method="poisson")
    if operation == "psd_comparison":
        from tests.test_fit_comparison import make_fits

        if not state.has_spectrum_data("parent"):
            result = SpectrumService(state).create_averaged_power_spectrum(
                "mod", dt=0.125, segment_size=8.0, norm="leahy", output_name="parent"
            )
            assert result["success"], result
            return make_fits(state)
        return dict(fit_names=["noise", "peak"], expected_fit_ids=[
            state.get_analysis_result(name)["result_id"] for name in ("noise", "peak")
        ])
    if operation in ("multitaper", "bayesian_blocks", "bayesian_excess_variance", "harmonic_waveform"):
        from tests.mission_rxte import reference_events

        if state.get_lightcurve_data("m82_counts") is None:
            state.add_lightcurve_data("m82_counts", reference_events().to_lc(dt=0.125))
        parameters = dict(name="m82_counts", expected_result_id=state.get_lightcurve_identity("m82_counts"))
        if operation == "harmonic_waveform":
            parameters["fundamental_bin"] = 8
        return parameters
    if operation == "gti_periodogram":
        return dict(name="sampled", expected_result_id=state.get_lightcurve_identity("sampled"))
    if operation == "dynamical_cross_spectrum":
        if state.get_lightcurve_data("reference") is None:
            state.add_lightcurve_data("reference", state.get_event_data("mod2").to_lc(dt=0.125))
        names = ["sampled", "reference"]
        return dict(operation=operation, lightcurve_names=names, segment_size=8.0,
                    expected_lightcurve_ids=[state.get_lightcurve_identity(name) for name in names])
    if operation == "lightcurve_segments":
        return dict(name="sampled", expected_result_id=state.get_lightcurve_identity("sampled"), segment_size=8.0)
    if operation not in {"cross_delay", "dynamical_diagnostic", "cospectral_significance", "complex_covariance"}:
        return {}
    dynamic = operation == "dynamical_diagnostic"
    name = "test_dynamic" if dynamic else "test_pair"
    if not state.has_spectrum_data(name):
        spectra = SpectrumService(state)
        if dynamic:
            result = spectra.create_dynamical_power_spectrum("mod", 0.125, 8.0, output_name=name)
        else:
            result = spectra.create_averaged_cross_spectrum("mod", "mod2", 0.125, 8.0, output_name=name)
        assert result["success"], result
    identity = state.get_spectrum_data(name).result_identity["result_id"]
    if dynamic:
        return dict(spectrum_name=name, expected_result_id=identity, method="ridge", freq_min=0.1, freq_max=2.0)
    if operation == "cross_delay":
        return dict(name=name, expected_result_id=identity,minimum_frequency=0.1, maximum_frequency=4., maximum_delay=1.5)
    if operation == "cospectral_significance":
        return dict(name=name, expected_result_id=identity, independent_noise=True)
    return dict(name=name, expected_result_id=identity, reference_noise=0.0)


# operation -> (call(state, **kw), columns that must be stored unchanged)
CASES = {
    "pulsar_scan": (
        lambda s, **kw: ScanService(s).run(ScanRequest(
            **_product_request(s, "pulsar_scan"), **kw
        )),
        ("freq", "acceleration", "fdot", "statistic", "row", "photons"),
    ),
    "pulsed_fraction": (
        lambda s, **kw: BandService(s).run(BandRequest(
            **_product_request(s, "pulsed_fraction"), **kw
        )),
        ("band_low", "band_high", "photons", "pulsed_fraction", "upper_bound"),
    ),
    "phase_dispersion": (
        lambda s, **kw: DispersionService(s).run(DispersionRequest(
            **_product_request(s, "phase_dispersion"), **kw
        )),
        ("freq", "theta", "occupied_bins", "singleton_bins"),
    ),
    "cross_delay": (
        lambda s, **kw: DelayService(s).run(DelayRequest(
            **_product_request(s, "cross_delay"), **kw
        )),
        ("freq", "cross_real", "cross_imag", "model_real", "model_imag", "residual_real", "residual_imag"),
    ),
    "curve_likelihood": (
        lambda s, **kw: CurveLikelihood(s).run(LikelihoodRequest(
            **_product_request(s, "curve_likelihood"), **kw
        )),
        ("bin_index", "offset", "exposure", "rate", "predicted_rate", "residual", "log_density"),
    ),
    "psd_comparison": (
        lambda s, **kw: CompareService(s).run(CompareRequest(
            **_product_request(s, "psd_comparison"), **kw
        )),
        ("fit_index", "n_free", "log_likelihood", "aic", "bic", "delta_log_likelihood", "delta_aic", "delta_bic"),
    ),
    "multitaper": (
        lambda s, **kw: MultitaperService(s).run(MultitaperRequest(
            **_product_request(s, "multitaper"), **kw
        )),
        ("freq", "power", "power_err", "log_power_variance"),
    ),
    "gti_periodogram": (
        lambda s, **kw: GtiPeriodogramService(s).run(GtiPeriodogramRequest(
            **_product_request(s, "gti_periodogram"), **kw
        )),
        ("freq", "power", "power_err", "window_leahy", "retained"),
    ),
    "dynamical_cross_spectrum": (
        lambda s, **kw: CurvePairService(s).run(CurvePairRequest(
            **_product_request(s, "dynamical_cross_spectrum"), **kw
        )),
        ("time", "freq", "power_real", "power_imag", "phase"),
    ),
    "harmonic_waveform": (
        lambda s, **kw: WaveformService(s).run(WaveformRequest(
            **_product_request(s, "harmonic_waveform"), **kw
        )),
        ("phase", "rate", "rate_err"),
    ),
    "bayesian_excess_variance": (
        lambda s, **kw: VarianceService(s).run(VarianceRequest(
            **_product_request(s, "bayesian_excess_variance"), **kw
        )),
        ("scatter_dex", "cdf"),
    ),
    "bayesian_blocks": (
        lambda s, **kw: BlockService(s).run(BlockRequest(**_product_request(s, "bayesian_blocks"), **kw)),
        ("first_bin", "stop_bin", "start", "stop", "exposure", "counts", "rate", "rate_low", "rate_high"),
    ),
    "lightcurve_segments": (
        lambda s, **kw: SegmentService(s).run(SegmentRequest(**_product_request(s, "lightcurve_segments"), **kw)),
        ("time", "start", "stop", "mean_rate", "sample_rms", "excess_variance", "fractional_variability"),
    ),
    "dynamical_diagnostic": (
        lambda s, **kw: DiagnosticService(s).run(DiagnosticRequest(**_product_request(s, "dynamical_diagnostic"), **kw)),
        ("time", "freq", "power"),
    ),
    "cospectral_significance": (
        lambda s, **kw: CospectralService(s).run(CospectralRequest(**_product_request(s, "cospectral_significance"), **kw)),
        ("freq", "cospectrum", "log10_p_local", "log10_p_bonferroni", "significant"),
    ),
    "complex_covariance": (
        lambda s, **kw: CrossProductService(s).complex_covariance(CovarianceRequest(
            **_product_request(s, "complex_covariance"), **kw
        )),
        ("freq", "reference_power", "covariance_real", "covariance_imag", "error_real", "error_imag", "defined"),
    ),
    "lomb_scargle": (
        lambda s, **kw: LombScargleService(s).calculate("sampled", 0.1, 1.0, 25, **kw),
        ("freq", "power"),
    ),
    "varenergy_rms_spectrum": (
        lambda s, **kw: VarEnergyService(s).rms_spectrum(
            "mod", segment_size=8.0, **FREQ, **VARENERGY, **kw
        ),
        ("energy", "spectrum", "spectrum_error"),
    ),
    "varenergy_lag_spectrum": (
        lambda s, **kw: VarEnergyService(s).lag_spectrum(
            "mod", segment_size=8.0, ref_min=0.5, ref_max=3.0, **FREQ, **VARENERGY, **kw
        ),
        ("energy", "spectrum", "spectrum_error"),
    ),
    "varenergy_excess_variance_spectrum": (
        lambda s, **kw: VarEnergyService(s).excess_variance_spectrum(
            "mod", **VARENERGY, **kw
        ),
        ("energy", "spectrum", "spectrum_error"),
    ),
    "varenergy_variable_energy_spectrum": (
        lambda s, **kw: VarEnergyService(s).variable_energy_spectrum(
            "mod", segment_size=8.0, **FREQ, **VARENERGY, **kw
        ),
        ("energy",),
    ),
    "varenergy_covariance_spectrum": (
        lambda s, **kw: VarEnergyService(s).covariance_spectrum(
            "mod", **FREQ, **VARENERGY, **kw
        ),
        ("energy", "spectrum", "spectrum_error"),
    ),
    "varenergy_averaged_covariance_spectrum": (
        lambda s, **kw: VarEnergyService(s).avg_covariance_spectrum(
            "mod", segment_size=8.0, **FREQ, **VARENERGY, **kw
        ),
        ("energy", "spectrum", "spectrum_error"),
    ),
    "correlation_auto": (
        lambda s, **kw: CorrelationService(s).auto_correlation(
            "mod", dt=0.25, norm="variance", **kw
        ),
        ("time_lags", "corr"),
    ),
    "correlation_cross": (
        lambda s, **kw: CorrelationService(s).cross_correlation(
            "mod", "mod2", dt=0.25, **kw
        ),
        ("time_lags", "corr"),
    ),
    "deadtime_pds_correction": (
        lambda s, **kw: DeadtimeService(s).calculate_pds_correction(
            "dead", dt=0.001, segment_size=20.0, dead_time=0.0025, **kw
        ),
        ("freq", "power_uncorrected", "power_corrected", "power_model"),
    ),
    "deadtime_fad_correction": (
        lambda s, **kw: DeadtimeService(s).calculate_fad_correction(
            "det_a", "det_b", dt=1.0 / 512, segment_size=2.0, **kw
        ),
        ("freq", "pds1", "pds2", "ptot", "cs", "cs_real"),
    ),
    "color_evolution": (
        lambda s, **kw: ColorService(s).color_evolution("mod", **COLORS, **kw),
        (
            "time",
            "start",
            "stop",
            "color1",
            "color1_error",
            "color2",
            "color2_error",
            "intensity",
            "intensity_error",
        ),
    ),
}


def test_every_stored_operation_has_a_case():
    assert set(CASES) == set(STORED_OPERATIONS)


@pytest.fixture(scope="module")
def stored(inputs):
    """One state holding every result, plus each plain and stored response."""
    state = _state(inputs)
    plain, named = {}, {}
    for operation, (call, _) in CASES.items():
        plain[operation] = call(state)
        assert plain[operation]["success"], (operation, plain[operation])
        named[operation] = call(state, output_name=f"stored {operation}")
        assert named[operation]["success"], (operation, named[operation])
    return state, plain, named


@pytest.mark.parametrize("operation", sorted(CASES))
def test_storing_keeps_the_response_and_publishes_an_identified_record(
    stored, operation
):
    state, plain, named = stored
    # The response payload is unchanged by storing.
    assert named[operation]["data"] == plain[operation]["data"]
    assert "name" not in plain[operation]["data"]
    assert "provenance" not in plain[operation]["data"]

    record = state.get_analysis_result(f"stored {operation}")
    key, label, plot = STORED_OPERATIONS[operation]
    kind = kind_of("analysis_results", record)
    assert (kind.key, kind.label, kind.default_plot) == (key, label, plot)
    assert kind.identity == "provenance"
    assert record["name"] == f"stored {operation}"

    data = named[operation]["data"]
    for column in CASES[operation][1]:
        assert record[column] == data[column], column
    assert record["warnings"] == data["warnings"]

    provenance = record["provenance"]
    assert provenance["operation"] == operation
    assert provenance["parameters"]["output_name"] == f"stored {operation}"
    assert provenance["backend_session_id"] == state.session_id
    assert provenance["stingray_version"]
    assert provenance["created_at"]
    # Detached: mutating the response cannot change the stored record.
    data["warnings"].append("mutated")
    assert "mutated" not in record["warnings"]
    data["warnings"].pop()


def test_variable_energy_record_flattens_each_spectrum_into_columns(stored):
    state, _, named = stored
    data = named["varenergy_variable_energy_spectrum"]["data"]
    record = state.get_analysis_result("stored varenergy_variable_energy_spectrum")
    for part in ("counts", "rms", "lag"):
        assert record[part] == data[part]["spectrum"]
        assert record[f"{part}_error"] == data[part]["error"]
    assert record["metadata"]["units"]["lag"] == "s"
    assert record["metadata"]["non_column_fields"] == ["freq_range", "ref_band"]


def test_provenance_records_inputs_and_effective_settings(stored):
    state, _, _ = stored
    lag = state.get_analysis_result("stored varenergy_lag_spectrum")["provenance"]
    assert lag["input_source"] == {
        "kind": "event_list",
        "name": "mod",
        "dataset_id": state.get_event_identity("mod"),
        "selection": None,
    }
    assert lag["parameters"]["ref_band"] == [0.5, 3.0]
    assert lag["parameters"]["segment_size"] == 8.0
    cross = state.get_analysis_result("stored correlation_cross")["provenance"]
    assert cross["input_source"]["names"] == ["mod", "mod2"]
    assert cross["parameters"]["mode"] == "same"
    pds = state.get_analysis_result("stored deadtime_pds_correction")["provenance"]
    assert pds["parameters"]["dead_time"] == 0.0025
    assert pds["parameters"]["requested_dt"] == 0.001
    cov = state.get_analysis_result("stored varenergy_covariance_spectrum")
    assert cov["provenance"]["parameters"]["segment_derived_from_longest_gti"] is True
    colors = state.get_analysis_result("stored color_evolution")
    assert colors["provenance"]["parameters"]["color2_bands"] == [
        [4.0, 6.0],
        [6.0, 10.0],
    ]
    assert colors["provenance"]["parameters"]["hid_color"] == "color2"
    assert colors["metadata"]["units"]["intensity"] == "ct / s"
    assert colors["metadata"]["non_column_fields"] == [
        "color1_soft_band",
        "color1_hard_band",
        "color2_soft_band",
        "color2_hard_band",
        "intensity_band",
    ]


def test_results_without_an_output_name_are_not_stored(inputs):
    state = _state(inputs)
    for call, _ in CASES.values():
        assert call(state)["success"]
    assert state.get_analysis_result() == []


@pytest.mark.parametrize("operation", sorted(CASES))
def test_invalid_or_taken_names_fail_before_anything_is_stored(inputs, operation):
    state = _state(inputs)
    call = CASES[operation][0]
    if operation == "psd_comparison":
        _product_request(state, operation)
    before = [(name, id(value)) for name, value in state.get_analysis_result()]
    rejected = call(state, output_name=" padded ")
    assert not rejected["success"]
    assert "whitespace" in rejected["message"]
    assert [(name, id(value)) for name, value in state.get_analysis_result()] == before

    state.add_analysis_result("taken", {"value": [1.0]})
    duplicate = call(state, output_name="taken")
    assert not duplicate["success"]
    assert "already exists" in duplicate["message"]
    assert state.get_analysis_result("taken") == {"value": [1.0]}


def test_stored_results_are_listed_with_their_kind_and_formats(stored):
    state, _, _ = stored
    listed = IOUtilityService(state).list_exportable_objects()
    assert listed["success"], listed
    by_name = {item["name"]: item for item in listed["data"]["objects"]}
    for operation, (key, _, plot) in STORED_OPERATIONS.items():
        entry = by_name[f"stored {operation}"]
        assert entry["object_type"] == "analysis_result"
        assert entry["kind"] == key
        provenance = state.get_analysis_result(entry["name"])["provenance"]
        assert entry["result_id"] == provenance["result_id"]
        assert entry["backend_session_id"] == provenance["backend_session_id"]
        assert (
            state.copy_analysis_result(
                entry["name"], expected_result_id=entry["result_id"]
            )["provenance"]
            == provenance
        )
        with pytest.raises(ValueError, match="identity"):
            state.copy_analysis_result(entry["name"], expected_result_id="stale")
        assert entry["default_plot"] == plot
        assert entry["exportable"] is True, entry
        assert {"csv", "ecsv", "json", "fits"} <= set(entry["formats"])


def test_save_and_reopen_restore_identical_values_and_provenance(stored, tmp_path):
    state, _, _ = stored
    path = tmp_path / "stored.srproj"
    saved = ProjectService(state_manager=state).save(
        str(path), make_grant(path, "write"), {}, None
    )
    assert saved["success"], saved

    reopened_state = StateManager()
    opened = ProjectService(state_manager=reopened_state).reopen(
        str(path), make_grant(path, "read")
    )
    assert opened["success"], opened
    for operation in CASES:
        name = f"stored {operation}"
        original = state.get_analysis_result(name)
        restored = reopened_state.get_analysis_result(name)
        assert restored == original, operation
        assert json.dumps(restored, sort_keys=True) == json.dumps(
            original, sort_keys=True
        )
        assert (
            kind_of("analysis_results", restored).key == STORED_OPERATIONS[operation][0]
        )


def _same(actual, expected):
    assert len(actual) == len(expected)
    for got, want in zip(actual, expected):
        if want is None:
            assert got is None or (isinstance(got, float) and math.isnan(got))
        else:
            assert got == pytest.approx(want, rel=0, abs=0)


@pytest.mark.parametrize("operation", sorted(CASES))
@pytest.mark.parametrize("export_format", ["json", "ecsv", "fits", "csv"])
def test_stored_results_export_their_columns_and_provenance(
    stored, operation, export_format, tmp_path
):
    state, _, _ = stored
    name = f"stored {operation}"
    record = state.get_analysis_result(name)
    path = tmp_path / f"export.{export_format}"
    result = IOUtilityService(state).export_object(
        "analysis_result", name, export_format, str(path), make_grant(path, "write")
    )
    assert result["success"], result
    assert result["data"]["verified"] is True
    assert result["data"]["row_count"] == len(record[CASES[operation][1][0]])
    columns = CASES[operation][1]
    if export_format == "json":
        payload = json.loads(path.read_text(encoding="utf-8"))
        for column in columns:
            assert payload["columns"][column] == record[column]
        units = record["metadata"]["units"]
        for column, unit in units.items():
            assert payload["column_units"][column] == unit
        assert payload["metadata"]["provenance"] == record["provenance"]
        assert payload["metadata"]["name"] == name
    elif export_format == "ecsv":
        table = Table.read(path, format="ascii.ecsv")
        for column in columns:
            if isinstance(record[column][0], bool):
                assert table[column].dtype.kind == "b"
                assert table[column].tolist() == record[column]
                continue
            _same(
                np.ma.filled(table[column].astype(float), np.nan).tolist(),
                record[column],
            )
        assert table.meta["provenance"]["operation"] == operation
    elif export_format == "fits":
        with fits.open(path, checksum=True) as hdul:
            for column in columns:
                _same(hdul["DATA"].data[column].tolist(), record[column])
    else:
        table = Table.read(path, format="ascii.csv")
        for column in columns:
            if isinstance(record[column][0], bool):
                assert table[column].tolist() == [str(flag) for flag in record[column]]
                continue
            _same(
                np.ma.filled(table[column].astype(float), np.nan).tolist(),
                record[column],
            )


ROUTES = {
    "pulsar_scan": ("/api/pulsar/scan", {}),
    "pulsed_fraction": ("/api/pulsar/pulsed-fraction", {}),
    "phase_dispersion": ("/api/pulsar/phase-dispersion", {}),
    "cross_delay": ("/api/modeling/cross-delay", {}),
    "curve_likelihood": ("/api/modeling/lightcurve", {}),
    "psd_comparison": ("/api/modeling/compare", {}),
    "multitaper": ("/api/spectrum/multitaper", {}),
    "gti_periodogram": ("/api/spectrum/gti-periodogram", {}),
    "dynamical_cross_spectrum": ("/api/spectrum/lightcurve-pair", {}),
    "harmonic_waveform": ("/api/lightcurve/harmonic-waveform", {}),
    "bayesian_excess_variance": ("/api/lightcurve/bayesian-excess-variance", {}),
    "bayesian_blocks": ("/api/lightcurve/bayesian-blocks", {}),
    "lightcurve_segments": ("/api/lightcurve/segments", {}),
    "dynamical_diagnostic": ("/api/spectrum/dynamical-diagnostic", {}),
    "cospectral_significance": ("/api/spectrum/cospectral-significance", {}),
    "complex_covariance": ("/api/spectrum/complex-covariance", {}),
    "lomb_scargle": (
        "/api/spectrum/lomb-scargle",
        {"lightcurve_name": "sampled", "freq_min": 0.1, "freq_max": 1.0, "n_freq": 25},
    ),
    "varenergy_rms_spectrum": (
        "/api/varenergy/rms-spectrum",
        {"event_list_name": "mod", "segment_size": 8.0, **FREQ, **VARENERGY},
    ),
    "varenergy_lag_spectrum": (
        "/api/varenergy/lag-spectrum",
        {"event_list_name": "mod", "segment_size": 8.0, **FREQ, **VARENERGY},
    ),
    "varenergy_excess_variance_spectrum": (
        "/api/varenergy/excess-variance",
        {"event_list_name": "mod", **VARENERGY},
    ),
    "varenergy_variable_energy_spectrum": (
        "/api/varenergy/variable-energy-spectrum",
        {"event_list_name": "mod", "segment_size": 8.0, **FREQ, **VARENERGY},
    ),
    "varenergy_covariance_spectrum": (
        "/api/varenergy/covariance-spectrum",
        {"event_list_name": "mod", **FREQ, **VARENERGY},
    ),
    "varenergy_averaged_covariance_spectrum": (
        "/api/varenergy/avg-covariance-spectrum",
        {"event_list_name": "mod", "segment_size": 8.0, **FREQ, **VARENERGY},
    ),
    "correlation_auto": (
        "/api/correlation/auto-correlation",
        {"event_list_name": "mod", "dt": 0.25},
    ),
    "correlation_cross": (
        "/api/correlation/cross-correlation",
        {"event_list_1_name": "mod", "event_list_2_name": "mod2", "dt": 0.25},
    ),
    "deadtime_pds_correction": (
        "/api/deadtime/pds-correction",
        {
            "event_list_name": "dead",
            "dt": 0.001,
            "segment_size": 20.0,
            "dead_time": 0.0025,
        },
    ),
    "deadtime_fad_correction": (
        "/api/deadtime/fad-correction",
        {
            "event_list_1_name": "det_a",
            "event_list_2_name": "det_b",
            "dt": 1.0 / 512,
            "segment_size": 2.0,
        },
    ),
    "color_evolution": (
        "/api/varenergy/color-evolution",
        {"event_list_name": "mod", **COLORS},
    ),
}


@pytest.mark.parametrize("operation", sorted(CASES))
def test_a_stored_response_names_the_identity_of_its_record(stored, operation):
    state, plain, named = stored
    record = state.get_analysis_result(f"stored {operation}")
    result_id = record["provenance"]["result_id"]
    assert isinstance(result_id, str) and len(result_id) == 32
    # The identity travels beside ``data``, so the payload stays unchanged.
    assert "stored_result" not in plain[operation]
    assert named[operation]["stored_result"] == {
        "name": f"stored {operation}",
        "kind": STORED_OPERATIONS[operation][0],
        "result_id": result_id,
        "backend_session_id": state.session_id,
        "created_at": record["provenance"]["created_at"],
    }


def test_each_stored_record_gets_its_own_identity(inputs):
    state = _state(inputs)
    call = CASES["correlation_auto"][0]
    assert call(state, output_name="first")["success"]
    assert call(state, output_name="second")["success"]
    ids = {
        state.get_analysis_result(name)["provenance"]["result_id"]
        for name in ("first", "second")
    }
    assert len(ids) == 2


def test_stored_records_are_listed_without_other_analysis_results(stored):
    state, _, named = stored
    state.add_analysis_result("unrelated table", {"value": [1.0, 2.0]})
    try:
        listing = {entry["name"]: entry for entry in list_stored_records(state)}
    finally:
        state.remove_analysis_result("unrelated table")
    assert "unrelated table" not in listing
    for operation in CASES:
        assert listing[f"stored {operation}"] == named[operation]["stored_result"]


def test_a_stored_record_cannot_be_replaced_under_its_name(inputs):
    state = _state(inputs)
    assert CASES["correlation_auto"][0](state, output_name="run1")["success"]
    before = state.get_analysis_result("run1")
    with pytest.raises(ValueError, match="cannot be replaced"):
        state.add_analysis_result("run1", {"value": [1.0, 2.0]})
    assert state.get_analysis_result("run1") is before


def test_a_timing_output_name_cannot_replace_a_stored_record(inputs):
    state = _state(inputs)
    assert CASES["varenergy_rms_spectrum"][0](state, output_name="run1")["success"]
    before = state.get_analysis_result("run1")
    result = TimingService(state).calculate_time_lags(
        "mod", "mod2", dt=0.0625, segment_size=8.0, output_name="run1"
    )
    assert not result["success"]
    assert "cannot be replaced" in result["message"]
    assert state.get_analysis_result("run1") is before


@pytest.mark.asyncio
async def test_every_route_accepts_an_optional_output_name(inputs):
    import httpx

    from main import create_app
    from tests.backend_auth import (
        TEST_BACKEND_AUTH_HEADERS,
        TEST_BACKEND_SESSION_SECRET,
    )
    from utils.performance_monitor import PerformanceMonitor

    assert set(ROUTES) == set(STORED_OPERATIONS)
    app = create_app(session_secret=TEST_BACKEND_SESSION_SECRET)
    app.state.state_manager = _state(inputs)
    app.state.performance_monitor = PerformanceMonitor()
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://test",
        headers=TEST_BACKEND_AUTH_HEADERS,
    ) as client:
        for operation, (path, body) in ROUTES.items():
            body = {**body, **_product_request(app.state.state_manager, operation)}
            plain = (await client.post(path, json=body)).json()
            named = (
                await client.post(path, json={**body, "output_name": operation})
            ).json()
            assert plain["success"] and named["success"], (operation, named)
            assert named["data"] == plain["data"]
            record = app.state.state_manager.get_analysis_result(operation)
            assert record["provenance"]["operation"] == operation
            assert (
                named["stored_result"]["result_id"]
                == (record["provenance"]["result_id"])
            )
        listing = (await client.get("/api/results/stored")).json()
    # The comparison requires the two saved fits as additional real inputs.
    assert {name for name, _ in app.state.state_manager.get_analysis_result()} == set(ROUTES) | {"noise", "peak"}
    assert listing["success"]
    assert {entry["name"]: entry["kind"] for entry in listing["data"]} == {
        operation: STORED_OPERATIONS[operation][0] for operation in ROUTES
    }


def _timing(state, kind, name=None, maxlag=5):
    timing = TimingService(state)
    options = dict(dt=0.0625, output_name=name)
    if kind == "bispectrum":
        return timing.create_bispectrum("ev1", maxlag=maxlag, **options)
    if kind == "power_colors":
        return timing.calculate_power_colors(
            "ev1",
            segment_size=8.0,
            **options,
            freq_ranges=dict(A=(0.125, 0.5), B=(0.5, 1.0), C=(1.0, 2.0), D=(2.0, 4.0)),
        )
    return getattr(timing, f"calculate_{kind}")(
        "ev1", "ev2", segment_size=8.0, **options
    )


@pytest.mark.parametrize(
    "kind", ["bispectrum", "time_lags", "coherence", "power_colors"]
)
def test_timing_names_are_exclusive_and_persist(loaded_state, kind, tmp_path):
    state = loaded_state
    plain = _timing(state, kind)
    assert plain["success"] and "stored_result" not in plain
    assert not state.get_analysis_result()
    first = _timing(state, kind, "first")
    assert first["success"], first
    original = state.get_analysis_result("first")
    for other in (kind, "coherence", "bispectrum"):
        conflict = _timing(state, other, "first", maxlag=7)
        assert not conflict["success"] and "already exists" in conflict["message"]
        assert state.get_analysis_result("first") is original
    with pytest.raises(ValueError, match="cannot be replaced"):
        state.add_analysis_result("first", {"value": [1.0]})
    assert not _timing(state, kind, "   ")["success"]
    identity = first["stored_result"]
    assert identity["kind"] == kind and identity["result_id"]
    assert list_stored_records(state) == [identity]
    path = tmp_path / "timing.srproj"
    assert ProjectService(state_manager=state).save(
        str(path), make_grant(path, "write"), {}, None
    )["success"]
    reopened = StateManager()
    assert ProjectService(state_manager=reopened).reopen(
        str(path), make_grant(path, "read")
    )["success"]
    assert list_stored_records(reopened) == [identity]
    restored = reopened.get_analysis_result("first")
    if kind == "bispectrum":
        assert restored.maxlag == 5
        np.testing.assert_array_equal(restored.bispec, original.bispec)
    else:
        assert restored == original
    for key, value in plain["data"].items():
        if key not in ("name", "provenance"):
            assert first["data"][key] == value, key


def test_stored_export_cannot_follow_a_reused_name(loaded_state, tmp_path):
    state = loaded_state
    service = CorrelationService(state)
    original = service.auto_correlation("ev1", 0.0625, output_name="ac")[
        "stored_result"
    ]
    old_id = original["result_id"]
    io = IOUtilityService(state)
    catalog = io.list_exportable_objects()["data"]["objects"]
    assert next(item for item in catalog if item["name"] == "ac")["result_id"] == old_id
    path = tmp_path / "old.json"

    def export(identity):
        return io.export_object(
            "analysis_result",
            "ac",
            "json",
            str(path),
            make_grant(path, "write"),
            expected_result_id=identity,
        )

    state.remove_analysis_result("ac")
    assert not export(old_id)["success"] and not path.exists()
    current = service.auto_correlation("ev2", 0.0625, output_name="ac")["stored_result"]
    assert not export(old_id)["success"] and not path.exists()
    assert export(current["result_id"])["success"]
    assert (
        json.loads(path.read_text())["metadata"]["provenance"]["result_id"]
        == current["result_id"]
    )
    del state.get_analysis_result("ac")["provenance"]["result_id"]
    with pytest.raises(ValueError, match="identity"):
        state.copy_analysis_result("ac", expected_result_id=old_id)
    assert state.copy_analysis_result("ac") is not None


@pytest.mark.parametrize("kind", ["bispectrum", "power_colors"])
@pytest.mark.parametrize("fmt", ["json", "ecsv", "fits"])
def test_timing_product_export_readback(loaded_state, kind, fmt, tmp_path):
    state = loaded_state
    result = _timing(state, kind, "measurement")
    product = state.get_analysis_result("measurement")
    io = IOUtilityService(state)
    catalog = io.list_exportable_objects()["data"]["objects"]
    item = next(item for item in catalog if item["name"] == "measurement")
    assert fmt in item["formats"], item
    path = tmp_path / f"measurement.{fmt}"
    out = io.export_object(
        "analysis_result",
        "measurement",
        fmt,
        str(path),
        make_grant(path, "write"),
        expected_result_id=item["result_id"],
    )
    assert out["success"], out
    assert out["data"]["verified"]
    assert out["data"]["result_id"] == item["result_id"]
    assert out["data"]["provenance"]["input_source"]["result_id"] == item["result_id"]
    if fmt == "json":
        payload = json.loads(path.read_text())
        data = payload["columns"]
        assert (
            payload["metadata"]["provenance"]["result_id"]
            == result["stored_result"]["result_id"]
        )
        if kind == "power_colors":
            assert payload["metadata"]["freq_ranges"]["A"] == [0.125, 0.5]
            assert payload["column_units"]["time"] == "s"
            assert data["pc1"] == product["pc1"]
        else:
            assert payload["column_units"]["freq_i"] == "Hz"
            assert payload["column_units"]["lag_j"] == "s"
    elif fmt == "fits":
        with fits.open(path, checksum=True) as hdul:
            data = hdul["DATA"].data.copy()
    else:
        data = Table.read(path, format="ascii.ecsv")
    if kind == "bispectrum":
        n = len(product.freq)
        for key, axis in (("freq", product.freq), ("lag", product.lags)):
            np.testing.assert_array_equal(data[key + "_i"], np.repeat(axis, n))
            np.testing.assert_array_equal(data[key + "_j"], np.tile(axis, n))
        for key in ("bispec_mag", "bispec_phase", "cum3"):
            np.testing.assert_array_equal(data[key], getattr(product, key).ravel())
        np.testing.assert_array_equal(data["bispec_real"], product.bispec.real.ravel())
        np.testing.assert_array_equal(data["bispec_imag"], product.bispec.imag.ravel())
    else:
        for band in product["band_order"]:
            for key in ("power_colors", "band_variance_errors"):
                np.testing.assert_array_equal(data[f"{key}_{band}"], product[key][band])
        for key in ("time", "pc1_err", "hue", "total_rms", "total_rms_err"):
            _same(
                np.ma.filled(np.ma.asarray(data[key], dtype=float), np.nan).tolist(),
                product[key],
            )


def test_concurrent_timing_publication_has_one_winner(loaded_state):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    # Both computations have finished and the name was free when each began.
    timing = TimingService(loaded_state)
    records = [
        _timing(loaded_state, kind)["data"] for kind in ("time_lags", "coherence")
    ]
    barrier = Barrier(2)

    def publish(data):
        data["name"] = "shared"
        data["provenance"]["parameters"]["output_name"] = "shared"
        barrier.wait(timeout=10)
        return timing._timing_result("shared", data, "done", [])

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(publish, records))
    assert sorted(result["success"] for result in results) == [False, True]
    winner = next(result for result in results if result["success"])
    assert loaded_state.get_analysis_result("shared") == winner["data"]
    assert list_stored_records(loaded_state) == [winner["stored_result"]]


DEADTIME_COUNTERS = [
    ("deadtime_pds_correction", "dead"),
    ("deadtime_fad_correction", "det_a"),
    ("deadtime_fad_correction", "det_b"),
]


@pytest.mark.parametrize("operation,target", DEADTIME_COUNTERS)
def test_deadtime_refuses_counter_change_during_calculation(inputs, operation, target):
    import sys

    state = _state(inputs)
    original = state.get_event_identity(target)

    def replace_after_capture(frame, event, result):
        if event == "return" and frame.f_code is StateManager.copy_event_data_with_identity.__code__:
            if result[1] == original:
                state.add_event_data(target, inputs[target])

    previous = sys.getprofile()
    try:
        sys.setprofile(replace_after_capture)
        result = CASES[operation][0](state, output_name="late")
    finally:
        sys.setprofile(previous)
    assert state.get_event_identity(target) != original
    assert not result["success"]
    assert "replaced" in result["message"].lower()
    assert state.get_analysis_result("late") is None


@pytest.mark.asyncio
@pytest.mark.parametrize("operation,target", DEADTIME_COUNTERS)
async def test_deadtime_refuses_replaced_counter(inputs, operation, target):
    from services.job_manager import JobManager
    from tests.test_process_jobs import _client
    from tests.test_workspace_workflow import _empty_app

    app = _empty_app()
    state = app.state.state_manager = _state(inputs)
    jobs = app.state.job_manager = JobManager(state, None, max_workers=1)
    path, body = ROUTES[operation]
    request = dict(body, output_name="stale")
    if target == "dead":
        request["expected_dataset_id"] = state.get_event_identity(target)
    else:
        request["expected_dataset_ids"] = [state.get_event_identity(k) for k in ("det_a", "det_b")]
    state.add_event_data(target, inputs[target])
    try:
        async with await _client(app) as client:
            for background in (False, True):
                result = (await client.post(path, json=dict(request, background=background))).json()
                assert not result["success"], "Reused counter name accepted"
                assert "replaced" in result["message"].lower()
                assert state.get_analysis_result("stale") is None
    finally:
        jobs.shutdown()


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ROUTES)
async def test_stored_event_worker_matches_direct(inputs, operation):
    from services.job_manager import JobManager
    from tests.test_process_jobs import _client, _wait
    from tests.test_workspace_workflow import _empty_app

    app = _empty_app()
    state = app.state.state_manager = _state(inputs)
    jobs = app.state.job_manager = JobManager(state, None, max_workers=1)
    path, body = ROUTES[operation]
    try:
        body = {**body, **_product_request(state, operation)}
        async with await _client(app) as client:
            direct = (await client.post(path, json={**body, "output_name": "direct"})).json()
            assert direct["success"], direct["message"]
            request = {**body, "output_name": "worker", "background": True}
            if operation == "deadtime_pds_correction":
                request["expected_dataset_id"] = state.get_event_identity("dead")
            elif operation == "deadtime_fad_correction":
                request["expected_dataset_ids"] = [state.get_event_identity(k) for k in ("det_a", "det_b")]
            submitted = (await client.post(path, json=request)).json()
            assert submitted["success"], submitted["message"]
            assert "job_id" in submitted["data"], "Background request ran synchronously"
            job_id = submitted["data"]["job_id"]
            job = await _wait(client, job_id)
            assert job["status"] == "completed", job
            result = (await client.get(f"/api/jobs/{job_id}/result")).json()
            assert result["success"]
            assert result["data"] == direct["data"]
            identity = result["stored_result"]
            assert identity["backend_session_id"] == state.session_id
            assert identity["result_id"] != direct["stored_result"]["result_id"]
            assert identity["result_id"] == job["result"]["result_id"]
            assert identity["kind"] == STORED_OPERATIONS[operation][0]
            record = state.get_analysis_result("worker")
            expected = state.get_analysis_result("direct")
            assert record["metadata"] == expected["metadata"]
            provenance = record["provenance"]
            assert provenance["result_id"] == identity["result_id"]
            assert provenance["operation"] == operation
            assert provenance["input_source"] == expected["provenance"]["input_source"]
            if operation == "deadtime_pds_correction":
                assert provenance["input_source"]["dataset_id"] == request["expected_dataset_id"]
            elif operation == "deadtime_fad_correction":
                assert provenance["input_source"]["dataset_ids"] == request["expected_dataset_ids"]
            for column in CASES[operation][1]:
                np.testing.assert_array_equal(record[column], expected[column])
            duplicate = (await client.post(path, json=request)).json()
            assert not duplicate["success"]
            assert state.get_analysis_result("worker") is record
    finally:
        jobs.shutdown()


@pytest.mark.asyncio
async def test_anonymous_selected_correlation_job_retains_no_catalogue_record(inputs):
    from services.job_manager import JobManager
    from tests.test_process_jobs import _client, _wait
    from tests.test_workspace_workflow import _empty_app

    app = _empty_app()
    state = app.state.state_manager = _state(inputs)
    jobs = app.state.job_manager = JobManager(state, None, max_workers=1)
    path, body = ROUTES["correlation_auto"]
    selected = {**body, "selection": {"energy_range": [1.0, 5.0]}}
    try:
        async with await _client(app) as client:
            direct = (await client.post(path, json=selected)).json()
            assert direct["success"] and direct["data"]["selection"]
            submitted = (
                await client.post(path, json={**selected, "background": True})
            ).json()
            job_id = submitted["data"]["job_id"]
            job = await _wait(client, job_id)
            assert job["status"] == "completed", job
            result = (await client.get(f"/api/jobs/{job_id}/result")).json()
            assert result["data"] == direct["data"]
            assert "stored_result" not in result
            assert not state.list_analysis_result_names()
    finally:
        jobs.shutdown()


def test_single_fit_ecsv_preserves_complex_columns_and_identity(tmp_path):
    from tests.test_cross_delay import check_delay_table, delay_for_export

    state, parent, response, identity = delay_for_export()
    path = tmp_path / "delay.ecsv"
    exported = IOUtilityService(state).export_object(
        "analysis_result",
        "delay",
        "ecsv",
        str(path),
        make_grant(path, "write"),
        expected_result_id=identity,
    )
    assert exported["success"], exported
    table = Table.read(path, format="ascii.ecsv")
    check_delay_table(table, parent, response, identity)
