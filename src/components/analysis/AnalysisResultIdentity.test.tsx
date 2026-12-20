import { useLocation } from 'react-router';
import { renderWithProviders } from '@/test/testUtils';
import { workspaceSession, restoreWorkspaceSession, WorkspaceViewScope } from '@/api/workspaceSession';
import { act, fireEvent, render, screen, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import AnalysisResultIdentity from './AnalysisResultIdentity';

import capture from '@/test/rxteIdentity.json';
import { captureBackendEpoch } from '@/api/backendEpoch';
import { acceptAnalysisResult, beginAnalysisRequest, failAnalysisRequest, savedAnalyses } from '@/api/projectResults';
import { BACKGROUND_CANCELLED_MESSAGE } from '@/api/backgroundJobs';
import { useAnalysisRunner } from '@/hooks/useAnalysisRunner';

// tests.rxte_identity captures real power spectra from two RXTE imports and
// two backend sessions. Keep the IDs from the original response together.
const { original, alternate, anonymous, repeated } = capture.products;
const { product } = original;
const inputs = { operation: product.operation, ...original.request };
const identity = {
  resultId: product.result_id,
  backendGeneration: captureBackendEpoch().generation,
  backendSessionId: product.backend_session_id,
  completedAt: product.created_at,
};

describe('AnalysisResultIdentity', () => {
  it('clears the previous attempt status during a retry and keeps the measured spectrum', () => {
    const label = 'Power Spectrum';
    const record = { result: product, resultInputs: inputs, resultIdentity: identity,
      stale: false, warnings: [] };
    expect(acceptAnalysisResult(beginAnalysisRequest(label), record)).toBe(true);
    function Display() {
      const runner = useAnalysisRunner<typeof product>(label);
      return <AnalysisResultIdentity inputs={runner.resultInputs} identity={runner.resultIdentity}
        status={runner.resultStatus} latestRequestCancelled={runner.error === BACKGROUND_CANCELLED_MESSAGE}
        currentInputs={{ operation: product.operation, ...alternate.request }} />;
    }
    render(<Display />);
    act(() => { failAnalysisRequest(beginAnalysisRequest(label), BACKGROUND_CANCELLED_MESSAGE); });
    expect(screen.queryByText(/latest request failed/)).not.toBeInTheDocument();
    let retry!: ReturnType<typeof beginAnalysisRequest>;
    act(() => { retry = beginAnalysisRequest(label); });
    try {
      expect(screen.queryByText(/latest request failed/)).not.toBeInTheDocument();
      expect(screen.getByText('Inputs have changed since this result.')).toBeVisible();
      expect(screen.getByText(`Result ID: ${product.result_id}`)).toBeVisible();
      expect(savedAnalyses()[label].result).toEqual(product);
    } finally {
      act(() => { failAnalysisRequest(retry, BACKGROUND_CANCELLED_MESSAGE); });
    }
  });

  it('shows frozen input values and backend identity when controls have changed', () => {
    render(
      <AnalysisResultIdentity
        inputs={inputs}
        identity={identity}
        status="current"
        currentInputs={{ operation: product.operation, ...alternate.request }}
        result={product}
      />
    );
    const panel = screen.getByRole('region', { name: 'Result identity' });
    expect(within(panel).getByText('Inputs have changed since this result.')).toBeInTheDocument();
    expect(within(panel).getByText(`Result ID: ${product.result_id}`)).toBeInTheDocument();
    expect(within(panel).getByText(`Stored result: ${product.name}`)).toBeInTheDocument();
    fireEvent.click(within(panel).getByRole('button', { name: 'Original calculation inputs' }));
    expect(within(panel).getByText(original.request.event_list_name)).toBeVisible();
    expect(within(panel).getByText('leahy')).toBeVisible();
    expect(within(panel).queryByText(alternate.request.event_list_name)).not.toBeInTheDocument();
    expect(within(panel).getByText(new RegExp(`"dataset_id": "${original.request.expected_dataset_id}"`))).toBeVisible();
  });

  it('compares canonical request values without a key-order or undefined-field false positive', () => {
    render(
      <AnalysisResultIdentity
        inputs={inputs}
        identity={identity}
        status="current"
        currentInputs={{ ...original.request, operation: product.operation, selection: undefined }}
      />
    );
    expect(screen.queryByText('Inputs have changed since this result.')).not.toBeInTheDocument();
  });

  it('explains the retained previous result and a stale backend separately', () => {
    const view = render(<AnalysisResultIdentity inputs={inputs} identity={identity} result={product} status="previous" />);
    expect(screen.getByText(/The latest request failed/)).toBeInTheDocument();
    view.rerender(<AnalysisResultIdentity inputs={inputs} identity={identity} result={product} status="stale" exportType="spectrum" />);
    expect(screen.getByText(/previous backend session and is read-only/)).toBeInTheDocument();
    expect(screen.queryByText(/The latest request failed/)).not.toBeInTheDocument();
    expect(screen.getByText(/run the calculation with a new name/)).toBeInTheDocument();
    expect(screen.getByText(/General I\/O/)).toHaveTextContent(/result ID/);
    expect(screen.getByText(`Result ID: ${product.result_id}`)).toBeVisible();
    expect(screen.getByText(`Stored result: ${product.name}`)).toBeVisible();
    expect(screen.queryByRole('button', { name: /Export result/ })).not.toBeInTheDocument();
  });

  it('guides stale anonymous or legacy results to a new calculation without a stored export', () => {
    const anonymousIdentity = {
      resultId: anonymous.product.result_id,
      backendGeneration: identity.backendGeneration,
      backendSessionId: anonymous.product.backend_session_id,
      completedAt: anonymous.product.created_at,
    };
    const view = render(
      <AnalysisResultIdentity inputs={{ operation: product.operation, ...anonymous.request }}
        identity={anonymousIdentity} result={anonymous.product} status="stale" exportType="spectrum" />,
    );
    expect(screen.getByText(/previous backend session and is read-only/)).toBeInTheDocument();
    expect(screen.getByText(/Select the inputs again to run a new calculation/)).toBeInTheDocument();
    expect(screen.queryByText(/General I\/O/)).not.toBeInTheDocument();
    expect(screen.getByText(`Result ID: ${anonymous.product.result_id}`)).toBeVisible();
    expect(screen.queryByRole('button', { name: /Export result/ })).not.toBeInTheDocument();
    view.rerender(<AnalysisResultIdentity inputs={inputs} identity={identity} status="stale" />);
    expect(screen.getByText(/Select the inputs again to run a new calculation/)).toBeInTheDocument();
    expect(screen.queryByText(/General I\/O/)).not.toBeInTheDocument();
  });

  it('does not call a cancelled request a failure', () => {
    const view = render(
      <AnalysisResultIdentity inputs={inputs} identity={identity} status="previous" latestRequestCancelled />
    );
    expect(screen.queryByText(/The latest request failed/)).not.toBeInTheDocument();
    expect(screen.getByText('Original calculation inputs')).toBeInTheDocument();
    view.rerender(
      <AnalysisResultIdentity inputs={inputs} identity={identity} status="previous" latestRequestCancelled={false} />
    );
    expect(screen.getByText(/The latest request failed/)).toBeInTheDocument();
  });
});

function CurrentPath() {
  return <output data-testid="path">{useLocation().pathname}</output>;
}

describe('direct export from the displayed calculation', () => {
  const display = { inputs, identity,
    result: product, status: 'current' as const, exportType: 'spectrum' as const };

  it('selects the exact stored identity even after editing the input draft', () => {
    restoreWorkspaceSession();
    renderWithProviders(<>
      <AnalysisResultIdentity {...display} currentInputs={{ ...inputs, output_name: alternate.request.output_name }} />
      <CurrentPath />
    </>);
    fireEvent.click(screen.getByRole('button', { name: `Export result for ${product.name} (spectrum)` }));
    expect(screen.getByTestId('path')).toHaveTextContent('/utilities/io');
    expect(workspaceSession().fields).toMatchObject({
      'Utilities/IO/index.tsx:objectKey:4': `spectrum:${product.name}:${product.backend_session_id}:${product.result_id}`,
      'Utilities/IO/index.tsx:tab:6': 2,
    });
    restoreWorkspaceSession();
  });

  it('withholds direct export from stale, mismatched, anonymous and embedded views', () => {
    renderWithProviders(<>
      <AnalysisResultIdentity {...display} status="stale" />
      <AnalysisResultIdentity {...display} identity={{ ...identity, resultId: alternate.product.result_id }} />
      <AnalysisResultIdentity {...display} identity={{ ...identity, backendSessionId: repeated.product.backend_session_id }} />
      <AnalysisResultIdentity {...display} result={anonymous.product} identity={{ ...identity, resultId: anonymous.product.result_id }} />
      <WorkspaceViewScope.Provider value="ephemeral:history:first:">
        <AnalysisResultIdentity {...display} />
      </WorkspaceViewScope.Provider>
    </>);
    expect(screen.queryByRole('button', { name: /Export result/ })).toBeNull();
  });
});
