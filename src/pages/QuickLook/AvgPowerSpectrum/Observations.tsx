import { useId } from 'react';
import { Alert, Button, FormControl, InputLabel, MenuItem, Select, Stack, Typography } from '@mui/material';
import { useQuery } from '@tanstack/react-query';
import { captureBackendEpoch } from '@/api/backendEpoch';
import { lightcurveApi, type LightcurveSummary } from '@/api/lightcurveApi';
import { useWorkspaceState } from '@/api/workspaceSession';
import { useBackendContext } from '@/context/BackendContext';
import type { PowerSpectrumData } from '@/api/spectrumApi';

interface Observation { name: string; id: string }

export function observationInputs(draft: unknown[], curves: LightcurveSummary[]) {
  const valid = draft.length <= 16 && draft.every((value): value is Observation =>
    !!value && typeof value === 'object' && 'name' in value && typeof value.name === 'string' &&
    'id' in value && typeof value.id === 'string' && !!value.name && !!value.id);
  const rows = valid ? draft : [];
  const names = rows.map(row => row.name);
  const ids = rows.map(row => row.id);
  const unique = new Set(names).size === rows.length && new Set(ids).size === rows.length;
  const missing = rows.filter(row => !curves.some(curve => curve.name === row.name && curve.result_id === row.id));
  return {
    rows, missing, invalid: !valid || !unique,
    ready: valid && unique && rows.length >= 2 && !missing.length,
    params: { lightcurve_names: names, expected_lightcurve_ids: ids },
  };
}

export function useObservations(enabled: boolean) {
  const [draft, setDraft] = useWorkspaceState<Observation[]>('QuickLook/AvgPowerSpectrum:selected:observations', []);
  const { generation, isReady } = useBackendContext();
  const label = useId();
  const query = useQuery({
    queryKey: ['lightcurves', generation, captureBackendEpoch().version],
    enabled: enabled && (generation === null || isReady),
    queryFn: async () => {
      const response = await lightcurveApi.listLightcurves();
      if (!response.success) throw new Error(response.error || response.message);
      return response.data ?? [];
    },
  });
  const curves = query.data ?? [];
  const { rows, missing, invalid, ready, params } = observationInputs(draft, curves);
  const controls = (
    <Stack spacing={1}>
      <Typography variant="caption">
        Choose 2–16 fully exposed Poisson light curves with matching clocks, instruments and bin widths.
        Each complete, nonempty segment has equal weight. All segments share one mean rate.
      </Typography>
      <FormControl size="small" fullWidth disabled={invalid || rows.length >= 16 || !query.isSuccess}>
        <InputLabel id={label}>Add observation</InputLabel>
        <Select labelId={label} label="Add observation" value="" onChange={event => {
          const curve = curves.find(item => item.name === event.target.value);
          if (curve?.result_id) setDraft([...rows, { name: curve.name, id: curve.result_id }]);
        }}>
          {curves.map(curve => (
            <MenuItem key={curve.name} value={curve.name} disabled={!curve.result_id ||
              rows.some(row => row.name === curve.name || row.id === curve.result_id)}>
              {curve.name} ({curve.n_bins.toLocaleString()} bins, dt = {curve.dt} s)
            </MenuItem>
          ))}
        </Select>
      </FormControl>
      {query.isError && <Alert severity="error">{query.error.message}</Alert>}
      {query.isSuccess && curves.length < 2 && <Alert severity="info">Store or load at least two light curves.</Alert>}
      {invalid ? (
        <Alert severity="warning" action={<Button onClick={() => setDraft([])}>Clear</Button>}>
          The saved observation selection is invalid.
        </Alert>
      ) : rows.map(row => (
        <Stack key={row.id} direction="row" sx={{ alignItems: 'center' }} spacing={1}>
          <Typography variant="body2" sx={{ flex: 1, overflowWrap: 'anywhere' }}>
            {row.name}{query.isSuccess && missing.includes(row) && ' (deleted or replaced)'}
          </Typography>
          <Button size="small" aria-label={'Remove ' + row.name} onClick={() => setDraft(rows.filter(r => r.id !== row.id))}>
            Remove
          </Button>
        </Stack>
      ))}
    </Stack>
  );
  return { controls, params, ready: query.isSuccess && ready };
}

export function Contributions({ result }: { result: PowerSpectrumData }) {
  if (result.provenance?.input_source == null || !Array.isArray(result.inputs)) return null;
  return result.inputs.map((source, i) => {
    const row = source as Record<string, unknown> | null;
    if (typeof row?.name !== 'string' || typeof row.n_segments !== 'number' || typeof row.exposure_s !== 'number') return null;
    return (
      <Typography key={i} variant="body2" sx={{ overflowWrap: 'anywhere' }}>
        {row.name} · {row.n_segments} segments · {row.exposure_s} s
      </Typography>
    );
  });
}
