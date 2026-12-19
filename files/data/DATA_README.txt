================================================================================
                    StingrayExplorer Sample Data Files
================================================================================

This folder contains sample X-ray astronomy event lists and light curves for
testing and demonstration purposes with StingrayExplorer.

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
  Source:       Test data based on RXTE format
  Mission:      RXTE (Rossi X-ray Timing Explorer)
  Description:  Small RXTE-format event list for testing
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
  Description:  Light curve for testing excess variance (bexvar) calculations
  Usage:        Testing variability and excess variance spectrum analysis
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
