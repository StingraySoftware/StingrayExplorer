"""Replay both desktop time-domain fits with their original RXTE observations."""

import argparse
from pathlib import Path
import zipfile

from astropy import units as u
from astropy.modeling.models import Const1D
from astropy.table import Table
import numpy as np
from scipy.special import xlogy
from scipy.stats import poisson
import stingray
from stingray.modeling import PoissonLogLikelihood

from services.lightcurve_service import LightcurveService
from services.project_archive import ArrayReader, verify
from services.project_service import ProjectService, decode
from services.state_manager import StateManager
from tests.check_rxte_cyg import reference
from tests.check_rxte_ou import compare
from tests.mission_rxte import load_observation, reference_events
from tests.mission_session import _start_session, grant


def prepare(directory, project):
    _start_session()
    state = StateManager()
    service = LightcurveService(state)
    path = (directory / "std2_ao9_01_00.lc").resolve()
    ref = reference(path)
    loaded = service.load_lightcurve_file(
        str(path), grant(path, "read"), "cyg_std2", hdu=1, rate_column="RATE"
    )
    assert loaded["success"], loaded
    curve = state.get_lightcurve_data("cyg_std2")
    for field in ("time", "counts", "counts_err", "gti", "dt", "mjdref"):
        np.testing.assert_array_equal(getattr(curve, field), getattr(ref, field))
    load_observation(state)
    created = service.create_lightcurve_from_event_list("m82", 0.125, "m82_lc")
    assert created["success"], created
    saved = ProjectService(state).save(str(project), grant(project, "write"), {})
    assert saved["success"], saved


def check_counts(record, table, source, curve_id):
    events = reference_events()
    curve = events.to_lc(dt=0.125)
    counts = np.diff(
        np.searchsorted(events.time, events.gti[0, 0] + np.arange(793) / 8)
    )
    assert counts.sum() == 3415
    np.testing.assert_array_equal(curve.counts, counts)
    for field in ("time", "counts", "dt", "mjdref"):
        np.testing.assert_array_equal(getattr(curve, field), getattr(source, field))
    assert record["method"] == "poisson" and record["n_input"] == 792
    assert record["lightcurve_id"] == curve_id
    assert np.longdouble(record["origin"]) == curve.time[0]
    meta = record["provenance"]
    assert meta["input_source"]["result_id"] == curve_id
    assert meta == table.meta["provenance"]
    mean = counts.mean()
    rate = mean / curve.dt
    direct = PoissonLogLikelihood(curve.time, curve.counts, Const1D())([mean])
    density = poisson.logpmf(counts, mean)
    deviance = 2 * (xlogy(counts, counts / mean) - counts + mean)
    expected = {
        "bin_index": (np.arange(792), None),
        "offset": (curve.time - curve.time[0], u.s),
        "exposure": (curve.dt, u.s),
        "rate": (counts / curve.dt, u.ct / u.s),
        "predicted_rate": (rate, u.ct / u.s),
        "log_density": (density, u.one),
        "residual": (np.sign(counts - mean) * np.sqrt(deviance), u.one),
    }
    assert set(table.colnames) == set(expected)
    for name, (value, unit) in expected.items():
        assert table[name].unit == unit
        np.testing.assert_array_equal(table[name], record[name])
        np.testing.assert_allclose(record[name], value, atol=1e-12, rtol=0)
    for key, value in (
        ("mean_rate", rate),
        ("mean_error", np.sqrt(counts.sum()) / 99),
        ("log_likelihood", direct),
    ):
        assert table.meta[key] == record[key]
        np.testing.assert_allclose(record[key], value, atol=1e-12, rtol=0)
    print("M82", meta["result_id"], rate, record["mean_error"], direct)


def check(directory, project, recovered=False):
    with zipfile.ZipFile(project) as archive:
        manifest = verify(archive, allocating=True)
        reader = ArrayReader(archive, manifest)
        state = decode(manifest["state"], arrays=reader)
        views = decode(manifest["renderer"], arrays=reader)
    print("Desktop", manifest["stingray_version"], "direct", stingray.__version__)
    view = views["Light curve likelihood"]
    last = view["resultInputs"]["output_name"]
    assert last in ("m82_rate", "cyg_ou")
    for name, source in (("m82_rate", "m82_lc"), ("cyg_ou", "cyg_std2")):
        record = state["analysis_results"][name]
        if last == name:
            assert (
                view["resultIdentity"]["resultId"] == record["provenance"]["result_id"]
            )
            for field, value in view["result"].items():
                assert value == record[field], field
        table = Table.read(project.with_name(name + ".ecsv"), format="ascii.ecsv")
        curve_id = manifest["lightcurve_ids"][source]
        if source == "cyg_std2":
            compare(directory, record, curve_id, table)
        else:
            check_counts(record, table, state["lightcurve_data"][source], curve_id)
            if recovered:
                export = views["Scientific data export"]
                saved_id = record["provenance"]["result_id"]
                assert export["resultInputs"]["expected_result_id"] == saved_id
                assert export["result"]["result_id"] == saved_id
                assert export["result"]["object_name"] == name
                assert export["result"]["verified"] is True
                path = project.with_name("m82_recovered.ecsv")
                restored = Table.read(path, format="ascii.ecsv")
                assert table.meta == restored.meta
                assert table.colnames == restored.colnames
                for field in table.colnames:
                    assert table[field].dtype == restored[field].dtype
                    assert table[field].unit == restored[field].unit
                    np.testing.assert_array_equal(table[field], restored[field])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("project", type=Path)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--prepare", action="store_true")
    mode.add_argument("--recovered", action="store_true")
    args = parser.parse_args()
    if args.prepare:
        prepare(args.directory, args.project.resolve())
    else:
        check(args.directory, args.project.resolve(), args.recovered)
