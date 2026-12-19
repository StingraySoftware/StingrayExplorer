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
