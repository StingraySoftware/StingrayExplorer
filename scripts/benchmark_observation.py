"""Measure backend and real worker performance with the bundled RXTE observation.

This source benchmark does not measure renderer performance or installation.
The process assigns a fresh disposable grant key and never prints or saves it.
Explicit historical event-count or duration overrides select the old generator
for compatibility. Those runs cannot qualify a mission observation.
"""

from __future__ import annotations

import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
import gc
import hashlib
import json
import os
from pathlib import Path
import platform
import secrets
import sys
import threading
import time


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "python-backend"))


class ProcessTreeMetrics:
    """RSS sum sampled over this owned backend and its spawned descendants."""

    def __init__(self, interval=0.1, reference_start=None):
        import psutil

        self.root = psutil.Process()
        self.started = (
            time.perf_counter() if reference_start is None else reference_start
        )
        self.interval = interval
        self.samples = []
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._sample, daemon=True)

    def _sample(self):
        import psutil

        while not self._stop.is_set():
            resident = unique = sampled = 0
            unique_complete = True
            resident_complete = True
            denied = 0
            try:
                members = [self.root, *self.root.children(recursive=True)]
            except psutil.NoSuchProcess:
                break
            except psutil.AccessDenied:
                members = [self.root]
                resident_complete = False
                unique_complete = False
            seen = set()
            for process in members:
                try:
                    identity = (process.pid, process.create_time())
                    if identity in seen or process.status() == psutil.STATUS_ZOMBIE:
                        continue
                    seen.add(identity)
                    resident += process.memory_info().rss
                    sampled += 1
                    try:
                        memory = process.memory_full_info()
                        if hasattr(memory, "uss"):
                            unique += memory.uss
                        else:
                            unique_complete = False
                    except (psutil.NoSuchProcess, psutil.AccessDenied):
                        unique_complete = False
                except psutil.NoSuchProcess:
                    continue
                except psutil.AccessDenied:
                    denied += 1
                    resident_complete = False
                    unique_complete = False
            self.samples.append(
                {
                    "elapsed_seconds": time.perf_counter() - self.started,
                    "rss_bytes": resident,
                    "uss_bytes": unique if unique_complete else None,
                    "process_count": sampled,
                    "rss_coverage_complete": resident_complete,
                    "access_denied_processes": denied,
                }
            )
            self._stop.wait(self.interval)

    def start(self):
        self._thread.start()
        return self

    def stop(self):
        self._stop.set()
        self._thread.join(timeout=5)
        unique = [
            sample["uss_bytes"]
            for sample in self.samples
            if sample["uss_bytes"] is not None
        ]
        return {
            "method": "psutil root plus recursive descendants; 100 ms requested sample interval",
            "scope": "Source-backend benchmark process and its workers, including independent verification overhead; no renderer or Electron process",
            "rss_policy": "Sum of resident bytes; shared pages can be counted more than once",
            "uss_policy": "Overall peak is null unless every process in every sample exposes USS; partial-coverage maximum is reported separately",
            "requested_interval_seconds": self.interval,
            "sample_count": len(self.samples),
            "peak_rss_bytes": max(
                (sample["rss_bytes"] for sample in self.samples), default=0
            ),
            "rss_coverage_complete": bool(self.samples)
            and all(sample["rss_coverage_complete"] for sample in self.samples),
            "peak_uss_bytes": max(unique)
            if unique and len(unique) == len(self.samples)
            else None,
            "maximum_uss_bytes_complete_samples_only": max(unique, default=None),
            "complete_uss_samples": len(unique),
            "complete_uss_sample_count": len(unique),
            "uss_coverage_complete": bool(self.samples)
            and len(unique) == len(self.samples),
            "peak_uss_scope": "Overall workflow peak is unavailable when any sample lacks complete USS coverage; the complete-samples-only maximum can understate the actual peak",
            "peak_process_count": max(
                (sample["process_count"] for sample in self.samples), default=0
            ),
            "maximum_sample_gap_seconds": max(
                (
                    right["elapsed_seconds"] - left["elapsed_seconds"]
                    for left, right in zip(self.samples, self.samples[1:])
                ),
                default=None,
            ),
            "samples": self.samples,
            "limitation": "Peaks and short-lived processes between samples can be missed; imports and fixture generation precede sampling",
        }


def array_receipt(array):
    import numpy as np

    values = np.asarray(array)
    # The project writer clears unused x87 storage. Compare the full payload
    # without including uninitialised ABI padding or allocating a second matrix.
    x87 = values.dtype.kind in "fc" and np.finfo(values.dtype).nmant == 63
    digest = hashlib.sha256()
    block = max(1, (1 << 20) // values.itemsize)
    raw = values.view(f"V{values.itemsize}")
    for start in range(0, values.size, block):
        chunk = raw.flat[start : start + block]
        if x87:
            width = values.itemsize // (2 if values.dtype.kind == "c" else 1)
            padding = slice(10, None) if values.dtype.str[0] == "<" else slice(0, width - 10)
            chunk.view(np.uint8).reshape(-1, width)[:, padding] = 0
        digest.update(chunk)
    return {
        "shape": list(values.shape),
        "dtype": str(values.dtype),
        "bytes": values.nbytes,
        "sha256": digest.hexdigest(),
    }


def create_observation(path, count, duration, resolution, seed):
    from astropy.io import fits
    import numpy as np

    random = np.random.default_rng(seed)
    # A broad uniform event observation keeps count and exposure oracles exact.
    times = np.sort(random.uniform(0, duration, count))
    channels = random.integers(100, 900, count, dtype=np.int32)
    primary = fits.PrimaryHDU()
    events = fits.BinTableHDU.from_columns(
        [
            fits.Column(name="TIME", format="D", unit="s", array=times),
            fits.Column(name="PI", format="J", array=channels),
        ],
        name="EVENTS",
    )
    intervals = fits.BinTableHDU.from_columns(
        [
            fits.Column(name="START", format="D", unit="s", array=[0.0]),
            fits.Column(name="STOP", format="D", unit="s", array=[duration]),
        ],
        name="GTI",
    )
    for hdu in (primary, events, intervals):
        hdu.header.update(
            TELESCOP="NICER",
            INSTRUME="XTI",
            OBJECT="SYNTHETIC-BENCHMARK",
            MJDREFI=58000,
            MJDREFF=0.0,
            TIMESYS="TT",
            TIMEREF="LOCAL",
            TIMEUNIT="s",
            TIMEZERO=0.0,
            TIMEDEL=resolution,
            TSTART=0.0,
            TSTOP=duration,
        )
    fits.HDUList([primary, events, intervals]).writeto(path, checksum=True)
    return {"time": array_receipt(times), "pi": array_receipt(channels)}


def check_m82_spectrum(scientific, events, dt, duration):
    """Match the worker to direct Stingray and independently binned photon FFTs."""
    import numpy as np
    from stingray import DynamicalPowerspectrum

    curve = events.to_lc(dt)
    np.testing.assert_equal(curve.dt, dt)
    direct = DynamicalPowerspectrum(curve, segment_size=duration, norm="leahy")
    for field in ("time", "freq", "dyn_ps"):
        np.testing.assert_array_equal(getattr(scientific, field), getattr(direct, field))
    start, stop = events.gti[0]
    n = round(duration / dt)
    frames = int((stop - start) // duration)
    edges = start + np.arange(frames * n + 1) * dt
    counts = np.diff(np.searchsorted(events.time, edges)).reshape(frames, n)
    np.testing.assert_array_equal(scientific.time, edges[n // 2 :: n])
    np.testing.assert_array_equal(scientific.freq, np.fft.rfftfreq(n, dt)[1:-1])
    power = 2 * abs(np.fft.rfft(counts, axis=1)[:, 1:-1]) ** 2 / counts.sum(axis=1).mean()
    # Independent real and complex FFT implementations round near zero differently.
    np.testing.assert_allclose(scientific.dyn_ps.T, power, atol=1e-13, rtol=1e-13)
    return {
        "normalization": "leahy",
        "frequency_unit": "Hz",
        "time_unit": "s",
        "complete_segments": frames,
        "used_photons": int(counts.sum()),
        "direct_stingray_exact": True,
        "max_absolute_fft_difference": float(abs(scientific.dyn_ps.T - power).max()),
    }


def require_success(response):
    if not response.get("success"):
        raise RuntimeError(
            response.get("message") or response.get("error") or "Operation failed"
        )
    return response


def wait_until(operation, predicate, timeout=180):
    deadline = time.perf_counter() + timeout
    while time.perf_counter() < deadline:
        value = operation()
        if predicate(value):
            return value
        time.sleep(0.01)
    raise TimeoutError("The benchmark operation did not reach its required state")


def owned_children():
    import psutil

    result = set()
    for process in psutil.Process().children(recursive=True):
        try:
            result.add((process.pid, process.create_time()))
        except psutil.NoSuchProcess:
            pass
    return result


def still_alive(identities):
    import psutil

    result = set()
    for pid, created in identities:
        try:
            process = psutil.Process(pid)
            if (
                process.create_time() == created
                and process.status() != psutil.STATUS_ZOMBIE
            ):
                result.add((pid, created))
        except psutil.NoSuchProcess:
            pass
    return result


def benchmark(arguments):
    import astropy
    from astropy.io import fits
    from astropy.table import Table
    import numpy as np
    import psutil
    import scipy
    import stingray

    from services.data_service import DataService
    from services.io_utility_service import IOUtilityService
    from services.job_manager import JobManager
    from services.project_service import ProjectService
    from services.spectrum_service import SpectrumService
    from services.state_manager import StateManager
    from services.utility_helpers import issue_file_grant

    output = arguments.output.resolve()
    output.mkdir(parents=True, exist_ok=False)
    measured = arguments.events is None and arguments.duration is None
    project = output / "large-observation.srproj"
    exported = output / "full-dynamical-spectrum.fits"
    if measured:
        from tests.mission_rxte import OBSERVATION, SHA256, reference_events

        observation = OBSERVATION
        reference_events_m82 = reference_events()
        arguments.events = len(reference_events_m82.time)
        arguments.duration = float(np.diff(reference_events_m82.gti[0])[0])
        fixture = {
            "time": array_receipt(np.asarray(reference_events_m82.time, dtype=np.float64)),
            "pi": array_receipt(np.asarray(reference_events_m82.pi, dtype=np.int32)),
        }
        provenance = {
            "format": "OGIP RXTE PCA GoodXenon_2s FITS",
            "source": observation.name,
            "object": "M82_ULX",
            "obs_id": None,
            "date_obs": "2009-12-18T23:51:44",
            "sha256": SHA256,
            "clock": "TDB SOLARSYSTEM, photons centered by 2^-21 s, GTI intersection unshifted",
            "mjdref": str(reference_events_m82.mjdref),
            "gti_seconds": np.asarray(reference_events_m82.gti, dtype=float).tolist(),
        }
    else:
        observation = output / "large-observation.evt"
        seed = 20261112
        fixture = create_observation(
            observation, arguments.events, arguments.duration, arguments.dt, seed
        )
        provenance = {"format": "OGIP NICER FITS", "seed": seed, "synthetic": True}

    # Only this disposable process receives the new capability key.
    grant_key = secrets.token_hex(32)
    os.environ["STINGRAY_FILE_GRANT_SECRET"] = grant_key

    def grant(path, access):
        return issue_file_grant(str(path), access=access, secret=grant_key).grant

    timings = {}
    marks = []
    started = time.perf_counter()

    @contextmanager
    def phase(name):
        began = time.perf_counter()
        marks.append({"label": name + ":start", "elapsed_seconds": began - started})
        try:
            yield
        finally:
            ended = time.perf_counter()
            timings[name] = ended - began
            marks.append({"label": name + ":end", "elapsed_seconds": ended - started})

    state = StateManager()
    data_service = DataService(state)
    jobs = JobManager(state, data_service, max_workers=2)
    resource_marks = {"initial": jobs.memory_status()}
    metrics = ProcessTreeMetrics(reference_start=started).start()
    memory_at_start = psutil.virtual_memory()
    load_at_start = os.getloadavg() if hasattr(os, "getloadavg") else None
    try:
        with phase("import_fits"):
            loaded = require_success(
                data_service.load_event_list(
                    str(observation), "large", file_grant=grant(observation, "read")
                )
            )
        loaded_event = state.get_event_data("large")
        assert len(loaded_event.time) == arguments.events
        assert (
            array_receipt(np.asarray(loaded_event.time, dtype=np.float64))
            == fixture["time"]
        )
        assert (
            array_receipt(np.asarray(loaded_event.pi, dtype=np.int32)) == fixture["pi"]
        )
        if measured:
            for field in ("time", "pi", "energy", "detector_id", "gti", "mjdref"):
                np.testing.assert_array_equal(getattr(loaded_event, field), getattr(reference_events_m82, field))
        loaded_receipts = {
            name: array_receipt(getattr(loaded_event, name))
            for name in ("time", "pi", "energy", "detector_id", "gti")
            if getattr(loaded_event, name, None) is not None
        }
        loaded_id = state.get_event_identity("large")
        with phase("event_preview"):
            preview = require_success(data_service.get_event_list_full_preview("large"))
            assert preview["data"]["n_events"] == arguments.events
            assert len(preview["data"]["times_preview"]) == 10

        with phase("background_dynamical_total"):
            submission_started = time.perf_counter()
            submitted = require_success(
                SpectrumService(state).submit_dynamical_power_spectrum_job(
                    jobs,
                    "large",
                    arguments.dt,
                    arguments.segment_size,
                    output_name="large-dynamical",
                )
            )
            job_id = submitted["data"]["job_id"]
            first_partial_seconds = None
            while True:
                job = jobs.get_job(job_id)
                output_record = jobs.get_analysis_output(job_id)
                if (
                    first_partial_seconds is None
                    and output_record
                    and output_record["partials"]
                ):
                    first = output_record["partials"][0]
                    if first.get("error"):
                        raise RuntimeError(
                            "The real worker preview failed: " + first["error"]
                        )
                    first_partial_seconds = time.perf_counter() - submission_started
                    resource_marks["first_preview"] = jobs.memory_status()
                if not job.is_active:
                    if job.status.value != "completed":
                        raise RuntimeError(
                            f"Dynamical job {job.status.value}: {job.error}"
                        )
                    response = require_success(output_record["response"])
                    break
                if time.perf_counter() - submission_started > 180:
                    raise TimeoutError("Dynamical worker exceeded benchmark deadline")
                time.sleep(0.01)
            assert first_partial_seconds is not None
            timings["background_first_preview"] = first_partial_seconds
            wait_until(
                lambda: jobs.memory_status(), lambda item: item["reserved_bytes"] == 0
            )
            resource_marks["completed_analysis"] = jobs.memory_status()

        scientific = state.get_spectrum_data("large-dynamical")
        if measured:
            with phase("direct_stingray_and_fft"):
                provenance["comparison"] = check_m82_spectrum(
                    scientific, reference_events_m82, arguments.dt, arguments.segment_size
                )
        scientific_receipts = {
            name: array_receipt(getattr(scientific, name))
            for name in ("freq", "time", "dyn_ps")
        }
        with phase("display_json_serialization"):
            encoded = json.dumps(
                response, allow_nan=False, separators=(",", ":")
            ).encode()
            payload_bytes = len(encoded)
            del encoded
        display = response["data"]
        assert len(display["freq"]) <= 512 and len(display["time"]) <= 512
        assert len(display["dyn_ps"]) == len(display["freq"])
        assert all(len(row) == len(display["time"]) for row in display["dyn_ps"])

        before_cancel = owned_children()
        with phase("cancellation_total"):
            cancelled_submission = require_success(
                SpectrumService(state).submit_dynamical_power_spectrum_job(
                    jobs,
                    "large",
                    arguments.dt / 4,
                    arguments.segment_size,
                    output_name="cancelled-dynamical",
                )
            )
            cancelled_id = cancelled_submission["data"]["job_id"]
            wait_until(
                lambda: jobs.get_job(cancelled_id),
                lambda item: item.progress >= 0.15 or not item.is_active,
            )
            assert jobs.get_job(cancelled_id).is_active, (
                "Cancellation probe completed before it could be cancelled"
            )
            cancel_children = owned_children() - before_cancel
            assert cancel_children, (
                "The cancellation probe must reach an actual worker process"
            )
            cancel_started = time.perf_counter()
            assert jobs.cancel_job(cancelled_id)
            wait_until(
                lambda: jobs.get_job(cancelled_id),
                lambda item: item.status.value == "cancelled",
            )
            timings["cancel_public_status"] = time.perf_counter() - cancel_started
            wait_until(
                lambda: still_alive(cancel_children),
                lambda members: not members,
                timeout=20,
            )
            timings["cancel_worker_exit"] = time.perf_counter() - cancel_started
            assert state.get_spectrum_data("cancelled-dynamical") is None
            wait_until(
                lambda: jobs.memory_status(), lambda item: item["reserved_bytes"] == 0
            )
            resource_marks["cancelled_analysis"] = jobs.memory_status()

        with phase("project_save"):
            saved = require_success(
                ProjectService(state).save(
                    str(project),
                    grant(project, "write"),
                    {},
                    {"version": 1, "fields": {}},
                )
            )
        jobs.shutdown()
        jobs.clear_completed_jobs()
        state.clear_all()
        del (
            state,
            data_service,
            scientific,
            output_record,
            response,
            preview,
            loaded,
            loaded_event,
        )
        gc.collect()
        reopened_state = StateManager()
        with phase("project_open_fresh_state"):
            reopened = require_success(
                ProjectService(reopened_state).reopen(
                    str(project), grant(project, "read")
                )
            )
        reopened_scientific = reopened_state.get_spectrum_data("large-dynamical")
        for name, receipt in scientific_receipts.items():
            assert array_receipt(getattr(reopened_scientific, name)) == receipt
        for name, receipt in loaded_receipts.items():
            assert (
                array_receipt(getattr(reopened_state.get_event_data("large"), name))
                == receipt
            )
        assert reopened_state.get_event_identity("large") == loaded_id
        assert reopened_scientific.result_identity["result_id"] == display["result_id"]
        with phase("full_dynamical_fits_export_verified"):
            export_response = require_success(
                IOUtilityService(reopened_state).export_object(
                    "spectrum",
                    "large-dynamical",
                    "fits",
                    str(exported),
                    grant(exported, "write"),
                    expected_result_id=display["result_id"],
                )
            )
            assert export_response["data"]["verified"]
        with phase("independent_fits_readback"):
            with fits.open(exported) as hdus:
                for hdu in hdus:
                    assert hdu.verify_checksum() == hdu.verify_datasum() == 1
                metadata = json.loads(hdus["METADATA"].data["JSON"][0])
                assert metadata["result_id"] == display["result_id"]
                assert metadata["norm"] == "leahy"
                assert metadata["units"]["power"] == ""
            table = Table.read(exported, hdu="DATA")
            assert str(table["freq"].unit) == "Hz" and str(table["time"].unit) == "s"
            expected = np.asarray(reopened_scientific.dyn_ps)
            np.testing.assert_array_equal(
                np.asarray(table["power"]).reshape(expected.shape), expected
            )
            rows, columns = expected.shape
            np.testing.assert_array_equal(
                table["frequency_index"], np.repeat(np.arange(rows), columns)
            )
            np.testing.assert_array_equal(
                table["time_index"], np.tile(np.arange(columns), rows)
            )
            np.testing.assert_array_equal(
                table["freq"], np.repeat(np.asarray(reopened_scientific.freq), columns)
            )
            np.testing.assert_array_equal(
                table["time"], np.tile(np.asarray(reopened_scientific.time), rows)
            )
        memory = metrics.stop()

        # Compare identical display-array fields on the same scientific product.
        # This full-resolution serialization is a reference, not a historical
        # application baseline, and is deliberately outside workflow RAM sampling.
        with phase("full_resolution_json_reference"):
            reference = json.dumps(
                {
                    "freq": np.asarray(reopened_scientific.freq).tolist(),
                    "time": np.asarray(reopened_scientific.time).tolist(),
                    "dyn_ps": np.asarray(reopened_scientific.dyn_ps).tolist(),
                },
                allow_nan=False,
                separators=(",", ":"),
            ).encode()
            reference_bytes = len(reference)
            del reference
        projected_array_bytes = len(
            json.dumps(
                {key: display[key] for key in ("freq", "time", "dyn_ps")},
                allow_nan=False,
                separators=(",", ":"),
            ).encode()
        )
        resources = jobs.memory_status()
        report = {
            "schema": "stingray-explorer.observation-benchmark.v1",
            "recorded_at": datetime.now(timezone.utc).isoformat(),
            "status": "passed",
            "scope": "Source backend production services, secure file grants, and real spawned scientific workers; packaged UI measurements are separate",
            "repetitions": 1,
            "timing_policy": "One observation run, not a statistical latency estimate; concurrent system load affects elapsed times",
            "cache_policy": "No cache eviction; operating-system caches may be warm. Each scientific worker is spawned afresh.",
            "environment": {
                "python": platform.python_version(),
                "platform": platform.platform(),
                "logical_cpus": psutil.cpu_count(),
                "physical_memory_bytes": memory_at_start.total,
                "available_memory_at_start_bytes": memory_at_start.available,
                "available_memory_at_end_bytes": psutil.virtual_memory().available,
                "load_average_at_start_1_5_15_minutes": load_at_start,
                "load_average_at_end_1_5_15_minutes": os.getloadavg()
                if hasattr(os, "getloadavg")
                else None,
                "numpy": np.__version__,
                "scipy": scipy.__version__,
                "astropy": astropy.__version__,
                "stingray": stingray.__version__,
            },
            "fixture": {
                **provenance,
                "events": arguments.events,
                "duration_seconds": arguments.duration,
                "requested_dt_seconds": arguments.dt,
                "segment_size_seconds": arguments.segment_size,
                "bytes": observation.stat().st_size,
                "source_arrays": fixture,
            },
            "timings_seconds": timings,
            "phase_marks": marks,
            "memory": memory,
            "display": {
                "full_shape": scientific_receipts["dyn_ps"]["shape"],
                "display_shape": [len(display["freq"]), len(display["time"])],
                "projection": display.get("display_projection"),
                "response_json_bytes": payload_bytes,
                "projected_arrays_json_bytes": projected_array_bytes,
                "full_arrays_json_reference_bytes": reference_bytes,
                "arrays_json_reduction_fraction": 1
                - projected_array_bytes / reference_bytes,
                "reference_policy": "Same freq/time/dyn_ps fields, same full scientific matrix; reference serialization is measured after workflow RAM sampling ends",
            },
            "scientific_arrays": scientific_receipts,
            "event_arrays": loaded_receipts,
            "preservation": {
                "project_reopen_exact_arrays": True,
                "project_result_id_preserved": reopened_scientific.result_identity[
                    "result_id"
                ]
                == display["result_id"],
                "full_export_rows": len(table),
                "independent_export_reconstruction_exact": True,
                "cancelled_result_not_published": True,
            },
            "project": {
                "bytes": project.stat().st_size,
                "save_revision": saved["data"]["state_revision"],
                "open_revision": reopened["data"]["state_revision"],
            },
            "export": {
                "format": "fits",
                "bytes": exported.stat().st_size,
                "verified": True,
            },
            "job_resources_after_completion": resources,
            "job_resource_marks": resource_marks,
        }
        report_path = output / "benchmark.json"
        with report_path.open("x", encoding="utf-8") as handle:
            handle.write(json.dumps(report, indent=2) + "\n")
        print(
            json.dumps(
                {
                    "report": str(report_path),
                    "timings_seconds": timings,
                    "peak_rss_bytes": memory["peak_rss_bytes"],
                    "full_shape": report["display"]["full_shape"],
                    "display_shape": report["display"]["display_shape"],
                    "display_json_reduction_fraction": report["display"][
                        "arrays_json_reduction_fraction"
                    ],
                },
                indent=2,
            )
        )
    finally:
        metrics.stop()
        jobs.shutdown()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output", type=Path, required=True, help="New output directory"
    )
    parser.add_argument("--events", type=int, help="Legacy generator only")
    parser.add_argument("--duration", type=float, help="Legacy generator only")
    parser.add_argument("--dt", type=float)
    parser.add_argument("--segment-size", type=float, default=4)
    args = parser.parse_args()
    if not __debug__:
        parser.error("Verification requires Python assertions")
    if args.events is None and args.duration is None:
        args.dt = 1 / 8192 if args.dt is None else args.dt
        # Exact binary bin boundaries permit an independent searchsorted oracle.
        if args.dt not in [2.0 ** -i for i in range(3, 16)] or args.segment_size not in (2, 4, 8, 16, 32):
            parser.error("For M82 use dt = 2^-3 to 2^-15 s and a 2, 4, 8, 16 or 32 s segment")
    else:
        args.events = 2_000_000 if args.events is None else args.events
        args.duration = 4096 if args.duration is None else args.duration
        args.dt = 1 / 512 if args.dt is None else args.dt
        if args.events <= 0 or args.duration <= 0 or args.dt <= 0 or args.segment_size <= 0:
            parser.error("Event counts, duration, dt and segment size must be positive")
    benchmark(args)
