/**
 * File Browser Dialog for HEASARC observations
 *
 * Shows a tree view of files in an observation directory,
 * allowing users to select and download files to their local disk.
 */

import React, { useState, useEffect, useCallback } from 'react';
import {
  Dialog,
  DialogTitle,
  DialogContent,
  DialogActions,
  Button,
  Box,
  Typography,
  CircularProgress,
  Alert,
  Checkbox,
  IconButton,
  Collapse,
  LinearProgress,
  Chip,
} from '@mui/material';
import FolderIcon from '@mui/icons-material/Folder';
import FolderOpenIcon from '@mui/icons-material/FolderOpen';
import InsertDriveFileIcon from '@mui/icons-material/InsertDriveFile';
import StarIcon from '@mui/icons-material/Star';
import SettingsIcon from '@mui/icons-material/Settings';
import AttachFileIcon from '@mui/icons-material/AttachFile';
import DescriptionIcon from '@mui/icons-material/Description';
import ExpandMoreIcon from '@mui/icons-material/ExpandMore';
import ChevronRightIcon from '@mui/icons-material/ChevronRight';
import SaveAltIcon from '@mui/icons-material/SaveAlt';
import {
  archiveApi,
  FileEntry,
  FileType,
} from '@/api/archiveApi';
import { useUIStore } from '@/store/uiStore';
import { archiveDownloadNotice, useArchiveOperations } from './useArchiveOperations';
import { archiveSizeWarning, downloadGuidance, exceedsEventLimit } from './sizeLimits';

interface ObsData {
  ra?: number | null;
  dec?: number | null;
  prnb?: string;
  cycle?: number;
}

interface FileBrowserDialogProps {
  open: boolean;
  onClose: () => void;
  mission: string;
  obsid: string;
  obsTime: string;
  targetName: string;
  obsData?: ObsData;
  onDownloadComplete?: () => void;
}

interface DownloadState {
  status: 'idle' | 'downloading' | 'complete' | 'error' | 'info' | 'warning';
  message: string;
  percent: number;
  error?: string;
}

// File type to icon mapping
const getFileIcon = (fileType: FileType): React.ReactNode => {
  switch (fileType) {
    case 'event':
      return <StarIcon fontSize="small" sx={{ color: 'warning.main' }} />;
    case 'calibration':
      return <SettingsIcon fontSize="small" sx={{ color: 'info.main' }} />;
    case 'auxiliary':
      return <AttachFileIcon fontSize="small" sx={{ color: 'text.secondary' }} />;
    case 'log':
      return <DescriptionIcon fontSize="small" sx={{ color: 'text.disabled' }} />;
    default:
      return <InsertDriveFileIcon fontSize="small" sx={{ color: 'text.secondary' }} />;
  }
};

interface FileTreeItemProps {
  entry: FileEntry;
  depth: number;
  selectedFiles: Set<string>;
  selectionLocked: boolean;
  onToggleSelect: (entry: FileEntry) => void;
  expandedDirs: Set<string>;
  onToggleExpand: (path: string) => void;
}

const FileTreeItem: React.FC<FileTreeItemProps> = ({
  entry,
  depth,
  selectedFiles,
  selectionLocked,
  onToggleSelect,
  expandedDirs,
  onToggleExpand,
}) => {
  const isExpanded = expandedDirs.has(entry.full_url);
  const isSelected = selectedFiles.has(entry.full_url);

  return (
    <Box>
      <Box
        sx={{
          display: 'flex',
          alignItems: 'center',
          py: 0.5,
          pl: depth * 2,
          '&:hover': { bgcolor: 'action.hover' },
          cursor: entry.is_directory ? 'pointer' : 'default',
        }}
        onClick={() => entry.is_directory && onToggleExpand(entry.full_url)}
      >
        {/* Expand/collapse button for directories */}
        {entry.is_directory ? (
          <IconButton
            size="small"
            aria-label={`${isExpanded ? 'Collapse' : 'Expand'} ${entry.name}`}
            aria-expanded={isExpanded}
            sx={{ p: 0.25 }}
          >
            {isExpanded ? <ExpandMoreIcon fontSize="small" /> : <ChevronRightIcon fontSize="small" />}
          </IconButton>
        ) : (
          <Box sx={{ width: 24 }} />
        )}

        {/* Checkbox for files only */}
        {!entry.is_directory && (
          <Checkbox
            size="small"
            checked={isSelected}
            disabled={selectionLocked}
            onChange={() => onToggleSelect(entry)}
            onClick={(e) => e.stopPropagation()}
            slotProps={{ input: { 'aria-label': `Select ${entry.name}` } }}
            sx={{ p: 0.25 }}
          />
        )}

        {/* Icon */}
        <Box sx={{ mx: 0.5, display: 'flex', alignItems: 'center' }}>
          {entry.is_directory ? (
            isExpanded ? (
              <FolderOpenIcon fontSize="small" sx={{ color: 'primary.main' }} />
            ) : (
              <FolderIcon fontSize="small" sx={{ color: 'primary.main' }} />
            )
          ) : (
            getFileIcon(entry.file_type)
          )}
        </Box>

        {/* File name */}
        <Typography
          variant="body2"
          sx={{
            flex: 1,
            fontFamily: 'monospace',
            fontSize: '0.85rem',
            fontWeight: entry.file_type === 'event' ? 'bold' : 'normal',
          }}
        >
          {entry.name}
        </Typography>

        {/* File type chip for event files */}
        {entry.file_type === 'event' && (
          <Chip
            label="Event"
            size="small"
            color="warning"
            sx={{ mx: 1, height: 20, '& .MuiChip-label': { px: 1, fontSize: '0.7rem' } }}
          />
        )}

        {/* File size */}
        {!entry.is_directory && entry.size_display && (
          <Typography
            variant="caption"
            sx={{
              color: "text.secondary",
              minWidth: 80,
              textAlign: 'right'
            }}>
            {entry.size_display}
          </Typography>
        )}
      </Box>

      {/* Children */}
      {entry.is_directory && entry.children && (
        <Collapse in={isExpanded}>
          {entry.children.map((child) => (
            <FileTreeItem
              key={child.full_url}
              entry={child}
              depth={depth + 1}
              selectedFiles={selectedFiles}
              selectionLocked={selectionLocked}
              onToggleSelect={onToggleSelect}
              expandedDirs={expandedDirs}
              onToggleExpand={onToggleExpand}
            />
          ))}
        </Collapse>
      )}
    </Box>
  );
};

const FileBrowserDialog: React.FC<FileBrowserDialogProps> = ({
  open,
  onClose,
  mission,
  obsid,
  obsTime,
  targetName,
  obsData,
  onDownloadComplete,
}) => {
  const { addNotification } = useUIStore();

  // Loading and data state
  const [loading, setLoading] = useState<boolean>(true);
  const [error, setError] = useState<string | null>(null);
  const [files, setFiles] = useState<FileEntry[]>([]);
  const [baseUrl, setBaseUrl] = useState<string>('');

  // Selection state
  const [selectedFiles, setSelectedFiles] = useState<Set<string>>(new Set());
  const [expandedDirs, setExpandedDirs] = useState<Set<string>>(new Set());

  // Download state
  const [downloadState, setDownloadState] = useState<DownloadState>({
    status: 'idle',
    message: '',
    percent: 0,
  });
  const {
    operationId: operationIdRef, controller: operationControllerRef, invalidate, beginListing,
  } = useArchiveOperations();

  const loadFiles = useCallback(async (): Promise<void> => {
    const { id: listing, signal } = beginListing();
    setLoading(true);
    setError(null);
    setFiles([]);
    setBaseUrl('');
    setSelectedFiles(new Set());
    setExpandedDirs(new Set());
    setDownloadState({ status: 'idle', message: '', percent: 0 });

    try {
      const response = await archiveApi.listObservationFiles({
        mission,
        obsid,
        obs_time: obsTime,
        obs_data: obsData,
        recursive: true,
        max_depth: 3,
      }, signal);

      if (listing !== operationIdRef.current) return;
      if (response.success && response.data) {
        setFiles(response.data.files);
        setBaseUrl(response.data.base_url);

        // Auto-expand directories with event files and auto-select first event file
        const dirsToExpand = new Set<string>();
        let firstEventFileUrl: string | null = null;

        const findEventFiles = (entries: FileEntry[], parentUrl: string): void => {
          for (const entry of entries) {
            if (entry.is_directory && entry.children) {
              const hasEventFile = entry.children.some(
                (c) => c.file_type === 'event' || c.is_directory
              );
              if (hasEventFile) {
                dirsToExpand.add(entry.full_url);
              }
              findEventFiles(entry.children, entry.full_url);
            } else if (entry.file_type === 'event' && !firstEventFileUrl) {
              firstEventFileUrl = entry.full_url;
              dirsToExpand.add(parentUrl);
            }
          }
        };

        findEventFiles(response.data.files, response.data.base_url);
        setExpandedDirs(dirsToExpand);

        if (firstEventFileUrl) {
          setSelectedFiles(new Set([firstEventFileUrl]));
        }
      } else {
        setError(response.message || 'Failed to list files');
      }
    } catch (err) {
      if (listing !== operationIdRef.current) return;
      setError(err instanceof Error ? err.message : 'Failed to list files');
    } finally {
      if (listing === operationIdRef.current) {
        operationControllerRef.current = null;
        setLoading(false);
      }
    }
  }, [mission, obsid, obsTime, obsData, beginListing, operationIdRef, operationControllerRef]);

  // Load files when dialog opens
  useEffect(() => {
    if (open) {
      // eslint-disable-next-line react-hooks/set-state-in-effect -- loadFiles must reset the listing in the same step that invalidates and aborts the previous download, or a late progress update could survive the reset.
      void loadFiles();
    } else {
      invalidate();
    }
  }, [open, loadFiles, invalidate]);

  const handleToggleSelect = useCallback((entry: FileEntry): void => {
    if (operationControllerRef.current) return;
    // A native picker for the previous file may still be open.
    operationIdRef.current += 1;
    setDownloadState((previous) => previous.status === 'downloading'
      ? previous
      : { status: 'idle', message: '', percent: 0 });
    setSelectedFiles((prev) => {
      const next = new Set(prev);
      if (next.has(entry.full_url)) {
        next.delete(entry.full_url);
      } else {
        next.add(entry.full_url);
      }
      return next;
    });
  }, [operationIdRef, operationControllerRef]);

  const handleToggleExpand = useCallback((path: string): void => {
    setExpandedDirs((prev) => {
      const next = new Set(prev);
      if (next.has(path)) {
        next.delete(path);
      } else {
        next.add(path);
      }
      return next;
    });
  }, []);

  // Get selected file info
  const getSelectedFileInfo = (): { url: string; name: string; size: number } | null => {
    const findFile = (entries: FileEntry[]): FileEntry | null => {
      for (const entry of entries) {
        if (selectedFiles.has(entry.full_url) && !entry.is_directory) {
          return entry;
        }
        if (entry.is_directory && entry.children) {
          const found = findFile(entry.children);
          if (found) return found;
        }
      }
      return null;
    };

    const file = findFile(files);
    if (file) {
      return {
        url: file.full_url,
        name: file.name,
        size: file.size_bytes || 0,
      };
    }
    return null;
  };

  // Calculate selected files info for display
  const getSelectedFilesInfo = (): { count: number; totalSize: number; hasEventFile: boolean } => {
    let count = 0;
    let totalSize = 0;
    let hasEventFile = false;

    const checkFiles = (entries: FileEntry[]): void => {
      for (const entry of entries) {
        if (entry.is_directory && entry.children) {
          checkFiles(entry.children);
        } else if (selectedFiles.has(entry.full_url)) {
          count++;
          if (entry.size_bytes) totalSize += entry.size_bytes;
          if (entry.file_type === 'event') hasEventFile = true;
        }
      }
    };

    checkFiles(files);
    return { count, totalSize, hasEventFile };
  };

  const selectedInfo = getSelectedFilesInfo();
  const sizeWarning = selectedInfo.count === 1 && downloadState.status === 'idle'
    ? archiveSizeWarning(selectedInfo.totalSize)
    : null;

  const formatTotalSize = (bytes: number): string => {
    if (bytes < 1024) return `${bytes} B`;
    if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
    if (bytes < 1024 * 1024 * 1024) return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
    return `${(bytes / (1024 * 1024 * 1024)).toFixed(1)} GB`;
  };

  // Handle an authenticated, policy-bounded backend download to a granted destination.
  const handleDownload = async (): Promise<void> => {
    const fileInfo = getSelectedFileInfo();
    if (!fileInfo) {
      addNotification({
        type: 'warning',
        title: 'No File Selected',
        message: 'Please select a file to download',
      });
      return;
    }

    // Ask user where to save the file
    if (!window.electronAPI?.saveGrantedFile) {
      addNotification({
        type: 'error',
        title: 'Secure Save Unavailable',
        message: 'Restart the desktop application before downloading archive files.',
      });
      return;
    }
    const selectionOperationId = ++operationIdRef.current;
    let destination: { path: string; grant: string } | null;
    try {
      destination = await window.electronAPI.saveGrantedFile({
        title: 'Save Downloaded File',
        defaultPath: fileInfo.name,
        filters: [
          { name: 'FITS Files', extensions: ['fits', 'fits.gz', 'evt', 'evt.gz'] },
          { name: 'All Files', extensions: ['*'] },
        ],
      });
    } catch {
      if (operationIdRef.current !== selectionOperationId) {
        return;
      }
      addNotification({
        type: 'error',
        title: 'Secure Save Failed',
        message: 'Could not authorize the selected destination. Please try again.',
      });
      return;
    }

    if (
      !destination ||
      !open ||
      operationIdRef.current !== selectionOperationId
    ) {
      return; // User cancelled
    }

    setDownloadState({
      status: 'downloading',
      message: 'Starting download...',
      percent: 0,
    });

    const abortController = new AbortController();
    const operationId = operationIdRef.current + 1;
    operationIdRef.current = operationId;
    operationControllerRef.current = abortController;

    let receivedTerminalEvent = false;
    try {
      for await (const event of archiveApi.downloadToDiskSSE({
        url: fileInfo.url,
        destination_path: destination.path,
        destination_grant: destination.grant,
        signal: abortController.signal,
      })) {
        if (operationIdRef.current !== operationId) {
          break;
        }
        if (event.type === 'progress') {
          if (abortController.signal.aborted) continue;
          const { bytes_downloaded, total_bytes, percent } = event;
          if (total_bytes > 0) {
            setDownloadState({
              status: 'downloading',
              message: `Downloading: ${percent.toFixed(1)}% (${formatTotalSize(bytes_downloaded)} / ${formatTotalSize(total_bytes)})`,
              percent,
            });
          } else {
            setDownloadState({
              status: 'downloading',
              message: `Downloading: ${formatTotalSize(bytes_downloaded)}`,
              percent: 0,
            });
          }
        } else if (event.type === 'complete') {
          receivedTerminalEvent = true;
          const guidance = downloadGuidance(event.size_bytes);
          const tooLarge = exceedsEventLimit(event.size_bytes);
          setDownloadState({
            status: 'complete',
            message: `Downloaded ${event.file_name} (${formatTotalSize(event.size_bytes)})` +
              (tooLarge ? ` ${guidance}` : ''),
            percent: 100,
          });

          addNotification({
            type: tooLarge ? 'warning' : 'success',
            title: 'Download Complete',
            message: guidance,
          });

          if (event.warnings.length > 0) {
            addNotification({
              type: 'warning',
              title: 'Cleanup Warning',
              message: event.warnings.join(' '),
            });
          }
          onDownloadComplete?.();
          break;
        } else if (event.type === 'error') {
          receivedTerminalEvent = true;
          throw new Error(event.error);
        }
      }
      if (operationIdRef.current !== operationId) {
        return;
      }
      if (!receivedTerminalEvent) {
        throw new Error('Download ended before completion was confirmed');
      }
    } catch (err) {
      if (operationIdRef.current !== operationId) {
        return;
      }
      const notice = archiveDownloadNotice(err, abortController.signal, receivedTerminalEvent);
      setDownloadState({
        status: notice.type,
        message: notice.message,
        percent: 0,
        error: notice.type === 'error' ? notice.message : undefined,
      });
      addNotification(notice);
    } finally {
      if (operationControllerRef.current === abortController) {
        operationControllerRef.current = null;
      }
    }
  };

  const handleCloseOrCancel = (): void => {
    if (downloadState.status === 'downloading') {
      operationControllerRef.current?.abort();
      setDownloadState((current) => ({
        ...current,
        message: 'Cancelling download...',
      }));
      return;
    }
    invalidate();
    onClose();
  };

  const isDownloading = downloadState.status === 'downloading';

  return (
    <Dialog
      open={open}
      onClose={isDownloading ? undefined : handleCloseOrCancel}
      maxWidth="md"
      fullWidth
      slotProps={{
        paper: { sx: { minHeight: 500 } }
      }}
    >
      <DialogTitle>
        <Box component="span" sx={{ display: 'flex', alignItems: 'center', gap: 1 }}>
          <FolderOpenIcon color="primary" />
          <Box component="span">
            <Typography component="span" variant="h6">
              Browse Files: {mission} Observation {obsid}
            </Typography>
            <Typography component="span" variant="body2" sx={{
              display: "block",
              color: "text.secondary"
            }}>
              Target: {targetName}
            </Typography>
          </Box>
        </Box>
      </DialogTitle>

      <DialogContent dividers>
        {loading ? (
          <Box sx={{ display: 'flex', flexDirection: 'column', alignItems: 'center', py: 4 }}>
            <CircularProgress />
            <Typography variant="body2" sx={{ mt: 2 }}>
              Loading file list...
            </Typography>
          </Box>
        ) : error ? (
          <Alert
            severity="error"
            action={<Button color="inherit" onClick={() => void loadFiles()}>Retry</Button>}
            sx={{ mb: 2 }}
          >
            {error}
          </Alert>
        ) : (
          <>
            {/* Base URL display */}
            <Typography
              variant="caption"
              sx={{
                color: "text.secondary",
                display: 'block',
                mb: 1,
                fontFamily: 'monospace'
              }}>
              {baseUrl}
            </Typography>

            {/* File tree */}
            <Box
              sx={{
                border: 1,
                borderColor: 'divider',
                borderRadius: 1,
                maxHeight: 300,
                overflow: 'auto',
                bgcolor: 'background.default',
              }}
            >
              {files.length === 0 ? (
                <Typography
                  variant="body2"
                  sx={{
                    color: "text.secondary",
                    p: 2
                  }}>
                  No files found in this observation directory.
                </Typography>
              ) : (
                files.map((entry) => (
                  <FileTreeItem
                    key={entry.full_url}
                    entry={entry}
                    depth={0}
                    selectedFiles={selectedFiles}
                    selectionLocked={isDownloading}
                    onToggleSelect={handleToggleSelect}
                    expandedDirs={expandedDirs}
                    onToggleExpand={handleToggleExpand}
                  />
                ))
              )}
            </Box>

            {/* Selection info */}
            <Box sx={{ mt: 2, display: 'flex', alignItems: 'center', gap: 2 }}>
              <Typography variant="body2">
                Selected: {selectedInfo.count} file{selectedInfo.count !== 1 ? 's' : ''}
                {selectedInfo.totalSize > 0 && ` (${formatTotalSize(selectedInfo.totalSize)})`}
              </Typography>
              {selectedInfo.hasEventFile && (
                <Chip
                  icon={<StarIcon />}
                  label="Event file"
                  size="small"
                  color="warning"
                />
              )}
            </Box>

            {sizeWarning && <Alert severity="warning" sx={{ mt: 2 }}>{sizeWarning}</Alert>}

            {/* Download progress/status */}
            {downloadState.status !== 'idle' && (
              <Box sx={{ mt: 2 }}>
                {downloadState.status === 'error' || downloadState.status === 'info' || downloadState.status === 'warning' ? (
                  <Alert severity={downloadState.status}>{downloadState.message}</Alert>
                ) : downloadState.status === 'complete' ? (
                  <Alert severity="success">{downloadState.message}</Alert>
                ) : (
                  <>
                    <Box sx={{ display: 'flex', alignItems: 'center', mb: 1 }}>
                      <CircularProgress size={16} sx={{ mr: 1 }} />
                      <Typography variant="body2">{downloadState.message}</Typography>
                    </Box>
                    <LinearProgress
                      variant={downloadState.percent > 0 ? 'determinate' : 'indeterminate'}
                      value={downloadState.percent}
                      sx={{ height: 8, borderRadius: 1 }}
                    />
                  </>
                )}
              </Box>
            )}

            {/* Hint */}
            <Typography
              variant="caption"
              sx={{
                color: "text.secondary",
                display: 'block',
                mt: 2
              }}>
              Select a file and click "Download" to save it locally.
              Use "Local File" for supported event files. Downloads can be up to 20 GiB.
              Event files must fit the 8 GiB input and decoding limits to load.
            </Typography>
          </>
        )}
      </DialogContent>

      <DialogActions sx={{ px: 3, py: 2 }}>
        <Button onClick={handleCloseOrCancel}>
          {isDownloading ? 'Cancel Download' : 'Close'}
        </Button>
        <Button
          variant="contained"
          startIcon={isDownloading ? <CircularProgress size={18} /> : <SaveAltIcon />}
          onClick={handleDownload}
          disabled={loading || !!error || selectedInfo.count !== 1 || isDownloading}
        >
          {isDownloading ? 'Downloading...' : 'Download'}
        </Button>
      </DialogActions>
    </Dialog>
  );
};

export default FileBrowserDialog;
