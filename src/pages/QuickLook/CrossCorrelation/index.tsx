import { useEventJob } from '@/hooks/useTimingJob';
import { useTimingSources } from '@/hooks/useTimingSources';
import { BACKGROUND_CANCELLED_MESSAGE } from '@/api/backgroundJobs';
import { quickLookFields } from '@/api/quickLookFields';
import { useWorkspaceState } from '@/api/workspaceSession';
import React, {} from 'react';
import {
  Alert,
  Box,
  Button,
  Card,
  CardContent,
  Chip,
  CircularProgress,
  Grid,
  Stack,
  Typography,
} from '@mui/material';
import PlayArrowIcon from '@mui/icons-material/PlayArrow';
import type { Data } from 'plotly.js';
import PageTemplate from '@/components/common/PageTemplate';
import PlotlyChart from '@/components/plots/PlotlyChart';
import PairedEventInputs from '@/components/analysis/PairedEventInputs';
import { usePairedSelection } from '@/hooks/usePairedSelection';
import AnalysisResultIdentity from '@/components/analysis/AnalysisResultIdentity';
import { useAnalysisRunner } from '@/hooks/useAnalysisRunner';
import { StoreAsField, StoredResultNotice, storeAsError, storeAsParam } from '@/components/analysis/StoredResult';
import { correlationApi, CorrelationData } from '@/api/correlationApi';
import SchemaForm from '@/components/forms/SchemaForm';
import { parseSchemaValue, useFormSchema } from '@/components/forms/schemaValues';
import ShiftChip from './ShiftChip';

const form = quickLookFields.CrossCorrelation;


const CrossCorrelationPage: React.FC = () => {
  const [eventList1, setEventList1] = useWorkspaceState(form.eventList1, '');
  const [eventList2, setEventList2] = useWorkspaceState(form.eventList2, '');
  const pair = usePairedSelection(form.prefix);
  const sources = useTimingSources('CrossCorrelation', pair.twoBand);
  const effectiveEventList2 = pair.twoBand ? eventList1 : eventList2;
  const [dt, setDt] = useWorkspaceState(form.dt, '0.1');
  const [mode, setMode] = useWorkspaceState(form.mode, 'same');
  const [norm, setNorm] = useWorkspaceState(form.norm, 'none');
  const [outputName, setOutputName] = useWorkspaceState(form.outputName, '');
  const {
    result, running, error, runWithProgress, job, resultInputs, resultIdentity, resultStatus, backendAvailable, resultStale,
  } = useAnalysisRunner<CorrelationData>('Cross Correlation');
  const analysisJob = useEventJob<CorrelationData>('correlation/cross-correlation', running, job);

  const formSchema = useFormSchema('cross_correlation');
  // Parameter controls and their validation come from the backend schema.
  const dtNum = formSchema.data
    ? (parseSchemaValue(formSchema.data.properties.dt, dt).value as number | null)
    : null;
  const canRun = sources.canSubmit && pair.error === null && storeAsError(outputName) === null && eventList1 !== '' && effectiveEventList2 !== '' && dtNum !== null && !running && backendAvailable;
  const requestParams = {
    ...storeAsParam(outputName),
    event_list_1_name: eventList1,
    event_list_2_name: effectiveEventList2,
    ...sources.request,
    ...pair.requestSelections,
    dt: dtNum,
    mode,
    norm,
  };

  const currentInputs = { operation: 'cross_correlation', ...requestParams };
  const handleRun = (): void => {
    if (!canRun || dtNum === null) return;
    const params = { ...requestParams, dt: dtNum };
    void runWithProgress(analysisJob.execute(params, () => correlationApi.crossCorrelation(params)), { operation: 'cross_correlation', ...params });
  };

  const traces: Data[] = result
    ? [
        {
          x: result.time_lags,
          y: result.corr,
          type: 'scattergl',
          mode: 'lines',
          line: { color: '#00d4aa', width: 1 },
        } as Data,
      ]
    : [];

  const hasTimeShift = result != null && result.time_shift !== null;

  return (
    <PageTemplate
      title="Cross Correlation"
      description={`Compute the cross-correlation of ${pair.inputLabel} and locate the time shift between them`}
      category="Correlation Analysis"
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
                <PairedEventInputs
                  pair={pair}
                  sourceIds={sources.sourceIds}
                  eventList1={eventList1}
                  onEventList1={(name) => { sources.select(0, name); setEventList1(name); }}
                  eventList2={eventList2}
                  onEventList2={(name) => { sources.select(1, name); setEventList2(name); }}
                />
                {!sources.canSubmit && eventList1 && effectiveEventList2 && (
                  <Alert severity="warning">Reselect the missing observation to verify its dataset ID.</Alert>
                )}
                <Typography variant="caption" sx={{
                  color: "text.secondary"
                }}>
                  Requires compatible timing references and one continuous common good-time interval.
                  For observations with gaps, use GTI Utilities to select a continuous interval first.
                </Typography>
                {formSchema.data ? (
                  <SchemaForm
                    schema={formSchema.data}
                    fields={[
                      { name: 'dt', value: dt, onChange: (value) => setDt(String(value)) },
                      { name: 'mode', value: mode, onChange: (value) => setMode(String(value)) },
                      { name: 'norm', value: norm, onChange: (value) => setNorm(String(value)) },
                    ]}
                  />
                ) : formSchema.isError ? (
                  <Alert severity="error">{formSchema.error.message}</Alert>
                ) : (
                  <CircularProgress size={20} />
                )}
                <StoreAsField value={outputName} onChange={setOutputName} />
                {analysisJob.controls}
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
                {result && <Chip size="small" label={`n: ${result.n.toLocaleString()}`} variant="outlined" />}
                {result && <Chip size="small" label={`dt: ${result.dt} s`} variant="outlined" />}
                {result && <Chip size="small" label={`mode: ${result.mode}`} variant="outlined" />}
                {result && <ShiftChip shift={result.time_shift} />}
              </Box>
              {error && (
                <Alert severity="error" sx={{ mb: 1 }}>
                  {error}
                </Alert>
              )}
              <StoredResultNotice
                name={resultInputs?.output_name}
                resultId={resultIdentity?.resultId}
                kind="cross_correlation"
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
              {result && result.warnings.length > 0 && (
                <Alert severity="warning" sx={{ mb: 1 }}>
                  <Stack spacing={0.5}>
                    {result.warnings.map((w, i) => (
                      <Typography key={i} variant="body2">
                        {w}
                      </Typography>
                    ))}
                  </Stack>
                </Alert>
              )}
              {result && !result.corr.some(Number.isFinite) ? (
                <Alert severity="info">
                  No finite correlation values for these {result.n} lags.
                  {result.norm === 'variance' && ' Try normalization “none” to inspect the unscaled correlation.'}
                </Alert>
              ) : result ? (
                <>
                  <PlotlyChart workspaceKey={form.chart1} data={traces}
                    layout={{
                      xaxis: { title: { text: 'Time lag (s)' } },
                      yaxis: {
                        title: { text: result.norm === 'variance' ? 'Correlation (normalized)' : 'Correlation (counts²)' },
                      },
                      shapes: hasTimeShift
                        ? [
                            {
                              type: 'line',
                              xref: 'x',
                              x0: result.time_shift as number,
                              x1: result.time_shift as number,
                              yref: 'paper',
                              y0: 0,
                              y1: 1,
                              line: { color: 'rgba(148, 163, 184, 0.7)', width: 1, dash: 'dash' },
                            },
                          ]
                        : [],
                    }}
                  />
                  <Typography
                    variant="caption"
                    sx={{
                      color: "text.secondary",
                      display: 'block',
                      mt: 1
                    }}>
                    Positive shift means the first list lags the second.
                  </Typography>
                </>
              ) : (
                <Box sx={{ py: 10, textAlign: 'center' }}>
                  <Typography sx={{
                    color: "text.secondary"
                  }}>
                    Choose {pair.inputLabel} and compute their cross-correlation.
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

export default CrossCorrelationPage;
