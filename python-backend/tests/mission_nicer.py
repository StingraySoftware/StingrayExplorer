"""Original NASA NICER cleaned observation used by the official lightcurve guide."""

from hashlib import sha256
from pathlib import Path

from astropy.io import fits
import numpy as np
from stingray import EventList


OBSERVATION = Path(__file__).parent / "fixtures" / "ni2300020114_0mpu7_cl.evt.gz"
SHA256 = "e66f8a675eccb2316c76cfa3cb8220a6d1aab23a4a959310db8271ae72ba3961"


def checked_observation():
    assert sha256(OBSERVATION.read_bytes()).hexdigest() == SHA256
    with fits.open(OBSERVATION) as hdus:
        assert len(hdus) == 11
        assert all(hdu.verify_checksum() == hdu.verify_datasum() == 1 for hdu in hdus)
        events = hdus["EVENTS"]
        gti = hdus["GTI"]
        header = events.header
        assert header["OBS_ID"] == "2300020114"
        assert header["OBJECT"] == "kap01_Cet"
        assert header["TELESCOP"] == "NICER" and header["INSTRUME"] == "XTI"
        assert header["TIMESYS"] == "TT" and header["TIMEREF"] == "LOCAL"
        assert header["TIMEZERO"] == gti.header["TIMEZERO"] == -1
        assert header["TIMEPIXR"] == 0 and header["TIMEDEL"] == 4e-8
        assert "TIMEPIXR" not in gti.header and "TIMEDEL" not in gti.header
        times = events.data["TIME"].astype(np.longdouble) - 1
        times += np.longdouble("2e-8")
        channels = events.data["PI"].copy()
        detectors = events.data["DET_ID"].copy()
        gtis = np.column_stack([gti.data[key] for key in ("START", "STOP")]).astype(np.longdouble)
        gtis -= 1
    assert len(times) == 88403 and len(gtis) == 85
    assert len(np.unique(detectors)) == 52
    assert channels.min() == 20 and channels.max() == 1499
    return times, channels, detectors, gtis


def reference_events():
    times, channels, detectors, intervals = checked_observation()
    events = EventList.read(str(OBSERVATION), fmt="ogip", additional_columns=["DET_ID"])
    # Older Stingray readers have no photon-bin centering. Normalize that
    # explicit convention before comparing or using the measured arrivals.
    if not events.dt:
        np.testing.assert_array_equal(events.time, times - np.longdouble("2e-8"))
        events.time = times
        events.dt = 4e-8
        events.timezero = -1 + 2e-8
    np.testing.assert_array_equal(events.time, times)
    np.testing.assert_array_equal(events.pi, channels)
    np.testing.assert_array_equal(events.det_id, detectors)
    np.testing.assert_allclose(events.energy, channels / 100, rtol=2e-15)
    # Upstream releases that apply photon centering to this GTI differ by
    # half a nominal tick (rounded at the observation's absolute time).
    if not np.array_equal(events.gti, intervals):
        np.testing.assert_array_equal(events.gti, intervals + np.longdouble("2e-8"))
    events.gti = intervals
    return events


def load_observation(state, name="nicer"):
    from services.data_service import DataService
    from services.utility_helpers import GrantedReadFile

    times, channels, detectors, gtis = checked_observation()
    with OBSERVATION.open("rb") as stream:
        result = DataService(state).load_event_list(
            str(OBSERVATION), name, additional_columns=["DET_ID"],
            _file_source=GrantedReadFile(OBSERVATION, stream, OBSERVATION.stat().st_size),
        )
    assert result["success"], result["message"]
    events = state.get_event_data(name)
    np.testing.assert_array_equal(events.time, times)
    np.testing.assert_array_equal(events.pi, channels)
    np.testing.assert_array_equal(events.detector_id, detectors)
    np.testing.assert_array_equal(events.det_id, detectors)
    np.testing.assert_array_equal(events.gti, gtis)
    return events
