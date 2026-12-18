import { Alert, Typography } from '@mui/material';
import type { EnergyCalibrationRecord } from '@/api/dataApi';

const messages = {
  no_energy: 'No energy values are stored.',
  file_energy: 'The FITS file contains an ENERGY column. Its calibration has not been verified against a response.',
  reader_derived: 'The reader derived energies without an ENERGY column. Check the mission relation before using them.',
  rough_approximate: 'Approximate mission conversion. Check the calibration against a suitable response.',
  rmf: 'Energies use exact PI channel matches in the selected response. Check the instrument and calibration epoch.',
  legacy_rmf: 'The project records an RMF conversion without a response fingerprint.',
  point_table: 'Legacy channel energies have no response widths. Check the calibration before using them.',
  joined: 'This observation combines event lists. Check each parent’s calibration before selecting an energy band.',
  unverified: 'The active energy calibration is unverified.',
};

export default function EnergyCalibration({ record, compare }: {
  record?: EnergyCalibrationRecord;
  compare?: string | null;
}) {
  if (!record) return null;
  const digest = record.ebounds_sha256;
  return <Alert severity={record.method === 'rmf' || record.method === 'no_energy' ? 'info' : 'warning'}>
    {messages[record.method] ?? messages.unverified}
    {digest && <Typography variant="caption" sx={{ display: 'block', overflowWrap: 'anywhere' }}>
      EBOUNDS SHA-256 {digest}
    </Typography>}
    {digest && compare && <Typography variant="body2" sx={{ fontWeight: 600 }}>
      {digest === compare ? 'The inspected channel bounds match this observation.' :
        'The inspected channel bounds differ from this observation.'}
    </Typography>}
  </Alert>;
}
