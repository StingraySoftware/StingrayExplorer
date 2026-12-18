import type { BackendStatusTransition } from './backendStatus';

export interface ManagedBackend {
  start: () => Promise<void>;
  stop: () => Promise<void>;
  getPort: () => number;
  getIsRunning: () => boolean;
}

interface BackendLifecycleDependencies<T extends ManagedBackend> {
  create: () => T;
  publish: (transition: BackendStatusTransition) => void;
  onError: (error: unknown) => void;
}

/** Owns actual launches; an explicit restart supersedes an unfinished start. */
export class BackendLifecycle<T extends ManagedBackend> {
  private current: T | null = null;
  private revision = 0;
  private starting: Promise<void> | null = null;
  private restarting: Promise<void> | null = null;
  private stopping: Promise<void> | null = null;
  private readonly retiring = new Set<T>();

  constructor(private readonly dependencies: BackendLifecycleDependencies<T>) {}

  getManager(): T | null { return this.current; }
  isCurrent(manager: T): boolean { return this.current === manager; }

  start(): Promise<void> {
    if (this.stopping) return this.stopping.then(() => this.start());
    if (this.restarting) return this.restarting;
    if (this.starting) return this.starting;
    if (this.current?.getIsRunning()) return Promise.resolve();
    if (this.retiring.size) return this.stop().then(() => this.start());
    if (this.current) return this.restart();
    return this.launch(false);
  }

  private launch(alreadyStarting: boolean): Promise<void> {
    const revision = ++this.revision;
    const manager = this.dependencies.create();
    this.current = manager;
    if (!alreadyStarting) this.dependencies.publish({ phase: 'starting', newGeneration: true });
    const completion = Promise.resolve().then(async () => {
      try {
        if (this.current !== manager || this.revision !== revision) return;
        await manager.start();
        if (this.current !== manager || this.revision !== revision) return;
        this.dependencies.publish({ phase: 'ready', port: manager.getPort() });
      } catch (error) {
        if (this.current !== manager || this.revision !== revision) return;
        this.dependencies.publish({ phase: 'error', error: error instanceof Error ? error.message : String(error) });
        this.dependencies.onError(error);
      }
    }).finally(() => {
      if (this.starting === completion) this.starting = null;
    });
    this.starting = completion;
    return completion;
  }

  restart(): Promise<void> {
    if (this.restarting) return this.restarting;
    const revision = ++this.revision;
    const previous = this.current;
    if (previous) this.retiring.add(previous);
    this.current = null;
    this.starting = null;
    this.dependencies.publish({ phase: 'starting', newGeneration: true });
    const completion = Promise.resolve().then(async () => {
      try {
        await Promise.all([...this.retiring].map((manager) => this.stopManager(manager)));
        if (this.revision !== revision) return;
        await this.launch(true);
      } catch (error) {
        if (this.revision !== revision) return;
        this.dependencies.publish({ phase: 'error', error: error instanceof Error ? error.message : String(error) });
        this.dependencies.onError(error);
      }
    }).finally(() => {
      if (this.restarting === completion) this.restarting = null;
    });
    this.restarting = completion;
    return completion;
  }

  stop(): Promise<void> {
    if (this.stopping) return this.stopping;
    ++this.revision;
    const manager = this.current;
    if (manager) this.retiring.add(manager);
    this.current = null;
    this.starting = null;
    const restarting = this.restarting;
    // Withdraw readiness before signalling Python. Otherwise the renderer
    // polls a closed port and keeps its event streams open during shutdown.
    this.dependencies.publish({ phase: 'stopping' });
    const completion = Promise.all([
      ...[...this.retiring].map((backend) => this.stopManager(backend)), restarting,
    ]).then(() => {
      this.dependencies.publish({ phase: 'stopped' });
    }).catch((error) => {
      this.dependencies.publish({ phase: 'error', error: error instanceof Error ? error.message : String(error) });
      throw error;
    }).finally(() => {
      if (this.stopping === completion) this.stopping = null;
    });
    this.stopping = completion;
    return completion;
  }

  private async stopManager(manager: T): Promise<void> {
    // Retain failed shutdowns so a later quit/retry cannot forget a live tree.
    await manager.stop();
    this.retiring.delete(manager);
  }
}
