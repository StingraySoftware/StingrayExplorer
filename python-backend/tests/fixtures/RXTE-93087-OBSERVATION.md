# NASA RXTE PCA observation 93087-01-02-11

These two original public HEASARC science-event files are from 4U 1636−53,
observation 93087-01-02-11, 2008-01-13, proposal 93087, actual archive cycle 12.
The archived data directory is
<https://heasarc.gsfc.nasa.gov/FTP/xte/data/archive/AO12/P93087/93087-01-02-11/pca/>.
See the [RXTE archive guide](https://heasarc.gsfc.nasa.gov/docs/xte/archive.html)
and [NASA scientific data licensing](https://science.data.nasa.gov/about/license).

| Original file | Bytes | SHA-256 | Event rows |
| --- | ---: | --- | ---: |
| SE7_1a654a70-1a654ad1.evt.gz | 48638 | 16a002d4045c5ab154f7352c962549479557dd1c823a7604ef5b68cddc424f77 | 7535 |
| SE7_1a654af0-1a654fbe.evt.gz | 2189504 | 208b75d8a386999fce5b412f4e256d9bba2ed2882a19e139e875f5dc4bfd2593 | 400189 |

Both original gzip files were downloaded on 2026-12-19. Every HDU CHECKSUM and
DATASUM verified. The PCA event modes are `E_500us_64M_0_1s` and
`E_125us_64M_0_1s`, respectively, with TT/LOCAL clock, CLOCKAPP=True, MJDREFI
49353, MJDREFF 0.000696574074, and TIMEZERO 3.37842941 s. Their measured PHA
channels span 0–63. The actual TEVTB2 channel compression descriptors map them
to integer midpoints of the absolute PCA channel groups, spanning 2–246 in
both datasets. This is a read-only channel interpretation, not energy
calibration or a barycentric correction. The first file verifies the real
interpreter's changed channels and 500-row preview. The second verifies genuine
production row caps without altering the limits.
