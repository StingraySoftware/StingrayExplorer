"""RXTE PCA M82 amplitudes, normalization and physical units in exported tables."""

import argparse
from hashlib import sha256
import json
from pathlib import Path
from zipfile import ZipFile

import numpy as np
import pytest
from astropy import units as u
from astropy.table import Table
from stingray.varenergyspectrum import CovarianceSpectrum, RmsSpectrum

from services.io_utility_service import IOUtilityService
from services.project_archive import ArrayReader, verify
from services.project_service import decode
from services.state_manager import StateManager
from services.varenergy_service import VarEnergyService
from tests.mission_rxte import load_observation, reference_events
from tests.mission_session import grant_session as grant_session
from tests.test_verified_table import export


KINDS = ("rms_spectrum", "covariance_spectrum", "avg_covariance_spectrum")


def independent(events, kind, duration):
    """Use event inequalities and NumPy FFTs with a common, full reference."""
    n = 1 if duration == 99 else 12
    t = events.gti[0, 0]
    width = duration * 16
    edges = t + np.arange(n * width + 1) / 16
    freq = np.fft.rfftfreq(width, 1 / 16)
    use = (freq >= 0.1) & (freq < 1)
    m = n * use.sum()
    delta = use.sum() / duration
    assert use.sum() == (89 if duration == 99 else 7)

    def fft(times):
        counts = np.diff(np.searchsorted(times, edges)).reshape(n, width)
        assert np.all(counts.sum(axis=1) >= 2)
        return np.fft.rfft(counts)[:, use], counts.sum() / (duration * n)

    reference, reference_rate = fft(events.time)
    ref = 2 * np.mean(abs(reference) ** 2) / duration
    ref_noise = 2 * reference_rate
    bands = np.linspace(0.5, 80, 4)
    output = []
    for lo, hi in zip(bands[:-1], bands[1:], strict=True):
        sub, rate = fft(events.time[(events.energy >= lo) & (events.energy < hi)])
        power = 2 * np.mean(abs(sub) ** 2) / duration
        noise = 2 * rate
        if kind == "rms_spectrum":
            amplitude = np.sqrt(abs(power - noise) * delta)
            rms_noise = np.sqrt(noise * delta)
            error = np.sqrt(
                (amplitude**4 + rms_noise**4 + 2 * amplitude * rms_noise)
                / (4 * m * amplitude**2)
            )
        else:
            cross = 2 * np.mean(sub.conj() * reference) / duration - noise
            bias = (power * ref_noise + ref * noise - noise * ref_noise) / m
            scale = np.sqrt(delta / (ref - ref_noise))
            amplitude = abs(cross) * scale
            error = scale * np.sqrt(
                ref * (power - (abs(cross)**2 - bias) / (ref - ref_noise)) / (2 * m)
            )
        output.append([amplitude, error, rate])
    return np.asarray(output).T


def compare(data, kind, norm):
    events = reference_events()
    start, stop = events.gti[0]
    inside = events.apply_mask((events.time >= start) & (events.time < stop))
    inside.gti = events.gti
    duration = 99 if kind == "covariance_spectrum" else 8
    if kind != "rms_spectrum":
        assert data["segment_size"] == duration
    direct = (RmsSpectrum if kind == "rms_spectrum" else CovarianceSpectrum)(
        inside, energy_spec=(0.5, 80.0, 3, "lin"), freq_interval=[0.1, 1.0],
        bin_time=1 / 16, segment_size=duration, norm=norm,
    )
    np.testing.assert_array_equal(data["energy"], direct.energy)
    np.testing.assert_allclose(data["energy"], np.linspace(0.5, 80, 4)[:-1] + 13.25)
    amplitude, error, rate = independent(inside, kind, duration)
    for field, measured in (("spectrum", amplitude), ("spectrum_error", error)):
        np.testing.assert_allclose(data[field], getattr(direct, field), rtol=2e-13, atol=2e-13)
        expected = measured / rate if norm == "frac" else measured
        np.testing.assert_allclose(data[field], expected, rtol=2e-12, atol=2e-14)


@pytest.mark.parametrize("kind", KINDS)
def test_energy_amplitude_units(grant_session, tmp_path, kind):
    grant_session.submit(_export_amplitudes, tmp_path, kind).result(timeout=60)


def _export_amplitudes(directory, kind):
    state = StateManager()
    load_observation(state)
    svc = VarEnergyService(state)
    tool = IOUtilityService(state)
    for norm in ("abs", "frac"):
        params = dict(
            event_list_name="m82", bin_time=1 / 16, freq_min=0.1, freq_max=1,
            energy_min=0.5, energy_max=80, n_bands=3, norm=norm, output_name=norm,
        )
        if kind != "covariance_spectrum":
            params["segment_size"] = 8
        response = getattr(svc, kind)(**params)
        assert response["success"], response["message"]
        data = response["data"]
        compare(data, kind, norm)
        identity = response["stored_result"]["result_id"]
        expected = u.ct / u.s if norm == "abs" else u.one
        units = {"energy": "keV", "spectrum": str(expected), "spectrum_error": str(expected)}
        for fmt in ("json", "ecsv", "fits"):
            destination = directory / f"{norm}.{fmt}"
            receipt = export(tool, norm, destination, identity)
            assert receipt["success"], receipt["message"]
            if fmt == "json":
                document = json.loads(destination.read_bytes())
                assert document["column_units"] == units
                assert document["metadata"]["provenance"]["result_id"] == identity
                columns = document["columns"]
            else:
                columns = Table.read(destination)
                assert columns["energy"].unit == u.keV
                for field in ("spectrum", "spectrum_error"):
                    unit = columns[field].unit
                    assert (unit if unit is not None else u.one) == expected
            for field in units:
                np.testing.assert_array_equal(columns[field], data[field])
        assert state.get_analysis_result(norm)["metadata"]["units"] == units


def test_combined_spectrum_labels_dimensionless_columns(grant_session, tmp_path):
    grant_session.submit(_export_combined, tmp_path).result(timeout=60)


def _export_combined(directory):
    state = StateManager()
    load_observation(state)
    response = VarEnergyService(state).variable_energy_spectrum(
        "m82", bin_time=0.1, segment_size=8, freq_min=0.1, freq_max=1,
        energy_min=0.5, energy_max=10, n_bands=5, output_name="combined",
    )
    assert response["success"], response["message"]
    record = state.get_analysis_result("combined")
    identity = response["stored_result"]["result_id"]
    destination = directory / "combined.json"
    receipt = export(IOUtilityService(state), "combined", destination, identity)
    assert receipt["success"], receipt["message"]
    document = json.loads(destination.read_bytes())
    units = {
        "energy": "keV", "counts": "ct", "counts_error": "ct",
        "rms": "", "rms_error": "", "lag": "s", "lag_error": "s",
    }
    assert document["column_units"] == units
    assert document["metadata"]["metadata"]["units"] == record["metadata"]["units"] == units
    assert document["metadata"]["provenance"] == record["provenance"]
    for field in units:
        assert document["columns"][field] == record[field]
    assert record["rms"][0] is record["rms_error"][0] is None


def read_native(path):
    with ZipFile(path) as archive:
        manifest = verify(archive, allocating=True)
        reader = ArrayReader(archive, manifest)
        state = decode(manifest["state"], arrays=reader)
        renderer = decode(manifest["renderer"], arrays=reader)
    print(path.name, sha256(path.read_bytes()).hexdigest(), manifest["stingray_version"])
    events = reference_events()
    for field in ("time", "gti", "energy", "pi", "mjdref", "timesys", "timeref"):
        np.testing.assert_array_equal(getattr(state["event_data"]["m82"], field), getattr(events, field))
    return manifest["event_ids"]["m82"], state["analysis_results"], renderer


def check_desktop(project, original, exported):
    dataset, records, views = read_native(project)
    for name, kind, norm, label in (
        ("m82_avg", "avg_covariance_spectrum", "abs", "Averaged Covariance Spectrum"),
        ("m82_cov", "covariance_spectrum", "abs", "Covariance Spectrum"),
        ("m82_rms", "rms_spectrum", "abs", None),
        ("m82_fractional", "rms_spectrum", "frac", "RMS Energy Spectrum"),
    ):
        record = records[name]
        provenance = record["provenance"]
        assert provenance["input_source"]["dataset_id"] == dataset
        assert provenance["input_source"]["selection"] is None
        params = provenance["parameters"]
        assert params["bin_time"] == 1 / 16 and params["norm"] == norm == record["norm"]
        assert params["n_bands"] == 3 and not params["log_bands"]
        assert [params["freq_min"], params["freq_max"]] == [0.1, 1]
        assert [params["energy_min"], params["energy_max"]] == [0.5, 80]
        assert params.get("ref_band") is None
        assert params["segment_size"] == (99 if kind == "covariance_spectrum" else 8)
        unit = "ct / s" if norm == "abs" else ""
        assert record["metadata"]["units"] == {
            "energy": "keV", "spectrum": unit, "spectrum_error": unit,
        }
        compare(record, kind, norm)
        if label:
            snapshot = views[label]
            assert snapshot["resultIdentity"]["resultId"] == provenance["result_id"]
            for key in ("energy", "spectrum", "spectrum_error", "norm"):
                assert snapshot["result"][key] == record[key]
        print(name, provenance["result_id"], unit or "dimensionless")
    if original is not None:
        prior_dataset, prior, _ = read_native(original)
        assert prior_dataset == dataset
        legacy = prior["legacy_avg"]
        assert records["legacy_avg"] == legacy
        assert legacy["metadata"]["units"] == {"energy": "keV"}
        raw = exported.read_bytes()
        document = json.loads(raw)
        assert document["column_units"] == records["m82_avg"]["metadata"]["units"]
        assert document["metadata"]["provenance"] == legacy["provenance"]
        for field in ("energy", "spectrum", "spectrum_error"):
            assert document["columns"][field] == legacy[field] == records["m82_avg"][field]
        print(exported.name, sha256(raw).hexdigest())


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project", type=Path)
    parser.add_argument("--legacy", nargs=2, type=Path, metavar=("ORIGINAL", "JSON"))
    args = parser.parse_args()
    check_desktop(args.project, *(args.legacy or (None, None)))
