"""Full-clock correction tests with independent forward and reverse models."""

import numpy as np
import pytest
from stingray import EventList
from services.state_manager import StateManager
from tests.test_process_jobs import _client, _wait, app as app


def install(state, method="geocentric", times=None, intervals=None):
    if times is None:
        times = np.array([3.0, 8.0, 1.0, 3.0, 10.0, 2.0])
        intervals = [[0.0, 4.0], [7.0, 10.0]]
    source = EventList(
        time=times,
        gti=intervals,
        mjdref=58000.125,
        skip_checks=True,
        pi=np.arange(len(times)),
        energy=np.arange(len(times)) + 2.0,
        dt=0.0001,
    )
    source.weight = np.arange(len(times)) / 7
    if method == "geocentric":
        source.timesys, source.timeref = "tt", "geocenter"
        parameters = dict(ra_deg=35.0, dec_deg=-25.0)
    else:
        source.timesys, source.timeref, source.ephem = "tdb", "solarsystem", "de440"
        parameters = dict(
            period_s=4080.0,
            axis_light_s=12.0,
            eccentricity=0.37,
            omega_deg=62.0,
            periastron_s="500",
        )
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
    for attr in ("pi", "energy", "weight", "dt"):
        np.testing.assert_array_equal(getattr(original, attr), getattr(corrected, attr))
    for raw, output in [(before, corrected.time), (original.gti, corrected.gti)]:
        with iers.conf.set_temp("auto_download", False):
            epoch = Time(58000.125, format="mjd", scale="tt")
            t = epoch + TimeDelta(raw, format="sec")
            target = SkyCoord(35 * u.deg, -25 * u.deg)
            delay = t.light_travel_time(
                target,
                location=EarthLocation.from_geocentric(0, 0, 0, unit=u.m),
                ephemeris="builtin",
            )
            expected = (t.tdb + delay - Time(58000.125, format="mjd", scale="tdb")).sec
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
    eccentric = np.linspace(-4 * np.pi, 4 * np.pi, 257)
    emit = 500 + 4080 * (eccentric - ecc * np.sin(eccentric)) / (2 * np.pi)
    # Independent forward projection of orbital-plane coordinates.
    xy = np.array([np.cos(eccentric) - ecc, np.sqrt(1 - ecc**2) * np.sin(eccentric)])
    projected = 12 * np.array([np.sin(np.deg2rad(62)), np.cos(np.deg2rad(62))]) @ xy
    arrival = emit + projected
    state = StateManager()
    args = install(state, "binary", arrival, arrival[[0, 99, 112, 256]].reshape(2, 2))
    args["eccentricity"] = ecc
    result = run(state, args)
    assert result["success"], result
    corrected = state.get_event_data("corrected")
    assert corrected.timeref.lower() == "source"
    np.testing.assert_allclose(corrected.time, emit, rtol=0, atol=3e-12)
    np.testing.assert_array_equal(
        corrected.gti, corrected.time[[0, 99, 112, 256]].reshape(2, 2)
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
        source.time = np.array([0.0, 1e-24, 1.0, 2.0, 3.0, 5.0])
    if case == "stale":
        install(state)
    response = run(state, args)
    assert not response["success"]
    assert not state.has_event_data("corrected")


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["cancel", "replace", "mutate"])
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
        assert job["status"] == ("cancelled" if action == "cancel" else "failed")
        assert not state.has_event_data("corrected")


def test_corrected_source_declares_emission_times_without_rewriting_past_warnings():
    from services.data_service import DataService
    from services.pulsar_products import pulsar_source_warnings

    state = StateManager()
    args = install(state, "binary")
    result = run(state, args)
    assert result["success"], result
    summary = DataService(state).list_event_lists()["data"][-1]
    assert any("emission" in text for text in summary["pulsar_clock_warnings"])
    historical = {"metadata": {"timeref": "source", "timesys": "tdb"}}
    assert any(
        "unrecognized" in text
        for text in pulsar_source_warnings(historical, clock_policy="v1")
    )
