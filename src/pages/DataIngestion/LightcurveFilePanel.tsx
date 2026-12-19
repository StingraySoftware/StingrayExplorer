import React from 'react';
import { useQueryClient } from '@tanstack/react-query';
import {
  Alert,
  Box,
  Button,
  CircularProgress,
  FormControl,
  InputLabel,
  MenuItem,
  Select,
  Stack,
  TextField,
  Typography,
} from '@mui/material';
import ShowChartIcon from '@mui/icons-material/ShowChart';
import GrantedFileField, { GrantedFileSelection } from '@/components/utilities/GrantedFileField';
import { lightcurveApi, LightcurveFileTable } from '@/api/lightcurveApi';
import { captureBackendEpoch, isBackendEpochCurrent, subscribeBackendEpoch } from '@/api/backendEpoch';
import { useBackendContext } from '@/context/BackendContext';
import { parsePositiveNumber } from '@/utils/numbers';
import { nameError } from '@/utils/derivedName';
import { exportRowWarning } from './sizeLimits';
import { useLightcurveFeedback } from './useLightcurveFeedback';

const FITS_FILTERS = [
  { name: 'Light-curve FITS', extensions: ['lc', 'fits', 'fit', 'fts', 'lcurve'] },
];

/** Load a mission light curve (NICER, Swift-XRT, RXTE, OGIP tables) from a FITS file. */
const LightcurveFilePanel: React.FC = () => {
  const queryClient = useQueryClient();
  const { generation, isReady } = useBackendContext();
  const backendAvailable = generation === null || isReady;
  const [file, setFile] = React.useState<GrantedFileSelection | null>(null);
  const [tables, setTables] = React.useState<LightcurveFileTable[] | null>(null);
  const [tableIndex, setTableIndex] = React.useState<number | ''>('');
  const [rateColumn, setRateColumn] = React.useState('');
  const [band, setBand] = React.useState<number | ''>('');
  // A typed epoch belongs to one table in this particular file selection.
  const [epochs, setEpochs] = React.useState<Record<number, string>>({});
  const [thresholds, setThresholds] = React.useState<Record<number, string>>({});
  const [outputName, setOutputName] = React.useState('');
  const [busy, setBusy] = React.useState(false);

  const inspection = React.useRef(0);
  const nameEdited = React.useRef(false);
  const table = tables?.find((candidate) => candidate.index === tableIndex) ?? null;
  const exportWarning = table && exportRowWarning(table.n_rows, 'lightcurve');
  const nBands = table?.bands_by_column?.[rateColumn] ?? table?.n_bands ?? 1;
  const bandValid = nBands === 1 ||
    (band !== '' && Number.isInteger(band) && band >= 0 && band < nBands);
  // Times in seconds need the file's epoch; days-unit files state absolute times.
  const needsEpoch = table !== null && !table.has_mjdref && table.timeunit !== 'd';
  const mjdref = table ? epochs[table.index] ?? '' : '';
  const mjdrefValue = Number(mjdref);
  const mjdrefValid = mjdref.trim() !== '' && Number.isFinite(mjdrefValue);
  const threshold = table?.has_fracexp ? thresholds[table.index] ?? '0.9' : '0.9';
  const limit = parsePositiveNumber(threshold);
  const limitValid = limit !== null && limit <= 1;
  const outputProblem = nameError(outputName);
  const feedback = useLightcurveFeedback({
    output_name: outputName,
    hdu: table?.index ?? null,
    rate_column: rateColumn,
    band: band === '' ? null : band,
    mjdref: needsEpoch ? (mjdrefValid ? mjdrefValue : mjdref) : null,
    fracexp_limit: table?.has_fracexp ? (limitValid ? limit : threshold) : null,
  });
  const { outcome, clear: clearFeedback } = feedback;

  React.useEffect(() => {
    const unsubscribe = subscribeBackendEpoch(() => {
      inspection.current += 1;
      setFile(null);
      setEpochs({});
      setThresholds({});
      setTables(null);
      setTableIndex('');
      setBusy(false);
      clearFeedback();
    });
    return () => {
      inspection.current += 1;
      unsubscribe();
    };
  }, [clearFeedback]);

  const chooseFile = async (selection: GrantedFileSelection | null): Promise<void> => {
    const request = ++inspection.current;
    const epoch = captureBackendEpoch();
    setFile(selection);
    setThresholds({});
    setEpochs({});
    setTables(null);
    setTableIndex('');
    clearFeedback();
    if (!selection) return;
    const response = await lightcurveApi.inspectFile({
      file_path: selection.path,
      file_grant: selection.grant,
    });
    if (request !== inspection.current || !isBackendEpochCurrent(epoch)) return;
    if (response.success && response.data) {
      const found = response.data.tables;
      setTables(found);
      setTableIndex(found[0]?.index ?? '');
      setRateColumn(found[0]?.rate_columns[0] ?? '');
      setBand(found[0] && found[0].n_bands > 1 ? 0 : '');
      if (!nameEdited.current) {
        const base = selection.path.split(/[\\/]/).pop() ?? 'lightcurve';
        setOutputName(base.replace(/\.[^.]+$/, '').replace(/[^A-Za-z0-9 _.-]/g, '_').slice(0, 64));
      }
    } else {
      feedback.inspectionFailed(response.message || 'Not a light-curve file');
    }
  };

  const canLoad =
    backendAvailable &&
    !busy &&
    file !== null &&
    table !== null &&
    bandValid &&
    limitValid &&
    outputProblem === null &&
    (!needsEpoch || mjdrefValid);

  const load = async (): Promise<void> => {
    if (!canLoad || !file || !table) return;
    const epoch = captureBackendEpoch();
    const request = inspection.current;
    setBusy(true);
    clearFeedback();
    const response = await lightcurveApi.loadFromFile({
      file_path: file.path,
      file_grant: file.grant,
      output_name: outputName,
      hdu: table.index,
      rate_column: rateColumn || undefined,
      ...(band === '' ? {} : { band }),
      ...(table.has_fracexp && limitValid ? { fracexp_limit: limit } : {}),
      ...(needsEpoch ? { mjdref: mjdrefValue } : {}),
    });
    if (request !== inspection.current || !isBackendEpochCurrent(epoch)) return;
    setBusy(false);
    if (response.success && response.data) {
      // Legacy Explorer FITS files can supply mission labels only after
      // loading the metadata. Keep the chooser itself header-only.
      const source = response.data.inputs?.[0];
      if (source && typeof source === 'object') {
        const telescope = 'telescope' in source && typeof source.telescope === 'string'
          ? source.telescope : table.telescope;
        const instrument = 'instrument' in source && typeof source.instrument === 'string'
          ? source.instrument : table.instrument;
        if (telescope !== table.telescope || instrument !== table.instrument) {
          setTables(current => current?.map(candidate => candidate.index === table.index
            ? { ...candidate, telescope, instrument }
            : candidate) ?? null);
        }
      }
      feedback.submitted({
        severity: 'success',
        warnings: response.data.warnings,
        message: `${response.message} It is available on every page that uses stored light curves.`,
      });
      void queryClient.invalidateQueries({ queryKey: ['lightcurves'] });
    } else {
      feedback.submitted({ severity: 'error', message: response.message || response.error || 'Failed' });
    }
  };

  return (
    <Box>
      <Box sx={{ display: 'flex', alignItems: 'center', mb: 2 }}>
        <ShowChartIcon sx={{ fontSize: 32, color: 'primary.main', mr: 1 }} />
        <Typography variant="h6">Load Light Curve</Typography>
      </Box>
      <Typography variant="body2" sx={{ color: 'text.secondary', mb: 2 }}>
        Read a binned light curve from a mission FITS file (NICER, Swift-XRT, RXTE or any OGIP
        RATE/COUNTS table). TIMEZERO, MJDREF, TIMEUNIT, GTIs and error columns are respected.
      </Typography>
      <Stack spacing={2} sx={{ maxWidth: 640 }}>
        <GrantedFileField
          label="Light-curve FITS file"
          value={file}
          onChange={(selection) => void chooseFile(selection)}
          filters={FITS_FILTERS}
          disabled={!backendAvailable || busy}
        />
        {tables && tables.length > 1 && (
          <FormControl size="small">
            <InputLabel id="lc-file-table">Table</InputLabel>
            <Select
              labelId="lc-file-table"
              label="Table"
              value={tableIndex}
              onChange={(event) => {
                const next = tables.find((candidate) => candidate.index === event.target.value);
                setTableIndex(event.target.value as number);
                setRateColumn(next?.rate_columns[0] ?? '');
                setBand(next && next.n_bands > 1 ? 0 : '');
              }}
            >
              {tables.map((candidate) => (
                <MenuItem key={candidate.index} value={candidate.index}>
                  HDU {candidate.index} · {candidate.name} ({candidate.n_rows} rows)
                </MenuItem>
              ))}
            </Select>
          </FormControl>
        )}
        {table && (
          <>
            <Typography variant="caption" sx={{ color: 'text.secondary' }}>
              {[table.telescope, table.instrument].filter(Boolean).join(' / ') || 'No mission in table header'}
              {' · '}HDU {table.index} {table.name} · {table.n_rows} bins · times in{' '}
              {table.timeunit === 'd' ? 'days' : 'seconds'}
            </Typography>
            {exportWarning && <Alert severity="warning">{exportWarning}</Alert>}
            {table.rate_columns.length > 1 && (
              <FormControl size="small">
                <InputLabel id="lc-file-column">Rate column</InputLabel>
                <Select
                  labelId="lc-file-column"
                  label="Rate column"
                  value={rateColumn}
                  onChange={(event) => {
                    const next = event.target.value;
                    const width = table.bands_by_column?.[next] ?? table.n_bands;
                    setRateColumn(next);
                    setBand(width === 1 ? '' : width === nBands ? band : 0);
                  }}
                >
                  {table.rate_columns.map((column) => (
                    <MenuItem key={column} value={column}>
                      {column}
                    </MenuItem>
                  ))}
                </Select>
              </FormControl>
            )}
            {nBands > 256 ? (
              <TextField
                label="Energy band"
                type="number"
                size="small"
                value={band}
                onChange={(event) => setBand(event.target.value === '' ? '' : Number(event.target.value))}
                error={!bandValid}
                helperText={`Choose a band from 0 to ${nBands - 1}`}
                slotProps={{ htmlInput: { min: 0, max: nBands - 1, step: 1 } }}
              />
            ) : nBands > 1 && (
              <FormControl size="small">
                <InputLabel id="lc-file-band">Energy band</InputLabel>
                <Select
                  labelId="lc-file-band"
                  label="Energy band"
                  value={band}
                  onChange={(event) => setBand(event.target.value as number)}
                >
                  {Array.from({ length: nBands }, (_, index) => (
                    <MenuItem key={index} value={index}>
                      Band {index}
                    </MenuItem>
                  ))}
                </Select>
              </FormControl>
            )}
            {table.has_fracexp && (
              <TextField
                label="Minimum FITS exposure fraction"
                size="small"
                value={threshold}
                onChange={event => {
                  const value = event.target.value;
                  setThresholds(current => ({ ...current, [table.index]: value }));
                }}
                error={!limitValid}
                helperText="Choose a positive fraction up to 1. Bins below this value become flagged zeros on the original grid."
              />
            )}
            {needsEpoch && (
              <TextField
                label="Reference epoch MJDREF"
                size="small"
                value={mjdref}
                onChange={(event) => {
                  const value = event.target.value;
                  setEpochs((current) => ({ ...current, [table.index]: value }));
                }}
                error={mjdref !== '' && !mjdrefValid}
                helperText="Enter the mission's reference MJD for this table. Choosing another file clears it."
              />
            )}
            <TextField
              label="Store as"
              size="small"
              value={outputName}
              onChange={(event) => {
                nameEdited.current = event.target.value !== '';
                setOutputName(event.target.value);
              }}
              error={outputName !== '' && outputProblem !== null}
              helperText={outputName !== '' && outputProblem ? outputProblem : ' '}
            />
            <Box>
              <Button
                variant="contained"
                onClick={() => void load()}
                disabled={!canLoad}
                startIcon={busy ? <CircularProgress size={16} color="inherit" /> : <ShowChartIcon />}
              >
                Load light curve
              </Button>
            </Box>
          </>
        )}
        {outcome?.warnings?.map((message, index) => <Alert key={index} severity="warning">{message}</Alert>)}
        {outcome && <Alert severity={outcome.severity}>{outcome.message}</Alert>}
      </Stack>
    </Box>
  );
};

export default LightcurveFilePanel;
