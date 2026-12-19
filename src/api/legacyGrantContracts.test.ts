import { describe, expectTypeOf, it } from 'vitest';
import type { BatchFileSizeInfo, BatchLoadFailedItem, BatchLoadSuccessItem, BatchStreamEventFileComplete, FileMetadata } from './dataApi';
import { jobApi } from './jobApi';
import type { Job, SubmitLoadJobParams } from '@/types/job';

describe('legacy native-file grant response and input types', () => {
  it('models metadata, batch results, and batch SSE as redacted response DTOs', () => {
    expectTypeOf<FileMetadata>().not.toHaveProperty('file_path');
    expectTypeOf<BatchFileSizeInfo>().not.toHaveProperty('file_path');
    expectTypeOf<BatchLoadSuccessItem>().not.toHaveProperty('file_path');
    expectTypeOf<BatchLoadFailedItem>().not.toHaveProperty('file_path');
    expectTypeOf<BatchStreamEventFileComplete>().not.toHaveProperty('file_path');
  });

  it('models public jobs without request parameters or native authority', () => {
    expectTypeOf<Job>().not.toHaveProperty('params');
    const assertInvalidContracts = (source: SubmitLoadJobParams, job: Job): void => {
      // @ts-expect-error Local jobs require a source grant.
      void jobApi.submitLoadJob({ file_path: source.file_path, name: source.name });
      // @ts-expect-error RMF paths and grants must be supplied together.
      void jobApi.submitLoadJob({
        file_path: source.file_path,
        file_grant: source.file_grant,
        name: source.name,
        rmf_file: source.file_path,
      });
      void jobApi.submitLoadJob({
        file_path: source.file_path,
        file_grant: source.file_grant,
        name: source.name,
        // @ts-expect-error Pickle is not an accepted event input format.
        fmt: 'pickle',
      });
      // @ts-expect-error Public job DTOs never expose submission parameters.
      const leakedJob: Job = { ...job, params: { file_grant: source.file_grant } };
      void leakedJob;
    };
    void assertInvalidContracts;
  });
});
