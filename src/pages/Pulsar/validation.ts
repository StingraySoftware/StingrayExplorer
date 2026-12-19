import type { PulsarAnalysisRequest, PulsarMethod, PulsarSearchRequest } from '@/types/pulsar';
import type { PulsarOperation } from '@/api/pulsarSession';
import type { usePulsarDraft } from '@/api/pulsarDraft';
import type { EventListSummary } from '@/api/dataApi';
import { validateDerivedName } from '@/utils/utilityInputs';

const finite = (text: string): number | null => text.trim() !== '' && Number.isFinite(Number(text)) ? Number(text) : null;
const integer = (value: number | null, low: number, high: number): value is number => value !== null && Number.isInteger(value) && value >= low && value <= high;
const decimal = /^[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?$/;

export function pulsarInputs(operation: PulsarOperation, draft: ReturnType<typeof usePulsarDraft>, source: EventListSummary | undefined): { request: PulsarAnalysisRequest | null; error: string } {
  const name = draft.text('outputName');
  const invalidName = validateDerivedName(name);
  if (invalidName) return { request: null, error: invalidName };
  const reference = draft.text('referenceTime').trim();
  if (reference && (reference.length > 128 || !decimal.test(reference) || !Number.isFinite(Number(reference)))) return { request: null, error: 'Enter a finite decimal reference epoch in seconds, or leave it blank for the first GTI start.' };
  const nbin = finite(draft.text('nbin'));
  if (!integer(nbin, 4, 256)) return { request: null, error: 'Choose 4–256 integer phase bins.' };
  if (draft.malformed) return { request: null, error: 'Repair the saved draft before running an analysis.' };
  const spin: { fdot?: number; fddot?: number } = {};
  for (const key of ['fdot', 'fddot'] as const) {
    const raw = draft.text(key).trim();
    const value = finite(raw);
    if (!decimal.test(raw) || value === null || (value === 0 && /[1-9]/.test(raw.split(/[eE]/)[0]))) {
      return { request: null, error: 'Enter representable frequency derivatives, or use zero for constant frequency.' };
    }
    if (value !== 0) spin[key] = value;
  }
  const common = { ...spin, event_list_name: source?.name ?? '', expected_event_list_id: source?.dataset_id ?? '', output_name: name, reference_time: reference || null, nbin };
  if (operation === 'search') {
    const minimum = finite(draft.text('frequencyMin'));
    const maximum = finite(draft.text('frequencyMax'));
    const count = finite(draft.text('frequencyCount'));
    const method = draft.text('method');
    const nharm = finite(draft.text('nharm'));
    if (minimum === null || maximum === null || minimum < 1e-12 || maximum > 1e6 || maximum <= minimum) return { request: null, error: 'Search frequencies must lie between 1e-12 and 1e6 Hz, with minimum below maximum.' };
    if (!integer(count, 2, 8192)) return { request: null, error: 'Choose 2–8,192 integer frequency samples.' };
    if (method !== 'epoch_folding' && method !== 'z2_n' && method !== 'h_test') return { request: null, error: 'Choose a supported search method.' };
    if (!integer(nharm, 1, 16)) return { request: null, error: 'Choose 1–16 integer harmonics.' };
    if (source && source.n_events * count * (method !== 'epoch_folding' ? nharm : 1) > 100_000_000) return { request: null, error: 'Reduce frequency samples, harmonics or source photons to stay within the event-frequency work budget.' };
    if (source?.gti_count && count * source.gti_count * nbin > 50_000_000) return { request: null, error: 'Reduce frequency samples or phase bins to stay within the GTI exposure work budget.' };
    if (!['off', 'on'].includes(draft.text('refinePeak'))) return { request: null, error: 'Choose a supported peak fit.' };
    const refine = method === 'z2_n' && draft.text('refinePeak') === 'on';
    if (refine && source && source.n_events * nharm * 70 > 100_000_000) return { request: null, error: 'Reduce events or harmonics to fit a peak.' };
    let calibration: PulsarSearchRequest['calibration'];
    if (draft.text('calibration') === 'poisson') {
      const simulations = finite(draft.text('simulations'));
      const seed = finite(draft.text('seed'));
      if (!integer(simulations, 99, 4095)) return { request: null, error: 'Choose 99–4,095 simulations.' };
      if (!integer(seed, 0, 4294967295)) return { request: null, error: 'Use an integer seed from 0 to 4,294,967,295.' };
      if (simulations * count > 100_000 || (source && simulations * count * source.n_events * (method !== 'epoch_folding' ? nharm : 1) > 100_000_000)) {
        return { request: null, error: 'Reduce the grid, simulations or event count to stay within the calibration work budget.' };
      }
      calibration = { null_model: 'conditional_homogeneous_poisson', simulations, seed };
    } else if (draft.text('calibration') !== 'off') return { request: null, error: 'Choose a supported calibration model.' };
    return { request: { ...common, ...(refine ? { refine_peak: true } : {}), ...(calibration ? { calibration } : {}), frequency_min: minimum, frequency_max: maximum, frequency_count: count, method: method as PulsarMethod, nharm }, error: '' };
  }
  const rawModel = draft.text('spinEphemeris');
  const model = rawModel ? { spin_ephemeris: rawModel } : {};
  const frequency = finite(draft.text('frequency'));
  if (frequency === null || frequency < 1e-12 || frequency > 1e6) return { request: null, error: 'Frequency must lie between 1e-12 and 1e6 Hz.' };
  if (operation === 'phaseogram') {
    const nt = finite(draft.text('nt'));
    if (!integer(nt, 1, 512)) return { request: null, error: 'Choose 1–512 integer time bins.' };
    if (source?.gti_count && source.gti_count * nbin * nt > 50_000_000) return { request: null, error: 'Reduce time or phase bins to stay within the GTI exposure work budget.' };
    if (!['off', 'on'].includes(draft.text('measureArrivals'))) return { request: null, error: 'Choose a supported measurement setting.' };
    return { request: { ...common, ...model, frequency, nt, ...(draft.text('measureArrivals') === 'on' ? { measure_arrivals: true } : {}) }, error: '' };
  }
  return { request: { ...common, ...model, frequency }, error: '' };
}
