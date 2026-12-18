import { parseNumber, parsePositiveNumber } from '@/utils/numbers';

export function correctionOptions(method: string, draft: {
  minimum: string;
  source: string;
  scale: string;
  smoothing: string;
  asymmetry: string;
  iterations: string;
}) {
  const minimum = parseNumber(draft.minimum);
  const scale = parsePositiveNumber(draft.scale);
  const smoothing = parsePositiveNumber(draft.smoothing);
  const asymmetry = parsePositiveNumber(draft.asymmetry);
  const iterations = parsePositiveNumber(draft.iterations);
  const errors = {
    minimum: minimum === null || minimum < 0 || minimum > 1,
    scale: scale === null,
    smoothing: smoothing === null || smoothing > 1e9,
    asymmetry: asymmetry === null || asymmetry >= 1,
    iterations: iterations === null || !Number.isInteger(iterations) || iterations > 100,
  };
  const paired = method === 'subtract_background' && draft.source === 'curve';
  const params = {
    ...(method === 'exposure' ? { min_exposure: minimum } : {}),
    ...(paired ? { background_scale: scale } : {}),
    ...(method === 'baseline' ? { smoothing, asymmetry, iterations } : {}),
  };
  const valid = method === 'exposure' ? !errors.minimum :
    method === 'subtract_background' ? draft.source === 'columns' || (paired && !errors.scale) :
    method === 'baseline' ? !errors.smoothing && !errors.asymmetry && !errors.iterations : true;
  return { params, errors, valid, paired };
}
