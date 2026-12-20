"""Disposable loopback ingestion routes, genuine files, grants and worker jobs."""

import asyncio
import bz2
from collections import Counter
from contextlib import redirect_stdout
import gzip
import json
import lzma
from pathlib import Path
import shutil
import socket
import sys

from fastapi import FastAPI, Request, Response
from astropy.io import fits
from astropy.table import Table
import uvicorn
import numpy as np

from routes import data_routes, gti_routes, io_utility_routes, job_routes, lightcurve_routes
from services.data_service import DataService
from services.job_manager import JobManager
from services.state_manager import StateManager
from tests import mission_nicer, mission_rxte
from tests.mission_worker_stdio import isolated_worker_standard_input
from tests.extended_precision import rebuild_column, rebuild_metadata
from tests.mission_lightcurve_files import (
    PI_BANDS, multiband_rate_file, nicer_bins, nicer_rate_file, selection_fractions,
)
from tests.mission_session import _start_session, grant


def files(root, large_source=None):
    root.mkdir(exist_ok=True)
    paths = {
        "nicer": root / "ni2300020114_0mpu7_cl.evt.gz",
        "rxte": root / "xte_gx_test.evt.gz",
        "shared-first": root / "first" / "shared.fits",
        "shared-second": root / "second" / "shared.fits",
        "not-curve": root / "event-not-curve.fits",
        "scalar": root / "nicer-measured.lc",
        "bands": root / "nicer-bands.lc",
        "export": root / "nicer-export.ecsv",
        "nicer-bz2": root / "ni2300020114_0mpu7_cl.evt.bz2",
        "nicer-xz": root / "ni2300020114_0mpu7_cl.evt.xz",
        "nicer-zip": root / "ni2300020114_0mpu7_cl.evt.zip",
        "nicer-Z": root / "ni2300020114_0mpu7_cl.evt.Z",
        "nustar-det3": root / "nu30001023002A01_det3.evt",
        "nustar-det3-alt": root / "alternate" / "nu30001023002A01_det3.evt",
        "response-gz": root / "nuAdet3_20100101v002.rmf.gz",
        "response-bz2": root / "nuAdet3_20100101v002.rmf.bz2",
        "response-xz": root / "nuAdet3_20100101v002.rmf.xz",
        "response-Z": root / "nuAdet3_20100101v002.rmf.Z",
    }
    mission_nicer.checked_observation()
    mission_rxte.checked_observation()
    for key, source in (("nicer", mission_nicer.OBSERVATION), ("rxte", mission_rxte.OBSERVATION)):
        if not paths[key].exists():
            shutil.copyfile(source, paths[key])
        assert paths[key].read_bytes() == source.read_bytes()
    for key, source in (
        ("shared-first", mission_rxte.OBSERVATION), ("shared-second", mission_nicer.OBSERVATION),
        ("not-curve", mission_nicer.OBSERVATION),
    ):
        destination = paths[key]
        destination.parent.mkdir(exist_ok=True)
        if not destination.exists():
            with gzip.open(source, "rb") as compressed, destination.open("xb") as output:
                shutil.copyfileobj(compressed, output)
    if not paths["scalar"].exists():
        nicer_rate_file(paths["scalar"])
    if not paths["bands"].exists():
        multiband_rate_file(paths["bands"], missing_epoch=True)
    if large_source is not None:
        # This is the previously verified Zenodo tutorial observation, not a
        # generated size fixture. Inspect only its headers; retain no copy.
        large = Path(large_source).resolve(strict=True)
        assert large.stat().st_size == 4364369280
        with fits.open(large, memmap=True) as hdus:
            header = hdus["EVENTS"].header
            assert header["OBS_ID"] == "1200120106" and header["TELESCOP"] == "NICER"
            assert header["NAXIS2"] == 111901188
        paths["large"] = large
    return paths


def prepare_selection(key, paths):
    """Retain real alternate transport encodings only when a test selects them."""
    path = paths[key]
    if path.exists():
        return path
    encoders = {"gz": gzip.open, "bz2": bz2.open, "xz": lzma.open}
    if key in {"nicer-bz2", "nicer-xz"}:
        with gzip.open(paths["nicer"], "rb") as source, encoders[key.split("-")[-1]](path, "xb") as target:
            shutil.copyfileobj(source, target)
    elif key in {"nicer-zip", "nicer-Z"}:
        from tests.test_compressed_mission_fits import _lzw_event, _zip_compress

        encoder = _zip_compress if key == "nicer-zip" else _lzw_event
        with gzip.open(paths["nicer"], "rb") as source, path.open("xb") as target:
            target.write(encoder(source.read()))
    elif key == "nustar-det3":
        from tests.mission_nustar import observation_path, reference_events

        # Select the measured rows for the historical FPMA DET3 response.
        # Preserve the native event timing and GTI records, and retain the
        # explicit detector identity in the derived FITS event product.
        reference_events()
        with fits.open(observation_path()) as hdus:
            events = hdus["EVENTS"]
            events.data = events.data[events.data["DET_ID"] == 3]
            assert len(events.data) == 7282
            events.header["DETNAM"] = "DET3"
            hdus.writeto(path, checksum=True)
    elif key == "nustar-det3-alt":
        original = prepare_selection("nustar-det3", paths)
        path.parent.mkdir(exist_ok=True)
        shutil.copyfile(original, path)
        assert path.read_bytes() == original.read_bytes()
    elif key == "response-Z":
        from tests.test_compressed_mission_fits import _checked_lzw_bytes
        from tests.test_io_utility_service import actual_response
        from tests.test_native_lzw_transport import MEASURED_RMF, MEASURED_RMF_SHA256

        # The same checked CALDB EBOUNDS rows are already retained in a
        # lossless UNIX compress transport with an independent byte receipt.
        actual_response()
        with path.open("xb") as target:
            target.write(_checked_lzw_bytes(MEASURED_RMF, MEASURED_RMF_SHA256))
    elif key.startswith("response-"):
        from tests.test_io_utility_service import measured_response_copy

        # Re-encode the actual checked CALDB EBOUNDS rows, without recreating
        # or inventing any detector response measurements.
        plain = path.parent / "nuAdet3_20100101v002.rmf"
        if not plain.exists():
            measured_response_copy(plain)
        with plain.open("rb") as source, encoders[key.split("-")[-1]](path, "xb") as target:
            shutil.copyfileobj(source, target)
    return path


async def run():
    _start_session()
    paths = files(Path(sys.argv[2]).resolve(), sys.argv[3] if len(sys.argv) > 3 else None)
    state = StateManager()
    service = DataService(state)
    manager = JobManager(state, service, max_workers=2)
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    app.state.state_manager = state
    app.state.job_manager = manager
    app.state.performance_monitor = None
    routes = (
        ("/api/data/", data_routes.list_event_lists, "GET"),
        ("/api/data/", data_routes.clear_all_event_lists, "DELETE"),
        ("/api/data/{name}", data_routes.delete_event_list, "DELETE"),
        ("/api/utilities/gti/inspect", gti_routes.inspect, "POST"),
        ("/api/data/check-size", data_routes.check_file_size, "POST"),
        ("/api/data/check-batch-size", data_routes.check_batch_file_size, "POST"),
        ("/api/data/metadata", data_routes.get_file_metadata, "POST"),
        ("/api/data/load", data_routes.load_event_list, "POST"),
        ("/api/data/load-by-time-range", data_routes.load_event_list_by_time_range, "POST"),
        ("/api/data/load-by-event-count", data_routes.load_event_list_by_event_count, "POST"),
        ("/api/data/load-batch", data_routes.load_batch_event_lists, "POST"),
        ("/api/data/load-batch-stream", data_routes.load_batch_event_lists_stream, "POST"),
        ("/api/data/load-url", data_routes.load_event_list_from_url, "POST"),
        ("/api/jobs/submit-load", job_routes.submit_load_job, "POST"),
        ("/api/jobs/submit-batch", job_routes.submit_batch_job, "POST"),
        ("/api/jobs/submit-url", job_routes.submit_url_job, "POST"),
        ("/api/jobs/stream", job_routes.stream_job_updates, "GET"),
        ("/api/jobs/", job_routes.list_jobs, "GET"),
        ("/api/jobs/active", job_routes.get_active_jobs, "GET"),
        ("/api/jobs/{job_id}", job_routes.get_job, "GET"),
        ("/api/lightcurve/inspect-file", lightcurve_routes.inspect_lightcurve_file, "POST"),
        ("/api/lightcurve/from-file", lightcurve_routes.load_lightcurve_file, "POST"),
        ("/api/lightcurve/", lightcurve_routes.list_lightcurves, "GET"),
        ("/api/lightcurve/stored/curve", lightcurve_routes.get_lightcurve_data, "GET"),
        ("/api/lightcurve/{name}", lightcurve_routes.get_lightcurve_data, "GET"),
        ("/api/utilities/io/exportable-objects", io_utility_routes.list_exportable_objects, "GET"),
        ("/api/utilities/io/export", io_utility_routes.export_object, "POST"),
    )
    for path, handler, method in routes:
        app.add_api_route(path, handler, methods=[method])
    requests = Counter()
    held = {}
    armed = []
    response_bounds = None
    rejected_remote = None
    output = sys.stdout

    def message(value):
        print(json.dumps(value), file=output, flush=True)

    @app.middleware("http")
    async def restrict(request: Request, call_next):
        # The renderer harness uses the actual loopback routes and signed file
        # grants. Keep the disposable test service local and expose only these
        # operation routes, never the main desktop's session or filesystem.
        if request.headers.get("host") != f"127.0.0.1:{port}" or "origin" in request.headers:
            return Response(status_code=403)
        path = request.url.path
        requests[path] += 1
        if request.method == "POST":
            if not 0 < int(request.headers.get("content-length", 0)) <= 65536:
                return Response(status_code=403)
            body = await request.json()
            approved = set(map(str, paths.values()))
            for row in [body, *body.get("files", [])]:
                for key in {"file_path", "destination_path", "rmf_file", "shared_rmf_file"}:
                    if row.get(key) is not None and row[key] not in approved:
                        return Response(status_code=403)
            if path in {"/api/data/load-url", "/api/jobs/submit-url"}:
                from tests.mission_nustar import SOURCE

                # Exercise actual native grant rejection before any external
                # I/O. Only the known official observation and a deliberately
                # mismatched authority from this private session may proceed.
                expected_url = SOURCE + "/nu30001023002A01_cl.evt.gz"
                if (body.get("url") != expected_url or rejected_remote is None
                        or (body.get("rmf_file"), body.get("rmf_grant")) != rejected_remote):
                    return Response(status_code=403)
        token = next((token for target, token in armed if target == path), None)
        if token:
            armed.remove((path, token))
        response = await call_next(request)
        if token:
            message({"held": token, "status": response.status_code})
            await held[token].wait()
            del held[token]
        return response

    async def command(value):
        nonlocal response_bounds, rejected_remote
        action = value["action"]
        if action == "select":
            selected = [prepare_selection(key, paths) for key in value["keys"]]
            return [{"path": str(path), "grant": grant(path, "read")} for path in selected]
        if action == "save":
            path = paths["export"]
            return {"path": str(path), "grant": grant(path, "write")}
        if action == "hold":
            token = value["token"]
            held[token] = asyncio.Event()
            armed.append((value["path"], token))
        elif action == "release":
            event = held.get(value["token"])
            if event:
                event.set()
        elif action == "counts":
            return dict(requests)
        elif action == "seed":
            for key in value["keys"]:
                path = paths[key]
                result = await asyncio.to_thread(
                    service.load_event_list, str(path), key, file_grant=grant(path, "read"),
                    **({"additional_columns": ["DET_ID"]} if key == "nicer" else {}),
                )
                assert result["success"], result
        elif action == "reset":
            assert not manager.get_active_jobs()
            manager.clear_completed_jobs()
            state.clear_all()
            requests.clear()
            paths["export"].unlink(missing_ok=True)
            rejected_remote = None
        elif action == "allow-rejected-remote":
            assert value["response"]["path"] == str(paths["response-gz"])
            assert value["wrong"]["path"] == str(paths["rxte"])
            assert value["response"]["grant"] != value["wrong"]["grant"]
            rejected_remote = (value["response"]["path"], value["wrong"]["grant"])
        elif action == "sizes":
            return {key: path.stat().st_size for key, path in paths.items() if path.exists()}
        elif action == "supports-lzw":
            from importlib.util import find_spec

            return find_spec("uncompresspy") is not None
        elif action == "reference":
            if value["key"] == "scalar":
                time, counts, errors, fractions, _ = nicer_bins(fractions=selection_fractions())
                counts = np.where(fractions >= .9, counts, 0)
                errors = np.where(fractions >= .9, errors, 0)
            else:
                time, all_counts, all_errors, _, _ = nicer_bins(2., 30, bands=PI_BANDS)
                counts, errors = all_counts[:, 2], all_errors[:, 2]
            return {"time": time.tolist(), "counts": counts.tolist(), "counts_err": errors.tolist()}
        elif action == "verify-export":
            table = Table.read(paths["export"], format="ascii.ecsv")
            times, channels, detectors, intervals = mission_nicer.checked_observation()
            np.testing.assert_array_equal(rebuild_column(table, "time"), times)
            np.testing.assert_array_equal(table["pi"], channels)
            np.testing.assert_array_equal(table["detector_id"], detectors)
            np.testing.assert_array_equal(rebuild_metadata(table.meta, "gti"), intervals)
            np.testing.assert_allclose(table["energy"], channels / 100, rtol=2e-15, atol=0)
            assert str(table["time"].unit) == "s" and str(table["energy"].unit) == "keV"
            return len(table)
        elif action == "verify-slice":
            events = state.get_event_data(value["name"])
            start, count = value["start"], value["count"]
            times, channels, detectors, _ = mission_nicer.checked_observation()
            selected = slice(start, start + count)
            np.testing.assert_array_equal(events.time, times[selected])
            np.testing.assert_array_equal(events.pi, channels[selected])
            np.testing.assert_array_equal(events.detector_id, detectors[selected])
            np.testing.assert_allclose(events.energy, channels[selected] / 100, rtol=2e-15, atol=0)
            return len(events.time)
        elif action == "verify-mission-events":
            events = state.get_event_data(value["name"])
            if value["key"] == "rxte":
                reference = mission_rxte.reference_events()
                np.testing.assert_array_equal(events.time, reference.time)
                np.testing.assert_array_equal(events.pi, reference.pi)
                np.testing.assert_array_equal(events.gti, reference.gti)
            else:
                assert value["key"] == "nicer"
                times, channels, detectors, intervals = mission_nicer.checked_observation()
                selection = value["selection"]
                selected = slice(None)
                expected_gtis = intervals
                if "start_index" in selection:
                    start = selection["start_index"]
                    selected = slice(start, start + selection["count"])
                elif "start_time" in selection:
                    start, stop = selection["start_time"], selection["end_time"]
                    selected = (times >= start) & (times < stop)
                    expected_gtis = np.column_stack((np.maximum(intervals[:, 0], start),
                                                     np.minimum(intervals[:, 1], stop)))
                    expected_gtis = expected_gtis[expected_gtis[:, 1] > expected_gtis[:, 0]]
                np.testing.assert_array_equal(events.time, times[selected])
                np.testing.assert_array_equal(events.pi, channels[selected])
                np.testing.assert_array_equal(events.detector_id, detectors[selected])
                np.testing.assert_array_equal(events.gti, expected_gtis)
                np.testing.assert_allclose(events.energy, channels[selected] / 100, rtol=2e-15, atol=0)
            return len(events.time)
        elif action == "verify-calibrated-response":
            from tests.test_mission_response import checked_bounds

            events = state.get_event_data(value["name"])
            if response_bounds is None:
                response_bounds = checked_bounds()
            channels, lower, upper = response_bounds
            with fits.open(paths["nustar-det3"]) as hdus:
                original = hdus["EVENTS"].data
                np.testing.assert_array_equal(events.time, original["TIME"])
                np.testing.assert_array_equal(events.pi, original["PI"])
                np.testing.assert_array_equal(events.detector_id, original["DET_ID"])
                intervals = hdus["GTI"].data
                np.testing.assert_array_equal(events.gti, np.column_stack((intervals["START"], intervals["STOP"])))
                indices = np.searchsorted(channels, original["PI"])
                expected = (lower[indices].astype(float) + upper[indices]) / 2
                np.testing.assert_array_equal(events.energy, expected)
            identity = events.rmf_conversion_provenance["parameters"]["response_identity"]
            assert identity["mission"] == "NuSTAR" and identity["detector"] == "DET3"
            return len(events.time)
        else:
            raise ValueError(f"Unexpected ingestion control {action}")
        return True

    listener = socket.socket()
    requested_port = int(sys.argv[1])
    assert requested_port == 0 or 1024 <= requested_port <= 65535
    if sys.platform != "win32":
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    listener.bind(("127.0.0.1", requested_port))
    port = listener.getsockname()[1]
    listener.listen()
    server = uvicorn.Server(uvicorn.Config(app, access_log=False, log_level="warning"))
    with redirect_stdout(sys.stderr):
        task = asyncio.create_task(server.serve(sockets=[listener]))
        try:
            while not server.started:
                await asyncio.sleep(.02)
                assert not task.done()
            message({"port": port})
            while line := await asyncio.to_thread(sys.stdin.readline):
                value = json.loads(line)
                try:
                    result = await command(value)
                    message({"id": value["id"], "result": result})
                except Exception as error:
                    message({"id": value["id"], "error": str(error)})
        finally:
            for event in held.values():
                event.set()
            server.should_exit = True
            await task
            listener.close()
            manager.shutdown()
            manager._executor.shutdown(wait=True)


if __name__ == "__main__":
    with isolated_worker_standard_input():
        asyncio.run(run())
