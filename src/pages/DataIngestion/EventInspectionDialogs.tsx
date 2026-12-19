import {
  Alert,
  Box,
  Button,
  Chip,
  CircularProgress,
  Dialog,
  DialogActions,
  DialogContent,
  DialogTitle,
  Divider,
  Grid,
  IconButton,
  Paper,
  Tab,
  Table,
  TableBody,
  TableCell,
  TableContainer,
  TableHead,
  TableRow,
  Tabs,
  Typography,
} from '@mui/material';
import CloseIcon from '@mui/icons-material/Close';
import VisibilityIcon from '@mui/icons-material/Visibility';
import EnergyCalibration from '@/components/analysis/EnergyCalibration';
import { formatNumber, formatSpanSeconds } from '@/utils/numbers';
import type { EventListFullPreview, EventListInfo } from '@/api/dataApi';
import * as Preview from './EventPreviewTabs';

interface InspectionProps<T> {
  open: boolean;
  loading: boolean;
  data: T | null;
  onClose: () => void;
}

export function EventDetailsDialog({ open, loading, data, onClose }: InspectionProps<EventListInfo>) {
  return (
    <Dialog
      open={open}
      onClose={onClose}
      maxWidth="md"
      fullWidth
    >
      <DialogTitle sx={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
        <Typography variant="h6" component="span">
          Event List Details: {data?.name || ''}
        </Typography>
        <IconButton aria-label="Close event details" onClick={onClose} size="small">
          <CloseIcon />
        </IconButton>
      </DialogTitle>
      <DialogContent dividers>
        {loading ? (
          <Box sx={{ display: 'flex', justifyContent: 'center', py: 4 }}>
            <CircularProgress />
          </Box>
        ) : data ? (
          <Box sx={{ display: 'flex', flexDirection: 'column', gap: 3 }}>
            {data.gti_warnings?.map((message) => (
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
                  <Typography variant="body1">{formatNumber(data.n_events)}</Typography>
                </Grid>
                <Grid
                  size={{
                    xs: 6,
                    sm: 4
                  }}>
                  <Typography variant="caption" sx={{
                    color: "text.secondary"
                  }}>Photon span</Typography>
                  <Typography variant="body1">{data.duration == null ? 'N/A' : formatSpanSeconds(data.duration, 6) + 's'}</Typography>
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
                    {data.mean_count_rate?.toFixed(6) || 'N/A'} cts/s
                  </Typography>
                  {data.good_time_count_rate !== undefined && (
                    <Typography variant="body2">Good-time rate {data.good_time_count_rate.toFixed(6)} cts/s</Typography>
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
                  <Typography variant="body1">{data.mjdref || 'N/A'}</Typography>
                </Grid>
                {data.mission && (
                  <Grid
                    size={{
                      xs: 6,
                      sm: 4
                    }}>
                    <Typography variant="caption" sx={{
                      color: "text.secondary"
                    }}>Mission</Typography>
                    <Typography variant="body1">{data.mission}</Typography>
                  </Grid>
                )}
                {data.instrument && (
                  <Grid
                    size={{
                      xs: 6,
                      sm: 4
                    }}>
                    <Typography variant="caption" sx={{
                      color: "text.secondary"
                    }}>Instrument</Typography>
                    <Typography variant="body1">{data.instrument}</Typography>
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
                  }}>Start Time (s)</Typography>
                  <Typography variant="body1">{data.time_range[0] ?? 'N/A'}</Typography>
                </Grid>
                <Grid
                  size={{
                    xs: 6,
                    sm: 4
                  }}>
                  <Typography variant="caption" sx={{
                    color: "text.secondary"
                  }}>End Time (s)</Typography>
                  <Typography variant="body1">{data.time_range[1] ?? 'N/A'}</Typography>
                </Grid>
                {data.min_time_diff !== undefined && (
                  <Grid
                    size={{
                      xs: 6,
                      sm: 4
                    }}>
                    <Typography variant="caption" sx={{
                      color: "text.secondary"
                    }}>Min Time Diff</Typography>
                    <Typography variant="body1">{data.min_time_diff.toExponential(6)}s</Typography>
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
                {data.has_energy && (
                  <Chip
                    label={`Energy${data.energy_range ? ` (${data.energy_range[0].toFixed(4)}-${data.energy_range[1].toFixed(4)} keV)` : ''}`}
                    color="success"
                    size="small"
                  />
                )}
                {data.has_pi && (
                  <Chip
                    label={`PI${data.pi_range ? ` (${data.pi_range[0]}-${data.pi_range[1]})` : ''}`}
                    color="secondary"
                    size="small"
                  />
                )}
              </Box>
              <EnergyCalibration record={data.calibration} />
            </Box>

            {/* GTI Table */}
            {data.gti_list && data.gti_list.length > 0 && (
              <>
                <Divider />
                <Box>
                  <Typography variant="subtitle2" color="primary" gutterBottom>
                    Good Time Intervals ({data.gti_count} GTI{data.gti_count !== 1 ? 's' : ''})
                    {data.total_gti_time != null && (
                      <Typography
                        component="span"
                        variant="body2"
                        sx={{
                          color: "text.secondary",
                          ml: 1
                        }}>
                        Total: {data.total_gti_time}s
                      </Typography>
                    )}
                  </Typography>
                  <TableContainer component={Paper} variant="outlined" sx={{ maxHeight: 200 }}>
                    <Table size="small" stickyHeader>
                      <TableHead>
                        <TableRow>
                          <TableCell>#</TableCell>
                          <TableCell>Start (s)</TableCell>
                          <TableCell>Stop (s)</TableCell>
                          <TableCell>Duration</TableCell>
                        </TableRow>
                      </TableHead>
                      <TableBody>
                        {data.gti_list.map((gti, index) => (
                          <TableRow key={index}>
                            <TableCell>{index + 1}</TableCell>
                            <TableCell>{gti[0]}</TableCell>
                            <TableCell>{gti[1]}</TableCell>
                            <TableCell>{(gti[1] - gti[0])}s</TableCell>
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
        <Button onClick={onClose}>Close</Button>
      </DialogActions>
    </Dialog>
  );
}

interface FullPreviewProps extends InspectionProps<EventListFullPreview> {
  tab: number;
  onTabChange: (value: number) => void;
}

export function FullPreviewDialog({ open, loading, data, onClose, tab, onTabChange }: FullPreviewProps) {
  return (
    <Dialog
      open={open}
      onClose={onClose}
      maxWidth="lg"
      fullWidth
    >
      <DialogTitle sx={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
        <Box component="span" sx={{ display: 'flex', alignItems: 'center', gap: 1 }}>
          <VisibilityIcon color="secondary" />
          <Typography variant="h6" component="span">
            Full Preview: {data?.name || ''}
          </Typography>
        </Box>
        <IconButton aria-label="Close full preview" onClick={onClose} size="small">
          <CloseIcon />
        </IconButton>
      </DialogTitle>
      <DialogContent dividers>
        {loading ? (
          <Box sx={{ display: 'flex', justifyContent: 'center', py: 4 }}>
            <CircularProgress />
          </Box>
        ) : data ? (
          <Box>
            {data.gti_warnings?.map((message) => (
              <Alert severity="warning" key={message} sx={{ mb: 1 }}>{message}</Alert>
            ))}
            {/* Tabs for different sections */}
            <Tabs
              value={tab}
              onChange={(_, newValue) => onTabChange(newValue)}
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

            {tab === 0 && <Preview.Overview data={data} />}
            {tab === 1 && <Preview.TimeData data={data} />}
            {tab === 2 && <Preview.EnergyAndPi data={data} />}
            {tab === 3 && <Preview.GoodTimeIntervals data={data} />}
            {tab === 4 && <Preview.Metadata data={data} />}
            {tab === 5 && <Preview.FitsHeader data={data} />}
            {tab === 6 && <Preview.Validation data={data} />}
          </Box>
        ) : (
          <Typography sx={{
            color: "text.secondary"
          }}>No preview data available</Typography>
        )}
      </DialogContent>
      <DialogActions>
        <Button onClick={onClose}>Close</Button>
      </DialogActions>
    </Dialog>
  );
}
