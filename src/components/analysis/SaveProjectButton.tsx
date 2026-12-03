import { IconButton, Tooltip } from '@mui/material';
import SaveIcon from '@mui/icons-material/Save';
import { saveAnalysisProject, useProjectCommandState } from '@/api/projectCommands';
import { useBackendContext } from '@/context/BackendContext';
import { useUIStore } from '@/store/uiStore';

export default function SaveProjectButton() {
  const operation = useProjectCommandState();
  const { generation, isReady } = useBackendContext();
  const available = generation === null || isReady;
  const notify = useUIStore((state) => state.addNotification);
  const save = async () => {
    const result = await saveAnalysisProject();
    if (result.status === 'cancelled' || result.status === 'stale') return;
    notify({ type: result.status === 'saved' ? 'success' : 'error', title: 'Analysis project', message: result.message });
  };
  return <Tooltip title="Save analysis project"><span className="titlebar-no-drag"><IconButton aria-label="Save analysis project" disabled={operation !== null || !available} onClick={() => void save()}><SaveIcon /></IconButton></span></Tooltip>;
}
