"""Independent reference for native final M82 GTI segmentation."""
import json
from pathlib import Path
import sys

import numpy as np
import stingray
from stingray.gti import split_gtis_by_exposure, time_intervals_from_gtis
from tests.mission_rxte import SHA256, checked_observation, local_epoch_events, reference_events

raw = reference_events()
np.testing.assert_array_equal(raw.gti, checked_observation())
local = local_epoch_events()
offset = np.ceil(raw.gti[0, 0] * 4096 / 86400) / 4096 * 86400
np.testing.assert_array_equal(raw.time, local.time + offset)
selected = np.array([[0, 5], [7, 12]], dtype=np.float64)
assert local.gti[0, 0] <= selected[0, 0] and selected[-1, 1] <= local.gti[-1, 1]
photons = [int(np.searchsorted(local.time, stop) - np.searchsorted(local.time, start))
           for start, stop in selected]
assert min(photons) > 0
segment_size = 2
exposure = 5
fixed = [[start + index * segment_size, start + (index + 1) * segment_size]
         for start, stop in selected for index in range(int((stop - start) // segment_size))]
starts, stops = time_intervals_from_gtis(selected, segment_size)
np.testing.assert_array_equal(np.column_stack((starts, stops)), fixed)
chunks = [chunk.tolist() for chunk in split_gtis_by_exposure(selected, exposure)]
assert chunks == [[[0, 5]], [[7, 12]]]
assert sum(stop - start for start, stop in fixed) == 8
assert sum(stop - start for start, stop in selected) == 10
receipt = {
    'stingray_version': stingray.__version__, 'mission': 'RXTE/PCA',
    'observation': 'M82_ULX GoodXenon_2s 2009-12-18T23:51:44', 'source_sha256': SHA256,
    'raw_event_count': len(raw.time), 'raw_gti_s': np.asarray(raw.gti, dtype=float).tolist(),
    'mjdref_wire': float(raw.mjdref), 'mjdref_exact': str(raw.mjdref),
    'timesys': raw.timesys, 'timeref': raw.timeref,
    'relative_origin_offset_s': float(offset), 'relative_clock_gti': np.asarray(local.gti, dtype=float).tolist(),
    'selected_gti_s': selected.tolist(), 'selected_photon_counts': photons,
    'segment_size_s': segment_size, 'exposure_per_chunk_s': exposure, 'fixed_rows': fixed,
    'exposure_chunks': chunks, 'source_exposure_s': 10, 'segmented_exposure_s': 8, 'unused_exposure_s': 2,
}
with Path(sys.argv[1]).open('x') as out:
    json.dump(receipt, out, indent=2, allow_nan=False)
print('direct and independent measured GTI reference', receipt)
