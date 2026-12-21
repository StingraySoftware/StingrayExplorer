"""Portable security regressions for bounded off-loop HEASARC searches.

Genuine coordinate/observation-ID and name qualification use check_heasarc_live.
The local operational cases below use checksum-verified mission metadata and
controlled service responses. They do not qualify live CDS availability or
network transport.
"""

from __future__ import annotations

import io
import threading
import time

import pytest
import services.archive_service as archive_module
from astropy.coordinates import SkyCoord
from astropy.io import fits
from astropy.io.votable import from_table
from astropy.io.votable.tree import Info
from astropy.table import Table, vstack
from pydantic import ValidationError
from routes.archive_routes import SearchByNameRequest, search_by_name
from services.archive_service import (
    ARCHIVE_SEARCH_TOTAL_SECONDS,
    SUPPORTED_CATALOGS,
    ArchiveSearchBudget,
    ArchiveService,
)
from services.remote_source import RemoteResponseInfo
from tests.mission_nicer import OBSERVATION, checked_observation
from tests.mission_rxte import OBSERVATION as RXTE_OBSERVATION
from tests.mission_rxte import checked_observation as checked_rxte_observation


def _rxte_target() -> tuple[str, SkyCoord]:
    checked_rxte_observation()
    with fits.open(RXTE_OBSERVATION) as hdus:
        header = hdus["XTE_SE"].header
        assert header["RADECSYS"] == "ICRS"
        return header["OBJECT"], SkyCoord(header["RA_OBJ"], header["DEC_OBJ"], unit="deg")


def _nicer_catalog_control() -> tuple[str, SkyCoord, Table]:
    checked_observation()
    with fits.open(OBSERVATION) as hdus:
        header = hdus["EVENTS"].header
        assert header["RADECSYS"] == "FK5" and header["EQUINOX"] == 2000
        target = SkyCoord(header["RA_OBJ"], header["DEC_OBJ"], unit="deg", frame="fk5").icrs
        pointing = SkyCoord(header["RA_NOM"], header["DEC_NOM"], unit="deg", frame="fk5").icrs
        # A controlled catalog record derived from the genuine FITS metadata;
        # it is not a captured HEASARC row. Coordinates are converted to ICRS.
        table = Table(
            rows=[(header["OBS_ID"], header["OBJECT"], pointing.ra.deg,
                   pointing.dec.deg, header["EXPOSURE"])],
            names=("obsid", "name", "ra", "dec", "exposure"),
        )
        return header["OBJECT"], target, table


def _sesame_text(name: str, target: SkyCoord) -> str:
    return f"# {name}\n%J {target.ra.deg} {target.dec.deg:+}\n"


class ControlledArchiveService(ArchiveService):
    """Use actual client construction and local completed service responses."""

    def __init__(self, state_manager, source_text: str, table: Table):
        super().__init__(state_manager)
        self.source_text = source_text
        document = from_table(table)
        resource = document.resources[0]
        resource.type = "results"
        resource.infos.append(Info(name="QUERY_STATUS", value="OK"))
        stream = io.BytesIO()
        document.to_xml(stream)
        self.table_bytes = stream.getvalue()
        self.clients = []
        self.operations = []

    def _remote_client(self, policy, budget):
        client = super()._remote_client(policy, budget)
        self.clients.append((client, budget, threading.get_ident()))

        async def completed_text(url, *, max_bytes):
            self.operations.append(("sesame", client, url, max_bytes))
            return self.source_text, RemoteResponseInfo(
                url, 200, len(self.source_text.encode("utf-8")), "text/plain", 0
            )

        async def completed_form(url, fields, *, max_bytes, max_request_bytes):
            self.operations.append(("tap", client, url, fields, max_bytes, max_request_bytes))
            return self.table_bytes, RemoteResponseInfo(
                url, 200, len(self.table_bytes), "application/x-votable+xml", 0
            )

        # The public service operations finish in-process. No transport,
        # sockets, alternate resolver or fabricated mission data are involved.
        client.fetch_text = completed_text
        client.post_form_bytes = completed_form
        return client


def test_name_search_uses_one_pinned_client_per_hop_and_bound_requests(state_manager):
    """Confirm both ordinary controlled operations and their actual client settings."""
    rxte_name, rxte_coords = _rxte_target()
    nicer_name, nicer_coords, measured = _nicer_catalog_control()
    # The RXTE excerpt has no OBS_ID; do not infer one. An empty controlled
    # response exercises the normal result path without inventing a catalog row.
    for mission, name, target, table in (
        ("RXTE", rxte_name, rxte_coords, measured[:0]),
        ("NICER", nicer_name, nicer_coords, measured),
    ):
        service = ControlledArchiveService(state_manager, _sesame_text(name, target), table)
        result = service.search_by_name(name, mission, radius=0.05, max_results=100)
        assert result["success"] is True
        assert result["data"]["source_name"] == name
        assert result["data"]["resolved_ra"] == pytest.approx(target.ra.deg, rel=0, abs=1e-12)
        assert result["data"]["resolved_dec"] == pytest.approx(target.dec.deg, rel=0, abs=1e-12)
        assert result["data"]["count"] == len(table)
        assert len(service.clients) == 2
        (sesame, first_budget, _), (tap, second_budget, _) = service.clients
        assert sesame is not tap and first_budget is second_budget
        assert sesame.policy is archive_module.CDS_SESAME_POLICY
        assert tap.policy is archive_module.HEASARC_TAP_POLICY
        assert sesame._max_redirects == tap._max_redirects == 0
        query = ArchiveService._region_query(SUPPORTED_CATALOGS[mission]["catalog"], target, 0.05)
        assert service.operations == [
            ("sesame", sesame, f"{archive_module.CDS_SESAME_URL}?{name}", 64 * 1024),
            ("tap", tap, archive_module.HEASARC_TAP_URL,
             {"REQUEST": "doQuery", "LANG": "ADQL", "MAXREC": 5000, "QUERY": query},
             32 * 1024**2, 64 * 1024),
        ]
        if mission == "NICER":
            observation = result["data"]["observations"][0]
            assert observation["obsid"] == table["obsid"][0]
            assert observation["name"] == table["name"][0]
            for key in ("ra", "dec", "exposure"):
                assert observation[key] == pytest.approx(table[key][0], rel=0, abs=1e-12)


def test_archive_search_rejects_controlled_response_over_local_row_limit(state_manager):
    name, target, measured = _nicer_catalog_control()
    # Duplicate the same genuine metadata record as an operational count
    # control. It does not represent two independent scientific observations.
    repeated = vstack([measured, measured])
    service = ControlledArchiveService(state_manager, _sesame_text(name, target), repeated)
    query = ArchiveService._region_query(SUPPORTED_CATALOGS["NICER"]["catalog"], target, 0.05)
    accepted = service._query_tap(query, 2, ArchiveSearchBudget.start())
    assert accepted is not None and len(accepted) == 2
    assert list(accepted["obsid"]) == [measured["obsid"][0]] * 2
    assert service._query_tap(query, 1, ArchiveSearchBudget.start()) is None
    assert len(service.clients) == len(service.operations) == 2
    assert [operation[3]["MAXREC"] for operation in service.operations] == [2, 1]


def test_name_search_client_configuration_and_public_request_bounds(state_manager):
    service = ArchiveService(state_manager)
    budget = ArchiveSearchBudget.start()
    sesame = service._remote_client(archive_module.CDS_SESAME_POLICY, budget)
    tap = service._remote_client(archive_module.HEASARC_TAP_POLICY, budget)
    assert sesame is not tap
    assert sesame.policy is archive_module.CDS_SESAME_POLICY
    assert tap.policy is archive_module.HEASARC_TAP_POLICY
    for client in (sesame, tap):
        assert client._max_redirects == 0
        assert 0 < client._timeouts.total <= ARCHIVE_SEARCH_TOTAL_SECONDS
        for phase in ("connect", "read", "write", "pool"):
            assert 0 < getattr(client._timeouts, phase) <= client._timeouts.total
    assert tap._timeouts.total <= sesame._timeouts.total
    assert archive_module.MAX_ARCHIVE_SEARCH_RESPONSE_BYTES == 32 * 1024**2
    assert archive_module.MAX_ARCHIVE_SEARCH_REQUEST_BYTES == 64 * 1024
    assert archive_module.MAX_ARCHIVE_SEARCH_REMOTE_ROWS == 5_000

    name, _ = _rxte_target()
    request = SearchByNameRequest(source_name=name, mission="RXTE", radius=10.0, max_results=1000)
    assert request.source_name == name and request.max_results == 1000
    with pytest.raises(ValidationError, match="max_results"):
        SearchByNameRequest(source_name=name, mission="RXTE", max_results=1001)
    with pytest.raises(ValidationError, match="radius"):
        SearchByNameRequest(source_name=name, mission="RXTE", radius=10.1)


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
        assert ArchiveService._region_query(catalog, coords, 0.05) == (
            f"SELECT * FROM {catalog} WHERE CONTAINS("
            "POINT('ICRS',ra,dec),CIRCLE('ICRS',49.8399,3.369774,0.05))=1"
        )


def test_source_name_parser_is_local_and_does_not_use_astropy_network(state_manager, monkeypatch):
    name, target = _rxte_target()
    _, _, measured = _nicer_catalog_control()
    monkeypatch.setattr(SkyCoord, "from_name", lambda *a, **k: pytest.fail("Unexpected external resolver"))
    service = ControlledArchiveService(state_manager, _sesame_text(name, target), measured[:0])
    coords = service._resolve_source_name(name)
    assert coords is not None
    assert coords.frame.name == "icrs"
    assert coords.ra.deg == pytest.approx(target.ra.deg, rel=0, abs=1e-12)
    assert coords.dec.deg == pytest.approx(target.dec.deg, rel=0, abs=1e-12)
    assert len(service.operations) == 1 and service.operations[0][0] == "sesame"
    absent = ControlledArchiveService(state_manager, f"# {name}\n", measured[:0])
    assert absent._resolve_source_name(name) is None


def test_archive_search_budget_is_shared_and_monotonic():
    budget = ArchiveSearchBudget.start()
    assert 0 < budget.remaining() <= ARCHIVE_SEARCH_TOTAL_SECONDS
    budget.deadline = time.monotonic() - 1
    with pytest.raises(archive_module.RemoteSourceTimeout):
        budget.remaining()


@pytest.mark.asyncio
async def test_name_search_route_runs_on_a_worker_thread(state_manager):
    name, target = _rxte_target()
    _, _, measured = _nicer_catalog_control()
    service = ControlledArchiveService(state_manager, _sesame_text(name, target), measured[:0])
    event_loop_thread = threading.get_ident()
    request = SearchByNameRequest(source_name=name, mission="RXTE", radius=0.05, max_results=10)
    result = await search_by_name(request, service)
    assert result["success"] is True
    assert result["data"]["source_name"] == name
    assert result["data"]["mission"] == "RXTE"
    assert result["data"]["radius"] == 0.05
    assert result["data"]["observations"] == []
    assert len(service.clients) == len(service.operations) == 2
    worker_threads = [thread for _, _, thread in service.clients]
    assert worker_threads[0] == worker_threads[1] != event_loop_thread
