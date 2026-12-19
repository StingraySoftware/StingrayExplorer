import { expect, it } from 'vitest';
import { products } from '@/test/rxteIdentity.json';
import { joinSourceIds, joinSourcesCurrent } from './joinSources';

// Two imports in the same workspace and the same observation reopened in
// another session. tests.rxte_identity records these directly from the backend.
const catalog = [products.original, products.alternate].map(({ request }) => ({
  name: request.event_list_name,
  dataset_id: request.expected_dataset_id,
}));
const [first, second] = catalog;
const previous = products.repeated.request;

it('preserves ordered IDs through menu edits and requires a deliberate reselection', () => {
  const names = [second.name, first.name];
  const ids = joinSourceIds(names, catalog, [previous.event_list_name], [previous.expected_dataset_id]);
  expect(ids).toEqual([second.dataset_id, previous.expected_dataset_id]);
  expect(joinSourcesCurrent(names, catalog, ids)).toBe(false);
  const fresh = joinSourceIds(names, catalog, [second.name], [second.dataset_id]);
  expect(fresh).toEqual([second.dataset_id, first.dataset_id]);
  expect(joinSourcesCurrent(names, catalog, fresh)).toBe(true);
});

it('refuses missing parents but keeps legacy catalogs usable', () => {
  const names = [first.name, second.name];
  const ids = [first.dataset_id, second.dataset_id];
  expect(joinSourcesCurrent(names, [first], ids)).toBe(false);
  expect(joinSourcesCurrent([first.name], [{ name: first.name }], [])).toBe(true);
  expect(joinSourcesCurrent([first.name], catalog, [])).toBe(false);
});
