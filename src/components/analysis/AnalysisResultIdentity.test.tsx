import { useLocation } from 'react-router';
import { renderWithProviders } from '@/test/testUtils';
import { workspaceSession, restoreWorkspaceSession, WorkspaceViewScope } from '@/api/workspaceSession';
import { fireEvent, render, screen, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import AnalysisResultIdentity from './AnalysisResultIdentity';

const inputs = { operation: 'power_spectrum', event_list_name: 'original_events', dt: 0.125, norm: 'leahy' };
const identity = { resultId: 'spectrum-1', backendGeneration: 1, completedAt: '2026-10-29T12:00:00Z' };

describe('AnalysisResultIdentity', () => {
  it('shows frozen input values and backend identity when controls have changed', () => {
    render(
      <AnalysisResultIdentity
        inputs={inputs}
        identity={identity}
        status="current"
        currentInputs={{ ...inputs, norm: 'frac', event_list_name: 'new_events' }}
        result={{ name: 'stored_psd', backend_session_id: 'backend-session-1', inputs: [{ name: 'original_events', dataset_id: 'dataset-1' }] }}
      />
    );
    const panel = screen.getByRole('region', { name: 'Result identity' });
    expect(within(panel).getByText('Inputs have changed since this result.')).toBeInTheDocument();
    expect(within(panel).getByText('Result ID: spectrum-1')).toBeInTheDocument();
    expect(within(panel).getByText('Stored result: stored_psd')).toBeInTheDocument();
    fireEvent.click(within(panel).getByRole('button', { name: 'Original calculation inputs' }));
    expect(within(panel).getByText('original_events')).toBeVisible();
    expect(within(panel).getByText('leahy')).toBeVisible();
    expect(within(panel).queryByText('new_events')).not.toBeInTheDocument();
    expect(within(panel).getByText(/"dataset_id": "dataset-1"/)).toBeVisible();
  });

  it('compares canonical request values without a key-order or undefined-field false positive', () => {
    render(
      <AnalysisResultIdentity
        inputs={inputs}
        identity={identity}
        status="current"
        currentInputs={{ norm: 'leahy', dt: 0.125, event_list_name: 'original_events', operation: 'power_spectrum', output_name: undefined }}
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
  const product = { name: 'first', backend_session_id: 'session-one', result_id: 'spectrum-1' };
  const display = { inputs, identity: { ...identity, backendSessionId: 'session-one' },
    result: product, status: 'current' as const, exportType: 'spectrum' as const };

  it('selects the exact stored identity even after editing the input draft', () => {
    restoreWorkspaceSession();
    renderWithProviders(<>
      <AnalysisResultIdentity {...display} currentInputs={{ ...inputs, output_name: 'second' }} />
      <CurrentPath />
    </>);
    fireEvent.click(screen.getByRole('button', { name: 'Export result' }));
    expect(screen.getByTestId('path')).toHaveTextContent('/utilities/io');
    expect(workspaceSession().fields).toMatchObject({
      'Utilities/IO/index.tsx:objectKey:4': 'spectrum:first:session-one:spectrum-1',
      'Utilities/IO/index.tsx:tab:6': 2,
    });
    restoreWorkspaceSession();
  });

  it('withholds direct export from stale, mismatched, anonymous and embedded views', () => {
    renderWithProviders(<>
      <AnalysisResultIdentity {...display} status="stale" />
      <AnalysisResultIdentity {...display} result={{ ...product, result_id: 'replacement' }} />
      <AnalysisResultIdentity {...display} result={{ ...product, backend_session_id: 'different' }} />
      <AnalysisResultIdentity {...display} result={{ ...product, name: null }} />
      <WorkspaceViewScope.Provider value="ephemeral:history:first:">
        <AnalysisResultIdentity {...display} />
      </WorkspaceViewScope.Provider>
    </>);
    expect(screen.queryByRole('button', { name: 'Export result' })).toBeNull();
  });
});
