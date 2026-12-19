"""Check native M82 custom-noise results before and after a unit change."""

import argparse
import json
from pathlib import Path
from zipfile import ZipFile

import numpy as np
from stingray import Powerspectrum

from services.project_archive import ArrayReader, verify
from services.project_service import decode
from tests.check_rxte_peak_handoff import close, read
from tests.mission_rxte import reference_events


def check(legacy, reviewed, signed):
    events = reference_events()
    leahy = Powerspectrum(events.to_lc(1 / 16), norm="leahy")
    frac = leahy.to_norm("frac")
    times = events.time - events.gti[0, 0]
    counts = np.diff(np.searchsorted(times, np.arange(1585) / 16))
    photons = counts.sum()
    assert photons == 3415
    rate = photons / 99
    powers = 2 * abs(np.fft.rfft(counts)[1:-1]) ** 2 / photons
    freq = np.arange(1, 792) * (1 / 99)
    selected = powers[(freq >= 4) & (freq <= 6)]
    assert len(selected) == 198
    amplitude = np.sqrt((selected - 1.95).sum() / photons)
    groups = selected[:196].reshape(-1, 4).mean(axis=1)
    error = np.linalg.norm(groups) * (198 / 196) / (photons * amplitude)
    widths = np.maximum(0, np.minimum(6, freq + 1 / 198) - np.maximum(4, freq - 1 / 198))

    retained = {}
    dataset = None
    for path in (legacy, reviewed, signed):
        source, state, views = read(path, events)
        if dataset is None:
            dataset = source
        assert source == dataset
        spectra = state["spectrum_data"]
        for name, identity in retained.items():
            assert spectra[name].result_identity == identity
        retained = {name: s.result_identity for name, s in spectra.items()}
        for name in (["m82_units"] if path == legacy else ["m82_units", "m82_draft"]):
            for suffix, direct, scale in (("", leahy, 1), ("_frac", frac, rate)):
                ps = spectra[name + suffix]
                assert ps.norm == direct.norm
                for field in ("freq", "power", "power_err", "unnorm_power", "unnorm_power_err"):
                    np.testing.assert_array_equal(getattr(ps, field), getattr(direct, field))
                close(ps.freq, freq)
                close(ps.power, powers / scale)
                close(ps.power_err, powers / scale)
        view = views["Power Spectrum"]
        current = spectra[view["result"]["name"]]
        assert view["resultIdentity"]["resultId"] == current.result_identity["result_id"]
        assert view["result"]["metadata"]["units"] == dict(freq="Hz", power="1 / Hz")
        for field in ("freq", "power"):
            np.testing.assert_array_equal(view["result"][field], getattr(current, field))

        with ZipFile(path) as archive:
            manifest = verify(archive, allocating=True)
            workspace = decode(manifest["workspace"], arrays=ArrayReader(archive, manifest))
        for key, value in (("customLevel", 1.9), ("rmsNoiseLevel", 1.95)):
            field = "QuickLook/PowerSpectrum/index.tsx:toolkit:" + key
            fields = workspace["fields"]
            if path == legacy:
                assert float(fields[field]) == value and field + ":parent" not in fields
            else:
                assert float(fields[field]) == value / rate
                assert json.loads(fields[field + ":parent"]) == [
                    "m82_draft_frac", retained["m82_draft_frac"]["result_id"], "frac",
                ]
        if path == legacy:
            continue
        diagnostics = [v for k, v in views.items() if k.startswith("__diagnostic__:")]
        assert len(diagnostics) == 2
        for name, direct, scale in (("m82_draft", leahy, 1), ("m82_draft_frac", frac, rate)):
            identity = retained[name]["result_id"]
            record, = (r for r in diagnostics if r["result"]["parentResultId"] == identity)
            data = record["result"]["data"]
            assert data["result_id"] == identity and data["norm"] == direct.norm
            assert data["band"] == [4, 6] and data["n_bins"] == len(selected)
            assert data["white_noise_level"] == 1.95 / scale
            assert any("M<30" in w for w in record["warnings"])
            measured = [data["rms"], data["rms_err"]]
            close(measured, [amplitude, error])
            close(measured, direct.compute_rms(4, 6, 1.95 / scale))
            close(data["integrated_power"], (powers - 1.95) @ widths / scale)
            close(data["integrated_power_err"], np.linalg.norm(powers * widths) / scale)
        if path == signed:
            assert view["resultInputs"]["level"] == 1.9 / rate
            assert view["result"]["white_noise_subtracted"]
            assert current.result_identity["provenance"]["parent_result"]["result_id"] == (
                retained["m82_draft_frac"]["result_id"]
            )
            close(current.power, (powers - 1.9) / rate)
            close(current.power_err, powers / rate)
            close(current.unnorm_power, (powers - 1.9) * photons / 2)
            print("Negative bins", (current.power < 0).sum(), "rms", amplitude, error)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for argument in ("legacy", "reviewed", "signed"):
        parser.add_argument(argument, type=Path)
    check(**vars(parser.parse_args()))
