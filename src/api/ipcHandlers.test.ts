import { describe, it } from 'vitest';

// The actual Electron IPC trust checks run in native-workspace-runtime.cjs.
// Actual measured clipboard roundtrip runs in workspace-linux-native.mjs.
// Earlier exact assertions remain in e2e/native-ipc-handlers.legacy-reference.txt.
describe('remaining native IPC qualification', () => {
  it.todo('dispatches permitted HTTPS and mailto links through the actual operating-system handler (requires approved real handler exercise; native refusal already verified)');
});
