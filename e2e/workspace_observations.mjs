import assert from 'node:assert/strict';

/** Delay the first real response without changing its request or payload. */
export async function holdFirstResponse(page, endpoint, start, whilePending) {
  await page.evaluate((path) => {
    const originalFetch = window.fetch;
    window.__acceptanceHeldReady = false;
    window.__acceptanceHeldDelivered = false;
    window.__acceptanceRelease = null;
    window.__acceptanceOriginalFetch = originalFetch;
    window.fetch = async (...args) => {
      const response = await originalFetch(...args);
      if (!window.__acceptanceHeldReady && String(args[0]).endsWith(path)) {
        window.__acceptanceHeldReady = true;
        await new Promise((resolveResponse) => { window.__acceptanceRelease = resolveResponse; });
        const parse = response.json.bind(response);
        response.json = async () => {
          const payload = await parse();
          window.__acceptanceHeldDelivered = true;
          return payload;
        };
      }
      return response;
    };
  }, endpoint);
  try {
    await start();
    await page.waitForFunction(() => window.__acceptanceHeldReady === true);
    await whilePending();
  } finally {
    if (!page.isClosed()) await page.evaluate(() => {
      window.fetch = window.__acceptanceOriginalFetch;
      window.__acceptanceRelease?.();
    });
  }
  await page.waitForFunction(() => window.__acceptanceHeldDelivered === true);
  await page.evaluate(() => new Promise((resolveFrame) => {
    requestAnimationFrame(() => requestAnimationFrame(resolveFrame));
  }));
}

/** Delay delivery of a real backend response until a replacement spectrum is visible. */
export async function replaceSpectrumWithPendingDiagnostic(page, originalResultId, computeReplacement) {
  let replacement;
  await holdFirstResponse(page, '/api/spectrum/white-noise-level',
    () => page.getByRole('button', { name: 'Show white-noise level', exact: true }).click(),
    async () => {
      replacement = await computeReplacement();
      assert.notEqual(replacement.data.result_id, originalResultId);
      await page.getByText(`Result ID: ${replacement.data.result_id}`, { exact: true }).waitFor();
    });
  await page.getByRole('button', { name: 'Show white-noise level', exact: true }).waitFor();
  assert.equal(await page.getByText(/^Level /).count(), 0);
  return replacement;
}
