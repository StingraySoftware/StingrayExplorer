import { describe, expect, it } from 'vitest';
import { screen } from '@testing-library/react';
import { reopenTiming, timingPlot } from '@/test/rxteTimingForms';
import capture from '@/test/rxteTiming.json';
import older from '@/test/rxteTiming22.json';
import CoherencePage from './index';

// Submission, named storage, collision and bias iteration use the real
// loopback API in e2e/energy-forms.mission.test.tsx.
const page = <CoherencePage />;
const chart = () => timingPlot('Coherence γ²');

describe('RXTE PCA M82 coherence', () => {
  it('includes the full raw error bars even when every intrinsic bin is undefined', async () => {
    await reopenTiming(page, capture.raw);
    const { data } = capture.raw;
    const plot = await chart();
    expect(plot.data[0]).toMatchObject({
      name: 'Raw (bias-corrected)', x: data.freq, y: data.coherence,
      error_y: { array: data.coherence_err, visible: true },
    });
    expect(screen.getByText('intrinsic defined in 0/7 bins')).toBeVisible();
    const [low, high] = plot.layout.yaxis.range;
    const limits = data.coherence.map((v, i) => v - data.coherence_err[i]);
    expect(Math.min(...limits)).toBeLessThan(0);
    expect(low).toBeLessThanOrEqual(Math.min(...limits));
    expect(high).toBeGreaterThanOrEqual(1.2);
  });

  it('shows the intrinsic estimate, its uncertainty and nulls beside raw values', async () => {
    await reopenTiming(page, capture.intrinsic);
    const { data } = capture.intrinsic;
    const plot = await chart();
    expect(screen.getByText('intrinsic defined in 1/3 bins')).toBeVisible();
    expect(plot.data[1]).toMatchObject({
      name: 'Intrinsic (noise-subtracted)', x: data.freq, y: data.intrinsic_coherence,
      error_y: { array: data.intrinsic_coherence_err, visible: true },
    });
    const [low, high] = plot.layout.yaxis.range;
    const value = Number(data.intrinsic_coherence[1]);
    const error = Number(data.intrinsic_coherence_err[1]);
    expect(error).toBeGreaterThan(2);
    expect(low).toBeLessThanOrEqual(value - error);
    expect(high).toBeGreaterThanOrEqual(value + error);
  });

  it('keeps the default axis when every measured value and bar fits', async () => {
    await reopenTiming(page, capture.compact);
    expect((await chart()).layout.yaxis.range).toEqual([0, 1.2]);
  });

  it('shows the release limitation for Stingray 2.2 without labelling the record old', async () => {
    await reopenTiming(page, older.raw);
    expect(screen.getAllByText(older.raw.data.intrinsic_coherence_unavailable).length).toBeGreaterThan(0);
    expect(screen.queryByText(/computed before intrinsic coherence/)).toBeNull();
    expect((await chart()).data).toHaveLength(1);
  });

  it('identifies restored measurements with only the original raw fields', async () => {
    await reopenTiming(page, capture.raw, true);
    expect(screen.getByText(/computed before intrinsic coherence was recorded/)).toBeVisible();
    const plot = await chart();
    expect(plot.data).toHaveLength(1);
    expect(plot.data[0]).toMatchObject({ y: capture.raw.data.coherence });
  });
});
