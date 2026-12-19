import { describe, it } from 'vitest';

// Real menu, project chooser, save, confirmation and workspace tests are in
// workspace-linux-native.mjs, native-workspace-runtime.cjs and the mission
// action-gate/project-command suites. Earlier exact assertions remain in
// e2e/native-workspace-commands.legacy-reference.txt.
describe('remaining native workspace command qualification', () => {
  it.todo('opens native Import and Export, navigates, toggles the sidebar and opens Preferences (requires actual desktop menu and picker interaction)');
  it.todo('uses Open Recent only as a chooser hint, accepts a different genuine project selected there, and clears the actual list (native recent chooser cancellation verified)');
  it.todo('protects unsaved changes arriving before an actual file association startup handshake (requires a fresh native launch and genuine edit before readiness)');
  it.todo('keeps the native destructive-action guard connected when a native menu command changes routes (requires real pending native action)');
  it.todo('requires a new native discard approval after a genuine edit while the destructive-action confirmation is visible (real local open confirmation and main gate individually verified)');
  it.todo('keeps dirty work when the real main process rejects or loses an explicit discard response (requires actual main/renderer acknowledgement failure)');
  it.todo('keeps a native action blocked on actual Save and continue backend rejection (real native cancellation and successful acknowledgement verified)');
  it.todo('fails closed on unavailable ready-backend status and permits clean startup recovery (requires actual native status interruption in the guard, then real startup recovery)');
});
