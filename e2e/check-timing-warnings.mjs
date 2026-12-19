/** Render real timing warnings from a verified saved desktop analysis on stdin. */
import assert from 'node:assert/strict';
import { json } from 'node:stream/consumers';
import { fileURLToPath } from 'node:url';
import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { createServer } from 'vite';

const { records, workspace } = await json(process.stdin);
const server = await createServer({
  root: fileURLToPath(new URL('../', import.meta.url)),
  resolve: { alias: { '@': fileURLToPath(new URL('../src', import.meta.url)) } },
  configFile: false, envDir: false,
  server: { middlewareMode: true, hmr: false, watch: null },
  optimizeDeps: { noDiscovery: true },
});
try {
  const { restoreAnalyses, analysisRuntimeState } = await server.ssrLoadModule('/src/api/projectResults.ts');
  const { UtilityWarnings } = await server.ssrLoadModule('/src/components/utilities/UtilityResult.tsx');
  const { restoreWorkspaceSession } = await server.ssrLoadModule('/src/api/workspaceSession.ts');
  const { quickLookFields } = await server.ssrLoadModule('/src/api/quickLookFields.ts');
  const { usePairedSelection } = await server.ssrLoadModule('/src/hooks/usePairedSelection.ts');
  restoreWorkspaceSession(workspace);
  restoreAnalyses(records);
  function PairSelection({ page, inputs }) {
    const curves = workspace.fields[`QuickLook/${page}:useCurves`];
    const pair = usePairedSelection(quickLookFields[page].prefix, curves);
    assert.equal(pair.error, null);
    assert.equal(pair.twoBand, true);
    assert.deepEqual(pair.requestSelections.selection_1, inputs.selection_1);
    assert.deepEqual(pair.requestSelections.selection_2, inputs.selection_2);
    return pair.inputLabel;
  }
  assert.ok(Object.keys(records).length);
  for (const [label, record] of Object.entries(records)) {
    assert.ok(['Time Lags', 'Coherence'].includes(label));
    const prompt = renderToStaticMarkup(createElement(PairSelection, {
      page: label.replace(' ', ''), inputs: record.resultInputs,
    }));
    assert.equal(prompt, 'two bands of one event list');
    const { warnings, result, stale } = analysisRuntimeState(label);
    assert.ok(stale);
    const expected = new Set([...record.warnings, ...record.result.warnings]);
    assert.ok(expected.size, 'Choose a timing analysis with recorded warnings');
    const html = renderToStaticMarkup(createElement(UtilityWarnings, { warnings, result }));
    for (const message of expected) {
      const escaped = renderToStaticMarkup(createElement('span', null, message)).slice(6, -7);
      assert.equal(html.split(escaped).length - 1, 1, message);
    }
    console.log(label, expected.size, 'distinct warnings displayed once');
  }
} finally {
  await server.close();
}
