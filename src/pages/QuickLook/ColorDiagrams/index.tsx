import { useEventJob } from '@/hooks/useTimingJob';
import { BACKGROUND_CANCELLED_MESSAGE } from '@/api/backgroundJobs';
import { quickLookFields } from '@/api/quickLookFields';
import { useWorkspaceState } from '@/api/workspaceSession';
import React from 'react';
import {
  Alert,
  Box,
  Button,
  Card,
  CardContent,
  Chip,
  CircularProgress,
  FormControl,
  FormControlLabel,
  Grid,
  InputLabel,
  MenuItem,
  Select,
  Stack,
  Switch,
  TextField,
  Typography,
  useTheme,
} from '@mui/material';
import PlayArrowIcon from '@mui/icons-material/PlayArrow';
import type { Data } from 'plotly.js';
import PageTemplate from '@/components/common/PageTemplate';
import PlotlyChart from '@/components/plots/PlotlyChart';
import EventListSelector from '@/components/analysis/EventListSelector';
import EventSelectionField from '@/components/analysis/EventSelectionField';
import { useEventSelection } from '@/hooks/useEventSelection';
import AnalysisResultIdentity from '@/components/analysis/AnalysisResultIdentity';
import SendToMenu from '@/components/analysis/SendToMenu';
import { UtilityWarnings } from '@/components/utilities/UtilityResult';
import { useAnalysisRunner } from '@/hooks/useAnalysisRunner';
import { StoreAsField, StoredResultNotice, storeAsError, storeAsParam } from '@/components/analysis/StoredResult';
import { varenergyApi, ColorEvolutionData } from '@/api/varenergyApi';
import { parsePositiveNumber } from '@/utils/numbers';
import { colorDiagramsSendTo } from '@/utils/sendTo';
import {
  BandInput,
  ColorInput,
  DEFAULT_COLOR1,
  DEFAULT_COLOR2,
  DEFAULT_INTENSITY,
  colorLabel,
  parseBand,
} from '@/utils/colorDiagrams';

const form = quickLookFields.ColorDiagrams;


interface BandFieldsProps {
  label: string;
  unit: 'keV' | 'PI';
  value: BandInput;
  onChange: (value: BandInput) => void;
}

const BandFields: React.FC<BandFieldsProps> = ({ label, unit, value, onChange }) => (
  <Box sx={{ display: 'grid', gridTemplateColumns: 'repeat(2, minmax(0, 1fr))', gap: 1 }}>
    <Typography variant="body2" sx={{ gridColumn: '1 / -1' }}>
      {label}
    </Typography>
    <TextField
      size="small"
      label={`From (${unit})`}
      value={value.low}
      onChange={(event) => onChange({ ...value, low: event.target.value })}
    />
    <TextField
      size="small"
      label={`To (${unit})`}
      value={value.high}
      onChange={(event) => onChange({ ...value, high: event.target.value })}
    />
  </Box>
);

const ColorDiagramsPage: React.FC = () => {
  const [eventList, setEventList] = useWorkspaceState(form.eventList, '');
  const [datasetId, setDatasetId] = useWorkspaceState('QuickLook/ColorDiagrams:datasetId', '');
  const eventIdentity = datasetId ? { expected_dataset_id: datasetId } : {};
  const selectEvents = React.useCallback((name: string) => {
    if (!name) setDatasetId('');
    setEventList(name);
  }, [setDatasetId, setEventList]);
  const { draft: selectionDraft, setDraft: setSelectionDraft, selection, error: selectionError } =
    useEventSelection(form.selection, { spectral: false });
  const [usePi, setUsePi] = useWorkspaceState(form.usePi, false);
  const [color1, setColor1] = useWorkspaceState<ColorInput>(form.color1, DEFAULT_COLOR1);
  const [color2Enabled, setColor2Enabled] = useWorkspaceState(form.color2Enabled, true);
  const [color2, setColor2] = useWorkspaceState<ColorInput>(form.color2, DEFAULT_COLOR2);
  const [intensity, setIntensity] = useWorkspaceState<BandInput>(form.intensity, DEFAULT_INTENSITY);
  const [wholeGtis, setWholeGtis] = useWorkspaceState(form.wholeGtis, false);
  const [segmentSize, setSegmentSize] = useWorkspaceState(form.segmentSize, '16');
  const [hidColor, setHidColor] = useWorkspaceState<'color1' | 'color2'>(form.hidColor, 'color2');
  const [outputName, setOutputName] = useWorkspaceState(form.outputName, '');

  const {
    result,
    running,
    error,
    warnings,
    runWithProgress, job,
    resultInputs,
    resultIdentity,
    resultStatus,
    backendAvailable,
    resultStale,
  } = useAnalysisRunner<ColorEvolutionData>('Colour Diagrams');
  const analysisJob = useEventJob<ColorEvolutionData>('varenergy/color-evolution', running, job);

  const unit: 'keV' | 'PI' = usePi ? 'PI' : 'keV';
  const c1Soft = parseBand(color1.soft, 'Colour 1 soft band', unit);
  const c1Hard = parseBand(color1.hard, 'Colour 1 hard band', unit);
  const c2Soft = parseBand(color2.soft, 'Colour 2 soft band', unit);
  const c2Hard = parseBand(color2.hard, 'Colour 2 hard band', unit);
  const intensityBand = parseBand(intensity, 'Intensity band', unit);
  const segmentNum = wholeGtis ? null : parsePositiveNumber(segmentSize);
  const effectiveHid = color2Enabled ? hidColor : 'color1';

  const bandError =
    c1Soft.error ?? c1Hard.error ??
    (color2Enabled ? c2Soft.error ?? c2Hard.error : null) ??
    intensityBand.error;
  const segmentError = !wholeGtis && segmentNum === null ? 'Segment size must be a positive number' : null;
  const validationError = bandError ?? segmentError;

  const requestParams = {
    ...storeAsParam(outputName),
    event_list_name: eventList, ...eventIdentity,
    ...(selection ? { selection } : {}),
    color1_soft: c1Soft.band as [number, number],
    color1_hard: c1Hard.band as [number, number],
    ...(color2Enabled
      ? { color2_soft: c2Soft.band as [number, number], color2_hard: c2Hard.band as [number, number] }
      : {}),
    intensity_band: intensityBand.band as [number, number],
    segment_size: segmentNum,
    hid_color: effectiveHid,
    use_pi: usePi,
  };
  const currentInputs = { operation: 'color_evolution', ...requestParams };

  const canRun = selectionError === null &&
    storeAsError(outputName) === null &&
    validationError === null &&
    backendAvailable &&
    eventList !== '' &&
    !running;

  const handleRun = (): void => {
    if (!canRun) return;
    const params = { ...requestParams };
    void runWithProgress(analysisJob.execute(params, () => varenergyApi.colorEvolution(params)), { operation: 'color_evolution', ...params });
  };

  // Labels and values come from the result, so editing the bands cannot
  // relabel a diagram that was computed with other bands.
  const resultUnit = result?.band_unit ?? 'keV';
  const color1Label = result ? `Colour 1 ${colorLabel(result.color1_soft_band, result.color1_hard_band, resultUnit)}` : '';
  const color2Label = result?.color2_soft_band && result.color2_hard_band
    ? `Colour 2 ${colorLabel(result.color2_soft_band, result.color2_hard_band, resultUnit)}`
    : '';
  const intensityLabel = result
    ? `Intensity ${result.intensity_band[0]}–${result.intensity_band[1]} ${resultUnit} (ct/s)`
    : '';
  const hasColor2 = Boolean(result?.color2 && result.color2_error);
  const hidUsesColor2 = result?.hid_color === 'color2' && hasColor2;
  const hidX = result ? (hidUsesColor2 ? result.color2 : result.color1) : null;
  const hidXErr = result ? (hidUsesColor2 ? result.color2_error : result.color1_error) : null;
  const hasPair = result?.color1.some((value, i) =>
    Number.isFinite(value) && Number.isFinite(result.color2?.[i]));
  const hasHardness = hidX?.some((value, i) =>
    Number.isFinite(value) && Number.isFinite(result?.intensity[i]));
  const hasColour = result?.color1.some(Number.isFinite) || result?.color2?.some(Number.isFinite);
  const halfWidths = result ? result.start.map((start, index) => (result.stop[index] - start) / 2) : [];
  // Plotly otherwise treats the array of marker times as one CSS colour
  // for both error axes and falls back to black on a dark background.
  const errorColor = useTheme().palette.text.secondary;
  const timeMarker = result
    ? {
        size: 7,
        color: result.time,
        colorscale: 'Viridis',
        showscale: true,
        colorbar: { title: { text: 'Time (s)' } },
      }
    : undefined;

  const ccdTraces: Data[] = result && hasColor2 && hasPair
    ? [{
        x: result.color1,
        y: result.color2,
        error_x: { type: 'data', array: result.color1_error, visible: true, color: errorColor },
        error_y: { type: 'data', array: result.color2_error, visible: true, color: errorColor },
        type: 'scatter',
        mode: 'markers',
        marker: timeMarker,
        name: 'Segments',
      } as Data]
    : [];
  const hidTraces: Data[] = result && hidX && hidXErr && hasHardness
    ? [{
        x: hidX,
        y: result.intensity,
        error_x: { type: 'data', array: hidXErr, visible: true, color: errorColor },
        error_y: { type: 'data', array: result.intensity_error, visible: true, color: errorColor },
        type: 'scatter',
        mode: 'markers',
        marker: timeMarker,
        name: 'Segments',
      } as Data]
    : [];
  const colorTimeTraces: Data[] = result
    ? [
        {
          x: result.time,
          y: result.color1,
          error_x: { type: 'data', array: halfWidths, visible: true },
          error_y: { type: 'data', array: result.color1_error, visible: true },
          type: 'scatter',
          mode: 'markers',
          name: color1Label,
        } as Data,
        ...(hasColor2
          ? [{
              x: result.time,
              y: result.color2,
              error_x: { type: 'data', array: halfWidths, visible: true },
              error_y: { type: 'data', array: result.color2_error, visible: true },
              type: 'scatter',
              mode: 'markers',
              name: color2Label,
            } as Data]
          : []),
      ]
    : [];
  const intensityTimeTraces: Data[] = result
    ? [{
        x: result.time,
        y: result.intensity,
        error_x: { type: 'data', array: halfWidths, visible: true },
        error_y: { type: 'data', array: result.intensity_error, visible: true },
        type: 'scatter',
        mode: 'markers',
        name: intensityLabel,
      } as Data]
    : [];
  const sendTo = result && backendAvailable && !resultStale ? colorDiagramsSendTo(resultInputs, result) : null;

  return (
    <PageTemplate
      title="Colour Diagrams"
      description="Colour-colour and hardness-intensity diagrams from per-segment band counts (Stingray get_color_evolution and get_intensity_evolution)"
      category="Energy Dependent Analysis"
      status="ready"
    >
      <Grid container spacing={3}>
        <Grid size={{ xs: 12, md: 5, lg: 4 }}>
          <Card variant="outlined">
            <CardContent>
              <Stack spacing={2}>
                <Typography variant="subtitle2">Parameters</Typography>
                <EventListSelector
                  label="Event list"
                  value={eventList}
                  expectedDatasetId={datasetId}
                  onDatasetIdChange={setDatasetId}
                  onChange={selectEvents}
                />
                <EventSelectionField
                  eventListName={eventList}
                  value={selectionDraft}
                  onChange={setSelectionDraft}
                  spectral={false}
                />
                <FormControlLabel
                  control={
                    <Switch size="small" checked={usePi} onChange={(event) => setUsePi(event.target.checked)} />
                  }
                  label="Bands in PI channels instead of keV"
                />
                <Typography variant="body2" sx={{ color: 'text.secondary' }}>
                  Bands are half-open [from, to). A colour is the hard-band counts divided by the
                  soft-band counts in each segment.
                </Typography>
                <Typography variant="subtitle2">Colour 1 (soft colour)</Typography>
                <BandFields label="Soft band" unit={unit} value={color1.soft}
                  onChange={(soft) => setColor1({ ...color1, soft })} />
                <BandFields label="Hard band" unit={unit} value={color1.hard}
                  onChange={(hard) => setColor1({ ...color1, hard })} />
                <FormControlLabel
                  control={
                    <Switch
                      size="small"
                      checked={color2Enabled}
                      onChange={(event) => setColor2Enabled(event.target.checked)}
                    />
                  }
                  label="Colour 2 (hard colour) for the colour-colour diagram"
                />
                {color2Enabled && (
                  <>
                    <BandFields label="Soft band" unit={unit} value={color2.soft}
                      onChange={(soft) => setColor2({ ...color2, soft })} />
                    <BandFields label="Hard band" unit={unit} value={color2.hard}
                      onChange={(hard) => setColor2({ ...color2, hard })} />
                  </>
                )}
                <Typography variant="subtitle2">Intensity</Typography>
                <BandFields label="Band" unit={unit} value={intensity} onChange={setIntensity} />
                {color2Enabled ? (
                  <FormControl size="small" fullWidth>
                    <InputLabel id="cd-hid-color-label">Hardness-intensity colour</InputLabel>
                    <Select
                      labelId="cd-hid-color-label"
                      label="Hardness-intensity colour"
                      value={effectiveHid}
                      onChange={(event) => setHidColor(event.target.value as 'color1' | 'color2')}
                    >
                      <MenuItem value="color1">Colour 1</MenuItem>
                      <MenuItem value="color2">Colour 2</MenuItem>
                    </Select>
                  </FormControl>
                ) : (
                  <TextField
                    label="Hardness-intensity colour"
                    value="Colour 1"
                    size="small"
                    fullWidth
                    slotProps={{ input: { readOnly: true } }}
                  />
                )}
                <FormControlLabel
                  control={
                    <Switch
                      size="small"
                      checked={wholeGtis}
                      onChange={(event) => setWholeGtis(event.target.checked)}
                    />
                  }
                  label="One segment per good-time interval"
                />
                {!wholeGtis && (
                  <TextField
                    label="Segment size (s)"
                    size="small"
                    value={segmentSize}
                    onChange={(event) => setSegmentSize(event.target.value)}
                    error={segmentError !== null}
                    helperText={segmentError ?? 'Segments are laid out inside each GTI; shorter GTIs are skipped'}
                  />
                )}
                <StoreAsField value={outputName} onChange={setOutputName} />
                {validationError ? <Alert severity="warning">{validationError}</Alert> : null}
                {analysisJob.controls}
                <Button
                  variant="contained"
                  startIcon={running ? <CircularProgress size={16} color="inherit" /> : <PlayArrowIcon />}
                  disabled={!canRun}
                  onClick={handleRun}
                >
                  Compute
                </Button>
              </Stack>
            </CardContent>
          </Card>
        </Grid>

        <Grid size={{ xs: 12, md: 7, lg: 8 }}>
          <Card variant="outlined">
            <CardContent>
              <Stack spacing={2}>
                <Box sx={{ display: 'flex', alignItems: 'center', gap: 1, flexWrap: 'wrap' }}>
                  <Typography variant="subtitle2" sx={{ flexGrow: 1 }}>
                    Result
                  </Typography>
                  {result && (
                    <>
                      <Chip size="small" variant="outlined" label={`segments: ${result.n_segments}`} />
                      <Chip
                        size="small"
                        variant="outlined"
                        label={result.segment_size === null ? 'whole GTIs' : `segment: ${result.segment_size} s`}
                      />
                    </>
                  )}
                  {sendTo && <SendToMenu actions={sendTo.actions} unavailable={sendTo.unavailable} />}
                </Box>
                <StoredResultNotice
                  name={resultInputs?.output_name}
                  resultId={resultIdentity?.resultId}
                  kind="color_evolution"
                  stale={resultStale}
                  backendAvailable={backendAvailable}
                />
                <AnalysisResultIdentity
                  latestRequestCancelled={error === BACKGROUND_CANCELLED_MESSAGE}
                  inputs={resultInputs}
                  identity={resultIdentity}
                  status={resultStatus}
                  currentInputs={currentInputs}
                />
                {error ? <Alert severity="error">{error}</Alert> : null}
                <UtilityWarnings warnings={warnings} />
                {result ? (
                  <>
                    <UtilityWarnings warnings={result.warnings} />
                    <Typography variant="body2">
                      {result.exposure_used} s of {result.exposure_total} s of exposure in
                      {' '}{result.n_segments} {result.n_segments === 1 ? 'segment' : 'segments'}. Colour errors: {result.color_error_method}.
                      Intensity errors: {result.intensity_error_method}. A segment needs photons
                      in both bands of a colour to appear in plots using that colour.
                    </Typography>
                    <Box sx={{
                      display: 'grid', gap: 2,
                      gridTemplateColumns: 'repeat(auto-fit, minmax(min(100%, 400px), 1fr))',
                    }}>
                      <Box sx={{ minWidth: 0 }}>
                        <Typography variant="subtitle2" gutterBottom>
                          Colour-colour diagram
                        </Typography>
                        {hasColor2 && hasPair ? (
                          <PlotlyChart
                            workspaceKey={form.chart1}
                            data={ccdTraces}
                            layout={{
                              showlegend: false,
                              xaxis: { title: { text: color1Label } },
                              yaxis: { title: { text: color2Label } },
                            }}
                            height={380}
                          />
                        ) : hasColor2 ? (
                          <Alert severity="info">
                            No segment has both colours. Try longer segments or adjust the energy bands.
                          </Alert>
                        ) : (
                          <Alert severity="info">
                            This result has no colour 2. Add colour 2 bands to draw the
                            colour-colour diagram.
                          </Alert>
                        )}
                      </Box>
                      <Box sx={{ minWidth: 0 }}>
                        <Typography variant="subtitle2" gutterBottom>
                          Hardness-intensity diagram
                        </Typography>
                        {hasHardness ? (
                          <PlotlyChart
                            workspaceKey={form.chart2}
                            data={hidTraces}
                            layout={{
                              showlegend: false,
                              xaxis: { title: { text: hidUsesColor2 ? color2Label : color1Label } },
                              yaxis: { title: { text: intensityLabel } },
                            }}
                            height={380}
                          />
                        ) : (
                          <Alert severity="info">No segment has both hardness and intensity. Check the selected hardness bands.</Alert>
                        )}
                      </Box>
                    </Box>
                    <Box>
                      <Typography variant="subtitle2" gutterBottom>
                        Colours against time
                      </Typography>
                      {hasColour ? (
                        <PlotlyChart
                          workspaceKey={form.chart3}
                          data={colorTimeTraces}
                          layout={{
                            showlegend: true,
                            xaxis: { title: { text: 'Time (s)' } },
                            yaxis: { title: { text: 'Colour' } },
                          }}
                          height={300}
                        />
                      ) : (
                        <Alert severity="info">No finite colours are available for this selection.</Alert>
                      )}
                    </Box>
                    <Box>
                      <Typography variant="subtitle2" gutterBottom>
                        Intensity against time
                      </Typography>
                      <PlotlyChart
                        workspaceKey={form.chart4}
                        data={intensityTimeTraces}
                        layout={{
                          showlegend: false,
                          xaxis: { title: { text: 'Time (s)' } },
                          yaxis: { title: { text: intensityLabel } },
                        }}
                        height={300}
                      />
                    </Box>
                  </>
                ) : (
                  <Box sx={{ py: 10, textAlign: 'center' }}>
                    <Typography sx={{ color: 'text.secondary' }}>
                      Choose an event list and its bands to draw the colour-colour and
                      hardness-intensity diagrams.
                    </Typography>
                  </Box>
                )}
              </Stack>
            </CardContent>
          </Card>
        </Grid>
      </Grid>
    </PageTemplate>
  );
};

export default ColorDiagramsPage;
