import type { PulsarAnalysisRequest, PulsarMethod } from '@/types/pulsar';
import type { PulsarOperation } from '@/api/pulsarSession';
import type { usePulsarDraft } from '@/api/pulsarDraft';
import type { EventListSummary } from '@/api/dataApi';

const finite = (text: string): number | null => text.trim() !== '' && Number.isFinite(Number(text)) ? Number(text) : null;
const integer = (value: number | null, low: number, high: number): value is number => value !== null && Number.isInteger(value) && value >= low && value <= high;
const decimal = /^[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?$/;

export function pulsarInputs(operation: PulsarOperation, draft: ReturnType<typeof usePulsarDraft>, source: EventListSummary | undefined): { request: PulsarAnalysisRequest | null; error: string } {
  const name = draft.text('outputName').trim();
  if (!/^[A-Za-z0-9][A-Za-z0-9 _.-]{0,63}$/.test(name)) return { request: null, error: 'Choose a valid result name of at most 64 characters.' };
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
    if (method !== 'epoch_folding' && method !== 'z2_n') return { request: null, error: 'Choose a supported search method.' };
    if (!integer(nharm, 1, 16)) return { request: null, error: 'Choose 1–16 integer harmonics.' };
    if (source && source.n_events * count * (method === 'z2_n' ? nharm : 1) > 100_000_000) return { request: null, error: 'Reduce frequency samples, harmonics or source photons to stay within the event-frequency work budget.' };
    if (source?.gti_count && count * source.gti_count * nbin > 50_000_000) return { request: null, error: 'Reduce frequency samples or phase bins to stay within the GTI exposure work budget.' };
    return { request: { ...common, frequency_min: minimum, frequency_max: maximum, frequency_count: count, method: method as PulsarMethod, nharm }, error: '' };
  }
  const frequency = finite(draft.text('frequency'));
  if (frequency === null || frequency < 1e-12 || frequency > 1e6) return { request: null, error: 'Frequency must lie between 1e-12 and 1e6 Hz.' };
  if (operation === 'phaseogram') {
    const nt = finite(draft.text('nt'));
    if (!integer(nt, 1, 512)) return { request: null, error: 'Choose 1–512 integer time bins.' };
    if (source?.gti_count && source.gti_count * nbin * nt > 50_000_000) return { request: null, error: 'Reduce time or phase bins to stay within the GTI exposure work budget.' };
    return { request: { ...common, frequency, nt }, error: '' };
  }
  return { request: { ...common, frequency }, error: '' };
}
