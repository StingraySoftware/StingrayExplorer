import { describe, expect, it } from 'vitest';
import { devToolsAllowed, isAllowedExternalUrl } from '../../electron/securityPolicy';

describe('external link policy', () => {
  it('allows the https and mailto links the application opens', () => {
    for (const url of [
      'https://docs.stingray.science/',
      'https://github.com/StingraySoftware/stingray/discussions',
      'mailto:someone@example.org',
    ]) expect(isAllowedExternalUrl(url)).toBe(true);
  });

  it('refuses schemes that launch local files or other applications', () => {
    for (const url of [
      'http://example.org/',
      'file:///Applications/Calculator.app',
      'smb://server/share',
      'javascript:alert(1)',
      'ms-msdt:/id',
      'vscode://file/etc/passwd',
      'https://user:secret@example.org/',
      'not a url',
      '',
      `https://example.org/${'a'.repeat(2100)}`,
    ]) expect(isAllowedExternalUrl(url)).toBe(false);
  });

  it('refuses values that are not strings', () => {
    for (const value of [undefined, null, 42, { toString: () => 'https://example.org/' }]) {
      expect(isAllowedExternalUrl(value)).toBe(false);
    }
  });
});

describe('DevTools policy', () => {
  it('allows DevTools in development', () => {
    expect(devToolsAllowed(false, {})).toBe(true);
  });

  it('disables DevTools in a packaged build unless the user opts in', () => {
    expect(devToolsAllowed(true, {})).toBe(false);
    expect(devToolsAllowed(true, { STINGRAY_EXPLORER_DEVTOOLS: 'true' })).toBe(false);
    expect(devToolsAllowed(true, { STINGRAY_EXPLORER_DEVTOOLS: '1' })).toBe(true);
  });
});
