"""Light curves read from mission FITS files through native read grants."""

import io
import json

import numpy as np
import pytest
from astropy.io import fits
from stingray.io import lcurve_from_fits

from services import lightcurve_files
from services.lightcurve_files import (
    LightcurveFileError,
    describe_lightcurve_hdus,
    read_lightcurve_fits,
)
from services.lightcurve_service import LightcurveService
from services.project_service import ProjectService
from services.spectrum_service import SpectrumService
from services.state_manager import StateManager
from tests.mission_lightcurve_files import (
    NICER_MJDREF, PI_BANDS, generic_counts_file, multiband_rate_file,
    nicer_bins, nicer_header, nicer_rate_file, rates_hdu, rxte_bins,
    rxte_rate_file, selection_fractions, write_tables,
)
from tests.mission_nicer import OBSERVATION, checked_observation
from tests.mission_session import grant, grant_session as grant_session, run_async


def _read(path, **options):
    with open(path, "rb") as stream:
        return read_lightcurve_fits(stream, **options)


# --- reading -------------------------------------------------------------


def test_reader_precision_follows_installed_stingray_for_all_formats(tmp_path):
    # Exercise real installed release capabilities on every path. Older
    # platforms where the native sortedness check rejects longdouble must
    # instead retain the documented float64 fallback and its provenance.
    extended = lightcurve_files.lightcurve_accepts_longdouble()
    paths = (
        (nicer_rate_file(tmp_path / "nicer.lc"), {}, "stingray.io.lcurve_from_fits"),
        (rxte_rate_file(tmp_path / "days.lc", days=True), {}, "stingray.io.lcurve_from_fits"),
        (generic_counts_file(tmp_path / "plain.fits"), {"mjdref": NICER_MJDREF}, "application_ogip"),
    )
    for path, options, reader in paths:
        lc, provenance, _ = _read(path, **options)
        assert provenance["reader"] == reader
        dtype = np.longdouble if extended else np.float64
        assert lc.time.dtype == dtype and np.asarray(lc.gti).dtype == dtype
        assert provenance.get("time_precision") == (None if extended else "float64")


def test_time_precision_follows_the_installed_stingray(tmp_path):
    lightcurve_files.lightcurve_accepts_longdouble.cache_clear()
    lc, provenance, _ = _read(generic_counts_file(tmp_path / "plain.fits"), mjdref=NICER_MJDREF)
    if lightcurve_files.lightcurve_accepts_longdouble():
        assert lc.time.dtype == np.longdouble
        assert "time_precision" not in provenance
    else:
        assert lc.time.dtype.char == "d"
        assert provenance["time_precision"] == "float64"


def test_nicer_file_respects_mjdref_timezero_fracexp_and_gtis(tmp_path):
    time, counts, errors, fractions, bounds = nicer_bins(fractions=selection_fractions())
    lc, provenance, _ = _read(nicer_rate_file(tmp_path / "nicer.lc"))
    assert lc.mjdref == pytest.approx(NICER_MJDREF)
    np.testing.assert_array_equal(lc.time, time)
    assert lc.dt == 1.0
    np.testing.assert_array_equal(lc.gti, [bounds])
    np.testing.assert_array_equal(lc.counts, np.where(fractions >= .9, counts, 0))
    np.testing.assert_allclose(lc.counts_err, np.where(fractions >= .9, errors, 0), rtol=5e-15, atol=1e-12)
    assert provenance["reader"] == "stingray.io.lcurve_from_fits"
    assert provenance["hdu"] == {"index": 1, "name": "RATE"}
    assert provenance["rate_column"] == "RATE"
    assert provenance["telescope"] == "NICER"
    assert provenance["mjdref_source"] == "header"


def test_nicer_single_float_mjdref_and_bin_width(tmp_path):
    time, counts, errors, _, _ = nicer_bins(2., 50)
    lc, provenance, _ = _read(nicer_rate_file(tmp_path / "nicer2.lc", dt=2., count=50, split=False, partial=False))
    assert lc.mjdref == pytest.approx(NICER_MJDREF)
    assert lc.dt == 2.0
    np.testing.assert_array_equal(lc.time, time)
    np.testing.assert_array_equal(lc.counts, counts)
    np.testing.assert_allclose(lc.counts_err, errors, rtol=5e-15, atol=1e-12)
    assert provenance["instrument"] == "XTI"


def test_rxte_file_reads_the_stdgti_extension(tmp_path):
    time, counts, _, events = rxte_bins()
    lc, provenance, _ = _read(rxte_rate_file(tmp_path / "pca.lc"))
    np.testing.assert_array_equal(lc.gti, events.gti)
    np.testing.assert_array_equal(lc.time, time)
    np.testing.assert_array_equal(lc.counts, counts)
    assert provenance["gti_extension"] == "STDGTI"


def test_generic_counts_table_needs_a_reference_epoch(tmp_path):
    path = generic_counts_file(tmp_path / "plain.fits")
    with pytest.raises(LightcurveFileError, match="MJDREF"):
        _read(path)
    lc, provenance, _ = _read(path, mjdref=NICER_MJDREF)
    assert lc.mjdref == NICER_MJDREF
    assert provenance["mjdref_source"] == "request"
    assert provenance["reader"] == "application_ogip"
    assert lc.dt == 2.0
    assert lc.err_dist == "poisson"
    np.testing.assert_array_equal(lc.counts, nicer_bins(2., 20)[1])


def test_relative_time_files_use_a_zero_epoch(tmp_path):
    lc, provenance, _ = _read(generic_counts_file(tmp_path / "rel.fits", relative=True))
    assert lc.mjdref == 0
    assert provenance["mjdref_source"] == "relative_time"
    np.testing.assert_array_equal(lc.counts, nicer_bins(2., 20)[1])


def test_multiband_rate_columns_need_a_band(tmp_path):
    path = multiband_rate_file(tmp_path / "nicer-bands.fits")
    with pytest.raises(LightcurveFileError, match="3 energy bands"):
        _read(path)
    lc, provenance, _ = _read(path, band=2)
    _, counts, errors, _, _ = nicer_bins(2., 30, bands=PI_BANDS)
    np.testing.assert_array_equal(lc.counts, counts[:, 2])
    np.testing.assert_allclose(lc.counts_err, errors[:, 2], rtol=5e-15, atol=1e-12)
    assert provenance["band"] == 2
    assert provenance["reader"] == "application_ogip"


def test_rxte_light_curve_in_days_matches_stingray(tmp_path):
    path = rxte_rate_file(tmp_path / "m82-days.lc", days=True)
    lc, provenance, _ = _read(path)
    direct = lcurve_from_fits(str(path))
    time, counts, _, events = rxte_bins()
    # FITS stores TIMEDEL in days, which introduces a small rounding error
    # when Stingray multiplies the measured rate by the converted seconds.
    np.testing.assert_allclose(lc.counts, counts, rtol=1e-14, atol=1e-12)
    for field in ("time", "counts", "gti"):
        np.testing.assert_allclose(getattr(lc, field), direct[field], rtol=0, atol=1e-8)
    assert lc.dt == pytest.approx(.125)
    # Absolute truncated days are stored as binary64, costing sub-millisecond
    # precision at this epoch when converted to seconds by the upstream reader.
    expected = (events.mjdref - lc.mjdref) * 86400 + time
    np.testing.assert_allclose(lc.time, expected, rtol=0, atol=1e-4)
    assert provenance["timeunit"] == "d"
    assert provenance["mjdref_source"] == "absolute_days"
    assert provenance["reader"] == "stingray.io.lcurve_from_fits"


def test_hdu_choices_are_described(tmp_path):
    with fits.open(multiband_rate_file(tmp_path / "nicer-bands.fits")) as hdul:
        described = describe_lightcurve_hdus(hdul)
    assert described == [{
        "index": 1, "name": "RATE", "rate_columns": ["RATE"],
        "n_rows": 30, "n_bands": 3, "timeunit": "s", "has_mjdref": True,
        "telescope": "NICER", "instrument": "XTI",
    }]


def test_tables_without_time_or_rate_are_rejected():
    checked_observation()
    with pytest.raises(LightcurveFileError, match="no light-curve table"):
        _read(OBSERVATION)


# --- service, storage and projects --------------------------------------


def test_loaded_light_curve_is_stored_with_file_provenance(tmp_path, grant_session):
    grant_session.submit(_stored_provenance, tmp_path).result()


def _stored_provenance(tmp_path):
    state = StateManager()
    service = LightcurveService(state)
    path = nicer_rate_file(tmp_path / "nicer.lc")
    result = service.load_lightcurve_file(str(path), grant(path, "read"), output_name="nicer lc")
    assert result["success"], result
    json.dumps(result, allow_nan=False)
    data = result["data"]
    assert data["name"] == "nicer lc"
    assert data["operation"] == "lightcurve_from_fits"
    source = data["inputs"][0]
    assert source["kind"] == "fits_file"
    assert source["source_name"] == "nicer.lc"
    assert source["hdu"] == {"index": 1, "name": "RATE"}
    assert str(tmp_path) not in json.dumps(data)
    assert [entry["name"] for entry in service.list_lightcurves()["data"]] == ["nicer lc"]


def test_loaded_light_curve_errors_are_reported(tmp_path, grant_session):
    grant_session.submit(_missing_epoch, tmp_path).result()


def _missing_epoch(tmp_path):
    service = LightcurveService(StateManager())
    path = generic_counts_file(tmp_path / "plain.fits")
    result = service.load_lightcurve_file(str(path), grant(path, "read"), output_name="plain")
    assert not result["success"]
    assert "MJDREF" in result["message"]


def test_power_spectrum_from_a_loaded_light_curve_names_its_lineage(tmp_path, grant_session):
    grant_session.submit(_spectrum_lineage, tmp_path).result()


def _spectrum_lineage(tmp_path):
    state = StateManager()
    path = nicer_rate_file(tmp_path / "nicer.lc", partial=False)
    assert LightcurveService(state).load_lightcurve_file(str(path), grant(path, "read"), "lc")["success"]
    spectra = SpectrumService(state)
    single = spectra.create_power_spectrum(lightcurve_name="lc", dt=None, norm="leahy")
    assert single["success"], single
    source = single["data"]["inputs"][0]
    assert source["kind"] == "lightcurve" and source["name"] == "lc"
    assert source["lineage"]["inputs"][0]["source_name"] == "nicer.lc"
    averaged = spectra.create_averaged_power_spectrum(lightcurve_name="lc", dt=None, segment_size=20., norm="leahy")
    assert averaged["success"], averaged
    assert averaged["data"]["n_segments"] == 5
    partial = nicer_rate_file(tmp_path / "nicer-partial.lc")
    assert LightcurveService(state).load_lightcurve_file(
        str(partial), grant(partial, "read"), "lc-partial"
    )["success"]
    refused = spectra.create_power_spectrum(lightcurve_name="lc-partial", dt=None, norm="leahy")
    assert not refused["success"] and "continuous exposure" in refused["message"]
    partial_average = spectra.create_averaged_power_spectrum(
        lightcurve_name="lc-partial", dt=None, segment_size=20., norm="leahy"
    )
    assert partial_average["success"], partial_average
    assert partial_average["data"]["n_segments"] == 4


def test_loaded_light_curves_round_trip_through_projects(tmp_path, grant_session):
    grant_session.submit(_project_roundtrip, tmp_path).result()


def _project_roundtrip(tmp_path):
    state = StateManager()
    path = rxte_rate_file(tmp_path / "pca.lc")
    assert LightcurveService(state).load_lightcurve_file(str(path), grant(path, "read"), "pca")["success"]
    project = tmp_path / "lc.srproj"
    saved = ProjectService(state_manager=state).save(str(project), grant(project, "write"), {}, None)
    assert saved["success"], saved
    restored = StateManager()
    opened = ProjectService(state_manager=restored).reopen(str(project), grant(project, "read"))
    assert opened["success"], opened
    original = state.get_lightcurve_data("pca")
    reopened = restored.get_lightcurve_data("pca")
    np.testing.assert_array_equal(reopened.counts, original.counts)
    assert reopened.result_identity == original.result_identity


def test_stream_reader_accepts_in_memory_files(tmp_path):
    raw = nicer_rate_file(tmp_path / "nicer2.lc", dt=2., count=50, partial=False).read_bytes()
    lc, _, _ = read_lightcurve_fits(io.BytesIO(raw))
    np.testing.assert_array_equal(lc.counts, nicer_bins(2., 50)[1])


# --- routes --------------------------------------------------------------


def _application():
    from main import create_app
    import secrets

    session = secrets.token_hex(32)
    application = create_app(session_secret=session)
    application.state.state_manager = StateManager()
    application.state.performance_monitor = None
    return application, {"X-Stingray-Session": session}


async def _post(application, path, body):
    import httpx

    app, headers = application
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test", headers=headers,
    ) as client:
        return await client.post(path, json=body)


def test_light_curve_file_routes_inspect_load_and_feed_spectra(tmp_path, grant_session):
    grant_session.submit(run_async, _routes_inspect_load, tmp_path).result()


async def _routes_inspect_load(tmp_path):
    app = _application()
    path = multiband_rate_file(tmp_path / "nicer-bands.fits")
    source = {"file_path": str(path), "file_grant": grant(path, "read")}
    inspected = await _post(app, "/api/lightcurve/inspect-file", source)
    assert inspected.json()["data"]["tables"][0]["n_bands"] == 3
    loaded = await _post(app, "/api/lightcurve/from-file", {**source, "output_name": "soft", "band": 0})
    assert loaded.json()["success"], loaded.json()
    np.testing.assert_array_equal(loaded.json()["data"]["counts"], nicer_bins(2., 30, bands=PI_BANDS)[1][:, 0])
    spectrum = await _post(app, "/api/spectrum/power-spectrum", {"lightcurve_name": "soft", "norm": "frac"})
    assert spectrum.json()["success"], spectrum.json()
    assert spectrum.json()["data"]["inputs"][0]["lineage"]["inputs"][0]["band"] == 0


@pytest.mark.parametrize(
    "body,message",
    [
        ({"dt": 1.0}, "exactly one"),
        ({"event_list_name": "m82", "lightcurve_name": "nicer", "dt": 1.0}, "exactly one"),
        ({"event_list_name": "m82"}, "dt is required"),
        ({"lightcurve_name": "nicer", "selection": {"energy_range": [1, 2]}}, "Photon selections apply to event lists"),
    ],
)
def test_power_spectrum_sources_are_validated(grant_session, body, message):
    grant_session.submit(run_async, _invalid_sources, body, message).result()


async def _invalid_sources(body, message):
    response = await _post(_application(), "/api/spectrum/power-spectrum", body)
    assert response.status_code == 422
    assert message in response.text


def test_missing_light_curve_and_mismatched_dt_are_reported(tmp_path, grant_session):
    grant_session.submit(run_async, _mismatched_dt, tmp_path).result()


async def _mismatched_dt(tmp_path):
    app = _application()
    path = nicer_rate_file(tmp_path / "nicer2.lc", dt=2., count=50, partial=False)
    loaded = await _post(app, "/api/lightcurve/from-file", {"file_path": str(path), "file_grant": grant(path, "read"), "output_name": "nicer"})
    assert loaded.json()["success"], loaded.json()
    missing = await _post(app, "/api/spectrum/power-spectrum", {"lightcurve_name": "nope"})
    assert "not found" in missing.json()["message"]
    mismatched = await _post(app, "/api/spectrum/power-spectrum", {"lightcurve_name": "nicer", "dt": 0.5})
    assert "2.0 s bins" in mismatched.json()["message"]


def test_changed_rate_table_cannot_be_published_with_earlier_digest(tmp_path, grant_session):
    grant_session.submit(_changed_source, tmp_path).result()


def _changed_source(tmp_path):
    import hashlib
    import sys

    file = nicer_rate_file(tmp_path / "changing.lc")
    original_digest = hashlib.sha256(file.read_bytes()).hexdigest()
    state = StateManager()
    service = LightcurveService(state)
    changed = False
    observed_counts = nicer_bins(fractions=selection_fractions())[1]
    replacement = next(value for value in observed_counts if value != observed_counts[3])

    def change_after_hash(frame, event, arg):
        nonlocal changed
        if not changed and event == "call" and frame.f_code is read_lightcurve_fits.__code__:
            with fits.open(file, mode="update", memmap=False) as hdus:
                hdus[1].data["RATE"][3] = replacement
            changed = True

    token = grant(file, "read")
    previous = sys.getprofile()
    try:
        sys.setprofile(change_after_hash)
        result = service.load_lightcurve_file(str(file), token, "selected")
    finally:
        sys.setprofile(previous)
    new_digest = hashlib.sha256(file.read_bytes()).hexdigest()
    assert changed and new_digest != original_digest
    assert not result["success"]
    assert state.get_lightcurve_data("selected") is None
    assert str(tmp_path) not in json.dumps(result)
    retried = service.load_lightcurve_file(str(file), grant(file, "read"), "selected")
    assert retried["success"], retried
    assert retried["data"]["inputs"][0]["sha256"] == new_digest
    assert state.get_lightcurve_data("selected").counts[3] == replacement


def test_table_discovery_skips_all_rate_data_including_unselected_hdus(tmp_path):
    path = tmp_path / "multiple.fits"
    dt = 1 / 64
    time, scalar, _, _, bounds = nicer_bins(dt, 65537)
    _, bands, _, _, _ = nicer_bins(dt, 65537, bands=PI_BANDS)
    tables = []
    for i, values in enumerate((scalar, bands)):
        width = 1 if values.ndim == 1 else values.shape[1]
        # FITS integer scaling encodes the original measured count rates.
        encoded = ((values / dt - 2) / .25).astype(np.int32)
        hdu = rates_hdu([
            fits.Column("TIME", "D", array=time),
            fits.Column("RATE", f"{width}J", array=encoded),
        ], name=f"RATE{i}", **nicer_header(dt, bounds, timezero=0))
        hdu.header.update(TSCAL2=.25, TZERO2=2)
        tables.append(hdu)
    write_tables(path, tables)
    with fits.open(path, memmap=False) as hdul:
        descriptions = describe_lightcurve_hdus(hdul)
        assert [row["n_bands"] for row in descriptions] == [1, 3]
        assert [row["n_rows"] for row in descriptions] == [len(time)] * 2
        assert all("data" not in vars(hdu) for hdu in hdul[1:])
    curve, _, _ = _read(path, hdu=2, band=2)
    np.testing.assert_array_equal(curve.counts, bands[:, 2])


def test_band_counts_follow_selected_column_and_tdim(tmp_path, grant_session):
    grant_session.submit(_band_counts_tdim, tmp_path).result()


def _band_counts_tdim(tmp_path):
    time, total, _, _, bounds = nicer_bins(count=32)
    bands = ((20, 100), (100, 200), (200, 500), (500, 1500))
    _, counts, errors, _, _ = nicer_bins(count=32, bands=bands)
    hdu = rates_hdu([
        fits.Column("TIME", "D", array=time),
        fits.Column("RATE", "D", array=total),
        fits.Column("RATE1", "4D", array=counts),
        fits.Column("ERROR1", "4D", array=errors),
    ], **nicer_header(1., bounds, timezero=0))
    # The fourth measured band occupies the padding slot in this layout.
    hdu.header.update(TDIM3="(3)", TDIM4="(3)")
    path = write_tables(tmp_path / "mixed.fits", [hdu])
    service = LightcurveService(StateManager())
    inspected = service.inspect_lightcurve_file(str(path), grant(path, "read"))
    assert inspected["success"], inspected
    table = inspected["data"]["tables"][0]
    assert table["n_bands"] == 1
    assert table["bands_by_column"] == {"RATE": 1, "RATE1": 3}
    curve, provenance, _ = _read(path, rate_column="RATE1", band=2)
    np.testing.assert_array_equal(curve.counts, counts[:, 2])
    np.testing.assert_allclose(curve.counts_err, errors[:, 2], rtol=5e-15, atol=1e-12)
    assert provenance["band"] == 2
    with pytest.raises(LightcurveFileError, match="between 0 and 2"):
        _read(path, rate_column="RATE1", band=3)


@pytest.mark.parametrize("days", [False, True])
def test_padded_scalar_preserves_stingray_epoch_and_counts(tmp_path, days):
    import hashlib

    ordinary = (rxte_rate_file(tmp_path / "days.lc", days=True) if days
                else nicer_rate_file(tmp_path / "ordinary.lc"))
    reference, _, _ = _read(ordinary)
    padded = tmp_path / "padded.lc"
    with fits.open(ordinary) as original:
        measured = original[1].data["RATE"]
        extra = fits.Column("EXTRA", "5D", array=np.repeat(measured[:, None], 5, axis=1))
        cols = original[1].columns + fits.ColDefs([extra])
        rates = fits.BinTableHDU.from_columns(cols, header=original[1].header)
        rates.header[f"TDIM{len(cols)}"] = "(3)"
        fits.HDUList([original[0], rates, *original[2:]]).writeto(padded)
    digest = hashlib.sha256(padded.read_bytes()).digest()
    actual, source, _ = _read(padded)
    assert source["reader"] == "stingray.io.lcurve_from_fits"
    for field in ("mjdref", "time", "counts", "counts_err", "gti", "dt"):
        np.testing.assert_array_equal(getattr(actual, field), getattr(reference, field))
    assert hashlib.sha256(padded.read_bytes()).digest() == digest


@pytest.mark.parametrize("column,error", [("RATE", "RATE_ERR"), ("COUNTS", "COUNTS_ERR")])
def test_scalar_alternate_errors_preserve_clock_and_exposure(tmp_path, column, error):
    live = np.array([1., .9375, .5, 1.])
    time, counts, errors, events = rxte_bins(2., 4, live)
    factor = 2 if column == "RATE" else 1
    hdu = rates_hdu([
        fits.Column("TIME", "D", array=time),
        fits.Column(column, "D", array=counts / factor),
        fits.Column(error, "D", array=errors / factor),
        fits.Column("FRACEXP", "D", array=live),
    ], TIMEUNIT="s", MJDREF=float(events.mjdref), TIMEDEL=2, TSTART=0, TSTOP=8,
        TIMESYS="TDB", TIMEREF="SOLARSYSTEM", PLEPHEM="JPL-DE430")
    path = write_tables(tmp_path / "uncertainty.lc", [hdu], events.gti)
    lc, metadata, messages = _read(path)
    assert lc.err_dist == "gauss"
    np.testing.assert_allclose(lc.counts, np.where(live >= .9, counts / live, 0), rtol=5e-15, atol=1e-12)
    np.testing.assert_allclose(lc.counts_err, np.where(live >= .9, errors / live, 0), rtol=5e-15, atol=1e-12)
    np.testing.assert_array_equal(lc.input_frac_exp, live)
    np.testing.assert_array_equal(lc.exposure_accepted, live >= .9)
    assert metadata["error_column"] == error and metadata["excluded_bins"] == 1
    assert metadata["timeref"] == lc.timeref == "SOLARSYSTEM"
    assert metadata["ephem"] == lc.ephem == "JPL-DE430"
    assert any("exposure" in w.lower() for w in messages)


def test_import_exposure_columns_survive_project_and_ecsv(tmp_path, grant_session):
    grant_session.submit(_exposure_roundtrip, tmp_path).result()


def _exposure_roundtrip(tmp_path):
    from astropy.table import Table
    from services.io_utility_service import IOUtilityService

    state = StateManager()
    path = nicer_rate_file(tmp_path / "input.lc")
    load = LightcurveService(state).load_lightcurve_file(str(path), grant(path, "read"), "exposure")
    assert load["success"], load
    project = tmp_path / "fractions.srproj"
    saved = ProjectService(state).save(str(project), grant(project, "write"), {})
    assert saved["success"], saved
    restored = StateManager()
    opened = ProjectService(restored).reopen(str(project), grant(project, "read"))
    assert opened["success"], opened
    curve = restored.get_lightcurve_data("exposure")
    _, _, errors, fractions, _ = nicer_bins(fractions=selection_fractions())
    np.testing.assert_array_equal(curve.input_frac_exp, fractions)
    np.testing.assert_array_equal(curve.exposure_accepted, fractions >= .9)
    target = tmp_path / "exposure.ecsv"
    exported = IOUtilityService(restored).export_object(
        "lightcurve", "exposure", "ecsv", str(target), grant(target, "write"),
        expected_result_id=load["data"]["result_id"],
    )
    assert exported["success"], exported
    table = Table.read(target, format="ascii.ecsv")
    np.testing.assert_array_equal(table["input_frac_exp"], fractions)
    np.testing.assert_array_equal(table["exposure_accepted"], fractions >= .9)
    np.testing.assert_allclose(table["counts_err"], np.where(fractions >= .9, errors, 0), rtol=5e-15, atol=1e-12)


def test_rejected_grid_values_do_not_form_samples_or_join_runs(tmp_path):
    from services.curve_pairs import _observed_grid
    from services.curve_transforms import observed_runs
    from services.gti_tables import Condition, condition_intervals
    from services.lomb_scargle import _samples

    curve, _, _ = _read(nicer_rate_file(tmp_path / "quiet.lc"))
    _, measured, uncertainties, _, _ = nicer_bins(fractions=selection_fractions())
    indices, edges = observed_runs(curve)
    expected = np.delete(np.arange(100), 10)
    np.testing.assert_array_equal(indices, expected)
    np.testing.assert_array_equal(edges, [0, 10, 99])
    times, counts, weights, skipped = _samples(curve, True)
    np.testing.assert_array_equal(times, curve.time[expected])
    np.testing.assert_array_equal(counts, measured[expected])
    np.testing.assert_allclose(weights, uncertainties[expected].min() / uncertainties[expected], rtol=5e-15, atol=1e-12)
    assert skipped == 1
    state = StateManager()
    state.add_lightcurve_data("input", curve)
    result = condition_intervals(state, Condition(
        name="input", expected_result_id=state.get_lightcurve_identity("input"),
        quantity="counts", minimum=0,
    ))
    assert result["total_exposure_s"] == 99
    assert result["interval_count"] == 2

    # Without a supplied error column, still omit the rejected row from paired timing.
    curve.err_dist = "poisson"
    steps, _ = _observed_grid(curve, curve.time[0], curve.dt)
    np.testing.assert_array_equal(steps, expected)


def test_fraction_threshold_is_inclusive_and_recorded(tmp_path, grant_session):
    grant_session.submit(run_async, _threshold, tmp_path).result()


async def _threshold(tmp_path):
    app = _application()
    path = nicer_rate_file(tmp_path / "source.lc")
    source = {"file_path": str(path), "file_grant": grant(path, "read")}
    info = await _post(app, "/api/lightcurve/inspect-file", source)
    assert info.json()["data"]["tables"][0]["has_fracexp"]
    body = {**source, "output_name": "inclusive", "fracexp_limit": .5}
    for invalid in [0, -.5, 1.01, True]:
        failed = await _post(app, "/api/lightcurve/from-file", {**body, "fracexp_limit": invalid})
        assert failed.status_code == 422
    response = await _post(app, "/api/lightcurve/from-file", body)
    assert response.json()["success"], response.json()
    data = response.json()["data"]
    _, counts, errors, fractions, _ = nicer_bins(fractions=selection_fractions())
    np.testing.assert_array_equal(data["counts"], counts / fractions)
    assert data["inputs"][0]["fracexp_limit"] == .5
    assert data["inputs"][0]["excluded_bins"] == 0
    curve = app[0].state.state_manager.get_lightcurve_data("inclusive")
    np.testing.assert_allclose(curve.counts_err, errors / fractions, rtol=5e-15, atol=1e-12)
    assert curve.exposure_accepted.all()
