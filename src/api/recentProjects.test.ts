import { resolve } from 'node:path';
import { expect, it } from 'vitest';
import { projectArgument, projectFileHint } from '../../electron/projectFile';
import { clearRecentProjects, recentProjects, rememberProject } from './recentProjects';

it('allows absolute project hints only, including paths containing spaces', () => {
  const hint = resolve('Project copy.SRPROJ');
  expect(projectArgument(['app', '--disable-gpu', hint])).toBe(hint);
  for (const value of ['relative.srproj', hint + '.txt', hint + '\0.srproj', '//remote/a.srproj', null]) {
    expect(projectFileHint(value)).toBeUndefined();
  }
});

it('bounds history, moves reused paths to the top, and clears it independently of projects', () => {
  clearRecentProjects();
  for (let i = 1; i <= 12; i++) rememberProject('/run ' + i + '.srproj');
  rememberProject('/run 6.srproj');
  rememberProject('/input.fits');
  expect(recentProjects()).toHaveLength(10);
  expect(recentProjects()[0]).toBe('/run 6.srproj');
  expect(recentProjects()).not.toContain('/run 2.srproj');
  expect(clearRecentProjects()).toBe(true);
  expect(recentProjects()).toEqual([]);
});
