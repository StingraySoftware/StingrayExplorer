import type { WebContents } from 'electron';

/** Only replacing the owned main document invalidates its registered bridge. */
export function watchWorkspaceDocument(
  contents: Pick<WebContents, 'on' | 'removeListener'>,
  unavailable: () => void
): () => void {
  const navigationStarted = (details: { isMainFrame: boolean; isSameDocument: boolean }): void => {
    if (details.isMainFrame && !details.isSameDocument) unavailable();
  };
  const rendererGone = (): void => unavailable();
  // did-start-loading describes the loading spinner, not document lifetime:
  // hash/history navigation and subframe activity must retain the main bridge.
  contents.on('did-start-navigation', navigationStarted);
  contents.on('render-process-gone', rendererGone);
  return () => {
    contents.removeListener('did-start-navigation', navigationStarted);
    contents.removeListener('render-process-gone', rendererGone);
  };
}
