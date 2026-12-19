import React from 'react';
import { useQuery } from '@tanstack/react-query';
import { Alert, FormControl, InputLabel, MenuItem, Select } from '@mui/material';
import { lightcurveApi } from '@/api/lightcurveApi';
import { useBackendContext } from '@/context/BackendContext';
import { captureBackendEpoch } from '@/api/backendEpoch';

interface LightcurveSelectorProps {
  label: string;
  value: string;
  expectedResultId?: string;
  onChange: (name: string, resultId?: string) => void;
}

function useCurveCatalogue(enabled: boolean) {
  const { generation, isReady } = useBackendContext();
  const epoch = captureBackendEpoch().version;
  return useQuery({
    queryKey: ['lightcurves', generation, epoch],
    enabled: enabled && (generation === null || isReady),
    queryFn: async () => {
      const response = await lightcurveApi.listLightcurves();
      if (!response.success) throw new Error(response.error || response.message);
      return response.data ?? [];
    },
  });
}

/** Match the exact catalogue row displayed by the selector, including on refresh. */
export function useSelectedLightcurve(name: string, expectedId: string, active: boolean) {
  const catalogue = useCurveCatalogue(active && name !== '');
  const row = active && name && catalogue.isSuccess
    ? catalogue.data.find(curve => curve.name === name) : undefined;
  // Older drafts can specify only a name. Keep the first displayed identity
  // for this page without rewriting the draft or marking the project dirty.
  const [legacy, setLegacy] = React.useState<{ name: string; id: string } | null>(null);
  const measuredId = row?.result_id;
  if (legacy && (legacy.name !== name || expectedId)) {
    setLegacy(null);
  } else if (!legacy && !expectedId && name && measuredId) {
    setLegacy({ name, id: measuredId });
  }
  const id = expectedId || (legacy?.name === name ? legacy.id : measuredId);
  return { id, available: !!row && (!id || id === measuredId), dt: row?.dt };
}

/** Dropdown of light curves stored in the backend (computed or loaded from files). */
const LightcurveSelector: React.FC<LightcurveSelectorProps> = ({
  label, value, expectedResultId, onChange,
}) => {
  const labelId = `lightcurve-selector-${React.useId()}`;
  const { data, isError, error } = useCurveCatalogue(true);
  if (isError) return <Alert severity="error">{error.message}</Alert>;
  if (data && data.length === 0) {
    return (
      <Alert severity="info">
        No light curves stored. Generate one on the Light Curve page or load one in Data
        Ingestion.
      </Alert>
    );
  }
  const selected = data?.find(curve => curve.name === value);
  const stale = Boolean(data && value && expectedResultId && selected?.result_id !== expectedResultId);
  return (
    <FormControl size="small" fullWidth>
      <InputLabel id={labelId}>{label}</InputLabel>
      <Select
        labelId={labelId}
        label={label}
        value={selected && !stale ? value : ''}
        onChange={(event) => {
          const name = event.target.value;
          onChange(name, data?.find(curve => curve.name === name)?.result_id);
        }}
      >
        {(data ?? []).map((curve) => (
          <MenuItem key={curve.name} value={curve.name}>
            {curve.name} ({curve.n_bins.toLocaleString()} bins, dt = {curve.dt} s)
          </MenuItem>
        ))}
      </Select>
      {stale && <Alert severity="warning">The original light curve is unavailable. Select a light curve to continue.</Alert>}
    </FormControl>
  );
};

export default LightcurveSelector;
