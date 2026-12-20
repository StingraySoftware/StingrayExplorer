"""Reuse verified measured M82 reference, add one direct multi-interval result."""
import hashlib
import json
from pathlib import Path
import sys

import numpy as np
import stingray
from stingray.gti import split_gtis_by_exposure
from tests.mission_rxte import local_epoch_events

prior_path, output_path = map(Path, sys.argv[1:])
prior = json.loads(prior_path.read_text())
assert prior['stingray_version'] == stingray.__version__
# Exact rebased M82 observation already proven in the afab5df scientific gate.
local = local_epoch_events()
np.testing.assert_array_equal(local.gti, prior['relative_clock_gti'])
gtis = np.array([[0, 3], [4, 10], [12, 20]], dtype=float)
assert local.gti[0, 0] <= gtis[0, 0] and gtis[-1, 1] <= local.gti[-1, 1]
selected_counts = [int(np.searchsorted(local.time, stop) - np.searchsorted(local.time, start))
                   for start, stop in gtis]
assert all(count > 0 for count in selected_counts)
chunks = [chunk.tolist() for chunk in split_gtis_by_exposure(gtis, 9.0)]
assert chunks == [[[0, 3], [4, 10]], [[12, 20]]]
lengths = [stop - start for chunk in chunks for start, stop in chunk]
assert lengths == [3, 6, 8] and sum(lengths) == 17
prior['prior_reference_sha256'] = hashlib.sha256(prior_path.read_bytes()).hexdigest()
prior['multi'] = {'gtis': gtis.tolist(), 'selected_photon_counts': selected_counts,
    'exposure_per_chunk_s': 9, 'exposure_s': 17, 'chunks': chunks, 'lengths': lengths,
    'starts': [0, 4, 12], 'chunk_indices': [1, 1, 2]}
with output_path.open('x') as out:
    json.dump(prior, out, indent=2, allow_nan=False)
print('Additional direct measured chunk reference:', prior['multi'])
