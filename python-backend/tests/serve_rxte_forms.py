"""Run just the mission form routes on loopback for the renderer integration test."""

import asyncio
from contextlib import redirect_stdout
import json
from pathlib import Path
import socket
import sys
import time

from fastapi import FastAPI, Request, Response
from stingray.varenergyspectrum import CovarianceSpectrum
import uvicorn

from routes.correlation_routes import auto_correlation, cross_correlation
from routes.data_routes import (
    delete_event_list,
    get_event_list_full_preview,
    get_event_list_info,
    list_event_lists,
    preview_event_selection,
)
from routes.lightcurve_routes import (
    create_lightcurve_from_event_list,
    delete_lightcurve,
    get_lightcurve_data,
    list_lightcurves,
)
from routes.result_routes import list_stored_results
from routes.schema_routes import get_form_schema
from routes.spectrum_routes import (
    band_rms,
    create_averaged_power_spectrum,
    create_dynamical_power_spectrum,
    create_power_spectrum,
    delete_spectrum,
    list_spectra,
    modulation_upper_limit,
    rebin_spectrum,
    renormalize_spectrum,
    significant_powers,
    subtract_white_noise,
    white_noise_level,
)
from routes.timing_routes import (
    calculate_coherence, calculate_power_colors, calculate_time_lags, create_bispectrum,
)
from routes.varenergy_routes import (
    avg_covariance_spectrum,
    color_evolution,
    excess_variance,
    lag_spectrum,
    rms_spectrum,
    variable_energy_spectrum,
)
from services.state_manager import StateManager
from tests.mission_worker_stdio import isolated_worker_standard_input
from tests.mission_rxte import load_observation
from tests.rxte_bispectrum_cases import bispectrum_cases
from tests.rxte_correlation_cases import correlation_cases
from tests.rxte_event_cases import add_inspection
from tests.rxte_power_cases import allowed_power_requests, averaged_request
from tests.rxte_timing_cases import timing_cases


async def run():
    # Keep the packaged app and its private workspace entirely separate.
    # Expose no file or management endpoints. Worker routes are opt-in. Only the exact recorded
    # requests for this session's observation ID are permitted. Named
    # results exist only in this process's disposable in-memory state.
    state = StateManager()
    load_observation(state)
    identity = state.get_event_identity("m82")
    add_inspection(state)
    if "--diagnostic-curves" in sys.argv[2:]:
        from tests.mission_cyg import add_count_curve
        from tests.rxte_power_cases import add_difference_curve

        add_count_curve(state)
        add_difference_curve(state)
    inspection = state.get_event_identity("inspection")
    root = Path(__file__).resolve().parents[2]
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    app.state.state_manager = state
    app.state.performance_monitor = None
    app.add_api_route("/api/data/", list_event_lists, methods=["GET"])
    app.add_api_route("/api/data/{name}", get_event_list_info, methods=["GET"])
    app.add_api_route("/api/data/{name}/full-preview", get_event_list_full_preview, methods=["GET"])
    app.add_api_route("/api/data/{name}", delete_event_list, methods=["DELETE"])
    app.add_api_route("/api/results/stored", list_stored_results, methods=["GET"])
    app.add_api_route("/api/schemas/{form}", get_form_schema, methods=["GET"])
    allowed = {}
    create_curve = "/api/lightcurve/from-event-list"
    named_curve = "/api/lightcurve/stored/curve"
    curve_label = "m82/01 + PCA"
    app.add_api_route(create_curve, create_lightcurve_from_event_list, methods=["POST"])
    app.add_api_route("/api/lightcurve/", list_lightcurves, methods=["GET"])
    app.add_api_route(named_curve, get_lightcurve_data, methods=["GET"])
    app.add_api_route(named_curve, delete_lightcurve, methods=["DELETE"])
    app.add_api_route("/api/lightcurve/{name}", delete_lightcurve, methods=["DELETE"])
    allowed[create_curve] = [
        dict(event_list_name="m82", expected_dataset_id=identity, dt=dt, output_name=name)
        for dt, name in ((1, curve_label), (1, "m82_lc"), (0.3, "m82_round"))
    ]
    prefix = "/api/spectrum/"
    app.add_api_route(prefix + "{name}", delete_spectrum, methods=["DELETE"])
    averaged = prefix + "averaged-power-spectrum"
    app.add_api_route(prefix, list_spectra, methods=["GET"])
    app.add_api_route(averaged, create_averaged_power_spectrum, methods=["POST"])
    allowed[averaged] = [averaged_request(identity)]
    toolkit = {
        prefix + "power-spectrum": create_power_spectrum,
        prefix + "rebin": rebin_spectrum,
        prefix + "renormalize": renormalize_spectrum,
        prefix + "white-noise-level": white_noise_level,
        prefix + "significant-powers": significant_powers,
        prefix + "band-rms": band_rms,
        prefix + "modulation-upper-limit": modulation_upper_limit,
        prefix + "subtract-white-noise": subtract_white_noise,
    }
    for route, handler in toolkit.items():
        app.add_api_route(route, handler, methods=["POST"])
    correlations = correlation_cases(state)
    bispectrum = "/api/timing/bispectrum"
    allowed[bispectrum] = list(bispectrum_cases(state).values())
    app.add_api_route(bispectrum, create_bispectrum, methods=["POST"])
    timings = timing_cases(state)
    for name, handler in (("coherence", calculate_coherence), ("time-lags", calculate_time_lags)):
        route = f"/api/timing/{name}"
        defaults = (dict(intrinsic_adjust_bias=False) if name == "coherence"
                    else dict(spectrum_type="averaged"))
        allowed[route] = [defaults | payload for payload in timings[name].values()]
        app.add_api_route(route, handler, methods=["POST"])
    allowed["/api/timing/time-lags"].append(
        dict(timings["time-lags"]["lags"], spectrum_type="averaged", freq_range=[1.001, 1.01])
    )
    for name, handler in (("auto", auto_correlation), ("cross", cross_correlation)):
        route = f"/api/correlation/{name}-correlation"
        allowed[route] = [
            payload for payload in correlations.values()
            if ("event_list_name" in payload) == (name == "auto")
        ]
        app.add_api_route(route, handler, methods=["POST"])
    preview = "/api/data/selection-preview"
    app.add_api_route(preview, preview_event_selection, methods=["POST"])
    allowed[preview] = [
        dict(event_list_name="m82", expected_dataset_id=identity, selection={"energy_range": limits})
        for limits in ([0.5, 3], [0.5, 2], [2, 10])
    ]

    def add_form(path, handler, filename):
        saved = json.loads((root / "src/test" / filename).read_bytes())
        allowed[path] = [
            dict(item["request"], expected_dataset_id=identity)
            for item in saved.values()
            if isinstance(item, dict) and "request" in item
        ]
        app.add_api_route(path, handler, methods=["POST"])

    add_form(
        "/api/varenergy/avg-covariance-spectrum",
        avg_covariance_spectrum,
        "rxteAvgCovariance.json",
    )
    colours = "/api/varenergy/color-evolution"
    add_form(colours, color_evolution, "rxteColor.json")
    # The form omits disabled inputs. The API client sends explicit nulls.
    for payload in allowed[colours]:
        payload.setdefault("color2_soft", None)
        payload.setdefault("color2_hard", None)
    default = next(p for p in allowed[colours] if p["segment_size"] == 16)
    allowed[colours].extend([
        dict(default, segment_size=0.01),
        dict(default, color1_soft=[0.5, 1.1], color2_soft=[0.5, 1.1]),
    ])
    add_form("/api/varenergy/excess-variance", excess_variance, "rxteVariance.json")
    add_form("/api/varenergy/rms-spectrum", rms_spectrum, "rxteRms.json")
    add_form("/api/varenergy/lag-spectrum", lag_spectrum, "rxteLag.json")
    add_form(
        "/api/varenergy/variable-energy-spectrum",
        variable_energy_spectrum,
        "rxteVariable.json",
    )

    power_colors = "/api/timing/power-colors"
    power_capture = json.loads((root / "src/test/rxtePowerColors.json").read_bytes())
    power_request = dict(power_capture["request"], expected_dataset_id=identity)
    allowed[power_colors] = [
        power_request,
        {k: v for k, v in power_request.items() if k != "output_name"},
        dict(event_list_name="m82", expected_dataset_id=identity, dt=1/64,
             segment_size=512, freq_ranges={
                 "A": [1/256, 1/32], "B": [1/32, .25], "C": [.25, 2], "D": [2, 16],
             }),
    ]
    allowed[preview].append(dict(event_list_name="m82", expected_dataset_id=identity,
                                 selection=dict(pi_range=[0, 64])))
    app.add_api_route(power_colors, calculate_power_colors, methods=["POST"])

    dynamic = prefix + "dynamical-power-spectrum"
    dynamic_capture = json.loads((root / "src/test/rxteDynamical.json").read_bytes())
    dynamic_request = dict(dynamic_capture["request"], expected_dataset_id=identity)
    allowed[dynamic] = [
        dynamic_request,
        {k: v for k, v in dynamic_request.items() if k != "output_name"},
    ]
    app.add_api_route(dynamic, create_dynamical_power_spectrum, methods=["POST"])
    cross_children = {}
    cross_delay = "/api/modeling/cross-delay"
    if "--cross-workflows" in sys.argv[2:]:
        from routes.modeling_routes import fit_delay
        from routes.spectrum_routes import (
            complex_covariance, cospectral_significance, create_averaged_cross_spectrum,
            create_cross_spectrum, lightcurve_pair, renormalize_cross,
        )
        from tests.test_curve_pairs import install

        curve_request, _, _ = install(state)
        pair_endpoint = prefix + "lightcurve-pair"
        app.add_api_route(pair_endpoint, lightcurve_pair, methods=["POST"])
        allowed[pair_endpoint] = [
            dict(curve_request, operation="averaged_cross_spectrum", segment_size=2, norm="leahy",
                 output_name="curve_pair_view"),
            dict(curve_request, operation="dynamical_cross_spectrum", segment_size=2, norm="leahy",
                 output_name="curve-map-view", background=True),
            dict(curve_request, operation="time_lags", segment_size=2),
            dict(curve_request, operation="coherence", segment_size=2, intrinsic_adjust_bias=False),
        ]
        for route, handler, fields in (
            ("renormalize-cross", renormalize_cross, dict(norm="frac", output_name="curve-frac-view")),
            ("cospectral-significance", cospectral_significance,
             dict(alpha=0.05, independent_noise=True, output_name="curve-peaks-view", background=True)),
            ("complex-covariance", complex_covariance, dict(reference_noise=None, output_name="curve-covariance-view")),
        ):
            endpoint = prefix + route
            app.add_api_route(endpoint, handler, methods=["POST"])
            allowed[endpoint] = []
            cross_children[endpoint] = fields

        cross_capture = json.loads((root / "src/test/rxteCrossSpectrum.json").read_bytes())
        delay_capture = json.loads((root / "src/test/rxteCrossDelayView.json").read_bytes())
        app.add_api_route(cross_delay, fit_delay, methods=["POST"])
        allowed[cross_delay] = []
        for key, route, handler in (
            ("single", "cross-spectrum", create_cross_spectrum),
            ("averaged", "averaged-cross-spectrum", create_averaged_cross_spectrum),
        ):
            request = dict(cross_capture[key]["request"], expected_dataset_ids=[identity, identity])
            endpoint = prefix + route
            app.add_api_route(endpoint, handler, methods=["POST"])
            allowed[endpoint] = [
                request,
                {k: v for k, v in request.items() if k != "output_name"},
                dict(request, output_name="m82_cross_pending", background=True),
                dict(request, output_name="m82_cross_complete", background=True),
            ]
            lag_request = {k: v for k, v in request.items() if k not in ("norm", "output_name")}
            if key == "single":
                lag_request["spectrum_type"] = "single"
            else:
                allowed["/api/timing/coherence"].append(dict(lag_request, intrinsic_adjust_bias=False))
                lag_request["spectrum_type"] = "averaged"
            allowed["/api/timing/time-lags"].append(lag_request)
        allowed[preview].append(dict(event_list_name="m82", expected_dataset_id=identity,
                                     selection=dict(pi_range=[64, 256])))
        rounded = json.loads((root / "src/test/rxteCrossHandoff.json").read_bytes())["rounded"]
        request = {
            k: v for k, v in rounded["request"].items() if k != "operation"
        } | dict(expected_dataset_ids=[identity, identity])
        allowed[prefix + "averaged-cross-spectrum"].append(request)
        timing = {k: v for k, v in request.items() if k not in ("norm", "output_name")}
        timing.update(dt=rounded["parameters"]["dt"], segment_size=rounded["parameters"]["segment_size"])
        allowed["/api/timing/time-lags"].append(dict(timing, spectrum_type="averaged"))
        allowed["/api/timing/coherence"].append(dict(timing, intrinsic_adjust_bias=False))
    mission_io = "--mission-io" in sys.argv[2:]
    mission_prefix = "/api/utilities/mission-io/"
    if mission_io:
        from routes.mission_io_routes import (
            convert_pi_to_energy, get_mission_info, identify_mission_source, list_mission_capabilities,
        )
        from tests.mission_nicer import load_observation as load_nicer

        nicer = load_nicer(state)
        nicer_capture = json.loads((root / "src/test/nicerMissionIO.json").read_bytes())
        measured = state.get_event_data("m82")
        incomplete = measured.apply_mask(slice(0, 17))
        for field in ("mission", "instr", "mode", "header"):
            setattr(incomplete, field, None)
        state.add_event_data("unknown-m82", incomplete)
        incomplete_id = state.get_event_identity("unknown-m82")
        header_only = measured.apply_mask(slice(17, 34))
        header_only.header = measured.header
        for field in ("mission", "instr", "mode"):
            setattr(header_only, field, None)
        state.add_event_data("header-m82", header_only)
        header_id = state.get_event_identity("header-m82")
        app.add_api_route(mission_prefix + "capabilities", list_mission_capabilities, methods=["GET"])
        app.add_api_route(mission_prefix + "info", get_mission_info, methods=["POST"])
        app.add_api_route(mission_prefix + "identify", identify_mission_source, methods=["POST"])
        app.add_api_route(mission_prefix + "convert-pi", convert_pi_to_energy, methods=["POST"])
        original = dict(event_list_name="m82", expected_dataset_id=identity)
        allowed[mission_prefix + "info"] = [
            dict(mission=mission, instrument="PCA", **(dict(mode=mode) if mode else {}))
            for mission in ("xte", "XTE") for mode in (None, "GoodXenon_2s", "NOT_A_MODE")
        ]
        allowed[mission_prefix + "identify"] = [
            original, dict(original, mission_override="XMM"),
            dict(event_list_name="unknown-m82", expected_dataset_id=incomplete_id),
            dict(event_list_name="header-m82", expected_dataset_id=header_id),
        ]
        actual_epoch = json.loads((root / "src/test/rxteMissionIO.json").read_bytes())["epoch"]
        allowed[mission_prefix + "convert-pi"] = [
            original, dict(original, save_as="m82-rough"),
            dict(pi_values=measured.pi[:3].tolist(), mission_override="XTE",
                 instrument_override="PCA", epoch_mjd=actual_epoch,
                 detector_ids=[int(measured.detector_id[0])]),
            dict(pi_values=nicer.pi[:3].tolist(), mission_override="NICER",
                 epoch_mjd=nicer_capture["epoch"]),
        ]
    simulator_workflows = "--simulator-workflows" in sys.argv[2:]
    simulator_races = "--simulator-races" in sys.argv[2:]
    if simulator_races and not simulator_workflows:
        raise ValueError("Simulator race tests require the simulator routes")
    simulator_prefix = "/api/simulator/"
    if simulator_workflows:
        from routes.simulator_routes import (
            generate_simulated_observation, get_qpo_recovery, get_simulated_observation,
            list_qpo_recoveries, list_simulated_observations, recover_simulated_qpo,
        )
        from services.simulator_service import SimulatorService
        from tests.rxte_simulator_cases import (
            fixed_recovery_request, generation_request, recovery_request,
        )

        measured_request = generation_request()
        # A genuine generated product with deliberately damaged numerical
        # contents exercises catalogue refusal without a fabricated response.
        bad_name = "damaged_m82_model"
        result = SimulatorService(state).generate(
            dict(measured_request, output_name=bad_name, background=False)
        )
        if not result["success"]:
            raise RuntimeError(result["message"])
        state.get_analysis_result(bad_name)["counts"][0] += 1
        for route, handler in (
            ("observations", list_simulated_observations),
            ("observations/{name}", get_simulated_observation),
            ("recoveries", list_qpo_recoveries),
            ("recoveries/{name}", get_qpo_recovery),
        ):
            app.add_api_route(simulator_prefix + route, handler, methods=["GET"])
        app.add_api_route(simulator_prefix + "generate", generate_simulated_observation, methods=["POST"])
        app.add_api_route(simulator_prefix + "recover", recover_simulated_qpo, methods=["POST"])
        allowed[simulator_prefix + "generate"] = [measured_request]
        # Bind the recovery request to the actual generated identity when
        # it becomes available, never to a fabricated identifier.
        allowed[simulator_prefix + "recover"] = []
        if simulator_races:
            from tests.rxte_simulator_cases import (
                SPARSE_ALTERNATE, SPARSE_OBSERVATION, SPARSE_RECOVERY,
                projection_generation_request, projection_recovery_request,
                sparse_generation_request, sparse_recovery_request,
            )

            simulator = SimulatorService(state)

            def seed_sparse(name, seed=1606):
                result = simulator.generate(dict(sparse_generation_request(name, seed), background=False))
                if not result["success"]:
                    raise RuntimeError(result["message"])

            seed_sparse(SPARSE_OBSERVATION)
            seed_sparse(SPARSE_ALTERNATE, 1607)
            result = simulator.recover(dict(sparse_recovery_request(state), background=False))
            if not result["success"]:
                raise RuntimeError(result["message"])

            race_names = ("away", "restored", "restart", "concurrent", "cancel", "tab")
            allowed[simulator_prefix + "generate"].extend(
                sparse_generation_request(name)
                for name in (SPARSE_OBSERVATION, *(f"m82_race_{suffix}" for suffix in race_names))
            )
            allowed[simulator_prefix + "generate"].append(projection_generation_request())

    manager = None
    budget = None
    memory_release = None
    if "--dynamical-jobs" in sys.argv[2:] or simulator_workflows:
        from routes.job_routes import cancel_job, get_job, get_job_partials, get_job_result, list_jobs
        from services.data_service import DataService
        from services.job_manager import JobManager
        from services.job_memory import JobMemoryBudget

        budget = JobMemoryBudget(1, budget_bytes=1024**3)
        manager = JobManager(state, DataService(state), max_workers=1, memory_budget=budget)
        app.state.job_manager = manager
        if "--dynamical-jobs" in sys.argv[2:]:
            allowed[dynamic].extend([
                dict(dynamic_request, output_name=name, background=True)
                for name in ("dynamic_background", "dynamic_pending", "dynamic_running")
            ])
            allowed[dynamic].append(dict(dynamic_request, output_name="dynamic_refused",
                                         segment_size=512, background=True))
            allowed[dynamic].append(dict(dynamic_request, output_name="dynamic_preview",
                                         dt=1/32768, segment_size=1, norm="frac", background=True))
        app.add_api_route("/api/jobs/", list_jobs, methods=["GET"])
        app.add_api_route("/api/jobs/{job_id}", get_job, methods=["GET"])
        app.add_api_route("/api/jobs/{job_id}/result", get_job_result, methods=["GET"])
        app.add_api_route("/api/jobs/{job_id}/partials", get_job_partials, methods=["GET"])
        app.add_api_route("/api/jobs/{job_id}/cancel", cancel_job, methods=["POST"])

    # A test may hold one real response until the page changes. The control
    # channel is the parent process pipe, never a network management route.
    release = asyncio.Event()
    hold = None
    simulator_submissions = {"generate": 0, "recover": 0}

    @app.middleware("http")
    async def restrict(request: Request, call_next):
        nonlocal hold
        if (
            request.headers.get("host") != f"127.0.0.1:{port}"
            or "origin" in request.headers
        ):
            return Response(status_code=403)
        # Deletions require the exact temporary product and its current ID.
        # No file or general management routes are exposed.
        if request.url.path == named_curve:
            handle = state.get_lightcurve_identity(curve_label)
            if (
                not handle
                or request.query_params.get("name") != curve_label
                or request.query_params.get("expected_result_id") != handle
            ):
                return Response(status_code=403)
        elif request.method == "DELETE" and request.url.path == "/api/lightcurve/m82_lc":
            handle = state.get_lightcurve_identity("m82_lc")
            if not handle or request.query_params.multi_items() != [("expected_result_id", handle)]:
                return Response(status_code=403)
        elif request.method == "DELETE" and request.url.path == prefix + "m82_again":
            product = state.get_spectrum_data("m82_again")
            if product is None or request.query_params.multi_items() != [
                ("expected_result_id", product.result_identity["result_id"])
            ]:
                return Response(status_code=403)
        elif request.method == "DELETE":
            if request.url.path != "/api/data/inspection" or request.query_params.multi_items() != [
                ("expected_dataset_id", inspection)
            ]:
                return Response(status_code=403)
        if request.method == "GET" and request.url.path.startswith("/api/data/") and request.url.path != "/api/data/":
            expected = {
                "/api/data/inspection": inspection,
                "/api/data/m82": identity,
                "/api/data/m82/full-preview": identity,
            }.get(request.url.path)
            if not expected or request.query_params.get("expected_dataset_id") != expected:
                return Response(status_code=403)
        if request.url.path == "/api/jobs/" and manager is not None and request.method == "GET":
            return await call_next(request)
        if request.url.path.startswith("/api/jobs/"):
            parts = request.url.path.split("/")[3:]
            job = manager.get_job(parts[0]) if manager and parts else None
            if job is None:
                return Response(status_code=403)
            allowed_job_paths = (
                request.method == "GET" and (len(parts) == 1 or parts[1:] in (["result"], ["partials"]))
                or request.method == "POST" and parts[1:] == ["cancel"]
            )
            if not allowed_job_paths:
                return Response(status_code=403)
            response = await call_next(request)
            job_holds = {
                "simulator-generation-result": "Time-domain observation simulation",
                "simulator-recovery-result": "Empirical QPO injection recovery",
            }
            if (simulator_races and request.method == "GET" and parts[1:] == ["result"]
                    and job_holds.get(hold) == job.display_name):
                action, hold = hold, None
                print("held", action, response.status_code, file=sys.__stdout__, flush=True)
                await asyncio.wait_for(release.wait(), timeout=60)
            return response
        if request.method == "POST":
            if simulator_races and request.url.path in (simulator_prefix + "generate", simulator_prefix + "recover"):
                simulator_submissions[request.url.path.removeprefix(simulator_prefix)] += 1
            if (
                (request.url.path not in allowed and request.url.path not in toolkit)
                or not 0 < int(request.headers.get("content-length", 0)) <= 4096
            ):
                return Response(status_code=403)
            if request.url.path in toolkit:
                accepted = allowed_power_requests(state, request.url.path.removeprefix(prefix))
            elif request.url.path in cross_children:
                parent = state.get_spectrum_data("curve_pair_view")
                accepted = [] if parent is None else [
                    dict(cross_children[request.url.path], name="curve_pair_view",
                         expected_result_id=parent.result_identity["result_id"])
                ]
            elif request.url.path == cross_delay:
                parent = state.get_spectrum_data("m82_cross_single")
                accepted = [] if parent is None else [
                    dict(delay_capture["params"], name="m82_cross_single",
                         expected_result_id=parent.result_identity["result_id"],
                         output_name=name, background=True)
                    for name in ("m82_delay_single", "m82_delay_cancel")
                ]
            elif simulator_workflows and request.url.path == simulator_prefix + "recover":
                current = recovery_request(state)
                accepted = [] if current is None else [
                    current, dict(current, output_name="m82_renderer_cancel"),
                    fixed_recovery_request(state),
                ]
                if simulator_races:
                    candidates = [sparse_recovery_request(state, name) for name in (
                        SPARSE_RECOVERY, *(f"m82_recovery_{suffix}" for suffix in (*race_names, "source", "replace"))
                    )]
                    candidates.append(sparse_recovery_request(state, "m82_recovery_concurrent", SPARSE_ALTERNATE))
                    candidates.append(projection_recovery_request(state))
                    accepted.extend(candidate for candidate in candidates if candidate is not None)
            else:
                accepted = allowed[request.url.path]
            if await request.json() not in accepted:
                return Response(status_code=422)
        response = await call_next(request)
        held_path = mission_prefix + "identify" if hold == "mission-identify" else prefix + (hold or "")
        if hold and request.url.path == held_path:
            action, hold = hold, None
            print("held", action, response.status_code, file=sys.__stdout__, flush=True)
            await asyncio.wait_for(release.wait(), timeout=20)
        return response

    with socket.socket() as sock:
        # A lifecycle regression relaunches this process on its own previous
        # ephemeral port. Never share a listener or bind a public interface.
        requested_port = int(sys.argv[1]) if len(sys.argv) > 1 else 0
        if requested_port and not 1024 <= requested_port <= 65535:
            raise ValueError("Invalid mission service port")
        if sys.platform != "win32":
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(("127.0.0.1", requested_port))
        port = sock.getsockname()[1]
        server = uvicorn.Server(
            uvicorn.Config(app, access_log=False, log_level="warning")
        )
        running = asyncio.create_task(server.serve(sockets=[sock]))
        while not server.started:
            if running.done():
                await running
                raise RuntimeError("Mission form service did not start")
            await asyncio.sleep(0.01)
        policy = (
            "threshold"
            if hasattr(CovarianceSpectrum, "check_phot_per_segment")
            else "legacy"
        )
        print(port, policy, file=sys.__stdout__, flush=True)
        try:
            # EOF also closes the listener if the test worker exits early.
            while command := await asyncio.to_thread(sys.stdin.readline):
                action = command.strip()
                if action == "release":
                    release.set()
                elif action in {"white-noise-level", "significant-powers", "modulation-upper-limit"}:
                    release.clear()
                    hold = action
                    print("armed", action, file=sys.__stdout__, flush=True)
                elif action == "mission-identify" and mission_io:
                    release.clear()
                    hold = action
                    print("armed", action, file=sys.__stdout__, flush=True)
                elif action in {"simulator-generation-result", "simulator-recovery-result"} and simulator_races:
                    release.clear()
                    hold = action
                    print("armed", action, file=sys.__stdout__, flush=True)
                elif action == "replace-simulator-parent" and simulator_races:
                    assert state.remove_analysis_result(SPARSE_OBSERVATION)
                    assert state.remove_lightcurve_data(SPARSE_OBSERVATION + "_lc")
                    # The replacement is another real seeded simulation of
                    # the same narrow-band observing design and name.
                    seed_sparse(SPARSE_OBSERVATION, 1607)
                    print(action, "done", file=sys.__stdout__, flush=True)
                elif action == "count-simulator-submissions" and simulator_races:
                    print("simulator submissions", simulator_submissions["generate"],
                          simulator_submissions["recover"], file=sys.__stdout__, flush=True)
                elif action == "replace-mission-header" and mission_io:
                    replacement = measured.apply_mask(slice(34, 51))
                    state.add_event_data("header-m82", replacement)
                    print(action, "done", file=sys.__stdout__, flush=True)
                elif action == "clear-mission-workspace" and mission_io:
                    state.clear_all()
                    print(action, "done", file=sys.__stdout__, flush=True)
                elif action == "reserve-worker-memory" and budget is not None and memory_release is None:
                    deadline = time.monotonic() + 10
                    memory_release = await asyncio.to_thread(
                        budget.acquire_worker, "mission-test-reservation", budget.worker_budget_bytes,
                        lambda: time.monotonic() >= deadline,
                    )
                    if memory_release is None:
                        raise RuntimeError("Could not reserve memory for the admission test")
                    print("memory reserved", file=sys.__stdout__, flush=True)
                elif action == "release-worker-memory" and memory_release is not None:
                    memory_release()
                    memory_release = None
                else:
                    raise ValueError("Unexpected response synchronization command")
        finally:
            release.set()
            server.should_exit = True
            try:
                await running
            finally:
                if memory_release is not None:
                    memory_release()
                if manager is not None:
                    await asyncio.to_thread(manager.shutdown)


if __name__ == "__main__":
    with isolated_worker_standard_input(), redirect_stdout(sys.stderr):
        asyncio.run(run())
