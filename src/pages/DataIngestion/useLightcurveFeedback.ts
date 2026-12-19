import { useCallback, useState } from 'react';

interface Selection {
  output_name: string;
  hdu: number | null;
  rate_column: string;
  band: number | null;
  mjdref: number | string | null;
  fracexp_limit: number | string | null;
}

type Outcome = { severity: 'success' | 'error'; message: string; warnings?: string[] };

/** A late completion belongs to the submitted settings, even if the form has changed.
 * File selection and backend resets separately clear feedback and invalidate requests.
 * Keep paths and grants out of this state.
 */
export function useLightcurveFeedback(selection: Selection) {
  const [last, setLast] = useState<{ key: string; outcome: Outcome } | null>(null);
  const key = JSON.stringify([
    selection.output_name, selection.hdu, selection.rate_column,
    selection.band, selection.mjdref, selection.fracexp_limit,
  ]);
  return {
    outcome: last && (last.key === key || last.key === 'inspection') ? last.outcome : null,
    submitted: (outcome: Outcome) => setLast({ key, outcome }),
    inspectionFailed: (message: string) => setLast({
      key: 'inspection', outcome: { severity: 'error', message },
    }),
    clear: useCallback(() => setLast(null), []),
  };
}
