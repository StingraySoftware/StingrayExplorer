/** Measured source and frozen-backend qualification for the packaged workflows. */
import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import { existsSync } from 'node:fs';
import { mkdir, mkdtemp, realpath, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { parseArgs } from 'node:util';

const workflows = {
  packaged: {
    renderer: ['lightcurve', 'power', 'dynamical-power', 'stored-result-requests', 'project-commands', 'workspace-action-gate', 'job-stream'],
    backend: ['test_workspace_workflow', 'test_rxte_dynamical_view', 'test_streamed_spectrum', 'test_power_spectrum_toolkit', 'test_spectrum_export'],
    frozenChecker: 'scripts/check_packaged_backend.py',
    nativeSource: 'e2e/workspace-linux-native.mjs',
    nativeSourceVerifier: 'python-backend/tests/check_native_workspace_linux.py',
    portableSmoke: 'e2e/packaged-portability-smoke.mjs',
    pending: [
      'Actual native macOS packaged production startup, Preferences/sidebar commands and measured file chooser import with production assets, empty executable search path and isolated profile/cwd.',
      'Packaged native dynamical analysis with more than 512 frequency bins, actual bounded heatmap projection, original full scientific grid and timing/memory capture.',
      'Native frozen worker cancellation and owned-child exit; measured PI selection, instrument bin-adjustment warning, exact light curve counts and original averaged PSD.',
      'Native late diagnostic rejection on replacement spectrum, white-noise/RMS/significance outputs and exact parent-bound navigation continuity.',
      'Native Save/Save As immutability, clean saved restart/reopen without a prompt, reload/restart/save-picker cancellation and protected save/restart, exact IDs, diagnostics and draft.',
      'Native reopened full dynamical and averaged-spectrum ECSV exports with independent every-cell/axis/identity readback, protected quit with root exit zero and zero owned children.',
    ],
  },
  modeling: {
    renderer: ['psd-fit-controls', 'psd-modeling-races', 'psd-builder-prior'],
    backend: ['test_modeling_workflow', 'test_psd_components', 'test_psd_fit_scientific', 'test_psd_fit_persistence_export', 'test_rxte_psd_frequency_grid'],
    pending: [
      'Packaged production renderer startup in an isolated profile/cwd with an empty executable search path, and actual native measured file chooser import.',
      'One packaged measured light curve → averaged Leahy PSD with retained bin adjustment warnings → constant and Lorentzian fit sequence, component/ratio plots and source identity.',
      'Actual native cancellation of a frozen fit, navigation continuity and distinct unsubmitted fit controls.',
      'Actual native Save and Save As, original archive hash unchanged, clean restart and native reopen, exact result fields and draft without refitting.',
      'Native ECSV, JSON and FITS selection after reopen, independent numeric readback of all columns, identities, models and Gamma likelihood, protected quit and zero owned children.',
    ],
  },
  posterior: {
    renderer: ['psd-mcmc-controls', 'psd-modeling-races', 'psd-builder-prior', 'grouped-posterior'],
    backend: ['test_posterior_workflow', 'test_posterior_auth_identity', 'test_posterior_persistence_export', 'test_psd_posterior_scientific', 'test_grouped_posterior'],
    nativeSource: 'e2e/grouped-posterior-native.mjs',
    nativeSourceVerifier: 'e2e/check_grouped_posterior_native.py',
    pending: [
      'Packaged production renderer startup in an isolated profile/cwd with an empty executable search path, and actual native measured file chooser import.',
      'One packaged measured light curve → averaged Leahy PSD with warnings → immutable constant fit → explicit log-uniform prior; short qualified chain and actual adequate 80,000-draw chain.',
      'Native trace, marginal and predictive plots, bounded display, pre-save full-chain JSON baseline and actual frozen sampler cancellation.',
      'Fit/posterior navigation continuity and distinct prior draft; native Save and Save As, immutable original archive, clean restart and native read-only reopen without refitting or resampling.',
      'Native ECSV, JSON and FITS exports after reopening with every sample, row ordering, units, prior, likelihood, predictive draws and complete metadata independently compared to baseline.',
      'Protected quit, normal root exit and complete owned-child cleanup. The actual source grouped posterior run has partial plot evidence; full native save and reopen are still required.',
    ],
  },
  assessment: {
    renderer: ['assessment-controls', 'assessment-races'],
    backend: ['test_assessment_workflow', 'test_assessment_auth_identity', 'test_assessment_persistence_export', 'test_psd_assessment_scientific'],
    pending: [
      'Packaged production renderer startup in an isolated profile/cwd with empty executable search path, actual native measured file chooser import and averaged Leahy PSD with warnings.',
      'One packaged measured continuum and Lorentzian fit sequence on identical bins, adequate null posterior, actual native Model Comparison menu and 640-trial assessment beyond the 512-row display projection.',
      'Native compared-model and both calibration-distribution plots, full pre-save assessment and null-posterior JSON baselines, actual frozen worker cancellation and draft/navigation continuity.',
      'Native Save and Save As, original archive unchanged, clean restart and exact native reopen with no fit, sample or assessment submissions.',
      'Native ECSV, JSON and FITS exports with every trial row, physical/identity metadata, fitted parameters, recorded draw indexes, RNG replay, Gamma density and conditional-tail intervals independently checked.',
      'Protected quit, public final lifecycle and root-exit receipts, no renderer errors or owned children; separate fresh profile exact read-only assessment and draft restoration.',
    ],
  },
};

const freshPending = [
  'Actual packaged fresh-profile native Open Project, exact saved assessment view, expected independent unsent draft and unchanged source archive hash.',
  'Read-only model comparison and both reference-distribution plots, with only the project-open API POST and no fit, sample or assessment jobs.',
  'Actual unsaved-draft discard guard, public final lifecycle/zero-window and root-exit receipts, no process termination signal or owned children.',
];

/** Execute real checks independently of the still outstanding packaged native gate. */
export async function runPackagedQualification(family) {
  const workflow = workflows[family];
  const assessmentOptions = family === 'assessment' ? {
    'reopen-project': { type: 'string' }, 'expected-summary': { type: 'string' },
    'expected-draft': { type: 'string' }, 'exercise-unsaved-quit': { type: 'boolean' },
  } : {};
  const { values } = parseArgs({ options: {
    app: { type: 'string' }, root: { type: 'string' }, python: { type: 'string' },
    'tools-dir': { type: 'string' }, output: { type: 'string' },
    'disconnect-inspector-on-quit': { type: 'boolean' },
    ...assessmentOptions,
    source: { type: 'boolean' }, plan: { type: 'boolean' },
  } });
  assert.ok(!(values.source && values.app), 'Choose either --source or a packaged --app');
  const root = values.root ? resolve(values.root) : resolve(dirname(fileURLToPath(import.meta.url)), '..');
  const fresh = Boolean(values['reopen-project']);
  if (fresh) {
    assert.ok(values['expected-summary'] && values['expected-draft'], 'Fresh reopen requires the expected summary and draft');
    assert.ok(!values.source, 'Fresh native reopen and source qualification are separate checks');
  } else {
    assert.ok(!values['expected-summary'] && !values['expected-draft'], 'Expected summary/draft require --reopen-project');
    assert.ok(!values['exercise-unsaved-quit'], '--exercise-unsaved-quit requires --reopen-project');
  }
  const renderer = workflow.renderer.map(name => `e2e/${name}.mission.test.tsx`);
  const backend = workflow.backend.map(name => `python-backend/tests/${name}.py`);
  const frozen = workflow.frozenChecker ?? `scripts/check_packaged_${family}.py`;
  const report = {
    schema: `stingray-explorer.${family}-qualification.v1`,
    status: 'incomplete',
    fullNativeQualification: false,
    family,
    requested: fresh ? 'fresh native reopen' : values.source ? 'measured source checks' : 'packaged frozen backend',
    app: values.app ? resolve(values.app) : null,
    sourceReference: `e2e/${family}-workflow.legacy-reference.txt`,
    measuredRenderer: renderer,
    measuredBackend: backend,
    frozenChecker: frozen,
    nativeSource: workflow.nativeSource ?? null,
    nativeSourceVerifier: workflow.nativeSourceVerifier ?? null,
    portableSmoke: workflow.portableSmoke ?? null,
    pendingNative: fresh ? freshPending : workflow.pending,
    requestedNativeOptions: {
      toolsDir: values['tools-dir'] ? resolve(values['tools-dir']) : null,
      disconnectInspectorOnQuit: Boolean(values['disconnect-inspector-on-quit']),
      ...(fresh ? {
        project: resolve(values['reopen-project']), summary: resolve(values['expected-summary']),
        draft: resolve(values['expected-draft']), exerciseUnsavedQuit: Boolean(values['exercise-unsaved-quit']),
      } : {}),
    },
    executions: [],
  };
  for (const path of [report.sourceReference, ...renderer, ...backend, frozen,
    ...[report.nativeSource, report.nativeSourceVerifier, report.portableSmoke].filter(Boolean)]) {
    assert.ok(existsSync(join(root, path)), `Missing real qualification input ${path}`);
  }
  if (values.plan) {
    console.log(JSON.stringify(report, null, 2));
    return;
  }
  assert.ok(values.source || values.app, 'Pass --app for packaged qualification, --source for current source checks, or --plan');
  const output = values.output ? resolve(values.output) : await mkdtemp(join(tmpdir(), `stingray-${family}-qualification-`));
  if (values.output) await mkdir(output);
  const destination = join(output, 'result.json');
  const snapshot = () => writeFile(destination, JSON.stringify(report, null, 2) + '\n');
  const run = async (label, executable, args) => {
    const result = spawnSync(executable, args, { cwd: root, stdio: 'inherit' });
    report.executions.push({ label, status: result.status, signal: result.signal, error: result.error?.message });
    await snapshot();
  };
  const python = values.python ? resolve(values.python) : join(root, '.pixi/envs/dev', process.platform === 'win32' ? 'python.exe' : 'bin/python');
  await snapshot();
  try {
    if (fresh) {
      for (const key of ['project', 'summary', 'draft']) {
        assert.ok(existsSync(report.requestedNativeOptions[key]), `Missing expected ${key} for fresh reopen`);
      }
      // Nothing may be submitted against a supplied archive until the actual
      // packaged native opener and renderer restoration are exercised.
    } else if (values.source) {
      // The committed test config inherits envDir:false. Run in the project's
      // active development environment, so live renderer subprocesses use the
      // same locked Python dependencies as the scientific regression checks.
      await run('measured live renderer and services', process.execPath, [join(root, 'node_modules/vitest/vitest.mjs'), 'run',
        '--config', 'e2e/mission.vitest.config.ts', '--no-cache', ...renderer]);
      await run('measured independent scientific and archive checks', python, ['-B', '-m', 'pytest', '-p', 'no:cacheprovider',
        '--basetemp', join(output, 'pytest-tmp'), '-q', ...backend]);
    } else {
      const app = await realpath(report.app);
      const executable = join(app, 'Contents/Resources/python-backend/stingray-backend');
      assert.ok(existsSync(executable), 'The specified macOS app has no bundled backend executable');
      const checkerOutput = join(output, 'frozen');
      report.frozenReport = join(checkerOutput, 'result.json');
      await run('real packaged frozen backend and independent M82 readback', python,
        ['-B', join(root, frozen), '--executable', executable, '--output', checkerOutput]);
    }
  } catch (error) {
    report.status = 'failed';
    report.error = error.message;
    await snapshot();
    console.error(`${family} qualification failed: ${error.message}. Report: ${destination}`);
    process.exitCode = 1;
    return;
  }
  const failed = report.executions.some(item => item.status !== 0 || item.signal || item.error);
  report.status = failed ? 'failed' : 'incomplete';
  await snapshot();
  console.log(`${family} qualification ${report.status}. Report: ${destination}`);
  // A real source or packaged-backend pass is still insufficient for the
  // historical native gate. Preserve its separate schema and nonzero exit.
  process.exitCode = failed ? 1 : 2;
}
