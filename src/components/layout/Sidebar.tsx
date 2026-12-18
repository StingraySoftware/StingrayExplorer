import { useWorkspaceState } from '@/api/workspaceSession';
import React, { useEffect, useContext } from 'react';
import { useNavigate, useLocation } from 'react-router';
import {
  Box,
  List,
  ListItem,
  ListItemButton,
  ListItemIcon,
  ListItemText,
  Typography,
  IconButton,
} from '@mui/material';
import { menuItems, type MenuItem } from './navigation';
import ChevronRightIcon from '@mui/icons-material/ChevronRight';
import CloseIcon from '@mui/icons-material/Close';
import { ThemeContext } from '../../App';
import JobStatusPanel from './JobStatusPanel';

// Sidebar widths
const MAIN_DRAWER_WIDTH = 240;
const SUB_DRAWER_WIDTH = 240;

interface SidebarProps {
  open: boolean;
  onSubmenuStateChange: (isOpen: boolean) => void;
}

/**
 * Sidebar navigation component with VAST-style categorized submenu
 */
const Sidebar: React.FC<SidebarProps> = ({ open, onSubmenuStateChange }) => {
  const navigate = useNavigate();
  const location = useLocation();
  const { darkMode } = useContext(ThemeContext);
  const [activeSubmenu, setActiveSubmenu] = useWorkspaceState<string | null>('$activeSubmenu', null);
  const [showSubmenu, setShowSubmenu] = useWorkspaceState<boolean>('$showSubmenu', true);

  // Notify parent of submenu state changes
  useEffect(() => {
    onSubmenuStateChange(!!activeSubmenu && showSubmenu);
  }, [activeSubmenu, showSubmenu, onSubmenuStateChange]);

  const getActiveMenuItem = (): MenuItem | undefined => {
    return menuItems.find((item) => item.text === activeSubmenu);
  };

  const handleMenuClick = (item: MenuItem): void => {
    if (item.hasSubmenu) {
      setActiveSubmenu(item.text);
      setShowSubmenu(true);
    } else {
      setActiveSubmenu(null);
      setShowSubmenu(false);
      navigate(item.path);
    }
  };

  // Categorization for QuickLook submenu
  const quicklookCategories: Record<string, string[]> = {
    'Multi-observation': ['QuickLook dashboard'],
    'Time Domain': ['Event List', 'Light Curve'],
    'Frequency Domain': [
      'Lomb–Scargle',
      'Power Spectrum',
      'Avg Power Spectrum',
      'Cross Spectrum',
      'Avg Cross Spectrum',
      'Dynamical Power Spectrum',
      'Coherence',
      'Time Lags',
    ],
    'Correlation Analysis': ['Cross Correlation', 'Auto Correlation'],
    'Advanced Analysis': [
      'Dead Time Corrections',
      'Bispectrum',
      'Power Colors',
      'Covariance Spectrum',
      'Avg Covariance Spectrum',
    ],
    'Energy Dependent Analysis': [
      'Variable Energy Spectrum',
      'RMS Energy Spectrum',
      'Lag Energy Spectrum',
      'Excess Variance Spectrum',
      'Colour Diagrams',
    ],
  };

  // Active item styling
  const getItemSx = (isActive: boolean) => ({
    pl: 2,
    position: 'relative' as const,
    '&::before': isActive
      ? {
          content: '""',
          position: 'absolute',
          left: 0,
          top: '20%',
          bottom: '20%',
          width: '3px',
          borderRadius: '0 2px 2px 0',
          backgroundColor: 'primary.main',
          boxShadow: darkMode
            ? '0 0 8px rgba(0, 212, 170, 0.4), 0 0 16px rgba(0, 212, 170, 0.15)'
            : '0 0 6px rgba(13, 155, 122, 0.3)',
        }
      : {},
    backgroundColor: isActive
      ? darkMode
        ? 'rgba(0, 212, 170, 0.08)'
        : 'rgba(13, 155, 122, 0.08)'
      : 'transparent',
    '&:hover': {
      backgroundColor: darkMode
        ? 'rgba(0, 212, 170, 0.06)'
        : 'rgba(13, 155, 122, 0.06)',
    },
  });

  const renderMainMenu = (): React.ReactNode => (
    <List sx={{ py: 1 }}>
      {menuItems.map((item) => {
        const isActive = !item.hasSubmenu && location.pathname === item.path;
        return (
          <ListItem key={item.text} disablePadding>
            <ListItemButton
              onClick={() => handleMenuClick(item)}
              selected={isActive}
              sx={getItemSx(isActive)}
            >
              <ListItemIcon
                sx={{
                  color: isActive ? 'primary.main' : 'text.secondary',
                  minWidth: 40,
                  transition: 'color 0.2s ease',
                  filter: isActive && darkMode ? 'drop-shadow(0 0 4px rgba(0, 212, 170, 0.3))' : 'none',
                }}
              >
                {item.icon}
              </ListItemIcon>
              <ListItemText
                primary={item.text}
                slotProps={{
                  primary: {
                    sx: { fontSize: '0.875rem', fontWeight: isActive ? 600 : 400 },
                  }
                }}
              />
              {item.hasSubmenu && (
                <ChevronRightIcon sx={{ color: 'text.secondary', fontSize: 18 }} />
              )}
            </ListItemButton>
          </ListItem>
        );
      })}
    </List>
  );

  const renderSubmenu = (): React.ReactNode => {
    const activeItem = getActiveMenuItem();
    if (!activeItem?.submenuItems) return null;

    // Determine if we should use categories (only for QuickLook)
    const useCategories = activeItem.text === 'QuickLook Analysis';
    const categories = useCategories ? quicklookCategories : null;

    return (
      <>
        {/* Submenu header */}
        <Box
          sx={{
            p: 2,
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'space-between',
            borderBottom: '1px solid',
            borderColor: 'divider',
            position: 'relative',
            '&::after': {
              content: '""',
              position: 'absolute',
              bottom: 0,
              left: 0,
              right: 0,
              height: '1px',
              background: darkMode
                ? 'linear-gradient(to right, rgba(0, 212, 170, 0.3), transparent)'
                : 'linear-gradient(to right, rgba(13, 155, 122, 0.3), transparent)',
            },
          }}
        >
          <Typography
            variant="subtitle2"
            sx={{
              fontFamily: '"JetBrains Mono", monospace',
              fontWeight: 600,
              letterSpacing: '0.02em',
              fontSize: '0.8rem',
            }}
          >
            {activeItem.text}
          </Typography>
          <IconButton aria-label="Close submenu" size="small" onClick={() => setShowSubmenu(false)} sx={{ ml: 1 }}>
            <CloseIcon sx={{ fontSize: 16 }} />
          </IconButton>
        </Box>

        {/* Categorized or flat list */}
        {categories ? (
          // Categorized rendering for QuickLook
          Object.entries(categories).map(([category, items]) => (
            <React.Fragment key={category}>
              <Typography
                variant="overline"
                sx={{
                  display: 'block',
                  px: 2,
                  pt: 1.5,
                  pb: 0.5,
                  fontFamily: '"JetBrains Mono", monospace',
                  fontWeight: 500,
                  fontSize: '0.65rem',
                  letterSpacing: '0.08em',
                  color: 'text.secondary',
                  borderTop: '1px solid',
                  borderColor: darkMode
                    ? 'rgba(148, 163, 184, 0.06)'
                    : 'rgba(30, 41, 59, 0.06)',
                }}
              >
                {category}
              </Typography>
              <List dense disablePadding>
                {activeItem.submenuItems
                  ?.filter((subItem) => items.includes(subItem.text))
                  .map((subItem) => {
                    const isActive = location.pathname === subItem.path;
                    return (
                      <ListItem key={subItem.text} disablePadding>
                        <ListItemButton
                          onClick={() => navigate(subItem.path)}
                          selected={isActive}
                          sx={getItemSx(isActive)}
                        >
                          <ListItemText
                            primary={subItem.text}
                            slotProps={{
                              primary: {
                                sx: { fontSize: '0.8rem', fontWeight: isActive ? 600 : 400 },
                              }
                            }}
                          />
                        </ListItemButton>
                      </ListItem>
                    );
                  })}
              </List>
            </React.Fragment>
          ))
        ) : (
          // Flat list for other menus
          <List dense sx={{ py: 0.5 }}>
            {activeItem.submenuItems?.map((subItem) => {
              const isActive = location.pathname === subItem.path;
              return (
                <ListItem key={subItem.text} disablePadding>
                  <ListItemButton
                    onClick={() => navigate(subItem.path)}
                    selected={isActive}
                    sx={getItemSx(isActive)}
                  >
                    <ListItemText
                      primary={subItem.text}
                      slotProps={{
                        primary: {
                          sx: { fontSize: '0.85rem', fontWeight: isActive ? 600 : 400 },
                        }
                      }}
                    />
                  </ListItemButton>
                </ListItem>
              );
            })}
          </List>
        )}
      </>
    );
  };

  // Scrollbar styles
  const scrollbarStyles = {
    overflow: 'auto',
    height: '100%',
    '&::-webkit-scrollbar': {
      width: '4px',
      backgroundColor: 'transparent',
    },
    '&::-webkit-scrollbar-thumb': {
      backgroundColor: darkMode ? 'rgba(0, 212, 170, 0.2)' : 'rgba(13, 155, 122, 0.15)',
      borderRadius: '4px',
      '&:hover': {
        backgroundColor: darkMode ? 'rgba(0, 212, 170, 0.35)' : 'rgba(13, 155, 122, 0.3)',
      },
    },
    '&::-webkit-scrollbar-track': {
      backgroundColor: 'transparent',
    },
  };

  // Sidebar background — slightly darker than paper for depth
  const sidebarBg = darkMode ? '#0d1220' : '#f8f9fb';

  return (
    <>
      {/* Main Sidebar */}
      <Box
        sx={{
          position: 'fixed',
          top: '64px',
          left: 0,
          height: 'calc(100vh - 64px)',
          overflow: 'hidden',
          transition: 'width 225ms cubic-bezier(0.22, 0.61, 0.36, 1)',
          display: 'flex',
          flexDirection: 'column',
          borderRight: '1px solid',
          borderColor: 'divider',
          width: open ? MAIN_DRAWER_WIDTH : 0,
          backgroundColor: sidebarBg,
          zIndex: (theme) => theme.zIndex.drawer,
        }}
      >
        {/* Menu items - scrollable */}
        <Box
          sx={{
            ...scrollbarStyles,
            flex: 1,
            opacity: open ? 1 : 0,
            transition: 'opacity 150ms',
            minWidth: MAIN_DRAWER_WIDTH,
          }}
        >
          {renderMainMenu()}
        </Box>

        {/* Job Status Panel - fixed at bottom */}
        <JobStatusPanel sidebarOpen={open} />
      </Box>

      {/* Submenu Sidebar */}
      <Box
        sx={{
          position: 'fixed',
          top: '64px',
          left: open ? MAIN_DRAWER_WIDTH : 0,
          height: 'calc(100vh - 64px)',
          overflow: 'hidden',
          transition: 'all 225ms cubic-bezier(0.22, 0.61, 0.36, 1)',
          display: 'flex',
          flexDirection: 'column',
          borderRight: '1px solid',
          borderColor: 'divider',
          width: open && !!activeSubmenu && showSubmenu ? SUB_DRAWER_WIDTH : 0,
          backgroundColor: darkMode ? '#101726' : '#ffffff',
          zIndex: (theme) => theme.zIndex.drawer,
        }}
      >
        <Box
          sx={{
            ...scrollbarStyles,
            opacity: open && !!activeSubmenu && showSubmenu ? 1 : 0,
            transition: 'opacity 150ms',
            minWidth: SUB_DRAWER_WIDTH,
          }}
        >
          {renderSubmenu()}
        </Box>
      </Box>
    </>
  );
};

export default Sidebar;
