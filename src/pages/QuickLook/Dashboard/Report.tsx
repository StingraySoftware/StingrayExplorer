import { Alert, Box, Chip, Paper, Stack, Typography } from '@mui/material';
import type { Data } from 'plotly.js';
import { panelLabels, type DashboardReport, type PanelData } from '@/api/dashboardApi';
import PlotlyChart from '@/components/plots/PlotlyChart';
import { describeSelection } from '@/utils/eventSelection';

export function panelTrace(data: PanelData): Data {
  if (!data.time || !data.counts) {
    return { type: 'scatter', mode: 'lines+markers', marker: { size: 3 },
      x: data.freq?.slice(), y: data.power?.slice(), connectgaps: false };
  }
  // Do not draw a line through unobserved intervals. Keep the report arrays intact.
  const x: number[] = [];
  const y: (number | null)[] = [];
  for (const [i, time] of data.time.entries()) {
    if (i && time - data.time[i - 1] > 1.5 * data.dt) {
      x.push(data.time[i - 1] + data.dt);
      y.push(null);
    }
    x.push(time);
    y.push(data.counts[i]);
  }
  return { type: 'scatter', mode: 'lines+markers', marker: { size: 3 }, x, y, connectgaps: false };
}

export default function Report({ report }: { report: DashboardReport }) {
  const { config } = report;
  const settings = config.analysis;
  return (
    <Stack spacing={2} component="section" aria-label="Dashboard report">
      <Typography variant="h6">Observation report</Typography>
      <Typography variant="body2">
        {report.observations.length} observation(s) · {settings.dt} s requested bins · {settings.norm} ·{' '}
        {describeSelection(settings.selection ?? null)} · {new Date(report.created_at).toLocaleString()}
      </Typography>
      {report.failures > 0 && <Alert severity="warning">{report.failures} panel(s) unavailable. Review the reasons below.</Alert>}
      {report.observations.map(row => (
        <Stack key={row.dataset_id} spacing={1}>
          <Typography variant="h6" component="h3">{row.name}</Typography>
          <Typography variant="caption" sx={{ overflowWrap: 'anywhere' }}>Dataset ID: {row.dataset_id}</Typography>
          {row.error ? <Alert severity="error">{row.error}</Alert> : (
            <Box sx={{ display: 'grid', gap: 2, gridTemplateColumns: {
              xs: '1fr', lg: `repeat(${config.layout.columns}, minmax(0, 1fr))`,
            } }}>
              {config.panels.map(key => {
                const panel = row.panels?.[key];
                const data = panel?.data;
                const units = data?.metadata?.units.power;
                return (
                  <Paper variant="outlined" key={key} sx={{ p: 2, minWidth: 0 }}>
                    <Stack spacing={1}>
                      <Typography variant="subtitle1" component="h4">{panelLabels[key]}</Typography>
                      {(data?.warnings ?? panel?.warnings ?? []).map((warning, index) =>
                        <Alert key={index} severity="warning">{warning}</Alert>)}
                      {data ? <>
                        <Stack direction="row" spacing={1}>
                          <Chip size="small" label={data.dt + ' s bins'} />
                          {data.n_segments !== undefined &&
                            <Chip size="small" label={data.n_segments + ' × ' + data.segment_size + ' s'} />}
                        </Stack>
                        <PlotlyChart height={300} data={[panelTrace(data)]}
                          workspaceKey={`QuickLook/Dashboard:${report.result_id}:${data.result_id}`}
                          layout={{
                            xaxis: { title: { text: key === 'lightcurve' ? 'Time (s)' : 'Frequency (Hz)' } },
                            yaxis: { title: { text: key === 'lightcurve' ? 'Counts per bin'
                              : `Power (${data.norm}${units ? ', ' + units : ''})` } },
                            margin: { t: 20, l: 75, b: 55, r: 24 },
                          }} />
                        <Typography variant="caption" sx={{ overflowWrap: 'anywhere' }}>Result ID: {data.result_id}</Typography>
                      </> : <Alert severity="error">{panel?.error || 'No panel data'}</Alert>}
                    </Stack>
                  </Paper>
                );
              })}
            </Box>
          )}
        </Stack>
      ))}
    </Stack>
  );
}
