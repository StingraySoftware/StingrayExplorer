================================================================================
                    StingrayExplorer Sample Data Files
================================================================================

This folder contains sample X-ray astronomy event lists and light curves for
testing and demonstration purposes with StingrayExplorer.

The nine bundled files are byte-for-byte copies of the test data installed
with Stingray 2.3.2. The upstream MIT license is included in the application's
licenses/sample-data directory. Upstream license:
https://github.com/StingraySoftware/stingray/blob/v2.3.2/LICENSE.rst
The SHA-256 list below binds these copies to the upstream distribution;
it does not establish independent scientific provenance for test fixtures.

================================================================================
                              EVENT LIST FILES
================================================================================

The large NICER tutorial observation below is a separate download.
It is not bundled with the application. For an offline example, start with
xte_gx_test.evt.gz and follow the data ingestion guide. The simulated
examples below do not qualify as mission observations.

ni1200120106_0mpu7_cl_bary.evt.gz (2.4 GB compressed)
------------------------------------------------------------------------------
  Source:       MAXI J1820+070 (accreting stellar-mass black hole)
  Mission:      NASA NICER (Neutron star Interior Composition Explorer)
  ObsID:        1200120106
  Observation:  2018 outburst - famous for strong quasi-periodic oscillations
  Processing:   Barycentered using JPL DE 430 ephemeris
  Authors:      Matteo Bachetti, Daniela Huppenkothen
  Download:     https://zenodo.org/record/6785435
  Usage:        Official Stingray tutorial dataset
  Load with:    EventList.read("ni1200120106_0mpu7_cl_bary.evt.gz", fmt="hea")

monol_testA.evt (28 KB)
------------------------------------------------------------------------------
  Source:       Simulated/test data
  Mission:      Generic test event list
  Description:  Basic event list for unit testing and quick demos
  Load with:    EventList.read("monol_testA.evt", fmt="hea")

monol_testA_calib.evt (25 KB)
------------------------------------------------------------------------------
  Source:       Simulated/test data
  Mission:      Generic test event list
  Description:  Calibrated version of monol_testA with energy information
  Load with:    EventList.read("monol_testA_calib.evt", fmt="hea")

monol_testA_calib_unsrt.evt (25 KB)
------------------------------------------------------------------------------
  Source:       Simulated/test data
  Mission:      Generic test event list
  Description:  Unsorted calibrated event list (for testing sorting functions)
  Load with:    EventList.read("monol_testA_calib_unsrt.evt", fmt="hea")

nomission.evt (28 KB)
------------------------------------------------------------------------------
  Source:       Simulated/test data
  Mission:      None (generic format)
  Description:  Event list without mission-specific metadata
  Usage:        Testing generic event list handling
  Load with:    EventList.read("nomission.evt", fmt="hea")

xte_test.evt.gz (11 KB compressed)
------------------------------------------------------------------------------
  Source:       Upstream reduced test fixture with RXTE observation metadata
  Mission:      RXTE PCA, 4U 1636-53, OBS_ID 93087-01-02-11
  Observation:  2008-01-13T12:46:40, E_125us_64M_0_1s, TT LOCAL
  Description:  1,000-row fixture, XTE_SE checksum does not verify. The
                complete original archive is separate; use the verified
                M82_ULX excerpt for the bundled measured workflow.
  Usage:        Testing RXTE data loading and processing
  Load with:    EventList.read("xte_test.evt.gz", fmt="hea")

xte_gx_test.evt.gz (34 KB compressed)
------------------------------------------------------------------------------
  Source:       M82_ULX, processed excerpt from the Stingray sample data
  Mission:      RXTE PCA, GoodXenon_2s
  Observation:  2009-12-18T23:51:44. The file omits OBS_ID.
  Clock:        TDB, solar system barycentre
  Description:  3,518 event rows, 3,415 in the intersection of the two GTIs
  SHA-256:      34fe9cbfe71bf89b5bec24e93adc113557c3a09349e90f51476beb8a24bfbf6d
  Load with:    EventList.read("xte_gx_test.evt.gz", fmt="ogip")

================================================================================
                             LIGHT CURVE FILES
================================================================================

lcurveA.fits (37 KB)
------------------------------------------------------------------------------
  Type:         Pre-computed light curve
  Format:       FITS (OGIP standard)
  Description:  Simulated light curve (Fake X-1)
  Load with:    Lightcurve.read("lcurveA.fits", fmt="ogip")

lcurve_new.fits (54 KB)
------------------------------------------------------------------------------
  Type:         Pre-computed light curve
  Format:       FITS (OGIP standard)
  Description:  Simulated light curve (Fake X-1)
  Load with:    Lightcurve.read("lcurve_new.fits", fmt="ogip")

LightCurve_bexvar.fits (416 KB)
------------------------------------------------------------------------------
  Type:         Pre-computed light curve
  Format:       FITS
  Description:  Upstream excess-variance (bexvar) test fixture
  Header:       eROSITA MERGED, OBS_ID 300007, 2019-11-03T01:08:06
  Usage:        Testing variability and excess variance spectrum analysis;
                independent mission provenance has not been established
  Load with:    Lightcurve.read("LightCurve_bexvar.fits", fmt="ogip")

================================================================================
                           LOADING DATA IN PYTHON
================================================================================

Using Stingray directly from the source checkout

    from astropy.io import fits
    from stingray import EventList

    filename = "files/data/xte_gx_test.evt.gz"
    evt = EventList.read(filename, fmt="ogip")
    # This excerpt has one interval per GTI extension. Both explicitly
    # use TIMEZERO=0. Apply the half-tick correction only to photon times.
    with fits.open(filename) as hdus:
        gtis = [h.data for h in hdus if h.name == "GTI"]
        start = max(g["START"][0] for g in gtis)
        stop = min(g["STOP"][0] for g in gtis)
    evt.gti = [[start, stop]]
    lc = evt.to_lc(dt=0.125)
    print(len(evt.time), len(lc.time), int(lc.counts.sum()))

Expected output for this file is 3518 792 3415. Stingray 2.3.2 also
shifts the GTI edges when reading the event list. The code above restores
the recorded interval boundaries to match the desktop analysis.

Using StingrayExplorer UI:

    1. Go to "Data Ingestion" page
    2. Click "Browse Files" and select the file
    3. Choose format: "OGIP/FITS (recommended)" for .evt/.fits files
    4. Enter a name for the dataset
    5. Click "Load Event List"

================================================================================
                              DATA SOURCES
================================================================================

HEASARC (NASA):     https://heasarc.gsfc.nasa.gov
NICER Archive:      https://heasarc.gsfc.nasa.gov/docs/nicer/
Stingray Docs:      https://docs.stingray.science/
Zenodo Dataset:     https://zenodo.org/record/6785435

================================================================================
                              FILE FORMATS
================================================================================

.evt / .evt.gz    - Event list files (photon arrival times + metadata)
.fits             - FITS format (Flexible Image Transport System)
.gz               - Gzip compressed files (auto-detected by Stingray)

Format parameter for EventList.read():
  - "hea" or "ogip" : HEASARC/OGIP standard FITS event files
  - "hdf5"          : HDF5 format
  - "ascii.ecsv"    : ASCII Enhanced CSV

================================================================================
See the qualification guide for the numerical comparisons and export checks.
================================================================================

================================================================================
                         BUNDLED SAMPLE SHA-256 (Stingray 2.3.2)
================================================================================

1c7f44af48aff9d0fcda45b0250df6414bf23bde38420e365bd5f78831d1f924  LightCurve_bexvar.fits
9a741faecbbf108044fc95de8c93bbce45485d0666cfba14d213fd2c42fae9e3  lcurveA.fits
e78a2ff271b2d4d8e0e380e9614320fcbd5b8dd7c6ae0518e8e3d700237c3f6f  lcurve_new.fits
a3d6385ab1a3fc51ffe3b06263a4c296d1a9219e8f4aa1ed57eaac3fd18da9d4  monol_testA.evt
95fea683fd3afe4c5d39b062e3011f125d911439997d018d1c5327cd7d8c6384  monol_testA_calib.evt
234a576b45730304e4452eecf76e5ac87b50851653dcfab53157b4ef9ee66ec6  monol_testA_calib_unsrt.evt
f05cccc724486378145793f51abff23b1400fe2d71f8564c5ee2193a680bd089  nomission.evt
34fe9cbfe71bf89b5bec24e93adc113557c3a09349e90f51476beb8a24bfbf6d  xte_gx_test.evt.gz
0b04b9b4b071a3c087e3a677eee8ff8160e91427ebdc93a3393f650e48be4335  xte_test.evt.gz
