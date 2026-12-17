import { beforeEach, describe, expect, it } from 'vitest';
import type { Job, JobStatus, JobUpdateEvent } from '@/types/job';
import { useJobStore } from './jobStore';

type TerminalStatus = Extract<JobStatus, 'completed' | 'failed' | 'cancelled'>;
const terminalStatuses: TerminalStatus[] = ['completed', 'failed', 'cancelled'];
const timestamp = '2026-11-15T18:00:00.000Z';

function job(status: JobStatus, id = 'assessment-job', label = 'original'): Job {
  const terminal = terminalStatuses.includes(status as TerminalStatus);
  return {
    id, type: 'analysis', status, progress: terminal ? 1 : status === 'running' ? 0.4 : 0,
    progress_message: `${label} ${status} message`, total_items: 64, completed_items: terminal ? 64 : 2,
    created_at: timestamp, started_at: status === 'pending' ? null : timestamp,
    completed_at: terminal ? '2026-11-15T18:00:10.000Z' : null,
    result: status === 'completed' ? { name: `${label}-product`, kind: 'psd_assessment', result_id: `${label}-result-id`, warnings: ['Preserved scientific warning.'] } : null,
    error: status === 'failed' ? `${label} scientific failure` : null,
    display_name: `${label} PSD assessment`, partial_count: terminal ? 4 : 1,
  };
}

type ActiveIngress = 'upsertJob' | 'updateJob' | 'job_created' | 'job_started' | 'job_progress' | 'job_partial' | 'initial_state' | 'setJobs';
const activeIngresses: ActiveIngress[] = ['upsertJob', 'updateJob', 'job_created', 'job_started', 'job_progress', 'job_partial', 'initial_state', 'setJobs'];
type TerminalIngress = 'upsertJob' | 'updateJob' | 'terminal_event' | 'initial_state' | 'setJobs';
const terminalIngresses: TerminalIngress[] = ['upsertJob', 'updateJob', 'terminal_event', 'initial_state', 'setJobs'];

function deliver(path: ActiveIngress | TerminalIngress, value: Job) {
  const store = useJobStore.getState();
  if (path === 'upsertJob') store.upsertJob(value);
  else if (path === 'updateJob') store.updateJob(value.id, value);
  else if (path === 'setJobs') store.setJobs([value]);
  else if (path === 'initial_state') store.handleEvent({ type: 'initial_state', timestamp, jobs: [value] });
  else {
    const type = path === 'terminal_event' ? {
      completed: 'job_completed', failed: 'job_failed', cancelled: 'job_cancelled',
    }[value.status as TerminalStatus] as JobUpdateEvent['type'] : path;
    store.handleEvent({ type, timestamp, job: value });
  }
}

beforeEach(() => {
  useJobStore.setState({ jobs: {}, isConnected: false, connectionError: null, reconnectAttempts: 0 });
});

describe('terminal job records cannot regress when delayed transport updates arrive', () => {
  for (const terminalStatus of terminalStatuses) {
    for (const path of activeIngresses) {
      it(`${terminalStatus} job cannot be revived by ${path}`, () => {
        const first = job(terminalStatus);
        const expected = structuredClone(first);
        useJobStore.getState().upsertJob(first);
        const lateStatuses: Array<'pending' | 'running'> = path === 'job_created' ? ['pending']
          : path === 'job_started' || path === 'job_progress' || path === 'job_partial' ? ['running'] : ['pending', 'running'];
        for (const lateStatus of lateStatuses) {
          deliver(path, job(lateStatus, first.id, 'delayed'));
          expect(useJobStore.getState().getJob(first.id)).toEqual(expected);
          expect(useJobStore.getState().getActiveJobCount()).toBe(0);
          expect(useJobStore.getState().getActiveJobs()).toEqual([]);
          expect(useJobStore.getState().getCompletedJobs()).toEqual([expected]);
        }
      });
    }

    for (const path of terminalIngresses) {
      it(`keeps the first ${terminalStatus} record's fields when later terminal records arrive through ${path}`, () => {
        const first = job(terminalStatus);
        const expected = structuredClone(first);
        useJobStore.getState().upsertJob(first);
        for (const laterStatus of terminalStatuses) {
          deliver(path, job(laterStatus, first.id, 'later-conflicting'));
          expect(useJobStore.getState().getJob(first.id)).toEqual(expected);
          expect(useJobStore.getState().getActiveJobCount()).toBe(0);
        }
      });
    }
  }
});

describe('terminal absorption retains explicit snapshot and removal semantics', () => {
  it.each(['initial_state', 'setJobs'] as const)('%s replaces the ID set while protecting a retained terminal record', (path) => {
    const first = job('completed');
    const omitted = job('running', 'omitted-job');
    const fresh = job('pending', 'new-job');
    useJobStore.getState().setJobs([first, omitted]);
    const incoming = [job('running', first.id, 'late'), fresh];
    if (path === 'initial_state') useJobStore.getState().handleEvent({ type: path, timestamp, jobs: incoming });
    else useJobStore.getState().setJobs(incoming);
    expect(useJobStore.getState().jobs).toEqual({ [first.id]: first, [fresh.id]: fresh });
    expect(useJobStore.getState().getJob(omitted.id)).toBeUndefined();
    expect(useJobStore.getState().getActiveJobs()).toEqual([fresh]);
    // A later complete snapshot can intentionally remove that terminal ID.
    if (path === 'initial_state') useJobStore.getState().handleEvent({ type: path, timestamp, jobs: [fresh] });
    else useJobStore.getState().setJobs([fresh]);
    expect(useJobStore.getState().getJob(first.id)).toBeUndefined();
    const admittedAgain = job('pending', first.id, 'after-omission');
    useJobStore.getState().upsertJob(admittedAgain);
    expect(useJobStore.getState().getJob(first.id)).toEqual(admittedAgain);
  });

  it.each(['initial_state', 'setJobs'] as const)('%s with no jobs clears the store and permits a fresh record without a tombstone', (path) => {
    useJobStore.getState().setJobs([job('completed'), job('running', 'active-job')]);
    if (path === 'initial_state') useJobStore.getState().handleEvent({ type: path, timestamp, jobs: [] });
    else useJobStore.getState().setJobs([]);
    expect(useJobStore.getState().jobs).toEqual({});
    expect(useJobStore.getState().getActiveJobCount()).toBe(0);
    const fresh = job('running', 'assessment-job', 'new-backend');
    useJobStore.getState().handleEvent({ type: 'job_started', timestamp, job: fresh });
    expect(useJobStore.getState().getJob(fresh.id)).toEqual(fresh);
    expect(useJobStore.getState().getActiveJobCount()).toBe(1);
  });

  it.each(['removeJob', 'clearCompletedJobs'] as const)('%s deliberately removes completed records without poisoning future admissions', (action) => {
    const first = job('cancelled');
    const active = job('running', 'other-job');
    useJobStore.getState().setJobs([first, active]);
    if (action === 'removeJob') useJobStore.getState().removeJob(first.id);
    else useJobStore.getState().clearCompletedJobs();
    expect(useJobStore.getState().jobs).toEqual({ [active.id]: active });
    const fresh = job('pending', first.id, 'after-explicit-removal');
    useJobStore.getState().upsertJob(fresh);
    expect(useJobStore.getState().getJob(first.id)).toEqual(fresh);
    expect(useJobStore.getState().getActiveJobCount()).toBe(2);
  });
});

it('continues accepting ordinary pending-to-running progress and a terminal completion', () => {
  const pending = job('pending');
  const running = job('running');
  const completed = job('completed');
  useJobStore.getState().handleEvent({ type: 'job_created', timestamp, job: pending });
  expect(useJobStore.getState().getActiveJobCount()).toBe(1);
  useJobStore.getState().handleEvent({ type: 'job_started', timestamp, job: running });
  useJobStore.getState().updateJob(running.id, { progress: 0.7, progress_message: 'Finishing real simulations' });
  expect(useJobStore.getState().getJob(running.id)).toMatchObject({ status: 'running', progress: 0.7, progress_message: 'Finishing real simulations' });
  useJobStore.getState().handleEvent({ type: 'job_completed', timestamp, job: completed });
  expect(useJobStore.getState().getJob(completed.id)).toEqual(completed);
  expect(useJobStore.getState().getActiveJobCount()).toBe(0);
});

it('never publishes a revived terminal job to either of two independent subscribers', () => {
  const observedA: Job[] = [];
  const observedB: Job[] = [];
  useJobStore.getState().upsertJob(job('running'));
  const first = job('completed');
  const subscribe = (target: Job[]) => useJobStore.subscribe((state) => {
    const value = state.getJob(first.id);
    if (value) target.push(structuredClone(value));
  });
  const stopA = subscribe(observedA);
  const stopB = subscribe(observedB);
  try {
    useJobStore.getState().handleEvent({ type: 'job_completed', timestamp, job: first });
    deliver('job_progress', job('running', first.id, 'late-progress'));
    deliver('initial_state', job('pending', first.id, 'late-snapshot'));
    deliver('setJobs', job('running', first.id, 'late-refresh'));
    expect(observedA.length).toBeGreaterThan(0);
    expect(observedB.length).toBeGreaterThan(0);
    expect(observedA).toEqual(observedB);
    expect(observedA.every((value) => JSON.stringify(value) === JSON.stringify(first))).toBe(true);
  } finally { stopA(); stopB(); }
});

it('does not manufacture an unknown partial job during updateJob', () => {
  useJobStore.getState().updateJob('missing-job', { status: 'completed', progress: 1 });
  expect(useJobStore.getState().jobs).toEqual({});
});

it('does not republish connection state for every heartbeat', () => {
  const { setConnected, resetReconnectAttempts, incrementReconnectAttempts } = useJobStore.getState();
  incrementReconnectAttempts();
  setConnected(false, 'reconnecting');
  resetReconnectAttempts();
  setConnected(true);
  const connected = useJobStore.getState();
  expect(connected).toMatchObject({ isConnected: true, connectionError: null, reconnectAttempts: 0 });
  setConnected(true);
  resetReconnectAttempts();
  expect(useJobStore.getState()).toBe(connected);
});

it('applies partials and removes only confirmed terminal jobs even after newer completions', () => {
  const { setJobs, handleEvent, clearCompletedJobs, getJob } = useJobStore.getState();
  const older = job('failed', 'old');
  const newer = job('completed', 'new');
  const active = job('running', 'active');
  setJobs([older, active]);
  handleEvent({ type: 'job_partial', job: { ...active, partial_count: 7 }, timestamp });
  expect(getJob(active.id)?.partial_count).toBe(7);
  handleEvent({ type: 'job_completed', job: newer, timestamp });
  handleEvent({ type: 'jobs_removed', job_ids: [older.id], timestamp });
  const retained = useJobStore.getState();
  clearCompletedJobs([older.id, active.id]);
  expect(useJobStore.getState()).toBe(retained);
  expect(getJob(older.id)).toBeUndefined();
  expect(getJob(active.id)?.status).toBe('running');
  expect(getJob(newer.id)).toEqual(newer);
});
