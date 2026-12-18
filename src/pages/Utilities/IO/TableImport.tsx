import { useState } from 'react';
import { Alert, Box, Button, Stack, Table, TableBody, TableCell, TableHead, TableRow, TextField, Typography } from '@mui/material';
import { ioApi, type VerifiedTable } from '@/api/ioApi';
import { ioViewKeys, setWorkspaceFields, useWorkspaceState } from '@/api/workspaceSession';
import { captureBackendEpoch, isBackendEpochCurrent } from '@/api/backendEpoch';
import GrantedFileField, { type GrantedFileSelection } from '@/components/utilities/GrantedFileField';
import { useAnalysisRunner } from '@/hooks/useAnalysisRunner';
import { validateDerivedName } from '@/utils/utilityInputs';

const digestKey = 'GeneralIO/importTable:sha256';

export function selectExportDigest(digest: string) {
  setWorkspaceFields({ [digestKey]: digest, [ioViewKeys.tab]: 5 });
}

export function TablePreview({ result }: { result: VerifiedTable }) {
  const source = result.provenance.input_source;
  return <Stack spacing={1} component="section" aria-label="Verified table preview">
    <Typography variant="h6">{result.name}</Typography>
    <Typography sx={{ overflowWrap: 'anywhere' }}>Imported result ID {result.result_id}</Typography>
    <Typography>Original {source.object_type.replaceAll('_', ' ')} · {source.object_name} · {source.row_count} rows · {result.column_count} columns</Typography>
    <Typography component="code" sx={{ overflowWrap: 'anywhere' }}>SHA-256 {source.sha256}</Typography>
    <Typography variant="caption">Preview of up to 32 columns and three rows. Export the stored result as JSON to recover the complete original file.</Typography>
    <Box sx={{ overflowX: 'auto' }}>
      <Table size="small" aria-label="Imported values">
        <TableHead><TableRow><TableCell>Column</TableCell><TableCell>Unit</TableCell><TableCell>First values</TableCell></TableRow></TableHead>
        <TableBody>{result.columns.map(column => <TableRow key={column.name}>
          <TableCell component="th" scope="row">{column.name}</TableCell>
          <TableCell>{column.unit ?? '—'}</TableCell>
          <TableCell sx={{ overflowWrap: 'anywhere' }}>{column.preview}</TableCell>
        </TableRow>)}</TableBody>
      </Table>
    </Box>
    <details>
      <summary>Original metadata preview</summary>
      <Box component="pre" sx={{ whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' }}>{result.metadata_preview}</Box>
    </details>
  </Stack>;
}

export function PythonAdapter({ available }: { available: boolean }) {
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState<{ severity: 'success' | 'warning' | 'error'; text: string } | null>(null);

  async function save() {
    const epoch = captureBackendEpoch();
    setBusy(true);
    setNotice(null);
    try {
      if (!window.electronAPI?.saveGrantedFile) throw new Error('The native save dialog is unavailable.');
      const file = await window.electronAPI.saveGrantedFile({
        title: 'Save Python table adapter', defaultPath: 'explorer_tables.py',
        filters: [{ name: 'Python', extensions: ['py'] }],
      });
      if (!file || !isBackendEpochCurrent(epoch)) return;
      const response = await ioApi.exportTableAdapter({ file_path: file.path, file_grant: file.grant });
      if (!response.success || !response.data) throw new Error(response.error || response.message);
      setNotice({
        severity: response.warnings?.length ? 'warning' : 'success',
        text: [response.message, 'Module SHA-256 ' + response.data.sha256, ...(response.warnings ?? [])].join(' '),
      });
    } catch (error) {
      setNotice({ severity: 'error', text: error instanceof Error ? error.message : String(error) });
    } finally {
      setBusy(false);
    }
  }

  return <Stack spacing={1} component="section" aria-label="Python table exchange">
    <Typography variant="subtitle2">Work with tables in Python</Typography>
    <Typography variant="body2">
      Save the standalone reader as explorer_tables.py. Use a JSON file and its export receipt
      to check the data before converting it to a pandas DataFrame. The module contains no project data.
    </Typography>
    <Button variant="outlined" disabled={!available || busy} onClick={() => void save()}>
      {busy ? 'Saving adapter…' : 'Save Python adapter'}
    </Button>
    {notice && <Alert severity={notice.severity} sx={{ overflowWrap: 'anywhere' }}>{notice.text}</Alert>}
  </Stack>;
}

export function TableImport({ available, refresh }: { available: boolean; refresh: () => void }) {
  const [file, setFile] = useState<GrantedFileSelection | null>(null);
  const [digest, setDigest] = useWorkspaceState(digestKey, '');
  const [name, setName] = useWorkspaceState('GeneralIO/importTable:name', '');
  const { run, running, result, resultStale, error, resultStatus } = useAnalysisRunner<VerifiedTable>('Verified table import');
  const valid = /^[0-9a-f]{64}$/i.test(digest);
  const problem = validateDerivedName(name);
  const ready = file && available && valid && !problem && !running;

  function submit() {
    if (!ready || !file) return;
    const epoch = captureBackendEpoch();
    const settings = { sha256: digest.toLowerCase(), output_name: name };
    void run(async () => {
      const response = await ioApi.importTable({ ...settings, file_path: file.path, file_grant: file.grant });
      if (response.success && isBackendEpochCurrent(epoch)) refresh();
      return response;
    }, settings);
  }
  return <Stack spacing={2}>
    <Typography variant="body2">
      Import a General I/O JSON export as a read-only table. Choose up to 8 MiB, 256 columns and 500,000 scalar values.
      Compare with a trusted SHA-256 receipt to detect changes. The checksum cannot establish authorship.
    </Typography>
    <GrantedFileField label="Exported JSON file" value={file} onChange={setFile}
      disabled={!available || running} filters={[{ name: 'JSON table', extensions: ['json'] }]} />
    <TextField size="small" label="Expected SHA-256" disabled={running} value={digest}
      onChange={event => setDigest(event.target.value.trim())} error={Boolean(digest) && !valid}
      helperText="Enter the 64 hexadecimal characters from the export receipt." />
    <TextField size="small" label="Imported result name" disabled={running} value={name}
      onChange={event => setName(event.target.value)} error={Boolean(name && problem)}
      helperText={name && problem ? problem : 'Choose a new name. The original source and metadata stay intact.'} />
    <Button variant="contained" disabled={!ready} onClick={submit}>{running ? 'Checking file…' : 'Verify and import'}</Button>
    {error && <Alert severity="error">{error}</Alert>}
    {result && <>
      <Alert severity={resultStale || resultStatus === 'previous' ? 'info' : 'success'}>
        {resultStale ? 'Earlier backend session.' : resultStatus === 'previous' ? 'Previous successful import.' : 'Last verified import.'}
        {' '}Open Stored results to inspect or export a table by ID.
      </Alert>
      <TablePreview result={result} />
    </>}
    <PythonAdapter available={available && !running} />
  </Stack>;
}
