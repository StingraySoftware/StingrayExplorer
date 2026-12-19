import { apiClient, ApiResponse } from './client';

const IO_PREFIX = '/api/utilities/io';

export interface UtilityMetadata {
  warnings: string[];
  provenance: Record<string, unknown>;
}

export interface GrantedPathRequest {
  file_path: string;
  file_grant: string;
}

export interface FitsColumnSummary {
  name: string;
  format: string;
  unit: string | null;
}

export interface FitsHighPrecisionValue {
  decimal: string;
  stingray_value: string;
  source_keywords: Record<string, string>;
}

export type FitsMjdReference = FitsHighPrecisionValue;

export interface FitsTimingSummary {
  mjdref: FitsMjdReference | null;
  status: 'available' | 'missing' | 'invalid';
  note: string;
  keywords: Record<string, string | number | boolean | null>;
  high_precision_keywords: Record<string, FitsHighPrecisionValue>;
}

export interface FitsHduSummary {
  index: number;
  name: string;
  type: string;
  row_count: number | null;
  dimensions: number[];
  columns: FitsColumnSummary[];
  timing: FitsTimingSummary;
}

export interface FileInspectionResult extends UtilityMetadata {
  path: string;
  filename: string;
  extension: string | null;
  size_bytes: number;
  supported: boolean;
  detected_type: 'fits' | 'rmf' | 'unknown';
  hdus: FitsHduSummary[];
}

export interface RmfChannelBound {
  channel: number;
  energy_min: number;
  energy_max: number;
  energy_midpoint: number;
}

export interface RmfInspectionResult extends UtilityMetadata {
  response_identity?: {
    mission?: string;
    instrument?: string;
    detector?: string;
    channel_type?: string;
  };
  ebounds_sha256?: string | null;
  lookup?: { channel?: number; energy_kev?: number };
  match_count?: number;
  path: string;
  filename: string;
  size_bytes: number;
  channel_count: number;
  channel_min: number;
  channel_max: number;
  energy_min: number;
  energy_max: number;
  energy_unit: string | null;
  conversion_supported: boolean;
  contiguous_channels: boolean;
  preview_rows: RmfChannelBound[];
  preview_truncated: boolean;
}

export interface PiEnergyRow {
  index: number;
  pi: number;
  energy: number;
}

export interface IoPlotPreview {
  arrays: [number[], number[]];
  stride: number;
  source_points: number;
}

export interface PiConversionResult extends UtilityMetadata {
  rows: PiEnergyRow[];
  count: number;
  energy_unit: string;
  plot: IoPlotPreview;
}

export interface EventListConversionResult extends UtilityMetadata {
  source_dataset_id?: string;
  saved_dataset_id?: string;
  source_name: string;
  saved: boolean;
  saved_name: string | null;
  event_count: number;
  energy_unit: string;
  preview_rows: PiEnergyRow[];
  preview_truncated: boolean;
  plot: IoPlotPreview;
  pi_preserved: boolean;
}

export type ExportableObjectType = 'event_list' | 'lightcurve' | 'analysis_result' | 'spectrum';
export type UtilityExportFormat = 'fits' | 'csv' | 'ecsv' | 'json' | 'hdf5' | 'qdp' | 'xspec' | 'presto';

export interface ExportableObject {
  object_type: ExportableObjectType;
  /** Registered result kind and default plot (services/result_registry.py). */
  kind?: string;
  default_plot?: string;
  name: string;
  row_count: number | null;
  exportable: boolean;
  formats: UtilityExportFormat[];
  format_reasons?: Partial<Record<UtilityExportFormat, string>>;
  reason: string | null;
  result_id?: string;
  backend_session_id?: string;
}

export interface FormatCapability {
  supported: boolean;
  notes: string;
  reason?: string | null;
  extensions?: string[];
  dependency?: {
    name: string;
    available: boolean;
    version: string | null;
  };
}

// Older catalogues do not advertise the optional spectral formats.
type FormatMatrix = Record<Exclude<UtilityExportFormat, 'qdp' | 'xspec' | 'presto'>, FormatCapability>
  & Partial<Record<'qdp' | 'xspec' | 'presto', FormatCapability>>;

export interface ExportableObjectsResult {
  objects: ExportableObject[];
  capability_matrix: Record<
    Exclude<ExportableObjectType, 'spectrum'>,
    FormatMatrix
  > & Partial<Record<'spectrum', FormatMatrix>>;
  format_allowlist: UtilityExportFormat[];
  excluded_formats: Record<string, string>;
  row_cap: number;
  provenance: Record<string, unknown>;
}

export interface VerifiedTable {
  name: string;
  backend_session_id: string;
  result_id: string;
  provenance: {
    input_source: {
      object_name: string;
      object_type: string;
      row_count: number;
      sha256: string;
    };
  };
  column_count: number;
  columns: { name: string; unit: string | null; preview: string }[];
  metadata_preview: string;
}

export interface PrestoObservation {
  target: string;
  ra_deg: number;
  dec_deg: number;
  energy_min: number;
  energy_max: number;
  diameter_arcsec: number;
}

export interface ExportResult extends UtilityMetadata {
  sha256?: string;
  source_sha256?: string;
  import_limitation?: string;
  path: string;
  bytes: number;
  format: UtilityExportFormat;
  row_count: number;
  object_type: ExportableObjectType;
  object_name: string;
  result_id?: string;
  backend_session_id?: string;
  result_identity?: Record<string, unknown>;
  verified: boolean;
  verification?: {
    schema: string;
    table_path?: string;
    semantic_round_trip: boolean;
    checks: string[];
    h5py_version?: string;
    format?: UtilityExportFormat;
    metadata_preserved?: boolean;
  } | null;
}

export const ioApi = {
  exportTableAdapter(params: GrantedPathRequest): Promise<ApiResponse<{ sha256: string; bytes: number }>> {
    return apiClient.post(`${IO_PREFIX}/export-table-adapter`, params);
  },

  importTable(params: GrantedPathRequest & { sha256: string; output_name: string }): Promise<ApiResponse<VerifiedTable>> {
    return apiClient.post(`${IO_PREFIX}/import-table`, params);
  },

  inspectTable(name: string, id: string): Promise<ApiResponse<VerifiedTable>> {
    return apiClient.post(`${IO_PREFIX}/inspect-table`, { name, expected_result_id: id });
  },

  inspectFile(params: GrantedPathRequest): Promise<ApiResponse<FileInspectionResult>> {
    return apiClient.post(`${IO_PREFIX}/inspect-file`, params);
  },

  inspectRmf(params: {
    channel?: number;
    energy_kev?: number;
    rmf_path: string;
    rmf_grant: string;
  }): Promise<ApiResponse<RmfInspectionResult>> {
    return apiClient.post(`${IO_PREFIX}/inspect-rmf`, params);
  },

  convertPi(params: {
    pi_values: number[];
    rmf_path: string;
    rmf_grant: string;
  }): Promise<ApiResponse<PiConversionResult>> {
    return apiClient.post(`${IO_PREFIX}/convert-pi`, params);
  },

  convertEventList(params: {
    expected_dataset_id?: string;
    event_list_name: string;
    rmf_path: string;
    rmf_grant: string;
    save_as?: string | null;
  }): Promise<ApiResponse<EventListConversionResult>> {
    return apiClient.post(`${IO_PREFIX}/convert-event-list`, params);
  },

  listExportableObjects(): Promise<ApiResponse<ExportableObjectsResult>> {
    return apiClient.get(`${IO_PREFIX}/exportable-objects`);
  },

  exportObject(params: {
    object_type: ExportableObjectType;
    object_name: string;
    format: UtilityExportFormat;
    destination_path: string;
    destination_grant: string;
    presto?: PrestoObservation;
    expected_result_id?: string;
  }): Promise<ApiResponse<ExportResult>> {
    return apiClient.post(`${IO_PREFIX}/export`, params);
  },
};

export default ioApi;
