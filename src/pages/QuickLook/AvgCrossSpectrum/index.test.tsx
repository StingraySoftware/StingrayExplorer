import { it } from 'vitest';
import { checkCrossSpectrumForm } from '@/test/checkCrossSpectrumForm';
import Page from './index';

it('restores paired inputs and rejects an invalid Segment size (s) before submission', () => {
  checkCrossSpectrumForm(Page, 'AvgCrossSpectrum', 'Segment size (s)', '32');
});
