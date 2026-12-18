import { Grid, TextField, Typography } from '@mui/material';
import type { PrestoObservation } from '@/api/ioApi';
import { parseNumber } from '@/utils/numbers';

const labels: Record<keyof PrestoObservation, string> = {
  target: 'Target name',
  ra_deg: 'J2000 right ascension (deg)',
  dec_deg: 'J2000 declination (deg)',
  energy_min: 'Lower energy (keV)',
  energy_max: 'Upper energy (keV)',
  diameter_arcsec: 'Field diameter (arcsec)',
};
type Key = keyof PrestoObservation;
export type PrestoDraft = Partial<Record<Key, string>>;

function field(draft: PrestoDraft, key: Key) {
  return typeof draft[key] === 'string' ? draft[key] : '';
}

export function observation(draft: PrestoDraft): PrestoObservation | null {
  const target = field(draft, 'target').trim();
  const ra = parseNumber(field(draft, 'ra_deg'));
  const dec = parseNumber(field(draft, 'dec_deg'));
  const low = parseNumber(field(draft, 'energy_min'));
  const high = parseNumber(field(draft, 'energy_max'));
  const diameter = parseNumber(field(draft, 'diameter_arcsec'));
  if (!/^[a-zA-Z0-9][a-zA-Z0-9 ._+()-]{0,38}$/.test(target) ||
      ra === null || ra < 0 || ra >= 360 || dec === null || Math.abs(dec) > 90 ||
      low === null || high === null || low < 0 || high <= low || high > 1e6 ||
      diameter === null || diameter <= 0 || diameter > 1296000) return null;
  return { target, ra_deg: ra, dec_deg: dec, energy_min: low, energy_max: high, diameter_arcsec: diameter };
}

export function PrestoForm({ draft, onChange, disabled }: {
  draft: PrestoDraft; onChange: (value: PrestoDraft) => void; disabled: boolean;
}) {
  return <Grid container spacing={2} component="section" aria-label="PRESTO observation">
    <Grid size={12}>
      <Typography variant="body2">
        Describe the selected data. These fields do not filter counts or change the clock.
        Use an ASCII target name of up to 39 characters, right ascension from 0 to below 360°,
        declination from −90 to 90°, increasing nonnegative energies and a positive diameter.
      </Typography>
    </Grid>
    {(Object.keys(labels) as Key[]).map(key => (
      <Grid key={key} size={{ xs: 12, md: 6 }}>
        <TextField fullWidth size="small" label={labels[key]} value={field(draft, key)}
          disabled={disabled} onChange={event => onChange({ ...draft, [key]: event.target.value })} />
      </Grid>
    ))}
    {!observation(draft) && <Grid size={12}>
      <Typography variant="caption">Complete all six observation fields before choosing a destination.</Typography>
    </Grid>}
  </Grid>;
}
