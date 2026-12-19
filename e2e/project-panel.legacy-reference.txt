import { beforeEach, expect, it, vi } from 'vitest';
import { screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { renderWithProviders } from '@/test/testUtils';
import { apiClient } from '@/api/client';
import { restoreAnalyses, restoredAnalysis } from '@/api/projectResults';
import ProjectPanel from './ProjectPanel';
import { publishBackendEpoch } from '@/api/backendEpoch';
import { resetWorkspaceChanges } from '@/api/workspaceChanges';
vi.mock('@/api/client', () => ({ apiClient: { get: vi.fn(), post: vi.fn() } }));
const receipt = { backend_session_id: 'session-one', state_revision: 0 };
beforeEach(() => {
  publishBackendEpoch(null, true);
  restoreAnalyses({}); resetWorkspaceChanges(); vi.mocked(apiClient.post).mockReset();
  vi.mocked(apiClient.get).mockResolvedValue({ success: true, data: { ...receipt, has_data: false, counts: {}, active_jobs: 0 }, message: '', error: null });
});
it('saves a project only through the native granted destination', async () => {
  window.electronAPI = { saveGrantedFile: vi.fn().mockResolvedValue({ path: '/analysis.srproj', grant: 'test-grant' }) } as unknown as typeof window.electronAPI;
  vi.mocked(apiClient.post).mockResolvedValue({ success: true, data: receipt, message: 'Project saved', error: null });
  renderWithProviders(<ProjectPanel />);
  await userEvent.click(screen.getByRole('button', { name: 'Save analysis project' }));
  expect(await screen.findByText('Project saved')).toBeInTheDocument();
  expect(apiClient.post).toHaveBeenCalledWith('/api/projects/save', { destination_path: '/analysis.srproj', destination_grant: 'test-grant', renderer: {}, workspace: expect.objectContaining({ version: 1, fields: {} }) });
});
it('reopens granted projects and makes saved result inputs available to QuickLook', async () => {
  const record = { result: { power: [2] }, resultInputs: { dt: .25 }, resultIdentity: null, warnings: [], stale: false };
  window.electronAPI = { openGrantedFile: vi.fn().mockResolvedValue([{ path: '/analysis.srproj', grant: 'test-read' }]) } as unknown as typeof window.electronAPI;
  vi.mocked(apiClient.post).mockResolvedValue({ success: true, data: { ...receipt, renderer: { Power: record }, was_empty: true, merged: false }, message: 'Project reopened', error: null });
  renderWithProviders(<ProjectPanel />);
  await userEvent.click(screen.getByRole('button', { name: 'Choose' }));
  await userEvent.click(screen.getByRole('button', { name: 'Reopen analysis project' }));
  expect(await screen.findByText('Project reopened')).toBeInTheDocument();
  expect(restoredAnalysis('Power')?.resultInputs).toEqual({ dt: .25 });
});
