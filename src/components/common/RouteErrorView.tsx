import React, { useEffect } from 'react';
import { Box, Button, Stack, Typography } from '@mui/material';
import HomeIcon from '@mui/icons-material/Home';
import RefreshIcon from '@mui/icons-material/Refresh';
import { isRouteErrorResponse, useNavigate, useRouteError } from 'react-router';
import type { RouteObject } from 'react-router';
import { getWorkspaceChanges } from '@/api/workspaceChanges';
import { addLog } from '@/store/logStore';

function describe(error: unknown): string {
  if (isRouteErrorResponse(error)) return `${error.status} ${error.statusText}`.trim();
  if (error instanceof Error) return error.message || error.name;
  if (typeof error === 'string') return error;
  return 'Unknown error';
}

interface RouteErrorViewProps {
  /** "page" keeps the app shell around the failed page; "app" replaces the window. */
  scope: 'page' | 'app';
}

/**
 * Shown in place of a route whose render or loader threw. Drafts live in the
 * workspace session outside React, so leaving the page loses no inputs.
 */
const RouteErrorView: React.FC<RouteErrorViewProps> = ({ scope }) => {
  const error = useRouteError();
  const navigate = useNavigate();
  const message = describe(error);

  useEffect(() => {
    if (scope !== 'app') return undefined;
    // The app-level view replaces the layout, and with it the guard that
    // NativeWorkspaceCommands keeps. Cancelling the unload sends a reload
    // through Electron's unsaved-work gate, which asks natively while no
    // renderer guard is registered.
    const beforeUnload = (event: BeforeUnloadEvent) => {
      const changes = getWorkspaceChanges();
      if (changes.dirty || changes.busy || changes.pending) {
        event.preventDefault();
        event.returnValue = '';
      }
    };
    window.addEventListener('beforeunload', beforeUnload);
    return () => window.removeEventListener('beforeunload', beforeUnload);
  }, [scope]);

  useEffect(() => {
    addLog({
      level: 'error',
      source: 'frontend',
      message: `${scope === 'page' ? 'Page' : 'Application'} error: ${message}`,
    });
  }, [error, message, scope]);

  return (
    <Box
      role="alert"
      sx={{
        display: 'flex',
        flexDirection: 'column',
        alignItems: 'center',
        justifyContent: 'center',
        minHeight: scope === 'page' ? '60vh' : '100vh',
        textAlign: 'center',
        px: 3,
      }}
    >
      <Typography variant="h5" sx={{ mb: 1 }}>
        {scope === 'page' ? 'This page stopped working' : 'Stingray Explorer stopped working'}
      </Typography>
      <Typography
        variant="body2"
        sx={{ color: 'text.secondary', mb: 1, maxWidth: 640, wordBreak: 'break-word' }}
      >
        {message}
      </Typography>
      <Typography variant="body2" sx={{ color: 'text.secondary', mb: 4, maxWidth: 640 }}>
        {scope === 'page'
          ? 'Your inputs and loaded data are kept. The details are in the log panel.'
          : 'Reloading asks first if there is unsaved work.'}
      </Typography>
      <Stack direction="row" spacing={2}>
        <Button variant="contained" startIcon={<HomeIcon />} onClick={() => navigate('/')}>
          Go to Home
        </Button>
        <Button
          variant="outlined"
          startIcon={<RefreshIcon />}
          onClick={() => window.location.reload()}
        >
          Reload window
        </Button>
      </Stack>
    </Box>
  );
};

/**
 * Group page routes under a pathless route whose error element renders inside
 * the layout's outlet, so one failing page does not take down the app shell.
 */
export function withPageErrorBoundary(children: RouteObject[]): RouteObject {
  return { errorElement: <RouteErrorView scope="page" />, children };
}

export default RouteErrorView;
