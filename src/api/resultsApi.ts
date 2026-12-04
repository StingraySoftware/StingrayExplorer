/**
 * API functions for stored results (python-backend/routes/result_routes.py).
 */

import { apiClient, ApiResponse, StoredResultIdentity } from './client';

export const resultsApi = {
  /**
   * Name, kind and identity of every stored var-energy, correlation and
   * dead-time record. A light check: unlike the General I/O catalogue it
   * builds no export table.
   */
  listStoredResults(): Promise<ApiResponse<StoredResultIdentity[]>> {
    return apiClient.get('/api/results/stored');
  },
};
