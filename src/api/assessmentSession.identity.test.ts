import { expect, it } from 'vitest';
import observed from '@/test/rxteAssessment.json';
import independent from '@/test/rxtePower.json';
import { assessmentMatchesParents } from './assessmentSession';

// Both captures are derived from the genuine RXTE M82 observation. The
// second was produced in a separate backend session. Mutate only one field
// of the authenticated result's identity to exercise impossible-on-success
// adversarial metadata corruption, never substitute a fabricated API result.
const result = observed.assessment.result;
const parents = [result.null_fit, result.alternative_fit, result.null_posterior, result.source_spectrum] as const;
const other = independent.averaged;
const kinds = ['null_fit', 'alternative_fit', 'null_posterior', 'source_spectrum'] as const;

it('accepts the four recorded identities from the verified RXTE assessment', () => {
  expect(assessmentMatchesParents(result, ...parents)).toBe(true);
});

it.each(kinds)('rejects a deliberately corrupted real assessment with a different %s result ID', key => {
  expect(other.result_id).not.toBe(result[key].result_id);
  const corrupted = { ...result, [key]: { ...result[key], result_id: other.result_id } };
  expect(assessmentMatchesParents(corrupted, ...parents)).toBe(false);
});

it.each(kinds)('rejects a deliberately corrupted real assessment with a different %s session', key => {
  expect(other.backend_session_id).not.toBe(result[key].backend_session_id);
  const corrupted = { ...result, [key]: { ...result[key], backend_session_id: other.backend_session_id } };
  expect(assessmentMatchesParents(corrupted, ...parents)).toBe(false);
});
