import { useState } from 'react';
import { Alert, Button, Stack, Typography } from '@mui/material';
import { useQueryClient } from '@tanstack/react-query';
import GrantedFileField, { GrantedFileSelection } from '@/components/utilities/GrantedFileField';
import { openAnalysisProject, saveAnalysisProject, useProjectCommandState } from '@/api/projectCommands';
import { useUIStore } from '@/store/uiStore';

export default function ProjectPanel() {
  const queryClient = useQueryClient();
  const notify = useUIStore((state) => state.addNotification);
  const [source, setSource] = useState<GrantedFileSelection | null>(null);
  const operation = useProjectCommandState();
  const busy = operation !== null;
  const [message, setMessage] = useState<{ error: boolean; text: string } | null>(null);
  const act = async (opening: boolean) => {
    setMessage(null);
    if (opening && !source) return;
    const result = opening
      ? await openAnalysisProject(queryClient, source ?? undefined)
      : await saveAnalysisProject();
    if (result.status === 'cancelled' || result.status === 'stale') return;
    if (result.status === 'opened') {
      // Restoring the workspace can remount this panel (even on the same
      // route), so successful reopen feedback belongs to the app notification.
      notify({ type: 'success', title: 'Analysis project', message: result.message });
      return;
    }
    setMessage({ error: result.status !== 'saved', text: result.message });
  };
  return <Stack spacing={2} sx={{ mb: 3 }}>
    <Typography variant="h6">Analysis projects</Typography>
    <Typography variant="body2">Save loaded data, calculation settings, results and provenance in a self-contained project. Each save creates a new snapshot; choose a new filename because existing files are never overwritten. Reopen into an empty backend, or merge into a workspace with no conflicting object names.</Typography>
    <Button disabled={busy} onClick={() => void act(false)}>Save analysis project</Button>
    <GrantedFileField label="Analysis project" value={source} onChange={setSource} disabled={busy} filters={[{ name: 'Stingray project', extensions: ['srproj'] }]} />
    <Button disabled={busy || !source} onClick={() => void act(true)}>Reopen analysis project</Button>
    {message && <Alert severity={message.error ? 'error' : 'success'}>{message.text}</Alert>}
  </Stack>;
}
