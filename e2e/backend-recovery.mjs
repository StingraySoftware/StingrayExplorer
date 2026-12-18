/** Exercise an unexpected exit of the test application's own idle backend. */
import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { join } from 'node:path';

export async function checkBackendRecovery({
  page, python, root, applicationProcess, backendStatus, guard, poll,
  workspaceSettled, clickMenu, selectDialog, responseAfter, project, productId,
}) {
  await workspaceSettled(true);
  const ready = await backendStatus();
  assert.equal(ready.phase, 'ready');
  const segment = page.getByLabel('Segment size (s)', { exact: true });
  const restart = page.getByRole('button', { name: 'Restart Python backend', exact: true });
  await segment.fill('28');
  assert.equal((await workspaceSettled()).dirty, true);

  // The only candidate must be a direct child in this fixture's source
  // directory. Never stop by process name, port or a saved PID alone.
  assert.equal(applicationProcess.exitCode, null);
  execFileSync(python, ['-c', `
from pathlib import Path
import psutil, sys
app = psutil.Process(int(sys.argv[1]))
directory = Path(sys.argv[2]).resolve(strict=True)
children = [p for p in app.children() if p.name().lower().startswith("python")
            and Path(p.cwd()).resolve() == directory]
if len(children) != 1 or children[0].parent() != app:
    raise RuntimeError("Could not identify the test desktop's backend")
# SIGTERM can keep waiting for the open event streams. This check
# needs process loss without the normal shutdown handshake.
children[0].kill()
children[0].wait(timeout=15)
`, String(applicationProcess.pid), join(root, 'python-backend')], { stdio: 'pipe' });

  const lost = await poll(backendStatus, status => status.phase === 'error', 'unexpected backend exit');
  assert.equal(lost.generation, ready.generation);
  await page.getByText('Error', { exact: true }).first().waitFor();
  await restart.click();
  await guard.getByRole('button', { name: 'Cancel', exact: true }).click();
  assert.equal(await segment.inputValue(), '28');
  assert.equal((await workspaceSettled()).dirty, true);
  assert.equal((await backendStatus()).phase, 'error');
  await restart.click();
  await guard.getByRole('button', { name: 'Discard changes and continue', exact: true }).click();
  await poll(backendStatus, status => status.phase === 'ready' && status.generation > ready.generation,
    'recovery backend', 240_000);
  await page.getByText('Backend Ready', { exact: true }).waitFor();
  await guard.waitFor({ state: 'hidden' });
  const state = await page.evaluate(async () => {
    const { refreshWorkspaceBackendState } = await import('/src/api/workspaceBackendState.ts');
    return refreshWorkspaceBackendState();
  });
  assert.equal(state.has_data, false);
  assert.equal(state.active_jobs, 0);
  await selectDialog('open', project);
  await responseAfter('/api/projects/open', () => clickMenu(['File', 'Open Project...']));
  await page.getByText(`Result ID: ${productId}`, { exact: true }).waitFor();
  assert.equal(await segment.inputValue(), '24');
}
