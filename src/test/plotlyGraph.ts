import { waitFor } from '@testing-library/react';
import type { Config, Data, Layout, PlotlyHTMLElement } from 'plotly.js';

export type RenderedPlot = PlotlyHTMLElement & { data: Data[]; layout: Partial<Layout>; _context: Partial<Config> };

/** Wait for the real lazy Plotly component to initialise its graph. */
export async function renderedPlot(container: HTMLElement): Promise<RenderedPlot> {
  return waitFor(() => {
    const graph = container.querySelector<RenderedPlot>('.js-plotly-plot');
    if (!graph?.data || !graph.layout || !graph._context) throw new Error('Plotly has not initialised');
    return graph;
  }, { timeout: 15_000 });
}
