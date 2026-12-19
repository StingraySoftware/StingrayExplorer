import { expect, it } from 'vitest';
import { getObjectKey } from '@/utils/exportSelection';
import metadata from '@/test/missionFileMetadata.json';
import catalogue from '@/test/rxteEventCatalog.json';
import { partialKeys } from '@/pages/DataIngestion/partialWindow';
import { ioViewKeys, readWorkspaceField, restoreWorkspaceSession, setWorkspaceFields, workspaceSession } from './workspaceSession';
import * as forms from './workbenchFields';

it('reads legacy RXTE inputs and saves edits under the same v1 keys', () => {
  const events = catalogue.original[0];
  const fields = {
    'DataIngestion/index.tsx:timeRangeStart:12': metadata.rxte.gti_list[0][0],
    'DataIngestion/index.tsx:timeRangeEnd:13': metadata.rxte.gti_list[0][1],
    'DataIngestion/index.tsx:useSameSettings:2': false,
    'DataIngestion/HeasarcBrowserPanel.tsx:sourceName:3': 'M82_ULX',
    'Utilities/GTI/InspectionPanel.tsx:eventListName:1': events.name,
    'Utilities/IO/index.tsx:sourceEventList:2': events.name,
    'Utilities/IO/index.tsx:objectKey:4': getObjectKey({ object_type: 'event_list', name: events.name, result_id: events.dataset_id }),
    'Utilities/MissionIO/MissionDatabasePanel.tsx:instrument:2': metadata.rxte.instrument,
    'Utilities/Misc/index.tsx:dt:21': '0.125',
    'Utilities/StatisticalFunctions/LimitPanels.tsx:upper:counts:1': String(events.n_events),
  };
  restoreWorkspaceSession({ version: 1, fields });
  const keys = [partialKeys.start, partialKeys.end, forms.ingestionFields.useSameSettings,
    forms.archiveSearchFields.sourceName, forms.gtiInspectionFields.eventListName,
    forms.ioFields.sourceEventList, ioViewKeys.object, forms.missionDatabaseFields.instrument,
    forms.samplingFields.dt, forms.upperLimitFields.counts];
  expect(keys.map(readWorkspaceField)).toEqual(Object.values(fields));
  setWorkspaceFields({ [forms.samplingFields.dt]: '0.25' });
  expect(workspaceSession().fields).toEqual({ ...fields, 'Utilities/Misc/index.tsx:dt:21': '0.25' });
  const aliases = Object.values(forms).flatMap(group => Object.values(group));
  expect(new Set(aliases).size).toBe(aliases.length);
});
