import type { AnalysisResultIdentity, AnalysisResultStatus } from '@/hooks/useAnalysisRunner';

export const simulatorNumber = (value: number | null | undefined): string =>
  typeof value === 'number' && Number.isFinite(value) ? value.toPrecision(6) : 'Unavailable';

export const simulatorCount = (value: number | null | undefined): string =>
  typeof value === 'number' && Number.isFinite(value) ? value.toLocaleString() : 'Unavailable';

export interface SimulatorResultProps<Result> {
  result: Result;
  inputs: Readonly<Record<string, unknown>> | null;
  currentInputs: Record<string, unknown>;
  identity: AnalysisResultIdentity | null;
  status: AnalysisResultStatus;
  warnings: string[];
  latestRequestCancelled: boolean;
}
