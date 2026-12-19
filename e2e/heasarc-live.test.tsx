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
import HeasarcBrowserPanel from '@/pages/DataIngestion/HeasarcBrowserPanel';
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

async function withBackend(verify: () => Promise<void>) {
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
    await verify();
  } finally {
    output.close();
    child.stdin.end();
    const [code] = await closed;
    await apiClient.setPort(previous);
    expect(code).toBe(0);
  }
}

it('browses and selects measured NICER archive files with actual HEASARC handlers', async () => {
  await withBackend(async () => {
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
    const title = screen.getByRole('heading', { level: 2, name: /Browse Files/ });
    expect(title.querySelector('h1,h2,h3,h4,h5,h6,div,p')).toBeNull();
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
  });
});

it('carries the actual RXTE catalog AO cycle from search to the science file browser', async () => {
  await withBackend(async () => {
    const user = userEvent.setup();
    render(<HeasarcBrowserPanel />);

    await user.click(await screen.findByRole('combobox', { name: 'Mission' }));
    await user.click(await screen.findByRole('option', { name: /RXTE/ }));
    await user.click(screen.getByRole('button', { name: 'ObsID' }));
    const obsid = '93087-01-02-11';
    await user.type(screen.getByLabelText('Observation ID'), obsid);
    await user.click(screen.getByRole('button', { name: 'Search HEASARC' }));
    const browse = await screen.findByRole('button', { name: `Browse files for ${obsid}` }, { timeout: 35_000 });
    expect(screen.getByText('4U_1636-53')).toBeInTheDocument();
    await user.click(browse);
    const file = 'SE7_1a654a70-1a654ad1.evt.gz';
    const first = await screen.findByRole('checkbox', { name: `Select ${file}` }, { timeout: 125_000 });
    const second = screen.getByRole('checkbox', { name: 'Select SE7_1a654af0-1a654fbe.evt.gz' });
    expect(screen.getByText(`https://heasarc.gsfc.nasa.gov/FTP/xte/data/archive/AO12/P93087/${obsid}/`)).toBeInTheDocument();
    expect(screen.getAllByText('Event', { exact: true }).length).toBeGreaterThanOrEqual(2);
    const selected = screen.getByRole('checkbox', { checked: true });
    if (selected !== first) {
      await user.click(selected);
      await user.click(first);
    }
    expect(first).toBeChecked();
    expect(second).not.toBeChecked();
    expect(screen.getByRole('button', { name: 'Download' })).toBeEnabled();
    await user.click(screen.getByRole('button', { name: 'Close' }));
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
  });
});
