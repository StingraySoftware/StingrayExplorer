import { useWorkspaceState, onWorkspaceRestored, recordWorkspacePath } from '@/api/workspaceSession';
import React, { useEffect, useCallback, useState } from 'react';
import { Outlet, useLocation, useNavigate } from 'react-router';
import { Box, Toolbar } from '@mui/material';
import Sidebar from './Sidebar';
import Header from './Header';
import RightToolbar, { TOOLBAR_WIDTH } from './RightToolbar';
import LogPanel from '@/components/common/LogPanel';
import NotificationToast from '@/components/common/NotificationToast';
import { useUIStore } from '@/store/uiStore';
import NativeWorkspaceCommands from '@/components/analysis/NativeWorkspaceCommands';
import WorkspaceChangesBridge from '@/components/analysis/WorkspaceChangesBridge';

// Sidebar widths
const MAIN_DRAWER_WIDTH = 240;
const SUB_DRAWER_WIDTH = 240;

// LogPanel collapsed header height
const LOG_PANEL_HEADER_HEIGHT = 40;

/**
 * Main layout component that wraps all pages
 * Includes sidebar, header, right toolbar, and main content area
 * (Footer functionality has been consolidated into RightToolbar)
 */
const MainLayout: React.FC = () => {
  const [sidebarOpen, setSidebarOpen] = useWorkspaceState<boolean>('$sidebarOpen', true);
  const [submenuOpen, setSubmenuOpen] = useWorkspaceState<boolean>('$submenuOpen', false);
  const [preferencesOpen, setPreferencesOpen] = useState(false);
  const location = useLocation();
  const navigate = useNavigate();
  useEffect(() => { recordWorkspacePath(location.pathname); }, [location.pathname]);
  useEffect(() => onWorkspaceRestored((path) => { if (path) navigate(path); }), [navigate]);
  const rightToolbarCollapsed = useUIStore((state) => state.rightToolbarCollapsed);
  const toggleRightToolbar = useUIStore((state) => state.toggleRightToolbar);

  const handleToggleSidebar = useCallback((): void => {
    setSidebarOpen((prev) => !prev);
  }, [setSidebarOpen]);

  const handleSubmenuStateChange = useCallback((isOpen: boolean): void => {
    setSubmenuOpen(isOpen);
  }, [setSubmenuOpen]);

  // Calculate main content offset based on sidebar state
  const leftOffset = sidebarOpen
    ? submenuOpen
      ? MAIN_DRAWER_WIDTH + SUB_DRAWER_WIDTH
      : MAIN_DRAWER_WIDTH
    : 0;

  // Calculate right offset based on right toolbar state
  const rightOffset = rightToolbarCollapsed ? 0 : TOOLBAR_WIDTH;

  return (
    <Box
      sx={{
        display: 'flex',
        flexDirection: 'column',
        height: '100vh',
        overflow: 'hidden',
      }}
    >
      {/* Header */}
      <Header
        onToggleSidebar={handleToggleSidebar}
        sidebarOpen={sidebarOpen}
        onToggleRightToolbar={toggleRightToolbar}
        rightToolbarOpen={!rightToolbarCollapsed}
        onOpenPreferences={() => setPreferencesOpen(true)}
      />

      {/* Toolbar spacer to account for fixed header */}
      <Toolbar />

      {/* Main content area with sidebars */}
      <Box sx={{ display: 'flex', flex: 1, overflow: 'hidden' }}>
        {/* Left Sidebar */}
        <Sidebar open={sidebarOpen} onSubmenuStateChange={handleSubmenuStateChange} />

        {/* Main content */}
        <Box
          component="main"
          sx={{
            flexGrow: 1,
            transition: (theme) =>
              theme.transitions.create(['margin-left', 'margin-right'], {
                easing: theme.transitions.easing.easeInOut,
                duration: theme.transitions.duration.standard,
              }),
            marginLeft: `${leftOffset}px`,
            marginRight: `${rightOffset}px`,
            display: 'flex',
            flexDirection: 'column',
            overflow: 'hidden',
            backgroundColor: 'background.default',
            // Subtle inset shadow where content meets sidebars
            boxShadow: (theme) =>
              theme.palette.mode === 'dark'
                ? 'inset 4px 0 12px -4px rgba(0,0,0,0.3), inset -4px 0 12px -4px rgba(0,0,0,0.3)'
                : 'inset 4px 0 8px -4px rgba(0,0,0,0.04), inset -4px 0 8px -4px rgba(0,0,0,0.04)',
          }}
        >
          {/* Page content */}
          <Box
            sx={{
              flex: 1,
              overflow: 'auto',
              p: 3,
              pb: `${LOG_PANEL_HEADER_HEIGHT + 16}px`, // Padding for LogPanel header
            }}
          >
            <Outlet />
          </Box>
        </Box>

        {/* Right Toolbar */}
        <RightToolbar visible={!rightToolbarCollapsed} />
      </Box>

      {/* Log Panel - at bottom of main content area (avoids sidebars) */}
      <LogPanel leftOffset={leftOffset} rightOffset={rightOffset} />

      {/* Toast notifications - auto-popup for new notifications */}
      <NotificationToast />
      <WorkspaceChangesBridge />
      <NativeWorkspaceCommands
        onToggleSidebar={handleToggleSidebar}
        preferencesOpen={preferencesOpen}
        onPreferencesOpenChange={setPreferencesOpen}
      />
    </Box>
  );
};

export default MainLayout;
