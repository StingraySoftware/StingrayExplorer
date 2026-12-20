"""Reopen external QDP spectra independently, including masks and band edges."""

import base64
import json

import numpy as np
import pytest
from astropy.table import Table

from services.io_utility_service import IOUtilityService
from services.spectral_exchange import verify_qdp
from services.state_manager import StateManager
from services.varenergy_service import VarEnergyService
from tests.extended_precision import rebuild_column
from tests.mission_rxte import load_observation
from tests.mission_session import grant, grant_session as grant_session
from tests.mission_spectra import (
    spectra as mission_spectra,
    check_spectrum,
    export_spectrum as _export,
)


def auxiliary(path):
    chunks = [
        line.split()[2]
        for line in path.read_text().splitlines()
        if line.startswith("! META64 ")
    ]
    return json.loads(base64.b64decode("".join(chunks)))


@pytest.mark.parametrize("name", ["power", "average_power", "cross", "average_cross"])
def test_qdp_power_and_complex_components(grant_session, tmp_path, name):
    grant_session.submit(_components, tmp_path, name).result()


def _components(tmp_path, name):
    spectra = mission_spectra(name)
    check_spectrum(spectra, name)
    service = IOUtilityService(spectra)
    item = next(
        o
        for o in service.list_exportable_objects()["data"]["objects"]
        if o["name"] == name
    )
    assert "qdp" in item["formats"]
    path = tmp_path / "spectrum.qdp"
    result = _export(service, spectra, name, path, "qdp")
    assert result["success"], result
    ps = spectra.get_spectrum_data(name)
    recovered = Table.read(path, format="ascii.qdp", table_id=0)
    np.testing.assert_array_equal(recovered["col1"], np.asarray(ps.freq, dtype=float))
    np.testing.assert_allclose(recovered["col1_err"], ps.df / 2)
    np.testing.assert_array_equal(
        recovered["col2"], np.asarray(ps.power.real, dtype=float)
    )
    np.testing.assert_array_equal(
        recovered["col2_err"], np.asarray(ps.power_err.real, dtype=float)
    )
    if "cross" in name:
        np.testing.assert_array_equal(
            recovered["col3"], np.asarray(ps.power.imag, dtype=float)
        )
        np.testing.assert_array_equal(
            recovered["col3_err"], np.asarray(ps.power_err.imag, dtype=float)
        )
    meta = auxiliary(path)
    values = {**meta["columns"], "freq": recovered["col1"]}
    pairs = [("power_real", "power_err_real"), ("power_imag", "power_err_imag")] if "cross" in name else [("power", "power_err")]
    expected = {"freq": ps.freq}
    for i, (power, error) in enumerate(pairs, 2):
        values[power] = recovered[f"col{i}"]
        values[error] = recovered[f"col{i}_err"]
        expected[power] = ps.power.imag if i == 3 else ps.power.real
        expected[error] = ps.power_err.imag if i == 3 else ps.power_err.real
    for field, exact in expected.items():
        np.testing.assert_array_equal(rebuild_column(values, field), exact)
    assert meta["metadata"]["result_identity"]["result_id"] == item["result_id"]
    assert meta["column_units"]["freq"] == "Hz"
    assert meta["columns"]["n_averaged"] == [ps.m] * len(ps.freq)
    original = path.read_bytes()
    assert not _export(service, spectra, name, path, "qdp")["success"]
    assert path.read_bytes() == original
    altered = original.replace(b"READ SERR 1", b"READ SERR 2", 1)
    payload = {
        **meta,
        "columns": {
            **meta["columns"],
            "freq": ps.freq,
            "power": ps.power,
            "power_err": ps.power_err,
        },
    }
    if "cross" not in name:
        with pytest.raises(ValueError, match="order"):
            verify_qdp(altered, ps, payload)


@pytest.mark.parametrize(
    "method",
    [
        "rms_spectrum",
        "lag_spectrum",
        "variable_energy_spectrum",
        "covariance_spectrum",
        "avg_covariance_spectrum",
        "excess_variance_spectrum",
    ],
)
def test_energy_logarithmic_edges_and_nulls(tmp_path, method, grant_session):
    grant_session.submit(_energy, tmp_path, method).result()


def _energy(tmp_path, method):
    state = StateManager()
    load_observation(state, "input")
    params = (
        {} if method == "excess_variance_spectrum" else dict(freq_min=0.1, freq_max=1.0)
    )
    if method not in ("covariance_spectrum", "excess_variance_spectrum"):
        params["segment_size"] = 8.0
    response = getattr(VarEnergyService(state), method)(
        "input",
        **params,
        bin_time=0.0625,
        energy_min=0.5,
        energy_max=80.0,
        n_bands=7,
        log_bands=True,
        output_name="bands",
    )
    assert response["success"], response
    obj = state.get_analysis_result("bands")
    path = tmp_path / "energy.qdp"
    service = IOUtilityService(state)
    result = service.export_object(
        "analysis_result",
        "bands",
        "qdp",
        str(path),
        grant(path, "write"),
        obj["provenance"]["result_id"],
    )
    assert result["success"], result
    recovered = Table.read(path, format="ascii.qdp", table_id=0)
    edges = np.geomspace(0.5, 80, 8)
    np.testing.assert_allclose(recovered["col1"] - recovered["col1_err"], edges[:-1])
    np.testing.assert_allclose(recovered["col1"] + recovered["col1_err"], edges[1:])
    for i, field in enumerate(
        ["counts", "rms", "lag"] if "counts" in obj else ["spectrum"], 2
    ):
        for suffix, source in (("", field), ("_err", field + "_error")):
            column = np.ma.asarray(recovered[f"col{i}{suffix}"], dtype=float)
            np.testing.assert_array_equal(
                column.filled(np.nan), np.asarray(obj[source], float)
            )
    assert "NO" in path.read_text()
    meta = auxiliary(path)
    assert meta["metadata"]["provenance"] == obj["provenance"]
    if method in {"rms_spectrum", "covariance_spectrum", "avg_covariance_spectrum"}:
        expected = "" if method == "rms_spectrum" else "ct / s"
        assert meta["column_units"] == {
            "energy": "keV", "spectrum": expected, "spectrum_error": expected,
        }
    if "counts" in obj:
        from tests.mission_rxte import reference_events

        events = reference_events()
        start, stop = events.gti[0]
        energies = events.energy[(events.time >= start) & (events.time < stop)]
        expected = np.diff(np.searchsorted(np.sort(energies), edges))
        np.testing.assert_array_equal(obj["counts"], expected)
        np.testing.assert_array_equal(obj["counts_error"], np.sqrt(expected))
        assert meta["column_units"]["counts"] == "ct"
        assert meta["column_units"]["counts_error"] == "ct"
        assert meta["column_units"]["energy"] == "keV"
        assert meta["column_units"]["lag"] == meta["column_units"]["lag_error"] == "s"
        assert meta["column_units"]["rms"] == meta["column_units"]["rms_error"] == ""


def test_qdp_refuses_invalid_source_or_width(grant_session, tmp_path):
    grant_session.submit(_refuse, tmp_path).result()


def _refuse(tmp_path):
    spectra = mission_spectra("power", "average_power")
    service = IOUtilityService(spectra)
    path = tmp_path / "refused.qdp"
    for identity in (
        None,
        spectra.get_spectrum_data("average_power").result_identity["result_id"],
    ):
        result = service.export_object(
            "spectrum", "power", "qdp", str(path), grant(path, "write"), identity
        )
        assert not result["success"] and not path.exists()
    spectra.get_spectrum_data("power").df = -1
    assert not _export(service, spectra, "power", path, "qdp")["success"]
    assert not path.exists()


@pytest.mark.parametrize("log, factor", [(False, 2), (True, 0.1)])
def test_qdp_rebinned_width_is_full_original_support(
    grant_session, tmp_path, log, factor
):
    grant_session.submit(_rebin, tmp_path, log, factor).result()


def _rebin(tmp_path, log, factor):
    from services.spectrum_service import SpectrumService

    spectra = mission_spectra("average_power")
    ps = spectra.get_spectrum_data("average_power")
    result = SpectrumService(spectra).rebin_spectrum(
        "average_power", factor, log=log, output_name="grouped"
    )
    assert result["success"], result
    path = tmp_path / "rebinned.qdp"
    receipt = _export(IOUtilityService(spectra), spectra, "grouped", path, "qdp")
    assert receipt["success"], receipt
    table = Table.read(path, format="ascii.qdp", table_id=0)
    low = table["col1"] - table["col1_err"]
    high = table["col1"] + table["col1_err"]
    assert low[0] == pytest.approx(ps.freq[0] - ps.df / 2)
    np.testing.assert_allclose(low[1:], high[:-1], atol=1e-12)
    for i, (left, right) in enumerate(zip(low, high, strict=True)):
        mask = (ps.freq >= left) & (ps.freq < right)
        np.testing.assert_allclose(table["col2"][i], np.mean(ps.power[mask]))
