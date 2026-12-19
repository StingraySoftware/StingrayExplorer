import { expect, it } from 'vitest';
import { fireEvent, render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router';
import { captureBackendEpoch } from '@/api/backendEpoch';
import { restoreWorkspaceSession, workspaceSession } from '@/api/workspaceSession';
import { EVENT_LISTS_QUERY_KEY } from '@/hooks/useEventLists';
import CrossSpectrum from '@/pages/QuickLook/CrossSpectrum';
import AvgCrossSpectrum from '@/pages/QuickLook/AvgCrossSpectrum';
import TimeLags from '@/pages/QuickLook/TimeLags';
import Coherence from '@/pages/QuickLook/Coherence';
import curves from '@/test/rxteCurveCatalogue.json';
import events from '@/test/rxteEventCatalog.json';

// Captured real catalogues with a removed/replaced M82 light curve; the
// original two use dt=0.125 s, while the replacement uses actual dt=0.25 s.
// See tests.test_rxte_curve_catalogue for independent measurement provenance.
for (const [page, Page] of Object.entries({ CrossSpectrum, AvgCrossSpectrum, TimeLags, Coherence })) {
  it(`${page} refuses stale curve identities and explicitly reselected incompatible widths`, async () => {
    const client = new QueryClient({ defaultOptions: { queries: { staleTime: Infinity, retry: false } } });
    const queryKey = ['lightcurves', null, captureBackendEpoch().version];
    const [soft, hard] = curves.original;
    const prefix = 'QuickLook/' + page + ':';
    client.setQueryData(EVENT_LISTS_QUERY_KEY, events.original);
    client.setQueryData(queryKey, curves.original);
    restoreWorkspaceSession({ version: 1, fields: {
      [prefix + 'useCurves']: true,
      [prefix + 'selected:curve1']: soft.name, [prefix + 'selected:curve1Id']: soft.result_id,
      [prefix + 'selected:curve2']: hard.name, [prefix + 'selected:curve2Id']: hard.result_id,
    } });
    const mount = () => render(<QueryClientProvider client={client}>
      <MemoryRouter><Page /></MemoryRouter>
    </QueryClientProvider>);
    const original = mount();
    expect(screen.getByRole('button', { name: 'Compute' })).toBeEnabled();
    fireEvent.change(screen.getByLabelText('Store as (optional)'), { target: { value: 'draft' } });
    const snapshot = workspaceSession();
    original.unmount();
    for (const listings of [curves.removed, curves.replaced, curves.matched]) {
      client.setQueryData(queryKey, listings);
      restoreWorkspaceSession(snapshot);
      const changed = mount();
      expect(screen.getByText(/The original light curve is unavailable/)).toBeVisible();
      expect.soft(screen.getByRole('button', { name: 'Compute' })).toBeDisabled();
      expect(screen.getByLabelText('Store as (optional)')).toHaveValue('draft');
      expect(workspaceSession().fields[prefix + 'selected:curve1Id']).toBe(soft.result_id);
      expect(workspaceSession().fields[prefix + 'selected:curve2Id']).toBe(hard.result_id);
      if (listings !== curves.removed) {
        await userEvent.click(screen.getByLabelText('Light curve 2'));
        await userEvent.click(await screen.findByRole('option', { name: /^hard/ }));
        expect(screen.queryByText(/The original light curve is unavailable/)).toBeNull();
        expect(workspaceSession().fields[prefix + 'selected:curve2Id']).toBe(listings[1].result_id);
        const button = screen.getByRole('button', { name: 'Compute' });
        if (listings === curves.replaced) {
          expect(button).toBeDisabled();
          expect(screen.getByText('Bin widths differ. Rebin the light curves explicitly before pairing.')).toBeVisible();
        } else {
          expect(button).toBeEnabled();
          expect(screen.queryByText(/Bin widths differ/)).toBeNull();
        }
      }
      changed.unmount();
    }
    client.clear();
    restoreWorkspaceSession();
  });
}
