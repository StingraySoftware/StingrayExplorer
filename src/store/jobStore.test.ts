import { beforeEach, describe, expect, it } from 'vitest';
import type { Job, JobStatus, JobUpdateEvent } from '@/types/job';
import lifecycle from '@/test/rxteJobLifecycle.json';
import { useJobStore } from './jobStore';

type TerminalStatus = Extract<JobStatus, 'completed' | 'failed' | 'cancelled'>;
const terminalStatuses: TerminalStatus[] = ['completed', 'failed', 'cancelled'];
type CapturedRun = keyof typeof lifecycle.jobs;
const timestamp = lifecycle.jobs.completed[0].timestamp;

function captured(run: CapturedRun, event: string): Job {
  const record = lifecycle.jobs[run].find(update => (
    update.type === event && (event !== 'job_progress' || update.job.status === 'running')
  ));
  if (!record) throw new Error(`Missing actual ${run} ${event} event`);
  return structuredClone(record.job) as Job;
}

function terminal(run: CapturedRun): Job {
  const history = lifecycle.jobs[run];
  return structuredClone(history[history.length - 1].job) as Job;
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
        const first = terminal(terminalStatus);
        const expected = structuredClone(first);
        useJobStore.getState().upsertJob(first);
        const lateStatuses: Array<'pending' | 'running'> = path === 'job_created' ? ['pending']
          : path === 'job_started' || path === 'job_progress' || path === 'job_partial' ? ['running'] : ['pending', 'running'];
        for (const lateStatus of lateStatuses) {
          const event = lateStatus === 'pending' ? 'job_created'
            : path === 'job_started' ? 'job_started' : path === 'job_partial' ? 'job_partial' : 'job_progress';
          deliver(path, captured(terminalStatus, event));
          expect(useJobStore.getState().getJob(first.id)).toEqual(expected);
          expect(useJobStore.getState().getActiveJobCount()).toBe(0);
          expect(useJobStore.getState().getActiveJobs()).toEqual([]);
          expect(useJobStore.getState().getCompletedJobs()).toEqual([expected]);
        }
      });
    }

    for (const path of terminalIngresses) {
      it(`keeps the first ${terminalStatus} record's fields when later terminal records arrive through ${path}`, () => {
        const first = terminal(terminalStatus);
        const expected = structuredClone(first);
        useJobStore.getState().upsertJob(first);
        for (const laterStatus of terminalStatuses) {
          // Deliberately misattribute a different actual terminal record to
          // the first job. A valid backend would never emit this conflict.
          const wrongIdentity = { ...terminal(`${laterStatus}_alt`), id: first.id };
          deliver(path, wrongIdentity);
          expect(useJobStore.getState().getJob(first.id)).toEqual(expected);
          expect(useJobStore.getState().getActiveJobCount()).toBe(0);
        }
      });
    }
  }
});

describe('terminal absorption retains explicit snapshot and removal semantics', () => {
  it.each(['initial_state', 'setJobs'] as const)('%s replaces the ID set while protecting a retained terminal record', (path) => {
    const first = terminal('completed');
    const omitted = captured('failed', 'job_started');
    const fresh = captured('cancelled', 'job_created');
    useJobStore.getState().setJobs([first, omitted]);
    const incoming = [captured('completed', 'job_progress'), fresh];
    if (path === 'initial_state') useJobStore.getState().handleEvent({ type: path, timestamp, jobs: incoming });
    else useJobStore.getState().setJobs(incoming);
    expect(useJobStore.getState().jobs).toEqual({ [first.id]: first, [fresh.id]: fresh });
    expect(useJobStore.getState().getJob(omitted.id)).toBeUndefined();
    expect(useJobStore.getState().getActiveJobs()).toEqual([fresh]);
    // A later complete snapshot can intentionally remove that terminal ID.
    if (path === 'initial_state') useJobStore.getState().handleEvent({ type: path, timestamp, jobs: [fresh] });
    else useJobStore.getState().setJobs([fresh]);
    expect(useJobStore.getState().getJob(first.id)).toBeUndefined();
    const admittedAgain = captured('completed', 'job_created');
    useJobStore.getState().upsertJob(admittedAgain);
    expect(useJobStore.getState().getJob(first.id)).toEqual(admittedAgain);
  });

  it.each(['initial_state', 'setJobs'] as const)('%s with no jobs clears the store and permits a fresh record without a tombstone', (path) => {
    useJobStore.getState().setJobs([terminal('completed'), captured('failed', 'job_started')]);
    if (path === 'initial_state') useJobStore.getState().handleEvent({ type: path, timestamp, jobs: [] });
    else useJobStore.getState().setJobs([]);
    expect(useJobStore.getState().jobs).toEqual({});
    expect(useJobStore.getState().getActiveJobCount()).toBe(0);
    const fresh = captured('completed', 'job_started');
    useJobStore.getState().handleEvent({ type: 'job_started', timestamp, job: fresh });
    expect(useJobStore.getState().getJob(fresh.id)).toEqual(fresh);
    expect(useJobStore.getState().getActiveJobCount()).toBe(1);
  });

  it.each(['removeJob', 'clearCompletedJobs'] as const)('%s deliberately removes completed records without poisoning future admissions', (action) => {
    const first = terminal('cancelled');
    const active = captured('completed', 'job_started');
    useJobStore.getState().setJobs([first, active]);
    if (action === 'removeJob') useJobStore.getState().removeJob(first.id);
    else useJobStore.getState().clearCompletedJobs();
    expect(useJobStore.getState().jobs).toEqual({ [active.id]: active });
    const fresh = captured('cancelled', 'job_created');
    useJobStore.getState().upsertJob(fresh);
    expect(useJobStore.getState().getJob(first.id)).toEqual(fresh);
    expect(useJobStore.getState().getActiveJobCount()).toBe(2);
  });
});

it('continues accepting ordinary pending-to-running progress and a terminal completion', () => {
  const pending = captured('completed', 'job_created');
  const running = captured('completed', 'job_started');
  const progress = captured('completed', 'job_progress');
  const completed = terminal('completed');
  useJobStore.getState().handleEvent({ type: 'job_created', timestamp, job: pending });
  expect(useJobStore.getState().getActiveJobCount()).toBe(1);
  useJobStore.getState().handleEvent({ type: 'job_started', timestamp, job: running });
  useJobStore.getState().updateJob(running.id, { progress: progress.progress, progress_message: progress.progress_message });
  expect(useJobStore.getState().getJob(running.id)).toMatchObject({
    status: 'running', progress: progress.progress, progress_message: progress.progress_message,
  });
  useJobStore.getState().handleEvent({ type: 'job_completed', timestamp, job: completed });
  expect(useJobStore.getState().getJob(completed.id)).toEqual(completed);
  expect(useJobStore.getState().getActiveJobCount()).toBe(0);
});

it('never publishes a revived terminal job to either of two independent subscribers', () => {
  const observedA: Job[] = [];
  const observedB: Job[] = [];
  useJobStore.getState().upsertJob(captured('completed', 'job_started'));
  const first = terminal('completed');
  const subscribe = (target: Job[]) => useJobStore.subscribe((state) => {
    const value = state.getJob(first.id);
    if (value) target.push(structuredClone(value));
  });
  const stopA = subscribe(observedA);
  const stopB = subscribe(observedB);
  try {
    useJobStore.getState().handleEvent({ type: 'job_completed', timestamp, job: first });
    deliver('job_progress', captured('completed', 'job_progress'));
    deliver('initial_state', captured('completed', 'job_created'));
    deliver('setJobs', captured('completed', 'job_started'));
    expect(observedA.length).toBeGreaterThan(0);
    expect(observedB.length).toBeGreaterThan(0);
    expect(observedA).toEqual(observedB);
    expect(observedA.every((value) => JSON.stringify(value) === JSON.stringify(first))).toBe(true);
  } finally { stopA(); stopB(); }
});

it('does not manufacture an unknown partial job during updateJob', () => {
  const completed = terminal('completed');
  useJobStore.getState().updateJob(completed.id, completed);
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
  const older = terminal('failed');
  const newer = terminal('completed_alt');
  const active = captured('completed', 'job_started');
  setJobs([older, active]);
  const partial = captured('completed', 'job_partial');
  handleEvent({ type: 'job_partial', job: partial, timestamp });
  expect(getJob(active.id)?.partial_count).toBe(partial.partial_count);
  handleEvent({ type: 'job_completed', job: newer, timestamp });
  handleEvent({ type: 'jobs_removed', job_ids: [older.id], timestamp });
  const retained = useJobStore.getState();
  clearCompletedJobs([older.id, active.id]);
  expect(useJobStore.getState()).toBe(retained);
  expect(getJob(older.id)).toBeUndefined();
  expect(getJob(active.id)?.status).toBe('running');
  expect(getJob(newer.id)).toEqual(newer);
});
