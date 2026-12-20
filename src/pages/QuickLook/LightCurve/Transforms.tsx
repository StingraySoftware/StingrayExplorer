import { useEffect, useState } from 'react';
import { Alert, Button, Divider, LinearProgress, MenuItem, Stack, TextField, Typography } from '@mui/material';
import { useQueryClient } from '@tanstack/react-query';
import { useNavigate } from 'react-router';
import { apiClient } from '@/api/client';
import { captureBackendEpoch, isBackendEpochCurrent } from '@/api/backendEpoch';
import { jobApi } from '@/api/jobApi';
import { BACKGROUND_CANCELLED_MESSAGE, runBackgroundAnalysis } from '@/api/backgroundJobs';
import { useWorkspaceState } from '@/api/workspaceSession';
import { useAnalysisRunner } from '@/hooks/useAnalysisRunner';
import AnalysisResultIdentity from '@/components/analysis/AnalysisResultIdentity';
import LightcurveSelector from '@/components/analysis/LightcurveSelector';
import type { LightcurveSummary } from '@/api/lightcurveApi';
import { parseNumber, parsePositiveNumber } from '@/utils/numbers';
import { nameError } from '@/utils/derivedName';
import { selectForExport } from '@/utils/exportSelection';

import { correctionOptions } from './correctionOptions';

const methods = {
  trim: 'Trim by time',
  split: 'Split at gaps',
  shift: 'Shift times',
  epoch: 'Change reference epoch',
  join: 'Join observations',
  exposure: 'Correct exposure',
  subtract_background: 'Subtract background',
  baseline: 'Subtract baseline',
  impulse: 'Predict delayed response',
  relativistic: 'Predict two-peak response',
};
type Method = keyof typeof methods;
interface Product {
  name: string;
  result_id: string;
  n_bins: number;
  start: string;
  stop: string;
  mjdref: string;
  dt: number;
}
interface TransformResult {
  products: Product[];
  backend_session_id: string;
  method: Method;
  warnings: string[];
}
interface Props {
  name: string;
  id: string;
  dt: number;
  bins: number;
  disabled: boolean;
  curves?: LightcurveSummary[];
  onView: (name: string, id: string) => void;
}

const key = 'QuickLook/LightCurve/transform:';

export default function Transforms({ name, id, dt, bins, disabled, curves, onView }: Props) {
  const navigate = useNavigate();
  const client = useQueryClient();
  const [method, setMethod] = useWorkspaceState<Method>(key + 'method', 'trim');
  const [start, setStart] = useWorkspaceState(key + 'start', '');
  const [stop, setStop] = useWorkspaceState(key + 'stop', '');
  const [shift, setShift] = useWorkspaceState(key + 'shift', '');
  const [epoch, setEpoch] = useWorkspaceState(key + 'epoch', '');
  const [second, setSecond] = useWorkspaceState(key + 'selected:second', '');
  const [secondId, setSecondId] = useWorkspaceState(key + 'selected:secondId', '');
  const [minimum, setMinimum] = useWorkspaceState(key + 'minimum', '0.9');
  const [source, setSource] = useWorkspaceState(key + 'backgroundSource', 'columns');
  const [scale, setScale] = useWorkspaceState(key + 'scale', '1');
  const [smoothing, setSmoothing] = useWorkspaceState(key + 'smoothing', '100000');
  const [asymmetry, setAsymmetry] = useWorkspaceState(key + 'asymmetry', '0.01');
  const [iterations, setIterations] = useWorkspaceState(key + 'iterations', '10');
  const [delay, setDelay] = useWorkspaceState(key + 'delayBins', '1');
  const [width, setWidth] = useWorkspaceState(key + 'widthBins', '1');
  const [height, setHeight] = useWorkspaceState(key + 'intensity', '1');
  const [output, setOutput] = useWorkspaceState(key + 'output', '');
  const [cancelError, setCancelError] = useState('');
  const { result, resultIdentity, resultStatus, resultInputs, resultStale, running, error,
    runWithProgress, job, backendAvailable } = useAnalysisRunner<TransformResult>('Light curve transformation');
  useEffect(() => {
    if (result) void client.invalidateQueries({ queryKey: ['lightcurves'] });
  }, [result, client]);

  const low = parseNumber(start);
  const high = parseNumber(stop);
  const offset = parseNumber(shift);
  // Fractional MJDREFs need the exact decimal text, not a rounded JS number.
  const epochNumber = parseNumber(epoch);
  const mjdref = epochNumber === null ? null :
    Number.isSafeInteger(epochNumber) && epoch.trim() === String(epochNumber) ? epochNumber : epoch.trim();
  const badRange = low === null || high === null || high <= low;
  const lag = parseNumber(delay);
  const span = parsePositiveNumber(width);
  const intensity = parsePositiveNumber(height);
  const validLag = lag !== null && Number.isInteger(lag) && lag >= 0 && lag < 65536;
  const validSpan = span !== null && Number.isInteger(span) && span <= 65536;
  const fits = validLag && validSpan && lag + span <= Math.min(65536, bins);
  const rate = 1 / dt;
  const tutorialGrid = Number.isInteger(rate) && rate >= 2 && rate <= 256;
  const tutorialBins = 10 * rate + 1;
  const duplicate = second === name || secondId === id;
  const correction = correctionOptions(method, { minimum, source, scale, smoothing, asymmetry, iterations });
  const paired = method === 'join' || correction.paired;
  const pairReady = !paired || (!duplicate && !!secondId &&
    curves?.some(curve => curve.name === second && curve.result_id === secondId));
  const valid = method === 'trim' ? !badRange : method === 'shift' ? offset !== null :
    method === 'epoch' ? mjdref !== null :
    method === 'relativistic' ? tutorialGrid && tutorialBins <= bins :
    method === 'impulse' ? fits && intensity !== null : pairReady && correction.valid;
  const problem = nameError(output) || (method === 'split' && output.length > 61 ? 'Use at most 61 characters' : null);
  const enabled = backendAvailable && !disabled && !running && valid && !problem;
  const params = {
    method, name, expected_result_id: id, output_name: output,
    ...(method === 'trim' ? { start: low, stop: high } : {}),
    ...(method === 'shift' ? { offset } : {}),
    ...(method === 'epoch' ? { mjdref } : {}),
    ...(method === 'impulse' ? { delay_bins: lag, width_bins: span, intensity } : {}),
    ...correction.params,
    ...(paired ? { second_name: second, second_result_id: secondId } : {}),
  };
  const inputs = { operation: 'lightcurve_transform', ...params };
  function compute() {
    if (!enabled) return;
    setCancelError('');
    void runWithProgress(onJob => runBackgroundAnalysis<TransformResult>(
      () => apiClient.post<{ job_id: string }>('/api/lightcurve/transform', { ...params, background: true }),
      { onJob }
    ), inputs);
  }
  async function cancel() {
    if (!job) return;
    const generation = captureBackendEpoch();
    const response = await jobApi.cancelJob(job.id);
    if (!response.success && isBackendEpochCurrent(generation)) setCancelError(response.message);
  }

  return <Stack component="section" aria-label="Transform light curve" spacing={2}>
    <Divider />
    <Typography variant="h6">Transform light curve</Typography>
    <Typography variant="body2">Use the full stored curve {name}. The original stays unchanged.</Typography>
    <TextField select label="Transformation" size="small" value={method} onChange={e => setMethod(e.target.value as Method)}>
      {Object.entries(methods).map(([value, title]) => <MenuItem value={value} key={value}>{title}</MenuItem>)}
    </TextField>
    {method === 'trim' && <>
      <Stack direction={{ xs: 'column', sm: 'row' }} spacing={2}>
        <TextField label="Trim start (s)" size="small" value={start} onChange={e => setStart(e.target.value)}
          error={start !== '' && low === null} />
        <TextField label="Trim stop (s)" size="small" value={stop} onChange={e => setStop(e.target.value)}
          error={stop !== '' && badRange} />
      </Stack>
      <Typography variant="body2">Keep only complete bins inside both the requested interval and the observed good times.</Typography>
    </>}
    {method === 'split' && <Alert severity="info">
      Create one curve per continuous run of complete bins, up to 64. Names end in _01, _02 and so on.
    </Alert>}
    {method === 'shift' && <>
      <TextField label="Time shift (s)" size="small" value={shift} onChange={e => setShift(e.target.value)}
        error={shift !== '' && offset === null} />
      <Alert severity="warning">This changes physical times. The reference epoch stays fixed.</Alert>
    </>}
    {method === 'epoch' && <TextField label="New MJD reference" size="small" value={epoch}
      onChange={e => setEpoch(e.target.value)} error={epoch !== '' && mjdref === null}
      helperText="Preserve physical times by shifting the bin centres and GTIs to the new origin. Time system stays fixed." />}
    {method === 'exposure' && <>
      <TextField label="Minimum exposure fraction" size="small" value={minimum}
        onChange={e => setMinimum(e.target.value)} error={correction.errors.minimum}
        helperText="Choose 0 to 1. Zero exposure and rejected bins are always excluded." />
      <Typography variant="body2">Scale counts and standard errors once. Values already corrected on FITS import keep their scale.</Typography>
    </>}
    {method === 'subtract_background' && <>
      <TextField select label="Background source" size="small" value={source} onChange={e => setSource(e.target.value)}>
        <MenuItem value="columns">Stored background columns</MenuItem>
        <MenuItem value="curve">Separate light curve</MenuItem>
      </TextField>
      {correction.paired ? <TextField label="Background scale" size="small" value={scale}
        onChange={e => setScale(e.target.value)} error={correction.errors.scale}
        helperText="Multiply the independent background curve by this positive factor before subtraction." /> :
        <Alert severity="info">Uses bg_counts and bg_ratio. Assumes independent Poisson background counts with the same live exposure as the source.</Alert>}
    </>}
    {method === 'baseline' && <>
      <Stack direction={{ xs: 'column', sm: 'row' }} spacing={2}>
        <TextField label="Smoothing" size="small" value={smoothing} onChange={e => setSmoothing(e.target.value)}
          error={correction.errors.smoothing} helperText="Positive, up to 1e9" />
        <TextField label="Asymmetry" size="small" value={asymmetry} onChange={e => setAsymmetry(e.target.value)}
          error={correction.errors.asymmetry} helperText="Strictly between 0 and 1" />
        <TextField label="Iterations" size="small" value={iterations} onChange={e => setIterations(e.target.value)}
          error={correction.errors.iterations} helperText="Integer from 1 to 100" />
      </Stack>
      <Alert severity="warning">Fit each run of at least three bins separately. Errors exclude fit uncertainty and correlations introduced by detrending.</Alert>
    </>}
    {method === 'impulse' && <>
      <Typography variant="body2">
        Predict the delayed signal with a rectangular impulse response. Each contributing bin
        is multiplied by the same weight. Use 1 divided by the width for a moving average.
      </Typography>
      <Stack direction={{ xs: 'column', sm: 'row' }} spacing={2}>
        <TextField label="Delay (bins)" size="small" value={delay} onChange={e => setDelay(e.target.value)}
          error={!validLag} helperText={validLag ? `${lag * dt} s` : 'Whole bins, starting at zero'} />
        <TextField label="Width (bins)" size="small" value={width} onChange={e => setWidth(e.target.value)}
          error={!validSpan} helperText={validSpan ? `${span * dt} s` : 'At least one whole bin'} />
        <TextField label="Weight per bin" size="small" value={height} onChange={e => setHeight(e.target.value)}
          error={intensity === null} helperText={intensity !== null && validSpan
            ? `Total gain ${intensity * span}` : 'Use a positive weight'} />
      </Stack>
      {validLag && validSpan && !fits && <Alert severity="error">
        Delay plus width must fit within the curve and cannot exceed 65,536 bins.
      </Alert>}
      <Alert severity="info">
        Each continuous run must cover the whole response. The prediction starts once all
        contributing bins are observed. No photon noise is added. Overlapping predictions
        share measurement errors.
      </Alert>
    </>}
    {method === 'relativistic' && <>
      <Typography variant="body2">
        Use Stingray’s illustrative two-peak response with a primary peak at 3 s,
        a second at 4 s and a tail through 10 s. The gain depends on the bin width.
        No geometry is fitted and no photon noise is added.
      </Typography>
      {!tutorialGrid
        ? <Alert severity="error">Use a grid with 2 to 256 whole bins per second.</Alert>
        : <Alert severity={tutorialBins <= bins ? 'info' : 'error'}>
          Each uninterrupted run needs at least {tutorialBins} bins.
          Predictions begin after 10 s of observed history. Adjacent errors are correlated.
        </Alert>}
    </>}
    {paired && <>
      <LightcurveSelector label="Other light curve" value={second} expectedResultId={secondId}
        onChange={(value, resultId) => { setSecond(value); setSecondId(resultId ?? ''); }} />
      <Alert severity={duplicate ? 'warning' : 'info'}>{duplicate ? 'Choose a different light curve.' :
        correction.paired ? 'Both curves must have matching clocks, bin widths and observed bin centres.' :
        'Join disjoint observations with matching clocks, instruments, bin widths and errors. Gaps remain unfilled.'}</Alert>
    </>}
    <TextField label="Output curve name" size="small" value={output} onChange={e => setOutput(e.target.value)}
      error={Boolean(output && problem)} helperText={problem ?? 'Use a new name for each transformation.'} />
    <Button variant="outlined" disabled={!enabled} onClick={compute}>Apply transformation</Button>
    {running && <>
      <LinearProgress aria-label="Light curve transformation progress" />
      <Typography role="status">{job?.progress_message || 'Preparing light curves'}</Typography>
      {job && <Button onClick={() => void cancel()}>Cancel transformation</Button>}
      {cancelError && <Alert severity="warning">{cancelError}</Alert>}
    </>}
    {error && <Alert severity={error === BACKGROUND_CANCELLED_MESSAGE ? 'info' : 'error'}>{error}</Alert>}
    <AnalysisResultIdentity inputs={resultInputs} currentInputs={inputs} identity={resultIdentity}
      status={resultStatus} latestRequestCancelled={error === BACKGROUND_CANCELLED_MESSAGE} />
    {result?.warnings.map((message, index) => <Alert key={index} severity="warning">{message}</Alert>)}
    {result?.products.map(product => {
      const current = backendAvailable && !resultStale &&
        curves?.some(curve => curve.name === product.name && curve.result_id === product.result_id);
      return <Stack key={product.result_id} direction={{ xs: 'column', sm: 'row' }} spacing={1}>
        <Typography variant="body2" sx={{ flex: 1, overflowWrap: 'anywhere' }}>
          {product.name} · {product.n_bins.toLocaleString()} bins · centres {product.start} to {product.stop} s
          · MJDREF {product.mjdref}
        </Typography>
        <Button size="small" disabled={!current || disabled || running} onClick={() => onView(product.name, product.result_id)}>
          View {product.name}
        </Button>
        <Button size="small" disabled={!current} onClick={() => {
          selectForExport({ object_type: 'lightcurve', name: product.name, result_id: product.result_id,
            backend_session_id: result.backend_session_id });
          navigate('/utilities/io');
        }}>Export {product.name}</Button>
      </Stack>;
    })}
  </Stack>;
}
