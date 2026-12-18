import type { ScatterData } from 'plotly.js';
import type { PanelData } from '@/api/dashboardApi';

export function panelTrace(data: PanelData): ScatterData {
  if (!data.time || !data.counts) {
    return { type: 'scatter', mode: 'lines+markers', marker: { size: 3 },
      x: data.freq?.slice(), y: data.power?.slice(), connectgaps: false };
  }
  // Do not draw a line through unobserved intervals. Keep the report arrays intact.
  const x: number[] = [];
  const y: (number | null)[] = [];
  for (const [i, time] of data.time.entries()) {
    if (i && time - data.time[i - 1] > 1.5 * data.dt) {
      x.push(data.time[i - 1] + data.dt);
      y.push(null);
    }
    x.push(time);
    y.push(data.counts[i]);
  }
  return { type: 'scatter', mode: 'lines+markers', marker: { size: 3 }, x, y, connectgaps: false };
}
