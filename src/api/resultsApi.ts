/**
 * API functions for stored results (python-backend/routes/result_routes.py).
 */

import { apiClient, ApiResponse, StoredResultIdentity } from './client';

export const resultsApi = {
  /**
   * List named analysis records, including timing products, without
   * materializing their numerical export tables.
   */
  listStoredResults(): Promise<ApiResponse<StoredResultIdentity[]>> {
    return apiClient.get('/api/results/stored');
  },
};
