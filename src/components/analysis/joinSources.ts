import type { EventListSummary } from '@/api/dataApi';

type Catalog = Pick<EventListSummary, 'name' | 'dataset_id'>[];

/** Adding another observation must never silently reselect an existing name. */
export function joinSourceIds(names: string[], catalog: Catalog, previous: string[], ids: string[]) {
  return names.map(name => {
    const index = previous.indexOf(name);
    if (index >= 0 && ids[index]) return ids[index];
    return catalog.find(item => item.name === name)?.dataset_id ?? '';
  });
}

export function joinSourcesCurrent(names: string[], catalog: Catalog, ids: string[]) {
  return names.every((name, index) => {
    const item = catalog.find(entry => entry.name === name);
    return item && (item.dataset_id ?? '') === (ids[index] ?? '');
  });
}
