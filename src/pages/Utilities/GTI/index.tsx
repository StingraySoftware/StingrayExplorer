import { useWorkspaceState } from '@/api/workspaceSession';
import React, { useCallback, useState } from 'react';
import { Box, Paper, Tab, Tabs } from '@mui/material';
import PageTemplate from '@/components/common/PageTemplate';
import type { GtiTimeReference } from '@/api/gtiApi';
import { TabPanel, type InspectedGtiRows } from './GtiCommon';
import InspectionPanel from './InspectionPanel';
import MaskSavePanel from './MaskSavePanel';
import SegmentationPanel from './SegmentationPanel';
import SetOperationsPanel from './SetOperationsPanel';
import TablePanel from './TablePanel';
import ValidationPanel from './ValidationPanel';

const TAB_LABELS = [
  'Inspection',
  'Edit & validate',
  'Set operations & BTIs',
  'Mask & save',
  'Segmentation',
  'Conditions & tables',
] as const;

const GTIPage: React.FC = () => {
  const [tab, setTab] = useWorkspaceState('Utilities/GTI/index.tsx:tab:1', 0);
  const [inspectedRows, setInspectedRows] = useState<InspectedGtiRows | null>(null);
  const [setRows, setSetRows] = useWorkspaceState('Utilities/GTI/index.tsx:setRows:2', '');
  const [setTimeReference, setSetTimeReference] =
    useWorkspaceState<GtiTimeReference>('Utilities/GTI/index.tsx:setTimeReference:3', 'absolute_mission_time');
  const [maskRows, setMaskRows] = useWorkspaceState('Utilities/GTI/index.tsx:maskRows:4', '');
  const [segmentRows, setSegmentRows] = useWorkspaceState('Utilities/GTI/index.tsx:segmentRows:5', '');
  const [segmentTimeReference, setSegmentTimeReference] =
    useWorkspaceState<GtiTimeReference>('Utilities/GTI/index.tsx:segmentTimeReference:6', 'absolute_mission_time');

  const useValidatedRows = useCallback(
    (rows: string, reference: GtiTimeReference): void => {
      setSetRows(rows);
      setSetTimeReference(reference);
      setSegmentRows(rows);
      setSegmentTimeReference(reference);
      if (reference === 'absolute_mission_time') setMaskRows(rows);
    },
    [setSetRows, setSetTimeReference, setSegmentRows, setSegmentTimeReference, setMaskRows]
  );

  return (
    <PageTemplate
      title="GTI Functionality"
      description="Inspect, validate, combine, filter, and segment Good Time Intervals without mutating source data"
      category="Utilities"
      status="ready"
    >
      <Paper variant="outlined" sx={{ overflow: 'hidden' }}>
        <Tabs
          value={tab}
          onChange={(_event, next: number) => setTab(next)}
          variant="scrollable"
          scrollButtons="auto"
          aria-label="GTI workbench tools"
          sx={{ borderBottom: 1, borderColor: 'divider', px: 1 }}
        >
          {TAB_LABELS.map((label, index) => (
            <Tab
              key={label}
              label={label}
              id={`gti-tab-${index}`}
              aria-controls={`gti-tabpanel-${index}`}
            />
          ))}
        </Tabs>

        <Box sx={{ p: { xs: 1.5, sm: 2.5 } }}>
          <TabPanel active={tab} index={0}>
            <InspectionPanel onInspectedRowsChange={setInspectedRows} />
          </TabPanel>
          <TabPanel active={tab} index={1}>
            <ValidationPanel
              inspectedRows={inspectedRows}
              onUseValidatedRows={useValidatedRows}
            />
          </TabPanel>
          <TabPanel active={tab} index={2}>
            <SetOperationsPanel
              inspectedRows={inspectedRows}
              leftRows={setRows}
              onLeftRowsChange={setSetRows}
              timeReference={setTimeReference}
              onTimeReferenceChange={setSetTimeReference}
            />
          </TabPanel>
          <TabPanel active={tab} index={3}>
            <MaskSavePanel
              inspectedRows={inspectedRows}
              rows={maskRows}
              onRowsChange={setMaskRows}
            />
          </TabPanel>
          <TabPanel active={tab} index={4}>
            <SegmentationPanel
              inspectedRows={inspectedRows}
              rows={segmentRows}
              onRowsChange={setSegmentRows}
              timeReference={segmentTimeReference}
              onTimeReferenceChange={setSegmentTimeReference}
            />
          </TabPanel>
          <TabPanel active={tab} index={5}>
            {tab === 5 && <TablePanel inspectedRows={inspectedRows} />}
          </TabPanel>
        </Box>
      </Paper>
    </PageTemplate>
  );
};

export default GTIPage;
