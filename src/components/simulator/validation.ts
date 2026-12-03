import type { FitParameterInput } from '@/api/modelingApi';
import type { ObservationRecipe } from '@/types/simulator';
import { simulatorDraftRecord, type useObservationDraft, type useRecoveryDraft } from '@/api/simulatorDraft';

export const simulatorNumber = (text: string): number | null =>
  text.trim() !== '' && Number.isFinite(Number(text)) ? Number(text) : null;
export const simulatorInteger = (value: number | null, lower: number, upper: number): value is number =>
  value !== null && Number.isInteger(value) && value >= lower && value <= upper;
export const validSimulatorName = (value: string): boolean => /^[A-Za-z0-9][A-Za-z0-9 _.-]{0,63}$/.test(value);
const aligned = (value: number, dt: number): boolean => Number.isFinite(value / dt) && Math.abs(value / dt - Math.round(value / dt)) <= 1e-9;

export function parseSimulatorGTI(text: string): number[][] | null {
  if (!text.trim()) return null;
  const parsed: unknown = text.trim().startsWith('[') ? JSON.parse(text) : text.trim().split(/\n+/).map((line) => {
    const fields = line.includes(',') ? line.split(',').map((field) => field.trim()) : line.trim().split(/\s+/);
    return fields.some((field) => field === '') ? [] : fields.map(Number);
  });
  if (!Array.isArray(parsed) || !parsed.length || parsed.some((row) => !Array.isArray(row) || row.length !== 2 || row.some((value) => typeof value !== 'number' || !Number.isFinite(value)))) {
    throw new Error('Enter GTIs as [[start,end],…] or one start,end pair per line.');
  }
  return parsed as number[][];
}

export function observationInputs(draft: ReturnType<typeof useObservationDraft>) {
  const values = {
    duration: simulatorNumber(draft.text('duration')), dt: simulatorNumber(draft.text('dt')),
    mean_rate: simulatorNumber(draft.text('meanRate')), red_rms: simulatorNumber(draft.text('redRms')),
    red_timescale: simulatorNumber(draft.text('redTimescale')), qpo_rms: simulatorNumber(draft.text('qpoRms')),
    qpo_frequency: simulatorNumber(draft.text('qpoFrequency')), qpo_fwhm: simulatorNumber(draft.text('qpoFwhm')),
    segment_size: simulatorNumber(draft.text('segmentSize')),
  };
  let error = '';
  let gti: number[][] | null = null;
  try { gti = parseSimulatorGTI(draft.text('gtiText')); }
  catch (problem) { error = problem instanceof Error ? problem.message : 'The GTI text is invalid.'; }
  const finite = Object.values(values).every((value) => value !== null);
  let recipe: ObservationRecipe | null = null;
  if (!finite) error ||= 'Enter finite values for every generator parameter.';
  else {
    const row = values as Record<keyof typeof values, number>;
    const n = row.duration / row.dt;
    if (row.duration <= 0 || row.dt <= 0 || !aligned(row.duration, row.dt) || n < 4 || n > 262144) {
      error ||= 'Duration and time bin must define 4–262,144 complete grid bins.';
    }
    if (row.mean_rate <= 0 || row.duration * row.mean_rate > 2000000) error ||= 'Choose a positive mean rate with at most 2,000,000 expected full-grid photons.';
    if (row.red_rms < 0 || row.red_rms > 1 || row.qpo_rms < 0 || row.qpo_rms > 1 || row.red_timescale <= 0 || row.qpo_fwhm <= 0) error ||= 'Component rms controls must be between 0 and 1; timescale and latent width must be positive.';
    if (row.qpo_frequency <= 0 || row.qpo_frequency >= 0.5 / row.dt) error ||= 'The oscillator centroid must be strictly between zero and Nyquist.';
    if (row.segment_size <= 0 || row.segment_size > row.duration || !aligned(row.segment_size, row.dt) || row.segment_size / row.dt < 4) error ||= 'PSD segment length must contain at least four complete bins and fit within the duration.';
    if (gti?.some(([start, end], index) => start < 0 || start >= end || end > row.duration || !aligned(start, row.dt) || !aligned(end, row.dt) || (index > 0 && start < gti![index - 1][1]))) {
      error ||= 'GTIs must be sorted, nonoverlapping complete-bin intervals inside the observation.';
    }
    if (gti && gti.length > 1024) error ||= 'Use at most 1,024 explicit good-time intervals.';
    const segmentBins = Math.round(row.segment_size / row.dt);
    const intervals = gti ?? [[0, row.duration]];
    if (segmentBins > 0 && intervals.reduce((sum, [start, end]) => sum + Math.floor((Math.round(end / row.dt) - Math.round(start / row.dt)) / segmentBins), 0) < 1) error ||= 'The observing window must contain at least one complete PSD segment.';
    const exposure = gti ? gti.reduce((sum, [start, end]) => sum + end - start, 0) : row.duration;
    if (draft.flag('generateEvents') && exposure * row.mean_rate > 80000) error ||= 'Event output is limited to 80,000 expected observed photons; reduce exposure/rate or turn off event generation.';
    if (!error) recipe = { ...row, gti, generate_events: draft.flag('generateEvents') };
  }
  const seed = simulatorNumber(draft.text('seed'));
  if (!simulatorInteger(seed, 0, 4294967295)) error ||= 'Enter an integer observation seed from 0 to 4,294,967,295.';
  const outputName = draft.text('outputName').trim();
  const suffixes = ['_lc', '_psd', ...(draft.flag('generateEvents') ? ['_events'] : [])];
  if (!validSimulatorName(outputName) || suffixes.some((suffix) => !validSimulatorName(outputName + suffix))) error ||= 'Choose a valid short output name that leaves room for native dataset suffixes.';
  if (draft.malformed) error ||= 'Repair the saved observation draft before generation.';
  return { recipe, seed, outputName, error };
}

export const RECOVERY_PARAMETERS = [
  { name: 'noise', label: 'Noise level' },
  { name: 'continuum_amplitude', label: 'Continuum amplitude' },
  { name: 'continuum_index', label: 'Continuum index' },
  { name: 'lorentzian_amplitude', label: 'Lorentzian peak height' },
  { name: 'lorentzian_frequency', label: 'Lorentzian centroid (Hz)' },
  { name: 'lorentzian_fwhm', label: 'Lorentzian FWHM (Hz)' },
] as const;

export function recoveryInputs(draft: ReturnType<typeof useRecoveryDraft>, recipe?: ObservationRecipe) {
  let error = '';
  const calibrationTrials = simulatorNumber(draft.text('calibrationTrials'));
  const nullTrials = simulatorNumber(draft.text('nullTrials'));
  const injectionTrials = simulatorNumber(draft.text('injectionTrials'));
  const alpha = simulatorNumber(draft.text('alpha'));
  const seed = simulatorNumber(draft.text('seed'));
  const minimum = simulatorNumber(draft.text('minFreq'));
  const maximum = simulatorNumber(draft.text('maxFreq'));
  const maxIterations = simulatorNumber(draft.text('maxIterations'));
  const starts = simulatorNumber(draft.text('starts'));
  const tolerance = draft.text('localizationTolerance').trim() ? simulatorNumber(draft.text('localizationTolerance')) : null;
  if (!simulatorInteger(calibrationTrials, 32, 2048) || !simulatorInteger(nullTrials, 32, 2048) || !simulatorInteger(injectionTrials, 32, 2048)) error ||= 'Each phase needs 32–2,048 trials; injection trials apply to every level.';
  const levelFields = draft.text('injectionRms').split(',').map((field) => field.trim());
  const injectionRms = levelFields.map((field) => field === '' ? NaN : Number(field));
  if (injectionRms.length < 1 || injectionRms.length > 8 || injectionRms.some((value) => !Number.isFinite(value) || value <= 0 || value > 1) || new Set(injectionRms).size !== injectionRms.length) error ||= 'Enter 1–8 distinct positive injection rms levels at most 1, separated by commas without empty entries.';
  if (alpha === null || alpha < 0.01 || alpha > 0.5 || (calibrationTrials !== null && alpha < 1 / (calibrationTrials + 1))) error ||= 'Choose alpha from 0.01 to 0.5 that the calibration trial count can resolve.';
  if (!simulatorInteger(seed, 0, 4294967295)) error ||= 'Enter an integer recovery seed from 0 to 4,294,967,295.';
  if (minimum === null || maximum === null || minimum < 0 || minimum >= maximum) error ||= 'Choose a nonnegative ordered fitted frequency band.';
  if (draft.text('localizationTolerance').trim() && (tolerance === null || tolerance <= 0)) error ||= 'Localization tolerance must be positive; leave it blank to use the generator width.';
  const raw = draft.value('parameters');
  const parameters: Record<string, FitParameterInput> = {};
  if (!simulatorDraftRecord(raw) || Object.keys(raw).length !== RECOVERY_PARAMETERS.length) error ||= 'Review or reset the six explicit fit parameter rows.';
  for (const definition of RECOVERY_PARAMETERS) {
    const row = simulatorDraftRecord(raw) && simulatorDraftRecord(raw[definition.name]) ? raw[definition.name] as Record<string, unknown> : {};
    const value = typeof row.value === 'string' ? simulatorNumber(row.value) : null;
    const lower = typeof row.lower === 'string' ? simulatorNumber(row.lower) : null;
    const upper = typeof row.upper === 'string' ? simulatorNumber(row.upper) : null;
    if (value === null || lower === null || upper === null || typeof row.fixed !== 'boolean' || value < lower || value > upper || lower > upper || (!row.fixed && lower === upper) ||
      (['noise', 'lorentzian_fwhm'].includes(definition.name) && lower <= 0) ||
      (['continuum_amplitude', 'lorentzian_amplitude', 'lorentzian_frequency'].includes(definition.name) && lower < 0)) error ||= `${definition.label}: choose finite starts and physical bounds, with an explicit fixed/free choice.`;
    else parameters[definition.name] = { value, lower, upper, fixed: row.fixed };
  }
  if (parameters.lorentzian_amplitude && (parameters.lorentzian_amplitude.fixed || parameters.lorentzian_amplitude.lower !== 0 || parameters.lorentzian_amplitude.upper <= 0)) error ||= 'The added Lorentzian amplitude must be free with a lower bound of zero.';
  const searchesCentroid = parameters.lorentzian_frequency && !parameters.lorentzian_frequency.fixed;
  if (!simulatorInteger(maxIterations, 20, 3000) || !simulatorInteger(starts, searchesCentroid ? 2 : 1, 5)) error ||= 'Use 20–3,000 iterations and 2–5 starts for a searched centroid, or 1–5 for a fixed centroid.';
  const rows = calibrationTrials !== null && nullTrials !== null && injectionTrials !== null ? calibrationTrials + nullTrials + injectionTrials * injectionRms.length : null;
  if (rows !== null && rows > 4096) error ||= 'The complete experiment is limited to 4,096 requested trials.';
  if (recipe && rows !== null) {
    const n = recipe.duration / recipe.dt;
    if (2 * rows * n > 4000000) error ||= 'The requested full rate/count trajectories exceed 4,000,000 cells. Reduce trial counts or generate a shorter observation design.';
    if (minimum !== null && maximum !== null && maxIterations !== null && starts !== null) {
      const segmentBins = Math.round(recipe.segment_size / recipe.dt);
      const resolution = 1 / (segmentBins * recipe.dt);
      const last = Math.floor((segmentBins - 1) / 2);
      let bins = 0, firstFrequency = 0, lastFrequency = 0;
      for (let index = 1; index <= last; index += 1) {
        const frequency = index * resolution;
        if (frequency >= minimum && frequency <= maximum) {
          if (!bins) firstFrequency = frequency;
          lastFrequency = frequency;
          bins += 1;
        }
      }
      const free = Object.values(parameters).filter((parameter) => !parameter.fixed).length;
      if (bins < Math.max(3, free + 1) || bins > 8192) error ||= 'The fitted band needs more bins than free parameters and at most 8,192 bins.';
      if (rows * bins * starts * maxIterations * 2 > 500000000) error ||= 'The experiment exceeds the 500,000,000 fit-bin iteration work limit. Reduce trials, starts, iterations or fitted bandwidth.';
      const width = parameters.lorentzian_fwhm;
      const minimumWidth = width && (width.fixed ? width.value : width.lower);
      if (minimumWidth !== undefined && minimumWidth < resolution && Math.abs(minimumWidth - resolution) > resolution * 1e-12) error ||= 'Use a Lorentzian width no narrower than the original Fourier resolution.';
      const centroid = parameters.lorentzian_frequency;
      if (centroid && bins && ((centroid.fixed ? centroid.value : centroid.lower) < firstFrequency || (centroid.fixed ? centroid.value : centroid.upper) > lastFrequency)) error ||= 'The declared centroid search or fixed template must stay inside the actual fitted Fourier bins.';
    }
  }
  const outputName = draft.text('outputName').trim();
  if (!validSimulatorName(outputName)) error ||= 'Choose a valid unique recovery product name.';
  if (draft.malformed) error ||= 'Repair the saved recovery draft before starting an experiment.';
  return { calibrationTrials, nullTrials, injectionTrials, injectionRms, alpha, seed, minimum, maximum, maxIterations, starts, tolerance, parameters, rows, outputName, error };
}
