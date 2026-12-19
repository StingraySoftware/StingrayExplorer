import { useEventJob } from '@/hooks/useTimingJob';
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
  FormControl,
  FormControlLabel,
  Grid,
  InputLabel,
  MenuItem,
  Select,
  Stack,
  Switch,
  TextField,
  Typography,
} from '@mui/material';
import PlayArrowIcon from '@mui/icons-material/PlayArrow';
import type { Data } from 'plotly.js';
import PageTemplate from '@/components/common/PageTemplate';
import PlotlyChart from '@/components/plots/PlotlyChart';
import EventListSelector from '@/components/analysis/EventListSelector';
import EventSelectionField from '@/components/analysis/EventSelectionField';
import { useEventListInput } from '@/hooks/useEventListInput';
import { useEventSelection } from '@/hooks/useEventSelection';
import AnalysisResultIdentity from '@/components/analysis/AnalysisResultIdentity';
import { useAnalysisRunner } from '@/hooks/useAnalysisRunner';
import { StoreAsField, StoredResultNotice, storeAsError, storeAsParam } from '@/components/analysis/StoredResult';
import { varenergyApi, ExcessVarianceData } from '@/api/varenergyApi';
import { parsePositiveNumber } from '@/utils/numbers';

const form = quickLookFields.ExcessVarianceSpectrum;

const NORMALIZATION_OPTIONS = ['fvar', 'none'] as const;

/**
 * Positive-integer parser for the band-count field. `src/utils/numbers.ts`
 * only exposes `parsePositiveNumber`/`parseNumber` (no integer variant), so
 * this small helper lives locally rather than widening a shared module.
 */
function parsePositiveInteger(value: string): number | null {
  if (value.trim() === '') return null;
  const n = Number(value);
  return Number.isFinite(n) && Number.isInteger(n) && n > 0 ? n : null;
}

const ExcessVarianceSpectrumPage: React.FC = () => {
  const { eventList, selector, identity } = useEventListInput(form);
  const { draft: selectionDraft, setDraft: setSelectionDraft, selection, error: selectionError } =
    useEventSelection(form.selection, { spectral: false });
  // Keep the original default. Usable bin widths depend on the observation.
  const [binTime, setBinTime] = useWorkspaceState(form.binTime, '0.1');
  const [energyMin, setEnergyMin] = useWorkspaceState(form.energyMin, '0.5');
  const [energyMax, setEnergyMax] = useWorkspaceState(form.energyMax, '10');
  const [nBands, setNBands] = useWorkspaceState(form.nBands, '5');
  const [logBands, setLogBands] = useWorkspaceState(form.logBands, false);
  const [normalization, setNormalization] = useWorkspaceState<'fvar' | 'none'>(form.normalization, 'fvar');
  const [outputName, setOutputName] = useWorkspaceState(form.outputName, '');

  const {
    result,
    running,
    error,
    runWithProgress, job,
    resultInputs,
    resultIdentity,
    resultStatus,
    backendAvailable,
    resultStale,
  } = useAnalysisRunner<ExcessVarianceData>(
    'Excess Variance Spectrum'
  );
  const analysisJob = useEventJob<ExcessVarianceData>('varenergy/excess-variance', running, job);

  const binTimeNum = parsePositiveNumber(binTime);
  const energyMinNum = parsePositiveNumber(energyMin);
  const energyMaxNum = parsePositiveNumber(energyMax);
  const nBandsNum = parsePositiveInteger(nBands);

  const energyMinInvalid = energyMin !== '' && energyMinNum === null;
  const energyMaxInvalid = energyMax !== '' && energyMaxNum === null;
  const energyRangeInverted =
    energyMinNum !== null && energyMaxNum !== null && energyMaxNum <= energyMinNum;
  const energyRangeValid =
    energyMinNum !== null && energyMaxNum !== null && !energyRangeInverted;

  const nBandsInvalid = nBands !== '' && (nBandsNum === null || nBandsNum < 2);

  const currentInputs = {
    ...storeAsParam(outputName),
    operation: 'excess_variance_spectrum',
    event_list_name: eventList, ...identity,
    ...(selection ? { selection } : {}),
    bin_time: binTimeNum,
    energy_min: energyMinNum,
    energy_max: energyMaxNum,
    n_bands: nBandsNum,
    log_bands: logBands,
    normalization,
  };

  const canRun = selectionError === null &&
    storeAsError(outputName) === null &&
    backendAvailable &&
    eventList !== '' &&
    binTimeNum !== null &&
    energyRangeValid &&
    nBandsNum !== null &&
    nBandsNum >= 2 &&
    !running;

  const energyHelperText = (invalid: boolean): string => {
    if (invalid) return 'Must be a positive number';
    if (energyRangeInverted) return 'E max must be > E min';
    return ' ';
  };

  const handleRun = (): void => {
    if (!canRun) return;
    if (binTimeNum === null || !energyRangeValid || nBandsNum === null || nBandsNum < 2) return;
    const parameters = {
      ...storeAsParam(outputName),
      event_list_name: eventList, ...identity,
      ...(selection ? { selection } : {}),
      bin_time: binTimeNum,
      energy_min: energyMinNum as number,
      energy_max: energyMaxNum as number,
      n_bands: nBandsNum,
      log_bands: logBands,
      normalization,
    };
    void runWithProgress(
      analysisJob.execute(parameters, () => varenergyApi.excessVariance(parameters)),
      { operation: 'excess_variance_spectrum', ...parameters }
    );
  };

  // Filter nulls for the empty-result check only; the raw arrays (which may
  // contain nulls) are still passed straight through to Plotly below.
  const finiteSpectrum = result ? result.spectrum.filter((v): v is number => v !== null) : [];
  const allNull = result !== null && result.spectrum.length > 0 && finiteSpectrum.length === 0;

  const traces: Data[] = result
    ? [
        {
          x: result.energy,
          y: result.spectrum,
          type: 'scattergl',
          mode: 'markers',
          marker: { size: 7 },
          error_y: { type: 'data', array: result.spectrum_error, visible: true },
        } as Data,
      ]
    : [];

  const yAxisTitle = result?.normalization === 'fvar' ? 'F_var' : 'Excess variance (counts²)';

  return (
    <PageTemplate
      title="Excess Variance Spectrum"
      description="Compute excess variance as a function of energy"
      category="Energy Dependent Analysis"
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
                <EventListSelector label="Event list" {...selector} />
                <EventSelectionField
                  eventListName={eventList}
                  value={selectionDraft}
                  onChange={setSelectionDraft}
                  spectral={false}
                />
                <TextField
                  label="Time bin dt (s)"
                  size="small"
                  value={binTime}
                  onChange={(e) => setBinTime(e.target.value)}
                  error={binTime !== '' && binTimeNum === null}
                  helperText={
                    binTime !== '' && binTimeNum === null
                      ? 'Must be a positive number'
                      : 'Use at least two fully exposed bins. Short bins can leave too few counts.'
                  }
                />
                <Box sx={{ display: 'flex', gap: 1 }}>
                  <TextField
                    label="Energy min (keV)"
                    size="small"
                    value={energyMin}
                    onChange={(e) => setEnergyMin(e.target.value)}
                    error={energyMinInvalid || energyRangeInverted}
                    helperText={energyHelperText(energyMinInvalid)}
                  />
                  <TextField
                    label="Energy max (keV)"
                    size="small"
                    value={energyMax}
                    onChange={(e) => setEnergyMax(e.target.value)}
                    error={energyMaxInvalid || energyRangeInverted}
                    helperText={energyHelperText(energyMaxInvalid)}
                  />
                </Box>
                <TextField
                  label="Number of bands"
                  size="small"
                  value={nBands}
                  onChange={(e) => setNBands(e.target.value)}
                  error={nBandsInvalid}
                  helperText={nBandsInvalid ? 'Must be an integer ≥ 2' : ' '}
                />
                <FormControlLabel
                  control={
                    <Switch
                      size="small"
                      checked={logBands}
                      onChange={(e) => setLogBands(e.target.checked)}
                    />
                  }
                  label="Log-spaced energy bands"
                />
                <FormControl size="small" fullWidth>
                  <InputLabel id="evs-normalization-label">Normalization</InputLabel>
                  <Select
                    labelId="evs-normalization-label"
                    label="Normalization"
                    value={normalization}
                    onChange={(e) => setNormalization(e.target.value as 'fvar' | 'none')}
                  >
                    {NORMALIZATION_OPTIONS.map((n) => (
                      <MenuItem key={n} value={n}>
                        {n}
                      </MenuItem>
                    ))}
                  </Select>
                </FormControl>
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
                {result && (
                  <>
                    <Chip
                      size="small"
                      label={`normalization: ${result.normalization}`}
                      variant="outlined"
                    />
                    <Chip size="small" label={`n bands: ${result.energy.length}`} variant="outlined" />
                  </>
                )}
              </Box>
              <StoredResultNotice
                name={resultInputs?.output_name}
                resultId={resultIdentity?.resultId}
                kind="excess_variance_spectrum"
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
              {error && (
                <Alert severity="error" sx={{ mb: 1 }}>
                  {error}
                </Alert>
              )}
              {result && result.warnings.length > 0 && (
                <Alert severity="warning" variant={allNull ? 'filled' : 'standard'} sx={{ mb: 1 }}>
                  <Stack spacing={0.5}>
                    {result.warnings.map((w, i) => (
                      <Typography key={i} variant="body2">
                        {w}
                      </Typography>
                    ))}
                  </Stack>
                </Alert>
              )}
              {result ? (
                allNull ? (
                  <Box role="status" sx={{ py: 4, textAlign: 'center' }}>
                    <Typography>
                      {result.normalization === 'fvar'
                        ? 'No finite fractional rms values. Select none and recompute to inspect the signed excess variance in counts squared.'
                        : 'No finite excess variance values. Check the selected energy range and good times.'}
                    </Typography>
                  </Box>
                ) : (
                  <Box component="section" aria-label={result.normalization === 'fvar'
                    ? 'Fractional rms by energy' : 'Excess variance by energy in counts squared'}>
                    <PlotlyChart workspaceKey={form.chart1} data={traces}
                      layout={{
                        xaxis: { title: { text: 'Energy (keV)' } },
                        yaxis: { title: { text: yAxisTitle } },
                      }}
                    />
                  </Box>
                )
              ) : (
                <Box sx={{ py: 10, textAlign: 'center' }}>
                  <Typography sx={{
                    color: "text.secondary"
                  }}>
                    Choose an event list and compute its excess variance spectrum.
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

export default ExcessVarianceSpectrumPage;
