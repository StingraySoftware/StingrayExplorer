import { describe, it } from 'vitest';

// Actual protocol, authenticated startup, restart, grants and process ownership
// run in e2e/native-workspace-runtime.cjs. The actual packaged backend/MIME
// qualification is e2e/packaged-linux-workspace-policy.mjs. Earlier exact
// assertions remain in e2e/python-manager.legacy-reference.txt.
describe('remaining native backend process qualification', () => {
  it.todo('uses only the genuine shipped onedir executable despite development settings (requires final private packaged artifact)');
  it.todo('refuses missing actual bundled backend rather than falling back to development or system Python (requires private derivative of final package)');
  it.todo('refuses the actual nonexecutable bundled backend (requires private permission mutation of final package derivative)');
  it.todo('coalesces overlapping starts without a console window on Windows (actual Linux start coalescence and process group verified; physical Windows native runtime required)');
  it.todo('retries an actual spawn failure without waiting for a nonexistent process tree (requires genuine native executable error followed by recovery)');
  it.todo('rejects an owned backend root exit between actual authenticated readiness and startup completion (requires reproducing the native readiness race)');
  it.todo('cancels a living startup and discards late output from the old actual owned process (requires real startup/termination race)');
  it.todo('aborts an in-flight actual authenticated probe so its old success cannot authorize a new process (requires genuine delayed response and replacement process; preflight abort verified)');
  it.todo('kills surviving genuine workers after the owned backend root exits first (requires active native worker group and actual root loss)');
  it.todo('retains and cleans a surviving worker group after unexpected root exit (requires live native owned workers after root termination)');
  it.todo('shares bounded shutdown and preserves a real replacement process from old timers (requires reproducible native stubborn child shutdown and restart)');
  it.todo('rejects within bounded deadline when a genuine owned tree cannot terminate (requires safely reproducible real process-tree failure)');
  it.todo('cancels queued native restart when a later actual stop supersedes it (requires reproducing overlapping owned-process transitions with live backend)');
  it.todo('propagates actual package version into the final authentic backend OpenAPI response (requires final packaged native runtime)');
  it.todo('propagates Electron parent lifetime into the actual backend watchdog (requires killing only an isolated native owning parent; frozen watcher and real backend independently verified)');
  it.todo('terminates on an actual malformed zero backend port announcement (requires naturally reproducible invalid production startup protocol; actual parser rejection verified)');
  it.todo('terminates on an actual duplicate backend port announcement (requires naturally reproducible duplicate production startup protocol)');
  it.todo('routes a real pre-readiness owned process exit to startup rejection rather than unexpected-ready exit handling (requires controlled actual native startup loss)');
});
