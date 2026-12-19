import { useNavigate } from 'react-router';
import WorkHistoryIcon from '@mui/icons-material/WorkHistory';
import { useJobStore } from '@/store/jobStore';
import { setWorkspaceFields } from '@/api/workspaceSession';
import JobStatusPanel from './JobStatusPanel';
import { searchPages } from './navigation';
import SaveProjectButton from '@/components/analysis/SaveProjectButton';
import logoUrl from '../../../assets/images/stingray_explorer.png';
import React, { useContext, useEffect, useState } from 'react';
import {
  AppBar,
  Badge,
  ListItemButton,
  Popover,
  Toolbar,
  Typography,
  IconButton,
  Box,
  Tooltip,
  Chip,
  InputBase,
  Paper,
  Fade,
  ClickAwayListener,
} from '@mui/material';
import MenuIcon from '@mui/icons-material/Menu';
import MenuOpenIcon from '@mui/icons-material/MenuOpen';
import Brightness4Icon from '@mui/icons-material/Brightness4';
import Brightness7Icon from '@mui/icons-material/Brightness7';
import RefreshIcon from '@mui/icons-material/Refresh';
import SettingsIcon from '@mui/icons-material/Settings';
import SearchIcon from '@mui/icons-material/Search';
import CloseIcon from '@mui/icons-material/Close';
import CircleIcon from '@mui/icons-material/Circle';
import ViewSidebarIcon from '@mui/icons-material/ViewSidebar';
import { ThemeContext } from '../../App';
import { useBackendContext } from '@/context/BackendContext';
import { useUIStore } from '@/store/uiStore';

interface HeaderProps {
  onToggleSidebar: () => void;
  sidebarOpen: boolean;
  onToggleRightToolbar: () => void;
  rightToolbarOpen: boolean;
  onOpenPreferences?: () => void;
}

/**
 * Application header with navigation controls and status indicators
 */
const Header: React.FC<HeaderProps> = ({
  onToggleSidebar,
  sidebarOpen,
  onToggleRightToolbar,
  rightToolbarOpen,
  onOpenPreferences,
}) => {
  const { darkMode, toggleDarkMode } = useContext(ThemeContext);
  const { isReady, error, phase } = useBackendContext();
  const searchOpen = useUIStore((state) => state.searchOpen);
  const searchQuery = useUIStore((state) => state.searchQuery);
  const { setSearchOpen, setSearchQuery } = useUIStore.getState();

  const [localSearchQuery, setLocalSearchQuery] = useState('');
  const [activePage, setActivePage] = useState(0);
  const [jobsAnchor, setJobsAnchor] = useState<HTMLElement | null>(null);
  const activeJobs = useJobStore((state) => state.getActiveJobCount());
  const navigate = useNavigate();
  const searchInput = React.useRef<HTMLInputElement>(null);
  const searchButton = React.useRef<HTMLButtonElement>(null);
  const restoreFocus = React.useRef(false);
  const matches = searchPages(localSearchQuery);
  const selected = matches[activePage];
  useEffect(() => {
    if (searchOpen) {
      document.getElementById(`page-option-${activePage}`)?.scrollIntoView?.({ block: 'nearest' });
    } else if (restoreFocus.current) {
      restoreFocus.current = false;
      searchButton.current?.focus();
    }
  }, [searchOpen, activePage, localSearchQuery]);
  useEffect(() => {
    const shortcut = (event: KeyboardEvent) => {
      if (!(event.metaKey || event.ctrlKey) || event.altKey || event.key.toLowerCase() !== 'k') return;
      event.preventDefault();
      if (searchInput.current) {
        searchInput.current.focus();
        searchInput.current.select();
      } else {
        setActivePage(0);
        setLocalSearchQuery(searchQuery);
        setSearchOpen(true);
      }
    };
    window.addEventListener('keydown', shortcut);
    return () => window.removeEventListener('keydown', shortcut);
  }, [searchQuery, setSearchOpen]);

  // With titleBarStyle: 'hiddenInset' macOS draws the traffic lights over the
  // web content, so the toolbar must reserve space for them on darwin only.
  const [isMac, setIsMac] = useState(false);
  useEffect(() => {
    let mounted = true;
    void window.electronAPI?.getPlatform().then((platform) => {
      if (mounted) setIsMac(platform === 'darwin');
    });
    return () => {
      mounted = false;
    };
  }, []);

  const handleRestartBackend = async (): Promise<void> => {
    if (window.electronAPI) {
      await window.electronAPI.restartPython();
    }
  };

  const handleSearchOpen = (): void => {
    setActivePage(0);
    setSearchOpen(true);
    setLocalSearchQuery(searchQuery);
  };

  const handleSearchClose = (): void => {
    setSearchOpen(false);
    setLocalSearchQuery('');
  };

  const dismissSearch = (): void => {
    restoreFocus.current = true;
    handleSearchClose();
  };

  const openPage = (page: typeof selected): void => {
    if (!page) return;
    setSearchQuery(localSearchQuery);
    setWorkspaceFields({ $activeSubmenu: page.group || null, $showSubmenu: !!page.group });
    handleSearchClose();
    navigate(page.path);
  };

  const handleSearchSubmit = (event: React.FormEvent): void => {
    event.preventDefault();
    openPage(selected);
  };

  const handleSearchKey = (event: React.KeyboardEvent): void => {
    if (event.nativeEvent.isComposing) return;
    if (event.key === 'Escape') {
      event.preventDefault();
      dismissSearch();
    } else if (event.key === 'Enter') {
      handleSearchSubmit(event);
    } else if (matches.length && (event.key === 'ArrowDown' || event.key === 'ArrowUp')) {
      event.preventDefault();
      const delta = event.key === 'ArrowDown' ? 1 : -1;
      const next = (activePage + delta + matches.length) % matches.length;
      setActivePage(next);
    }
  };

  return (
    <AppBar
      position="fixed"
      elevation={0}
      sx={{
        zIndex: (theme) => theme.zIndex.drawer + 1,
        backgroundColor: (theme) =>
          theme.palette.mode === 'dark'
            ? 'rgba(10, 14, 26, 0.8)'
            : 'rgba(255, 255, 255, 0.8)',
        backdropFilter: 'blur(12px) saturate(150%)',
        WebkitBackdropFilter: 'blur(12px) saturate(150%)',
        borderBottom: '1px solid',
        borderColor: 'divider',
        '&::after': {
          content: '""',
          position: 'absolute',
          bottom: 0,
          left: 0,
          right: 0,
          height: '1px',
          background: (theme) =>
            theme.palette.mode === 'dark'
              ? 'linear-gradient(to right, #00d4aa, #3b82f6, transparent)'
              : 'linear-gradient(to right, #0d9b7a, #2563eb, transparent)',
          opacity: 0.4,
        },
      }}
    >
      {/* The whole bar is a window drag region; interactive children opt out. */}
      <Toolbar className="titlebar-drag-region">
        {/* Spacer clearing the macOS traffic lights. Sized from the Window
            Controls Overlay env var (enabled via titleBarOverlay in main.ts),
            which the compositor recomputes on page zoom and fullscreen —
            fixed pixel offsets drift against the OS-drawn buttons when the
            user zooms. 16px breathing room after the safe-area edge; 80px
            fallback if the env var is ever unavailable. A real element, not
            Toolbar padding: sx padding loses the cascade against
            MuiToolbar-gutters' media rule. */}
        {isMac && (
          <Box
            aria-hidden
            sx={{ width: 'calc(env(titlebar-area-x, 80px) + 16px)', flexShrink: 0 }}
          />
        )}
        {/* Left sidebar toggle */}
        <IconButton
          edge="start"
          color="inherit"
          aria-label="toggle sidebar"
          aria-expanded={sidebarOpen}
          onClick={onToggleSidebar}
          className="titlebar-no-drag"
          sx={{ mr: 2, color: 'text.primary' }}
        >
          {sidebarOpen ? <MenuOpenIcon /> : <MenuIcon />}
        </IconButton>

        {/* Logo and title */}
        <Box sx={{ display: 'flex', alignItems: 'center', gap: 1.5 }}>
          <img
            src={logoUrl}
            alt="Stingray Explorer"
            style={{ width: 32, height: 32 }}
          />
          <Typography
            variant="h6"
            noWrap
            component="div"
            sx={{
              color: 'text.primary',
              fontWeight: 600,
              fontFamily: '"JetBrains Mono", monospace',
              letterSpacing: '-0.5px',
              textShadow: (theme) =>
                theme.palette.mode === 'dark'
                  ? '0 0 20px rgba(0, 212, 170, 0.15)'
                  : 'none',
            }}
          >
            Stingray Explorer
          </Typography>
        </Box>

        {/* Subtitle */}
        <Typography
          variant="caption"
          sx={{
            ml: 2,
            color: 'text.secondary',
            fontStyle: 'italic',
            display: { xs: 'none', md: 'block' },
          }}
        >
          Next-Generation Spectral Timing Made Easy
        </Typography>

        {/* Spacer */}
        <Box sx={{ flexGrow: 1 }} />
        <SaveProjectButton />

        {!sidebarOpen && (
          <>
            <Tooltip title="Background jobs">
              <IconButton
                aria-label="Background jobs"
                className="titlebar-no-drag"
                onClick={(event) => setJobsAnchor(event.currentTarget)}
              >
                <Badge badgeContent={activeJobs} color="primary"><WorkHistoryIcon /></Badge>
              </IconButton>
            </Tooltip>
            <Popover
              open={!!jobsAnchor}
              anchorEl={jobsAnchor}
              onClose={() => setJobsAnchor(null)}
              anchorOrigin={{ vertical: 'bottom', horizontal: 'left' }}
            >
              <Box sx={{ width: 310 }}><JobStatusPanel sidebarOpen /></Box>
            </Popover>
          </>
        )}

        {/* Search bar */}
        {searchOpen ? (
          <ClickAwayListener onClickAway={handleSearchClose}>
            <Fade in={searchOpen}>
              <Paper
                component="form"
                onSubmit={handleSearchSubmit}
                onBlur={(event) => {
                  if (event.relatedTarget && !event.currentTarget.contains(event.relatedTarget)) handleSearchClose();
                }}
                onKeyDown={(event) => {
                  if (event.key === 'Escape' && !event.defaultPrevented && !event.nativeEvent.isComposing) dismissSearch();
                }}
                className="titlebar-no-drag"
                sx={{
                  display: 'flex',
                  alignItems: 'center',
                  position: 'relative',
                  width: 300,
                  height: 36,
                  px: 1.5,
                  mr: 2,
                  backgroundColor: (theme) =>
                    theme.palette.mode === 'dark'
                      ? 'rgba(18, 24, 41, 0.6)'
                      : 'rgba(240, 242, 245, 0.8)',
                  backdropFilter: 'blur(8px)',
                  border: '1px solid',
                  borderColor: 'divider',
                  transition: 'border-color 0.2s ease, box-shadow 0.2s ease',
                  '&:focus-within': {
                    borderColor: 'primary.main',
                    boxShadow: (theme) =>
                      `0 0 0 3px ${theme.palette.mode === 'dark' ? 'rgba(0, 212, 170, 0.12)' : 'rgba(13, 155, 122, 0.1)'}`,
                  },
                }}
                elevation={0}
              >
                <SearchIcon sx={{ color: 'text.secondary', mr: 1, fontSize: 18 }} />
                <InputBase
                  placeholder="Search pages, features..."
                  value={localSearchQuery}
                  inputRef={searchInput}
                  inputProps={{
                    role: 'combobox',
                    'aria-label': 'Search pages',
                    'aria-autocomplete': 'list',
                    'aria-expanded': true,
                    'aria-controls': 'page-options',
                    'aria-activedescendant': selected ? `page-option-${activePage}` : undefined,
                  }}
                  onKeyDown={handleSearchKey}
                  onChange={(e) => { setLocalSearchQuery(e.target.value); setActivePage(0); }}
                  autoFocus
                  sx={{ flex: 1, fontSize: '0.8rem', fontFamily: '"IBM Plex Sans", sans-serif' }}
                />
                <Paper
                  id="page-options" role="listbox" aria-label="Pages" elevation={5}
                  sx={{ position: 'absolute', top: '100%', left: 0, right: 0, mt: 1, maxHeight: '55vh', overflowY: 'auto' }}
                >
                  {matches.length === 0 && <Typography sx={{ p: 2 }} role="status">No matching pages</Typography>}
                  {matches.map((page, index) => (
                    <ListItemButton
                      key={page.path}
                      role="option"
                      id={`page-option-${index}`}
                      selected={index === activePage}
                      aria-selected={index === activePage}
                      tabIndex={-1}
                      onClick={() => openPage(page)}
                      sx={{ display: 'block' }}
                    >
                      <Typography variant="body2">{page.text}</Typography>
                      {page.group && <Typography variant="caption" color="text.secondary">{page.group}</Typography>}
                    </ListItemButton>
                  ))}
                </Paper>
                <IconButton aria-label="Close search" size="small" onClick={dismissSearch} sx={{ p: 0.5 }}>
                  <CloseIcon sx={{ fontSize: 16 }} />
                </IconButton>
              </Paper>
            </Fade>
          </ClickAwayListener>
        ) : (
          <Tooltip title={isMac ? 'Search pages (⌘K)' : 'Search pages (Ctrl+K)'}>
            <IconButton
              color="inherit"
              ref={searchButton}
              aria-label="Search pages"
              onClick={handleSearchOpen}
              className="titlebar-no-drag"
              sx={{ color: 'text.secondary', mr: 1 }}
            >
              <SearchIcon />
            </IconButton>
          </Tooltip>
        )}

        {/* Backend status indicator */}
        <Tooltip title={isReady ? 'Python backend running' : error || 'Backend not ready'}>
          <Chip
            icon={
              <CircleIcon
                sx={{
                  fontSize: 10,
                  color: isReady ? '#22c55e' : error ? '#ef4444' : '#f59e0b',
                  animation: isReady ? 'glowPulse 3s ease-in-out infinite' : 'none',
                  '@media (prefers-reduced-motion: reduce)': { animation: 'none' },
                  filter: isReady ? 'drop-shadow(0 0 4px rgba(34, 197, 94, 0.5))' : 'none',
                }}
              />
            }
            label={isReady ? 'Backend Ready' : error ? 'Error' : phase === 'stopping' ? 'Stopping...' : 'Starting...'}
            size="small"
            variant="outlined"
            color={isReady ? 'success' : error ? 'error' : 'warning'}
            sx={{
              mr: 2,
              fontFamily: '"IBM Plex Sans", sans-serif',
              fontSize: '0.7rem',
              fontWeight: 500,
              backgroundColor: (theme) =>
                theme.palette.mode === 'dark'
                  ? 'rgba(18, 24, 41, 0.5)'
                  : 'rgba(240, 242, 245, 0.5)',
              backdropFilter: 'blur(4px)',
            }}
          />
        </Tooltip>

        {/* Action buttons */}
        <Box className="titlebar-no-drag" sx={{ display: 'flex', gap: 0.5 }}>
          {/* Restart backend */}
          <Tooltip title="Restart Python backend">
            <IconButton
              color="inherit"
              aria-label="Restart Python backend"
              onClick={handleRestartBackend}
              sx={{ color: 'text.secondary' }}
            >
              <RefreshIcon />
            </IconButton>
          </Tooltip>

          {/* Dark mode toggle */}
          <Tooltip title={darkMode ? 'Switch to light mode' : 'Switch to dark mode'}>
            <IconButton
              color="inherit"
              aria-label={darkMode ? 'Switch to light mode' : 'Switch to dark mode'}
              onClick={toggleDarkMode}
              sx={{ color: 'text.secondary' }}
            >
              {darkMode ? <Brightness7Icon /> : <Brightness4Icon />}
            </IconButton>
          </Tooltip>

          {/* Settings */}
          <Tooltip title="Settings">
            <IconButton color="inherit" aria-label="Preferences" onClick={onOpenPreferences} sx={{ color: 'text.secondary' }}>
              <SettingsIcon />
            </IconButton>
          </Tooltip>
        </Box>

        {/* Right toolbar toggle - rightmost */}
        <Tooltip title={rightToolbarOpen ? 'Hide toolbar' : 'Show toolbar'}>
          <IconButton
            edge="end"
            color="inherit"
            aria-label="toggle right toolbar"
            aria-expanded={rightToolbarOpen}
            onClick={onToggleRightToolbar}
            className="titlebar-no-drag"
            sx={{
              ml: 2,
              color: rightToolbarOpen ? 'primary.main' : 'text.primary',
            }}
          >
            <ViewSidebarIcon sx={{ transform: 'scaleX(-1)' }} />
          </IconButton>
        </Tooltip>
      </Toolbar>
    </AppBar>
  );
};

export default Header;
