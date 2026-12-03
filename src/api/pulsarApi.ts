import { apiClient, type ApiResponse } from './client';
import type { PulsarAnalysisRequest, PulsarKind, PulsarResultIdentity } from '@/types/pulsar';
import type { PulsarOperation } from './pulsarSession';

export const pulsarApi = {
  configuration(): Promise<ApiResponse<Record<string, unknown>>> { return apiClient.get('/api/pulsar/configuration'); },
  start(operation: PulsarOperation, params: PulsarAnalysisRequest): Promise<ApiResponse<{ job_id: string }>> {
    return apiClient.post(`/api/pulsar/${operation}`, { ...params, background: true });
  },
  listResults(kind?: PulsarKind): Promise<ApiResponse<PulsarResultIdentity[]>> {
    return apiClient.get(`/api/pulsar/results${kind ? `?kind=${encodeURIComponent(kind)}` : ''}`);
  },
  getResult<Result>(name: string, expectedResultId: string): Promise<ApiResponse<Result>> {
    return apiClient.get(`/api/pulsar/results/${encodeURIComponent(name)}?expected_result_id=${encodeURIComponent(expectedResultId)}`);
  },
};
