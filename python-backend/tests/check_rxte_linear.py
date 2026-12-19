"""Compare the desktop's linear Fourier groups and constant fit on RXTE PCA."""

import argparse
from pathlib import Path
import zipfile

from astropy import units as u
from astropy.modeling.models import Const1D
from astropy.table import Table
import numpy as np
from scipy.stats import gamma
import stingray
from stingray.modeling import PSDLogLikelihood

from services.project_archive import ArrayReader, verify
from services.project_service import ProjectService, decode
from services.state_manager import StateManager
from tests.mission_rxte import load_observation, reference_events
from tests.mission_session import _start_session, grant

BANDS = {"soft": [0, 64], "hard": [64, 256]}


def prepare(destination):
    _start_session()
    state = StateManager()
    events = load_observation(state)
    for name, band in BANDS.items():
        state.add_event_data(name, events.filter_energy_range(band, use_pi=True))
    saved = ProjectService(state).save(str(destination), grant(destination, "write"), {})
    assert saved["success"], saved["message"]


def independent(events):
    edges = events.gti[0, 0] + np.arange(761) / 8
    counts = np.diff(np.searchsorted(events.time, edges)).reshape(20, 38)
    frequencies = np.arange(1, 19) / 4.75
    kernel = np.exp(-2j * np.pi * np.outer(np.arange(38) / 8, frequencies))
    return counts @ kernel * np.sqrt(2 / counts.sum()), counts.sum()


def close(actual, expected):
    np.testing.assert_allclose(actual, expected, rtol=1e-12, atol=1e-12)


def check_spectrum(directory, spectra, views, raw, cross):
    name = "m82_cross" if cross else "m82_avg"
    grouped = "m82_cross_pairs" if cross else "m82_pairs"
    parent, child = spectra[name], spectra[grouped]
    label = "Averaged Cross Spectrum" if cross else "Averaged Power Spectrum"
    settings = dict(dt=.125, segment_size=4.75, norm="leahy", silent=True)
    view = views[label]
    assert view["resultIdentity"]["resultId"] == child.result_identity["result_id"]
    assert child.result_identity["provenance"]["parent_result"] == {
        "name": name, "result_id": parent.result_identity["result_id"],
        "backend_session_id": parent.result_identity["backend_session_id"],
    }
    if cross:
        bands = [raw.filter_energy_range(b, use_pi=True) for b in BANDS.values()]
        direct = stingray.AveragedCrossspectrum.from_events(*bands, **settings)
        (x, nx), (y, ny) = map(independent, bands)
        value = (x.conj() * y).sum(axis=0)
        product = (abs(x) ** 2).sum(axis=0) * (abs(y) ** 2).sum(axis=0)
        delta = (value**2).real
        err = np.sqrt((product + delta) / 40) + 1j * np.sqrt((product - delta) / 40)
        print("Channel counts", nx, ny)
    else:
        direct = stingray.AveragedPowerspectrum.from_events(raw, **settings)
        x, photons = independent(raw)
        value = (abs(x) ** 2).sum(axis=0)
        err = value / np.sqrt(20)
        print("Total count", photons)
    assert parent.m == direct.m == 20 and child.m == 40
    assert parent.norm == child.norm == "leahy"
    for field in ("power", "power_err", "freq", "unnorm_power", "unnorm_power_err", "gti"):
        np.testing.assert_array_equal(getattr(parent, field), getattr(direct, field))
    close(parent.power, value)
    close(parent.power_err, err)
    centers = np.arange(1.5, 19, 2) / 4.75
    mean = value.reshape(9, 2).mean(axis=1)
    uncertainty = np.linalg.norm(err.real.reshape(9, 2), axis=1) / 2
    if cross:
        uncertainty = uncertainty + .5j * np.linalg.norm(err.imag.reshape(9, 2), axis=1)
    close(child.freq, centers)
    close(child.df, 2 / 4.75)
    close(child.power, mean)
    close(child.power_err, uncertainty)
    native = direct.rebin(f=2)
    assert len(native.freq) in (8, 9)
    close(native.power, mean[:len(native.freq)])
    close(native.freq, centers[:len(native.freq)])
    if not cross:
        close(native.power_err, uncertainty[:len(native.freq)])
    else:
        close(view["result"]["power_phase"], np.angle(mean))
    close(view["result"]["freq"], centers)
    close(view["result"]["power"], abs(mean))
    close(view["result"]["df"], 2 / 4.75)
    table = Table.read(directory / (grouped + ".ecsv"), format="ascii.ecsv")
    assert table.meta["result_identity"] == child.result_identity
    fields = dict(freq=centers, df=2 / 4.75, n_averaged=40, rebin_count=1)
    if cross:
        fields.update(power_real=mean.real, power_imag=mean.imag, power_magnitude=abs(mean),
                      power_phase=np.angle(mean), power_err_real=uncertainty.real,
                      power_err_imag=uncertainty.imag)
    else:
        fields.update(power=mean, power_err=uncertainty)
    check_columns(table, fields)
    print(grouped, "native rows", len(native.freq), "first native vs grouped error",
          native.power_err[0], child.power_err[0], "max power and uncertainty differences",
          max(abs(child.power - mean)), max(abs(child.power_err - uncertainty)))


def check_columns(table, fields):
    assert set(table.colnames) == set(fields) and len(table) == 9
    for field, expected in fields.items():
        unit = {"freq": u.Hz, "df": u.Hz, "power_phase": u.rad}.get(field, u.one)
        assert table[field].unit == unit and not np.ma.is_masked(table[field])
        close(table[field], expected)


def check_fit(directory, fit, view, parent):
    assert fit["parent"]["result_id"] == parent.result_identity["result_id"]
    assert fit["m"] == 20 and fit["grouping"]["bin_counts"] == [2] * 9
    assert view["resultIdentity"]["resultId"] == fit["result_id"]
    power = parent.power
    mean = power.mean()
    error = mean / np.sqrt(360)
    for result in (fit, view["result"]):
        np.testing.assert_array_equal(result["freq"], parent.freq)
        np.testing.assert_array_equal(result["power"], power)
        close(result["model_power"], mean)
        close(result["ratio"], power / mean)
        close(result["parameters"][0]["value"], mean)
        close(result["parameters"][0]["standard_error"], error)
    loglike = gamma.logpdf(power, a=40, scale=mean / 40).sum()
    stats = fit["statistics"]
    close(stats["log_likelihood"], loglike)
    close(stats["aic"], 2 - 2 * loglike)
    close(stats["bic"], np.log(9) - 2 * loglike)
    # Stingray 2.3.2 uses 2m and drops a model-independent normalization.
    # Compare the likelihood difference to the entered starting level.
    reference = PSDLogLikelihood(parent.freq, power, Const1D(), m=40)
    delta = loglike - gamma.logpdf(power, a=40, scale=2 / 40).sum()
    close(reference([mean]) - reference([2.]), 2 * delta)
    print("Noise and local error", mean, error, "Gamma log likelihood", loglike,
          "gain", delta, "Stingray gain", reference([mean]) - reference([2.]))
    table = Table.read(directory / "m82_constant.ecsv", format="ascii.ecsv")
    for field in ("parameters", "statistics", "grouping", "result_id"):
        assert table.meta[field] == fit[field]
    check_columns(table, dict(freq=parent.freq, power=power, model_power=mean, ratio=power / mean,
                              m=40, fourier_bins=2, component_noise=mean))


def check(project):
    raw = reference_events()
    with zipfile.ZipFile(project) as archive:
        manifest = verify(archive, allocating=True)
        reader = ArrayReader(archive, manifest)
        state = decode(manifest["state"], arrays=reader)
        views = decode(manifest["renderer"], arrays=reader)
    print("Desktop", manifest["stingray_version"], "direct", stingray.__version__)
    for name in ("m82", *BANDS):
        direct = raw if name == "m82" else raw.filter_energy_range(BANDS[name], use_pi=True)
        saved = state["event_data"][name]
        for field in ("time", "gti", "energy", "pi", "detector_id", "mjdref", "timesys",
                      "timeref", "ephem", "dt"):
            np.testing.assert_array_equal(getattr(saved, field), getattr(direct, field))
    spectra = state["spectrum_data"]
    for cross in (False, True):
        check_spectrum(project.parent, spectra, views, raw, cross)
    check_fit(project.parent, state["analysis_results"]["m82_constant"],
              views["PSD Fitting"], spectra["m82_pairs"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project", type=Path)
    parser.add_argument("--prepare", action="store_true")
    args = parser.parse_args()
    if args.prepare:
        prepare(args.project)
    else:
        check(args.project)


if __name__ == "__main__":
    main()
