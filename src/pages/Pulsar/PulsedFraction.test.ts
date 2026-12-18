import { expect, it } from 'vitest';
import { bandEdges } from './PulsedFraction';

it('accepts distinct nonnegative band boundaries and requires integer PI channels', () => {
  expect(bandEdges('0, 0.5, 1e1', 'energy')).toEqual([0, .5, 10]);
  expect(bandEdges('0, 200, 400', 'pi')).toEqual([0, 200, 400]);
  expect(bandEdges('0, 0.5, 2', 'pi')).toBeNull();
  expect(bandEdges('1, 2', 'unknown')).toBeNull();
});

it('rejects empty, ambiguous and oversized edge lists', () => {
  for (const text of ['1', '0,,2', '1,1', '-1,2', '5,2', '0x10,30', '0,Infinity']) {
    expect(bandEdges(text, 'energy')).toBeNull();
  }
  expect(bandEdges(Array.from({ length: 66 }, (_, i) => i).join(','), 'energy')).toBeNull();
});
