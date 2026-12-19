"""Desktop regression for mixed RXTE exports and a batch reduced to one row selection."""

import argparse
from pathlib import Path

from astropy import units as u
from astropy.io import fits
from astropy.utils.masked import Masked
import numpy as np
import stingray

from services.io_utility_service import IOUtilityService
from services.state_manager import StateManager
from tests.check_mission_join import read
from tests.mission_rxte import OBSERVATION, reference_events
from tests.mission_session import _start_session, grant

NOTE = "RXTE PCA M82_ULX GoodXenon_2s"


def prepare(folder):
    folder.mkdir(mode=0o700)
    _start_session()
    raw = reference_events()
    raw.energy = Masked(raw.energy * 1000 * u.eV, mask=raw.pi >= 64)
    state = StateManager()
    state.add_event_data("m82", raw)
    for fmt in ("ecsv", "hdf5"):
        target = folder / f"channels.{fmt}"
        result = IOUtilityService(state).export_object(
            "event_list", "m82", fmt, str(target), grant(target, "write"),
            expected_result_id=state.get_event_identity("m82"),
        )
        assert result["success"], result["message"]
        print(target)


def check(project):
    raw = reference_events()
    with fits.open(OBSERVATION) as hdus:
        hdu = hdus["XTE_SE"]
        header = hdu.header
        centered = hdu.data["TIME"] + header["TIMEZERO"] + (
            0.5 - header["TIMEPIXR"]
        ) * header["TIMEDEL"]
        np.testing.assert_array_equal(raw.time, centered)
        np.testing.assert_array_equal(raw.detector_id, hdu.data["PCUID"])
        np.testing.assert_array_equal(raw.pi, hdu.data["PHA"])
    inputs, ids = read(project)
    assert set(inputs) == set(ids) == {"xte_gx_test", "channels", "m82_full"}
    assert len(set(ids.values())) == 3 and all(ids.values())
    assert inputs["xte_gx_test"].notes == NOTE
    for name, item in inputs.items():
        rows = slice(100, 356) if name == "xte_gx_test" else slice(None)
        for key in ("time", "pi", "detector_id"):
            column = getattr(item, key)
            assert not np.ma.getmaskarray(column).any()
            np.testing.assert_array_equal(column, getattr(raw, key)[rows], err_msg=key)
        for key in ("mjdref", "timesys", "timeref", "ephem", "dt", "gti"):
            np.testing.assert_array_equal(getattr(item, key), getattr(raw, key), err_msg=key)
        present = np.ones(len(item.time), dtype=bool)
        if name == "channels":
            assert item.energy_input_unit == "eV" and item.energy_unit == "keV"
            present = raw.pi < 64
            assert present.sum() == 1828
        np.testing.assert_array_equal(np.ma.getmaskarray(item.energy), ~present)
        np.testing.assert_array_equal(item.energy[present], raw.energy[rows][present])
        print(stingray.__version__, name, len(item.time), present.sum(), "valid energies")


def check_columns(project):
    raw = reference_events()
    inputs, ids = read(project)
    assert set(inputs) == set(ids) == {"channels", "xte_gx_test"}
    assert len(set(ids.values())) == 2 and all(ids.values())
    original = inputs["channels"]
    np.testing.assert_array_equal(original.time, raw.time)
    np.testing.assert_array_equal(np.ma.getmaskarray(original.energy), raw.pi >= 64)
    np.testing.assert_array_equal(original.energy[raw.pi < 64], raw.energy[raw.pi < 64])
    selected = inputs["xte_gx_test"]
    interval = raw.gti[0, 0] + np.array([[2.0, 10.0]])
    rows = (raw.time >= interval[0, 0]) & (raw.time < interval[0, 1])
    assert rows.sum() == 257
    np.testing.assert_array_equal(selected.gti, interval)
    direct = stingray.EventList.read(
        str(OBSERVATION), fmt="ogip", additional_columns=["ANODEID"]
    )
    for key in ("time", "energy", "pi", "detector_id", "anodeid"):
        np.testing.assert_array_equal(getattr(selected, key), getattr(direct, key)[rows], err_msg=key)
    for key in ("mjdref", "timesys", "timeref", "ephem", "dt"):
        np.testing.assert_array_equal(getattr(selected, key), getattr(raw, key), err_msg=key)
    with fits.open(OBSERVATION) as hdus:
        hdu = hdus["XTE_SE"]
        centered = hdu.data["TIME"] + (0.5 - hdu.header["TIMEPIXR"]) * hdu.header["TIMEDEL"]
        np.testing.assert_array_equal(selected.time, centered[rows])
        np.testing.assert_array_equal(selected.anodeid, hdu.data["ANODEID"][rows])
    print(stingray.__version__, len(selected.time), "aligned anodes", len(original.time), "ECSV rows")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    actions = {"prepare": prepare, "check": check, "columns": check_columns}
    parser.add_argument("action", choices=actions)
    parser.add_argument("path", type=Path)
    args = parser.parse_args()
    actions[args.action](args.path.resolve())
