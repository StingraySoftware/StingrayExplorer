import { expect, it } from 'vitest';
import { joinSourceIds, joinSourcesCurrent } from './joinSources';

const catalog = [{ name: 'a', dataset_id: 'new' }, { name: 'b', dataset_id: 'second' }];

it('preserves ordered IDs through menu edits and requires a deliberate reselection', () => {
  const names = ['b', 'a'];
  const ids = joinSourceIds(names, catalog, ['a'], ['old']);
  expect(ids).toEqual(['second', 'old']);
  expect(joinSourcesCurrent(names, catalog, ids)).toBe(false);
  const fresh = joinSourceIds(names, catalog, ['b'], ['second']);
  expect(fresh).toEqual(['second', 'new']);
  expect(joinSourcesCurrent(names, catalog, fresh)).toBe(true);
});

it('refuses missing parents but keeps legacy catalogs usable', () => {
  expect(joinSourcesCurrent(['a', 'gone'], catalog, ['new', 'absent'])).toBe(false);
  expect(joinSourcesCurrent(['a'], [{ name: 'a' }], [])).toBe(true);
  expect(joinSourcesCurrent(['a'], catalog, [])).toBe(false);
});
