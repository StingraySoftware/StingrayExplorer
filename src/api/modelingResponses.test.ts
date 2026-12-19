import { expect, it } from 'vitest';
import type { ApiResponse } from './client';
import type { PSDFitResult } from './modelingApi';
import type { PSDPosteriorView } from './posteriorApi';
import { validateFitResponse, validatePosteriorResponse } from './modelingResponses';
import capture from '@/test/rxteModelingResponses.json';
import independent from '@/test/rxteAssessment.json';

// Captured real RXTE M82 fit and sampler envelopes, including an independently
// selected PI-band peer. No HTTP responses are intercepted or substituted.
const fitResponse = capture.fit as ApiResponse<PSDFitResult>;
const peerResponse = capture.peer_fit as ApiResponse<PSDFitResult>;
const posteriorResponse = capture.posterior as ApiResponse<PSDPosteriorView>;
if (!fitResponse.success || !fitResponse.data || !peerResponse.success || !peerResponse.data ||
    !posteriorResponse.success || !posteriorResponse.data) throw new Error('Missing genuine captured scientific responses');
const fit = fitResponse.data;
const peer = peerResponse.data;
const posterior = posteriorResponse.data;
const capturedSource = { name: fit.parent.name, expected_result_id: fit.parent.result_id };
const failed = capture.failed_optimizer as PSDFitResult;

it('attaches a real converged result only to the corresponding captured spectrum', () => {
  expect(fit.convergence.success).toBe(true);
  expect(peer.convergence.success).toBe(true);
  expect(fit.parent.result_id).not.toBe(peer.parent.result_id);
  expect(fit.power).not.toEqual(peer.power);
  expect(validateFitResponse(fitResponse, capturedSource, fit.parent.backend_session_id)).toBe(fitResponse);
  expect(validateFitResponse(peerResponse, capturedSource, fit.parent.backend_session_id)).toEqual({
    success: false, data: null,
    message: 'The returned fit belongs to a different spectrum. The displayed fit was kept.',
    error: 'The returned fit belongs to a different spectrum. The displayed fit was kept.',
  });
});

it('refuses the genuine failed optimizer candidate even under a deliberately malformed historical success envelope', () => {
  expect(failed.freq).toHaveLength(511);
  expect(failed.m).toBe(8);
  expect(failed.convergence.success).toBe(false);
  expect(failed.convergence.iterations).toBe(1);
  expect(failed.uncertainty.status).toBe('unavailable');
  expect(failed.parameters.every(parameter => parameter.standard_error === null)).toBe(true);
  // The actual measured result did not converge. Current workers return an
  // unsuccessful envelope with no product. Exercise the legacy defensive
  // path by declaring success around that actual detached record only.
  const historical: ApiResponse<PSDFitResult> = {
    ...fitResponse, data: failed, warnings: [failed.warnings[0]],
  };
  const source = { name: failed.parent.name, expected_result_id: failed.parent.result_id };
  const result = validateFitResponse(historical, source, failed.parent.backend_session_id);
  const message = `The optimizer did not converge: ${failed.convergence.message}`;
  expect(result).toEqual({ success: false, data: null, message, error: message, warnings: failed.warnings });
  expect(validateFitResponse(fitResponse, capturedSource, fit.parent.backend_session_id)).toBe(fitResponse);
});

it('accepts the real posterior of the recorded fit and source', () => {
  expect(posterior.parent_fit.result_id).toBe(fit.result_id);
  expect(posterior.source_spectrum).toEqual(fit.parent);
  expect(posterior.freq).toEqual(fit.freq);
  expect(posterior.power).toEqual(fit.power);
  expect(validatePosteriorResponse(posteriorResponse, fit, fit.parent)).toBe(posteriorResponse);
});

const foreignSession = independent.assessment.result.backend_session_id;
const corruptedFields = [
  { key: 'parent_fit', field: 'result_id', replacement: peer.result_id },
  { key: 'parent_fit', field: 'backend_session_id', replacement: foreignSession },
  { key: 'source_spectrum', field: 'result_id', replacement: peer.parent.result_id },
  { key: 'source_spectrum', field: 'backend_session_id', replacement: foreignSession },
] as const;

it.each(corruptedFields)('rejects deliberate legacy identity corruption of $key.$field', ({ key, field, replacement }) => {
  expect(posterior[key][field]).not.toBe(replacement);
  const corrupted = { ...posterior, [key]: { ...posterior[key], [field]: replacement } };
  // Only the metadata field is damaged. The actual posterior samples,
  // predictive values and measured powers are the unchanged capture.
  expect(corrupted.posterior_samples).toBe(posterior.posterior_samples);
  expect(corrupted.power).toBe(posterior.power);
  const message = 'The returned posterior belongs to a different fit or spectrum. The previous result was kept.';
  expect(validatePosteriorResponse({ ...posteriorResponse, data: corrupted }, fit, fit.parent)).toEqual({
    success: false, data: null, message, error: message,
  });
});
