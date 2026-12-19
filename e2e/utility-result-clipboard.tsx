import { createRoot } from 'react-dom/client';
import { NumericResultTable } from '@/components/utilities/UtilityResult';
import { phasePrecisionColumns, phasePrecisionRows } from '@/test/utilityPrecision';

createRoot(document.getElementById('root')!).render(
  <NumericResultTable title="Measured phase precision" columns={phasePrecisionColumns} rows={phasePrecisionRows} />,
);
