import { useQuery } from '@tanstack/react-query';
import { modelingApi } from '@/api/modelingApi';
import { PSD_FIT_WORKSPACE_KEY } from '@/api/modelingSession';
import type { PowerSpectrumData } from '@/api/spectrumApi';
import { captureBackendEpoch } from '@/api/backendEpoch';
import React from 'react';
import { useNavigate } from 'react-router';
import { Button, ListItemText, Menu, MenuItem } from '@mui/material';
import SendIcon from '@mui/icons-material/Send';
import { setWorkspaceFields } from '@/api/workspaceSession';
import { FUTURE_SEND_TARGETS, SendAction, UnavailableSendAction } from '@/utils/sendTo';

interface SendToMenuProps {
  actions: SendAction[];
  /** A verified stored PSD, null when the displayed spectrum has no backing record. */
  spectrum?: PowerSpectrumData | null;
  /** Destinations that do not apply to this result, shown disabled with a reason. */
  unavailable?: UnavailableSendAction[];
}

/** Open another page with this result's inputs already filled in. */
const SendToMenu: React.FC<SendToMenuProps> = ({ actions, unavailable = [], spectrum }) => {
  const navigate = useNavigate();
  const [anchor, setAnchor] = React.useState<HTMLElement | null>(null);
  const catalog = useQuery({
    queryKey: ['modeling-spectra', captureBackendEpoch().version],
    enabled: anchor !== null && !!spectrum?.name && !!spectrum.result_id,
    queryFn: modelingApi.listSpectra,
    retry: false,
    staleTime: 0,
  });
  const source = spectrum?.result_id && catalog.data?.success && !catalog.isFetching && !catalog.isError
    ? catalog.data.data?.find((row) => row.name === spectrum.name && row.result_id === spectrum.result_id &&
      row.backend_session_id === spectrum.backend_session_id)
    : undefined;
  const fit = (source?.eligible || source?.grouped_parent_id) && source.frequency_range ? {
    label: 'Fit a model',
    route: '/modeling/mle',
    fields: {
      [`${PSD_FIT_WORKSPACE_KEY}:selected`]: JSON.stringify([source.name, source.result_id, source.backend_session_id]),
      [`${PSD_FIT_WORKSPACE_KEY}:minFreq`]: String(source.frequency_range[0]),
      [`${PSD_FIT_WORKSPACE_KEY}:maxFreq`]: String(source.frequency_range[1]),
    },
  } : null;
  const disabled = [...unavailable];
  if (spectrum !== undefined && !fit) {
    disabled.push({
      label: 'Fit a model',
      reason: !spectrum ? FUTURE_SEND_TARGETS[0].reason : catalog.isFetching
        ? 'Checking fit eligibility…' : source?.reason ?? 'This spectrum could not be verified for fitting.',
    });
  }
  const send = (action: SendAction): void => {
    setWorkspaceFields(action.fields);
    setAnchor(null);
    navigate(action.route);
  };
  return (
    <>
      <Button
        size="small"
        variant="outlined"
        startIcon={<SendIcon fontSize="small" />}
        onClick={(event) => setAnchor(event.currentTarget)}
      >
        Send to
      </Button>
      <Menu anchorEl={anchor} open={anchor !== null} onClose={() => setAnchor(null)}>
        {(fit ? [...actions, fit] : actions).map((action) => (
          <MenuItem key={action.label} onClick={() => send(action)}>
            {action.label}
          </MenuItem>
        ))}
        {disabled.map((target) => (
          <MenuItem key={target.label} disabled>
            <ListItemText primary={target.label} secondary={target.reason} />
          </MenuItem>
        ))}
      </Menu>
    </>
  );
};

export default SendToMenu;
