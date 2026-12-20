import { describe, it } from 'vitest';

// Real menu, project chooser, save, confirmation and workspace tests are in
// workspace-linux-native.mjs, native-workspace-runtime.cjs and the mission
// action-gate/project-command suites. Earlier exact assertions remain in
// e2e/native-workspace-commands.legacy-reference.txt. The real stale discard
// reapproval check runs in e2e/packaged-native-discard-reapproval.mjs.
describe('remaining native workspace command qualification', () => {
  it.todo('protects unsaved changes arriving before an actual file association startup handshake (requires a fresh native launch and genuine edit before readiness)');
  it.todo('keeps dirty work when the real main process rejects or loses an explicit discard response (requires actual main/renderer acknowledgement failure)');
  it.todo('fails closed on unavailable ready-backend status and permits clean startup recovery (requires actual native status interruption in the guard, then real startup recovery)');
});
