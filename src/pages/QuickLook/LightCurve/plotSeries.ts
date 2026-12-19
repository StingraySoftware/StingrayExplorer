import type { LightcurveData } from '@/api/lightcurveApi';

/** Do not draw a line through unobserved samples. Respect the display stride. */
export function plotSeries(curve: LightcurveData) {
  const x: number[] = [];
  const y: Array<number | null> = [];
  const spacing = curve.dt * (curve.plot_stride || 1);
  for (let i = 0; i < curve.time.length; i++) {
    const t = curve.time[i];
    const previous = curve.time[i - 1];
    const tolerance = 4 * Number.EPSILON * Math.max(1, Math.abs(t), Math.abs(previous));
    if (i > 0 && (curve.plot_gap_before?.[i] || t - previous > spacing + tolerance)) {
      x.push(t);
      y.push(null);
    }
    x.push(t);
    y.push(curve.plot_exposure_accepted?.[i] === false ? null : curve.counts[i]);
  }
  return { x, y };
}
