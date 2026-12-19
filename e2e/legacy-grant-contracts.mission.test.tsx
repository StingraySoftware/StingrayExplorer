/** Renderer wrappers, actual approved mission files and production ingestion routes. */
import { afterAll, beforeAll, beforeEach, expect, it, vi } from 'vitest';
import { existsSync } from 'node:fs';
import { basename } from 'node:path';
import { dataApi } from '@/api/dataApi';
import { jobApi } from '@/api/jobApi';
import type { Job } from '@/types/job';
import type { ApiResponse } from '@/api/client';
import type { GrantedFileSelection } from '@/components/utilities/GrantedFileField';
import { ingestionBackend } from './ingestionBackend';

const backend = ingestionBackend();
const nustarArchive = 'nu30001023002A01_cl.evt.gz';
const nustarAvailable = existsSync(`python-backend/tests/fixtures/${nustarArchive}`) ||
  existsSync(`/Volumes/data/StingrayExplorer/mission-observations/nustar/30001023002/${nustarArchive}`);
const remote = `https://heasarc.gsfc.nasa.gov/FTP/nustar/data/obs/00/3/30001023002/event_cl/${nustarArchive}`;

function granted(selection: GrantedFileSelection) {
  return { file_path: selection.path, file_grant: selection.grant };
}
function calibrated(selection: GrantedFileSelection) {
  return { rmf_file: selection.path, rmf_grant: selection.grant };
}
function publicResponse<T>(response: ApiResponse<T>, ...selections: GrantedFileSelection[]): T {
  expect(response.success, response.error ?? response.message).toBe(true);
  expect(response.data).not.toBeNull();
  assertRedacted(response, selections);
  return response.data!;
}
function assertRedacted(value: unknown, selections: GrantedFileSelection[]) {
  const encoded = JSON.stringify(value);
  for (const field of ['file_path', 'file_grant', 'rmf_file', 'rmf_grant', 'shared_rmf_grant', 'params']) {
    expect(encoded.includes(`"${field}"`), `Public response contains ${field}`).toBe(false);
  }
  for (const selection of selections) {
    expect(encoded.includes(selection.path), 'Public response contains a full local path').toBe(false);
    expect(encoded.includes(selection.grant), 'Public response contains native file authority').toBe(false);
  }
}
async function completed(submission: ApiResponse<Job>, ...selections: GrantedFileSelection[]) {
  const submitted = publicResponse(submission, ...selections);
  return await vi.waitFor(async () => {
    const job = publicResponse(await jobApi.getJob(submitted.id), ...selections);
    expect(job.status, job.error ?? job.progress_message).toBe('completed');
    return job;
  }, { timeout: 20_000, interval: 100 });
}

beforeAll(async () => { await backend.start(); });
beforeEach(async () => { await backend.reset(); });
afterAll(async () => { await backend.stop(); });

it('pins each size and metadata input and returns redacted measurements in request order', async () => {
  const [rxte, nicer] = await backend.select('rxte', 'nicer');
  const sizes = await backend.sizes();
  const one = publicResponse(await dataApi.checkFileSize(granted(rxte)), rxte);
  expect(one.file_size_bytes).toBe(sizes.rxte);
  const metadata = publicResponse(await dataApi.getFileMetadata({ ...granted(nicer), fmt: 'ogip' }), nicer);
  expect(metadata.total_events).toBe(88403);
  expect(metadata.gti_count).toBe(85);
  const batch = publicResponse(await dataApi.checkBatchFileSize([granted(rxte), granted(nicer)]), rxte, nicer);
  expect(batch.files.map(file => [file.file_name, file.size_bytes])).toEqual([
    [basename(rxte.path), sizes.rxte], [basename(nicer.path), sizes.nicer],
  ]);
  const swapped = await dataApi.checkBatchFileSize([granted(rxte), { file_path: nicer.path, file_grant: rxte.grant }]);
  expect(swapped.success).toBe(false);
  expect(swapped.error).toBe('batch_size_check_failed');
  assertRedacted(swapped, [rxte, nicer]);
});

it('loads the authorized NICER row and half-open absolute-time selections exactly', async () => {
  const [nicer, rxte] = await backend.select('nicer', 'rxte');
  const row = publicResponse(await dataApi.loadEventListByEventCount({
    ...granted(nicer), name: 'row-selection', start_index: 41, count: 128, fmt: 'ogip',
  }), nicer);
  expect(row.n_events).toBe(128);
  expect(await backend.verifyMissionEvents('row-selection', 'nicer', { start_index: 41, count: 128 })).toBe(128);
  const window = { start_time: 187470884, end_time: 187470885 };
  const interval = publicResponse(await dataApi.loadEventListByTimeRange({
    ...granted(nicer), name: 'absolute-window', ...window, fmt: 'ogip', time_origin: 'absolute',
  }), nicer);
  expect(interval.n_events).toBeGreaterThan(0);
  expect(await backend.verifyMissionEvents('absolute-window', 'nicer', window)).toBe(interval.n_events);
  for (const response of [
    await dataApi.loadEventListByEventCount({ file_path: nicer.path, file_grant: rxte.grant, name: 'bad-row', count: 128 }),
    await dataApi.loadEventListByTimeRange({ file_path: nicer.path, file_grant: rxte.grant, name: 'bad-time', ...window }),
  ]) {
    expect(response.success).toBe(false);
    expect(response.error).toBe('data_input_rejected');
    assertRedacted(response, [nicer, rxte]);
  }
  expect(publicResponse(await dataApi.listEventLists()).map(events => events.name).sort()).toEqual(['absolute-window', 'row-selection']);
});

it('independently admits every measured batch file in direct and streaming ingestion', async () => {
  const [rxte, nicer] = await backend.select('rxte', 'nicer');
  const files = [
    { ...granted(rxte), name: 'rxte-direct' },
    { ...granted(nicer), name: 'nicer-direct' },
  ];
  const batch = publicResponse(await dataApi.loadBatchEventLists({ files, use_same_settings: true, shared_fmt: 'ogip' }), rxte, nicer);
  expect(batch.summary.success_count).toBe(2);
  expect(batch.summary.total_events_loaded).toBe(91921);
  expect(await backend.verifyMissionEvents('rxte-direct', 'rxte')).toBe(3518);
  expect(await backend.verifyMissionEvents('nicer-direct', 'nicer')).toBe(88403);
  const events = [];
  for await (const event of dataApi.loadBatchEventListsSSE({ files: [
    { ...granted(rxte), name: 'rxte-stream' }, { ...granted(nicer), name: 'nicer-stream' },
  ], use_same_settings: true })) {
    assertRedacted(event, [rxte, nicer]);
    events.push(event);
  }
  expect(events.filter(event => event.type === 'file_complete').map(event => [event.name, event.success]).sort()).toEqual([
    ['nicer-stream', true], ['rxte-stream', true],
  ]);
  expect(events.at(-1)).toMatchObject({ type: 'complete', success_count: 2, total_events: 91921 });
  expect(await backend.verifyMissionEvents('rxte-stream', 'rxte')).toBe(3518);
  expect(await backend.verifyMissionEvents('nicer-stream', 'nicer')).toBe(88403);
  const rejected = await dataApi.loadBatchEventLists({ files: [
    { ...granted(rxte), name: 'atomic-good' }, { file_path: nicer.path, file_grant: rxte.grant, name: 'atomic-bad' },
  ], use_same_settings: true });
  expect(rejected.success).toBe(false);
  assertRedacted(rejected, [rxte, nicer]);
  expect(publicResponse(await dataApi.listEventLists()).map(events => events.name).sort()).toEqual([
    'nicer-direct', 'nicer-stream', 'rxte-direct', 'rxte-stream',
  ]);
});

it('uses distinct actual event and response grants in synchronous NuSTAR calibration', async context => {
  if (!nustarAvailable) context.skip('Install the verified optional NuSTAR observation');
  const [observation, response, alternate] = await backend.select('nustar-det3', 'response-gz', 'nustar-det3-alt');
  const load = publicResponse(await dataApi.loadEventList({ ...granted(observation), ...calibrated(response), name: 'calibrated' }), observation, response);
  expect(load.n_events).toBe(7282);
  expect(await backend.verifyCalibratedResponse('calibrated')).toBe(7282);
  const batchFiles = [{ ...granted(observation), name: 'calibrated-first' }, { ...granted(alternate), name: 'calibrated-second' }];
  const batch = publicResponse(await dataApi.loadBatchEventLists({
    files: batchFiles, use_same_settings: true, shared_rmf_file: response.path, shared_rmf_grant: response.grant,
  }), observation, response, alternate);
  expect(batch.summary.success_count).toBe(2);
  expect(batch.summary.total_events_loaded).toBe(14564);
  expect(await backend.verifyCalibratedResponse('calibrated-first')).toBe(7282);
  expect(await backend.verifyCalibratedResponse('calibrated-second')).toBe(7282);
  const wrongResponse = await dataApi.loadEventList({ ...granted(observation), rmf_file: response.path, rmf_grant: observation.grant, name: 'bad-response' });
  expect(wrongResponse.success).toBe(false);
  expect(wrongResponse.error).toBe('data_input_rejected');
  assertRedacted(wrongResponse, [observation, response]);
});

it('retains the independent source and shared response authorities in actual NuSTAR worker jobs', async context => {
  if (!nustarAvailable) context.skip('Install the verified optional NuSTAR observation');
  const [observation, response, alternate] = await backend.select('nustar-det3', 'response-gz', 'nustar-det3-alt');
  const single = await completed(await jobApi.submitLoadJob({ ...granted(observation), ...calibrated(response), name: 'calibrated-job' }), observation, response);
  expect(single.result?.event_count).toBe(7282);
  expect(await backend.verifyCalibratedResponse('calibrated-job')).toBe(7282);
  const batch = await completed(await jobApi.submitBatchJob({
    files: [{ ...granted(observation), name: 'job-first' }, { ...granted(alternate), name: 'job-second' }],
    use_same_settings: true, shared_rmf_file: response.path, shared_rmf_grant: response.grant,
  }), observation, response, alternate);
  expect(batch.result).toMatchObject({ success_count: 2, failure_count: 0, total_files: 2 });
  expect(await backend.verifyCalibratedResponse('job-first')).toBe(7282);
  expect(await backend.verifyCalibratedResponse('job-second')).toBe(7282);
  const publicJobs = publicResponse(await jobApi.listJobs(), observation, response, alternate);
  expect(publicJobs.map(job => job.id).sort()).toEqual([single.id, batch.id].sort());
});

it('rejects a mismatched native response authority on the actual remote admission routes before downloading', async () => {
  const [rxte, response] = await backend.select('rxte', 'response-gz');
  const params = { url: remote, rmf_file: response.path, rmf_grant: rxte.grant };
  // The backend test guard admits only this physically wrong response grant on
  // the official observation URL. A missing/mutated field cannot turn this
  // focused admission regression into a second observation download.
  await backend.allowRejectedRemoteAdmission(response, rxte);
  const direct = await dataApi.loadEventListFromUrl({ ...params, name: 'direct-remote' });
  expect(direct.success).toBe(false);
  expect(direct.error).toBe('data_input_rejected');
  assertRedacted(direct, [rxte, response]);
  const job = await jobApi.submitUrlJob({ ...params, name: 'worker-remote' });
  expect(job.success).toBe(false);
  expect(job.error).toBe('job_submission_rejected');
  assertRedacted(job, [rxte, response]);
  expect(publicResponse(await jobApi.listJobs())).toHaveLength(0);
  expect(publicResponse(await dataApi.listEventLists())).toHaveLength(0);
});
