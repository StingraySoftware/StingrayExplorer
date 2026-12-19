import { spawn } from 'node:child_process';
import { once } from 'node:events';
import { createInterface } from 'node:readline';
import { useState } from 'react';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { expect, it } from 'vitest';
import { archiveApi, type HeasarcObservation } from '@/api/archiveApi';
import { apiClient } from '@/api/client';
import FileBrowserDialog from '@/pages/DataIngestion/FileBrowserDialog';
import { useUIStore } from '@/store/uiStore';

function Dialog({ observation }: { observation: HeasarcObservation }) {
  const [open, setOpen] = useState(true);
  return <FileBrowserDialog
    open={open}
    onClose={() => setOpen(false)}
    mission="NICER"
    obsid={observation.obsid}
    obsTime={observation.time}
    targetName={observation.name}
  />;
}

it('browses and selects measured NICER archive files with actual HEASARC handlers', async () => {
  const previous = await apiClient.getPort();
  const child = spawn('python', ['-B', '-m', 'tests.serve_heasarc_browse'], {
    cwd: 'python-backend', stdio: ['pipe', 'pipe', 'inherit'],
  });
  const closed = once(child, 'close');
  const output = createInterface({ input: child.stdout });
  try {
    const [line] = await Promise.race([
      once(output, 'line'),
      closed.then(() => { throw new Error('HEASARC renderer server did not start'); }),
    ]);
    const port = Number(line);
    expect(port).toBeGreaterThan(0);
    expect(port).toBeLessThan(65536);
    await apiClient.setPort(port);

    const search = await archiveApi.searchByObsid({ mission: 'NICER', obsid: '2300020114' });
    expect(search.success, search.message).toBe(true);
    expect(search.data?.observations).toHaveLength(1);
    const observation = search.data!.observations[0];
    expect(observation).toMatchObject({ obsid: '2300020114', name: 'kap01_Cet', exposure: 4910, num_fpm: 52 });
    render(<Dialog observation={observation} />);

    const download = screen.getByRole('button', { name: 'Download' });
    expect(download).toBeDisabled();
    const filename = 'ni2300020114_0mpu7_cl.evt.gz';
    const cleaned = await screen.findByRole('checkbox', { name: `Select ${filename}` }, { timeout: 125_000 });
    expect(screen.getByText('Target: kap01_Cet')).toBeInTheDocument();
    expect(screen.getByText(/Selected: 1 file/)).toBeInTheDocument();
    expect(cleaned).toBeChecked();
    expect(download).toBeEnabled();
    expect(screen.getByText(/Local File.*20 GiB.*8 GiB/)).toBeInTheDocument();

    const user = userEvent.setup();
    await user.click(screen.getByRole('button', { name: 'Collapse event_cl' }));
    await waitFor(() => expect(cleaned).not.toBeVisible());
    await user.click(screen.getByRole('button', { name: 'Expand event_cl' }));
    expect(await screen.findByRole('checkbox', { name: `Select ${filename}` })).toBeChecked();
    await user.click(cleaned);
    expect(download).toBeDisabled();
    await user.click(cleaned);
    const other = screen.getAllByRole('checkbox').find(checkbox => checkbox !== cleaned);
    expect(other).toBeDefined();
    await user.click(other!);
    expect(screen.getByText(/Selected: 2 files/)).toBeInTheDocument();
    expect(download).toBeDisabled();
    await user.click(other!);
    expect(download).toBeEnabled();

    // This DOM renderer genuinely has no Electron bridge. The application
    // must fail closed instead of downloading without a native save grant.
    expect(window.electronAPI).toBeUndefined();
    await user.click(download);
    expect(useUIStore.getState().notifications.at(-1)).toMatchObject({
      type: 'error', title: 'Secure Save Unavailable',
    });
    await user.click(screen.getByRole('button', { name: 'Close' }));
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
  } finally {
    output.close();
    child.stdin.end();
    const [code] = await closed;
    await apiClient.setPort(previous);
    expect(code).toBe(0);
  }
});
