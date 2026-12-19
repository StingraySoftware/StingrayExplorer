"""Full-clock correction tests with independent forward and reverse models."""

import numpy as np
import pytest
from services.state_manager import StateManager
from tests.mission_rxte import geocentric_input, local_epoch_events
from tests.test_process_jobs import _client, _wait, worker_application


@pytest.fixture
def app():
    yield from worker_application(StateManager())


def install(state, method="geocentric"):
    events = local_epoch_events()
    if method == "geocentric":
        # Derive a coarse clock directly from the measured events. Reversing
        # whole rows keeps genuinely distinct photons that share a clock tick.
        rows = np.flatnonzero((events.time >= 0) & (events.time < 10))[::-1]
        selected = events.apply_mask(rows, inplace=False)
        selected.dt = 1 / 16
        selected.time = np.floor(selected.time / selected.dt) * selected.dt
        selected.gti = np.array([[0, 4], [7, 10]], dtype=np.longdouble)
        assert np.any(np.diff(selected.time) == 0) and np.any(np.diff(selected.time) < 0)
        source, parameters = geocentric_input(selected)
        assert len(source.time) == len(np.unique(rows)) == 372
    else:
        source = events.apply_mask((events.time >= 0) & (events.time < 82), inplace=False)
        source.gti = source.time[[0, 990, 1170, -1]].reshape(2, 2).copy()
        parameters = dict(
            period_s=4080.0,
            axis_light_s=12.0,
            eccentricity=0.37,
            omega_deg=62.0,
            periastron_s="500",
        )
    source.weight = source.energy / source.energy.max()
    state.add_event_data("input", source)
    return dict(
        event_list_name="input",
        expected_dataset_id=state.get_event_identity("input"),
        output_name="corrected",
        method=method,
        **parameters,
    )


def run(state, request):
    from services.pulsar_delays import DelayRequest, DelayService

    return DelayService(state).run(DelayRequest(**request))


def test_geocentric_delay_matches_offline_astropy_and_preserves_input():
    from astropy import units as u
    from astropy.coordinates import SkyCoord, EarthLocation
    from astropy.time import Time, TimeDelta
    from astropy.utils import iers

    state = StateManager()
    args = install(state)
    original = state.get_event_data("input")
    before = original.time.copy()
    result = run(state, args)
    assert result["success"], result
    corrected = state.get_event_data("corrected")
    assert (
        corrected.timesys.lower() == "tdb"
        and corrected.timeref.lower() == "solarsystem"
    )
    assert corrected.ephem.lower() == "erfa-epv00"
    assert (
        corrected.event_lineage["parents"][0]["dataset_id"]
        == args["expected_dataset_id"]
    )
    assert result["data"]["dataset_id"] != args["expected_dataset_id"]
    assert original.timesys == "tt" and original.timeref == "geocenter"
    np.testing.assert_array_equal(original.time, before)
    for attr in ("pi", "energy", "weight", "dt", "detector_id"):
        np.testing.assert_array_equal(getattr(original, attr), getattr(corrected, attr))
    for raw, output in [(before, corrected.time), (original.gti, corrected.gti)]:
        with iers.conf.set_temp("auto_download", False):
            day = int(original.mjdref)
            fraction = original.mjdref - day
            epoch = Time(day, fraction, format="mjd", scale="tt")
            t = epoch + TimeDelta(raw, format="sec")
            target = SkyCoord(args["ra_deg"] * u.deg, args["dec_deg"] * u.deg)
            delay = t.light_travel_time(
                target,
                location=EarthLocation.from_geocentric(0, 0, 0, unit=u.m),
                ephemeris="builtin",
            )
            expected = (t.tdb + delay - Time(day, fraction, format="mjd", scale="tdb")).sec
        np.testing.assert_allclose(output, expected, rtol=0, atol=1e-8)
    assert not run(state, args)["success"]
    assert not run(
        state,
        dict(
            args,
            event_list_name="corrected",
            output_name="again",
            expected_dataset_id=state.get_event_identity("corrected"),
        ),
    )["success"]


@pytest.mark.parametrize("ecc", [0.0, 0.37, 0.82])
def test_orbital_inverse_recovers_known_emission_times(ecc):
    from scipy.optimize import brentq

    state = StateManager()
    args = install(state, "binary")
    # Trial orbit spanning four full cycles of the measured arrivals. Keep
    # the projected orbital speed of the longer period used in the worker.
    args.update(eccentricity=ecc, period_s=20.4, axis_light_s=0.06, periastron_s="41")
    arrival = state.get_event_data("input").time
    assert np.ptp(arrival) > 4 * args["period_s"]
    omega = np.deg2rad(args["omega_deg"])
    projection = args["axis_light_s"] * np.array([np.sin(omega), np.cos(omega)])

    def forward(anomaly):
        emit = 41 + args["period_s"] * (anomaly - ecc * np.sin(anomaly)) / (2 * np.pi)
        xy = np.array([np.cos(anomaly) - ecc, np.sqrt(1 - ecc**2) * np.sin(anomaly)])
        return emit, emit + projection @ xy

    # Invert the unwrapped forward map independently for each measured photon.
    roots = [brentq(lambda x: forward(x)[1] - t, -6*np.pi, 6*np.pi, xtol=1e-14) for t in arrival]
    emit, predicted = forward(np.array(roots))
    np.testing.assert_allclose(predicted, arrival, rtol=0, atol=3e-12)
    result = run(state, args)
    assert result["success"], result
    corrected = state.get_event_data("corrected")
    assert corrected.timeref.lower() == "source"
    np.testing.assert_allclose(corrected.time, emit, rtol=0, atol=3e-12)
    np.testing.assert_array_equal(
        corrected.gti, corrected.time[[0, 990, 1170, -1]].reshape(2, 2)
    )
    assert not run(
        state,
        dict(
            args,
            event_list_name="corrected",
            output_name="again",
            expected_dataset_id=state.get_event_identity("corrected"),
        ),
    )["success"]


@pytest.mark.parametrize(
    "case", ["spacecraft", "unknown", "epoch", "resolution", "stale"]
)
def test_corrections_refuse_ambiguous_clocks_or_stale_parents(case):
    state = StateManager()
    args = install(state)
    source = state.get_event_data("input")
    if case == "spacecraft":
        source.timeref = "LOCAL"
    if case == "unknown":
        source.timesys = None
    if case == "epoch":
        source.mjdref = 0.0
    if case == "resolution":
        # Rebase again so a photon and its neighbouring representable GTI
        # edge collapse on addition of the much larger geometric delay.
        source.change_mjdref(source.mjdref - 3 / 1024, inplace=True)
        photon = source.time[np.argmin(abs(source.time))]
        lower = np.nextafter(photon, np.longdouble(-np.inf))
        assert lower < photon
        source.gti = np.array([[lower, source.gti[-1, 1]]], dtype=np.longdouble)
    if case == "stale":
        install(state)
    response = run(state, args)
    assert not response["success"]
    if case == "resolution":
        assert "preserve all distinct times" in response["message"]
    assert not state.has_event_data("corrected")


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["complete", "cancel", "replace", "mutate"])
async def test_worker_guards(app, action):
    from services.pulsar_delays import DelayRequest, DelayService

    state = app.state.state_manager
    request = DelayRequest(**install(state), background=True)
    async with await _client(app) as client:
        with state._lock:
            response = DelayService(state).run(request, app.state.job_manager)
            if action == "mutate":
                state.get_event_data("input").time[0] += .125
            if action == "replace":
                install(state)
        assert response["success"], response
        job_id = response["data"]["job_id"]
        if action == "cancel":
            assert (await client.post(f"/api/jobs/{job_id}/cancel")).json()["success"]
        job = await _wait(client, job_id)
        if action == "complete":
            assert job["status"] == "completed", job
            corrected = state.get_event_data("corrected")
            measured = local_epoch_events()
            selected = measured.time[(measured.time >= 0) & (measured.time < 10)][::-1]
            np.testing.assert_allclose(corrected.time, np.floor(selected * 16) / 16, atol=1e-9, rtol=0)
            np.testing.assert_allclose(corrected.gti, [[0, 4], [7, 10]], atol=1e-9, rtol=0)
            return
        assert job["status"] == ("cancelled" if action == "cancel" else "failed")
        assert not state.has_event_data("corrected")


def test_corrected_source_declares_emission_times_without_rewriting_past_warnings():
    from services.data_service import DataService
    from services.pulsar_products import capture_pulsar_source_snapshot, pulsar_source_warnings

    state = StateManager()
    args = install(state, "binary")
    result = run(state, args)
    assert result["success"], result
    summary = DataService(state).list_event_lists()["data"][-1]
    assert any("emission" in text for text in summary["pulsar_clock_warnings"])
    historical = capture_pulsar_source_snapshot(
        state.get_event_data("corrected"),
        dict(name="corrected", result_id=state.get_event_identity("corrected"), backend_session_id=state.session_id),
    )
    assert any(
        "unrecognized" in text
        for text in pulsar_source_warnings(historical, clock_policy="v1")
    )
