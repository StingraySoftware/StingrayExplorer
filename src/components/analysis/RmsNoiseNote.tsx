import { Typography } from '@mui/material';

export default function RmsNoiseNote() {
  return (
    <Typography variant="caption" color="text.secondary">
      Stingray uses the absolute difference between mean power and Poisson noise.
      Even a band below the Poisson noise level can have positive rms.
      A positive value alone does not establish variability.
    </Typography>
  );
}
