import {
  Alert,
  Box,
  Chip,
  Divider,
  Grid,
  Paper,
  Table,
  TableBody,
  TableCell,
  TableContainer,
  TableHead,
  TableRow,
  Typography,
} from '@mui/material';
import CheckCircleIcon from '@mui/icons-material/CheckCircle';
import ErrorIcon from '@mui/icons-material/Error';
import EnergyCalibration from '@/components/analysis/EnergyCalibration';
import { formatNumber, formatSpanSeconds } from '@/utils/numbers';
import type { EventListFullPreview, ValidationIssue } from '@/api/dataApi';

interface PreviewProps {
  data: EventListFullPreview;
}

export function Overview({ data }: PreviewProps) {
  return (
    <Box sx={{ display: 'flex', flexDirection: 'column', gap: 2 }}>
      <Grid container spacing={2}>
        <Grid
          size={{
            xs: 6,
            sm: 3
          }}>
          <Paper variant="outlined" sx={{ p: 2, textAlign: 'center' }}>
            <Typography variant="h4" color="primary">
              {formatNumber(data.n_events)}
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
              {data.duration == null ? 'N/A' : formatSpanSeconds(data.duration, 6) + 's'}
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
              {data.mean_count_rate?.toFixed(6) || 'N/A'}
            </Typography>
            <Typography variant="caption" sx={{
              color: "text.secondary"
            }}>Elapsed-time rate (cts/s)</Typography>
            {data.good_time_count_rate !== undefined && (
              <Typography variant="body2">Good-time rate {data.good_time_count_rate.toFixed(6)} cts/s</Typography>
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
              {data.gti_count}
            </Typography>
            <Typography variant="caption" sx={{
              color: "text.secondary"
            }}>GTI Count</Typography>
          </Paper>
        </Grid>
      </Grid>

      <Box sx={{ display: 'flex', gap: 1, flexWrap: 'wrap' }}>
        <Chip label="Time" color="primary" />
        {data.has_energy && <Chip label="Energy" color="success" />}
        {data.has_pi && <Chip label="PI" color="secondary" />}
        {data.mission && <Chip label={data.mission} variant="outlined" />}
        {data.instrument && <Chip label={data.instrument} variant="outlined" />}
      </Box>
    </Box>
  );
}

export function TimeData({ data }: PreviewProps) {
  return (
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
          }}>Start Time (s)</Typography>
          <Typography variant="body1" sx={{
            fontFamily: "monospace"
          }}>
            {data.time_range[0] ?? 'N/A'}
          </Typography>
        </Grid>
        <Grid
          size={{
            xs: 6,
            sm: 4
          }}>
          <Typography variant="caption" sx={{
            color: "text.secondary"
          }}>End Time (s)</Typography>
          <Typography variant="body1" sx={{
            fontFamily: "monospace"
          }}>
            {data.time_range[1] ?? 'N/A'}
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
            {data.mjdref || 'N/A'}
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
            {data.min_time_diff?.toExponential(6) || 'N/A'}s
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
            {data.max_time_diff?.toExponential(6) || 'N/A'}s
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
            {data.mean_time_diff?.toExponential(6) || 'N/A'}s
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
            {data.median_time_diff?.toExponential(6) || 'N/A'}s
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
            {data.std_time_diff?.toExponential(6) || 'N/A'}s
          </Typography>
        </Grid>
      </Grid>

      {/* Per-GTI Rates */}
      {data.per_gti_rates && data.per_gti_rates.length > 0 && (
        <>
          <Divider />
          <Typography variant="subtitle2" color="primary">
            Per-GTI Count Rates ({data.per_gti_rates.length} GTI{data.per_gti_rates.length !== 1 ? 's' : ''})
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
                {data.per_gti_rates.map((gti, index) => (
                  <TableRow key={index}>
                    <TableCell>{index + 1}</TableCell>
                    <TableCell sx={{ fontFamily: 'monospace' }}>{gti.start}</TableCell>
                    <TableCell sx={{ fontFamily: 'monospace' }}>{gti.stop}</TableCell>
                    <TableCell>{gti.events.toLocaleString()}</TableCell>
                    <TableCell sx={{ fontFamily: 'monospace' }}>{gti.duration}</TableCell>
                    <TableCell sx={{ fontFamily: 'monospace' }}>{gti.rate?.toFixed(6) ?? 'N/A'}</TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          </TableContainer>
        </>
      )}

      <Divider />

      <Typography variant="subtitle2" color="primary">
        Time Preview (first {data.times_preview.length} entries)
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
            {data.times_preview.map((time, index) => (
              <TableRow key={index}>
                <TableCell>{index + 1}</TableCell>
                <TableCell sx={{ fontFamily: 'monospace' }}>{time}</TableCell>
              </TableRow>
            ))}
          </TableBody>
        </Table>
      </TableContainer>
    </Box>
  );
}

export function EnergyAndPi({ data }: PreviewProps) {
  return (
    <Box sx={{ display: 'flex', flexDirection: 'column', gap: 2 }}>
      <EnergyCalibration record={data.calibration} />
      {/* Energy Section */}
      <Typography variant="subtitle2" color="primary">Energy Data</Typography>
      {data.has_energy ? (
        <>
          <Grid container spacing={2}>
            <Grid size={6}>
              <Typography variant="caption" sx={{
                color: "text.secondary"
              }}>Energy Range</Typography>
              <Typography variant="body1" sx={{
                fontFamily: "monospace"
              }}>
                {data.energy_range
                  ? `${data.energy_range[0].toFixed(5)} - ${data.energy_range[1].toFixed(5)} keV`
                  : 'N/A'}
              </Typography>
            </Grid>
          </Grid>
          {data.energy_preview && (
            <>
              <Typography variant="caption" sx={{
                color: "text.secondary"
              }}>
                Energy Preview (first {data.energy_preview.length} entries)
              </Typography>
              <Box sx={{ display: 'flex', gap: 0.5, flexWrap: 'wrap' }}>
                {data.energy_preview.map((energy, index) => (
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
      {data.has_pi ? (
        <>
          <Grid container spacing={2}>
            <Grid size={6}>
              <Typography variant="caption" sx={{
                color: "text.secondary"
              }}>PI Range</Typography>
              <Typography variant="body1" sx={{
                fontFamily: "monospace"
              }}>
                {data.pi_range
                  ? `${data.pi_range[0]} - ${data.pi_range[1]}`
                  : 'N/A'}
              </Typography>
            </Grid>
          </Grid>
          {data.pi_preview && (
            <>
              <Typography variant="caption" sx={{
                color: "text.secondary"
              }}>
                PI Preview (first {data.pi_preview.length} entries)
              </Typography>
              <Box sx={{ display: 'flex', gap: 0.5, flexWrap: 'wrap' }}>
                {data.pi_preview.map((pi, index) => (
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
  );
}

export function GoodTimeIntervals({ data }: PreviewProps) {
  return (
    <Box sx={{ display: 'flex', flexDirection: 'column', gap: 2 }}>
      <Typography variant="subtitle2" color="primary">
        Good Time Intervals ({data.gti_count} GTI{data.gti_count !== 1 ? 's' : ''})
      </Typography>
      {data.total_gti_time != null && (
        <Typography variant="body2" sx={{
          color: "text.secondary"
        }}>
          Total GTI Time: {data.total_gti_time}s
        </Typography>
      )}
      {data.gti_list && data.gti_list.length > 0 ? (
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
              {data.gti_list.map((gti, index) => (
                <TableRow key={index}>
                  <TableCell>{index + 1}</TableCell>
                  <TableCell sx={{ fontFamily: 'monospace' }}>{gti[0]}</TableCell>
                  <TableCell sx={{ fontFamily: 'monospace' }}>{gti[1]}</TableCell>
                  <TableCell sx={{ fontFamily: 'monospace' }}>{(gti[1] - gti[0])}</TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        </TableContainer>
      ) : (
        <Alert severity="info">No GTI data available</Alert>
      )}
    </Box>
  );
}

export function Metadata({ data }: PreviewProps) {
  return (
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
          <Typography variant="body1">{data.mission || 'N/A'}</Typography>
        </Grid>
        <Grid
          size={{
            xs: 6,
            sm: 4
          }}>
          <Typography variant="caption" sx={{
            color: "text.secondary"
          }}>Instrument</Typography>
          <Typography variant="body1">{data.instrument || 'N/A'}</Typography>
        </Grid>
        <Grid
          size={{
            xs: 6,
            sm: 4
          }}>
          <Typography variant="caption" sx={{
            color: "text.secondary"
          }}>Detector ID</Typography>
          <Typography variant="body1">{data.detector_id || 'N/A'}</Typography>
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
          <Typography variant="body1">{data.timeref || 'N/A'}</Typography>
        </Grid>
        <Grid
          size={{
            xs: 6,
            sm: 4
          }}>
          <Typography variant="caption" sx={{
            color: "text.secondary"
          }}>Time System</Typography>
          <Typography variant="body1">{data.timesys || 'N/A'}</Typography>
        </Grid>
        <Grid
          size={{
            xs: 6,
            sm: 4
          }}>
          <Typography variant="caption" sx={{
            color: "text.secondary"
          }}>Ephemeris</Typography>
          <Typography variant="body1">{data.ephem || 'N/A'}</Typography>
        </Grid>
      </Grid>

      {data.additional_columns && data.additional_columns.length > 0 && (
        <>
          <Divider />
          <Typography variant="subtitle2" color="primary">Additional Columns</Typography>
          <Box sx={{ display: 'flex', gap: 1, flexWrap: 'wrap' }}>
            {data.additional_columns.map((col, index) => (
              <Chip key={index} label={col} size="small" variant="outlined" />
            ))}
          </Box>
        </>
      )}

      {/* User Notes */}
      {data.notes && (
        <>
          <Divider />
          <Typography variant="subtitle2" color="primary">User Notes</Typography>
          <Paper variant="outlined" sx={{ p: 2, bgcolor: 'action.hover' }}>
            <Typography variant="body2" sx={{ whiteSpace: 'pre-wrap' }}>
              {data.notes}
            </Typography>
          </Paper>
        </>
      )}
    </Box>
  );
}

export function FitsHeader({ data }: PreviewProps) {
  return (
    <Box sx={{ display: 'flex', flexDirection: 'column', gap: 2 }}>
      {data.header_info && Object.keys(data.header_info).length > 0 ? (
        <>
          <Typography variant="subtitle2" color="primary">Key FITS Headers</Typography>
          <Grid container spacing={2}>
            {data.header_info.object && (
              <Grid
                size={{
                  xs: 6,
                  sm: 4
                }}>
                <Typography variant="caption" sx={{
                  color: "text.secondary"
                }}>Object</Typography>
                <Typography variant="body1">{data.header_info.object}</Typography>
              </Grid>
            )}
            {data.header_info.obs_id && (
              <Grid
                size={{
                  xs: 6,
                  sm: 4
                }}>
                <Typography variant="caption" sx={{
                  color: "text.secondary"
                }}>OBS_ID</Typography>
                <Typography variant="body1">{data.header_info.obs_id}</Typography>
              </Grid>
            )}
            {(data.header_info.ra_nom !== undefined || data.header_info.ra_obj !== undefined) && (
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
                  {(data.header_info.ra_nom ?? data.header_info.ra_obj)?.toFixed(7) || 'N/A'}°
                </Typography>
              </Grid>
            )}
            {(data.header_info.dec_nom !== undefined || data.header_info.dec_obj !== undefined) && (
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
                  {(data.header_info.dec_nom ?? data.header_info.dec_obj)?.toFixed(7) || 'N/A'}°
                </Typography>
              </Grid>
            )}
            {data.header_info.exposure !== undefined && (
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
                  {data.header_info.exposure?.toFixed(6) || 'N/A'}s
                </Typography>
              </Grid>
            )}
            {data.header_info.ontime !== undefined && (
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
                  {data.header_info.ontime?.toFixed(6) || 'N/A'}s
                </Typography>
              </Grid>
            )}
            {data.header_info.livetime !== undefined && (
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
                  {data.header_info.livetime?.toFixed(6) || 'N/A'}s
                </Typography>
              </Grid>
            )}
            {data.header_info.date_obs && (
              <Grid
                size={{
                  xs: 6,
                  sm: 4
                }}>
                <Typography variant="caption" sx={{
                  color: "text.secondary"
                }}>DATE-OBS</Typography>
                <Typography variant="body1">{data.header_info.date_obs}</Typography>
              </Grid>
            )}
            {data.header_info.date_end && (
              <Grid
                size={{
                  xs: 6,
                  sm: 4
                }}>
                <Typography variant="caption" sx={{
                  color: "text.secondary"
                }}>DATE-END</Typography>
                <Typography variant="body1">{data.header_info.date_end}</Typography>
              </Grid>
            )}
            {data.header_info.telescop && (
              <Grid
                size={{
                  xs: 6,
                  sm: 4
                }}>
                <Typography variant="caption" sx={{
                  color: "text.secondary"
                }}>Telescope</Typography>
                <Typography variant="body1">{data.header_info.telescop}</Typography>
              </Grid>
            )}
            {data.header_info.instrume && (
              <Grid
                size={{
                  xs: 6,
                  sm: 4
                }}>
                <Typography variant="caption" sx={{
                  color: "text.secondary"
                }}>Instrument</Typography>
                <Typography variant="body1">{data.header_info.instrume}</Typography>
              </Grid>
            )}
            {data.header_info.creator && (
              <Grid
                size={{
                  xs: 6,
                  sm: 4
                }}>
                <Typography variant="caption" sx={{
                  color: "text.secondary"
                }}>Creator</Typography>
                <Typography variant="body1">{data.header_info.creator}</Typography>
              </Grid>
            )}
            {data.header_info.observer && (
              <Grid
                size={{
                  xs: 6,
                  sm: 4
                }}>
                <Typography variant="caption" sx={{
                  color: "text.secondary"
                }}>Observer</Typography>
                <Typography variant="body1">{data.header_info.observer}</Typography>
              </Grid>
            )}
            {data.header_info.datamode && (
              <Grid
                size={{
                  xs: 6,
                  sm: 4
                }}>
                <Typography variant="caption" sx={{
                  color: "text.secondary"
                }}>Data Mode</Typography>
                <Typography variant="body1">{data.header_info.datamode}</Typography>
              </Grid>
            )}
          </Grid>

          {/* Raw Header Table */}
          {data.header_info.raw_header && Object.keys(data.header_info.raw_header).length > 0 && (
            <>
              <Divider />
              <Typography variant="subtitle2" color="primary">
                Raw FITS Header ({Object.keys(data.header_info.raw_header).length} entries)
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
                    {Object.entries(data.header_info.raw_header).map(([key, value]) => (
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
  );
}

export function Validation({ data }: PreviewProps) {
  return (
    <Box sx={{ display: 'flex', flexDirection: 'column', gap: 2 }}>
      <Typography variant="subtitle2" color="primary">Data Quality Validation</Typography>
      {data.validation_issues && data.validation_issues.length > 0 ? (
        <>
          {/* Summary */}
          <Box sx={{ display: 'flex', gap: 1, mb: 1, flexWrap: 'wrap' }}>
            {(() => {
              const passed = data.validation_issues.filter((v: ValidationIssue) => v.status === 'pass');
              const failed = data.validation_issues.filter((v: ValidationIssue) => v.status === 'fail');
              const skipped = data.validation_issues.filter((v: ValidationIssue) => v.status === 'skip');
              const errors = data.validation_issues.filter((v: ValidationIssue) => v.severity === 'error');
              const warnings = data.validation_issues.filter((v: ValidationIssue) => v.severity === 'warning');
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
                {data.validation_issues.map((issue: ValidationIssue, index: number) => (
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
  );
}
