"""Verify XSPEC exchange against original spectra, independently of the writer."""

import io
import json
from zipfile import ZipFile

import numpy as np
import pytest
from astropy.io import fits

from services.io_utility_service import IOUtilityService
from services.spectrum_service import SpectrumService
from services.state_manager import StateManager
from services.varenergy_service import VarEnergyService
from tests.mission_rxte import load_observation
from tests.mission_session import grant, grant_session as grant_session
from tests.mission_spectra import (
    spectra as mission_spectra,
    check_spectrum,
    export_spectrum as _export,
)


def check_product(bundle, key, low, high, y, error):
    width = high - low
    usable = np.isfinite(y) & np.isfinite(error) & (error > 0)
    with fits.open(io.BytesIO(bundle.read(key + ".pha"))) as file:
        assert all(h.verify_checksum() == h.verify_datasum() == 1 for h in file)
        spectrum = file["SPECTRUM"]
        hdr = spectrum.header
        assert hdr["HDUCLAS3"] == "RATE" and hdr["POISSERR"] is False
        assert hdr["EXPOSURE"] == 1 and hdr["RESPFILE"] == "unity.rsp"
        assert hdr["DETCHANS"] == len(y)
        np.testing.assert_array_equal(spectrum.data["QUALITY"], (~usable).astype(int))
        for column, source in [("RATE", y), ("STAT_ERR", error)]:
            reconstructed = spectrum.data[column] / width
            np.testing.assert_allclose(
                reconstructed[usable], source[usable], rtol=1e-7, atol=0
            )
            assert np.all(reconstructed[~usable] == 0)
        channels = spectrum.data["CHANNEL"]
        np.testing.assert_array_equal(channels, np.arange(1, len(y) + 1))
    with fits.open(io.BytesIO(bundle.read(hdr["RESPFILE"]))) as file:
        assert all(h.verify_checksum() == h.verify_datasum() == 1 for h in file)
        matrix = file["MATRIX"]
        assert matrix.header["HDUCLAS3"] == "FULL"
        assert matrix.header["TLMIN4"] == 1
        bounds = file["EBOUNDS"].data
        np.testing.assert_array_equal(bounds["CHANNEL"], channels)
        np.testing.assert_array_equal(matrix.data["F_CHAN"], channels)
        for field in ("N_GRP", "N_CHAN", "MATRIX"):
            assert np.all(matrix.data[field] == 1)
        for field, column, expected in (
            ("ENERG_LO", "E_MIN", low),
            ("ENERG_HI", "E_MAX", high),
        ):
            np.testing.assert_array_equal(matrix.data[field], bounds[column])
            np.testing.assert_allclose(bounds[column], expected, rtol=1e-7, atol=0)
        np.testing.assert_array_equal(bounds["E_MIN"][1:], bounds["E_MAX"][:-1])
    if usable.all():
        values = np.loadtxt(io.BytesIO(bundle.read(key + ".txt")), ndmin=2)
        np.testing.assert_allclose(
            values, np.column_stack((low, high, y * width, error * width)), rtol=1e-11
        )
    else:
        assert key + ".txt" not in bundle.namelist()


@pytest.mark.parametrize("name", ["power", "average_cross", "grouped"])
def test_xspec_spectrum_exchange(grant_session, tmp_path, name):
    grant_session.submit(_exchange, tmp_path, name).result()


def _exchange(tmp_path, name):
    parent = "average_power" if name == "grouped" else name
    spectra = mission_spectra(parent)
    check_spectrum(spectra, parent)
    if name == "grouped":
        assert SpectrumService(spectra).rebin_spectrum(
            "average_power", 0.1, log=True, output_name=name
        )["success"]
    obj = spectra.get_spectrum_data(name)
    service = IOUtilityService(spectra)
    item = next(
        o
        for o in service.list_exportable_objects()["data"]["objects"]
        if o["name"] == name
    )
    assert "xspec" in item["formats"]
    path = tmp_path / "selected spectrum.zip"
    receipt = _export(service, spectra, name, path, "xspec")
    assert receipt["success"], receipt
    half = obj.df * getattr(obj, "k", 1) / 2
    with ZipFile(path) as bundle:
        assert bundle.testzip() is None
        meta = json.loads(bundle.read("source.json"))
        assert meta["metadata"]["result_identity"]["result_id"] == item["result_id"]
        assert meta["column_units"]["freq"] == "Hz"
        assert b"Hz" in bundle.read("README.txt")
        if "cross" in name:
            check_product(
                bundle,
                "power_real",
                obj.freq - half,
                obj.freq + half,
                obj.power.real,
                obj.power_err.real,
            )
            check_product(
                bundle,
                "power_imag",
                obj.freq - half,
                obj.freq + half,
                obj.power.imag,
                obj.power_err.imag,
            )
        else:
            check_product(
                bundle,
                "power",
                obj.freq - half,
                obj.freq + half,
                obj.power,
                obj.power_err,
            )
    original = path.read_bytes()
    assert not _export(service, spectra, name, path, "xspec")["success"]
    assert path.read_bytes() == original


@pytest.mark.parametrize("method", [
    "variable_energy_spectrum", "rms_spectrum", "avg_covariance_spectrum",
])
def test_xspec_energy_quality_and_provenance(tmp_path, method, grant_session):
    grant_session.submit(_energy, tmp_path, method).result()


def _energy(tmp_path, method):
    state = StateManager()
    load_observation(state, "input")
    response = getattr(VarEnergyService(state), method)(
        "input",
        freq_min=0.1,
        freq_max=1.0,
        segment_size=8.0,
        bin_time=0.0625,
        energy_min=0.5,
        energy_max=80.0,
        n_bands=7,
        log_bands=True,
        output_name="bands",
    )
    assert response["success"], response
    obj = state.get_analysis_result("bands")
    path = tmp_path / "energy.zip"
    result = IOUtilityService(state).export_object(
        "analysis_result",
        "bands",
        "xspec",
        str(path),
        grant(path, "write"),
        obj["provenance"]["result_id"],
    )
    assert result["success"], result
    edges = np.geomspace(0.5, 80, 8)
    with ZipFile(path) as bundle:
        source = json.loads(bundle.read("source.json"))
        assert source["metadata"]["provenance"] == obj["provenance"]
        if method in {"rms_spectrum", "avg_covariance_spectrum"}:
            expected = "" if method == "rms_spectrum" else "ct / s"
            assert source["column_units"] == {
                "energy": "keV", "spectrum": expected, "spectrum_error": expected,
            }
        if "counts" in obj:
            assert source["column_units"]["counts"] == "ct"
            assert source["column_units"]["counts_error"] == "ct"
            assert source["column_units"]["rms"] == source["column_units"]["rms_error"] == ""
        for key in ["counts", "rms", "lag"] if "counts" in obj else ["spectrum"]:
            values = np.array(obj[key], float)
            assert np.isnan(values).any() or np.any(
                np.array(obj[key + "_error"], float) == 0
            )
            check_product(
                bundle,
                key,
                edges[:-1],
                edges[1:],
                values,
                np.array(obj[key + "_error"], float),
            )


def test_xspec_refuses_invalid_grant_identity_or_geometry(grant_session, tmp_path):
    grant_session.submit(_refuse, tmp_path).result()


def _refuse(tmp_path):
    spectra = mission_spectra("power", "average_power")
    service = IOUtilityService(spectra)
    path = tmp_path / "refused.zip"
    obj = spectra.get_spectrum_data("power")
    for identity, mode in [
        (None, "write"),
        (
            spectra.get_spectrum_data("average_power").result_identity["result_id"],
            "write",
        ),
        (obj.result_identity["result_id"], "read"),
    ]:
        result = service.export_object(
            "spectrum",
            "power",
            "xspec",
            str(path),
            grant(path, "write") if mode == "write" else None,
            identity,
        )
        assert not result["success"] and not path.exists()
    obj.freq[1] += obj.df / 5
    result = _export(service, spectra, "power", path, "xspec")
    assert not result["success"] and "contiguous" in result["message"]
    assert not path.exists()


def test_xspec_rejects_lost_precision_and_changed_response():
    from services.xspec_export import _edges, _encode_fits, _response, _verify_fits

    state = mission_spectra("average_power", "power")
    source = state.get_spectrum_data("average_power")
    # Narrow the support of a real pair to a single float32 rounding cell.
    centre = source.freq[0]
    step = np.spacing(np.float32(centre)).item() / 8
    with pytest.raises(ValueError, match="distinct"):
        _edges(centre + step * np.arange(2), np.full(2, step / 2))

    def response(name):
        obj = state.get_spectrum_data(name)
        edges = _edges(obj.freq[:2], np.full(2, obj.df / 2))
        return _response(edges, np.arange(1, len(edges)))

    spec = response("average_power")
    other = response("power")
    # A perfectly legal FITS file with valid checksums but the wrong response.
    with pytest.raises(ValueError, match="scientific values"):
        _verify_fits(_encode_fits(other), spec)
