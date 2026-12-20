import { spawn, type ChildProcess } from 'child_process';
import { randomBytes } from 'crypto';
import path from 'path';
import { app } from 'electron';
import http from 'http';
import { accessSync, constants } from 'fs';
import {
  MAX_FILE_GRANT_RESPONSE_BYTES,
  parseFileGrantResponse,
  type NativeFileGrant,
} from './fileGrantResponse';
export type { NativeFileGrant } from './fileGrantResponse';

const FILE_GRANT_ENDPOINT = '/internal/file-grants/issue';
const BACKEND_SESSION_HEADER = 'X-Stingray-Session';
const FILE_GRANT_ISSUER_HEADER = 'X-Stingray-Grant-Issuer';
const FILE_GRANT_REQUEST_TIMEOUT_MS = 5000;
const MAX_SELECTED_PATH_LENGTH = 4096;
const MAX_FILE_GRANT_REQUEST_BYTES = 16 * 1024;
export const DEFAULT_BACKEND_PORT = 8765;

function windowsTaskkillExecutable(): string {
  // The packaged app can run with an empty tool PATH. Use the Windows
  // system executable directly, including installations on other drives.
  const systemRoot = process.env.SystemRoot || process.env.WINDIR;
  if (!systemRoot || !/^[a-z]:[\\/]/i.test(systemRoot) || !path.win32.isAbsolute(systemRoot)) {
    throw new Error('The absolute Windows system directory is unavailable');
  }
  return path.win32.join(systemRoot, 'System32', 'taskkill.exe');
}

export function pixiPythonExecutable(appPath: string, platform: NodeJS.Platform, architecture?: NodeJS.Architecture): string {
  const paths = platform === 'win32' ? path.win32 : path.posix;
  const workspace = platform === 'win32' && architecture === 'arm64'
    ? paths.join(appPath, 'platforms', 'windows-arm64') : appPath;
  const environment = paths.join(workspace, '.pixi', 'envs', 'default');
  return platform === 'win32'
    ? paths.join(environment, 'python.exe')
    : paths.join(environment, 'bin', 'python');
}

/** Parse the backend's stdout protocol without accepting ambiguous port text. */
export function parseBackendPortAnnouncement(line: string): number | null {
  const match = /^BACKEND_PORT:([1-9][0-9]{0,4})$/.exec(line);
  if (!match) return null;
  const port = Number(match[1]);
  return port >= 1 && port <= 65535 ? port : null;
}

export type LogLevel = 'info' | 'warn' | 'error' | 'debug';
export type LogSource = 'python' | 'electron';

export interface LogMessage {
  level: LogLevel;
  source: LogSource;
  message: string;
}

export type LogCallback = (level: LogLevel, message: string, source: LogSource) => void;

export interface PythonExitInfo {
  code: number | null;
  signal: NodeJS.Signals | null;
}

export type UnexpectedExitCallback = (info: PythonExitInfo) => void;

/** An explicit stop/restart superseded a startup; it is not a backend failure. */
export class PythonStartupCancelledError extends Error {
  constructor() {
    super('Python backend startup was cancelled');
    this.name = 'PythonStartupCancelledError';
  }
}

export class PythonManager {
  private process: ChildProcess | null = null;
  private port: number = DEFAULT_BACKEND_PORT;
  private announcedPort: number | null = null;
  private retryInterval: number = 500; // ms between health checks
  // Soft threshold after which the wait for /health is logged as a warning.
  // A cold first launch imports the full scientific stack (stingray, numba,
  // astropy, scipy) and warms numba's compile cache — ~60s normally, but a
  // loaded machine can push it well past any fixed cap, so we never give up
  // while the child process is still alive (see waitForReady). A genuine
  // startup crash still surfaces quickly because the process exits.
  private slowStartWarnMs: number = 180000; // 3 minutes
  private progressLogIntervalMs: number = 15000; // emit a "still waiting" log every 15s
  private isRunning: boolean = false;
  private startupError: Error | null = null;
  private logCallback: LogCallback | null = null;
  private unexpectedExitCallback: UnexpectedExitCallback | null = null;
  private readonly expectedExits = new WeakSet<ChildProcess>();
  private readonly exitedProcesses = new WeakSet<ChildProcess>();
  private lastLaunch: ChildProcess | null = null;
  private pendingStart: { controller: AbortController; promise: Promise<void> } | null = null;
  private stopping: Promise<void> | null = null;
  private stopRevision = 0;
  // Shared only with Electron main and the child backend. The renderer never
  // receives this credential; main adds it to trusted loopback requests.
  private readonly backendSessionSecret: string = randomBytes(32).toString('hex');
  // Shared only with the spawned loopback backend. Renderer code receives
  // short-lived HMAC grants, never this secret, so it cannot substitute a
  // manually typed path for one selected in an owned native dialog.
  private readonly fileGrantSecret: string = randomBytes(32).toString('hex');

  /**
   * Set the log callback for sending logs to the renderer
   */
  setLogCallback(callback: LogCallback): void {
    this.logCallback = callback;
  }

  /** Report only child exits that occur after authenticated readiness. */
  setUnexpectedExitCallback(callback: UnexpectedExitCallback): void {
    this.unexpectedExitCallback = callback;
  }

  /**
   * Send a log message via the callback
   */
  private sendLog(level: LogLevel, message: string): void {
    if (this.logCallback) {
      this.logCallback(level, message, 'python');
    } else {
      console.log(`[Python] ${message}`);
    }
  }

  /**
   * Start the Python backend process
   */
  start(): Promise<void> {
    if (this.isRunning) {
      this.sendLog('info', 'Python backend is already running');
      return Promise.resolve();
    }
    if (this.pendingStart) return this.pendingStart.promise;
    // A failed root can leave an inherited worker group behind. Finish that
    // captured launch before creating another one in this manager.
    if (this.lastLaunch && !this.process && !this.stopping) {
      void this.stopCapturedProcess(this.lastLaunch).catch(() => undefined);
    }
    const controller = new AbortController();
    const promise = Promise.resolve().then(async () => {
      // A replacement cannot race the shutdown timers of its predecessor.
      if (this.stopping) await this.stopping;
      this.assertStartupActive(controller.signal);
      await this.startProcess(controller.signal);
    }).finally(() => {
      if (this.pendingStart?.controller === controller) this.pendingStart = null;
    });
    this.pendingStart = { controller, promise };
    return promise;
  }

  private assertStartupActive(signal: AbortSignal): void {
    if (signal.aborted) throw new PythonStartupCancelledError();
  }

  private async startProcess(signal: AbortSignal): Promise<void> {

    this.announcedPort = null;
    this.port = DEFAULT_BACKEND_PORT;
    this.isRunning = false;
    this.startupError = null;

    // An external backend cannot prove that it shares this launch credential.
    // Refuse it instead of silently attaching to an unauthenticated process.
    const alreadyRunning = await this.checkHealth(DEFAULT_BACKEND_PORT, signal);
    this.assertStartupActive(signal);
    if (alreadyRunning) {
      throw new Error(
        `A backend is already responding on 127.0.0.1:${this.port}, but Electron did not launch it and cannot authenticate it. ` +
        'Stop the external backend, then restart Stingray Explorer.'
      );
    }

    // Not running, start it ourselves
    const isDev = !app.isPackaged;
    const { pythonPath, args } = this.getPythonCommand();

    if (app.isPackaged) {
      try { accessSync(pythonPath, constants.X_OK); }
      catch {
        throw new Error('The bundled scientific backend is missing or is not executable. Reinstall Stingray Explorer; the packaged app cannot use a system Python installation.');
      }
    }

    this.sendLog('info', `Starting Python backend: ${pythonPath} ${args.join(' ')}`);

    const child = spawn(pythonPath, args, {
      cwd: isDev ? path.join(app.getAppPath(), 'python-backend') : undefined,
      env: {
        ...process.env,
        PYTHONUNBUFFERED: '1',
        PYTHONDONTWRITEBYTECODE: '1',
        // Python 3.14+: make warnings.catch_warnings state context-local instead
        // of process-global, so the concurrent warning capture in
        // services/analysis_helpers.py (collect_warnings) can run lock-free.
        // Unknown to older interpreters, which simply ignore it; analysis_helpers
        // falls back to a serializing lock whenever the flag is not active.
        // Requires that any global warnings.showwarning replacement chain to the
        // handler it displaced - utils/log_stream.py does, and
        // tests/test_analysis_helpers.py keeps it that way.
        PYTHON_CONTEXT_AWARE_WARNINGS: '1',
        STINGRAY_BACKEND_SESSION_SECRET: this.backendSessionSecret,
        STINGRAY_FILE_GRANT_SECRET: this.fileGrantSecret,
        // package.json is the only version source; a packaged backend cannot read it.
        STINGRAY_EXPLORER_VERSION: app.getVersion(),
        // The backend exits by itself if this process dies without stopping
        // it (python-backend/utils/parent_watchdog.py), so a crash cannot leave
        // an orphan holding the port that the next launch would refuse.
        STINGRAY_PARENT_PID: String(process.pid),
      },
      stdio: ['ignore', 'pipe', 'pipe'],
      // Keep workers spawned by Python in one owned POSIX session so a forced
      // shutdown can terminate the whole tree, even if Python exits first.
      detached: process.platform !== 'win32',
      // The frozen backend is a console program; on Windows it would otherwise
      // open a console window beside the app. Workers it spawns share that
      // hidden console. Ignored on other platforms.
      windowsHide: true,
    });
    this.process = child;
    this.lastLaunch = child;

    let stdoutBuffer = '';
    let stderrBuffer = '';
    const handleOutput = (
      chunk: Buffer | string,
      defaultLevel: LogLevel,
      stream: 'stdout' | 'stderr'
    ) => {
      if (signal.aborted || this.process !== child) return;
      const buffer = stream === 'stdout' ? stdoutBuffer : stderrBuffer;
      const lines = (buffer + chunk.toString()).split('\n');
      const partial = lines.pop() ?? '';
      if (stream === 'stdout') stdoutBuffer = partial;
      else stderrBuffer = partial;
      for (const rawLine of lines) {
        const line = rawLine.endsWith('\r') ? rawLine.slice(0, -1) : rawLine;
        if (!line) continue;
        if (defaultLevel === 'info' && line.startsWith('BACKEND_PORT:')) {
          const parsedPort = parseBackendPortAnnouncement(line);
          if (parsedPort === null || this.announcedPort !== null) {
            this.startupError = new Error('Python backend announced an invalid or duplicate port');
            if (this.process === child) child.kill('SIGTERM');
          } else {
            this.announcedPort = parsedPort;
            this.port = parsedPort;
            this.sendLog('info', `Backend will use port ${parsedPort}`);
          }
        }
        const level = this.detectLogLevel(line, defaultLevel);
        this.sendLog(level, line);
      }
    };

    // Handle stdout
    child.stdout?.on('data', (data: Buffer) => handleOutput(data, 'info', 'stdout'));

    // Handle stderr
    child.stderr?.on('data', (data: Buffer) => handleOutput(data, 'warn', 'stderr'));

    // Handle process exit
    child.on('exit', (code, signal) => {
      this.exitedProcesses.add(child);
      const wasRunning = this.process === child && this.isRunning;
      const wasExpected = this.expectedExits.delete(child);
      const message = `Python backend exited with code ${code}, signal ${signal}`;
      this.sendLog(code === 0 ? 'info' : 'error', message);
      if (this.process === child) {
        this.isRunning = false;
        this.announcedPort = null;
        this.port = DEFAULT_BACKEND_PORT;
        this.process = null;
      }
      if (wasRunning && !wasExpected) {
        this.unexpectedExitCallback?.({ code, signal });
      }
      if (this.lastLaunch === child && child.pid !== undefined && !this.stopping) {
        void this.stopCapturedProcess(child).catch((error) => {
          this.sendLog('error', `Failed to stop exited backend workers: ${error.message}`);
        });
      }
    });

    // Handle process error
    child.on('error', (error) => {
      if (signal.aborted || this.process !== child) return;
      this.sendLog('error', `Failed to start Python backend: ${error.message}`);
      if (this.process === child) {
        this.isRunning = false;
        this.announcedPort = null;
        this.port = DEFAULT_BACKEND_PORT;
        this.startupError = error;
        // A failed spawn has no native process to wait for or terminate.
        if (child.pid === undefined) {
          this.process = null;
          if (this.lastLaunch === child) this.lastLaunch = null;
          this.exitedProcesses.add(child);
        }
      }
    });

    // Wait for backend to be ready
    try {
      await this.waitForReady(child, signal);
      this.assertStartupActive(signal);
      if (this.process !== child || this.announcedPort === null) {
        throw new Error('Python backend process exited before becoming ready');
      }
      this.isRunning = true;
    } catch (error) {
      if (!signal.aborted && this.process === child) {
        await this.stop();
      }
      throw error;
    }
  }

  /**
   * Detect log level from message content
   */
  private detectLogLevel(message: string, defaultLevel: LogLevel = 'info'): LogLevel {
    const lowerMessage = message.toLowerCase();

    // Check for explicit level prefixes (uvicorn style: "INFO:", "WARNING:", etc.)
    if (lowerMessage.startsWith('info:') || lowerMessage.includes('info:    ')) {
      return 'info';
    }
    if (lowerMessage.startsWith('debug:')) {
      return 'debug';
    }

    // Check for error indicators
    if (lowerMessage.startsWith('error:') || lowerMessage.includes('error') ||
        lowerMessage.includes('exception') || lowerMessage.includes('traceback')) {
      return 'error';
    }

    // Check for warning indicators
    if (lowerMessage.startsWith('warning:') || lowerMessage.startsWith('warn:') ||
        lowerMessage.includes('warning') || lowerMessage.includes('warn')) {
      return 'warn';
    }

    return defaultLevel;
  }

  /**
   * Stop the Python backend process
   */
  stop(): Promise<void> {
    this.stopRevision += 1;
    // Cancel preflight too: it must never spawn after a window has quit.
    this.pendingStart?.controller.abort();
    this.pendingStart = null;
    this.sendLog('info', 'Stopping Python backend...');

    // If we spawned it, kill the process
    this.announcedPort = null;
    this.port = DEFAULT_BACKEND_PORT;
    this.isRunning = false;
    if (this.stopping) return this.stopping;
    const proc = this.process ?? this.lastLaunch;
    if (!proc) return Promise.resolve();
    return this.stopCapturedProcess(proc);
  }

  private stopCapturedProcess(proc: ChildProcess): Promise<void> {
    if (this.stopping) return this.stopping;
    const completion = this.stopProcessTree(proc).finally(() => {
      if (this.stopping === completion) this.stopping = null;
    });
    this.stopping = completion;
    return completion;
  }

  /** Bounded shutdown of the captured launch, never the manager's replacement. */
  private stopProcessTree(proc: ChildProcess): Promise<void> {
    return new Promise((resolve, reject) => {
      this.expectedExits.add(proc);
      const pid = proc.pid;
      const ownsGroup = process.platform !== 'win32' && Number.isInteger(pid) && Number(pid) > 0;
      let rootExited = this.exitedProcesses.has(proc) || proc.exitCode != null || proc.signalCode != null;
      let settled = false;
      let taskkillPending = 0;
      const groupAlive = (): boolean => {
        if (!ownsGroup) return false;
        try {
          process.kill(-Number(pid), 0);
          return true;
        } catch (error) {
          if ((error as NodeJS.ErrnoException).code === 'ESRCH') return false;
          return true;
        }
      };
      const finish = (error?: Error) => {
        if (settled) return;
        settled = true;
        clearInterval(pollTimer);
        clearTimeout(forceKillTimer);
        clearTimeout(deadlineTimer);
        proc.removeListener('exit', onExit);
        if (this.process === proc) {
          this.announcedPort = null;
          this.port = DEFAULT_BACKEND_PORT;
          this.isRunning = false;
          if (!error) this.process = null;
        }
        if (!error && this.lastLaunch === proc) this.lastLaunch = null;
        if (error) reject(error);
        else {
          this.sendLog('info', 'Python backend stopped');
          resolve();
        }
      };
      const checkStopped = () => {
        if (rootExited && !groupAlive() && taskkillPending === 0) finish();
      };
      const signalTree = (force: boolean) => {
        try {
          if (ownsGroup) {
            try { process.kill(-Number(pid), force ? 'SIGKILL' : 'SIGTERM'); }
            catch (error) {
              if ((error as NodeJS.ErrnoException).code !== 'ESRCH') throw error;
            }
          } else if (process.platform === 'win32' && pid !== undefined) {
            // Node maps SIGTERM to immediate root termination on Windows.
            // taskkill /T retains the tree relationship while stopping workers.
            const taskkill = windowsTaskkillExecutable();
            taskkillPending += 1;
            const killer = spawn(taskkill, ['/pid', String(pid), '/t', ...(force ? ['/f'] : [])], {
              windowsHide: true, stdio: 'ignore',
            });
            let completed = false;
            const timeout = setTimeout(() => {
              killer.kill();
              complete('Windows backend process tree stop helper timed out');
            }, 2000);
            const complete = (failure?: string) => {
              if (completed) return;
              completed = true;
              clearTimeout(timeout);
              taskkillPending -= 1;
              if (failure) this.sendLog('warn', failure);
              checkStopped();
            };
            killer.once('exit', (code, signal) => complete(code === 0 ? undefined :
              `Windows backend process tree stop helper exited with code ${code}, signal ${signal}`));
            killer.once('error', (error: NodeJS.ErrnoException) => complete(
              `Windows backend process tree stop helper failed to launch (${error.code ?? 'unknown'})`));
          } else {
            proc.kill(force ? 'SIGKILL' : 'SIGTERM');
          }
        } catch (error) {
          finish(error instanceof Error ? error : new Error(String(error)));
        }
      };
      const onExit = () => {
        rootExited = true;
        // A root exit is not enough when a worker outlives its parent.
        if (groupAlive()) signalTree(true);
        checkStopped();
      };
      const pollTimer = setInterval(checkStopped, 50);
      const forceKillTimer = setTimeout(() => {
        this.sendLog('warn', 'Force killing Python backend process tree...');
        signalTree(true);
        checkStopped();
      }, 5000);
      const deadlineTimer = setTimeout(() => {
        finish(new Error('The Python backend process tree did not stop within 8 seconds'));
      }, 8000);
      proc.once('exit', onExit);
      checkStopped();
      if (settled) return;
      signalTree(false);
      checkStopped();
    });
  }

  /**
   * Get the Python command and arguments based on environment
   */
  private getPythonCommand(): { pythonPath: string; args: string[] } {
    const isDev = !app.isPackaged;

    if (isDev) {
      // Development: run main.py from python-backend directory
      // The cwd is set to python-backend in the spawn call
      // Use only the checkout's configured Pixi interpreter.
      const pixiPython = pixiPythonExecutable(app.getAppPath(), process.platform, process.arch);
      return {
        pythonPath: pixiPython,
        args: ['main.py'],
      };
    } else {
      // Production: use bundled executable
      const platform = process.platform;
      let executableName = 'stingray-backend';

      if (platform === 'win32') {
        executableName = 'stingray-backend.exe';
      }

      const executablePath = path.join(process.resourcesPath, 'python-backend', executableName);

      return {
        pythonPath: executablePath,
        args: [],
      };
    }
  }

  /**
   * Wait for the Python backend to be ready
   */
  private async waitForReady(child: ChildProcess, signal: AbortSignal): Promise<void> {
    this.sendLog(
      'info',
      'Waiting for Python backend to be ready (first launch can take ~60s while the scientific stack and numba caches warm up)...'
    );

    const startTime = Date.now();
    let lastProgressLog = startTime;
    let slowStartWarned = false;

    // Poll until the backend is healthy or the process dies. There is no hard
    // deadline: a fixed cap (previously 180s) was observed expiring while the
    // child was alive and still importing, leaving the app stuck in an error
    // state even though the backend became healthy seconds later. A live
    // process is either booting or serving — only a dead one is a failure.
    for (;;) {
      this.assertStartupActive(signal);
      // If we spawned the process and it has already exited, fail fast so the
      // real error (crash, missing dependency, etc.) surfaces immediately.
      // The exit handler in start() sets this.process to null on child exit.
      if (this.startupError) {
        throw this.startupError;
      }
      if (this.process !== child) {
        throw new Error('Python backend process exited before becoming ready');
      }

      try {
        const announcedPort = this.announcedPort;
        if (announcedPort !== null && await this.checkAuthenticatedReady(announcedPort, signal)) {
          this.assertStartupActive(signal);
          if (this.process !== child) throw new Error('Python backend process exited before becoming ready');
          const elapsed = ((Date.now() - startTime) / 1000).toFixed(1);
          this.sendLog('info', `Python backend is ready! (took ${elapsed}s)`);
          // Log delivery is synchronous and may run other lifecycle callbacks.
          // Require a fresh authenticated response after notification before
          // publishing readiness. A child can exit before Node has dispatched
          // its process event; an old successful probe must not authorize it.
          this.assertStartupActive(signal);
          if (this.process === child && this.announcedPort === announcedPort &&
              await this.checkAuthenticatedReady(announcedPort, signal)) {
            this.assertStartupActive(signal);
            if (this.process !== child || this.announcedPort !== announcedPort) {
              throw new Error('Python backend process exited before becoming ready');
            }
            return;
          }
        }
      } catch {
        // Ignore errors, keep trying
      }
      this.assertStartupActive(signal);

      // Periodic progress so a slow cold start doesn't look like a hang, with
      // a one-time escalation to warn once the start is unusually slow.
      if (Date.now() - lastProgressLog >= this.progressLogIntervalMs) {
        const elapsed = Math.round((Date.now() - startTime) / 1000);
        if (!slowStartWarned && Date.now() - startTime >= this.slowStartWarnMs) {
          slowStartWarned = true;
          this.sendLog(
            'warn',
            `Python backend is taking unusually long to start (${elapsed}s); continuing to wait while the process is alive. Use the restart button if it never comes up.`
          );
        } else {
          this.sendLog('info', `Still waiting for Python backend... (${elapsed}s elapsed)`);
        }
        lastProgressLog = Date.now();
      }

      await this.sleep(this.retryInterval, signal);
    }
  }

  /**
   * Check if the backend is healthy
   */
  private checkHealth(port: number = this.getPort(), signal?: AbortSignal): Promise<boolean> {
    return new Promise((resolve) => {
      if (signal?.aborted) { resolve(false); return; }
      let settled = false;
      const finish = (healthy: boolean) => {
        if (settled) return;
        settled = true;
        signal?.removeEventListener('abort', onAbort);
        resolve(healthy);
      };
      const onAbort = () => { req.destroy(); finish(false); };
      const req = http.request(
        {
          hostname: '127.0.0.1',
          port,
          path: '/health',
          method: 'GET',
          timeout: 1000,
        },
        (res) => {
          res.resume();
          finish(res.statusCode === 200);
        }
      );

      req.on('error', () => {
        finish(false);
      });

      req.on('timeout', () => {
        req.destroy();
        finish(false);
      });
      signal?.addEventListener('abort', onAbort, { once: true });
      req.end();
    });
  }

  /** Confirm that the child received this launch's private session credential. */
  private checkAuthenticatedReady(port: number, signal?: AbortSignal): Promise<boolean> {
    return new Promise((resolve) => {
      if (signal?.aborted) { resolve(false); return; }
      let settled = false;
      const finish = (ready: boolean) => {
        if (settled) return;
        settled = true;
        signal?.removeEventListener('abort', onAbort);
        resolve(ready);
      };
      const onAbort = () => { req.destroy(); finish(false); };
      const req = http.request(
        {
          hostname: '127.0.0.1',
          port,
          path: '/api/status',
          method: 'GET',
          headers: { [BACKEND_SESSION_HEADER]: this.backendSessionSecret },
          timeout: 1000,
        },
        (res) => {
          res.resume();
          finish(res.statusCode === 200);
        }
      );

      req.on('error', () => finish(false));
      req.on('timeout', () => {
        req.destroy();
        finish(false);
      });
      signal?.addEventListener('abort', onAbort, { once: true });
      req.end();
    });
  }

  /**
   * Sleep for a specified number of milliseconds
   */
  private sleep(ms: number, signal?: AbortSignal): Promise<void> {
    return new Promise((resolve, reject) => {
      if (signal?.aborted) { reject(new PythonStartupCancelledError()); return; }
      const finish = () => {
        signal?.removeEventListener('abort', onAbort);
        resolve();
      };
      const timer = setTimeout(finish, ms);
      const onAbort = () => {
        clearTimeout(timer);
        signal?.removeEventListener('abort', onAbort);
        reject(new PythonStartupCancelledError());
      };
      signal?.addEventListener('abort', onAbort, { once: true });
    });
  }

  /**
   * Get the port the Python backend is running on
   */
  getPort(): number {
    return this.announcedPort ?? DEFAULT_BACKEND_PORT;
  }

  /**
   * Check if the Python backend is running
   */
  getIsRunning(): boolean {
    return this.isRunning;
  }

  /** Credential available to Electron main for trusted backend requests only. */
  getBackendSessionSecret(): string {
    if (!this.process || this.announcedPort === null || !this.isRunning) {
      throw new Error('Backend session authentication is unavailable before startup');
    }
    return this.backendSessionSecret;
  }

  /**
   * Exchange an exact native-dialog selection for a short-lived backend grant.
   * Both credentials remain in Electron main; renderer requests never receive
   * either header and cannot ask the backend to authorize an arbitrary path.
   */
  issueFileGrant(selectedPath: string, access: 'read' | 'write'): Promise<NativeFileGrant> {
    if (!this.process || !this.isRunning) {
      return Promise.reject(
        new Error(
          'Native file authorization is unavailable until the Electron-managed backend is ready. Wait for startup to finish, then select the file again.'
        )
      );
    }
    if (
      typeof selectedPath !== 'string' ||
      selectedPath.length === 0 ||
      selectedPath.length > MAX_SELECTED_PATH_LENGTH ||
      selectedPath.includes('\0')
    ) {
      return Promise.reject(new Error('The native file dialog returned an invalid path'));
    }

    const requestBody = Buffer.from(JSON.stringify({ path: selectedPath, access }), 'utf8');
    if (requestBody.byteLength > MAX_FILE_GRANT_REQUEST_BYTES) {
      return Promise.reject(new Error('The selected path is too long to authorize safely'));
    }

    return new Promise((resolve, reject) => {
      let settled = false;
      const fail = (message: string) => {
        if (settled) return;
        settled = true;
        clearTimeout(deadlineTimer);
        reject(new Error(message));
      };
      const succeed = (grant: NativeFileGrant) => {
        if (settled) return;
        settled = true;
        clearTimeout(deadlineTimer);
        resolve(grant);
      };

      const req = http.request(
        {
          hostname: '127.0.0.1',
          port: this.getPort(),
          path: FILE_GRANT_ENDPOINT,
          method: 'POST',
          headers: {
            Accept: 'application/json',
            'Content-Type': 'application/json',
            'Content-Length': requestBody.byteLength,
            [BACKEND_SESSION_HEADER]: this.backendSessionSecret,
            [FILE_GRANT_ISSUER_HEADER]: this.fileGrantSecret,
          },
          timeout: FILE_GRANT_REQUEST_TIMEOUT_MS,
        },
        (res) => {
          const advertisedLength = Number(res.headers['content-length']);
          if (
            Number.isFinite(advertisedLength) &&
            advertisedLength > MAX_FILE_GRANT_RESPONSE_BYTES
          ) {
            res.destroy();
            fail('The backend returned an oversized native file authorization response');
            return;
          }

          let responseBytes = 0;
          const chunks: Buffer[] = [];
          res.on('data', (chunk: Buffer | string) => {
            if (settled) return;
            const bytes = Buffer.isBuffer(chunk) ? chunk : Buffer.from(chunk);
            responseBytes += bytes.byteLength;
            if (responseBytes > MAX_FILE_GRANT_RESPONSE_BYTES) {
              res.destroy();
              fail('The backend returned an oversized native file authorization response');
              return;
            }
            chunks.push(bytes);
          });
          res.on('error', () => {
            fail(
              'Native file authorization was interrupted. Restart Stingray Explorer and select the file again.'
            );
          });
          res.on('end', () => {
            if (settled) return;
            const statusCode = res.statusCode ?? 0;
            if (statusCode !== 200) {
              res.resume();
              if (statusCode === 401 || statusCode === 403) {
                fail(
                  'The backend refused native file authorization. Restart Stingray Explorer and select the file again.'
                );
              } else if (statusCode === 400 || statusCode === 422) {
                fail(
                  'The backend could not authorize that selection. Choose an existing input file or a writable destination.'
                );
              } else if (statusCode === 503) {
                fail(
                  'The backend is not ready to authorize native files. Wait for startup to finish and try again.'
                );
              } else {
                fail(
                  'The backend could not authorize the native file selection. Restart Stingray Explorer and try again.'
                );
              }
              return;
            }

            try {
              const grant = parseFileGrantResponse(Buffer.concat(chunks).toString('utf8'));
              succeed(grant);
            } catch {
              fail(
                'The Electron-managed backend returned an invalid native file authorization response. Restart Stingray Explorer and select the file again.'
              );
            }
          });
        }
      );

      req.on('timeout', () => {
        req.destroy();
        fail(
          'Native file authorization timed out. Check that the backend is running, then select the file again.'
        );
      });
      req.on('error', () => {
        fail(
          'Native file authorization could not reach the Electron-managed backend. Restart Stingray Explorer and try again.'
        );
      });
      // Install the deadline before end() can start asynchronous callbacks.
      const deadlineTimer = setTimeout(() => {
        req.destroy();
        fail(
          'Native file authorization timed out. Check that the backend is running, then select the file again.'
        );
      }, FILE_GRANT_REQUEST_TIMEOUT_MS);
      req.end(requestBody);
    });
  }

  /**
   * Restart the Python backend
   */
  async restart(): Promise<void> {
    const stopping = this.stop();
    const revision = this.stopRevision;
    await stopping;
    if (revision !== this.stopRevision) throw new PythonStartupCancelledError();
    await this.start();
  }
}
