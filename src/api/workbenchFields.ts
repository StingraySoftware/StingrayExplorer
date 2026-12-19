/**
 * Logical field names for saved import and utility workspaces.
 * The values are permanent v1 project aliases, independent of source paths
 * and control order. Use a logical identifier directly for new fields.
 */
export const archiveSearchFields = {
  searchMode: 'DataIngestion/HeasarcBrowserPanel.tsx:searchMode:1',
  selectedMission: 'DataIngestion/HeasarcBrowserPanel.tsx:selectedMission:2',
  sourceName: 'DataIngestion/HeasarcBrowserPanel.tsx:sourceName:3',
  ra: 'DataIngestion/HeasarcBrowserPanel.tsx:ra:4',
  dec: 'DataIngestion/HeasarcBrowserPanel.tsx:dec:5',
  searchRadius: 'DataIngestion/HeasarcBrowserPanel.tsx:searchRadius:6',
  maxResults: 'archive:region:maxResults',
  obsidInput: 'DataIngestion/HeasarcBrowserPanel.tsx:obsidInput:7',
  showFilters: 'DataIngestion/HeasarcBrowserPanel.tsx:showFilters:8',
  minExposure: 'DataIngestion/HeasarcBrowserPanel.tsx:minExposure:9',
  startDate: 'DataIngestion/HeasarcBrowserPanel.tsx:startDate:10',
  endDate: 'DataIngestion/HeasarcBrowserPanel.tsx:endDate:11',
  isSearching: 'DataIngestion/HeasarcBrowserPanel.tsx:isSearching:12',
  searchMessage: 'DataIngestion/HeasarcBrowserPanel.tsx:searchMessage:13',
  dateSortOrder: 'DataIngestion/HeasarcBrowserPanel.tsx:dateSortOrder:14',
} as const;

export const ingestionFields = {
  fileFormat: 'DataIngestion/index.tsx:fileFormat:1',
  useSameSettings: 'DataIngestion/index.tsx:useSameSettings:2',
  expandedFileSettings: 'DataIngestion/index.tsx:expandedFileSettings:3',
  showAdvancedOptions: 'DataIngestion/index.tsx:showAdvancedOptions:4',
  additionalColumns: 'DataIngestion/index.tsx:additionalColumns:5',
  eventNotes: 'DataIngestion/index.tsx:eventNotes:8',
  highPrecision: 'DataIngestion/index.tsx:highPrecision:9',
  skipChecks: 'DataIngestion/index.tsx:skipChecks:10',
  trueLazyMode: 'DataIngestion/index.tsx:trueLazyMode:11',
  timeRangeStart: 'DataIngestion/index.tsx:timeRangeStart:12',
  timeRangeEnd: 'DataIngestion/index.tsx:timeRangeEnd:13',
  eventCountStart: 'DataIngestion/index.tsx:eventCountStart:14',
  eventCount: 'DataIngestion/index.tsx:eventCount:15',
  dataInputTab: 'DataIngestion/index.tsx:dataInputTab:16',
  urlEventListName: 'DataIngestion/index.tsx:urlEventListName:17',
  urlFormat: 'DataIngestion/index.tsx:urlFormat:18',
  previewTabValue: 'DataIngestion/index.tsx:previewTabValue:20',
  saveEventListName: 'DataIngestion/index.tsx:saveEventListName:21',
  selectedSaveFormat: 'DataIngestion/index.tsx:selectedSaveFormat:22',
} as const;

export const gtiPlotFields = {
  chart: 'Utilities/GTI/GtiCommon.tsx:chart:1',
} as const;

export const gtiInspectionFields = {
  eventListName: 'Utilities/GTI/InspectionPanel.tsx:eventListName:1',
} as const;

export const gtiMaskFields = {
  chart: 'Utilities/GTI/MaskSavePanel.tsx:chart:1',
  eventListName: 'Utilities/GTI/MaskSavePanel.tsx:eventListName:1',
} as const;

export const gtiSegmentationFields = {
  chart: 'Utilities/GTI/SegmentationPanel.tsx:chart:1',
  fixedSize: 'Utilities/GTI/SegmentationPanel.tsx:fixedSize:1',
  exposurePerChunk: 'Utilities/GTI/SegmentationPanel.tsx:exposurePerChunk:2',
  separationThreshold: 'Utilities/GTI/SegmentationPanel.tsx:separationThreshold:3',
} as const;

export const gtiSetsFields = {
  rightRows: 'Utilities/GTI/SetOperationsPanel.tsx:rightRows:1',
  operation: 'Utilities/GTI/SetOperationsPanel.tsx:operation:2',
  observationStart: 'Utilities/GTI/SetOperationsPanel.tsx:observationStart:3',
  observationStop: 'Utilities/GTI/SetOperationsPanel.tsx:observationStop:4',
} as const;

export const gtiValidationFields = {
  rows: 'Utilities/GTI/ValidationPanel.tsx:rows:1',
  timeReference: 'Utilities/GTI/ValidationPanel.tsx:timeReference:2',
} as const;

export const gtiFields = {
  tab: 'Utilities/GTI/index.tsx:tab:1',
  setRows: 'Utilities/GTI/index.tsx:setRows:2',
  setTimeReference: 'Utilities/GTI/index.tsx:setTimeReference:3',
  maskRows: 'Utilities/GTI/index.tsx:maskRows:4',
  segmentRows: 'Utilities/GTI/index.tsx:segmentRows:5',
  segmentTimeReference: 'Utilities/GTI/index.tsx:segmentTimeReference:6',
} as const;

export const ioFields = {
  piChart: 'Utilities/IO/index.tsx:chart:1',
  piText: 'Utilities/IO/index.tsx:piText:1',
  eventChart: 'Utilities/IO/index.tsx:chart:2',
  sourceEventList: 'Utilities/IO/index.tsx:sourceEventList:2',
  saveAs: 'Utilities/IO/index.tsx:saveAs:3',
  objectKey: 'Utilities/IO/index.tsx:objectKey:4',
  format: 'Utilities/IO/index.tsx:format:5',
  tab: 'Utilities/IO/index.tsx:tab:6',
} as const;

export const rebinFields = {
  chart: 'Utilities/Misc/index.tsx:chart:1',
  mode: 'Utilities/Misc/index.tsx:mode:1',
  xText: 'Utilities/Misc/index.tsx:xText:2',
  yText: 'Utilities/Misc/index.tsx:yText:3',
  resolution: 'Utilities/Misc/index.tsx:resolution:4',
  factor: 'Utilities/Misc/index.tsx:factor:5',
  oldResolution: 'Utilities/Misc/index.tsx:oldResolution:6',
  method: 'Utilities/Misc/index.tsx:method:7',
} as const;

export const baselineFields = {
  chart: 'Utilities/Misc/index.tsx:chart:2',
  xText: 'Utilities/Misc/index.tsx:xText:8',
  yText: 'Utilities/Misc/index.tsx:yText:9',
  lambda: 'Utilities/Misc/index.tsx:lambda:10',
  asymmetry: 'Utilities/Misc/index.tsx:asymmetry:11',
  iterations: 'Utilities/Misc/index.tsx:iterations:12',
  offsetCorrection: 'Utilities/Misc/index.tsx:offsetCorrection:13',
} as const;

export const windowFields = {
  chart: 'Utilities/Misc/index.tsx:chart:3',
  sampleCount: 'Utilities/Misc/index.tsx:sampleCount:14',
  windowType: 'Utilities/Misc/index.tsx:windowType:15',
} as const;

export const errorsFields = {
  poissonChart: 'Utilities/Misc/index.tsx:chart:4',
  meanChart: 'Utilities/Misc/index.tsx:chart:5',
  mode: 'Utilities/Misc/index.tsx:mode:23',
  countsText: 'Utilities/Misc/index.tsx:countsText:24',
  matrixText: 'Utilities/Misc/index.tsx:matrixText:25',
  meanText: 'Utilities/Misc/index.tsx:meanText:26',
} as const;

export const energyRangesFields = {
  chart: 'Utilities/Misc/index.tsx:chart:6',
  source: 'Utilities/Misc/index.tsx:source:27',
  energiesText: 'Utilities/Misc/index.tsx:energiesText:28',
  eventList: 'Utilities/Misc/index.tsx:eventList:29',
  rangeCount: 'Utilities/Misc/index.tsx:rangeCount:30',
  minimum: 'Utilities/Misc/index.tsx:minimum:31',
  maximum: 'Utilities/Misc/index.tsx:maximum:32',
  unit: 'Utilities/Misc/index.tsx:unit:33',
} as const;

export const samplingFields = {
  mode: 'Utilities/Misc/index.tsx:mode:16',
  fftLength: 'Utilities/Misc/index.tsx:fftLength:17',
  proposedBinTime: 'Utilities/Misc/index.tsx:proposedBinTime:18',
  powerValue: 'Utilities/Misc/index.tsx:powerValue:19',
  segmentSize: 'Utilities/Misc/index.tsx:segmentSize:20',
  dt: 'Utilities/Misc/index.tsx:dt:21',
  tolerance: 'Utilities/Misc/index.tsx:tolerance:22',
} as const;

export const miscFields = {
  tab: 'Utilities/Misc/index.tsx:tab:34',
} as const;

export const missionIdentificationFields = {
  sourceType: 'Utilities/MissionIO/IdentificationPanel.tsx:sourceType:1',
  eventListName: 'Utilities/MissionIO/IdentificationPanel.tsx:eventListName:2',
  overrides: 'Utilities/MissionIO/IdentificationPanel.tsx:overrides:3',
} as const;

export const missionInterpretationFields = {
  overrides: 'Utilities/MissionIO/InterpretationPanel.tsx:overrides:1',
} as const;

export const missionDatabaseFields = {
  mission: 'Utilities/MissionIO/MissionDatabasePanel.tsx:mission:1',
  instrument: 'Utilities/MissionIO/MissionDatabasePanel.tsx:instrument:2',
  mode: 'Utilities/MissionIO/MissionDatabasePanel.tsx:mode:3',
} as const;

export const roughConversionFields = {
  chart: 'Utilities/MissionIO/RoughConversionPanel.tsx:chart:1',
  sourceType: 'Utilities/MissionIO/RoughConversionPanel.tsx:sourceType:1',
  piText: 'Utilities/MissionIO/RoughConversionPanel.tsx:piText:2',
  eventListName: 'Utilities/MissionIO/RoughConversionPanel.tsx:eventListName:3',
  overrides: 'Utilities/MissionIO/RoughConversionPanel.tsx:overrides:4',
  epochMjd: 'Utilities/MissionIO/RoughConversionPanel.tsx:epochMjd:5',
  detectorText: 'Utilities/MissionIO/RoughConversionPanel.tsx:detectorText:6',
  saveDerived: 'Utilities/MissionIO/RoughConversionPanel.tsx:saveDerived:7',
  saveAs: 'Utilities/MissionIO/RoughConversionPanel.tsx:saveAs:8',
} as const;

export const missionFields = {
  activeTab: 'Utilities/MissionIO/index.tsx:activeTab:1',
} as const;

export const gaussianFields = {
  inputMode: 'Utilities/StatisticalFunctions/GaussianPanel.tsx:inputMode:1',
  rawValue: 'Utilities/StatisticalFunctions/GaussianPanel.tsx:rawValue:2',
  sidedness: 'Utilities/StatisticalFunctions/GaussianPanel.tsx:sidedness:3',
} as const;

export const limitsFields = {
  tool: 'Utilities/StatisticalFunctions/LimitsWorkbench.tsx:tool:1',
} as const;

export const probabilityFields = {
  tool: 'Utilities/StatisticalFunctions/ProbabilityWorkbench.tsx:tool:1',
} as const;

export const trialCorrectionFields = {
  direction: 'Utilities/StatisticalFunctions/TrialCorrectionPanel.tsx:direction:1',
  rawProbability: 'Utilities/StatisticalFunctions/TrialCorrectionPanel.tsx:rawProbability:2',
  rawTrials: 'Utilities/StatisticalFunctions/TrialCorrectionPanel.tsx:rawTrials:3',
} as const;

export const statisticsFields = {
  tab: 'Utilities/StatisticalFunctions/index.tsx:tab:1',
} as const;

export const confidenceFields = {
  power: 'Utilities/StatisticalFunctions/LimitPanels.tsx:confidence:power:1',
  n: 'Utilities/StatisticalFunctions/LimitPanels.tsx:confidence:n:1',
  c: 'Utilities/StatisticalFunctions/LimitPanels.tsx:confidence:c:1',
  averaged: 'Utilities/StatisticalFunctions/LimitPanels.tsx:confidence:averaged:1',
} as const;

export const upperLimitFields = {
  power: 'Utilities/StatisticalFunctions/LimitPanels.tsx:upper:power:1',
  n: 'Utilities/StatisticalFunctions/LimitPanels.tsx:upper:n:1',
  c: 'Utilities/StatisticalFunctions/LimitPanels.tsx:upper:c:1',
  averaged: 'Utilities/StatisticalFunctions/LimitPanels.tsx:upper:averaged:1',
  counts: 'Utilities/StatisticalFunctions/LimitPanels.tsx:upper:counts:1',
  fftCorr: 'Utilities/StatisticalFunctions/LimitPanels.tsx:upper:fftCorr:1',
  nyquist: 'Utilities/StatisticalFunctions/LimitPanels.tsx:upper:nyquist:1',
} as const;

export const modulationFields = {
  quantity: 'Utilities/StatisticalFunctions/LimitPanels.tsx:convert:quantity:1',
  value: 'Utilities/StatisticalFunctions/LimitPanels.tsx:convert:value:1',
  counts: 'Utilities/StatisticalFunctions/LimitPanels.tsx:convert:counts:1',
} as const;
