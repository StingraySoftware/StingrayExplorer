import { Alert, FormControlLabel, Switch } from '@mui/material';
import LightcurveSelector from '@/components/analysis/LightcurveSelector';
import { useWorkspaceState } from '@/api/workspaceSession';

export type PairPage = 'CrossSpectrum' | 'AvgCrossSpectrum' | 'TimeLags' | 'Coherence';

export function useCurvePair(page: PairPage) {
  const key = `QuickLook/${page}:`;
  const [active, setActive] = useWorkspaceState(key + 'useCurves', false);
  const [first, setFirst] = useWorkspaceState(key + 'selected:curve1', '');
  const [firstId, setFirstId] = useWorkspaceState(key + 'selected:curve1Id', '');
  const [second, setSecond] = useWorkspaceState(key + 'selected:curve2', '');
  const [secondId, setSecondId] = useWorkspaceState(key + 'selected:curve2Id', '');
  const duplicate = first && second && (first === second || (firstId && firstId === secondId));
  return {
    active, valid: Boolean(first && second && firstId && secondId && !duplicate),
    request: { lightcurve_names: [first, second], expected_lightcurve_ids: [firstId, secondId] },
    controls: <>
      <FormControlLabel label="Use stored light curves" control={
        <Switch checked={active} onChange={(_, checked) => setActive(checked)} />
      } />
      {active && <>
        <LightcurveSelector label="Light curve 1" value={first} expectedResultId={firstId}
          onChange={(name, id) => { setFirst(name); setFirstId(id ?? ''); }} />
        <LightcurveSelector label="Light curve 2" value={second} expectedResultId={secondId}
          onChange={(name, id) => { setSecond(name); setSecondId(id ?? ''); }} />
        {duplicate && <Alert severity="warning">Choose two distinct light curves.</Alert>}
        <Alert severity="info">
          Use aligned Poisson light curves with the same bin width and clock. Only complete common bins contribute.
        </Alert>
      </>}
    </>,
  };
}
