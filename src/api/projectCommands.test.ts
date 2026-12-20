import { describe, it } from 'vitest';

// Genuine replacements: workspace-linux-native.mjs --panel-only,
// project-commands.mission.test.tsx and client-workspace.mission.test.tsx.
// Preserve all earlier assertions in e2e/project-commands.legacy-reference.txt.
describe('project command qualification gaps', () => {
  it.todo('rejects a genuine retained save response after a replacement backend has already started (actual successful old receipt after backend loss is stale; verified native busy gate blocks explicit restart until save settles; requires a legitimate replacement crossing)');
});
