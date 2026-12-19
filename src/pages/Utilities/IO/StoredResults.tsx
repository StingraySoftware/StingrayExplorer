import { useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { Alert, Button, FormControl, InputLabel, MenuItem, Select, Stack, Typography } from '@mui/material';
import type { ApiResponse } from '@/api/client';
import { ioApi, type ExportableObject } from '@/api/ioApi';
import { TablePreview } from './TableImport';
import { correlationApi } from '@/api/correlationApi';
import StoredCorrelation from './StoredCorrelation';
import { modelingApi } from '@/api/modelingApi';
import { PSDFitResults } from '@/components/modeling/PSDModelingWorkbench';
import { posteriorApi } from '@/api/posteriorApi';
import { assessmentApi } from '@/api/assessmentApi';
import { simulatorApi } from '@/api/simulatorApi';
import { pulsarApi } from '@/api/pulsarApi';
import type { PulsarView } from '@/types/pulsar';
import { useBackendContext } from '@/context/BackendContext';
import { captureBackendEpoch, isBackendEpochCurrent } from '@/api/backendEpoch';
import { WorkspaceViewScope } from '@/api/workspaceSession';
import { getObjectKey, selectForExport } from '@/utils/exportSelection';
import PSDPosteriorResults from '@/components/modeling/PSDPosteriorResults';
import PSDAssessmentResults from '@/components/modeling/PSDAssessmentResults';
import ObservationResults from '@/components/simulator/ObservationResults';
import RecoveryResults from '@/components/simulator/RecoveryResults';
import PulsarResults from '@/pages/Pulsar/PulsarResults';

interface Identified {
  name: string;
  backend_session_id: string;
  result_id: string;
}

export function checkedView<T extends Identified>(item: ExportableObject, response: ApiResponse<T>): T {
  const view = response.data;
  if (!response.success || !view) throw new Error(response.error || response.message || 'Could not open result.');
  if (view.name !== item.name || !item.result_id || view.result_id !== item.result_id ||
      view.backend_session_id !== item.backend_session_id) {
    throw new Error('The stored result changed. Refresh the list and choose the result again.');
  }
  return view;
}

async function loadView(item: ExportableObject) {
  const { name, kind, result_id: id } = item;
  if (!id) return null;
  switch (kind) {
    case 'auto_correlation':
    case 'cross_correlation': {
      const result = checkedView(item, await correlationApi.inspectStored(name, id));
      if (result.kind !== kind) throw new Error('Unexpected correlation type.');
      return { kind: 'correlation', result } as const;
    }
    case 'verified_table':
      return { kind, result: checkedView(item, await ioApi.inspectTable(name, id)) } as const;
    case 'psd_fit':
      return { kind, result: checkedView(item, await modelingApi.getFit(name, id)) } as const;
    case 'psd_posterior':
      return { kind, result: checkedView(item, await posteriorApi.getPosterior(name, id)) } as const;
    case 'psd_assessment':
      return { kind, result: checkedView(item, await assessmentApi.getAssessment(name, id)) } as const;
    case 'simulated_observation':
      return { kind, result: checkedView(item, await simulatorApi.getObservation(name, id)) } as const;
    case 'qpo_recovery':
      return { kind, result: checkedView(item, await simulatorApi.getRecovery(name, id)) } as const;
    case 'pulsar_search':
    case 'pulsar_fold':
    case 'pulsar_phaseogram': {
      const result = checkedView(item, await pulsarApi.getResult<PulsarView>(name, id));
      if (result.kind !== kind) throw new Error('Unexpected pulsar result type.');
      return { kind, result } as const;
    }
    default:
      return null;
  }
}

function StoredView({ item }: { item: ExportableObject }) {
  const epoch = captureBackendEpoch();
  const { generation } = useBackendContext();
  const query = useQuery({
    queryKey: ['stored-view', epoch.version, item.kind, getObjectKey(item)],
    queryFn: async () => {
      const view = await loadView(item);
      if (!isBackendEpochCurrent(epoch)) throw new Error('The backend changed. Refresh and retry.');
      return view;
    },
    retry: false, gcTime: 0, refetchOnWindowFocus: false,
  });
  if (query.isError) return <Alert severity="warning">{query.error.message}</Alert>;
  if (query.isPending) return <Typography role="status">Opening stored result…</Typography>;
  const view = query.data;
  if (!view) return <Typography>Use export to inspect the full numerical data for this result.</Typography>;
  if (view.kind === 'verified_table') return <TablePreview result={view.result} />;
  if (view.kind === 'correlation') return <StoredCorrelation result={view.result} />;
  const result = view.result;
  const inputs = { ...result.settings.requested };
  const shared = {
    inputs, currentInputs: inputs, status: 'current' as const, warnings: result.warnings,
    latestRequestCancelled: false,
    identity: {
      resultId: result.result_id, backendSessionId: result.backend_session_id,
      backendGeneration: generation, completedAt: result.created_at,
    },
  };
  switch (view.kind) {
    case 'psd_fit': return <PSDFitResults {...shared} result={view.result} />;
    case 'psd_posterior': return <PSDPosteriorResults {...shared} result={view.result} />;
    case 'psd_assessment': return <PSDAssessmentResults {...shared} result={view.result} />;
    case 'simulated_observation': return <ObservationResults {...shared} result={view.result} />;
    case 'qpo_recovery': return <RecoveryResults {...shared} result={view.result} />;
    default: return <PulsarResults {...shared} result={view.result}
      operation={view.kind === 'pulsar_fold' ? 'fold' : view.kind === 'pulsar_search' ? 'search' : 'phaseogram'}
      cancelled={false} canHandoff={false} />;
  }
}

export default function StoredResults({ objects, loading, error, refresh }: {
  objects: ExportableObject[]; loading: boolean; error: string | null; refresh: () => void;
}) {
  const [key, setKey] = useState('');
  const items = objects.filter((object) => object.result_id);
  const selected = items.find((object) => getObjectKey(object) === key);
  return (
    <Stack spacing={2}>
      <Typography>Open a recorded result without rerunning the analysis or changing its input form.</Typography>
      <Stack direction="row" spacing={1}>
        <FormControl size="small" fullWidth disabled={loading || !items.length}>
          <InputLabel id="stored-result-label">Stored result</InputLabel>
          <Select labelId="stored-result-label" label="Stored result" value={selected ? key : ''}
            onChange={(event) => setKey(event.target.value)}>
            {items.map((item) => (
              <MenuItem key={getObjectKey(item)} value={getObjectKey(item)}>
                {item.name} · {(item.kind ?? item.object_type).replace(/_/g, ' ')} · {item.result_id}
              </MenuItem>
            ))}
          </Select>
        </FormControl>
        <Button onClick={refresh} disabled={loading}>Refresh results</Button>
      </Stack>
      {error ? <Alert severity="error">{error}</Alert> : loading ? <Typography role="status">Loading results…</Typography>
        : selected ? (
          <>
            <Typography sx={{ overflowWrap: 'anywhere' }}>Result ID {selected.result_id} · {selected.row_count ?? 'Unknown'} rows</Typography>
            {selected.exportable ? (
              <Button variant="outlined" onClick={() => selectForExport(selected)}>Export selected result</Button>
            ) : <Alert severity="info">{selected.reason ?? 'No export available.'}</Alert>}
            <WorkspaceViewScope.Provider value={`ephemeral:history:${key}:`}>
              <StoredView key={key} item={selected} />
            </WorkspaceViewScope.Provider>
          </>
        ) : key ? <Alert severity="warning">This result is no longer available.</Alert>
          : !items.length ? <Alert severity="info">No results with recorded identities yet.</Alert> : null}
    </Stack>
  );
}
