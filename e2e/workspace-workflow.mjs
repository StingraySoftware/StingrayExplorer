/** Workspace qualification using real measurements and real application paths. */
import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import { mkdir, mkdtemp, writeFile } from 'node:fs/promises';
import { existsSync } from 'node:fs';
import { dirname, join, resolve } from 'node:path';
import { tmpdir } from 'node:os';
import { fileURLToPath } from 'node:url';
import { parseArgs } from 'node:util';

// Keep the original acceptance option names. Each entry identifies real mission
// regression suites and the native assertions that still lack an exact current
// end-to-end equivalent. The retired, non-executable reference preserves the
// full original assertions for comparison during migration.
const coverage = {
  default: {
    renderer: ['lightcurve', 'single-power', 'power', 'project-commands', 'workspace-action-gate'],
    backend: ['test_workspace_workflow', 'test_power_spectrum_toolkit'],
    pending: 'Native light curve and RMS/significance diagnostic sequence, restart and export, Preferences/sidebar commands and every diagnostic restored alongside unsent edits. The Linux native subset exercises A/B power-spectrum projects separately.',
  },
  navigation: { renderer: ['analysis-navigation', 'backend-lifecycle', 'job-stream'], pending: 'Native keyboard, console, Preferences, and 100-job history navigation sequence.' },
  'backend-recovery': { renderer: ['backend-epoch', 'backend-lifecycle', 'backend-status'], pending: 'Native app backend recovery through the original diagnostic/result workflow.' },
  'worker-recovery': { renderer: ['job-stream', 'analysis-runner'], pending: 'Native workspace worker recovery and historical result reopening sequence.' },
  'macos-project-open': { renderer: ['project-commands', 'workspace-action-gate'], pending: 'Actual macOS Open Documents and Open Recent, guarded cancellation before issuing a new file grant.' },
  'renderer-recovery': { renderer: ['analysis-navigation', 'backend-epoch', 'workspace-backend-state'], nativeEvidence: 'Actual Linux packaged measured simulation clean-checkpoint renderer crash and native View Reload, exact backend session, revision, generation and retained stored spectrum via e2e/stored-history-native.mjs --recovery-handoff.', pending: 'Run the separate native recovery driver for the candidate being qualified. Abrupt unsaved renderer-local edits and interruptions during project publication remain outside the clean saved-checkpoint evidence.' },
  'legacy-project': { renderer: ['project-commands'], backend: ['test_result_registry', 'test_project_compatibility'], pending: 'Native open/export/re-save of the pre-registry project with original source bytes preserved.' },
  ingestion: { renderer: ['ingestion', 'general-io'], backend: ['test_mission_batch', 'test_lightcurve_files', 'test_secure_data_boundary'], pending: 'Native multi-file and independent-clock import, real partial selection, reopen both stored warnings.' },
  'bundled-example': { renderer: ['energy-forms', 'single-power'], backend: ['test_rxte_mission_view', 'test_workspace_workflow'], pending: 'Current native bundled M82 example and original 395-power export after reopen.' },
  'remote-ingestion': { renderer: ['ingestion'], pending: 'Native archive cancellation/refusal and native destination picker operation.' },
  'deadtime-workers': { renderer: ['stored-result-requests', 'energy-forms'], backend: ['test_deadtime_admission', 'test_deadtime_mission_clock', 'test_deadtime_gti_edges'], pending: 'Native cancellation and both actual independent detector dead-time/FAD worker results.' },
  bispectrum: { renderer: ['energy-forms'], backend: ['test_rxte_bispectrum_grid', 'test_rxte_bispectrum_view'], pending: 'Native manual source selection and scientific bispectrum plot.' },
  'event-workers': { renderer: ['energy-forms', 'stored-result-requests'], backend: ['test_rxte_correlation_history', 'test_rxte_energy_admission'], pending: 'Native event-derived worker/cancellation sequence.' },
  'correlation-workers': { renderer: ['energy-forms', 'stored-result-requests'], backend: ['test_rxte_correlation_history', 'test_rxte_correlation_exports'], pending: 'Native direct-vs-worker correlation and result continuity.' },
  'colour-handoffs': { renderer: ['energy-forms', 'nicer-positive-colors'], backend: ['test_rxte_colour_clock'], pending: 'Native colour destination handoffs and reopen independent segment draft.' },
  'curve-segments': { renderer: ['lightcurve'], backend: ['test_curve_segments'], pending: 'Native segment-worker controls and restored length/quantity/export draft.' },
  'response-lookup': { renderer: ['general-io', 'mission-io'], backend: ['test_mission_response'], pending: 'Native response selection, effective calibration mapping and recorded response on reopen.' },
  'weighted-events': { renderer: ['lightcurve', 'ingestion'], backend: ['test_weighted_events'], pending: 'Native measured weight-column selection/invalid column refusal; stored weighted curve and independent unweighted draft.' },
  'curve-corrections': { renderer: ['lightcurve', 'general-io'], backend: ['test_curve_corrections'], pending: 'Native exposure/background/baseline controls and corrected result reopened separately from iteration draft.' },
  'observation-average': { renderer: ['power', 'single-power'], backend: ['test_observation_average'], pending: 'Native ordered observation pool and retained complete segments, tails and selections after reopen.' },
  'curve-transforms': { renderer: ['lightcurve'], backend: ['test_curve_transforms'], pending: 'Native light curve transform and split output identity/draft reopening.' },
  'event-splits': { renderer: ['event-source-controls', 'ingestion'], backend: ['test_event_splits'], pending: 'Native four exposure-aware partitions and reverse-order join; retained output prefix draft.' },
  'gti-table': { renderer: ['gti', 'general-io'], backend: ['test_gti_tables'], pending: 'Native threshold GTI table grant/export/reimport and separate restored threshold draft.' },
  'gti-mask': { renderer: ['gti'], backend: ['test_gti_service'], pending: 'Native GTI mask result and separate saved observation; real renderer/service already cover stale identity and duplicate refusal.' },
  'selection-removal': { renderer: ['event-source-controls', 'lightcurve', 'energy-forms'], backend: ['test_derived_events'], pending: 'Native stale event removal and independent curve-view/delete identity sequence.' },
  qdp: { renderer: ['general-io'], backend: ['test_qdp'], pending: 'Native QDP export selecting eligible restored spectra with fresh destinations.' },
  xspec: { renderer: ['general-io'], backend: ['test_xspec_export'], pending: 'Native XSPEC bundle selection and exact reopened spectrum export.' },
  presto: { renderer: ['general-io'], backend: ['test_presto_export'], pending: 'Native PRESTO source identity after reopen and dest invalidation following draft edits.' },
  'ecsv-events': { renderer: ['ingestion', 'general-io'], backend: ['test_ecsv_events'], pending: 'Native ECSV observation re-import after workspace reopen with complete history and fresh ID.' },
  'verified-table': { renderer: ['general-io'], backend: ['test_workspace_workflow'], pending: 'Native verified-table receipt/digest handoff and read-only re-export after actual project reopen.' },
  'gti-periodogram': { renderer: ['single-power', 'gti'], backend: ['test_gti_periodogram'], pending: 'Native joined-gap window-corrected periodogram, threshold guard and separate saved draft.' },
  'curve-identity': { renderer: ['single-power', 'lightcurve'], backend: ['test_lightcurve_identity', 'test_spectrum_identity'], pending: 'Native manual light curve selection and 1D spectrum using its exact actual bin width/identity.' },
  'spectrum-workers': { renderer: ['single-power', 'power', 'dynamical-power', 'job-stream'], backend: ['test_streamed_spectrum', 'test_spectrum_service'], pending: 'Native cancellation and all four 1D spectrum worker graphs/IDs; streamed and dynamical equality.' },
  'stored-results': { renderer: ['stored-result-requests', 'general-io', 'project-commands', 'nustar-pulsar'], backend: ['test_result_registry', 'test_pulsar_independent_persistence', 'test_posterior_workflow', 'test_assessment_workflow'], nativeEvidence: 'Actual Linux packaged eight measured stored-product pairs through e2e/stored-history-native.mjs and --supplemental-pairs, plus --recovery-handoff for the stored measured-rate simulator curve to averaged PSD. Native additive merge, earlier/later IDs, drafts, ECSV and independent archive equality verified.', pending: 'Run the separate native stored-history driver with the real input archive descriptors and bound target package. This source orchestration does not invoke that driver or qualify its native gates on other platforms.' },
  'spectrum-handoffs': { renderer: ['single-power', 'power', 'dynamical-power'], backend: ['test_spectrum_identity_routes'], pending: 'Native one spectrum → averaged → dynamical handoffs, including rejected filtered peak and edited source drafts.' },
  'candidate-handoffs': { renderer: ['nustar-pulsar', 'nustar-pulsar-authority', 'psd-fit-controls'], pending: 'Native candidate handoff from exact spectrum/plot selection to modeling and pulsar pages.' },
  'spin-derivatives': { renderer: ['nustar-pulsar-authority'], backend: ['test_spin_derivatives'], pending: 'Native spin-derivative candidate editing, handoff and restored exact inputs.' },
  'search-calibration': { renderer: ['nustar-pulsar', 'statistics'], backend: ['test_search_calibration'], pending: 'Native calibrated search and plotted complete conditional null distribution.' },
  'refine-peak': { renderer: ['nustar-pulsar'], backend: ['test_pulsar_refinement'], pending: 'Native calibrated candidate refinement workflow.' },
  'h-test': { renderer: ['nustar-pulsar', 'statistics'], backend: ['test_search_calibration', 'test_nustar_pulsar_workflow'], pending: 'Native H-test and conditional search-calibration distribution.' },
  'phase-dispersion': { renderer: ['statistics'], backend: ['test_pulsar_service', 'test_mission_statistics_workbench'], pending: 'Native PDM control, stored curve and exact frequency grid/identity.' },
  'spin-ephemeris': { renderer: ['nustar-pulsar-authority'], backend: ['test_spin_ephemeris'], pending: 'Native clock-bound ephemeris fold/phaseogram handoffs and saved exact inputs.' },
  'curve-likelihood': { renderer: ['lightcurve', 'psd-fit-controls'], backend: ['test_curve_likelihood'], pending: 'Native Poisson and Gaussian curve-fit controls preserving both measurement identities.' },
  'psd-groups': { renderer: ['grouped-posterior'], backend: ['test_grouped_posterior'], pending: 'Native grouped fit, original/grouped identities, saved posterior and verified export/reopen.' },
  'psd-priors': { renderer: ['psd-builder-prior', 'psd-mcmc-controls', 'psd-modeling-races'], backend: ['test_psd_posterior_scientific'], pending: 'Native Cauchy posterior save/reopen with separate prior and unsent edits.' },
  'psd-components': { renderer: ['psd-builder-prior', 'psd-fit-controls', 'psd-modeling-races'], backend: ['test_rxte_psd_frequency_grid'], pending: 'Native component builder, comparison and preserved inactive drafts after project reopen.' },
  spacecraft: { renderer: ['general-io'], backend: ['test_pulsar_delays', 'test_io_utility_service'], pending: 'Native granted spacecraft positions and explicit cadence check on measured mission orbit.' },
  'timing-corrections': { renderer: ['general-io', 'nustar-pulsar-authority'], backend: ['test_pulsar_delays'], pending: 'Native corrected photons/GTIs, distinct clocks and immutable source IDs.' },
  'pulsar-scan': { renderer: ['nustar-pulsar-authority'], backend: ['test_pulsar_scan'], pending: 'Native transient/acceleration scan window edges and captured drift candidate.' },
  'pulsed-fraction': { renderer: ['nustar-pulsar', 'statistics'], backend: ['test_pulsar_products'], pending: 'Native band fractions, exact exposure and simultaneous conditional confidence limits.' },
  'arrival-times': { renderer: ['nustar-pulsar'], backend: ['test_pulsar_arrivals'], pending: 'Native pulse arrival chart and missing-exposure distinction.' },
  dashboard: { backend: ['test_dashboard'], pending: 'Native six-panel/two-observation dashboard, per-panel zoom/uncertainty, report and Python replay after reopen.' },
  'lomb-scargle': { renderer: ['lightcurve'], backend: ['test_lomb_scargle'], pending: 'Native Lomb–Scargle handoff/worker and saved result/grid draft after project reopen.' },
  'dynamical-diagnostics': { renderer: ['dynamical-power'], backend: ['test_dynamical_diagnostics', 'test_rxte_dynamical_view'], pending: 'Native all four dynamical diagnostics, exact full spectrum ID and saved band draft.' },
  'curve-pair': { renderer: ['stored-curve-cross'], backend: ['test_curve_pairs'], pending: 'Native stored curve-pair cross spectra, lag/coherence, map and independent draft on restore.' },
  'cross-delay': { renderer: ['cross-delay'], backend: ['test_cross_delay'], pending: 'Native two-spectrum complex delay fits and edited delay limit after reopen.' },
  'cross-products': { renderer: ['cross-spectrum'], backend: ['test_cross_products', 'test_rxte_cross_product_views'], pending: 'Native cross normalization/probability outputs and distinct independence draft on reopen.' },
  'cross-handoffs': { renderer: ['cross-spectrum', 'stored-curve-cross'], backend: ['test_mission_cross_reference'], pending: 'Native single/averaged cross-spectrum handoffs retaining both bands, clock, source, phase and grid.' },
  'plot-downloads': { backend: ['test_spectrum_export'], pending: 'Native actual PNG and SVG figure downloads with displayed axes and selected spectrum.' },
};

const flags = Object.keys(coverage).filter(name => name !== 'default');
const { values } = parseArgs({ options: {
  ...Object.fromEntries(flags.map(name => [name, { type: 'boolean' }])),
  root: { type: 'string' }, 'tools-dir': { type: 'string' }, output: { type: 'string' },
  python: { type: 'string' }, plan: { type: 'boolean' }, 'without-native': { type: 'boolean' },
  'private-xvfb': { type: 'boolean' },
} });
assert.ok(!(values['private-xvfb'] && values['without-native']), 'Choose either private Xvfb or no native run');
assert.ok(!values['private-xvfb'] || process.platform === 'linux', '--private-xvfb is only for Linux');
const root = values.root ? resolve(values.root) : resolve(dirname(fileURLToPath(import.meta.url)), '..');
const selected = ['default', ...flags.filter(name => values[name])];
const unique = items => [...new Set(items)];
const renderer = unique(selected.flatMap(name => coverage[name].renderer ?? []))
  .map(name => `e2e/${name}.mission.test.tsx`);
const backend = unique(selected.flatMap(name => coverage[name].backend ?? []))
  .map(name => `python-backend/tests/${name}.py`);
const live = values['remote-ingestion'] ? ['e2e/heasarc-live.test.tsx', 'e2e/heasarc-download-live.test.ts'] : [];
const native = process.platform === 'linux' ? 'e2e/workspace-linux-native.mjs'
  : process.platform === 'darwin' ? 'e2e/nicer-native.mjs' : null;
const nativeVerifier = process.platform === 'linux' ? 'tests.check_native_workspace_linux'
  : process.platform === 'darwin' ? 'tests.check_nicer_native' : null;
const runNative = !values['without-native'] && (process.platform !== 'linux' || values['private-xvfb']) && native;
const report = {
  schema: 1,
  selected,
  renderer,
  backend,
  live,
  native: runNative || null,
  nativeVerifier: runNative ? nativeVerifier : null,
  nativeScope: process.platform === 'linux' ? 'Linux actual measured M82 project A/B source workspace; explicitly opt in with --private-xvfb in a private Xvfb and D-Bus session, plus --tools-dir'
    : process.platform === 'darwin' ? 'macOS actual measured NICER mission-I/O/project workflow; actual OS chooser required'
      : 'No current native Windows workspace picker qualification script',
  pending: Object.fromEntries(selected.map(name => [name, coverage[name].pending])),
  separateNativeEvidence: Object.fromEntries(selected.filter(name => coverage[name].nativeEvidence).map(name => [name, coverage[name].nativeEvidence])),
  sourceReference: 'e2e/workspace-workflow.legacy-reference.txt',
  qualification: 'incomplete',
  executions: [],
};
for (const path of [...renderer, ...backend, ...live, ...(report.native ? [report.native] : [])]) {
  assert.ok(existsSync(join(root, path)), `Missing real qualification input ${path}`);
}
if (values.plan) {
  console.log(JSON.stringify(report, null, 2));
} else {
  assert.ok(!report.native || process.platform !== 'linux' || values['tools-dir'], 'Linux native qualification requires --tools-dir');
  const output = values.output ? resolve(values.output) : await mkdtemp(join(tmpdir(), 'stingray-workspace-qualification-'));
  if (values.output) await mkdir(output);
  const destination = join(output, 'qualification.json');
  const snapshot = () => writeFile(destination, JSON.stringify(report, null, 2) + '\n');
  const run = async (label, executable, args, extra = {}) => {
    const result = spawnSync(executable, args, { cwd: root, stdio: 'inherit', ...extra });
    report.executions.push({ label, status: result.status, signal: result.signal, error: result.error?.message });
    await snapshot();
    return result.status === 0 && !result.signal && !result.error;
  };
  await snapshot();
  // Both committed Vite test configs inherit envDir:false from vitest.config.ts.
  // Renderer subprocesses use the active project Python, as in other mission runs.
  const vitest = (config, paths) => [join(root, 'node_modules/vitest/vitest.mjs'), 'run', '--config', config, '--no-cache', ...paths];
  if (renderer.length) await run('real renderer and service tests', process.execPath, vitest('e2e/mission.vitest.config.ts', renderer));
  if (live.length) await run('live archive tests', process.execPath, vitest('e2e/heasarc-live.vitest.config.ts', live));
  const python = values.python ?? join(root, '.pixi/envs/dev', process.platform === 'win32' ? 'python.exe' : 'bin/python');
  if (backend.length) await run('measured scientific and publication tests', python, ['-B', '-m', 'pytest', '-p', 'no:cacheprovider', '--basetemp', join(output, 'pytest-tmp'), '-q', ...backend]);
  if (report.native) {
    const nativeOutput = join(output, 'native');
    const completed = await run('actual native workspace subset', process.execPath, [join(root, report.native), '--root', root,
      '--output', nativeOutput, ...(values['tools-dir'] ? ['--tools-dir', resolve(values['tools-dir'])] : []),
      ...(process.platform === 'darwin' ? ['--python', python] : [])]);
    if (completed) {
      const evidence = join(nativeOutput, process.platform === 'linux' ? 'evidence.json' : 'nicer-native.srproj');
      await run('independent scientific readback of native archive', python, ['-B', '-m', report.nativeVerifier, evidence], { cwd: join(root, 'python-backend') });
    }
  }
  const failed = report.executions.some(item => item.status !== 0 || item.signal || item.error);
  report.qualification = failed ? 'failed' : 'incomplete';
  await snapshot();
  console.log(`Workspace qualification ${report.qualification}. Report: ${destination}`);
  // Passing a lower layer or a native subset does not certify unresolved native
  // assertions. Only an exact replacement may remove its pending requirement.
  process.exitCode = failed ? 1 : 2;
}
