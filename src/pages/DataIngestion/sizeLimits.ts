import type { BatchFileSizeInfo, FileSizeInfo } from '@/api/dataApi';

// Match MAX_FITS_INSPECT_BYTES and MAX_ARCHIVE_DOWNLOAD_BYTES. The backend
// enforces both caps, including the decoded limit that the UI cannot predict.
const eventLimit = 8 * 1024 ** 3;
const archiveLimit = 20 * 1024 ** 3;

// MAX_EXPORT_ROWS applies to the complete stored table, regardless of plot stride.
export function exportRowWarning(rows: number, kind: 'event' | 'lightcurve'): string | null {
  if (rows <= 2_000_000) return null;
  return kind === 'event'
    ? 'This event list exceeds the 2 million row export limit. For FITS events, load a smaller time or event range to export.'
    : 'This table exceeds the 2 million row export limit. To export a light curve, choose a table with fewer bins.';
}

export function exceedsEventLimit(bytes: number): boolean {
  return bytes > eventLimit;
}

export function archiveSizeWarning(estimatedBytes: number): string | null {
  if (estimatedBytes > archiveLimit) {
    return 'The listed size exceeds the 20 GiB download limit. Choose a smaller file if this estimate is correct.';
  }
  return exceedsEventLimit(estimatedBytes)
    ? 'The listed size exceeds the 8 GiB event input limit. You can save the file, but loading it here would require a smaller input.'
    : null;
}

export function downloadGuidance(sizeBytes: number): string {
  return exceedsEventLimit(sizeBytes)
    ? 'The file was saved. It exceeds the 8 GiB event input limit, even for partial loading.'
    : 'The file was securely saved. Use "Local File" to open it.';
}

export function recommendPartialLoading(info: Pick<FileSizeInfo, 'recommend_lazy' | 'file_size_bytes'>): boolean {
  return info.recommend_lazy && !exceedsEventLimit(info.file_size_bytes);
}

export function batchFileOverLimit(file: Pick<BatchFileSizeInfo, 'size_mb' | 'size_bytes'>): boolean {
  // Older backends only report MiB rounded to one decimal place.
  return file.size_bytes == null
    ? file.size_mb > eventLimit / 1024 ** 2
    : exceedsEventLimit(file.size_bytes);
}
