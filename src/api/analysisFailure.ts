import type { ApiResponse } from './client';

/** ErrorHandler puts exception types and request context in the technical
 * field. Other endpoints can supply the actionable reason only in error. */
export function analysisFailure(
  response: Pick<ApiResponse, 'message' | 'error'>,
  fallback = 'Operation failed',
): string {
  if (response.error?.startsWith('Exception:')) return response.message || fallback;
  return response.error || response.message || fallback;
}
