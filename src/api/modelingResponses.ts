import type { ApiResponse } from './client';
import type { PSDFitRequest, PSDFitResult } from './modelingApi';
import type { PSDPosteriorView, ScientificParent } from './posteriorApi';

/** Validate a completed fit against the captured source before publishing it. */
export function validateFitResponse(
  response: ApiResponse<PSDFitResult>,
  submitted: Pick<PSDFitRequest, 'name' | 'expected_result_id' | 'grouped_parent_id'>,
  sourceSession: string | null,
): ApiResponse<PSDFitResult> {
  if (response.success && response.data && (response.data.parent.name !== submitted.name || response.data.parent.result_id !== submitted.expected_result_id ||
    (sourceSession !== null && response.data.parent.backend_session_id !== sourceSession) ||
    (submitted.grouped_parent_id && response.data.settings.requested.grouped_parent_id !== submitted.grouped_parent_id))) {
    const message = 'The returned fit belongs to a different spectrum. The displayed fit was kept.';
    return { success: false, data: null, message, error: message };
  }
  if (response.success && response.data && !response.data.convergence.success) {
    const message = `The optimizer did not converge: ${response.data.convergence.message}`;
    return { success: false, data: null, message, error: message, warnings: [...new Set([...(response.warnings ?? []), ...(response.data.warnings ?? [])])] };
  }
  return response;
}

/** Validate both captured identities before attaching a posterior to the view. */
export function validatePosteriorResponse(
  response: ApiResponse<PSDPosteriorView>, source: ScientificParent, sourceParent: ScientificParent,
): ApiResponse<PSDPosteriorView> {
  if (response.success && response.data && (
    response.data.parent_fit.name !== source.name || response.data.parent_fit.result_id !== source.result_id ||
    response.data.parent_fit.backend_session_id !== source.backend_session_id ||
    response.data.source_spectrum.name !== sourceParent.name || response.data.source_spectrum.result_id !== sourceParent.result_id ||
    response.data.source_spectrum.backend_session_id !== sourceParent.backend_session_id
  )) {
    const message = 'The returned posterior belongs to a different fit or spectrum. The previous result was kept.';
    return { success: false, data: null, message, error: message };
  }
  return response;
}
