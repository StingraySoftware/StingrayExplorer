"""Constrained General I/O renderer service with real native grants and mission data."""

import asyncio
from contextlib import redirect_stdout
import gzip
from decimal import Decimal
from fractions import Fraction
from hashlib import sha256
import json
from pathlib import Path
import socket
import sys
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from astropy import units as u
from astropy.io import fits
from astropy.table import MaskedColumn, Table
from fastapi import FastAPI, Request, Response
import numpy as np
from stingray.varenergyspectrum import CovarianceSpectrum
from stingray import Powerspectrum
import uvicorn

from models.event_selection import EventSelection
from routes.data_routes import list_event_lists
from routes.io_utility_routes import router
from services.lightcurve_service import LightcurveService
from services.spectrum_service import SpectrumService
from services.state_manager import StateManager
from services.timing_service import TimingService
from services.utility_helpers import issue_file_grant
from tests.mission_nicer import OBSERVATION as NICER, checked_observation
from tests.mission_nustar import FIXTURES, NAS, OBS_ID
from tests.mission_rxte import observed_window, reference_events
from tests.mission_session import _start_session
from tests.test_io_utility_service import (
    actual_response,
    measured_fits_hdus,
    measured_response_copy,
)
from tests.test_presto_export import FIELDS as PRESTO_FIELDS
from tests.test_qdp import auxiliary as qdp_metadata
from tests.test_xspec_export import check_product as check_xspec_product

PREFIX = "/api/utilities/io/"
DESTINATIONS = {
    "events.csv", "events.hdf5", "events.json", "cross.ecsv",
    "curve.ecsv", "power.ecsv", "older.ecsv", "newer.ecsv",
    "analysis.hdf5", "analysis.json", "second.ecsv", "first.ecsv",
    "measured-table.json", "recovered-table.json", "adapter.py",
    "power.qdp", "power-xspec.zip", "presto-curve.zip", "presto-revised.zip",
}
MEASURED_TABLE = "measured <b>raw</b>"


def require(result):
    if not result["success"]:
        raise RuntimeError(result["message"])
    return result["data"]


def measurement_inputs(root):
    """Use archive products and deliberately re-encoded copies of actual rows."""
    checked_observation()
    response, (channels, low, high) = actual_response()
    unitless = root / "unitless.rmf"
    alternate = root / "alternate.rmf"
    measured_response_copy(unitless, rows=slice(0, 3), units=(None, None))
    measured_response_copy(alternate, rows=slice(100, 103))

    primary, events = measured_fits_hdus()
    for keyword in ("MJDREF", "MJDREFI", "MJDREFF"):
        events.header.pop(keyword, None)
    events.header.pop("TSTART", None)
    events.header["TSTARTI"] = 503797844
    events.header.append(fits.Card.fromstring("TSTARTF = 0.716118000000000001"))
    timing = root / "timing-only.fits"
    fits.HDUList([primary, events]).writeto(timing, checksum=True)

    raw = gzip.decompress(NICER.read_bytes())
    nicer = root / "nicer.evt"
    selected = root / "selected.evt"
    nicer.write_bytes(raw)
    selected.write_bytes(raw)
    return {
        "nicer": nicer, "timing": timing, "selected": selected,
        "compressed-nicer": NICER.resolve(),
        "rmf": response.resolve(), "unitless": unitless, "alternate": alternate,
    }, (channels, low, high)


def seed_workspace(state, *, include_nustar=True):
    """Populate only measured events and products computed by normal services."""
    state.add_event_data("events", observed_window())
    source_id = state.get_event_identity("events")
    require(LightcurveService(state).create_lightcurve_from_event_list(
        "events", 0.5, "curve", expected_dataset_id=source_id,
    ))
    require(LightcurveService(state).create_lightcurve_from_event_list(
        "events", 0.5, "presto-curve", expected_dataset_id=source_id,
        selection=EventSelection(energy_range=[PRESTO_FIELDS["energy_min"], PRESTO_FIELDS["energy_max"]]),
    ))
    require(SpectrumService(state).create_power_spectrum(
        lightcurve_name="curve", expected_lightcurve_id=state.get_lightcurve_identity("curve"),
        norm="leahy", output_name="power",
    ))
    selections = (EventSelection(pi_range=[0, 64]), EventSelection(pi_range=[64, 256]))
    require(SpectrumService(state).create_averaged_cross_spectrum(
        "events", "events", dt=0.125, segment_size=8, norm="leahy", output_name="cross",
        selection_1=selections[0], selection_2=selections[1],
        expected_dataset_ids=(source_id, source_id),
    ))
    for name in ("first", "second"):
        require(TimingService(state).calculate_time_lags(
            "events", "events", dt=0.125, segment_size=8, output_name=name,
            selection_1=selections[0], selection_2=selections[1],
            expected_dataset_ids=(source_id, source_id),
        ))
    # A real measured analysis intentionally misrepresented with a nested field.
    measured = state.get_event_data("events")
    state.add_analysis_result("not_tabular", {"nested": {"PI": measured.pi}})
    # The application supports complex native spectra; a raw, one-column
    # complex timing analysis must be refused as an ordinary flat table.
    cross = state.get_spectrum_data("cross")
    state.add_analysis_result("complex_columns", {"cross": np.asarray(cross.power)})
    table = Table({"arrival_time": measured.time[:2]})
    table.meta["measured_PI"] = u.Quantity(measured.pi[:2], u.ct, dtype=np.int16)
    state.add_analysis_result("integer_quantity", table)

    # Encode two actual native M82 arrivals as exact integer nanoseconds,
    # including a deliberately masked second value to exercise null rendering.
    source = reference_events()
    nanoseconds = [
        round(Fraction(*time.as_integer_ratio()) * 10**9)
        for time in source.time[:2]
    ]
    assert nanoseconds[0] > 2**53
    table = Table([MaskedColumn(
        np.asarray(nanoseconds, dtype=np.int64),
        mask=[False, True], unit=u.ns, name="photon",
    )])
    state.add_analysis_result(MEASURED_TABLE, table)

    if include_nustar:
        name = f"nu{OBS_ID}A01_cl.evt.gz"
        if any((directory / name).is_file() for directory in (FIXTURES, NAS)):
            from tests.test_io_utility_service import actual_nustar_state

            calibrated = actual_nustar_state().get_event_data("events")
            state.add_event_data("fpma-det3", calibrated)
    return state


def replace_product(state, kind):
    """Recreate a scientific name from measured data to obtain a new identity."""
    source = state.get_event_identity("events")
    if kind == "spectrum":
        state.remove_spectrum_data("power")
        require(SpectrumService(state).create_power_spectrum(
            event_list_name="events", expected_dataset_id=source,
            dt=1, output_name="power",
        ))
    elif kind == "lightcurve":
        state.remove_lightcurve_data("curve")
        require(LightcurveService(state).create_lightcurve_from_event_list(
            "events", 1, "curve", expected_dataset_id=source,
        ))
    elif kind == "analysis_result":
        state.remove_analysis_result("first")
        require(TimingService(state).calculate_time_lags(
            "events", "events", dt=0.25, segment_size=8, output_name="first",
            selection_1=EventSelection(pi_range=[0, 64]),
            selection_2=EventSelection(pi_range=[64, 256]),
            expected_dataset_ids=(source, source),
        ))
    else:
        raise ValueError("Unexpected product replacement")


def verify_exchange(state, path, format):
    """Reopen files written by the actual renderer using their external formats."""
    if format in {"qdp", "xspec"}:
        spectrum = state.get_spectrum_data("power")
        curve = state.get_lightcurve_data("curve")
        counts = np.asarray(curve.counts)
        expected = 2 * abs(np.fft.rfft(counts)[1:-1]) ** 2 / counts.sum()
        frequency = np.fft.rfftfreq(len(counts), curve.dt)[1:-1]
        direct = Powerspectrum(curve, norm="leahy")
        np.testing.assert_array_equal(spectrum.freq, frequency)
        np.testing.assert_allclose(spectrum.power, expected, rtol=2e-13, atol=2e-13)
        np.testing.assert_array_equal(spectrum.power_err, direct.power_err)
        identity = spectrum.result_identity["result_id"]
        rows = len(spectrum.freq)
        if format == "qdp":
            reopened = Table.read(path, format="ascii.qdp", table_id=0)
            np.testing.assert_array_equal(reopened["col1"], spectrum.freq)
            np.testing.assert_allclose(reopened["col1_err"], spectrum.df / 2)
            np.testing.assert_array_equal(reopened["col2"], spectrum.power)
            np.testing.assert_array_equal(reopened["col2_err"], spectrum.power_err)
            metadata = qdp_metadata(path)
        else:
            with ZipFile(path) as archive:
                assert archive.testzip() is None
                metadata = json.loads(archive.read("source.json"))
                half = spectrum.df / 2
                check_xspec_product(
                    archive, "power", spectrum.freq - half, spectrum.freq + half,
                    spectrum.power, spectrum.power_err,
                )
        assert metadata["metadata"]["result_identity"]["result_id"] == identity
        assert metadata["column_units"]["freq"] == "Hz"
    else:
        assert format == "presto"
        curve = state.get_lightcurve_data("presto-curve")
        events = state.get_event_data("events")
        band = (events.energy >= PRESTO_FIELDS["energy_min"]) & (events.energy < PRESTO_FIELDS["energy_max"])
        start = events.gti[0, 0]
        edges = start + np.arange(len(curve.counts) + 1) * curve.dt
        expected = np.diff(np.searchsorted(events.time[band], edges))
        np.testing.assert_array_equal(curve.counts, expected)
        identity = curve.result_identity["result_id"]
        rows = len(expected)
        with ZipFile(path) as archive:
            assert archive.testzip() is None
            assert set(archive.namelist()) == {"curve.dat", "curve.inf", "source.json", "observation.json"}
            np.testing.assert_array_equal(np.frombuffer(archive.read("curve.dat"), dtype="<f4"), expected)
            fields = [line[41:].strip() for line in archive.read("curve.inf").decode("ascii").splitlines()[:17]]
            assert fields[3:6] == ["M82_ULX", "09:55:50.010000", "+69:40:45.998400"]
            epoch = Decimal(np.format_float_positional(curve.mjdref, unique=False, precision=28))
            epoch += Decimal(np.format_float_positional(start, unique=False, precision=28)) / 86400
            assert abs(Decimal(fields[7]) - epoch) <= Decimal("5e-17")
            assert int(fields[8]) == 1 and int(fields[9]) == rows and float(fields[10]) == curve.dt
            observation = json.loads(archive.read("observation.json"))
            assert observation["parameters"] == PRESTO_FIELDS
            assert observation["source_sha256"] == sha256(archive.read("source.json")).hexdigest()
            metadata = json.loads(archive.read("source.json"))
            assert metadata["metadata"]["result_identity"]["result_id"] == identity
    return {"result_id": identity, "rows": rows, "sha256": sha256(path.read_bytes()).hexdigest()}


async def test_server(root):
    _start_session()
    inputs, bounds = measurement_inputs(root)
    outputs = {name: root / name for name in DESTINATIONS}
    outputs["missing.ecsv"] = root / "missing-parent" / "missing.ecsv"
    state = seed_workspace(StateManager())
    channels, lower, upper = bounds
    observed = state.get_event_data("fpma-det3")
    # Prefer actual observed PI channels from the matching detector. An
    # installation without this optional observation can still verify the
    # measured mission response's native EBOUNDS rows.
    selected = observed.pi[:3] if observed is not None else channels[:3]
    indices = np.searchsorted(channels, selected)
    np.testing.assert_array_equal(channels[indices], selected)
    midpoint_reference = {
        "channels": selected.tolist(),
        "energy": ((lower[indices].astype(float) + upper[indices].astype(float)) / 2).tolist(),
    }
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    app.state.state_manager = state
    app.state.performance_monitor = None
    app.include_router(router, prefix=PREFIX.rstrip("/"))
    app.add_api_route("/api/data/", list_event_lists, methods=["GET"])

    inputs_by_path = {str(path): key for key, path in inputs.items()}
    outputs_by_path = {str(path): key for key, path in outputs.items()}
    inspected = {
        "inspect-file", "inspect-rmf", "convert-pi", "convert-event-list", "export",
        "import-table", "inspect-table", "export-table-adapter",
    }
    observed = {}
    pending = None
    release = asyncio.Event()
    entered = asyncio.Event()

    @app.middleware("http")
    async def restrict(request: Request, call_next):
        nonlocal pending
        if request.headers.get("host") != f"127.0.0.1:{port}" or "origin" in request.headers:
            return Response(status_code=403)
        if request.method == "GET" and request.url.path in ("/api/data/", PREFIX + "exportable-objects"):
            action = request.url.path.removeprefix(PREFIX)
            observed.setdefault(action, []).append({})
        elif request.method == "POST" and request.url.path.startswith(PREFIX):
            action = request.url.path.removeprefix(PREFIX)
            if action not in inspected:
                return Response(status_code=403)
            body = await request.json()
            if action == "export":
                if (
                    body.get("destination_path") not in outputs_by_path
                    or body.get("object_name") not in (
                        "events", "fpma-det3", "power", "cross", "curve", "presto-curve", "first", "second",
                        MEASURED_TABLE, "verified-measured", "verified-copy",
                    )
                    or body.get("format") not in ("csv", "ecsv", "json", "fits", "hdf5", "qdp", "xspec", "presto")
                ):
                    return Response(status_code=403)
            elif action == "inspect-file":
                if body.get("file_path") not in inputs_by_path:
                    return Response(status_code=403)
            elif action == "import-table":
                if (
                    body.get("file_path") != str(outputs["measured-table.json"])
                    or body.get("output_name") not in ("verified-measured", "verified-copy")
                ):
                    return Response(status_code=403)
            elif action == "inspect-table":
                if body.get("name") not in ("verified-measured", "verified-copy"):
                    return Response(status_code=403)
            elif action == "export-table-adapter":
                if body.get("file_path") != str(outputs["adapter.py"]):
                    return Response(status_code=403)
            elif body.get("rmf_path") not in inputs_by_path:
                return Response(status_code=403)
            elif action == "convert-pi" and body.get("pi_values") not in (
                midpoint_reference["channels"], midpoint_reference["channels"][:2],
            ):
                return Response(status_code=403)
            elif action == "convert-event-list" and (
                body.get("event_list_name") != "fpma-det3"
                or body.get("save_as") not in (None, "calibrated-det3")
            ):
                return Response(status_code=403)
            # The pipe can inspect exact recorded request fields without ever
            # logging or serializing the actual native grant capability.
            observed.setdefault(action, []).append({
                key: value for key, value in body.items() if not key.endswith("_grant")
            })
        else:
            return Response(status_code=403)
        response = await call_next(request)
        if pending == action:
            pending = None
            entered.set()
            await asyncio.wait_for(release.wait(), timeout=20)
        return response

    requested_port = int(sys.argv[1]) if len(sys.argv) > 1 else 0
    if requested_port and not 1024 <= requested_port <= 65535:
        raise ValueError("Invalid mission service port")
    with socket.socket() as sock:
        if sys.platform != "win32":
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(("127.0.0.1", requested_port))
        port = sock.getsockname()[1]
        server = uvicorn.Server(uvicorn.Config(app, access_log=False, log_level="warning"))
        running = asyncio.create_task(server.serve(sockets=[sock]))
        while not server.started:
            if running.done():
                await running
                raise RuntimeError("General I/O service stopped before startup")
            await asyncio.sleep(.01)
        policy = "threshold" if hasattr(CovarianceSpectrum, "check_phot_per_segment") else "legacy"
        print(port, policy, file=sys.__stdout__, flush=True)
        try:
            while line := await asyncio.to_thread(sys.stdin.readline):
                command = json.loads(line)
                action = command["action"]
                result = None
                if action == "grant":
                    access = command["access"]
                    table = (inputs | outputs) if access == "read" else outputs if access == "write" else {}
                    path = table[command["name"]]
                    try:
                        issued = issue_file_grant(str(path), access=access)
                    except (OSError, ValueError) as error:
                        print(json.dumps({"error": str(error)}), file=sys.__stdout__, flush=True)
                        continue
                    result = {"path": str(path), "grant": issued.grant}
                elif action == "reference":
                    measured = state.get_analysis_result(MEASURED_TABLE)["photon"]
                    result = midpoint_reference | {
                        "table_preview": json.dumps([int(measured[0]), None]),
                    }
                elif action == "requests":
                    result = observed.get(command["route"], [])
                elif action == "verify-exchange":
                    names = {"qdp": "power.qdp", "xspec": "power-xspec.zip", "presto": "presto-revised.zip"}
                    format = command["format"]
                    result = verify_exchange(state, outputs[names[format]], format)
                elif action == "corrupt-file":
                    inputs["selected"].write_bytes(inputs["nicer"].read_bytes()[:100])
                elif action == "recover-file":
                    inputs["selected"].write_bytes(inputs["nicer"].read_bytes())
                elif action == "empty":
                    state.clear_all()
                elif action == "seed":
                    seed_workspace(state)
                elif action == "replace":
                    replace_product(state, command["kind"])
                elif action == "hold":
                    assert pending is None
                    assert command["route"] in ("exportable-objects", "inspect-file")
                    pending = command["route"]
                    release.clear()
                    entered.clear()
                elif action == "wait":
                    await asyncio.wait_for(entered.wait(), timeout=20)
                elif action == "release":
                    release.set()
                else:
                    raise ValueError("Unexpected General I/O command")
                print(json.dumps({"result": result}), file=sys.__stdout__, flush=True)
        finally:
            release.set()
            server.should_exit = True
            await running


if __name__ == "__main__":
    with TemporaryDirectory(prefix="stingray-general-io-") as directory, redirect_stdout(sys.stderr):
        asyncio.run(test_server(Path(directory).resolve()))
