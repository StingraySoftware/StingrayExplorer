import { apiClient } from './client';
import type { EventSelection } from './selectionApi';
import type { PowerNorm } from './spectrumApi';

export const panelLabels = {
  lightcurve: 'Light curve',
  power: 'Power spectrum',
  averaged_power: 'Averaged power spectrum',
};
export type Panel = keyof typeof panelLabels;
export interface DashboardConfig {
  version: 1;
  panels: Panel[];
  analysis: { dt: number; segment_size?: number; norm: PowerNorm; selection?: EventSelection };
  layout: { columns: number };
}
export interface Observation { name: string; dataset_id: string }
export interface PanelData {
  result_id: string;
  dt: number;
  n_segments?: number;
  segment_size?: number;
  warnings: string[];
  time?: number[];
  counts?: number[];
  freq?: number[];
  power?: (number | null)[];
  norm?: PowerNorm;
  metadata?: { units?: { power?: string } };
}
export interface DashboardReport {
  result_id: string;
  created_at: string;
  backend_session_id: string;
  config: DashboardConfig;
  failures: number;
  observations: (Observation & {
    error?: string;
    panels?: Partial<Record<Panel, { data?: PanelData; error?: string; warnings?: string[] }>>;
  })[];
}

type FileChoice = { path: string; grant: string };
export const dashboardApi = {
  run: (config: DashboardConfig, observations: Observation[]) =>
    apiClient.post<{ job_id: string }>('/api/dashboard/run', { config, observations }),
  load: (file: FileChoice) => apiClient.post<DashboardConfig>('/api/dashboard/open', file),
  replay: (file: FileChoice, report: DashboardReport) =>
    apiClient.post<{ bytes: number }>('/api/dashboard/replay', { ...file, report }),
  save: (file: FileChoice, document: DashboardConfig | DashboardReport) =>
    apiClient.post<{ bytes: number }>('/api/dashboard/save', { ...file, document }),
};
