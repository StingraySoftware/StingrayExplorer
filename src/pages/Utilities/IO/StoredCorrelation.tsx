import { Alert, Stack, Typography } from '@mui/material';
import type { Data } from 'plotly.js';
import type { StoredCorrelationData } from '@/api/correlationApi';
import PlotlyChart from '@/components/plots/PlotlyChart';

function intervalText([start, stop]: [number, number]) {
  return `[${start}, ${stop}) s`;
}

function filterSummary(filters: NonNullable<StoredCorrelationData['source_filters']>[number]) {
  const { detector_ids: detectors, time_intervals: times, gti } = filters;
  const parts: string[] = [];
  if (detectors?.length) parts.push(`Detectors ${detectors.slice(0, 12).join(', ')}${detectors.length > 12 ? '…' : ''}`);
  for (const [label, cuts] of [['Time', times], ['GTI', gti]] as const) {
    if (cuts?.length) parts.push(`${label} ${cuts.slice(0, 3).map(intervalText).join(', ')}${cuts.length > 3 ? '…' : ''}`);
  }
  if ((detectors?.length ?? 0) > 12 || (times?.length ?? 0) > 3 || (gti?.length ?? 0) > 3) {
    parts.push('Export as JSON for all filters');
  }
  return parts.join(' · ');
}

export default function StoredCorrelation({ result }: { result: StoredCorrelationData }) {
  const cross = result.kind === 'cross_correlation';
  const shift = result.time_shift;
  const trace: Data = {
    type: result.n <= 4096 ? 'scatter' : 'scattergl',
    mode: 'lines',
    x: result.time_lags,
    y: result.corr,
    connectgaps: false,
    name: result.name,
  };
  return (
    <Stack spacing={1}>
      <Typography variant="subtitle1">
        {cross ? 'Cross-correlation' : 'Auto-correlation'} · {result.name}
      </Typography>
      <Typography variant="body2">
        {result.n.toLocaleString()} lags · {result.dt} s bins · {result.mode} mode
        {' · '}{result.norm === 'variance' ? 'Variance normalization' : 'No normalization'}
        {shift !== null && cross && ` · time shift ${shift} s`}
      </Typography>
      {result.interval && (
        <Typography variant="body2">Recorded interval {intervalText(result.interval)}</Typography>
      )}
      {result.source_names.map((name, index) => {
        const band = result.source_bands[index];
        const cuts = filterSummary(result.source_filters?.[index] ?? {});
        return (
          <Typography key={index} variant="body2" sx={{ overflowWrap: 'anywhere' }}>
            {cross && `${index + 1}. `}{name}
            {band && ` · ${band.unit} [${band.bounds[0]}, ${band.bounds[1]})`}
            {cuts && ` · ${cuts}`}
            {' · '}{result.source_ids[index]}
          </Typography>
        );
      })}
      {result.warnings.map((message, index) => <Alert key={index} severity="warning">{message}</Alert>)}
      <PlotlyChart data={[trace]} layout={{
        xaxis: { title: { text: 'Time lag (s)' } },
        yaxis: { title: { text: result.norm === 'variance' ? 'Correlation (normalized)' : 'Correlation (counts²)' } },
        shapes: shift === null ? [] : [{
          type: 'line', xref: 'x', x0: shift, x1: shift, yref: 'paper', y0: 0, y1: 1,
          line: { width: 1, dash: 'dash', color: '#94a3b8' },
        }],
      }} />
      {cross && <Typography variant="caption">Positive shift means the first list lags the second.</Typography>}
    </Stack>
  );
}
