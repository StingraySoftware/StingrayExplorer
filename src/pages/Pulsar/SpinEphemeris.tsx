import { useState } from 'react';
import { Alert, Button, Collapse, Stack, TextField, Typography } from '@mui/material';
import { captureBackendEpoch, isBackendEpochCurrent } from '@/api/backendEpoch';
import { apiClient } from '@/api/client';
import type { EventListSummary } from '@/api/dataApi';
import { prefillPulsarDraft } from '@/api/pulsarDraft';
import { useWorkspaceState } from '@/api/workspaceSession';

interface Solution {
  spin_ephemeris: string;
  reference_time: string;
  frequency: number;
  fdot?: number;
  fddot?: number;
}
type Inspection = {
  source: string;
  text: string;
  epoch: ReturnType<typeof captureBackendEpoch>;
  solution?: Solution;
  error?: string;
};
type Props = {
  operation: 'fold' | 'phaseogram';
  source?: EventListSummary;
  active: string;
  available: boolean;
  canApply: () => boolean;
};

export default function SpinEphemeris({ operation, source, active, available, canApply }: Props) {
  const [text, setText] = useWorkspaceState('Pulsar/Ephemeris:' + operation, '', { persistDefault: false });
  const [open, setOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const [checked, setChecked] = useState<Inspection>();
  const identity = JSON.stringify([operation, source?.name, source?.dataset_id]);
  const current = checked && checked.source === identity && checked.text === text &&
    isBackendEpochCurrent(checked.epoch) ? checked : undefined;
  const solution = current?.solution;
  const enabled = available && source?.dataset_id && !busy && text.trim() && text.length <= 2048;

  async function inspect() {
    if (!enabled || !source) return;
    const captured = { source: identity, text, epoch: captureBackendEpoch() };
    setBusy(true);
    setChecked(undefined);
    try {
      const response = await apiClient.post<Solution>('/api/pulsar/ephemeris', {
        event_list_name: source.name, expected_event_list_id: source.dataset_id, spin_ephemeris: text,
      });
      if (!isBackendEpochCurrent(captured.epoch)) return;
      if (response.success && response.data && response.data.spin_ephemeris === text) {
        setChecked({ ...captured, solution: response.data });
      } else {
        setChecked({ ...captured, error: response.message || 'The spin ephemeris could not be verified.' });
      }
    } catch {
      setChecked({ ...captured, error: 'Unable to check this spin ephemeris.' });
    } finally {
      setBusy(false);
    }
  }
  function apply() {
    if (!enabled || !current || !solution || !isBackendEpochCurrent(current.epoch) || !canApply()) return;
    prefillPulsarDraft(operation, {
      spinEphemeris: solution.spin_ephemeris, referenceTime: solution.reference_time,
      frequency: String(solution.frequency), fdot: String(solution.fdot ?? 0), fddot: String(solution.fddot ?? 0),
    });
  }

  return <Stack component="section" aria-label="Spin ephemeris" spacing={1}>
    <Button aria-expanded={open} onClick={() => setOpen(!open)}>Spin ephemeris</Button>
    {active && <Alert severity="info">A spin ephemeris is attached. Changing the source, epoch, frequency or derivatives detaches it. Pasted edits take effect only after you check and apply them.</Alert>}
    <Collapse in={open} mountOnEnter>
      <Stack spacing={2} sx={{ py: 1 }}>
        <Typography variant="body2">Use one parameter and value per line. Supply UNITS TDB, TIMEREF SOLARSYSTEM or SOURCE, EPHEM, PEPOCH in MJD and F0 in Hz. Optional F1 and F2 default to zero. Phase is zero at PEPOCH.</Typography>
        <TextField label="Spin parameters" multiline minRows={5} maxRows={12}
          value={text} error={text.length > 2048} onChange={e => setText(e.target.value)}
          helperText="Up to 2,048 characters. Omit comments, fit flags and uncertainties. Use only a spin model without other timing terms." />
        <Button disabled={!enabled} onClick={() => void inspect()}>Check ephemeris</Button>
        {current?.error && <Alert severity="error">{current.error}</Alert>}
        {solution && <>
          <Typography variant="body2" sx={{ overflowWrap: 'anywhere' }}>
            {solution.reference_time} s from MJDREF · {solution.frequency} Hz · {solution.fdot ?? 0} Hz/s · {solution.fddot ?? 0} Hz/s²
          </Typography>
          <Button variant="outlined" disabled={!enabled} onClick={apply}>Apply spin solution</Button>
        </>}
      </Stack>
    </Collapse>
  </Stack>;
}
