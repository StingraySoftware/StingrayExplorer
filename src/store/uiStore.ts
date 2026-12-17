/**
 * UI state store for global application state
 */

import { create } from 'zustand';
import { useLogStore } from './logStore';

export interface ProcessResources {
  memoryMb: number;
  cpuPercent: number;
}

export interface AppResources {
  // Individual process resources
  backend: ProcessResources | null;
  electronMain: ProcessResources | null;
  electronRenderer: ProcessResources | null;
  // Combined totals (what the app is actually using)
  totalMemoryMb: number;
  totalCpuPercent: number;  // Raw sum (can exceed 100% on multi-core)
  // System reference info
  systemMemoryTotalMb: number;
  systemMemoryAvailableMb: number;
  systemCpuCount: number;
  // Calculated app percentage of system capacity
  appMemoryPercent: number;
  appCpuPercent: number;  // Normalized to total system CPU capacity (0-100%)
}

// Legacy interface for backwards compatibility
export interface SystemResources {
  cpuPercent: number;
  memoryUsedGb: number;
  memoryTotalGb: number;
  memoryPercent: number;
}

interface UIState {
  // Panel visibility
  logPanelOpen: boolean;
  rightToolbarCollapsed: boolean;

  // Processing state
  isProcessing: boolean;
  processingMessage: string;
  processingProgress: number | null; // null = indeterminate

  // System resources (legacy)
  systemResources: SystemResources | null;
  // App-specific resources (new)
  appResources: AppResources | null;

  // Notifications
  notifications: Notification[];
  unreadNotificationCount: number;

  // Search
  searchOpen: boolean;
  searchQuery: string;

  // Actions
  toggleLogPanel: () => void;
  setLogPanelOpen: (open: boolean) => void;
  toggleRightToolbar: () => void;

  setProcessing: (isProcessing: boolean, message?: string, progress?: number | null) => void;

  setSystemResources: (resources: SystemResources | null) => void;
  setAppResources: (resources: AppResources | null) => void;

  addNotification: (notification: Omit<Notification, 'id' | 'timestamp' | 'read'>) => void;
  markNotificationRead: (id: string) => void;
  clearNotifications: () => void;

  setSearchOpen: (open: boolean) => void;
  setSearchQuery: (query: string) => void;
}

/** Notification type for UI alerts */
export type NotificationType = 'info' | 'success' | 'warning' | 'error';

export interface Notification {
  id: string;
  timestamp: Date;
  type: NotificationType;
  title: string;
  message: string;
  read: boolean;
}

export const useUIStore = create<UIState>((set) => ({
  // Initial state
  logPanelOpen: useLogStore.getState().isOpen,
  rightToolbarCollapsed: false,
  isProcessing: false,
  processingMessage: '',
  processingProgress: null,
  systemResources: null,
  appResources: null,
  notifications: [],
  unreadNotificationCount: 0,
  searchOpen: false,
  searchQuery: '',

  // Actions
  toggleLogPanel: () => set((state) => ({ logPanelOpen: !state.logPanelOpen })),
  setLogPanelOpen: (open) => set({ logPanelOpen: open }),
  toggleRightToolbar: () => set((state) => ({ rightToolbarCollapsed: !state.rightToolbarCollapsed })),

  setProcessing: (isProcessing, message = '', progress = null) =>
    set({ isProcessing, processingMessage: message, processingProgress: progress }),

  setSystemResources: (resources) => set({ systemResources: resources }),
  setAppResources: (resources) => set({ appResources: resources }),

  addNotification: (notification) => set((state) => {
    const newNotification: Notification = {
      ...notification,
      id: `${Date.now()}-${Math.random().toString(36).substr(2, 9)}`,
      timestamp: new Date(),
      read: false,
    };
    const notifications = [newNotification, ...state.notifications].slice(0, 50);
    return {
      notifications,
      unreadNotificationCount: notifications.filter((item) => !item.read).length,
    };
  }),

  markNotificationRead: (id) => set((state) => {
    const notifications = state.notifications.map((n) =>
      n.id === id ? { ...n, read: true } : n
    );
    const unreadCount = notifications.filter((n) => !n.read).length;
    return { notifications, unreadNotificationCount: unreadCount };
  }),

  clearNotifications: () => set({ notifications: [], unreadNotificationCount: 0 }),

  setSearchOpen: (open) => set({ searchOpen: open }),
  setSearchQuery: (query) => set({ searchQuery: query }),
}));

// The console and toolbar use the log store, while Preferences and project
// restoration use the UI store. Mirror visibility only, never the log data.
const stopPreferenceSync = useUIStore.subscribe((state, previous) => {
  if (state.logPanelOpen !== previous.logPanelOpen && state.logPanelOpen !== useLogStore.getState().isOpen) {
    useLogStore.getState().setOpen(state.logPanelOpen);
  }
});
const stopConsoleSync = useLogStore.subscribe((state, previous) => {
  if (state.isOpen !== previous.isOpen && state.isOpen !== useUIStore.getState().logPanelOpen) {
    useUIStore.getState().setLogPanelOpen(state.isOpen);
  }
});
if (import.meta.hot) import.meta.hot.dispose(() => { stopPreferenceSync(); stopConsoleSync(); });
