import { it } from 'vitest';
import { checkCrossSpectrumForm } from '@/test/checkCrossSpectrumForm';
import Page from './index';

it('restores paired inputs and rejects an invalid Time bin dt (s) before submission', () => {
  checkCrossSpectrumForm(Page, 'CrossSpectrum', 'Time bin dt (s)', '0.125');
});
