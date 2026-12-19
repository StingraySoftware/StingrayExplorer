import { rememberDiagnostic, savedDiagnostics } from '@/api/diagnosticResults';
import { restoreAnalyses } from '@/api/projectResults';
import { quickLookFields } from '@/api/quickLookFields';
import AvgPowerSpectrumPage from '@/pages/QuickLook/AvgPowerSpectrum';
import { openEnergyForm } from './rxteEnergyForms';
import capture from './rxtePower.json';
import catalogue from './rxteLightcurve.json';

// Measured by tests.test_rxte_power_view with Stingray 2.3.2 and verified
// through the live routes in e2e/power.mission.test.tsx.
export function reopenAveragedPower(kind: 'band-rms' | 'modulation-upper-limit') {
  const parent = capture.averaged;
  const child = capture['subtract-white-noise'];
  const source = { name: parent.name, expected_result_id: parent.result_id };
  const creation = { operation: parent.operation, ...capture.request };
  const band = capture['band-rms'];
  rememberDiagnostic({
    workspaceKey: quickLookFields.AvgPowerSpectrum.prefix, kind,
    parentName: parent.name, parentResultId: parent.result_id,
    data: capture[kind],
    inputs: kind === 'band-rms'
      ? { ...source, min_freq: band.band[0], max_freq: band.band[1], noise: band.noise }
      : { ...source, confidence: capture['modulation-upper-limit'].confidence },
  }, kind === 'band-rms' ? [
    'All power spectral bins have M<30. The error bars on the rms might be wrong. ' +
    'In some cases one might try to increase the number of segments, for example ' +
    'by reducing the segment size, in order to obtain at least 30 segments.',
  ] : []);
  function open(result: typeof parent | typeof child) {
    restoreAnalyses({ ...savedDiagnostics(), 'Averaged Power Spectrum': {
      result, warnings: result.warnings, resultIdentity: null, stale: true,
      resultInputs: result === parent ? creation : {
        operation: child.operation, ...source, output_name: child.name, creation_inputs: creation,
      },
    } });
    return openEnergyForm(<AvgPowerSpectrumPage />, catalogue.events);
  }
  const view = open(parent);
  return () => {
    view.unmount();
    return open(child);
  };
}
