import { afterEach, beforeEach, describe, expect, it } from 'vitest';
import { render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import { onlineManager, QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { restoreAnalyses } from '@/api/projectResults';
import capture from '@/test/rxteWeights.json';
import LightCurvePage from './index';

// Native project views verified by tests.check_rxte_weights against the
// measured M82 PI selection, direct Stingray sums and NumPy histograms.
describe('Stored weighted M82 light curves', () => {
  const online = onlineManager.isOnline();
  beforeEach(() => onlineManager.setOnline(false));
  afterEach(() => onlineManager.setOnline(online));

  it.each(['original', 'rebinned'] as const)('labels the %s sum from saved provenance', async name => {
    const record = capture[name];
    const { dt, time, counts, count_rate_mean: mean } = record.result;
    restoreAnalyses({ 'Light Curve': record });
    const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });
    const page = render(<QueryClientProvider client={client}>
      <MemoryRouter><LightCurvePage /></MemoryRouter>
    </QueryClientProvider>);
    expect(screen.getByText('Weights from pi_contrast')).toBeInTheDocument();
    expect(screen.getByText(`mean ${mean.toFixed(2)} weighted cts/s`)).toBeInTheDocument();
    await waitFor(() => {
      const plot = page.container.querySelector<HTMLElement & {
        data: unknown[];
        layout: { yaxis: { title: { text: string } } };
      }>('.js-plotly-plot');
      expect(plot?.layout.yaxis.title.text).toBe(`Sum of weights / ${dt} s bin`);
      expect(plot?.data[0]).toMatchObject({ x: time, y: counts });
    }, { timeout: 5000 });
    page.unmount();
  });
});
