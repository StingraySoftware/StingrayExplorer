import { useWorkspaceState } from '@/api/workspaceSession';
import React, { useEffect, useRef } from 'react';
import {
  Box,
  Collapse,
  IconButton,
  Typography,
  TextField,
  Chip,
  Tooltip,
  Paper,
  Stack,
  Divider,
  InputAdornment,
} from '@mui/material';
import {
  ExpandLess,
  ExpandMore,
  Delete,
  ContentCopy,
  Search,
  Terminal,
  Error as ErrorIcon,
  Warning as WarningIcon,
  Info as InfoIcon,
  BugReport as DebugIcon,
  Code as RawIcon,
  FormatListBulleted as FormattedIcon,
} from '@mui/icons-material';
import { useShallow } from 'zustand/react/shallow';
import { useLogStore, selectFilteredLogs, LogEntry } from '@/store/logStore';
import { useBackendContext } from '@/context/BackendContext';
import { logStreamClient } from '@/api/logApi';

interface LogPanelProps {
  /** Left offset to avoid overlapping left sidebar */
  leftOffset?: number;
  /** Right offset to avoid overlapping right toolbar */
  rightOffset?: number;
}

/**
 * Format timestamp for display
 */
const formatTimestamp = (date: Date): string => {
  return date.toLocaleTimeString('en-US', {
    hour12: false,
    hour: '2-digit',
    minute: '2-digit',
    second: '2-digit',
  });
};

/**
 * Get icon for log level
 */
const getLevelIcon = (level: LogEntry['level']): React.ReactNode => {
  switch (level) {
    case 'error':
      return <ErrorIcon fontSize="small" sx={{ color: 'error.main' }} />;
    case 'warn':
      return <WarningIcon fontSize="small" sx={{ color: 'warning.main' }} />;
    case 'info':
      return <InfoIcon fontSize="small" sx={{ color: 'info.main' }} />;
    case 'debug':
      return <DebugIcon fontSize="small" sx={{ color: 'text.secondary' }} />;
    default:
      return null;
  }
};

/**
 * Get color for log level
 */
const getLevelColor = (level: LogEntry['level']): string => {
  switch (level) {
    case 'error':
      return 'error.main';
    case 'warn':
      return 'warning.main';
    case 'info':
      return 'info.main';
    case 'debug':
      return 'text.secondary';
    default:
      return 'text.primary';
  }
};

/**
 * Get color for source
 */
const getSourceColor = (source: LogEntry['source']): 'primary' | 'secondary' | 'default' => {
  switch (source) {
    case 'python':
      return 'primary';
    case 'electron':
      return 'secondary';
    case 'frontend':
      return 'default';
    default:
      return 'default';
  }
};

/**
 * Log entry row component (formatted view)
 */
const LogRow = React.memo(function LogRow({ log }: { log: LogEntry }) {
  return (
    <Box
      sx={{
        display: 'flex',
        alignItems: 'flex-start',
        gap: 1,
        py: 0.5,
        px: 1,
        fontFamily: '"JetBrains Mono", "IBM Plex Mono", monospace',
        fontSize: '0.8rem',
        '&:hover': {
          backgroundColor: 'rgba(0, 212, 170, 0.03)',
        },
      }}
    >
      <Typography
        variant="caption"
        sx={{
          fontFamily: '"JetBrains Mono", "IBM Plex Mono", monospace',
          color: 'text.secondary',
          minWidth: '70px',
          flexShrink: 0,
        }}
      >
        {formatTimestamp(log.timestamp)}
      </Typography>
      <Box sx={{ flexShrink: 0, width: 20 }}>{getLevelIcon(log.level)}</Box>
      <Chip
        label={log.source}
        size="small"
        color={getSourceColor(log.source)}
        variant="outlined"
        sx={{
          height: 18,
          fontSize: '0.65rem',
          '& .MuiChip-label': { px: 0.5 },
          flexShrink: 0,
        }}
      />
      <Typography
        variant="body2"
        sx={{
          fontFamily: '"JetBrains Mono", "IBM Plex Mono", monospace',
          color: getLevelColor(log.level),
          whiteSpace: 'pre-wrap',
          wordBreak: 'break-word',
          flex: 1,
        }}
      >
        {log.message}
      </Typography>
    </Box>
  );
});

/**
 * Format log entry as raw terminal output
 */
const formatRawLog = (log: LogEntry): string => {
  const timestamp = formatTimestamp(log.timestamp);
  const level = log.level.toUpperCase().padEnd(5);
  const source = `[${log.source}]`.padEnd(10);
  return `${timestamp} ${level} ${source} ${log.message}`;
};

/**
 * Raw log view component - shows logs exactly like terminal output
 */
const RawLogView: React.FC<{ logs: LogEntry[] }> = ({ logs }) => {
  return (
    <Box
      component="pre"
      sx={{
        m: 0,
        p: 1,
        fontFamily: '"JetBrains Mono", "IBM Plex Mono", monospace',
        fontSize: '0.8rem',
        lineHeight: 1.4,
        whiteSpace: 'pre-wrap',
        wordBreak: 'break-word',
        color: 'text.primary',
        backgroundColor: 'transparent',
      }}
    >
      {logs.map((log) => (
        <Box
          key={log.id}
          component="span"
          sx={{
            display: 'block',
            '&:hover': {
              backgroundColor: 'action.hover',
            },
          }}
        >
          {formatRawLog(log)}
        </Box>
      ))}
    </Box>
  );
};

/**
 * LogPanel component - displays logs in a collapsible panel
 */
const LogPanel: React.FC<LogPanelProps> = ({ leftOffset = 0, rightOffset = 0 }) => {
  const {
    isOpen,
    togglePanel,
    clearLogs,
    filter,
    toggleLevelFilter,
    toggleSourceFilter,
    setSearchFilter,
  } = useLogStore();

  // The filter builds a new array; compare entries so unchanged logs keep a stable snapshot.
  const logs = useLogStore(useShallow(selectFilteredLogs));
  const logsEndRef = useRef<HTMLDivElement>(null);
  const viewport = useRef<HTMLDivElement>(null);
  const pausedScrollTop = useRef(0);
  const userScrollIntent = useRef(false);
  const scrollIntentTimer = useRef<number | null>(null);
  const [autoScroll, setAutoScroll] = useWorkspaceState('$logAutoScroll', true);
  const [rawView, setRawView] = useWorkspaceState('$logRawView', false);
  const { isReady: backendReady } = useBackendContext();

  // Listen for logs from Electron main process
  useEffect(() => {
    if (typeof window !== 'undefined' && window.electronAPI) {
      // Set up the log listener first
      const unsubscribe = window.electronAPI.onLog((log) => {
        useLogStore.getState().queueLog(log);
      });

      // Signal that we're ready to receive logs (triggers flush of buffered logs)
      window.electronAPI.signalLogReady();

      return unsubscribe;
    }
  }, []);

  // Connect to Python backend log stream via SSE when backend is ready
  useEffect(() => {
    if (backendReady) {
      // Connect immediately - history replay ensures we don't miss startup logs
      logStreamClient.connect();

      return () => {
        logStreamClient.disconnect();
      };
    }
  }, [backendReady]);

  const clearScrollIntent = React.useCallback(() => {
    userScrollIntent.current = false;
    if (scrollIntentTimer.current !== null) window.clearTimeout(scrollIntentTimer.current);
    scrollIntentTimer.current = null;
  }, []);
  const noteUserScrollIntent = React.useCallback(() => {
    userScrollIntent.current = true;
    if (scrollIntentTimer.current !== null) window.clearTimeout(scrollIntentTimer.current);
    // Boundary gestures may produce no scrollend. Keep the intent bounded;
    // continuing wheel/drag/touch and scroll events renew it.
    scrollIntentTimer.current = window.setTimeout(() => {
      userScrollIntent.current = false;
      scrollIntentTimer.current = null;
    }, 250);
  }, []);
  useEffect(() => clearScrollIntent, [clearScrollIntent]);

  // Following log output is a programmatic viewport update, not an edit to
  // the saved following preference. Do not move a collapsed console.
  useEffect(() => {
    if (!isOpen) { clearScrollIntent(); return; }
    if (autoScroll && logsEndRef.current && !userScrollIntent.current) {
      clearScrollIntent();
      logsEndRef.current.scrollIntoView({ behavior: 'smooth' });
    }
  }, [logs, autoScroll, isOpen, clearScrollIntent]);

  // Browser smooth scrolling emits intermediate scroll events too. Persist
  // following changes only when a user's wheel, drag, touch or key caused it.
  const handleScroll = (e: React.UIEvent<HTMLDivElement>): void => {
    if (!userScrollIntent.current) return;
    noteUserScrollIntent();
    const element = e.currentTarget;
    const isAtBottom = element.scrollHeight - element.scrollTop - element.clientHeight < 50;
    setAutoScroll(isAtBottom);
  };

  // Copy all visible logs to clipboard
  const handleCopyLogs = (): void => {
    const logText = logs
      .map((log) => `[${formatTimestamp(log.timestamp)}] [${log.level.toUpperCase()}] [${log.source}] ${log.message}`)
      .join('\n');
    navigator.clipboard.writeText(logText);
  };

  const levelFilters: LogEntry['level'][] = ['info', 'warn', 'error', 'debug'];
  const sourceFilters: LogEntry['source'][] = ['python', 'electron', 'frontend'];

  return (
    <Paper
      elevation={4}
      sx={{
        position: 'fixed',
        bottom: 0,
        left: leftOffset,
        right: rightOffset,
        zIndex: 1200,
        borderRadius: '12px 12px 0 0',
        overflow: 'hidden',
        borderTop: '1px solid',
        borderColor: 'divider',
        transition: 'left 225ms ease-in-out, right 225ms ease-in-out',
        '&::before': {
          content: '""',
          position: 'absolute',
          top: 0,
          left: 0,
          right: 0,
          height: '1px',
          background: (theme) =>
            theme.palette.mode === 'dark'
              ? 'linear-gradient(to right, #00d4aa, #3b82f6, transparent)'
              : 'linear-gradient(to right, #0d9b7a, #2563eb, transparent)',
          opacity: 0.4,
          zIndex: 1,
        },
      }}
    >
      {/* Header */}
      <Box
        onClick={togglePanel}
        sx={{
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'space-between',
          px: 2,
          py: 1,
          backgroundColor: 'background.paper',
          borderBottom: isOpen ? 1 : 0,
          borderColor: 'divider',
          cursor: 'pointer',
          '&:hover': {
            backgroundColor: 'action.hover',
          },
        }}
      >
        <Stack direction="row" spacing={1} sx={{
          alignItems: "center"
        }}>
          <Terminal fontSize="small" />
          <Typography variant="subtitle2" sx={{ fontFamily: '"JetBrains Mono", monospace', fontSize: '0.8rem' }}>Console</Typography>
          <Chip
            label={logs.length}
            size="small"
            sx={{ height: 20, fontSize: '0.7rem' }}
          />
        </Stack>
        <IconButton size="small" aria-label="Toggle console" aria-expanded={isOpen}
          onClick={(e) => { e.stopPropagation(); togglePanel(); }}>
          {isOpen ? <ExpandMore /> : <ExpandLess />}
        </IconButton>
      </Box>

      {/* Content */}
      <Collapse
        in={isOpen}
        mountOnEnter
        unmountOnExit
        onExit={() => { pausedScrollTop.current = viewport.current?.scrollTop ?? 0; }}
        onEnter={() => {
          if (!autoScroll && viewport.current) viewport.current.scrollTop = pausedScrollTop.current;
        }}
      >
        <Box sx={{ height: 300, display: 'flex', flexDirection: 'column' }}>
          {/* Toolbar */}
          <Box
            sx={{
              display: 'flex',
              alignItems: 'center',
              gap: 1,
              px: 2,
              py: 1,
              backgroundColor: 'background.default',
              borderBottom: 1,
              borderColor: 'divider',
              flexWrap: 'wrap',
            }}
          >
            {/* Search */}
            <TextField
              size="small"
              placeholder="Filter logs..."
              value={filter.search}
              onChange={(e) => setSearchFilter(e.target.value)}
              sx={{ width: 200 }}
              slotProps={{
                htmlInput: { 'aria-label': 'Filter logs' },
                input: {
                  startAdornment: (
                    <InputAdornment position="start">
                      <Search fontSize="small" />
                    </InputAdornment>
                  ),
                  sx: { fontSize: '0.8rem', height: 32 },
                }
              }}
            />

            <Divider orientation="vertical" flexItem />

            {/* Level filters */}
            <Stack direction="row" spacing={0.5}>
              {levelFilters.map((level) => (
                <Chip
                  key={level}
                  label={level}
                  size="small"
                  variant={filter.levels.has(level) ? 'filled' : 'outlined'}
                  onClick={() => toggleLevelFilter(level)}
                  sx={{
                    height: 24,
                    fontSize: '0.7rem',
                    textTransform: 'capitalize',
                  }}
                />
              ))}
            </Stack>

            <Divider orientation="vertical" flexItem />

            {/* Source filters */}
            <Stack direction="row" spacing={0.5}>
              {sourceFilters.map((source) => (
                <Chip
                  key={source}
                  label={source}
                  size="small"
                  color={getSourceColor(source)}
                  variant={filter.sources.has(source) ? 'filled' : 'outlined'}
                  onClick={() => toggleSourceFilter(source)}
                  sx={{
                    height: 24,
                    fontSize: '0.7rem',
                    textTransform: 'capitalize',
                  }}
                />
              ))}
            </Stack>

            <Box sx={{ flex: 1 }} />

            {/* Actions */}
            <Tooltip title={rawView ? 'Switch to formatted view' : 'Switch to raw view'}>
              <IconButton size="small" onClick={() => setRawView(!rawView)}>
                {rawView ? <FormattedIcon fontSize="small" /> : <RawIcon fontSize="small" />}
              </IconButton>
            </Tooltip>
            <Tooltip title="Copy all logs">
              <IconButton size="small" onClick={handleCopyLogs}>
                <ContentCopy fontSize="small" />
              </IconButton>
            </Tooltip>
            <Tooltip title="Clear logs">
              <IconButton size="small" onClick={clearLogs}>
                <Delete fontSize="small" />
              </IconButton>
            </Tooltip>
          </Box>

          {/* Log entries */}
          <Box
            ref={viewport}
            role="region"
            aria-label="Console entries"
            tabIndex={0}
            onScroll={handleScroll}
            onScrollEnd={clearScrollIntent}
            onWheel={noteUserScrollIntent}
            onPointerDown={noteUserScrollIntent}
            onPointerMove={(event) => { if (event.buttons !== 0) noteUserScrollIntent(); }}
            onTouchStart={noteUserScrollIntent}
            onTouchMove={noteUserScrollIntent}
            onKeyDown={(event) => {
              if (['ArrowUp', 'ArrowDown', 'PageUp', 'PageDown', 'Home', 'End', ' '].includes(event.key)) noteUserScrollIntent();
            }}
            sx={{
              flex: 1,
              overflow: 'auto',
              backgroundColor: (theme) =>
                theme.palette.mode === 'dark' ? '#080c16' : '#fafbfc',
              '&::-webkit-scrollbar': {
                width: 8,
              },
              '&::-webkit-scrollbar-track': {
                backgroundColor: 'background.paper',
              },
              '&::-webkit-scrollbar-thumb': {
                backgroundColor: 'action.disabled',
                borderRadius: 4,
              },
            }}
          >
            {logs.length === 0 ? (
              <Box
                sx={{
                  display: 'flex',
                  alignItems: 'center',
                  justifyContent: 'center',
                  height: '100%',
                  color: 'text.secondary',
                }}
              >
                <Typography variant="body2">No logs to display</Typography>
              </Box>
            ) : rawView ? (
              <>
                <RawLogView logs={logs} />
                <div ref={logsEndRef} />
              </>
            ) : (
              <>
                {logs.map((log) => (
                  <LogRow key={log.id} log={log} />
                ))}
                <div ref={logsEndRef} />
              </>
            )}
          </Box>
        </Box>
      </Collapse>
    </Paper>
  );
};

export default React.memo(LogPanel);
