import { onWorkspaceRestored, useWorkspaceState } from '@/api/workspaceSession';
import React, { useState, useEffect, useEffectEvent, useCallback, useRef } from 'react';
import { useLocation, useNavigate } from 'react-router';
import {
  Box,
  Typography,
  Paper,
  Button,
  Grid,
  Card,
  CardContent,
  TextField,
  Select,
  MenuItem,
  FormControl,
  InputLabel,
  Alert,
  CircularProgress,
  List,
  ListItem,
  ListItemText,
  ListItemSecondaryAction,
  IconButton,
  Chip,
  Divider,
  Tooltip,
  Dialog,
  DialogTitle,
  DialogContent,
  DialogActions,
  Table,
  TableBody,
  TableCell,
  TableContainer,
  TableHead,
  TableRow,
  Collapse,
  LinearProgress,
  FormControlLabel,
  Checkbox,
  Tabs,
  Tab,
  Radio,
  RadioGroup,
} from '@mui/material';
import UploadFileIcon from '@mui/icons-material/UploadFile';
import CloudUploadIcon from '@mui/icons-material/CloudUpload';
import FolderOpenIcon from '@mui/icons-material/FolderOpen';
import DeleteIcon from '@mui/icons-material/Delete';
import RefreshIcon from '@mui/icons-material/Refresh';
import InfoIcon from '@mui/icons-material/Info';
import CloseIcon from '@mui/icons-material/Close';
import LinkIcon from '@mui/icons-material/Link';
import ExpandMoreIcon from '@mui/icons-material/ExpandMore';
import ExpandLessIcon from '@mui/icons-material/ExpandLess';
import SettingsIcon from '@mui/icons-material/Settings';
import WarningAmberIcon from '@mui/icons-material/WarningAmber';
import CheckCircleIcon from '@mui/icons-material/CheckCircle';
import ErrorIcon from '@mui/icons-material/Error';
import SaveIcon from '@mui/icons-material/Save';
import ClearAllIcon from '@mui/icons-material/ClearAll';
import HistoryIcon from '@mui/icons-material/History';
import VisibilityIcon from '@mui/icons-material/Visibility';
import MemoryIcon from '@mui/icons-material/Memory';
import PrecisionManufacturingIcon from '@mui/icons-material/PrecisionManufacturing';
import BoltIcon from '@mui/icons-material/Bolt';
import AccessTimeIcon from '@mui/icons-material/AccessTime';
import NumbersIcon from '@mui/icons-material/Numbers';
import QueryStatsIcon from '@mui/icons-material/QueryStats';
import PublicIcon from '@mui/icons-material/Public';
import {
  dataApi,
  EventListSummary,
  EventListInfo,
  FileSizeInfo,
  EventListFullPreview,
  FileMetadata,
  BatchSizeResult,
  ValidationIssue,
  type EventInputFormat,
} from '@/api/dataApi';
import { ioApi, type UtilityExportFormat } from '@/api/ioApi';
import { jobApi } from '@/api/jobApi';
import type { BatchFileConfig, TimeOrigin } from '@/types/job';
import TimeOriginField from './TimeOriginField';
import { detectFormatFromExtension, selectedDraft, withoutSelected, type PerFileUiConfig } from './fileDrafts';
import DerivedEventListsPanel, { describeLineage } from '@/components/analysis/DerivedEventListsPanel';
import type { GrantedFileSelection } from '@/components/utilities/GrantedFileField';
import { batchFileOverLimit, exceedsEventLimit, exportRowWarning, recommendPartialLoading } from './sizeLimits';
import { describeFileTiming, describeRowRequest, previewDefaults, suggestedWindow } from './filePreview';
import { partialInput, partialKeys, partialWindowError, usePartialInput, type PartialWindow } from './partialWindow';
import HeasarcBrowserPanel from './HeasarcBrowserPanel';
import EnergyCalibration from '@/components/analysis/EnergyCalibration';
import LightcurveFilePanel from './LightcurveFilePanel';
import ShowChartIcon from '@mui/icons-material/ShowChart';
import { apiClient } from '@/api/client';
import { useUIStore } from '@/store/uiStore';
import { useJobStore } from '@/store/jobStore';
import { captureBackendEpoch, isBackendEpochCurrent, subscribeBackendEpoch } from '@/api/backendEpoch';

type AlertSeverity = 'success' | 'error' | 'warning' | 'info';

interface AlertState {
  open: boolean;
  message: string;
  severity: AlertSeverity;
}

// localStorage persistence for last loaded files
const LAST_LOADED_FILES_KEY = 'lastLoadedFiles';

export interface LastLoadedFilesData {
  files: string[];
  fileNames: Record<string, string>;
  timestamp: number;
}

const EVENT_FILE_FILTERS = [
  {
    name: 'FITS / OGIP Event Files',
    extensions: ['fits', 'fit', 'fts', 'evt', 'gz', 'fits.gz', 'fit.gz', 'fts.gz', 'evt.gz'],
  },
  { name: 'HDF5 Event Files', extensions: ['hdf5', 'h5'] },
  { name: 'ECSV Event Files', extensions: ['ecsv'] },
];

const RMF_FILE_FILTERS = [
  { name: 'Response Matrix Files', extensions: ['rmf', 'rsp'] },
  { name: 'FITS Files', extensions: ['fits', 'fit'] },
];

const TIMING_PRECISION_HELP = 'Request extended timing precision where supported. The reader and platform determine the precision. On Apple silicon, long double has the same precision as float64.';
const READER_CHECKS_HELP = 'Request fewer checks from readers that support this option. Explorer still checks event order, good time intervals and data quality.';

const requestedColumns = (names?: string[]): string[] | undefined => {
  const columns = names?.map((name) => name.trim()).filter(Boolean);
  return columns?.length ? columns : undefined;
};

type LegacySaveFormat = Extract<UtilityExportFormat, 'hdf5' | 'ecsv'>;

export const saveLastLoadedFiles = (
  files: GrantedFileSelection[],
  names: Record<string, string>
): void => {
  const data: LastLoadedFilesData = {
    files: files.map((file) => file.path),
    fileNames: names,
    timestamp: Date.now(),
  };
  localStorage.setItem(LAST_LOADED_FILES_KEY, JSON.stringify(data));
};

export const getLastLoadedFiles = (): LastLoadedFilesData | null => {
  const saved = localStorage.getItem(LAST_LOADED_FILES_KEY);
  if (!saved) return null;
  try {
    const parsed: unknown = JSON.parse(saved);
    if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) return null;
    const record = parsed as Record<string, unknown>;
    if (!Array.isArray(record.files)) return null;
    const files = record.files.filter(
      (file): file is string =>
        typeof file === 'string' && file.length > 0 && file.length <= 4096 && !/[\0\r\n]/.test(file)
    );
    const rawNames =
      record.fileNames && typeof record.fileNames === 'object' && !Array.isArray(record.fileNames)
        ? (record.fileNames as Record<string, unknown>)
        : {};
    const fileNames = Object.fromEntries(
      files.flatMap((file) => {
        const name = rawNames[file];
        return typeof name === 'string' && name.length <= 256 ? [[file, name]] : [];
      })
    );
    return {
      files,
      fileNames,
      timestamp:
        typeof record.timestamp === 'number' && Number.isFinite(record.timestamp)
          ? record.timestamp
          : 0,
    };
  } catch {
    return null;
  }
};

export { detectFormatFromExtension };

export const validateRemoteSourceUrl = (value: string): string | null => {
  try {
    const parsed = new URL(value);
    return parsed.protocol === 'https:'
      ? null
      : 'Only HTTPS URLs are supported for remote event files.';
  } catch {
    return 'Please enter a valid HTTPS URL.';
  }
};

export const mergeGrantedSelections = (
  current: GrantedFileSelection[],
  incoming: GrantedFileSelection[]
): { merged: GrantedFileSelection[]; added: GrantedFileSelection[] } => {
  const incomingByPath = new Map(incoming.map((selection) => [selection.path, selection]));
  const uniqueIncoming = [...incomingByPath.values()];
  const currentPaths = new Set(current.map((selection) => selection.path));
  const merged = current.map((selection) => incomingByPath.get(selection.path) ?? selection);
  const added = uniqueIncoming.filter((selection) => !currentPaths.has(selection.path));
  return { merged: [...merged, ...added], added };
};

const DataIngestionPage: React.FC = () => {
  const location = useLocation();
  const navigate = useNavigate();
  const mounted = useRef(true);
  const nativeDialogRequest = useRef(0);
  const selectionRevision = useRef(0);
  const sizeRequest = useRef(0);
  const metadataRequest = useRef<AbortController | null>(null);
  const rmfDialogRequest = useRef(0);
  const perFileRmfRequests = useRef(new Map<string, number>());
  const eventListsRequest = useRef(0);
  const loadRequest = useRef(0);
  const urlRequest = useRef(0);
  const urlDraft = useRef(0);
  const consumedNativeImports = useRef(new Set<string>());
  const selectionEpoch = useRef(captureBackendEpoch());
  // Global notification store
  const { addNotification } = useUIStore();

  // Job store for watching job completions and refreshing data

  // Form state - Local File (batch mode)
  const [selectedFiles, setSelectedFiles] = useState<GrantedFileSelection[]>([]);
  const selectedFilesRef = useRef<GrantedFileSelection[]>([]);
  const [fileNames, setFileNames] = useState<Record<string, string>>({});
  const [fileFormat, setFileFormat] = useWorkspaceState<EventInputFormat>('DataIngestion/index.tsx:fileFormat:1', 'ogip');
  const automaticFormat = useRef(true);
  const [isLoading, setIsLoading] = useState<boolean>(false);

  // Batch file settings mode
  const [useSameSettings, setUseSameSettings] = useWorkspaceState<boolean>('DataIngestion/index.tsx:useSameSettings:2', true);
  const [perFileConfigs, setPerFileConfigs] = useWorkspaceState<Record<string, PerFileUiConfig>>('DataIngestion:perFileConfigs', {});
  const [perFileRmfSelections, setPerFileRmfSelections] = useState<
    Record<string, GrantedFileSelection | undefined>
  >({});
  const [expandedFileSettings, setExpandedFileSettings] = useWorkspaceState<Record<string, boolean>>('DataIngestion/index.tsx:expandedFileSettings:3', {});

  // Batch size info
  const [batchSizeInfo, setBatchSizeInfo] = useState<BatchSizeResult | null>(null);
  const [batchSizeSelectionPaths, setBatchSizeSelectionPaths] = useState<string[]>([]);
  const [isCheckingBatchSize, setIsCheckingBatchSize] = useState<boolean>(false);

  // Batch loading progress - kept for potential future use but not used with job queue
  const [_batchProgress, _setBatchProgress] = useState<{
    loading: boolean;
    total: number;
    completed: number;
  } | null>(null);
  // Note: batchResult removed - job queue handles results in sidebar

  // Advanced options state
  const [showAdvancedOptions, setShowAdvancedOptions] = useWorkspaceState<boolean>('DataIngestion/index.tsx:showAdvancedOptions:4', false);
  const [rmfSelection, setRmfSelection] = useState<GrantedFileSelection | null>(null);
  const [additionalColumns, setAdditionalColumns] = useWorkspaceState<string>('DataIngestion/index.tsx:additionalColumns:5', '');
  const [fileSizeInfo, setFileSizeInfo] = useState<FileSizeInfo | null>(null);
  const [isCheckingFileSize, setIsCheckingFileSize] = useState<boolean>(false);

  // Notes/Comments for the data
  const [eventNotes, setEventNotes] = useWorkspaceState<string>('DataIngestion/index.tsx:eventNotes:8', '');


  // Advanced loading options
  const [highPrecision, setHighPrecision] = useWorkspaceState<boolean>('DataIngestion/index.tsx:highPrecision:9', false);
  const [skipChecks, setSkipChecks] = useWorkspaceState<boolean>('DataIngestion/index.tsx:skipChecks:10', false);

  // True lazy loading options
  const [useTrueLazyLoading, setUseTrueLazyLoading] = useWorkspaceState<boolean>('DataIngestion:useTrueLazyLoading', false);
  const [trueLazyMode, setTrueLazyMode] = useWorkspaceState<'time_range' | 'event_count'>('DataIngestion/index.tsx:trueLazyMode:11', 'time_range');
  const [timeRangeStart, setTimeRangeStart] = usePartialInput(partialKeys.start, 0);
  const [timeRangeEnd, setTimeRangeEnd] = usePartialInput(partialKeys.end, 100);
  const [timeOrigin, setTimeOrigin] = useWorkspaceState<TimeOrigin>('DataIngestion:timeOrigin', 'auto');
  const [scanAllTimes, setScanAllTimes] = useWorkspaceState('DataIngestion:scanAllTimes', false);
  const [eventCountStart, setEventCountStart] = usePartialInput(partialKeys.index, 0);
  const [eventCount, setEventCount] = usePartialInput(partialKeys.count, 10000);
  const [fileMetadata, setFileMetadata] = useState<FileMetadata | null>(null);
  const [isLoadingMetadata, setIsLoadingMetadata] = useState<boolean>(false);
  const cancelMetadata = useCallback(() => {
    metadataRequest.current?.abort();
    metadataRequest.current = null;
    setIsLoadingMetadata(false);
  }, []);

  // Tab state for data input method
  const [dataInputTab, setDataInputTab] = useWorkspaceState<number>('DataIngestion/index.tsx:dataInputTab:16', 0);

  // Form state - URL Loading
  const [urlInput, setUrlInput] = useState<string>('');
  const [urlEventListName, setUrlEventListName] = useWorkspaceState<string>('DataIngestion/index.tsx:urlEventListName:17', '');
  const [urlFormat, setUrlFormat] = useWorkspaceState<EventInputFormat>('DataIngestion/index.tsx:urlFormat:18', 'ogip');
  const [isLoadingUrl, setIsLoadingUrl] = useState<boolean>(false);
  // Note: urlDownloadProgress removed - job queue handles progress in sidebar

  // Loaded data state
  const [loadedEventLists, setLoadedEventLists] = useState<EventListSummary[]>([]);
  const [catalogError, setCatalogError] = useState(false);
  // The mount effect below starts the first refresh immediately
  const [isRefreshing, setIsRefreshing] = useState<boolean>(true);

  // Alert state (local page alert)
  const [alert, setAlert] = useState<AlertState>({
    open: false,
    message: '',
    severity: 'info',
  });

  const detailsRequest = useRef(0);
  const previewRequest = useRef(0);
  // Details dialog state
  const [detailsOpen, setDetailsOpen] = useState<boolean>(false);
  const [detailsLoading, setDetailsLoading] = useState<boolean>(false);
  const [selectedEventListDetails, setSelectedEventListDetails] = useState<EventListInfo | null>(null);

  // Full preview dialog state
  const [fullPreviewOpen, setFullPreviewOpen] = useState<boolean>(false);
  const [fullPreviewLoading, setFullPreviewLoading] = useState<boolean>(false);
  const [fullPreviewData, setFullPreviewData] = useState<EventListFullPreview | null>(null);
  const [previewTabValue, setPreviewTabValue] = useWorkspaceState<number>('DataIngestion/index.tsx:previewTabValue:20', 0);

  // Save format dialog state
  const [saveFormatDialogOpen, setSaveFormatDialogOpen] = useState<boolean>(false);
  const [saveEventListName, setSaveEventListName] = useWorkspaceState<string>('DataIngestion/index.tsx:saveEventListName:21', '');
  const [selectedSaveFormat, setSelectedSaveFormat] = useWorkspaceState<LegacySaveFormat>('DataIngestion/index.tsx:selectedSaveFormat:22', 'hdf5');
  const [availableSaveFormats, setAvailableSaveFormats] = useState<LegacySaveFormat[]>([]);
  const [hdf5UnavailableReason, setHdf5UnavailableReason] = useState<string | null>(null);
  const [saveFormatsLoadingName, setSaveFormatsLoadingName] = useState<string | null>(null);
  const saveFormatsRequestIdRef = useRef(0);
  const [saveDatasetId, setSaveDatasetId] = useState<string>();

  // Last loaded files state (for restore functionality)
  // Read the last loaded files once on mount
  const [hasLastLoadedFiles, setHasLastLoadedFiles] = useState<boolean>(() => {
    const lastLoaded = getLastLoadedFiles();
    return lastLoaded !== null && lastLoaded.files.length > 0;
  });
  const [lastLoadedHints, setLastLoadedHints] = useState<string[]>(
    () => getLastLoadedFiles()?.files ?? []
  );

  useEffect(() => {
    mounted.current = true;
    const invalidateTransfers = () => {
      // Retire outstanding callbacks synchronously, before React remounts the
      // workbench. A late picker or size response must not edit the new draft.
      nativeDialogRequest.current += 1;
      selectionRevision.current += 1;
      sizeRequest.current += 1;
      rmfDialogRequest.current += 1;
      perFileRmfRequests.current.clear();
      loadRequest.current += 1;
      cancelMetadata();
      setFileMetadata(null);
      detailsRequest.current += 1;
      previewRequest.current += 1;
      setDetailsOpen(false);
      setFullPreviewOpen(false);
      setSelectedEventListDetails(null);
      setFullPreviewData(null);
      urlRequest.current += 1;
      setIsLoadingUrl(false);
      saveFormatsRequestIdRef.current += 1;
      setSaveFormatsLoadingName(null);
      setSaveFormatDialogOpen(false);
      setSaveDatasetId(undefined);
    };
    const unsubscribe = subscribeBackendEpoch(invalidateTransfers);
    const stopRestore = onWorkspaceRestored(invalidateTransfers);
    return () => {
      unsubscribe();
      stopRestore();
      mounted.current = false;
      urlRequest.current += 1;
      saveFormatsRequestIdRef.current += 1;
      nativeDialogRequest.current += 1;
      selectionRevision.current += 1;
      sizeRequest.current += 1;
      metadataRequest.current?.abort();
      metadataRequest.current = null;
      rmfDialogRequest.current += 1;
      eventListsRequest.current += 1;
      loadRequest.current += 1;
    };
  }, [cancelMetadata]);

  // Fetch loaded event lists on mount and after operations. The result is
  // applied from promise callbacks so the mount effect sets no state synchronously.
  const applyEventLists = useCallback((): Promise<void> => {
    const request = ++eventListsRequest.current;
    const epoch = captureBackendEpoch();
    const current = () => mounted.current && request === eventListsRequest.current &&
      isBackendEpochCurrent(epoch);
    return apiClient
    // Ensure we have the correct port
    .getPort()
    .then(() => current() ? dataApi.listEventLists() : null)
    .then((response) => {
      if (!current()) return;
      if (response?.success && response.data) {
        setLoadedEventLists(response.data);
        setCatalogError(false);
      } else {
        setCatalogError(true);
      }
    })
    .catch((error: unknown) => {
      if (current()) {
        setCatalogError(true);
        console.error('Failed to fetch event lists:', error);
      }
    })
    .finally(() => {
      if (current()) setIsRefreshing(false);
    });
  }, []);

  const fetchEventLists = useCallback(async (): Promise<void> => {
    setIsRefreshing(true);
    await applyEventLists();
  }, [applyEventLists]);

  useEffect(() => {
    // This page keeps its own catalog outside the query cache. Reopening a
    // project can leave the route mounted, even with no saved workspace path.
    const resetCatalog = () => {
      eventListsRequest.current += 1;
      setLoadedEventLists([]);
      setCatalogError(false);
      setIsRefreshing(true);
      if (captureBackendEpoch().isReady) void applyEventLists();
    };
    const stopRestore = onWorkspaceRestored(resetCatalog);
    const unsubscribe = subscribeBackendEpoch(resetCatalog);
    if (captureBackendEpoch().isReady) void applyEventLists();
    return () => {
      stopRestore();
      unsubscribe();
    };
  }, [applyEventLists]);

  // Refresh event list when jobs complete
  useEffect(() => useJobStore.subscribe((state, previous) => {
    if (state.jobs === previous.jobs) return;
    // A previous successful load remains in history during every subsequent
    // analysis update. Refresh once when a new load reaches completion.
    const loadCompleted = Object.entries(state.jobs).some(
      ([id, job]) =>
        job.status === 'completed' && previous.jobs[id]?.status !== 'completed' &&
        (job.type === 'load_event_list' || job.type === 'load_batch' || job.type === 'load_from_url')
    );

    if (loadCompleted) {
      // Refresh the event list to show newly loaded data
      void fetchEventLists();
    }
  }), [fetchEventLists]);

  // Show alert helper - sends all alerts to the global notification center
  const showAlert = (message: string, severity: AlertSeverity, title?: string): void => {
    // Map severity to notification type
    const typeMap: Record<AlertSeverity, 'success' | 'error' | 'warning' | 'info'> = {
      success: 'success',
      error: 'error',
      warning: 'warning',
      info: 'info',
    };
    const defaultTitles: Record<AlertSeverity, string> = {
      success: 'Success',
      error: 'Error',
      warning: 'Warning',
      info: 'Info',
    };

    addNotification({
      type: typeMap[severity],
      title: title || defaultTitles[severity],
      message,
    });

    // Clear any existing local alert
    setAlert({ open: false, message: '', severity: 'info' });
  };

  // Check file size when file is selected (single file)
  const checkFileSize = async (file: GrantedFileSelection): Promise<void> => {
    const request = ++sizeRequest.current;
    const revision = selectionRevision.current;
    const epoch = captureBackendEpoch();
    const current = () => mounted.current && request === sizeRequest.current &&
      revision === selectionRevision.current && isBackendEpochCurrent(epoch);
    setIsCheckingFileSize(true);
    try {
      await apiClient.getPort();
      if (!current()) return;
      const response = await dataApi.checkFileSize({
        file_path: file.path,
        file_grant: file.grant,
      });
      if (!current()) return;
      if (response.success && response.data) {
        setFileSizeInfo(response.data);
        // Auto-enable lazy loading if recommended for large files
        if (recommendPartialLoading(response.data) && !useTrueLazyLoading) {
          setUseTrueLazyLoading(true);
        }
      }
    } catch (error) {
      if (!current()) return;
      console.error('Failed to check file size:', error);
      setFileSizeInfo(null);
    } finally {
      if (current()) setIsCheckingFileSize(false);
    }
  };

  // Check batch file sizes when multiple files are selected
  const checkBatchFileSize = async (files: GrantedFileSelection[]): Promise<void> => {
    if (files.length === 0) return;

    const request = ++sizeRequest.current;
    const revision = selectionRevision.current;
    const epoch = captureBackendEpoch();
    const current = () => mounted.current && request === sizeRequest.current &&
      revision === selectionRevision.current && isBackendEpochCurrent(epoch);
    setIsCheckingBatchSize(true);
    try {
      await apiClient.getPort();
      if (!current()) return;
      const response = await dataApi.checkBatchFileSize(
        files.map((file) => ({ file_path: file.path, file_grant: file.grant }))
      );
      if (!current()) return;
      if (response.success && response.data) {
        setBatchSizeInfo(response.data);
        setBatchSizeSelectionPaths(files.map((file) => file.path));
        // Keep the RAM safeguard for loadable members of a mixed batch.
        if (response.data.recommend_partial_loading && !useTrueLazyLoading &&
            !response.data.files.every(batchFileOverLimit)) {
          setUseTrueLazyLoading(true);
        }
      } else {
        setBatchSizeInfo(null);
        setBatchSizeSelectionPaths([]);
      }
    } catch (error) {
      if (!current()) return;
      console.error('Failed to check batch file sizes:', error);
      setBatchSizeInfo(null);
      setBatchSizeSelectionPaths([]);
    } finally {
      if (current()) setIsCheckingBatchSize(false);
    }
  };

  // Fetch file metadata for true lazy loading (uses first selected file as reference)
  const previewTiming = fileMetadata && describeFileTiming(fileMetadata);
  const suggested = fileMetadata && suggestedWindow(fileMetadata, timeOrigin);
  const changeTimeOrigin = (origin: TimeOrigin): void => {
    cancelMetadata();
    setTimeOrigin(origin);
    if (!fileMetadata) return;
    const { times } = previewDefaults(fileMetadata, undefined, origin);
    if (times) {
      setTimeRangeStart(times[0], 'automatic');
      setTimeRangeEnd(times[1], 'automatic');
    }
  };
  const fetchFileMetadata = async (): Promise<void> => {
    if (selectedFiles.length === 0) {
      showAlert('Please select a file first', 'warning');
      return;
    }

    if (!isBackendEpochCurrent(selectionEpoch.current)) {
      showAlert('Select the files again after the backend changes.', 'warning');
      return;
    }
    metadataRequest.current?.abort();
    const request = new AbortController();
    metadataRequest.current = request;
    const revision = selectionRevision.current;
    const epoch = captureBackendEpoch();
    const source = selectedFiles[0];
    const current = () => mounted.current && request === metadataRequest.current &&
      revision === selectionRevision.current && isBackendEpochCurrent(epoch);
    setIsLoadingMetadata(true);
    try {
      await apiClient.getPort();
      if (!current()) return;
      // Use first file for metadata preview
      const response = await dataApi.getFileMetadata({
        file_path: source.path,
        file_grant: source.grant,
        fmt: fileFormat,
      }, request.signal);
      if (!current()) return;
      if (response.success && response.data) {
        setFileMetadata(response.data);
        const { times, count } = previewDefaults(response.data, request.signal, timeOrigin);
        if (times) {
          setTimeRangeStart(times[0], 'automatic');
          setTimeRangeEnd(times[1], 'automatic');
        }
        if (count) setEventCount(count, 'automatic');
        const summary = describeFileTiming(response.data).message;
        const message = selectedFiles.length > 1
          ? `First file has ${summary} Settings apply to all files.`
          : summary;
        showAlert(message, 'success', 'File Metadata');
      } else {
        showAlert(response.message || 'Failed to fetch file metadata', 'error', 'Metadata Error');
      }
    } catch (error) {
      if (!current()) return;
      console.error('Failed to fetch file metadata:', error);
      showAlert('Failed to fetch file metadata', 'error', 'Metadata Error');
    } finally {
      if (current()) {
        metadataRequest.current = null;
        setIsLoadingMetadata(false);
      }
    }
  };

  const invalidateSelectionDetails = (): void => {
    selectionRevision.current += 1;
    sizeRequest.current += 1;
    cancelMetadata();
    setFileSizeInfo(null);
    setBatchSizeInfo(null);
    setBatchSizeSelectionPaths([]);
    setFileMetadata(null);
    setIsCheckingFileSize(false);
    setIsCheckingBatchSize(false);
  };

  const changeFileFormat = (format: EventInputFormat): void => {
    cancelMetadata();
    setFileMetadata(null);
    setFileFormat(format);
  };

  const addGrantedFiles = (
    files: GrantedFileSelection[],
    preferredNames: Record<string, string> = {}
  ): void => {
    const previousAuthorityIsCurrent = isBackendEpochCurrent(selectionEpoch.current);
    const { merged: mergedFiles, added: newFiles } = mergeGrantedSelections(
      previousAuthorityIsCurrent ? selectedFilesRef.current : [],
      files
    );
    const wasEmpty = !previousAuthorityIsCurrent || selectedFilesRef.current.length === 0;
    invalidateSelectionDetails();
    if (!previousAuthorityIsCurrent) {
      rmfDialogRequest.current += 1;
      setRmfSelection(null);
      setPerFileRmfSelections({});
    }
    selectionEpoch.current = captureBackendEpoch();
    selectedFilesRef.current = mergedFiles;
    setSelectedFiles(mergedFiles);

    const drafts = Object.fromEntries(newFiles.map(({ path }) => [path, selectedDraft(path, perFileConfigs)]));
    if (newFiles.length > 0 && wasEmpty) {
      const first = newFiles[0].path;
      const savedFormat = drafts[first].sharedFormat;
      automaticFormat.current = !savedFormat;
      changeFileFormat(savedFormat ?? detectFormatFromExtension(first));
    }

    setFileNames((previous) => {
      const mergedNames = previousAuthorityIsCurrent ? { ...previous } : {};
      newFiles.forEach((file) => {
        const savedName = drafts[file.path].draftName;
        if (savedName !== undefined) {
          mergedNames[file.path] = savedName;
          return;
        }
        const filename = file.path.split(/[\\/]/).pop() || 'event_list';
        const fallbackName = filename.split('.')[0] || 'event_list';
        const preferredName = preferredNames[file.path]?.trim();
        const baseName = preferredName || fallbackName;
        let uniqueName = baseName;
        let counter = 1;
        while (Object.values(mergedNames).includes(uniqueName)) {
          uniqueName = `${baseName}_${counter}`;
          counter++;
        }
        mergedNames[file.path] = uniqueName;
      });
      return mergedNames;
    });

    setPerFileConfigs(previous => ({ ...previous, ...drafts }));

    if (mergedFiles.length > 1) {
      void checkBatchFileSize(mergedFiles);
      setFileSizeInfo(null);
    } else if (mergedFiles.length === 1) {
      void checkFileSize(mergedFiles[0]);
      setBatchSizeInfo(null);
      setBatchSizeSelectionPaths([]);
    }
  };

  // Handle file selection via Electron dialog (supports multiple files).
  const handleBrowseFiles = async (): Promise<void> => {
    const request = ++nativeDialogRequest.current;
    const revision = selectionRevision.current;
    const epoch = captureBackendEpoch();
    const current = () => mounted.current && request === nativeDialogRequest.current &&
      revision === selectionRevision.current && isBackendEpochCurrent(epoch);
    if (!epoch.isReady) {
      showAlert('Wait for the backend to reconnect before selecting files.', 'warning');
      return;
    }
    if (!window.electronAPI?.openGrantedFile) {
      showAlert('Granted file dialog not available (Electron API not found)', 'error');
      return;
    }

    try {
      const files = await window.electronAPI.openGrantedFile({
        title: 'Select Event List Files',
        filters: EVENT_FILE_FILTERS,
        multiple: true,
      });
      if (current() && files?.length) addGrantedFiles(files);
    } catch (error) {
      if (!current()) return;
      const detail = error instanceof Error ? error.message : String(error);
      showAlert(`Could not open the granted file dialog: ${detail}`, 'error');
    }
  };

  const browseFilesFromMenu = useEffectEvent(() => {
    setDataInputTab(0);
    void handleBrowseFiles();
  });
  const nativeImportRequest = typeof location.state?.nativeImportRequest === 'string'
    ? location.state.nativeImportRequest as string
    : null;
  useEffect(() => {
    if (!nativeImportRequest) return;
    let active = true;
    // Strict Mode replays effects before this microtask. Only the surviving
    // effect consumes the intent and opens one operating-system dialog.
    queueMicrotask(() => {
      if (!active || consumedNativeImports.current.has(nativeImportRequest)) return;
      consumedNativeImports.current.add(nativeImportRequest);
      const nextState = { ...location.state };
      delete nextState.nativeImportRequest;
      void navigate(
        { pathname: location.pathname, search: location.search, hash: location.hash },
        { replace: true, state: Object.keys(nextState).length ? nextState : null }
      );
      browseFilesFromMenu();
    });
    return () => { active = false; };
  }, [nativeImportRequest, location.state, location.pathname, location.search, location.hash, navigate]);

  // Remove a file from the selection
  const handleRemoveFile = (filePath: string): void => {
    invalidateSelectionDetails();
    const newFiles = selectedFilesRef.current.filter((file) => file.path !== filePath);
    if (automaticFormat.current && newFiles.length && selectedFilesRef.current[0]?.path === filePath) {
      changeFileFormat(detectFormatFromExtension(newFiles[0].path));
    }
    selectedFilesRef.current = newFiles;
    setSelectedFiles(newFiles);

    // Update file names
    const newNames = { ...fileNames };
    delete newNames[filePath];
    setFileNames(newNames);

    // Update per-file configs
    setPerFileConfigs(previous => withoutSelected(previous, [filePath]));
    setExpandedFileSettings(previous => withoutSelected(previous, [filePath]));

    setPerFileRmfSelections((previous) => {
      const updated = { ...previous };
      delete updated[filePath];
      return updated;
    });

    // Re-check sizes
    if (newFiles.length > 1) {
      checkBatchFileSize(newFiles);
      setFileSizeInfo(null);
    } else if (newFiles.length === 1) {
      checkFileSize(newFiles[0]);
      setBatchSizeInfo(null);
      setBatchSizeSelectionPaths([]);
    } else {
      setFileSizeInfo(null);
      setBatchSizeInfo(null);
      setBatchSizeSelectionPaths([]);
    }
  };

  const discardSelectedDrafts = (): void => {
    const paths = selectedFiles.map(file => file.path);
    setPerFileConfigs(previous => withoutSelected(previous, paths));
    setExpandedFileSettings(previous => withoutSelected(previous, paths));
  };

  // Clear all selected files
  const handleClearSelection = (): void => {
    invalidateSelectionDetails();
    selectedFilesRef.current = [];
    setSelectedFiles([]);
    setFileNames({});
    discardSelectedDrafts();
    setPerFileRmfSelections({});
    setBatchSizeInfo(null);
    setBatchSizeSelectionPaths([]);
    setFileSizeInfo(null);
    // Batch result cleared (job queue handles results)
  };

  // Historical paths are display hints only. A fresh native selection creates new grants.
  const handleRestoreLastFiles = async (): Promise<void> => {
    const request = ++nativeDialogRequest.current;
    const revision = selectionRevision.current;
    const epoch = captureBackendEpoch();
    const current = () => mounted.current && request === nativeDialogRequest.current &&
      revision === selectionRevision.current && isBackendEpochCurrent(epoch);
    if (!epoch.isReady) {
      showAlert('Wait for the backend to reconnect before selecting files.', 'warning');
      return;
    }
    const lastLoaded = getLastLoadedFiles();
    if (!lastLoaded || lastLoaded.files.length === 0) {
      showAlert('No previously loaded files found', 'info');
      return;
    }

    if (!window.electronAPI?.openGrantedFile) {
      showAlert('Granted file dialog not available (Electron API not found)', 'error');
      return;
    }

    try {
      const files = await window.electronAPI.openGrantedFile({
        title: 'Reselect previously loaded Event List files',
        filters: EVENT_FILE_FILTERS,
        multiple: true,
      });
      if (!current() || !files?.length) return;
      addGrantedFiles(files, lastLoaded.fileNames);
      showAlert(
        `Granted ${files.length} freshly selected file${files.length === 1 ? '' : 's'}.`,
        'success'
      );
    } catch (error) {
      if (!current()) return;
      const detail = error instanceof Error ? error.message : String(error);
      showAlert(`Could not reselect previous files: ${detail}`, 'error');
    }
  };

  // Update file name
  const handleFileNameChange = (filePath: string, newName: string): void => {
    handlePerFileConfigChange(filePath, { draftName: newName });
    setFileNames((prev) => ({
      ...prev,
      [filePath]: newName,
    }));
  };

  // Update per-file config
  const handlePerFileConfigChange = (
    filePath: string,
    updates: PerFileUiConfig
  ): void => {
    setPerFileConfigs((prev) => ({
      ...prev,
      [filePath]: {
        ...prev[filePath],
        ...updates,
      },
    }));
  };

  // Toggle per-file settings expansion
  const toggleFileSettings = (filePath: string): void => {
    setExpandedFileSettings((prev) => ({
      ...prev,
      [filePath]: !prev[filePath],
    }));
  };

  // Handle RMF file selection
  const handleBrowseRmfFile = async (): Promise<void> => {
    const request = ++rmfDialogRequest.current;
    const revision = selectionRevision.current;
    const epoch = captureBackendEpoch();
    const current = () => mounted.current && request === rmfDialogRequest.current &&
      revision === selectionRevision.current && isBackendEpochCurrent(epoch);
    if (!window.electronAPI?.openGrantedFile) {
      showAlert('Granted file dialog not available (Electron API not found)', 'error');
      return;
    }

    try {
      const files = await window.electronAPI.openGrantedFile({
        title: 'Select RMF (Response Matrix) File',
        filters: RMF_FILE_FILTERS,
        multiple: false,
      });
      if (current() && files?.length) setRmfSelection(files[0]);
    } catch (error) {
      if (!current()) return;
      const detail = error instanceof Error ? error.message : String(error);
      showAlert(`Could not open the granted RMF dialog: ${detail}`, 'error');
    }
  };

  // Handle per-file RMF file browsing
  const handleBrowsePerFileRmf = async (filePath: string): Promise<void> => {
    const request = (perFileRmfRequests.current.get(filePath) ?? 0) + 1;
    perFileRmfRequests.current.set(filePath, request);
    const revision = selectionRevision.current;
    const epoch = captureBackendEpoch();
    const current = () => mounted.current &&
      request === perFileRmfRequests.current.get(filePath) &&
      revision === selectionRevision.current && isBackendEpochCurrent(epoch) &&
      selectedFilesRef.current.some((file) => file.path === filePath);
    if (!window.electronAPI?.openGrantedFile) {
      showAlert('Granted file dialog not available (Electron API not found)', 'error');
      return;
    }

    try {
      const files = await window.electronAPI.openGrantedFile({
        title: 'Select RMF (Response Matrix) File',
        filters: RMF_FILE_FILTERS,
        multiple: false,
      });
      if (current() && files?.length) {
        setPerFileRmfSelections((previous) => ({
          ...previous,
          [filePath]: files[0],
        }));
      }
    } catch (error) {
      if (!current()) return;
      const detail = error instanceof Error ? error.message : String(error);
      showAlert(`Could not open the granted RMF dialog: ${detail}`, 'error');
    }
  };

  const clearRmfSelection = (): void => {
    rmfDialogRequest.current += 1;
    setRmfSelection(null);
  };

  const clearPerFileRmf = (filePath: string): void => {
    perFileRmfRequests.current.set(filePath, (perFileRmfRequests.current.get(filePath) ?? 0) + 1);
    setPerFileRmfSelections((previous) => ({ ...previous, [filePath]: undefined }));
  };

  const sharedWindow: PartialWindow = {
    use_partial_loading: useTrueLazyLoading, partial_mode: trueLazyMode,
    time_origin: timeOrigin, time_range_start: timeRangeStart, time_range_end: timeRangeEnd,
    event_start_index: eventCountStart, event_count: eventCount,
  };
  const totalRows = selectedFiles.length === 1 ? fileMetadata?.total_events : undefined;
  const sharedError = partialWindowError(sharedWindow, totalRows,
    selectedFiles.length === 1 ? fileMetadata?.gti_count : undefined);
  const individualError = !useSameSettings && selectedFiles.map((file, index) => {
    const error = partialWindowError(perFileConfigs[file.path] ?? {});
    return error && `File ${index + 1} — ${error}`;
  }).find(Boolean);
  const invalidIndex = selectedFiles.findIndex(file => perFileConfigs[file.path]?.invalidDraft);
  const selectionError = invalidIndex >= 0
    ? `File ${invalidIndex + 1} has invalid saved settings. Remove it and select it again to start with defaults.`
    : useSameSettings ? sharedError : individualError;

  // Handle loading files (single or batch) - submits background jobs
  const handleLoadFile = async (): Promise<void> => {
    if (!isBackendEpochCurrent(selectionEpoch.current)) {
      handleClearSelection();
      setRmfSelection(null);
      showAlert('Select the files again after the backend changes.', 'warning');
      return;
    }
    if (selectedFiles.length === 0) {
      showAlert('Please select a file first', 'warning');
      return;
    }

    if (selectionError) {
      showAlert(selectionError, 'warning');
      return;
    }

    // Validate names
    const names = selectedFiles.map(file => fileNames[file.path]?.trim());
    const emptyNames = selectedFiles.filter((file) => !fileNames[file.path]?.trim());
    if (emptyNames.length > 0) {
      showAlert('Please provide names for all selected files', 'warning');
      return;
    }

    // Check for duplicate names
    const uniqueNames = new Set(names);
    if (uniqueNames.size !== names.length) {
      showAlert('File names must be unique', 'warning');
      return;
    }

    const request = ++loadRequest.current;
    const epoch = captureBackendEpoch();
    const revision = selectionRevision.current;
    const current = () => mounted.current && request === loadRequest.current &&
      isBackendEpochCurrent(epoch);
    const currentSelection = () => current() && revision === selectionRevision.current;
    setIsLoading(true);
    // Batch result cleared (job queue handles results)
    setAlert({ open: false, message: '', severity: 'info' });

    try {
      await apiClient.getPort();
      if (!currentSelection()) return;

      // Parse additional columns if provided (for shared settings)
      const additionalColumnsArray = requestedColumns(additionalColumns.split(','));

      // File count determines the endpoint, not which settings are active.
      const buildFileConfig = (file: GrantedFileSelection): BatchFileConfig => {
        const perFile = perFileConfigs[file.path] || {};
        const selection = useSameSettings ? sharedWindow : perFile;
        const partial = !!selection.use_partial_loading;
        const mode = selection.partial_mode || 'time_range';
        const byTime = partial && mode === 'time_range';
        const byCount = partial && mode === 'event_count';
        const config: BatchFileConfig = {
          file_path: file.path,
          file_grant: file.grant,
          name: fileNames[file.path].trim(),
          fmt: useSameSettings ? fileFormat : (perFile.fmt || detectFormatFromExtension(file.path)),
          additional_columns: useSameSettings ? additionalColumnsArray : requestedColumns(perFile.additional_columns),
          high_precision: useSameSettings ? highPrecision : !!perFile.high_precision,
          skip_checks: useSameSettings ? skipChecks : !!perFile.skip_checks,
          notes: (useSameSettings ? eventNotes : perFile.notes)?.trim() || undefined,
          use_partial_loading: partial,
          partial_mode: mode,
          time_range_start: byTime ? Number(selection.time_range_start ?? 0) : undefined,
          time_range_end: byTime ? Number(selection.time_range_end ?? 100) : undefined,
          scan_all_times: byTime && (useSameSettings ? scanAllTimes : !!perFile.scan_all_times),
          ...(byTime && selection.time_origin && selection.time_origin !== 'auto'
            ? { time_origin: selection.time_origin } : {}),
          event_start_index: byCount ? Number(selection.event_start_index ?? 0) : undefined,
          event_count: byCount ? Number(selection.event_count ?? 10000) : undefined,
        };
        // Shared batch response files travel once, at the batch level.
        const rmf = useSameSettings
          ? (selectedFiles.length === 1 ? rmfSelection : null)
          : perFileRmfSelections[file.path];
        return rmf ? { ...config, rmf_file: rmf.path, rmf_grant: rmf.grant } : config;
      };

      if (selectedFiles.length === 1) {
        const response = await jobApi.submitLoadJob(buildFileConfig(selectedFiles[0]));

        if (!currentSelection()) return;
        if (response.success && response.data) {
          showAlert(
            `Job submitted: ${response.data.display_name}. Check sidebar for progress.`,
            'info',
            'Job Submitted'
          );
          // Save files to localStorage before clearing form
          saveLastLoadedFiles(selectedFiles, fileNames);
          setHasLastLoadedFiles(true);
          setLastLoadedHints(selectedFiles.map((file) => file.path));
          resetForm();
        } else {
          showAlert(response.message || 'Failed to submit load job', 'error', 'Job Submit Failed');
        }
      } else {
        // Multiple files: submit a batch load job
        const fileConfigs = selectedFiles.map(buildFileConfig);
        const first = fileConfigs[0];
        const batchParams = {
          files: fileConfigs,
          use_same_settings: useSameSettings,
          ...(useSameSettings && {
            shared_fmt: first.fmt,
            shared_additional_columns: first.additional_columns,
            shared_high_precision: first.high_precision,
            shared_skip_checks: first.skip_checks,
            shared_use_partial_loading: first.use_partial_loading,
            shared_partial_mode: first.partial_mode,
            ...(first.time_origin ? { shared_time_origin: first.time_origin } : {}),
            shared_time_range_start: first.time_range_start,
            shared_time_range_end: first.time_range_end,
            shared_event_start_index: first.event_start_index,
            shared_event_count: first.event_count,
          }),
        };
        const response = await jobApi.submitBatchJob(
          useSameSettings && rmfSelection
            ? {
                ...batchParams,
                shared_rmf_file: rmfSelection.path,
                shared_rmf_grant: rmfSelection.grant,
              }
            : batchParams
        );

        if (!currentSelection()) return;
        if (response.success && response.data) {
          showAlert(
            `Batch job submitted: ${selectedFiles.length} files. Check sidebar for progress.`,
            'info',
            'Batch Job Submitted'
          );
          // Save files to localStorage and clear form
          saveLastLoadedFiles(selectedFiles, fileNames);
          setHasLastLoadedFiles(true);
          setLastLoadedHints(selectedFiles.map((file) => file.path));
          resetForm();
        } else {
          showAlert(response.message || 'Failed to submit batch job', 'error', 'Batch Job Submit Failed');
        }
      }
    } catch (error) {
      if (!currentSelection()) return;
      const errorMessage = error instanceof Error ? error.message : 'Unknown error occurred';
      showAlert(`Error: ${errorMessage}`, 'error', 'Job Submit Error');
    } finally {
      if (current()) setIsLoading(false);
    }
  };

  // Reset form after successful load
  const resetForm = (): void => {
    invalidateSelectionDetails();
    selectedFilesRef.current = [];
    rmfDialogRequest.current += 1;
    setSelectedFiles([]);
    setFileNames({});
    discardSelectedDrafts();
    setPerFileRmfSelections({});
    setRmfSelection(null);
    setAdditionalColumns('');
    setEventNotes('');
    setFileSizeInfo(null);
    setBatchSizeInfo(null);
    setBatchSizeSelectionPaths([]);
    setFileMetadata(null);
    setUseTrueLazyLoading(false);
    setHighPrecision(false);
    setSkipChecks(false);
    setTimeRangeStart(0, 'automatic');
    setTimeRangeEnd(100, 'automatic');
    setTimeOrigin('auto');
    setScanAllTimes(false);
    setEventCountStart(0, 'automatic');
    setEventCount(10000, 'automatic');
    // Batch result cleared (job queue handles results)
  };

  // Handle deleting an event list
  const handleDeleteEventList = async (name: string, datasetId?: string): Promise<void> => {
    try {
      await apiClient.getPort();
      const response = await dataApi.deleteEventList(name, datasetId);

      if (response.success) {
        showAlert(`Event List '${name}' deleted`, 'success', 'Data Deleted');
        await fetchEventLists();
      } else {
        showAlert(response.message || 'Failed to delete Event List', 'error', 'Delete Failed');
      }
    } catch (error) {
      const errorMessage = error instanceof Error ? error.message : 'Unknown error';
      showAlert(`Error: ${errorMessage}`, 'error', 'Delete Error');
    }
  };

  // Discover verified export capabilities before opening the format dialog.
  const handleSaveEventList = async (name: string, datasetId?: string): Promise<void> => {
    const requestId = ++saveFormatsRequestIdRef.current;
    setSaveFormatsLoadingName(name);
    try {
      const response = await ioApi.listExportableObjects();
      if (requestId !== saveFormatsRequestIdRef.current) return;

      const eventList = response.data?.objects.find(
        (object) => object.object_type === 'event_list' && object.name === name
      );
      if (datasetId && eventList?.result_id && datasetId !== eventList.result_id) {
        showAlert('The event list was replaced. Refresh and choose the intended observation.', 'error', 'Export Unavailable');
        return;
      }
      const formats = (eventList?.formats ?? []).filter(
        (format): format is LegacySaveFormat =>
          (format === 'hdf5' || format === 'ecsv') &&
          Boolean(response.data?.format_allowlist.includes(format)) &&
          Boolean(response.data?.capability_matrix?.event_list?.[format]?.supported)
      );
      if (!response.success || !eventList?.exportable || formats.length === 0) {
        showAlert(
          eventList?.reason || response.message || 'No verified export format is available.',
          'error',
          'Export Unavailable'
        );
        return;
      }

      setSaveEventListName(name);
      setSaveDatasetId(datasetId ?? eventList.result_id);
      setAvailableSaveFormats(formats);
      setHdf5UnavailableReason(
        formats.includes('hdf5')
          ? null
          : eventList.format_reasons?.hdf5 ||
              response.data?.capability_matrix?.event_list?.hdf5?.notes ||
              response.data?.excluded_formats.hdf5 ||
              'HDF5 is unavailable in this runtime.'
      );
      setSelectedSaveFormat(formats.includes('hdf5') ? 'hdf5' : formats[0]);
      setSaveFormatDialogOpen(true);
    } catch (error) {
      if (requestId !== saveFormatsRequestIdRef.current) return;
      const detail = error instanceof Error ? error.message : String(error);
      showAlert(`Could not determine export capabilities: ${detail}`, 'error');
    } finally {
      if (requestId === saveFormatsRequestIdRef.current) {
        setSaveFormatsLoadingName(null);
      }
    }
  };

  // Export through a native write grant after a verified format is selected.
  const handleConfirmSave = async (): Promise<void> => {
    const requestId = ++saveFormatsRequestIdRef.current;
    const epoch = captureBackendEpoch();
    const current = () => requestId === saveFormatsRequestIdRef.current && isBackendEpochCurrent(epoch);
    setSaveFormatDialogOpen(false);

    if (!window.electronAPI?.saveGrantedFile) {
      showAlert('Granted save dialog not available (Electron API not found)', 'error');
      return;
    }

    const filterMap: Record<LegacySaveFormat, { name: string; extensions: string[] }> = {
      hdf5: { name: 'HDF5 Files', extensions: ['hdf5'] },
      ecsv: { name: 'ECSV Files', extensions: ['ecsv'] },
    };
    const filter = filterMap[selectedSaveFormat];

    try {
      const destination = await window.electronAPI.saveGrantedFile({
        title: `Export Event List: ${saveEventListName}`,
        defaultPath: `${saveEventListName}.${selectedSaveFormat}`,
        filters: [filter],
      });
      if (!destination || !current()) return;

      const response = await ioApi.exportObject({
        object_type: 'event_list',
        object_name: saveEventListName,
        ...(saveDatasetId ? { expected_result_id: saveDatasetId } : {}),
        format: selectedSaveFormat,
        destination_path: destination.path,
        destination_grant: destination.grant,
      });

      if (!current()) return;
      if (response.success) {
        showAlert(
          `Event List '${saveEventListName}' exported to ${destination.path}`,
          'success',
          'Data Exported'
        );
      } else {
        showAlert(response.message || 'Failed to export Event List', 'error', 'Export Failed');
      }
    } catch (error) {
      if (!current()) return;
      const errorMessage = error instanceof Error ? error.message : 'Unknown error';
      showAlert(`Error: ${errorMessage}`, 'error', 'Export Error');
    }
  };

  // Handle clearing all event lists
  const handleClearAll = async (): Promise<void> => {
    if (loadedEventLists.length === 0) {
      showAlert('No event lists to clear', 'warning');
      return;
    }

    try {
      await apiClient.getPort();
      const response = await dataApi.clearAllEventLists();

      if (response.success) {
        showAlert(response.message || 'All event lists cleared', 'success', 'Data Cleared');
        await fetchEventLists();
      } else {
        showAlert(response.message || 'Failed to clear event lists', 'error', 'Clear Failed');
      }
    } catch (error) {
      const errorMessage = error instanceof Error ? error.message : 'Unknown error';
      showAlert(`Error: ${errorMessage}`, 'error', 'Clear Error');
    }
  };

  // Handle loading from URL - submits a background job
  const handleLoadFromUrl = async (): Promise<void> => {
    if (!urlInput.trim()) {
      showAlert('Please enter a URL', 'warning');
      return;
    }

    if (!urlEventListName.trim()) {
      showAlert('Please provide a name for the Event List', 'warning');
      return;
    }

    const urlValidationError = validateRemoteSourceUrl(urlInput.trim());
    if (urlValidationError) {
      showAlert(urlValidationError, 'warning');
      return;
    }

    const request = ++urlRequest.current;
    const draft = urlDraft.current;
    const epoch = captureBackendEpoch();
    const current = () => mounted.current && request === urlRequest.current &&
      isBackendEpochCurrent(epoch);
    setIsLoadingUrl(true);
    setAlert({ open: false, message: '', severity: 'info' });

    try {
      await apiClient.getPort();
      if (!current()) return;

      // Submit URL download job
      const response = await jobApi.submitUrlJob({
        url: urlInput.trim(),
        name: urlEventListName.trim(),
        fmt: urlFormat,
        high_precision: highPrecision,
        skip_checks: skipChecks,
      });

      if (!current()) return;
      if (response.success && response.data) {
        showAlert(
          `URL download job submitted: ${response.data.display_name}. Check sidebar for progress.`,
          'info',
          'Job Submitted'
        );
        // A newer draft may already describe a different observation.
        if (urlDraft.current === draft) {
          setUrlInput('');
          setUrlEventListName('');
        }
      } else {
        showAlert(response.message || 'Failed to submit URL job', 'error', 'Job Submit Failed');
      }
    } catch (error) {
      if (!current()) return;
      const errorMessage = error instanceof Error ? error.message : 'Unknown error occurred';
      showAlert(`Error: ${errorMessage}`, 'error', 'URL Job Submit Error');
    } finally {
      if (mounted.current && request === urlRequest.current) setIsLoadingUrl(false);
    }
  };

  // Handle viewing event list details
  const handleViewDetails = async (name: string, datasetId?: string): Promise<void> => {
    const request = ++detailsRequest.current;
    const current = () => mounted.current && request === detailsRequest.current;
    setDetailsLoading(true);
    setDetailsOpen(true);

    try {
      await apiClient.getPort();
      if (!current()) return;
      const response = await dataApi.getEventListInfo(name, datasetId);
      if (!current()) return;

      if (response.success && response.data) {
        setSelectedEventListDetails(response.data);
      } else {
        showAlert(response.message || 'Failed to fetch details', 'error', 'Details Error');
        setDetailsOpen(false);
      }
    } catch (error) {
      if (!current()) return;
      const errorMessage = error instanceof Error ? error.message : 'Unknown error';
      showAlert(`Error: ${errorMessage}`, 'error', 'Details Error');
      setDetailsOpen(false);
    } finally {
      if (current()) setDetailsLoading(false);
    }
  };

  // Close details dialog
  const handleCloseDetails = (): void => {
    detailsRequest.current += 1;
    setDetailsOpen(false);
    setSelectedEventListDetails(null);
  };

  // Handle viewing full preview of event list
  const handleViewFullPreview = async (name: string, datasetId?: string): Promise<void> => {
    const request = ++previewRequest.current;
    const current = () => mounted.current && request === previewRequest.current;
    setFullPreviewLoading(true);
    setFullPreviewOpen(true);
    setPreviewTabValue(0);

    try {
      await apiClient.getPort();
      if (!current()) return;
      const response = await dataApi.getEventListFullPreview(name, 10, datasetId);
      if (!current()) return;

      if (response.success && response.data) {
        setFullPreviewData(response.data);
      } else {
        showAlert(response.message || 'Failed to fetch full preview', 'error', 'Preview Error');
        setFullPreviewOpen(false);
      }
    } catch (error) {
      if (!current()) return;
      const errorMessage = error instanceof Error ? error.message : 'Unknown error';
      showAlert(`Error: ${errorMessage}`, 'error', 'Preview Error');
      setFullPreviewOpen(false);
    } finally {
      if (current()) setFullPreviewLoading(false);
    }
  };

  // Close full preview dialog
  const handleCloseFullPreview = (): void => {
    previewRequest.current += 1;
    setFullPreviewOpen(false);
    setFullPreviewData(null);
    setPreviewTabValue(0);
  };

  // Format number with commas
  const formatNumber = (num: number): string => {
    return num.toLocaleString();
  };

  // Format time range
  const formatTimeRange = (range: EventListSummary['time_range']): string => {
    if (range[0] === null || range[1] === null) return 'No photon arrivals';
    const duration = range[1] - range[0];
    return `${duration.toFixed(2)}s`;
  };

  return (
    <Box>
      <Typography variant="h4" gutterBottom>
        Data Ingestion
      </Typography>
      <Typography
        variant="body1"
        sx={{
          color: "text.secondary",
          mb: 4
        }}>
        Load X-ray astronomy event list files for analysis
      </Typography>

      {/* Alert */}
      {alert.open && (
        <Alert
          severity={alert.severity}
          onClose={() => setAlert({ ...alert, open: false })}
          sx={{ mb: 3 }}
        >
          {alert.message}
        </Alert>
      )}

      {/* Data Input Tabs */}
      <Card variant="outlined" sx={{ mb: 4 }}>
        <Tabs
          value={dataInputTab}
          onChange={(_, newValue) => setDataInputTab(newValue)}
          variant="fullWidth"
          sx={{ borderBottom: 1, borderColor: 'divider' }}
        >
          <Tab
            icon={<UploadFileIcon />}
            iconPosition="start"
            label="Local File"
            sx={{ textTransform: 'none' }}
          />
          <Tab
            icon={<CloudUploadIcon />}
            iconPosition="start"
            label="From URL"
            sx={{ textTransform: 'none' }}
          />
          <Tab
            icon={<PublicIcon />}
            iconPosition="start"
            label="Browse HEASARC"
            sx={{ textTransform: 'none' }}
          />
          <Tab
            icon={<ShowChartIcon />}
            iconPosition="start"
            label="Light Curve"
            sx={{ textTransform: 'none' }}
          />
        </Tabs>

        <CardContent>
          {/* Tab 0: Load from Local File */}
          {dataInputTab === 0 && (
            <Box>
              <Box sx={{ display: 'flex', alignItems: 'center', mb: 2 }}>
                <UploadFileIcon sx={{ fontSize: 32, color: 'primary.main', mr: 1 }} />
                <Typography variant="h6">Load Local File</Typography>
              </Box>

              <Typography
                variant="body2"
                sx={{
                  color: "text.secondary",
                  mb: 3
                }}>
                Load FITS/OGIP, HDF5, or ECSV event lists through the native file picker.
                The input and decoded data each have an 8 GiB limit. Partial loading can
                reduce the events kept in memory, but the file must still fit these limits.
                To export events, select at most 2 million rows. The export must also fit
                within 1,024 columns, 20 million cells and an estimated 512 MiB.
              </Typography>

              {/* File Selection */}
              <Box sx={{ mb: 2 }}>
                <Box sx={{ display: 'flex', gap: 1, mb: 1 }}>
                  <Button
                    variant="outlined"
                    startIcon={<FolderOpenIcon />}
                    onClick={handleBrowseFiles}
                    sx={{ flex: 1 }}
                  >
                    Browse Files
                  </Button>
                  {hasLastLoadedFiles && (
                    <Tooltip title="Historical paths are hints only; choose the files again to renew access">
                      <Button
                        variant="outlined"
                        color="secondary"
                        aria-label="Reselect Last Files"
                        startIcon={<HistoryIcon />}
                        onClick={handleRestoreLastFiles}
                      >
                        Reselect Last Files
                      </Button>
                    </Tooltip>
                  )}
                </Box>
                {hasLastLoadedFiles && lastLoadedHints.length > 0 && (
                  <Typography
                    variant="caption"
                    sx={{
                      color: "text.secondary",
                      display: 'block',
                      overflowWrap: 'anywhere'
                    }}>
                    Previous path hints (fresh native selection required): {lastLoadedHints.join(', ')}
                  </Typography>
                )}

                {selectedFiles.length === 0 && Object.keys(perFileConfigs).length > 0 && (
                  <Alert severity="info" sx={{ mt: 1 }}>
                    Select the same files to recover their saved settings. Check the observations and time ranges
                    before loading. Choose any response files again.
                  </Alert>
                )}

                {/* Selected Files List */}
                {selectedFiles.length > 0 && (
                  <Box sx={{ mt: 2 }}>
                    <Box sx={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', mb: 1 }}>
                      <Typography variant="subtitle2" sx={{ display: 'flex', alignItems: 'center', gap: 1 }}>
                        Selected Files ({selectedFiles.length})
                        {selectedFiles.length > 1 && (
                          <Chip label="Batch Mode" size="small" color="primary" variant="outlined" />
                        )}
                      </Typography>
                      <Button
                        variant="text"
                        size="small"
                        startIcon={<ClearAllIcon />}
                        onClick={handleClearSelection}
                        color="error"
                      >
                        Clear All
                      </Button>
                    </Box>

                    {/* Batch Size Info (for multiple files) */}
                    {(isCheckingBatchSize || isCheckingFileSize) && (
                      <Box sx={{ mb: 2 }}>
                        <LinearProgress />
                        <Typography variant="caption" sx={{
                          color: "text.secondary"
                        }}>
                          Checking file sizes...
                        </Typography>
                      </Box>
                    )}

                    {/* Batch Size Summary */}
                    {batchSizeInfo && !isCheckingBatchSize && (
                      <Box
                        sx={{
                          mb: 2,
                          p: 1.5,
                          borderRadius: 1,
                          bgcolor: batchSizeInfo.total.risk_level === 'safe' ? 'success.50' :
                                   batchSizeInfo.total.risk_level === 'caution' ? 'warning.50' :
                                   'error.50',
                          border: '1px solid',
                          borderColor: batchSizeInfo.total.risk_level === 'safe' ? 'success.main' :
                                       batchSizeInfo.total.risk_level === 'caution' ? 'warning.main' :
                                       'error.main',
                        }}
                      >
                        <Box sx={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', mb: 1 }}>
                          <Box sx={{ display: 'flex', alignItems: 'center', gap: 1 }}>
                            {batchSizeInfo.total.risk_level === 'safe' ? (
                              <CheckCircleIcon fontSize="small" color="success" />
                            ) : (
                              <WarningAmberIcon fontSize="small" color={batchSizeInfo.total.risk_level === 'caution' ? 'warning' : 'error'} />
                            )}
                            <Typography variant="body2" sx={{
                              fontWeight: "medium"
                            }}>
                              Total: {batchSizeInfo.total.size_mb.toFixed(1)} MB → ~{batchSizeInfo.total.estimated_ram_mb.toFixed(0)} MB RAM
                            </Typography>
                          </Box>
                          <Chip
                            label={`${batchSizeInfo.total.ram_percent.toFixed(0)}% RAM`}
                            size="small"
                            color={batchSizeInfo.total.risk_level === 'safe' ? 'success' :
                                   batchSizeInfo.total.risk_level === 'caution' ? 'warning' : 'error'}
                          />
                        </Box>
                        <Typography variant="caption" sx={{
                          color: "text.secondary"
                        }}>
                          Available RAM: {batchSizeInfo.available_ram_mb.toFixed(0)} MB
                        </Typography>
                        {batchSizeInfo.files.some(batchFileOverLimit) ? (
                          <Alert severity="warning" sx={{ mt: 1 }}>
                            Files over 8 GiB cannot load, even partially. Remove the marked
                            files or select smaller inputs. The limit applies per file.
                          </Alert>
                        ) : batchSizeInfo.recommend_partial_loading && (
                          <Typography
                            variant="caption"
                            sx={{
                              color: "warning.main",
                              display: 'block',
                              mt: 0.5
                            }}>
                            Consider using partial loading to reduce memory usage.
                          </Typography>
                        )}
                      </Box>
                    )}

                    {/* Single file size info */}
                    {fileSizeInfo && !isCheckingFileSize && selectedFiles.length === 1 && (
                      exceedsEventLimit(fileSizeInfo.file_size_bytes) ? (
                        <Alert severity="warning" sx={{ mb: 2 }}>
                          This file ({fileSizeInfo.file_size_bytes.toLocaleString()} bytes)
                          exceeds the 8 GiB input limit, even for partial loading. Choose a smaller file.
                          {fileSizeInfo.ram_usage_percent !== undefined && (
                            <> Estimated RAM usage is {fileSizeInfo.ram_usage_percent.toFixed(0)}% of available memory.</>
                          )}
                        </Alert>
                      ) : (
                      <Box
                        sx={{
                          mb: 2,
                          p: 1.5,
                          borderRadius: 1,
                          bgcolor: fileSizeInfo.risk_level === 'safe' ? 'success.50' :
                                   fileSizeInfo.risk_level === 'caution' ? 'warning.50' :
                                   'error.50',
                          border: '1px solid',
                          borderColor: fileSizeInfo.risk_level === 'safe' ? 'success.main' :
                                       fileSizeInfo.risk_level === 'caution' ? 'warning.main' :
                                       'error.main',
                        }}
                      >
                        <Box sx={{ display: 'flex', alignItems: 'center', gap: 1, mb: 0.5 }}>
                          {fileSizeInfo.risk_level === 'safe' ? (
                            <CheckCircleIcon fontSize="small" color="success" />
                          ) : (
                            <WarningAmberIcon fontSize="small" color={fileSizeInfo.risk_level === 'caution' ? 'warning' : 'error'} />
                          )}
                          <Typography variant="body2" sx={{
                            fontWeight: "medium"
                          }}>
                            {fileSizeInfo.file_size_mb < 1
                              ? `${(fileSizeInfo.file_size_bytes / 1024).toFixed(1)} KB`
                              : fileSizeInfo.file_size_gb >= 1
                              ? `${fileSizeInfo.file_size_gb.toFixed(2)} GB`
                              : `${fileSizeInfo.file_size_mb.toFixed(1)} MB`}
                          </Typography>
                          <Chip
                            label={fileSizeInfo.risk_level.toUpperCase()}
                            size="small"
                            color={fileSizeInfo.risk_level === 'safe' ? 'success' :
                                   fileSizeInfo.risk_level === 'caution' ? 'warning' : 'error'}
                            sx={{ ml: 'auto' }}
                          />
                        </Box>
                        {fileSizeInfo.ram_usage_percent !== undefined && (
                          <Typography variant="caption" sx={{
                            color: "text.secondary"
                          }}>
                            Would use ~{fileSizeInfo.ram_usage_percent.toFixed(0)}% of available RAM
                          </Typography>
                        )}
                      </Box>
                    ))}

                    {/* Keep individual settings reachable when a batch shrinks to one file. */}
                    {(selectedFiles.length > 1 || !useSameSettings) && (
                      <Box sx={{ mb: 2, p: 1.5, bgcolor: 'action.hover', borderRadius: 1 }}>
                        <FormControlLabel
                          control={
                            <Checkbox
                              checked={useSameSettings}
                              onChange={(e) => {
                                if (!e.target.checked) cancelMetadata();
                                setUseSameSettings(e.target.checked);
                              }}
                              size="small"
                            />
                          }
                          label={
                            <Typography variant="body2">
                              Apply same settings to all files
                            </Typography>
                          }
                        />
                        <Typography
                          variant="caption"
                          sx={{
                            color: "text.secondary",
                            display: 'block',
                            ml: 3.5
                          }}>
                          {useSameSettings
                            ? 'Options apply to all files. In mixed batches, known file types are detected individually.'
                            : 'Each file can have different settings (expand to configure)'}
                        </Typography>
                      </Box>
                    )}

                    {/* File List */}
                    <Paper variant="outlined" sx={{ maxHeight: 300, overflow: 'auto' }}>
                      <List dense disablePadding>
                        {selectedFiles.map((selection, index) => {
                          const filePath = selection.path;
                          const fileName = filePath.split(/[\\/]/).pop() || filePath;
                          const sizeInfoIndex = batchSizeSelectionPaths.indexOf(filePath);
                          const sizeInfo = sizeInfoIndex >= 0
                            ? batchSizeInfo?.files[sizeInfoIndex]
                            : undefined;
                          const isExpanded = expandedFileSettings[filePath];

                          return (
                            <React.Fragment key={filePath}>
                              {index > 0 && <Divider />}
                              <ListItem
                                sx={{ py: 1, flexDirection: 'column', alignItems: 'stretch' }}
                              >
                                <Box sx={{ display: 'flex', alignItems: 'center', width: '100%', gap: 1 }}>
                                  <TextField
                                    size="small"
                                    value={fileNames[filePath] || ''}
                                    onChange={(e) => handleFileNameChange(filePath, e.target.value)}
                                    placeholder="Name"
                                    sx={{ width: 140, flexShrink: 0 }}
                                    slotProps={{
                                      htmlInput: {
                                        'aria-label': `Event list name for ${fileName}`,
                                        style: { fontSize: '0.875rem' },
                                      }
                                    }}
                                  />
                                  <Box sx={{ flex: 1, minWidth: 0 }}>
                                    <Typography variant="body2" noWrap title={fileName}>
                                      {fileName}
                                    </Typography>
                                    {sizeInfo && (
                                      <Typography variant="caption" sx={{
                                        color: "text.secondary"
                                      }}>
                                        {sizeInfo.size_mb.toFixed(1)} MB
                                        {batchFileOverLimit(sizeInfo) && (
                                          <Chip label="Over 8 GiB" size="small" color="warning" sx={{ ml: 1 }} />
                                        )}
                                        {sizeInfo.ram_percent > 30 && (
                                          <Chip
                                            label={`${sizeInfo.ram_percent.toFixed(0)}%`}
                                            size="small"
                                            color={sizeInfo.risk_level === 'safe' ? 'success' :
                                                   sizeInfo.risk_level === 'caution' ? 'warning' : 'error'}
                                            sx={{ ml: 1, height: 18 }}
                                          />
                                        )}
                                      </Typography>
                                    )}
                                  </Box>
                                  {/* Per-file settings button (only when not using same settings) */}
                                  {!useSameSettings && (
                                    <IconButton
                                      size="small"
                                      aria-label={`Settings for file ${index + 1}, ${fileName}`}
                                      aria-expanded={isExpanded ?? false}
                                      onClick={() => toggleFileSettings(filePath)}
                                      color={isExpanded ? 'primary' : 'default'}
                                    >
                                      <SettingsIcon fontSize="small" />
                                    </IconButton>
                                  )}
                                  <IconButton
                                    size="small"
                                    aria-label={`Remove file ${index + 1}, ${fileName}`}
                                    onClick={() => handleRemoveFile(filePath)}
                                    color="error"
                                  >
                                    <CloseIcon fontSize="small" />
                                  </IconButton>
                                </Box>

                                {/* Per-file settings (collapsed) */}
                                {!useSameSettings && isExpanded && (
                                  <Box sx={{ mt: 1, pl: 2, pr: 1, pb: 1, bgcolor: 'action.hover', borderRadius: 1 }}>
                                    <Grid container spacing={1} sx={{ mt: 0.5 }}>
                                      {/* Format */}
                                      <Grid size={12}>
                                        <FormControl fullWidth size="small">
                                          <InputLabel id={`event-format-${index}-label`}>Format</InputLabel>
                                          <Select
                                            labelId={`event-format-${index}-label`}
                                            id={`event-format-${index}`}
                                            value={perFileConfigs[filePath]?.fmt || 'ogip'}
                                            label="Format"
                                            onChange={(e) => handlePerFileConfigChange(filePath, {
                                              fmt: e.target.value as EventInputFormat,
                                            })}
                                          >
                                            <MenuItem value="ogip">OGIP</MenuItem>
                                            <MenuItem value="hdf5">HDF5</MenuItem>
                                            <MenuItem value="fits">FITS</MenuItem>
                                            <MenuItem value="ascii.ecsv">ASCII ECSV</MenuItem>
                                          </Select>
                                        </FormControl>
                                      </Grid>

                                      {/* RMF File */}
                                      <Grid size={12}>
                                        <Typography
                                          variant="caption"
                                          sx={{
                                            color: "text.secondary",
                                            display: 'block',
                                            mb: 0.5
                                          }}>
                                          RMF File (optional)
                                        </Typography>
                                        <Box sx={{ display: 'flex', gap: 0.5, alignItems: 'center' }}>
                                          <TextField
                                            size="small"
                                            value={perFileRmfSelections[filePath]?.path || ''}
                                            fullWidth
                                            placeholder="Choose an RMF file"
                                            slotProps={{
                                              input: { readOnly: true },
                                              htmlInput: { style: { fontSize: '0.75rem' } }
                                            }} />
                                          <Button
                                            size="small"
                                            variant="outlined"
                                            onClick={() => handleBrowsePerFileRmf(filePath)}
                                            sx={{ minWidth: 'auto', px: 1, fontSize: '0.7rem' }}
                                          >
                                            Browse
                                          </Button>
                                          {perFileRmfSelections[filePath] && (
                                            <IconButton
                                              size="small"
                                              aria-label={`Clear response for file ${index + 1}, ${fileName}`}
                                              onClick={() => clearPerFileRmf(filePath)}
                                            >
                                              <CloseIcon sx={{ fontSize: '0.875rem' }} />
                                            </IconButton>
                                          )}
                                        </Box>
                                      </Grid>

                                      {/* Additional Columns */}
                                      <Grid size={12}>
                                        <TextField
                                          size="small"
                                          label="Additional Columns"
                                          value={perFileConfigs[filePath]?.additional_columns?.join(',') || ''}
                                          onChange={(e) => handlePerFileConfigChange(filePath, {
                                            // Preserve the delimiter while the next column is being typed.
                                            additional_columns: e.target.value.split(','),
                                          })}
                                          fullWidth
                                          placeholder="e.g., PI, ENERGY, DET_ID"
                                          helperText="Comma-separated"
                                          slotProps={{
                                            htmlInput: { style: { fontSize: '0.75rem' } }
                                          }}
                                        />
                                      </Grid>

                                      {/* Notes */}
                                      <Grid size={12}>
                                        <TextField
                                          size="small"
                                          label="Notes"
                                          value={perFileConfigs[filePath]?.notes || ''}
                                          onChange={(e) => handlePerFileConfigChange(filePath, {
                                            notes: e.target.value
                                          })}
                                          fullWidth
                                          multiline
                                          rows={2}
                                          placeholder="Add notes about this file..."
                                          slotProps={{
                                            htmlInput: { style: { fontSize: '0.75rem' } }
                                          }}
                                        />
                                      </Grid>

                                      {/* High Precision & Skip Checks */}
                                      <Grid size={6}>
                                        <Tooltip title={TIMING_PRECISION_HELP} describeChild arrow placement="top">
                                          <FormControlLabel
                                            control={
                                              <Checkbox
                                                checked={perFileConfigs[filePath]?.high_precision || false}
                                                onChange={(e) => handlePerFileConfigChange(filePath, { high_precision: e.target.checked })}
                                                size="small"
                                              />
                                            }
                                            label={
                                              <Box sx={{ display: 'flex', alignItems: 'center', gap: 0.5 }}>
                                                <PrecisionManufacturingIcon sx={{ fontSize: '0.875rem' }} color="info" />
                                                <Typography variant="caption">High precision</Typography>
                                              </Box>
                                            }
                                          />
                                        </Tooltip>
                                      </Grid>
                                      <Grid size={6}>
                                        <Tooltip title={READER_CHECKS_HELP} describeChild arrow placement="top">
                                          <FormControlLabel
                                            control={
                                              <Checkbox
                                                checked={perFileConfigs[filePath]?.skip_checks || false}
                                                onChange={(e) => handlePerFileConfigChange(filePath, { skip_checks: e.target.checked })}
                                                size="small"
                                              />
                                            }
                                            label={
                                              <Box sx={{ display: 'flex', alignItems: 'center', gap: 0.5 }}>
                                                <BoltIcon sx={{ fontSize: '0.875rem' }} color="warning" />
                                                <Typography variant="caption">Skip checks</Typography>
                                              </Box>
                                            }
                                          />
                                        </Tooltip>
                                      </Grid>

                                      {/* Partial Loading */}
                                      <Grid size={12}>
                                        <Tooltip title="Load only a portion of the file (FITS only)" arrow placement="top">
                                          <FormControlLabel
                                            control={
                                              <Checkbox
                                                checked={perFileConfigs[filePath]?.use_partial_loading || false}
                                                onChange={(e) => handlePerFileConfigChange(filePath, { use_partial_loading: e.target.checked })}
                                                size="small"
                                                color="secondary"
                                              />
                                            }
                                            label={
                                              <Box sx={{ display: 'flex', alignItems: 'center', gap: 0.5 }}>
                                                <QueryStatsIcon sx={{ fontSize: '0.875rem' }} color="secondary" />
                                                <Typography variant="caption">Partial loading</Typography>
                                              </Box>
                                            }
                                          />
                                        </Tooltip>
                                      </Grid>

                                      {perFileConfigs[filePath]?.use_partial_loading && (
                                        <>
                                          <Grid size={12}>
                                            <FormControl fullWidth size="small">
                                              <InputLabel id={`partial-mode-${index}-label`}>Mode</InputLabel>
                                              <Select
                                                labelId={`partial-mode-${index}-label`}
                                                id={`partial-mode-${index}`}
                                                value={perFileConfigs[filePath]?.partial_mode || 'time_range'}
                                                label="Mode"
                                                onChange={(e) => handlePerFileConfigChange(filePath, { partial_mode: e.target.value as 'time_range' | 'event_count' })}
                                              >
                                                <MenuItem value="time_range">Time Range</MenuItem>
                                                <MenuItem value="event_count">Event Count</MenuItem>
                                              </Select>
                                            </FormControl>
                                          </Grid>
                                          {perFileConfigs[filePath]?.partial_mode !== 'event_count' ? (
                                            <>
                                              <Grid size={12}>
                                                <TimeOriginField value={perFileConfigs[filePath]?.time_origin}
                                                  onChange={origin => handlePerFileConfigChange(filePath, { time_origin: origin })} />
                                              </Grid>
                                              <Grid size={6}>
                                                <TextField
                                                  size="small"
                                                  label="Start (s)"
                                                  type="number"
                                                  value={perFileConfigs[filePath]?.time_range_start ?? 0}
                                                  onChange={(e) => handlePerFileConfigChange(filePath, { time_range_start: partialInput(e.target.value) })}
                                                  fullWidth
                                                />
                                              </Grid>
                                              <Grid size={6}>
                                                <TextField
                                                  size="small"
                                                  label="End (s)"
                                                  type="number"
                                                  value={perFileConfigs[filePath]?.time_range_end ?? 100}
                                                  onChange={(e) => handlePerFileConfigChange(filePath, { time_range_end: partialInput(e.target.value) })}
                                                  fullWidth
                                                />
                                              </Grid>
                                              <Grid size={12}>
                                                <FormControlLabel
                                                  control={<Checkbox
                                                    checked={perFileConfigs[filePath]?.scan_all_times ?? false}
                                                    onChange={(e) => handlePerFileConfigChange(filePath, { scan_all_times: e.target.checked })}
                                                  />}
                                                  label="Scan all photon times (for unsorted files)"
                                                />
                                              </Grid>
                                            </>
                                          ) : (
                                            <>
                                              <Grid size={6}>
                                                <TextField
                                                  size="small"
                                                  label="Start Index"
                                                  type="number"
                                                  value={perFileConfigs[filePath]?.event_start_index ?? 0}
                                                  onChange={(e) => handlePerFileConfigChange(filePath, { event_start_index: partialInput(e.target.value) })}
                                                  fullWidth
                                                />
                                              </Grid>
                                              <Grid size={6}>
                                                <TextField
                                                  size="small"
                                                  label="Count"
                                                  type="number"
                                                  value={perFileConfigs[filePath]?.event_count ?? 10000}
                                                  onChange={(e) => handlePerFileConfigChange(filePath, { event_count: partialInput(e.target.value) })}
                                                  fullWidth
                                                />
                                              </Grid>
                                            </>
                                          )}
                                        </>
                                      )}
                                    </Grid>
                                  </Box>
                                )}
                              </ListItem>
                            </React.Fragment>
                          );
                        })}
                      </List>
                    </Paper>
                  </Box>
                )}

              </Box>

              {/* File Format - only shown when using same settings for all files */}
              {useSameSettings && (
                <FormControl fullWidth size="small" sx={{ mb: 2 }}>
                  <InputLabel id="event-file-format-label">File Format</InputLabel>
                  <Select
                    labelId="event-file-format-label"
                    id="event-file-format"
                    value={fileFormat}
                    label="File Format"
                    onChange={(e) => {
                      automaticFormat.current = false;
                      const format = e.target.value as EventInputFormat;
                      if (selectedFiles.length) handlePerFileConfigChange(selectedFiles[0].path, { sharedFormat: format });
                      changeFileFormat(format);
                    }}
                  >
                    <MenuItem value="ogip">OGIP/FITS (recommended)</MenuItem>
                    <MenuItem value="hdf5">HDF5</MenuItem>
                    <MenuItem value="fits">FITS (generic)</MenuItem>
                    <MenuItem value="ascii.ecsv">ASCII ECSV</MenuItem>
                  </Select>
                </FormControl>
              )}

              {/* Advanced Options Toggle - only shown when using same settings for all files */}
              {useSameSettings && (
                <Button
                  size="small"
                  onClick={() => {
                    if (showAdvancedOptions) cancelMetadata();
                    setShowAdvancedOptions(!showAdvancedOptions);
                  }}
                  startIcon={<SettingsIcon />}
                  endIcon={showAdvancedOptions ? <ExpandLessIcon /> : <ExpandMoreIcon />}
                  sx={{ mb: 2, textTransform: 'none' }}
                >
                  Advanced Options
                </Button>
              )}

              {/* Advanced Options Content - only shown when using same settings for all files */}
              <Collapse in={showAdvancedOptions && useSameSettings}>
                <Box sx={{ mb: 2, p: 2, bgcolor: 'action.hover', borderRadius: 1 }}>
                  {/* RMF File */}
                  <Typography
                    variant="caption"
                    sx={{
                      color: "text.secondary",
                      display: 'block',
                      mb: 1
                    }}>
                    RMF File (for PI → Energy calibration)
                  </Typography>
                  <Box sx={{ display: 'flex', gap: 1, mb: 2 }}>
                    <TextField
                      value={rmfSelection?.path || ''}
                      fullWidth
                      size="small"
                      placeholder="Optional: Path to RMF file"
                      slotProps={{
                        input: {
                          readOnly: true,
                        }
                      }}
                    />
                    <Button
                      variant="outlined"
                      size="small"
                      onClick={handleBrowseRmfFile}
                      sx={{ minWidth: 'auto', px: 2 }}
                    >
                      Browse
                    </Button>
                    {rmfSelection && (
                      <IconButton aria-label="Clear selected response" size="small" onClick={clearRmfSelection}>
                        <CloseIcon fontSize="small" />
                      </IconButton>
                    )}
                  </Box>

                  {/* Additional Columns */}
                  <Typography
                    variant="caption"
                    sx={{
                      color: "text.secondary",
                      display: 'block',
                      mb: 1
                    }}>
                    Additional Columns
                  </Typography>
                  <TextField
                    slotProps={{ htmlInput: { 'aria-label': 'Additional Columns' } }}
                    value={additionalColumns}
                    onChange={(e) => setAdditionalColumns(e.target.value)}
                    fullWidth
                    size="small"
                    placeholder="e.g., PI, ENERGY, DET_ID (comma-separated)"
                    helperText="Extra columns to read from the file"
                    sx={{ mb: 2 }}
                  />

                  {/* Notes/Comments */}
                  <Typography
                    variant="caption"
                    sx={{
                      color: "text.secondary",
                      display: 'block',
                      mb: 1
                    }}>
                    Notes / Comments
                  </Typography>
                  <TextField
                    value={eventNotes}
                    onChange={(e) => setEventNotes(e.target.value)}
                    fullWidth
                    size="small"
                    multiline
                    rows={2}
                    placeholder="Add notes about this data (e.g., observation details, analysis purpose...)"
                    helperText="Optional annotations stored with the event list"
                    sx={{ mb: 2 }}
                  />

                  <Divider sx={{ my: 2 }} />

                  {/* Loading Options */}
                  <Typography variant="subtitle2" color="primary" sx={{ mb: 1, display: 'flex', alignItems: 'center', gap: 1 }}>
                    <MemoryIcon fontSize="small" />
                    Loading Options
                  </Typography>

                  {/* High Precision */}
                  <Tooltip
                    title={
                      <Box>
                        <Typography variant="body2" gutterBottom sx={{
                          fontWeight: "bold"
                        }}>High Precision Timing</Typography>
                        <Typography variant="caption" component="p" gutterBottom>
                          {TIMING_PRECISION_HELP}
                        </Typography>
                        <Typography variant="caption" component="p" sx={{ mt: 1 }}>
                          The setting cannot recover precision lost when recording or exporting events. Check the source time resolution and clock corrections before phase analysis.
                        </Typography>
                      </Box>
                    }
                    arrow
                    placement="right"
                  >
                    <FormControlLabel
                      control={
                        <Checkbox
                          checked={highPrecision}
                          onChange={(e) => setHighPrecision(e.target.checked)}
                          size="small"
                        />
                      }
                      label={
                        <Box sx={{ display: 'flex', alignItems: 'center', gap: 0.5 }}>
                          <PrecisionManufacturingIcon fontSize="small" color="info" />
                          <Typography variant="body2">High precision timing</Typography>
                        </Box>
                      }
                    />
                  </Tooltip>

                  {/* Skip Checks */}
                  <Tooltip
                    title={
                      <Box>
                        <Typography variant="body2" gutterBottom sx={{
                          fontWeight: "bold"
                        }}>Skip Validation Checks</Typography>
                        <Typography variant="caption" component="p" gutterBottom>
                          {READER_CHECKS_HELP}
                        </Typography>
                        <Typography variant="caption" component="p" sx={{ mt: 1 }}>
                          Stingray 2.3.2 uses the same FITS reader checks either way. Review import warnings before analysis.
                        </Typography>
                      </Box>
                    }
                    arrow
                    placement="right"
                  >
                    <FormControlLabel
                      control={
                        <Checkbox
                          checked={skipChecks}
                          onChange={(e) => setSkipChecks(e.target.checked)}
                          size="small"
                        />
                      }
                      label={
                        <Box sx={{ display: 'flex', alignItems: 'center', gap: 0.5 }}>
                          <BoltIcon fontSize="small" color="warning" />
                          <Typography variant="body2">Skip validation checks</Typography>
                        </Box>
                      }
                    />
                  </Tooltip>

                  {/* Partial Loading */}
                  <Tooltip
                    title={
                      <Box>
                        <Typography variant="body2" gutterBottom sx={{
                          fontWeight: "bold"
                        }}>Partial Loading</Typography>
                        <Typography variant="caption" component="p" gutterBottom>
                          Loads only a specific portion of the file (by time range or event count) without reading the entire file into memory.
                        </Typography>
                        <Typography variant="caption" component="p" sx={{ mt: 1 }}>
                          <strong>Use when:</strong> Working with large FITS files (&gt;1GB), exploring data before full analysis, or when you only need a specific time segment.
                        </Typography>
                        <Typography variant="caption" component="p" sx={{ mt: 1 }}>
                          <strong>Avoid when:</strong> Using non-FITS formats (HDF5, CSV), or when you need the complete dataset for analysis.
                        </Typography>
                        <Typography variant="caption" component="p" sx={{ mt: 1, fontStyle: 'italic' }}>
                          Note: Only FITS formats are supported.
                        </Typography>
                      </Box>
                    }
                    arrow
                    placement="right"
                  >
                    <FormControlLabel
                      control={
                        <Checkbox
                          checked={useTrueLazyLoading}
                          onChange={(e) => {
                            if (!e.target.checked) cancelMetadata();
                            setUseTrueLazyLoading(e.target.checked);
                          }}
                          size="small"
                          color="secondary"
                        />
                      }
                      label={
                        <Box sx={{ display: 'flex', alignItems: 'center', gap: 0.5 }}>
                          <QueryStatsIcon fontSize="small" color="secondary" />
                          <Typography variant="body2">Partial loading</Typography>
                        </Box>
                      }
                    />
                  </Tooltip>

                  {/* True Lazy Loading Options */}
                  {useTrueLazyLoading && (
                    <Box sx={{ mt: 2, p: 2, bgcolor: 'secondary.50', borderRadius: 1, border: '1px solid', borderColor: 'secondary.main' }}>
                      {/* Get Metadata Button */}
                      <Button
                        variant="outlined"
                        color="secondary"
                        size="small"
                        onClick={isLoadingMetadata ? cancelMetadata : fetchFileMetadata}
                        disabled={selectedFiles.length === 0}
                        startIcon={isLoadingMetadata ? <CircularProgress size={16} /> : <QueryStatsIcon />}
                        sx={{ mb: 2 }}
                        fullWidth
                      >
                        {isLoadingMetadata ? 'Cancel metadata preview' : 'Get File Metadata'}
                      </Button>

                      {/* File Metadata Display */}
                      {fileMetadata && previewTiming && (
                        <Box sx={{ mb: 2, p: 1.5, bgcolor: 'background.paper', borderRadius: 1 }}>
                          <Typography
                            variant="caption"
                            sx={{
                              color: "text.secondary",
                              display: 'block'
                            }}>
                            <strong>Total Events:</strong> {fileMetadata.total_events.toLocaleString()}
                          </Typography>
                          <Typography
                            variant="caption"
                            sx={{
                              color: "text.secondary",
                              display: 'block'
                            }}>
                            <strong>{previewTiming.label}</strong> {previewTiming.span}
                          </Typography>
                          {previewTiming.goodTime ? (
                            <Typography variant="caption" component="p" color="text.secondary">
                              <strong>GTI duration</strong> {previewTiming.goodTime}
                            </Typography>
                          ) : (
                            <Typography variant="caption" component="p" color="warning.main">
                              No verified GTI duration. A file excerpt can retain the parent observation’s
                              header bounds. Check exposure before measuring rates.
                            </Typography>
                          )}
                          {fileMetadata.time_range_from_rows && (
                            <Typography variant="caption" component="p" color="warning.main">
                              Only the first and last photon times were sampled. Other photons may lie outside
                              this range. Check the exposure before timing analysis.
                            </Typography>
                          )}
                          <Typography
                            variant="caption"
                            sx={{
                              color: "text.secondary",
                              display: 'block'
                            }}>
                            <strong>File Size:</strong> {fileMetadata.file_size_mb.toFixed(1)} MB
                          </Typography>
                          <Typography
                            variant="caption"
                            sx={{
                              color: "text.secondary",
                              display: 'block'
                            }}>
                            <strong>GTIs:</strong> {fileMetadata.gti_count}
                          </Typography>
                          {fileMetadata.mission && (
                            <Typography
                              variant="caption"
                              sx={{
                                color: "text.secondary",
                                display: 'block'
                              }}>
                              <strong>Mission:</strong> {fileMetadata.mission}
                            </Typography>
                          )}
                          {trueLazyMode === 'time_range' && suggested?.times && (
                            <Button size="small" disabled={isLoadingMetadata} onClick={() => {
                              if (!suggested.times) return;
                              setTimeRangeStart(suggested.times[0], 'automatic');
                              setTimeRangeEnd(suggested.times[1], 'automatic');
                            }}>
                              Use suggested range ({suggested.times[0]}–{suggested.times[1]} s)
                            </Button>
                          )}
                          {trueLazyMode === 'event_count' && suggested?.count != null && (
                            <Button size="small" disabled={isLoadingMetadata} onClick={() => {
                              if (suggested.count) setEventCount(suggested.count, 'automatic');
                            }}>
                              Use suggested count ({suggested.count.toLocaleString()})
                            </Button>
                          )}
                          <Chip
                            label={`Recommended: ${fileMetadata.recommended_loading.strategy}`}
                            size="small"
                            color="secondary"
                            variant="outlined"
                            sx={{ mt: 1 }}
                          />
                        </Box>
                      )}

                      {/* Mode Selection */}
                      <FormControl fullWidth size="small" sx={{ mb: 2 }}>
                        <InputLabel>Loading Mode</InputLabel>
                        <Select
                          value={trueLazyMode}
                          label="Loading Mode"
                          onChange={(e) => setTrueLazyMode(e.target.value as 'time_range' | 'event_count')}
                        >
                          <MenuItem value="time_range">
                            <Box sx={{ display: 'flex', alignItems: 'center', gap: 1 }}>
                              <AccessTimeIcon fontSize="small" />
                              Load by Time Range
                            </Box>
                          </MenuItem>
                          <MenuItem value="event_count">
                            <Box sx={{ display: 'flex', alignItems: 'center', gap: 1 }}>
                              <NumbersIcon fontSize="small" />
                              Load by Event Count
                            </Box>
                          </MenuItem>
                        </Select>
                      </FormControl>

                      {/* Time Range Mode */}
                      {trueLazyMode === 'time_range' && (
                        <TimeOriginField value={timeOrigin} onChange={changeTimeOrigin} />
                      )}
                      {trueLazyMode === 'time_range' && (
                        <FormControlLabel
                          control={<Checkbox checked={scanAllTimes} onChange={(e) => setScanAllTimes(e.target.checked)} />}
                          label="Scan all photon times (for unsorted files)"
                        />
                      )}
                      {trueLazyMode === 'time_range' && (
                        <Box sx={{ display: 'flex', gap: 1 }}>
                          <TextField
                            label="Start Time (s)"
                            type="number"
                            value={timeRangeStart}
                            onChange={(e) => setTimeRangeStart(partialInput(e.target.value))}
                            size="small"
                            fullWidth
                            slotProps={{
                              htmlInput: { step: 'any' }
                            }}
                          />
                          <TextField
                            label="End Time (s)"
                            type="number"
                            value={timeRangeEnd}
                            onChange={(e) => setTimeRangeEnd(partialInput(e.target.value))}
                            size="small"
                            fullWidth
                            slotProps={{
                              htmlInput: { step: 'any' }
                            }}
                          />
                        </Box>
                      )}

                      {/* Event Count Mode */}
                      {trueLazyMode === 'event_count' && (
                        <Box sx={{ display: 'flex', gap: 1 }}>
                          <TextField
                            label="Start Index"
                            type="number"
                            value={eventCountStart}
                            onChange={(e) => setEventCountStart(partialInput(e.target.value))}
                            size="small"
                            fullWidth
                            slotProps={{
                              htmlInput: { min: 0, step: 1 }
                            }}
                          />
                          <TextField
                            label="Event Count"
                            type="number"
                            value={eventCount}
                            onChange={(e) => setEventCount(partialInput(e.target.value))}
                            size="small"
                            fullWidth
                            slotProps={{
                              htmlInput: { min: 1, step: 1 }
                            }}
                          />
                        </Box>
                      )}

                      {trueLazyMode === 'event_count' && (
                        <Typography variant="caption" sx={{ color: 'text.secondary', display: 'block', mt: 1 }}>
                          A row selection retains any source GTIs. Choose a time range to measure a rate.
                        </Typography>
                      )}
                    </Box>
                  )}

                  {/* Loading mode indicator */}
                  {useTrueLazyLoading && !sharedError && !(fileSizeInfo && exceedsEventLimit(fileSizeInfo.file_size_bytes)) &&
                    !batchSizeInfo?.files.some(batchFileOverLimit) && (
                    <Alert
                      severity="success"
                      sx={{ mt: 2 }}
                      icon={<QueryStatsIcon />}
                    >
                      {trueLazyMode === 'time_range'
                        ? `Select events from ${timeRangeStart} s up to but excluding ${timeRangeEnd} s.`
                        : describeRowRequest(Number(eventCountStart), Number(eventCount), totalRows)}
                    </Alert>
                  )}
                </Box>
              </Collapse>

              {selectionError && selectedFiles.length > 0 && (
                <Alert severity="warning" sx={{ mb: 2 }}>{selectionError}</Alert>
              )}

              {/* Load Button */}
              <Button
                variant="contained"
                onClick={handleLoadFile}
                // Size checks can change the loading mode. Wait for the final settings.
                disabled={isLoading || isCheckingFileSize || isCheckingBatchSize || selectedFiles.length === 0 || !!selectionError}
                fullWidth
                startIcon={isLoading ? <CircularProgress size={20} /> : <UploadFileIcon />}
              >
                {isLoading
                  ? (selectedFiles.length > 1 ? `Loading ${selectedFiles.length} files...` : 'Loading...')
                  : (selectedFiles.length > 1
                    ? `Load ${selectedFiles.length} Event Lists`
                    : 'Load Event List')}
              </Button>

              {/* Note: Batch loading progress is now shown in the sidebar job queue */}
            </Box>
          )}

          {/* Tab 1: Load from URL */}
          {dataInputTab === 1 && (
            <Box>
              <Box sx={{ display: 'flex', alignItems: 'center', mb: 2 }}>
                <CloudUploadIcon sx={{ fontSize: 32, color: 'primary.main', mr: 1 }} />
                <Typography variant="h6">Load from URL</Typography>
              </Box>

              <Typography
                variant="body2"
                sx={{
                  color: "text.secondary",
                  mb: 3
                }}>
                Fetch event list data directly from a remote URL (use raw links for GitHub).
                The download and the decoded data must each fit within 8 GiB.
              </Typography>

              {/* URL Input */}
              <TextField
                label="URL"
                value={urlInput}
                onChange={(e) => { urlDraft.current += 1; setUrlInput(e.target.value); }}
                fullWidth
                size="small"
                sx={{ mb: 2 }}
                placeholder="https://example.com/data/events.fits"
                helperText="Enter the direct link to the event file"
                slotProps={{
                  input: {
                    startAdornment: <LinkIcon sx={{ mr: 1, color: 'text.secondary' }} />,
                  }
                }}
              />

              {/* Event List Name */}
              <TextField
                label="Event List Name"
                value={urlEventListName}
                onChange={(e) => { urlDraft.current += 1; setUrlEventListName(e.target.value); }}
                fullWidth
                size="small"
                sx={{ mb: 2 }}
                placeholder="Enter a name for this event list"
                helperText="This name will be used to reference the data"
              />

              {/* File Format */}
              <FormControl fullWidth size="small" sx={{ mb: 3 }}>
                <InputLabel id="url-file-format-label">File Format</InputLabel>
                <Select
                  labelId="url-file-format-label"
                  id="url-file-format"
                  value={urlFormat}
                  label="File Format"
                  onChange={(e) => { urlDraft.current += 1; setUrlFormat(e.target.value as EventInputFormat); }}
                >
                  <MenuItem value="ogip">OGIP/FITS (recommended)</MenuItem>
                  <MenuItem value="hdf5">HDF5</MenuItem>
                  <MenuItem value="fits">FITS (generic)</MenuItem>
                  <MenuItem value="ascii.ecsv">ASCII ECSV</MenuItem>
                </Select>
              </FormControl>

              {/* Note: Download progress is now shown in the sidebar job queue */}

              {/* Load Button */}
              <Button
                variant="contained"
                onClick={handleLoadFromUrl}
                disabled={isLoadingUrl || !urlInput.trim()}
                fullWidth
                startIcon={isLoadingUrl ? <CircularProgress size={20} /> : <CloudUploadIcon />}
              >
                {isLoadingUrl ? 'Submitting...' : 'Fetch from URL'}
              </Button>
            </Box>
          )}

          {/* Tab 2: Browse HEASARC */}
          {dataInputTab === 2 && (
            <HeasarcBrowserPanel onDataLoaded={fetchEventLists} />
          )}

          {/* Tab 3: Load a binned light curve from a mission FITS file */}
          {dataInputTab === 3 && <LightcurveFilePanel />}
        </CardContent>
      </Card>

      {/* Loaded Event Lists */}
      <Paper variant="outlined" sx={{ mt: 4, p: 3 }}>
        <Box sx={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', mb: 2 }}>
          <Typography variant="h6">Loaded Event Lists</Typography>
          <Box sx={{ display: 'flex', gap: 1 }}>
            {loadedEventLists.length > 0 && (
              <Button
                size="small"
                color="warning"
                startIcon={<ClearAllIcon />}
                onClick={handleClearAll}
                sx={{ textTransform: 'none' }}
              >
                Clear All
              </Button>
            )}
            <Tooltip title="Refresh list">
              <IconButton onClick={fetchEventLists} disabled={isRefreshing} size="small">
                <RefreshIcon sx={{ animation: isRefreshing ? 'spin 1s linear infinite' : 'none',
                  '@media (prefers-reduced-motion: reduce)': { animation: 'none' } }} />
              </IconButton>
            </Tooltip>
          </Box>
        </Box>

        {catalogError && (
          <Alert severity="warning">Could not refresh event lists. Use Refresh list to retry.</Alert>
        )}
        {loadedEventLists.length === 0 ? !catalogError && (
          <Typography variant="body2" sx={{
            color: "text.secondary"
          }}>
            {isRefreshing ? 'Loading event lists…' : 'No event lists loaded yet. Use the options above to load your data.'}
          </Typography>
        ) : (
          <List>
            {loadedEventLists.map((eventList, index) => (
              <React.Fragment key={eventList.name}>
                {index > 0 && <Divider />}
                <ListItem>
                  <ListItemText
                    slotProps={{ primary: { component: 'div' }, secondary: { component: 'div' } }}
                    primary={
                      <Box sx={{ display: 'flex', alignItems: 'center', gap: 1 }}>
                        <Typography variant="subtitle1" sx={{
                          fontWeight: "medium"
                        }}>
                          {eventList.name}
                        </Typography>
                        {eventList.has_energy && (
                          <Chip label="Energy" size="small" color="primary" variant="outlined" />
                        )}
                        {eventList.has_pi && (
                          <Chip label="PI" size="small" color="secondary" variant="outlined" />
                        )}
                        {eventList.lineage && (
                          <Tooltip title={describeLineage(eventList.lineage)}>
                            <Chip label="Derived" size="small" variant="outlined" />
                          </Tooltip>
                        )}
                        {eventList.gti_warnings && eventList.gti_warnings.length > 0 && (
                          <Tooltip title={eventList.gti_warnings.join('\n')}>
                            <Chip
                              label={`${eventList.gti_warnings.length} GTI warning${eventList.gti_warnings.length > 1 ? 's' : ''}`}
                              size="small"
                              color="warning"
                              icon={<WarningAmberIcon />}
                            />
                          </Tooltip>
                        )}
                        {/* Validation issues */}
                        {eventList.validation_issues && eventList.validation_issues.length > 0 && (() => {
                          const errors = eventList.validation_issues.filter((v) => v.severity === 'error');
                          const warnings = eventList.validation_issues.filter((v) => v.severity === 'warning');
                          return (
                            <>
                              {errors.length > 0 && (
                                <Tooltip title={errors.map((e) => e.message).join('\n')}>
                                  <Chip
                                    label={`${errors.length} data error${errors.length > 1 ? 's' : ''}`}
                                    size="small"
                                    color="error"
                                    icon={<WarningAmberIcon />}
                                  />
                                </Tooltip>
                              )}
                              {warnings.length > 0 && (
                                <Tooltip title={warnings.map((w) => w.message).join('\n')}>
                                  <Chip
                                    label={`${warnings.length} data warning${warnings.length > 1 ? 's' : ''}`}
                                    size="small"
                                    color="warning"
                                    variant="outlined"
                                  />
                                </Tooltip>
                              )}
                            </>
                          );
                        })()}
                        {/* Notes indicator */}
                        {eventList.notes && (
                          <Tooltip title={eventList.notes}>
                            <Chip label="Notes" size="small" variant="outlined" />
                          </Tooltip>
                        )}
                      </Box>
                    }
                    secondary={
                      <Box sx={{ mt: 0.5 }}>
                        <Typography variant="body2" component="span" sx={{
                          color: "text.secondary"
                        }}>
                          {formatNumber(eventList.n_events)} events
                        </Typography>
                        <Typography
                          variant="body2"
                          component="span"
                          sx={{
                            color: "text.secondary",
                            mx: 1
                          }}>
                          •
                        </Typography>
                        <Typography variant="body2" component="span" sx={{
                          color: "text.secondary"
                        }}>
                          Photon span {formatTimeRange(eventList.time_range)}
                        </Typography>
                        {eventList.gti_count !== undefined && eventList.gti_count > 0 && (
                          <>
                            <Typography
                              variant="body2"
                              component="span"
                              sx={{
                                color: "text.secondary",
                                mx: 1
                              }}>
                              •
                            </Typography>
                            <Typography variant="body2" component="span" sx={{
                              color: "text.secondary"
                            }}>
                              {eventList.gti_count} GTI(s)
                            </Typography>
                          </>
                        )}
                        {exportRowWarning(eventList.n_events, 'event') && (
                          <Typography variant="caption" component="span" sx={{ display: 'block', color: 'warning.main' }}>
                            {exportRowWarning(eventList.n_events, 'event')}
                          </Typography>
                        )}
                      </Box>
                    }
                  />
                  <ListItemSecondaryAction>
                    <Tooltip title="View details">
                      <IconButton
                        edge="end"
                        sx={{ mr: 0.5 }}
                        onClick={() => handleViewDetails(eventList.name, eventList.dataset_id)}
                      >
                        <InfoIcon />
                      </IconButton>
                    </Tooltip>
                    <Tooltip title="Full preview with all attributes">
                      <IconButton
                        edge="end"
                        sx={{ mr: 0.5 }}
                        onClick={() => handleViewFullPreview(eventList.name, eventList.dataset_id)}
                        color="secondary"
                      >
                        <VisibilityIcon />
                      </IconButton>
                    </Tooltip>
                    <Tooltip title="Export to a native-selected destination">
                      <IconButton
                        edge="end"
                        sx={{ mr: 0.5 }}
                        onClick={() => void handleSaveEventList(eventList.name, eventList.dataset_id)}
                        disabled={saveFormatsLoadingName === eventList.name}
                        color="primary"
                      >
                        {saveFormatsLoadingName === eventList.name ? (
                          <CircularProgress size={20} />
                        ) : (
                          <SaveIcon />
                        )}
                      </IconButton>
                    </Tooltip>
                    <Tooltip title="Delete">
                      <IconButton
                        edge="end"
                        onClick={() => handleDeleteEventList(eventList.name, eventList.dataset_id)}
                        color="error"
                      >
                        <DeleteIcon />
                      </IconButton>
                    </Tooltip>
                  </ListItemSecondaryAction>
                </ListItem>
              </React.Fragment>
            ))}
          </List>
        )}
      </Paper>

      {loadedEventLists.length > 0 && (
        <DerivedEventListsPanel eventLists={loadedEventLists} onCreated={fetchEventLists} />
      )}

      {/* Event List Details Dialog */}
      <Dialog
        open={detailsOpen}
        onClose={handleCloseDetails}
        maxWidth="md"
        fullWidth
      >
        <DialogTitle sx={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
          <Typography variant="h6" component="span">
            Event List Details: {selectedEventListDetails?.name || ''}
          </Typography>
          <IconButton aria-label="Close event details" onClick={handleCloseDetails} size="small">
            <CloseIcon />
          </IconButton>
        </DialogTitle>
        <DialogContent dividers>
          {detailsLoading ? (
            <Box sx={{ display: 'flex', justifyContent: 'center', py: 4 }}>
              <CircularProgress />
            </Box>
          ) : selectedEventListDetails ? (
            <Box sx={{ display: 'flex', flexDirection: 'column', gap: 3 }}>
              {selectedEventListDetails.gti_warnings?.map((message) => (
                <Alert severity="warning" key={message}>{message}</Alert>
              ))}
              {/* Basic Info */}
              <Box>
                <Typography variant="subtitle2" color="primary" gutterBottom>
                  Basic Information
                </Typography>
                <Grid container spacing={2}>
                  <Grid
                    size={{
                      xs: 6,
                      sm: 4
                    }}>
                    <Typography variant="caption" sx={{
                      color: "text.secondary"
                    }}>Events</Typography>
                    <Typography variant="body1">{formatNumber(selectedEventListDetails.n_events)}</Typography>
                  </Grid>
                  <Grid
                    size={{
                      xs: 6,
                      sm: 4
                    }}>
                    <Typography variant="caption" sx={{
                      color: "text.secondary"
                    }}>Photon span</Typography>
                    <Typography variant="body1">{selectedEventListDetails.duration == null ? 'N/A' : selectedEventListDetails.duration.toFixed(6) + 's'}</Typography>
                  </Grid>
                  <Grid
                    size={{
                      xs: 6,
                      sm: 4
                    }}>
                    <Typography variant="caption" sx={{
                      color: "text.secondary"
                    }}>Elapsed-time rate</Typography>
                    <Typography variant="body1">
                      {selectedEventListDetails.mean_count_rate?.toFixed(6) || 'N/A'} cts/s
                    </Typography>
                    {selectedEventListDetails.good_time_count_rate !== undefined && (
                      <Typography variant="body2">Good-time rate {selectedEventListDetails.good_time_count_rate.toFixed(6)} cts/s</Typography>
                    )}
                  </Grid>
                  <Grid
                    size={{
                      xs: 6,
                      sm: 4
                    }}>
                    <Typography variant="caption" sx={{
                      color: "text.secondary"
                    }}>MJDREF</Typography>
                    <Typography variant="body1">{selectedEventListDetails.mjdref || 'N/A'}</Typography>
                  </Grid>
                  {selectedEventListDetails.mission && (
                    <Grid
                      size={{
                        xs: 6,
                        sm: 4
                      }}>
                      <Typography variant="caption" sx={{
                        color: "text.secondary"
                      }}>Mission</Typography>
                      <Typography variant="body1">{selectedEventListDetails.mission}</Typography>
                    </Grid>
                  )}
                  {selectedEventListDetails.instrument && (
                    <Grid
                      size={{
                        xs: 6,
                        sm: 4
                      }}>
                      <Typography variant="caption" sx={{
                        color: "text.secondary"
                      }}>Instrument</Typography>
                      <Typography variant="body1">{selectedEventListDetails.instrument}</Typography>
                    </Grid>
                  )}
                </Grid>
              </Box>

              <Divider />

              {/* Time Range */}
              <Box>
                <Typography variant="subtitle2" color="primary" gutterBottom>
                  Time Information
                </Typography>
                <Grid container spacing={2}>
                  <Grid
                    size={{
                      xs: 6,
                      sm: 4
                    }}>
                    <Typography variant="caption" sx={{
                      color: "text.secondary"
                    }}>Start Time</Typography>
                    <Typography variant="body1">{selectedEventListDetails.time_range[0]?.toFixed(6) ?? 'N/A'}</Typography>
                  </Grid>
                  <Grid
                    size={{
                      xs: 6,
                      sm: 4
                    }}>
                    <Typography variant="caption" sx={{
                      color: "text.secondary"
                    }}>End Time</Typography>
                    <Typography variant="body1">{selectedEventListDetails.time_range[1]?.toFixed(6) ?? 'N/A'}</Typography>
                  </Grid>
                  {selectedEventListDetails.min_time_diff !== undefined && (
                    <Grid
                      size={{
                        xs: 6,
                        sm: 4
                      }}>
                      <Typography variant="caption" sx={{
                        color: "text.secondary"
                      }}>Min Time Diff</Typography>
                      <Typography variant="body1">{selectedEventListDetails.min_time_diff.toExponential(6)}s</Typography>
                    </Grid>
                  )}
                </Grid>
              </Box>

              <Divider />

              {/* Data Columns */}
              <Box>
                <Typography variant="subtitle2" color="primary" gutterBottom>
                  Data Columns
                </Typography>
                <Box sx={{ display: 'flex', gap: 1, flexWrap: 'wrap' }}>
                  <Chip label="Time" color="primary" size="small" />
                  {selectedEventListDetails.has_energy && (
                    <Chip
                      label={`Energy${selectedEventListDetails.energy_range ? ` (${selectedEventListDetails.energy_range[0].toFixed(4)}-${selectedEventListDetails.energy_range[1].toFixed(4)} keV)` : ''}`}
                      color="success"
                      size="small"
                    />
                  )}
                  {selectedEventListDetails.has_pi && (
                    <Chip
                      label={`PI${selectedEventListDetails.pi_range ? ` (${selectedEventListDetails.pi_range[0]}-${selectedEventListDetails.pi_range[1]})` : ''}`}
                      color="secondary"
                      size="small"
                    />
                  )}
                </Box>
                <EnergyCalibration record={selectedEventListDetails.calibration} />
              </Box>

              {/* GTI Table */}
              {selectedEventListDetails.gti_list && selectedEventListDetails.gti_list.length > 0 && (
                <>
                  <Divider />
                  <Box>
                    <Typography variant="subtitle2" color="primary" gutterBottom>
                      Good Time Intervals ({selectedEventListDetails.gti_count} GTI{selectedEventListDetails.gti_count !== 1 ? 's' : ''})
                      {selectedEventListDetails.total_gti_time && (
                        <Typography
                          component="span"
                          variant="body2"
                          sx={{
                            color: "text.secondary",
                            ml: 1
                          }}>
                          Total: {selectedEventListDetails.total_gti_time.toFixed(6)}s
                        </Typography>
                      )}
                    </Typography>
                    <TableContainer component={Paper} variant="outlined" sx={{ maxHeight: 200 }}>
                      <Table size="small" stickyHeader>
                        <TableHead>
                          <TableRow>
                            <TableCell>#</TableCell>
                            <TableCell>Start</TableCell>
                            <TableCell>Stop</TableCell>
                            <TableCell>Duration</TableCell>
                          </TableRow>
                        </TableHead>
                        <TableBody>
                          {selectedEventListDetails.gti_list.map((gti, index) => (
                            <TableRow key={index}>
                              <TableCell>{index + 1}</TableCell>
                              <TableCell>{gti[0].toFixed(6)}</TableCell>
                              <TableCell>{gti[1].toFixed(6)}</TableCell>
                              <TableCell>{(gti[1] - gti[0]).toFixed(6)}s</TableCell>
                            </TableRow>
                          ))}
                        </TableBody>
                      </Table>
                    </TableContainer>
                  </Box>
                </>
              )}
            </Box>
          ) : (
            <Typography sx={{
              color: "text.secondary"
            }}>No details available</Typography>
          )}
        </DialogContent>
        <DialogActions>
          <Button onClick={handleCloseDetails}>Close</Button>
        </DialogActions>
      </Dialog>

      {/* Full Preview Dialog */}
      <Dialog
        open={fullPreviewOpen}
        onClose={handleCloseFullPreview}
        maxWidth="lg"
        fullWidth
      >
        <DialogTitle sx={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
          <Box component="span" sx={{ display: 'flex', alignItems: 'center', gap: 1 }}>
            <VisibilityIcon color="secondary" />
            <Typography variant="h6" component="span">
              Full Preview: {fullPreviewData?.name || ''}
            </Typography>
          </Box>
          <IconButton aria-label="Close full preview" onClick={handleCloseFullPreview} size="small">
            <CloseIcon />
          </IconButton>
        </DialogTitle>
        <DialogContent dividers>
          {fullPreviewLoading ? (
            <Box sx={{ display: 'flex', justifyContent: 'center', py: 4 }}>
              <CircularProgress />
            </Box>
          ) : fullPreviewData ? (
            <Box>
              {fullPreviewData.gti_warnings?.map((message) => (
                <Alert severity="warning" key={message} sx={{ mb: 1 }}>{message}</Alert>
              ))}
              {/* Tabs for different sections */}
              <Tabs
                value={previewTabValue}
                onChange={(_, newValue) => setPreviewTabValue(newValue)}
                sx={{ mb: 2, borderBottom: 1, borderColor: 'divider' }}
                variant="scrollable"
                scrollButtons="auto"
              >
                <Tab label="Overview" />
                <Tab label="Time Data" />
                <Tab label="Energy & PI" />
                <Tab label="GTIs" />
                <Tab label="Metadata" />
                <Tab label="Header" />
                <Tab label="Validation" />
              </Tabs>

              {/* Overview Tab */}
              {previewTabValue === 0 && (
                <Box sx={{ display: 'flex', flexDirection: 'column', gap: 2 }}>
                  <Grid container spacing={2}>
                    <Grid
                      size={{
                        xs: 6,
                        sm: 3
                      }}>
                      <Paper variant="outlined" sx={{ p: 2, textAlign: 'center' }}>
                        <Typography variant="h4" color="primary">
                          {formatNumber(fullPreviewData.n_events)}
                        </Typography>
                        <Typography variant="caption" sx={{
                          color: "text.secondary"
                        }}>Total Events</Typography>
                      </Paper>
                    </Grid>
                    <Grid
                      size={{
                        xs: 6,
                        sm: 3
                      }}>
                      <Paper variant="outlined" sx={{ p: 2, textAlign: 'center' }}>
                        <Typography variant="h4" color="secondary">
                          {fullPreviewData.duration == null ? 'N/A' : fullPreviewData.duration.toFixed(6) + 's'}
                        </Typography>
                        <Typography variant="caption" sx={{
                          color: "text.secondary"
                        }}>Photon span</Typography>
                      </Paper>
                    </Grid>
                    <Grid
                      size={{
                        xs: 6,
                        sm: 3
                      }}>
                      <Paper variant="outlined" sx={{ p: 2, textAlign: 'center' }}>
                        <Typography variant="h4" sx={{
                          color: "success.main"
                        }}>
                          {fullPreviewData.mean_count_rate?.toFixed(6) || 'N/A'}
                        </Typography>
                        <Typography variant="caption" sx={{
                          color: "text.secondary"
                        }}>Elapsed-time rate (cts/s)</Typography>
                        {fullPreviewData.good_time_count_rate !== undefined && (
                          <Typography variant="body2">Good-time rate {fullPreviewData.good_time_count_rate.toFixed(6)} cts/s</Typography>
                        )}
                      </Paper>
                    </Grid>
                    <Grid
                      size={{
                        xs: 6,
                        sm: 3
                      }}>
                      <Paper variant="outlined" sx={{ p: 2, textAlign: 'center' }}>
                        <Typography variant="h4" sx={{
                          color: "info.main"
                        }}>
                          {fullPreviewData.gti_count}
                        </Typography>
                        <Typography variant="caption" sx={{
                          color: "text.secondary"
                        }}>GTI Count</Typography>
                      </Paper>
                    </Grid>
                  </Grid>

                  <Box sx={{ display: 'flex', gap: 1, flexWrap: 'wrap' }}>
                    <Chip label="Time" color="primary" />
                    {fullPreviewData.has_energy && <Chip label="Energy" color="success" />}
                    {fullPreviewData.has_pi && <Chip label="PI" color="secondary" />}
                    {fullPreviewData.mission && <Chip label={fullPreviewData.mission} variant="outlined" />}
                    {fullPreviewData.instrument && <Chip label={fullPreviewData.instrument} variant="outlined" />}
                  </Box>
                </Box>
              )}

              {/* Time Data Tab */}
              {previewTabValue === 1 && (
                <Box sx={{ display: 'flex', flexDirection: 'column', gap: 2 }}>
                  <Typography variant="subtitle2" color="primary">Time Range</Typography>
                  <Grid container spacing={2}>
                    <Grid
                      size={{
                        xs: 6,
                        sm: 4
                      }}>
                      <Typography variant="caption" sx={{
                        color: "text.secondary"
                      }}>Start Time</Typography>
                      <Typography variant="body1" sx={{
                        fontFamily: "monospace"
                      }}>
                        {fullPreviewData.time_range[0]?.toFixed(6) ?? 'N/A'}
                      </Typography>
                    </Grid>
                    <Grid
                      size={{
                        xs: 6,
                        sm: 4
                      }}>
                      <Typography variant="caption" sx={{
                        color: "text.secondary"
                      }}>End Time</Typography>
                      <Typography variant="body1" sx={{
                        fontFamily: "monospace"
                      }}>
                        {fullPreviewData.time_range[1]?.toFixed(6) ?? 'N/A'}
                      </Typography>
                    </Grid>
                    <Grid
                      size={{
                        xs: 6,
                        sm: 4
                      }}>
                      <Typography variant="caption" sx={{
                        color: "text.secondary"
                      }}>MJDREF</Typography>
                      <Typography variant="body1" sx={{
                        fontFamily: "monospace"
                      }}>
                        {fullPreviewData.mjdref || 'N/A'}
                      </Typography>
                    </Grid>
                  </Grid>

                  <Divider />

                  <Typography variant="subtitle2" color="primary">Time Statistics</Typography>
                  <Grid container spacing={2}>
                    <Grid
                      size={{
                        xs: 6,
                        sm: 4
                      }}>
                      <Typography variant="caption" sx={{
                        color: "text.secondary"
                      }}>Min Time Diff</Typography>
                      <Typography variant="body1" sx={{
                        fontFamily: "monospace"
                      }}>
                        {fullPreviewData.min_time_diff?.toExponential(6) || 'N/A'}s
                      </Typography>
                    </Grid>
                    <Grid
                      size={{
                        xs: 6,
                        sm: 4
                      }}>
                      <Typography variant="caption" sx={{
                        color: "text.secondary"
                      }}>Max Time Diff</Typography>
                      <Typography variant="body1" sx={{
                        fontFamily: "monospace"
                      }}>
                        {fullPreviewData.max_time_diff?.toExponential(6) || 'N/A'}s
                      </Typography>
                    </Grid>
                    <Grid
                      size={{
                        xs: 6,
                        sm: 4
                      }}>
                      <Typography variant="caption" sx={{
                        color: "text.secondary"
                      }}>Mean Time Diff</Typography>
                      <Typography variant="body1" sx={{
                        fontFamily: "monospace"
                      }}>
                        {fullPreviewData.mean_time_diff?.toExponential(6) || 'N/A'}s
                      </Typography>
                    </Grid>
                    <Grid
                      size={{
                        xs: 6,
                        sm: 4
                      }}>
                      <Typography variant="caption" sx={{
                        color: "text.secondary"
                      }}>Median Time Diff</Typography>
                      <Typography variant="body1" sx={{
                        fontFamily: "monospace"
                      }}>
                        {fullPreviewData.median_time_diff?.toExponential(6) || 'N/A'}s
                      </Typography>
                    </Grid>
                    <Grid
                      size={{
                        xs: 6,
                        sm: 4
                      }}>
                      <Typography variant="caption" sx={{
                        color: "text.secondary"
                      }}>Std Dev Time Diff</Typography>
                      <Typography variant="body1" sx={{
                        fontFamily: "monospace"
                      }}>
                        {fullPreviewData.std_time_diff?.toExponential(6) || 'N/A'}s
                      </Typography>
                    </Grid>
                  </Grid>

                  {/* Per-GTI Rates */}
                  {fullPreviewData.per_gti_rates && fullPreviewData.per_gti_rates.length > 0 && (
                    <>
                      <Divider />
                      <Typography variant="subtitle2" color="primary">
                        Per-GTI Count Rates ({fullPreviewData.per_gti_rates.length} GTI{fullPreviewData.per_gti_rates.length !== 1 ? 's' : ''})
                      </Typography>
                      <TableContainer component={Paper} variant="outlined" sx={{ maxHeight: 200 }}>
                        <Table size="small" stickyHeader>
                          <TableHead>
                            <TableRow>
                              <TableCell>#</TableCell>
                              <TableCell>Start (s)</TableCell>
                              <TableCell>Stop (s)</TableCell>
                              <TableCell>Events</TableCell>
                              <TableCell>Duration (s)</TableCell>
                              <TableCell>Rate (cts/s)</TableCell>
                            </TableRow>
                          </TableHead>
                          <TableBody>
                            {fullPreviewData.per_gti_rates.map((gti, index) => (
                              <TableRow key={index}>
                                <TableCell>{index + 1}</TableCell>
                                <TableCell sx={{ fontFamily: 'monospace' }}>{gti.start.toFixed(6)}</TableCell>
                                <TableCell sx={{ fontFamily: 'monospace' }}>{gti.stop.toFixed(6)}</TableCell>
                                <TableCell>{gti.events.toLocaleString()}</TableCell>
                                <TableCell sx={{ fontFamily: 'monospace' }}>{gti.duration.toFixed(6)}</TableCell>
                                <TableCell sx={{ fontFamily: 'monospace' }}>{gti.rate.toFixed(6)}</TableCell>
                              </TableRow>
                            ))}
                          </TableBody>
                        </Table>
                      </TableContainer>
                    </>
                  )}

                  <Divider />

                  <Typography variant="subtitle2" color="primary">
                    Time Preview (first {fullPreviewData.times_preview.length} entries)
                  </Typography>
                  <TableContainer component={Paper} variant="outlined" sx={{ maxHeight: 200 }}>
                    <Table size="small" stickyHeader>
                      <TableHead>
                        <TableRow>
                          <TableCell>#</TableCell>
                          <TableCell>Time (s)</TableCell>
                        </TableRow>
                      </TableHead>
                      <TableBody>
                        {fullPreviewData.times_preview.map((time, index) => (
                          <TableRow key={index}>
                            <TableCell>{index + 1}</TableCell>
                            <TableCell sx={{ fontFamily: 'monospace' }}>{time.toFixed(6)}</TableCell>
                          </TableRow>
                        ))}
                      </TableBody>
                    </Table>
                  </TableContainer>
                </Box>
              )}

              {/* Energy & PI Tab */}
              {previewTabValue === 2 && (
                <Box sx={{ display: 'flex', flexDirection: 'column', gap: 2 }}>
                  <EnergyCalibration record={fullPreviewData.calibration} />
                  {/* Energy Section */}
                  <Typography variant="subtitle2" color="primary">Energy Data</Typography>
                  {fullPreviewData.has_energy ? (
                    <>
                      <Grid container spacing={2}>
                        <Grid size={6}>
                          <Typography variant="caption" sx={{
                            color: "text.secondary"
                          }}>Energy Range</Typography>
                          <Typography variant="body1" sx={{
                            fontFamily: "monospace"
                          }}>
                            {fullPreviewData.energy_range
                              ? `${fullPreviewData.energy_range[0].toFixed(5)} - ${fullPreviewData.energy_range[1].toFixed(5)} keV`
                              : 'N/A'}
                          </Typography>
                        </Grid>
                      </Grid>
                      {fullPreviewData.energy_preview && (
                        <>
                          <Typography variant="caption" sx={{
                            color: "text.secondary"
                          }}>
                            Energy Preview (first {fullPreviewData.energy_preview.length} entries)
                          </Typography>
                          <Box sx={{ display: 'flex', gap: 0.5, flexWrap: 'wrap' }}>
                            {fullPreviewData.energy_preview.map((energy, index) => (
                              <Chip
                                key={index}
                                label={energy === null ? 'Missing' : `${energy.toFixed(5)} keV`}
                                size="small"
                                variant="outlined"
                                color="success"
                              />
                            ))}
                          </Box>
                        </>
                      )}
                    </>
                  ) : (
                    <Alert severity="info">No energy data available in this EventList</Alert>
                  )}

                  <Divider />

                  {/* PI Section */}
                  <Typography variant="subtitle2" color="primary">PI (Pulse Invariant) Data</Typography>
                  {fullPreviewData.has_pi ? (
                    <>
                      <Grid container spacing={2}>
                        <Grid size={6}>
                          <Typography variant="caption" sx={{
                            color: "text.secondary"
                          }}>PI Range</Typography>
                          <Typography variant="body1" sx={{
                            fontFamily: "monospace"
                          }}>
                            {fullPreviewData.pi_range
                              ? `${fullPreviewData.pi_range[0]} - ${fullPreviewData.pi_range[1]}`
                              : 'N/A'}
                          </Typography>
                        </Grid>
                      </Grid>
                      {fullPreviewData.pi_preview && (
                        <>
                          <Typography variant="caption" sx={{
                            color: "text.secondary"
                          }}>
                            PI Preview (first {fullPreviewData.pi_preview.length} entries)
                          </Typography>
                          <Box sx={{ display: 'flex', gap: 0.5, flexWrap: 'wrap' }}>
                            {fullPreviewData.pi_preview.map((pi, index) => (
                              <Chip
                                key={index}
                                label={pi === null ? 'Missing' : pi.toString()}
                                size="small"
                                variant="outlined"
                                color="secondary"
                              />
                            ))}
                          </Box>
                        </>
                      )}
                    </>
                  ) : (
                    <Alert severity="info">No PI data available in this EventList</Alert>
                  )}
                </Box>
              )}

              {/* GTIs Tab */}
              {previewTabValue === 3 && (
                <Box sx={{ display: 'flex', flexDirection: 'column', gap: 2 }}>
                  <Typography variant="subtitle2" color="primary">
                    Good Time Intervals ({fullPreviewData.gti_count} GTI{fullPreviewData.gti_count !== 1 ? 's' : ''})
                  </Typography>
                  {fullPreviewData.total_gti_time && (
                    <Typography variant="body2" sx={{
                      color: "text.secondary"
                    }}>
                      Total GTI Time: {fullPreviewData.total_gti_time.toFixed(6)}s
                    </Typography>
                  )}
                  {fullPreviewData.gti_list && fullPreviewData.gti_list.length > 0 ? (
                    <TableContainer component={Paper} variant="outlined" sx={{ maxHeight: 300 }}>
                      <Table size="small" stickyHeader>
                        <TableHead>
                          <TableRow>
                            <TableCell>#</TableCell>
                            <TableCell>Start (s)</TableCell>
                            <TableCell>Stop (s)</TableCell>
                            <TableCell>Duration (s)</TableCell>
                          </TableRow>
                        </TableHead>
                        <TableBody>
                          {fullPreviewData.gti_list.map((gti, index) => (
                            <TableRow key={index}>
                              <TableCell>{index + 1}</TableCell>
                              <TableCell sx={{ fontFamily: 'monospace' }}>{gti[0].toFixed(6)}</TableCell>
                              <TableCell sx={{ fontFamily: 'monospace' }}>{gti[1].toFixed(6)}</TableCell>
                              <TableCell sx={{ fontFamily: 'monospace' }}>{(gti[1] - gti[0]).toFixed(6)}</TableCell>
                            </TableRow>
                          ))}
                        </TableBody>
                      </Table>
                    </TableContainer>
                  ) : (
                    <Alert severity="info">No GTI data available</Alert>
                  )}
                </Box>
              )}

              {/* Metadata Tab */}
              {previewTabValue === 4 && (
                <Box sx={{ display: 'flex', flexDirection: 'column', gap: 2 }}>
                  <Typography variant="subtitle2" color="primary">Mission Metadata</Typography>
                  <Grid container spacing={2}>
                    <Grid
                      size={{
                        xs: 6,
                        sm: 4
                      }}>
                      <Typography variant="caption" sx={{
                        color: "text.secondary"
                      }}>Mission</Typography>
                      <Typography variant="body1">{fullPreviewData.mission || 'N/A'}</Typography>
                    </Grid>
                    <Grid
                      size={{
                        xs: 6,
                        sm: 4
                      }}>
                      <Typography variant="caption" sx={{
                        color: "text.secondary"
                      }}>Instrument</Typography>
                      <Typography variant="body1">{fullPreviewData.instrument || 'N/A'}</Typography>
                    </Grid>
                    <Grid
                      size={{
                        xs: 6,
                        sm: 4
                      }}>
                      <Typography variant="caption" sx={{
                        color: "text.secondary"
                      }}>Detector ID</Typography>
                      <Typography variant="body1">{fullPreviewData.detector_id || 'N/A'}</Typography>
                    </Grid>
                  </Grid>

                  <Divider />

                  <Typography variant="subtitle2" color="primary">Time System</Typography>
                  <Grid container spacing={2}>
                    <Grid
                      size={{
                        xs: 6,
                        sm: 4
                      }}>
                      <Typography variant="caption" sx={{
                        color: "text.secondary"
                      }}>Time Reference</Typography>
                      <Typography variant="body1">{fullPreviewData.timeref || 'N/A'}</Typography>
                    </Grid>
                    <Grid
                      size={{
                        xs: 6,
                        sm: 4
                      }}>
                      <Typography variant="caption" sx={{
                        color: "text.secondary"
                      }}>Time System</Typography>
                      <Typography variant="body1">{fullPreviewData.timesys || 'N/A'}</Typography>
                    </Grid>
                    <Grid
                      size={{
                        xs: 6,
                        sm: 4
                      }}>
                      <Typography variant="caption" sx={{
                        color: "text.secondary"
                      }}>Ephemeris</Typography>
                      <Typography variant="body1">{fullPreviewData.ephem || 'N/A'}</Typography>
                    </Grid>
                  </Grid>

                  {fullPreviewData.additional_columns && fullPreviewData.additional_columns.length > 0 && (
                    <>
                      <Divider />
                      <Typography variant="subtitle2" color="primary">Additional Columns</Typography>
                      <Box sx={{ display: 'flex', gap: 1, flexWrap: 'wrap' }}>
                        {fullPreviewData.additional_columns.map((col, index) => (
                          <Chip key={index} label={col} size="small" variant="outlined" />
                        ))}
                      </Box>
                    </>
                  )}

                  {/* User Notes */}
                  {fullPreviewData.notes && (
                    <>
                      <Divider />
                      <Typography variant="subtitle2" color="primary">User Notes</Typography>
                      <Paper variant="outlined" sx={{ p: 2, bgcolor: 'action.hover' }}>
                        <Typography variant="body2" sx={{ whiteSpace: 'pre-wrap' }}>
                          {fullPreviewData.notes}
                        </Typography>
                      </Paper>
                    </>
                  )}
                </Box>
              )}

              {/* Header Tab */}
              {previewTabValue === 5 && (
                <Box sx={{ display: 'flex', flexDirection: 'column', gap: 2 }}>
                  {fullPreviewData.header_info && Object.keys(fullPreviewData.header_info).length > 0 ? (
                    <>
                      <Typography variant="subtitle2" color="primary">Key FITS Headers</Typography>
                      <Grid container spacing={2}>
                        {fullPreviewData.header_info.object && (
                          <Grid
                            size={{
                              xs: 6,
                              sm: 4
                            }}>
                            <Typography variant="caption" sx={{
                              color: "text.secondary"
                            }}>Object</Typography>
                            <Typography variant="body1">{fullPreviewData.header_info.object}</Typography>
                          </Grid>
                        )}
                        {fullPreviewData.header_info.obs_id && (
                          <Grid
                            size={{
                              xs: 6,
                              sm: 4
                            }}>
                            <Typography variant="caption" sx={{
                              color: "text.secondary"
                            }}>OBS_ID</Typography>
                            <Typography variant="body1">{fullPreviewData.header_info.obs_id}</Typography>
                          </Grid>
                        )}
                        {(fullPreviewData.header_info.ra_nom !== undefined || fullPreviewData.header_info.ra_obj !== undefined) && (
                          <Grid
                            size={{
                              xs: 6,
                              sm: 4
                            }}>
                            <Typography variant="caption" sx={{
                              color: "text.secondary"
                            }}>RA</Typography>
                            <Typography variant="body1" sx={{
                              fontFamily: "monospace"
                            }}>
                              {(fullPreviewData.header_info.ra_nom ?? fullPreviewData.header_info.ra_obj)?.toFixed(7) || 'N/A'}°
                            </Typography>
                          </Grid>
                        )}
                        {(fullPreviewData.header_info.dec_nom !== undefined || fullPreviewData.header_info.dec_obj !== undefined) && (
                          <Grid
                            size={{
                              xs: 6,
                              sm: 4
                            }}>
                            <Typography variant="caption" sx={{
                              color: "text.secondary"
                            }}>Dec</Typography>
                            <Typography variant="body1" sx={{
                              fontFamily: "monospace"
                            }}>
                              {(fullPreviewData.header_info.dec_nom ?? fullPreviewData.header_info.dec_obj)?.toFixed(7) || 'N/A'}°
                            </Typography>
                          </Grid>
                        )}
                        {fullPreviewData.header_info.exposure !== undefined && (
                          <Grid
                            size={{
                              xs: 6,
                              sm: 4
                            }}>
                            <Typography variant="caption" sx={{
                              color: "text.secondary"
                            }}>Exposure</Typography>
                            <Typography variant="body1" sx={{
                              fontFamily: "monospace"
                            }}>
                              {fullPreviewData.header_info.exposure?.toFixed(6) || 'N/A'}s
                            </Typography>
                          </Grid>
                        )}
                        {fullPreviewData.header_info.ontime !== undefined && (
                          <Grid
                            size={{
                              xs: 6,
                              sm: 4
                            }}>
                            <Typography variant="caption" sx={{
                              color: "text.secondary"
                            }}>Ontime</Typography>
                            <Typography variant="body1" sx={{
                              fontFamily: "monospace"
                            }}>
                              {fullPreviewData.header_info.ontime?.toFixed(6) || 'N/A'}s
                            </Typography>
                          </Grid>
                        )}
                        {fullPreviewData.header_info.livetime !== undefined && (
                          <Grid
                            size={{
                              xs: 6,
                              sm: 4
                            }}>
                            <Typography variant="caption" sx={{
                              color: "text.secondary"
                            }}>Livetime</Typography>
                            <Typography variant="body1" sx={{
                              fontFamily: "monospace"
                            }}>
                              {fullPreviewData.header_info.livetime?.toFixed(6) || 'N/A'}s
                            </Typography>
                          </Grid>
                        )}
                        {fullPreviewData.header_info.date_obs && (
                          <Grid
                            size={{
                              xs: 6,
                              sm: 4
                            }}>
                            <Typography variant="caption" sx={{
                              color: "text.secondary"
                            }}>DATE-OBS</Typography>
                            <Typography variant="body1">{fullPreviewData.header_info.date_obs}</Typography>
                          </Grid>
                        )}
                        {fullPreviewData.header_info.date_end && (
                          <Grid
                            size={{
                              xs: 6,
                              sm: 4
                            }}>
                            <Typography variant="caption" sx={{
                              color: "text.secondary"
                            }}>DATE-END</Typography>
                            <Typography variant="body1">{fullPreviewData.header_info.date_end}</Typography>
                          </Grid>
                        )}
                        {fullPreviewData.header_info.telescop && (
                          <Grid
                            size={{
                              xs: 6,
                              sm: 4
                            }}>
                            <Typography variant="caption" sx={{
                              color: "text.secondary"
                            }}>Telescope</Typography>
                            <Typography variant="body1">{fullPreviewData.header_info.telescop}</Typography>
                          </Grid>
                        )}
                        {fullPreviewData.header_info.instrume && (
                          <Grid
                            size={{
                              xs: 6,
                              sm: 4
                            }}>
                            <Typography variant="caption" sx={{
                              color: "text.secondary"
                            }}>Instrument</Typography>
                            <Typography variant="body1">{fullPreviewData.header_info.instrume}</Typography>
                          </Grid>
                        )}
                        {fullPreviewData.header_info.creator && (
                          <Grid
                            size={{
                              xs: 6,
                              sm: 4
                            }}>
                            <Typography variant="caption" sx={{
                              color: "text.secondary"
                            }}>Creator</Typography>
                            <Typography variant="body1">{fullPreviewData.header_info.creator}</Typography>
                          </Grid>
                        )}
                        {fullPreviewData.header_info.observer && (
                          <Grid
                            size={{
                              xs: 6,
                              sm: 4
                            }}>
                            <Typography variant="caption" sx={{
                              color: "text.secondary"
                            }}>Observer</Typography>
                            <Typography variant="body1">{fullPreviewData.header_info.observer}</Typography>
                          </Grid>
                        )}
                        {fullPreviewData.header_info.datamode && (
                          <Grid
                            size={{
                              xs: 6,
                              sm: 4
                            }}>
                            <Typography variant="caption" sx={{
                              color: "text.secondary"
                            }}>Data Mode</Typography>
                            <Typography variant="body1">{fullPreviewData.header_info.datamode}</Typography>
                          </Grid>
                        )}
                      </Grid>

                      {/* Raw Header Table */}
                      {fullPreviewData.header_info.raw_header && Object.keys(fullPreviewData.header_info.raw_header).length > 0 && (
                        <>
                          <Divider />
                          <Typography variant="subtitle2" color="primary">
                            Raw FITS Header ({Object.keys(fullPreviewData.header_info.raw_header).length} entries)
                          </Typography>
                          <TableContainer component={Paper} variant="outlined" sx={{ maxHeight: 300 }}>
                            <Table size="small" stickyHeader>
                              <TableHead>
                                <TableRow>
                                  <TableCell sx={{ fontWeight: 'bold', width: '30%' }}>Keyword</TableCell>
                                  <TableCell sx={{ fontWeight: 'bold' }}>Value</TableCell>
                                </TableRow>
                              </TableHead>
                              <TableBody>
                                {Object.entries(fullPreviewData.header_info.raw_header).map(([key, value]) => (
                                  <TableRow key={key}>
                                    <TableCell sx={{ fontFamily: 'monospace' }}>{key}</TableCell>
                                    <TableCell sx={{ fontFamily: 'monospace', wordBreak: 'break-word' }}>{value}</TableCell>
                                  </TableRow>
                                ))}
                              </TableBody>
                            </Table>
                          </TableContainer>
                        </>
                      )}
                    </>
                  ) : (
                    <Alert severity="info">No FITS header information available for this EventList</Alert>
                  )}
                </Box>
              )}

              {/* Validation Tab */}
              {previewTabValue === 6 && (
                <Box sx={{ display: 'flex', flexDirection: 'column', gap: 2 }}>
                  <Typography variant="subtitle2" color="primary">Data Quality Validation</Typography>
                  {fullPreviewData.validation_issues && fullPreviewData.validation_issues.length > 0 ? (
                    <>
                      {/* Summary */}
                      <Box sx={{ display: 'flex', gap: 1, mb: 1, flexWrap: 'wrap' }}>
                        {(() => {
                          const passed = fullPreviewData.validation_issues.filter((v: ValidationIssue) => v.status === 'pass');
                          const failed = fullPreviewData.validation_issues.filter((v: ValidationIssue) => v.status === 'fail');
                          const skipped = fullPreviewData.validation_issues.filter((v: ValidationIssue) => v.status === 'skip');
                          const errors = fullPreviewData.validation_issues.filter((v: ValidationIssue) => v.severity === 'error');
                          const warnings = fullPreviewData.validation_issues.filter((v: ValidationIssue) => v.severity === 'warning');
                          return (
                            <>
                              <Chip
                                label={`${passed.length} Passed`}
                                color="success"
                                size="small"
                                icon={<CheckCircleIcon />}
                              />
                              {failed.length > 0 && (
                                <Chip
                                  label={`${failed.length} Failed`}
                                  color="error"
                                  size="small"
                                  icon={<ErrorIcon />}
                                />
                              )}
                              {skipped.length > 0 && (
                                <Chip
                                  label={`${skipped.length} Skipped`}
                                  color="default"
                                  size="small"
                                />
                              )}
                              {errors.length > 0 && (
                                <Chip label={`${errors.length} Error${errors.length !== 1 ? 's' : ''}`} color="error" size="small" variant="outlined" />
                              )}
                              {warnings.length > 0 && (
                                <Chip label={`${warnings.length} Warning${warnings.length !== 1 ? 's' : ''}`} color="warning" size="small" variant="outlined" />
                              )}
                            </>
                          );
                        })()}
                      </Box>

                      {/* All Checks List */}
                      <TableContainer component={Paper} variant="outlined">
                        <Table size="small">
                          <TableHead>
                            <TableRow>
                              <TableCell sx={{ width: '8%' }}>Status</TableCell>
                              <TableCell sx={{ width: '22%' }}>Check</TableCell>
                              <TableCell sx={{ width: '45%' }}>Result</TableCell>
                              <TableCell sx={{ width: '15%' }}>Details</TableCell>
                            </TableRow>
                          </TableHead>
                          <TableBody>
                            {fullPreviewData.validation_issues.map((issue: ValidationIssue, index: number) => (
                              <TableRow
                                key={index}
                                sx={{
                                  backgroundColor: issue.status === 'pass'
                                    ? 'rgba(34, 197, 94, 0.06)'
                                    : issue.status === 'fail'
                                      ? 'rgba(239, 68, 68, 0.06)'
                                      : 'rgba(148, 163, 184, 0.06)'
                                }}
                              >
                                <TableCell>
                                  {issue.status === 'pass' && (
                                    <Chip label="PASS" size="small" color="success" sx={{ fontWeight: 'bold', minWidth: 60 }} />
                                  )}
                                  {issue.status === 'fail' && (
                                    <Chip
                                      label={issue.severity === 'error' ? 'FAIL' : 'WARN'}
                                      size="small"
                                      color={issue.severity === 'error' ? 'error' : 'warning'}
                                      sx={{ fontWeight: 'bold', minWidth: 60 }}
                                    />
                                  )}
                                  {issue.status === 'skip' && (
                                    <Chip label="SKIP" size="small" color="default" sx={{ fontWeight: 'bold', minWidth: 60 }} />
                                  )}
                                </TableCell>
                                <TableCell>
                                  <Typography variant="body2" sx={{
                                    fontWeight: "medium"
                                  }}>
                                    {issue.name || issue.type}
                                  </Typography>
                                  {issue.description && (
                                    <Typography
                                      variant="caption"
                                      sx={{
                                        color: "text.secondary",
                                        display: "block"
                                      }}>
                                      {issue.description}
                                    </Typography>
                                  )}
                                </TableCell>
                                <TableCell>
                                  <Typography variant="body2">{issue.message}</Typography>
                                </TableCell>
                                <TableCell sx={{ fontFamily: 'monospace' }}>
                                  {issue.status !== 'skip' && issue.total !== undefined && issue.total > 0 && (
                                    <Typography variant="body2">
                                      {issue.count?.toLocaleString() || 0} / {issue.total?.toLocaleString()}
                                    </Typography>
                                  )}
                                </TableCell>
                              </TableRow>
                            ))}
                          </TableBody>
                        </Table>
                      </TableContainer>
                    </>
                  ) : (
                    <Alert severity="info">
                      <Typography variant="body2">
                        No validation data available. Try reloading the event list.
                      </Typography>
                    </Alert>
                  )}
                </Box>
              )}
            </Box>
          ) : (
            <Typography sx={{
              color: "text.secondary"
            }}>No preview data available</Typography>
          )}
        </DialogContent>
        <DialogActions>
          <Button onClick={handleCloseFullPreview}>Close</Button>
        </DialogActions>
      </Dialog>

      {/* Save Format Selection Dialog */}
      <Dialog
        open={saveFormatDialogOpen}
        onClose={() => setSaveFormatDialogOpen(false)}
        maxWidth="xs"
        fullWidth
      >
        <DialogTitle>
          Choose Save Format
        </DialogTitle>
        <DialogContent>
          <Typography
            variant="body2"
            sx={{
              color: "text.secondary",
              mb: 2
            }}>
            Select a runtime-supported, reopen-verified format for &quot;{saveEventListName}&quot;:
          </Typography>
          {hdf5UnavailableReason && (
            <Alert severity="info" sx={{ mb: 2 }}>
              HDF5 unavailable: {hdf5UnavailableReason}
            </Alert>
          )}
          <FormControl component="fieldset">
            <RadioGroup
              value={selectedSaveFormat}
              onChange={(e) => setSelectedSaveFormat(e.target.value as LegacySaveFormat)}
            >
              {availableSaveFormats.includes('hdf5') && (
                <FormControlLabel
                  value="hdf5"
                  control={<Radio />}
                  label={
                    <Box>
                      <Typography variant="body1" sx={{
                        fontWeight: "medium"
                      }}>
                        HDF5 (Recommended)
                      </Typography>
                      <Typography variant="caption" sx={{
                        color: "text.secondary"
                      }}>
                        Versioned Stingray Explorer schema with scientific round-trip verification.
                      </Typography>
                    </Box>
                  }
                />
              )}
              {availableSaveFormats.includes('ecsv') && (
                <FormControlLabel
                  value="ecsv"
                  control={<Radio />}
                  label={
                    <Box>
                      <Typography variant="body1" sx={{
                        fontWeight: "medium"
                      }}>
                        ASCII ECSV
                      </Typography>
                      <Typography variant="caption" sx={{
                        color: "text.secondary"
                      }}>
                        Human-readable table with metadata and reopen verification.
                      </Typography>
                    </Box>
                  }
                  sx={{ mt: 1 }}
                />
              )}
            </RadioGroup>
          </FormControl>
        </DialogContent>
        <DialogActions>
          <Button onClick={() => setSaveFormatDialogOpen(false)}>Cancel</Button>
          <Button onClick={handleConfirmSave} variant="contained" color="primary">
            Choose Location
          </Button>
        </DialogActions>
      </Dialog>

      {/* CSS for refresh animation */}
      <style>{`
        @keyframes spin {
          from { transform: rotate(0deg); }
          to { transform: rotate(360deg); }
        }
      `}</style>
    </Box>
  );
};

export default DataIngestionPage;
