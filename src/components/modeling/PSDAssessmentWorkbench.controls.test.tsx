import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { publishBackendEpoch } from '@/api/backendEpoch';
import { PSD_ASSESSMENT_WORKSPACE_KEY } from '@/api/assessmentSession';
import { restoreWorkspaceSession, workspaceSession } from '@/api/workspaceSession';
import { BackendContext } from '@/context/BackendContext';
import PSDAssessmentWorkbench from './PSDAssessmentWorkbench';
import { alternativeFitA, assessmentCatalog, jsonResponse, nullFitA, nullPosteriorA, response } from './assessmentTestFixtures';

const clients: QueryClient[] = [];
let catalog: ReturnType<typeof assessmentCatalog>;
let submitted: Array<Record<string, unknown>>;

function renderWorkbench() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });
  clients.push(client);
  return render(<QueryClientProvider client={client}>
    <BackendContext.Provider value={{ generation: 1, phase: 'ready', port: 50001, isReady: true, error: null }}>
      <MemoryRouter><PSDAssessmentWorkbench /></MemoryRouter>
    </BackendContext.Provider>
  </QueryClientProvider>);
}

function change(label: string, value: string) {
  fireEvent.change(screen.getByLabelText(label), { target: { value } });
}

async function choose(label: string, name: string) {
  await userEvent.click(await screen.findByRole('combobox', { name: label }));
  await userEvent.click(await screen.findByRole('option', { name: new RegExp(`^${name}(?:\\s|$)`) }));
}

async function selectInputs() {
  await choose('Null continuum fit', nullFitA.name);
  await choose('Continuum plus Lorentzian fit', alternativeFitA.name);
  await choose('Null posterior', nullPosteriorA.name);
  await waitFor(() => expect(screen.getByRole('button', { name: /^Assess QPO candidate$/ })).toBeEnabled());
}

describe('PSD assessment explicit inputs and simulation controls', () => {
  beforeEach(() => {
    publishBackendEpoch(1, true);
    catalog = assessmentCatalog();
    submitted = [];
    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, options?: RequestInit) => {
      const path = new URL(String(input)).pathname;
      if (path === '/api/modeling/assessment/inputs') return jsonResponse(response(catalog));
      if (path === '/api/modeling/assess') {
        submitted.push(JSON.parse(String(options?.body)) as Record<string, unknown>);
        return jsonResponse({ success: false, data: null, message: 'Controlled assessment request received', error: null, warnings: [] });
      }
      throw new Error(`Unexpected request: ${path}`);
    }));
  });

  afterEach(() => {
    cleanup();
    for (const client of clients.splice(0)) client.clear();
    vi.unstubAllGlobals();
    publishBackendEpoch(null, true);
  });

  it('requires a deliberate selection of all three immutable scientific parents', async () => {
    renderWorkbench();
    const assess = await screen.findByRole('button', { name: /^Assess QPO candidate$/ });
    expect(assess).toBeDisabled();
    await choose('Null continuum fit', nullFitA.name);
    expect(assess).toBeDisabled();
    await choose('Continuum plus Lorentzian fit', alternativeFitA.name);
    expect(assess).toBeDisabled();
    await choose('Null posterior', nullPosteriorA.name);
    expect(assess).toBeEnabled();
    expect(submitted).toHaveLength(0);
    expect(screen.getAllByText(/Original PSD instrument advisory\./).length).toBeGreaterThan(0);
  });

  it('preserves eligibility explanations and refuses an unavailable full verified null chain', async () => {
    catalog.fits.push({ ...nullFitA, name: 'unavailable-continuum', result_id: '55555555-5555-4555-8555-555555555555', eligible: false, reason: 'The stored source spectrum is unavailable.' });
    catalog.posteriors = catalog.posteriors.map((posterior) => ({ ...posterior, eligible: false, reason: 'The full null chain is unavailable or its diagnostics are insufficient.' }));
    renderWorkbench();
    await choose('Null continuum fit', nullFitA.name);
    await userEvent.click(screen.getByRole('combobox', { name: 'Null continuum fit' }));
    expect(await screen.findByRole('option', { name: /unavailable-continuum.*The stored source spectrum is unavailable\./ })).toHaveAttribute('aria-disabled', 'true');
    await userEvent.keyboard('{Escape}');
    await choose('Continuum plus Lorentzian fit', alternativeFitA.name);
    await userEvent.click(screen.getByRole('combobox', { name: 'Null posterior' }));
    expect(await screen.findByRole('option', { name: new RegExp(`^${nullPosteriorA.name} .*full null chain`) })).toHaveAttribute('aria-disabled', 'true');
    await userEvent.keyboard('{Escape}');
    expect(screen.getByRole('button', { name: /^Assess QPO candidate$/ })).toBeDisabled();
    expect(submitted).toHaveLength(0);
  });

  it('submits the exact three parent IDs and requested protocol without modifying fitted bins', async () => {
    renderWorkbench();
    await selectInputs();
    change('Store assessment as', '  tested-candidate  ');
    change('Simulations', '64');
    change('Random seed', '139');
    change('Maximum iterations', '700');
    change('Deterministic starts', '4');
    await userEvent.click(screen.getByRole('button', { name: /^Assess QPO candidate$/ }));
    await waitFor(() => expect(submitted).toHaveLength(1));
    expect(submitted[0]).toEqual({
      null_fit_name: nullFitA.name, expected_null_fit_id: nullFitA.result_id,
      alternative_fit_name: alternativeFitA.name, expected_alternative_fit_id: alternativeFitA.result_id,
      posterior_name: nullPosteriorA.name, expected_posterior_id: nullPosteriorA.result_id,
      output_name: 'tested-candidate', simulations: 64, seed: 139, max_iterations: 700, starts: 4, background: true,
    });
    expect(submitted[0]).not.toHaveProperty('rebin');
    expect(submitted[0]).not.toHaveProperty('frequency_indices');
    await screen.findByText('Controlled assessment request received');
  });

  it('refuses nonfinite, fractional and out-of-range simulation protocol fields', async () => {
    renderWorkbench();
    await selectInputs();
    const assess = screen.getByRole('button', { name: /^Assess QPO candidate$/ });
    const invalid = [
      ['Simulations', ''], ['Simulations', '31'], ['Simulations', '2049'], ['Simulations', '64.5'], ['Simulations', 'Infinity'],
      ['Random seed', '-1'], ['Random seed', '4294967296'], ['Random seed', '1.5'], ['Random seed', 'NaN'],
      ['Maximum iterations', '19'], ['Maximum iterations', '3001'], ['Maximum iterations', '20.1'],
      ['Deterministic starts', '0'], ['Deterministic starts', '6'], ['Deterministic starts', '2.5'],
      ['Store assessment as', '   '], ['Store assessment as', '../candidate'], ['Store assessment as', 'x'.repeat(65)],
    ];
    for (const [label, value] of invalid) {
      change('Simulations', '32'); change('Random seed', '42'); change('Maximum iterations', '100');
      change('Deterministic starts', '2'); change('Store assessment as', 'valid-assessment');
      expect(assess).toBeEnabled();
      change(label, value);
      expect(assess).toBeDisabled();
      fireEvent.click(assess);
      expect(submitted).toHaveLength(0);
    }
  });

  it('requires more than one start for a searched centroid while allowing a fixed local template', async () => {
    const fixedTemplate = {
      ...alternativeFitA, name: 'fixed-centroid-template', result_id: '44444444-4444-4444-8444-444444444444',
      parameters: alternativeFitA.parameters.map((row) => row.name === 'lorentzian_frequency' ? { ...row, fixed: true } : row),
    };
    catalog.fits.push(fixedTemplate);
    renderWorkbench();
    await selectInputs();
    change('Deterministic starts', '1');
    expect(screen.getByRole('button', { name: /^Assess QPO candidate$/ })).toBeDisabled();
    await choose('Continuum plus Lorentzian fit', fixedTemplate.name);
    expect(screen.getByRole('button', { name: /^Assess QPO candidate$/ })).toBeEnabled();
    expect(submitted).toHaveLength(0);
  });

  it('prevents a posterior from another continuum fit from authorizing assessment', async () => {
    catalog.posteriors = [{ ...nullPosteriorA, parent_fit: { ...nullPosteriorA.parent_fit, result_id: 'unrelated-continuum-id' } }];
    renderWorkbench();
    await choose('Null continuum fit', nullFitA.name);
    await choose('Continuum plus Lorentzian fit', alternativeFitA.name);
    expect(screen.getByRole('button', { name: /^Assess QPO candidate$/ })).toBeDisabled();
    expect(submitted).toHaveLength(0);
  });

  it('rejects work beyond the admitted budget rather than silently shrinking the simulation protocol', async () => {
    catalog.fits = catalog.fits.map((fit) => ({ ...fit, n_bins: 8192 }));
    renderWorkbench();
    change('Simulations', '32'); change('Maximum iterations', '20'); change('Deterministic starts', '2');
    await selectInputs();
    change('Simulations', '2048'); change('Maximum iterations', '3000'); change('Deterministic starts', '5');
    const assess = screen.getByRole('button', { name: /^Assess QPO candidate$/ });
    expect(assess).toBeDisabled();
    fireEvent.click(assess);
    expect(submitted).toHaveLength(0);
    expect(screen.getByLabelText('Simulations')).toHaveValue('2048');
    expect(screen.getByLabelText('Maximum iterations')).toHaveValue('3000');
    expect(screen.getByLabelText('Deterministic starts')).toHaveValue('5');
  });

  it('refuses 8193 fitted bins even if the catalog marks them eligible and the work estimate is small', async () => {
    catalog.fits = catalog.fits.map((fit) => ({ ...fit, n_bins: 8193 }));
    renderWorkbench();
    change('Simulations', '32'); change('Maximum iterations', '20'); change('Deterministic starts', '2');
    await choose('Null continuum fit', nullFitA.name);
    await choose('Continuum plus Lorentzian fit', alternativeFitA.name);
    await choose('Null posterior', nullPosteriorA.name);
    const assess = screen.getByRole('button', { name: /^Assess QPO candidate$/ });
    expect(assess).toBeDisabled();
    fireEvent.click(assess);
    expect(submitted).toHaveLength(0);
    expect(screen.getByText(/8,193 fitted bins/)).toBeInTheDocument();
    expect(screen.getByLabelText('Simulations')).toHaveValue('32');
    expect(screen.getByLabelText('Maximum iterations')).toHaveValue('20');
    expect(screen.getByLabelText('Deterministic starts')).toHaveValue('2');
  });

  it.each([
    ['simulations', 64, 'Simulations', '64'],
    ['simulations', { value: 64 }, 'Simulations', '64'],
    ['outputName', { value: 'saved-assessment' }, 'Store assessment as', 'repaired-assessment'],
    ['nullFit', { name: nullFitA.name }, 'Null continuum fit', nullFitA.name],
    ['alternativeFit', [alternativeFitA.name, alternativeFitA.result_id], 'Continuum plus Lorentzian fit', alternativeFitA.name],
    ['posterior', { name: nullPosteriorA.name }, 'Null posterior', nullPosteriorA.name],
  ] as const)('preserves a malformed restored %s draft and requires explicit repair instead of silently running', async (field, malformed, label, repaired) => {
    const firstView = renderWorkbench();
    await selectInputs();
    const saved = workspaceSession();
    firstView.unmount();
    const draftKey = `${PSD_ASSESSMENT_WORKSPACE_KEY}:draft`;
    const originalDraft = saved.fields[draftKey] as Record<string, unknown>;
    const restoredDraft = { ...originalDraft, [field]: malformed };
    act(() => restoreWorkspaceSession({ ...saved, fields: { ...saved.fields, [draftKey]: restoredDraft } }));
    expect(() => renderWorkbench()).not.toThrow();
    const assess = await screen.findByRole('button', { name: /^Assess QPO candidate$/ });
    expect(assess).toBeDisabled();
    expect(workspaceSession().fields[draftKey]).toEqual(restoredDraft);
    expect(submitted).toHaveLength(0);
    if (field === 'nullFit' || field === 'alternativeFit' || field === 'posterior') {
      await choose(label, repaired);
      if (field === 'nullFit') await choose('Null posterior', nullPosteriorA.name);
    } else change(label, repaired);
    expect(assess).toBeEnabled();
    expect((workspaceSession().fields[draftKey] as Record<string, unknown>)[field]).not.toEqual(malformed);
  });
});
