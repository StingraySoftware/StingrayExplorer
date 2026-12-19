import { spawn } from 'node:child_process';
import { once } from 'node:events';
import { createInterface, type Interface } from 'node:readline';
import { apiClient } from '@/api/client';
import type { SavedAnalysis } from '@/api/projectResults';
import type { WorkspaceSession } from '@/api/workspaceSession';
import type { GrantedFileSelection } from '@/components/utilities/GrantedFileField';

interface ProjectReference {
  source: GrantedFileSelection;
  record: SavedAnalysis;
  workspace: WorkspaceSession;
  digest: string;
  datasetId: string;
}
interface Inspection {
  openCount: number;
  identities: Record<string, { id: string; source: string; power: number[]; freq: number[] }>;
}

export function projectCommandsBackend() {
  let control: { output: Interface; send: (action: object) => void; close: () => Promise<void> } | undefined;
  let previous: number;

  async function command<T>(action: string, fields: Record<string, unknown> = {}) {
    if (!control) throw new Error('Project service unavailable');
    const reply = once(control.output, 'line');
    control.send({ action, ...fields });
    const [line] = await reply;
    return JSON.parse(String(line)) as T;
  }

  return {
    async start() {
      previous = await apiClient.getPort();
      const backend = spawn('python', ['-B', '-m', 'tests.serve_project_commands'], {
        cwd: 'python-backend', stdio: ['pipe', 'pipe', 'inherit'],
      });
      const closed = once(backend, 'close');
      const close = async () => {
        backend.stdin.end();
        const [code] = await closed;
        if (code !== 0) throw new Error(`Project service exited with ${code}`);
      };
      const output = createInterface({ input: backend.stdout });
      control = { output, send: action => { backend.stdin.write(JSON.stringify(action) + '\n'); }, close };
      const [line] = await Promise.race([once(output, 'line'), closed.then(() => { throw new Error('Project service failed startup'); })]);
      const port = Number(line);
      if (!Number.isInteger(port) || port <= 0 || port > 65535) throw new Error('Invalid project service port');
      await apiClient.setPort(port);
    },
    async stop() {
      try { await control?.close(); } finally { control = undefined; await apiClient.setPort(previous); }
    },
    reset: () => command('reset'),
    source: (key: 'a' | 'b') => command<ProjectReference>('source', { key }),
    inspect: () => command<Inspection>('inspect'),
    holdOpen: () => command('hold-open'),
    waitOpen: () => command('wait-open'),
    releaseOpen: () => command('release-open'),
  };
}
