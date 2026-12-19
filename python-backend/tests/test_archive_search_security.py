"""Security regressions for bounded off-loop HEASARC searches."""

from __future__ import annotations

import asyncio
import threading
import time
from types import SimpleNamespace

import pytest
import routes.archive_routes as route_module
import services.archive_service as archive_module
from astropy.coordinates import SkyCoord
from astropy.io import fits
from routes.archive_routes import (
    SearchByCoordinatesRequest,
    SearchByNameRequest,
    search_by_coordinates,
    search_by_name,
)
from services.archive_service import (
    ARCHIVE_SEARCH_TOTAL_SECONDS,
    HEASARC_TAP_URL,
    MAX_ARCHIVE_SEARCH_REMOTE_ROWS,
    SUPPORTED_CATALOGS,
    ArchiveSearchBudget,
    ArchiveService,
)
from tests.mission_nicer import OBSERVATION, checked_observation


def result_envelope(message: str = "finished") -> dict[str, object]:
    return {
        "success": True,
        "data": {"observations": []},
        "message": message,
        "error": None,
    }


class RouteSearchService:
    def __init__(self, operation) -> None:
        self.operation = operation
        self.calls = 0

    def create_result(self, success, data=None, message="", error=None, **kwargs):
        return {
            "success": success,
            "data": data,
            "message": message,
            "error": error,
            **kwargs,
        }

    def search_by_name(self, **_kwargs):
        self.calls += 1
        return self.operation()

    def search_by_coordinates(self, **_kwargs):
        self.calls += 1
        return self.operation()


def coordinate_request() -> SearchByCoordinatesRequest:
    return SearchByCoordinatesRequest(ra=83.633, dec=22.0145, mission="NICER")


class FakeSecureArchiveClient:
    calls: list[dict[str, object]] = []
    sesame_body = b"%J 83.63240000 +22.01740000\n"
    tap_body = b"<?xml version='1.0'?><VOTABLE version='1.3'><RESOURCE><TABLE><FIELD name='obsid' datatype='char' arraysize='*'/><DATA><TABLEDATA><TR><TD>5001010204</TD></TR></TABLEDATA></DATA></TABLE></RESOURCE></VOTABLE>"

    def __init__(self, policy, *, timeouts, max_redirects):
        self.policy = policy
        self.timeouts = timeouts
        self.max_redirects = max_redirects

    async def fetch_text(self, url, *, max_bytes, **_kwargs):
        self.calls.append(
            {
                "kind": "sesame",
                "url": url,
                "policy": self.policy.name,
                "max_bytes": max_bytes,
                "timeouts": self.timeouts,
                "max_redirects": self.max_redirects,
            }
        )
        return self.sesame_body.decode(), SimpleNamespace(content_type="text/plain")

    async def post_form_bytes(
        self, url, fields, *, max_bytes, max_request_bytes, **_kwargs
    ):
        self.calls.append(
            {
                "kind": "tap",
                "url": url,
                "fields": dict(fields),
                "policy": self.policy.name,
                "max_bytes": max_bytes,
                "max_request_bytes": max_request_bytes,
                "timeouts": self.timeouts,
                "max_redirects": self.max_redirects,
            }
        )
        return self.tap_body, SimpleNamespace(content_type="text/xml")


def test_name_search_uses_one_pinned_client_per_hop_and_bound_requests(
    state_manager, monkeypatch
):
    FakeSecureArchiveClient.calls = []
    monkeypatch.setattr(archive_module, "RemoteSourceClient", FakeSecureArchiveClient)
    service = ArchiveService(state_manager)

    name_result = service.search_by_name("Crab", "NICER", max_results=100)

    assert name_result["success"] is True
    assert [call["kind"] for call in FakeSecureArchiveClient.calls] == [
        "sesame",
        "tap",
    ]
    sesame = FakeSecureArchiveClient.calls[0]
    assert sesame["max_bytes"] == 64 * 1024
    assert sesame["max_redirects"] == 0
    for call in FakeSecureArchiveClient.calls[1:]:
        assert call["url"] == HEASARC_TAP_URL
        assert call["max_bytes"] == 32 * 1024**2
        assert call["max_request_bytes"] == 64 * 1024
        assert call["max_redirects"] == 0
        assert call["fields"]["MAXREC"] == MAX_ARCHIVE_SEARCH_REMOTE_ROWS


def test_region_adql_uses_catalog_columns_and_measured_pointing():
    checked_observation()
    with fits.open(OBSERVATION) as hdus:
        header = hdus["EVENTS"].header
        coords = SkyCoord(header["RA_NOM"], header["DEC_NOM"], unit="deg")

    # Actual HEASARC TAP_SCHEMA.columns declares both ra and dec as degree
    # double columns for every supported catalog. The query point must be the
    # individual observation's catalog coordinates, never the cone center.
    for info in SUPPORTED_CATALOGS.values():
        catalog = info["catalog"]
        assert ArchiveService._region_query(catalog, coords, .05) == (
            f"SELECT * FROM {catalog} WHERE CONTAINS("
            "POINT('ICRS',ra,dec),CIRCLE('ICRS',49.8399,3.369774,0.05))=1"
        )


def test_source_name_parser_is_local_and_does_not_use_astropy_network(monkeypatch):
    service = object.__new__(ArchiveService)
    monkeypatch.setattr(
        archive_module.SkyCoord,
        "from_name",
        lambda _name: (_ for _ in ()).throw(AssertionError("network resolver used")),
    )

    class SesameClient(FakeSecureArchiveClient):
        async def fetch_text(self, url, *, max_bytes, **kwargs):
            return "%J 83.6324 +22.0174", SimpleNamespace(content_type="text/plain")

    monkeypatch.setattr(archive_module, "RemoteSourceClient", SesameClient)
    coords = service._resolve_source_name("Crab")
    assert coords is not None
    assert coords.ra.deg == pytest.approx(83.6324)
    assert coords.dec.deg == pytest.approx(22.0174)


def test_archive_search_budget_is_shared_and_monotonic():
    budget = ArchiveSearchBudget.start()
    assert 0 < budget.remaining() <= ARCHIVE_SEARCH_TOTAL_SECONDS
    budget.deadline = time.monotonic() - 1
    with pytest.raises(archive_module.RemoteSourceTimeout):
        budget.remaining()


@pytest.mark.asyncio
async def test_name_search_route_runs_on_a_worker_thread(monkeypatch):
    monkeypatch.setattr(
        route_module, "ARCHIVE_SEARCH_CAPACITY", threading.BoundedSemaphore(2)
    )
    event_loop_thread = threading.get_ident()
    worker_threads: list[int] = []
    service = RouteSearchService(
        lambda: (worker_threads.append(threading.get_ident()) or result_envelope())
    )

    result = await search_by_name(SearchByNameRequest(source_name="Crab", mission="NICER"), service)
    assert result["success"] is True
    assert worker_threads and worker_threads[0] != event_loop_thread


@pytest.mark.asyncio
async def test_timed_out_search_keeps_capacity_until_worker_finishes(monkeypatch):
    monkeypatch.setattr(
        route_module, "ARCHIVE_SEARCH_CAPACITY", threading.BoundedSemaphore(1)
    )
    monkeypatch.setattr(route_module, "ARCHIVE_SEARCH_RESPONSE_TIMEOUT_SECONDS", 0.02)
    release = threading.Event()
    started = threading.Event()

    def blocking_operation():
        started.set()
        release.wait(timeout=1.0)
        return result_envelope()

    timed_out = await search_by_coordinates(
        coordinate_request(), RouteSearchService(blocking_operation)
    )
    assert started.is_set()
    assert timed_out["message"] == "The archive search timed out"

    rejected_service = RouteSearchService(lambda: result_envelope("unexpected"))
    rejected = await search_by_coordinates(coordinate_request(), rejected_service)
    assert rejected["message"] == "Too many archive searches are already active"
    assert rejected_service.calls == 0

    release.set()
    deadline = time.monotonic() + 1.0
    while True:
        retry = await search_by_coordinates(
            coordinate_request(), RouteSearchService(result_envelope)
        )
        if retry["success"]:
            break
        assert time.monotonic() < deadline
        await asyncio.sleep(0.01)
