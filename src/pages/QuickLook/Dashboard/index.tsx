import { useState } from 'react';
import { Alert, Box, Button, Checkbox, FormControlLabel, LinearProgress, MenuItem,
  Paper, Stack, TextField, Typography } from '@mui/material';
import { captureBackendEpoch, isBackendEpochCurrent } from '@/api/backendEpoch';
import { runBackgroundAnalysis } from '@/api/backgroundJobs';
import { dashboardApi, panelLabels, type DashboardConfig, type DashboardReport,
  type Observation, type Panel } from '@/api/dashboardApi';
import { jobApi } from '@/api/jobApi';
import type { PowerNorm } from '@/api/spectrumApi';
import { readWorkspaceField, useWorkspaceState } from '@/api/workspaceSession';
import EventSelectionField from '@/components/analysis/EventSelectionField';
import PageTemplate from '@/components/common/PageTemplate';
import { useAnalysisRunner } from '@/hooks/useAnalysisRunner';
import { useEventLists } from '@/hooks/useEventLists';
import { useEventSelection } from '@/hooks/useEventSelection';
import { selectionToDraft } from '@/utils/eventSelection';
import { parsePositiveNumber } from '@/utils/numbers';
import Report from './Report';

const prefix = 'QuickLook/Dashboard:';
const choices = Object.keys(panelLabels) as Panel[];
const filters = [{ name: 'JSON', extensions: ['json'] }];

// A configuration read is itself a tracked workspace request. Compare just
// the draft it would overwrite, including object identity after a restore.
export function captureDashboardDraft() {
  const keys = ['panels', 'dt', 'segment', 'norm', 'columns', 'selection'];
  const original = keys.map(key => readWorkspaceField(prefix + key));
  return () => keys.every((key, index) => Object.is(original[index], readWorkspaceField(prefix + key)));
}

export default function Dashboard() {
  const sources = useEventLists();
  const [selected, setSelected] = useWorkspaceState<Observation[]>(prefix + 'selected', []);
  const [panels, setPanels] = useWorkspaceState<Panel[]>(prefix + 'panels', choices);
  const [dtText, setDt] = useWorkspaceState(prefix + 'dt', '0.125');
  const [segmentText, setSegment] = useWorkspaceState(prefix + 'segment', '4');
  const [norm, setNorm] = useWorkspaceState<PowerNorm>(prefix + 'norm', 'leahy');
  const [columns, setColumns] = useWorkspaceState(prefix + 'columns', 2);
  const selection = useEventSelection(prefix + 'selection');
  const runner = useAnalysisRunner<DashboardReport>('QuickLook dashboard');
  const [notice, setNotice] = useState<{ message: string; severity: 'success' | 'error' | 'warning' } | null>(null);
  const [fileBusy, setFileBusy] = useState(false);
  const dt = parsePositiveNumber(dtText);
  const segment = parsePositiveNumber(segmentText);
  const averaged = panels.includes('averaged_power');
  const invalidSegment = averaged && (!segment || (dt && segment / dt < 3));
  const config: DashboardConfig | null = dt && !invalidSegment && !selection.error && panels.length ? {
    version: 1, panels, layout: { columns },
    analysis: { dt, norm, ...(averaged && segment ? { segment_size: segment } : {}),
      ...(selection.selection ? { selection: selection.selection } : {}) },
  } : null;
  const busy = fileBusy || runner.running || !runner.backendAvailable;
  const missing = selected.filter(item => !sources.data?.some(row =>
    row.name === item.name && row.dataset_id === item.dataset_id));
  const toggle = (item: Observation, checked: boolean) => {
    setSelected(previous => {
      const rest = previous.filter(source => source.name !== item.name);
      return checked ? [...rest, item] : rest;
    });
  };

  async function fileAction(action: 'load' | 'save' | 'report' | 'replay') {
    const epoch = captureBackendEpoch();
    const draftCurrent = captureDashboardDraft();
    setNotice(null);
    setFileBusy(true);
    try {
      if (!window.electronAPI) throw new Error('The native file picker is unavailable.');
      if (action === 'load') {
        const [file] = await window.electronAPI.openGrantedFile({ title: 'Open dashboard configuration', filters }) ?? [];
        if (!file || !isBackendEpochCurrent(epoch)) return;
        const response = await dashboardApi.load(file);
        if (!response.success || !response.data) throw new Error(response.message);
        if (!isBackendEpochCurrent(epoch) || !draftCurrent()) {
          throw new Error('The workspace changed. Your current settings have been kept.');
        }
        const { layout, panels, analysis } = response.data;
        setPanels(panels);
        setColumns(layout.columns);
        setNorm(analysis.norm);
        setDt(String(analysis.dt));
        setSegment(String(analysis.segment_size ?? 4));
        selection.setDraft(selectionToDraft(analysis.selection));
        setNotice({ message: 'Configuration loaded. Observation choices kept.', severity: 'success' });
      } else if (action === 'replay') {
        if (!runner.result) return;
        const file = await window.electronAPI.saveGrantedFile({
          title: 'Export Python replay', defaultPath: 'replay.py',
          filters: [{ name: 'Python', extensions: ['py'] }],
        });
        if (!file || !isBackendEpochCurrent(epoch)) return;
        const response = await dashboardApi.replay(file, runner.result);
        if (!response.success) throw new Error(response.message);
        setNotice({ message: [response.message, ...(response.warnings ?? [])].join(' '),
          severity: response.warnings?.length ? 'warning' : 'success' });
      } else {
        const document = action === 'report' ? runner.result : config;
        if (!document) return;
        const file = await window.electronAPI.saveGrantedFile({
          title: action === 'report' ? 'Export dashboard report' : 'Save dashboard configuration',
          defaultPath: action === 'report' ? 'quicklook-report.json' : 'quicklook.json', filters,
        });
        if (!file || !isBackendEpochCurrent(epoch)) return;
        const response = await dashboardApi.save(file, document);
        if (!response.success) throw new Error(response.message);
        setNotice({ message: [response.message, ...(response.warnings ?? [])].join(' '),
          severity: response.warnings?.length ? 'warning' : 'success' });
      }
    } catch (error) {
      setNotice({ severity: 'error', message: error instanceof Error ? error.message : String(error) });
    } finally {
      setFileBusy(false);
    }
  }

  const run = () => {
    if (!config || busy || !selected.length) return;
    setNotice(null);
    void runner.runWithProgress(onJob => runBackgroundAnalysis<DashboardReport>(
      () => dashboardApi.run(config, selected), { onJob }
    ), { config, observations: selected });
  };
  const cancel = async (id: string) => {
    const response = await jobApi.cancelJob(id);
    if (!response.success) setNotice({ severity: 'error', message: response.message });
  };

  return <PageTemplate title="QuickLook dashboard" status="ready" category="QuickLook Analysis"
    description="Compare observations with the same settings. Save the layout and analysis choices separately from the input files.">
    <Stack spacing={2}>
      <Paper variant="outlined" sx={{ p: 2 }}>
        <Stack spacing={2}>
          <Stack direction="row" spacing={1} useFlexGap sx={{ alignItems: 'center', flexWrap: 'wrap' }}>
            <Typography variant="h6" sx={{ mr: 'auto' }}>Panels and layout</Typography>
            <Button disabled={busy} onClick={() => void fileAction('load')}>Open configuration</Button>
            <Button disabled={busy || !config} onClick={() => void fileAction('save')}>Save configuration</Button>
          </Stack>
          <Stack direction="row" useFlexGap sx={{ flexWrap: 'wrap' }}>
            {choices.map(key => <FormControlLabel key={key} label={panelLabels[key]} control={
              <Checkbox checked={panels.includes(key)} disabled={fileBusy} onChange={(_, checked) =>
                setPanels(previous => checked ? [...previous, key] : previous.filter(item => item !== key))} />
            } />)}
          </Stack>
          {!panels.length && <Alert severity="info">Select at least one panel.</Alert>}
          <Box sx={{ display: 'grid', gap: 2, gridTemplateColumns: 'repeat(auto-fit, minmax(170px, 1fr))' }}>
            <TextField size="small" label="Time bin dt (s)" value={dtText} disabled={fileBusy}
              onChange={e => setDt(e.target.value)} error={!dt} helperText={!dt && 'Enter a positive number'} />
            {averaged && <TextField size="small" label="Segment size (s)" value={segmentText} disabled={fileBusy}
              onChange={e => setSegment(e.target.value)} error={Boolean(invalidSegment)}
              helperText={invalidSegment && 'Use at least three time bins'} />}
            <TextField size="small" select label="Normalization" value={norm} disabled={fileBusy}
              onChange={e => setNorm(e.target.value as PowerNorm)}>
              {['leahy', 'frac', 'abs', 'none'].map(n => <MenuItem key={n} value={n}>{n}</MenuItem>)}
            </TextField>
            <TextField size="small" select label="Layout" value={columns} disabled={fileBusy}
              onChange={e => setColumns(Number(e.target.value))}>
              <MenuItem value={1}>One column</MenuItem><MenuItem value={2}>Two columns</MenuItem>
            </TextField>
          </Box>
          <EventSelectionField value={selection.draft} onChange={selection.setDraft} disabled={fileBusy}
            eventListName={selected.length && !missing.length ? selected[0].name : ''}
            label={selected.length > 1 ? 'Photon selection (preview for ' + selected[0].name + ')' : 'Photon selection'} />
        </Stack>
      </Paper>
      <Paper variant="outlined" sx={{ p: 2 }}>
        <Stack spacing={1}>
          <Typography variant="h6">Observations</Typography>
          <Typography variant="body2">Choose up to eight loaded event lists. Each observation can span up to 16,384 time bins including gaps. Reports are limited to 6 MiB.</Typography>
          {sources.isError && <Alert severity="error">{sources.error.message}</Alert>}
          {sources.data?.length === 0 && <Alert severity="info">Load an event list in Data Ingestion to begin.</Alert>}
          <Stack direction="row" useFlexGap sx={{ flexWrap: 'wrap' }}>
            {sources.data?.map(item => {
              const checked = selected.some(s => s.name === item.name && s.dataset_id === item.dataset_id);
              return <FormControlLabel key={item.name} label={item.name} control={
                <Checkbox checked={checked} disabled={!item.dataset_id || (!checked && selected.length >= 8)}
                  onChange={(_, value) => item.dataset_id && toggle({ name: item.name, dataset_id: item.dataset_id }, value)} />
              } />;
            })}
          </Stack>
          {sources.isSuccess && missing.map(item => <Alert key={item.dataset_id} severity="warning"
            action={<Button onClick={() => toggle(item, false)}>Remove</Button>}>
            {item.name} was removed or replaced. Reselect it to use the current observation.
          </Alert>)}
          <Stack direction="row" spacing={1}>
            <Button variant="contained" disabled={busy || !config || !selected.length || !sources.isSuccess}
              onClick={run}>Run dashboard</Button>
            <Button disabled={sources.isFetching} onClick={() => void sources.refetch()}>Refresh observations</Button>
            {runner.running && runner.job && <Button onClick={() => void cancel(runner.job!.id)}>Cancel dashboard</Button>}
          </Stack>
          {runner.running && <Box role="status">
            <Typography variant="body2">{runner.job?.progress_message || 'Preparing dashboard'}</Typography>
            <LinearProgress aria-label="Dashboard progress" />
          </Box>}
          {notice && <Alert severity={notice.severity}>{notice.message}</Alert>}
          {runner.error && <Alert severity="error">{runner.error}</Alert>}
        </Stack>
      </Paper>
      {runner.result && <>
        {runner.resultStale && <Alert severity="info">This report is from an earlier backend session.</Alert>}
        {runner.resultStatus === 'previous' && <Alert severity="info">Showing the previous report.</Alert>}
        <Stack direction="row" spacing={1}>
          <Button variant="outlined" disabled={busy} onClick={() => void fileAction('report')}>Export report</Button>
          <Button disabled={busy || runner.result.failures === runner.result.observations.length * runner.result.config.panels.length}
            onClick={() => void fileAction('replay')}>Export Python replay</Button>
        </Stack>
        <Typography variant="caption">Replay requires a saved project with this report and its original observations,
          plus the matching Python backend source. The app never runs the exported script.</Typography>
        <Report report={runner.result} />
      </>}
    </Stack>
  </PageTemplate>;
}
