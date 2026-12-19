"""Exercise OGIP integer masks without changing photon counts or row order."""

from astropy.io import fits
import numpy as np
import pytest

from tests import mission_rxte as m82
from tests.test_event_time_ranges import _read, _read_rows


def _write_observation(
    path, raw, missing, *, unit="keV", field="ENERGY", centered=False
):
    # Re-encode measured PCA energy levels at their tabulated 0.01 keV
    # precision. Declare channel 6 missing only in the field under test.
    with fits.open(m82.OBSERVATION) as hdus:
        original = hdus[1]
        if centered:
            original.data["TIME"] = raw.time
            original.header["TIMEPIXR"] = 0.5
        if missing != "PHA":
            energy = np.rint(raw.energy * 100).astype(np.int32)
            np.testing.assert_allclose(energy / 100, raw.energy, rtol=2e-15)
            columns = fits.ColDefs(
                [
                    fits.Column(name="PI", format="J", array=raw.pi),
                    fits.Column(name=field, format="J", unit=unit, array=energy),
                ]
            )
            hdus[1] = fits.BinTableHDU.from_columns(
                original.columns + columns, header=original.header
            )
            hdus[1].header[f"TSCAL{len(hdus[1].columns)}"] = (
                10 if unit == "eV" else 0.01
            )
        index = 1 + hdus[1].columns.names.index(
            field if missing == "ENERGY" else missing
        )
        null = 6 if missing != "ENERGY" else int(energy[raw.pi == 6][0])
        hdus[1].header[f"TNULL{index}"] = null
        hdus.writeto(path, checksum=True)


@pytest.mark.parametrize("field", ["Energy", "energy"])
def test_missing_scaled_ev_uses_measured_energy_once(tmp_path, field):
    raw = m82.reference_events()
    path = tmp_path / "m82-ev.evt"
    _write_observation(path, raw, "ENERGY", unit="eV", field=field)
    _, loaded = _read_rows(path, "index")
    keep = raw.pi[37:128] != 6
    np.testing.assert_allclose(
        loaded.energy[keep], raw.energy[37:128][keep], rtol=2e-15
    )
    np.testing.assert_array_equal(np.ma.getmaskarray(loaded.energy), ~keep)
    assert loaded.energy_column == field
    assert loaded.energy_input_unit == "eV"
    np.testing.assert_array_equal(loaded.pi, raw.pi[37:128])


def test_centered_m82_window_retains_nulls(tmp_path):
    raw = m82.reference_events()
    path = tmp_path / "m82-centred.evt"
    _write_observation(path, raw, "ENERGY", unit="eV", centered=True)
    response, loaded = _read(path, *raw.time[[123, 601]])
    assert response["success"], response
    keep = raw.pi[123:601] != 6
    np.testing.assert_array_equal(loaded.time, raw.time[123:601])
    np.testing.assert_array_equal(loaded.pi, raw.pi[123:601])
    np.testing.assert_array_equal(np.ma.getmaskarray(loaded.energy), ~keep)
    np.testing.assert_allclose(
        loaded.energy[keep], raw.energy[123:601][keep], rtol=2e-15
    )


@pytest.mark.parametrize("mode", ["full", "index", "time"])
@pytest.mark.parametrize("missing", ["PHA", "ENERGY", "PI"])
def test_missing_rxte_fields_do_not_become_measurements(tmp_path, mode, missing):
    raw = m82.reference_events()
    path = tmp_path / "m82.evt"
    _write_observation(path, raw, missing)
    rows = slice(None) if mode == "full" else slice(37, 128)
    if mode == "time":
        response, loaded = _read(path, *raw.time[[37, 128]])
        assert response["success"], response
        data = response["data"]
    else:
        data, loaded = _read_rows(path, mode)
    np.testing.assert_array_equal(loaded.time, raw.time[rows])
    np.testing.assert_array_equal(loaded.detector_id, raw.detector_id[rows])
    # A missing raw PHA also invalidates the energy derived from that row.
    # An independently measured ENERGY or PI column stays usable.
    omitted = raw.pi[rows] == 6
    assert omitted.sum() == (55 if mode == "full" else 9)
    for attr in ("pi", "energy"):
        actual = getattr(loaded, attr)
        absent = omitted if missing in ("PHA", attr.upper()) else np.zeros_like(omitted)
        np.testing.assert_array_equal(np.ma.getmaskarray(actual), absent)
        np.testing.assert_allclose(
            actual[~absent], getattr(raw, attr)[rows][~absent], rtol=2e-15
        )
        reports = [
            row["count"]
            for row in data["validation_issues"]
            if row["type"] == f"masked_{attr}"
        ]
        assert reports == ([int(absent.sum())] if absent.any() else [])
    assert loaded.energy_origin == (
        "reader_derived" if missing == "PHA" else "file_energy"
    )
