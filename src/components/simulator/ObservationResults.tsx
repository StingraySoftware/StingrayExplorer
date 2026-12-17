import SendToMenu from '@/components/analysis/SendToMenu';
import { lightcurveToSpectra } from '@/utils/sendTo';
import { useMemo } from 'react';
import {
  Accordion, AccordionDetails, AccordionSummary, Alert, Box, Card, CardContent, Chip,
  Stack, Table, TableBody, TableCell, TableHead, TableRow, Typography,
} from '@mui/material';
import ExpandMoreIcon from '@mui/icons-material/ExpandMore';
import type { Data } from 'plotly.js';
import AnalysisResultIdentity from '@/components/analysis/AnalysisResultIdentity';
import PlotlyChart from '@/components/plots/PlotlyChart';
import { OBSERVATION_WORKSPACE_KEY } from '@/api/simulatorSession';
import type { SimulatedObservationView } from '@/types/simulator';
import { simulatorCount, simulatorNumber, type SimulatorResultProps } from './format';

const OUTPUT_LABELS: Record<string, string> = {
  lightcurve: 'Light curve', events: 'Event list', spectrum: 'Averaged power spectrum',
};

/** Render index-selected previews while preserving the full observation's metadata. */
export default function ObservationResults({ result, inputs, currentInputs, identity, status, warnings, latestRequestCancelled }: SimulatorResultProps<SimulatedObservationView>) {
  const verified = result.display.full_record_verified === true;
  const psd = result.psd.status === 'available' ? result.psd.data : null;
  const messages = [...new Set([...result.warnings, ...warnings, ...(psd?.warnings ?? [])])];
  const lightcurve = useMemo<Data[]>(() => [
    {
      x: result.time, y: result.latent_rate, type: 'scattergl', mode: 'lines',
      name: 'Simulated intrinsic rate', line: { color: '#00d4aa', width: 1.5 },
    },
    {
      x: result.time, y: result.counts.map((value, index) => result.observed_mask[index] ? value : null),
      yaxis: 'y2', type: 'scattergl', mode: 'markers', name: 'Observed counts per original bin',
      marker: { color: '#60a5fa', size: 3 }, connectgaps: false,
    },
  ], [result]);
  const powerSpectrum = useMemo<Data[]>(() => psd ? [{
    x: psd.freq, y: psd.power, type: 'scattergl', mode: 'lines',
    name: 'Generated averaged PSD', line: { color: '#00d4aa', width: 1.5 },
  }] : [], [psd]);
  const positivePower = psd?.power.every((value) => value > 0) ?? false;
  const exposure = result.gti.reduce((sum, interval) => sum + interval[1] - interval[0], 0);
  const nativeOutputs = Object.entries(result.native_outputs).filter(([, output]) => output !== null);

  return <Card variant="outlined" component="section" role="region" aria-label="Simulated observation result"><CardContent><Stack spacing={2}>
    <Typography variant="h6">Recorded observation: {result.name}</Typography>
    <AnalysisResultIdentity
      exportType={result.display.export_full_product_available ? 'analysis_result' : undefined}
      inputs={inputs} currentInputs={currentInputs} identity={identity} status={status}
      result={result} latestRequestCancelled={latestRequestCancelled} />
    {status === 'stale' ? <Alert severity="info">Read-only simulated observation snapshot. Recorded counts, rate and spectrum previews are preserved without generating another observation.</Alert> : null}
    {!verified ? <Alert severity="warning">Historical observation preview: the complete numerical product is unavailable or unverified. Recorded values remain visible for reference.</Alert> : null}
    {!result.display.export_full_product_available ? <Alert severity="warning">Only a display snapshot is available. Full observation export requires its matching stored numerical product.</Alert> : null}
    <Stack direction="row" spacing={1} sx={{ flexWrap: 'wrap' }}>
      <Chip variant="outlined" color={verified ? 'success' : 'warning'} sx={{ borderColor: verified ? 'success.main' : 'warning.main' }} label={verified ? 'Generated observation' : 'Historical observation preview'} />
      <Chip label={`${simulatorCount(result.display.original_bins)} original bins`} />
      <Chip label={`${simulatorCount(result.diagnostics.realized_observed_counts)} observed counts`} />
      {!psd ? <Chip variant="outlined" color="warning" sx={{ borderColor: 'warning.main' }} label="PSD unavailable" /> : null}
    </Stack>
    {messages.map((message) => <Alert key={message} severity="warning">{message}</Alert>)}
    <Typography variant="body2">This is a positive, piecewise-constant log-Gaussian Cox rate with Poisson counts. Component rms controls describe isolated exponentiated components. Their values and the latent oscillator width are generator settings, rather than exact fitted-Lorentzian parameter truths.</Typography>

    <Box sx={{ overflowX: 'auto' }}><Table size="small" aria-label="Observation count and exposure summary"><TableHead><TableRow>
      <TableCell>Measure</TableCell><TableCell>Full hypothetical trajectory</TableCell><TableCell>Observed good-time intervals</TableCell>
    </TableRow></TableHead><TableBody>
      <TableRow><TableCell>Recorded expected counts</TableCell><TableCell>{simulatorNumber(result.diagnostics.expected_full_photons)}</TableCell><TableCell>{simulatorNumber(result.diagnostics.expected_observed_photons)}</TableCell></TableRow>
      <TableRow><TableCell>Realized counts</TableCell><TableCell>{simulatorCount(result.diagnostics.realized_full_counts)}</TableCell><TableCell>{simulatorCount(result.diagnostics.realized_observed_counts)}</TableCell></TableRow>
      <TableRow><TableCell>Original bins</TableCell><TableCell>{simulatorCount(result.display.original_bins)}</TableCell><TableCell>{simulatorCount(result.diagnostics.observed_bins)}</TableCell></TableRow>
      <TableRow><TableCell>Time coverage (s)</TableCell><TableCell>{simulatorNumber(result.recipe.effective.duration)}</TableCell><TableCell>{simulatorNumber(exposure)}</TableCell></TableRow>
    </TableBody></Table></Box>

    <Box role="img" aria-label="Simulated light curve"><PlotlyChart workspaceKey={`${OBSERVATION_WORKSPACE_KEY}:lightcurvePlot`} data={lightcurve} height={440}
      layout={{ showlegend: true, margin: { l: 68, r: 70, t: 24, b: 140 }, legend: { orientation: 'h', y: -0.25, yanchor: 'top' },
        xaxis: { title: { text: 'Time (s)', standoff: 14 }, automargin: true },
        yaxis: { title: { text: 'Intrinsic rate (counts/s)' } },
        yaxis2: { title: { text: 'Observed counts/bin' }, overlaying: 'y', side: 'right', showgrid: false, rangemode: 'tozero' } }} /></Box>
    <Typography variant="body2">Observed count markers are omitted outside the GTIs. The rate curve follows the generated intrinsic trajectory through those gaps. Hypothetical counts in unobserved bins remain in the full record and are not zero-filled observations.</Typography>
    <Typography variant="caption">Light-curve display: {simulatorCount(result.time.length)} index-selected samples from {simulatorCount(result.display.original_bins)} original bins. Preview counts are values of individual original bins, not sums or integrated exposure. Counts, totals and the PSD are computed from the full stored data.</Typography>

    {psd ? <>
      <Typography variant="subtitle1">Generated power spectrum</Typography>
      <Typography variant="body2">Actual averaged PSD of the observed native light curve: {psd.norm} normalization, averaging factor {simulatorNumber(psd.m)}, {simulatorCount(psd.segments_used)} segments, segment length {simulatorNumber(psd.segment_size)} s and resolution {simulatorNumber(psd.df)} Hz.</Typography>
      {!positivePower ? <Alert severity="info">The generated spectrum contains zero-valued powers. Its power axis is linear so these values remain visible.</Alert> : null}
      <Box role="img" aria-label="Generated power spectrum"><PlotlyChart workspaceKey={`${OBSERVATION_WORKSPACE_KEY}:psdPlot`} data={powerSpectrum} height={340}
        layout={{ xaxis: { title: { text: 'Frequency (Hz)' }, type: 'log' }, yaxis: { title: { text: `Power (${psd.norm})` }, type: positivePower ? 'log' : 'linear' } }} /></Box>
      <Typography variant="caption">PSD display: {simulatorCount(psd.freq.length)} of {simulatorCount(result.display.original_psd_bins)} frequency bins. This preview does not rebin the scientific spectrum.</Typography>
    </> : <Alert severity="warning">PSD unavailable: {result.psd.reason ?? 'No valid complete PSD segments are available.'} The generated counts and light curve remain valid stored products. No replacement spectrum is inferred.</Alert>}

    <Typography variant="subtitle1">Recorded native outputs</Typography>
    {status !== 'stale' && verified && result.native_outputs.lightcurve?.result_id && (
      <SendToMenu actions={lightcurveToSpectra(
        result.native_outputs.lightcurve.name, result.native_outputs.lightcurve.result_id, psd,
      )} />
    )}
    {nativeOutputs.map(([kind, output]) => <Typography key={kind} variant="body2" sx={{ overflowWrap: 'anywhere' }}>
      {OUTPUT_LABELS[kind] ?? kind}: {output!.name} · ID {output!.result_id}
    </Typography>)}
    <Typography variant="body2">Native light curves and event lists contain the observed bins or events. The full observation table additionally preserves the complete hypothetical trajectory and observation mask.</Typography>
    {result.recipe.effective.generate_events ? <Typography variant="body2">Recorded observed events: {simulatorCount(result.display.original_events)}. Event times are preserved in the full product and export, rather than included in this bounded view.</Typography> : null}
    <Accordion disableGutters elevation={0} sx={{ border: 1, borderColor: 'divider', borderRadius: 1 }}>
      <AccordionSummary expandIcon={<ExpandMoreIcon />}><Typography variant="body2">Recorded generation recipe and GTIs</Typography></AccordionSummary>
      <AccordionDetails><Typography component="pre" variant="caption" sx={{ whiteSpace: 'pre-wrap', overflowWrap: 'anywhere', maxHeight: 320, overflowY: 'auto' }}>{JSON.stringify({ recipe: result.recipe, gti: result.gti, rng: result.rng }, null, 2)}</Typography></AccordionDetails>
    </Accordion>
    {result.limitations.map((message) => <Typography key={message} variant="body2" color="text.secondary">{message}</Typography>)}
    <Typography variant="body2">{result.display.export_full_product_available
      ? 'Use Utilities → I/O Functionality → Export / conversion to select this stored observation by identity. Full export preserves all bins, masks, optional event times and the recorded generator state.'
      : 'This historical preview cannot substitute for the full scientific product during export.'}</Typography>
  </Stack></CardContent></Card>;
}
