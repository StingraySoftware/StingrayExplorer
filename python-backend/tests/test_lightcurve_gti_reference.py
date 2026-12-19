"""The chosen FITS rate table can name its own GTI via a TIME data subspace."""

import numpy as np
import pytest
from astropy.io import fits
from stingray.io import lcurve_from_fits

from services.curve_transforms import observed_runs
from services.lightcurve_files import LightcurveFileError, read_lightcurve_fits
from tests.mission_rxte import reference_events


def selection(path, *, defect=None):
    """Write measured M82 bins with the full GTI and a two-window selection."""
    raw = reference_events()
    curve = raw.to_lc(dt=0.125)
    times = curve.time
    edges = times - curve.dt / 2
    measured = np.diff(np.searchsorted(raw.time, np.r_[edges, edges[-1] + curve.dt]))
    np.testing.assert_array_equal(curve.counts, measured)
    rate = fits.BinTableHDU.from_columns(
        [
            fits.Column(name="TIME", format="D", unit="s", array=times),
            fits.Column(
                name="RATE", format="D", unit="ct/s", array=measured / curve.dt
            ),
            fits.Column(
                name="ERROR",
                format="D",
                unit="ct/s",
                array=np.sqrt(measured) / curve.dt,
            ),
        ],
        name="RATE",
    )
    clock = dict(
        TIMEUNIT="s", MJDREF=float(raw.mjdref), TIMESYS=raw.timesys, TIMEREF=raw.timeref
    )
    rate.header.update(
        **clock,
        TIMEDEL=curve.dt,
        TSTART=edges[0],
        TSTOP=edges[-1] + curve.dt,
        DSTYP1="PI",
        DSTYP2="TIME",
        DSVAL2="TABLE",
        DSREF2=":STDGTI04",
    )
    windows = edges[[0, 64, 128, 192]].reshape(2, 2)

    def gti(name, intervals):
        table = fits.BinTableHDU.from_columns(
            [
                fits.Column(name=column, format="D", unit="s", array=values)
                for column, values in zip(("START", "STOP"), intervals.T)
            ],
            name=name,
        )
        table.header.update(**clock, HDUCLAS1="GTI")
        return table

    primary = gti("GTI", raw.gti)
    selected = gti("STDGTI04", windows)
    tables = [fits.PrimaryHDU(), rate, primary, selected]
    if defect == "missing":
        tables.pop()
    elif defect == "duplicate":
        tables.append(selected.copy())
    elif defect == "external":
        rate.header["DSREF2"] = path.name + ":STDGTI04"
    elif defect == "multiple":
        rate.header.update({"2DSVAL2": "TABLE", "2DSREF2": ":GTI"})
    elif defect == "clock":
        selected.header["TIMESYS"] = "TT"
    elif defect == "units":
        selected.columns["STOP"].unit = "d"
    elif defect == "missing_link":
        del rate.header["DSREF2"]
    elif defect == "epoch":
        selected.header["MJDREF"] += 1
    elif defect == "nonfinite":
        selected.data["START"][0] = np.nan
    elif defect == "empty":
        selected.data["STOP"][0] = selected.data["START"][0]
    elif defect == "overlap":
        selected.data["START"][1] = selected.data["STOP"][0] - curve.dt
    elif defect == "offset":
        selected.header["TIMEZERO"] = curve.dt
    elif defect == "unrelated":
        rate.header["DSTYP2"] = "PI"
    fits.HDUList(tables).writeto(path, checksum=True)
    return raw, curve, windows


@pytest.mark.parametrize(
    "table,field", [("GTI", "STOP"), ("STDGTI04", "START"), ("RATE", "TIME")]
)
def test_declared_missing_clock_values_do_not_define_exposure(tmp_path, table, field):
    source = tmp_path / "source.lc"
    selection(source, defect="unrelated" if table == "GTI" else None)
    path = tmp_path / "missing.lc"
    with fits.open(source) as hdus:
        original = hdus[table]
        index = original.columns.names.index(field)
        times = original.data[field]
        ticks = np.ldexp(times, 24).astype(np.int64)
        np.testing.assert_array_equal(np.ldexp(ticks.astype(float), -24), times)
        columns = list(original.columns)
        columns[index] = fits.Column(name=field, format="K", unit="s", array=ticks)
        hdus[table] = fits.BinTableHDU.from_columns(columns, header=original.header)
        hdus[table].header.append(
            fits.Card.fromstring(f"TSCAL{index + 1}  = 5.9604644775390625E-08")
        )
        hdus[table].header[f"TNULL{index + 1}"] = int(ticks[0])
        hdus.writeto(path, checksum=True)
    with path.open("rb") as stream, pytest.raises(LightcurveFileError, match=field):
        read_lightcurve_fits(stream)


@pytest.mark.parametrize("explicit", [False, True])
def test_selected_time_table_takes_precedence_over_generic_gti(tmp_path, explicit):
    path = tmp_path / "m82.lc"
    raw, curve, windows = selection(path)
    direct = lcurve_from_fits(str(path), gtistring="STDGTI04", ratecolumn="RATE")
    with path.open("rb") as stream:
        actual, info, _ = read_lightcurve_fits(
            stream, mjdref=float(raw.mjdref) if explicit else None
        )
    assert info["gti_extension"] == "STDGTI04"
    np.testing.assert_array_equal(actual.gti, windows)
    np.testing.assert_array_equal(actual.gti, direct["gti"])
    for key in ("time", "counts"):
        np.testing.assert_array_equal(getattr(actual, key), direct[key])
        np.testing.assert_array_equal(getattr(actual, key), getattr(curve, key))
    np.testing.assert_array_equal(actual.counts_err, direct["err"])
    indices, breaks = observed_runs(actual)
    np.testing.assert_array_equal(indices, np.r_[0:64, 128:192])
    np.testing.assert_array_equal(breaks, [0, 64, 128])


@pytest.mark.parametrize(
    "defect",
    [
        "missing",
        "duplicate",
        "external",
        "multiple",
        "clock",
        "units",
        "missing_link",
        "epoch",
        "nonfinite",
        "empty",
        "overlap",
        "offset",
    ],
)
def test_unresolved_time_reference_never_falls_back_to_full_range(tmp_path, defect):
    path = tmp_path / "m82.lc"
    selection(path, defect=defect)
    with path.open("rb") as stream, pytest.raises(LightcurveFileError, match="GTI"):
        read_lightcurve_fits(stream)


def test_non_time_table_does_not_change_default_gti(tmp_path):
    path = tmp_path / "m82.lc"
    raw, _, _ = selection(path, defect="unrelated")
    with path.open("rb") as stream:
        curve, info, _ = read_lightcurve_fits(stream)
    assert info["gti_extension"] == "GTI"
    np.testing.assert_array_equal(curve.gti, raw.gti)
