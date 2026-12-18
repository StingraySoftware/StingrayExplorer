import HomeIcon from '@mui/icons-material/Home';
import UploadFileIcon from '@mui/icons-material/UploadFile';
import AnalyticsIcon from '@mui/icons-material/Analytics';
import BuildIcon from '@mui/icons-material/Build';
import ModelTrainingIcon from '@mui/icons-material/ModelTraining';
import AccessTimeIcon from '@mui/icons-material/AccessTime';
import ScienceIcon from '@mui/icons-material/Science';

interface SubmenuItem {
  text: string;
  path: string;
}

export interface MenuItem {
  text: string;
  icon: React.ReactNode;
  path: string;
  hasSubmenu?: boolean;
  submenuItems?: SubmenuItem[];
}

// Navigation items configuration
export const menuItems: MenuItem[] = [
  {
    text: 'Home',
    icon: <HomeIcon />,
    path: '/',
  },
  {
    text: 'Data Ingestion',
    icon: <UploadFileIcon />,
    path: '/data-ingestion',
  },
  {
    text: 'QuickLook Analysis',
    icon: <AnalyticsIcon />,
    path: '/quicklook',
    hasSubmenu: true,
    submenuItems: [
      { text: 'QuickLook dashboard', path: '/quicklook/dashboard' },
      { text: 'Event List', path: '/quicklook/event-list' },
      { text: 'Light Curve', path: '/quicklook/light-curve' },
      { text: 'Lomb–Scargle', path: '/quicklook/lomb-scargle' },
      { text: 'Power Spectrum', path: '/quicklook/power-spectrum' },
      { text: 'Avg Power Spectrum', path: '/quicklook/avg-power-spectrum' },
      { text: 'Cross Spectrum', path: '/quicklook/cross-spectrum' },
      { text: 'Avg Cross Spectrum', path: '/quicklook/avg-cross-spectrum' },
      { text: 'Dynamical Power Spectrum', path: '/quicklook/dynamical-power-spectrum' },
      { text: 'Coherence', path: '/quicklook/coherence' },
      { text: 'Time Lags', path: '/quicklook/time-lags' },
      { text: 'Cross Correlation', path: '/quicklook/cross-correlation' },
      { text: 'Auto Correlation', path: '/quicklook/auto-correlation' },
      { text: 'Dead Time Corrections', path: '/quicklook/dead-time-corrections' },
      { text: 'Bispectrum', path: '/quicklook/bispectrum' },
      { text: 'Power Colors', path: '/quicklook/power-colors' },
      { text: 'Covariance Spectrum', path: '/quicklook/covariance-spectrum' },
      { text: 'Avg Covariance Spectrum', path: '/quicklook/avg-covariance-spectrum' },
      { text: 'Variable Energy Spectrum', path: '/quicklook/variable-energy-spectrum' },
      { text: 'RMS Energy Spectrum', path: '/quicklook/rms-energy-spectrum' },
      { text: 'Lag Energy Spectrum', path: '/quicklook/lag-energy-spectrum' },
      { text: 'Excess Variance Spectrum', path: '/quicklook/excess-variance-spectrum' },
      { text: 'Colour Diagrams', path: '/quicklook/color-diagrams' },
    ],
  },
  {
    text: 'Utilities',
    icon: <BuildIcon />,
    path: '/utilities',
    hasSubmenu: true,
    submenuItems: [
      { text: 'Statistical Functions', path: '/utilities/statistical-functions' },
      { text: 'GTI Functionality', path: '/utilities/gti' },
      { text: 'I/O Functionality', path: '/utilities/io' },
      { text: 'Mission Specific I/O', path: '/utilities/mission-io' },
      { text: 'Misc', path: '/utilities/misc' },
    ],
  },
  {
    text: 'Modeling',
    icon: <ModelTrainingIcon />,
    path: '/modeling',
    hasSubmenu: true,
    submenuItems: [
      { text: 'Model Builder', path: '/modeling/builder' },
      { text: 'MLE Fitting', path: '/modeling/mle' },
      { text: 'MCMC Fitting', path: '/modeling/mcmc' },
      { text: 'Model Comparison', path: '/modeling/comparison' },
    ],
  },
  {
    text: 'Pulsar',
    icon: <AccessTimeIcon />,
    path: '/pulsar',
    hasSubmenu: true,
    submenuItems: [
      { text: 'Period Search', path: '/pulsar/search' },
      { text: 'Phase Folding', path: '/pulsar/folding' },
      { text: 'Phaseogram', path: '/pulsar/phaseogram' },
    ],
  },
  {
    text: 'Simulator',
    icon: <ScienceIcon />,
    path: '/simulator',
  },
];

const aliases: Record<string, string> = {
  '/data-ingestion': 'load import sample examples fits heasarc',
  '/utilities/io': 'export general io project save open file rmf',
  '/quicklook/power-spectrum': 'psd pds periodogram',
  '/quicklook/avg-power-spectrum': 'averaged psd pds',
  '/quicklook/avg-cross-spectrum': 'averaged',
  '/quicklook/lomb-scargle': 'periodogram uneven irregular sampling',
  '/quicklook/light-curve': 'lightcurve',
  '/quicklook/color-diagrams': 'colour hardness intensity',
  '/quicklook/power-colors': 'colours hue',
  '/pulsar/search': 'frequency',
  '/modeling/mle': 'maximum likelihood fit psd',
  '/modeling/mcmc': 'posterior',
};

const pages = menuItems.flatMap((item) =>
  (item.submenuItems ?? [item]).map(({ text, path }) => ({
    text, path, group: item.hasSubmenu ? item.text : '',
    keywords: [text, path, item.text, aliases[path]].join(' ').toLowerCase(),
  }))
);

export function searchPages(query: string) {
  const words = query.toLowerCase().trim().split(/\s+/);
  return pages.filter(({ keywords }) => words.every((word) => keywords.includes(word)));
}
