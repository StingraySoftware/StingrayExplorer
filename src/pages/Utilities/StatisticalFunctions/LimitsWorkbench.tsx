import { limitsFields } from '@/api/workbenchFields';
import { useWorkspaceState } from '@/api/workspaceSession';
import { Box, Stack, ToggleButton, ToggleButtonGroup } from '@mui/material';
import {
  ConfidenceLimitsPanel,
  ModulationConversionPanel,
  UpperLimitsPanel,
} from './LimitPanels';

type LimitTool = 'confidence' | 'upper' | 'convert';

export function LimitsWorkbench() {
  const [tool, setTool] = useWorkspaceState<LimitTool>(limitsFields.tool, 'confidence');

  return (
    <Stack spacing={2}>
      <ToggleButtonGroup
        exclusive
        size="small"
        value={tool}
        onChange={(_event, value: LimitTool | null) => value && setTool(value)}
        aria-label="Limit tool"
      >
        <ToggleButton value="confidence">Confidence limits</ToggleButton>
        <ToggleButton value="upper">Upper limits</ToggleButton>
        <ToggleButton value="convert">Convert modulation</ToggleButton>
      </ToggleButtonGroup>
      <Box hidden={tool !== 'confidence'}>
        <ConfidenceLimitsPanel />
      </Box>
      <Box hidden={tool !== 'upper'}>
        <UpperLimitsPanel />
      </Box>
      <Box hidden={tool !== 'convert'}>
        <ModulationConversionPanel />
      </Box>
    </Stack>
  );
}
