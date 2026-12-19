import { describe, expect, it } from 'vitest';
import { screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { createTheme, ThemeProvider } from '@mui/material/styles';
import { openEnergyForm, reopenEnergyForm, selectM82 } from '@/test/rxteEnergyForms';
import { savedAnalyses } from '@/api/projectResults';
import capture from '@/test/rxteColor.json';
import ColorDiagramsPage from './index';

// tests.test_rxte_colour_views verifies the API capture against Stingray
// and the measured photons. e2e/energy-forms.mission.test.tsx submits it.
const theme = createTheme({ palette: { mode: 'dark' } });
const page = <ThemeProvider theme={theme}><ColorDiagramsPage /></ThemeProvider>;
const reopen = (key: 'default' | 'sparse') => reopenEnergyForm(
  page, 'Colour Diagrams', 'color_evolution', capture.events, capture[key],
  { 'Segment size (s)': capture[key].request.segment_size },
);

type Plot = HTMLElement & { layout: unknown; data: unknown[] };

async function diagrams() {
  await waitFor(() => {
    expect(document.querySelectorAll('.js-plotly-plot .scatterlayer')).toHaveLength(4);
  }, { timeout: 4000 });
  return Array.from(document.querySelectorAll<Plot>('.js-plotly-plot'));
}

describe('RXTE PCA M82 colour diagrams', () => {
  it('requires an observation and refuses inverted bands before submission', async () => {
    openEnergyForm(page, capture.events);
    const button = screen.getByRole('button', { name: 'Compute' });
    expect(button).toBeDisabled();
    await selectM82();
    expect(button).toBeEnabled();
    const [softFrom] = screen.getAllByLabelText('From (keV)');
    await userEvent.clear(softFrom);
    await userEvent.type(softFrom, '3');
    expect(screen.getByText(/Colour 1 soft band: the lower edge must be below/)).toBeVisible();
    expect(button).toBeDisabled();
    expect(savedAnalyses()['Colour Diagrams']).toBeUndefined();
  });

  it('plots five paired colours, six intensities and the measured uncertainties', async () => {
    await reopen('default');
    const data = capture.default.data;
    const [ccd, hid, colours, intensity] = await diagrams();
    expect(ccd.layout).toMatchObject({
      xaxis: { title: { text: 'Colour 1 (2–4 keV)/(0.5–2 keV)' } },
      yaxis: { title: { text: 'Colour 2 (6–10 keV)/(4–6 keV)' } },
    });
    expect(ccd.data[0]).toMatchObject({
      x: data.color1, y: data.color2,
      error_x: { array: data.color1_error }, error_y: { array: data.color2_error },
      marker: { color: data.time, showscale: true },
    });
    expect(hid.data[0]).toMatchObject({
      x: data.color2, y: data.intensity,
      error_x: { array: data.color2_error }, error_y: { array: data.intensity_error },
    });
    expect(hid.layout).toMatchObject({
      yaxis: { title: { text: 'Intensity 0.5–10 keV (ct/s)' } },
    });
    expect(colours.data).toHaveLength(2);
    expect(colours.data[0]).toMatchObject({ x: data.time, y: data.color1 });
    expect(colours.data[1]).toMatchObject({ x: data.time, y: data.color2 });
    expect(intensity.data[0]).toMatchObject({
      x: data.time, y: data.intensity, error_x: { array: data.time.map(() => 8) },
      error_y: { array: data.intensity_error },
    });
    for (const [plot, count] of [[ccd, 5], [hid, 6]] as const) {
      expect(plot.querySelectorAll('.scatterlayer .point')).toHaveLength(count);
      for (const axis of ['x', 'y']) {
        const bars = plot.querySelectorAll<SVGPathElement>(`path.${axis}error`);
        expect(bars).toHaveLength(count);
        expect(plot.data[0]).toMatchObject({ [`error_${axis}`]: { color: theme.palette.text.secondary } });
        expect(bars[0].style.stroke).toBe('rgb(255, 255, 255)');
      }
    }
  });

  it('keeps all 49 valid intensities when only ten colour pairs can be drawn', async () => {
    await reopen('sparse');
    const [ccd, hid] = await diagrams();
    expect(ccd.querySelectorAll('.scatterlayer .point')).toHaveLength(10);
    expect(hid.querySelectorAll('.scatterlayer .point')).toHaveLength(49);
    expect(screen.getAllByText(/Some segments have no photons/)).toHaveLength(1);
  });
});
