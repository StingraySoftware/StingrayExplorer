import { expect, it } from 'vitest';
import { detectFormatFromExtension, validateRemoteSourceUrl } from './index';

const OBSERVATION = 'ni2300020114_0mpu7_cl.evt';
const ARCHIVE = 'heasarc.gsfc.nasa.gov/FTP/nicer/data/obs/2019_12/2300020114/xti/event_cl';

// The actual granted selection, authority races, catalogue and export
// workflows now run against the mission backend in e2e/ingestion.mission.test.tsx.
it('does not recognize pickle as an allowed event input format', () => {
  expect(detectFormatFromExtension(OBSERVATION + '.pkl')).toBe('ogip');
  expect(detectFormatFromExtension(OBSERVATION + '.ecsv')).toBe('ascii.ecsv');
});

it('retains the OGIP reader for the genuine observation in each supported compressed encoding', () => {
  for (const suffix of ['', '.gz', '.bz2', '.xz', '.zip', '.Z', '.z']) {
    expect(detectFormatFromExtension(OBSERVATION + suffix)).toBe('ogip');
  }
});

it('rejects non-HTTPS mission archive source URLs before submission', () => {
  const file = `${ARCHIVE}/${OBSERVATION}.gz`;
  expect(validateRemoteSourceUrl(`https://${file}`)).toBeNull();
  expect(validateRemoteSourceUrl(`http://${file}`)).toBe('Only HTTPS URLs are supported for remote event files.');
  expect(validateRemoteSourceUrl(`ftp://${file}`)).toBe('Only HTTPS URLs are supported for remote event files.');
});
