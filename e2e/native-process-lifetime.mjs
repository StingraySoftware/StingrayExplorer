/** Track only the actual processes launched by an isolated native test. */
import { execFileSync } from 'node:child_process';

export function captureProcessTree(python, pid, prior = []) {
  const knownRoot = prior.find(item => item.pid === pid);
  const result = JSON.parse(execFileSync(python, ['-B', '-c', `
import json, psutil, sys
try:
    root = psutil.Process(int(sys.argv[1]))
    if sys.argv[2] and root.create_time() != float(sys.argv[2]):
        print('[]')
    else:
        print(json.dumps([{'pid': p.pid, 'created': p.create_time()}
                         for p in [root, *root.children(recursive=True)]]))
except psutil.NoSuchProcess:
    print('[]')
`, String(pid), knownRoot ? String(knownRoot.created) : ''], { encoding: 'utf8' }));
  return [...new Map([...prior, ...result].map(item => [`${item.pid}:${item.created}`, item])).values()];
}

export function remainingProcessTree(python, captured, terminate = false) {
  if (!captured.length) return [];
  return JSON.parse(execFileSync(python, ['-B', '-c', `
import json, psutil, sys
identities = json.load(sys.stdin)
def live_processes():
    live = []
    for item in identities:
        try:
            process = psutil.Process(item['pid'])
            if process.create_time() == item['created'] and process.status() != psutil.STATUS_ZOMBIE:
                live.append(process)
        except psutil.NoSuchProcess:
            pass
    return live
live = live_processes()
if sys.argv[1] == 'terminate':
    for process in reversed(live):
        try:
            process.terminate()
        except psutil.NoSuchProcess:
            pass
    psutil.wait_procs(live, timeout=4)
    for process in reversed(live_processes()):
        try:
            process.kill()
        except psutil.NoSuchProcess:
            pass
    psutil.wait_procs(live_processes(), timeout=4)
print(json.dumps([process.pid for process in live_processes()]))
`, terminate ? 'terminate' : 'verify'], { input: JSON.stringify(captured), encoding: 'utf8' }));
}
