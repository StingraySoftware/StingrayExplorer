"""General I/O Utilities service and route tests."""

from __future__ import annotations

import asyncio
import inspect
import json
import os
import time
import warnings
import sys
from decimal import Decimal
from pathlib import Path

import httpx
import numpy as np
import pytest
from astropy import units as u
from astropy.io import fits
from astropy.table import MaskedColumn, Table
from astropy.utils.exceptions import AstropyUserWarning
from fastapi import FastAPI
from pydantic import ValidationError
from routes import io_utility_routes
from routes.io_utility_routes import (
    ConvertEventListRequest,
    ConvertPiRequest,
    ExportObjectRequest,
    GrantedInputRequest,
)
from services.io_utility_service import IOUtilityService
from services.state_manager import StateManager
from tests.extended_precision import rebuild_column, rebuild_metadata
from tests.file_grants import sign_grant, rename_pinned
from tests.mission_rxte import observed_window, reference_events
from tests.mission_session import grant, grant_session as grant_session, run_async
from stingray import EventList, Lightcurve, Powerspectrum, AveragedCrossspectrum
from stingray.io import pi_to_energy

from services.timing_service import TimingService

TEST_SECRET = "io-utility-test-file-grant-secret"


def make_grant(
    path: Path,
    access: str,
    *,
    expires_delta: int = 300,
    signed_path: Path | None = None,
) -> str:
    """Issue the same exact-path HMAC token as Electron main."""
    return sign_grant(
        TEST_SECRET,
        signed_path or path,
        access,
        expires=int(time.time()) + expires_delta,
    )


def write_rmf(
    path: Path,
    *,
    channels: tuple[int, ...] = (0, 1, 2),
    e_min: tuple[float, ...] = (0.1, 0.2, 0.4),
    e_max: tuple[float, ...] = (0.2, 0.4, 0.8),
    units: tuple[str | None, str | None] = ("keV", "keV"),
    include_ebounds: bool = True,
    energy_format: str = "E",
    channel_format: str = "J",
    channel_bzero: int | None = None,
) -> None:
    primary = fits.PrimaryHDU()
    primary.header["MJDREFI"] = 59_000
    primary.header["MJDREFF"] = 0.123456789012345
    hdus: list[fits.hdu.base.ExtensionHDU | fits.PrimaryHDU] = [primary]
    if include_ebounds:
        channel_array = np.asarray(
            channels, dtype=np.uint64 if channel_bzero is not None else None
        )
        columns = [
            fits.Column(
                name="CHANNEL",
                format=channel_format,
                bzero=channel_bzero,
                array=channel_array,
            ),
            fits.Column(
                name="E_MIN",
                format=energy_format,
                unit=units[0],
                array=np.asarray(e_min),
            ),
            fits.Column(
                name="E_MAX",
                format=energy_format,
                unit=units[1],
                array=np.asarray(e_max),
            ),
        ]
        hdus.append(fits.BinTableHDU.from_columns(columns, name="EBOUNDS"))
    fits.HDUList(hdus).writeto(path, checksum=True)


def measured_fits_hdus():
    """A two-row extract of the exact measured M82 timing and PI columns."""
    from tests.mission_rxte import OBSERVATION, checked_observation

    checked_observation()
    with fits.open(OBSERVATION) as source:
        primary = source[0].copy()
        original = source["XTE_SE"]
        rows = original.data[:2]
        events = fits.BinTableHDU.from_columns(
            [
                fits.Column(name="TIME", format="D", unit="s", array=rows["TIME"]),
                fits.Column(name="PI", format="J", array=rows["PHA"]),
            ],
            name="EVENTS",
            header=original.header.copy(),
        )
        # Preserve the literal numeric card, rather than a float-valued
        # reformatting of the actual observation's epoch fraction.
        events.header.remove("MJDREFF")
        events.header.append(fits.Card.fromstring(original.header.cards["MJDREFF"].image))
        for field in ("OBJECT", "TELESCOP", "INSTRUME"):
            primary.header[field] = original.header[field]
    return primary, events


def write_event_fits(path: Path) -> None:
    primary, events = measured_fits_hdus()
    fits.HDUList([primary, events]).writeto(path, checksum=True)


def actual_state():
    """Verified M82 photons and their measured half-second count series."""
    state = StateManager()
    events = reference_events()
    state.add_event_data("events", events)
    selected = observed_window()
    curve = selected.to_lc(dt=0.5)
    np.testing.assert_array_equal(
        curve.counts, np.histogram(selected.time, np.arange(129) / 2)[0],
    )
    for field in ("mission", "instr", "timesys", "timeref", "ephem", "header"):
        setattr(curve, field, getattr(selected, field, getattr(events, field, None)))
    state.add_lightcurve_data("curve", curve)
    product = Powerspectrum(curve, norm="leahy")
    expected = 2 * abs(np.fft.rfft(curve.counts)[1:-1]) ** 2 / len(selected.time)
    np.testing.assert_allclose(product.power, expected, rtol=2e-13, atol=2e-13)
    state.add_analysis_result(
        "result", {"frequency": product.freq.tolist(), "power": product.power.tolist(), "norm": "leahy"},
    )
    return state


def actual_lags(state):
    """Honor the common FFT window of two genuine disjoint PCA PI bands."""
    streams = [observed_window(pi=band) for band in ((0, 64), (64, 256))]
    for name, stream in zip(("soft", "hard"), streams):
        state.add_event_data(name, stream)
    direct = AveragedCrossspectrum.from_events(*streams, dt=0.125, segment_size=8, silent=True)
    lags, errors = direct.time_lag()
    edges = np.arange(513) / 8
    counts = [np.diff(np.searchsorted(stream.time, edges)) for stream in streams]
    a, b = [np.fft.rfft(row.reshape(8, 64), axis=1)[:, 1:-1] for row in counts]
    expected = np.angle(np.mean(a.conj() * b, axis=0)) / (2 * np.pi * direct.freq)
    np.testing.assert_allclose(lags, expected, rtol=2e-13, atol=2e-13)
    result = TimingService(state).calculate_time_lags(
        "soft", "hard", dt=0.125, segment_size=8, output_name="timing lags",
    )
    assert result["success"], result["message"]
    np.testing.assert_allclose(result["data"]["time_lags"], lags, rtol=2e-13, atol=2e-13)
    return result["data"]


def actual_response():
    from tests.test_mission_response import RESPONSE, checked_bounds

    return RESPONSE, checked_bounds()


def actual_nustar_state():
    from services.data_service import DataService
    from tests.mission_nustar import observation_path, reference_events as nustar_events

    state = StateManager()
    path = observation_path("A")
    selected = DataService(state).load_event_list(
        str(path), "fpma", file_grant=grant(path, "read"),
    )
    assert selected["success"], selected["message"]
    original = state.get_event_data("fpma")
    expected = nustar_events("A")
    np.testing.assert_array_equal(original.pi, expected.pi)
    np.testing.assert_array_equal(original.time, expected.time)
    # The explicitly selected response is the historical FPMA DET3 v002
    # EBOUNDS table, not a contemporaneous observation-specific response.
    measured = original.apply_mask(original.detector_id == 3)
    assert len(measured.time) == 7282
    np.testing.assert_array_equal(measured.detector_id, np.full(7282, 3))
    state.remove_event_data("fpma")
    state.add_event_data("events", measured)
    return state


def measured_response_copy(
    path, *, rows=slice(None), include_ebounds=True,
    units=("keV", "keV"), mutate=None, channel_format="J", channel_bzero=None,
):
    """Re-encode actual NuSTAR response rows, optionally for a malformed-header test."""
    response, _ = actual_response()
    with fits.open(response) as source:
        primary = source[0].copy()
        ebounds = source["EBOUNDS"]
        header = ebounds.header.copy()
        selected = ebounds.data[rows]
        channels = selected["CHANNEL"].copy()
        lower = selected["E_MIN"].astype(np.float64)
        upper = selected["E_MAX"].astype(np.float64)
    if not include_ebounds:
        fits.HDUList([primary]).writeto(path, checksum=True)
        return
    if mutate is not None:
        channels, lower, upper = mutate(channels, lower, upper)
    for key in ("TUNIT2", "TUNIT3"):
        header.pop(key, None)
    columns = [
        fits.Column(name="CHANNEL", format=channel_format, bzero=channel_bzero, array=channels),
        fits.Column(name="E_MIN", format="D", unit=units[0], array=lower),
        fits.Column(name="E_MAX", format="D", unit=units[1], array=upper),
    ]
    table = fits.BinTableHDU.from_columns(columns, header=header, name="EBOUNDS")
    fits.HDUList([primary, table]).writeto(path, checksum=True)


def test_inspect_fits_reports_lazy_hdu_structure_and_exact_mjdref(tmp_path, grant_session):
    grant_session.submit(_inspect_fits_reports_lazy_hdu_structure_and_exact_mjdref, tmp_path).result(timeout=60)


def _inspect_fits_reports_lazy_hdu_structure_and_exact_mjdref(tmp_path):
    service = IOUtilityService(StateManager())
    path = tmp_path / "events.fits"
    write_event_fits(path)

    result = service.inspect_file(str(path), grant(path, "read"))

    assert result["success"], result
    data = result["data"]
    assert data["supported"] is True
    assert data["detected_type"] == "fits"
    assert data["size_bytes"] == path.stat().st_size
    assert len(data["hdus"]) == 2
    events = data["hdus"][1]
    assert events["type"] == "binary_table"
    assert events["row_count"] == 2
    assert [column["name"] for column in events["columns"]] == ["TIME", "PI"]
    assert "header-only inspection" in data["warnings"][0]
    timing = events["timing"]
    assert timing["status"] == "available"
    assert Decimal(timing["mjdref"]["decimal"]) == Decimal("49353.000696574074")
    assert timing["mjdref"]["source_keywords"] == {
        "MJDREFI": "49353",
        "MJDREFF": "6.965740740000000E-04",
    }
    assert timing["keywords"]["TIMESYS"] == "TDB"
    json.dumps(result, allow_nan=False)


def test_inspect_fits_uses_original_numeric_mjd_card_digits(tmp_path, grant_session):
    grant_session.submit(_inspect_fits_uses_original_numeric_mjd_card_digits, tmp_path).result(timeout=60)


def _inspect_fits_uses_original_numeric_mjd_card_digits(tmp_path):
    service = IOUtilityService(StateManager())
    path = tmp_path / "numeric-mjd.fits"
    primary, events = measured_fits_hdus()
    primary.header["MJDREFI"] = events.header["MJDREFI"]
    # Re-encode the actual fractional epoch with finer decimal precision
    # than the photon clock can resolve, exercising lexical preservation.
    primary.header.append(fits.Card.fromstring("MJDREFF = 0.000696574074000000001"))
    fits.HDUList([primary, events]).writeto(path, checksum=True)

    result = service.inspect_file(str(path), grant(path, "read"))

    assert result["success"], result
    mjdref = result["data"]["hdus"][0]["timing"]["mjdref"]
    assert mjdref["decimal"] == "49353.000696574074000000001"
    assert mjdref["source_keywords"]["MJDREFF"] == "0.000696574074000000001"


def test_inspect_fits_nulls_and_warns_on_nonfinite_timing_cards(tmp_path, grant_session):
    grant_session.submit(_inspect_fits_nulls_and_warns_on_nonfinite_timing_cards, tmp_path).result(timeout=60)


def _inspect_fits_nulls_and_warns_on_nonfinite_timing_cards(tmp_path):
    service = IOUtilityService(StateManager())
    path = tmp_path / "nonfinite-timing.fits"
    primary, events = measured_fits_hdus()
    primary.header["MJDREF"] = "NaN"
    primary.header["TSTART"] = "Infinity"
    fits.HDUList([primary, events]).writeto(path, checksum=True)

    result = service.inspect_file(str(path), grant(path, "read"))

    assert result["success"], result
    timing = result["data"]["hdus"][0]["timing"]
    assert timing["status"] == "invalid"
    assert timing["mjdref"] is None
    assert timing["keywords"]["MJDREF"] is None
    assert timing["keywords"]["TSTART"] is None
    assert any("non-finite" in warning for warning in result["warnings"])
    json.dumps(result, allow_nan=False)


def test_inspect_unsupported_and_malformed_files_are_clean(tmp_path, grant_session):
    grant_session.submit(_inspect_unsupported_and_malformed_files_are_clean, tmp_path).result(timeout=60)


def _inspect_unsupported_and_malformed_files_are_clean(tmp_path):
    service = IOUtilityService(StateManager())
    text_path = tmp_path / "notes.txt"
    # Text representation of real source cards is not an ingestible FITS.
    _, events = measured_fits_hdus()
    text_path.write_text(events.header.tostring(), encoding="utf-8")
    unsupported = service.inspect_file(str(text_path), grant(text_path, "read"))
    assert unsupported["success"]
    assert unsupported["data"]["supported"] is False
    assert "Data Ingestion" in unsupported["data"]["warnings"][0]

    malformed_path = tmp_path / "broken.fits"
    write_event_fits(malformed_path)
    with malformed_path.open("r+b") as stream:
        stream.truncate(100)
    malformed = service.inspect_file(
        str(malformed_path), grant(malformed_path, "read")
    )
    assert malformed["success"] is False
    assert "Inspecting selected file" in malformed["message"]


def test_inspect_fits_reports_conflicting_time_references(tmp_path, grant_session):
    grant_session.submit(_inspect_fits_reports_conflicting_time_references, tmp_path).result(timeout=60)


def _inspect_fits_reports_conflicting_time_references(tmp_path):
    service = IOUtilityService(StateManager())
    path = tmp_path / "ambiguous.fits"
    primary, events = measured_fits_hdus()
    epoch = events.header["MJDREFI"] + events.header["MJDREFF"]
    primary.header["MJDREF"] = epoch + 1
    fits.HDUList([primary, events]).writeto(path, checksum=True)

    result = service.inspect_file(str(path), grant(path, "read"))
    assert result["success"], result
    assert any("ambiguous" in warning for warning in result["data"]["warnings"])


def test_inspect_fits_rejects_incomplete_split_mjdref(tmp_path, grant_session):
    grant_session.submit(_inspect_fits_rejects_incomplete_split_mjdref, tmp_path).result(timeout=60)


def _inspect_fits_rejects_incomplete_split_mjdref(tmp_path):
    service = IOUtilityService(StateManager())
    path = tmp_path / "incomplete-mjdref.fits"
    primary, events = measured_fits_hdus()
    primary.header["MJDREFI"] = events.header["MJDREFI"]
    fits.HDUList([primary, events]).writeto(path, checksum=True)

    result = service.inspect_file(str(path), grant(path, "read"))

    assert result["success"], result
    timing = result["data"]["hdus"][0]["timing"]
    assert timing["status"] == "invalid"
    assert timing["mjdref"] is None
    assert "invalid" in timing["note"]
    assert any("invalid or non-finite" in warning for warning in result["warnings"])


def test_inspect_fits_warns_on_conflicting_direct_and_split_mjdref(tmp_path, grant_session):
    grant_session.submit(_inspect_fits_warns_on_conflicting_direct_and_split_mjdref, tmp_path).result(timeout=60)


def _inspect_fits_warns_on_conflicting_direct_and_split_mjdref(tmp_path):
    service = IOUtilityService(StateManager())
    path = tmp_path / "conflicting-cards.fits"
    primary, events = measured_fits_hdus()
    primary.header["MJDREF"] = float(events.header["MJDREFI"])
    primary.header["MJDREFI"] = events.header["MJDREFI"]
    primary.header["MJDREFF"] = events.header["MJDREFF"]
    fits.HDUList([primary, events]).writeto(path, checksum=True)

    result = service.inspect_file(str(path), grant(path, "read"))

    assert result["success"], result
    timing = result["data"]["hdus"][0]["timing"]
    assert timing["status"] == "available"
    assert timing["mjdref"]["decimal"] == "49353.0"
    assert any("conflicting MJDREF" in warning for warning in result["warnings"])


def test_equivalent_mjdref_decimal_spellings_are_not_cross_hdu_ambiguous(tmp_path, grant_session):
    grant_session.submit(_equivalent_mjdref_decimal_spellings_are_not_cross_hdu_ambiguous, tmp_path).result(timeout=60)


def _equivalent_mjdref_decimal_spellings_are_not_cross_hdu_ambiguous(tmp_path):
    service = IOUtilityService(StateManager())
    path = tmp_path / "equivalent-mjdrefs.fits"
    primary, events = measured_fits_hdus()
    primary.header["MJDREF"] = "49353.000696574074000"
    events.header["MJDREF"] = "49353.000696574074"
    fits.HDUList([primary, events]).writeto(path, checksum=True)

    result = service.inspect_file(str(path), grant(path, "read"))

    assert result["success"], result
    assert not any("ambiguous" in warning for warning in result["warnings"])


def test_inspect_fits_combines_split_high_precision_timing_keywords(tmp_path, grant_session):
    grant_session.submit(_inspect_fits_combines_split_high_precision_timing_keywords, tmp_path).result(timeout=60)


def _inspect_fits_combines_split_high_precision_timing_keywords(tmp_path):
    service = IOUtilityService(StateManager())
    path = tmp_path / "split-timing.fits"
    primary, events = measured_fits_hdus()
    # Split the original decimal bounds rather than inventing event times.
    primary.header["TSTARTI"] = int(events.header["TSTART"])
    primary.header.append(fits.Card.fromstring("TSTARTF = 0.716118000000000001"))
    primary.header["TSTOPI"] = int(events.header["TSTOP"])
    primary.header["TSTOPF"] = 0.720604
    primary.header["TIMEZERI"] = 0
    primary.header["TIMEZERF"] = 0.0
    fits.HDUList([primary, events]).writeto(path, checksum=True)

    result = service.inspect_file(str(path), grant(path, "read"))

    assert result["success"], result
    timing = result["data"]["hdus"][0]["timing"]
    assert timing["keywords"]["TSTART"] == pytest.approx(events.header["TSTART"], rel=0, abs=1e-7)
    assert timing["keywords"]["TSTOP"] == pytest.approx(events.header["TSTOP"], rel=0, abs=1e-7)
    assert timing["keywords"]["TIMEZERO"] == 0.0
    assert timing["high_precision_keywords"]["TSTART"]["decimal"] == (
        "503797844.716118000000000001"
    )
    assert timing["high_precision_keywords"]["TSTART"]["source_keywords"] == {
        "TSTARTI": "503797844",
        "TSTARTF": "0.716118000000000001",
    }
    json.dumps(result, allow_nan=False)


@pytest.mark.parametrize(
    "cards,invalid_keyword",
    [
        ({"TIMEDEL": -1.0, "TIMEPIXR": 0.5}, "TIMEDEL"),
        ({"TIMEDEL": 1.0, "TIMEPIXR": 2.0}, "TIMEPIXR"),
        ({"TSTARTI": 10}, "TSTART"),
    ],
)
def test_inspect_fits_nulls_invalid_timing_domains_and_incomplete_splits(tmp_path, cards, invalid_keyword, grant_session):
    grant_session.submit(_inspect_fits_nulls_invalid_timing_domains_and_incomplete_splits, tmp_path, cards, invalid_keyword).result(timeout=60)


def _inspect_fits_nulls_invalid_timing_domains_and_incomplete_splits(tmp_path, cards, invalid_keyword):
    service = IOUtilityService(StateManager())
    path = tmp_path / f"invalid-{invalid_keyword.lower()}.fits"
    primary, events = measured_fits_hdus()
    for keyword, value in cards.items():
        primary.header[keyword] = value
    fits.HDUList([primary, events]).writeto(path, checksum=True)

    result = service.inspect_file(str(path), grant(path, "read"))

    assert result["success"], result
    timing = result["data"]["hdus"][0]["timing"]
    assert timing["status"] == "invalid"
    assert timing["keywords"][invalid_keyword] is None
    assert any(invalid_keyword in warning for warning in result["warnings"])
    json.dumps(result, allow_nan=False)


@pytest.mark.parametrize("compressed", [False, True])
def test_inspect_file_size_cap_is_checked_before_fits_open(tmp_path, compressed, grant_session):
    grant_session.submit(_inspect_file_size_cap, tmp_path, compressed).result(timeout=60)


def _inspect_file_size_cap(tmp_path, compressed):
    import services.io_utility_service as module
    from tests.mission_nicer import OBSERVATION, checked_observation

    path = tmp_path / ("large.evt.gz" if compressed else "large.fits")
    if compressed:
        checked_observation()
        path.write_bytes(OBSERVATION.read_bytes())
    else:
        write_event_fits(path)
    with path.open("r+b") as output:
        # A corrupt, oversized extension of a real FITS product. Sparse
        # storage exercises the actual 8 GiB admission cap without a
        # duplicate mission-scale allocation.
        output.truncate(module.MAX_FITS_INSPECT_BYTES + 1)
    opened = []
    def observe(frame, event, result):
        if event == "call" and frame.f_code is fits.open.__code__:
            opened.append(True)
    previous = sys.getprofile()
    try:
        sys.setprofile(observe)
        result = IOUtilityService(StateManager()).inspect_file(str(path), grant(path, "read"))
    finally:
        sys.setprofile(previous)
    assert result["success"] is False
    assert "supported cap" in result["message"]
    assert not opened


@pytest.mark.parametrize("kind", ["nicer", "response", "gzip-disguised"])
def test_compressed_fits_inspection_preserves_actual_headers(tmp_path, kind, grant_session):
    grant_session.submit(_compressed_fits_inspection_preserves_actual_headers, tmp_path, kind).result(timeout=60)


def _compressed_fits_inspection_preserves_actual_headers(tmp_path, kind):
    import gzip
    from tests.mission_nicer import OBSERVATION, checked_observation

    if kind == "response":
        actual, _ = actual_response()
        plain = tmp_path / "actual.rmf"
        plain.write_bytes(actual.read_bytes())
        compressed = tmp_path / "actual.rmf.gz"
        compressed.write_bytes(gzip.compress(plain.read_bytes(), mtime=0))
        wanted_type = "rmf"
    else:
        checked_observation()
        plain = tmp_path / "actual.evt"
        plain.write_bytes(gzip.decompress(OBSERVATION.read_bytes()))
        # A non-gzip filename with gzip magic must still use the same
        # bounded decoding path.
        compressed = tmp_path / ("disguised.evt" if kind == "gzip-disguised" else OBSERVATION.name)
        compressed.write_bytes(OBSERVATION.read_bytes())
        wanted_type = "fits"

    service = IOUtilityService(StateManager())
    direct = service.inspect_file(str(plain), grant(plain, "read"))
    actual = service.inspect_file(str(compressed), grant(compressed, "read"))
    assert direct["success"], direct
    assert actual["success"], actual
    data = actual["data"]
    assert data["supported"] and data["detected_type"] == wanted_type
    assert data["extension"] == (
        ".rmf.gz" if kind == "response" else ".evt" if kind == "gzip-disguised" else ".evt.gz"
    )
    assert data["size_bytes"] == compressed.stat().st_size
    assert data["hdus"] == direct["data"]["hdus"]
    parameters = data["provenance"]["parameters"]
    assert parameters["compressed_input"] and parameters["header_only"] and parameters["lazy_data"]
    assert any("size cap" in warning for warning in actual["warnings"])
    with fits.open(plain) as hdus:
        assert len(hdus) == len(data["hdus"])
        assert all(hdu.verify_checksum() == hdu.verify_datasum() == 1 for hdu in hdus)
        for actual_hdu, expected in zip(data["hdus"], hdus, strict=True):
            if isinstance(expected, fits.BinTableHDU):
                assert actual_hdu["row_count"] == expected.header["NAXIS2"]
                assert [col["name"] for col in actual_hdu["columns"]] == expected.columns.names
    if kind != "response":
        events = next(hdu for hdu in data["hdus"] if hdu["name"] == "EVENTS")
        assert events["row_count"] == 88403
        assert events["timing"]["mjdref"]["decimal"] == "56658.000777592592592593"


def test_compressed_fits_inspection_rejects_truncated_genuine_archive(tmp_path, grant_session):
    grant_session.submit(_compressed_fits_inspection_rejects_truncated_genuine_archive, tmp_path).result(timeout=60)


def _compressed_fits_inspection_rejects_truncated_genuine_archive(tmp_path):
    from tests.mission_nicer import OBSERVATION, checked_observation

    checked_observation()
    path = tmp_path / "truncated.evt.gz"
    path.write_bytes(OBSERVATION.read_bytes()[:-100])
    opened = []

    def observe(frame, event, result):
        if event == "call" and frame.f_code is fits.open.__code__:
            opened.append(True)

    previous = sys.getprofile()
    try:
        sys.setprofile(observe)
        actual = IOUtilityService(StateManager()).inspect_file(str(path), grant(path, "read"))
    finally:
        sys.setprofile(previous)
    assert not actual["success"], actual
    assert not opened
    assert not actual["data"]


def test_compressed_fits_inspection_holds_original_native_file_identity(tmp_path, grant_session):
    grant_session.submit(_compressed_fits_inspection_holds_original_native_file_identity, tmp_path).result(timeout=60)


def _compressed_fits_inspection_holds_original_native_file_identity(tmp_path):
    from services.data_service import _spooled_copy
    from tests.mission_nicer import OBSERVATION, checked_observation
    from tests.mission_rxte import OBSERVATION as M82, checked_observation as checked_m82

    checked_observation()
    checked_m82()
    path = tmp_path / "selected.evt.gz"
    replacement = tmp_path / "other.evt.gz"
    path.write_bytes(OBSERVATION.read_bytes())
    replacement.write_bytes(M82.read_bytes())
    token = grant(path, "read")
    swapped = []

    def observe(frame, event, result):
        if event == "call" and frame.f_code is _spooled_copy.__wrapped__.__code__ and not swapped:
            swapped.append(True)
            if os.name == "nt":
                rename_pinned(path, tmp_path / "blocked.evt.gz")
            else:
                os.replace(replacement, path)

    previous = sys.getprofile()
    try:
        sys.setprofile(observe)
        actual = IOUtilityService(StateManager()).inspect_file(str(path), token)
    finally:
        sys.setprofile(previous)
    assert swapped == [True]
    assert actual["success"], actual
    events = next(hdu for hdu in actual["data"]["hdus"] if hdu["name"] == "EVENTS")
    assert events["row_count"] == 88403
    assert events["timing"]["mjdref"]["decimal"] == "56658.000777592592592593"
    assert path.read_bytes() == (OBSERVATION if os.name == "nt" else M82).read_bytes()


@pytest.mark.parametrize("case", ["malformed", "forged", "expired", "wrong_access"])
def test_input_file_grants_are_enforced(tmp_path, case, grant_session):
    grant_session.submit(_input_file_grants_are_enforced, tmp_path, case).result(timeout=60)


def _input_file_grants_are_enforced(tmp_path, case):
    service = IOUtilityService(StateManager())
    rmf_path, _ = actual_response()
    if case == "malformed":
        token = "not-a-file-grant"
    elif case == "forged":
        other = tmp_path / "other.rmf"
        measured_response_copy(other, rows=slice(0, 3))
        token = grant(other, "read")
    elif case == "expired":
        from services.utility_helpers import issue_file_grant, _verify_file_grant_at_time

        issued = issue_file_grant(str(rmf_path), access="read")
        # An authentic native grant checked after its actual expiry using
        # the validator's explicit time input.
        with pytest.raises(PermissionError, match="expired"):
            _verify_file_grant_at_time(
                str(rmf_path), issued.grant, access="read", must_exist=True,
                validation_time=issued.expires_at + 1,
            )
        # The HTTP/service preflight also rejects an expired token even
        # before authenticating its digest.
        fields = issued.grant.split(".")
        fields[1] = str(int(time.time()) - 1)
        token = ".".join(fields)
    else:
        token = grant(rmf_path, "write")

    result = service.inspect_rmf(str(rmf_path), token)
    assert result["success"] is False
    assert "grant" in result["message"].lower() or "path" in result["message"].lower()


def test_rmf_path_swap_after_grant_open_cannot_redirect_public_reads(tmp_path, grant_session):
    grant_session.submit(_rmf_path_swap_after_grant_open, tmp_path).result(timeout=60)


def _rmf_path_swap_after_grant_open(tmp_path):
    import services.io_utility_service as module

    _, (channels, _, _) = actual_response()
    path = tmp_path / "response.rmf"
    replacement = tmp_path / "replacement.rmf"
    measured_response_copy(path)
    measured_response_copy(replacement, rows=slice(100, 103))
    token = grant(path, "read")
    swapped = []

    def observe(frame, event, result):
        if event == "call" and frame.f_code is module._load_valid_rmf.__code__ and not swapped:
            swapped.append(True)
            if os.name == "nt":
                rename_pinned(path, tmp_path / "blocked-original.rmf")
            else:
                os.replace(replacement, path)

    previous = sys.getprofile()
    try:
        sys.setprofile(observe)
        result = IOUtilityService(StateManager()).inspect_rmf(str(path), token)
    finally:
        sys.setprofile(previous)
    assert swapped == [True]
    assert result["success"], result
    assert result["data"]["channel_min"] == channels[0]
    assert result["data"]["channel_max"] == channels[-1]
    with fits.open(path) as hdul:
        expected = channels if os.name == "nt" else channels[100:103]
        np.testing.assert_array_equal(hdul["EBOUNDS"].data["CHANNEL"], expected)


def test_inspect_rmf_returns_validated_bounds(grant_session):
    grant_session.submit(_inspect_rmf_returns_validated_bounds).result(timeout=60)


def _inspect_rmf_returns_validated_bounds():
    io_state = StateManager()
    service = IOUtilityService(io_state)
    rmf_path, bounds = actual_response()
    result = service.inspect_rmf(str(rmf_path), grant(rmf_path, "read"))
    assert result["success"], result
    data = result["data"]
    channels, lower, upper = bounds
    assert data["channel_count"] == len(channels) == 4096
    assert (data["channel_min"], data["channel_max"]) == (channels.min(), channels.max())
    assert data["energy_unit"] == "keV"
    assert data["conversion_supported"] is True
    assert data["preview_rows"][2]["energy_midpoint"] == (float(lower[2]) + float(upper[2])) / 2


def test_convert_pasted_pi_matches_public_stingray_call(grant_session):
    from tests.mission_nustar import observation_path

    observation_path()
    grant_session.submit(_convert_pasted_pi_matches_public_stingray_call).result(timeout=60)


def _convert_pasted_pi_matches_public_stingray_call():
    io_state = actual_nustar_state()
    service = IOUtilityService(io_state)
    rmf_path, bounds = actual_response()
    measured = io_state.get_event_data("events")
    values = measured.pi[[2, 0, 1, 2]].tolist()
    result = service.convert_pi_values(
        values, str(rmf_path), grant(rmf_path, "read")
    )
    assert result["success"], result
    expected = pi_to_energy(np.asarray(values), str(rmf_path))
    actual = np.asarray([row["energy"] for row in result["data"]["rows"]])
    np.testing.assert_allclose(actual, expected, rtol=np.finfo(np.float32).eps / 2, atol=0)
    channels, lower, upper = bounds
    positions = np.searchsorted(channels, values)
    np.testing.assert_array_equal(actual, (lower[positions].astype(float) + upper[positions]) / 2)
    assert result["data"]["energy_unit"] == "keV"
    assert result["data"]["provenance"]["calibrated"] is True


def test_convert_pi_rejects_missing_channel_before_upstream_zero_mapping(grant_session):
    grant_session.submit(_convert_pi_rejects_missing_channel_before_upstream_zero_mapping).result(timeout=60)


def _convert_pi_rejects_missing_channel_before_upstream_zero_mapping():
    io_state = StateManager()
    service = IOUtilityService(io_state)
    rmf_path, bounds = actual_response()
    result = service.convert_pi_values(
        [int(bounds[0][0]), int(bounds[0].max()) + 1], str(rmf_path), grant(rmf_path, "read")
    )
    assert result["success"] is False
    assert "exact RMF EBOUNDS" in result["message"]
    assert str(int(bounds[0].max()) + 1) in result["message"]


def test_exports_preserve_known_units_except_explicitly_lossy_csv(tmp_path, grant_session):
    grant_session.submit(_exports_preserve_known_units_except_explicitly_lossy_csv, tmp_path).result(timeout=60)


def _exports_preserve_known_units_except_explicitly_lossy_csv(tmp_path):
    io_state = actual_state()
    service = IOUtilityService(io_state)
    original = io_state.get_event_data("events")
    ecsv_path = tmp_path / "events.ecsv"
    ecsv_result = service.export_object(
        "event_list",
        "events",
        "ecsv",
        str(ecsv_path),
        grant(ecsv_path, "write"),
    )
    assert ecsv_result["success"], ecsv_result
    ecsv_table = Table.read(ecsv_path, format="ascii.ecsv")
    assert str(ecsv_table["time"].unit) == "s"
    assert str(ecsv_table["energy"].unit) == "keV"
    assert ecsv_table.meta["gti_time_unit"] == "s"

    json_path = tmp_path / "events.json"
    json_result = service.export_object(
        "event_list",
        "events",
        "json",
        str(json_path),
        grant(json_path, "write"),
    )
    assert json_result["success"], json_result
    payload = json.loads(json_path.read_text(encoding="utf-8"))
    assert payload["column_units"]["time"] == "s"
    assert payload["column_units"]["energy"] == "keV"
    assert payload["column_units"]["pi"] is None
    assert payload["metadata"]["gti_time_unit"] == "s"

    fits_path = tmp_path / "events.fits"
    fits_result = service.export_object(
        "event_list",
        "events",
        "fits",
        str(fits_path),
        grant(fits_path, "write"),
    )
    assert fits_result["success"], fits_result
    with fits.open(fits_path, checksum=True) as hdul:
        assert hdul["EVENTS"].columns["time"].unit == "s"
        assert hdul["EVENTS"].columns["energy"].unit == "keV"
        assert hdul["EVENTS"].header["TIMEUNIT"] == "s"
        assert hdul["GTI"].columns["START"].unit == "s"
        assert hdul["GTI"].columns["STOP"].unit == "s"
        assert hdul["GTI"].header["TIMEUNIT"] == "s"
        assert hdul["GTI"].header["MJDREF"] == pytest.approx(original.mjdref)
        assert hdul["GTI"].header["MJDREFI"] == int(original.mjdref)
        assert hdul["GTI"].header["MJDREFF"] == pytest.approx(original.mjdref % 1)
        np.testing.assert_array_equal(hdul["EVENTS"].data["time"], original.time)
        np.testing.assert_array_equal(hdul["GTI"].data["START"], original.gti[:, 0])
        np.testing.assert_array_equal(hdul["GTI"].data["STOP"], original.gti[:, 1])

    lightcurve_path = tmp_path / "curve.ecsv"
    lightcurve_result = service.export_object(
        "lightcurve",
        "curve",
        "ecsv",
        str(lightcurve_path),
        grant(lightcurve_path, "write"),
    )
    assert lightcurve_result["success"], lightcurve_result
    lightcurve_table = Table.read(lightcurve_path, format="ascii.ecsv")
    assert str(lightcurve_table["time"].unit) == "s"
    assert str(lightcurve_table["counts"].unit) == "ct"
    assert lightcurve_table.meta["gti_time_unit"] == "s"

    csv_path = tmp_path / "events.csv"
    csv_result = service.export_object(
        "event_list",
        "events",
        "csv",
        str(csv_path),
        grant(csv_path, "write"),
    )
    assert csv_result["success"], csv_result
    assert any("column units" in warning for warning in csv_result["warnings"])


@pytest.mark.parametrize("export_format", ["json", "ecsv", "fits"])
def test_lightcurve_background_and_exposure_arrays_are_not_dropped(tmp_path, export_format, grant_session):
    grant_session.submit(_lightcurve_background_and_exposure_arrays_are_not_dropped, tmp_path, export_format).result(timeout=60)


def _lightcurve_background_and_exposure_arrays_are_not_dropped(tmp_path, export_format):
    io_state = actual_state()
    service = IOUtilityService(io_state)
    from tests.test_curve_transforms import install, sampled_bands

    install(io_state, "background curve")
    curve = io_state.get_lightcurve_data("background curve")
    _, _, live, source, control = sampled_bands(np.minimum(np.arange(10, 22), 16) / 16)
    np.testing.assert_array_equal(curve.counts, source)
    np.testing.assert_array_equal(curve.bg_counts, control)
    np.testing.assert_array_equal(curve.frac_exp, live)
    # Installed Stingray only serializes these valid time-boundary arrays after
    # the lazy properties have been materialized.
    _ = curve.bin_lo, curve.bin_hi
    path = tmp_path / f"background-curve.{export_format}"

    result = service.export_object(
        "lightcurve",
        "background curve",
        export_format,
        str(path),
        grant(path, "write"),
    )

    assert result["success"], result
    if export_format == "json":
        payload = json.loads(path.read_text(encoding="utf-8"))
        columns = payload["columns"]
        for field in ("counts", "bg_counts", "bg_ratio", "frac_exp", "bin_lo", "bin_hi"):
            np.testing.assert_array_equal(columns[field], getattr(curve, field))
        assert payload["column_units"]["bg_counts"] == "ct"
        assert payload["column_units"]["bg_ratio"] == ""
        assert payload["column_units"]["frac_exp"] == ""
        assert payload["column_units"]["bin_lo"] == "s"
        assert payload["column_units"]["bin_hi"] == "s"
    elif export_format == "ecsv":
        table = Table.read(path, format="ascii.ecsv")
        for field in ("counts", "bg_counts", "bg_ratio", "frac_exp", "bin_lo", "bin_hi"):
            np.testing.assert_array_equal(table[field], getattr(curve, field))
        assert str(table["bg_counts"].unit) == "ct"
        assert str(table["bin_lo"].unit) == "s"
        assert str(table["bin_hi"].unit) == "s"
    else:
        with fits.open(path, checksum=True) as hdul:
            for field in ("counts", "bg_counts", "bg_ratio", "frac_exp", "bin_lo", "bin_hi"):
                np.testing.assert_array_equal(hdul["DATA"].data[field], getattr(curve, field))
            assert u.Unit(hdul["DATA"].columns["bg_counts"].unit) == u.ct
            assert hdul["DATA"].columns["bin_lo"].unit == "s"
            assert hdul["DATA"].columns["bin_hi"].unit == "s"


def test_variable_lightcurve_bin_widths_are_fits_columns_in_seconds(tmp_path, grant_session):
    grant_session.submit(_variable_lightcurve_bin_widths_are_fits_columns_in_seconds, tmp_path).result(timeout=60)


def _variable_lightcurve_bin_widths_are_fits_columns_in_seconds(tmp_path):
    io_state = actual_state()
    service = IOUtilityService(io_state)
    measured = observed_window(((0, 6),))
    edges = np.asarray([0, 1, 3, 6])
    counts = np.histogram(measured.time, edges)[0]
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        curve = Lightcurve(
            time=(edges[:-1] + edges[1:]) / 2,
            counts=counts,
            dt=np.array([1.0, 2.0, 3.0]),
            gti=measured.gti,
            mjdref=measured.mjdref,
        )
    io_state.add_lightcurve_data("variable bins", curve)
    path = tmp_path / "variable-bins.fits"

    result = service.export_object(
        "lightcurve",
        "variable bins",
        "fits",
        str(path),
        grant(path, "write"),
    )

    assert result["success"], result
    with fits.open(path, checksum=True) as hdul:
        np.testing.assert_allclose(hdul["DATA"].data["dt"], [1.0, 2.0, 3.0])
        np.testing.assert_array_equal(hdul["DATA"].data["counts"], counts)
        assert hdul["DATA"].columns["dt"].unit == "s"


@pytest.mark.parametrize("fmt", ["fits", "ecsv"])
def test_empty_gti_is_written_and_verified_as_zero_row_extension(tmp_path, fmt, grant_session):
    grant_session.submit(_empty_gti_is_written_and_verified_as_zero_row_extension, tmp_path, fmt).result(timeout=60)


def _empty_gti_is_written_and_verified_as_zero_row_extension(tmp_path, fmt):
    io_state = actual_state()
    service = IOUtilityService(io_state)
    empty_gti_events = reference_events()
    empty_gti_events.gti = np.empty((0, 2), dtype=float)
    io_state.add_event_data("empty gti", empty_gti_events)
    path = tmp_path / f"empty-gti.{fmt}"

    result = service.export_object(
        "event_list",
        "empty gti",
        fmt,
        str(path),
        grant(path, "write"),
    )

    assert result["success"], result
    if fmt == "ecsv":
        table = Table.read(path, format="ascii.ecsv")
        assert table.meta["gti_status"] == "present"
        assert table.meta["gti_time_unit"] == "s"
        assert np.asarray(table.meta["gti"]).shape == (0, 2)
        np.testing.assert_array_equal(table["time"], empty_gti_events.time)
    else:
        with fits.open(path, checksum=True) as hdul:
            assert "GTI" in hdul
            assert len(hdul["GTI"].data) == 0
            assert hdul["GTI"].header["TIMEUNIT"] == "s"
            np.testing.assert_array_equal(hdul["EVENTS"].data["time"], empty_gti_events.time)


@pytest.mark.skipif(os.name != "posix", reason="Observe the POSIX staged-file boundary")
@pytest.mark.parametrize("damage", ["status", "coordinates", "units", "undeclared"])
def test_ecsv_gti_verifier_rejects_altered_private_stage(tmp_path, damage, grant_session):
    grant_session.submit(_ecsv_gti_verifier_rejects_altered_stage, tmp_path, damage).result(timeout=60)


def _ecsv_gti_verifier_rejects_altered_stage(tmp_path, damage):
    from services.secure_publication import PosixSecurePublication

    state = StateManager()
    events = observed_window(((0, 16), (24, 40)))
    measured_gti = events.gti.copy()
    if damage == "undeclared":
        events._gti = None
    state.add_event_data("measurement", events)
    seen = []

    def observe(frame, event, result):
        if event != "call" or frame.f_code is not PosixSecurePublication.open_reader.__wrapped__.__code__ or seen:
            return
        staged, = tmp_path.glob(".stingray-export-*/*")
        table = Table.read(staged, format="ascii.ecsv")
        if damage == "status":
            table.meta["gti_status"] = "missing"
        elif damage == "coordinates":
            table.meta["gti"][1, 0] += 1 / 16
        elif damage == "units":
            table.meta["gti_time_unit"] = "d"
        else:
            table.meta["gti"] = measured_gti
        # Modify the real private file in place, maintaining its inode,
        # after the actual scientific writer and before verification.
        with staged.open("w") as stream:
            table.write(stream, format="ascii.ecsv")
        seen.append(True)

    path = tmp_path / "measurement.ecsv"
    previous = sys.getprofile()
    try:
        sys.setprofile(observe)
        result = IOUtilityService(state).export_object(
            "event_list", "measurement", "ecsv", str(path), grant(path, "write"),
        )
    finally:
        sys.setprofile(previous)
    assert seen
    assert not result["success"], result
    assert "ECSV verification" in result["message"]
    assert not path.exists()
    assert not list(tmp_path.iterdir())


def test_complex_analysis_columns_are_rejected_before_any_file_is_created(tmp_path, grant_session):
    grant_session.submit(_complex_analysis_columns_are_rejected_before_any_file_is_created, tmp_path).result(timeout=60)

def _complex_analysis_columns_are_rejected_before_any_file_is_created(tmp_path):
    io_state = actual_state()
    service = IOUtilityService(io_state)
    spectra = AveragedCrossspectrum.from_events(
        observed_window(pi=(0, 64)), observed_window(pi=(64, 256)),
        dt=0.125, segment_size=8.0, silent=True,
    )
    io_state.add_analysis_result(
        "complex result",
        {"frequency": spectra.freq, "amplitude": spectra.power},
    )
    listed = service.list_exportable_objects()
    complex_entry = next(
        item for item in listed["data"]["objects"] if item["name"] == "complex result"
    )
    assert complex_entry["exportable"] is False
    assert "complex" in complex_entry["reason"]

    path = tmp_path / "complex.json"
    result = service.export_object(
        "analysis_result",
        "complex result",
        "json",
        str(path),
        grant(path, "write"),
    )
    assert result["success"] is False
    assert "separate real and imaginary columns" in result["message"]
    assert not path.exists()


def test_nested_analysis_result_is_not_partially_advertised_or_exported(tmp_path, grant_session):
    grant_session.submit(_nested_analysis_result_is_not_partially_advertised_or_exported, tmp_path).result(timeout=60)

def _nested_analysis_result_is_not_partially_advertised_or_exported(tmp_path):
    io_state = actual_state()
    service = IOUtilityService(io_state)
    from tests.check_rxte_power_colors import BANDS, DT, DURATION, compare

    original = io_state.get_event_data("events")
    selected = original.apply_mask(original.pi < 64)
    selected.gti = original.gti
    io_state.add_event_data("soft", selected)
    measured = TimingService(io_state).calculate_power_colors(
        "soft", DT, DURATION, BANDS,
    )
    assert measured["success"], measured["message"]
    compare(measured["data"], selected)
    # A legacy, untyped copy lacks the provenance needed for a reliable
    # power-colour projection. Do not silently drop its nested bands.
    io_state.add_analysis_result(
        "power colors",
        {
            "time": measured["data"]["time"],
            "power_colors": measured["data"]["power_colors"],
            "freq_ranges": list(measured["data"]["freq_ranges"].values()),
        },
    )

    listed = service.list_exportable_objects()
    entry = next(
        item for item in listed["data"]["objects"] if item["name"] == "power colors"
    )
    assert entry["exportable"] is False
    assert "losslessly represented" in entry["reason"]
    assert entry["formats"] == []

    path = tmp_path / "power-colors.json"
    result = service.export_object(
        "analysis_result",
        "power colors",
        "json",
        str(path),
        grant(path, "write"),
    )
    assert result["success"] is False
    assert "losslessly represented" in result["message"]
    assert not path.exists()


@pytest.mark.parametrize(
    "kind", ["date", "delta"],
)
def test_datetime_analysis_columns_are_not_advertised_as_universally_exportable(tmp_path, kind, grant_session):
    grant_session.submit(_datetime_analysis_columns_are_not_advertised_as_universally_exportable, tmp_path, kind).result(timeout=60)

def _datetime_analysis_columns_are_not_advertised_as_universally_exportable(tmp_path, kind):
    io_state = actual_state()
    service = IOUtilityService(io_state)
    from tests.mission_rxte import OBSERVATION
    with fits.open(OBSERVATION) as hdus:
        header = hdus["XTE_SE"].header
        if kind == "date":
            values = np.asarray([header["DATE-OBS"]], dtype="datetime64[s]")
        else:
            exposure = header["TSTOP"] - header["TSTART"]
            values = np.asarray([round(exposure * 10**9)], dtype="timedelta64[ns]")
    name = f"unsupported-{values.dtype.kind}"
    io_state.add_analysis_result(name, Table({"value": values}))

    listed = service.list_exportable_objects()
    entry = next(item for item in listed["data"]["objects"] if item["name"] == name)
    assert entry["exportable"] is False
    assert "not losslessly supported" in entry["reason"]

    path = tmp_path / f"{name}.json"
    result = service.export_object(
        "analysis_result",
        name,
        "json",
        str(path),
        grant(path, "write"),
    )
    assert result["success"] is False
    assert "not losslessly supported" in result["message"]
    assert not path.exists()


@pytest.mark.parametrize(
    "kind,error_text",
    [
        ("structured", "not losslessly supported"),
        ("bytes", "not losslessly supported"),
        ("unicode", "non-ASCII Unicode"),
    ],
)
def test_structured_and_non_ascii_columns_are_not_advertised_for_all_formats(tmp_path, kind, error_text, grant_session):
    grant_session.submit(_structured_and_non_ascii_columns_are_not_advertised_for_all_formats, tmp_path, kind, error_text).result(timeout=60)

def _structured_and_non_ascii_columns_are_not_advertised_for_all_formats(tmp_path, kind, error_text):
    io_state = actual_state()
    service = IOUtilityService(io_state)
    source = io_state.get_event_data("events")
    if kind == "structured":
        values = np.asarray([(source.pi[0], source.time[0])], dtype=[("pi", "i4"), ("time", "f8")])
    elif kind == "bytes":
        values = np.asarray([source.instr.encode("ascii")], dtype="S3")
    else:
        # A deliberately non-ASCII annotation of a real selected measurement.
        values = np.asarray(["M82 – " + source.instr])
    name = f"unsupported-{values.dtype.kind}"
    io_state.add_analysis_result(name, Table({"value": values}))

    listed = service.list_exportable_objects()
    entry = next(item for item in listed["data"]["objects"] if item["name"] == name)
    assert entry["exportable"] is False
    assert error_text in entry["reason"]
    assert entry["formats"] == []

    path = tmp_path / f"{name}.json"
    result = service.export_object(
        "analysis_result",
        name,
        "json",
        str(path),
        grant(path, "write"),
    )
    assert result["success"] is False
    assert error_text in result["message"]
    assert not path.exists()


def test_masked_analysis_json_preserves_missing_values_as_null(tmp_path, grant_session):
    grant_session.submit(_masked_analysis_json_preserves_missing_values_as_null, tmp_path).result(timeout=60)


def _masked_analysis_json_preserves_missing_values_as_null(tmp_path):
    io_state = actual_state()
    service = IOUtilityService(io_state)
    measured = io_state.get_analysis_result("result")["power"][:2]
    table = Table([MaskedColumn(measured, mask=[False, True])], names=["statistic"])
    io_state.add_analysis_result("masked result", table)
    path = tmp_path / "masked-result.json"

    result = service.export_object(
        "analysis_result",
        "masked result",
        "json",
        str(path),
        grant(path, "write"),
    )

    assert result["success"], result
    payload = json.loads(path.read_text(encoding="utf-8"))
    assert payload["columns"]["statistic"] == [measured[0], None]
    assert any("1 masked value" in warning for warning in result["warnings"])


def test_json_export_uses_null_and_warning_for_nonfinite_analysis_values(tmp_path, grant_session):
    grant_session.submit(_json_export_uses_null_and_warning_for_nonfinite_analysis_values, tmp_path).result(timeout=60)


def _json_export_uses_null_and_warning_for_nonfinite_analysis_values(tmp_path):
    io_state = actual_state()
    service = IOUtilityService(io_state)
    sample_count = 10_000
    spectrum = Powerspectrum(observed_window().to_lc(dt=1 / 512), norm="leahy")
    assert len(spectrum.freq) >= sample_count
    # Deliberately invalidate the selected measured spectral ordinates,
    # exercising aggregate missing-value reporting without invented photons.
    statistic = spectrum.power[:sample_count].copy()
    statistic[:] = np.nan
    io_state.add_analysis_result(
        "nonfinite result",
        {
            "frequency": spectrum.freq[:sample_count].copy(),
            "statistic": statistic,
        },
    )
    path = tmp_path / "nonfinite.json"

    result = service.export_object(
        "analysis_result",
        "nonfinite result",
        "json",
        str(path),
        grant(path, "write"),
    )

    assert result["success"], result
    payload = json.loads(path.read_text(encoding="utf-8"))
    assert len(payload["columns"]["statistic"]) == sample_count
    assert set(payload["columns"]["statistic"]) == {None}
    np.testing.assert_array_equal(payload["columns"]["frequency"], spectrum.freq[:sample_count])
    assert payload["column_units"]["frequency"] is None
    assert payload["column_units"]["statistic"] is None
    nonfinite_warnings = [
        warning for warning in result["warnings"] if "non-finite" in warning
    ]
    assert len(nonfinite_warnings) == 1
    assert "10,000" in nonfinite_warnings[0]
    json.dumps(result, allow_nan=False)
    json.dumps(payload, allow_nan=False)


@pytest.mark.parametrize("export_format", ["json", "ecsv", "fits"])
def test_nullable_numeric_analysis_columns_remain_exportable(tmp_path, export_format, grant_session):
    grant_session.submit(_nullable_numeric_analysis_columns_remain_exportable, tmp_path, export_format).result(timeout=60)


def _nullable_numeric_analysis_columns_remain_exportable(tmp_path, export_format):
    io_state = actual_state()
    service = IOUtilityService(io_state)
    measured = actual_lags(io_state)
    available = measured["time_lags"][1]
    io_state.add_analysis_result(
        "nullable lags",
        {
            "freq": measured["freq"][:2],
            "time_lags": [None, available],
            "time_lags_err": [None, None],
            "metadata": {
                "units": {
                    "freq": "Hz",
                    "time_lags": "s",
                    "time_lags_err": "s",
                }
            },
        },
    )
    listed = service.list_exportable_objects()
    entry = next(
        item for item in listed["data"]["objects"] if item["name"] == "nullable lags"
    )
    assert entry["exportable"] is True, entry
    path = tmp_path / f"nullable-lags.{export_format}"

    result = service.export_object(
        "analysis_result",
        "nullable lags",
        export_format,
        str(path),
        grant(path, "write"),
    )

    assert result["success"], result
    if export_format == "json":
        payload = json.loads(path.read_text(encoding="utf-8"))
        assert payload["columns"]["time_lags"] == [None, available]
        assert payload["columns"]["time_lags_err"] == [None, None]
        assert payload["column_units"]["time_lags"] == "s"
        assert not any("non-finite" in warning for warning in result["warnings"])
        json.dumps(payload, allow_nan=False)
    elif export_format == "ecsv":
        table = Table.read(path, format="ascii.ecsv")
        assert table["time_lags"].mask.tolist() == [True, False]
        assert table["time_lags"][1] == pytest.approx(available)
        assert str(table["time_lags"].unit) == "s"
    else:
        with fits.open(path, checksum=True) as hdul:
            assert np.isnan(hdul["DATA"].data["time_lags"][0])
            assert hdul["DATA"].data["time_lags"][1] == pytest.approx(available)
            assert hdul["DATA"].columns["time_lags"].unit == "s"


def test_saved_band_lags_export_nullable_values_and_parameter_metadata(tmp_path, grant_session):
    grant_session.submit(_saved_band_lags_export_nullable_values_and_parameter_metadata, tmp_path).result(timeout=60)


def _saved_band_lags_export_nullable_values_and_parameter_metadata(tmp_path):
    io_state = actual_state()
    service = IOUtilityService(io_state)
    _zero_coherence_pair(io_state)
    timing_result = TimingService(io_state).calculate_time_lags(
        "channel12",
        "hard",
        dt=4,
        segment_size=16.0,
        freq_range=(0.04, 0.1),
        output_name="band lags",
    )
    assert timing_result["success"], timing_result
    assert timing_result["data"]["metadata"]["non_column_fields"] == ["freq_range"]
    assert any(value is None for value in timing_result["data"]["time_lags_err"])

    listed = service.list_exportable_objects()
    entry = next(
        item for item in listed["data"]["objects"] if item["name"] == "band lags"
    )
    assert entry["exportable"] is True, entry
    path = tmp_path / "band-lags.json"
    exported = service.export_object(
        "analysis_result",
        "band lags",
        "json",
        str(path),
        grant(path, "write"),
    )

    assert exported["success"], exported
    payload = json.loads(path.read_text(encoding="utf-8"))
    assert "freq_range" not in payload["columns"]
    assert payload["metadata"]["freq_range"] == [0.04, 0.1]
    assert payload["metadata"]["provenance"]["operation"] == "timing_time_lags"
    assert payload["column_units"]["freq"] == "Hz"
    assert payload["column_units"]["time_lags_err"] == "s"
    json.dumps(payload, allow_nan=False)


def test_saved_nullable_coherence_result_is_exportable(tmp_path, grant_session):
    grant_session.submit(_saved_nullable_coherence_result_is_exportable, tmp_path).result(timeout=60)


def _saved_nullable_coherence_result_is_exportable(tmp_path):
    io_state = actual_state()
    service = IOUtilityService(io_state)
    _zero_coherence_pair(io_state)
    timing_result = TimingService(io_state).calculate_coherence(
        "channel12",
        "hard",
        dt=4,
        segment_size=16.0,
        output_name="nullable coherence",
    )
    assert timing_result["success"], timing_result
    assert all(value is None for value in timing_result["data"]["coherence"])

    listed = service.list_exportable_objects()
    entry = next(
        item
        for item in listed["data"]["objects"]
        if item["name"] == "nullable coherence"
    )
    assert entry["exportable"] is True, entry
    path = tmp_path / "nullable-coherence.json"
    exported = service.export_object(
        "analysis_result",
        "nullable coherence",
        "json",
        str(path),
        grant(path, "write"),
    )

    assert exported["success"], exported
    payload = json.loads(path.read_text(encoding="utf-8"))
    assert set(payload["columns"]["coherence"]) == {None}
    assert set(payload["columns"]["coherence_err"]) == {None}
    assert payload["column_units"]["freq"] == "Hz"
    assert payload["metadata"]["provenance"]["operation"] == "timing_coherence"
    json.dumps(payload, allow_nan=False)


def _zero_coherence_pair(state):
    """Actual PI 12 photons whose four-bin fundamental vanishes exactly."""
    soft = observed_window(((0, 16),), pi=(12, 13))
    hard = observed_window(((0, 16),), pi=(64, 256))
    counts = np.histogram(soft.time, np.arange(5) * 4)[0]
    np.testing.assert_array_equal(counts, [4, 2, 4, 2])
    assert np.fft.rfft(counts)[1] == 0
    state.add_event_data("channel12", soft)
    state.add_event_data("hard", hard)


@pytest.mark.parametrize("export_format", ["json", "ecsv", "fits"])
def test_explicitly_missing_event_gti_is_not_synthesized_during_export(tmp_path, export_format, grant_session):
    grant_session.submit(_explicitly_missing_event_gti_is_not_synthesized_during_export, tmp_path, export_format).result(timeout=60)


def _explicitly_missing_event_gti_is_not_synthesized_during_export(tmp_path, export_format):
    io_state = actual_state()
    service = IOUtilityService(io_state)
    no_gti = reference_events()
    no_gti._gti = None
    assert no_gti._gti is None
    io_state.add_event_data("no explicit gti", no_gti)
    path = tmp_path / f"no-gti.{export_format}"

    result = service.export_object(
        "event_list",
        "no explicit gti",
        export_format,
        str(path),
        grant(path, "write"),
    )

    assert result["success"], result
    assert any("no explicit GTI" in warning for warning in result["warnings"])
    assert io_state.get_event_data("no explicit gti")._gti is None
    if export_format == "json":
        payload = json.loads(path.read_text(encoding="utf-8"))
        assert "gti" not in payload["metadata"]
        assert payload["metadata"]["gti_status"] == "missing"
    elif export_format == "ecsv":
        table = Table.read(path, format="ascii.ecsv")
        assert "gti" not in table.meta
        assert table.meta["gti_status"] == "missing"
    else:
        with fits.open(path, checksum=True) as hdul:
            assert "GTI" not in hdul


@pytest.mark.parametrize(
    "values,error_text",
    [
        ([0.5], "integer channel"),
        ([-1], "non-negative"),
        ([float("nan")], "finite"),
        ([float("inf")], "finite"),
        ([], "at least 1"),
    ],
)
def test_convert_pi_rejects_invalid_arrays(values, error_text, grant_session):
    grant_session.submit(_convert_pi_rejects_invalid_arrays, values, error_text).result(timeout=60)


def _convert_pi_rejects_invalid_arrays(values, error_text):
    io_state = StateManager()
    service = IOUtilityService(io_state)
    rmf_path, bounds = actual_response()
    result = service.convert_pi_values(
        values, str(rmf_path), grant(rmf_path, "read")
    )
    assert result["success"] is False
    assert error_text in result["message"]


NICER_TUTORIAL = Path(
    "/Volumes/data/StingrayExplorer/mission-observations/nicer/1200120106-zenodo-v1/"
    "ni1200120106_0mpu7_cl_bary.evt"
)


def tutorial_rows(count):
    """Read only the required native rows of the independently verified tutorial FITS."""
    record = json.loads(NICER_TUTORIAL.with_name("provenance.json").read_text())
    assert record["decoded_sha256"] == "7d4f165bf6ba07339952ccfc8ef7cb25076a018ee83f51350a50648b437aed50"
    assert NICER_TUTORIAL.stat().st_size == record["decoded_bytes"] == 4364369280
    with fits.open(NICER_TUTORIAL, memmap=True) as hdus:
        event_hdu = hdus["EVENTS"]
        header = event_hdu.header
        assert header["CHECKSUM"] == "5hUIAhRI6hRIAhRI"
        assert header["OBS_ID"] == "1200120106" and header["NAXIS2"] == 111901188
        assert header["TIMEZERO"] == 0 and header["TIMEPIXR"] == 0
        assert hdus["GTI"].header["CHECKSUM"] == "GVcFGSZDGSbDGSZD"
        rows = event_hdu.data[:count]
        times = np.asarray(rows["TIME"], dtype=np.longdouble) + np.longdouble(header["TIMEDEL"]) / 2
        return EventList(
            time=times, pi=rows["PI"].copy(), detector_id=rows["DET_ID"].copy(),
            gti=np.column_stack([hdus["GTI"].data[field] for field in ("START", "STOP")]),
            mjdref=header["MJDREFI"] + header["MJDREFF"], dt=header["TIMEDEL"],
            mission=header["TELESCOP"], instr=header["INSTRUME"],
            timesys=header["TIMESYS"], timeref=header["TIMEREF"],
        )


@pytest.mark.parametrize("as_generator", [False, True])
def test_convert_pi_enforces_output_cap(as_generator, grant_session):
    if not NICER_TUTORIAL.is_file():
        pytest.skip("Optional verified NICER spectral timing tutorial observation unavailable")
    grant_session.submit(_convert_pi_enforces_output_cap, as_generator).result(timeout=60)


def _convert_pi_enforces_output_cap(as_generator):
    from services.io_utility_service import MAX_ARRAY_INPUT

    observed = tutorial_rows(MAX_ARRAY_INPUT + 2).pi.tolist()
    path, _ = actual_response()
    consumed = []

    def values():
        for value in observed:
            consumed.append(value)
            yield value

    # These are actual NICER PI values. The request must be refused before
    # any calibration; no cross-mission energy conversion is asserted here.
    result = IOUtilityService(StateManager()).convert_pi_values(
        values() if as_generator else observed, str(path), grant(path, "read")
    )
    assert result["success"] is False
    assert f"cap is {MAX_ARRAY_INPUT:,}" in result["message"]
    if as_generator:
        assert f"at least {MAX_ARRAY_INPUT + 1:,} values" in result["message"]
        assert consumed == observed[:MAX_ARRAY_INPUT + 1]


@pytest.mark.parametrize(
    "damage,error_text",
    [
        ("missing", "exactly one EBOUNDS"),
        ("duplicate", "duplicate value 0"),
        ("inverted", "E_MIN < E_MAX"),
    ],
)
def test_malformed_rmf_is_rejected(tmp_path, damage, error_text, grant_session):
    grant_session.submit(_malformed_rmf_is_rejected, tmp_path, damage, error_text).result(timeout=60)


def _malformed_rmf_is_rejected(tmp_path, damage, error_text):
    service = IOUtilityService(StateManager())
    path = tmp_path / "bad.rmf"
    def corrupt(channels, lower, upper):
        if damage == "duplicate":
            channels[1] = channels[0]
        elif damage == "inverted":
            lower[0] = upper[0]
        return channels, lower, upper
    measured_response_copy(path, rows=slice(0, 3), include_ebounds=damage != "missing", mutate=corrupt)
    result = service.inspect_rmf(str(path), grant(path, "read"))
    assert result["success"] is False
    assert error_text in result["message"]


def test_missing_rmf_units_are_inspectable_but_conversion_is_disabled(tmp_path, grant_session):
    grant_session.submit(_missing_rmf_units_are_inspectable_but_conversion_is_disabled, tmp_path).result(timeout=60)


def _missing_rmf_units_are_inspectable_but_conversion_is_disabled(tmp_path):
    service = IOUtilityService(StateManager())
    path = tmp_path / "unitless.rmf"
    measured_response_copy(path, rows=slice(0, 3), units=(None, None))
    token = grant(path, "read")
    inspected = service.inspect_rmf(str(path), token)
    assert inspected["success"]
    assert inspected["data"]["conversion_supported"] is False
    assert inspected["data"]["energy_unit"] is None
    converted = service.convert_pi_values([0], str(path), token)
    assert converted["success"] is False
    assert "units are missing" in converted["message"]


def test_energy_equivalent_rmf_units_are_normalized_to_kev(tmp_path, grant_session):
    grant_session.submit(_energy_equivalent_rmf_units_are_normalized_to_kev, tmp_path).result(timeout=60)


def _energy_equivalent_rmf_units_are_normalized_to_kev(tmp_path):
    service = IOUtilityService(StateManager())
    rmf_path, bounds = actual_response()
    path = tmp_path / "electron-volts.rmf"
    measured_response_copy(
        path, rows=slice(0, 3), units=("eV", "eV"),
        mutate=lambda channels, lo, hi: (channels, lo * 1000, hi * 1000),
    )
    token = grant(path, "read")

    inspected = service.inspect_rmf(str(path), token)
    assert inspected["success"], inspected
    assert inspected["data"]["energy_unit"] == "keV"
    _, lower, upper = bounds
    midpoint = (lower.astype(np.float64) + upper.astype(np.float64)) / 2
    assert inspected["data"]["energy_min"] == pytest.approx(lower[0])
    assert inspected["data"]["preview_rows"][0]["energy_midpoint"] == pytest.approx(
        midpoint[0]
    )

    converted = service.convert_pi_values([0, 2], str(path), token)
    assert converted["success"], converted
    assert converted["data"]["energy_unit"] == "keV"
    assert [row["energy"] for row in converted["data"]["rows"]] == pytest.approx(
        midpoint[[0, 2]]
    )


def test_mixed_energy_equivalent_bounds_are_independently_normalized(tmp_path, grant_session):
    grant_session.submit(_mixed_energy_equivalent_bounds_are_independently_normalized, tmp_path).result(timeout=60)


def _mixed_energy_equivalent_bounds_are_independently_normalized(tmp_path):
    service = IOUtilityService(StateManager())
    rmf_path, bounds = actual_response()
    path = tmp_path / "mixed-energy-units.rmf"
    measured_response_copy(
        path, rows=slice(0, 3), units=("eV", "keV"),
        mutate=lambda channels, lo, hi: (channels, lo * 1000, hi),
    )
    token = grant(path, "read")

    result = service.convert_pi_values([0, 2], str(path), token)

    assert result["success"], result
    assert [row["energy"] for row in result["data"]["rows"]] == pytest.approx(
        ((bounds[1].astype(float) + bounds[2]) / 2)[[0, 2]]
    )
    assert any("independently normalized" in warning for warning in result["warnings"])


def test_non_energy_rmf_units_are_rejected(tmp_path, grant_session):
    grant_session.submit(_non_energy_rmf_units_are_rejected, tmp_path).result(timeout=60)


def _non_energy_rmf_units_are_rejected(tmp_path):
    service = IOUtilityService(StateManager())
    path = tmp_path / "time-bounds.rmf"
    measured_response_copy(path, rows=slice(0, 3), units=("s", "s"))

    result = service.inspect_rmf(str(path), grant(path, "read"))

    assert result["success"] is False
    assert "not energy-equivalent" in result["message"]


def test_non_energy_unit_is_rejected_even_if_other_bound_unit_is_missing(tmp_path, grant_session):
    grant_session.submit(_non_energy_unit_is_rejected_even_if_other_bound_unit_is_missing, tmp_path).result(timeout=60)


def _non_energy_unit_is_rejected_even_if_other_bound_unit_is_missing(tmp_path):
    service = IOUtilityService(StateManager())
    path = tmp_path / "partially-unitless-time-bounds.rmf"
    measured_response_copy(path, rows=slice(0, 3), units=("s", None))

    result = service.inspect_rmf(str(path), grant(path, "read"))

    assert result["success"] is False
    assert "not energy-equivalent" in result["message"]


@pytest.mark.parametrize(
    "label", ["E_MIN", "E_MAX"],
)
def test_nonfinite_rmf_bounds_are_rejected(tmp_path, label, grant_session):
    grant_session.submit(_nonfinite_rmf_bounds, tmp_path, label).result(timeout=60)


def _nonfinite_rmf_bounds(tmp_path, label):
    service = IOUtilityService(StateManager())
    path = tmp_path / f"nonfinite-{label}.rmf"
    def corrupt(channels, lower, upper):
        if label == "E_MIN":
            lower[0] = np.nan
        else:
            upper[0] = np.inf
        return channels, lower, upper
    measured_response_copy(path, rows=slice(0, 3), mutate=corrupt)

    result = service.inspect_rmf(str(path), grant(path, "read"))

    assert result["success"] is False
    assert f"RMF {label}[0] must be finite" in result["message"]


def test_negative_rmf_photon_energy_bounds_are_rejected(tmp_path, grant_session):
    grant_session.submit(_negative_rmf_photon_energy_bounds_are_rejected, tmp_path).result(timeout=60)


def _negative_rmf_photon_energy_bounds_are_rejected(tmp_path):
    service = IOUtilityService(StateManager())
    path = tmp_path / "negative-energy.rmf"
    measured_response_copy(
        path, rows=slice(0, 1),
        mutate=lambda channels, low, high: (channels, -high, -low),
    )

    result = service.convert_pi_values([0], str(path), grant(path, "read"))

    assert result["success"] is False
    assert "non-negative photon energies" in result["message"]


def test_rmf_and_pi_channels_enforce_exact_json_integer_boundaries(tmp_path, grant_session):
    grant_session.submit(_rmf_and_pi_channels_enforce_exact_json_integer_boundaries, tmp_path).result(timeout=60)


def _rmf_and_pi_channels_enforce_exact_json_integer_boundaries(tmp_path):
    service = IOUtilityService(StateManager())
    rmf_path, bounds = actual_response()
    maximum_exact = 2**53 - 1
    safe_path = tmp_path / "maximum-exact-channel.rmf"
    measured_response_copy(
        safe_path, rows=slice(0, 1), channel_format="K",
        mutate=lambda _, low, high: (np.asarray([maximum_exact], dtype=np.int64), low, high),
    )
    safe = service.convert_pi_values(
        [maximum_exact], str(safe_path), grant(safe_path, "read")
    )
    assert safe["success"], safe
    assert safe["data"]["rows"][0]["pi"] == maximum_exact

    too_large_path = tmp_path / "inexact-json-channel.rmf"
    measured_response_copy(
        too_large_path, rows=slice(0, 1), channel_format="K",
        mutate=lambda _, low, high: (np.asarray([2**53], dtype=np.int64), low, high),
    )
    too_large_rmf = service.inspect_rmf(
        str(too_large_path), grant(too_large_path, "read")
    )
    assert too_large_rmf["success"] is False
    assert "exact JSON/JavaScript integer cap" in too_large_rmf["message"]

    with warnings.catch_warnings(record=True) as caught:
        too_large_pi = service.convert_pi_values(
            [2**53], str(rmf_path), grant(rmf_path, "read")
        )
    assert too_large_pi["success"] is False
    assert "exact JSON/JavaScript integer cap" in too_large_pi["message"]
    assert caught == []


def test_uint64_channel_cannot_alias_int64_max_without_warning(tmp_path, grant_session):
    grant_session.submit(_uint64_channel_cannot_alias_int64_max_without_warning, tmp_path).result(timeout=60)


def _uint64_channel_cannot_alias_int64_max_without_warning(tmp_path):
    service = IOUtilityService(StateManager())
    path = tmp_path / "uint64-channel.rmf"
    measured_response_copy(
        path, rows=slice(0, 1), channel_format="K", channel_bzero=2**63,
        mutate=lambda _, low, high: (np.asarray([2**63], dtype=np.uint64), low, high),
    )

    with warnings.catch_warnings(record=True) as caught:
        inspected = service.inspect_rmf(str(path), grant(path, "read"))
    assert inspected["success"] is False
    assert "exact JSON/JavaScript integer cap" in inspected["message"]
    assert caught == []

    # The old float64 path rounded both values to 2**63 and could falsely
    # report an exact match before an unsafe int64 cast.
    with warnings.catch_warnings(record=True) as caught:
        converted = service.convert_pi_values(
            [2**63 - 1], str(path), grant(path, "read")
        )
    assert converted["success"] is False
    assert "exact JSON/JavaScript integer cap" in converted["message"]
    assert caught == []


XRISM_OBSERVATION = Path(
    "/Volumes/data/StingrayExplorer/mission-observations/xrism/201114010-jaxa-rev3"
)
XRISM_RMF = XRISM_OBSERVATION / "xa201114010rsl_p0px1000.rmf"
XRISM_PI = XRISM_OBSERVATION / "xa201114010rsl_p0px1000_src.pi.gz"


def test_rmf_unique_pi_work_cap_precedes_public_stingray_call(grant_session):
    if not XRISM_RMF.is_file() or not XRISM_PI.is_file():
        pytest.skip("Optional verified XRISM Resolve 201114010 native response and spectrum unavailable")
    grant_session.submit(_rmf_unique_pi_work_cap).result(timeout=60)


def _rmf_unique_pi_work_cap():
    from hashlib import sha256
    import services.io_utility_service as module

    assert sha256(XRISM_RMF.read_bytes()).hexdigest() == "bd44fd475b8ca82da62a9d5b250d0bb54e58bf0752a9490dfa2da490e9a14e94"
    assert sha256(XRISM_PI.read_bytes()).hexdigest() == "00a1eb088aeaa85ffe7ff1841c9014da650f385889f7c58de4a9bad63d043915"
    with fits.open(XRISM_RMF, memmap=True) as hdus:
        assert all(hdu.verify_checksum() == hdu.verify_datasum() == 1 for hdu in hdus)
        table = hdus["EBOUNDS"]
        assert table.header["TELESCOP"] == "XRISM"
        assert table.header["INSTRUME"] == "RESOLVE"
        assert table.header["OBS_ID"] == "201114010"
        assert table.header["DETCHANS"] == 60000 and table.header["CHANTYPE"] == "PI"
        channels, lower, upper = [table.data[name].copy() for name in ("CHANNEL", "E_MIN", "E_MAX")]
    with fits.open(XRISM_PI) as hdus:
        assert all(hdu.verify_checksum() == hdu.verify_datasum() == 1 for hdu in hdus)
        measured = hdus["SPECTRUM"]
        assert measured.header["OBS_ID"] == "201114010"
        assert measured.header["TELESCOP"] == "XRISM" and measured.header["INSTRUME"] == "RESOLVE"
        assert measured.header["OBJECT"] == "COMA_OFFSET_N" and measured.header["CHANTYPE"] == "PI"
        np.testing.assert_array_equal(measured.data["CHANNEL"], channels)
        counts = measured.data["COUNTS"].copy()
    assert counts.sum() == 21991 and np.count_nonzero(counts) == 11992
    positive = channels[counts > 0]
    maximum = module.MAX_RMF_PI_WORK // len(channels)
    reference = positive[:maximum]
    over_limit = positive[:maximum + 1]
    measured_pi = np.repeat(over_limit, counts[over_limit])
    token = grant(XRISM_RMF, "read")
    upstream = []

    def observe(frame, event, result):
        if event == "call" and frame.f_code is pi_to_energy.__code__:
            upstream.append(True)

    previous = sys.getprofile()
    try:
        sys.setprofile(observe)
        result = IOUtilityService(StateManager()).convert_pi_values(
            measured_pi, str(XRISM_RMF), token
        )
    finally:
        sys.setprofile(previous)
    assert not result["success"], result
    assert f"{len(channels):,} RMF channels x {maximum + 1:,} unique PI values" in result["message"]
    assert f"work cap is {module.MAX_RMF_PI_WORK:,}" in result["message"]
    assert upstream == []

    # The adjacent accepted input retains its actual measured multiplicities
    # and is independently compared with the native mission EBOUNDS midpoint.
    accepted = np.repeat(reference, counts[reference])
    assert len(accepted) > len(reference)
    result = IOUtilityService(StateManager()).convert_pi_values(accepted, str(XRISM_RMF), token)
    assert result["success"], result
    rows = result["data"]["rows"]
    np.testing.assert_array_equal([row["pi"] for row in rows], accepted)
    expected = (lower[accepted].astype(float) + upper[accepted].astype(float)) / 2
    np.testing.assert_array_equal([row["energy"] for row in rows], expected)


def test_huge_finite_rmf_bounds_have_strict_json_safe_midpoints(tmp_path, grant_session):
    grant_session.submit(_huge_finite_rmf_bounds_have_strict_json_safe_midpoints, tmp_path).result(timeout=60)


def _huge_finite_rmf_bounds_have_strict_json_safe_midpoints(tmp_path):
    service = IOUtilityService(StateManager())
    rmf_path, bounds = actual_response()
    path = tmp_path / "huge-bounds.rmf"
    # Intentionally extreme energy re-encoding for numeric safety, not a
    # physically meaningful calibration. Keep the ratio of actual bounds.
    row = int(np.flatnonzero(bounds[2] > 10)[0])
    factor = 1.6e308 / float(bounds[2][row])
    expected = float(bounds[1][row]) * factor / 2 + float(bounds[2][row]) * factor / 2
    measured_response_copy(
        path, rows=slice(row, row + 1),
        mutate=lambda channels, low, high: (channels, low * factor, high * factor),
    )
    token = grant(path, "read")

    inspected = service.inspect_rmf(str(path), token)
    assert inspected["success"], inspected
    assert inspected["data"]["preview_rows"][0]["energy_midpoint"] == pytest.approx(
        expected
    )
    json.dumps(inspected, allow_nan=False)

    converted = service.convert_pi_values([int(bounds[0][row])], str(path), token)
    assert converted["success"], converted
    assert converted["data"]["rows"][0]["energy"] == pytest.approx(expected)
    assert any("overflow-safe" in warning for warning in converted["warnings"])
    json.dumps(converted, allow_nan=False)


def test_rmf_with_invalid_checksum_is_rejected(tmp_path, grant_session):
    grant_session.submit(_rmf_with_invalid_checksum_is_rejected, tmp_path).result(timeout=60)


def _rmf_with_invalid_checksum_is_rejected(tmp_path):
    io_state = StateManager()
    service = IOUtilityService(io_state)
    rmf_path, bounds = actual_response()
    path = tmp_path / "corrupt.rmf"
    from shutil import copyfile
    copyfile(rmf_path, path)
    with path.open("r+b") as stream:
        stream.seek(-1, os.SEEK_END)
        original = stream.read(1)
        stream.seek(-1, os.SEEK_END)
        stream.write(bytes([original[0] ^ 1]))

    result = service.inspect_rmf(str(path), grant(path, "read"))
    assert result["success"] is False
    assert "checksum or DATASUM" in result["message"]


def test_event_list_conversion_preview_and_save_are_immutable(grant_session):
    from tests.mission_nustar import observation_path

    observation_path()
    grant_session.submit(_event_list_conversion_preview_and_save_are_immutable).result(timeout=60)


def _event_list_conversion_preview_and_save_are_immutable():
    io_state = actual_nustar_state()
    service = IOUtilityService(io_state)
    rmf_path, bounds = actual_response()
    original = io_state.get_event_data("events")
    before = {
        "time": original.time.copy(),
        "pi": original.pi.copy(),
        "energy": original.energy.copy(),
        "gti": original.gti.copy(),
    }
    token = grant(rmf_path, "read")

    preview = service.convert_event_list("events", str(rmf_path), token)
    assert preview["success"], preview
    json.dumps(preview, allow_nan=False)
    assert preview["data"]["saved"] is False
    assert preview["data"]["source_dataset_id"] == io_state.get_event_identity("events")
    assert io_state.list_event_names() == ["events"]

    saved = service.convert_event_list(
        "events", str(rmf_path), token, save_as="events calibrated"
    )
    assert saved["success"], saved
    json.dumps(saved, allow_nan=False)
    assert saved["data"]["saved_dataset_id"] == io_state.get_event_identity("events calibrated")
    derived = io_state.get_event_data("events calibrated")
    np.testing.assert_array_equal(derived.pi, before["pi"])
    assert derived.pi.dtype == before["pi"].dtype
    np.testing.assert_allclose(
        derived.energy, pi_to_energy(before["pi"], str(rmf_path)),
        rtol=np.finfo(np.float32).eps / 2, atol=0,
    )
    channels, low, high = bounds
    positions = np.searchsorted(channels, before["pi"])
    np.testing.assert_array_equal(derived.energy, (low[positions].astype(float) + high[positions]) / 2)
    np.testing.assert_array_equal(derived.detector_id, original.detector_id)
    assert derived.rmf_conversion_provenance["calibrated"] is True
    assert derived.rmf_conversion_provenance["parameters"]["rmf_path"] == str(
        rmf_path.resolve()
    )
    lineage = derived.event_lineage
    assert lineage["operation"] == "rmf_pi_to_energy"
    assert [parent["name"] for parent in lineage["parents"]] == ["events"]
    assert lineage["parents"][0]["dataset_id"] == io_state.get_event_identity("events")
    assert "rmf_path" not in json.dumps(lineage)

    np.testing.assert_array_equal(original.time, before["time"])
    np.testing.assert_array_equal(original.pi, before["pi"])
    np.testing.assert_array_equal(original.energy, before["energy"])
    np.testing.assert_array_equal(original.gti, before["gti"])
    assert not hasattr(original, "rmf_conversion_provenance")


@pytest.mark.parametrize("export_format", ["json", "ecsv", "fits"])
def test_rmf_conversion_provenance_survives_safe_exports(tmp_path, export_format, grant_session):
    from tests.mission_nustar import observation_path

    observation_path()
    grant_session.submit(_rmf_conversion_provenance_survives_safe_exports, tmp_path, export_format).result(timeout=60)


def _rmf_conversion_provenance_survives_safe_exports(tmp_path, export_format):
    io_state = actual_nustar_state()
    service = IOUtilityService(io_state)
    rmf_path, bounds = actual_response()
    converted = service.convert_event_list(
        "events",
        str(rmf_path),
        grant(rmf_path, "read"),
        save_as="calibrated provenance",
    )
    assert converted["success"], converted
    path = tmp_path / f"calibrated-provenance.{export_format}"

    exported = service.export_object(
        "event_list",
        "calibrated provenance",
        export_format,
        str(path),
        grant(path, "write"),
    )

    assert exported["success"], exported
    if export_format == "json":
        payload = json.loads(path.read_text(encoding="utf-8"))
        provenance = payload["metadata"]["rmf_conversion_provenance"]
    elif export_format == "ecsv":
        provenance = Table.read(path, format="ascii.ecsv").meta[
            "rmf_conversion_provenance"
        ]
    else:
        with fits.open(path, checksum=True) as hdul:
            encoded = hdul["METADATA"].data["JSON"][0]
            if isinstance(encoded, bytes):
                encoded = encoded.decode("ascii")
            provenance = json.loads(encoded)["rmf_conversion_provenance"]
    assert provenance["operation"] == "rmf_event_list_pi_to_energy"
    assert provenance["calibrated"] is True
    derived = io_state.get_event_data("calibrated provenance")
    assert provenance == derived.rmf_conversion_provenance


def test_event_list_duplicate_derived_name_never_replaces_existing(grant_session):
    from tests.mission_nustar import observation_path

    observation_path()
    grant_session.submit(_event_list_duplicate_derived_name_never_replaces_existing).result(timeout=60)


def _event_list_duplicate_derived_name_never_replaces_existing():
    io_state = actual_nustar_state()
    service = IOUtilityService(io_state)
    rmf_path, bounds = actual_response()
    sentinel = io_state.get_event_data("events")
    result = service.convert_event_list(
        "events",
        str(rmf_path),
        grant(rmf_path, "read"),
        save_as="events",
    )
    assert result["success"] is False
    assert "already exists" in result["message"]
    assert io_state.get_event_data("events") is sentinel


def test_event_list_save_as_name_is_validated(grant_session):
    from tests.mission_nustar import observation_path

    observation_path()
    grant_session.submit(_event_list_save_as_name_is_validated).result(timeout=60)


def _event_list_save_as_name_is_validated():
    io_state = actual_nustar_state()
    service = IOUtilityService(io_state)
    rmf_path, bounds = actual_response()
    result = service.convert_event_list(
        "events",
        str(rmf_path),
        grant(rmf_path, "read"),
        save_as="../not-a-name",
    )
    assert result["success"] is False
    assert "Destination name" in result["message"]
    assert io_state.list_event_names() == ["events"]


def test_event_list_without_pi_is_rejected(grant_session):
    from tests.mission_nustar import observation_path

    observation_path()
    grant_session.submit(_event_list_without_pi_is_rejected).result(timeout=60)


def _event_list_without_pi_is_rejected():
    io_state = actual_nustar_state()
    service = IOUtilityService(io_state)
    rmf_path, bounds = actual_response()
    measured = io_state.get_event_data("events").apply_mask(slice(0, 17))
    measured.pi = None
    io_state.add_event_data("no-pi", measured)
    result = service.convert_event_list(
        "no-pi", str(rmf_path), grant(rmf_path, "read")
    )
    assert result["success"] is False
    assert "no PI channel" in result["message"]


def test_list_exportable_objects_has_honest_capability_matrix():
    result = IOUtilityService(actual_state()).list_exportable_objects()
    assert result["success"], result
    data = result["data"]
    hdf5_supported = data["capability_matrix"]["event_list"]["hdf5"]["supported"]
    expected_formats = ["csv", "ecsv", "json", "fits"]
    if hdf5_supported:
        expected_formats.append("hdf5")
    assert data["format_allowlist"] == expected_formats
    assert set(data["capability_matrix"]) == {
        "event_list",
        "lightcurve",
        "analysis_result",
        "spectrum",
    }
    assert all(item["exportable"] for item in data["objects"])
    assert all(
        set(item["formats"]) <= set(data["format_allowlist"])
        for item in data["objects"]
    )
    assert "pickle" in data["excluded_formats"]
    assert ("hdf5" in data["excluded_formats"]) is not hdf5_supported


@pytest.mark.parametrize("export_format", ["csv", "ecsv", "json", "fits"])
def test_event_list_export_is_exclusive_and_reopen_verified(tmp_path, export_format, grant_session):
    grant_session.submit(_event_list_export_is_exclusive_and_reopen_verified, tmp_path, export_format).result(timeout=60)


def _event_list_export_is_exclusive_and_reopen_verified(tmp_path, export_format):
    io_state = actual_state()
    service = IOUtilityService(io_state)
    measured = io_state.get_event_data("events")
    path = tmp_path / f"events.{export_format}"
    result = service.export_object(
        "event_list",
        "events",
        export_format,
        str(path),
        grant(path, "write"),
    )
    assert result["success"], result
    assert (
        result["data"]
        | {
            "path": str(path.resolve()),
            "format": export_format,
            "row_count": len(measured.time),
            "object_type": "event_list",
            "object_name": "events",
            "verified": True,
        }
        == result["data"]
    )
    assert result["data"]["bytes"] == path.stat().st_size > 0

    if export_format == "csv":
        assert len(Table.read(path, format="ascii.csv")) == len(measured.time)
        assert result["data"]["warnings"]
    elif export_format == "ecsv":
        table = Table.read(path, format="ascii.ecsv")
        for field in ("time", "pi", "energy", "detector_id"):
            np.testing.assert_array_equal(table[field], getattr(measured, field))
    elif export_format == "fits":
        with fits.open(path, checksum=True) as hdul:
            assert hdul[1].name == "EVENTS"
            assert len(hdul[1].data) == len(measured.time)
            np.testing.assert_array_equal(hdul["GTI"].data["START"], measured.gti[:, 0])
            np.testing.assert_array_equal(hdul["GTI"].data["STOP"], measured.gti[:, 1])
            assert hdul[1].header["HDUCLAS1"] == "GENERIC"
        # The installed generic Stingray reader can recover event columns only
        # when fmt='fits' is explicit.  GTI is preserved in our separate FITS
        # extension but is not consumed by that generic reader.
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", AstropyUserWarning)
            generic = EventList.read(str(path), fmt="fits")
        np.testing.assert_array_equal(generic.time, measured.time)
        np.testing.assert_array_equal(generic.pi, measured.pi)
        np.testing.assert_array_equal(generic.energy, measured.energy)
        assert generic.mjdref == pytest.approx(measured.mjdref)
        assert 'fmt="ogip"' not in inspect.getsource(service.export_object).lower()
    else:
        parsed = json.loads(path.read_text(encoding="utf-8"))
        assert parsed["schema"] == "stingray-explorer.tabular.v1"
        assert parsed["row_count"] == len(measured.time)
        assert set(parsed["column_units"]) == set(parsed["columns"])
        for field in ("time", "pi", "energy", "detector_id"):
            np.testing.assert_array_equal(parsed["columns"][field], getattr(measured, field))
        json.dumps(parsed, allow_nan=False)


@pytest.mark.parametrize(
    "object_type,object_name,export_format",
    [
        ("lightcurve", "curve", "ecsv"),
        ("analysis_result", "result", "json"),
    ],
)
def test_other_tabular_objects_export(tmp_path, object_type, object_name, export_format, grant_session):
    grant_session.submit(_other_tabular_objects_export, tmp_path, object_type, object_name, export_format).result(timeout=60)


def _other_tabular_objects_export(tmp_path, object_type, object_name, export_format):
    io_state = actual_state()
    service = IOUtilityService(io_state)
    path = tmp_path / f"output.{export_format}"
    result = service.export_object(
        object_type,
        object_name,
        export_format,
        str(path),
        grant(path, "write"),
    )
    assert result["success"], result
    assert result["data"]["verified"] is True


@pytest.mark.parametrize("export_format", ["json", "ecsv", "fits"])
def test_analysis_units_metadata_and_provenance_are_preserved(tmp_path, export_format, grant_session):
    grant_session.submit(_analysis_units_metadata_and_provenance_are_preserved, tmp_path, export_format).result(timeout=60)


def _analysis_units_metadata_and_provenance_are_preserved(tmp_path, export_format):
    io_state = actual_state()
    service = IOUtilityService(io_state)
    measured = actual_lags(io_state)
    path = tmp_path / f"timing-lags.{export_format}"

    result = service.export_object(
        "analysis_result",
        "timing lags",
        export_format,
        str(path),
        grant(path, "write"),
    )

    assert result["success"], result
    if export_format == "json":
        payload = json.loads(path.read_text(encoding="utf-8"))
        assert payload["column_units"]["freq"] == "Hz"
        assert payload["column_units"]["time_lags"] == "s"
        assert payload["metadata"]["metadata"] == measured["metadata"]
        assert payload["metadata"]["provenance"] == measured["provenance"]
        np.testing.assert_array_equal(payload["columns"]["time_lags"], measured["time_lags"])
    elif export_format == "ecsv":
        table = Table.read(path, format="ascii.ecsv")
        assert str(table["freq"].unit) == "Hz"
        assert str(table["time_lags"].unit) == "s"
        assert table.meta["metadata"] == measured["metadata"]
        assert table.meta["provenance"] == measured["provenance"]
        np.testing.assert_array_equal(table["time_lags"], measured["time_lags"])
    else:
        with fits.open(path, checksum=True) as hdul:
            assert hdul["DATA"].columns["freq"].unit == "Hz"
            assert hdul["DATA"].columns["time_lags"].unit == "s"
            encoded = hdul["METADATA"].data["JSON"][0]
            if isinstance(encoded, bytes):
                encoded = encoded.decode("ascii")
            metadata = json.loads(encoded)
            assert metadata["metadata"] == measured["metadata"]
            assert metadata["provenance"] == measured["provenance"]
            np.testing.assert_array_equal(hdul["DATA"].data["time_lags"], measured["time_lags"])


def test_analysis_quantity_columns_keep_their_units(tmp_path, grant_session):
    grant_session.submit(_analysis_quantity_columns_keep_their_units, tmp_path).result(timeout=60)


def _analysis_quantity_columns_keep_their_units(tmp_path):
    io_state = actual_state()
    service = IOUtilityService(io_state)
    measured = actual_lags(io_state)
    io_state.add_analysis_result(
        "quantity lags",
        {
            "frequency": np.asarray(measured["freq"]) * u.Hz,
            "lag": np.asarray(measured["time_lags"]) * u.s,
        },
    )
    path = tmp_path / "quantity-lags.json"

    result = service.export_object(
        "analysis_result",
        "quantity lags",
        "json",
        str(path),
        grant(path, "write"),
    )

    assert result["success"], result
    payload = json.loads(path.read_text(encoding="utf-8"))
    assert payload["column_units"] == {"frequency": "Hz", "lag": "s"}
    np.testing.assert_array_equal(payload["columns"]["lag"], measured["time_lags"])


def _catalog_rejects_before_copy(state, name, obj, error_text, *, path=None, object_type="analysis_result"):
    import copy
    import services.io_utility_service as io_module

    service = IOUtilityService(state)
    seen = []

    def observe(frame, event, result):
        if event != "call":
            return
        if frame.f_code is copy.deepcopy.__code__ and frame.f_locals.get("x") is obj:
            seen.append("snapshot")
        if frame.f_code is Table.copy.__code__ and frame.f_locals.get("self") is obj:
            seen.append("table copy")
        if frame.f_code is io_module._table_for_object.__code__:
            seen.append("table construction")

    previous = sys.getprofile()
    try:
        sys.setprofile(observe)
        listed = service.list_exportable_objects()
        assert listed["success"], listed
        entry = next(item for item in listed["data"]["objects"] if item["name"] == name)
        assert not entry["exportable"], entry
        assert error_text in entry["reason"], entry
        if path is not None:
            result = service.export_object(
                object_type, name, "json", str(path), grant(path, "write"),
            )
            assert not result["success"], result
            assert error_text.replace("export ", "operation ") in result["message"] or error_text in result["message"], result
            assert not path.exists()
    finally:
        sys.setprofile(previous)
    assert seen == []


def test_analysis_catalog_checks_row_cap_before_table_copy(grant_session):
    if not NICER_TUTORIAL.is_file():
        pytest.skip("Optional verified NICER spectral timing tutorial observation unavailable")
    grant_session.submit(_analysis_catalog_checks_row_cap).result(timeout=60)


def _analysis_catalog_checks_row_cap():
    from services.io_utility_service import MAX_EXPORT_ROWS

    observed = tutorial_rows(MAX_EXPORT_ROWS + 1)
    oversized = Table({"arrival_time": observed.time}, copy=False)
    assert len(oversized) == MAX_EXPORT_ROWS + 1
    state = StateManager()
    state.add_analysis_result("oversized table", oversized)
    _catalog_rejects_before_copy(state, "oversized table", oversized, f"export cap is {MAX_EXPORT_ROWS:,}")


def measured_header_view(cap):
    """Repeated references to the genuine FITS header, an intentional encoding-size boundary."""
    header, _ = measured_fits_hdus()
    text = np.array([header.header.tostring()])
    return np.broadcast_to(text, (cap // text.dtype.itemsize + 1,))


@pytest.mark.parametrize("kind", ["columns", "cells", "size"])
def test_analysis_catalog_checks_shape_and_size_caps_before_table_copy(kind, grant_session):
    grant_session.submit(_analysis_catalog_checks_shape_and_size_caps, kind).result(timeout=60)


def _analysis_catalog_checks_shape_and_size_caps(kind):
    from services.io_utility_service import MAX_EXPORT_COLUMNS, MAX_EXPORT_CELLS, MAX_EXPORT_ESTIMATED_BYTES
    from tests.mission_nicer import checked_observation

    _, channels, _, _ = checked_observation()
    if kind == "columns":
        # Deliberately redundant representations of actual measured channels.
        table = Table({f"PI_copy_{i}": channels[:2] for i in range(MAX_EXPORT_COLUMNS + 1)}, copy=False)
        error = f"column cap is {MAX_EXPORT_COLUMNS:,}"
    elif kind == "cells":
        count = MAX_EXPORT_CELLS // len(channels) + 1
        table = Table({f"PI_copy_{i}": channels for i in range(count)}, copy=False)
        assert len(table) * len(table.colnames) > MAX_EXPORT_CELLS
        assert np.shares_memory(table["PI_copy_0"], channels)
        error = f"cell cap is {MAX_EXPORT_CELLS:,}"
    else:
        headers = measured_header_view(MAX_EXPORT_ESTIMATED_BYTES)
        table = Table({"retained_header": headers}, copy=False)
        assert np.shares_memory(table["retained_header"], headers)
        error = "estimated-size cap"
    state = StateManager()
    state.add_analysis_result("capped table", table)
    _catalog_rejects_before_copy(state, "capped table", table, error)


def test_analysis_size_cap_counts_shared_metadata_each_time(grant_session):
    grant_session.submit(_analysis_size_cap_counts_shared_metadata).result(timeout=60)


def _analysis_size_cap_counts_shared_metadata():
    from services.io_utility_service import MAX_EXPORT_ESTIMATED_BYTES

    observed = observed_window()
    shared = measured_header_view(MAX_EXPORT_ESTIMATED_BYTES // 2)
    assert shared.nbytes < MAX_EXPORT_ESTIMATED_BYTES < shared.nbytes * 2
    product = {"PI": observed.pi, "metadata": {"first_header": shared, "second_header": shared}}
    state = StateManager()
    state.add_analysis_result("shared metadata", product)
    _catalog_rejects_before_copy(state, "shared metadata", product, "estimated-size cap")


def test_analysis_catalog_rejects_cyclic_metadata(grant_session):
    grant_session.submit(_analysis_catalog_rejects_cyclic_metadata).result(timeout=60)


def _analysis_catalog_rejects_cyclic_metadata():
    observed = observed_window()
    metadata = {}
    metadata["self"] = metadata
    product = {"PI": observed.pi, "metadata": metadata}
    state = StateManager()
    state.add_analysis_result("cyclic metadata", product)
    _catalog_rejects_before_copy(state, "cyclic metadata", product, "cycle")


def test_nested_analysis_metadata_size_cap_precedes_deepcopy(tmp_path, grant_session):
    grant_session.submit(_nested_analysis_metadata_size_cap, tmp_path).result(timeout=60)


def _nested_analysis_metadata_size_cap(tmp_path):
    import copy
    from services.io_utility_service import MAX_EXPORT_ESTIMATED_BYTES

    product = {
        "PI": observed_window().pi,
        "metadata": {"header": measured_header_view(MAX_EXPORT_ESTIMATED_BYTES)},
    }
    state = StateManager()
    state.add_analysis_result("large metadata", product)
    seen = []

    def observe(frame, event, result):
        if event == "call" and frame.f_code is copy.deepcopy.__code__ and frame.f_locals.get("x") is product:
            seen.append("snapshot")

    path = tmp_path / "large-metadata.json"
    previous = sys.getprofile()
    try:
        sys.setprofile(observe)
        result = IOUtilityService(state).export_object(
            "analysis_result", "large metadata", "json", str(path), grant(path, "write")
        )
    finally:
        sys.setprofile(previous)
    assert not result["success"], result
    assert "operation size cap" in result["message"]
    assert seen == [] and not path.exists()


def test_analysis_row_cap_runs_before_sequence_array_conversion_or_deepcopy(tmp_path, grant_session):
    if not NICER_TUTORIAL.is_file():
        pytest.skip("Optional verified NICER spectral timing tutorial observation unavailable")
    grant_session.submit(_analysis_row_cap_precedes_conversion, tmp_path).result(timeout=60)


def _analysis_row_cap_precedes_conversion(tmp_path):
    import copy
    import services.io_utility_service as io_module

    observed = tutorial_rows(io_module.MAX_EXPORT_ROWS + 1)
    oversized = observed.pi.tolist()
    product = {"PI": oversized}
    state = StateManager()
    state.add_analysis_result("oversized sequence", product)
    seen = []

    def observe(frame, event, result):
        if event == "call" and frame.f_code is copy.deepcopy.__code__ and frame.f_locals.get("x") is product:
            seen.append("snapshot")
        if event == "call" and frame.f_code is io_module._analysis_column_array.__code__:
            if frame.f_locals.get("value") is oversized:
                seen.append("array conversion")

    path = tmp_path / "oversized-sequence.json"
    previous = sys.getprofile()
    try:
        sys.setprofile(observe)
        result = IOUtilityService(state).export_object(
            "analysis_result", "oversized sequence", "json", str(path), grant(path, "write")
        )
    finally:
        sys.setprofile(previous)
    assert not result["success"], result
    assert f"operation cap is {io_module.MAX_EXPORT_ROWS:,}" in result["message"]
    assert seen == [] and not path.exists()


@pytest.mark.parametrize("object_type", ["event_list", "lightcurve"])
def test_loaded_object_cell_cap_precedes_deepcopy_and_catalog_table_build(tmp_path, object_type, grant_session):
    grant_session.submit(_loaded_object_cell_cap, tmp_path, object_type).result(timeout=60)


def _loaded_object_cell_cap(tmp_path, object_type):
    from services.io_utility_service import MAX_EXPORT_CELLS
    from tests.mission_nicer import reference_events as nicer_events

    state = StateManager()
    if object_type == "event_list":
        obj = nicer_events()
        aligned = obj.pi
        state.add_event_data("wide object", obj)
    else:
        events = observed_window()
        obj = events.to_lc(dt=1 / 2048)
        aligned = obj.counts
        np.testing.assert_array_equal(aligned, np.histogram(events.time, np.arange(len(aligned) + 1) / 2048)[0])
        state.add_lightcurve_data("wide object", obj)
    for index in range(MAX_EXPORT_CELLS // len(aligned) + 1):
        setattr(obj, f"measured_copy_{index}", aligned)
    _catalog_rejects_before_copy(
        state, "wide object", obj, f"cell cap is {MAX_EXPORT_CELLS:,}",
        path=tmp_path / f"{object_type}.json", object_type=object_type,
    )


def test_loaded_object_column_cap_precedes_deepcopy(tmp_path, grant_session):
    grant_session.submit(_loaded_object_column_cap, tmp_path).result(timeout=60)


def _loaded_object_column_cap(tmp_path):
    from services.io_utility_service import MAX_EXPORT_COLUMNS

    events = observed_window()
    for index in range(MAX_EXPORT_COLUMNS + 1):
        setattr(events, f"measured_copy_{index}", events.pi)
    state = StateManager()
    state.add_event_data("many columns", events)
    _catalog_rejects_before_copy(
        state, "many columns", events, f"column cap is {MAX_EXPORT_COLUMNS:,}",
        path=tmp_path / "many-columns.json", object_type="event_list",
    )


def test_loaded_time_row_cap_precedes_array_materialization(grant_session):
    if not NICER_TUTORIAL.is_file():
        pytest.skip("Optional verified NICER spectral timing tutorial observation unavailable")
    grant_session.submit(_loaded_time_row_cap_precedes_array_materialization).result(timeout=60)


def _loaded_time_row_cap_precedes_array_materialization():
    import services.io_utility_service as module

    events = tutorial_rows(module.MAX_EXPORT_ROWS + 1)
    events._time = events.time.tolist()
    state = StateManager()
    state.add_event_data("list-backed time", events)
    conversions = []

    def observe(frame, event, result):
        if event == "c_call" and result is np.asarray and frame.f_code is module._object_row_count.__code__:
            if frame.f_locals.get("values") is events._time:
                conversions.append(True)

    previous = sys.getprofile()
    try:
        sys.setprofile(observe)
        result = IOUtilityService(state).list_exportable_objects()
    finally:
        sys.setprofile(previous)
    entry = next(item for item in result["data"]["objects"] if item["name"] == "list-backed time")
    assert not entry["exportable"] and f"operation cap is {module.MAX_EXPORT_ROWS:,}" in entry["reason"]
    assert conversions == []


def test_export_refuses_existing_destination_without_changing_it(tmp_path, grant_session):
    grant_session.submit(_export_refuses_existing_destination, tmp_path).result(timeout=60)


def _export_refuses_existing_destination(tmp_path):
    service = IOUtilityService(actual_state())
    path = tmp_path / "existing.json"
    sentinel = b"user-owned sentinel"
    path.write_bytes(sentinel)
    result = service.export_object(
        "event_list", "events", "json", str(path), grant(path, "write"),
    )
    assert not result["success"]
    assert "already exists" in result["message"]
    assert path.read_bytes() == sentinel


def test_export_requires_exact_extension_and_exact_write_grant(tmp_path, grant_session):
    grant_session.submit(_export_requires_exact_extension, tmp_path).result(timeout=60)


def _export_requires_exact_extension(tmp_path):
    service = IOUtilityService(actual_state())
    wrong_extension = tmp_path / "events.txt"
    extension_result = service.export_object(
        "event_list", "events", "json", str(wrong_extension), grant(wrong_extension, "write"),
    )
    assert not extension_result["success"]
    assert "exact '.json'" in extension_result["message"]
    assert not wrong_extension.exists()

    path = tmp_path / "events.json"
    other = tmp_path / "other.json"
    grant_result = service.export_object(
        "event_list", "events", "json", str(path), grant(other, "write"),
    )
    assert not grant_result["success"]
    assert not path.exists()

    unsupported = tmp_path / "events.pickle"
    unsupported_result = service.export_object(
        "event_list", "events", "pickle", str(unsupported), grant(unsupported, "write"),
    )
    assert not unsupported_result["success"]
    assert "format must be one of" in unsupported_result["message"]
    assert not unsupported.exists()


def test_export_row_cap(tmp_path, grant_session):
    if not NICER_TUTORIAL.is_file():
        pytest.skip("Optional verified NICER spectral timing tutorial observation unavailable")
    grant_session.submit(_export_row_cap, tmp_path).result(timeout=60)


def _export_row_cap(tmp_path):
    from services.io_utility_service import MAX_EXPORT_ROWS

    state = StateManager()
    state.add_event_data("events", tutorial_rows(MAX_EXPORT_ROWS + 1))
    path = tmp_path / "capped.json"
    result = IOUtilityService(state).export_object(
        "event_list", "events", "json", str(path), grant(path, "write"),
    )
    assert not result["success"]
    assert f"operation cap is {MAX_EXPORT_ROWS:,}" in result["message"]
    assert not path.exists() and not list(tmp_path.glob(".stingray-export-*"))


@pytest.mark.skipif(os.name != "posix", reason="Native POSIX file-size limit")
def test_export_writer_failure_cleanup(tmp_path, grant_session):
    grant_session.submit(_export_writer_failure_cleanup, tmp_path).result(timeout=60)


def _export_writer_failure_cleanup(tmp_path):
    import resource
    import signal

    service = IOUtilityService(actual_state())
    path = tmp_path / "failed.csv"
    token = grant(path, "write")
    original_size = resource.getrlimit(resource.RLIMIT_FSIZE)
    original_signal = signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
    try:
        # The real system rejects an actual CSV write after it reaches 128
        # bytes. Scope the native limit to this disposable backend process.
        resource.setrlimit(resource.RLIMIT_FSIZE, (128, original_size[1]))
        result = service.export_object("event_list", "events", "csv", str(path), token)
    finally:
        resource.setrlimit(resource.RLIMIT_FSIZE, original_size)
        signal.signal(signal.SIGXFSZ, original_signal)
    assert not result["success"], result
    assert "File too large" in result["message"], result
    assert not path.exists() and not list(tmp_path.glob(".stingray-export-*"))


def _posix_export_at_boundary(state, path, boundary, action):
    """Observe the real publication call and perform the actual private-path operation."""
    token = grant(path, "write")
    triggered = []

    def observe(frame, event, result):
        if event == "call" and frame.f_code is boundary and not triggered:
            triggered.append(True)
            action(frame)

    previous = sys.getprofile()
    try:
        sys.setprofile(observe)
        result = IOUtilityService(state).export_object(
            "event_list", "events", "json", str(path), token,
        )
    finally:
        sys.setprofile(previous)
    assert triggered == [True]
    return result


@pytest.mark.skipif(
    os.name != "posix",
    reason="POSIX descriptor race; NTFS races are tested in test_windows_secure_publication",
)
def test_export_detects_destination_replacement_and_does_not_delete_replacement(tmp_path, grant_session):
    grant_session.submit(_export_detects_destination_replacement, tmp_path).result(timeout=60)


def _export_detects_destination_replacement(tmp_path):
    from services.secure_publication import PosixSecurePublication

    destination = tmp_path / "events.json"
    attacker_file = tmp_path / "replacement.json"
    replacement_bytes = b'{"user":"replacement"}'
    attacker_file.write_bytes(replacement_bytes)

    result = _posix_export_at_boundary(
        actual_state(), destination, PosixSecurePublication.publish.__code__,
        lambda frame: os.replace(attacker_file, destination),
    )
    assert not result["success"]
    assert "already exists" in result["message"]
    assert destination.read_bytes() == replacement_bytes
    assert not list(tmp_path.glob(".stingray-export-*"))


@pytest.mark.skipif(
    os.name != "posix",
    reason="POSIX descriptor race; NTFS races are tested in test_windows_secure_publication",
)
def test_export_parent_swap_cannot_redirect_staging_or_cleanup(tmp_path, grant_session):
    grant_session.submit(_export_parent_swap_cannot_redirect_staging_or_cleanup, tmp_path).result(timeout=60)


def _export_parent_swap_cannot_redirect_staging_or_cleanup(tmp_path):
    from services.secure_publication import PosixSecurePublication

    selected_parent = tmp_path / "selected-parent"
    selected_parent.mkdir()
    moved_parent = tmp_path / "moved-parent"
    destination = selected_parent / "events.json"

    def swap(frame):
        selected_parent.rename(moved_parent)
        selected_parent.mkdir()
        (selected_parent / "sentinel").write_bytes(b"replacement directory")

    result = _posix_export_at_boundary(
        actual_state(), destination, PosixSecurePublication.reserve_staging.__code__, swap,
    )
    assert not result["success"]
    assert (selected_parent / "sentinel").read_bytes() == b"replacement directory"
    assert not destination.exists()
    assert not (moved_parent / destination.name).exists()
    assert not list(moved_parent.glob(".stingray-export-*"))


@pytest.mark.skipif(
    os.name != "posix",
    reason="POSIX descriptor race; NTFS races are tested in test_windows_secure_publication",
)
def test_export_cleanup_uses_pinned_directories_after_parent_swap(tmp_path, grant_session):
    grant_session.submit(_export_cleanup_uses_pinned_directories, tmp_path).result(timeout=60)


def _export_cleanup_uses_pinned_directories(tmp_path):
    from services.secure_publication import _unlink_owned_entry

    selected_parent = tmp_path / "selected-parent"
    selected_parent.mkdir()
    moved_parent = tmp_path / "moved-parent"
    destination = selected_parent / "events.json"
    replacement_bytes = b"replacement staging artifact"
    replacement = []

    def swap(frame):
        selected_parent.rename(moved_parent)
        selected_parent.mkdir()
        staging_name = next(moved_parent.glob(".stingray-export-*")).name
        replacement_staging = selected_parent / staging_name
        replacement_staging.mkdir()
        artifact = replacement_staging / frame.f_locals["name"]
        artifact.write_bytes(replacement_bytes)
        replacement.append(artifact)

    result = _posix_export_at_boundary(actual_state(), destination, _unlink_owned_entry.__code__, swap)
    assert result["success"], result
    assert len(replacement) == 1 and replacement[0].read_bytes() == replacement_bytes
    assert (moved_parent / destination.name).is_file()
    assert not destination.exists()
    assert not list(moved_parent.glob(".stingray-export-*"))


@pytest.mark.skipif(
    os.name != "posix",
    reason="POSIX descriptor race; NTFS races are tested in test_windows_secure_publication",
)
def test_export_cleanup_retains_replacement_staging_directory(tmp_path, grant_session):
    grant_session.submit(_export_cleanup_retains_replacement_staging_directory, tmp_path).result(timeout=60)


def _export_cleanup_retains_replacement_staging_directory(tmp_path):
    from services.secure_publication import _rmdir_owned_entry

    destination = tmp_path / "events.json"
    replacement = []

    def swap(frame):
        directory = tmp_path / frame.f_locals["name"]
        original = directory.with_name(directory.name + ".original")
        directory.rename(original)
        directory.mkdir()
        replacement.extend((directory, original))

    result = _posix_export_at_boundary(actual_state(), destination, _rmdir_owned_entry.__code__, swap)
    assert result["success"], result
    assert len(replacement) == 2 and all(path.is_dir() for path in replacement)
    assert any("identity changed" in warning for warning in result["warnings"])


@pytest.mark.parametrize("role", ["write", "read"])
@pytest.mark.skipif(os.name != "posix", reason="Native POSIX descriptor lifecycle")
def test_export_closes_raw_descriptors_on_stream_setup_failure(tmp_path, role, grant_session):
    grant_session.submit(_export_closes_raw_descriptors, tmp_path, role).result(timeout=60)


def _export_closes_raw_descriptors(tmp_path, role):
    from services.secure_publication import open_secure_publication, _descriptor_stream

    observed = observed_window()
    path = tmp_path / "events.csv"
    captured = []

    def observe(frame, event, result):
        if event == "call" and frame.f_code is _descriptor_stream.__wrapped__.__code__:
            captured.append(frame.f_locals["descriptor"])

    with open_secure_publication(str(path), grant(path, "write")) as publication:
        publication.reserve_staging(".csv")
        if role == "read":
            with publication.open_writer("w", encoding="utf-8") as stream:
                Table({"time": observed.time, "PI": observed.pi}).write(stream, format="ascii.csv")
        open_stream = publication.open_writer if role == "write" else publication.open_reader
        previous = sys.getprofile()
        try:
            sys.setprofile(observe)
            # Actual stream construction rejects the unsupported codec after
            # acquiring an owned descriptor and constructing the raw stream.
            with pytest.raises(LookupError, match="unknown encoding"):
                with open_stream("w" if role == "write" else "r", encoding="invalid-publication-encoding"):
                    pytest.fail("Unknown encoding unexpectedly constructed a stream")
        finally:
            sys.setprofile(previous)
        assert len(captured) == 1
        with pytest.raises(OSError):
            os.fstat(captured[0])
    assert not path.exists()
    assert not list(tmp_path.glob(".stingray-export-*"))


@pytest.mark.parametrize("role", ["write", "read"])
@pytest.mark.skipif(os.name != "posix", reason="Native POSIX descriptor lifecycle")
def test_export_invalidated_descriptor_fails_closed(tmp_path, role, grant_session):
    grant_session.submit(_export_invalidated_descriptor_fails_closed, tmp_path, role).result(timeout=60)


def _export_invalidated_descriptor_fails_closed(tmp_path, role):
    from services.secure_publication import PosixSecurePublication

    service = IOUtilityService(actual_state())
    path = tmp_path / "events.json"
    lines = []
    code = (
        PosixSecurePublication.reserve_staging.__code__ if role == "write"
        else PosixSecurePublication.open_reader.__wrapped__.__code__
    )
    descriptor_name = "descriptor" if role == "write" else "read_descriptor"

    def trace(frame, event, argument):
        if frame.f_code is not code:
            return None
        if event == "line" and descriptor_name in frame.f_locals and not lines:
            # Close the private native descriptor after its real open and
            # before its real fstat. No call is replaced, and no scientific
            # inputs or published destinations can be affected.
            descriptor = frame.f_locals[descriptor_name]
            os.close(descriptor)
            lines.append(descriptor)
        return trace

    token = grant(path, "write")
    previous = sys.gettrace()
    try:
        sys.settrace(trace)
        result = service.export_object("event_list", "events", "json", str(path), token)
    finally:
        sys.settrace(previous)
    assert len(lines) == 1 and not result["success"], result
    assert "Bad file descriptor" in result["message"], result
    assert not path.exists()
    entries = list(tmp_path.glob(".stingray-export-*"))
    if role == "write":
        # The artifact identity was never authenticated, so fail closed and
        # retain the private file for inspection instead of deleting blindly.
        assert len(entries) == 1
    else:
        assert not entries


def test_success_payloads_are_strict_json_serializable(grant_session):
    grant_session.submit(_success_payloads_are_strict_json_serializable).result(timeout=60)


def _success_payloads_are_strict_json_serializable():
    service = IOUtilityService(actual_state())
    path, (channels, _, _) = actual_response()
    results = [
        service.inspect_rmf(str(path), grant(path, "read")),
        service.convert_pi_values(channels[[0, -1]].tolist(), str(path), grant(path, "read")),
        service.list_exportable_objects(),
    ]
    for result in results:
        assert result["success"], result
        json.dumps(result, allow_nan=False)


def test_request_models_forbid_extras_and_nonfinite_values():
    with pytest.raises(ValidationError):
        GrantedInputRequest(file_path="/x", file_grant="token", surprise=True)
    with pytest.raises(ValidationError):
        ConvertPiRequest(rmf_path="/x", rmf_grant="token", pi_values=[float("nan")])


def test_request_models_accept_existing_source_names_from_ingestion():
    long_source_name = "loaded-" + "x" * 300

    conversion = ConvertEventListRequest(
        rmf_path="/selected.rmf",
        rmf_grant="token",
        event_list_name=long_source_name,
    )
    export = ExportObjectRequest(
        object_type="event_list",
        object_name=long_source_name,
        format="json",
        destination_path="/selected.json",
        destination_grant="token",
    )

    assert conversion.event_list_name == long_source_name
    assert export.object_name == long_source_name


def test_all_routes_are_registered_and_offload_to_threads():
    paths = {route.path for route in io_utility_routes.router.routes}
    assert paths == {
        "/inspect-file",
        "/inspect-rmf",
        "/convert-pi",
        "/convert-event-list",
        "/exportable-objects",
        "/export",
        "/inspect-table",
        "/import-table",
        "/export-table-adapter",
    }
    for route in io_utility_routes.router.routes:
        assert "asyncio.to_thread" in inspect.getsource(route.endpoint), route.path


def test_io_route_remains_responsive_while_service_runs(grant_session):
    grant_session.submit(run_async, _io_route_remains_responsive).result(timeout=60)


async def _io_route_remains_responsive():
    import threading

    app = FastAPI()
    app.state.state_manager = actual_state()
    app.state.performance_monitor = None
    app.include_router(io_utility_routes.router, prefix="/api/utilities/io")
    path, _ = actual_response()
    data = {"rmf_path": str(path), "rmf_grant": grant(path, "read")}
    entered = threading.Event()
    release = threading.Event()
    def observe(frame, event, result):
        if event == "call" and frame.f_code is IOUtilityService.inspect_rmf.__code__:
            entered.set()
            assert release.wait(5), "real I/O worker remained blocked"

    previous = threading.getprofile()
    threading.setprofile(observe)
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            work = asyncio.create_task(client.post("/api/utilities/io/inspect-rmf", json=data))
            try:
                for _ in range(100):
                    if entered.is_set():
                        break
                    await asyncio.sleep(.01)
                assert entered.is_set() and not work.done()
                response = await asyncio.wait_for(client.get("/api/utilities/io/exportable-objects"), timeout=2)
                assert response.status_code == 200 and response.json()["success"]
                assert not work.done()
            finally:
                release.set()
            inspection = await work
    finally:
        threading.setprofile(previous)
    assert inspection.status_code == 200 and inspection.json()["success"]
    assert inspection.json()["data"]["channel_count"] == 4096


def test_convert_pi_route_end_to_end(grant_session):
    grant_session.submit(run_async, _convert_pi_route_end_to_end).result(timeout=60)


async def _convert_pi_route_end_to_end():
    app = FastAPI()
    app.state.state_manager = StateManager()
    app.state.performance_monitor = None
    app.include_router(io_utility_routes.router, prefix="/api/utilities/io")
    path, (channels, lower, upper) = actual_response()
    selected = np.array([3, 781, 4095])
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            "/api/utilities/io/convert-pi",
            json={
                "pi_values": channels[selected].tolist(),
                "rmf_path": str(path),
                "rmf_grant": grant(path, "read"),
            },
        )
    assert response.status_code == 200
    body = response.json()
    assert body["success"], body
    rows = body["data"]["rows"]
    assert [row["pi"] for row in rows] == channels[selected].tolist()
    np.testing.assert_array_equal(
        [row["energy"] for row in rows],
        (lower[selected].astype(float) + upper[selected].astype(float)) / 2,
    )


@pytest.mark.parametrize("export_format", ["json", "ecsv", "fits", "hdf5"])
def test_saved_result_with_selection_exports_lineage_as_metadata(
    tmp_path, export_format, grant_session
):
    grant_session.submit(_saved_result_with_selection_exports_lineage, tmp_path, export_format).result(timeout=60)


def _saved_result_with_selection_exports_lineage(tmp_path, export_format):
    from models.event_selection import EventSelection

    io_state = StateManager()
    from tests.mission_nicer import reference_events as nicer_events

    measured = nicer_events()
    start, stop = measured.gti[np.argmax(np.diff(measured.gti, axis=1))]
    stop = start + 1024
    observed = measured.apply_mask((measured.time >= start) & (measured.time < stop))
    observed.gti = np.array([[start, stop]])
    io_state.add_event_data("banded", observed)
    service = IOUtilityService(io_state)
    timing_result = TimingService(io_state).calculate_coherence(
        "banded",
        "banded",
        dt=0.125,
        segment_size=8.0,
        output_name="band coherence",
        selection_1=EventSelection(energy_range=[0.5, 3.0]),
        selection_2=EventSelection(energy_range=[3.0, 10.0]),
    )
    assert timing_result["success"], timing_result

    entry = next(
        item
        for item in service.list_exportable_objects()["data"]["objects"]
        if item["name"] == "band coherence"
    )
    assert entry["exportable"] is True, entry
    suffix = {"json": "json", "ecsv": "ecsv", "fits": "fits", "hdf5": "hdf5"}
    path = tmp_path / f"band-coherence.{suffix[export_format]}"
    exported = service.export_object(
        "analysis_result",
        "band coherence",
        export_format,
        str(path),
        grant(path, "write"),
    )
    assert exported["success"], exported
    if export_format == "json":
        payload = json.loads(path.read_text(encoding="utf-8"))
        assert "selections" not in payload["columns"]
        ranges = [item["energy_range_kev"] for item in payload["metadata"]["selections"]]
        assert ranges == [[0.5, 3.0], [3.0, 10.0]]


def test_event_export_rejects_reuse_of_selected_name(tmp_path, grant_session):
    grant_session.submit(_event_export_rejects_reuse_of_selected_name, tmp_path).result(timeout=60)


def _event_export_rejects_reuse_of_selected_name(tmp_path):
    io_state = actual_state()
    service = IOUtilityService(io_state)
    original_id = io_state.get_event_identity("events")
    io_state.remove_event_data("events")
    replacement = observed_window(((18, 21),))
    io_state.add_event_data("events", replacement)
    path = tmp_path / "snapshot.ecsv"

    def export(identity):
        return service.export_object(
            "event_list", "events", "ecsv", str(path), grant(path, "write"),
            expected_result_id=identity,
        )

    stale = export(original_id)
    assert not stale["success"], "Export wrote replacement photons under a stale selection"
    assert "replaced" in stale["message"]
    assert not path.exists()
    assert not list(tmp_path.iterdir())

    catalog = service.list_exportable_objects()["data"]["objects"]
    entry = next(item for item in catalog if item["object_type"] == "event_list")
    assert entry["result_id"] == io_state.get_event_identity("events") != original_id
    receipt = export(entry["result_id"])
    assert receipt["success"], receipt
    data = receipt["data"]
    assert data["result_id"] == entry["result_id"]
    assert data["backend_session_id"] == entry["backend_session_id"]
    assert data["provenance"]["input_source"]["result_id"] == entry["result_id"]
    np.testing.assert_array_equal(Table.read(path)["time"], replacement.time)


@pytest.mark.parametrize("destination", [None, "calibrated"])
def test_rmf_replacement_after_calibration_rejects_preview_and_save(destination, grant_session):
    from tests.mission_nustar import observation_path

    observation_path()
    grant_session.submit(_rmf_replacement_after_calibration_rejects_preview_and_save, destination).result(timeout=60)


def _rmf_replacement_after_calibration_rejects_preview_and_save(destination):
    io_state = actual_nustar_state()
    service = IOUtilityService(io_state)
    rmf_path, bounds = actual_response()
    import sys
    from services.io_utility_service import _calibrate_pi

    parent = io_state.get_event_identity("events")

    def replace_parent(frame, event, result):
        if event == "return" and frame.f_code is _calibrate_pi.__code__ and result is not None:
            io_state.add_event_data("events", observed_window(((2, 4),)))

    previous = sys.getprofile()
    try:
        sys.setprofile(replace_parent)
        response = service.convert_event_list(
            "events", str(rmf_path), grant(rmf_path, "read"), save_as=destination
        )
    finally:
        sys.setprofile(previous)
    assert io_state.get_event_identity("events") != parent
    assert not response["success"]
    assert "replaced" in response["message"]
    assert io_state.list_event_names() == ["events"]


def test_rmf_refuses_superseded_selection(grant_session):
    from tests.mission_nustar import observation_path

    observation_path()
    grant_session.submit(_rmf_refuses_superseded_selection).result(timeout=60)


def _rmf_refuses_superseded_selection():
    io_state = actual_nustar_state()
    service = IOUtilityService(io_state)
    rmf_path, bounds = actual_response()
    parent = io_state.get_event_identity("events")
    io_state.add_event_data("events", observed_window(((2, 4),)))
    result = service.convert_event_list(
        "events", str(rmf_path), grant(rmf_path, "read"),
        save_as="derived", expected_dataset_id=parent,
    )
    assert not result["success"] and "replaced" in result["message"]
    assert io_state.list_event_names() == ["events"]


def test_active_calibration_after_multiple_conversions_and_filter(grant_session):
    from tests.mission_nustar import observation_path

    observation_path()
    grant_session.submit(_active_calibration_after_multiple_conversions_and_filter).result(timeout=60)


def _active_calibration_after_multiple_conversions_and_filter():
    io_state = actual_nustar_state()
    service = IOUtilityService(io_state)
    rmf_path, bounds = actual_response()
    from models.event_selection import EventSelection
    from services.data_service import DataService
    from services.derived_events import DerivedEventService
    from services.mission_io_service import MissionIOService
    from services.spectrum_products import input_snapshot

    data = DataService(io_state)
    token = grant(rmf_path, "read")
    response = service.inspect_rmf(str(rmf_path), token)
    digest = response["data"]["ebounds_sha256"]
    assert len(digest) == 64
    status = {"method": "rmf", "ebounds_sha256": digest}
    assert data.get_event_list_info("events")["data"]["calibration"] == {"method": "reader_derived"}
    saved = service.convert_event_list("events", str(rmf_path), token, save_as="precise")
    assert saved["success"], saved
    assert data.get_event_list_info("precise")["data"]["calibration"] == status
    rough = MissionIOService(io_state).convert_pi_to_energy(
        event_list_name="precise", save_as="rough",
    )
    assert rough["success"], rough
    assert data.get_event_list_info("rough")["data"]["calibration"] == {"method": "rough_approximate"}
    restored = service.convert_event_list("rough", str(rmf_path), token, save_as="again")
    assert restored["success"], restored
    filtered = DerivedEventService(io_state).derive_filtered("again", EventSelection(pi_range=[64, 256]), "filtered")
    assert filtered["success"], filtered
    assert data.get_event_list_full_preview("filtered")["data"]["calibration"] == status
    assert data.list_event_lists()["data"][-1]["calibration"] == status
    record = input_snapshot("filtered", io_state.get_event_data("filtered"), io_state.get_event_identity("filtered"))
    assert record["calibration"] == status
    assert str(rmf_path) not in json.dumps(record)


def test_response_digest_normalizes_units_and_channel_order(tmp_path, grant_session):
    grant_session.submit(_response_digest_normalizes_units_and_channel_order, tmp_path).result(timeout=60)


def _response_digest_normalizes_units_and_channel_order(tmp_path):
    service = IOUtilityService(StateManager())
    _, bounds = actual_response()
    # Choose real rows whose equivalent eV and keV encodings are exactly
    # representable by the service's float64 normalization.
    low, high = (values.astype(np.float64) for values in bounds[1:])
    exact = np.flatnonzero((low * 1000 * 0.001 == low) & (high * 1000 * 0.001 == high))
    rows = exact[:2]
    assert len(rows) == 2
    results = []
    for i, unit in enumerate(("eV", "keV", "keV")):
        path = tmp_path / f"response-{i}.rmf"
        def reencode(channels, lower, upper):
            if i == 0:
                return channels[::-1], lower[::-1] * 1000, upper[::-1] * 1000
            if i == 2:
                upper[1] = np.nextafter(upper[1], np.inf)
            return channels, lower, upper
        measured_response_copy(path, rows=rows, units=(unit, unit), mutate=reencode)
        response = service.inspect_rmf(str(path), grant(path, "read"))
        assert response["success"], response["message"]
        results.append(response["data"]["ebounds_sha256"])
    assert results[0] == results[1] and results[0] != results[2]


def test_response_lookup_checks_all_channels_and_half_open_overlap(tmp_path, grant_session):
    grant_session.submit(run_async, _response_lookup_checks_all_channels, tmp_path).result(timeout=60)


async def _response_lookup_checks_all_channels(tmp_path):
    path = tmp_path / "response.rmf"
    _, (channels, lower, upper) = actual_response()
    # Omit an actual response row to exercise gap lookup; re-encode genuine
    # keV bounds in equivalent eV units. Every retained bound remains measured.
    retained = channels != 781
    lower = lower[retained].astype(float)
    upper = upper[retained].astype(float)
    observed = channels[retained]
    measured_response_copy(
        path, rows=np.flatnonzero(retained), units=("eV", "eV"),
        mutate=lambda channels, lo, hi: (channels, lo * 1000, hi * 1000),
    )
    app = FastAPI()
    app.state.state_manager = StateManager()
    app.include_router(io_utility_routes.router)
    base = dict(rmf_path=str(path), rmf_grant=grant(path, "read"))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        for query in ({"channel": -1}, {"channel": 1.5}, {"energy_kev": -1},
                      {"channel": 1, "energy_kev": 1}, {"channel": True}):
            assert (await client.post("/inspect-rmf", json={**base, **query})).status_code == 422
        for query, wanted in (
            ({"channel": 782}, [782]),
            ({"channel": 781}, []),
            ({"energy_kev": float(lower[781])}, observed[(lower <= lower[781]) & (lower[781] < upper)].tolist()),
            ({"energy_kev": float(upper[781])}, observed[(lower <= upper[781]) & (upper[781] < upper)].tolist()),
            ({"energy_kev": float(upper.max())}, []),
            ({"energy_kev": float(lower.min())}, observed[(lower <= lower.min()) & (lower.min() < upper)].tolist()),
        ):
            result = (await client.post("/inspect-rmf", json={**base, **query})).json()
            assert result["success"], result
            data = result["data"]
            assert data["match_count"] == len(wanted)
            assert not data["preview_truncated"] and data["channel_count"] == len(observed)
            assert data["lookup"] == query
            assert [item["channel"] for item in data["preview_rows"]] == wanted


def test_response_lookup_unitless_and_bounded(tmp_path, grant_session):
    grant_session.submit(_response_lookup_unitless_and_bounded, tmp_path).result(timeout=60)


def _response_lookup_unitless_and_bounded(tmp_path):
    service = IOUtilityService(StateManager())
    path = tmp_path / "unitless.rmf"
    measured_response_copy(path, units=(None, None))
    args = (str(path), grant(path, "read"))
    assert not service.inspect_rmf(*args, energy_kev=0.25)["success"]
    result = service.inspect_rmf(*args, channel=1)["data"]
    assert result["match_count"] == 1 and not result["provenance"]["calibrated"]
    assert result["ebounds_sha256"] is None
    response, (channels, _, _) = actual_response()
    data = service.inspect_rmf(str(response), grant(response, "read"))["data"]
    assert data["match_count"] == len(channels) and data["preview_truncated"]
    assert [item["channel"] for item in data["preview_rows"]] == channels[:500].tolist()

    # Deliberately corrupt a genuine response copy by replacing each retained
    # channel's bounds with the enclosing measured interval. The scientific
    # calibration is invalid, but inspection must still bound a broad lookup.
    path = tmp_path / "overlap.rmf"
    def overlap(channels, lower, upper):
        return channels, np.full_like(lower, lower.min()), np.full_like(upper, upper.max())
    measured_response_copy(path, rows=slice(100, 612), mutate=overlap)
    with fits.open(path) as hdus:
        interval = hdus["EBOUNDS"].data[0]
        energy = (float(interval["E_MIN"]) + float(interval["E_MAX"])) / 2
    result = service.inspect_rmf(str(path), grant(path, "read"), energy_kev=energy)
    assert result["success"], result
    data = result["data"]
    assert data["match_count"] == 512 and data["preview_truncated"]
    assert [item["channel"] for item in data["preview_rows"]] == channels[100:600].tolist()


@pytest.mark.parametrize("fmt", ["ecsv", "json", "fits"])
def test_export_preserves_active_curve_clock(tmp_path, fmt, grant_session):
    grant_session.submit(_export_preserves_active_curve_clock, tmp_path, fmt).result(timeout=60)


def _export_preserves_active_curve_clock(tmp_path, fmt):
    io_state = actual_state()
    service = IOUtilityService(io_state)
    selected = observed_window(((0, 16), (24, 40)))
    source = io_state.get_lightcurve_data("curve")
    curve = selected.to_lc(dt=0.5)
    curve.gti = np.asfortranarray(selected.gti)
    for field in ("timesys", "timeref", "ephem"):
        setattr(curve, field, getattr(source, field))
    io_state.add_lightcurve_data("curve", curve)
    assert curve.timesys.upper() == "TDB"
    assert curve.timeref.upper() == "SOLARSYSTEM"
    assert curve.ephem.upper() == "DE430"
    # An inherited FITS card is historical. The live clock governs the output.
    curve.header = fits.Header({"TIMESYS": "TT", "TIMEREF": "LOCAL"})
    path = tmp_path / f"curve.{fmt}"
    result = service.export_object(
        "lightcurve", "curve", fmt, str(path), grant(path, "write")
    )
    assert result["success"], result
    if fmt == "json":
        meta = json.loads(path.read_bytes())["metadata"]
    elif fmt == "ecsv":
        meta = Table.read(path, format="ascii.ecsv").meta
    else:
        with fits.open(path) as hdus:
            meta = json.loads(hdus["METADATA"].data["JSON"][0])
            for hdu in (hdus["DATA"], hdus["GTI"]):
                assert hdu.header["TIMESYS"].upper() == "TDB"
                assert hdu.header["TIMEREF"].upper() == "SOLARSYSTEM"
                assert hdu.header["PLEPHEM"].upper() == "DE430"
                # The conventional FITS cards expose the rounded epoch; the
                # JSON residual record carries the exact native value.
                assert hdu.header["MJDREF"] == float(curve.mjdref)
                assert hdu.header["MJDREFI"] + hdu.header["MJDREFF"] == float(curve.mjdref)
            for i, key in enumerate(("START", "STOP")):
                data = hdus["GTI"].data
                np.testing.assert_array_equal(
                    rebuild_column({n: data[n] for n in data.names}, key), curve.gti[:, i]
                )
    assert meta["timesys"] == curve.timesys
    assert meta["timeref"] == curve.timeref
    assert meta["ephem"] == curve.ephem
    assert "TT" in meta["header"]
    assert rebuild_metadata(meta, "mjdref") == curve.mjdref
    assert curve.header["TIMESYS"] == "TT"
    np.testing.assert_array_equal(rebuild_metadata(meta, "gti"), curve.gti)


def test_export_does_not_invent_clock_when_missing(tmp_path, grant_session):
    grant_session.submit(_export_does_not_invent_clock_when_missing, tmp_path).result(timeout=60)


def _export_does_not_invent_clock_when_missing(tmp_path):
    io_state = actual_state()
    service = IOUtilityService(io_state)
    curve = io_state.get_lightcurve_data("curve")
    for field in ("timesys", "timeref", "ephem", "header"):
        setattr(curve, field, None)
    path = tmp_path / "unknown.fits"
    result = service.export_object(
        "lightcurve", "curve", "fits", str(path), grant(path, "write")
    )
    assert result["success"], result
    with fits.open(path) as hdus:
        for hdu in hdus:
            assert all(key not in hdu.header for key in ("TIMESYS", "TIMEREF", "PLEPHEM"))


@pytest.mark.parametrize("fmt", ["ecsv", "json", "fits", "hdf5"])
def test_identified_event_file_retains_dataset_history(tmp_path, fmt, grant_session):
    grant_session.submit(_identified_event_file_retains_dataset_history, tmp_path, fmt).result(timeout=60)


def _identified_event_file_retains_dataset_history(tmp_path, fmt):
    io_state = actual_state()
    service = IOUtilityService(io_state)
    import services.io_utility_service as io_module
    from services.data_service import DataService

    if fmt == "hdf5":
        pytest.importorskip("h5py")
    original_id = io_state.get_event_identity("events")
    event = io_state.get_event_data("events")
    assert event.timesys.upper() == "TDB" and event.timeref.upper() == "SOLARSYSTEM"
    path = tmp_path / f"observation.{fmt}"
    result = service.export_object(
        "event_list", "events", fmt, str(path), grant(path, "write"), original_id
    )
    assert result["success"], result
    expected = result["data"]["result_identity"]
    assert expected["result_id"] == original_id
    assert not hasattr(event, "event_export_history")
    if fmt == "json":
        meta = json.loads(path.read_bytes())["metadata"]
    elif fmt == "fits":
        with fits.open(path) as hdus:
            meta = json.loads(hdus["METADATA"].data["JSON"][0])
    elif fmt == "hdf5":
        meta = Table.read(path, format="hdf5", path=io_module.HDF5_TABLE_PATH).meta
    else:
        meta = Table.read(path, format="ascii.ecsv").meta
    assert meta["event_export_history"] == [expected]
    if fmt == "ecsv":
        loaded = DataService(io_state).load_event_list(
            str(path), "copy", fmt="ascii.ecsv", file_grant=grant(path, "read")
        )
        assert loaded["success"], loaded
        copy = io_state.get_event_data("copy")
        assert copy.event_export_history == [expected]
        assert copy.timesys.upper() == "TDB" and copy.timeref.upper() == "SOLARSYSTEM"
        np.testing.assert_array_equal(copy.time, event.time)
        np.testing.assert_array_equal(copy.gti, event.gti)
        copy_id = io_state.get_event_identity("copy")
        assert copy_id != original_id
        again = tmp_path / "copy.json"
        second = service.export_object(
            "event_list", "copy", "json", str(again), grant(again, "write"), copy_id
        )
        assert second["success"], second
        assert json.loads(again.read_bytes())["metadata"]["event_export_history"] == [
            expected, second["data"]["result_identity"]
        ]


def test_ecsv_event_import_applies_pinned_response_and_keeps_all_columns(tmp_path, grant_session):
    from tests.mission_nustar import observation_path

    observation_path()
    grant_session.submit(_ecsv_event_import_applies_pinned_response_and_keeps_all_columns, tmp_path).result(timeout=60)


def _ecsv_event_import_applies_pinned_response_and_keeps_all_columns(tmp_path):
    io_state = actual_nustar_state()
    service = IOUtilityService(io_state)
    rmf_path, bounds = actual_response()
    from services.data_service import DataService

    events = io_state.get_event_data("events")
    original_energy = events.energy.copy()
    # Actual NuSTAR has 153 GTIs, a shape that exposes Astropy's
    # Fortran-ordered metadata serialization defect.
    assert events.gti.shape == (153, 2)
    events.gti = np.asfortranarray(events.gti)
    events.weight = events.energy - np.median(events.energy)
    assert events.weight.min() < 0 < events.weight.max()
    path = tmp_path / "input.ecsv"
    exported = service.export_object(
        "event_list", "events", "ecsv", str(path), grant(path, "write")
    )
    assert exported["success"], exported
    np.testing.assert_array_equal(Table.read(path, format="ascii.ecsv").meta["gti"], events.gti)
    result = DataService(io_state).load_event_list(
        str(path), "loaded", file_grant=grant(path, "read"),
        rmf_file=str(rmf_path), rmf_grant=grant(rmf_path, "read"),
        high_precision=True, additional_columns=["WEIGHT"]
    )
    assert result["success"], result
    loaded = io_state.get_event_data("loaded")
    assert loaded.high_precision and loaded.time.dtype == np.longdouble
    np.testing.assert_array_equal(loaded.weight, events.weight)
    np.testing.assert_array_equal(loaded.pi, events.pi)
    np.testing.assert_array_equal(loaded.time, events.time)
    np.testing.assert_array_equal(loaded.gti, events.gti)
    channels, lower, upper = bounds
    positions = np.searchsorted(channels, events.pi)
    expected = (lower[positions].astype(float) + upper[positions]) / 2
    np.testing.assert_array_equal(loaded.energy, expected)
    np.testing.assert_array_equal(events.energy, original_energy)


@pytest.mark.parametrize("fmt", ["ecsv", "fits"])
def test_corrected_event_times_keep_active_clock_and_both_parent_ids(tmp_path, fmt, grant_session):
    grant_session.submit(_corrected_event_times_keep_active_clock, tmp_path, fmt).result(timeout=60)


def _corrected_event_times_keep_active_clock(tmp_path, fmt):
    from services.pulsar_delays import DelayRequest, DelayService
    from services.data_service import DataService
    from tests.mission_rxte import geocentric_input

    # Invert the measured RXTE coordinate representation for the exact FITS
    # sky direction; the binary step is a deliberately trial timing model.
    measured = observed_window(((0, 4), (7, 10)))
    events, direction = geocentric_input(measured)
    io_state = StateManager()
    io_state.add_event_data("events", events)
    service = IOUtilityService(io_state)
    parent_id = io_state.get_event_identity("events")
    first = DelayService(io_state).run(DelayRequest(
        event_list_name="events", expected_dataset_id=parent_id, output_name="ssb",
        method="geocentric", **direction,
    ))
    assert first["success"], first
    barycentric = io_state.get_event_data("ssb")
    np.testing.assert_allclose(barycentric.time, measured.time, rtol=0, atol=1e-8)
    np.testing.assert_allclose(barycentric.gti, measured.gti, rtol=0, atol=1e-8)
    second = DelayService(io_state).run(DelayRequest(
        event_list_name="ssb", expected_dataset_id=first["data"]["dataset_id"],
        output_name="emission", method="binary", period_s=2000., axis_light_s=2.,
        omega_deg=0., eccentricity=.15, periastron_s="0",
    ))
    assert second["success"], second
    path = tmp_path / f"emission.{fmt}"
    result = service.export_object(
        "event_list", "emission", fmt, str(path), grant(path, "write"), second["data"]["dataset_id"]
    )
    assert result["success"], result
    expected = io_state.get_event_data("emission")
    if fmt == "ecsv":
        meta = Table.read(path, format="ascii.ecsv").meta
        loaded = DataService(io_state).load_event_list(
            str(path), "readback", fmt="ascii.ecsv", file_grant=grant(path, "read")
        )
        assert loaded["success"], loaded
        copy = io_state.get_event_data("readback")
        assert copy.timeref == "source" and copy.timesys == "tdb"
        np.testing.assert_array_equal(copy.time, expected.time)
        np.testing.assert_array_equal(copy.gti, expected.gti)
    else:
        with fits.open(path) as hdus:
            meta = json.loads(hdus["METADATA"].data["JSON"][0])
            for hdu in (hdus[1], hdus["GTI"]):
                assert hdu.header["TIMESYS"] == "tdb"
                assert hdu.header["TIMEREF"] == "source"
                assert hdu.header["PLEPHEM"] == "erfa-epv00"
            data = hdus[1].data
            np.testing.assert_array_equal(
                rebuild_column({n: data[n] for n in data.names}, "time"), expected.time
            )
            np.testing.assert_array_equal(rebuild_metadata(meta, "gti"), expected.gti)
            for i, key in enumerate(("START", "STOP")):
                data = hdus["GTI"].data
                np.testing.assert_array_equal(
                    rebuild_column({n: data[n] for n in data.names}, key), expected.gti[:, i]
                )
    parent = meta["event_lineage"]["parents"][0]
    assert parent["dataset_id"] == first["data"]["dataset_id"]
    assert parent["lineage"]["parents"][0]["dataset_id"] == parent_id


@pytest.mark.parametrize("text", [
    "First line\nSecond line", "π\n\n# 'quoted' \"text\"\nEnd\n",
    "never fold\r\nnext line", "  preserve\n leading indentation\n",
])
def test_multiline_provenance_round_trips_in_ecsv(tmp_path, text, grant_session):
    grant_session.submit(_multiline_provenance_round_trips_in_ecsv, tmp_path, text).result(timeout=60)


def _multiline_provenance_round_trips_in_ecsv(tmp_path, text):
    io_state = actual_state()
    service = IOUtilityService(io_state)
    events = io_state.get_event_data("events")
    events.event_lineage = {"operation": "custom", "parameters": {"notes": [text, text]}}
    path = tmp_path / "multiline.ecsv"
    result = service.export_object(
        "event_list", "events", "ecsv", str(path), grant(path, "write"),
        io_state.get_event_identity("events"),
    )
    assert result["success"], result
    table = Table.read(path, format="ascii.ecsv")
    assert table.meta["event_lineage"] == events.event_lineage
    np.testing.assert_array_equal(table["time"], events.time)


@pytest.mark.parametrize("fmt", ["ecsv", "json"])
def test_missing_pulse_limits_stay_missing_on_export(tmp_path, fmt, grant_session):
    grant_session.submit(_missing_pulse_limits_stay_missing_on_export, tmp_path, fmt).result(timeout=60)


def _missing_pulse_limits_stay_missing_on_export(tmp_path, fmt):
    from tests.test_pulsed_fraction import install, run

    io_state = StateManager()
    service = IOUtilityService(io_state)
    request = install(io_state)
    response = run(io_state, dict(request, fixed_model=False))
    assert response["success"]
    path = tmp_path / f"bands.{fmt}"
    out = service.export_object(
        "analysis_result", "profile", fmt, str(path), grant(path, "write"),
        response["stored_result"]["result_id"],
    )
    assert out["success"], out
    if fmt == "ecsv":
        table = Table.read(path, format="ascii.ecsv")
        assert np.all(np.ma.getmaskarray(table["upper_bound"]))
        meta = table.meta
    else:
        payload = json.loads(path.read_text())
        assert payload["columns"]["upper_bound"] == [None] * 3
        meta = payload["metadata"]
    assert meta["profiles"] == response["data"]["profiles"]
    assert meta["exposure"] == response["data"]["exposure"]


@pytest.mark.parametrize("fmt", ["ecsv", "fits"])
def test_transient_scan_export_preserves_original_window_times_and_gaps(tmp_path, fmt, grant_session):
    grant_session.submit(_transient_scan_export_preserves_original_window_times_and_gaps, tmp_path, fmt).result(timeout=60)


def _transient_scan_export_preserves_original_window_times_and_gaps(tmp_path, fmt):
    from tests.test_pulsar_scan import install, run

    io_state = StateManager()
    service = IOUtilityService(io_state)
    request = install(io_state, "transient")
    response = run(io_state, request)
    assert response["success"]
    path = tmp_path / f"trials.{fmt}"
    out = service.export_object(
        "analysis_result", "trial", fmt, str(path), grant(path, "write"),
        response["stored_result"]["result_id"],
    )
    assert out["success"], out
    if fmt == "ecsv":
        table = Table.read(path, format="ascii.ecsv")
        assert np.all(np.ma.getmaskarray(table["statistic"])[5:15])
        meta = table.meta
    else:
        with fits.open(path) as hdus:
            assert np.isnan(hdus["DATA"].data["statistic"][5:15]).all()
            meta = json.loads(hdus["METADATA"].data["JSON"][0])
    assert meta["windows"] == response["data"]["windows"]


NICER_ORBIT = Path(__file__).parent / "fixtures" / "ni2300020114.orb.gz"
NICER_ORBIT_SHA256 = "b1d0f7c944d9df62372b1eb3c3cbea7375ab4200c6744eaacfc349e5bcb6e94d"


def measured_spacecraft_inputs():
    from hashlib import sha256
    from astropy.coordinates import CartesianRepresentation, FK5, ICRS, SkyCoord
    from tests.mission_nicer import reference_events as nicer_events

    assert sha256(NICER_ORBIT.read_bytes()).hexdigest() == NICER_ORBIT_SHA256
    source = nicer_events()
    begin = source.gti[np.argmax(np.diff(source.gti, axis=1)), 0] + 50
    finish = begin + 20
    assert (begin, finish) == (187470933.0, 187470953.0)
    events = source.apply_mask((source.time >= begin) & (source.time < finish))
    assert len(events.time) == 324
    events.gti = np.array([[begin, finish]], dtype=np.longdouble)
    offset = np.floor(begin * 4096 / 86400) / 4096
    rebased = events.change_mjdref(events.mjdref + offset)
    for field in ("time", "gti"):
        np.testing.assert_array_equal(getattr(rebased, field) + offset * 86400, getattr(events, field))

    with fits.open(NICER_ORBIT) as hdus:
        assert all(hdu.verify_checksum() == hdu.verify_datasum() == 1 for hdu in hdus)
        orbit = hdus["ORBIT"]
        header = orbit.header
        assert header["OBS_ID"] == "2300020114" and header["NICERORB"] == "GEONS"
        assert header["TELESCOP"] == "NICER" and header["INSTRUME"] == "XTI"
        assert header["RADECSYS"] == "FK5" and header["EQUINOX"] == 2000.0
        assert header["TIMESYS"] == "TT" and header["TIMEREF"] == "LOCAL"
        # Independently add the same parsed FITS split values at the native
        # precision used for the genuine photon observation.
        assert np.longdouble(header["MJDREFI"]) + np.longdouble(header["MJDREFF"]) == events.mjdref
        assert header["TIMEZERO"] == 0 and not header["CLOCKAPP"]
        assert all(orbit.columns[key].unit == "m" for key in ("X", "Y", "Z"))
        assert all("J2000 ECI" in header.comments[f"TTYPE{i}"] for i in (2, 3, 4))
        whole_time = orbit.data["TIME"]
        left = np.searchsorted(whole_time, begin) - 1
        right = np.searchsorted(whole_time, finish) + 1
        selected = orbit.data[left:right]
        assert len(selected) == 4 and np.all(selected["QUALITY"] == 0)
        np.testing.assert_array_equal(np.diff(selected["TIME"]), [10, 10, 10])
        orbit_times = selected["TIME"].copy() - offset * 86400
        # The delivered vectors are geocentric FK5 J2000 inertial vectors.
        # Apply the static FK5→ICRS axis alignment (GCRS axes are aligned to
        # ICRS), with no translation or observation-dependent aberration.
        fk5 = FK5(CartesianRepresentation(
            selected["X"] * u.m, selected["Y"] * u.m, selected["Z"] * u.m,
        ), equinox="J2000")
        xyz = fk5.transform_to(ICRS()).cartesian.xyz.to_value(u.km).T
        direction = SkyCoord(
            header["RA_OBJ"] * u.deg, header["DEC_OBJ"] * u.deg,
            frame="fk5", equinox="J2000",
        ).icrs
    np.testing.assert_allclose(np.linalg.norm(xyz, axis=1), np.linalg.norm(fk5.cartesian.xyz.to_value(u.km), axis=0), rtol=2e-15)
    assert np.all((np.linalg.norm(xyz, axis=1) > 6300) & (np.linalg.norm(xyz, axis=1) < 7300))
    return rebased, orbit_times, xyz, direction


def measured_orbit_csv(path, events, times, xyz, *, case="valid", extra=False):
    from decimal import Decimal

    epoch = Decimal(str(events.mjdref))
    if case == "epoch":
        epoch += 1
    header = "MJDREF_TT,TIME_S,GCRS_X_KM,GCRS_Y_KM,GCRS_Z_KM"
    if case == "frame":
        header = header.replace("GCRS", "ITRS")
    stamps = [Decimal(str(value)) for value in times]
    if case == "speed":
        # Preserve the measured positions but deliberately corrupt one
        # timestamp so the measured displacement implies a superluminal speed.
        stamps[1] = stamps[0] + Decimal("0.000001")
    if extra:
        # Keep the actual positions and change one serialized sampling time
        # by a sub-binary64 amount. The exact declared cadence now exceeds 10 s.
        stamps[1] += Decimal("0.000000000000001")
    rows = list(zip(stamps, xyz, strict=True))
    if case == "order":
        rows[1], rows[2] = rows[2], rows[1]
    if case == "extrapolate":
        rows.pop()
    lines = [header]
    for stamp, vector in rows:
        lines.append(",".join([str(epoch), str(stamp), *(str(value) for value in vector)]))
    path.write_text("\n".join(lines))


@pytest.mark.parametrize("case", ["valid", "epoch", "gap", "extrapolate", "frame", "order", "speed", "grant", "clock"])
def test_spacecraft_position_correction_uses_only_declared_granted_coverage(tmp_path, case, grant_session):
    grant_session.submit(_spacecraft_position_correction, tmp_path, case).result(timeout=60)


def _spacecraft_position_correction(tmp_path, case):
    from hashlib import sha256
    from astropy.coordinates import get_body_barycentric_posvel
    from astropy.constants import c
    from astropy.time import Time, TimeDelta
    from services.pulsar_delays import DelayRequest, DelayService

    events, samples, xyz, target = measured_spacecraft_inputs()
    if case == "clock":
        events.timeref = "geocenter"
    io_state = StateManager()
    io_state.add_event_data("events", events)
    path = tmp_path / "spacecraft.csv"
    measured_orbit_csv(path, events, samples, xyz, case=case)
    token = grant(path, "read")
    if case == "grant":
        token = grant(NICER_ORBIT, "read")
    file = {"path": str(path), "grant": token}
    request = DelayRequest(
        event_list_name="events", expected_dataset_id=io_state.get_event_identity("events"),
        method="spacecraft", output_name="ssb", orbit=file, max_gap_s=9 if case == "gap" else 10,
        ra_deg=target.ra.deg, dec_deg=target.dec.deg,
    )
    assert str(path) not in str(request.model_dump())
    response = DelayService(io_state).run(request)
    if case != "valid":
        assert not response["success"], response
        assert not io_state.has_event_data("ssb")
        return
    assert response["success"], response
    corrected = io_state.get_event_data("ssb")
    assert str(path) not in str(response) and token not in str(corrected.event_lineage)
    summary = response["data"]["orbit_summary"]
    assert summary["sha256"] == sha256(path.read_bytes()).hexdigest()
    assert summary["samples"] == len(samples) and summary["frame"] == "GCRS"
    assert corrected.timesys.lower() == "tdb" and corrected.timeref.lower() == "solarsystem"
    np.testing.assert_array_equal(corrected.pi, events.pi)
    np.testing.assert_array_equal(corrected.energy, events.energy)
    raw = np.r_[events.time, events.gti.ravel()]
    day = int(events.mjdref)
    epoch = Time(day, events.mjdref - day, format="mjd", scale="tt")
    tt = epoch + TimeDelta(raw, format="sec")
    earth, velocity = get_body_barycentric_posvel("earth", tt, ephemeris="builtin")
    sat = np.array([np.interp(raw.astype(float), samples.astype(float), vector) for vector in xyz.T]) * u.km
    direction = target.cartesian.xyz
    propagation = direction @ (earth.xyz + sat) / c
    clock = (sat * velocity.xyz).sum(axis=0) / c**2
    expected = (tt.tdb + propagation + clock - Time(day, events.mjdref-day, format="mjd", scale="tdb")).sec
    # Compare the declared model on a rebased clock. The NICER cleaned
    # photon timestamps have CLOCKAPP=True. The archival orbit is a standard
    # GEONS product; this comparison does not claim full HEASoft barycorr
    # accuracy or independently calibrate the observatory clock.
    np.testing.assert_allclose(np.r_[corrected.time, corrected.gti.ravel()], expected, rtol=0, atol=2e-9)


@pytest.mark.parametrize("extra", [False, True])
def test_spacecraft_max_gap_respects_decimal_sample_cadence(tmp_path, extra, grant_session):
    grant_session.submit(_spacecraft_max_gap_respects_decimal_sample_cadence, tmp_path, extra).result(timeout=60)


def _spacecraft_max_gap_respects_decimal_sample_cadence(tmp_path, extra):
    from services.pulsar_delays import DelayRequest, DelayService

    events, samples, xyz, target = measured_spacecraft_inputs()
    io_state = StateManager()
    io_state.add_event_data("events", events)
    path = tmp_path / "decimal.csv"
    measured_orbit_csv(path, events, samples, xyz, extra=extra)
    file = {"path": str(path), "grant": grant(path, "read")}
    request = DelayRequest(
        event_list_name="events", expected_dataset_id=io_state.get_event_identity("events"),
        method="spacecraft", output_name="ssb", orbit=file, max_gap_s=10,
        ra_deg=target.ra.deg, dec_deg=target.dec.deg,
    )
    response = DelayService(io_state).run(request)
    assert response["success"] is (not extra), response
    if extra:
        assert "maximum gap" in response["message"]
        assert not io_state.has_event_data("ssb")
