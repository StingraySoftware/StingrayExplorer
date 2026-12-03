import { apiClient, type ApiResponse } from './client';
import type { GenerateObservationRequest, InjectionRecoveryRequest, InjectionRecoveryView, ObservationInput, SimulatedObservationView, SimulatorResultIdentity } from '@/types/simulator';

export const simulatorApi = {
  configuration(): Promise<ApiResponse<Record<string, unknown>>> {
    return apiClient.get('/api/simulator/configuration');
  },
  startGeneration(params: Omit<GenerateObservationRequest, 'background'>): Promise<ApiResponse<{ job_id: string }>> {
    return apiClient.post('/api/simulator/generate', { ...params, background: true });
  },
  listObservations(): Promise<ApiResponse<ObservationInput[]>> {
    return apiClient.get('/api/simulator/observations');
  },
  getObservation(name: string, expectedResultId: string): Promise<ApiResponse<SimulatedObservationView>> {
    return apiClient.get(`/api/simulator/observations/${encodeURIComponent(name)}?expected_result_id=${encodeURIComponent(expectedResultId)}`);
  },
  startRecovery(params: Omit<InjectionRecoveryRequest, 'background'>): Promise<ApiResponse<{ job_id: string }>> {
    return apiClient.post('/api/simulator/recover', { ...params, background: true });
  },
  listRecoveries(): Promise<ApiResponse<SimulatorResultIdentity[]>> {
    return apiClient.get('/api/simulator/recoveries');
  },
  getRecovery(name: string, expectedResultId: string): Promise<ApiResponse<InjectionRecoveryView>> {
    return apiClient.get(`/api/simulator/recoveries/${encodeURIComponent(name)}?expected_result_id=${encodeURIComponent(expectedResultId)}`);
  },
};
