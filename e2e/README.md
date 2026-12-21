# Desktop workspace acceptance

For release qualification, start with the [release qualification guide](../docs/source/qualification.rst).
The qualification runner binds the named native workflow reports, frozen-backend
checks, and extracted-app startup smoke to the candidate and its source snapshot.
It uses the harnesses documented below. The extracted-app smoke checks launch,
runtime isolation, and clean shutdown. Named workflow acceptance also exercises
the actual analysis, persistence, and export paths.

## Live HEASARC archive qualification

With NASA HEASARC network access and the repository's Python and Node
dependencies, run the explicit live checks below. They are separate from
ordinary offline test runs.

```sh
cd python-backend
python -B -m tests.check_heasarc_live browse
python -B -m tests.check_heasarc_live rxte
python -B -m tests.check_heasarc_live mission-browse --mission IXPE
python -B -m tests.check_heasarc_live crawl
python -B -m tests.check_heasarc_live crawl-limits
python -B -m tests.check_heasarc_live crawl-disconnect
python -B -m tests.check_heasarc_live search
python -B -m tests.check_heasarc_live search-timeout
python -B -m tests.check_heasarc_live name
python -B -m tests.check_heasarc_live download
python -B -m tests.check_heasarc_live download-contract
python -B -m tests.check_heasarc_live disconnect
python -B -m tests.check_heasarc_live concurrency
python -B -m tests.check_heasarc_live publication
python -B -m tests.check_heasarc_live refusal
python -B -m tests.check_remote_source_live
cd ..
node node_modules/vitest/vitest.mjs run --config e2e/heasarc-live.vitest.config.ts
```

The Python checks query NICER observation 2300020114 (kap01 Cet), traverse
the actual HEASARC directory, cancel a real transfer after an initial chunk,
and retry through the authenticated SSE download route. The retry downloads
one complete 2,032,317-byte cleaned EVT product into a disposable directory.
Its SHA256 must be identical to the original mission fixture. Exclusive-save,
wrong-grant, source-policy and authentication refusals must preserve the file.
A separate granted event load must preserve all 88,403 arrival times, PI and
detector values, and 85 GTIs. The archive index presents rounded file sizes.
The search check uses the measured NICER nominal pointing and target coordinates
for a successful cone and a narrower empty cone, respectively, and the exact
observation identifier. It verifies the actual catalog coordinates and date and
exposure filters, worker capacity, off-loop execution and the bounded TAP
queries. HEASARC declares the `ra` and `dec` columns in degrees for all eleven
supported catalogs. See the [HEASARC ADQL example](https://heasarc.gsfc.nasa.gov/docs/xrism/analysis/workshops/doc_feb23/Jaffe_HEASARC.pdf).
The search-timeout check holds two admitted genuine NICER and RXTE searches
past the real 35-second response limit. Their capacity remains reserved until
the underlying catalog queries finish, after which an exact ObsID retry succeeds.
The separate name check uses HD 20630, the SIMBAD identifier of the observed
target. Name resolution requires the external CDS Sesame service. During the
December 2026 qualification run its pinned primary endpoint returned a redirect, and
direct Harvard and IDIA mirror probes timed out on the qualification host.
The three original name-only regression gates remain pending genuine successful
external resolution, with assertions retained in test_archive_search_security.legacy-reference.txt. See the
[SIMBAD target record](https://simbad.u-strasbg.fr/simbad/sim-id?Ident=HD+20630)
and [Sesame resolver documentation](https://cdsarc.cds.unistra.fr/doc/sesame.htx).
The RXTE check retrieves observation 93087-01-02-11 and its actual AO12 cycle
from XTEMASTER, traverses the official directory and identifies both measured
PCA SE7 event files. Older records with the proposal number alone retain their
estimated archive path. Search the exact observation again to obtain its catalog
cycle. See the [RXTE archive guide](https://heasarc.gsfc.nasa.gov/docs/xte/archive.html).
The mission-browse check also accepts `XMM-Newton`, `Swift`, `Chandra`,
`NuSTAR`, `ASCA`, `Suzaku`, `XRISM` and `Hitomi`. For XMM 0123700401, IXPE
03250801, Swift 00375246000, Chandra 635 and NuSTAR 30001023002 it uses the
original public event product metadata in `mission_channel_references.json`,
verifies the live catalog and directory entry, checks event classification and
the approximate listed size. The archive check transfers catalog and directory
metadata only. It also checks screened ASCA sequence 60000000, Suzaku 401050020,
XRISM 000126000 and Hitomi 100040030. The archived ASCA identifier is its catalog
`sequence_number` and its archive directories use eight-digit names. See the
[ASCA archive guide](https://heasarc.gsfc.nasa.gov/docs/asca/archive.html),
[Suzaku data conventions](https://heasarc.gsfc.nasa.gov/docs/suzaku/analysis/abc/node6.html),
[XRISM example](https://heasarc.gsfc.nasa.gov/docs/xrism/analysis/abc_guide/XRISM_Data_Analysis.html)
and [Hitomi analysis guide](https://heasarc.gsfc.nasa.gov/docs/hitomi/analysis/hitomi_stepbystep_20161222c.pdf).
The crawl check observes seven real bounded, pinned NICER archive GET hops,
including the authenticated request-disconnect callback, and verifies all
22 listed products and the shared directory and entry budget. The crawl-limits
check exercises a real archive response beyond an explicit smaller byte cap and
allows a real crawl deadline to expire after one genuine root response.
The portable parser checks use the losslessly retained NASA NICER root and
event_cl directory indexes, with their source URLs and both raw and stored
SHA256 values in `nicer_2300020114_index_provenance.json`. Deliberately altered
links and missing size annotations exercise the actual parser's security
boundary with the original observation names and directory metadata.
The remote-source check uses the same genuine NICER directory index and the
official TAP service with their real TLS peers. It verifies one DNS lookup per
hop, numeric approved addresses, original Host and SNI, identity transfer
encoding, disabled automatic redirects and environment proxies, phase timeout
configuration, one-shot raw chunks, decoded HTML, the encoded TAP form and
the real catalog result. Its individual sections are stream, form, refusal,
redirect, deadlines, peer, binary and form-cap. The December 2026 run returned 975 HTML bytes with SHA256
e0a3449523009662f378940707132f6f01847eb529ed206129477d07842c3c97,
identical to the captured index, and the TAP response returned NICER observation
2300020114 at RA 49.83990 and Dec 3.36977 degrees. The actual directory's
301 redirect is refused with zero allowance and independently resolved and
peer-validated on both legitimate hops with one allowed redirect. The genuine
975-byte Content-Length is rejected before raw iteration when limited to 128
bytes. Cancellation after one 64-byte chunk and async cancellation before I/O
are verified. Deliberately malformed Content-Length values are applied to the
closed, genuinely received response for direct parser checks. An actual absent
file returns HTTP 404 and its query is redacted. The deadlines check sets a
one-microsecond connect timeout on the actual official endpoint, verifies that
attempted connections used public numeric addresses and no peer was accepted,
then expires a real five-second overall deadline after the first actual 64-byte
chunk. A reserved invalid hostname exercises a genuine DNS failure with no
transport. Errors omit the public query marker and underlying connector or
resolver exception. For actual peer metadata validation, the live IPv4 peer
129.164.179.23 is compared with the alternative actual DNS IPv6 address
2001:4d0:2310:150::23 and an incorrect expected port, and both are refused.
Removing the live response metadata solely during direct parser validation
also causes refusal. After closing the genuine network stream its remote
address is unavailable and validation fails closed. The separate binary check
fetches the real NICER auxiliary catalog ni2300020114.cat (17,280 bytes,
SHA256 0e24368831f94236dae8e91c2d75b2f5014aea9f412752aa543f17b8a8db4b97).
It has the observation identifier and 22 FITS catalog rows and is refused as
invalid UTF-8. Its embedded checksum/datasum results are PRIMARY 0/1 and
CATALOG 0/0. This source integrity caveat is recorded because the catalog is
used for binary/text rejection only. These checks transfer only public archive
metadata.
The form-cap check also receives a genuine chunked TAP response without a
Content-Length and rejects it during raw iteration at a 128-byte bound.
Fourteen individual remote-source regression gates remain pending for
unavailable genuine adverse conditions. Their identifiers and exact reasons
are preserved in test_remote_source.py with the original assertions retained
in test_remote_source.legacy-reference.txt. They cover mixed/empty/malformed
DNS, rebinding and address fallback, non-public peer identity, adverse or
cross-host redirects (including POST redirect refusal), unexpected content
encoding, remote body read timeout and expiry while DNS is in progress.
No simulated remote transport executes in the portable or source suite.
The crawl-disconnect check closes a genuine HTTP listing
connection after the first real NASA directory response. The backend cancels
the recursive child requests and preserves the workspace state.
The download-contract check starts a distinct genuine NICER unfiltered event
transfer from observation 2300020114 and cancels after 262,144 bytes. It
observes the actual archive policy, timeout object, redirect limit, chunk
size, overall byte cap and cancellation callback. The preserved measured
cleaned event file in the same directory retains its original SHA256 and all
private staging is removed. Download and publication cases reuse the prior
genuine receipt and FITS checks. Four exact adverse archive-download gates
remain pending, for a recognized ASGI disconnect after publication before
receipt, a remote mid-transfer server failure, HTTP 200 ending short of its
Content-Length, and an unsolicited HTTP 206 response. Their historical
assertions are preserved in test_archive_download_security.legacy-reference.txt.
The disconnect check closes the real SSE response after the first progress
event from NuSTAR observation 10002007001 (Vela X-1), FPMA cleaned event file
(343,254,700 bytes). The backend must remove staging and join its writer
without publishing a file or adding a dataset.
The concurrency check holds one genuine partial FPMA and one FPMB transfer
from the same NuSTAR observation. A replayed destination grant and an
over-capacity request must be refused before another remote client starts.
Closing both initial streams must remove all staging and join both writers.
The publication check downloads the distinct NICER orbit product
``ni2300020114.orb.gz`` (40,712 bytes, SHA256
``b1d0f7c944d9df62372b1eb3c3cbea7375ab4200c6744eaacfc349e5bcb6e94d``).
It closes the real HTTP connection immediately after native publication and
verifies both FITS HDU checksums, the 637-row ORBIT extension and the retained
artifact's exact digest. The backend must close publication handles before
producing completion, and a fresh granted retry must preserve the artifact.
The check records the ASGI disconnect decision and receipt serialization. A
closed TCP client may lose the receipt before the server observes disconnect;
the client still has an unconfirmed outcome.
The refusal check requests a known absent object in the same genuine NICER
observation. HEASARC returned HTTP 404. The response exposes only the status,
and the measured NICER event file already in the destination directory keeps
its original checksum.
The renderer check queries the real archive routes and exercises RXTE cycle
propagation from the observation form, file-tree selection, collapse and
expansion, one-file admission and fail-closed behavior
when a native save grant is unavailable. The native Linux archive check uses
the actual Electron save picker and Cancel Download action under a private
Xvfb and D-Bus session. With the source application built and the preview port
available, use `e2e/archive-linux-native.mjs` following the same setup as
`e2e/workspace-linux-native.mjs`.

```sh
XDG_RUNTIME_DIR=<private-runtime> xvfb-run -a dbus-run-session -- \
  node e2e/archive-linux-native.mjs --root <source> --tools-dir <playwright-tools> --output <new-evidence-dir>
```

It cancels a real GTK destination chooser, saves the measured ASCA sequence
60000000 screened file `ad60000000g200170m.evt.gz`, and twice cancels a genuine
NuSTAR Vela X-1 transfer using fresh native grants for the same destination. It
verifies that both partial transfers leave the destination unavailable for load,
that the completed 105,886-byte ASCA file keeps SHA256
`569c65164cb992c1d736c0e03ebfffa92a388aed3c08d4d918726876bfe13bd6`, and that
the actual workspace exits cleanly. The `--resume` and `--quit-only` options
preserve a completed artifact when isolating cancellation or shutdown recovery.
For genuine same-dialog cancellation and full retry, use the additional
option `--retry-complete`. The real GTK picker saves the distinct NICER
unfiltered archived event file `ni2300020114_0mpu7_ufa.evt.gz` for observation
2300020114. The first transfer is cancelled at measured progress. The dialog
and selected file stay in place, the output and private staging are absent,
and no dataset catalog refresh occurs. A second native selection of the same
destination completes the 79,936,150-byte transfer, reports 76.2 MB and
invokes exactly one actual authenticated dataset catalog refresh. The fresh
workspace remains empty. Its SHA256 is
`e8418dea383b1f4adc2a4b8103e6fd8783a9f220678bdd386cec765f1cb511dc`.
Independent FITS reading verifies all ten HDU checksums and datasums, 4,429,420
event rows, four main GTIs and four per MPU, TT LOCAL, TIMEZERO −1 s, and
52 detectors. Combine `--retry-complete --quit-only` only to retain a completed
artifact during isolated clean-exit recovery without repeating the download.
The `--issuer-race` option uses a separate isolated desktop. It briefly pauses
only its verified Python child while real GTK chooses an empty agent-owned
destination parent, removes that parent, and resumes the child. The genuine
native file-grant issuer returns HTTP 400, the dialog remains open with a
sanitized failure notification, the backend is ready, and no archive POST,
dataset catalog refresh or file mutation occurs outside the removed empty
test parent. Both modes exit cleanly. One renderer regression remains
explicitly pending, the adverse extra terminal event following confirmed
completion. The unavailable condition and original assertions remain in
FileBrowserDialog.test.tsx and FileBrowserDialog.legacy-reference.txt. No
simulated IPC or transfer executes in the renderer suite.
The renderer API check uses real test-session native grants and the actual
download SSE route. It saves the distinct ASCA screened event
`ad60000000g200270l.evt.gz` from sequence 60000000 (61,289 bytes, SHA256
`b3023157b0eb72269003e517a56c2a202532f702297415d7989ea0092f3e83d5`), verifies
3,038 measured events and all three FITS HDU checksums, refuses a same-path retry,
and cancels a real partial NuSTAR transfer with the renderer's AbortSignal.

## Toolbar accessibility and reduced motion

Run the real source renderer in an isolated headless Chromium session using
the Playwright tools from the desktop acceptance setup below.

```sh
node e2e/toolbar-accessibility.mjs --tools-dir /tmp/stingray-workspace-acceptance-tools
```

Install Chromium for that Playwright version if it is unavailable. Use
`--browser-executable` with the path to an existing compatible Chromium
binary when appropriate. The check verifies the visible Home content with
reduced motion, the normal-motion preference, the processing indicator's
keyboard focus, and the navigation and toolbar controls. It does not need to
start Python, load an observation or intercept any API responses. The
temporary renderer cache and browser session are closed after each run.

## RXTE analysis forms

Run the following checks from the repository root with the project Python
and Node dependencies available.

```sh
python -m pytest -q python-backend/tests/test_rxte_averaged_covariance.py python-backend/tests/test_rxte_variance_views.py python-backend/tests/test_rxte_rms_views.py python-backend/tests/test_rxte_lag_views.py python-backend/tests/test_rxte_colour_views.py python-backend/tests/test_rxte_correlation_views.py
node node_modules/vitest/vitest.mjs run --config e2e/mission.vitest.config.ts e2e/energy-forms.mission.test.tsx
python -m pytest -q python-backend/tests/test_rxte_lightcurve_view.py
node node_modules/vitest/vitest.mjs run --config e2e/mission.vitest.config.ts e2e/lightcurve.mission.test.tsx
python -m pytest -q python-backend/tests/test_rxte_power_view.py
node node_modules/vitest/vitest.mjs run --config e2e/mission.vitest.config.ts e2e/power.mission.test.tsx
python -m pytest -q python-backend/tests/test_rxte_single_power.py python-backend/tests/test_rxte_log_power.py
node node_modules/vitest/vitest.mjs run --config e2e/mission.vitest.config.ts e2e/single-power.mission.test.tsx
```

The Python check compares registered route responses with Stingray and
an independent histogram and Fourier calculation. Keep separate captures
for the older and current low-count policies described in
[QuickLook analysis](../docs/source/analysis.rst).

The renderer check uses jsdom and real HTTP requests. It starts an
isolated loopback service on a temporary port. The event list, RMS,
lag, variable energy, colour diagram, averaged covariance and excess variance handlers use measured M82 photons. The
test submits the default covariance form, a rejected fractional run, a
2–6 keV reference and two 6–7 Hz windows. For excess variance, it tests
fractional rms and signed results at 0.1 s and fractional rms at 1 s.
The RMS form submits the default fractional calculation, rejects a name
with leading whitespace, stores a named result and checks that a second
submission cannot overwrite it. Only this process holds the result.
The lag form compares the default reference with 2–4 keV and keeps all
five lags when only two error estimates are finite. The combined form
checks the 0.5–10 keV defaults, sparse 106–110 keV bands and the empty
0.5–1.1 keV range. Missing Fourier panels leave the count axis linear
and all five counts visible, including zeros.

For colour diagrams, verify both hardness ratios and intensity against the
same events in 16 s and 2 s intervals. Check the gaps when a selected band
has no photons. Switch to one ratio over the entire GTI, save the result
and confirm that a second submission leaves the original intact.

For correlations, serve both request schemas, real event previews and
the two M82 lists split at PI channel 64. The renderer exercises 50 and
100 ms autocorrelations, named storage, unfiltered cross-correlation and
two energy bands of one list. The [Stingray reference](https://docs.stingray.science/en/stable/_modules/stingray/crosscorrelation.html)
and independent mean-subtracted dot products check the measured curves.
To regenerate the capture, run `python -m tests.test_rxte_correlation_views`
from `python-backend` and direct stdout to a fresh JSON file. Session IDs
change on each run.

The light curve check compares the 1 s and clock-adjusted 0.3 s bins with
Stingray and independent photon counts. It exercises duplicate refusal,
saved warnings and a fresh server on the same port through the desktop
lifecycle and status store. Deletion requires the current identity and
is limited to the disposable inspection selection and the test products
`m82_lc`, `m82/01 + PCA` and `m82_again`. Closing the test process input stops the
listener. Native window and package checks remain separate.

The averaged power check follows the [Stingray example](https://docs.stingray.science/en/stable/notebooks/Powerspectrum/Powerspectrum_tutorial.html)
with fractional rms normalization and twelve 8 s windows. The test
requests 0.06250001 s bins and 8.01 s segments to check rounding.
It compares the 1–3 Hz rms, integrated power, 95% modulation limit
and noise-subtracted spectrum. The loopback server requires the
actual parent ID for each of those operations.

For a single spectrum, use the same event list and time bin with Leahy
normalization. Compare the 791 positive frequencies below Nyquist and
their uncertainties. At a 1% threshold check seven single-trial peaks
and zero after correcting for all frequencies. Repeat with the 2–10 keV
selection and check both corrected peaks. The period search must keep
the unfiltered source identity and decline a filtered handoff. Check the
same-port restart and name reuse cases with the disposable server.
For logarithmic binning, check the 143 groups against geometric edges,
the mean frequencies and powers, and the propagated errors. Regenerate
the saved display with `python -m tests.test_rxte_log_power` from
`python-backend` and direct stdout to a fresh JSON file.

For the 95% limit on M82, restrict the single spectrum to
6.493–6.497 Hz. The only included bin is 643/99 Hz. Its Leahy power
is 0.1073583629. Compare with the direct complex sum and independent
noncentral chi-square inversion in `tests.test_rxte_single_power`.
Expect an amplitude limit of 0.01107651 on 2.3.2. On 2.2.10 the
upstream solver misses the quantile, so check the warning and absence
of a reported limit, including after reopening.

Two other RXTE controls exercise real diagnostic boundaries. The
first 16 complete 128 s integrations of PCA Cyg X-2 Standard 1 on
2005-05-21 give three probabilities rounded to zero. Recheck the
counts using `tests.check_rxte_red_noise`. Read the log probabilities
and retain the warning when reopening. The other control uses two
disjoint PCA M82 PI ranges [0,64) and [64,256) over the 64 s local
window at 1/16 s resolution. Subtract a quarter of the second curve
from the first. Verify that the propagated uncertainties prevent
ideal Poisson diagnostics and that subtracting a user level of 1.9
in Leahy units preserves the signed powers. These are numerical
controls only.

## General I/O mission renderer

Run the real renderer and constrained disposable Python backend against
measured RXTE M82 data, the original NICER 2300020114 archive, and the
verified NuSTAR mission response.

```sh
node node_modules/vitest/vitest.mjs run --config e2e/mission.vitest.config.ts e2e/general-io.mission.test.tsx
```

The backend admits known inputs and temporary destinations only. The private
test process issues actual native read/write grants; the renderer drives
their asynchronous picker continuation, including cancellation and late
completion. Native desktop qualification examines the OS picker separately.
The renderer exercises exact FITS timing metadata including gzip input,
response units and PI midpoints, actual CSV/ECSV/HDF5, QDP, XSPEC, and PRESTO
exports, no-overwrite refusal, immutable product identities, backend restarts,
exact JSON table exchange and the standalone Python reader receipt. The QDP and
XSPEC outputs are independently reopened and compared with measured M82 power,
frequencies and uncertainties. The PRESTO workflow verifies the measured
2–8 keV count stream, observation metadata and destination invalidation after
editing an observation field. The optional NuSTAR FPMA
calibration case requires the original FPMA cleaned product of observation
30001023002. It uses the explicitly selected historical DET3 v002 response.
See `python-backend/tests/mission_nustar.py` for the expected observation
path and digest.

The optional HDF5 absence check runs only in an actual Python installation
without `h5py` available, and must be run separately from the HDF5-supported
cases.

```sh
node node_modules/vitest/vitest.mjs run --config e2e/mission.vitest.config.ts e2e/general-io.mission.test.tsx -t 'reports optional HDF5 as unavailable'
```

## Dynamical power on the M82 GTI

For the direct display, use requested dt=0.06250001 s and segment
size 8.01 s with Leahy normalization. Verify all 63 × 12 cells,
the actual 8 s window, the clock adjustment and warnings. Refuse
a duplicate name and retain the original spectrum. An empty name
must retain the complete matrix under its generated name.

For the background preview, use dt=1/32768 s, one-second windows
and fractional normalization. The first 16 complete windows use
607 photons. The 99-window result uses 3,415 photons with 16,383
positive Fourier frequencies below Nyquist. The renderer shows
512 frequency groups and 99 time groups, the full shape remains
attached to the stored result. The focused real-worker test checks
preview visibility, final data and cancellation before and after
memory admission. Compare the full matrix and both projections
with `python -m pytest tests/test_rxte_dynamical_view.py` from
`python-backend`.

The legacy renderer check uses rebased M82 windows [0,21) and [26,64)
with dt=1/128 s and 1/16 s segments. The actual result retains 834
nonempty Fourier windows from 944 complete windows. The legacy view
represents the 110 measured empty windows with explicit unavailable
powers. The check compares all rendered finite means and verifies
that the gap-crossing display group keeps its actual axis centers.
Regenerate using `python -m tests.test_rxte_dynamical_gap_view`.

## Power Colors from the M82 PI selection

Use the M82 event list with PI channels [0,64), a 1/64 s time bin,
16 s segments and bands A=[0.0625,0.125], B=[0.125,0.25],
C=[0.25,2], D=[2,16] Hz. The six segments are verified using
the same direct method and independent calculations as
`tests.check_rxte_power_colors`. All six fail the four-band
positive 3-sigma detection screen. Keep every signed variance and
error bar on the linear time plot. The colour and hue diagrams
explain the absence of valid points. This does not qualify plotting
positive colours or hue with a high-significance observation.

The real loopback form test checks the default 512 s grid refusal,
unsupported Fourier bounds, naming, duplicate refusal, immutable
plotted bands, warnings and unnamed analysis. Regenerate the
renderer capture from `python-backend` with
`python -m tests.test_rxte_power_color_view` and direct stdout to a
fresh JSON file. The offline archive regression retains the measured
band powers while reading the older schema without hue.

## Native custom noise across normalizations

In the version before parent tracking (32e6522), compute the same Leahy
spectrum as `m82_units`. Enter 1.9 for subtraction and 1.95 for custom
rms. Renormalise to fractional power and select custom rms again. Save
as `before-units.srproj`. In the updated application open that archive
in an empty session. Verify both entries are preserved for review.
Create the same Leahy spectrum as `m82_draft`. Clear and re-enter
both levels and calculate custom rms from 4 to 6 Hz. Renormalise to
fractional power and select custom rms. Check both actions are disabled.
Enter 0.056530014641288436 for rms (1.95 divided by 3415/99 counts/s).
Compute rms and check that subtraction is still disabled. Enter
0.0550805270863836 for subtraction (1.9 divided by the same rate).
Save As `after-units.srproj`. Subtract and Save As `sub-units.srproj`.
Check that the reviewed snapshot reopens read-only in a fresh session
with the same values and no new level warnings. From `python-backend`
compare the three projects with direct Stingray and photon counts.

```sh
python -m tests.check_rxte_noise_units before-units.srproj after-units.srproj sub-units.srproj
```

## Native power peak to period search

Open `xte_gx_test.evt.gz` in OGIP mode as `m82`. Compute `m82_ps` on
Power Spectrum with a 0.06250001 s bin and Leahy normalization.
Show the white-noise level. Find significant powers at 0.01 with
correction on, then off. Leave the seven single-trial peaks marked
and save as `single.srproj`. At the default 1400 × 900 window size,
check that the four measurements and the search action are visible
without horizontal scrolling. Reopen this project to check the table
and overlay again. Follow the [epoch folding example](https://docs.stingray.science/en/latest/notebooks/Pulsar/Pulsar%20search%20with%20epoch%20folding%20and%20Z%20squared.html)
using the highest peak at 44/99 Hz. Choose Search around that peak.
Keep 101 frequencies, 32 phase bins, no drift, no calibration and the
first GTI start as epoch. Run the search, fold candidate 1, then open
the phaseogram and run with 32 time bins. Keep the default result names.
Save separately as `pulse.srproj`. From `python-backend`, run

```sh
python -m tests.check_rxte_peak_handoff /path/to/single.srproj /path/to/pulse.srproj
```

The check compares each trial with `fold_events` and `ef_profile_stat`
on all 3,415 selected photons, including the last, and with independent
phase counts and exposure in seconds. Expect grid index 86 at
0.4480808080808081 Hz. The recorded time resolution and uneven exposure
preclude interpreting the largest statistic as a detection.

Stingray 2.3.2 `epoch_folding_search` resets phase zero to the first
photon and drops the terminal photon. With those conventions the
maximum is at 0.4467676767676768 Hz. Its `phaseogram` uses photon-span
edges and draws two cycles. The check verifies those conventions
separately. The app uses one cycle and divides the full GTI into time
bins. The total phase histogram agrees while 112 cell counts differ
between those time axes.

## Native light curve and averaged spectrum

Open `xte_gx_test.evt.gz` in OGIP mode as `m82`. Confirm 3,518 events,
one GTI and 103 events outside it. Generate `m82_round` with 0.3 s bins.
Keep the entire event list selected for the averaged spectrum, use the
bin and segment requests above, and store as `m82_aps` with norm `frac`.
Confirm 63 frequencies at 0.125 Hz spacing and 12 segments. Run the
1–3 Hz rms with ideal Poisson noise and the whole-spectrum upper limit
at 0.95 confidence. Keep the low averaging count warning with the rms.
Save as a new project. Subtract the ideal level as `m82_aps_nsub`.
Confirm a linear power axis with inverse Hz units and save separately.

From `python-backend`, run

```sh
python -m tests.check_rxte_power /path/to/fractional.srproj /path/to/subtracted.srproj
```

This checks the original photons and clocks, light curve, both plots,
complete powers and uncertainties, measured limits, parent identity and
preserved diagnostics. The amplitude limit assumes white noise.

## Native bispectrum

Open `xte_gx_test.evt.gz` in OGIP mode as `m82`. Select Bispectrum in
QuickLook and use 0.001 s bins, maximum lag 4, a uniform window and
unbiased scaling. Store as `m82_bis`, inspect magnitude and phase, then
save to a fresh project. From `python-backend`, run

```sh
python -m tests.check_rxte_bispectrum /path/to/inspection.srproj
```

The check compares the saved view, bin grid, third moments and complex
spectrum with the measurement at 1049 detector ticks per bin.

## Native correlations

Open `xte_gx_test.evt.gz` in OGIP mode as `m82`. Select QuickLook and
keep the default `same` mode throughout. Store three results in order.

1. In Auto Correlation, set 2 s bins with variance normalization and
   store as `acf_var`. The peak at zero lag is about 13.71. The denominator
   uses the noise-subtracted variance, so the peak can exceed one.
2. In Cross Correlation, enable two bands of one event list and select
   `m82`. Choose PI for both bands, with subject [0, 64) and reference
   [64, 256). Set 2 s bins and normalization `none`. Store as `ccf_two`.
   Confirm the peak at −14 s. A positive shift means the subject lags.
3. Keep the two PI bands. Change to 32 s bins and variance normalization,
   verify the changed-input warning and store as `ccf_var`. The corrected
   variances have opposite signs. All three lags are undefined. Check
   that the app explains this and omits the shift.

Save as a new project. From `python-backend`, run

```sh
python -m tests.check_rxte_correlation_forms /path/to/correlation.srproj
```

The checker verifies selections, complete bins from the TDB GTI start,
units, result identities, both final views and every correlation value.
Direct Stingray can warn about a negative square root for the third run.
Its nonfinite values must match the missing values in the project.
The lag grid and finite shifts must be exact. For mean-subtracted sums
in different reduction orders, allow relative error 1e-13 and absolute
error 1e-11. These methods return no per-lag uncertainty array.

## Native colour diagrams

Load the unchanged `xte_gx_test.evt.gz` as `m82` in OGIP mode. Select it in
QuickLook → Colour Diagrams. Keep the default energy bands, without further
event selection. Store the default 16 s calculation as `default16`, then use
2 s for `sparse2`. Enable background processing and run 0.01 s as
`short10ms`. Wait for the worker to finish. Disable background processing
and Colour 2, enable one segment per good-time interval and store as
`ccd run`. Save to a new project with that result still visible.

```sh
cd python-backend
python -m tests.check_rxte_colour_forms /path/to/color.srproj
```

The check compares the stored observation and dataset identity, all four
sets of bands, segment times, ratios, intensities and uncertainties with
[Stingray EventList](https://docs.stingray.science/en/stable/_modules/stingray/events.html)
and independent photon counts. The 10 ms run uses seconds from the first
GTI start and converts edges back to the observation clock for display.
Only seven first colours and eleven second colours are finite. None share
a segment, so the colour-colour diagram has no points. All 466 intensities
remain available.

## Manual RXTE first run

Follow [Try the bundled event list](../docs/source/data.rst) in a fresh
desktop session. Use an unmodified copy of `xte_gx_test.evt.gz` in an
empty directory. Keep the names `example`, `demo` and `demo_power`.
Save as `first.srproj`, quit and reopen that project. Export
`demo_power.ecsv` and save as `reopened.srproj` in the same directory.
From the repository root, run

```sh
python e2e/check_workspace_products.py DIRECTORY \
  --rxte-project DIRECTORY/first.srproj --rxte-project DIRECTORY/reopened.srproj
```

This checks the source digest and FITS checksums, photon rows, intersection
of both GTIs, 792 complete bins, all 395 Leahy powers and errors, frequency
spacing, ECSV units and persistent IDs. The independent FFT allows 1e-12
relative and absolute error for rounding. The exported arrays must match
the stored values exactly. This check also covers the RXTE step of
`--bundled-example` separately from the legacy harness.

## Native RXTE correction workflow

Follow **RXTE live fractions, background and baseline** in the
[qualification guide](../docs/source/qualification.rst). Use
`create_workspace_fixture.py DIRECTORY --corrections` on its own for
the measured inputs. The checker accepts `--correction-project PATH`
for each native save. It compares five stored curves and the edited
iteration count without invoking the broader workspace harness.

## Native AstroSat time selections

Prepare the two files in a fresh directory with
`python e2e/create_workspace_fixture.py DIRECTORY --crab`. The first is
the unchanged [Crab excerpt](../python-backend/tests/mission_astrosat.py)
from AstroSat LAXPC, observation C07_014T01_9000005314. The second keeps
all photon columns together in reverse row order and omits the header
start and stop keywords. Both lack GTI tables. Use them only for row and
clock checks, since neither establishes continuous exposure.

1. In Data Ingestion, browse to `no_gti.evt`. Expand Advanced Options,
   enable Partial loading and click Get File Metadata. Check the header
   span of 7,260.72 s and the suggested 100 s interval. Keep the start
   of 399101682.29276115 s. Change the end to 399101682.45432115 s,
   the time of zero-based row 91. Load 91 events and check the warning.
2. Select `endpoints.evt`, enable partial loading again and get metadata.
   Expect an endpoint span of 0.67 s. Keep the suggested range ending at
   399101682.96186125 s. Load all 1,000 events and check both warnings.
3. Keep the default event names. Save the project under a new name and run
   `python e2e/check_workspace_products.py DIRECTORY --crab-project PROJECT.srproj`.
   The checker compares the input digest, reversed FITS checksums, UTC clock
   at MJD 55197, detector IDs, energies in keV, times, warnings and selected
   bounds exactly. It includes the two photons with identical timestamps.

## Source workspace qualification

`workspace-workflow.mjs` maps the original workspace acceptance options to
real mission renderer, backend, and applicable native desktop checks. It deduplicates
the selected test files and records the outstanding native assertions for every
option. The following prints the mapping without starting any test:

```sh
node e2e/workspace-workflow.mjs --plan --stored-results --psd-components
```

Run with the project's Pixi development environment active, so the real
renderer-driven backend and Python tests use the locked dependencies. To run
only the mapped lower-layer checks, use `--without-native`. The
`--remote-ingestion` option also selects the independent live archive suite.
For native acceptance, build first and install Playwright outside the project:

```sh
npm install --prefix /tmp/stingray-workspace-acceptance-tools --no-audit --no-fund playwright
npm run build
node e2e/workspace-workflow.mjs --tools-dir /tmp/stingray-workspace-acceptance-tools --output /tmp/stingray-workspace-qualification
```

macOS uses the measured NICER project and actual native chooser workflow.
For Linux, run in a private Xvfb/D-Bus session and pass both `--private-xvfb`
and `--tools-dir`; this selects the measured M82 project A/B workflow. Without
that opt-in the orchestration omits the Linux native subset. Windows has no
equivalent source workspace picker driver in this orchestration yet.

Use a new output directory. `qualification.json` records the selected paths,
platform scope, execution statuses and pending acceptance assertions. Exit
status 1 indicates a failed executed check; status 2 means the executed checks
have finished and complete qualification is still pending. Renderer and
service checks cannot qualify a native file chooser or project reopen.

### Native stored-result history and renderer recovery

The separate Linux packaged driver `stored-history-native.mjs` uses actual
GTK Open, Save As and export pickers, a private offline Xvfb/D-Bus session,
a fresh application profile and an immutable package bound by three hashes.
It works with existing measured RXTE M82 modeling/assessment products,
NuSTAR 30001023002 pulsar products and measured-rate M82 simulator products.
The input projects must be preserved copies with the recorded result IDs,
creation times, source sessions and archive SHA-256 values.

Use the source `cases.json` and `supplemental-cases.json` retained with the
2026-12-20 Linux native evidence. Each descriptor identifies its original
archive through `source_evidence`, an absolute local copy `path`, and the
sha256, result IDs, creation times and original sessions expected in that
archive. Copy or extract the listed genuine archived projects to a private
scratch directory and update only the descriptor paths. An `additionalProject`
record identifies a separately preserved NuSTAR archive for native additive
Merge. Keep the original archive bytes and the hashes in the descriptors.

With locked Playwright/Python available, run inside the private offline Linux
Xvfb and D-Bus session using a short, previously unused output path:

```sh
node e2e/stored-history-native.mjs --private-xvfb \
  --package-root /path/to/qualified/linux-unpacked \
  --tools-dir /path/to/playwright-tools --python /path/to/locked/python \
  --package-executable-sha256 "$app_sha256" \
  --package-asar-sha256 "$asar_sha256" \
  --package-backend-sha256 "$backend_sha256" \
  --cases /path/to/cases.json --output /tmp/srh1
```

The first run covers all eight result families and four same-family pairs.
Repeat with `--supplemental-pairs`, `supplemental-cases.json` and a new output
path for the remaining four pairs. These runs browse the newer then earlier
scientific result by identity, export the earlier record, preserve an unrelated
unsent draft, save and reopen the project in a fresh profile, and compare the
same recorded views, plots, ECSV data, masks, metadata and units without any
scientific POST. The independent archive checker compares every scientific
record and array and detects lost or replaced identities after native Merge.
An interrupted run with a completed, verified original stage can resume that
stage's fresh reopen with `--resume-evidence /path/to/prior/output`, a new
output path, and the same exact package and input descriptors.

Use `--recovery-handoff` with the first descriptor file and a new output path
for the actual stored measured-rate simulator → Averaged Power Spectrum
handoff. It checks the immutable light-curve identity, original Leahy
normalization and segment length, independently derives the FFT powers and
errors, saves a clean checkpoint, deliberately crashes only the owned
renderer, and invokes native View → Reload. The replacement renderer must
show the same measured result arrays and the same backend session, state
revision and generation before clean quit. Abruptly lost unsaved renderer
state and interrupted project publication are separate unverified cases.

The historical eight-pair generator is preserved verbatim in
`stored-results.legacy-reference.txt`; the active shared catalog helper now
contains only its currently invoked real catalogue admission function.

### Historical workspace assertions (migration reference)

The following describes the retired harness preserved, byte for byte, in
`workspace-workflow.legacy-reference.txt`. Its generated observations and
substituted file dialogs are historical evidence only. These descriptions
preserve the assertions that still require exact real-data equivalents.
The current runner's option names refer to the explicit mapping in `--plan`,
and remaining requirements appear in its report.

`create_workspace_fixture.legacy-reference.txt` also preserves the historical
generator. The active `create_workspace_fixture.py` prepares only the genuine
AstroSat `--crab` and measured RXTE `--corrections` inputs described above.
The preceding generated observation options now fail closed.

Add `--stored-results` to exercise the history browser. The renderer client
computes two PSD fits, two simulated observations with native event lists
and two each of QPO recovery, period search, fold, phaseogram, posterior
and assessment. The test follows the spectrum's export button, visits the
newer then the earlier result of each kind, checks identities and submitted
inputs, and exports each earlier result to ECSV. After saving, restarting
and reopening, it repeats these checks, compares the data rows, and verifies
that the unsent segment duration survived. It fails if browsing triggers
another modeling, simulator or pulsar calculation. Once the draft and
exports are verified, the test sends the earlier simulation to Averaged
Power Spectrum, checks the light curve's identity, 8 s segments and Leahy
normalization, and explicitly computes an unnamed spectrum. The independent
checker compares it and the simulation's original spectrum with the FFT
of the exported counts inside both GTIs. Allow extra time for the
scientific calculations and 40,000-row posterior exports.

Use `--spectrum-handoffs` to follow **Send to** from a single power spectrum
to an averaged spectrum and then a dynamical spectrum. This checks that the
original event ID, PI selection, normalization and submitted time bins and
segments survive edits to the source forms. It compares the dynamical
worker's output with the direct result from those same photons.

Use `--legacy-project` to open a copy of the pre-registry project after a
backend restart. The run displays the historical power spectrum, exports
it by ID and saves a new snapshot. The independent checker compares the
original state, array bytes, renderer values, identities and exported
frequency and power columns. Include
`python-backend/tests/fixtures/pre_registry_project.srproj` in the
source tree when testing from an isolated build.

Use `--curve-identity` to select the same stored light curve manually for
single and averaged spectra. The workflow compares the requested and
returned source IDs. The independent reader rebuilds the photon histogram,
frequencies, Leahy powers and errors in all three saved projects.

Use `--colour-handoffs` to follow a colour diagram to the intensity-band
light curve and power colours. This can follow a direct calculation or
the background result from `--event-workers`. The test changes the
draft segment length before using both destinations. It checks the
observation ID and the original segment length, then verifies that the
historical diagram and edited draft survive reopening. The independent
reader compares counts, band variances and errors with the FITS photons.

Use `--cross-handoffs` to select two disjoint PI bands, calculate both
cross spectra and send them to Time Lags. Only the averaged cross spectrum
also offers Coherence. The checks cover source identities, frequency bins,
phase in radians and the conversion to time lags in seconds.
With `--ingestion`, each averaged destination selects another copy of
the observation, toggles two-band mode and restores the edited pair.
Requests must carry the correct IDs and selections on each calculation.
The identical photons must still yield the original phases and coherence.

Add `--ingestion` to open two synthetic OGIP light curves in succession.
The harness delays delivery of the first real inspection response until
the second table is visible. It then verifies the selected name and loads
that table. The same run checks a two-file batch, an event index range
and relative and absolute FITS time ranges. One input stores absolute
GTIs with a zero offset and relative photons with a nonzero offset.
Another stores microsecond photon times, millisecond header values and
absolute GTIs in seconds. The test checks the warnings on load and after
reopen. The independent checker reads the clocks and compares saved times,
GTIs, PI channels, rate bins and the source digest in all three snapshots.

Use `--spectrum-workers` to include both spectrum handoff options and run
the single and averaged power and cross spectra in background processes.
The workflow compares every plotted bin, phase, warning and source with
the direct responses. The averaged event spectrum uses **Stream segments**
in the worker. The checker reads all 127 powers and errors from the three
snapshots and compares them with the FFT of four full 32 s segments.
The workflow starts another averaged power spectrum on a stored
light curve, leaves the page, returns and cancels it. Only the earlier
successful result should remain in the catalogue and on screen.

Use `--navigation` to measure three light curve and spectrum round trips
before and after 102 real jobs rejected locally by the URL port policy.
The check compares backend and sidebar history, exercises search and jobs
with the keyboard, checks the console preference and clears history after
saving. The revision must stay clean. Timings include two animation frames
and are diagnostic. With `--spectrum-workers` it also holds the real result
request during a clear, checks the retrieved bins against direct output
and repeats cancellation after filling the job history.

Use `--backend-recovery` to exercise an unexpected backend exit after
opening a saved copy. This check ends only the isolated test application's
own Python child. It verifies the unsaved draft guard, restarts into an
empty backend, reopens the saved snapshot and checks the result identity
and diagnostic values before exporting. Use it with the source workflow.

Use `--worker-recovery` to interrupt a running background spectrum job in
the same isolated application. The check confirms worker activity before
terminating the backend, waits for its descendants to exit and verifies
that the preceding spectrum and draft survive. Both recovery options can
run together to check idle and active sessions in sequence.

On macOS, `--macos-project-open` uses Swift to send an Open Documents
event to the workflow's own Electron process. It checks that both the
event and Open Recent respect unsaved edits. After restart the picker
selects a different snapshot from the one suggested by the event. Only
the picker selection should be granted and restored. This exercises the
running application without changing Launch Services registration.

For the packaged macOS pre-readiness control, use
`e2e/packaged-native-startup-association.mjs` in an available private desktop
session. Supply the actual native app and an independently verified saved
project (`modeling-workspace-copy.srproj`) from the measured RXTE M82
`modeling-workflow.mjs` native workflow, plus their verified hashes, the locked Playwright directory and a Python executable
with psutil:

```sh
node e2e/packaged-native-startup-association.mjs \
  --app "$APP" --tools-dir "$PLAYWRIGHT_DIR" --python "$PYTHON" \
  --output "$NEW_OUTPUT_DIR" --project "$M82_PROJECT" \
  --project-sha256 "$VERIFIED_PROJECT_SHA256" \
  --launcher-sha256 "$VERIFIED_LAUNCHER_SHA256" \
  --asar-sha256 "$VERIFIED_ASAR_SHA256" --backend-sha256 "$VERIFIED_BACKEND_SHA256"
```

The driver launches once and edits an actual Power Spectrum form while the
backend reports `starting`, if that timing is naturally available. A real
Swift Open Documents event is sent only to that app. Both immediate event
status receipts must still report `starting`. When the backend becomes ready,
Cancel must preserve the draft before any native chooser or project POST.
It checks normal protected quit, owned descendant cleanup, and unchanged
application and archive hashes. If the startup timing is unobserved, the
result is explicitly `startup-timing-unobserved` (exit 2). Do not inject a
startup delay or keep retrying to force that timing. One actual packaged
Apple Silicon run observed and verified the complete sequence.

Use `--renderer-recovery` to check a renderer crash while the backend
remains healthy. The workflow saves any outstanding edits before forcing
the isolated window's renderer to exit. It reloads through the View menu,
compares the backend session, revision and spectrum IDs and checks the
quit guard on the replacement document. This tests recovery of backend
data. It does not establish recovery of unsaved renderer edits.

Use `--event-workers` for direct and background runs of both correlations,
all six energy spectra and Colour Diagrams. Use `--deadtime-workers` for
model and FAD corrections. The latter generates two more FITS files from
independent counters with 2.5 ms non-paralyzable dead time and imports
them through native file grants. Both options compare the unnamed direct
response with the named worker result. The comparison tests execution
parity and does not calibrate a real instrument.

Add `--candidate-handoffs` to fit the unfiltered 5 Hz signal's power
spectrum and open a period search from its significant peak. This follows
the first candidate into phase folding and then a phaseogram. The checker
recomputes the input spectrum, folded profile and phaseogram counts from
the original FITS photons. The peak comparison checks source selection
and frequency units. It does not estimate a search-wide false-alarm rate.

The historical `check_workspace_products.legacy-reference.txt` run independently
checked all three project archives produced by the previous harness. The active
checker requires an explicit measured `--rxte-project`, `--crab-project`,
`--correction-project` or `--segment-project` selection. For
stored results it compares the ECSV columns, masks, units and provenance
before and after reopening. For spectrum handoffs it reads the original FITS
events with Astropy and checks saved powers against a NumPy FFT. For cross
spectra it reconstructs the complex powers from the recorded magnitudes
and phases and compares them with the FFTs of the two bands. It also
checks phase and time lags, raw coherence and its uncertainty. For event
jobs it recomputes both correlation arrays and the colour ratios and rates.
For dead-time jobs it checks both detector streams and the original
uncorrected Leahy powers.

Add `--plot-downloads` to save a PNG and an SVG from the averaged spectrum
toolbar. The test sets the Electron download destination inside the output
directory. It checks the PNG signature and dimensions, parses the SVG for
plotted data and compares the axis titles and ticks with the on-screen plot.
The selected result ID must survive both downloads.

The retired harness used a new output directory and protected fixture and project
snapshots from accidental overwrite. It used an isolated Chromium user-data
directory and a Vite server on port 5173. It recorded no request headers,
credentials, or HAR trace, saved a failure report and screenshot, and cleaned up
only its own Electron session and child processes. Each surviving native check
provides its own evidence files described in the relevant section above.

`python-backend/tests/test_workspace_workflow.py` independently exercises the
authenticated HTTP workflow and reads exported ECSV, JSON, and FITS with Astropy
and Python. It checks archive round-trip equality, immutable identities,
diagnostic records, warnings, version receipts, no-overwrite behavior, and
atomic failure when restoring invalid archives or publishing invalid exports.

## Packaged macOS workspace qualification

`packaged-workflow.mjs` invokes `scripts/check_packaged_backend.py` against the
actual bundled backend of a specified `.app`. The frozen checker imports the
measured RXTE M82 observation, independently reconstructs its spectrum and
dynamical grid, verifies compiled HDF5 output, cancels a real worker and checks
cleanup. The explicit `--source` mode instead runs measured renderer and
service regressions using the project development environment. Inspect or run
the corresponding checks:

```sh
node e2e/packaged-workflow.mjs --plan
node e2e/packaged-workflow.mjs --app '/absolute/path/Stingray Explorer.app' \
  --output /tmp/stingray-packaged-qualification
node e2e/packaged-workflow.mjs --source --output /tmp/stingray-packaged-source
```

Each executed mode records its coverage and outstanding native assertions in
`result.json`. Exit status 1 reports an executed failure; status 2 reports
incomplete qualification. The existing actual Linux packaged import, light
curve/power spectrum, persistence and save/reopen evidence is a separate platform
check. The macOS packaged acceptance gate requires its own measured native
chooser, diagnostics, archive and export sequence.

### Historical packaged workspace assertions (migration reference)

The retired `packaged-workflow.legacy-reference.txt` describes the previous
acceptance gate and preserves every original assertion. The historical app
started from a fresh working directory with an empty task-owned directory
as `PATH`, an isolated Chromium data directory, and deliberately misleading
development-mode variables. The harness checks that the packaged app still
loads its shipped `file://` renderer, reports production mode, and launches
the backend and multiprocessing workers from inside the bundle. It does not
change `HOME`, read application credentials or inspect request headers.

The generated observation lasts 2,048 seconds and contains approximately two
million photons. The workflow completes and cancels actual frozen dynamical
power-spectrum jobs, renders the bounded heatmap, creates a selected light
curve and averaged spectrum, computes diagnostics, saves two snapshots,
restarts a clean saved workspace without a false unsaved-work prompt, checks
cancellation, saves before another restart, reopens and exports. Independent
Astropy and direct Stingray readbacks verify that the reopened dynamical
export contains every original scientific cell, beyond the smaller display
projection. Quit must exit normally and remove all captured owned children.

The report includes operation timings, a heatmap screenshot and process-tree
memory samples. RSS is summed across processes and can count shared pages
more than once; USS is reported only when the operating system exposes it for
every sampled process. Peaks between samples and before the sampler attaches
can be missed, and concurrent machine load affects timings.

Host Python is required by this test harness to generate input, monitor owned
processes and perform independent readback. Its path is never supplied to the
app. This controlled isolation verifies the packaged execution path on the
development machine; it does not certify installation or Gatekeeper behavior
on a fresh macOS machine without developer tools. The operating-system chooser
selection remains the same automated boundary as the source workflow.

`packaged-portability-smoke.mjs` performs a shorter launch and quit check on an
app extracted outside the checkout. It verifies production renderer/backend
paths, empty executable search path, isolated application data and normal
process-tree exit. Its public Electron lifecycle markers distinguish
`will-quit` from the eventual automation process exit. The optional
`--disconnect-inspector-on-quit` measurement closes Node's debugger only after
the application reaches `will-quit`; it helps identify debugger-drain overhead
and does not replace the full workflow's unmodified exit check.

## Packaged PSD fitting qualification

The measured workflow uses the actual bundled backend and independent M82
scientific checks. Run with the project's Pixi development environment active.
Inspect the migration plan or run the packaged backend checks:

```sh
node e2e/modeling-workflow.mjs --plan
node e2e/modeling-workflow.mjs --app '/absolute/path/Stingray Explorer.app' \
  --output /tmp/stingray-modeling-qualification
node e2e/modeling-workflow.mjs --source --output /tmp/stingray-modeling-source
```

The first executed workflow invokes `scripts/check_packaged_modeling.py` against
the supplied app's frozen backend and writes its independent report under
`frozen/`. The source mode instead runs measured renderer and backend regressions.
Both modes write `result.json` with the exact outstanding native assertions.
Exit status 1 indicates an executed check failed; status 2 indicates outstanding
native qualification. These reports do not certify the old native acceptance gate.

### Historical fitting assertions (migration reference)

The original `modeling-workflow.legacy-reference.txt` and its data generator,
`create_modeling_fixture.legacy-reference.txt`, preserve the old assertions and
provenance for historical review. The previous fixture contained Poisson events from a stochastic positive
intensity with a broad oscillatory component. The input is suitable for exercising
the fitting controls; the oscillator settings are not treated as exact PSD
parameter truth after event sampling and windowing.

The workflow imports the events, preserves a time-bin adjustment warning, builds
an original averaged Leahy spectrum, and completes constant and Lorentzian fits
in actual frozen workers. The constant fit is checked against the independent
sample-mean maximum-likelihood solution. It cancels another worker, verifies
result continuity across navigation, and saves both the completed fit and a
different, unsubmitted draft. A clean backend restart and native project reopen
must preserve the exact fit record and draft without submitting a replacement
fit. ECSV, JSON, and FITS exports are independently read by
`check_modeling_exports.py`; its Astropy/scipy checks cover every scientific
column, the full fit metadata, component equations, the ratio, and the normalized
Gamma log likelihood. The report includes the fit screenshot, process evidence,
receipts, operation timings, and normal shutdown of all captured owned children.

The current measured `python-backend/tests/test_modeling_workflow.py` separately exercises real
authenticated HTTP routes, independent fit optima and uncertainty checks, all
three export readers, exact project round trips, immutable parent/result IDs,
and atomic refusal of stale IDs or malformed fit archives. The current scientific
checks use measured spectra and independent Gamma-density calculations.

## Packaged Bayesian PSD qualification

The measured frozen-backend qualification invokes `scripts/check_packaged_posterior.py`.
Source mode runs the measured prior, qualified-diagnostics, grouped likelihood and
worker authority checks. Use the same `result.json` incomplete status and exit
codes described for PSD fitting:

```sh
node e2e/posterior-workflow.mjs --plan
node e2e/posterior-workflow.mjs --app '/absolute/path/Stingray Explorer.app' \
  --output /tmp/stingray-posterior-qualification
node e2e/posterior-workflow.mjs --source --output /tmp/stingray-posterior-source
```

The actual source-only grouped posterior driver `grouped-posterior-native.mjs`
uses real operating-system dialogs, and its independent archive reader is
`check_grouped_posterior_native.py`. Its completed native plot checks do not
qualify a packaged native project save and reopen.

### Historical posterior assertions (migration reference)

The retired `posterior-workflow.legacy-reference.txt` used an isolated profile
and working directory, an empty
task-owned executable search path, production renderer assets and real frozen
scientific workers. It uses the same synthetic observation generator as the PSD
fitting workflow. The native file chooser's selected paths are automated; priors,
sampling, scientific services, state publication, project persistence and export
verification run without replacement. Authentication headers and private renderer
stores are not inspected.

The workflow creates an original averaged spectrum and a stored constant-noise
MLE fit. It explicitly selects a bounded log-uniform prior, completes a short
chain that must be shown as qualified, then completes a longer run with adequate
declared diagnostics. It checks posterior trace, marginal and predictive plots,
cancels an actual frozen sampler, and retains the previous posterior while
navigating and editing a separate, unsubmitted prior draft. Native Save and Save
As must preserve the first snapshot. A clean restart and reopen must restore the
exact bounded posterior view and draft without refitting or resampling.

The renderer receives explicitly bounded previews. Full-chain preservation is
checked separately: the harness exports JSON before saving, then exports ECSV,
JSON and FITS after reopening. `check_posterior_exports.py` independently reads
all four files with Astropy/Python and checks every retained sample, step/walker
row order, physical log-likelihood/prior/posterior, units and complete metadata.
Its independent Gamma-density and truncated inverse-Gamma posterior checks use
the original fitted powers. Batch-means tolerances account for Monte Carlo
variation rather than treating ensemble draws as independent.

The reader also reconstructs declared predictive draws with explicit component
equations and the recorded random stream. A separate inverse-Gamma/Gamma
mixture-CDF check distinguishes mean-model uncertainty from observed-power
predictive scatter. These checks validate the declared prior and bin-center
Gamma model; they do not establish a physical QPO detection significance or
finite-observation-window calibration.

The output includes a full-workbench screenshot, the original and Save As
projects, pre-save full-chain reference, reopened exports, bounded display
reference, process evidence and a structured report. Protected quit must exit
normally and remove every captured owned child process. Host Python is used
only by the harness for fixture generation, process monitoring and independent
readback, and is not supplied to the application.

The optional `--disconnect-inspector-on-quit` closes the automation debugger
only after Electron emits its public `will-quit` event. It does not exit the
application or bypass its unsaved-work guard, backend shutdown or child cleanup.
The report records lifecycle markers and debugger detachment explicitly; the
same actual exit-code-zero and owned-process cleanup checks remain mandatory.

`python-backend/tests/test_posterior_workflow.py` separately exercises real
authenticated routes, explicit priors on the supported presets, independent
physical densities and posterior marginal oracles, full project round trips,
three export readers, overwrite refusal and atomic rejection of malformed
posterior archives.

## Packaged PSD assessment qualification

The measured packaged workflow invokes `scripts/check_packaged_assessment.py`.
Source mode runs measured acceptance and independent statistical readback,
including actual cancellation and retained failed trials. These checks write
the same incomplete status and preserve the separate native gate.

```sh
node e2e/assessment-workflow.mjs --plan
node e2e/assessment-workflow.mjs --app '/absolute/path/Stingray Explorer.app' \
  --output /tmp/stingray-assessment-qualification
node e2e/assessment-workflow.mjs --source --output /tmp/stingray-assessment-source
```

The original assessment fresh reopen parameters remain accepted with
`--reopen-project`, `--expected-summary`, `--expected-draft` and optional
`--exercise-unsaved-quit`. This mode reports the pending native checks and
leaves the supplied archive and expected artifacts untouched.

### Historical assessment assertions (migration reference)

The retired `assessment-workflow.legacy-reference.txt` launched the production renderer and bundled backend
from an unrelated working directory, with an empty executable search path and
a fresh application profile. Native file chooser path selection is the automated
boundary. Import, fits, sampling, assessment workers, signed grants, project
publication and export verification remain real.

The workflow imports the synthetic observation, creates an original averaged
PSD and fits a continuum and a continuum plus Lorentzian on exactly the same
bins. The null continuum has zero fixed power-law amplitude, making its free
noise parameter independently tractable; the alternative additionally searches
Lorentzian amplitude, centroid and width. A real null-posterior chain must pass
the application's declared sampling diagnostics before assessment is admitted.

The assessment runs both likelihood-improvement and highest-outlier checks in a
frozen worker. The main native run retains 640 trials, exceeding the 512-trial
renderer cap, so exports must prove preservation beyond the display subset.
Its result must render both simulated reference distributions and
the compared models. The harness cancels another real assessment, verifies
navigation continuity and a separate unsent draft, uses native Save and Save As,
restarts and reopens without fitting, sampling or assessment requests, and
exports all trial rows to ECSV, JSON and FITS.

`check_assessment_exports.py` independently reads those exports and their
pre-save JSON reference. It checks physical units, column types, every trial,
complete metadata and the saved parent identities. It reconstructs every
synthetic power vector from the recorded local Gamma random stream and generating
parameters, checks the refitted models with separate component equations and
SciPy Gamma densities, and recomputes the tail counts and binomial intervals.
The optional full null-posterior baseline also binds each recorded draw index
to the generating parameters in the actual retained chain. Failed fits remain
accounted for, and do not become silently removed simulation rows.

A historical second process verified fresh-profile renderer restoration using
the first run's explicit artifacts. The following now records the corresponding
pending native requirements; it does not open the project:

```sh
node e2e/assessment-workflow.mjs \
  --app '/absolute/path/Stingray Explorer.app' \
  --tools-dir /tmp/stingray-workspace-acceptance-tools \
  --output /tmp/stingray-assessment-fresh-reopen \
  --reopen-project /tmp/stingray-assessment-native/assessment-workspace-copy.srproj \
  --expected-summary /tmp/stingray-assessment-native/expected-assessment-summary.json \
  --expected-draft /tmp/stingray-assessment-native/expected-assessment-draft.json \
  --disconnect-inspector-on-quit
```

The historical fresh-profile check required exact restoration of the saved assessment view and draft,
zero fit/sample/assessment requests, rendered read-only plots and normal exit.
Both historical native modes recorded public lifecycle markers and required actual exit code zero,
no termination signal and zero captured owned children. The optional inspector
detachment is confined to public `will-quit` and never substitutes for those
exit checks. Only failure cleanup uses forced termination.

The harness installs a documented Playwright dialog listener before any close
action. It accepts `beforeunload` only during its explicitly requested quit.
Electron may already have closed its windows when that notification arrives;
the harness records such a notification as obsolete instead of sending an
unnecessary browser command. A missing-dialog or closed-target acknowledgement
race is acceptable only alongside both public final-quit lifecycle events with
zero windows, actual root exit zero and complete child cleanup. Unexpected
dialogs or other transport errors fail acceptance. Root-exit and lifecycle receipts are also
written independently of the final report. `--exercise-unsaved-quit` makes the
fresh-profile mode edit an unsent draft and exercise the native discard guard.

`python-backend/tests/test_assessment_workflow.py` separately exercises actual
authenticated HTTP routes, independent numerical readback, project restoration,
all three metadata-capable exports and atomic refusal of stale or malformed
inputs. These tests assess the declared independent-bin Gamma model and search
procedure; they do not establish observation-window calibration, a posterior
probability that a QPO exists or uniform frequentist posterior-predictive
tail probabilities.

Run the measured M82 renderer controls and worker authority regressions with
the project Python and Node dependencies available.

```sh
node node_modules/vitest/vitest.mjs run --config e2e/mission.vitest.config.ts e2e/assessment-controls.mission.test.tsx e2e/assessment-races.mission.test.tsx
node node_modules/vitest/vitest.mjs run src/api/assessmentSession.identity.test.ts src/components/modeling/PSDAssessmentResults.tails.test.tsx
```

The loopback service builds the fits and adequate posterior from measured
RXTE M82 photons, then uses the registered assessment and worker routes.
The authority checks delay completed, unaltered worker responses while
changing selections, restoring saved state, replacing real parents or
restarting the service. They also reserve the worker memory budget to make
queued cancellation reproducible.

The saved tail views contain the actual 32-trial Cyg X-2 low-frequency
test (first 33 measured Fourier bins, 80 averages, seed 59127), the M82
iteration-limited 32-trial assessment (seed 1729), an M82 calibration with
513 trials and 512 displayed rows, and the M82 native capture validated
without an available full product. Regenerate the data by running
`python -B -m tests.capture_assessment_tail_views /path/to/new/tail-views.json`
from `python-backend` with the test dependencies installed. New result IDs
and creation times are assigned on each capture. All scientific arrays,
tail counts and displayed intervals originate from the actual assessment
calculations.


## Packaged observation simulation and injection recovery

After building the application with the Simulator package and recording the
strict immutable-app manifest, run the new workflow:

```sh
node e2e/simulator-workflow.mjs \
  --app '/absolute/path/Stingray Explorer.app' \
  --app-manifest-sha256 '<64-character SHA-256 from the app-ready proof>' \
  --tools-dir /tmp/stingray-assessment-acceptance-tools \
  --output /tmp/stingray-simulator-native-2026-11-16 \
  --disconnect-inspector-on-quit
```

`simulator-workflow.mjs` starts the packaged application from an unrelated
working directory with an empty executable search path and a fresh application
profile. It enters Simulator through the actual native Analysis menu. The
renderer controls generate the observation; host Python supplies process
monitoring and independent export readback. Native chooser paths are automated,
while scientific jobs, generated native objects, file grants, project archives
and verified exports remain real.

The acceptance observation has 2,048 time bins over 128 seconds, a
positive intensity with a red-noise component and a damped stochastic oscillator,
Poisson counts and optional event times sampled uniformly within observed bins.
The saved observation retains its complete hypothetical trajectory, observation
mask and random-stream provenance. Generated native light curves, optional
events and a valid averaged PSD have distinct identities. The workflow also
computes an original averaged PSD from the generated count light curve and fits
it through the existing modeling workbench. Its constant-noise fit has an
independent sample-mean maximum-likelihood check. The latent oscillator controls
are simulation settings; they are not exact fitted Lorentzian parameter truth
after exponentiation, Poisson sampling and finite observing windows.

The recovery experiment uses separate calibration-null, held-out null and
injected observations. Its native configuration retains 64 calibration
trials, 160 held-out null trials and 160 trials at each of two injection levels,
for 544 complete rows. This exceeds the 512-trial display cap and remains within
the full-trajectory budget for the 2,048-bin recipe. The declared fixture uses
2,228,224 rate/count trajectory cells and 21,542,400 fit-bin iterations, within the respective 4,000,000 and 500,000,000 limits. The
source numerical preflight and independent replay are separate from packaged
application acceptance.

All requested rows remain in the product, including failed realizations or
refits. The finite calibration order statistic uses a strict comparison; held-out
false-positive and recovery fractions use separate trials. Their intervals
retain unknown outcomes. The marginal exchangeability bound does not guarantee
a conditional false-positive rate for a particular realized threshold.

The native workflow cancels an actual recovery worker, checks completed-result
continuity across navigation, and saves each result alongside a different,
unsubmitted draft. Native Save As must preserve the original project bytes.
After a clean backend restart, reopening must restore both exact result views
and both drafts without scientific submissions. ECSV, JSON and FITS exports
preserve the complete observation and every recovery trajectory, selected PSD,
fit vector, role, outcome and metadata record beyond the display projection.

`check_simulator_exports.py` reads these public formats independently. It
reconstructs the red process with a linear filter and the oscillator with a
complex recurrence, replays the named PCG64 streams, verifies Poisson counts
and optional event-bin identities, and computes segmented FFT powers directly.
It checks full trial roles and disjoint namespaces, physical models and Gamma
likelihoods, high-precision likelihood improvements, calibration rank and tie
rules, recovery fractions and conservative confidence intervals. Related native
light-curve, event, original-PSD and fit exports bind the generated realization
to the existing analysis workflow. Full metadata preserves the PCG64 integers
without passing them through a JavaScript number representation.

A second process verifies saved-state restoration with an independent profile:

```sh
node e2e/simulator-workflow.mjs \
  --app '/absolute/path/Stingray Explorer.app' \
  --app-manifest-sha256 '<the same immutable-app manifest SHA-256>' \
  --tools-dir /tmp/stingray-assessment-acceptance-tools \
  --output /tmp/stingray-simulator-fresh-reopen-2026-11-16 \
  --reopen-project /tmp/stingray-simulator-native-2026-11-16/simulator-workspace-copy.srproj \
  --expected-summary /tmp/stingray-simulator-native-2026-11-16/expected-simulator-summary.json \
  --expected-draft /tmp/stingray-simulator-native-2026-11-16/expected-simulator-drafts.json \
  --disconnect-inspector-on-quit
```

The report records emitted scientific-request counters before and after restore,
export and quit. Fresh reopening requires every counter to remain zero. Each
run binds the expected manifest to actual ASAR and executable hashes and checks
that those bytes, the harness and the independent reader remain unchanged.
Both runs require actual exit code zero, no signal, all captured owned children
gone, and public `will-quit` and `quit` events with zero windows. The documented
beforeunload handler and optional inspector detachment use the same narrow test
instrumentation as the assessment workflow; they do not replace those exit
requirements. Separate exit JSON and lifecycle JSONL files retain that evidence.

`python-backend/tests/test_simulator_workflow.py` exercises the real authenticated
HTTP workflow independently. Its smaller recovery fixture covers strict source
identities, scientific generation and original-PSD integration, full project
round trips, exact exports and atomic refusal paths. Earlier workflow harnesses,
validation reports and release archives remain separate evidence.

## Packaged Pulsar acceptance

`pulsar-workflow.mjs` exercises the actual frozen application with a checked
extraction of NuSTAR FPMA observation 30001023002 of 4U 0142+61. The 60-arcsec
region, 3–79 keV energy band and 153 original GTIs retain 12,637 measured
photons on the original TT LOCAL satellite clock, with `CLOCKAPP=False`.
It computes epoch-folding and unbinned Z-squared searches, selects a
candidate, creates a pulse profile and phaseogram, cancels another real worker,
and preserves different unsent drafts on all three pages. Run it against a
source-bound immutable application:

```sh
node e2e/pulsar-workflow.mjs \
  --app '/absolute/path/Stingray Explorer.app' \
  --app-manifest-sha256 '<the immutable-app manifest SHA-256>' \
  --tools-dir /tmp/stingray-assessment-acceptance-tools \
  --output /tmp/stingray-pulsar-native-acceptance \
  --disconnect-inspector-on-quit
```

The harness drives the actual macOS or private Linux GTK chooser. Scientific
services, workers, candidate handoffs, source authority, project archives and
exports run through the shipped application. `create_pulsar_fixture.py` checks
the original official archive SHA-256 and every HDU checksum before extracting
the selected measured arrivals and PI values without clock correction. Supply
`--fixture-source /path/to/nu30001023002A01_cl.evt.gz` if the original verified
file is available outside the standard NAS path. The strongest candidate is
a local timing-method comparison around the published approximate period,
not an independently barycentered astrophysical spin determination. A second
explicitly phase-selected extraction of 790 actual arrivals, restricted to
complete observed eight-second cycles, exercises probability underflow without
establishing detection significance.

For Linux source qualification use a private Xvfb/D-Bus session, a built
source checkout, locked Pixi backend and an unused output directory:

```sh
node e2e/pulsar-workflow.mjs --source-mode \
  --source-revision '<the 40-character source revision>' \
  --root /path/to/built-source --tools-dir /path/to/playwright-tools \
  --fixture-source /path/to/nu30001023002A01_cl.evt.gz \
  --output /tmp/stingray-pulsar-source-native
```

Native Save and Save As, backend restart and a separate fresh-profile reopen
must preserve complete products and distinct drafts. The harness records all
scientific POST counters; fresh reopening must leave them zero. The separate
`verify_pulsar_exports.py` reader checks every frequency, phase bin and matrix
cell against the verified measured photon times and GTIs using independent
histograms, Fourier sums, exposure integration and matching public Stingray
calculations. It reads complete ECSV, JSON and FITS,
including full source snapshots and numerical arrays beyond display previews.
Scientific product JSON bytes must match before and after reopening. The
native event-list JSON additionally records the actual exporting backend
session in its final history entry; its dataset ID, prior history and every
other scientific value must stay exact.

If the native export automation is interrupted after a successful project save,
the fresh-profile mode accepts `--resume-exports /path/to/previous-output`
alongside `--reopen-project`, `--expected-summary`, and `--expected-draft`.
It reopens the exact saved project, retains already completed export files,
finishes the remaining native export operations and independently verifies all
formats. It submits no scientific calculations.

Packaged reports bind actual ASAR and executable bytes to the immutable
manifest; source-mode reports record the source revision, built renderer and
Electron entry-point digests. Both record unchanged harness, reader and
fixture-generator hashes.
Actual exit code zero, no exit signal, public zero-window quit markers and no
owned child processes are required. Frozen-backend acceptance additionally uses
`scripts/check_packaged_pulsar.py`; a source-only preflight is distinguished from
an actual frozen-runtime result. Earlier package reports and archives are
preserved independently.

## Native macOS NICER mission-I/O acceptance

From a source checkout with a current Electron production build, locked Python
runtime and Playwright installed in a separate tools directory, run the real
macOS file picker, mission identification, approximate PI conversion, project
save and fresh-profile reopen. Use an unused output directory and keep the
native display available. The process drives the actual chooser via macOS
Accessibility, so the shell running the test needs that existing permission.

```sh
node e2e/nicer-native.mjs --root /path/to/clean-built-source \
  --tools-dir /path/to/playwright-tools --output /path/to/new-output
cd python-backend
python -B -m tests.check_nicer_native /path/to/new-output/nicer-native.srproj
```

The fixture is the checksum-verified NASA NICER observation 2300020114. Its
88,403 measured arrival times, PI channels, detector IDs and GTIs are compared
independently with both saved datasets. The checker verifies the active clock,
separate parent/derived identities, approximate PI/100 keV values and preview.
The native test checks the actual unsupported specialized-interpreter refusal,
the source digest, Plotly arrays and axes, historical restore and clean quit.
To check just a previously generated native project, pass `--project` with its
path and use another unused output directory. The test verifies its original
bytes and shows the saved result without recomputing it.

## Native Windows packaged scientific qualification

Run `scripts/qualification_native_platform.py` from a verified checkout on a
native Windows host. Use native Node.js, a scientific Python interpreter of the
same architecture, Playwright installed in a separate tools directory, and an
available native graphical session. For Windows ARM64, use the dedicated
scientific runtime described in [the packaging instructions](../scripts/PACKAGING.md).

A local console or an active Remote Desktop session can provide the graphical
session. Run the test and the installed application in that same interactive
Windows session. The picker verifies its actual Windows session state and the
owned foreground dialog before sending input. Keep the session connected and
available for the duration of the native tests.

Preserve the original installer or portable executable, raw frozen backend,
and the exact unpacked application tree from the build. Record the package
SHA-256, canonical reference application manifest digest and frozen backend
receipt SHA-256 from the build audit. Install the package or use its actual
portable extraction in a separate location. The runner compares that native
application with the original build and checks the interpreter and executable
architectures, backend receipt, installed files, source snapshot and measured
NuSTAR FPMA input (observation 30001023002, `nu30001023002A01_cl.evt.gz`,
SHA-256 `16bb367ef24254782b87a1995da1d217be49ad0726f29d54d411467f9948c80a`).
It accepts both `windows-installed` and
`windows-portable-extracted` modes.

For example, from a native Windows command prompt, supply the absolute paths
and the previously recorded digests for a new evidence directory:

```bat
"%QUAL_PYTHON%" -B scripts\qualification_native_platform.py ^
  --mode windows-installed --app "%QUAL_APP%" ^
  --reference-app "%QUAL_REFERENCE_APP%" --raw-backend "%QUAL_RAW_BACKEND%" ^
  --package "%QUAL_PACKAGE%" --package-sha256 "%QUAL_PACKAGE_SHA256%" ^
  --reference-manifest-sha256 "%QUAL_REFERENCE_MANIFEST_SHA256%" ^
  --backend-receipt-sha256 "%QUAL_BACKEND_RECEIPT_SHA256%" ^
  --python "%QUAL_PYTHON%" --node "%QUAL_NODE%" ^
  --tools-dir "%QUAL_TOOLS%" --output "%QUAL_OUTPUT%" ^
  --pulsar-fixture-source "%QUAL_NUSTAR_FPMA%"
```

The nine gates exercise the genuine Core, Modeling, Posterior, Assessment,
Simulator and Pulsar workflows and independent fresh-profile reopens of
Assessment, Simulator and Pulsar. The verification includes the captured
scientific arrays and exports, actual native application and launcher exit
receipts, and descendant process cleanup. Use `--only-gate` to run a single
gate or verify its existing successful attempt. `--collect-only` verifies all
existing gate receipts on the same bound source and package. A fresh-profile
gate requires its successful main workflow. Keep the original result and
process receipts when investigating a failure.

The platform qualification also requires separate actual installer and
portable startup, uninstallation and native state-restoration checks, and
supplemental measured NICER cross-spectrum and large-file, Vela FAD, and GTI
inspection and persistence workflows. The Windows-specific E2E drivers in this
directory provide those measured workflow checks. Preserve their original
observations and independent readers' receipts alongside the formal native
summary. Release authorization and public signing remain separate.
