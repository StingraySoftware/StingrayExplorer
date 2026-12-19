import { Chip } from '@mui/material';
import type { CovarianceSpectrumData } from '@/api/varenergyApi';

// Counting GTIs cannot measure coverage. Even if every GTI contributes,
// snapping segments to time bins or dropping incomplete tails can lose time.
export default function CovarianceCoverage({ result }: { result: CovarianceSpectrumData }) {
  const { exposure_used: used, exposure_total: total } = result;
  const measured = typeof used === 'number' && typeof total === 'number' &&
    Number.isFinite(used) && Number.isFinite(total) && total > 0 && used >= 0 && used <= total;
  return (
    <>
      <Chip size="small" variant="outlined"
        label={measured ? `${used} of ${total} s covered` : 'GTI coverage unavailable'} />
      <Chip size="small" variant="outlined" label={`norm: ${result.norm}`} />
      {result.norm === 'abs' && <Chip size="small" variant="outlined" label="counts/s" />}
      {result.norm === 'frac' && <Chip size="small" variant="outlined" label="dimensionless" />}
    </>
  );
}
