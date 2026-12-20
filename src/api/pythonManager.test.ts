import { describe, it } from 'vitest';

// Actual protocol, authenticated startup, restart, grants and process ownership
// run in e2e/native-workspace-runtime.cjs. The actual packaged backend/MIME
// qualification is e2e/packaged-linux-workspace-policy.mjs. Earlier exact
// assertions remain in e2e/python-manager.legacy-reference.txt. The real
// surviving-worker/root-loss checks run in e2e/packaged-native-worker-group.mjs.
// The real OS exec failure/recovery runs in e2e/packaged-native-spawn-failure.mjs.
// Actual Win32 overlapping-start and hidden-console control is exercised by
// e2e/prepare-packaged-win32-manager.mjs with the native observer. Physical x64
// release qualification remains separate from the verified Windows ARM64 guest.
describe('remaining native backend process qualification', () => {
  it.todo('rejects an owned backend root exit between actual authenticated readiness and startup completion (requires reproducing the native readiness race)');
  it.todo('ignores a genuine buffered old-child announcement after replacement (actual living startup cancellation and fresh recovery verified; requires observable delayed native pipe delivery)');
  it.todo('aborts an in-flight actual authenticated probe so its old success cannot authorize a new process (requires genuine delayed response and replacement process; preflight abort verified)');
  it.todo('rejects within bounded deadline when a genuine owned tree cannot terminate (requires safely reproducible real process-tree failure)');
  it.todo('terminates on an actual malformed zero backend port announcement (requires naturally reproducible invalid production startup protocol; actual parser rejection verified)');
  it.todo('terminates on an actual duplicate backend port announcement (requires naturally reproducible duplicate production startup protocol)');
});
