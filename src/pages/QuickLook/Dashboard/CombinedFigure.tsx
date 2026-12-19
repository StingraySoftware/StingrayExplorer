import { Box, Checkbox, FormControlLabel, Stack, Typography } from '@mui/material';
import type { Annotation, Data, Layout } from 'plotly.js';
import { panelLabels, type DashboardReport, type PanelData } from '@/api/dashboardApi';
import { useWorkspaceState } from '@/api/workspaceSession';
import PlotlyChart from '@/components/plots/PlotlyChart';
import { describeSelection } from '@/utils/eventSelection';
import { panelTrace } from './panelTrace';

type Observation = DashboardReport['observations'][number];

function label(text: string, limit: number) {
  const clipped = text.length > limit ? text.slice(0, limit - 1) + '…' : text;
  return clipped.replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('>', '&gt;');
}

// Dashboard averages are raw, unrebinned periodograms with one count of
// independent segments for the entire grid. Avoid extending this estimate to
// single, subtracted or incompletely recorded spectra.
function canShowErrors(data?: PanelData) {
  const m = data?.n_segments;
  return m !== undefined && Number.isSafeInteger(m) && m > 1 &&
    data?.power?.length && data.power.every(value => value !== null && Number.isFinite(value) && value >= 0);
}

export function combinedFigure(report: DashboardReport, row: Observation, errors: boolean) {
  const { config } = report;
  const columns = Math.min(config.panels.length, config.layout.columns);
  const rows = Math.ceil(config.panels.length / columns);
  const data: Data[] = [];
  const annotations: Partial<Annotation>[] = [];
  const selection = describeSelection(config.analysis.selection ?? null);
  const layout: Partial<Layout> = {
    title: { text: label(row.name, 42) + ' · ' + label(report.result_id, 10) +
      '<br>' + label(selection, 55), font: { size: 14 }, x: 0.5, xanchor: 'center' },
    margin: { t: 120, b: 55, l: 90, r: 32 },
    // Keep exported tick labels legible on a white page in either app theme.
    paper_bgcolor: '#ffffff', plot_bgcolor: '#ffffff',
    font: { color: '#182535', family: '"IBM Plex Sans", sans-serif', size: 12 },
    colorway: ['#16589b', '#a8430c', '#007660'],
    showlegend: false,
  };
  config.panels.forEach((key, index) => {
    const panel = row.panels?.[key]?.data;
    const suffix = index === 0 ? '' : String(index + 1);
    const x = 'x' + suffix;
    const y = 'y' + suffix;
    const lastUnpaired = index % columns === 0 && index === config.panels.length - 1;
    const width = columns === 1 || lastUnpaired ? 1 : 0.41;
    const left = index % columns ? 1 - width : 0;
    const top = 1 - Math.floor(index / columns) / rows;
    const bottom = top - (rows === 1 ? 1 : 0.68 / rows);
    const withErrors = errors && key === 'averaged_power' && canShowErrors(panel);
    const details = !panel ? 'unavailable' : key === 'averaged_power'
      ? panel.n_segments + ' × ' + panel.segment_size + ' s' : panel.dt + ' s bins';
    annotations.push({
      showarrow: false, xref: 'paper', yref: 'paper', x: left + width / 2, y: top,
      xanchor: 'center', yanchor: 'bottom', yshift: 8, font: { size: 12 },
      text: panelLabels[key] + ' · ' + label(details, 25) + (withErrors ? ' · ±1 SE' : ''),
    });
    if (!panel) return;
    const trace = panelTrace(panel);
    if (withErrors && panel.power && panel.n_segments) {
      const divisor = Math.sqrt(panel.n_segments);
      trace.error_y = { type: 'data', visible: true, array: panel.power.map(value => Number(value) / divisor) };
    }
    data.push({ ...trace, xaxis: x, yaxis: y } as Data);
    const units = panel.metadata?.units?.power;
    const axis = { gridcolor: '#e1e8ef', zeroline: false };
    Object.assign(layout, {
      ['xaxis' + suffix]: { ...axis, domain: [left, left + width], anchor: y,
        title: { text: key === 'lightcurve' ? 'Time (s)' : 'Frequency (Hz)' } },
      ['yaxis' + suffix]: { ...axis, domain: [Math.max(0, bottom), top], anchor: x,
        title: { text: key === 'lightcurve' ? 'Counts per bin'
          : label('Power (' + panel.norm + (units ? ', ' + units : '') + ')', 38) } },
    });
  });
  layout.annotations = annotations;
  return { data, layout, height: 110 + rows * 330, width: columns * 475 };
}

export default function CombinedFigure({ report, row }: { report: DashboardReport; row: Observation }) {
  const key = 'QuickLook/Dashboard:figure:' + report.result_id + ':' + row.dataset_id;
  const [combined, setCombined] = useWorkspaceState(key + ':combined', false);
  const [errors, setErrors] = useWorkspaceState(key + ':errors', false);
  if (!report.config.panels.some(panel => row.panels?.[panel]?.data)) return null;
  const figure = combined && combinedFigure(report, row, errors);
  return <Stack spacing={1}>
    <FormControlLabel label={'Combine panels for ' + row.name} control={
      <Checkbox checked={combined} onChange={(_, checked) => setCombined(checked)} />
    } />
    {figure && <>
      {Boolean(canShowErrors(row.panels?.averaged_power?.data)) && <FormControlLabel
        label="Approximate averaged power errors (±1 SE)" control={
          <Checkbox checked={errors} onChange={(_, checked) => setErrors(checked)} />
        } />}
      <Typography variant="caption">
        Use the figure toolbar for PNG or SVG. Zoom each panel here before export. Error bars assume independent segments.
        Check panel warnings below.
      </Typography>
      <Box sx={{ overflowX: 'auto' }} role="region" aria-label={'Combined figure for ' + row.name}>
        <Box sx={{ minWidth: figure.width }}>
          <PlotlyChart workspaceKey={key} height={figure.height} data={figure.data} layout={figure.layout} />
        </Box>
      </Box>
    </>}
  </Stack>;
}
