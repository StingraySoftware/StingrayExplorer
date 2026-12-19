"""Original RXTE PCA compressed-channel science-event products from HEASARC."""

from hashlib import sha256
from pathlib import Path
import re

from astropy.io import fits
import numpy as np


FIXTURES = Path(__file__).parent / "fixtures"
SMALL = FIXTURES / "SE7_1a654a70-1a654ad1.evt.gz"
LARGE = FIXTURES / "SE7_1a654af0-1a654fbe.evt.gz"
REFERENCES = {
    SMALL: ("16a002d4045c5ab154f7352c962549479557dd1c823a7604ef5b68cddc424f77", 7535),
    LARGE: ("208b75d8a386999fce5b412f4e256d9bba2ed2882a19e139e875f5dc4bfd2593", 400189),
}


def checked_channels(path=SMALL):
    """Return measured local and independently decoded absolute PHA values."""
    digest, count = REFERENCES[path]
    assert sha256(path.read_bytes()).hexdigest() == digest
    with fits.open(path, memmap=False) as hdus:
        assert all(hdu.verify_checksum() == hdu.verify_datasum() == 1 for hdu in hdus)
        observed = hdus["XTE_SE"]
        header = observed.header
        assert header["OBS_ID"] == "93087-01-02-11"
        assert header["OBJECT"] == "4U_1636-53"
        assert header["TELESCOP"] == "XTE" and header["INSTRUME"] == "PCA"
        assert header["TIMESYS"] == "TT" and header["TIMEREF"] == "LOCAL"
        assert header["CLOCKAPP"]
        assert len(observed.data) == count
        local = np.asarray(observed.data["PHA"]).copy()
        groups = re.search(r"C\[([\d~,]+)\]\{6\}", header["TEVTB2"]).group(1).split(',')
    midpoints = []
    for group in groups:
        limits = [int(value) for value in group.split('~')]
        midpoints.append((limits[0] + limits[-1]) // 2)
    assert len(midpoints) == 64
    absolute = np.asarray(midpoints)[local]
    assert local.min() == 0 and local.max() == 63
    assert absolute.min() == 2 and absolute.max() == 246
    return local, absolute
