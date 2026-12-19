import { useWorkspaceState } from '@/api/workspaceSession';
import React, { createContext, useContext, useMemo } from 'react';
import { RouterProvider, createHashRouter } from 'react-router';
import { ThemeProvider as MuiThemeProvider } from '@mui/material/styles';
import { createDarkTheme, createLightTheme } from './appTheme';
import CssBaseline from '@mui/material/CssBaseline';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';

// Layout
import MainLayout from '@/components/layout/MainLayout';
import BackendWorkspaceBoundary from '@/components/analysis/BackendWorkspaceBoundary';
import RouteErrorView, { withPageErrorBoundary } from '@/components/common/RouteErrorView';

// Pages
import HomePage from '@/pages/Home';
import DataIngestionPage from '@/pages/DataIngestion';
import NotFoundPage from '@/pages/NotFound';

// QuickLook Pages
import DashboardPage from '@/pages/QuickLook/Dashboard';
import EventListPage from '@/pages/QuickLook/EventList';
import LombScarglePage from '@/pages/QuickLook/LombScargle';
import LightCurvePage from '@/pages/QuickLook/LightCurve';
import PowerSpectrumPage from '@/pages/QuickLook/PowerSpectrum';
import AvgPowerSpectrumPage from '@/pages/QuickLook/AvgPowerSpectrum';
import CrossSpectrumPage from '@/pages/QuickLook/CrossSpectrum';
import AvgCrossSpectrumPage from '@/pages/QuickLook/AvgCrossSpectrum';
import DynamicalPowerSpectrumPage from '@/pages/QuickLook/DynamicalPowerSpectrum';
import CoherencePage from '@/pages/QuickLook/Coherence';
import TimeLagsPage from '@/pages/QuickLook/TimeLags';
import CrossCorrelationPage from '@/pages/QuickLook/CrossCorrelation';
import AutoCorrelationPage from '@/pages/QuickLook/AutoCorrelation';
import DeadTimeCorrectionsPage from '@/pages/QuickLook/DeadTimeCorrections';
import BispectrumPage from '@/pages/QuickLook/Bispectrum';
import PowerColorsPage from '@/pages/QuickLook/PowerColors';
import CovarianceSpectrumPage from '@/pages/QuickLook/CovarianceSpectrum';
import AvgCovarianceSpectrumPage from '@/pages/QuickLook/AvgCovarianceSpectrum';
import VariableEnergySpectrumPage from '@/pages/QuickLook/VariableEnergySpectrum';
import RmsEnergySpectrumPage from '@/pages/QuickLook/RmsEnergySpectrum';
import LagEnergySpectrumPage from '@/pages/QuickLook/LagEnergySpectrum';
import ExcessVarianceSpectrumPage from '@/pages/QuickLook/ExcessVarianceSpectrum';
import ColorDiagramsPage from '@/pages/QuickLook/ColorDiagrams';

// Utilities Pages
import StatisticalFunctionsPage from '@/pages/Utilities/StatisticalFunctions';
import GTIPage from '@/pages/Utilities/GTI';
import IOPage from '@/pages/Utilities/IO';
import MissionIOPage from '@/pages/Utilities/MissionIO';
import MiscPage from '@/pages/Utilities/Misc';

// Modeling Pages
import ModelBuilderPage from '@/pages/Modeling/ModelBuilder';
import MLEFittingPage from '@/pages/Modeling/MLEFitting';
import MCMCFittingPage from '@/pages/Modeling/MCMCFitting';
import ModelComparisonPage from '@/pages/Modeling/ModelComparison';

// Pulsar Pages
import PeriodSearchPage from '@/pages/Pulsar/PeriodSearch';
import PhaseFoldingPage from '@/pages/Pulsar/PhaseFolding';
import PhaseogramPage from '@/pages/Pulsar/Phaseogram';

// Simulator Page
import SimulatorPage from '@/pages/Simulator';

// Hooks
import { useJobStream } from '@/hooks/useJobStream';
import { BackendStatusProvider } from '@/context/BackendContext';

// Theme Context
interface ThemeContextType {
  darkMode: boolean;
  toggleDarkMode: () => void;
}

export const ThemeContext = createContext<ThemeContextType>({
  darkMode: false,
  toggleDarkMode: () => {},
});

export const useThemeContext = (): ThemeContextType => useContext(ThemeContext);

// Create React Query client
const queryClient = new QueryClient({
  defaultOptions: {
    queries: {
      staleTime: 5 * 60 * 1000, // 5 minutes
      retry: 1,
    },
  },
});

// Router configuration
const withBackendWorkspace = (page: React.ReactNode): React.ReactElement => (
  <BackendWorkspaceBoundary>{page}</BackendWorkspaceBoundary>
);

const router = createHashRouter([
  {
    path: '/',
    element: <MainLayout />,
    errorElement: <RouteErrorView scope="app" />,
    children: [withPageErrorBoundary([
      { index: true, element: <HomePage /> },
      { path: 'data-ingestion', element: withBackendWorkspace(<DataIngestionPage />) },

      // QuickLook routes
      { path: 'quicklook/dashboard', element: <DashboardPage /> },
      { path: 'quicklook/event-list', element: <EventListPage /> },
      { path: 'quicklook/light-curve', element: <LightCurvePage /> },
      { path: 'quicklook/lomb-scargle', element: <LombScarglePage /> },
      { path: 'quicklook/power-spectrum', element: <PowerSpectrumPage /> },
      { path: 'quicklook/avg-power-spectrum', element: <AvgPowerSpectrumPage /> },
      { path: 'quicklook/cross-spectrum', element: <CrossSpectrumPage /> },
      { path: 'quicklook/avg-cross-spectrum', element: <AvgCrossSpectrumPage /> },
      { path: 'quicklook/dynamical-power-spectrum', element: <DynamicalPowerSpectrumPage /> },
      { path: 'quicklook/coherence', element: <CoherencePage /> },
      { path: 'quicklook/time-lags', element: <TimeLagsPage /> },
      { path: 'quicklook/cross-correlation', element: <CrossCorrelationPage /> },
      { path: 'quicklook/auto-correlation', element: <AutoCorrelationPage /> },
      { path: 'quicklook/dead-time-corrections', element: <DeadTimeCorrectionsPage /> },
      { path: 'quicklook/bispectrum', element: <BispectrumPage /> },
      { path: 'quicklook/power-colors', element: <PowerColorsPage /> },
      { path: 'quicklook/covariance-spectrum', element: <CovarianceSpectrumPage /> },
      { path: 'quicklook/avg-covariance-spectrum', element: <AvgCovarianceSpectrumPage /> },
      { path: 'quicklook/variable-energy-spectrum', element: <VariableEnergySpectrumPage /> },
      { path: 'quicklook/rms-energy-spectrum', element: <RmsEnergySpectrumPage /> },
      { path: 'quicklook/lag-energy-spectrum', element: <LagEnergySpectrumPage /> },
      { path: 'quicklook/excess-variance-spectrum', element: <ExcessVarianceSpectrumPage /> },
      { path: 'quicklook/color-diagrams', element: <ColorDiagramsPage /> },

      // Utilities routes
      { path: 'utilities/statistical-functions', element: withBackendWorkspace(<StatisticalFunctionsPage />) },
      { path: 'utilities/gti', element: withBackendWorkspace(<GTIPage />) },
      { path: 'utilities/io', element: withBackendWorkspace(<IOPage />) },
      { path: 'utilities/mission-io', element: withBackendWorkspace(<MissionIOPage />) },
      { path: 'utilities/misc', element: withBackendWorkspace(<MiscPage />) },

      // Modeling routes
      { path: 'modeling/builder', element: <ModelBuilderPage /> },
      { path: 'modeling/mle', element: <MLEFittingPage /> },
      { path: 'modeling/mcmc', element: <MCMCFittingPage /> },
      { path: 'modeling/comparison', element: <ModelComparisonPage /> },

      // Pulsar routes
      { path: 'pulsar/search', element: <PeriodSearchPage /> },
      { path: 'pulsar/folding', element: <PhaseFoldingPage /> },
      { path: 'pulsar/phaseogram', element: <PhaseogramPage /> },

      // Simulator
      { path: 'simulator', element: <SimulatorPage /> },

      // 404
      { path: '*', element: <NotFoundPage /> },
    ])],
  },
]);

/**
 * Component that initializes the job stream SSE connection.
 * Must be inside BackendContext.Provider to access backend state.
 */
const JobStreamInitializer: React.FC<{ children: React.ReactNode }> = ({ children }) => {
  useJobStream();
  return <>{children}</>;
};

// Main App Component
const App: React.FC = () => {
  const [darkMode, setDarkMode] = useWorkspaceState<boolean>('$darkMode', () => {
    const saved = localStorage.getItem('darkMode');
    return saved !== null ? JSON.parse(saved) : true;
  });

  // Toggle dark mode
  const toggleDarkMode = (): void => {
    setDarkMode((prev) => {
      const newValue = !prev;
      localStorage.setItem('darkMode', JSON.stringify(newValue));
      return newValue;
    });
  };

  // Theme memoization
  const theme = useMemo(() => (darkMode ? createDarkTheme() : createLightTheme()), [darkMode]);

  return (
    <QueryClientProvider client={queryClient}>
      <ThemeContext.Provider value={{ darkMode, toggleDarkMode }}>
        <BackendStatusProvider>
          <MuiThemeProvider theme={theme}>
            <CssBaseline />
            <JobStreamInitializer>
              <RouterProvider router={router} />
            </JobStreamInitializer>
          </MuiThemeProvider>
        </BackendStatusProvider>
      </ThemeContext.Provider>
    </QueryClientProvider>
  );
};

export default App;
