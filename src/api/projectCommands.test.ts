import { describe, it } from 'vitest';

// Genuine replacements: workspace-linux-native.mjs --panel-only,
// project-commands.mission.test.tsx and client-workspace.mission.test.tsx.
// Preserve all earlier assertions in e2e/project-commands.legacy-reference.txt.
describe('project command qualification gaps', () => {
  it.todo('preserves a real staging cleanup warning alongside a late save acknowledgement (requires a reproducible genuine publication cleanup failure)');
  it.todo('rejects a genuine retained save response after an actual owned backend restart (requires native in-flight response and backend loss/recovery)');
  it.todo('keeps new edits when the actual native project chooser is pending (requires an actual editable renderer transition during the modal native chooser)');
  it.todo('keeps an unseen measured backend publication while the actual project chooser is pending (requires an in-flight scientific operation and fresh native selection)');
});
