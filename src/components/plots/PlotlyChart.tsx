import { useWorkspaceState } from '@/api/workspaceSession';
import { useUIStore } from '@/store/uiStore';
import React, { Suspense, useMemo } from 'react';
import { Box, CircularProgress, useTheme } from '@mui/material';
import type { Config, Data, Layout } from 'plotly.js';

// plotly.js is ~3 MB; load it only when a page actually renders a chart.
const Plot = React.lazy(() => import('react-plotly.js'));

export interface PlotlyChartProps {
  data: Data[];
  layout?: Partial<Layout>;
  height?: number | string;
  workspaceKey?: string;
}

const PLOT_CONFIG: Partial<Config> = {
  responsive: true,
  displaylogo: false,
  modeBarButtonsToAdd: [{
    name: 'downloadSvg',
    title: 'Download plot as SVG',
    icon: { width: 24, height: 24, path: 'M11 3h2v10l4-4 1.4 1.4L12 17l-6.4-6.6L7 9l4 4zM4 16h2v3h12v-3h2v5H4z' },
    click: (graph) => {
      // Load the same bundle as react-plotly.js so both exports use the live plot.
      void import('plotly.js/dist/plotly').then(({ default: Plotly }) =>
        Plotly.downloadImage(graph, { format: 'svg', filename: 'stingray-plot' })
      ).catch((error: unknown) => {
        useUIStore.getState().addNotification({
          type: 'error', title: 'SVG export failed',
          message: error instanceof Error ? error.message : 'Could not download the current plot.',
        });
      });
    },
  }],
  modeBarButtonsToRemove: ['lasso2d', 'select2d', 'autoScale2d'],
};

// Plotly's gl traces request their context with failIfMajorPerformanceCaveat,
// so a renderer stuck in software compositing (e.g. after a GPU-process
// failure) refuses them and plotly renders "WebGL is not supported by your
// browser" into the plot div. Probe with the same flag once per session and
// transparently fall back to SVG scatter when gl isn't genuinely available.
let webglSupport: boolean | null = null;

function webglAvailable(): boolean {
  if (webglSupport === null) {
    try {
      const canvas = document.createElement('canvas');
      webglSupport = !!canvas.getContext('webgl', { failIfMajorPerformanceCaveat: true });
    } catch {
      webglSupport = false;
    }
  }
  return webglSupport;
}

const PlotlyChart: React.FC<PlotlyChartProps> = ({ data, layout = {}, height = 440, workspaceKey }) => {
  const id = React.useId();
  const [view, setView] = useWorkspaceState<Record<string, { range?: [number, number]; autorange?: boolean }>>(
    workspaceKey ? `${workspaceKey}:view` : `ephemeral:${id}`, {}
  );
  const secondaryAxes = Object.entries(layout).filter(([axis, settings]) =>
    settings != null && /^[xy]axis(?:[2-9]|[1-9]\d+)$/.test(axis)
  );
  const onRelayout = (event: Record<string, unknown>) => {
    if (!workspaceKey) return;
    setView((previous) => {
      const next = { ...previous };
      for (const axis of ['xaxis', 'yaxis', ...secondaryAxes.map(([name]) => name)]) {
        if (event[`${axis}.autorange`] === true) next[axis] = { autorange: true };
        // Plotly emits both individual range entries and a complete range
        // array. Store either representation so a visible zoom persists.
        const range = event[`${axis}.range`];
        const bounds = Array.isArray(range) && range.length === 2 ? range : [];
        const low = event[`${axis}.range[0]`] ?? bounds[0];
        const high = event[`${axis}.range[1]`] ?? bounds[1];
        if (typeof low === 'number' && typeof high === 'number' && Number.isFinite(low) && Number.isFinite(high)) next[axis] = { range: [low, high], autorange: false };
      }
      return JSON.stringify(next) === JSON.stringify(previous) ? previous : next;
    });
  };
  const displayData = useMemo<Data[]>(() => {
    if (webglAvailable()) return data;
    return data.map((trace) =>
      (trace as { type?: string }).type === 'scattergl'
        ? ({ ...trace, type: 'scatter' } as Data)
        : trace
    );
  }, [data]);

  const theme = useTheme();
  const isDark = theme.palette.mode === 'dark';
  const gridColor = isDark ? 'rgba(148, 163, 184, 0.12)' : 'rgba(100, 116, 139, 0.2)';
  const secondaryViews = Object.fromEntries(secondaryAxes
    .filter(([axis]) => view[axis])
    .map(([axis, settings]) => [axis, { ...settings, ...view[axis] }]));

  const mergedLayout: Partial<Layout> = {
    autosize: true,
    paper_bgcolor: 'rgba(0,0,0,0)',
    plot_bgcolor: 'rgba(0,0,0,0)',
    font: {
      family: '"IBM Plex Sans", sans-serif',
      size: 12,
      color: theme.palette.text.primary,
    },
    margin: { l: 64, r: 24, t: 24, b: 52 },
    showlegend: false,
    ...layout,
    ...secondaryViews,
    xaxis: { gridcolor: gridColor, zeroline: false, ...layout.xaxis, ...view.xaxis },
    yaxis: { gridcolor: gridColor, zeroline: false, ...layout.yaxis, ...view.yaxis },
  };

  return (
    <Suspense
      fallback={
        <Box sx={{ height, display: 'flex', alignItems: 'center', justifyContent: 'center' }}>
          <CircularProgress size={28} />
        </Box>
      }
    >
      <Plot
        data={displayData}
        layout={mergedLayout}
        config={PLOT_CONFIG}
        onRelayout={onRelayout}
        useResizeHandler
        style={{ width: '100%', height }}
      />
    </Suspense>
  );
};

export default PlotlyChart;
