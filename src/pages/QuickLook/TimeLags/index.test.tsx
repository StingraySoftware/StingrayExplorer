import { describe, expect, it } from 'vitest';
import { screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { reopenTiming, timingPlot } from '@/test/rxteTimingForms';
import capture from '@/test/rxteTiming.json';
import TimeLagsPage from './index';

// Submission, named storage, collision and frequency selection use the
// observation service in e2e/energy-forms.mission.test.tsx.
const page = <TimeLagsPage />;
const phase = () => userEvent.click(screen.getByRole('button', { name: 'Phase lag' }));

describe('RXTE PCA M82 time and phase lags', () => {
  it('switches between measured seconds and radians with matching uncertainties', async () => {
    await reopenTiming(page, capture.lags);
    const { data } = capture.lags;
    expect(screen.getByText('12 segments')).toBeVisible();
    expect((await timingPlot('Time lag (s)')).data[0]).toMatchObject({
      name: 'Time lag', x: data.freq, y: data.time_lags,
      error_y: { array: data.time_lags_err, visible: true },
    });
    await phase();
    expect((await timingPlot('Phase lag (rad)')).data[0]).toMatchObject({
      name: 'Phase lag', x: data.freq, y: data.phase_lags,
      error_y: { array: data.phase_lags_err, visible: true },
    });
  });

  it('keeps the selected frequencies and omits both error bars on a single spectrum', async () => {
    await reopenTiming(page, capture.single);
    const { data } = capture.single;
    expect(screen.getByText('single spectrum: no errors')).toBeVisible();
    const time = (await timingPlot('Time lag (s)')).data[0];
    expect(time).toMatchObject({ x: data.freq, y: data.time_lags });
    expect(time.error_y).toBeUndefined();
    await phase();
    const angle = (await timingPlot('Phase lag (rad)')).data[0];
    expect(angle).toMatchObject({ x: data.freq, y: data.phase_lags });
    expect(angle.error_y).toBeUndefined();
  });

  it('falls back to the original measured seconds for a time-only record', async () => {
    await reopenTiming(page, capture.lags, true);
    await phase();
    expect(screen.getByText(/computed before phase lags were recorded/)).toBeVisible();
    const { data } = capture.lags;
    expect((await timingPlot('Time lag (s)')).data[0]).toMatchObject({
      x: data.freq, y: data.time_lags, error_y: { array: data.time_lags_err },
    });
  });
});
