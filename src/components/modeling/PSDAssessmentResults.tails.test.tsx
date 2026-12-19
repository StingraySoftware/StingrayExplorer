import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter } from 'react-router';
import { expect, it } from 'vitest';
import type { PSDAssessmentView } from '@/api/assessmentApi';
import captures from '@/test/rxteAssessmentTails.json';
import PSDAssessmentResults from './PSDAssessmentResults';

// Real numerical projections from the capture_assessment_tail_views script.
// Every trial is computed with measured RXTE M82 or Cyg X-2 powers; the
// historical view is validated by the real project-reopen code.
type Capture = typeof captures.bounded_preview | typeof captures.cyg | typeof captures.failed_refits | typeof captures.historical.result;

function verifiedView(capture: Capture): PSDAssessmentView {
  const interval = (bounds: number[]): [number, number] => {
    expect(bounds).toHaveLength(2);
    return [bounds[0], bounds[1]];
  };
  return {
    ...capture,
    tail: {
      lrt: { ...capture.tail.lrt, interval: interval(capture.tail.lrt.interval) },
      highest_outlier: { ...capture.tail.highest_outlier, interval: interval(capture.tail.highest_outlier.interval) },
    },
  } as PSDAssessmentView;
}

const bounded = verifiedView(captures.bounded_preview);
const cyg = verifiedView(captures.cyg);
const incomplete = verifiedView(captures.failed_refits);
const historical = verifiedView(captures.historical.result);

function show(result: PSDAssessmentView, stale = false) {
  const inputs = result.settings.requested;
  return render(<MemoryRouter><PSDAssessmentResults result={result} inputs={inputs} currentInputs={inputs}
    identity={{ resultId: result.result_id, backendSessionId: result.backend_session_id,
      backendGeneration: 1, completedAt: result.created_at }}
    warnings={result.warnings} status={stale ? 'stale' : 'current'} latestRequestCancelled={false} /></MemoryRouter>);
}

type Graph = HTMLElement & {
  data: Array<{ name: string; x?: number[]; y?: number[] }>;
  layout: { xaxis: { range: [number, number]; title?: { text: string } }; shapes: Array<{ x0: number; x1: number }> };
};

function plot(name: string) {
  return screen.getByRole('img', { name }).querySelector<Graph>('.js-plotly-plot');
}

it('keeps the production-validated historical calibration qualified when its complete product is absent', async () => {
  expect(historical.display.full_calibration_verified).toBe(false);
  expect(historical.display.export_full_trials_available).toBe(false);
  show(historical, true);
  expect(await screen.findByRole('region', { name: 'PSD assessment result' })).toBeVisible();
  expect(screen.getByText(/Historical preview/)).toBeVisible();
  expect(screen.getByText(/Only a display snapshot/)).toBeVisible();
  expect(screen.getByText('Qualified assessment')).toBeVisible();
  expect(screen.queryByText('Complete conditional calibration')).not.toBeInTheDocument();
  expect(screen.getByRole('table', { name: 'Assessment tail estimates' })).toHaveTextContent('Unverified historical estimate');
});

it('plots measured models and a bounded 512-of-513 trial display without weakening the full tail counts', async () => {
  expect(bounded.display.original_trials).toBe(513);
  expect(bounded.trials.index).toHaveLength(512);
  show(bounded);
  expect(screen.getByText(/512 of 513 trials/)).toBeVisible();
  const table = screen.getByRole('table', { name: 'Assessment tail estimates' });
  expect(table).toHaveTextContent(`${bounded.tail.lrt.exceedances} / 513`);
  expect(table).toHaveTextContent(`${bounded.tail.highest_outlier.exceedances} / 513`);
  await waitFor(() => {
    const models = plot('Compared PSD models');
    expect(models?.data).toEqual(expect.arrayContaining([
      expect.objectContaining({ name: 'Observed powers', x: bounded.freq, y: bounded.power }),
      expect.objectContaining({ name: 'Refitted null continuum', x: bounded.freq, y: bounded.observed.null_fit.model_power }),
      expect.objectContaining({ name: 'Refitted continuum plus Lorentzian', x: bounded.freq, y: bounded.observed.alternative_fit.model_power }),
    ]));
    expect(plot('Likelihood-ratio calibration')?.data[0].x).toEqual(bounded.trials.lrt.filter((_, i) => bounded.trials.success[i]));
    expect(plot('Highest-outlier calibration')?.data[0].x).toEqual(bounded.trials.highest_outlier.filter((_, i) => bounded.trials.success[i]));
  }, { timeout: 15_000 });
  expect(screen.getByText(/conditional on the recorded empirical null posterior/)).toBeVisible();
  expect(screen.queryByText(/QPO detected|guaranteed convergence/i)).not.toBeInTheDocument();
}, 20_000);

it('shows actual Cyg X-2 observed statistics outside the simulated reference range and retains both plot markers', async () => {
  const nullModel = cyg.observed.null_fit.model_power;
  const candidateModel = cyg.observed.alternative_fit.model_power;
  const logRatio = cyg.power.reduce((sum, power, index) => sum +
    Math.log(nullModel[index] / candidateModel[index]) + power * (1 / nullModel[index] - 1 / candidateModel[index]), 0);
  expect(cyg.observed.lrt).toBeCloseTo(2 * cyg.m * logRatio, 8);
  expect(cyg.observed.highest_outlier).toBeCloseTo(Math.max(...cyg.power.map((power, i) => 2 * cyg.m * power / nullModel[i])), 8);
  expect(cyg.observed.lrt).toBeGreaterThan(Math.max(...cyg.trials.lrt.filter((_, i) => cyg.trials.success[i])));
  expect(cyg.observed.highest_outlier).toBeGreaterThan(Math.max(...cyg.trials.highest_outlier.filter((_, i) => cyg.trials.success[i])));
  show(cyg);
  await waitFor(() => {
    for (const [label, observed] of [['Likelihood-ratio calibration', cyg.observed.lrt],
      ['Highest-outlier calibration', cyg.observed.highest_outlier]] as const) {
      const graph = plot(label);
      expect(graph?.layout.xaxis.range[0]).toBeLessThan(observed);
      expect(graph?.layout.xaxis.range[1]).toBeGreaterThan(observed);
      expect(graph?.layout.shapes[0]).toMatchObject({ x0: observed, x1: observed });
    }
  }, { timeout: 15_000 });
}, 20_000);

it('shows a real finite Monte Carlo upper bound for the Cyg X-2 zero-exceedance experiment', () => {
  expect(cyg.tail.lrt.exceedances).toBe(0);
  expect(cyg.tail.lrt.interval[1]).toBeGreaterThan(0);
  expect(cyg.tail.lrt.interval[1]).toBeCloseTo(1 - 0.025 ** (1 / cyg.tail.lrt.total_trials), 12);
  show(cyg);
  const table = screen.getByRole('table', { name: 'Assessment tail estimates' });
  expect(table).toHaveTextContent(cyg.tail.lrt.interval[1].toPrecision(6));
  expect(screen.getByText(/Zero exceedances does not mean zero probability/)).toHaveTextContent('finite upper bound');
  expect(screen.queryByText(/infinite significance|QPO detected/i)).not.toBeInTheDocument();
});

it('withholds the point estimate and displays actual failed M82 refits with their recorded reasons', async () => {
  expect(incomplete.status).toBe('incomplete');
  expect(incomplete.tail.lrt.failed_trials).toBeGreaterThan(0);
  expect(incomplete.tail.lrt.estimate).toBeNull();
  expect(incomplete.tail.highest_outlier.estimate).toBeNull();
  for (const key of ['lrt', 'highest_outlier'] as const) {
    const tail = incomplete.tail[key];
    expect(tail.exceedances).toBe(incomplete.trials[key].filter((value, i) =>
      incomplete.trials.success[i] && value >= incomplete.observed[key]).length);
    expect(tail.total_trials).toBe(incomplete.trials.success.length);
  }
  show(incomplete);
  const table = screen.getByRole('table', { name: 'Assessment tail estimates' });
  expect(within(table).getAllByText('Withheld: failed trial fits')).toHaveLength(2);
  expect(screen.getByText(/One or more trial fits failed/)).toHaveTextContent('Point tail estimates are withheld');
  const failures = incomplete.failures!;
  await userEvent.click(screen.getByRole('button', { name: `Recorded failed-trial preview (${failures.length} of ${incomplete.tail.lrt.failed_trials})` }));
  const actual = await screen.findByRole('table', { name: 'Failed assessment trials' });
  for (const failure of failures) {
    const row = within(actual).getByRole('row', { name: `${failure.index} ${failure.stage} ${failure.message}` });
    expect(row).toBeVisible();
  }
  expect(screen.queryByText(/QPO detected/i)).not.toBeInTheDocument();
});
