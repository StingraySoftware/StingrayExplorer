"""Verify the native RXTE M82 single spectrum and its period-search handoff.

Follow the Stingray epoch folding example with the real observation:
https://docs.stingray.science/en/latest/notebooks/Pulsar/Pulsar%20search%20with%20epoch%20folding%20and%20Z%20squared.html
Run python -m tests.check_rxte_peak_handoff single.srproj pulse.srproj.
"""

import argparse
from decimal import Decimal
from hashlib import sha256
from pathlib import Path
from zipfile import ZipFile

import numpy as np
import stingray
from stingray import Powerspectrum
from stingray.pulse.pulsar import ef_profile_stat, fold_events
from stingray.pulse.search import epoch_folding_search, phaseogram

from services.project_archive import ArrayReader, verify
from services.project_service import decode
from tests.mission_rxte import reference_events
from tests.rxte_power_cases import single_request


def close(actual, expected):
    # Allow for rounding in phase-boundary differences and summation.
    np.testing.assert_allclose(actual, expected, rtol=2e-12, atol=1e-13)


def read(path, events):
    with ZipFile(path) as archive:
        manifest = verify(archive, allocating=True)
        reader = ArrayReader(archive, manifest)
        state = decode(manifest["state"], arrays=reader)
        views = decode(manifest["renderer"], arrays=reader)
    print(path.name, sha256(path.read_bytes()).hexdigest(), manifest["stingray_version"])
    source = state["event_data"]["m82"]
    for field in ("time", "gti", "energy", "pi", "detector_id", "mjdref", "timesys",
                  "timeref", "ephem", "dt"):
        np.testing.assert_array_equal(getattr(source, field), getattr(events, field))
    return manifest["event_ids"]["m82"], state, views


def check_spectrum(events, dataset, state, views):
    spec = state["spectrum_data"]["m82_ps"]
    view = views["Power Spectrum"]
    request = single_request(dataset, "m82_ps")
    assert view["resultInputs"] == dict(operation="power_spectrum", **request)
    identity = spec.result_identity["result_id"]
    assert view["resultIdentity"]["resultId"] == identity == view["result"]["result_id"]
    assert view["warnings"] == spec.result_identity["warnings"] == view["result"]["warnings"]
    assert view["result"]["metadata"]["units"] == dict(freq="Hz", power="")
    direct = Powerspectrum(events.to_lc(1 / 16), norm="leahy")
    times = events.time - events.gti[0, 0]
    bins = np.diff(np.searchsorted(times, np.arange(1585) / 16))
    assert bins.sum() == 3415
    power = 2 * abs(np.fft.rfft(bins)[1:-1]) ** 2 / bins.sum()
    close(spec.freq, np.arange(1, 792) / 99)
    close(spec.power, power)
    close(spec.power_err, power)
    for field in ("freq", "power", "power_err", "unnorm_power", "unnorm_power_err"):
        np.testing.assert_array_equal(getattr(spec, field), getattr(direct, field))
    for field in ("freq", "power"):
        np.testing.assert_array_equal(view["result"][field], getattr(spec, field))
    diagnostics = {
        record["result"]["kind"]: record["result"] for key, record in views.items()
        if key.startswith("__diagnostic__:") and record["result"]["parentResultId"] == identity
    }
    source = dict(name="m82_ps", expected_result_id=identity)
    assert diagnostics["white-noise"]["inputs"] == source
    assert diagnostics["white-noise"]["data"]["level"] == 2
    search = diagnostics["significance"]
    assert search["inputs"] == dict(**source, threshold=.01, trial_correction=False)
    peaks = search["data"]
    close(peaks["detection_level"], -2 * np.log(.01))
    indices = np.flatnonzero(power > -2 * np.log(.01))
    assert len(indices) == peaks["n_significant"] == 7
    for row, i in zip(peaks["rows"], indices[np.argsort(-power[indices])], strict=True):
        assert row["index"] == i and row["frequency"] == spec.freq[i]
        close(row["power"], power[i])
        close(row["p_value"], np.exp(-power[i] / 2))
        close(row["log_p_value"], -power[i] / 2)
    assert peaks["rows"][0]["index"] == 43
    return spec.freq[43], spec.df


PHASE = np.arange(33) / 32


def exposure(frequency, edges):
    """Intersect each phase interval in each physical rotation with time bins."""
    cycles = np.arange(int(np.ceil(edges[-1] * frequency)))
    spans = (cycles[:, None] + PHASE) / frequency
    return np.array([
        np.maximum(0, np.minimum(b, spans[:, 1:]) - np.maximum(a, spans[:, :-1])).sum(axis=0)
        for a, b in zip(edges[:-1], edges[1:], strict=True)
    ])


def check_trials(times, duration, frequencies, result):
    arrays = result["arrays"]
    np.testing.assert_array_equal(arrays["frequencies"], frequencies)
    assert result["inference"]["global_p_value"] is None
    assert set(result["inference"]["local_probability_status"]) == {"unavailable_quantized_event_times"}
    for i, f in enumerate(frequencies):
        centers, counts, errors = fold_events(
            times, f, nbin=32, ref_time=0, expocorr=False, gti=np.array([[0, duration]])
        )
        expected = np.bincount(np.floor((times * f % 1) * 32).astype(int), minlength=32)
        np.testing.assert_array_equal(centers, PHASE[:-1] + 1 / 64)
        np.testing.assert_array_equal(expected, counts)
        np.testing.assert_array_equal(arrays["count_profiles"][i], counts)
        close(errors, np.sqrt(expected))
        close(arrays["exposure_profiles"][i], exposure(f, [0, duration])[0])
        statistic = ((expected - expected.mean())**2).sum() / expected.mean()
        close(arrays["statistics"][i], statistic)
        close(ef_profile_stat(counts), statistic)

    # The convenience search resets the origin to the first photon and
    # excludes the last. Verify that distinct convention independently.
    axis, example = epoch_folding_search(times, frequencies, nbin=32)
    np.testing.assert_array_equal(axis, frequencies)
    sample = times[:-1] - times[0]
    for f, statistic in zip(axis, example, strict=True):
        counts = np.histogram(sample * f % 1, bins=PHASE)[0]
        close(statistic, ((counts - counts.mean())**2).sum() / counts.mean())
    best = result["candidates"][0]
    assert np.argmax(arrays["statistics"]) == best["index"] == 86
    assert best["frequency"] == frequencies[86]
    print("Stingray", stingray.__version__, "GTI peak", best["frequency"], best["statistic"],
          "example helper peak", axis[np.argmax(example)], max(example))
    return best


def check_fold(times, edges, best, result, matrix):
    f = best["frequency"]
    arrays = result["arrays"]
    assert result["settings"]["effective"]["frequency"] == f
    close(result["statistic"], best["statistic"])
    np.testing.assert_array_equal(arrays["phase_edges"], PHASE)
    np.testing.assert_array_equal(arrays["phase_centers"], PHASE[:-1] + 1 / 64)
    phases = times * f % 1
    counts = np.histogram2d(times, phases, bins=(edges, PHASE))[0]
    seconds = exposure(f, edges)
    suffix = "_matrix" if matrix else ""
    if matrix:
        np.testing.assert_array_equal(arrays["time_edges"], edges)
        close(arrays["time_centers"], (edges[1:] + edges[:-1]) / 2)
        # Native phaseogram draws two cycles and uses the photon span.
        hist, ph, t, _ = phaseogram(times, f, nph=32, nt=32, pepoch=0)
        np.testing.assert_array_equal(ph[:33], PHASE)
        np.testing.assert_array_equal(t, np.linspace(times[0], times[-1], 33))
        np.testing.assert_array_equal(hist[:32].T, np.histogram2d(times, phases, bins=(t, PHASE))[0])
        np.testing.assert_array_equal(hist[:32].sum(axis=1), counts.sum(axis=0))
        print("Different time-bin counts with photon-span edges", np.count_nonzero(hist[:32].T != counts))
    else:
        counts = counts.sum(axis=0)
        seconds = seconds.sum(axis=0)
    assert counts.sum() == len(times) and np.all(seconds > 0)
    np.testing.assert_array_equal(arrays["counts" + suffix], counts)
    np.testing.assert_array_equal(arrays["valid_exposure" + suffix], seconds > 0)
    close(arrays["exposure" + suffix], seconds)
    close(arrays["rate" + suffix], counts / seconds)
    close(arrays["rate_error" + suffix], np.sqrt(counts) / seconds)


def check(single, pulse):
    events = reference_events()
    dataset, original, before = read(single, events)
    current, state, views = read(pulse, events)
    assert current == dataset
    peak, df = check_spectrum(events, dataset, original, before)
    assert check_spectrum(events, dataset, state, views) == (peak, df)
    products = state["analysis_results"]
    start, stop = events.gti[0]
    times = events.time[(events.time >= start) & (events.time < stop)] - start
    assert len(times) == 3415
    for key, label in (("search", "Period Search"), ("fold", "Phase Folding"), ("phaseogram", "Phaseogram")):
        result = products["pulsar_" + key]
        view = views["Pulsar " + label]
        assert view["resultIdentity"]["resultId"] == result["result_id"]
        assert view["resultInputs"]["expected_event_list_id"] == dataset
        assert result["input_summary"]["selected_event_count"] == len(times)
        assert Decimal(result["settings"]["effective"]["reference_time"]) == Decimal.from_float(float(start))
        for name, array in view["result"]["arrays"].items():
            np.testing.assert_array_equal(array, result["arrays"][name])
    freq = np.linspace(peak - df / 2, peak + df / 2, 101)
    best = check_trials(times, stop - start, freq, products["pulsar_search"])
    edges = np.linspace(0, stop - start, 33)
    check_fold(times, edges, best, products["pulsar_fold"], False)
    check_fold(times, edges, best, products["pulsar_phaseogram"], True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("single", type=Path)
    parser.add_argument("pulse", type=Path)
    args = parser.parse_args()
    check(args.single, args.pulse)
