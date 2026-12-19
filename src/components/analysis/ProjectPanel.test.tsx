import { it } from 'vitest';

// The native panel chooser, real save, no-overwrite, exact measured project
// restoration and archived result inputs are exercised by
// e2e/workspace-linux-native.mjs --panel-only. Keep the remaining original
// same-route success-notice assertion visible until native verification.
it.todo('shows Project reopened in the Analysis projects panel when a real project preserves that route (requires fresh native approval of the panel-saved measured archive; historical exact assertions in e2e/project-panel.legacy-reference.txt)');
