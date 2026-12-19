import { hasVariableBins } from '@/utils/frequencyBinning';
import { Button, Typography } from '@mui/material';
import { useNavigate } from 'react-router';
import { prefillPulsarDraft } from '@/api/pulsarDraft';
import type { PowerSpectrumData } from '@/api/spectrumApi';

/** A pulsar search operates on whole event lists. Never drop a photon filter. */
export function peakSearchDraft(spectrum: PowerSpectrumData, frequency: number) {
  const input = spectrum.inputs?.[0] as Record<string, unknown> | undefined;
  if (spectrum.inputs?.length !== 1 || !input || typeof input.name !== 'string' ||
      typeof input.dataset_id !== 'string' || !input.dataset_id || input.selection) return null;
  if (hasVariableBins(spectrum)) return null;
  const df = spectrum.df;
  if (!Number.isFinite(frequency) || typeof df !== 'number' || !Number.isFinite(df) || df <= 0) return null;
  // A symmetric interval spanning at most one independent Fourier bin keeps
  // the measured frequency at the centre of the editable 101-point grid.
  const halfWidth = Math.min(df / 2, frequency - 1e-12, 1e6 - frequency);
  if (!(frequency - halfWidth < frequency && frequency + halfWidth > frequency)) return null;
  return {
    selectedSource: JSON.stringify([input.name, input.dataset_id]),
    frequency: String(frequency),
    frequencyMin: String(frequency - halfWidth),
    frequencyMax: String(frequency + halfWidth),
    frequencyCount: '101',
    fdot: '0', fddot: '0', calibration: 'off',
  };
}

export default function PeakSearch({ spectrum, frequency, disabled }: {
  spectrum: PowerSpectrumData; frequency: number; disabled: boolean;
}) {
  const navigate = useNavigate();
  const draft = peakSearchDraft(spectrum, frequency);
  if (!draft) return <Typography variant="caption">Requires an unfiltered event list and uniform frequency bins.</Typography>;
  return (
    <Button disabled={disabled} size="small" onClick={() => {
      prefillPulsarDraft('search', draft);
      navigate('/pulsar/search');
    }}>
      Search around {frequency} Hz
    </Button>
  );
}
