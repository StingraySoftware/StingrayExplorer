import assert from 'node:assert/strict';

/** Delay delivery of a real backend response until a replacement spectrum is visible. */
export async function replaceSpectrumWithPendingDiagnostic(page, originalResultId, computeReplacement) {
  await page.evaluate(() => {
    const originalFetch = window.fetch;
    window.__acceptanceHeldReady = false;
    window.__acceptanceHeldDelivered = false;
    window.__acceptanceRelease = null;
    window.__acceptanceOriginalFetch = originalFetch;
    window.fetch = async (...args) => {
      const response = await originalFetch(...args);
      if (String(args[0]).endsWith('/api/spectrum/white-noise-level')) {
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
  });
  let replacement;
  try {
    await page.getByRole('button', { name: 'Show white-noise level', exact: true }).click();
    await page.waitForFunction(() => window.__acceptanceHeldReady === true);
    replacement = await computeReplacement();
    assert.notEqual(replacement.data.result_id, originalResultId);
    await page.getByText(`Result ID: ${replacement.data.result_id}`, { exact: true }).waitFor();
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
  await page.getByRole('button', { name: 'Show white-noise level', exact: true }).waitFor();
  assert.equal(await page.getByText(/^Level /).count(), 0);
  return replacement;
}
