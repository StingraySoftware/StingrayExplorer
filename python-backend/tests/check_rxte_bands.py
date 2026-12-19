"""Validate desktop RXTE M82 variable energy spectra, QDP and XSPEC files."""

import argparse
import json
from pathlib import Path
from zipfile import ZipFile

from astropy.table import Table
import numpy as np
import stingray
from stingray.varenergyspectrum import CountSpectrum, LagSpectrum, RmsSpectrum

from services.project_archive import ArrayReader, verify
from services.project_service import decode
from tests.mission_rxte import reference_events
from tests.test_qdp import auxiliary
from tests.test_xspec_export import check_product


def _fft(events, times):
    edges = events.gti[0, 0] + np.arange(1537) / 16
    counts = np.diff(np.searchsorted(times, edges)).reshape(12, 128)
    # Stingray 2.3.2 excludes segments with fewer than two photons.
    usable = counts.sum(axis=1) >= 2
    return counts, np.fft.rfft(counts)[:, 1:8], usable


def independent(events, edges, values):
    """8 s FFTs, frequencies 1/8 through 7/8 Hz. Full band is the reference."""
    all_counts, ref, valid = _fft(events, events.time)
    assert valid.all() and all_counts.sum() == 3311
    freq = np.fft.rfftfreq(128, 1 / 16)[1:8]
    ref_power = np.mean(abs(ref) ** 2)
    ref_noise = len(events.time) / 12
    for i, (lo, hi) in enumerate(zip(edges[:-1], edges[1:], strict=True)):
        times = events.time[(events.energy >= lo) & (events.energy < hi)]
        assert values["counts"][i] == len(times)
        assert values["counts_error"][i] == np.sqrt(len(times))
        counts, sub, valid = _fft(events, times)
        if not valid.any():
            assert all(
                np.isnan(values[key][i])
                for key in ("rms", "rms_error", "lag", "lag_error")
            )
            continue
        sub_power = np.mean(abs(sub[valid]) ** 2)
        if counts.sum() / 12 >= 10:
            assert valid.all()
            mean_rate = counts.sum() / 96
            # RmsSpectrum takes the magnitude of the signed noise residual.
            variance = abs(2 * sub_power / 8 - 2 * mean_rate) * 7 / 8
            noise = 2 * mean_rate * 7 / 8
            err = np.sqrt(
                (variance**2 + noise**2 + 2 * np.sqrt(variance * noise))
                / (4 * 84 * variance)
            )
            np.testing.assert_allclose(
                [values["rms"][i], values["rms_error"][i]],
                [np.sqrt(variance) / mean_rate, err / mean_rate],
                rtol=2e-12,
                atol=2e-14,
            )
        else:
            assert np.isnan(values["rms"][i]) and np.isnan(values["rms_error"][i])
        cross = (sub[valid].conj() * ref[valid]).mean(axis=0)
        omega = 2 * np.pi * np.average(freq, weights=abs(cross))
        lag = np.angle(cross.mean()) / omega
        # The reference includes the subject. For the common-reference
        # uncertainty Stingray uses full-GTI counts divided by accepted
        # segments for noise and 12 x 7 reference powers for the bias.
        sub_noise = len(times) / sum(valid)
        bias = (
            sub_power * ref_noise + ref_power * sub_noise - sub_noise * ref_noise
        ) / 84
        phase_var = (
            ref_power
            / 168
            * (
                sub_power / (abs(cross.mean()) ** 2 - bias)
                - 1 / (ref_power - ref_noise)
            )
        )
        lag_err = np.sqrt(phase_var) / omega if phase_var >= 0 else np.nan
        np.testing.assert_allclose(
            [values["lag"][i], values["lag_error"][i]],
            [lag, lag_err],
            rtol=2e-12,
            atol=2e-14,
        )
    print("Independent counts, fractional rms, lags and uncertainties verified")


def check(project, qdp, xspec):
    with ZipFile(project) as archive:
        manifest = verify(archive, allocating=True)
        state = decode(manifest["state"], arrays=ArrayReader(archive, manifest))
    obj = state["analysis_results"]["m82_bands"]
    provenance = obj["provenance"]
    print(
        "Desktop",
        manifest["stingray_version"],
        "direct",
        stingray.__version__,
        provenance["result_id"],
    )
    origin = provenance["input_source"]
    assert (
        origin["name"] == "m82" and origin["dataset_id"] == manifest["event_ids"]["m82"]
    )
    assert provenance["parameters"] == dict(
        bin_time=1 / 16,
        segment_size=8,
        requested_segment_size=8,
        freq_min=0.1,
        freq_max=1,
        energy_min=0.5,
        energy_max=80,
        n_bands=7,
        log_bands=True,
        ref_band=None,
        output_name="m82_bands",
    )
    ev = reference_events()
    for field in (
        "time",
        "gti",
        "energy",
        "pi",
        "detector_id",
        "mjdref",
        "timesys",
        "timeref",
    ):
        np.testing.assert_array_equal(
            getattr(state["event_data"]["m82"], field), getattr(ev, field)
        )
    start, stop = ev.gti[0]
    inside = ev.apply_mask((ev.time >= start) & (ev.time < stop), inplace=False)
    inside.gti = ev.gti
    assert len(inside.time) == 3415
    spec = (0.5, 80.0, 7, "log")
    kw = dict(
        energy_spec=spec, freq_interval=[0.1, 1.0], bin_time=1 / 16, segment_size=8.0
    )
    direct = {
        "counts": CountSpectrum(inside, spec),
        "rms": RmsSpectrum(inside, norm="frac", **kw),
        "lag": LagSpectrum(inside, ref_band=None, **kw),
    }
    edges = np.geomspace(0.5, 80.0, 8)
    q = Table.read(qdp, format="ascii.qdp", table_id=0)
    meta = auxiliary(qdp)
    np.testing.assert_array_equal(q["col1"], obj["energy"])
    np.testing.assert_allclose(q["col1_err"], np.diff(edges) / 2, rtol=2e-14, atol=0)
    values = {}
    with ZipFile(xspec) as bundle:
        source = json.loads(bundle.read("source.json"))
        for product in (meta, source):
            assert product["metadata"]["provenance"] == provenance
            # Pre-label projects exported before the dimensionless unit
            # was explicit have null entries for both fractional columns.
            fractional = product["column_units"]["rms"]
            if fractional is None:
                assert "rms" not in obj["metadata"]["units"]
                assert "rms_error" not in obj["metadata"]["units"]
            else:
                assert fractional == ""
            assert product["column_units"] == dict(
                energy="keV",
                counts="ct",
                counts_error="ct",
                lag="s",
                lag_error="s",
                rms=fractional,
                rms_error=fractional,
            )
        assert source["columns"]["energy"] == list(obj["energy"])
        for j, (key, result) in enumerate(direct.items(), 2):
            np.testing.assert_array_equal(result.energy, obj["energy"])
            for suffix, data in [
                ("", result.spectrum),
                ("_error", result.spectrum_error),
            ]:
                column = key + suffix
                measured = np.asarray(obj[column], float)
                values[column] = measured
                np.testing.assert_allclose(measured, data, rtol=2e-13, atol=2e-13)
                qcol = np.ma.asarray(
                    q[f"col{j}" + ("_err" if suffix else "")], dtype=float
                )
                np.testing.assert_array_equal(qcol.filled(np.nan), measured)
                np.testing.assert_array_equal(
                    np.array(source["columns"][column], float), measured
                )
                print(column, measured)
            check_product(
                bundle, key, edges[:-1], edges[1:], values[key], values[key + "_error"]
            )
    independent(inside, edges, values)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("project", "qdp", "xspec"):
        parser.add_argument(key, type=Path)
    check(**vars(parser.parse_args()))
