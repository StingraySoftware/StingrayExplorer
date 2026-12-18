/**
 * Stable QuickLook field identifiers and their version 1 project aliases.
 * The file-like strings below are frozen on-disk names. Moving a component
 * or inserting a new field must not change them or renumber existing fields.
 * New fields can use logical names directly, without a positional suffix.
 */
function page<T extends Record<string, string>>(id: string, aliases: T) {
  const prefix = `QuickLook/${id}/index.tsx`;
  const keys = Object.fromEntries(Object.entries(aliases).map(([field, alias]) =>
    [field, `${prefix}:${alias}`]
  )) as Record<keyof T, string>;
  return { ...keys, prefix };
}

export const quickLookFields = {
  AutoCorrelation: page('AutoCorrelation', {
    eventList: 'eventList:1', selection: 'selection', dt: 'dt:2', mode: 'mode:3', norm: 'norm:4',
    outputName: 'outputName:5', chart1: 'chart:1',
  }),
  AvgCovarianceSpectrum: page('AvgCovarianceSpectrum', {
    eventList: 'eventList:1', selection: 'selection', binTime: 'binTime:2', segmentSize: 'segmentSize:3',
    freqMin: 'freqMin:4', freqMax: 'freqMax:5', energyMin: 'energyMin:6', energyMax: 'energyMax:7',
    nBands: 'nBands:8', logBands: 'logBands:9', refMin: 'refMin:10', refMax: 'refMax:11',
    norm: 'norm:12', logEnergy: 'logEnergy:13', outputName: 'outputName:14', chart1: 'chart:1',
  }),
  AvgCrossSpectrum: page('AvgCrossSpectrum', {
    eventList1: 'eventList1:1', eventList2: 'eventList2:2', dt: 'dt:3', segmentSize: 'segmentSize:4',
    norm: 'norm:5', outputName: 'outputName:6', logX: 'logX:7', logY: 'logY:8',
    rebinFactor: 'rebinFactor:9', logRebin: 'logRebin:10', rebinOutputName: 'rebinOutputName:11',
    chart1: 'chart:1', chart2: 'chart:2',
  }),
  AvgPowerSpectrum: page('AvgPowerSpectrum', {
    eventList: 'eventList:1', selection: 'selection', source: 'source',
    lightcurve: 'selected:lightcurve', dt: 'dt:2', segmentSize: 'segmentSize:3', norm: 'norm:4',
    outputName: 'outputName:5', logX: 'logX:6', logY: 'logY:7', rebinFactor: 'rebinFactor:8',
    logRebin: 'logRebin:9', rebinOutputName: 'rebinOutputName:10', chart1: 'chart:1',
    lightcurveId: 'selected:lightcurveId',
  }),
  Bispectrum: page('Bispectrum', {
    eventList: 'eventList:1', selection: 'selection', dt: 'dt:2', maxlag: 'maxlag:3', scale: 'scale:4',
    windowFn: 'windowFn:5', outputName: 'outputName:6', tab: 'tab:7', logZ: 'logZ:8', chart1: 'chart:1',
  }),
  Coherence: page('Coherence', {
    eventList1: 'eventList1:1', eventList2: 'eventList2:2', dt: 'dt:3', segmentSize: 'segmentSize:4',
    logX: 'logX:5', intrinsicAdjustBias: 'intrinsicAdjustBias:6', chart1: 'chart:1',
  }),
  ColorDiagrams: page('ColorDiagrams', {
    eventList: 'eventList:1', selection: 'selection', usePi: 'usePi:2', color1: 'color1:3',
    color2Enabled: 'color2Enabled:4', color2: 'color2:5', intensity: 'intensity:6',
    wholeGtis: 'wholeGtis:7', segmentSize: 'segmentSize:8', hidColor: 'hidColor:9',
    outputName: 'outputName:10', chart1: 'chart:1', chart2: 'chart:2', chart3: 'chart:3',
    chart4: 'chart:4',
  }),
  CovarianceSpectrum: page('CovarianceSpectrum', {
    eventList: 'eventList:1', selection: 'selection', binTime: 'binTime:2', freqMin: 'freqMin:3',
    freqMax: 'freqMax:4', energyMin: 'energyMin:5', energyMax: 'energyMax:6', nBands: 'nBands:7',
    logBands: 'logBands:8', refMin: 'refMin:9', refMax: 'refMax:10', norm: 'norm:11',
    logEnergy: 'logEnergy:12', outputName: 'outputName:13', chart1: 'chart:1',
  }),
  CrossCorrelation: page('CrossCorrelation', {
    eventList1: 'eventList1:1', eventList2: 'eventList2:2', dt: 'dt:3', mode: 'mode:4', norm: 'norm:5',
    outputName: 'outputName:6', chart1: 'chart:1',
  }),
  CrossSpectrum: page('CrossSpectrum', {
    eventList1: 'eventList1:1', eventList2: 'eventList2:2', dt: 'dt:3', norm: 'norm:4',
    outputName: 'outputName:5', logX: 'logX:6', logY: 'logY:7', rebinFactor: 'rebinFactor:8',
    logRebin: 'logRebin:9', rebinOutputName: 'rebinOutputName:10', chart1: 'chart:1', chart2: 'chart:2',
  }),
  DeadTimeCorrections: page('DeadTimeCorrections', {
    rateMode: 'rateMode:1', knownRate: 'knownRate:2', calculatorDeadTime: 'calculatorDeadTime:3',
    pdsEventList: 'pdsEventList:4', pdsSelection: 'pdsSelection', pdsDt: 'pdsDt:5',
    pdsSegmentSize: 'pdsSegmentSize:6', pdsDeadTime: 'pdsDeadTime:7',
    pdsBackgroundRate: 'pdsBackgroundRate:8', pdsLimitK: 'pdsLimitK:9', pdsLogAxes: 'pdsLogAxes:10',
    fadEventList1: 'fadEventList1:11', fadEventList2: 'fadEventList2:12', fadSelection1: 'fadSelection1',
    fadSelection2: 'fadSelection2', fadDt: 'fadDt:13', fadSegmentSize: 'fadSegmentSize:14',
    fadNorm: 'fadNorm:15', fadSmoothingLength: 'fadSmoothingLength:16',
    showCospectrum: 'showCospectrum:17', pdsOutputName: 'pdsOutputName:18',
    fadOutputName: 'fadOutputName:19', chart1: 'chart:1', chart2: 'chart:2',
  }),
  DynamicalPowerSpectrum: page('DynamicalPowerSpectrum', {
    eventList: 'eventList:1', selection: 'selection', dt: 'dt:2', segmentSize: 'segmentSize:3',
    norm: 'norm:4', outputName: 'outputName:5', logZ: 'logZ:6', background: 'background',
    previewChart: 'previewChart', chart1: 'chart:1',
  }),
  EventList: page('EventList', {
    selected: 'selected:1', tab: 'tab:2', chart1: 'chart:1', chart2: 'chart:2',
  }),
  ExcessVarianceSpectrum: page('ExcessVarianceSpectrum', {
    eventList: 'eventList:1', selection: 'selection', binTime: 'binTime:2', energyMin: 'energyMin:3',
    energyMax: 'energyMax:4', nBands: 'nBands:5', logBands: 'logBands:6',
    normalization: 'normalization:7', outputName: 'outputName:8', chart1: 'chart:1',
  }),
  LagEnergySpectrum: page('LagEnergySpectrum', {
    eventList: 'eventList:1', selection: 'selection', binTime: 'binTime:2', segmentSize: 'segmentSize:3',
    freqMin: 'freqMin:4', freqMax: 'freqMax:5', energyMin: 'energyMin:6', energyMax: 'energyMax:7',
    nBands: 'nBands:8', logBands: 'logBands:9', refMin: 'refMin:10', refMax: 'refMax:11',
    outputName: 'outputName:12', chart1: 'chart:1',
  }),
  LightCurve: page('LightCurve', {
    eventList: 'eventList:1', selection: 'selection', dt: 'dt:2', outputName: 'outputName:3',
    rebinFactor: 'rebinFactor:4', chart1: 'chart:1',
  }),
  PowerColors: page('PowerColors', {
    eventList: 'eventList:1', selection: 'selection', dt: 'dt:2', segmentSize: 'segmentSize:3',
    bands: 'bands:4', chart1: 'chart:1', chart2: 'chart:2', chart3: 'chart:3',
  }),
  PowerSpectrum: page('PowerSpectrum', {
    eventList: 'eventList:1', selection: 'selection', source: 'source',
    lightcurve: 'selected:lightcurve', lightcurveId: 'selected:lightcurveId', dt: 'dt:2', norm: 'norm:3',
    outputName: 'outputName:4', logX: 'logX:5', logY: 'logY:6', rebinFactor: 'rebinFactor:7',
    logRebin: 'logRebin:8', rebinOutputName: 'rebinOutputName:9', chart1: 'chart:1',
  }),
  RmsEnergySpectrum: page('RmsEnergySpectrum', {
    eventList: 'eventList:1', selection: 'selection', binTime: 'binTime:2', segmentSize: 'segmentSize:3',
    freqMin: 'freqMin:4', freqMax: 'freqMax:5', energyMin: 'energyMin:6', energyMax: 'energyMax:7',
    nBands: 'nBands:8', logBands: 'logBands:9', norm: 'norm:10', outputName: 'outputName:11',
    chart1: 'chart:1',
  }),
  TimeLags: page('TimeLags', {
    eventList1: 'eventList1:1', eventList2: 'eventList2:2', dt: 'dt:3', segmentSize: 'segmentSize:4',
    freqMin: 'freqMin:5', freqMax: 'freqMax:6', logX: 'logX:7', spectrumType: 'spectrumType:8',
    lagView: 'lagView:9', chart1: 'chart:1',
  }),
  VariableEnergySpectrum: page('VariableEnergySpectrum', {
    eventList: 'eventList:1', selection: 'selection', binTime: 'binTime:2', segmentSize: 'segmentSize:3',
    freqMin: 'freqMin:4', freqMax: 'freqMax:5', energyMin: 'energyMin:6', energyMax: 'energyMax:7',
    nBands: 'nBands:8', logBands: 'logBands:9', refMin: 'refMin:10', refMax: 'refMax:11',
    logX: 'logX:12', outputName: 'outputName:13', chart1: 'chart:1', chart2: 'chart:2',
    chart3: 'chart:3',
  }),
} as const;

export const lombScargleFields = {
  source: 'QuickLook/LombScargle:selected:lightcurve',
  identity: 'QuickLook/LombScargle:selected:lightcurveId',
  freqMin: 'QuickLook/LombScargle:freqMin',
  freqMax: 'QuickLook/LombScargle:freqMax',
  count: 'QuickLook/LombScargle:nFreq',
  weighted: 'QuickLook/LombScargle:weighted',
  outputName: 'QuickLook/LombScargle:outputName',
};
