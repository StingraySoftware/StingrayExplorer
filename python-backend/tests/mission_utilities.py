"""Independent numerical arrays built from the genuine RXTE M82 observation.

Every sample is a histogram of original measured arrivals or the original
calibrated event energy. No artificial photons or flux series are introduced.
The caller selects the observation window and bin width for the calculation.
"""

import numpy as np

from tests.mission_rxte import observed_window


def measured_curve(count, dt=0.5):
    edges = np.arange(count + 1, dtype=np.float64) * dt
    events = observed_window(((float(edges[0]), float(edges[-1])),))
    counts = np.histogram(events.time, bins=edges)[0]
    assert counts.sum() == len(events.time)
    centres = (edges[:-1] + edges[1:]) / 2
    return centres, counts, np.sqrt(counts)


def measured_matrix(rows, columns, dt=0.5):
    return measured_curve(rows * columns, dt)[1].reshape(rows, columns)


def measured_energies(count):
    events = observed_window()
    return events.energy[:count].copy()
