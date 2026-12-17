/** Exercise the real listing dialog without needing a live catalog search. */
import React from 'react';
import { createRoot } from 'react-dom/client';
import FileBrowserDialog from '../src/pages/DataIngestion/FileBrowserDialog';

export function mountObservationDialog() {
  const host = document.createElement('div');
  document.body.appendChild(host);
  const root = createRoot(host);
  const close = () => {
    root.unmount();
    host.remove();
  };
  return {
    close,
    show(obsid: string) {
      root.render(
        <FileBrowserDialog open mission="NICER" obsid={obsid} obsTime="60000"
          targetName="Validation" onClose={close} />
      );
    },
  };
}
