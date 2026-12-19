import { useState } from 'react';
import { act, cleanup, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterAll, afterEach, beforeAll, expect, it } from 'vitest';
import GrantedFileField, { type GrantedFileSelection } from '@/components/utilities/GrantedFileField';
import { captureBackendEpoch, publishBackendEpoch } from '@/api/backendEpoch';
import { apiClient } from '@/api/client';
import { BackendStatusProvider } from '@/context/BackendContext';
import { actualJobBackend } from './jobStreamBackend';
import { deferred, heldResponse } from './analysisLifecycleSupport';

const backend = actualJobBackend('tests.serve_renderer_common');
const original = window.electronAPI;
type NativeSelection = NonNullable<Window['electronAPI']>['openGrantedFile'];
const select = (mission: 'rxte' | 'nicer') => backend.command<GrantedFileSelection>('picker-selection', { mission });

beforeAll(async () => backend.start());
afterEach(() => {
  cleanup();
  Object.defineProperty(window, 'electronAPI', { configurable: true, value: original });
});
afterAll(async () => { await backend.stop(); publishBackendEpoch(null, true); });

async function field(choose: NativeSelection, current: GrantedFileSelection | null = null) {
  // Supply only the actual post-picker authorization result at the renderer's
  // IPC boundary. The OS picker selection itself is exercised by native UI QA.
  Object.defineProperty(window, 'electronAPI', { configurable: true, value: { ...original, openGrantedFile: choose } });
  const changes: Array<GrantedFileSelection | null> = [];
  function Controlled() {
    const [value, setValue] = useState(current);
    return <GrantedFileField label="FITS file" value={value} onChange={next => { changes.push(next); setValue(next); }} />;
  }
  render(<BackendStatusProvider source={backend.source}><Controlled /></BackendStatusProvider>);
  await waitFor(() => expect(captureBackendEpoch()).toMatchObject({ isReady: true, generation: (expect.any(Number)) }));
  expect(captureBackendEpoch().generation).toBeGreaterThan(0);
  return changes;
}

it('returns a genuinely issued native selection, preserves a readonly path and opens the measured data with its grant', async () => {
  const accepted = await select('rxte');
  const changes = await field(async () => [accepted]);
  const path = screen.getByLabelText('FITS file');
  expect(path).toHaveAttribute('readonly');
  await userEvent.type(path, '/arbitrary');
  expect(path).toHaveValue('');
  await userEvent.click(screen.getByRole('button', { name: 'Choose' }));
  expect(changes).toHaveLength(1);
  expect(changes[0]?.path).toBe(accepted.path);
  expect(changes[0]?.grant === accepted.grant).toBe(true);
  expect(path).toHaveValue(accepted.path);
  const result = await apiClient.post('/api/data/load', {
    file_path: changes[0]!.path, file_grant: changes[0]!.grant, name: 'workspace-direct',
  });
  expect(result.success).toBe(true);
  expect(await backend.command<string>('identity', { name: 'workspace-direct' })).toBeTruthy();
});

it('preserves the current genuine NICER selection after user cancellation at the picker boundary', async () => {
  const current = await select('nicer');
  const changes = await field(async () => null, current);
  await userEvent.click(screen.getByRole('button', { name: 'Choose' }));
  expect(changes).toHaveLength(0);
  expect(screen.getByLabelText('FITS file')).toHaveValue(current.path);
});

it('reports a genuine native authorization failure without replacing the current measured selection', async () => {
  const current = await select('rxte');
  const rejected = deferred<string>();
  const changes = await field(async () => {
    const failure = await backend.command<{ error: string }>('picker-failure');
    rejected.resolve(failure.error);
    throw new Error(failure.error);
  }, current);
  await userEvent.click(screen.getByRole('button', { name: 'Choose' }));
  const reason = await rejected.promise;
  expect(reason).toBeTruthy();
  expect(await screen.findByRole('alert')).toHaveTextContent(reason);
  expect(changes).toHaveLength(0);
  expect(screen.getByLabelText('FITS file')).toHaveValue(current.path);
});

it('ignores a genuinely issued grant delivered after real same-port backend replacement', async () => {
  const held = heldResponse(async () => [await select('rxte')]);
  const changes = await field(held.run);
  await userEvent.click(screen.getByRole('button', { name: 'Choose' }));
  const [old] = await held.received;
  const port = backend.getPort(); const epoch = captureBackendEpoch();
  await act(async () => backend.restart());
  expect(backend.getPort()).toBe(port);
  expect(captureBackendEpoch().generation).not.toBe(epoch.generation);
  const fresh = await select('rxte');
  expect(fresh.grant === old.grant).toBe(false);
  await act(async () => held.release());
  expect(changes).toHaveLength(0);
  expect(screen.getByLabelText('FITS file')).toHaveValue('');
}, 65000);

it('keeps the newer genuinely authorized choice when an older native grant failure arrives late', async () => {
  const received = deferred<string>();
  const release = deferred<void>();
  let requests = 0;
  const latest = await select('nicer');
  const changes = await field(async () => {
    if (requests++ > 0) return [latest];
    const failure = await backend.command<{ error: string }>('picker-failure');
    received.resolve(failure.error); await release.promise;
    throw new Error(failure.error);
  });
  await userEvent.click(screen.getByRole('button', { name: 'Choose' }));
  const reason = await received.promise;
  await userEvent.click(screen.getByRole('button', { name: 'Choose' }));
  expect(changes).toHaveLength(1);
  expect(changes[0]?.path).toBe(latest.path);
  expect(changes[0]?.grant === latest.grant).toBe(true);
  await act(async () => release.resolve());
  expect(changes).toHaveLength(1);
  expect(screen.getByLabelText('FITS file')).toHaveValue(latest.path);
  expect(screen.queryByText(reason, { exact: false })).not.toBeInTheDocument();
  expect(screen.queryByRole('alert')).not.toBeInTheDocument();
});
