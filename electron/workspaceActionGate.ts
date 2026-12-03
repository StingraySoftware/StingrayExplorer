import { randomUUID } from 'node:crypto';
import type { WorkspaceAction, WorkspaceActionRequest, WorkspaceActionResponse, WorkspaceState } from '../src/types/workspaceCommands';

interface WorkspaceActionDependencies {
  sendRequest: (request: WorkspaceActionRequest) => void;
  confirmUnavailable: (action: WorkspaceAction, state: Readonly<WorkspaceState>) => Promise<boolean>;
  setExecutionBlocked?: (blocked: boolean) => void;
}

export function validatedWorkspaceState(value: WorkspaceState): WorkspaceState {
  if (!value || !Number.isSafeInteger(value.revision) || value.revision < 0 ||
    typeof value.dirty !== 'boolean' || typeof value.busy !== 'boolean') {
    throw new Error('Invalid workspace state');
  }
  return { revision: value.revision, dirty: value.dirty, busy: value.busy };
}

/** Serializes approval and execution, including duplicate native quit events. */
export class WorkspaceActionGate {
  private state: WorkspaceState = { revision: 0, dirty: false, busy: false };
  private rendererReady = false;
  private waiting: { id: string; resolve: (response: WorkspaceActionResponse | null) => void } | null = null;
  private operation: { action: WorkspaceAction; completion: Promise<boolean> } | null = null;

  constructor(private readonly dependencies: WorkspaceActionDependencies) {}

  getState(): WorkspaceState { return { ...this.state }; }

  updateState(value: WorkspaceState): void {
    this.state = validatedWorkspaceState(value);
  }

  setRendererReady(ready: boolean): void {
    this.rendererReady = ready;
    if (!ready && this.waiting) {
      this.waiting.resolve(null);
      this.waiting = null;
    }
  }

  respond(response: WorkspaceActionResponse): Promise<boolean> {
    if (!response || typeof response.id !== 'string' || typeof response.allow !== 'boolean' ||
      !Number.isSafeInteger(response.revision) || response.revision < 0 ||
      (response.discard !== undefined && typeof response.discard !== 'boolean')) {
      throw new Error('Invalid workspace action response');
    }
    if (this.waiting?.id !== response.id) return Promise.resolve(false);
    this.waiting.resolve({ ...response });
    this.waiting = null;
    return this.operation?.completion ?? Promise.resolve(false);
  }

  run(action: WorkspaceAction, perform: () => Promise<void> | void): Promise<boolean> {
    if (this.operation) {
      return this.operation.action === action ? this.operation.completion : Promise.resolve(false);
    }
    const completion = Promise.resolve().then(async () => {
      let allowed: boolean;
      if (this.rendererReady) {
        // Always refresh through the renderer, even when the cached state is
        // clean: the scientific backend may have changed since the last sync.
        const response = await new Promise<WorkspaceActionResponse | null>((resolve) => {
          const id = randomUUID();
          this.waiting = { id, resolve };
          try {
            this.dependencies.sendRequest({ id, action, revision: this.state.revision });
          } catch {
            this.waiting = null;
            resolve(null);
          }
        });
        allowed = response !== null && response.allow && response.revision === this.state.revision &&
          !this.state.busy && (response.discard === true || !this.state.dirty);
      } else {
        // A publication must finish even when a user explicitly discards other
        // analysis work. Stopping it could race final project-file publication.
        const snapshot = this.getState();
        if (snapshot.busy) {
          await this.dependencies.confirmUnavailable(action, snapshot);
          allowed = false;
        } else if (!snapshot.dirty) {
          allowed = true;
        } else {
          const confirmed = await this.dependencies.confirmUnavailable(action, snapshot);
          // A native prompt can outlive a project publication or a recovered
          // renderer. Its original discard decision cannot authorize new work.
          allowed = confirmed && this.state.revision === snapshot.revision &&
            !this.state.busy && !this.rendererReady;
        }
      }
      if (!allowed) return false;
      try {
        this.dependencies.setExecutionBlocked?.(true);
        await perform();
        return true;
      } finally {
        this.dependencies.setExecutionBlocked?.(false);
      }
    }).finally(() => {
      if (this.operation?.completion === completion) this.operation = null;
    });
    this.operation = { action, completion };
    return completion;
  }
}
