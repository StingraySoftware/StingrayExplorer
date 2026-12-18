import assert from 'node:assert/strict';

async function measureRoutes(page, navigate, curveId, spectrumId) {
  const timings = [];
  for (let round = 0; round < 3; round += 1) {
    for (const [path, title, id] of [
      ['/quicklook/light-curve', 'Light Curve', curveId],
      ['/quicklook/avg-power-spectrum', 'Averaged Power Spectrum', spectrumId],
    ]) {
      const start = performance.now();
      await navigate(path, title);
      await page.getByText(`Result ID: ${id}`, { exact: true }).waitFor();
      await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(() => resolve()))));
      timings.push(Math.round(performance.now() - start));
    }
  }
  return timings;
}

export async function checkBusyNavigation({ page, navigate, poll, curveId, spectrumId }) {
  const before = await measureRoutes(page, navigate, curveId, spectrumId);
  // Same local port-policy rejection as the remote ingestion check. Each
  // request exercises a real worker and SSE delivery without a network fetch.
  const ids = [];
  // Fill the history without exceeding the separate limit of 32 in-flight
  // workers when the host is busy. Check every refusal before eviction.
  for (let first = 0; first < 102; first += 12) {
    const batch = await page.evaluate(async start => {
      const { jobApi } = await import('/src/api/jobApi.ts');
      const submitted = [];
      for (let i = start; i < Math.min(start + 12, 102); i++) {
        const response = await jobApi.submitUrlJob({
          url: 'https://example.invalid:444/invalid.evt', name: `navigation_${i}`, fmt: 'ogip',
        });
        if (!response.success) throw new Error(`Failed to queue history check ${i} (${response.error})`);
        submitted.push(response.data.id);
      }
      return submitted;
    }, first);
    await poll(() => page.evaluate(async pending => {
      const { useJobStore } = await import('/src/store/jobStore.ts');
      return pending.every(id => useJobStore.getState().getJob(id)?.status === 'failed');
    }, batch), Boolean, 'locally refused history jobs');
    ids.push(...batch);
  }
  const retained = await poll(() => page.evaluate(async (last) => {
    const { useJobStore } = await import('/src/store/jobStore.ts');
    const state = useJobStore.getState();
    if (state.getJob(last)?.status !== 'failed' || state.getActiveJobCount()) return null;
    return state.getCompletedJobs().map(job => job.id);
  }, ids.at(-1)), value => value?.length === 100, 'final job failure and history eviction');
  const after = await measureRoutes(page, navigate, curveId, spectrumId);
  const mounted = await page.getByText(/^Remote load navigation_/).count();
  const logCount = await page.evaluate(async () => (await import('/src/store/logStore.ts')).useLogStore.getState().logs.length);
  assert.equal(await page.locator('[aria-label="Console entries"]').count(), 0);
  const metrics = { before, after, retained: retained.length, mounted, logCount };
  console.log('Navigation (ms)', JSON.stringify(metrics));
  assert.equal(retained.length, 100);
  assert.equal(mounted, 0);
  const expected = await page.evaluate(async () => {
    const { jobApi } = await import('/src/api/jobApi.ts');
    return (await jobApi.listJobs(true, 100)).data.map(job => job.id);
  });
  assert.deepEqual(new Set(retained), new Set(expected));
  assert.ok(retained.every(id => ids.includes(id)));
  return metrics;
}

export async function checkKeyboard({ page, clickMenu, spectrumId }) {
  await clickMenu(['View', 'Toggle Sidebar']);
  const jobs = page.getByRole('button', { name: 'Background jobs', exact: true });
  await jobs.press('Enter');
  const completed = page.getByRole('button', { name: 'Show completed (100)' });
  await completed.press('Enter');
  await page.getByText('Remote load navigation_101', { exact: true }).waitFor();
  await page.keyboard.press('Escape');
  await page.getByText('Remote load navigation_101', { exact: true }).waitFor({ state: 'detached' });
  assert.ok(await jobs.evaluate(button => button === document.activeElement));
  await clickMenu(['View', 'Toggle Sidebar']);
  await page.getByRole('button', { name: 'toggle sidebar', exact: true }).getByTestId('MenuOpenIcon').waitFor();
  const search = page.getByRole('button', { name: 'Search pages', exact: true });
  await search.press('Enter');
  const input = page.getByRole('combobox', { name: 'Search pages' });
  await input.press('ArrowUp');
  await input.press('Escape');
  await search.waitFor();
  assert.ok(await search.evaluate(button => button === document.activeElement));
  await search.press('Enter');
  await input.fill('Light Curve');
  await input.press('Enter');
  await page.getByRole('heading', { name: 'Light Curve', exact: true }).waitFor();
  await search.press('Enter');
  await input.fill('Averaged Power Spectrum');
  await input.press('Enter');
  await page.getByRole('heading', { name: 'Averaged Power Spectrum', exact: true }).waitFor();
  await page.getByText(`Result ID: ${spectrumId}`, { exact: true }).waitFor();
}

export async function checkClear({ page, workspaceSettled }) {
  const clean = await workspaceSettled(true);
  await page.getByRole('button', { name: 'Show completed (100)' }).press('Enter');
  await page.getByText('Remote load navigation_101', { exact: true }).waitFor();
  const [response] = await Promise.all([
    page.waitForResponse(r => r.request().method() === 'DELETE' && new URL(r.url()).pathname === '/api/jobs/completed'),
    page.getByRole('button', { name: 'Clear completed jobs' }).press('Enter'),
  ]);
  assert.equal(response.status(), 200);
  const { data } = await response.json();
  assert.equal(data.cleared_count, 100);
  assert.equal(new Set(data.cleared_ids).size, 100);
  await page.getByText('No jobs running or completed', { exact: true }).waitFor();
  const state = await page.evaluate(async () => {
    const { getWorkspaceChanges } = await import('/src/api/workspaceChanges.ts');
    const { jobApi } = await import('/src/api/jobApi.ts');
    return { changes: getWorkspaceChanges(), jobs: (await jobApi.listJobs()).data };
  });
  assert.deepEqual(state.jobs, []);
  assert.equal(state.changes.dirty, false);
  assert.equal(state.changes.revision, clean.revision);
}

export async function checkConsole({ page, clickMenu, applicationMenu }) {
  const consoleToggle = page.getByRole('button', { name: 'Toggle console', exact: true });
  const region = page.getByRole('region', { name: 'Console entries' });
  assert.equal(await consoleToggle.getAttribute('aria-expanded'), 'false');
  assert.equal(await region.count(), 0);
  const preference = page.getByRole('switch', { name: 'Show log panel', exact: true });
  const openPreferences = () => clickMenu([process.platform === 'darwin' ? applicationMenu : 'Edit', 'Preferences...']);
  const closePreferences = () => page.getByRole('button', { name: 'Done', exact: true }).click();
  await openPreferences();
  await preference.check();
  await closePreferences();
  await region.waitFor();
  await consoleToggle.press('Enter');
  await region.waitFor({ state: 'detached' });
  await openPreferences();
  assert.equal(await preference.isChecked(), false);
  await closePreferences();
}

// Hold the real result request before it reaches Python. The sidebar must
// preserve the finished job until the polling loop has read its response.
export async function checkPendingResult({ page, run, poll }) {
  let release;
  const gate = new Promise(resolve => { release = resolve; });
  let jobId;
  const path = /\/api\/jobs\/[^/]+\/result$/;
  const pause = async route => {
    jobId = new URL(route.request().url()).pathname.split('/').at(-2);
    await gate;
    await route.continue();
  };
  await page.route(path, pause);
  const verify = async () => {
    try {
      await poll(() => jobId, Boolean, 'pending worker result');
      await poll(() => page.evaluate(async id => {
        const { useJobStore } = await import('/src/store/jobStore.ts');
        return useJobStore.getState().getJob(id)?.status;
      }, jobId), status => status === 'completed', 'completed worker notification');
      await page.getByRole('button', { name: /^Show completed/ }).press('Enter');
      const [response] = await Promise.all([
        page.waitForResponse(r => r.request().method() === 'DELETE' && new URL(r.url()).pathname === '/api/jobs/completed'),
        page.getByRole('button', { name: 'Clear completed jobs' }).press('Enter'),
      ]);
      const receipt = await response.json();
      assert.equal(receipt.success, true);
      assert.ok(receipt.data.cleared_count > 0);
      assert.ok(!receipt.data.cleared_ids.includes(jobId));
      assert.ok(!new URL(response.url()).searchParams.getAll('job_id').includes(jobId));
      await page.getByRole('button', { name: /^Hide completed/ }).press('Enter');
    } finally {
      release();
    }
  };
  try {
    const [worker] = await Promise.all([run(), verify()]);
    return worker;
  } finally {
    release();
    await page.unroute(path, pause);
  }
}
