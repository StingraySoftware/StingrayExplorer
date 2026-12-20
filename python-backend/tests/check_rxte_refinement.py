"""Reproduce the two-harmonic M82 period-search refinement in qualification.rst."""

import argparse
from decimal import Decimal
from pathlib import Path
import zipfile

from astropy import units as u
import numpy as np
from scipy.optimize import minimize_scalar
import stingray
from stingray.pulse.pulsar import fold_events, phase_exposure, pulse_phase, z_n_events

from services.project_archive import ArrayReader, verify
from services.project_service import ProjectService, decode
from services.state_manager import StateManager
from tests.mission_rxte import reference_events
from tests.mission_session import _start_session, grant
from tests.pulsar_export_reference import _assert_complete_export, _read_export


def sample():
    events = reference_events()
    origin = events.gti[0, 0]
    time = events.time - origin
    events.gti = origin + np.array([[0, 9], [14, 25]])
    selected = time[(time >= 0) & ((time < 9) | (time >= 14)) & (time < 25)]
    assert len(selected) == 720
    return events, selected


def fit(times):
    def objective(delta):
        return (
            -2
            / len(times)
            * sum(
                abs(np.exp(2j * np.pi * h * times * (2.024 + delta)).sum()) ** 2
                for h in (1, 2)
            )
        )

    peak = minimize_scalar(
        objective, bounds=(-0.004, 0.004), method="bounded", options={"xatol": 1e-14}
    )
    return 2.024 + peak.x, -peak.fun


def phase_profile(times, frequency):
    intervals = np.array([[0, 9], [14, 25]])
    phase, counts, errors = fold_events(times, frequency, nbin=16, gti=intervals, expocorr=False)
    np.testing.assert_array_equal(phase, (np.arange(16) + 0.5) / 16)
    expected = np.bincount(np.floor((times * frequency % 1) * 16).astype(int), minlength=16)
    np.testing.assert_array_equal(counts, expected)
    np.testing.assert_array_equal(errors, np.sqrt(expected))
    # Integrate each individual cycle/bin intersection, including partial cycles.
    edges = np.arange(16 * int(np.ceil(25 * frequency)) + 1) / (16 * frequency)
    exposure = sum(
        np.diff(np.clip(edges, low, high)).reshape(-1, 16).sum(axis=0)
        for low, high in intervals
    )
    native = phase_exposure(0, 25, 1 / frequency, nbin=16, gti=intervals)
    # Stingray returns relative exposure. Convert to seconds using the GTI sum.
    np.testing.assert_allclose(exposure, 20 * native / native.sum(), rtol=0, atol=1e-13)
    return phase, counts, errors, exposure


def check_fold(record, times, search, exported):
    assert record["source_event_list"] == search["source_event_list"]
    settings = record["settings"]["effective"]
    assert settings["reference_time"] == search["settings"]["effective"]["reference_time"]
    assert settings["frequency"] == search["refinement"]["frequency"]
    assert settings["nbin"] == 16
    phase, counts, errors, exposure = phase_profile(times, settings["frequency"])
    table, metadata = _read_export(exported, exported.suffix[1:])
    _assert_complete_export(record, table, metadata)
    assert table["counts"].unit == u.ct and table["exposure"].unit == u.s
    assert table["rate"].unit == table["rate_error"].unit == u.ct / u.s
    np.testing.assert_array_equal(table["phase_centers"], phase)
    np.testing.assert_array_equal(table["counts"], counts)
    np.testing.assert_allclose(table["exposure"], exposure, rtol=0, atol=1e-13)
    np.testing.assert_allclose(table["rate"], counts / exposure, rtol=1e-13, atol=0)
    np.testing.assert_allclose(table["rate_error"], errors / exposure, rtol=1e-13, atol=0)
    print("Selected photons", counts.sum(), "exposure", exposure.sum(), "s")
    print("Max deltas", [
        float(np.max(abs(table[key] - ref))) for key, ref in (
            ("exposure", exposure), ("rate", counts / exposure), ("rate_error", errors / exposure)
        )
    ])


def compare(record, times):
    grid = np.linspace(1.96, 2.04, 21)
    # Stingray's compiled event statistic accepts binary64 reduced phases;
    # retain native arrival precision for localization and phase calculation.
    direct = [z_n_events(pulse_phase(times, freq).astype(np.float64), 2) for freq in grid]
    np.testing.assert_array_equal(record["arrays"]["frequencies"], grid)
    # The unbinned statistic uses all photons. The accelerated z_n_search
    # in the worked example quantizes phases to profile bins.
    np.testing.assert_allclose(record["arrays"]["statistics"], direct, atol=1e-11, rtol=0)
    for index, frequency in enumerate(grid):
        _, counts, _, exposure = phase_profile(times, frequency)
        np.testing.assert_array_equal(record["arrays"]["count_profiles"][index], counts)
        np.testing.assert_allclose(record["arrays"]["exposure_profiles"][index], exposure, rtol=0, atol=1e-13)
    assert record["candidates"][0]["frequency"] == 2.024
    fitted = record["refinement"]
    peak, value = fit(times)
    samples = [fit(np.delete(times, i))[0] for i in range(len(times))]
    jackknife = np.std(samples) * np.sqrt(len(times) - 1)
    np.testing.assert_allclose(fitted["frequency"], peak, atol=1e-9, rtol=0)
    np.testing.assert_allclose(fitted["statistic"], value, rtol=1e-12, atol=0)
    np.testing.assert_allclose(fitted["frequency_error"], jackknife, rtol=0.015, atol=0)
    return jackknife


def prepare(destination):
    _start_session()
    state = StateManager()
    events, _ = sample()
    state.add_event_data("m82_gap", events)
    result = ProjectService(state).save(str(destination), grant(destination, "write"), {})
    assert result["success"], result["message"]


def check(project, exported, fold=None):
    with zipfile.ZipFile(project) as archive:
        manifest = verify(archive, allocating=True)
        state = decode(manifest["state"], arrays=ArrayReader(archive, manifest))
    source, times = sample()
    saved = state["event_data"]["m82_gap"]
    for field in ("time", "gti", "energy", "pi", "detector_id", "mjdref", "timesys", "timeref", "dt"):
        np.testing.assert_array_equal(getattr(saved, field), getattr(source, field))
    record = state["analysis_results"]["refined"]
    assert record["source_event_list"]["name"] == "m82_gap"
    assert record["source_event_list"]["result_id"] == manifest["event_ids"]["m82_gap"]
    settings = record["settings"]["effective"]
    assert Decimal(settings["reference_time"]) == Decimal.from_float(float(source.gti[0, 0]))
    assert settings["nbin"] == 16 and settings["nharm"] == 2
    assert settings["method"] == "z2_n" and settings["refine_peak"]
    jackknife = compare(record, times)
    assert record["inference"]["global_p_value"] is None
    table, metadata = _read_export(exported, exported.suffix[1:])
    _assert_complete_export(record, table, metadata)
    assert table["frequencies"].unit == u.Hz
    assert metadata["pulsar_product"]["refinement"] == record["refinement"]
    if fold:
        check_fold(state["analysis_results"]["pulsar_fold"], times, record, fold)
    print("Archive", manifest["stingray_version"], "direct", stingray.__version__)
    print(record["refinement"], "delete-one error", jackknife)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project", type=Path)
    parser.add_argument("export", nargs="?", type=Path)
    parser.add_argument("--fold", type=Path)
    parser.add_argument("--prepare", action="store_true")
    args = parser.parse_args()
    if args.prepare:
        prepare(args.project)
    elif args.export:
        check(args.project, args.export, args.fold)
    else:
        parser.error("Provide a project and export or choose --prepare")
