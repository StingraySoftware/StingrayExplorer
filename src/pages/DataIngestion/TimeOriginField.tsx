import { MenuItem, TextField } from '@mui/material';
import type { TimeOrigin } from '@/types/job';

const help = {
  auto: 'With GTIs, two values below 1,000 s are offsets from the first GTI start. Otherwise use absolute event times including TIMEZERO.',
  absolute: 'Use seconds on the event clock including TIMEZERO, even for small or negative values.',
  gti_start: 'Use seconds from the first GTI start, even for offsets of 1,000 s or more. Each file must have GTIs.',
};

export default function TimeOriginField({ value = 'auto', onChange }: {
  value?: TimeOrigin;
  onChange: (value: TimeOrigin) => void;
}) {
  return (
    <TextField
      label="Time origin" select fullWidth size="small" value={value}
      onChange={event => onChange(event.target.value as TimeOrigin)}
      helperText={Object.hasOwn(help, value) ? help[value] : 'Choose a time origin.'}
    >
      <MenuItem value="auto">Automatic</MenuItem>
      <MenuItem value="absolute">Absolute event times</MenuItem>
      <MenuItem value="gti_start">First GTI start</MenuItem>
    </TextField>
  );
}
