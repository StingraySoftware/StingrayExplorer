import { describe, expect, it } from 'vitest';
import { crossSpectrumSendTo, FUTURE_SEND_TARGETS, colorDiagramsSendTo, lightcurveToSpectra, spectrumSendTo } from './sendTo';
import { parseSelectionDraft, selectionToDraft } from './eventSelection';
import handoff from '@/test/rxteCrossHandoff.json';
import catalogue from '@/test/rxteEventCatalog.json';
import crossSpectrum from '@/test/rxteCrossSpectrum.json';

describe('send to', () => {
  it('opens spectra of a stored light curve', () => {
    const [single, averaged] = lightcurveToSpectra('nicer lc');
    expect(single.route).toBe('/quicklook/power-spectrum');
    expect(single.fields).toEqual({
      'QuickLook/PowerSpectrum/index.tsx:source': 'lightcurve',
      'QuickLook/PowerSpectrum/index.tsx:selected:lightcurve': 'nicer lc',
      'QuickLook/PowerSpectrum/index.tsx:selected:lightcurveId': '',
    });
    expect(averaged.route).toBe('/quicklook/avg-power-spectrum');
    expect(averaged.fields['QuickLook/AvgPowerSpectrum/index.tsx:selected:lightcurveId']).toBe('');
    expect(lightcurveToSpectra('second', 'id-two')[1].fields[
      'QuickLook/AvgPowerSpectrum/index.tsx:selected:lightcurveId'
    ]).toBe('id-two');
  });

  it('binds Lomb–Scargle only to an identified light curve', () => {
    expect(lightcurveToSpectra('legacy').some(item => item.route.endsWith('lomb-scargle'))).toBe(false);
    expect(lightcurveToSpectra('gapped', 'lc-78')[2]).toMatchObject({
      route: '/quicklook/lomb-scargle',
      fields: {
        'QuickLook/LombScargle:selected:lightcurve': 'gapped',
        'QuickLook/LombScargle:selected:lightcurveId': 'lc-78',
      },
    });
  });

  it('sends the simulated PSD settings only to the averaged light-curve calculation', () => {
    const [single, averaged] = lightcurveToSpectra('sim lc', 'sim-id', { segment_size: 8, norm: 'leahy' });
    expect(averaged.fields).toMatchObject({
      'QuickLook/AvgPowerSpectrum/index.tsx:selected:lightcurveId': 'sim-id',
      'QuickLook/AvgPowerSpectrum/index.tsx:segmentSize:3': '8',
      'QuickLook/AvgPowerSpectrum/index.tsx:norm:4': 'leahy',
    });
    const [ordinary, unconfigured] = lightcurveToSpectra('sim lc', 'sim-id');
    expect(single).toEqual(ordinary);
    expect(unconfigured.fields).not.toHaveProperty('QuickLook/AvgPowerSpectrum/index.tsx:segmentSize:3');
    expect(unconfigured.fields).not.toHaveProperty('QuickLook/AvgPowerSpectrum/index.tsx:norm:4');
  });

  it('carries an event-list spectrum\'s inputs, including its photon selection', () => {
    const send = spectrumSendTo(
      {
        operation: 'power_spectrum',
        event_list_name: 'obs',
        selection: { energy_range: [3, 10], detector_ids: [0, 1] },
        dt: 0.0625,
        norm: 'frac',
      },
      'power_spectrum',
      ['averaged', 'dynamical']
    );
    expect(send?.actions.map((action) => action.label)).toEqual([
      'Averaged power spectrum',
      'Dynamical power spectrum',
    ]);
    expect(send?.actions[1].fields).toEqual({
      'QuickLook/DynamicalPowerSpectrum/index.tsx:eventList:1': 'obs',
      'QuickLook/DynamicalPowerSpectrum:datasetId': '',
      'QuickLook/DynamicalPowerSpectrum/index.tsx:selection': {
        mode: 'energy', low: '3', high: '10', detectors: '0, 1', timeIntervals: '', gti: '',
      },
      'QuickLook/DynamicalPowerSpectrum/index.tsx:dt:2': '0.0625',
      'QuickLook/DynamicalPowerSpectrum/index.tsx:norm:4': 'frac',
    });
  });

  it('uses the captured source and segment length for a follow-up spectrum', () => {
    const request = { operation: 'averaged_power_spectrum', event_list_name: 'obs',
      dt: 0.125, segment_size: 32, norm: 'abs' };
    const next = spectrumSendTo(request, request.operation, ['dynamical'], [
      { name: 'obs', dataset_id: 'original' },
    ]);
    expect(next?.actions[0].fields).toMatchObject({
      'QuickLook/DynamicalPowerSpectrum:datasetId': 'original',
      'QuickLook/DynamicalPowerSpectrum/index.tsx:segmentSize:3': '32',
    });
    expect(spectrumSendTo(request, request.operation, ['dynamical'], [
      { name: 'other', dataset_id: 'replacement' },
    ])?.actions).toHaveLength(0);
    const fromLightcurve = spectrumSendTo(
      { operation: 'power_spectrum', lightcurve_name: 'lc', norm: 'abs' },
      'power_spectrum', ['averaged'], [{ name: 'lc', kind: 'lightcurve', result_id: 'first' }]
    );
    expect(fromLightcurve?.actions[0].fields).toMatchObject({
      'QuickLook/AvgPowerSpectrum/index.tsx:selected:lightcurveId': 'first',
      'QuickLook/AvgPowerSpectrum/index.tsx:norm:4': 'abs',
    });
  });

  it('explains why a light-curve spectrum cannot become a dynamical spectrum', () => {
    const send = spectrumSendTo(
      { operation: 'power_spectrum', lightcurve_name: 'lc', norm: 'leahy' },
      'power_spectrum',
      ['averaged', 'dynamical']
    );
    expect(send?.actions.map((action) => action.label)).toEqual(['Averaged power spectrum']);
    expect(send?.unavailable[0].label).toBe('Dynamical power spectrum');
  });

  it('offers nothing for other operations and keeps future hooks', () => {
    expect(spectrumSendTo({ operation: 'rebin_spectrum' }, 'power_spectrum', ['averaged'])).toBeNull();
    expect(FUTURE_SEND_TARGETS.map((target) => target.label)).toEqual(['Fit a model', 'Pulse TOAs']);
  });

  it('turns a selection back into an equivalent draft', () => {
    const selection = {
      pi_range: [35, 480] as [number, number],
      time_intervals: [[0, 10], [20, 30]] as Array<[number, number]>,
      gti: [[1, 2]] as Array<[number, number]>,
    };
    expect(parseSelectionDraft(selectionToDraft(selection)).selection).toEqual(selection);
    expect(selectionToDraft(null).mode).toBe('none');
  });
});

describe('colour-diagram send to', () => {
  it('pins both destinations to the captured observation and rejects contradictory sources', () => {
    const request = {
      operation: 'color_evolution', event_list_name: 'obs', segment_size: 16,
      selection: { detector_ids: [1, 3] }, use_pi: true, intensity_band: [200, 600],
    };
    const source = { source_event_list_name: 'obs', source_dataset_id: 'pinned' };
    const sent = colorDiagramsSendTo(request, source);
    expect(sent?.actions[0].fields['QuickLook/LightCurve:datasetId']).toBe('pinned');
    expect(sent?.actions[1].fields['QuickLook/PowerColors:datasetId']).toBe('pinned');
    expect(sent?.actions[0].fields['QuickLook/LightCurve/index.tsx:selection']).toMatchObject({
      mode: 'pi', low: '200', high: '600', detectors: '1, 3',
    });
    expect(sent?.actions[1].fields['QuickLook/PowerColors/index.tsx:selection']).toMatchObject({
      mode: 'none', detectors: '1, 3',
    });
    expect(colorDiagramsSendTo(request, { ...source, source_event_list_name: 'other' })?.actions).toEqual([]);
    expect(colorDiagramsSendTo(request, { ...source, source_dataset_id: '' })?.actions).toEqual([]);
  });

  it('opens the intensity-band light curve and the power colours of the same photons', () => {
    const send = colorDiagramsSendTo({
      operation: 'color_evolution',
      event_list_name: 'obs',
      selection: { time_intervals: [[0, 100]] },
      intensity_band: [0.5, 10],
      segment_size: 16,
      use_pi: false,
    });
    expect(send?.actions.map((action) => action.label)).toEqual([
      'Light curve of the intensity band',
      'Power colours',
    ]);
    expect(send?.actions[0].route).toBe('/quicklook/light-curve');
    expect(send?.actions[0].fields).toEqual({
      'QuickLook/LightCurve/index.tsx:eventList:1': 'obs',
      'QuickLook/LightCurve/index.tsx:selection': {
        mode: 'energy', low: '0.5', high: '10', detectors: '', timeIntervals: '0, 100', gti: '',
      },
      'QuickLook/LightCurve/index.tsx:dt:2': '16',
    });
    expect(send?.actions[1].fields).toEqual({
      'QuickLook/PowerColors/index.tsx:eventList:1': 'obs',
      'QuickLook/PowerColors/index.tsx:selection': {
        mode: 'none', low: '', high: '', detectors: '', timeIntervals: '0, 100', gti: '',
      },
      'QuickLook/PowerColors/index.tsx:segmentSize:3': '16',
    });
  });

  it('keeps PI bands as PI and leaves the binning alone for whole-GTI segments', () => {
    const send = colorDiagramsSendTo({
      operation: 'color_evolution',
      event_list_name: 'obs',
      intensity_band: [30, 1000],
      segment_size: null,
      use_pi: true,
    });
    expect(send?.actions[0].fields).toEqual({
      'QuickLook/LightCurve/index.tsx:eventList:1': 'obs',
      'QuickLook/LightCurve/index.tsx:selection': {
        mode: 'pi', low: '30', high: '1000', detectors: '', timeIntervals: '', gti: '',
      },
    });
    expect(colorDiagramsSendTo({ operation: 'rms_spectrum', event_list_name: 'obs' })).toBeNull();
  });
});

describe('cross-spectrum handoffs', () => {
  // These source snapshots come from actual RXTE M82 cross spectra, checked
  // by tests.test_rxte_cross_handoff. Conflicting metadata is deliberately
  // altered only in the refusal cases below.
  const { request: inputs, sources, parameters } = handoff.rounded;
  const id = sources[0].dataset_id;

  it('pins both source IDs, selections and effective physical bin widths in each averaged destination', () => {
    const send = crossSpectrumSendTo(inputs, sources, parameters);
    expect(send?.actions.map((action) => action.route)).toEqual(['/quicklook/time-lags', '/quicklook/coherence']);
    for (const [index, page] of ['TimeLags', 'Coherence'].entries()) {
      const fields = send!.actions[index].fields;
      const key = `QuickLook/${page}/index.tsx`;
      expect(fields[`QuickLook/${page}:useCurves`]).toBe(false);
      expect(fields[`${key}:twoBand`]).toBe(true);
      expect(fields[`${key}:dt:3`]).toBe('0.0625');
      expect(fields[`${key}:segmentSize:4`]).toBe('8');
      expect(fields[`QuickLook/${page}:sourceIds`]).toEqual([id, id]);
      expect(fields[`${key}:selection1`]).toMatchObject({ mode: 'pi', low: '0', high: '64' });
      expect(fields[`${key}:selection2`]).toMatchObject({ mode: 'pi', low: '64', high: '256' });
    }
  });

  it('keeps the original request duration for legacy records without effective metadata', () => {
    const send = crossSpectrumSendTo(inputs, sources);
    expect(send?.actions[0].fields['QuickLook/TimeLags/index.tsx:segmentSize:4']).toBe('8.01');
  });

  it('refuses nonphysical values in a recorded effective grid', () => {
    expect(crossSpectrumSendTo(inputs, sources, { ...parameters, segment_size: 0 })?.actions).toEqual([]);
    expect(crossSpectrumSendTo(inputs, sources, { ...parameters, dt: NaN })?.actions).toEqual([]);
    const { request, sources: curves, parameters: measured } = handoff.curve;
    expect(crossSpectrumSendTo(request, curves, { ...measured, dt: measured.dt * 2 })?.actions).toEqual([]);
  });

  it('pins stored light curves in order and refuses inconsistent identities or widths', () => {
    const { sources: curves, request, parameters: measured } = handoff.curve;
    const sent = crossSpectrumSendTo(request, curves, measured);
    expect(sent?.actions).toHaveLength(2);
    for (const [i, page] of ['TimeLags', 'Coherence'].entries()) {
      const prefix = 'QuickLook/' + page;
      expect(sent!.actions[i].fields).toMatchObject({
        [prefix + ':useCurves']: true, [prefix + ':selected:curve1']: curves[0].name,
        [prefix + ':selected:curve1Id']: curves[0].result_id, [prefix + ':selected:curve2']: curves[1].name,
        [prefix + ':selected:curve2Id']: curves[1].result_id, [prefix + '/index.tsx:segmentSize:4']: '2',
      });
    }
    expect(crossSpectrumSendTo({ ...request, operation: 'cross_spectrum' }, curves, measured)?.actions).toHaveLength(1);
    for (const override of [{ dt: curves[1].dt * 2 }, { name: curves[0].name }, { result_id: curves[0].result_id }, { kind: 'event' }]) {
      expect(crossSpectrumSendTo(request, [curves[0], { ...curves[1], ...override }])?.actions).toEqual([]);
    }
  });

  it('keeps single lags single and refuses missing or mismatched identities', () => {
    const single = { ...crossSpectrum.single.request, operation: 'cross_spectrum', expected_dataset_ids: [id, id] };
    const send = crossSpectrumSendTo(single, sources);
    expect(send?.actions).toHaveLength(1);
    expect(send?.actions[0].fields['QuickLook/TimeLags/index.tsx:spectrumType:8']).toBe('single');
    expect(send?.unavailable[0].label).toBe('Coherence');
    expect(crossSpectrumSendTo(inputs, [])?.actions).toEqual([]);
    expect(crossSpectrumSendTo(inputs, [sources[0], { ...sources[1], name: catalogue.original[1].name }])?.actions).toEqual([]);
    expect(crossSpectrumSendTo({ operation: 'rebin_spectrum' }, sources)).toBeNull();
  });

  it('refuses contradictory dataset IDs for the same observation or submitted pair', () => {
    const [, soft, hard] = catalogue.original;
    const replacement = catalogue.replaced[2];
    expect(crossSpectrumSendTo(inputs, [sources[0], { ...sources[1], dataset_id: hard.dataset_id }])?.actions).toEqual([]);
    const pair = { ...inputs, event_list_1_name: soft.name, event_list_2_name: hard.name, expected_dataset_ids: [soft.dataset_id, hard.dataset_id] };
    expect(crossSpectrumSendTo(pair, [soft, replacement])?.actions).toEqual([]);
    const sent = crossSpectrumSendTo(pair, [soft, hard]);
    expect(sent?.actions).toHaveLength(2);
    expect(sent?.actions[0].fields['QuickLook/TimeLags:sourceIds']).toEqual([soft.dataset_id, hard.dataset_id]);
    expect(sent?.actions[0].fields['QuickLook/TimeLags/index.tsx:twoBand']).toBe(false);
  });
});
