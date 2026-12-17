import { fireEvent, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { useLocation } from 'react-router';
import { beforeEach, expect, it } from 'vitest';
import { renderWithProviders } from '@/test/testUtils';
import { getWorkspaceChanges, resetWorkspaceChanges } from '@/api/workspaceChanges';
import { restoreWorkspaceSession, setWorkspaceFields } from '@/api/workspaceSession';
import { useUIStore } from '@/store/uiStore';
import Header from './Header';
import Sidebar from './Sidebar';

function CurrentPath() {
  return <output>{useLocation().pathname}</output>;
}

function renderHeader() {
  renderWithProviders(<>
    <Header sidebarOpen={false} rightToolbarOpen onToggleSidebar={() => {}} onToggleRightToolbar={() => {}} />
    <CurrentPath />
  </>);
}

beforeEach(() => {
  restoreWorkspaceSession();
  useUIStore.setState({ searchOpen: false, searchQuery: '' });
  resetWorkspaceChanges();
});

it('navigates through actual QuickLook groups without marking an edit', async () => {
  renderWithProviders(<><Sidebar open onSubmenuStateChange={() => {}} /><CurrentPath /></>);
  await userEvent.click(screen.getByText('QuickLook Analysis'));
  await userEvent.click(screen.getByText('Colour Diagrams'));
  expect(screen.getByText('/quicklook/color-diagrams')).toBeInTheDocument();
  await userEvent.click(screen.getByRole('button', { name: 'Close submenu' }));
  expect(getWorkspaceChanges().dirty).toBe(false);
  setWorkspaceFields({ 'QuickLook/TimeLags:outputName': 'draft' });
  await userEvent.click(screen.getByText('Home'));
  expect(getWorkspaceChanges().dirty).toBe(true);
});

it.each([{ ctrlKey: true }, { metaKey: true }])('opens search with %o and selects a keyboard match', async (modifier) => {
  renderHeader();
  fireEvent.keyDown(window, { ...modifier, key: 'k' });
  const input = screen.getByRole('combobox', { name: 'Search pages' });
  fireEvent.change(input, { target: { value: 'no such page' } });
  expect(screen.getByText('No matching pages')).toBeInTheDocument();
  fireEvent.keyDown(input, { key: 'Enter' });
  expect(screen.getByText('/')).toBeInTheDocument();
  fireEvent.change(input, { target: { value: 'cross spectrum' } });
  expect(screen.getAllByRole('option')).toHaveLength(2);
  fireEvent.keyDown(input, { key: 'ArrowDown' });
  fireEvent.keyDown(input, { key: 'Enter' });
  expect(screen.getByText('/quicklook/avg-cross-spectrum')).toBeInTheDocument();
  expect(screen.queryByRole('combobox')).toBeNull();
  expect(getWorkspaceChanges().dirty).toBe(false);
});

it('closes search with Escape and keeps jobs available while the sidebar is hidden', async () => {
  renderHeader();
  await userEvent.click(screen.getByRole('button', { name: /Search pages/ }));
  fireEvent.keyDown(screen.getByRole('combobox'), { key: 'Escape' });
  expect(screen.queryByRole('combobox')).toBeNull();
  expect(screen.getByRole('button', { name: 'Search pages' })).toHaveFocus();
  await userEvent.click(screen.getByRole('button', { name: 'Background jobs' }));
  expect(await screen.findByText('Jobs')).toBeInTheDocument();
  expect(screen.getByText(/100 completed jobs/)).toBeInTheDocument();
});

it('keeps focus within search until Tab leaves it and returns focus on keyboard dismissal', async () => {
  renderHeader();
  const user = userEvent.setup();
  await user.click(screen.getByRole('button', { name: 'Search pages' }));
  await user.tab();
  expect(screen.getByRole('button', { name: 'Close search' })).toHaveFocus();
  await user.keyboard('{Escape}');
  expect(screen.getByRole('button', { name: 'Search pages' })).toHaveFocus();
  await user.keyboard('{Enter}');
  expect(screen.getByRole('combobox')).toHaveFocus();
  await user.tab();
  await user.tab();
  expect(screen.queryByRole('combobox')).toBeNull();
  expect(screen.getByRole('button', { name: 'Search pages' })).not.toHaveFocus();
  expect(getWorkspaceChanges().dirty).toBe(false);
});
