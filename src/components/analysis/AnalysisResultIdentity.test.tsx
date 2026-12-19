import { useLocation } from 'react-router';
import { renderWithProviders } from '@/test/testUtils';
import { workspaceSession, restoreWorkspaceSession, WorkspaceViewScope } from '@/api/workspaceSession';
import { fireEvent, render, screen, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import AnalysisResultIdentity from './AnalysisResultIdentity';

import capture from '@/test/rxteIdentity.json';
import { captureBackendEpoch } from '@/api/backendEpoch';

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
    const view = render(<AnalysisResultIdentity inputs={inputs} identity={identity} status="previous" />);
    expect(screen.getByText(/The latest request failed/)).toBeInTheDocument();
    view.rerender(<AnalysisResultIdentity inputs={inputs} identity={identity} status="stale" />);
    expect(screen.getByText(/previous backend session and is read-only/)).toBeInTheDocument();
    expect(screen.queryByText(/The latest request failed/)).not.toBeInTheDocument();
    expect(screen.getByText(/General I\/O/)).toHaveTextContent(/result ID/);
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
    fireEvent.click(screen.getByRole('button', { name: 'Export result' }));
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
    expect(screen.queryByRole('button', { name: 'Export result' })).toBeNull();
  });
});
