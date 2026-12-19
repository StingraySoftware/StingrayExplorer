import { useCurvePair } from '@/hooks/useCurvePair';
import { quickLookFields } from '@/api/quickLookFields';
import { useTimingSources } from '@/hooks/useTimingSources';
import { useTimingJob } from '@/hooks/useTimingJob';
import { BACKGROUND_CANCELLED_MESSAGE } from '@/api/backgroundJobs';
import { StoreAsField, StoredResultNotice, storeAsError, storeAsParam } from '@/components/analysis/StoredResult';
import { useWorkspaceState } from '@/api/workspaceSession';
import React, {} from 'react';
import {
  Alert,
  Box,
  Button,
  Card,
  CardContent,
  Checkbox,
  Chip,
  CircularProgress,
  FormControlLabel,
  Grid,
  Stack,
  Switch,
  TextField,
  Typography,
} from '@mui/material';
import PlayArrowIcon from '@mui/icons-material/PlayArrow';
import type { Data } from 'plotly.js';
import PageTemplate from '@/components/common/PageTemplate';
import PlotlyChart from '@/components/plots/PlotlyChart';
import PairedEventInputs from '@/components/analysis/PairedEventInputs';
import { usePairedSelection } from '@/hooks/usePairedSelection';
import AnalysisResultIdentity from '@/components/analysis/AnalysisResultIdentity';
import { UtilityWarnings } from '@/components/utilities/UtilityResult';
import { useAnalysisRunner } from '@/hooks/useAnalysisRunner';
import { timingApi, CoherenceData } from '@/api/timingApi';
import { parsePositiveNumber } from '@/utils/numbers';

const form = quickLookFields.Coherence;

/**
 * Y-axis range for the coherence plot. The default [0, 1.2] suits the raw
 * coherence, but the intrinsic coherence is deliberately not clipped to [0, 1]
 * (Vaughan & Nowak 1997 can exceed 1 or fall below 0 through noise), so the
 * range widens to include every finite intrinsic value and its error bar. The
 * raw trace keeps the fixed range it had before intrinsic coherence existed.
 */
function coherenceAxisRange(
  series: Array<{ y: ReadonlyArray<number | null>; err?: ReadonlyArray<number | null> | null }>,
): [number, number] {
  let low = 0;
  let high = 1.2;
  let widened = false;
  for (const { y, err } of series) {
    y.forEach((value, i) => {
      if (value === null || !Number.isFinite(value)) return;
      const e = err?.[i];
      const spread = e !== null && e !== undefined && Number.isFinite(e) ? Math.abs(e) : 0;
      if (value + spread > high) {
        high = value + spread;
        widened = true;
      }
      if (value - spread < low) {
        low = value - spread;
        widened = true;
      }
    });
  }
  if (!widened) return [0, 1.2];
  const pad = 0.05 * (high - low);
  return [low < 0 ? low - pad : 0, high > 1.2 ? high + pad : 1.2];
}

const CoherencePage: React.FC = () => {
  const [outputName, setOutputName] = useWorkspaceState('QuickLook/Coherence:outputName', '');
  const [eventList1, setEventList1] = useWorkspaceState(form.eventList1, '');
  const [eventList2, setEventList2] = useWorkspaceState(form.eventList2, '');
  const curves = useCurvePair('Coherence');
  const pair = usePairedSelection(form.prefix, curves.active);
  const sources = useTimingSources('Coherence', pair.twoBand);
  const effectiveEventList2 = pair.twoBand ? eventList1 : eventList2;
  const [dt, setDt] = useWorkspaceState(form.dt, '0.0625');
  const [segmentSize, setSegmentSize] = useWorkspaceState(form.segmentSize, '16');
  const [logX, setLogX] = useWorkspaceState(form.logX, true);
  const [adjustBias, setAdjustBias] = useWorkspaceState(
    form.intrinsicAdjustBias,
    false,
  );
  const {
    result, running, error, warnings, runWithProgress, job,
    resultInputs, resultIdentity, resultStatus, resultStale, backendAvailable,
  } = useAnalysisRunner<CoherenceData>('Coherence');

  const timingJob = useTimingJob<CoherenceData>('coherence', running, job);
  const dtNum = parsePositiveNumber(dt);
  const segNum = parsePositiveNumber(segmentSize);
  const canRunEvents = sources.canSubmit && storeAsError(outputName) === null && pair.error === null && eventList1 !== '' && effectiveEventList2 !== '' && dtNum !== null && segNum !== null && !running && backendAvailable;
  const canRun = curves.active ? curves.valid && !running && backendAvailable && segNum !== null && storeAsError(outputName) === null : canRunEvents;
  const requestParams = {
    ...storeAsParam(outputName),
    event_list_1_name: eventList1,
    event_list_2_name: effectiveEventList2,
    ...pair.requestSelections,
    ...sources.request,
    dt: dtNum,
    segment_size: segNum,
    // Omitted at its default so results from before this option still match.
    ...(adjustBias ? { intrinsic_adjust_bias: true } : {}),
  };

  const currentInputs = curves.active
    ? { operation: 'coherence', ...curves.request, ...storeAsParam(outputName), segment_size: segNum, intrinsic_adjust_bias: adjustBias }
    : { operation: 'coherence', ...requestParams };
  const handleRun = (): void => {
    if (curves.active) {
      if (canRun) void runWithProgress(timingJob.executeCurvePair(currentInputs), currentInputs);
      return;
    }
    if (!canRun || dtNum === null || segNum === null) return;
    const params = { ...requestParams, dt: dtNum, segment_size: segNum };
    void runWithProgress(timingJob.execute(params, () => timingApi.calculateCoherence(params)), { operation: 'coherence', ...params });
  };

  const intrinsic = result?.intrinsic_coherence ?? null;
  const intrinsicDefined = intrinsic?.filter((value) => value !== null).length ?? 0;
  // New runs always carry the field (null when unavailable); only results
  // stored before intrinsic coherence existed lack it.
  const predatesIntrinsic = result != null && result.intrinsic_coherence === undefined;
  const yRange = result
    ? coherenceAxisRange(intrinsic ? [{ y: intrinsic, err: result.intrinsic_coherence_err }] : [])
    : ([0, 1.2] as [number, number]);
  const traces: Data[] = result
    ? [
        {
          x: result.freq,
          y: result.coherence,
          name: 'Raw (bias-corrected)',
          type: 'scattergl',
          mode: 'lines+markers',
          marker: { size: 4, color: '#00d4aa' },
          line: { color: '#00d4aa', width: 1 },
          error_y: result.coherence_err
            ? { type: 'data', array: result.coherence_err, visible: true, color: 'rgba(0, 212, 170, 0.35)' }
            : undefined,
        } as Data,
        ...(intrinsic
          ? [
              {
                x: result.freq,
                y: intrinsic,
                name: 'Intrinsic (noise-subtracted)',
                type: 'scattergl',
                mode: 'markers',
                marker: { size: 5, color: '#f59e0b' },
                error_y: result.intrinsic_coherence_err
                  ? {
                      type: 'data',
                      array: result.intrinsic_coherence_err,
                      visible: true,
                      color: 'rgba(245, 158, 11, 0.35)',
                    }
                  : undefined,
              } as Data,
            ]
          : []),
      ]
    : [];

  return (
    <PageTemplate
      title="Coherence"
      description={`Measure raw and intrinsic coherence between ${pair.inputLabel} as a function of frequency (Vaughan & Nowak 1997)`}
      category="Frequency Domain"
      status="ready"
    >
      <Grid container spacing={3}>
        <Grid
          size={{
            xs: 12,
            md: 4,
            lg: 3
          }}>
          <Card variant="outlined">
            <CardContent>
              <Stack spacing={2}>
                <Typography variant="subtitle2">Parameters</Typography>
                {curves.controls}
                {!curves.active && <>
                  <PairedEventInputs
                    pair={pair}
                    sourceIds={sources.sourceIds}
                    eventList1={eventList1}
                    onEventList1={(name) => { sources.select(0, name); setEventList1(name); }}
                    eventList2={eventList2}
                    onEventList2={(name) => { sources.select(1, name); setEventList2(name); }}
                  />
                  {!sources.canSubmit && (
                    <Alert severity="warning">Reselect the missing observation to verify its dataset ID.</Alert>
                  )}
                  <TextField
                    label="Time bin dt (s)"
                    size="small"
                    value={dt}
                    onChange={(e) => setDt(e.target.value)}
                    error={dt !== '' && dtNum === null}
                    helperText={dt !== '' && dtNum === null ? 'Must be a positive number' : ' '}
                  />
                </>}
                <TextField
                  label="Segment size (s)"
                  size="small"
                  value={segmentSize}
                  onChange={(e) => setSegmentSize(e.target.value)}
                  error={segmentSize !== '' && segNum === null}
                  helperText={segmentSize !== '' && segNum === null ? 'Must be a positive number' : ' '}
                />
                <FormControlLabel
                  control={
                    <Checkbox
                      size="small"
                      checked={adjustBias}
                      onChange={(e) => setAdjustBias(e.target.checked)}
                    />
                  }
                  label="Iterate the intrinsic-coherence bias (Ingram 2019)"
                />
                <StoreAsField value={outputName} onChange={setOutputName} />
                {timingJob.controls}
                <Button
                  variant="contained"
                  startIcon={running ? <CircularProgress size={16} color="inherit" /> : <PlayArrowIcon />}
                  disabled={!canRun}
                  onClick={handleRun}
                >
                  Compute
                </Button>
              </Stack>
            </CardContent>
          </Card>
        </Grid>

        <Grid
          size={{
            xs: 12,
            md: 8,
            lg: 9
          }}>
          <Card variant="outlined">
            <CardContent>
              <Box sx={{ display: 'flex', alignItems: 'center', gap: 1, flexWrap: 'wrap', mb: 1 }}>
                <Typography variant="subtitle2" sx={{ flexGrow: 1 }}>
                  Result
                </Typography>
                {result?.n_segments != null && (
                  <Chip size="small" label={`${result.n_segments} segments`} variant="outlined" />
                )}
                {intrinsic && (
                  <Chip
                    size="small"
                    label={`intrinsic defined in ${intrinsicDefined}/${intrinsic.length} bins`}
                    variant="outlined"
                  />
                )}
                <FormControlLabel
                  control={<Switch size="small" checked={logX} onChange={(e) => setLogX(e.target.checked)} />}
                  label="log f"
                />
              </Box>
              {error && (
                <Alert severity="error" sx={{ mb: 1 }}>
                  {error}
                </Alert>
              )}
              {result?.intrinsic_coherence_unavailable && (
                <Alert severity="info" sx={{ mb: 1 }}>
                  {result.intrinsic_coherence_unavailable}
                </Alert>
              )}
              {predatesIntrinsic && (
                <Alert severity="info" sx={{ mb: 1 }}>
                  This result was computed before intrinsic coherence was recorded. Compute it again
                  to see intrinsic coherence; the raw coherence is shown.
                </Alert>
              )}
              <UtilityWarnings warnings={warnings} result={result} />
              <StoredResultNotice
                name={resultInputs?.output_name}
                resultId={resultIdentity?.resultId}
                kind="coherence"
                stale={resultStale}
                backendAvailable={backendAvailable}
              />
              <AnalysisResultIdentity
                latestRequestCancelled={error === BACKGROUND_CANCELLED_MESSAGE}
                inputs={resultInputs}
                identity={resultIdentity}
                status={resultStatus}
                currentInputs={currentInputs}
              />
              {result ? (
                <PlotlyChart workspaceKey={form.chart1}                   data={traces}
                  layout={{
                    xaxis: { title: { text: 'Frequency (Hz)' }, type: logX ? 'log' : 'linear' },
                    yaxis: { title: { text: 'Coherence γ²' }, range: yRange },
                    showlegend: Boolean(intrinsic),
                    legend: { orientation: 'h', y: 1.12 },
                    shapes: [
                      {
                        type: 'line',
                        xref: 'paper',
                        x0: 0,
                        x1: 1,
                        yref: 'y',
                        y0: 1,
                        y1: 1,
                        line: { color: 'rgba(148, 163, 184, 0.5)', width: 1, dash: 'dash' },
                      },
                    ],
                  }}
                />
              ) : (
                <Box sx={{ py: 10, textAlign: 'center' }}>
                  <Typography sx={{
                    color: "text.secondary"
                  }}>
                    Choose {pair.inputLabel} and compute their coherence.
                  </Typography>
                </Box>
              )}
            </CardContent>
          </Card>
        </Grid>
      </Grid>
    </PageTemplate>
  );
};

export default CoherencePage;
