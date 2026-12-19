import { describe, expect, it } from 'vitest';

import { parseDownloadEvent, type DownloadToDiskCompleteEvent } from './archiveApi';

// Actual authenticated HEASARC SSE receipt for NICER observation 2300020114,
// independently verified against the original archived FITS product.
const measuredReceipt: DownloadToDiskCompleteEvent = {
  type: 'complete',
  file_name: 'ni2300020114_0mpu7_cl.evt.gz',
  size_bytes: 2032317,
  sha256: 'e66f8a675eccb2316c76cfa3cb8220a6d1aab23a4a959310db8271ae72ba3961',
  warnings: [],
};

describe('archive download receipt parsing', () => {
  it('retains the measured receipt and discards unexpected sensitive metadata', () => {
    const alteredReceipt = {
      ...measuredReceipt,
      file_path: `/FTP/nicer/data/obs/2019_12/2300020114/xti/event_cl/${measuredReceipt.file_name}`,
      destination_grant: 'public-qualification-marker',
    };
    expect(parseDownloadEvent(alteredReceipt)).toEqual(measuredReceipt);
  });

  it('rejects a receipt that uses the measured archive path as its filename', () => {
    expect(() => parseDownloadEvent({
      ...measuredReceipt,
      file_name: `/FTP/nicer/data/obs/2019_12/2300020114/xti/event_cl/${measuredReceipt.file_name}`,
    })).toThrow('Malformed download progress response');
  });
});
