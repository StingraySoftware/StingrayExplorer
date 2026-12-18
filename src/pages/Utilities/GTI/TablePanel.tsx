import { useMemo, useState } from 'react';
import { Alert, Box, Button, Divider, MenuItem, Paper, Stack, TextField, Typography } from '@mui/material';
import { captureBackendEpoch, isBackendEpochCurrent } from '@/api/backendEpoch';
import { gtiTables, type GtiTable, type GtiTimeReference } from '@/api/gtiApi';
import { useWorkspaceState } from '@/api/workspaceSession';
import LightcurveSelector from '@/components/analysis/LightcurveSelector';
import { ProvenancePanel, UtilityWarnings } from '@/components/utilities/UtilityResult';
import { useAnalysisRunner } from '@/hooks/useAnalysisRunner';
import { edgeFilter, thresholds } from './tableInputs';
import {
  GtiRowsField, type InspectedGtiRows, IntervalResult, parseStrictGtis, rowsToText,
  RunButton, RunnerError, TimeReferenceControl,
} from './GtiCommon';

const prefix = 'Utilities/GTI/Table:';
const filters = [{ name: 'GTI table', extensions: ['csv'] }];
type Mode = 'curve' | 'rows' | 'csv';

export default function TablePanel({ inspectedRows }: { inspectedRows: InspectedGtiRows | null }) {
  const [mode, setMode] = useWorkspaceState<Mode>(prefix + 'mode', 'curve');
  const [curve, setCurve] = useWorkspaceState(prefix + 'curve', '');
  const [id, setId] = useWorkspaceState(prefix + 'id', '');
  const [quantity, setQuantity] = useWorkspaceState<'counts' | 'rate'>(prefix + 'quantity', 'rate');
  const [low, setLow] = useWorkspaceState(prefix + 'minimum', '');
  const [high, setHigh] = useWorkspaceState(prefix + 'maximum', '');
  const [start, setStart] = useWorkspaceState(prefix + 'start', '0');
  const [stop, setStop] = useWorkspaceState(prefix + 'stop', '0');
  const [length, setLength] = useWorkspaceState(prefix + 'length', '0');
  const [rows, setRows] = useWorkspaceState(prefix + 'rows', '');
  const [basis, setBasis] = useWorkspaceState<GtiTimeReference>(prefix + 'basis', 'absolute_mission_time');
  const [plain, setPlain] = useWorkspaceState<GtiTimeReference | ''>(prefix + 'plain', '');
  const runner = useAnalysisRunner<GtiTable>('GTI table');
  const [fileBusy, setFileBusy] = useState(false);
  const [notice, setNotice] = useState<{ severity: 'success' | 'warning' | 'error'; message: string } | null>(null);
  const { result } = runner;
  const parsed = useMemo(() => parseStrictGtis(rows), [rows]);
  const limits = thresholds(low, high);
  const edges = edgeFilter(start, stop, length);
  const busy = fileBusy || runner.running || !runner.backendAvailable;
  const canCompute = !!edges && (mode === 'rows' ? !!parsed.rows : !!(curve && id && limits));

  function compute() {
    if (!edges || !canCompute || busy) return;
    setNotice(null);
    if (mode === 'curve' && limits) {
      const request = { name: curve, expected_result_id: id, quantity, ...limits, ...edges };
      void runner.run(() => gtiTables.condition(request), request);
    } else if (mode === 'rows' && parsed.rows) {
      const gtis = parsed.rows;
      void runner.run(() => gtiTables.filter(gtis, basis, edges));
    }
  }

  async function fileAction(save: boolean) {
    if (busy) return;
    const epoch = captureBackendEpoch();
    setNotice(null);
    setFileBusy(true);
    try {
      if (!window.electronAPI) throw new Error('The native file picker is unavailable.');
      if (save && result) {
        const file = await window.electronAPI.saveGrantedFile({
          title: 'Export GTI table', defaultPath: 'intervals.csv', filters,
        });
        if (!file || !isBackendEpochCurrent(epoch)) return;
        const response = await gtiTables.save(file, result);
        if (!isBackendEpochCurrent(epoch)) return;
        if (!response.success || !response.data?.verified) throw new Error(response.message);
        const { interval_count: count, warnings } = response.data;
        setNotice({ severity: warnings.length ? 'warning' : 'success',
          message: [`Verified ${count} exported intervals.`, ...warnings].join(' ') });
      } else if (!save) {
        const [file] = await window.electronAPI.openGrantedFile({ title: 'Import GTI table', filters }) ?? [];
        if (!file || !isBackendEpochCurrent(epoch)) return;
        await runner.run(() => gtiTables.load(file, plain || undefined));
      }
    } catch (error) {
      setNotice({ severity: 'error', message: error instanceof Error ? error.message : String(error) });
    } finally {
      setFileBusy(false);
    }
  }

  const meta = result?.metadata;
  const condition = meta?.condition;
  return <Box sx={{ display: 'grid', gridTemplateColumns: { xs: '1fr', md: '320px minmax(0, 1fr)' }, gap: 2 }}>
    <Paper variant="outlined" sx={{ p: 2 }}>
      <Stack spacing={2} component="fieldset" disabled={busy} sx={{ border: 0, m: 0, p: 0, minWidth: 0 }}>
        <TextField select label="Interval source" size="small" value={mode} disabled={busy}
          onChange={event => setMode(event.target.value as Mode)}>
          <MenuItem value="curve">Light curve condition</MenuItem>
          <MenuItem value="rows">Manual or inspected rows</MenuItem>
          <MenuItem value="csv">Import CSV</MenuItem>
        </TextField>
        {mode === 'curve' && <>
          <LightcurveSelector label="Condition light curve" value={curve} expectedResultId={id}
            onChange={(name, identity) => { setCurve(name); setId(identity ?? ''); }} />
          <TextField select label="Bin quantity" size="small" value={quantity} disabled={busy}
            onChange={event => setQuantity(event.target.value as 'rate' | 'counts')}>
            <MenuItem value="rate">Rate (counts/s)</MenuItem>
            <MenuItem value="counts">Counts per bin</MenuItem>
          </TextField>
          <TextField label="Minimum (inclusive)" size="small" value={low} onChange={e => setLow(e.target.value)} />
          <TextField label="Maximum (exclusive)" size="small" value={high} onChange={e => setHigh(e.target.value)}
            helperText="Set one or both bounds. Only fully exposed bins qualify." />
          {(low || high) && !limits && <Alert severity="warning">Enter finite bounds in increasing order.</Alert>}
        </>}
        {mode === 'rows' && <>
          <GtiRowsField label="Table input GTIs" value={rows} onChange={setRows} error={parsed.error} />
          <TimeReferenceControl value={basis} onChange={setBasis} disabled={busy} />
          {inspectedRows && <Button onClick={() => {
            setRows(inspectedRows.rows);
            setBasis('absolute_mission_time');
          }}>Use rows from {inspectedRows.sourceName}</Button>}
        </>}
        {mode === 'csv' ? <>
          <Typography variant="body2">Choose a UTF-8 START,STOP table in seconds, up to 1 MiB and 10,000 rows.
            Tables exported here carry their own time reference.</Typography>
          <TextField select label="Plain CSV time reference" size="small" value={plain} disabled={busy}
            onChange={e => setPlain(e.target.value as GtiTimeReference | '')}>
            <MenuItem value="">Require embedded metadata</MenuItem>
            <MenuItem value="absolute_mission_time">Absolute mission time</MenuItem>
            <MenuItem value="relative_seconds">Relative seconds</MenuItem>
          </TextField>
          <Button variant="contained" disabled={busy} onClick={() => void fileAction(false)}>Import GTI CSV</Button>
        </> : <>
          <Divider />
          <Typography variant="body2">Trim each interval first, then discard intervals shorter than the minimum.</Typography>
          <TextField size="small" label="Trim start (s)" value={start} onChange={e => setStart(e.target.value)} />
          <TextField size="small" label="Trim stop (s)" value={stop} onChange={e => setStop(e.target.value)} />
          <TextField size="small" label="Minimum duration (s)" value={length} onChange={e => setLength(e.target.value)} />
          {!edges && <Alert severity="warning">Durations must be finite and nonnegative.</Alert>}
          <RunButton label="Create GTI table" running={runner.running} disabled={busy || !canCompute} onClick={compute} />
        </>}
        {notice && <Alert severity={notice.severity}>{notice.message}</Alert>}
      </Stack>
    </Paper>
    <Stack spacing={2}>
      <RunnerError error={runner.error} warnings={runner.warnings} />
      {result ? <>
        <Typography variant="h6">Last completed table</Typography>
        {runner.resultStale ? <Alert severity="info">
          Read-only GTI snapshot. Export uses these recorded rows without reading the source again.
        </Alert> : runner.resultStatus === 'previous' &&
          <Alert severity="warning">This table is from an earlier calculation.</Alert>}
        {condition && <Typography>{condition.name} · {condition.quantity} in [{condition.minimum ?? '−∞'}, {condition.maximum ?? '∞'})</Typography>}
        <Typography variant="body2">MJDREF {meta?.mjdref ?? 'unspecified'} · {meta?.timesys ?? 'time system unspecified'} · {meta?.timeref ?? 'reference position unspecified'}</Typography>
        <UtilityWarnings warnings={result.warnings} />
        <Stack direction="row" spacing={1}>
          <Button variant="outlined" disabled={busy}
            onClick={() => void fileAction(true)}>Export GTI CSV</Button>
          <Button disabled={busy || runner.resultStale} onClick={() => {
            setRows(rowsToText(result.intervals)); setBasis(result.time_reference); setMode('rows');
          }}>Copy result to table input</Button>
        </Stack>
        <IntervalResult title="GTI table" payload={result} timeReference={result.time_reference} />
        <ProvenancePanel provenance={result.provenance} />
      </> : <Alert severity="info">Select a stored curve or enter intervals. The table keeps gaps in the observation.</Alert>}
    </Stack>
  </Box>;
}
