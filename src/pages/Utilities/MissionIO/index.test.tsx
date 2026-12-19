import { screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { renderWithProviders } from '@/test/testUtils';
import { useUIStore } from '@/store/uiStore';

const listEventLists = vi.fn();
vi.mock('@/api/dataApi', () => ({
  dataApi: { listEventLists: (...args: unknown[]) => listEventLists(...args) },
}));

const getCapabilities = vi.fn();
const getMissionInfo = vi.fn();
const identify = vi.fn();
const convertPi = vi.fn();
const interpret = vi.fn();
vi.mock('@/api/missionIoApi', () => ({
  missionIoApi: {
    getCapabilities: (...args: unknown[]) => getCapabilities(...args),
    getMissionInfo: (...args: unknown[]) => getMissionInfo(...args),
    identify: (...args: unknown[]) => identify(...args),
    convertPi: (...args: unknown[]) => convertPi(...args),
    interpret: (...args: unknown[]) => interpret(...args),
  },
}));

vi.mock('@/components/plots/PlotlyChart', () => ({
  default: () => <div data-testid="mission-conversion-chart" />,
}));

vi.mock('@/components/utilities/GrantedFileField', () => ({
  default: ({
    label,
    onChange,
  }: {
    label: string;
    onChange: (value: { path: string; grant: string }) => void;
  }) => (
    <button
      type="button"
      aria-label={`Choose ${label}`}
      onClick={() => onChange({ path: '/selected/mission.evt', grant: 'read-grant' })}
    >
      Choose {label}
    </button>
  ),
}));

import MissionIOPage from './index';

const mapping = {
  event_hdu: 'EVENTS',
  gti_hdu: 'GTI',
  time_column: 'TIME',
  energy_or_channel_column: 'PI',
  detector_column: 'DET_ID',
  instrument_keyword: 'INSTRUME',
  mode_keyword: 'DATAMODE',
};

const field = (
  value: string | null,
  sourceType: 'event_list_attribute' | 'fits_header' | 'override' | 'missing',
  source: string | null
) => ({
  value,
  raw_value: value,
  source,
  source_type: sourceType,
  inferred: false,
  override: sourceType === 'override',
});

const capabilitiesData = {
  missions: [
    {
      mission: 'nicer',
      mapping,
      instruments: ['XTI'],
      modes: ['EVENT'],
      rough_pi_to_energy: {
        status: 'unsupported' as const,
        approximate: false,
        dependencies: [],
        message: 'No public rough PI-to-energy conversion is available.',
      },
      specialized_interpretation: { supported: false, scope: null },
    },
    {
      mission: 'xte',
      mapping,
      instruments: ['PCA'],
      modes: ['GoodXenon'],
      rough_pi_to_energy: {
        status: 'conditional' as const,
        approximate: true,
        dependencies: ['mission', 'instrument=PCA', 'epoch_mjd', 'detector_id'],
        message: 'Approximate RXTE PCA conversion requires epoch and PCU.',
      },
      specialized_interpretation: {
        supported: true,
        scope: 'XTE PCA science-event FITS (XTE_SE, TEVTB2 and PHA)',
      },
    },
  ],
  mission_count: 2,
  raw_database_entry_count: 3,
  database_source: 'runtime stingray.mission_support.read_mission_info',
  support_note: 'Mappings do not imply conversion or interpreter support.',
  precise_calibration: { method: 'RMF-based PI-to-energy conversion', location: 'General I/O' },
  provenance: { operation: 'mission_io.list_capabilities', read_only: true },
  warnings: [],
};

const identificationData = {
  source: { type: 'loaded_event_list', name: 'obs1' },
  mission: {
    ...field('NICER', 'fits_header' as const, 'EventList.header:MISSION'),
    database_supported: true,
  },
  instrument: field('XTI', 'event_list_attribute', 'EventList.instr'),
  mode: field(null, 'missing', null),
  mapping,
  timing_metadata: {
    mjdref: {
      value: 56658.00077759259,
      decimal: '56658.000777592592592593',
      source: 'EventList.header:MJDREFI + EventList.header:MJDREFF',
      components: {
        integer: { value: '56658', source: 'EventList.header:MJDREFI' },
        fraction: {
          value: '0.000777592592592593',
          source: 'EventList.header:MJDREFF',
        },
      },
    },
    tstart: { value: 12.5, source: 'EventList.header:TSTART' },
  },
  provenance: { operation: 'mission_io.identify_source', read_only: true },
  warnings: ['Observing-mode metadata is missing.'],
};

const missionInfoData = {
  mission: 'xte',
  requested_mission: 'xte',
  mission_name_inferred: false,
  instrument: 'PCA',
  mode: null,
  mapping,
  available_instruments: ['PCA'],
  available_modes: ['GoodXenon'],
  capabilities: {
    rough_pi_to_energy: {
      status: 'conditional' as const,
      approximate: true,
      dependencies: ['instrument=PCA', 'epoch_mjd', 'detector_id'],
    },
    specialized_interpretation: {
      supported: true,
      scope: 'XTE PCA science-event FITS (XTE_SE, TEVTB2 and PHA)',
    },
  },
  precise_calibration: { method: 'RMF-based PI-to-energy conversion', location: 'General I/O' },
  provenance: { operation: 'mission_io.get_mission_info', read_only: true },
  warnings: [],
};

const conversionData = (
  saved: string | null = null,
  requestedEpoch: number | null = null
) => ({
  label: 'APPROXIMATE rough PI-to-energy conversion',
  conversion_type: 'rough_approximate' as const,
  approximate: true as const,
  energy_unit: 'keV' as const,
  mission: field('nicer', 'override', 'request.mission_override'),
  instrument: field(null, 'missing', null),
  mode: field(null, 'missing', null),
  dependencies: {
    mission: { required: true, value: 'nicer' },
    epoch_mjd: {
      required: false,
      used: false,
      value: null,
      requested_value: requestedEpoch,
      source: null,
    },
  },
  count: 3,
  rows: [
    { index: 0, pi: 1, energy_kev: 0.01 },
    { index: 1, pi: 2, energy_kev: 0.02 },
    { index: 2, pi: 3, energy_kev: 0.03 },
  ],
  preview_count: 3,
  preview_truncated: false,
  saved_event_list: saved,
  precise_calibration: { method: 'RMF-based PI-to-energy conversion', location: 'General I/O' },
  provenance: { operation: 'mission_io.approximate_pi_to_energy', approximate: true },
  warnings: ['APPROXIMATE conversion: use RMF calibration for precise energies.'],
});

async function openTab(name: string): Promise<void> {
  await userEvent.click(screen.getByRole('tab', { name }));
}

describe('MissionIOPage', () => {
  beforeEach(() => {
    useUIStore.setState({ notifications: [], unreadNotificationCount: 0 });
    listEventLists.mockReset();
    getCapabilities.mockReset();
    getMissionInfo.mockReset();
    identify.mockReset();
    convertPi.mockReset();
    interpret.mockReset();

    listEventLists.mockResolvedValue({
      success: true,
      data: [{ name: 'obs1', n_events: 3, time_range: [0, 2], has_pi: true }],
      message: '',
      error: null,
    });
    getCapabilities.mockResolvedValue({
      success: true,
      data: capabilitiesData,
      message: 'capabilities',
      error: null,
    });
    identify.mockResolvedValue({
      success: true,
      data: identificationData,
      message: 'identified',
      error: null,
    });
    getMissionInfo.mockResolvedValue({
      success: true,
      data: missionInfoData,
      message: 'mapping',
      error: null,
    });
    convertPi.mockImplementation((params: { save_as?: string; epoch_mjd?: number }) =>
      Promise.resolve({
        success: true,
        data: conversionData(params.save_as ?? null, params.epoch_mjd ?? null),
        message: 'converted',
        error: null,
      })
    );
    interpret.mockResolvedValue({
      success: false,
      data: null,
      message: "Stingray 2.2.10 has no specialized event interpretation for mission 'nicer'.",
      error: null,
    });
  });

  it('labels a requested non-XTE epoch as unused', async () => {
    renderWithProviders(<MissionIOPage />);
    await openTab('Approximate conversion');
    await userEvent.type(screen.getByLabelText('PI values'), '1, 2, 3');
    await userEvent.type(screen.getByLabelText(/Mission override \(required\)/), 'nicer');
    await userEvent.type(screen.getByLabelText(/Observation epoch/), '60000');
    await userEvent.click(screen.getByRole('button', { name: 'Run approximate conversion' }));

    await waitFor(() =>
      expect(convertPi).toHaveBeenCalledWith({
        pi_values: [1, 2, 3],
        mission_override: 'nicer',
        epoch_mjd: 60000,
      })
    );
    expect(
      await screen.findByText('epoch_mjd: requested 60000; not used')
    ).toBeInTheDocument();
  });

  it('submits a granted FITS path and reports unsupported specialized interpretation', async () => {
    renderWithProviders(<MissionIOPage />);
    await openTab('Specialized interpretation');
    expect(await screen.findByText(/xte: xte pca science-event fits/i)).toBeInTheDocument();
    await userEvent.click(screen.getByRole('button', { name: 'Choose FITS file to interpret' }));
    await userEvent.type(screen.getByLabelText('Mission override (if missing)'), 'nicer');
    await userEvent.click(screen.getByRole('button', { name: 'Interpret selected FITS' }));

    await waitFor(() =>
      expect(interpret).toHaveBeenCalledWith({
        file_path: '/selected/mission.evt',
        file_grant: 'read-grant',
        mission_override: 'nicer',
      })
    );
    expect(
      await screen.findByText(/no specialized event interpretation for mission 'nicer'/i)
    ).toBeInTheDocument();
  });
});
