"""RXTE PCA Cyg X-2, Standard 1, 2005-05-21T20:48:48. No OBS_ID.

Source SHA256 05b9299f2d952e6dd75f5dab2ebf012596e6c8fb7764f23c9e57727277a8f747.
Total counts, unit fractional exposure, no background or dead-time adjustment.
The independent Poisson model is a numerical control, not a detection claim.
"""

import numpy as np

from services.lightcurve_service import LightcurveService


# First GTI, 16 complete 128 s integrations of std1_ao9_01_01.lc.
# Recheck against the original via tests.check_rxte_red_noise.
START = 359326073.37843037
TOTALS = (
    481236,
    480728,
    484785,
    498051,
    520735,
    516984,
    516033,
    533784,
    556085,
    556376,
    560902,
    558610,
    571675,
    560767,
    576632,
    571276,
)


def add_count_curve(state, name="cyg"):
    times = START + (np.arange(16) + 0.5) * 128
    result = LightcurveService(state).create_lightcurve_from_arrays(
        times.tolist(), list(TOTALS), 128, name
    )
    assert result["success"], result
    lc = state.get_lightcurve_data(name)
    lc.mission, lc.instr = "XTE", "PCA"
    lc.timesys, lc.timeref = "TT", "LOCAL"
    lc.mjdref = 49353.000696574076
    lc.gti = np.array([[START, START + 2048]])
    return lc
