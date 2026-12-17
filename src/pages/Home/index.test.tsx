import { expect, it } from 'vitest';
import { screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { useLocation } from 'react-router';
import { renderWithProviders } from '@/test/testUtils';
import HomePage from './index';

function CurrentRoute() {
  return <output data-testid="route">{useLocation().pathname}</output>;
}

it('opens each home shortcut at its working analysis route', async () => {
  renderWithProviders(<><HomePage /><CurrentRoute /></>);
  for (const [label, route] of [
    ['Load Data', '/data-ingestion'], ['QuickLook Analysis', '/quicklook/power-spectrum'],
    ['Pulsar Analysis', '/pulsar/search'], ['Modeling', '/modeling/builder'],
    ['Simulator', '/simulator'], ['Utilities', '/utilities/gti'],
  ]) {
    await userEvent.click(screen.getByRole('button', { name: new RegExp(label) }));
    expect(screen.getByTestId('route').textContent).toBe(route);
  }
});
