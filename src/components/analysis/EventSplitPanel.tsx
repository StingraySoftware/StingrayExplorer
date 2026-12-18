import { useEffect, useState } from 'react';
import { Alert, Button, LinearProgress, MenuItem, Stack, TextField, Typography } from '@mui/material';
import { useQueryClient } from '@tanstack/react-query';
import { apiClient } from '@/api/client';
import { jobApi } from '@/api/jobApi';
import { captureBackendEpoch, isBackendEpochCurrent } from '@/api/backendEpoch';
import { BACKGROUND_CANCELLED_MESSAGE, runBackgroundAnalysis } from '@/api/backgroundJobs';
import { useWorkspaceState } from '@/api/workspaceSession';
import { useAnalysisRunner } from '@/hooks/useAnalysisRunner';
import { EVENT_LISTS_QUERY_KEY, useEventLists } from '@/hooks/useEventLists';
import { nameError } from '@/utils/derivedName';
import { parsePositiveNumber } from '@/utils/numbers';
import AnalysisResultIdentity from './AnalysisResultIdentity';
import EventListSelector from './EventListSelector';

const key = 'DataIngestion/DerivedEventLists/split:';
const methods = { detector: 'Detector ID', gti: 'Each stored GTI', time: 'Fixed time windows' };
type Method = keyof typeof methods;
interface EventSplit {
  source_dataset_id: string;
  method: Method;
  warnings: string[];
  products: { name: string; dataset_id: string; n_events: number;
    detector_id?: number; start_s?: string; stop_s?: string }[];
}

export default function EventSplitPanel({ onCreated }: { onCreated?: () => void }) {
  const client = useQueryClient();
  const { data } = useEventLists();
  const [name, setName] = useWorkspaceState(key + 'eventList', '');
  const [id, setId] = useWorkspaceState(key + 'datasetId', '');
  const [method, setMethod] = useWorkspaceState<Method>(key + 'method', 'gti');
  const [duration, setDuration] = useWorkspaceState(key + 'duration', '16');
  const [prefix, setPrefix] = useWorkspaceState(key + 'prefix', '');
  const [cancelError, setCancelError] = useState('');
  const { result, resultIdentity, resultStatus, resultInputs, resultStale, running, error,
    runWithProgress, job, backendAvailable } = useAnalysisRunner<EventSplit>('Event list split');
  useEffect(() => {
    if (result && !resultStale) {
      void client.invalidateQueries({ queryKey: EVENT_LISTS_QUERY_KEY });
      onCreated?.();
    }
  }, [result, resultStale, client, onCreated]);

  const source = data?.find(row => row.name === name && row.dataset_id === id);
  const seconds = parsePositiveNumber(duration);
  const missing = method === 'detector' ? source?.has_detector_id === false : source?.gti_count === 0;
  const problem = nameError(prefix) || (prefix.length > 61 ? 'Use at most 61 characters' : null) ||
    (data?.some(row => row.name === prefix + '_01') ? 'The first output name is in use' : null);
  const enabled = backendAvailable && !running && source && id && !missing && !problem &&
    (method !== 'time' || seconds !== null);
  const request = { method, event_list_name: name, expected_dataset_id: id, prefix,
    ...(method === 'time' ? { duration: seconds } : {}) };
  const inputs = { operation: 'event_split', ...request };

  function split() {
    if (!enabled) return;
    setCancelError('');
    void runWithProgress(onJob => runBackgroundAnalysis<EventSplit>(
      () => apiClient.post<{ job_id: string }>('/api/data/derived/split', { ...request, background: true }),
      { onJob }
    ), inputs);
  }

  async function cancel() {
    if (!job) return;
    const epoch = captureBackendEpoch();
    const response = await jobApi.cancelJob(job.id);
    if (!response.success && isBackendEpochCurrent(epoch)) setCancelError(response.message);
  }

  return <Stack component="section" aria-label="Split event list" spacing={2}>
    <EventListSelector label="Observation to split" value={name} onChange={value => {
      setName(value); if (!value) setId('');
    }} expectedDatasetId={id} onDatasetIdChange={setId} disabled={running} />
    <TextField select size="small" label="Split by" value={method} onChange={e => setMethod(e.target.value as Method)}>
      {Object.entries(methods).map(([m, label]) => <MenuItem key={m} value={m}>{label}</MenuItem>)}
    </TextField>
    {method === 'time' && <TextField label="Window duration (s)" size="small" value={duration}
      error={!seconds} onChange={e => setDuration(e.target.value)} helperText="Windows start at the first GTI and retain the final partial window." />}
    <Typography variant="body2">{method === 'detector'
      ? 'Keep every photon and the stored exposure. Outputs follow increasing detector ID.'
      : 'Include the start and exclude the stop of each window. Keep gaps and intervals with exposure but no photons.'}</Typography>
    {missing && <Alert severity="warning">{method === 'detector'
      ? 'This observation has no detector IDs.' : 'This operation requires stored GTIs.'}</Alert>}
    <TextField label="Event list prefix" value={prefix} size="small" onChange={e => setPrefix(e.target.value)}
      error={!!(prefix && problem)}
      helperText={problem ?? 'Up to 64 new lists ending in _01, _02 and so on. If any name is taken, no lists are created.'} />
    <Button variant="contained" disabled={!enabled} onClick={split}>Split event list</Button>
    {running && <>
      <LinearProgress aria-label="Event split progress" />
      <Typography role="status">{job?.progress_message || 'Preparing event lists'}</Typography>
      {job && <Button onClick={() => void cancel()}>Cancel event split</Button>}
      {cancelError && <Alert severity="warning">{cancelError}</Alert>}
    </>}
    {error && <Alert severity={error === BACKGROUND_CANCELLED_MESSAGE ? 'info' : 'error'}>{error}</Alert>}
    <AnalysisResultIdentity inputs={resultInputs} currentInputs={inputs} identity={resultIdentity}
      status={resultStatus} latestRequestCancelled={error === BACKGROUND_CANCELLED_MESSAGE} />
    {result?.warnings.map((message, index) => <Alert key={index} severity="warning">{message}</Alert>)}
    {result?.products.map(product => <Typography variant="body2" key={product.dataset_id}>
      {product.name} · {product.n_events.toLocaleString()} events · {product.detector_id !== undefined
        ? 'detector ' + product.detector_id : `[${product.start_s}, ${product.stop_s}) s`}
    </Typography>)}
  </Stack>;
}
