import { act, render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { Outlet, RouterProvider, createMemoryRouter } from 'react-router';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { useLogStore } from '@/store/logStore';
import RouteErrorView, { withPageErrorBoundary } from './RouteErrorView';

const Shell = () => (
  <div>
    <nav>Application shell</nav>
    <Outlet />
  </div>
);

const Broken = (): never => {
  throw new Error('spectrum payload was malformed');
};

function renderAt(path: string) {
  const router = createMemoryRouter(
    [
      {
        path: '/',
        element: <Shell />,
        errorElement: <RouteErrorView scope="app" />,
        children: [
          withPageErrorBoundary([
            { index: true, element: <p>Home page</p> },
            { path: 'broken', element: <Broken /> },
          ]),
        ],
      },
    ],
    { initialEntries: [path] },
  );
  render(<RouterProvider router={router} />);
  return router;
}

beforeEach(() => {
  useLogStore.getState().clearLogs();
  // React reports caught render errors to the console; keep the output clean.
  vi.spyOn(console, 'error').mockImplementation(() => undefined);
  vi.spyOn(console, 'warn').mockImplementation(() => undefined);
});

afterEach(() => {
  vi.restoreAllMocks();
});

it('keeps the application shell when one page throws while rendering', () => {
  renderAt('/broken');
  expect(screen.getByText('Application shell')).toBeInTheDocument();
  const alert = screen.getByRole('alert');
  expect(alert).toHaveTextContent('This page stopped working');
  expect(alert).toHaveTextContent('spectrum payload was malformed');
  expect(
    useLogStore
      .getState()
      .logs.some(
        (entry) =>
          entry.level === 'error' &&
          entry.source === 'frontend' &&
          entry.message.includes('spectrum payload was malformed'),
      ),
  ).toBe(true);
});

it('recovers when the user leaves the failed page', async () => {
  const router = renderAt('/broken');
  await userEvent.click(screen.getByRole('button', { name: /go to home/i }));
  expect(router.state.location.pathname).toBe('/');
  expect(screen.getByText('Home page')).toBeInTheDocument();
  expect(screen.queryByRole('alert')).not.toBeInTheDocument();
  await act(() => router.navigate('/broken'));
  expect(screen.getByRole('alert')).toHaveTextContent('spectrum payload was malformed');
});

it('keeps unsaved work behind the reload gate when the layout itself fails', async () => {
  const { markWorkspaceChanged, resetWorkspaceChanges } = await import('@/api/workspaceChanges');
  const BrokenShell = (): never => {
    throw new Error('layout failed');
  };
  const router = createMemoryRouter([
    { path: '/', element: <BrokenShell />, errorElement: <RouteErrorView scope="app" /> },
  ]);
  render(<RouterProvider router={router} />);
  expect(screen.getByRole('alert')).toHaveTextContent('Stingray Explorer stopped working');

  const unload = () => {
    const event = new Event('beforeunload', { cancelable: true });
    window.dispatchEvent(event);
    return event.defaultPrevented;
  };
  resetWorkspaceChanges();
  expect(unload()).toBe(false);
  markWorkspaceChanged('test edit');
  // Cancelling the unload is what sends Electron's reload through the
  // unsaved-work gate; without it the reload would discard the edit.
  expect(unload()).toBe(true);
  resetWorkspaceChanges();
});
