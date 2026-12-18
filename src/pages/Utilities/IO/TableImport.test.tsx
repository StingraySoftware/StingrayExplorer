import { render, screen } from '@testing-library/react';
import { afterEach, expect, it } from 'vitest';
import { ioViewKeys, restoreWorkspaceSession, setWorkspaceFields, workspaceSession } from '@/api/workspaceSession';
import { PythonAdapter, selectExportDigest, TablePreview } from './TableImport';

afterEach(() => restoreWorkspaceSession());

it('transfers only the receipt hash and keeps the separate name draft', () => {
  setWorkspaceFields({ 'GeneralIO/importTable:name': 'unsent' });
  const sha = 'abcd'.repeat(16);
  selectExportDigest(sha);
  expect(workspaceSession().fields).toMatchObject({
    'GeneralIO/importTable:name': 'unsent', 'GeneralIO/importTable:sha256': sha, [ioViewKeys.tab]: 5,
  });
});

it('renders large integer and null cells as original text and escapes file labels', () => {
  render(<TablePreview result={{
    name: 'copy', backend_session_id: 'session', result_id: 'new',
    provenance: { input_source: { object_name: '<b>raw</b>', object_type: 'spectrum', row_count: 2, sha256: 'a'.repeat(64) } },
    column_count: 1, metadata_preview: '{"source": "original"}',
    columns: [{ name: 'photon', unit: 'ct', preview: '[1152921504606846977, null]' }],
  }} />);
  expect(screen.getByText('[1152921504606846977, null]')).toBeInTheDocument();
  expect(screen.getByText(/<b>raw<\/b>/)).toBeInTheDocument();
  expect(screen.getByText('ct')).toBeInTheDocument();
});

it('restricts standalone adapter export to a connected backend and does not change drafts', () => {
  setWorkspaceFields({ 'GeneralIO/importTable:name': 'unsent' });
  const original = workspaceSession().fields;
  const { rerender } = render(<PythonAdapter available={false} />);
  const button = screen.getByRole('button', { name: 'Save Python adapter' });
  expect(button).toBeDisabled();
  rerender(<PythonAdapter available />);
  expect(button).toBeEnabled();
  expect(workspaceSession().fields).toEqual(original);
});
