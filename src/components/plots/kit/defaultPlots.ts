/**
 * Plot components for each registered result kind's default_plot, as listed
 * by GET /api/results/kinds (python-backend/services/result_registry.py).
 */
export const DEFAULT_PLOT_COMPONENTS = {
  event_list: 'EventList page histograms',
  lightcurve: 'LightCurve page chart',
  spectrum: 'SpectrumPlot',
  cross_spectrum: 'SpectrumPlot',
  image_2d: 'Image2DPlot',
  power_colors: 'PowerColors page chart',
  time_lags: 'SpectrumPlot',
  coherence: 'SpectrumPlot',
  energy_spectrum: 'Var-energy page spectrum against energy',
  variable_energy_spectrum: 'VariableEnergySpectrum page counts, rms and lag panels',
  correlation: 'Correlation page correlation against time lag',
  deadtime_pds: 'DeadTimeCorrections page uncorrected and corrected PDS',
  fad_correction: 'DeadTimeCorrections page FAD-corrected periodograms',
  color_diagrams: 'ColorDiagrams page colour-colour, hardness-intensity and time-series plots',
  table: 'NumericResultTable',
  psd_fit: 'PSDModelingWorkbench model and ratio plots',
  psd_posterior: 'PSDMCMCWorkbench predictive, trace and marginal plots',
  psd_assessment: 'PSDAssessmentWorkbench model comparison and calibration plots',
  simulated_observation: 'Simulator observation light curve and power spectrum plots',
  qpo_recovery: 'Simulator injection recovery calibration and fraction plots',
  pulsar_fold: 'Pulsar folded count-rate profile',
  pulsar_search: 'Pulsar frequency search and candidate statistics',
  pulsar_phaseogram: 'Pulsar phase against time and integrated profile',
  pulse_profile: 'PulseProfilePlot',
  posterior: 'CornerPlot',
} as const;

export type DefaultPlotId = keyof typeof DEFAULT_PLOT_COMPONENTS;
