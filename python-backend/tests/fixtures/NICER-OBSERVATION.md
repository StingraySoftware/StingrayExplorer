# NICER observation 2300020114

The test-only file `ni2300020114_0mpu7_cl.evt.gz` is the original cleaned
NICER XTI event product for kappa¹ Ceti from 2019-12-10, without modification.
NASA uses this observation in its
[NICER light-curve creation guide](https://heasarc.gsfc.nasa.gov/docs/nicer/analysis_threads/lightcurve-creation/).

- [Original HEASARC archive file](https://heasarc.gsfc.nasa.gov/FTP/nicer/data/obs/2019_12/2300020114/xti/event_cl/ni2300020114_0mpu7_cl.evt.gz).
- Compressed size 2,032,317 bytes. SHA256
  `e66f8a675eccb2316c76cfa3cb8220a6d1aab23a4a959310db8271ae72ba3961`.
- All eleven original FITS HDU checksums and data sums validate.
- 88,403 photons and 85 GTIs. TT, LOCAL, TIMEZERO = −1 s, photon
  TIMEPIXR = 0, TIMEDEL = 40 ns. The GTI table has its own TIMEZERO and
  no photon-bin centering metadata.

NASA-led observational data without a restrictive notice are available under
[CC0](https://science.data.nasa.gov/about/license). The original FITS HDUs
contain no restrictive notice. This work uses data provided by the High Energy
Astrophysics Science Archive Research Center (HEASARC), NASA Goddard Space Flight
Center. See [HEASARC's usage policy](https://heasarc.gsfc.nasa.gov/docs/heasarc/data_policy.html).

## Lossless UNIX compress transport

The test-only `ni2300020114_0mpu7_cl.evt.Z` is a transport copy of the
same complete original FITS bytes. The original gzip product and all
measurements are unchanged. The native M1 Max `/usr/bin/compress -c` produced
2,577,639 bytes, SHA-256
`82f4504accfacf4f92baf69ed36fa090ef3a18cb7c83c2f80a7045992f63f7e1`.
Independent `/usr/bin/uncompress -c` recovered all 3,568,320 original bytes
exactly (SHA-256
`2b65f275f24f1b8f35726b88333ece2946f0141e5b72199495df934006575011`).
See [the exact provenance](nicer-2300020114-measured-lzw-provenance.json).
The same NASA/HEASARC data policy and acknowledgment above apply.

## Associated orbit product

The original, unmodified `ni2300020114.orb.gz` (40,712 bytes) accompanies
the same NICER observation and contains the GEONS orbit solution.
Its SHA-256 is `b1d0f7c944d9df62372b1eb3c3cbea7375ab4200c6744eaacfc349e5bcb6e94d`.
The primary and ORBIT HDU FITS CHECKSUM and DATASUM values both verify.
The ORBIT HDU contains 637 QUALITY=0 rows and 10 s native sampling apart
from two coverage gaps. Its declared epoch is TT MJD
56658 + 0.000777592592592593, with TIMEZERO 0. Position columns are
geocentric J2000 ECI metres in FK5 axes. The event file has CLOCKAPP=True
and this archive orbit file has CLOCKAPP=False.

The spacecraft-correction regression tests select 324 measured arrivals
in 187470933 ≤ TIME < 187470953 s on the clock-corrected, bin-centred
event axis, and four surrounding genuine orbit rows. They use Astropy
to align FK5 J2000 axes to ICRS/GCRS and rotate the matching FITS source
coordinates accordingly. The selected event epoch is rebased by an exact
binary day fraction. Comparison with independent Astropy Earth positions,
velocities and linear orbit interpolation qualifies the application's
declared geometric and first-order clock model. On M1 Max (Stingray
2.3.2), the rebased TT MJD is 58827.80302368634, the ICRS direction is
(49.84038331518915°, 3.370169594396667°), and the observed agreement is
6.94 × 10⁻¹² s maximum absolute (2 ns test tolerance), including both GTI
boundaries. Full HEASoft barycorr ephemeris and mission-clock qualification
is a separate measurement.

- [Original HEASARC orbit product](https://heasarc.gsfc.nasa.gov/FTP/nicer/data/obs/2019_12/2300020114/auxil/ni2300020114.orb.gz)
- [NICER time conventions](https://heasarc.gsfc.nasa.gov/docs/nicer/analysis_threads/time/index.html)
- [NICER orbit use for barycentric correction](https://heasarc.gsfc.nasa.gov/docs/nicer/data_analysis/nicer_analysis_guide.html)

The NASA/HEASARC data policy and source acknowledgement above also apply
to the companion orbit product.

## Captured x87 event export

`nicer_x87_event_export.ecsv` is a genuine Explorer ECSV export produced
on Linux x86-64, Python 3.12.16, Stingray 2.3.2 and a native x87
64-bit-mantissa long double. The SHA-256 is
`cf06b0c20ee84165e490213bf7cacaddee916145b45b9d2cd9dca511a6762401`.

The export uses observed photon rows 0 through 3 in original GTI index 0,
PI channels 72, 101, 265 and 82, the TT LOCAL clock and bin-centred
arrivals. The original epoch 56658.00077759259259 is exactly rebased to
integer MJD 56658; the selected original interval becomes
187465177.18399999988 to 187465262.18399999988 s on that clock.
An auxiliary dimensionless signed offset is derived from each arrival's
difference from the first arrival divided by this interval's exposure;
its negative sign preserves a negative zero at the reference arrival.
The third auxiliary measurement is explicitly masked as a missing-value
test control. The original photon coordinates and PI channels retain
their measured values, along with Stingray's reader-derived energy values.

The generated export contains real residual columns and metadata from
the native x87 calculation. The application preserves these exactly
on a compatible numerical platform and refuses a lossy import on
float64-only platforms. See `tests/test_event_precision_import.py`.
