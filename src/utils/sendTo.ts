import { lombScargleFields, quickLookFields } from '@/api/quickLookFields';
import type { EventSelection } from '@/api/selectionApi';
import { selectionToDraft, type SelectionDraft } from './eventSelection';

/** One "Send to" destination: a page and the inputs it is opened with. */
export interface SendAction {
  label: string;
  route: string;
  /** Workspace fields of the destination page, keyed as that page reads them. */
  fields: Record<string, unknown>;
}

/** A destination that is not available for this result, with the reason. */
export interface UnavailableSendAction {
  label: string;
  reason: string;
}

const PS = quickLookFields.PowerSpectrum;
const APS = quickLookFields.AvgPowerSpectrum;
const DPS = quickLookFields.DynamicalPowerSpectrum;

/** Inputs that describe an event-list analysis, as the source page holds them. */
export interface EventListInputs {
  eventList: string;
  datasetId?: string;
  segmentSize?: number;
  selection: SelectionDraft;
  dt: string;
  norm: string;
}

export function lightcurveToSpectra(
  lightcurveName: string,
  resultId?: string,
  averaged?: { segment_size: number; norm: string } | null,
): SendAction[] {
  return [
    {
      label: 'Power spectrum',
      route: '/quicklook/power-spectrum',
      fields: {
        [PS.source]: 'lightcurve',
        [PS.lightcurve]: lightcurveName,
        [PS.lightcurveId]: resultId ?? '',
      },
    },
    {
      label: 'Averaged power spectrum',
      route: '/quicklook/avg-power-spectrum',
      fields: {
        [APS.source]: 'lightcurve',
        [APS.lightcurve]: lightcurveName,
        [APS.lightcurveId]: resultId ?? '',
        ...(averaged ? {
          [APS.segmentSize]: String(averaged.segment_size),
          [APS.norm]: averaged.norm,
        } : {}),
      },
    },
    ...(resultId ? [{
      label: 'Lomb–Scargle',
      route: '/quicklook/lomb-scargle',
      fields: { [lombScargleFields.source]: lightcurveName, [lombScargleFields.identity]: resultId },
    }] : []),
  ];
}

export function eventSpectrumTo(
  inputs: EventListInputs,
  include: Array<'averaged' | 'dynamical'>
): SendAction[] {
  const actions: SendAction[] = [];
  if (include.includes('averaged')) {
    actions.push({
      label: 'Averaged power spectrum',
      route: '/quicklook/avg-power-spectrum',
      fields: {
        [APS.source]: 'event_list',
        [APS.eventList]: inputs.eventList,
        'QuickLook/AvgPowerSpectrum:datasetId': inputs.datasetId ?? '',
        [APS.selection]: inputs.selection,
        [APS.dt]: inputs.dt,
        [APS.norm]: inputs.norm,
      },
    });
  }
  if (include.includes('dynamical')) {
    actions.push({
      label: 'Dynamical power spectrum',
      route: '/quicklook/dynamical-power-spectrum',
      fields: {
        [DPS.eventList]: inputs.eventList,
        'QuickLook/DynamicalPowerSpectrum:datasetId': inputs.datasetId ?? '',
        ...(inputs.segmentSize !== undefined ? { [DPS.segmentSize]: String(inputs.segmentSize) } : {}),
        [DPS.selection]: inputs.selection,
        [DPS.dt]: inputs.dt,
        [DPS.norm]: inputs.norm,
      },
    });
  }
  return actions;
}

/** Contextual reasons for unavailable destinations. */
export const FUTURE_SEND_TARGETS: UnavailableSendAction[] = [
  { label: 'Fit a model', reason: 'Store an eligible power spectrum first.' },
  { label: 'Pulse TOAs', reason: 'Pulse arrival-time extraction is unavailable.' },
];

/**
 * "Send to" actions for a power-spectrum result, built from the inputs the
 * result was computed with (as recorded by the analysis runner).
 */
export function spectrumSendTo(
  inputs: Readonly<Record<string, unknown>> | null,
  operation: string,
  include: Array<'averaged' | 'dynamical'>,
  sources?: unknown[],
): { actions: SendAction[]; unavailable: UnavailableSendAction[] } | null {
  if (!inputs || inputs.operation !== operation) return null;
  const source = sources?.[0] as {
    name?: unknown; dataset_id?: unknown; result_id?: unknown; kind?: unknown;
  } | undefined;
  if (Array.isArray(inputs.lightcurve_names)) {
    return { actions: [], unavailable: [{
      label: 'Dynamical power spectrum', reason: 'Choose a single event list for a dynamical spectrum.',
    }] };
  }
  const lightcurve = typeof inputs.lightcurve_name === 'string';
  const expected = lightcurve ? inputs.expected_lightcurve_id : inputs.expected_dataset_id;
  const captured = lightcurve ? source?.result_id : source?.dataset_id;
  // Old projects may only have a submitted name. Never infer a missing ID
  // from today's catalogue, or transfer a conflicting recorded snapshot.
  if ((sources && sources.length > 1) ||
      (source?.name !== undefined && source.name !== (lightcurve ? inputs.lightcurve_name : inputs.event_list_name)) ||
      (source?.kind === 'lightcurve' && !lightcurve) ||
      (expected && captured && expected !== captured)) {
    return { actions: [], unavailable: [{
      label: 'Follow-up spectrum', reason: 'The recorded source does not match the submitted inputs. Check the original observation.',
    }] };
  }
  const id = typeof captured === 'string' && captured ? captured : typeof expected === 'string' ? expected : undefined;
  if (typeof inputs.lightcurve_name === 'string') {
    const averaged = lightcurveToSpectra(inputs.lightcurve_name, id)[1];
    if (typeof inputs.norm === 'string') averaged.fields[APS.norm] = inputs.norm;
    return {
      actions: include.includes('averaged') ? [averaged] : [],
      unavailable: include.includes('dynamical')
        ? [{ label: 'Dynamical power spectrum', reason: 'Dynamical spectra are computed from event lists' }]
        : [],
    };
  }
  if (typeof inputs.event_list_name !== 'string') return null;
  return {
    actions: eventSpectrumTo(
      {
        eventList: inputs.event_list_name,
        datasetId: id,
        segmentSize: typeof inputs.segment_size === 'number' && Number.isFinite(inputs.segment_size)
          ? inputs.segment_size : undefined,
        selection: selectionToDraft(inputs.selection as EventSelection | undefined),
        dt: String(inputs.dt),
        norm: String(inputs.norm),
      },
      include
    ),
    unavailable: [],
  };
}

const LC = quickLookFields.LightCurve;
const PC = quickLookFields.PowerColors;

/**
 * "Send to" actions for a colour-diagram result, built from the inputs it was
 * computed with: the intensity band's light curve (binned at the colour
 * segment length) and the Fourier power colours of the same photons.
 */
export function colorDiagramsSendTo(
  inputs: Readonly<Record<string, unknown>> | null,
  source?: { source_event_list_name?: string; source_dataset_id?: string },
): { actions: SendAction[]; unavailable: UnavailableSendAction[] } | null {
  if (!inputs || inputs.operation !== 'color_evolution') return null;
  if (typeof inputs.event_list_name !== 'string') return null;
  const datasetId = source?.source_dataset_id;
  if (source && (!datasetId || source.source_event_list_name !== inputs.event_list_name)) {
    return { actions: [], unavailable: [{
      label: 'Follow-up analysis',
      reason: 'Recompute the colour diagram to verify the original observation.',
    }] };
  }
  const selection = inputs.selection as EventSelection | undefined;
  const band = inputs.intensity_band as [number, number] | undefined;
  const segment = typeof inputs.segment_size === 'number' ? String(inputs.segment_size) : null;
  const actions: SendAction[] = [];
  if (Array.isArray(band) && band.length === 2) {
    actions.push({
      label: 'Light curve of the intensity band',
      route: '/quicklook/light-curve',
      fields: {
        [LC.eventList]: inputs.event_list_name,
        ...(datasetId ? { 'QuickLook/LightCurve:datasetId': datasetId } : {}),
        [LC.selection]: selectionToDraft({
          ...(selection ?? {}),
          ...(inputs.use_pi === true ? { pi_range: band } : { energy_range: band }),
        }),
        ...(segment !== null ? { [LC.dt]: segment } : {}),
      },
    });
  }
  actions.push({
    label: 'Power colours',
    route: '/quicklook/power-colors',
    fields: {
      [PC.eventList]: inputs.event_list_name,
      ...(datasetId ? { 'QuickLook/PowerColors:datasetId': datasetId } : {}),
      [PC.selection]: selectionToDraft(selection),
      ...(segment !== null ? { [PC.segmentSize]: segment } : {}),
    },
  });
  return { actions, unavailable: [] };
}

/** Prepare a fresh timing calculation using the two observations behind the plot. */
export function crossSpectrumSendTo(
  inputs: Readonly<Record<string, unknown>> | null,
  sources: unknown[] | undefined,
  parameters?: Readonly<Record<string, unknown>>,
): { actions: SendAction[]; unavailable: UnavailableSendAction[] } | null {
  const averaged = inputs?.operation === 'averaged_cross_spectrum';
  if (!inputs || (!averaged && inputs.operation !== 'cross_spectrum')) return null;
  // Event averaging can round the requested segment to a whole FFT grid.
  // Use the physical settings saved with the result, falling back only when
  // an older project has no effective parameter metadata.
  const dt = parameters?.dt ?? inputs.dt;
  const duration = parameters?.segment_size ?? inputs.segment_size;
  const validWidth = (value: unknown) => typeof value === 'number' && Number.isFinite(value) && value > 0;
  const validDuration = !averaged || (validWidth(inputs.segment_size) && validWidth(duration));
  let pair: (page: 'TimeLags' | 'Coherence') => SendAction['fields'];
  const names = inputs.lightcurve_names;
  if (names != null) {
    const ids = inputs.expected_lightcurve_ids;
    const curves = sources as Array<{ kind?: unknown; name?: unknown; result_id?: unknown; dt?: unknown }> | undefined;
    if (!Array.isArray(names) || names.length !== 2 || names[0] === names[1] ||
        !Array.isArray(ids) || ids.length !== 2 || ids[0] === ids[1] ||
        curves?.length !== 2 || !curves.every((curve, i) => curve?.kind === 'lightcurve' &&
          typeof names[i] === 'string' && names[i] && names[i] === curve.name &&
          typeof ids[i] === 'string' && ids[i] && ids[i] === curve.result_id &&
          typeof curve.dt === 'number' && Number.isFinite(curve.dt) && curve.dt > 0 && curve.dt === curves[0].dt) ||
        !validDuration || (parameters?.dt != null && parameters.dt !== curves[0].dt)) {
      return { actions: [], unavailable: [{
        label: 'Timing analysis', reason: 'Recompute the cross spectrum to verify both light curves and bin widths.',
      }] };
    }
    pair = page => ({
      [`QuickLook/${page}:useCurves`]: true,
      [`QuickLook/${page}:selected:curve1`]: names[0],
      [`QuickLook/${page}:selected:curve1Id`]: ids[0],
      [`QuickLook/${page}:selected:curve2`]: names[1],
      [`QuickLook/${page}:selected:curve2Id`]: ids[1],
      ...(averaged ? { [quickLookFields[page].segmentSize]: String(duration) } : {}),
    });
  } else {
    const first = inputs.event_list_1_name;
    const second = inputs.event_list_2_name;
    const expected = inputs.expected_dataset_ids;
    const ids = sources?.map((value, index) => {
      const source = value as { name?: unknown; dataset_id?: unknown } | null;
      return source && source.name === (index === 0 ? first : second) ? source.dataset_id : null;
    });
    if (typeof first !== 'string' || typeof second !== 'string' ||
        ids?.length !== 2 || !ids.every((id) => typeof id === 'string' && id.length > 0) ||
        (first === second && ids[0] !== ids[1]) ||
        (expected != null && (!Array.isArray(expected) || expected.length !== 2 ||
          expected[0] !== ids[0] || expected[1] !== ids[1])) ||
        !validWidth(inputs.dt) || !validWidth(dt) || !validDuration) {
      return { actions: [], unavailable: [{
        label: 'Timing analysis', reason: 'Recompute the cross spectrum to record both source identities and bin widths.',
      }] };
    }
    pair = (page: 'TimeLags' | 'Coherence') => {
      const form = quickLookFields[page];
      const key = form.prefix;
      return {
        [`QuickLook/${page}:useCurves`]: false,
        [form.eventList1]: first,
        [form.eventList2]: second,
        [`QuickLook/${page}:sourceIds`]: ids,
        [`${key}:twoBand`]: first === second && Boolean(inputs.selection_1 && inputs.selection_2),
        [`${key}:selection1`]: selectionToDraft(inputs.selection_1 as EventSelection | undefined),
        [`${key}:selection2`]: selectionToDraft(inputs.selection_2 as EventSelection | undefined),
        [form.dt]: String(dt),
        ...(averaged ? { [form.segmentSize]: String(duration) } : {}),
      };
    };
  }
  const actions: SendAction[] = [{
    label: 'Time lags', route: '/quicklook/time-lags',
    fields: {
      ...pair('TimeLags'),
      [quickLookFields.TimeLags.spectrumType]: averaged ? 'averaged' : 'single',
      [quickLookFields.TimeLags.freqMin]: '',
      [quickLookFields.TimeLags.freqMax]: '',
    },
  }];
  if (averaged) actions.push({ label: 'Coherence', route: '/quicklook/coherence', fields: pair('Coherence') });
  return { actions, unavailable: averaged ? [] : [{
    label: 'Coherence', reason: 'Coherence requires averaged segments. Use an averaged cross spectrum.',
  }] };
}
