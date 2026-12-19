import { Chip } from '@mui/material';
import type { CorrelationData } from '@/api/correlationApi';

/** Keep the compact four-place label only when it represents the measured lag exactly. */
export default function ShiftChip({ shift }: { shift: CorrelationData['time_shift'] }) {
  if (shift === null) return null;
  const compact = shift.toFixed(4);
  const seconds = Number(compact) === shift ? compact : String(shift);
  return <Chip size="small" color="secondary" label={`time shift: ${seconds} s`} />;
}
